#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Codex Key 管理器 · 蚂蚁数科 MaaS 支持版

一个本地小工具：管理多组 API Key，一键切换 Codex 正在调用的 Key；
针对蚂蚁数科 MaaS 做了完整适配：
  * 自动把平台模型元数据写入 Codex 的 models 目录（model_catalog_json），
    让 Codex 认识 deepseek-v4.1-flash-1214 等第三方模型，不再回退默认元数据；
  * 自动配置 Codex 桌面端推理强度白名单（新版桌面端写入 .codex-global-state.sqlite
    的 atom，旧版回退 .codex-global-state.json 的 electron-persisted-atom-state）；
  * 添加/切换模型前会向平台校验模型是否可用，避免 Key 写进去了却报 403。

用法:
    python app.py                 # 独立桌面窗口启动（默认 http://127.0.0.1:8777）
    python app.py --no-browser    # 只启动本地服务
    python app.py --port 9000
"""
import argparse
import copy
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_NAME = "CodexKeyManager"
VERSION = "2.5.2"
PUBLIC_DATA_APP_NAME = "CodexKeyManager-Public"

SECTION_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
INLINE_FIELD = "experimental_bearer_token"
MAX_BODY = 2 * 1024 * 1024

EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"]
# Codex 桌面端（app.asar）里的默认 enabled-reasoning-efforts
DEFAULT_DESKTOP_EFFORTS = ["low", "medium", "high", "xhigh", "ultra", "persistent"]
DEFAULT_LEVEL_DESC = {
    "none": "关闭思考，直接回答",
    "minimal": "尽可能少的思考，响应最快",
    "low": "响应更快，推理更轻，适合简单任务",
    "medium": "速度与推理深度均衡，适合日常任务",
    "high": "推理更深入，适合日常编码与分析",
    "xhigh": "更强的推理深度，适合复杂重构",
    "max": "最高推理深度，适合最难的问题",
    "ultra": "自动任务委派的超强推理",
    "persistent": "长任务持续推理",
}
RESERVED_PROVIDER_IDS = {"openai", "ollama", "lmstudio", "amazon-bedrock", "amazon-bedrock-runtime", "gcp"}

# 蚂蚁数科 MaaS 主要文本模型（元数据来自平台 /models 与实测）
ANT_BASE_HOST = "maas-api.antdigital.com"
ANT_MODELS = [
    {"id": "deepseek-v4.1-flash-1214", "name": "DeepSeek V4.1 Flash 1214", "ctx": 1000000,
     "levels": ["low", "medium", "high", "xhigh"], "default": "high",
     "desc": "DeepSeek V4.1 Flash（1214 版本），1M 上下文"},
    {"id": "deepseek-v4.1-flash-1017", "name": "DeepSeek V4.1 Flash 1017", "ctx": 1000000,
     "levels": ["low", "medium", "high", "xhigh"], "default": "high",
     "desc": "DeepSeek V4.1 Flash（1017 版本），1M 上下文"},
    {"id": "qwen4-max", "name": "Qwen4 Max", "ctx": 1000000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "通义千问 Qwen4 Max，1M 上下文"},
    {"id": "glm-5.4", "name": "GLM 5.4", "ctx": 1000000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "智谱 GLM 5.4，1M 上下文"},
    {"id": "kimi-k3.1-pro", "name": "Kimi K3.1 Pro", "ctx": 1000000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "月之暗面 Kimi K3.1 Pro，1M 上下文"},
    {"id": "minimax-m4", "name": "MiniMax M4", "ctx": 1000000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "MiniMax M4，1M 上下文"},
    {"id": "ling-3.2-flash", "name": "Ling 3.2 Flash", "ctx": 1000000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "Ling 3.2 Flash，1M 上下文"},
    {"id": "ling-3.1-flash", "name": "Ling 3.1 Flash", "ctx": 1000000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "Ling 3.1 Flash，1M 上下文"},
    {"id": "ling-3.2-air", "name": "Ling 3.2 Air", "ctx": 1024000,
     "levels": ["low", "medium", "high"], "default": "medium", "desc": "Ling 3.2 Air，约 1M 上下文"},
]
ANT_MODEL_MAP = {m["id"]: m for m in ANT_MODELS}

# 常见第三方 API 提供方的模型元数据提示（没有就按平台 /models 返回的 max_input_tokens 或默认 128K 处理）
GENERIC_MODEL_HINTS = {
    "deepseek-flash": {"name": "DeepSeek Flash", "ctx": 128000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "DeepSeek 对话/推理模型"},
    "deepseek-v4-pro": {"name": "DeepSeek V4 Pro", "ctx": 128000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "DeepSeek V4 Pro"},
    "deepseek-chat": {"name": "DeepSeek Chat", "ctx": 128000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "DeepSeek Chat"},
    "deepseek-reasoner": {"name": "DeepSeek Reasoner", "ctx": 128000, "levels": ["low", "medium", "high"], "default": "high", "desc": "DeepSeek Reasoner"},
    "kimi-k3.1-pro": {"name": "Kimi K3.1 Pro", "ctx": 256000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "Kimi K3.1 Pro"},
    "kimi-k2.7-code": {"name": "Kimi K2.7 Code", "ctx": 256000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "Kimi K2.7 Code"},
    "MiniMax-M4": {"name": "MiniMax M4", "ctx": 512000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "MiniMax M4"},
    "glm-5.4": {"name": "GLM 5.4", "ctx": 200000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "智谱 GLM 5.4"},
    "glm-5.2": {"name": "GLM 5.2", "ctx": 200000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "智谱 GLM 5.2"},
    "qwen4-max": {"name": "Qwen4 Max", "ctx": 1000000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "通义千问 Qwen4 Max"},
    "qwen3.6-plus": {"name": "Qwen3.6 Plus", "ctx": 128000, "levels": ["low", "medium", "high"], "default": "medium", "desc": "通义千问 Qwen3.6 Plus"},
}
_BUNDLED_CACHE = None


# ----------------------------------------------------------------------------
# 基础路径与文件操作
# ----------------------------------------------------------------------------
def app_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


APP_DIR = app_dir()
INDEX_PATH = APP_DIR / "static" / "index.html"


def log(msg):
    try:
        dd = data_dir()
        with open(dd / "app.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def data_dir():
    override = os.environ.get("CODEX_KEY_MANAGER_DATA")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / PUBLIC_DATA_APP_NAME
    return Path.home() / ".codex-key-manager-public"


def settings_path():
    return data_dir() / "settings.json"


def vault_path():
    return data_dir() / "vault.json"


def backup_dir():
    return data_dir() / "backups"


def catalog_path():
    return data_dir() / "models-catalog.json"


def load_settings():
    p = settings_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(settings):
    data_dir().mkdir(parents=True, exist_ok=True)
    atomic_write(settings_path(), json.dumps(settings, ensure_ascii=False, indent=2))


def codex_dir_info():
    settings = load_settings()
    saved = str(settings.get("codex_dir") or "").strip()
    if saved:
        return Path(os.path.expandvars(saved)).expanduser(), "manual"
    env = os.environ.get("CODEX_HOME")
    if env and str(env).strip():
        return Path(os.path.expandvars(str(env).strip())).expanduser(), "env"
    return Path.home() / ".codex", "default"


def codex_dir():
    return codex_dir_info()[0]


SOURCE_LABELS = {"manual": "手动指定", "env": "环境变量 CODEX_HOME", "default": "自动检测（用户目录）"}


def config_path():
    return codex_dir() / "config.toml"


def auth_path():
    return codex_dir() / "auth.json"


def global_state_path():
    return codex_dir() / ".codex-global-state.json"


def codex_dir_candidates():
    out, seen = [], set()

    def add(path, label):
        try:
            p = Path(path).expanduser()
            key = str(p).lower()
            if key in seen:
                return
            seen.add(key)
            out.append({"path": str(p), "label": label, "exists": p.is_dir(), "hasConfig": (p / "config.toml").is_file()})
        except Exception:
            pass

    add(Path.home() / ".codex", "用户目录默认位置")
    env = os.environ.get("CODEX_HOME")
    if env and env.strip():
        add(Path(env.strip()), "环境变量 CODEX_HOME")
    saved = str(load_settings().get("codex_dir") or "").strip()
    if saved:
        add(Path(saved), "当前手动指定")
    return out


def read_text_keep(p):
    try:
        with open(p, "r", encoding="utf-8", newline="") as f:
            text = f.read()
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
    except FileNotFoundError:
        return ""


def _validate_toml_text(text):
    if "\x00" in text:
        return False, None, "包含 NUL (0x00) 空字节"
    if not text.strip():
        return True, {}, None
    try:
        data = tomllib.loads(text)
    except Exception as exc:
        return False, None, str(exc)
    if not isinstance(data, dict):
        return False, None, "config.toml 内容不是有效的表结构"
    return True, data, None


def atomic_write(path, text):
    if "\x00" in text:
        raise RuntimeError("拒绝写入包含 NUL (0x00) 空字节的内容")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    # Windows 下目标文件可能被杀毒/索引/其他进程短暂占用，os.replace 偶发 WinError 5，重试一下
    last_exc = None
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.05 * (attempt + 1))
    try:
        os.unlink(tmp)
    except Exception:
        pass
    raise last_exc


def backup_file(path, label):
    path = Path(path)
    if not path.exists():
        return None
    bdir = backup_dir()
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    is_corrupt_cfg = False
    if label == "config.toml":
        try:
            raw = read_text_keep(path)
            ok, _, _ = _validate_toml_text(raw)
            is_corrupt_cfg = not ok
        except Exception:
            is_corrupt_cfg = True
    suffix = ".corrupt.bak" if is_corrupt_cfg else ".bak"
    dest = bdir / f"{label}-{stamp}{suffix}"
    i = 1
    while dest.exists():
        dest = bdir / f"{label}-{stamp}-{i}{suffix}"
        i += 1
    try:
        shutil.copy2(path, dest)
    except Exception as exc:
        log(f"backup failed: {exc}")
        return None
    try:
        olds = sorted(
            [x for x in bdir.iterdir()
             if x.is_file() and x.name.startswith(label + "-")
             and x.name.endswith(suffix)
             and (is_corrupt_cfg or not x.name.endswith(".corrupt.bak"))],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        limit = 20 if is_corrupt_cfg else 60
        for old in olds[limit:]:
            try:
                old.unlink()
            except Exception:
                pass
    except Exception:
        pass
    return dest


def find_latest_valid_config_backup():
    bdir = backup_dir()
    if not bdir.is_dir():
        return None
    cands = sorted(
        [x for x in bdir.iterdir()
         if x.is_file() and x.name.startswith("config.toml-")
         and x.name.endswith(".bak") and not x.name.endswith(".corrupt.bak")],
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    fallback_empty = None
    for cand in cands:
        try:
            raw = read_text_keep(cand)
        except Exception:
            continue
        ok, _, _ = _validate_toml_text(raw)
        if not ok:
            continue
        if raw.strip():
            return cand
        if fallback_empty is None:
            fallback_empty = cand
    return fallback_empty


def mask_key(key):
    key = str(key or "")
    if not key:
        return ""
    return "********"


def now_ms():
    return int(time.time() * 1000)


def _to_int(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    s = str(value).strip().replace(",", "").replace("_", "").replace(" ", "")
    if not s or not re.fullmatch(r"-?\d+", s):
        return None
    try:
        return int(s)
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Windows 环境变量 / auth.json
# ----------------------------------------------------------------------------
def get_user_env(name):
    name = str(name or "").strip()
    if not name:
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            val, _ = winreg.QueryValueEx(k, name)
            return str(val)
    except Exception:
        return os.environ.get(name, "")


def _broadcast_env_change():
    try:
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        res = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0,
                                                 ctypes.c_wchar_p("Environment"), SMTO_ABORTIFHUNG, 5000,
                                                 ctypes.byref(res))
    except Exception:
        pass


def set_user_env(name, value):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, str(value))
    os.environ[name] = str(value)
    _broadcast_env_change()


def remove_user_env(name):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass
    except Exception as exc:
        log(f"remove_user_env: {exc}")
    os.environ.pop(name, None)
    _broadcast_env_change()


def read_auth_json():
    p = auth_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_auth_json_key(key):
    p = auth_path()
    data = read_auth_json()
    data["OPENAI_API_KEY"] = str(key)
    backup_file(p, "auth.json")
    atomic_write(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


# ----------------------------------------------------------------------------
# vault（兼容旧版数据结构）
# ----------------------------------------------------------------------------
def load_vault():
    p = vault_path()
    if not p.exists():
        return {"keys": {}, "active": {}, "version": 1}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"keys": {}, "active": {}, "version": 1}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("keys"), dict):
        data["keys"] = {}
    if not isinstance(data.get("active"), dict):
        data["active"] = {}
    data.setdefault("version", 1)
    return data


def save_vault(vault):
    data_dir().mkdir(parents=True, exist_ok=True)
    atomic_write(vault_path(), json.dumps(vault, ensure_ascii=False, indent=2))


# ----------------------------------------------------------------------------
# config.toml 文本操作
# ----------------------------------------------------------------------------
def _newline_of(text):
    return "\r\n" if "\r\n" in text else "\n"


def _join(lines, nl, trailing):
    out = nl.join(lines)
    if trailing:
        out += nl
    return out


def _parse_section_header(line):
    """解析 TOML 表头（支持 [a.b]、[[a.b]] 以及带引号/中括号的路径键名）。"""
    s = line.strip()
    if not s or not s.startswith("["):
        return None
    is_array = s.startswith("[[")
    idx = 2 if is_array else 1
    in_quote = None
    escaped = False
    n = len(s)
    close_pos = -1
    while idx < n:
        ch = s[idx]
        if in_quote:
            if escaped:
                escaped = False
            elif ch == "\\" and in_quote == '"':
                escaped = True
            elif ch == in_quote:
                in_quote = None
            idx += 1
            continue
        if ch in ('"', "'"):
            in_quote = ch
            idx += 1
            continue
        if is_array:
            if ch == "]" and idx + 1 < n and s[idx + 1] == "]":
                close_pos = idx
                rest = s[idx + 2:].strip()
                if rest and not rest.startswith("#"):
                    return None
                break
        else:
            if ch == "]":
                close_pos = idx
                rest = s[idx + 1:].strip()
                if rest and not rest.startswith("#"):
                    return None
                break
        idx += 1
    if close_pos < 0:
        return None
    inner = s[2 if is_array else 1:close_pos].strip()
    return inner if inner else None


def _iter_line_headers(lines):
    """逐行产出 (line_index, header_inner_or_None)，跳过多行字符串内部。"""
    ml_delim = None
    for i, line in enumerate(lines):
        if ml_delim is None:
            header = _parse_section_header(line)
            yield i, header
            if header is not None:
                continue
        else:
            yield i, None
        # 跟踪多行基础/字面量字符串（""" 或 '''）
        j = 0
        n = len(line)
        in_single = None
        while j < n:
            if ml_delim is not None:
                if ml_delim == '"""' and line[j] == "\\":
                    j += 2
                    continue
                if line.startswith(ml_delim, j):
                    ml_delim = None
                    j += 3
                    continue
                j += 1
                continue
            ch = line[j]
            if in_single is not None:
                if in_single == '"' and ch == "\\":
                    j += 2
                    continue
                if ch == in_single:
                    in_single = None
                j += 1
                continue
            if ch == "#":
                break
            if line.startswith('"""', j):
                ml_delim = '"""'
                j += 3
                continue
            if line.startswith("'''", j):
                ml_delim = "'''"
                j += 3
                continue
            if ch in ('"', "'"):
                in_single = ch
            j += 1


def _norm_section(inner):
    return str(inner).replace('"', "").replace("'", "").strip()


def _section_segments(inner):
    s = str(inner or "").strip()
    segs = []
    buf = []
    in_quote = None
    escaped = False
    for ch in s:
        if in_quote:
            if escaped:
                buf.append(ch)
                escaped = False
            elif ch == "\\" and in_quote == '"':
                escaped = True
            elif ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
            continue
        if ch in ('"', "'"):
            in_quote = ch
            continue
        if ch == ".":
            part = "".join(buf).strip()
            if part:
                segs.append(part)
            buf = []
            continue
        buf.append(ch)
    part = "".join(buf).strip()
    if part:
        segs.append(part)
    return segs


def _section_is_provider(inner, pid):
    return _section_segments(inner) == ["model_providers", pid]


def _provider_bounds(lines, pid):
    headers = list(_iter_line_headers(lines))
    start = -1
    for i, inner in headers:
        if inner is not None and _section_is_provider(inner, pid):
            start = i
            break
    if start < 0:
        return None
    end = len(lines)
    for j, inner in headers[start + 1:]:
        if inner is not None:
            end = j
            break
    return start, end


def _top_bounds(lines):
    for i, inner in _iter_line_headers(lines):
        if inner is not None:
            return i
    return len(lines)


def set_top_level_value(text, key, value):
    nl = _newline_of(text)
    trailing = text.endswith("\n") or text.endswith("\r")
    lines = text.splitlines()
    end = _top_bounds(lines)
    literal = str(int(value)) if isinstance(value, int) and not isinstance(value, bool) else json.dumps(str(value), ensure_ascii=False)
    pat = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    for i in range(end):
        if pat.match(lines[i]):
            lines[i] = f"{key} = {literal}"
            break
    else:
        lines.insert(end, f"{key} = {literal}")
    return _join(lines, nl, trailing)


def delete_top_level_key(text, key):
    nl = _newline_of(text)
    trailing = text.endswith("\n") or text.endswith("\r")
    lines = text.splitlines()
    end = _top_bounds(lines)
    pat = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    kept = [line for i, line in enumerate(lines) if not (i < end and pat.match(line))]
    return _join(kept, nl, trailing)


def set_inline_token(text, pid, key):
    nl = _newline_of(text)
    trailing = text.endswith("\n") or text.endswith("\r")
    lines = text.splitlines()
    bounds = _provider_bounds(lines, pid)
    if not bounds:
        raise RuntimeError(f"在 config.toml 中找不到提供方 [{pid}] 的配置段，无法写入 Key")
    start, end = bounds
    new_line = f"{INLINE_FIELD} = {json.dumps(str(key), ensure_ascii=False)}"
    pat = re.compile(r"^\s*" + re.escape(INLINE_FIELD) + r"\s*=")
    for j in range(start + 1, end):
        if pat.match(lines[j]):
            lines[j] = new_line
            break
    else:
        lines.insert(start + 1, new_line)
    return _join(lines, nl, trailing)


def remove_inline_token(text, pid):
    nl = _newline_of(text)
    trailing = text.endswith("\n") or text.endswith("\r")
    lines = text.splitlines()
    bounds = _provider_bounds(lines, pid)
    if not bounds:
        return text
    start, end = bounds
    pat = re.compile(r"^\s*" + re.escape(INLINE_FIELD) + r"\s*=")
    kept = []
    for i, line in enumerate(lines):
        if start < i < end and pat.match(line):
            continue
        kept.append(line)
    return _join(kept, nl, trailing)


def append_provider_block(text, pid, name, base_url, api_key):
    nl = _newline_of(text) if text else "\n"
    t = text or ""
    if t and not t.endswith("\n") and not t.endswith("\r"):
        t += nl
    if t.strip() and not t.endswith(nl + nl):
        t += nl
    block = nl.join([
        f"[model_providers.{pid}]",
        f"name = {json.dumps(name, ensure_ascii=False)}",
        f"base_url = {json.dumps(base_url, ensure_ascii=False)}",
        'wire_api = "responses"',
        f"{INLINE_FIELD} = {json.dumps(api_key, ensure_ascii=False)}",
    ])
    return t + block + nl


def remove_provider_block(text, pid):
    nl = _newline_of(text)
    trailing = text.endswith("\n") or text.endswith("\r")
    lines = text.splitlines()
    out = []
    skipping = False
    for i, inner in _iter_line_headers(lines):
        line = lines[i]
        if inner is not None:
            segs = _section_segments(inner)
            skipping = len(segs) >= 2 and segs[0] == "model_providers" and segs[1] == pid
        if skipping:
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return _join(out, nl, trailing or bool(out))


# ----------------------------------------------------------------------------
# 提供方模式与 Key 读取
# ----------------------------------------------------------------------------
def provider_mode(pid, p):
    if not isinstance(p, dict):
        return "none"
    if INLINE_FIELD in p:
        return "inline"
    if p.get("env_key"):
        return "env"
    if pid == "openai" or p.get("requires_openai_auth"):
        return "auth_json"
    return "none"


def current_key_for(pid, p):
    mode = provider_mode(pid, p)
    if mode == "inline":
        return str(p.get(INLINE_FIELD) or "")
    if mode == "env":
        return str(get_user_env(str(p.get("env_key") or "")))
    if mode == "auth_json":
        return str(read_auth_json().get("OPENAI_API_KEY") or "")
    return ""


def is_local_url(url):
    try:
        host = (urllib.parse.urlsplit(str(url)).hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local")
    except Exception:
        return False


def is_ant_base(url):
    try:
        host = (urllib.parse.urlsplit(str(url)).hostname or "").lower()
        return host == ANT_BASE_HOST or host.endswith("." + ANT_BASE_HOST)
    except Exception:
        return False


def api_root(base_url):
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        return ""
    parts = urllib.parse.urlsplit(base)
    path = parts.path.rstrip("/")
    if not path:
        path = "/v1"
    elif not re.search(r"/v\d+[a-z0-9]*$", path, re.I):
        path = path + "/v1"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def load_config_model():
    cp = config_path()
    if not cp.exists():
        return cp, {}, None
    try:
        raw_bytes = cp.read_bytes()
        if b"\x00" in raw_bytes:
            nul_count = raw_bytes.count(b"\x00")
            total = len(raw_bytes)
            return (
                cp,
                {},
                f"检测到 config.toml 损坏：包含 {nul_count}/{total} 个 NUL (0x00) 空字节（常见于 Windows 版 Codex / ChatGPT 更新或异常退出）。请点击下方「一键修复 config.toml」恢复。",
            )
        text = raw_bytes.decode("utf-8")
        if text.startswith("\ufeff"):
            text = text[1:]
        if not text.strip():
            return cp, {}, None
        data = tomllib.loads(text)
        if not isinstance(data, dict):
            return cp, {}, "config.toml 内容不是有效的表结构"
        return cp, data, None
    except Exception as exc:
        return cp, {}, str(exc)


# ----------------------------------------------------------------------------
# 模型目录（models-catalog.json）：把蚂蚁数科等第三方模型元数据喂给 Codex
# ----------------------------------------------------------------------------
def load_bundled_models():
    global _BUNDLED_CACHE
    if _BUNDLED_CACHE is not None:
        return _BUNDLED_CACHE
    models = []
    for p in (APP_DIR / "bundled_models.json", Path(__file__).resolve().parent / "bundled_models.json"):
        try:
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                models = data.get("models") if isinstance(data, dict) else []
                if isinstance(models, list) and models:
                    break
        except Exception as exc:
            log(f"load bundled models failed: {exc}")
    _BUNDLED_CACHE = models or []
    return _BUNDLED_CACHE


def _level_list(names, descriptions=None):
    levels = []
    for n in names:
        d = (descriptions or {}).get(n) or DEFAULT_LEVEL_DESC.get(n, "")
        levels.append({"effort": n, "description": d})
    return levels


def _default_comp_hash():
    """与当前 Codex 主流内置模型对齐 comp_hash，避免旧会话切到第三方模型时触发
    CompHashChanged 并用旧模型（如 gpt-5.6-sol）做 pre-sampling compact 导致 403。"""
    try:
        from collections import Counter
        vals = [str(m.get("comp_hash") or "") for m in load_bundled_models()
                if isinstance(m, dict) and m.get("comp_hash") and m.get("visibility") != "hide"]
        vals = [v for v in vals if v]
        if vals:
            return Counter(vals).most_common(1)[0][0]
    except Exception:
        pass
    return "3000"


def make_custom_entry(slug, display_name, ctx, max_ctx, levels, default_level, desc, priority=1, visibility="list"):
    tpl = None
    for m in load_bundled_models():
        if m.get("slug") == "gpt-5.5":
            tpl = m
            break
    if tpl is None and load_bundled_models():
        tpl = load_bundled_models()[0]
    e = copy.deepcopy(tpl) if isinstance(tpl, dict) else {}
    # 公开版 bundled_models.json 为空占位文件时，补齐 Codex 严格反序列化所需的必填字段，
    # 避免启动报 missing field `shell_type` 等校验错误；若用户自备模板则优先保留模板值。
    for k, v in (
        ("base_instructions", "You are a coding assistant."),
        ("shell_type", "shell_command"),
        ("support_verbosity", False),
        ("supports_reasoning_summaries", False),
        ("supports_parallel_tool_calls", False),
        ("truncation_policy", {"mode": "bytes", "limit": 10000}),
        ("experimental_supported_tools", []),
    ):
        e.setdefault(k, copy.deepcopy(v))
    e.update({
        "slug": slug,
        "display_name": display_name or slug,
        "description": desc or "",
        "default_reasoning_level": default_level,
        "supported_reasoning_levels": _level_list(levels),
        "visibility": visibility,
        "supported_in_api": True,
        "priority": priority,
        "upgrade": None,
        "additional_speed_tiers": [],
        "service_tiers": [],
        "include_skills_usage_instructions": False,
        "include_plugin_usage_instructions": False,
        "include_apps_usage_instructions": False,
        "context_window": int(ctx or 128000),
        "max_context_window": int(max_ctx or ctx or 128000),
        "effective_context_window_percent": 95,
        "use_responses_lite": False,
        "comp_hash": _default_comp_hash(),
    })
    return e


def build_catalog(cfg):
    """按当前配置生成一份完整模型目录：自定义/蚂蚁模型 + Codex 内置模型。"""
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    active_pid = str(cfg.get("model_provider") or "")
    active_p = providers.get(active_pid) if isinstance(providers.get(active_pid), dict) else {}
    ant_pids = [pid for pid, p in providers.items() if isinstance(p, dict) and is_ant_base(p.get("base_url", ""))]
    ant_active = is_ant_base(active_p.get("base_url", "")) or active_pid == "maas" or any(pid == active_pid for pid in ant_pids)

    custom = []
    seen = set()

    def add(e):
        if not e.get("slug") or e["slug"] in seen:
            return
        seen.add(e["slug"])
        custom.append(e)

    if ant_pids or active_pid == "maas" or is_ant_base(active_p.get("base_url", "")):
        for m in ANT_MODELS:
            add(make_custom_entry(m["id"], m["name"], m["ctx"], m["ctx"], m["levels"], m["default"], m["desc"],
                                  priority=1))
    # 平台上额外拉取到的模型（缓存）也补进目录
    settings = load_settings()
    cache = settings.get("modelCache") if isinstance(settings.get("modelCache"), dict) else {}
    for pid in ant_pids:
        for it in (cache.get(pid) or {}).get("models") or []:
            mid = str((it or {}).get("id") or "").strip()
            if not mid or mid in seen:
                continue
            low = mid.lower()
            if any(x in low for x in ("tts", "audio", "image", "vl", "medguard", "decision", "happywan")):
                continue
            ctx = _to_int((it or {}).get("max_input_tokens")) or 128000
            add(make_custom_entry(mid, (it or {}).get("display_name") or mid, ctx, ctx,
                                  ["low", "medium", "high"], "medium", "蚂蚁数科 MaaS 平台模型", priority=3))

    # 其它第三方 API 提供方（DeepSeek / Kimi / 中转站 / 自定义等）也一样写入模型目录：
    # 已拉取过模型列表的用列表；当前模型即使没拉过也补一份通用元数据，避免 Codex 回退警告
    bundled = load_bundled_models()
    bundled_slugs = {str(m.get("slug") or "") for m in bundled if isinstance(m, dict)}
    model = str(cfg.get("model") or "").strip()
    for pid, p in providers.items():
        if not isinstance(p, dict) or pid == "openai" or is_ant_base(p.get("base_url", "")):
            continue
        items = (cache.get(pid) or {}).get("models") if isinstance(cache.get(pid), dict) else None
        if isinstance(items, list):
            for it in items[:120]:
                mid = str((it or {}).get("id") or "").strip()
                if not mid or mid in seen:
                    continue
                low = mid.lower()
                if any(x in low for x in ("embed", "whisper", "tts", "rerank", "moderation", "dall-e", "transcribe", "speech")):
                    continue
                hint = GENERIC_MODEL_HINTS.get(mid, {})
                ctx = _to_int((it or {}).get("max_input_tokens")) or hint.get("ctx") or 128000
                add(make_custom_entry(mid, (it or {}).get("display_name") or hint.get("name") or mid, ctx, ctx,
                                      hint.get("levels") or ["low", "medium", "high"], hint.get("default") or "medium",
                                      hint.get("desc") or "第三方 API 提供方模型", priority=4))
        if pid == active_pid and model and model not in seen and model not in bundled_slugs:
            hint = GENERIC_MODEL_HINTS.get(model, {})
            ctx = hint.get("ctx") or 128000
            add(make_custom_entry(model, hint.get("name") or model, ctx, ctx,
                                  hint.get("levels") or ["low", "medium", "high"], hint.get("default") or "medium",
                                  hint.get("desc") or "第三方 API 提供方模型（通用元数据）", priority=1))

    third_party_active = bool(active_pid and active_pid != "openai" and isinstance(active_p, dict))
    bundled_out = []
    for m in bundled:
        if not isinstance(m, dict):
            continue
        m2 = copy.deepcopy(m)
        if third_party_active:
            # 当前用第三方 API 时，内置 GPT 模型在平台上不可用：在模型选择器里隐藏，避免误选后报错
            if m2.get("slug") == model and m2.get("slug") not in seen:
                m2["visibility"] = "list"
            else:
                m2["visibility"] = "hide"
        bundled_out.append(m2)
    return {"models": custom + bundled_out}


def write_catalog(catalog):
    p = catalog_path()
    data_dir().mkdir(parents=True, exist_ok=True)
    text = json.dumps(catalog, ensure_ascii=False)
    old = read_text_keep(p) if p.exists() else None
    if old != text:
        atomic_write(p, text)
    return p


def find_catalog_entry(catalog, model):
    for m in (catalog.get("models") or []):
        if isinstance(m, dict) and str(m.get("slug") or "") == str(model):
            return m
    return None


def remove_desktop_reasoning_whitelist(text):
    """清理旧版工具误写进 config.toml 的 [desktop] enabled-reasoning-efforts（Codex 不读取它）。"""
    nl = _newline_of(text)
    trailing = text.endswith("\n") or text.endswith("\r")
    lines = text.splitlines()
    out = []
    in_desktop = False
    pat = re.compile(r"^\s*\"?enabled-reasoning-efforts\"?\s*=")
    for i, inner in _iter_line_headers(lines):
        line = lines[i]
        if inner is not None:
            in_desktop = _section_segments(inner) == ["desktop"]
            out.append(line)
            continue
        if in_desktop and pat.match(line):
            continue
        out.append(line)
    return _join(out, nl, trailing)


def apply_integration(text):
    """写入模型目录路径并清理 Codex 已不认识的旧配置项。

    Codex 0.180 起要求 model_catalog_json 至少包含一条模型，否则启动直接报
    "model_catalog_json ... must contain at least one model"。当目录为空（公开版
    bundled_models.json 是空占位，且当前配置里没有第三方/蚂蚁提供方）时，移除
    model_catalog_json，让 Codex 回退到内置模型目录。"""
    cfg = tomllib.loads(text)
    catalog = build_catalog(cfg)
    text = delete_top_level_key(text, "disable_response_storage")
    text = remove_desktop_reasoning_whitelist(text)
    if catalog.get("models"):
        cpath = write_catalog(catalog)
        text = set_top_level_value(text, "model_catalog_json", str(cpath))
    else:
        try:
            write_catalog(catalog)
        except Exception as exc:
            log(f"write empty catalog: {exc}")
        if "model_catalog_json" in cfg:
            text = delete_top_level_key(text, "model_catalog_json")
    return text, catalog


# ----------------------------------------------------------------------------
# Codex 桌面端界面设置：推理强度白名单
# ----------------------------------------------------------------------------
def global_state_sqlite_path():
    return codex_dir() / ".codex-global-state.sqlite"


def _sqlite_read_atom(key):
    """读取新版 Codex 桌面端（SQLite global state，scope=atom）中的 atom 值。"""
    import sqlite3
    p = global_state_sqlite_path()
    if not p.exists():
        return None
    try:
        con = sqlite3.connect(str(p), timeout=3, isolation_level=None)
        try:
            con.execute("PRAGMA busy_timeout = 3000")
            row = con.execute("SELECT value FROM settings WHERE scope = 'atom' AND key = ?", (key,)).fetchone()
        finally:
            con.close()
        if row and row[0] is not None:
            return json.loads(row[0])
    except Exception as exc:
        log(f"_sqlite_read_atom({key}): {exc}")
    return None


def _sqlite_write_atoms(values):
    """写入新版 Codex 桌面端 SQLite global state 的 atom（scope=atom）。
    新版桌面端（如 OpenAI.Codex 26.1218+）已不再读取 .codex-global-state.json。
    文件不存在（旧版桌面端）时返回 False，由调用方继续写 JSON。"""
    import sqlite3
    p = global_state_sqlite_path()
    if not p.exists():
        return False
    try:
        con = sqlite3.connect(str(p), timeout=3, isolation_level=None)
        try:
            con.execute("PRAGMA busy_timeout = 3000")
            con.execute("CREATE TABLE IF NOT EXISTS settings (scope TEXT NOT NULL, key TEXT NOT NULL, "
                        "value TEXT NOT NULL, PRIMARY KEY (scope, key)) WITHOUT ROWID")
            con.execute("BEGIN IMMEDIATE")
            for key, value in values.items():
                con.execute(
                    "INSERT INTO settings (scope, key, value) VALUES ('atom', ?, ?) "
                    "ON CONFLICT(scope, key) DO UPDATE SET value = excluded.value "
                    "WHERE settings.value IS NOT excluded.value",
                    (key, json.dumps(value, ensure_ascii=False, separators=(",", ":"))))
            con.execute("COMMIT")
            return True
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            con.close()
    except Exception as exc:
        log(f"_sqlite_write_atoms: {exc}")
        return False


def _sqlite_delete_atoms(keys):
    """从 SQLite global state 中删除指定 atom（scope=atom 与 electron-owner-atoms:*）。"""
    import sqlite3
    p = global_state_sqlite_path()
    if not p.exists():
        return False
    try:
        con = sqlite3.connect(str(p), timeout=3, isolation_level=None)
        try:
            con.execute("PRAGMA busy_timeout = 3000")
            con.execute("BEGIN IMMEDIATE")
            before = con.total_changes
            for key in keys:
                con.execute("DELETE FROM settings WHERE scope = 'atom' AND key = ?", (key,))
                con.execute("DELETE FROM settings WHERE scope LIKE 'electron-owner-atoms:%' AND key = ?", (key,))
            changed = con.total_changes > before
            con.execute("COMMIT")
            return changed
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            con.close()
    except Exception as exc:
        log(f"_sqlite_delete_atoms: {exc}")
        return False


def desktop_whitelist_from_state():
    val = _sqlite_read_atom("enabled-reasoning-efforts")
    if isinstance(val, list):
        out = [str(x).strip() for x in val if isinstance(x, str) and x.strip()]
        return out
    p = global_state_path()
    try:
        if not p.exists():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        atoms = data.get("electron-persisted-atom-state") if isinstance(data, dict) else None
        val = atoms.get("enabled-reasoning-efforts") if isinstance(atoms, dict) else None
        if isinstance(val, list):
            out = [str(x).strip() for x in val if isinstance(x, str) and x.strip()]
            return out
    except Exception:
        pass
    return None


def write_desktop_whitelist(levels):
    levels = [str(x).strip() for x in (levels or []) if str(x).strip()]
    ordered = [e for e in EFFORT_ORDER if e in set(levels)]
    ordered += [e for e in levels if e not in ordered]
    if not ordered:
        return False
    changed = False
    sql_values = {"enabled-reasoning-efforts": ordered}
    if "ultra" in ordered:
        sql_values["show-ultra-in-model-picker-slider"] = True
    # 新版桌面端：写入 SQLite global state（scope=atom）
    if _sqlite_read_atom("enabled-reasoning-efforts") != ordered:
        if _sqlite_write_atoms(sql_values):
            changed = True
    # 旧版桌面端：继续写 .codex-global-state.json
    p = global_state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
        else:
            data = {}
        atoms = data.get("electron-persisted-atom-state")
        if not isinstance(atoms, dict):
            atoms = {}
        if atoms.get("enabled-reasoning-efforts") != ordered:
            atoms["enabled-reasoning-efforts"] = ordered
            if "ultra" in ordered:
                atoms["show-ultra-in-model-picker-slider"] = True
            data["electron-persisted-atom-state"] = atoms
            backup_file(p, ".codex-global-state.json")
            atomic_write(p, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            changed = True
    except Exception as exc:
        log(f"write_desktop_whitelist: {exc}")
    return changed


def supported_levels_from_catalog(catalog, model):
    entry = find_catalog_entry(catalog, model)
    if not entry:
        return []
    out = []
    for lv in entry.get("supported_reasoning_levels") or []:
        if isinstance(lv, dict) and str(lv.get("effort") or "").strip():
            out.append(str(lv.get("effort")).strip())
    return out


def apply_desktop_whitelist_for(cfg, catalog=None):
    if catalog is None:
        catalog = build_catalog(cfg)
    model = str(cfg.get("model") or "").strip()
    levels = supported_levels_from_catalog(catalog, model)
    if levels:
        return write_desktop_whitelist(levels)
    return False


def ensure_reasoning_effort(text, catalog, model):
    """Codex 没有配置 model_reasoning_effort 时会用 none；这里按模型目录补上默认档位。"""
    try:
        cfg = tomllib.loads(text)
    except Exception:
        return text
    entry = find_catalog_entry(catalog, model)
    if not entry:
        return text
    default = str(entry.get("default_reasoning_level") or "").strip()
    supported = supported_levels_from_catalog(catalog, model)
    if not default and supported:
        default = supported[0]
    cur = str(cfg.get("model_reasoning_effort") or "").strip()
    if default and (not cur or (supported and cur not in supported)):
        text = set_top_level_value(text, "model_reasoning_effort", default)
    return text


# ----------------------------------------------------------------------------
# 模型参数面板
# ----------------------------------------------------------------------------
def build_model_settings(cfg, entry, cpath, model):
    cat_ctx = _to_int(entry.get("context_window")) or 0
    cat_max = _to_int(entry.get("max_context_window")) or cat_ctx
    levels = []
    for lv in entry.get("supported_reasoning_levels") or []:
        if isinstance(lv, dict):
            effort = str(lv.get("effort") or "").strip()
            if effort:
                levels.append({"effort": effort, "description": str(lv.get("description") or "")})
    default_effort = str(entry.get("default_reasoning_level") or "").strip()
    if not levels and default_effort:
        levels = [{"effort": default_effort, "description": ""}]
    if not default_effort and levels:
        default_effort = levels[0]["effort"]
    cfg_effort = str(cfg.get("model_reasoning_effort") or "").strip()
    cur_effort = cfg_effort or default_effort
    names = [lv["effort"] for lv in levels]
    if cur_effort and cur_effort not in names:
        levels = levels + [{"effort": cur_effort, "description": ""}]
    ctx_override = _to_int(cfg.get("model_context_window"))
    auto_override = _to_int(cfg.get("model_auto_compact_token_limit"))
    eff_ctx = ctx_override or cat_ctx or 0
    reasoning_overridden = bool(cfg_effort and cfg_effort != default_effort)
    whitelist = desktop_whitelist_from_state()
    effective_wl = whitelist if whitelist is not None else list(DEFAULT_DESKTOP_EFFORTS)
    hidden = [lv["effort"] for lv in levels if lv["effort"] not in effective_wl]
    has_override = reasoning_overridden or (ctx_override is not None) or (auto_override is not None)
    return {
        "model": model,
        "displayName": str(entry.get("display_name") or model),
        "catalogPath": str(cpath or ""),
        "catalogFound": True,
        "supported": levels,
        "desktopWhitelist": whitelist,
        "desktopHidden": hidden,
        "defaultReasoning": default_effort,
        "currentReasoning": cur_effort,
        "reasoningOverridden": reasoning_overridden,
        "contextCatalog": cat_ctx,
        "contextMax": cat_max,
        "contextOverride": ctx_override,
        "contextCurrent": eff_ctx,
        "effectivePercent": entry.get("effective_context_window_percent") or 95,
        "autoOverride": auto_override,
        "autoCap": int(eff_ctx * 0.9) if eff_ctx else 0,
        "hasOverride": has_override,
    }


# ----------------------------------------------------------------------------
# 平台接口
# ----------------------------------------------------------------------------
def fetch_platform_models(base_url, api_key):
    base = str(base_url or "").strip().rstrip("/")
    if not re.match(r"^https?://", base, re.I):
        raise RuntimeError("Base URL 无效，需以 http:// 或 https:// 开头")
    parts = urllib.parse.urlsplit(base)
    path = parts.path or ""
    url = base + ("/models" if path.strip("/") else "/v1/models")
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + str(api_key or "").strip(),
        "Accept": "application/json",
        "User-Agent": "CodexKeyManager/2.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        msg = body[:200]
        try:
            doc = json.loads(body)
            err = doc.get("error") if isinstance(doc, dict) else None
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or msg
            elif err:
                msg = str(err)
        except Exception:
            pass
        raise RuntimeError(f"拉取模型失败（HTTP {exc.code}）：{msg}")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接平台接口：{getattr(exc, 'reason', exc)}")
    except Exception as exc:
        raise RuntimeError(f"拉取模型失败：{exc}")
    try:
        doc = json.loads(raw)
    except Exception:
        raise RuntimeError("平台返回的不是合法 JSON，请检查 Base URL")
    rows = None
    if isinstance(doc, dict):
        for k in ("data", "models", "result", "items"):
            if isinstance(doc.get(k), list):
                rows = doc[k]
                break
    if not isinstance(rows, list):
        rows = []
    items = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("model") or m.get("name") or "").strip()
        if not mid:
            continue
        items.append({
            "id": mid,
            "display_name": str(m.get("display_name") or m.get("name") or mid),
            "max_input_tokens": _to_int(m.get("max_input_tokens") or m.get("context_window")),
        })
    if not items:
        raise RuntimeError("平台返回了空的模型列表")
    return items


def _cache_models(pid, items):
    settings = load_settings()
    cache = settings.get("modelCache")
    if not isinstance(cache, dict):
        cache = {}
    cache[pid] = {"ts": now_ms(), "models": items}
    settings["modelCache"] = cache
    try:
        save_settings(settings)
    except Exception as exc:
        log(f"save model cache: {exc}")


def get_platform_models(pid, cfg=None, force=False, api_key=None):
    if cfg is None:
        _, cfg, _ = load_config_model()
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid)
    if not isinstance(p, dict):
        return None
    base = str(p.get("base_url") or "")
    if not is_ant_base(base):
        return None
    settings = load_settings()
    cache = (settings.get("modelCache") or {}).get(pid) or {}
    cached = cache.get("models") if isinstance(cache.get("models"), list) else None
    if not force and cached and now_ms() - int(cache.get("ts") or 0) < 12 * 3600 * 1000:
        return cached
    key = api_key or current_key_for(pid, p)
    if not key:
        vault = load_vault()
        entries = vault.get("keys", {}).get(pid) or []
        act = vault.get("active", {}).get(pid)
        key = next((e.get("key") for e in entries if e.get("id") == act and e.get("key")), None) or \
              next((e.get("key") for e in entries if e.get("key")), None)
    if not key:
        return cached
    try:
        items = fetch_platform_models(base, key)
        _cache_models(pid, items)
        return items
    except Exception as exc:
        log(f"get_platform_models({pid}): {exc}")
        return cached


def provider_allowed_models(pid, cfg=None, force=False, api_key=None):
    """返回提供方已知的模型 ID 列表；未知（没拉取过、也没传过 list）返回 None。"""
    if cfg is None:
        _, cfg, _ = load_config_model()
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid)
    if not isinstance(p, dict):
        return None
    if is_ant_base(p.get("base_url", "")) or pid == "maas":
        items = get_platform_models(pid, cfg, force=force, api_key=api_key)
        return [it["id"] for it in items if isinstance(it, dict) and it.get("id")] if items else None
    cache = (load_settings().get("modelCache") or {}).get(pid) or {}
    items = cache.get("models") if isinstance(cache, dict) and isinstance(cache.get("models"), list) else []
    ids = [str(it.get("id") or "").strip() for it in items if isinstance(it, dict) and str(it.get("id") or "").strip()]
    return ids or None


def preferred_model_for_provider(pid, allowed, cfg=None):
    """切到某个提供方时，优先用添加它时填的模型；否则用平台首选/列表第一个。"""
    if not allowed:
        return ""
    settings = load_settings()
    saved = str(((settings.get("providerDefaultModel") or {}).get(pid)) or "").strip()
    if saved and saved in allowed:
        return saved
    if any(is_ant_base((cfg or {}).get("model_providers", {}).get(pid, {}).get("base_url", "")) for _ in [0]) or pid == "maas":
        pref = [i for i in allowed if i in ANT_MODEL_MAP]
        if pref:
            return pref[0]
    return allowed[0]


def remember_provider_default(pid, model):
    try:
        settings = load_settings()
        d = settings.get("providerDefaultModel")
        if not isinstance(d, dict):
            d = {}
        d[pid] = str(model)
        settings["providerDefaultModel"] = d
        save_settings(settings)
    except Exception as exc:
        log(f"remember_provider_default: {exc}")


def check_model_allowed(pid, model, cfg=None):
    if cfg is None:
        _, cfg, _ = load_config_model()
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid)
    if not isinstance(p, dict):
        return
    if not is_ant_base(p.get("base_url", "")) and pid != "maas":
        return
    items = get_platform_models(pid, cfg)
    if not items:
        return
    ids = [it["id"] for it in items]
    if model in ids:
        return
    preferred = [i for i in ids if i in ANT_MODEL_MAP]
    others = [i for i in ids if i not in preferred and not any(x in i.lower() for x in ("image", "tts", "audio"))]
    suggestion = preferred or others[:8] or ids[:8]
    raise RuntimeError(f"蚂蚁数科 MaaS 不支持模型「{model}」。可用模型：{'、'.join(suggestion)}")


# ----------------------------------------------------------------------------
# 连接真实 Codex 配置
# ----------------------------------------------------------------------------
def apply_key_to_codex(pid, key):
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid)
    if not isinstance(p, dict):
        if pid == "openai":
            write_auth_json_key(key)
            return "已写入 .codex/auth.json 的 OPENAI_API_KEY。请重启 Codex 或新开会话后生效。"
        raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]，请先在 Codex 里添加它")
    mode = provider_mode(pid, p)
    if mode == "env":
        env_name = str(p.get("env_key") or "").strip()
        if not env_name:
            raise RuntimeError("该提供方的 env_key 为空，无法写入")
        set_user_env(env_name, key)
        return f"已写入 Windows 用户环境变量 {env_name}。请完全退出并重新打开 Codex 后生效。"
    if mode == "auth_json" and pid == "openai":
        write_auth_json_key(key)
        return "已写入 .codex/auth.json 的 OPENAI_API_KEY。请重启 Codex 或新开会话后生效。"
    if mode in ("inline", "none"):
        text = read_text_keep(cp)
        new_text = set_inline_token(text, pid, key)
        try:
            tomllib.loads(new_text)
        except Exception as exc:
            raise RuntimeError(f"生成的新 config.toml 未通过校验，已放弃写入：{exc}")
        if new_text != text:
            backup_file(cp, "config.toml")
            atomic_write(cp, new_text)
        name = str(p.get("name") or pid)
        return f"已写入 config.toml 的 experimental_bearer_token（{name}）。请完全退出并重新打开 Codex 生效。"
    if mode == "auth_json":
        write_auth_json_key(key)
        return "已写入 .codex/auth.json 的 OPENAI_API_KEY。请重启 Codex 或新开会话后生效。"
    raise RuntimeError("无法识别该提供方的 Key 写入位置")


def clear_provider_key_in_codex(pid):
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid)
    if not isinstance(p, dict):
        if pid == "openai":
            p = {"name": "OpenAI（内置）"}
        else:
            raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]")
    mode = provider_mode(pid, p)
    if mode == "inline":
        text = read_text_keep(cp)
        new_text = remove_inline_token(text, pid)
        ok, _, verr = _validate_toml_text(new_text)
        if not ok:
            raise RuntimeError(f"清除 Key 后生成的 config.toml 未通过校验，已放弃写入：{verr}")
        if new_text != text:
            backup_file(cp, "config.toml")
            atomic_write(cp, new_text)
        return "已清除 config.toml 中该提供方的 experimental_bearer_token。"
    if mode == "env":
        name = str(p.get("env_key") or "").strip()
        if name:
            remove_user_env(name)
        return f"已清除环境变量 {name}。"
    if mode == "auth_json":
        data = read_auth_json()
        if "OPENAI_API_KEY" in data:
            data.pop("OPENAI_API_KEY", None)
            backup_file(auth_path(), "auth.json")
            atomic_write(auth_path(), json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            return "已清除 .codex/auth.json 的 OPENAI_API_KEY。"
        return "auth.json 里没有 OPENAI_API_KEY。"
    return "该提供方当前没有可清除的 Key。"


# ----------------------------------------------------------------------------
# 状态构建
# ----------------------------------------------------------------------------
def build_state():
    cp, cfg, cfg_err = load_config_model()
    vault = load_vault()
    settings = load_settings()
    raw_providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    providers_map = {k: v for k, v in raw_providers.items() if isinstance(v, dict)}
    model = str(cfg.get("model") or "").strip()
    active_pid = str(cfg.get("model_provider") or "").strip()
    synthetic_openai = False
    if not providers_map:
        providers_map = {"openai": {"name": "OpenAI（内置）", "base_url": "https://api.openai.com/v1"}}
        synthetic_openai = True
    elif active_pid == "openai" and "openai" not in providers_map:
        merged = {"openai": {"name": "OpenAI（内置）", "base_url": "https://api.openai.com/v1"}}
        merged.update(providers_map)
        providers_map = merged
        synthetic_openai = True
    if not active_pid:
        active_pid = "openai" if "openai" in providers_map else next(iter(providers_map), "")

    catalog = build_catalog(cfg) if cfg else {"models": load_bundled_models()}
    try:
        cpath = write_catalog(catalog)
    except Exception as exc:
        log(f"write catalog: {exc}")
        cpath = catalog_path()
    model_settings = None
    if model:
        entry = find_catalog_entry(catalog, model)
        if entry:
            model_settings = build_model_settings(cfg, entry, cpath, model)
    if not model_settings:
        model_settings = {"model": model, "catalogFound": False}

    providers_out = []
    active_is_ant = False
    for pid, p in providers_map.items():
        mode = "auth_json" if (synthetic_openai and pid == "openai") else provider_mode(pid, p)
        cur = current_key_for(pid, {"name": p.get("name"), "base_url": p.get("base_url"), INLINE_FIELD: p.get(INLINE_FIELD),
                                    "env_key": p.get("env_key"), "requires_openai_auth": p.get("requires_openai_auth")}) if not synthetic_openai else str(read_auth_json().get("OPENAI_API_KEY") or "")
        entries = [e for e in (vault.get("keys", {}).get(pid) or []) if isinstance(e, dict)]
        keys_out = []
        active_key_id = ""
        for e in entries:
            k = str(e.get("key") or "")
            in_use = bool(cur) and k == cur
            if in_use:
                active_key_id = str(e.get("id") or "")
            keys_out.append({
                "id": str(e.get("id") or ""),
                "name": str(e.get("name") or "未命名 Key"),
                "note": str(e.get("note") or ""),
                "hint": mask_key(k),
                "createdAt": e.get("createdAt") or 0,
                "lastUsedAt": e.get("lastUsedAt") or 0,
                "inUse": in_use,
            })
        base_url = str(p.get("base_url") or "")
        if pid == "openai" and not base_url:
            base_url = "https://api.openai.com/v1"
        mode_label = {
            "inline": "config.toml → experimental_bearer_token",
            "env": "环境变量 " + str(p.get("env_key") or ""),
            "auth_json": ".codex/auth.json → OPENAI_API_KEY",
        }.get(mode, "config.toml → experimental_bearer_token")
        if pid == active_pid and is_ant_base(base_url):
            active_is_ant = True
        providers_out.append({
            "id": pid,
            "name": str(p.get("name") or ("OpenAI（内置）" if pid == "openai" else pid)),
            "baseUrl": base_url,
            "baseHost": urllib.parse.urlsplit(base_url).netloc if base_url else "",
            "wireApi": str(p.get("wire_api") or "responses"),
            "mode": mode,
            "modeLabel": mode_label,
            "isLocal": is_local_url(base_url),
            "isActiveProvider": pid == active_pid,
            "isVirtual": synthetic_openai and pid == "openai" and "openai" not in raw_providers,
            "current": {
                "hasKey": bool(cur),
                "hint": mask_key(cur),
                "inVault": bool(cur) and any(str(e.get("key") or "") == cur for e in entries),
            },
            "keys": keys_out,
            "activeKeyId": active_key_id,
        })

    catalog_warning = ""
    catalog_models = [str(m.get("slug") or "") for m in (catalog.get("models") or [])
                      if isinstance(m, dict) and m.get("visibility") == "list"]
    if active_is_ant and model:
        cache = (settings.get("modelCache") or {}).get(active_pid) or {}
        cached = cache.get("models") if isinstance(cache.get("models"), list) else None
        if cached:
            ids = [it.get("id") for it in cached if isinstance(it, dict)]
            if model not in ids:
                catalog_warning = (f"当前模型「{model}」不在蚂蚁数科 MaaS 的可用模型列表里，调用会被平台拒绝。"
                                   f"请点该提供方的「更改默认模型」切换到平台支持的模型（如 deepseek-v4.1-flash-1214）。")

    config_has_nul = False
    if cfg_err and cp.exists():
        try:
            config_has_nul = b"\x00" in cp.read_bytes()
        except Exception:
            config_has_nul = False
    valid_bak = find_latest_valid_config_backup() if cfg_err else None
    return {
        "appVersion": VERSION,
        "codexDir": str(codex_dir()),
        "codexDirSource": codex_dir_info()[1],
        "codexDirSourceLabel": SOURCE_LABELS.get(codex_dir_info()[1], ""),
        "codexDirExists": codex_dir().is_dir(),
        "codexDirCandidates": codex_dir_candidates(),
        "configPath": str(cp),
        "authPath": str(auth_path()),
        "vaultPath": str(vault_path()),
        "backupDir": str(backup_dir()),
        "configExists": cp.exists(),
        "configError": cfg_err,
        "configCorrupted": bool(cfg_err),
        "configHasNul": config_has_nul,
        "validBackupName": valid_bak.name if valid_bak else "",
        "catalogWarning": catalog_warning,
        "catalogModels": catalog_models,
        "modelSettings": model_settings,
        "activeProvider": active_pid,
        "model": model,
        "providers": providers_out,
    }


def _state_with_message(msg):
    st = build_state()
    st["message"] = msg
    return st


# ----------------------------------------------------------------------------
# 自动修复：启动时让 Codex 认识第三方模型 + 桌面端档位可见
# ----------------------------------------------------------------------------
def auto_heal():
    try:
        cp = config_path()
        if not cp.exists():
            return
        text = read_text_keep(cp)
        if not text.strip():
            return
        try:
            cfg = tomllib.loads(text)
        except Exception:
            return
        providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
        has_ant = any(isinstance(p, dict) and is_ant_base(p.get("base_url", "")) for p in providers.values())
        cat_now = str(cfg.get("model_catalog_json") or "").replace("\\", "/")
        uses_our_catalog = cat_now.endswith("/models-catalog.json")
        if not has_ant and not uses_our_catalog:
            return
        new_text, catalog = apply_integration(text)
        new_text = ensure_reasoning_effort(new_text, catalog, str(cfg.get("model") or "").strip())
        ok, _, verr = _validate_toml_text(new_text)
        if not ok:
            log(f"auto_heal skipped invalid toml: {verr}")
            return
        if new_text != text:
            backup_file(cp, "config.toml")
            atomic_write(cp, new_text)
        apply_desktop_whitelist_for(cfg, catalog)
    except Exception as exc:
        log(f"auto_heal: {exc}")


# ----------------------------------------------------------------------------
# API：状态与操作
# ----------------------------------------------------------------------------
def api_set_codex_dir(body):
    settings = load_settings()
    if body.get("auto"):
        settings.pop("codex_dir", None)
        save_settings(settings)
        auto_heal()
        return _state_with_message("已恢复自动检测 Codex 配置目录。")
    raw = str(body.get("path") or "").strip().strip('"')
    if not raw:
        raise RuntimeError("请先填写 Codex 配置目录的完整路径")
    p = Path(os.path.expandvars(raw)).expanduser()
    try:
        p = p.resolve()
    except Exception:
        pass
    if not p.is_dir():
        raise RuntimeError(f"目录不存在：{p}")
    settings["codex_dir"] = str(p)
    save_settings(settings)
    auto_heal()
    return _state_with_message(f"Codex 配置目录已切换为 {p}。")


def api_insert_to_codex(body):
    """把指定提供方的 Key 实际写入 Codex 配置，并同步模型、模型元数据与推理档位。"""
    pid = str(body.get("providerId") or "").strip()
    kid = str(body.get("keyId") or "").strip()
    if not pid:
        raise RuntimeError("缺少提供方 ID")
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    if pid == "openai":
        p = providers.get("openai") if isinstance(providers.get("openai"), dict) else {"name": "OpenAI（内置）", "base_url": "https://api.openai.com/v1"}
    else:
        p = providers.get(pid)
        if not isinstance(p, dict):
            raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]，请先添加提供方")
    vault = load_vault()
    entries = vault.get("keys", {}).get(pid) or []
    target = None
    if kid:
        target = next((e for e in entries if str(e.get("id")) == kid), None)
        if not target:
            raise RuntimeError("要插入的 Key 不存在，请刷新后重试")
    else:
        act = (vault.get("active") or {}).get(pid)
        target = next((e for e in entries if str(e.get("id")) == act), None)
        if target is None and entries:
            target = entries[0]
    if target is not None:
        key = str(target.get("key") or "")
    elif pid == "openai":
        key = str(read_auth_json().get("OPENAI_API_KEY") or "")
    else:
        key = current_key_for(pid, p)
    if not key:
        raise RuntimeError("该提供方还没有 Key，请先在下方粘贴 API Key 添加一组")

    notes = []
    msg_apply = apply_key_to_codex(pid, key)

    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("写入后读取 config.toml 失败：" + err)
    text = read_text_keep(cp)
    cur_provider = str(cfg.get("model_provider") or "").strip()
    if pid != "openai" and cur_provider != pid:
        text = set_top_level_value(text, "model_provider", pid)
        notes.append(f"默认提供方已设为 {pid}")
    model = str(cfg.get("model") or "").strip()
    tmp_cfg = tomllib.loads(text) if text.strip() else {}
    allowed = provider_allowed_models(pid, tmp_cfg, force=is_ant_base(p.get("base_url", "")) or pid == "maas", api_key=key)
    if allowed and model not in allowed:
        new_model = preferred_model_for_provider(pid, allowed, tmp_cfg)
        if new_model:
            old_model = model or "未设置"
            text = set_top_level_value(text, "model", new_model)
            if is_ant_base(p.get("base_url", "")) or pid == "maas":
                notes.append(f"平台不支持模型 {old_model}，已自动改为 {new_model}")
            else:
                notes.append(f"已切换到该提供方的模型 {new_model}（原模型 {old_model} 不属于它）")
            model = new_model
    if not model:
        raise RuntimeError("Codex 当前没有设置默认模型，请先点「设为 Codex 默认 / 更改默认模型」选择模型")
    new_text, catalog = apply_integration(text)
    new_text = ensure_reasoning_effort(new_text, catalog, model)
    try:
        check = tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"写入校验失败，已放弃保存：{exc}")
    if pid != "openai" and check.get("model_provider") != pid:
        raise RuntimeError("写入默认提供方失败，已放弃保存")
    if check.get("model") != model:
        raise RuntimeError("写入默认模型失败，已放弃保存")
    backup_file(cp, "config.toml")
    atomic_write(cp, new_text)
    apply_desktop_whitelist_for(check, catalog)
    if target is not None:
        target["lastUsedAt"] = now_ms()
        vault.setdefault("active", {})[pid] = target["id"]
        save_vault(vault)
    entry = find_catalog_entry(catalog, model)
    model_label = entry.get("display_name") if isinstance(entry, dict) else model
    name = str(p.get("name") or pid)
    msg = (f"已插入到 Codex：提供方「{name}」，模型「{model_label}」（{model}），Key {mask_key(key)}。"
           f"已同步模型元数据与推理档位。{msg_apply}")
    if notes:
        msg += "（" + "；".join(notes) + "）"
    msg += " 请完全退出并重新打开 Codex 后生效。"
    return _state_with_message(msg)


def api_switch(body):
    return api_insert_to_codex(body)


def api_add_key(body):
    pid = str(body.get("providerId") or "").strip()
    key = str(body.get("key") or "").strip()
    name = str(body.get("name") or "").strip()[:60]
    note = str(body.get("note") or "").strip()[:200]
    activate = bool(body.get("activate"))
    if not key:
        raise RuntimeError("请先粘贴 API Key")
    if len(key) < 4 or any(ch in key for ch in "\r\n\t "):
        raise RuntimeError("API Key 格式不正确，请重新复制")
    _, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    if pid not in providers and pid != "openai":
        raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]，请先添加提供方")
    if is_ant_base((providers.get(pid) or {}).get("base_url", "")) or pid == "maas":
        # 顺手校验一下 Key 是否可用；网络失败不阻止保存
        try:
            base = (providers.get(pid) or {}).get("base_url") or ""
            items = fetch_platform_models(base, key)
            _cache_models(pid, items)
        except Exception as exc:
            log(f"api_add_key validate: {exc}")
    vault = load_vault()
    entries = vault.setdefault("keys", {}).setdefault(pid, [])
    if not name:
        name = f"Key {len(entries) + 1}"
    msg_apply = ""
    item = {
        "id": "k-" + format(now_ms(), "x") + os.urandom(3).hex(),
        "name": name, "note": note, "key": key,
        "createdAt": now_ms(), "lastUsedAt": now_ms(),
    }
    if activate:
        msg_apply = apply_key_to_codex(pid, key)
        vault.setdefault("active", {})[pid] = item["id"]
    entries.append(item)
    save_vault(vault)
    if activate:
        msg = f"已添加「{name}」并设为当前 Key，{msg_apply}"
    else:
        msg = f"已把「{name}」保存到管理列表（未改动 Codex 当前配置）。"
    return _state_with_message(msg)


def api_delete_key(body):
    pid = str(body.get("providerId") or "").strip()
    kid = str(body.get("keyId") or "").strip()
    clear = bool(body.get("clearInCodex"))
    vault = load_vault()
    entries = vault.get("keys", {}).get(pid) or []
    target = next((e for e in entries if str(e.get("id")) == kid), None)
    if not target:
        raise RuntimeError("要删除的 Key 不存在")
    msg = f"已从管理列表删除「{target.get('name') or 'Key'}」。"
    if clear:
        try:
            msg += clear_provider_key_in_codex(pid)
        except Exception as exc:
            msg += f"（清除 Codex 配置中的 Key 失败：{exc}）"
    vault["keys"][pid] = [e for e in entries if str(e.get("id")) != kid]
    if str((vault.get("active") or {}).get(pid) or "") == kid:
        vault.get("active", {}).pop(pid, None)
    save_vault(vault)
    return _state_with_message(msg)


def api_import_current(body):
    pid = str(body.get("providerId") or "").strip()
    _, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid) if isinstance(providers.get(pid), dict) else ({"name": "OpenAI（内置）"} if pid == "openai" else None)
    if p is None:
        raise RuntimeError(f"不存在提供方 [{pid}]")
    cur = str(read_auth_json().get("OPENAI_API_KEY") or "") if pid == "openai" else current_key_for(pid, p)
    if not cur:
        raise RuntimeError("当前 Codex 配置里没有找到该提供方的 Key")
    vault = load_vault()
    entries = vault.setdefault("keys", {}).setdefault(pid, [])
    existing = next((e for e in entries if str(e.get("key") or "") == cur), None)
    if existing:
        vault.setdefault("active", {})[pid] = existing["id"]
        save_vault(vault)
        return _state_with_message(f"当前 Key 已在管理列表中（{existing.get('name') or '已有 Key'}）。")
    item = {"id": "k-" + format(now_ms(), "x") + os.urandom(3).hex(), "name": "当前配置 Key",
            "note": "从 Codex 配置导入", "key": cur, "createdAt": now_ms(), "lastUsedAt": now_ms()}
    entries.append(item)
    vault.setdefault("active", {})[pid] = item["id"]
    save_vault(vault)
    return _state_with_message("已把 Codex 当前使用的 Key 存入管理列表。")


def api_clear_provider_key(body):
    pid = str(body.get("providerId") or "").strip()
    msg = clear_provider_key_in_codex(pid)
    vault = load_vault()
    vault.get("active", {}).pop(pid, None)
    save_vault(vault)
    return _state_with_message(msg + " 管理列表里保存的 Key 没有被删除。")


def api_delete_provider(body):
    pid = str(body.get("providerId") or "").strip()
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid)
    if not isinstance(p, dict):
        raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]")
    if str(cfg.get("model_provider") or "") == pid:
        raise RuntimeError("这是 Codex 当前默认提供方，请先把其他提供方设为默认后再删除")
    text = read_text_keep(cp)
    new_text = remove_provider_block(text, pid)
    # 删除提供方后重新生成模型目录；若目录为空则一并移除 model_catalog_json，
    # 避免 Codex 0.180+ 因空模型目录拒绝启动。
    new_text, _catalog = apply_integration(new_text)
    try:
        tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"生成的新 config.toml 未通过校验，已放弃写入：{exc}")
    backup_file(cp, "config.toml")
    atomic_write(cp, new_text)
    vault = load_vault()
    removed = len(vault.get("keys", {}).pop(pid, []) or [])
    vault.get("active", {}).pop(pid, None)
    save_vault(vault)
    msg = f"已删除提供方「{p.get('name') or pid}」的配置段"
    if removed:
        msg += f"，并同时删除本工具里为它保存的 {removed} 组 Key"
    msg += "。"
    return _state_with_message(msg)


def api_provider_models(body):
    pid = str(body.get("providerId") or "").strip()
    if pid:
        _, cfg, err = load_config_model()
        if err:
            raise RuntimeError("无法读取 config.toml：" + err)
        providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
        p = providers.get(pid)
        if not isinstance(p, dict):
            raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]")
        base = str(p.get("base_url") or "")
        if not base:
            raise RuntimeError("该提供方没有填写 Base URL")
        key = current_key_for(pid, p)
        if not key:
            vault = load_vault()
            entries = vault.get("keys", {}).get(pid) or []
            act = (vault.get("active") or {}).get(pid)
            key = next((e.get("key") for e in entries if e.get("id") == act and e.get("key")), None) or \
                  next((e.get("key") for e in entries if e.get("key")), None)
        if not key:
            raise RuntimeError("该提供方还没有保存 Key，请先添加一组 Key")
        items = fetch_platform_models(base, key)
        _cache_models(pid, items)
        return {"models": [it["id"] for it in items]}
    base = str(body.get("baseUrl") or "").strip()
    key = str(body.get("apiKey") or "").strip()
    if not base or not key:
        raise RuntimeError("请先填写 Base URL 和 API Key，再拉取模型")
    items = fetch_platform_models(base, key)
    return {"models": [it["id"] for it in items]}


def api_add_provider(body):
    pid = str(body.get("id") or "").strip()
    name = str(body.get("name") or "").strip()[:60]
    base_url = str(body.get("baseUrl") or "").strip().rstrip("/")
    model = str(body.get("model") or "").strip()
    api_key = str(body.get("apiKey") or "").strip()
    set_default = bool(body.get("setDefault"))
    if not re.match(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$", pid):
        raise RuntimeError("提供方 ID 需以英文字母开头，只能包含英文、数字、- 和 _，最长 40 个字符")
    if pid.lower() in RESERVED_PROVIDER_IDS:
        raise RuntimeError(f"「{pid}」是 Codex 保留的提供方 ID，请换一个（例如 maas）")
    if not name:
        raise RuntimeError("请填写提供方显示名称")
    if not api_root(base_url):
        raise RuntimeError("Base URL 无效，需以 http:// 或 https:// 开头（一般填到 /v1）")
    if not model:
        raise RuntimeError("请填写模型编码（Codex 的 model）")
    if len(model) > 150 or re.search(r"[\s\"'\\]", model):
        raise RuntimeError("模型编码格式不正确，不能包含空格或引号")
    if not api_key or len(api_key) < 4 or any(ch in api_key for ch in "\r\n\t"):
        raise RuntimeError("API Key 格式不正确，请重新复制")
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("config.toml 解析失败，无法修改：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    if pid in providers:
        raise RuntimeError(f"config.toml 里已经存在提供方「{pid}」，请换一个 ID")

    cache_items = None
    if is_ant_base(base_url):
        # 创建前先校验 Key 与模型，避免写进去才发现 403 Model not allowed
        cache_items = fetch_platform_models(base_url, api_key)
        ids = [it["id"] for it in cache_items]
        if model not in ids:
            preferred = [i for i in ids if i in ANT_MODEL_MAP]
            suggestion = preferred or [i for i in ids if not any(x in i.lower() for x in ("image", "tts", "audio"))][:8] or ids[:8]
            raise RuntimeError(f"蚂蚁数科 MaaS 不支持模型「{model}」。可用模型：{'、'.join(suggestion)}")
    else:
        # 界面拉取到的模型列表（预设或「从平台拉取模型列表」）全部缓存，稍后一并写入 Codex 模型目录
        raw_models = body.get("models")
        if isinstance(raw_models, list):
            norm = []
            for it in raw_models[:120]:
                mid = str((it.get("id") if isinstance(it, dict) else it) or "").strip()
                if not mid:
                    continue
                hint = GENERIC_MODEL_HINTS.get(mid, {})
                norm.append({
                    "id": mid,
                    "display_name": (str(it.get("display_name")) if isinstance(it, dict) and it.get("display_name") else None) or hint.get("name") or mid,
                    "max_input_tokens": (_to_int(it.get("max_input_tokens")) if isinstance(it, dict) else None) or hint.get("ctx"),
                })
            if norm:
                cache_items = norm
        if not cache_items:
            # 尽力向平台 /models 拉一次；失败不影响创建
            try:
                cache_items = fetch_platform_models(base_url, api_key)
            except Exception as exc:
                log(f"api_add_provider models probe skipped: {exc}")

    old_text = read_text_keep(cp) if cp.exists() else ""
    if not old_text.strip():
        old_text = ""
    new_text = append_provider_block(old_text, pid, name, base_url, api_key)
    if set_default:
        new_text = set_top_level_value(new_text, "model_provider", pid)
        new_text = set_top_level_value(new_text, "model", model)
    new_text, catalog = apply_integration(new_text)
    if set_default:
        new_text = ensure_reasoning_effort(new_text, catalog, model)
        entry = find_catalog_entry(catalog, model)
        ctx_default = _to_int((entry or {}).get("context_window")) or 0
        if ctx_default:
            new_text = set_top_level_value(new_text, "model_context_window", int(ctx_default))
    try:
        check = tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"生成的新 config.toml 未通过校验，已放弃写入：{exc}")
    cp_check = check.get("model_providers", {}).get(pid) if isinstance(check.get("model_providers"), dict) else None
    if not isinstance(cp_check, dict) or cp_check.get("base_url") != base_url or cp_check.get("wire_api") != "responses" \
            or INLINE_FIELD not in cp_check:
        raise RuntimeError("生成的新提供方配置未通过校验，已放弃写入")
    if set_default and (check.get("model_provider") != pid or check.get("model") != model):
        raise RuntimeError("修改默认提供方失败，已放弃写入")
    backup_file(cp, "config.toml")
    atomic_write(cp, new_text)

    if cache_items:
        _cache_models(pid, cache_items)
    # 重新生成一次目录（此时新提供方已在配置里）
    _, catalog = apply_integration(read_text_keep(cp))
    cfg2 = tomllib.loads(read_text_keep(cp))
    if set_default:
        apply_desktop_whitelist_for(cfg2, catalog)

    vault = load_vault()
    entries = vault.setdefault("keys", {}).setdefault(pid, [])
    item = {"id": "k-" + format(now_ms(), "x") + os.urandom(3).hex(), "name": "主 Key", "note": "创建提供方时添加",
            "key": api_key, "createdAt": now_ms(), "lastUsedAt": now_ms()}
    entries.append(item)
    vault.setdefault("active", {})[pid] = item["id"]
    save_vault(vault)
    remember_provider_default(pid, model)

    msg = f"已添加提供方「{name}」并保存了第一组 Key。"
    if set_default:
        entry = find_catalog_entry(catalog, model) or {}
        effort_now = str(cfg2.get("model_reasoning_effort") or entry.get("default_reasoning_level") or "").strip()
        ctx_now = _to_int(cfg2.get("model_context_window")) or _to_int(entry.get("context_window")) or 0
        msg += f"已一键导入到 Codex：默认提供方 {pid}，模型 {model}"
        params = []
        if effort_now:
            params.append(f"推理强度 {effort_now}")
        if ctx_now:
            params.append(f"上下文长度 {ctx_now:,} tokens")
        if params:
            msg += "，模型参数（" + "，".join(params) + "）"
        msg += "，并同步了模型元数据与推理档位。请完全退出并重新打开 Codex 生效。"
    else:
        msg += "Codex 默认提供方没有改动，稍后可在配置里使用它。"
    return _state_with_message(msg)


def api_set_default_provider(body):
    pid = str(body.get("providerId") or "").strip()
    model = str(body.get("model") or "").strip()
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    p = providers.get(pid) if isinstance(providers.get(pid), dict) else ({"name": "OpenAI（内置）"} if pid == "openai" else None)
    if p is None:
        raise RuntimeError(f"config.toml 中不存在提供方 [{pid}]")
    if not model:
        raise RuntimeError("请填写或选择模型编码")
    if len(model) > 150 or re.search(r"[\s\"'\\]", model):
        raise RuntimeError("模型编码格式不正确，不能包含空格或引号")
    if not (str(read_auth_json().get("OPENAI_API_KEY") or "") if pid == "openai" else current_key_for(pid, p)):
        raise RuntimeError("该提供方还没有可用的 Key，请先添加或启用一组 Key")
    check_model_allowed(pid, model, cfg)
    old_model = str(cfg.get("model") or "")
    text = read_text_keep(cp)
    text = set_top_level_value(text, "model_provider", pid)
    text = set_top_level_value(text, "model", model)
    new_text, catalog = apply_integration(text)
    new_text = ensure_reasoning_effort(new_text, catalog, model)
    try:
        check = tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"写入校验失败，已放弃保存：{exc}")
    if check.get("model_provider") != pid or check.get("model") != model:
        raise RuntimeError("修改默认提供方失败，已放弃写入")
    backup_file(cp, "config.toml")
    atomic_write(cp, new_text)
    apply_desktop_whitelist_for(check, catalog)
    name = str(p.get("name") or pid)
    msg = f"已将 Codex 默认提供方设为「{name}」"
    if old_model and old_model != model:
        msg += f"，默认模型从 {old_model} 改为 {model}"
    else:
        msg += f"，默认模型为 {model}"
    msg += "。请完全退出并重新打开 Codex（或新开会话）后生效。"
    return _state_with_message(msg)


def api_set_model(body):
    pid = str(body.get("providerId") or "").strip()
    model = str(body.get("model") or "").strip()
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    providers = cfg.get("model_providers") if isinstance(cfg.get("model_providers"), dict) else {}
    if pid and pid != str(cfg.get("model_provider") or ""):
        raise RuntimeError("只有当前默认提供方才能更改 Codex 默认模型，请先把该提供方设为默认")
    if not model:
        raise RuntimeError("请填写或选择模型编码")
    if len(model) > 150 or re.search(r"[\s\"'\\]", model):
        raise RuntimeError("模型编码格式不正确，不能包含空格或引号")
    check_model_allowed(pid or str(cfg.get("model_provider") or ""), model, cfg)
    old_model = str(cfg.get("model") or "")
    text = read_text_keep(cp)
    text = set_top_level_value(text, "model", model)
    new_text, catalog = apply_integration(text)
    new_text = ensure_reasoning_effort(new_text, catalog, model)
    try:
        check = tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"写入校验失败，已放弃保存：{exc}")
    if check.get("model") != model:
        raise RuntimeError("写入模型失败，已放弃保存")
    backup_file(cp, "config.toml")
    atomic_write(cp, new_text)
    apply_desktop_whitelist_for(check, catalog)
    msg = f"已将 Codex 默认模型从 {old_model or '（未设置）'} 改为 {model}。请完全退出并重新打开 Codex（或新开会话）后生效。"
    return _state_with_message(msg)


def api_import_to_codex_all(body):
    """一键把 Key、提供方、模型、模型参数（推理强度/上下文长度/自动压缩阈值）、
    模型元数据目录与桌面端推理档位全部导入 Codex。"""
    pid = str(body.get("providerId") or "").strip()
    key_id = str(body.get("keyId") or "").strip()
    _, cfg0, err0 = load_config_model()
    if err0:
        raise RuntimeError("无法读取 config.toml：" + err0)
    providers0 = cfg0.get("model_providers") if isinstance(cfg0.get("model_providers"), dict) else {}
    if not pid:
        pid = str(cfg0.get("model_provider") or "").strip()
    if not pid or (pid not in providers0 and pid != "openai"):
        # 找任意一个蚂蚁数科提供方
        pid = next((k for k, v in providers0.items() if isinstance(v, dict) and is_ant_base(v.get("base_url", ""))), "")
    if not pid or (pid not in providers0 and pid != "openai"):
        raise RuntimeError("还没有可导入的提供方。请先点「⚡ 一键接入蚂蚁数科」，粘贴 API Key 并保存。")

    # 1) 写入 Key、确保默认提供方/模型正确、校验/纠正平台模型、同步模型目录与档位
    first = api_insert_to_codex({"providerId": pid, "keyId": key_id} if key_id else {"providerId": pid})

    # 2) 在此基础上显式写入模型参数（推理强度 / 上下文长度 / 自动压缩阈值）
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError("无法读取 config.toml：" + err)
    model = str(cfg.get("model") or "").strip()
    catalog = build_catalog(cfg)
    entry = find_catalog_entry(catalog, model)
    if not isinstance(entry, dict):
        raise RuntimeError(f"模型「{model}」不在模型目录中，无法导入模型参数")
    ms = build_model_settings(cfg, entry, catalog_path(), model)
    supported = [lv["effort"] for lv in ms["supported"]]
    default_effort = ms["defaultReasoning"]
    existing_effort = str(cfg.get("model_reasoning_effort") or "").strip()
    effort = str(body.get("reasoningEffort") or "").strip()
    if not effort:
        effort = existing_effort if existing_effort in supported else default_effort
    if effort not in supported:
        raise RuntimeError("该模型只支持这些推理强度：" + " / ".join(supported))

    max_ctx = ms["contextMax"] or ms["contextCatalog"] or 0
    if "contextWindow" in body:
        raw_ctx = body.get("contextWindow")
        if raw_ctx in (None, ""):
            ctx_val = ms["contextCatalog"] or None
        else:
            ctx_val = _to_int(raw_ctx)
            if ctx_val is None or ctx_val <= 0:
                raise RuntimeError("上下文长度需为正整数 tokens")
    else:
        cur_ctx = ms["contextOverride"]
        ctx_val = cur_ctx if (cur_ctx and (not max_ctx or cur_ctx <= max_ctx)) else (ms["contextCatalog"] or None)
    if ctx_val is not None:
        if ctx_val < 4096:
            raise RuntimeError("上下文长度太小，至少需要 4096 tokens")
        if max_ctx and ctx_val > max_ctx:
            raise RuntimeError(f"上下文长度不能超过模型上限 {max_ctx:,} tokens")
    eff_ctx = ctx_val or ms["contextCatalog"] or 0
    cap = int(eff_ctx * 0.9) if eff_ctx else 0
    if "autoCompactTokenLimit" in body:
        raw_auto = body.get("autoCompactTokenLimit")
        if raw_auto in (None, ""):
            auto_val = None
        else:
            auto_val = _to_int(raw_auto)
            if auto_val is None or auto_val <= 0:
                raise RuntimeError("自动压缩阈值需为正整数 tokens（或留空表示自动）")
    else:
        auto_val = ms["autoOverride"]
        if auto_val is not None and (auto_val <= 0 or (cap and auto_val > cap)):
            auto_val = None
    if auto_val is not None and cap and auto_val > cap:
        raise RuntimeError(f"自动压缩阈值不能超过上下文窗口的 90%（当前最多 {cap:,} tokens）")

    text = read_text_keep(cp)
    text = set_top_level_value(text, "model_reasoning_effort", effort)
    if ctx_val is None:
        text = delete_top_level_key(text, "model_context_window")
    else:
        text = set_top_level_value(text, "model_context_window", int(ctx_val))
    if auto_val is None:
        text = delete_top_level_key(text, "model_auto_compact_token_limit")
    else:
        text = set_top_level_value(text, "model_auto_compact_token_limit", int(auto_val))
    new_text, catalog = apply_integration(text)
    try:
        chk = tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"写入模型参数校验失败，已放弃保存：{exc}")
    if str(chk.get("model_reasoning_effort") or "").strip() != effort:
        raise RuntimeError("写入推理强度失败，已放弃保存")
    if _to_int(chk.get("model_context_window")) != ctx_val:
        raise RuntimeError("写入上下文长度失败，已放弃保存")
    if _to_int(chk.get("model_auto_compact_token_limit")) != auto_val:
        raise RuntimeError("写入自动压缩阈值失败，已放弃保存")
    old_text = read_text_keep(cp)
    if new_text != old_text:
        backup_file(cp, "config.toml")
        atomic_write(cp, new_text)
    levels = [lv["effort"] for lv in entry.get("supported_reasoning_levels") or [] if isinstance(lv, dict)]
    write_desktop_whitelist(levels)

    vault = load_vault()
    p = (cfg.get("model_providers") or {}).get(pid) or {}
    name = str(p.get("name") or ("OpenAI（内置）" if pid == "openai" else pid))
    # 当前实际 Key（脱敏）
    if pid == "openai":
        cur_key = str(read_auth_json().get("OPENAI_API_KEY") or "")
    else:
        cur_key = current_key_for(pid, p)
    mode = "auth_json" if pid == "openai" and "openai" not in (cfg.get("model_providers") or {}) else provider_mode(pid, p)
    place = {"inline": "config.toml → experimental_bearer_token",
             "env": "环境变量 " + str(p.get("env_key") or ""),
             "auth_json": ".codex/auth.json → OPENAI_API_KEY"}.get(mode, "config.toml → experimental_bearer_token")
    entry = find_catalog_entry(catalog, model)
    dname = str((entry or {}).get("display_name") or model)
    lines = [
        f"已一键导入到 Codex：",
        f"• 提供方：{name}（{pid}）",
        f"• Key：{mask_key(cur_key)} 已写入 {place}",
        f"• 模型：{dname}（{model}）",
        f"• 模型参数：推理强度 {effort}，上下文长度 {ctx_val:,} tokens" if ctx_val else f"• 模型参数：推理强度 {effort}，上下文长度沿用模型默认",
    ]
    if auto_val is not None:
        lines[-1] += f"，自动压缩阈值 {auto_val:,} tokens"
    else:
        lines[-1] += "，自动压缩阈值留空（由 Codex 自动）"
    lines.append(f"• 模型元数据：{catalog_path().name}（已写入 model_catalog_json）")
    lines.append(f"• 桌面端推理档位：{' / '.join(levels) if levels else '（沿用默认）'}")
    lines.append("请完全退出并重新打开 Codex 后生效。")
    msg = "\n".join(lines)
    return _state_with_message(msg)


def api_repair_config(body=None):
    """修复损坏的 config.toml（例如 Windows 更新/异常退出导致的 NUL 空字节或语法损坏）。"""
    body = body or {}
    mode = str(body.get("mode") or "auto").strip().lower()
    if mode not in ("auto", "backup", "reset"):
        raise RuntimeError("不支持的修复模式")
    cp = config_path()
    corrupt_bak = backup_file(cp, "config.toml") if cp.exists() else None

    if mode in ("auto", "backup"):
        valid_bak = find_latest_valid_config_backup()
        if valid_bak is not None:
            restored_text = read_text_keep(valid_bak)
            ok, _, verr = _validate_toml_text(restored_text)
            if not ok:
                raise RuntimeError(f"候选备份校验失败：{verr}")
            atomic_write(cp, restored_text)
            auto_heal()
            lines = [
                f"已从最近的有效备份恢复 config.toml：{valid_bak.name}",
            ]
            if corrupt_bak is not None:
                lines.append(f"• 原损坏文件已保留在备份目录：{corrupt_bak.name}")
            lines.append("请回到 Codex 弹窗点击「重试」，或完全退出并重新打开 Codex。")
            return _state_with_message("\n".join(lines))
        if mode == "backup":
            raise RuntimeError("备份目录中未找到有效的 config.toml 历史备份，请选择「清空并重建干净配置」。")

    atomic_write(cp, "")
    lines = ["已隔离损坏的 config.toml 并重建干净配置。"]
    if corrupt_bak is not None:
        lines.append(f"• 原损坏文件已保留在备份目录：{corrupt_bak.name}")
    lines.append("• Key 管理列表里已保存的 Key 仍然保留，之后可随时重新一键导入。")
    lines.append("请回到 Codex 弹窗点击「重试」，或完全退出并重新打开 Codex。")
    return _state_with_message("\n".join(lines))


def api_restore_account(body=None):
    """把 Codex 恢复为账号登录状态：移除工具写入的第三方提供方、模型/模型参数覆盖、
    模型目录、桌面端档位设置与 auth.json 里的 API Key；保留 ChatGPT 登录令牌与 Key 库。"""
    cp, cfg, err = load_config_model()
    vault = load_vault()

    if err:
        # config.toml 已损坏（如 NUL 空字节）：先隔离备份；有有效历史备份时优先从中恢复，
        # 避免直接清空导致 plugins / mcp_servers 等其它配置丢失。
        if cp.exists():
            backup_file(cp, "config.toml")
        restored = ""
        valid_bak = find_latest_valid_config_backup()
        if valid_bak is not None:
            try:
                cand = read_text_keep(valid_bak)
                ok, _, _ = _validate_toml_text(cand)
                if ok:
                    restored = cand
            except Exception:
                restored = ""
        atomic_write(cp, restored)

    text = read_text_keep(cp) if cp.exists() else ""
    providers = {}
    if text.strip():
        try:
            parsed = tomllib.loads(text)
            if isinstance(parsed.get("model_providers"), dict):
                providers = parsed["model_providers"]
        except Exception:
            providers = {}
    managed = set((vault.get("keys") or {}).keys())
    for pid, p in providers.items():
        if isinstance(p, dict) and (INLINE_FIELD in p or is_ant_base(p.get("base_url", ""))):
            managed.add(pid)

    removed = []
    if text.strip():
        for pid in list(managed):
            if pid in providers:
                text = remove_provider_block(text, pid)
                removed.append(pid)
        for key in ("model", "model_provider", "model_reasoning_effort", "model_context_window",
                    "model_auto_compact_token_limit", "model_catalog_json", "disable_response_storage"):
            text = delete_top_level_key(text, key)
        text = remove_desktop_reasoning_whitelist(text)
        try:
            if text.strip():
                tomllib.loads(text)
        except Exception as exc:
            raise RuntimeError("恢复后的 config.toml 校验失败，已放弃：" + str(exc))
        old = read_text_keep(cp)
        if text != old:
            backup_file(cp, "config.toml")
            atomic_write(cp, text)

    # 工具曾在 env 模式下写入的环境变量也一并清理
    for pid in removed:
        p = providers.get(pid)
        if isinstance(p, dict) and p.get("env_key") and provider_mode(pid, p) == "env":
            try:
                remove_user_env(str(p.get("env_key")))
            except Exception:
                pass

    # auth.json：只移除 API Key，保留 ChatGPT 的 OAuth 令牌（账号登录态）
    ap = auth_path()
    auth_msg = "当前没有 auth.json；重启 Codex 后按界面提示用 ChatGPT 账号登录即可。"
    if ap.exists():
        try:
            data = json.loads(ap.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict) and "OPENAI_API_KEY" in data:
            data.pop("OPENAI_API_KEY", None)
            backup_file(ap, "auth.json")
            if data:
                atomic_write(ap, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                auth_msg = "已从 auth.json 移除 OPENAI_API_KEY（保留 ChatGPT 账号登录令牌）。"
            else:
                try:
                    ap.unlink()
                except Exception:
                    pass
                auth_msg = "已移除 auth.json 里的 API Key（原文件仅含 API Key，已删除该文件）。"
        elif isinstance(data, dict) and any(k in data for k in ("tokens", "access_token", "id_token", "refresh_token")):
            auth_msg = "auth.json 里的 ChatGPT 账号登录令牌已保留。"
        else:
            auth_msg = "auth.json 中没有 API Key。"

    # 桌面端推理档位设置恢复默认（新版桌面端 SQLite + 旧版 JSON 都清理）
    atom_msg = ""
    if _sqlite_delete_atoms(["enabled-reasoning-efforts", "show-ultra-in-model-picker-slider"]):
        atom_msg = "已清除工具写入的桌面端推理档位设置。"
    gp = global_state_path()
    if gp.exists():
        try:
            gs = json.loads(gp.read_text(encoding="utf-8"))
            atoms = gs.get("electron-persisted-atom-state") if isinstance(gs, dict) else None
            changed = False
            if isinstance(atoms, dict):
                for k in ("enabled-reasoning-efforts", "show-ultra-in-model-picker-slider"):
                    if k in atoms:
                        atoms.pop(k, None)
                        changed = True
            if changed:
                backup_file(gp, ".codex-global-state.json")
                atomic_write(gp, json.dumps(gs, ensure_ascii=False, separators=(",", ":")))
                atom_msg = "已清除工具写入的桌面端推理档位设置。"
        except Exception as exc:
            log(f"restore atoms: {exc}")

    vault["active"] = {}
    save_vault(vault)

    lines = ["已恢复 Codex 到账号登录状态："]
    lines.append(f"• 已移除第三方提供方配置：{'、'.join(removed) if removed else '无'}")
    lines.append("• 已清除 model / model_provider / 推理强度 / 上下文长度 / 自动压缩阈值 / 模型目录等覆盖项")
    lines.append("• " + auth_msg)
    if atom_msg:
        lines.append("• " + atom_msg)
    lines.append("• Key 管理列表里的 Key 仍然保留，之后可随时重新「一键导入到 Codex」")
    lines.append("请完全退出并重新打开 Codex；如果界面显示未登录，直接用 ChatGPT 账号正常登录即可回到最初的账号使用状态。")
    return _state_with_message("\n".join(lines))


def api_model_settings(body):
    cp, cfg, err = load_config_model()
    if err:
        raise RuntimeError(err)
    if not cp.exists():
        raise RuntimeError("未找到 config.toml，无法保存模型参数")
    model = str(cfg.get("model") or "").strip()
    if not model:
        raise RuntimeError("Codex 当前没有设置默认模型，无法读取模型特性")
    catalog = build_catalog(cfg)
    cpath = write_catalog(catalog)
    entry = find_catalog_entry(catalog, model)
    if not isinstance(entry, dict):
        raise RuntimeError("当前模型不在模型目录中，无法按模型特性保存参数")
    ms = build_model_settings(cfg, entry, cpath, model)
    supported = [lv["effort"] for lv in ms["supported"]]
    default_effort = ms["defaultReasoning"]
    effort = str(body.get("reasoningEffort") or "").strip() or default_effort
    if effort not in supported:
        raise RuntimeError("该模型只支持这些推理强度：" + " / ".join(supported))
    raw_ctx = body.get("contextWindow")
    ctx_val = None
    if raw_ctx not in (None, ""):
        ctx_val = _to_int(raw_ctx)
        if ctx_val is None or ctx_val <= 0:
            raise RuntimeError("上下文长度需为正整数 tokens")
        if ctx_val < 4096:
            raise RuntimeError("上下文长度太小，至少需要 4096 tokens")
        max_ctx = ms["contextMax"] or ms["contextCatalog"]
        if max_ctx and ctx_val > max_ctx:
            raise RuntimeError(f"上下文长度不能超过模型上限 {max_ctx:,} tokens")
    eff_ctx = ctx_val or ms["contextCatalog"] or 0
    raw_auto = body.get("autoCompactTokenLimit")
    auto_val = None
    if raw_auto not in (None, ""):
        auto_val = _to_int(raw_auto)
        if auto_val is None or auto_val <= 0:
            raise RuntimeError("自动压缩阈值需为正整数 tokens（或留空表示自动）")
        cap = int(eff_ctx * 0.9) if eff_ctx else 0
        if auto_val > cap:
            raise RuntimeError(f"自动压缩阈值不能超过上下文窗口的 90%（当前最多 {cap:,} tokens）")
    text = read_text_keep(cp)
    # 显式写入：Codex 在缺省时会把 reasoning effort 当成 none，不会自动取模型默认档
    text = set_top_level_value(text, "model_reasoning_effort", effort)
    if ctx_val is None:
        text = delete_top_level_key(text, "model_context_window")
    else:
        text = set_top_level_value(text, "model_context_window", int(ctx_val))
    if auto_val is None:
        text = delete_top_level_key(text, "model_auto_compact_token_limit")
    else:
        text = set_top_level_value(text, "model_auto_compact_token_limit", int(auto_val))
    new_text, catalog = apply_integration(text)
    try:
        chk = tomllib.loads(new_text)
    except Exception as exc:
        raise RuntimeError(f"写入校验失败，已放弃保存：{exc}")
    chk_effort = str(chk.get("model_reasoning_effort") or "").strip()
    if chk_effort != effort:
        raise RuntimeError("写入推理强度失败，已放弃保存")
    if _to_int(chk.get("model_context_window")) != ctx_val:
        raise RuntimeError("写入上下文长度失败，已放弃保存")
    if _to_int(chk.get("model_auto_compact_token_limit")) != auto_val:
        raise RuntimeError("写入自动压缩阈值失败，已放弃保存")
    if new_text != read_text_keep(cp):
        backup_file(cp, "config.toml")
        atomic_write(cp, new_text)
    # 把当前模型支持的档位写入 Codex 桌面端设置，保证界面滑块里都能选到
    write_desktop_whitelist([lv["effort"] for lv in entry.get("supported_reasoning_levels") or [] if isinstance(lv, dict)])
    parts = [f"推理强度 {effort}"]
    if ctx_val is not None:
        parts.append(f"上下文长度 {ctx_val:,} tokens")
    elif ms["contextCatalog"]:
        parts.append(f"上下文长度沿用模型默认 {ms['contextCatalog']:,} tokens")
    if auto_val is not None:
        parts.append(f"自动压缩阈值 {auto_val:,} tokens")
    msg = "已导入模型参数到 Codex：" + "，".join(parts) + "。已同步模型元数据与桌面端推理档位，请完全退出并重新打开 Codex 生效。"
    return _state_with_message(msg)


def api_open_dir(body):
    which = str(body.get("which") or "codex")
    target = backup_dir() if which == "backup" else codex_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target))
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except Exception as exc:
        raise RuntimeError(f"打开目录失败：{exc}")
    return {"ok": True}


# ----------------------------------------------------------------------------
# HTTP 服务
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "CodexKeyManager/" + VERSION

    def log_message(self, fmt, *args):
        log("http: " + (fmt % args))

    def _send(self, status, body, ctype):
        data = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def send_json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def read_json(self):
        length = _to_int(self.headers.get("Content-Length")) or 0
        if length > MAX_BODY:
            raise RuntimeError("请求体过大")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8", "replace") or "{}")
        except Exception:
            raise RuntimeError("请求体不是合法的 JSON")
        return data if isinstance(data, dict) else {}

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path in ("/", "/index.html"):
                if not INDEX_PATH.exists():
                    self._send(500, "index.html 缺失，请重新安装软件", "text/plain; charset=utf-8")
                    return
                self._send(200, INDEX_PATH.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self.send_json(build_state())
            elif path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._send(404, "not found", "text/plain; charset=utf-8")
        except Exception as exc:
            log(f"GET {path} error: {exc!r}")
            self.send_json({"error": str(exc)}, 400)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        routes = {
            "/api/switch": api_switch,
            "/api/keys/insert-to-codex": api_insert_to_codex,
            "/api/import-to-codex": api_import_to_codex_all,
            "/api/restore-account": api_restore_account,
            "/api/repair-config": api_repair_config,
            "/api/keys/add": api_add_key,
            "/api/keys/delete": api_delete_key,
            "/api/keys/import-current": api_import_current,
            "/api/provider/clear-key": api_clear_provider_key,
            "/api/provider/delete": api_delete_provider,
            "/api/provider/models": api_provider_models,
            "/api/provider/set-default": api_set_default_provider,
            "/api/providers/add": api_add_provider,
            "/api/model": api_set_model,
            "/api/model-settings": api_model_settings,
            "/api/codex-dir": api_set_codex_dir,
            "/api/open-dir": api_open_dir,
        }
        fn = routes.get(path)
        if not fn:
            self.send_json({"error": "接口不存在"}, 404)
            return
        try:
            body = self.read_json()
            result = fn(body)
            self.send_json(result)
        except RuntimeError as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception as exc:
            log(f"POST {path} error: {exc!r}")
            self.send_json({"error": f"操作失败：{exc}"}, 400)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def find_browser():
    env = os.environ
    candidates = []
    if os.name == "nt":
        for base in (env.get("ProgramFiles(x86)"), env.get("ProgramFiles"), env.get("LOCALAPPDATA")):
            if not base:
                continue
            candidates += [
                Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def existing_instance(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
            return isinstance(data, dict) and str(data.get("appVersion", "")).startswith("2.") and "vaultPath" in data
    except Exception:
        return False


def launch_window(url):
    exe = find_browser()
    if exe:
        profile = data_dir() / "window-profile-v2"
        profile.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1260,880",
                              "--no-first-run", "--no-default-browser-check"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception as exc:
            log(f"launch browser app mode failed: {exc}")
    try:
        webbrowser.open(url)
    except Exception as exc:
        log(f"webbrowser.open failed: {exc}")


def _fatal_box(text):
    try:
        ctypes.windll.user32.MessageBoxW(0, str(text), "Codex Key 管理器", 0x10)
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="Codex Key 管理器 · 蚂蚁数科 MaaS 支持版")
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    try:
        data_dir().mkdir(parents=True, exist_ok=True)
        backup_dir().mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    # 已有 v2 实例在跑：直接打开窗口
    if existing_instance(args.port):
        if not args.no_browser:
            launch_window(f"http://127.0.0.1:{args.port}")
        return

    try:
        auto_heal()
    except Exception as exc:
        log(f"auto_heal outer: {exc}")

    httpd = None
    port = args.port
    for p in range(args.port, args.port + 30):
        try:
            httpd = Server(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        _fatal_box("无法启动本地服务：端口被占用。")
        return

    url = f"http://127.0.0.1:{port}"
    log(f"server started at {url}")
    if not args.no_browser:
        threading.Timer(0.5, lambda: launch_window(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
