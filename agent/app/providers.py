"""v2.2 LLM providers: OpenAI-compatible endpoints the router can use.

Config (no secrets) lives in /data/providers.json. API keys are encrypted with the vault's Fernet key in
/data/providers.enc and only ever leave this module masked (last 4) or as an HTTP header / child env var.
Usage per provider+model per month lives in /data/usage.json (admin-only).
"""
import json
import threading
import time

import httpx
from cryptography.fernet import InvalidToken

from .config import DATA_DIR, FREELLMAPI_URL, FREELLMAPI_KEY

CFG_FILE = DATA_DIR / "providers.json"
KEYS_FILE = DATA_DIR / "providers.enc"
USAGE_FILE = DATA_DIR / "usage.json"
_lock = threading.Lock()

BUILTINS = {
    "freellmapi": {"name": "FreeLLMAPI (router container)", "base_url": FREELLMAPI_URL.rstrip("/") + "/v1", "enabled": True,
                   "note": "Default. Key comes from FREELLMAPI_KEY in .env unless you paste one here."},
    "nvidia": {"name": "NVIDIA NIM", "base_url": "https://integrate.api.nvidia.com/v1", "enabled": False,
               "note": "Key from build.nvidia.com"},
    "gemini": {"name": "Google Gemini (AI Studio)", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "enabled": True, "note": "v2.5: key from aistudio.google.com (free tier). Also used by DeepSeek Harness."},
    "openrouter-direct": {"name": "OpenRouter (direct)", "base_url": "https://openrouter.ai/api/v1", "enabled": False},
    "xingchi": {"name": "XingChi API (coding clients only)", "base_url": "https://api.xingchiapi.com/v1", "enabled": False,
                "note": "v2.7: only accepts coding CLIs (Codex, Claude Code...), not chat/SDK calls. Used by the codex agent."},
    "relay": {"name": "Relay (codex-relay.codes) - Claude", "base_url": "https://codex-relay.codes/v1", "enabled": True,
              "note": "One key for Claude / GPT / Gemini. OpenAI-compatible (chat + responses). Key from codex-relay.codes > Keys."},
    "groq-direct": {"name": "Groq (direct)", "base_url": "https://api.groq.com/openai/v1", "enabled": False},
    "cerebras": {"name": "Cerebras", "base_url": "https://api.cerebras.ai/v1", "enabled": False,
                 "note": "Key from cloud.cerebras.ai (free 5 USD credits)"},
    "cloudflare": {"name": "Cloudflare Workers AI", "base_url": "https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1",
                   "enabled": False, "note": "Workers AI token; free daily allowance"},
    "ollama-local": {"name": "Local Ollama", "base_url": "http://ollama:11434/v1", "enabled": False, "locked": True,
                     "note": "Disabled: needs a server with at least 16 GB RAM."},
}
# 2026-12-03 owner: LS AI X runs on ONE model only (XingChi gpt-6.1-sol through Codex). Every other provider
# (Gemini, OpenRouter/Claude Code, NVIDIA, Cerebras, Groq, Cloudflare, Ollama) is switched off here and hidden from
# Admin > Providers. Code stays so it can be turned back on with LSAIX_ALLOWED_PROVIDERS in .env.
import os as _os
ALLOWED = {x.strip() for x in _os.getenv("LSAIX_ALLOWED_PROVIDERS", "xingchi,relay").split(",") if x.strip()}
INTERNAL = {"freellmapi"}  # internal router container: never shown or selectable; only the legacy v2.1 path may use it


def allowed(pid):
    return pid in ALLOWED


DEFAULTS = {"budget_usd": 0, "req_cap": 0, "prices": {}}  # 0 = no limit; prices: {model: {"in": $/1M, "out": $/1M}}


def _read(f, default):
    try:
        return json.loads(f.read_text())
    except Exception:
        return default


def _write(f, d):
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1))
    tmp.chmod(0o600)
    tmp.replace(f)


# ---------------- keys (encrypted) ----------------
def _keys():
    import os

def _key(name, default=""):
    """Public edition: provider keys come from environment variables only."""
    return os.environ.get(name, default)
    if not KEYS_FILE.exists():
        return {}
    try:
        return json.loads(_key().decrypt(KEYS_FILE.read_bytes()))
    except (InvalidToken, ValueError):
        return {}


def set_key(pid, key):
    import os

def _key(name, default=""):
    """Public edition: provider keys come from environment variables only."""
    return os.environ.get(name, default)
    with _lock:
        k = _keys()
        if key:
            k[pid] = key.strip()
        else:
            k.pop(pid, None)
        KEYS_FILE.write_bytes(_key().encrypt(json.dumps(k).encode()))
        KEYS_FILE.chmod(0o600)


def key_for(pid):
    k = _keys().get(pid, "")
    if not k and pid == "freellmapi":
        k = FREELLMAPI_KEY
    return k


def all_key_values():
    """For vault.scrub: provider keys must never appear in tool output either."""
    return [v for v in _keys().values() if v] + ([FREELLMAPI_KEY] if FREELLMAPI_KEY else [])


def _mask(k):
    return ("•••• " + k[-4:]) if k else ""


# ---------------- config ----------------
def _cfg():
    saved = _read(CFG_FILE, {})
    out = {}
    for pid, b in BUILTINS.items():
        out[pid] = {**DEFAULTS, **b, **saved.get(pid, {}), "id": pid, "builtin": True}
        if b.get("locked"):
            out[pid]["enabled"] = False
        if pid == "freellmapi":
            out[pid]["base_url"] = b["base_url"]  # follows FREELLMAPI_URL
    for pid, p in saved.items():
        if pid not in BUILTINS and not p.get("_deleted"):
            out[pid] = {**DEFAULTS, **p, "id": pid, "builtin": False}
    return out


def get(pid):
    return _cfg().get(pid)


def upsert(p):
    pid = (p.get("id") or "").strip().lower().replace(" ", "-")
    if not pid or "/" in pid:
        raise ValueError("bad provider id")
    if pid not in BUILTINS and not str(p.get("base_url", "")).startswith(("http://", "https://")):
        raise ValueError("base_url must start with http(s)://")
    if pid not in ALLOWED:
        raise ValueError(f"provider {pid} is not enabled (add it to LSAIX_ALLOWED_PROVIDERS in .env)")
    if BUILTINS.get(pid, {}).get("locked") and p.get("enabled"):
        raise ValueError(BUILTINS[pid]["note"])
    allowed = ("name", "base_url", "enabled", "budget_usd", "req_cap", "prices", "note")
    with _lock:
        saved = _read(CFG_FILE, {})
        cur = saved.get(pid, {})
        cur.update({k: v for k, v in p.items() if k in allowed})
        cur.pop("_deleted", None)
        if pid == "freellmapi":
            cur.pop("base_url", None)
        saved[pid] = cur
        _write(CFG_FILE, saved)
    return get(pid)


def delete(pid):
    if pid in BUILTINS:
        raise ValueError("built-in providers can only be disabled")
    with _lock:
        saved = _read(CFG_FILE, {})
        saved.pop(pid, None)
        _write(CFG_FILE, saved)
    set_key(pid, "")


def list_public():
    keys = _keys()
    out = []
    month = usage_month()
    for pid, p in _cfg().items():
        if not allowed(pid):
            continue
        k = keys.get(pid) or (FREELLMAPI_KEY if pid == "freellmapi" else "")
        u = month.get(pid, {})
        out.append({**{x: p.get(x) for x in ("id", "name", "base_url", "enabled", "budget_usd", "req_cap", "prices",
                                              "note", "builtin", "locked")},
                    "key": _mask(k), "key_source": "admin" if keys.get(pid) else ("env" if k else ""),
                    "month_requests": sum(m.get("requests", 0) for m in u.values()),
                    "month_cost": round(sum(m.get("cost", 0) for m in u.values()), 4)})
    return out


def usable(pid):
    """(ok, reason). Enabled, has a key (except local), under budget and request cap this month."""
    p = get(pid)
    if not p:
        return False, "unknown provider"
    if not allowed(pid) and pid not in INTERNAL:
        return False, "not enabled (LSAIX_ALLOWED_PROVIDERS)"
    if not p.get("enabled"):
        return False, "disabled"
    if not key_for(pid) and pid not in ("ollama-local",):
        return False, "no API key"
    u = usage_month().get(pid, {})
    reqs = sum(m.get("requests", 0) for m in u.values())
    cost = sum(m.get("cost", 0) for m in u.values())
    if p.get("req_cap") and reqs >= float(p["req_cap"]):
        return False, f"monthly request cap reached ({reqs}/{p['req_cap']})"
    if p.get("budget_usd") and cost >= float(p["budget_usd"]):
        return False, f"monthly budget reached (${cost:.2f}/${p['budget_usd']})"
    return True, ""


# ---------------- usage ----------------
def _month():
    return time.strftime("%Y-%m", time.gmtime())


def usage_month(month=None):
    return _read(USAGE_FILE, {}).get(month or _month(), {})


def usage_all():
    return _read(USAGE_FILE, {})


def record(pid, model, usage=None, ok=True):
    usage = usage or {}
    pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    price = ((get(pid) or {}).get("prices") or {}).get(model) or {}
    cost = (pt * float(price.get("in", 0)) + ct * float(price.get("out", 0))) / 1e6
    with _lock:
        d = _read(USAGE_FILE, {})
        m = d.setdefault(_month(), {}).setdefault(pid, {}).setdefault(model or "?", {
            "requests": 0, "errors": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0})
        m["requests"] += 1
        m["errors"] += 0 if ok else 1
        m["prompt_tokens"] += pt
        m["completion_tokens"] += ct
        m["cost"] = round(m["cost"] + cost, 6)
        m["last"] = int(time.time())
        _write(USAGE_FILE, d)


# ---------------- calls ----------------
def headers(pid):
    k = key_for(pid)
    h = {"Authorization": f"Bearer {k}"} if k else {}
    if pid == "openrouter-direct":
        h.update({"HTTP-Referer": "https://luminasouls.app", "X-Title": "LS AI X"})
    return h


async def models(pid, timeout=20):
    p = get(pid)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as c:
        r = await c.get(p["base_url"].rstrip("/") + "/models", headers=headers(pid))
        r.raise_for_status()
        return sorted(m.get("id", "") for m in r.json().get("data", []))


async def test(pid, model=""):
    """GET /models then a tiny chat. Never returns the key."""
    p = get(pid)
    if not p:
        return {"ok": False, "error": "unknown provider"}
    out = {"provider": pid, "base_url": p["base_url"]}
    try:
        ms = await models(pid)
        out.update(models_ok=True, models_count=len(ms), models_sample=ms[:15])
    except Exception as e:
        out.update(models_ok=False, models_error=_err(e))
        ms = []
    if not key_for(pid):
        out.update(ok=out.get("models_ok", False), chat_ok=False, chat_error="no API key set (chat test skipped)")
        return out
    model = model or ("auto" if pid == "freellmapi" else (ms[0] if ms else ""))
    if not model:
        out.update(ok=False, chat_ok=False, chat_error="no model to test")
        return out
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as c:
            r = await c.post(p["base_url"].rstrip("/") + "/chat/completions", headers=headers(pid), json={
                "model": model, "messages": [{"role": "user", "content": "Reply with the single word: pong"}], "max_tokens": 10})
            r.raise_for_status()
            d = r.json()
        real = r.headers.get("x-routed-via") or d.get("model") or model
        record(pid, model, d.get("usage"), True)
        out.update(ok=True, chat_ok=True, model=real, reply=(d["choices"][0]["message"].get("content") or "")[:80],
                   latency_ms=int((time.time() - t0) * 1000))
    except Exception as e:
        record(pid, model, None, False)
        out.update(ok=False, chat_ok=False, chat_error=_err(e))
    return out


def _err(e):
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}: {e.response.text[:200]}"
    return f"{type(e).__name__}: {str(e)[:200]}"
