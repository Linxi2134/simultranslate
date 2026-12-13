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
tools/          模型下载、演示音频/窗口、性能对比
tests/          模块自测、端到端、冒烟、性能基准
docs/           架构、性能、翻译踩坑
```

## 提交前

```bat
.venv\Scripts\python.exe -X utf8 -m compileall app tools tests
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_segmenter
.venv\Scripts\python.exe -X utf8 tests\test_ocr.py
.venv\Scripts\python.exe -X utf8 tests\test_mt_fast.py
.venv\Scripts\python.exe -X utf8 tests\test_e2e.py
```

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
