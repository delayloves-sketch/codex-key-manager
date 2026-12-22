# Codex Key Manager

一个面向 Windows 的本地桌面工具，用于管理 Codex 的多组 API Key、切换 API 提供方，并为兼容 OpenAI Responses 协议的第三方 API 生成 Codex 模型目录。

> 本项目是非官方社区工具，与 OpenAI、蚂蚁数科及其他 API 提供方没有隶属或背书关系。

## 功能

- 管理多个 API 提供方及其 API Key
- 在 Codex 配置中切换当前提供方和模型
- 调整推理强度、上下文窗口及自动压缩阈值
- 从兼容的模型接口拉取模型列表并生成 Codex 模型目录
- 备份配置，并支持恢复为账号登录状态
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

修改配置前，程序会在本地数据目录的 `backups/` 中创建备份。需要回到账号登录状态时，可使用界面中的恢复功能。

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

测试使用假 API Key 和临时目录，不会读取真实的 Codex 凭据。测试产生的 `testrun_generic/` 已被忽略。

## 安全说明

- 不要把 `vault.json`、`settings.json`、`auth.json`、`config.toml` 或备份目录提交到仓库。
- 不要将真实 API Key 写入源码、测试或日志。
- 已保存的 Key 只显示固定掩码，不提供“显示”“复制”或明文读取接口。
- 公开版把新增 Key 保存在本机 `%LOCALAPPDATA%\CodexKeyManager-Public\vault.json`，当前未使用 Windows 凭据管理器加密；请保护好 Windows 账户和该目录的访问权限。
- 使用第三方 API 时，请确认对应服务的协议、数据处理方式和所在地区要求。

## 许可证

本项目采用 GNU General Public License v3.0，仅限第 3 版（SPDX：`GPL-3.0-only`）。详见 [LICENSE](LICENSE)。
