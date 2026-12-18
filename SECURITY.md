# 安全策略（SECURITY）

同传小译 / SimulTranslate 是一个**本地运行**的 Windows 桌面应用：语音识别、翻译、OCR 与 TTS
均在本机执行（可选的 B 站在线引擎除外，由用户主动选择开启）。除检查更新与用户主动下载模型外，
程序不主动访问网络，不收集遥测数据，不上传字幕、音频或屏幕内容。日志与诊断包仅保存在本机，
诊断包在导出前会对路径中的用户名等敏感信息做脱敏处理。

## 支持的版本

只对**最新发布的次版本**提供安全修复；旧版本请先升级再验证问题是否仍然存在。

| 版本 | 是否支持 |
| --- | --- |
| 1.12.x（当前版本） | ✅ 支持 |
| ≤ 1.11.x | ❌ 不再支持（请先升级） |

## 私下报告漏洞

请**不要**在公开 Issue 中披露漏洞细节或利用代码。请通过 GitHub Security Advisories 私密报告：

- <https://github.com/Linxi2134/simultranslate/security/advisories/new>

报告时请尽量附上：受影响的版本（应用「设置 → 关于/更新」或日志开头可见）、Windows 版本、
复现步骤、影响评估，以及可选的最小复现或日志片段（请先删除个人敏感信息）。

## 安全范围与已知设计

- **自动更新**：客户端只接受 `github.com` 等 GitHub 官方域名的 HTTPS 更新包地址，
  解压时拒绝 `..` 与绝对路径（防 zip slip）。发布方可选地附带 `<zip 文件名>.sha256`
  伴随资产：存在时客户端在下载后比对 SHA-256，不一致或校验文件不可读会删除已下载的包并报错；
  缺少 `.sha256` 资产时保持旧行为（不校验，仅为兼容旧发布）。
- **更新包完整性**：发布脚本 `tools/release.py` 会为每个 zip 生成 `.sha256`；
  官方 Release 应同时上传 zip 与 `.sha256` 两个资产。
- **增量补丁完整性**：`SimulTranslate-vX-from-vY-patch.zip` 同样附 `.sha256`，客户端用**补丁自己的**
  `.sha256` 校验（不会拿完整包哈希去校验补丁）。补丁先按 `patch-manifest.json` 校验 from/to 版本、
  文件路径安全、解压后文件集合与清单一致；清单 `deletions` 只能是相对路径。任一步失败即丢弃补丁并
  回退到完整包（同样做完整包 SHA-256 校验）；不会被利用来跳过完整包校验。补丁只从与完整包相同的
  GitHub 官方 HTTPS 资产地址下载。
- **更新通道**：`stable` 只接受正式 Release；`beta` 会额外接受预发布版本（版本仍按语义版本排序），
  两者缓存隔离。是否加入 beta 由用户在设置页自行选择，默认 `stable`。
- **代码签名**：`tools/release.py` / `tools/build_installer.py` 在提供 `SIMUL_SIGN_PFX` /
  `SIMUL_SIGN_PASSWORD`（以及可选 `SIMUL_SIGNTOOL`、`SIMUL_SIGN_TS`）时用 `signtool.exe` 做
  Authenticode 签名（sha256 + RFC 3161 时间戳）。**v1.10.0 起官方产物（exe 与 setup.exe）使用项目
  自签名证书 `CN=Linxi2134 SimulTranslate (self-signed)` 签名，不是受信任 CA 签发的证书**；
  Windows SmartScreen 仍可能提示未知发布者。公钥证书随 Release 上传为 `SimulTranslate-code-signing.cer`，
  愿意信任的用户可导入「受信任的根证书颁发机构」后用 `Get-AuthenticodeSignature` / `signtool verify`
  校验。**自签名只能证明与项目证书一致，不能证明发布者身份**；请仍以 GitHub Release 与 `.sha256` 为准。
  代码签名私钥 PFX 与口令只保存在本机 `%LOCALAPPDATA%\SimulTranslate-signing\`，不进仓库/Release。
  没有签名私钥/证书时不会伪造签名（未配置环境变量则跳过签名并在日志提示）。
- **窗口声音采集**：`proc-tap` 通过 WASAPI 进程回环只采集所选窗口进程的音频（全在本机内存中处理），
  `pycaw` 仅读取音频会话信息用于在进程回环不可用时定位播放设备；两者都不联网。
- **Windows 实时字幕（v1.12.0，默认自动优先）**：语音识别由 Windows 11 自带的实时字幕完成（本机系统组件，
  不经过本应用网络）；本应用只用 `uiautomation`（UI Automation，本机进程间）读取 `LiveCaptionsDesktopWindow`
  的 `CaptionsTextBlock` 文本，并把实时字幕窗口临时最小化/`WS_EX_TOOLWINDOW` 隐藏，停止后恢复；不终止
  `LiveCaptions.exe`。实时字幕的文字会进入本应用正常的翻译链路（仅选择的在线翻译引擎会发送文本）。该模式不
  采集本应用的音频；`uiautomation` 仅在 Windows 安装（Apache-2.0，仅依赖 comtypes）。
- **诊断 / 更新日志状态**：`update_notes.json` 与 `update_notes` 只是版本号与公开的 Release 说明文本，不含敏感信息。
- **替换脚本**：更新时写入临时目录的 `.bat` 为纯 ASCII，路径经环境变量传递，避免命令注入；
  增量补丁的删除清单（UTF-8 文本、仅相对路径）经环境变量传入并在 robocopy 成功后逐条 `del`；
  清单路径由客户端校验（拒绝绝对路径 / `..` / 盘符等）；替换完成后自动清理。
- **模型下载**：只从内置清单中的官方/可信来源下载并校验；模型目录可由用户自行更改。
- **本地数据**：配置、会话历史、日志与诊断包存放于用户目录（`%APPDATA%` / `%LOCALAPPDATA%`），
  不会上传到任何服务器。第三方在线引擎（B 站 Index 接口）使用时会把你选中的文本/音频发送给该服务，
  这属于用户主动行为，其数据处理适用该服务的条款。
- **无遥测**：应用不包含埋点、崩溃上报或使用统计。

## 响应预期

这是个人维护的开源项目，响应为**尽力而为**、不设 SLA：通常在 7 天内确认收到报告，
30 天内给出修复或缓解方案；修复后会发布新版本并在 Release 说明中致谢（如你愿意）。

请勿进行拒绝服务、社工、钓鱼或针对第三方服务的大规模扫描测试；请仅在你自己控制的设备与账号上验证。
