# -*- coding: utf-8 -*-
import json, os, re, shutil, subprocess, sys, time, urllib.request, urllib.error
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
    vault = json.loads((DATA / "vault.json").read_text(encoding="utf-8"))
    assert set(vault["keys"].keys()) >= {"deepseek", "kimi"} and vault["active"] == {}
    print("[after restore config]\n" + "\n".join(cfg_text.splitlines()[:8]))
    print("ALL GENERIC TESTS PASSED")
finally:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
