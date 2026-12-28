# 更新日志

本文件记录 Codex Key Manager 的主要版本变更。

## [2.5.2] - 2026-12-28

### 修复
- **空模型目录导致 Codex 拒绝启动**：`apply_integration()` 在模型目录为空时移除 `model_catalog_json`（不再指向空目录），避免 Codex 0.180+ 启动报 `model_catalog_json ... must contain at least one model`；`api_delete_provider()` 删除提供方后同步重新生成目录并清理该键。
- **桌面端推理档位设置写入新版 SQLite 状态**：桌面端 26.1218+ 已把 global state 迁到 `.codex-global-state.sqlite`（`settings` 表 `scope=atom`）。`write_desktop_whitelist()` 与 `desktop_whitelist_from_state()` 改为读写 SQLite，并保留 `.codex-global-state.json` 兼容；恢复账号登录时同时清理 SQLite 与 JSON 中的档位 atom。
- **损坏态恢复账号登录优先保留其它配置**：`config.toml` 损坏时先隔离损坏文件，有有效历史备份则优先从中恢复，再移除第三方提供方与模型覆盖项（保留 `plugins`、`mcp_servers`、`marketplaces`、`desktop` 等）；无有效备份时才重建空配置。

### 新增
- 回归测试：空模型目录保护、删除最后一个提供方后配置仍合法、SQLite atom 档位写入/读取/清理。

## [2.5.1] - 2026-12-27

### 修复
- 补齐 `model_catalog.json` 缺少 `shell_type` 等必填字段导致 Codex 启动被拒绝的问题（公开版 `bundled_models.json` 为空占位时使用内置默认值）。

## [2.5] - 2026-12-27

### 新增
- **损坏配置检测与一键修复**：`load_config_model()` 自动识别 `config.toml` 中的 NUL（`0x00`）空字节与 TOML 语法损坏；状态接口新增 `configCorrupted`、`configHasNul`、`validBackupName` 字段。
- **修复接口与界面入口**：新增 `POST /api/repair-config` 接口，并在前端错误横幅中提供 **“一键从最新有效备份修复”** 与 **“清空并重建干净配置”** 按钮。
- **自动化测试覆盖**：`test_generic.py` 新增新版 Codex TOML 兼容（UTF-8 BOM、CRLF、`[[skills.config]]`、含中括号路径表头）、3123 字节 NUL 空字节损坏备份恢复、无备份重建以及损坏态恢复账号登录测试用例。

### 修复
- **防空字节落盘与写入校验**：`atomic_write()` 拒绝写入包含 `\x00` 的内容，并在 `os.replace()` 前增加 `flush()` 与 `os.fsync()` 刷盘；补齐清除 inline Key 与 `auto_heal()` 写入前的 `tomllib` 校验。
- **损坏备份隔离**：`backup_file()` 在备份 `config.toml` 时自动校验内容，已损坏文件单独存为 `.corrupt.bak`（最多保留 20 份），不再覆盖或污染正常历史备份（`.bak`）。
- **损坏态恢复账号登录**：`api_restore_account()` 在 `config.toml` 损坏时不再报错中断，改为先隔离损坏文件并重置为干净配置，确保能正常恢复 ChatGPT 账号登录状态。
- **新版 Codex TOML 语法兼容**：重写表头解析逻辑（`_parse_section_header` / `_iter_line_headers`），支持 `[[...]]` 数组表头、含中括号的引号路径表头并跳过多行字符串内部；`read_text_keep()` 自动剥离 UTF-8 BOM；`append_provider_block()` 统一沿用原文件换行符。

## [2.4] - 2026-12-22

### 新增
- 首个公开开源版本发布，支持管理多个 API 提供方与多组 API Key（脱敏显示、不提供明文读取接口）。
- 支持一键导入提供方、默认模型、推理强度、上下文窗口、自动压缩阈值、模型元数据目录（`models-catalog.json`）与桌面端推理档位白名单。
- 支持配置自动备份、恢复 ChatGPT 账号登录状态、`start.bat` 启动脚本及 PyInstaller 单文件打包配置。
