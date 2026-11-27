"""GPU 能力探测。

- NVIDIA：CTranslate2 支持 CUDA（翻译），sherpa-onnx 支持 CUDA（识别/合成）。
- AMD / Intel：CTranslate2、sherpa-onnx 均不支持；ONNX Runtime 的 DirectML
  后端可用于 OCR（实测 RX 7650 GRE 上 PP-OCRv4 从 ~187ms 降到 ~51ms）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os

log = logging.getLogger(__name__)

_cache: dict | None = None


def _gpu_names() -> list[str]:
    names: list[str] = []
    try:
        user32 = ctypes.windll.user32
        DISPLAY_DEVICEW = type(
            "DISPLAY_DEVICE",
            (ctypes.Structure,),
            {
                "_fields_": [
                    ("cb", wt.DWORD),
                    ("DeviceName", wt.WCHAR * 32),
                    ("DeviceString", wt.WCHAR * 128),
                    ("StateFlags", wt.DWORD),
                    ("DeviceID", wt.WCHAR * 128),
                    ("DeviceKey", wt.WCHAR * 128),
                ]
            },
        )
        d = DISPLAY_DEVICEW()
        d.cb = ctypes.sizeof(d)
        i = 0
        while user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            s = str(d.DeviceString)
            if s and s not in names and "Microsoft Basic" not in s:
                names.append(s)
            i += 1
    except Exception:  # noqa: BLE001
        pass
    return names


def detect(force: bool = False) -> dict:
    """返回 {dml, cuda, cuda_devices, ort_providers, gpu_names, summary}。"""
    global _cache
    if _cache is not None and not force:
        return _cache
    providers: list[str] = []
    try:
        import onnxruntime as ort

        providers = list(ort.get_available_providers())
    except Exception:  # noqa: BLE001
        pass
    cuda_devices = 0
    try:
        import ctranslate2

        cuda_devices = int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001
        cuda_devices = 0
    names = _gpu_names()
    dml = "DmlExecutionProvider" in providers
    cuda = cuda_devices > 0 and "CUDAExecutionProvider" in providers
    parts = []
    if names:
        parts.append("GPU: " + ", ".join(names))
    if cuda:
        parts.append(f"CUDA 可用（{cuda_devices} 卡）")
    elif dml:
        parts.append("DirectML 可用（OCR 加速）")
    else:
        parts.append("未检测到可用 GPU 加速")
    _cache = {
        "dml": dml,
        "cuda": cuda,
        "cuda_devices": cuda_devices,
        "ort_providers": providers,
        "gpu_names": names,
        "summary": "；".join(parts),
    }
    return _cache


def dml_enabled() -> bool:
    """DirectML 是否可用于 OCR（可用 SIMULTRANS_GPU=0 关闭）。"""
    if os.environ.get("SIMULTRANS_GPU", "1") in ("0", "false", "False"):
        return False
    return detect().get("dml", False)


def cuda_enabled() -> bool:
    if os.environ.get("SIMULTRANS_GPU", "1") in ("0", "false", "False"):
        return False
    return detect().get("cuda", False)


def summary() -> str:
    return detect().get("summary", "")
