# 贡献指南

欢迎提 Issue / PR。这个项目是 Windows 本地实时翻译工具，代码以 Python 3.12 + PySide6 为主。

## 开发环境

```bat
git clone https://github.com/Linxi2134/simultranslate.git
cd simultranslate
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe tools\fetch_models.py --all
.venv\Scripts\python.exe -X utf8 -m app.main
```

模型默认下载到 `%LOCALAPPDATA%\SimulTranslate\models`（必须是 ASCII 路径），
可用 `SIMULTRANS_MODELS` 指向其它目录。

## 目录

```
app/engine/     ASR、MT、OCR、TTS、音频、流水线
app/controllers/Qt 控制器（把引擎回调转成信号）
app/ui/         主窗口、字幕窗、屏幕面板、框选、热键、主题
tools/          模型下载、演示音频/窗口、性能对比、release.py 发布脚本
tests/          模块自测（unittest）、端到端、离屏 UI 冒烟、性能基准
docs/           架构、性能、翻译踩坑、术语表示例、README 截图
```

## 提交前

```bat
.venv\Scripts\python.exe -X utf8 -m compileall app tools tests
.venv\Scripts\ruff.exe check app tools tests
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_segmenter tests.test_update tests.test_session_store
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_window_capture tests.test_live_silence
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_glossary tests.test_punctuation tests.test_ocr_lang
.venv\Scripts\python.exe -X utf8 tests\test_ocr.py
.venv\Scripts\python.exe -X utf8 tests\test_mt_fast.py
.venv\Scripts\python.exe -X utf8 tests\test_e2e.py
```

没有 GPU / 模型也能跑的一组（CI 的 `test` job 就是这些，只装 numpy）：`tests.test_segmenter`、`tests.test_mt_bili`（本地假接口）、`tests.test_update`（含更新通道 / 更新日志 52 项）、`tests.test_echo`、`tests.test_model_cache`、`tests.test_model_download`、`tests.test_session_store`、`tests.test_glossary`、`tests.test_punctuation`、`tests.test_window_capture`、`tests.test_window_audio`（窗口声音，36 项）、`tests.test_live_silence`（35 项）、`tests.test_audio`、`tests.test_single_instance`、`tests.test_diagnostics`、`tests.test_ocr_lang`、`tests.test_theme_palettes`（14 套主题对比度）、`tests.test_i18n`（451 条静态翻译，Qt 部分自动 skip）。PySide6 相关的用例在缺少 Qt 时自动 skip；`tests.test_first_run`、`tests.test_splash` 需要 Qt（在 `ui-smoke` job 里跑）。

CI（`.github/workflows/ci.yml`）包含三个 job：`lint`（ruff）、`test`（纯 numpy 单测）、`ui-smoke`（离屏 UI 冒烟）。本地预提交可用 `pip install pre-commit && pre-commit install`，配置见 `.pre-commit-config.yaml`。

涉及界面改动时再跑 `tests\smoke_ui.py` 并更新 `docs/img` 截图。README 截图用下面的命令生成（不要手工截图）：设备名、显卡型号和带用户名的路径会被换成通用文案，也不抓真实桌面。

```bat
.venv\Scripts\python.exe -X utf8 tests\smoke_ui.py --no-hotkeys --docs --theme light --shots docs\shots\light
.venv\Scripts\python.exe -X utf8 tests\smoke_ui.py --no-hotkeys --docs --theme dark  --shots docs\shots\dark
```

## 约定

- 注释和文档用中文；变量/函数名用英文。
- 引擎层不直接依赖 Qt；Qt 只在 `app/ui`、`app/controllers` 出现。
- 模型路径保持 ASCII；不要提交模型、`.venv`、日志、截图临时文件。
- 新增第三方模型/库时，同步更新 `THIRD_PARTY_NOTICES.md`（尤其是许可证）。
- 不要提交任何密钥、Token、个人路径或真实会议录音。
- 每次推送都要递增版本号：`app/config.py` 的 `VERSION` 补丁位加一（1.7.4 → 1.7.5；确需升次版本或主版本时再单独决定），README 里的 `SimulTranslate-vX.Y.Z-win64.zip` 同步改掉，提交信息带版本号，并打同名的 `vX.Y.Z` 附注标签一起推送。
- 变更记录写在 `CHANGELOG.md`；发布流程见下节；安全相关问题请走私密渠道（`SECURITY.md`），不要公开 Issue 贴可利用细节。

## 发布流程（v1.9.0 起）

1. 更新 `app/config.py` 的 `VERSION`、`README.md` 的 zip 文件名与 `CHANGELOG.md` 对应小节，提交并推送；打附注标签 `vX.Y.Z` 一起推送。
2. 在仓库根目录构建并打包：

   ```bat
   .venv\Scripts\python.exe -X utf8 tools\release.py --skip-build --no-publish   :: 只打包 + 算 sha256
   .venv\Scripts\python.exe -X utf8 tools\release.py                            :: 构建 → 打包 → 发布
   ```

   脚本会调用 PyInstaller（`SimulTranslate.spec`），把 `dist\SimulTranslate\` 打成 **正斜杠** 条目、顶层目录为 `SimulTranslate/` 的 `dist\SimulTranslate-vX.Y.Z-win64.zip`，并写出同名 `.sha256`；加 `--no-publish` 只打包不发布，`--dry-run` 只打印计划；不加 `--no-publish` 时用 `gh` 创建 / 更新 GitHub Release 并上传 zip 与 `.sha256`（要求标签已推送、`gh auth login` 已完成）。
3. `SimulTranslate-vX.Y.Z-win64.zip.sha256` 会作为 Release 资产一起上传；客户端 `app/update.py` 发现同名 `.sha256` 资产时，下载后先核对 SHA256 再解压安装（没有该资产时保持旧行为）。发布说明建议同时写出 SHA256。
4. **安装包**：先构建好 `dist\SimulTranslate`，再 `.venv\Scripts\python.exe -X utf8 tools\build_installer.py`（需 Inno Setup 6.3+/7.x，自动查找 `%LOCALAPPDATA%\Programs\Inno\ISCC.exe`，也可 `--iscc PATH`）→ `dist\SimulTranslate-vX.Y.Z-setup.exe` + `.sha256`；用 `gh release upload vX.Y.Z <setup.exe> <setup.exe.sha256>` 附到同一个 Release。（CI 的 `workflow_dispatch` 打包 job 会构建安装包作为 artifact，不上传 Release。）
5. **可选代码签名**：设置环境变量 `SIMUL_SIGN_PFX`（.pfx 证书路径）、`SIMUL_SIGN_PASSWORD`；可选 `SIMUL_SIGNTOOL`（signtool.exe 路径，默认从 PATH 找）、`SIMUL_SIGN_TS`（时间戳 URL）。`release.py` 会在打包前签 `SimulTranslate.exe`，`build_installer.py` 会在生成后签 setup.exe；未配置证书时跳过并提示（当前官方构建未签名）。签名会改变 zip/sha256，请在签名后再上传。
6. 发布后可用 `tests\test_update.py` 或 `app.update.check_for_update(current_version="上一个版本", use_cache=False)` 验证更新通道能拿到新版本与 sha256；`channel="beta"` 应能拿到预发布版本（如有）；CI 的 main 分支与标签都应通过。

### 更新日志与主题约定
- 每次版本变化后，客户端首次启动会读 `CHANGELOG.md` 或自动更新记录的 Release 说明，弹「更新内容」；**务必为新版本写 `## [X.Y.Z]` 小节**（`release.py` 默认也用它当 Release 说明）。
- 新主题加在 `app/ui/theme.py` 的 `THEME_CHOICES`，配色与对比度记录到 `docs/theme-gallery.md`，并同步 `app/config.py` 的 `ALLOWED_THEMES`（配置校验白名单）。`tests.test_theme_palettes` 会检查对比度与字段完整性。
- 英文界面的静态文案在 `app/i18n.py` 的 `EN_MESSAGES`；新增可见静态文案时顺手补一条英文（否则回退中文），`tests.test_i18n` 会检查表的基本质量。
