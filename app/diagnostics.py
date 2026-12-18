"""诊断信息收集与导出（纯标准库 + app.config，不依赖 Qt / 界面 / 引擎）。

用途
----
用户反馈问题时，通过菜单或命令行 ``--diagnostics`` 导出一个 zip，里面包含
环境信息、模型目录状态、GPU 摘要、最近日志尾部与错误计数，方便排查。

隐私
----
- 不包含字幕/转写内容、音频设备 ID、API 密钥或完整 config.json；
- 报告中的路径会把 Windows 用户名段替换为 ``***``（见 :func:`_mask_user_path`）；
- ``app.log.tail.txt`` 是日志原文尾部，可能含本机路径，分享前请先过目。

对外接口::

    data = collect_diagnostics()             # 纯数据，可 json 序列化，不抛异常
    text = format_diagnostics(data)          # 人类可读的中文报告
    tail = tail_log(max_lines=200)           # 最近日志尾部
    zpath = write_diagnostics_zip(dest, log_lines=200)  # 写 zip 并返回路径
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sys
import importlib.util
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from app import config as app_config

__all__ = [
    "collect_diagnostics",
    "format_diagnostics",
    "tail_log",
    "write_diagnostics_zip",
]

#: 统计 recent_errors 时检查的日志尾部行数
_RECENT_ERROR_TAIL_LINES = 200

#: 匹配 Windows 用户目录中的用户名段：``C:\Users\<name>\...`` / ``...\Documents and Settings\<name>\...``
_USER_DIR_RE = re.compile(r"(?i)(Users|Documents and Settings)([\\/])[^\\/]+")

#: 日志行里的 ERROR 级别标记（main._setup_logging 的格式：``时间 ERROR logger: 消息``）
_ERROR_LINE_RE = re.compile(r"\bERROR\b")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def _safe(fn, default):
    """执行 ``fn``，任何异常都返回 ``default``（诊断收集绝不向外抛异常）。"""
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def _mask_user_path(value) -> str:
    """遮蔽路径中的 Windows 用户名段。

    ``C:\\Users\\alice\\AppData\\Local`` → ``C:\\Users\\***\\AppData\\Local``；
    ``Documents and Settings`` 同样处理；正斜杠路径也兼容。无匹配时原样返回。
    """
    text = "" if value is None else str(value)
    try:
        return _USER_DIR_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    except Exception:  # noqa: BLE001
        return text


def _as_text(value, default: str = "（未知）") -> str:
    """把任意 JSON 值安全转成适合放进报告的文本。"""
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return "是" if value else "否"
        if isinstance(value, str):
            return value if value else default
        if isinstance(value, (int, float)):
            return str(value)
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        try:
            return str(value)
        except Exception:  # noqa: BLE001
            return default


def _count_error_lines(text: str) -> int:
    """统计日志尾部中带 ERROR 级别的行数（堆栈续行不计）。"""
    try:
        return sum(1 for line in str(text or "").splitlines() if _ERROR_LINE_RE.search(line))
    except Exception:  # noqa: BLE001
        return 0


# --------------------------------------------------------------------------
# 日志尾部
# --------------------------------------------------------------------------
def tail_log(path: Path | str | None = None, max_lines: int = 200) -> str:
    """读取日志最后 ``max_lines`` 行；文件不存在/不可读时返回空串。

    默认读取 ``app.log``（当前日志文件）；按 UTF-8 解码，坏字节替换，容忍中文。
    返回值以换行结尾（非空时）。
    """
    try:
        limit = int(max_lines)
    except Exception:  # noqa: BLE001
        limit = 200
    if limit <= 0:
        return ""
    target = Path(path) if path is not None else app_config.LOG_DIR / "app.log"
    try:
        if not target.is_file():
            return ""
        # 日志轮转单文件约 5MB，整体读入后截取末尾即可
        text = target.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - 日志不可读不应影响诊断导出
        return ""
    lines = text.splitlines()
    if len(lines) > limit:
        lines = lines[-limit:]
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# 收集
# --------------------------------------------------------------------------
def _qt_version() -> str:
    import PySide6  # 延迟导入：仅用于读版本号

    return str(getattr(PySide6, "__version__", "") or "")


def _is_frozen() -> bool:
    from app import update

    return bool(update.is_frozen())


def _gpu_summary() -> str:
    from app.engine import gpu

    return str(gpu.summary() or "")


def _audio_capture_summary() -> dict:
    """窗口声音 / 系统声音相关依赖是否可用（打包后用来确认原生扩展已收进 exe）。"""
    out: dict[str, bool] = {}
    for key, module in (
        ("proctap", "proctap"),
        ("pycaw", "pycaw"),
        ("psutil", "psutil"),
        ("soundcard", "soundcard"),
    ):
        try:
            out[key] = importlib.util.find_spec(module) is not None
        except Exception:  # noqa: BLE001
            out[key] = False
    return out


def _disk_usage_for_models() -> tuple[int, int] | None:
    """返回模型目录所在磁盘的 (可用字节, 总字节)；目录尚不存在时向上找已存在父目录。"""
    probe = Path(str(app_config.MODELS_DIR))
    for _ in range(64):
        if probe.exists():
            break
        parent = probe.parent
        if parent == probe:
            break
        probe = parent
    usage = shutil.disk_usage(str(probe))
    return int(usage.free), int(usage.total)


def collect_diagnostics() -> dict:
    """收集诊断数据（纯 dict，可 json.dumps，任何子项失败都只留空/缺省，不抛异常）。

    字段：version / app_name / generated_at / platform / python / frozen / qt /
    models / models_dir / config_dir / log_file / gpu /
    models_disk_free_bytes / models_disk_free_gb / recent_errors。
    路径均已用 :func:`_mask_user_path` 遮蔽用户名。
    """
    try:
        data: dict = {}
        data["generated_at"] = _safe(
            lambda: datetime.now().astimezone().isoformat(timespec="seconds"), ""
        )
        data["version"] = str(_safe(lambda: app_config.VERSION, ""))
        data["app_name"] = str(_safe(lambda: app_config.APP_NAME, ""))
        data["platform"] = str(_safe(platform.platform, "") or "")
        data["python"] = str(_safe(lambda: sys.version.replace("\n", " "), "") or "")
        data["frozen"] = bool(_safe(_is_frozen, bool(getattr(sys, "frozen", False))))
        data["qt"] = str(_safe(_qt_version, "") or "")

        # 模型是否就绪（asr / mt / mt_fast / tts / ocr），只保留布尔值
        raw_models = _safe(app_config.model_status, {})
        models: dict[str, bool] = {}
        try:
            for key, value in dict(raw_models).items():
                models[str(key)] = bool(value)
        except Exception:  # noqa: BLE001
            models = {}
        data["models"] = models

        # 路径：保留但遮蔽用户名段
        data["models_dir"] = _mask_user_path(_safe(lambda: str(app_config.MODELS_DIR), ""))
        data["config_dir"] = _mask_user_path(_safe(lambda: str(app_config.CONFIG_DIR), ""))
        data["log_file"] = _mask_user_path(
            _safe(lambda: str(app_config.LOG_DIR / "app.log"), "")
        )

        # GPU 摘要（gpu.detect 内部已逐项兜底，这里再包一层防止导入/探测异常）
        data["gpu"] = str(_safe(_gpu_summary, "") or "")
        data["audio_capture"] = _safe(_audio_capture_summary, {})

        # 模型目录所在磁盘剩余空间
        disk = _safe(_disk_usage_for_models, None)
        if isinstance(disk, (tuple, list)) and len(disk) == 2:
            free_bytes, total_bytes = int(disk[0]), int(disk[1])
            data["models_disk_free_bytes"] = free_bytes
            data["models_disk_free_gb"] = round(free_bytes / (1024**3), 2)
            data["models_disk_total_bytes"] = total_bytes
            data["models_disk_total_gb"] = round(total_bytes / (1024**3), 2)
        else:
            data["models_disk_free_bytes"] = None
            data["models_disk_free_gb"] = None
            data["models_disk_total_bytes"] = None
            data["models_disk_total_gb"] = None

        # 最近日志尾部中的 ERROR 行数（只给计数，不把日志正文塞进 JSON）
        log_tail = _safe(lambda: tail_log(None, _RECENT_ERROR_TAIL_LINES), "") or ""
        data["recent_errors"] = _count_error_lines(log_tail)
        data["recent_errors_tail_lines"] = _RECENT_ERROR_TAIL_LINES
        return data
    except Exception:  # noqa: BLE001 - 理论上到不了；最后一道保险
        return {
            "version": str(_safe(lambda: app_config.VERSION, "")),
            "app_name": str(_safe(lambda: app_config.APP_NAME, "")),
            "recent_errors": 0,
        }


# --------------------------------------------------------------------------
# 文本报告
# --------------------------------------------------------------------------
def format_diagnostics(data: dict | None = None) -> str:
    """把 :func:`collect_diagnostics` 的结果格式化成人类可读的中文文本报告。"""
    if data is None:
        data = collect_diagnostics()
    if not isinstance(data, dict):
        data = {}
    try:
        lines: list[str] = []
        add = lines.append
        add("同传小译 SimulTranslate 诊断报告")
        add("=" * 40)
        add("")
        add("[基本信息]")
        add(f"生成时间: {_as_text(data.get('generated_at'))}")
        add(f"应用版本: {_as_text(data.get('version'))}")
        add(f"应用名称: {_as_text(data.get('app_name'))}")
        add(f"运行平台: {_as_text(data.get('platform'))}")
        add(f"Python: {_as_text(data.get('python'))}")
        add(f"打包运行 (frozen): {_as_text(data.get('frozen'))}")
        qt = data.get("qt")
        add(f"Qt (PySide6): {_as_text(qt) if qt else '未安装 / 不可用'}")
        gpu = data.get("gpu")
        add(f"GPU: {_as_text(gpu) if gpu else '（未检测到或不可用）'}")
        add("")

        add("[模型与目录]")
        models = data.get("models")
        add("模型状态:")
        if isinstance(models, dict) and models:
            for key, value in models.items():
                state = "就绪" if value is True else ("缺失" if value is False else _as_text(value))
                add(f"  - {key}: {state}")
        else:
            add(f"  {_as_text(models, '（无数据）')}")
        add(f"模型目录: {_as_text(data.get('models_dir'))}")
        add(f"配置目录: {_as_text(data.get('config_dir'))}")
        if data.get("log_file"):
            add(f"日志文件: {_as_text(data.get('log_file'))}")
        free_bytes = data.get("models_disk_free_bytes")
        free_gb = data.get("models_disk_free_gb")
        total_gb = data.get("models_disk_total_gb")
        if isinstance(free_bytes, (int, float)) and not isinstance(free_bytes, bool):
            disk_line = f"模型目录所在磁盘剩余: {_as_text(free_gb)} GB（{int(free_bytes)} 字节）"
            if isinstance(total_gb, (int, float)) and not isinstance(total_gb, bool):
                disk_line += f" / 共 {_as_text(total_gb)} GB"
            add(disk_line)
        else:
            add("模型目录所在磁盘剩余: （无法获取）")
        add("")

        add("[最近日志]")
        tail_lines = data.get("recent_errors_tail_lines", _RECENT_ERROR_TAIL_LINES)
        add(f"最近 {_as_text(tail_lines)} 行日志中 ERROR 行数: {_as_text(data.get('recent_errors'), '0')}")
        add("")
        add("说明: 本报告不包含字幕/转写内容、音频设备 ID、API 密钥或完整配置文件；")
        add("      路径中的 Windows 用户名已用 *** 遮蔽。app.log.tail.txt 为日志原文尾部。")
        return "\n".join(lines) + "\n"
    except Exception as exc:  # noqa: BLE001 - 格式化失败时至少给出最小报告
        try:
            version = _as_text(data.get("version")) if isinstance(data, dict) else "（未知）"
        except Exception:  # noqa: BLE001
            version = "（未知）"
        return f"同传小译 SimulTranslate 诊断报告\n应用版本: {version}\n（报告格式化失败：{exc}）\n"


# --------------------------------------------------------------------------
# 导出 zip
# --------------------------------------------------------------------------
def write_diagnostics_zip(
    dest: str | os.PathLike[str] | None = None, *, log_lines: int = 200
) -> Path:
    """把诊断信息写入 zip 并返回 zip 路径。

    - ``dest`` 为 None / 空串：写到系统临时目录
      ``%TEMP%/SimulTranslate-diagnostics-YYYYmmdd-HHMMSS.zip``；
    - 否则写到 ``dest``（自动创建父目录）。

    zip 内固定三个文件（UTF-8）::

        diagnostics.txt      format_diagnostics() 生成的文本报告
        diagnostics.json     collect_diagnostics() 的 JSON
        app.log.tail.txt     日志最后 log_lines 行（默认 200）

    收集/格式化/读日志各环节单独兜底，不会因为它们失败而中断导出；只有最终
    写 zip 本身失败（目标不可写等）才会抛异常。
    """
    if dest is None or (isinstance(dest, str) and not dest.strip()):
        target = Path(tempfile.gettempdir()) / (
            f"SimulTranslate-diagnostics-{datetime.now():%Y%m%d-%H%M%S}.zip"
        )
    else:
        target = Path(dest).expanduser()
    try:
        limit = max(0, int(log_lines))
    except Exception:  # noqa: BLE001
        limit = 200

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - 失败时让下面的 zip 写入暴露真实错误
        pass

    data = _safe(collect_diagnostics, {})
    if not isinstance(data, dict):
        data = {}

    log_tail = _safe(lambda: tail_log(None, limit), "")
    if not isinstance(log_tail, str):
        log_tail = ""

    report = _safe(lambda: format_diagnostics(data), "")
    if not report:
        report = "同传小译 SimulTranslate 诊断报告\n应用版本: %s\n" % _as_text(
            data.get("version")
        )

    try:
        json_text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    except Exception:  # noqa: BLE001
        json_text = "{}"

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostics.txt", report.encode("utf-8"))
        zf.writestr("app.log.tail.txt", log_tail.encode("utf-8"))
        zf.writestr("diagnostics.json", json_text.encode("utf-8"))
    return target
