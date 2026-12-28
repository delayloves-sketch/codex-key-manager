# Codex Key Manager

一个面向 Windows 的本地桌面工具（当前版本：`v2.5.2`），用于管理 Codex 的多组 API Key、切换 API 提供方，并为兼容 OpenAI Responses 协议的第三方 API 生成 Codex 模型目录。

> 本项目是非官方社区工具，与 OpenAI、蚂蚁数科及其他 API 提供方没有隶属或背书关系。
> 详细变更记录见 [更新日志（CHANGELOG.md）](CHANGELOG.md)。

## 功能

- 管理多个 API 提供方及其 API Key
- 在 Codex 配置中切换当前提供方和模型
- 调整推理强度、上下文窗口及自动压缩阈值
- 从兼容的模型接口拉取模型列表并生成 Codex 模型目录
- 自动备份配置，并支持一键恢复为 ChatGPT 账号登录状态
- **损坏配置自动检测与一键修复**：识别 Windows 版 Codex / ChatGPT 更新或异常退出导致的 `config.toml` 空字节（NUL）或 TOML 语法损坏，支持一键从最近有效历史备份恢复或隔离损坏文件重建干净配置；损坏状态下仍可恢复账号登录
- **更稳妥的配置写入与新版 TOML 兼容**：写入前拒绝空字节并执行 `fsync` 刷盘与 `tomllib` 校验；兼容 `[[...]]` 数组表头、含中括号的引号路径表头、UTF-8 BOM 与统一换行符
- **兼容新版 Codex（0.180+）**：模型目录为空时自动移除 `model_catalog_json`，避免空目录导致 Codex 拒绝启动；桌面端推理档位写入新版 `.codex-global-state.sqlite`，并兼容旧版 `.codex-global-state.json`
- 本地运行，不提供云端账号、遥测或远程 Key 存储

## 快速开始

需要 Python 3.11 或更高版本。程序运行时只使用 Python 标准库。

安装 Python 后，可以直接双击 `start.bat`，或在终端执行：

```powershell
python app.py
```

默认会启动本地服务并打开桌面应用窗口。也可以只启动服务：

```powershell
python app.py --no-browser --port 8777
```

公开版程序默认将本地数据保存在 `%LOCALAPPDATA%\CodexKeyManager-Public`，与原软件的 `CodexKeyManager` 数据目录隔离。这些数据包含新增的 API Key 和 Codex 配置备份，不应提交到 Git。

## 使用流程

1. 启动程序，确认检测到的 Codex 配置目录正确。
2. 在“添加提供方”中选择平台预设，或填写兼容接口的 Base URL、模型和 API Key。
3. 添加后选择“设为 Codex 默认”或“一键导入到 Codex”。
4. 按需调整推理强度、上下文窗口和自动压缩阈值。
5. 完全退出并重新打开 Codex，使配置生效。

修改配置前，程序会在本地数据目录的 `backups/` 中创建备份（正常配置保存为 `config.toml-*.bak`，已损坏的配置会单独隔离保存为 `config.toml-*.corrupt.bak`，不会覆盖正常历史备份）。需要回到账号登录状态时，可使用界面中的“恢复账号登录”功能。

## 故障排查：Codex 提示“无法加载 ChatGPT 配置”

如果更新 Windows 版 Codex / ChatGPT 后启动报错：

```text
C:\Users\<用户名>\.codex\config.toml:1:xxxx
key with no value, expected '='
```

通常是因为 `config.toml` 被写坏成了全 `0x00`（NUL）空字节。处理方式：

1. 启动本工具，顶部红色告警栏会自动提示检测到 NUL 空字节损坏。
2. 点击 **“一键从最新有效备份修复”**（若没有历史备份，则点击 **“一键隔离损坏文件并重建配置”**）。程序会自动将原损坏文件保留到 `backups/` 目录，已保存的 Key 不会丢失。
3. 回到 Codex 报错弹窗点击 **“重试”**，或彻底退出托盘后重新打开 Codex 即可恢复正常。

## 构建

构建 Windows 单文件程序需要 PyInstaller：

```powershell
python -m pip install pyinstaller
pyinstaller --clean --noconfirm CodexKeyManager-AntMaaS.spec
```

构建产物位于 `dist/`，该目录及 `.exe` 文件已被 `.gitignore` 排除。发布二进制文件时建议使用 GitHub Releases，并附带版本号和校验值。

## 模型目录

仓库中的 `bundled_models.json` 是一个空的安全占位文件，不包含第三方模型目录或系统提示。程序缺少该数据时会使用内置的通用模板。

如果你有权使用本机 Codex 的模型元数据，可以在本地自行生成同结构文件用于构建，但不要提交来源或授权不明确的数据。

## 测试

```powershell
python test_generic.py
```

测试使用假 API Key 和临时目录，不会读取真实的 Codex 凭证，覆盖提供方管理、一键导入、恢复账号登录、新版 TOML 兼容（UTF-8 BOM / CRLF / `[[...]]` / 含中括号路径表头）、`config.toml` NUL 空字节损坏修复、空模型目录保护以及 SQLite 推理档位 atom 读写与清理等场景。测试产生的 `testrun_generic/` 已被忽略。

## 安全说明

- 不要把 `vault.json`、`settings.json`、`auth.json`、`config.toml` 或备份目录提交到仓库。
- 不要将真实 API Key 写入源码、测试或日志。
- 已保存的 Key 只显示固定掩码，不提供“显示”“复制”或明文读取接口。
- 公开版把新增 Key 保存在本机 `%LOCALAPPDATA%\CodexKeyManager-Public\vault.json`，当前未使用 Windows 凭据管理器加密；请保护好 Windows 账户和该目录的访问权限。
- 使用第三方 API 时，请确认对应服务的协议、数据处理方式和所在地区要求。

## 许可证

本项目采用 GNU General Public License v3.0，仅限第 3 版（SPDX：`GPL-3.0-only`）。详见 [LICENSE](LICENSE)。
