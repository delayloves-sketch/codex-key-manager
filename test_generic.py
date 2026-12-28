# -*- coding: utf-8 -*-
import json, os, re, shutil, sqlite3, subprocess, sys, time, urllib.request, urllib.error
from pathlib import Path

BASE = Path(__file__).resolve().parent / "testrun_generic"
if BASE.exists():
    shutil.rmtree(BASE, ignore_errors=True)
CODEX = BASE / "codex"
DATA = BASE / "data"
CODEX.mkdir(parents=True)
DATA.mkdir(parents=True)
(CODEX / "config.toml").write_text('[desktop]\nfollowUpQueueMode = "steer"\n', encoding="utf-8")
(DATA / "settings.json").write_text(json.dumps({"codex_dir": str(CODEX)}, ensure_ascii=False), encoding="utf-8")

# 模拟新版 Codex 桌面端（26.1218+）的 SQLite global state
GLOBAL_SQLITE = CODEX / ".codex-global-state.sqlite"
_con = sqlite3.connect(GLOBAL_SQLITE)
_con.execute("CREATE TABLE settings (scope TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, "
             "PRIMARY KEY (scope, key)) WITHOUT ROWID")
_con.execute("INSERT INTO settings VALUES ('global', 'electron-persisted-atom-state', '{}')")
_con.commit()
_con.close()

env = os.environ.copy()
env["CODEX_KEY_MANAGER_DATA"] = str(DATA)
env["PYTHONIOENCODING"] = "utf-8"
PORT = 18791
proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "app.py"), "--no-browser", "--port", str(PORT)],
                        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")


def call(path, body=None, timeout=30):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            try: return r.status, json.loads(raw)
            except Exception: return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try: return e.code, json.loads(raw)
        except Exception: return e.code, raw


def wait_up():
    for _ in range(50):
        try:
            st, d = call("/api/state", timeout=1)
            if st == 200 and isinstance(d, dict) and "providers" in d:
                return d
        except Exception:
            pass
        time.sleep(0.2)
    raise SystemExit("server not up")


try:
    d0 = wait_up()
    print("[initial] providers:", [p["id"] for p in d0["providers"]])
    # 1) 添加第一个第三方 API：DeepSeek（多个模型）
    st, d = call("/api/providers/add", {"id": "deepseek", "name": "DeepSeek", "baseUrl": "https://api.deepseek.com",
                                        "model": "deepseek-flash", "apiKey": "sk-dummy-deepseek", "setDefault": True,
                                        "models": ["deepseek-flash", "deepseek-v4-pro"]})
    print("[add deepseek]", st, (d.get("message") or json.dumps(d, ensure_ascii=False)).replace("\n", " | ")[:240])
    assert st == 200, d
    # 2) 添加第二个第三方 API：Kimi（不设为默认）
    st, d = call("/api/providers/add", {"id": "kimi", "name": "Kimi（月之暗面）", "baseUrl": "https://api.moonshot.cn/v1",
                                        "model": "kimi-k3.1-pro", "apiKey": "sk-dummy-kimi", "setDefault": False,
                                        "models": ["kimi-k3.1-pro", "kimi-k2.7-code"]})
    print("[add kimi]", st, (d.get("message") or json.dumps(d, ensure_ascii=False)).replace("\n", " | ")[:240])
    assert st == 200, d
    cfg_text = (CODEX / "config.toml").read_text(encoding="utf-8")
    assert "[model_providers.deepseek]" in cfg_text and "[model_providers.kimi]" in cfg_text
    assert 'model_provider = "deepseek"' in cfg_text and 'model = "deepseek-flash"' in cfg_text
    assert ("sk-dummy-deepseek" in cfg_text) and ("sk-dummy-kimi" in cfg_text)
    st, d = call("/api/state")
    provs = [p["id"] for p in d["providers"]]
    print("[state providers]", provs, "| catalogModels:", d["catalogModels"])
    assert provs == ["deepseek", "kimi"]
    for provider in d["providers"]:
        for saved_key in provider["keys"]:
            assert saved_key["hint"] == "********"
        assert provider["current"]["hint"] in ("", "********")
    deepseek = next(provider for provider in d["providers"] if provider["id"] == "deepseek")
    st, _ = call("/api/keys/reveal", {"providerId": "deepseek", "keyId": deepseek["keys"][0]["id"]})
    assert st == 404
    for slug in ("deepseek-flash", "deepseek-v4-pro", "kimi-k3.1-pro", "kimi-k2.7-code"):
        assert slug in d["catalogModels"], slug
    assert d["modelSettings"]["catalogFound"] and [x["effort"] for x in d["modelSettings"]["supported"]] == ["low", "medium", "high"]

    cat = json.loads((DATA / "models-catalog.json").read_text(encoding="utf-8"))
    vis = {m["slug"]: m.get("visibility") for m in cat["models"]}
    assert vis.get("deepseek-flash") == "list" and vis.get("kimi-k2.7-code") == "list"
    # The public repository intentionally ships without proprietary built-in model data.
    assert "gpt-6.3-astra" not in vis
    assert all(m.get("comp_hash") == "3000" for m in cat["models"] if m["slug"].startswith(("deepseek-", "kimi-")))

    # 3) 一键导入到 Kimi，并写模型参数
    st, d = call("/api/import-to-codex", {"providerId": "kimi", "reasoningEffort": "medium", "contextWindow": 131072,
                                           "autoCompactTokenLimit": 100000}, timeout=30)
    print("[import kimi]", st, (d.get("message") or json.dumps(d, ensure_ascii=False)).replace("\n", " | ")[:400])
    assert st == 200, d
    cfg_text = (CODEX / "config.toml").read_text(encoding="utf-8")
    assert 'model_provider = "kimi"' in cfg_text and 'model = "kimi-k3.1-pro"' in cfg_text
    assert 'model_reasoning_effort = "medium"' in cfg_text and 'model_context_window = 131072' in cfg_text
    assert "[model_providers.deepseek]" in cfg_text  # 另一个提供方仍保留
    con = sqlite3.connect(GLOBAL_SQLITE)
    row = con.execute("SELECT value FROM settings WHERE scope='atom' AND key='enabled-reasoning-efforts'").fetchone()
    con.close()
    assert row and json.loads(row[0]) == ["low", "medium", "high"], row
    print("[sqlite atom whitelist] OK:", row[0])

    # 4) 恢复账号登录状态
    (CODEX / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "sk-dummy", "tokens": {"id_token": "id", "access_token": "at", "refresh_token": "rt", "account_id": "acc"}}), encoding="utf-8")
    st, d = call("/api/restore-account", {})
    print("[restore-account]", st)
    print((d.get("message") or json.dumps(d, ensure_ascii=False)).replace("\n", " | ")[:600])
    assert st == 200, d
    cfg_text = (CODEX / "config.toml").read_text(encoding="utf-8")
    assert "[model_providers.deepseek]" not in cfg_text and "[model_providers.kimi]" not in cfg_text
    for k in ("model_provider", "model_catalog_json", "model_reasoning_effort", "model_context_window", "model_auto_compact_token_limit"):
        assert not re.search(rf"^{k}\s*=", cfg_text, re.M), k
    auth = json.loads((CODEX / "auth.json").read_text(encoding="utf-8"))
    assert "OPENAI_API_KEY" not in auth and auth.get("tokens", {}).get("id_token") == "id"
    gs = json.loads((CODEX / ".codex-global-state.json").read_text(encoding="utf-8"))
    assert "enabled-reasoning-efforts" not in (gs.get("electron-persisted-atom-state") or {})
    con = sqlite3.connect(GLOBAL_SQLITE)
    row = con.execute("SELECT value FROM settings WHERE scope='atom' AND key='enabled-reasoning-efforts'").fetchone()
    con.close()
    assert row is None, "sqlite atom should be cleared on restore-account"
    print("[sqlite atom cleared on restore] OK")
    vault = json.loads((DATA / "vault.json").read_text(encoding="utf-8"))
    assert set(vault["keys"].keys()) >= {"deepseek", "kimi"} and vault["active"] == {}
    print("[after restore config]\n" + "\n".join(cfg_text.splitlines()[:8]))
    # 5) 模拟新版 Codex 的 config.toml（UTF-8 BOM + CRLF + [[array_of_tables]] + 带中括号路径表头）
    modern_cfg = (
        "\ufeff"
        '[[skills.config]]\r\n'
        'name = "demo-skill"\r\n'
        'enabled = true\r\n\r\n'
        '[projects."C:\\\\Users\\\\mo\\\\[work]"]\r\n'
        'trust_level = "trusted"\r\n'
    )
    (CODEX / "config.toml").write_bytes(modern_cfg.encode("utf-8"))
    st, d = call("/api/providers/add", {"id": "testprov", "name": "TestProv", "baseUrl": "https://api.example.com/v1",
                                        "model": "deepseek-chat", "apiKey": "sk-dummy-testprov", "setDefault": True,
                                        "models": ["deepseek-chat"]})
    assert st == 200, d
    raw_after = (CODEX / "config.toml").read_bytes()
    assert not raw_after.startswith(b"\xef\xbb\xbf"), "BOM should be stripped on rewrite"
    assert b"\r\n" in raw_after and b"\r\n" == b"\r\n"
    text_after = raw_after.decode("utf-8")
    assert "[[skills.config]]" in text_after and '[projects."C:\\\\Users\\\\mo\\\\[work]"]' in text_after
    assert "\n" not in text_after.replace("\r\n", ""), "mixed line endings detected"
    import tomllib
    parsed_after = tomllib.loads(text_after)
    assert parsed_after.get("model_provider") == "testprov"
    assert parsed_after.get("skills", {}).get("config", [{}])[0].get("name") == "demo-skill"
    print("[modern toml + BOM + CRLF] OK")

    # 6) 模拟 Windows Codex 更新导致的 NUL (0x00) 空字节损坏（3123 字节）并用有效备份一键修复
    (CODEX / "config.toml").write_bytes(b"\x00" * 3123)
    st, d = call("/api/state")
    assert st == 200, d
    assert d["configCorrupted"] is True and d["configHasNul"] is True
    assert "NUL" in (d["configError"] or "")
    assert d["validBackupName"].endswith(".bak") and not d["validBackupName"].endswith(".corrupt.bak")
    st, d = call("/api/repair-config", {"mode": "backup"})
    assert st == 200, d
    assert d["configError"] is None and d["configCorrupted"] is False
    corrupt_baks = list((DATA / "backups").glob("config.toml-*.corrupt.bak"))
    assert corrupt_baks, "corrupt config.toml should be preserved as .corrupt.bak"
    print("[repair from backup] OK:", d.get("message", "").splitlines()[0])

    # 7) 无有效备份时：损坏文件走 reset 重建，以及损坏状态下仍可“恢复账号登录”
    for bak in (DATA / "backups").glob("config.toml-*.bak"):
        bak.unlink()
    (CODEX / "config.toml").write_bytes(b"\x00" * 3123)
    st, d = call("/api/state")
    assert st == 200 and d["configCorrupted"] is True and d["validBackupName"] == ""
    st, d = call("/api/repair-config", {"mode": "reset"})
    assert st == 200 and d["configError"] is None
    assert (CODEX / "config.toml").read_text(encoding="utf-8") == ""
    print("[repair reset] OK")

    (CODEX / "config.toml").write_bytes(b"\x00" * 512)
    st, d = call("/api/restore-account", {})
    assert st == 200 and d["configError"] is None
    print("[restore-account on corrupt config] OK")

    # 8) Codex 0.180+：模型目录为空时不得再写 model_catalog_json，否则启动报
    #    "model_catalog_json ... must contain at least one model"
    import tomllib
    (CODEX / "config.toml").write_text('model = "gpt-6.3-astra"\nmodel_provider = "openai"\n', encoding="utf-8")
    cat_file = DATA / "models-catalog.json"
    if cat_file.exists():
        cat_file.unlink()
    st, d = call("/api/providers/add", {"id": "localx", "name": "LocalX", "baseUrl": "http://127.0.0.1:1/v1",
                                        "model": "local-model", "apiKey": "sk-dummy-localx", "setDefault": False,
                                        "models": []})
    assert st == 200, d
    cfg_after = tomllib.loads((CODEX / "config.toml").read_text(encoding="utf-8"))
    assert "model_catalog_json" not in cfg_after, "empty catalog must not be referenced"
    assert cfg_after.get("model_provider") == "openai"
    assert "localx" in (cfg_after.get("model_providers") or {})
    cat_now = json.loads(cat_file.read_text(encoding="utf-8")) if cat_file.exists() else {"models": []}
    assert not cat_now.get("models"), cat_now
    print("[empty catalog guard] OK: model_catalog_json removed")

    st, d = call("/api/provider/delete", {"providerId": "localx"})
    assert st == 200, d
    cfg_after = tomllib.loads((CODEX / "config.toml").read_text(encoding="utf-8"))
    assert "model_catalog_json" not in cfg_after and "localx" not in (cfg_after.get("model_providers") or {})
    print("[delete last provider keeps config valid] OK")

    # 9) 模块级验证：SQLite atom 的写入/读取/删除（新版桌面端 26.1218+ 存储）
    import importlib.util
    spec = importlib.util.spec_from_file_location("ckm_under_test", Path(__file__).resolve().parent / "app.py")
    ckm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ckm)
    os.environ["CODEX_HOME"] = str(CODEX)
    os.environ["CODEX_KEY_MANAGER_DATA"] = str(DATA)
    assert ckm.write_desktop_whitelist(["high", "low", "medium"]) is True
    assert ckm.desktop_whitelist_from_state() == ["low", "medium", "high"]
    con = sqlite3.connect(GLOBAL_SQLITE)
    row = con.execute("SELECT value FROM settings WHERE scope='atom' AND key='enabled-reasoning-efforts'").fetchone()
    con.close()
    assert row and json.loads(row[0]) == ["low", "medium", "high"], row
    assert ckm._sqlite_delete_atoms(["enabled-reasoning-efforts"]) is True
    con = sqlite3.connect(GLOBAL_SQLITE)
    row = con.execute("SELECT value FROM settings WHERE scope='atom' AND key='enabled-reasoning-efforts'").fetchone()
    con.close()
    assert row is None
    assert ckm.desktop_whitelist_from_state() == ["low", "medium", "high"]  # SQLite 无值时回退 JSON
    print("[sqlite atom read/write/delete] OK")

    print("ALL GENERIC TESTS PASSED")
finally:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
