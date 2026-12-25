"""v2.2 Model Pool + Router.

/data/router.json = {"roles": {"coder": [{"provider": "freellmapi", "model": "auto"}, ...], ...}}
llm.chat(role=...) walks the role's list in order and fails over on any error, logging every attempt.
An empty role falls back to "general"; an empty "general" keeps the v2.1 behaviour (single LLM_MODEL).
"""
import collections
import json
import time

import httpx

from . import providers
from .config import DATA_DIR

ROLES = ("coder", "planner", "browser", "vision", "general")
ROUTER_FILE = DATA_DIR / "router.json"
LOG_FILE = DATA_DIR / "router.log"
RECENT = collections.deque(maxlen=200)


# Seeded defaults (research 2026-11-15). NVIDIA/Groq entries are skipped until their key is added and the
# provider is enabled; paid OpenRouter entries are off ("enabled": false). FreeLLMAPI is always the last fallback.
# "general" stays empty = the v2.1 default model from .env.
_F = {"provider": "freellmapi", "model": "auto"}
# v2.5: fast models first for chat/browser (each step must answer in seconds); strong models first for coder/planner.
# Gemini entries are skipped automatically until a Gemini key is added (Admin > Providers, or GEMINI_API_KEY in .env).
_CER = {"provider": "cerebras", "model": "gpt-oss-120b"}
_CF = {"provider": "cloudflare", "model": "@cf/openai/gpt-oss-120b"}
# v2.5.1: ordered by measured speed on the server (2026-11-15): Cerebras gpt-oss-120b ~0.4 s, NVIDIA MiniMax ~2-18 s,
# Gemini Flash ~45-60 s (free tier), Gemini Pro 429 on free tier, NVIDIA GLM/DeepSeek V4 often >80 s.
DEFAULT_ROLES = {
    "coder": [_CER, {"provider": "nvidia", "model": "minimaxai/minimax-m3.1-flash"}, {"provider": "gemini", "model": "gemini-flash-latest"}, {"provider": "nvidia", "model": "z-ai/glm-5.3-flash"}, {"provider": "gemini", "model": "gemini-pro-latest"}, {"provider": "nvidia", "model": "deepseek-ai/deepseek-v4.1-flash"}, _CF, _F],
    "planner": [_CER, {"provider": "nvidia", "model": "minimaxai/minimax-m3.1-flash"}, {"provider": "gemini", "model": "gemini-flash-latest"}, {"provider": "gemini", "model": "gemini-pro-latest"}, {"provider": "nvidia", "model": "z-ai/glm-5.3-flash"}, _CF, _F],
    "browser": [{"provider": "nvidia", "model": "minimaxai/minimax-m3.1-flash"}, _CER, {"provider": "gemini", "model": "gemini-flash-latest"}, _CF, _F],
    "vision": [{"provider": "gemini", "model": "gemini-flash-latest"},
               {"provider": "nvidia", "model": "nvidia/nemotron-3.5-super-vl-120b-a12b"},
               {"provider": "openrouter-direct", "model": "nvidia/nemotron-3.5-super-vl:free"},
               {"provider": "cloudflare", "model": "@cf/meta/llama-4-scout-17b-16e-instruct"}, _F],
    "general": [_CER, {"provider": "nvidia", "model": "minimaxai/minimax-m3.1-flash"}, {"provider": "gemini", "model": "gemini-flash-latest"}, _CF, _F],
}

# v2.5 speed: per-role read timeout (was 120 s for everything) + a cooldown that skips a model for a while after it
# timed out / was busy, so one slow model no longer costs 2 minutes on EVERY step.
TIMEOUTS = {"general": 45, "browser": 40, "vision": 60, "coder": 150, "planner": 120}
COOLDOWN_S = 600
_cool = {}  # (provider, model) -> unix time until which it is skipped


def _cooling(pid, model):
    return _cool.get((pid, model), 0) > time.time()


def _extra(pid):
    """v2.5.1: Cloudflare Workers AI defaults to max_tokens=256, which gpt-oss spends on hidden reasoning -> empty replies."""
    return {"max_tokens": 8192} if pid == "cloudflare" else {}


def _for_provider(pid, messages):
    """v2.5.1: Gemini 3 rejects tool calls without a thought_signature (e.g. calls made earlier by another model).
    Google's documented placeholder lets those history entries through."""
    if pid != "gemini":
        return messages
    out = []
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            m = dict(m)
            m["tool_calls"] = [tc if tc.get("extra_content") else {**tc, "extra_content": {"google": {
                "thought_signature": "skip_thought_signature_validator"}}} for tc in m["tool_calls"]]
        out.append(m)
    return out


def load():
    try:
        d = json.loads(ROUTER_FILE.read_text())
    except Exception:
        d = {"roles": DEFAULT_ROLES}
    roles = d.get("roles") or {}
    return {"roles": {r: [x for x in roles.get(r, []) if x.get("provider") and x.get("model")] for r in ROLES}}


def save(roles):
    for r in ROLES:  # 2026-12-03 owner: other providers can no longer be added to a role
        for x in (roles.get(r) or []):
            if str(x.get("provider", "")).strip() and not providers.allowed(str(x["provider"]).strip()):
                raise ValueError("LS AI X uses only XingChi gpt-6.1-sol; other providers are removed")
    clean = {}
    for r in ROLES:
        clean[r] = [{"provider": str(x["provider"]).strip(), "model": str(x["model"]).strip(),
                     **({"enabled": False} if x.get("enabled") is False else {}), **({"note": x["note"]} if x.get("note") else {})}
                    for x in (roles.get(r) or []) if str(x.get("provider", "")).strip() and str(x.get("model", "")).strip()]
    ROUTER_FILE.write_text(json.dumps({"roles": clean}, indent=1))
    ROUTER_FILE.chmod(0o600)
    return load()


def chain(role):
    roles = load()["roles"]
    out = roles.get(role or "general") or roles.get("general") or []
    return [e for e in out if providers.allowed(e["provider"])]  # 2026-12-03: only the current model


def active(role):
    """Use the router only when the role has at least one entry that could run right now; otherwise the caller
    keeps the v2.1 default model (so seeded-but-keyless roles behave exactly like before)."""
    return any(e.get("enabled", True) and providers.usable(e["provider"])[0] for e in chain(role))


def log(entry):
    entry = {"ts": int(time.time()), **entry}
    RECENT.append(entry)
    try:
        with LOG_FILE.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        if LOG_FILE.stat().st_size > 2_000_000:  # keep it small
            lines = LOG_FILE.read_text().splitlines()[-2000:]
            LOG_FILE.write_text("\n".join(lines) + "\n")
    except OSError:
        pass


def recent(n=100):
    if not RECENT and LOG_FILE.exists():
        for line in LOG_FILE.read_text().splitlines()[-200:]:
            try:
                RECENT.append(json.loads(line))
            except ValueError:
                pass
    return list(RECENT)[-n:][::-1]


def _reason(e):
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}: {e.response.text[:160]}"
    return f"{type(e).__name__}: {str(e)[:160]}"


async def call(role, messages, tools, task_id=None):
    """Try each {provider, model} of the role in order. Returns the OpenAI response dict plus
    _provider/_model/_attempts. Raises RuntimeError with every attempt's reason when all fail."""
    import asyncio
    entries = chain(role)
    # v2.5: models in cooldown go to the end of the list (still tried if everything else fails)
    entries = [e for e in entries if not _cooling(e["provider"], e["model"])] + \
              [e for e in entries if _cooling(e["provider"], e["model"])]
    read_to = TIMEOUTS.get(role or "general", 60)
    attempts = []
    for rnd, (i, e) in enumerate([(0, x) for x in entries] + [(1, x) for x in entries]):
        if i == 1:
            # second pass only when every failure looked temporary (busy / rate limit / timeout)
            fails = [a for a in attempts if not a["ok"] and not a["reason"].startswith("skipped")]
            if not fails or not all(a.get("temp") for a in fails):
                break
            if rnd == len(entries):
                _cool.clear()  # second pass: give every model another chance
                await asyncio.sleep(3)
        pid, model = e["provider"], e["model"]
        ok, why = providers.usable(pid) if e.get("enabled", True) else (False, "entry turned off" + (f" ({e['note']})" if e.get("note") else ""))
        if not ok:
            attempts.append({"provider": pid, "model": model, "ok": False, "reason": "skipped: " + why})
            continue
        p = providers.get(pid)
        t0 = time.time()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(read_to, connect=8), trust_env=False) as c:
                r = await c.post(p["base_url"].rstrip("/") + "/chat/completions", headers=providers.headers(pid),
                                 json={"model": model, "messages": _for_provider(pid, messages), **({"tools": tools} if tools else {}),
                                       **_extra(pid)})
                r.raise_for_status()
                data = r.json()
                if not data.get("choices"):
                    raise ValueError("response has no choices: " + str(data)[:160])
            _cool.pop((pid, model), None)
            real = r.headers.get("x-routed-via") or data.get("model") or model
            providers.record(pid, model, data.get("usage"), True)
            attempts.append({"provider": pid, "model": model, "real_model": real, "ok": True,
                             "ms": int((time.time() - t0) * 1000)})
            log({"role": role, "task": task_id, "provider": pid, "model": real, "ok": True, "attempts": attempts})
            data.update(_provider=pid, _model=real, _attempts=attempts)
            return data
        except Exception as ex:
            providers.record(pid, model, None, False)
            temp = isinstance(ex, (httpx.TimeoutException, httpx.TransportError)) or (
                isinstance(ex, httpx.HTTPStatusError) and ex.response.status_code in (408, 429, 500, 502, 503, 504))
            if temp:  # a rate limit (429) clears in about a minute; a timeout / outage keeps the long cooldown
                rl = isinstance(ex, httpx.HTTPStatusError) and ex.response.status_code == 429
                daily = rl and ("per day" in ex.response.text.lower() or "quota" in ex.response.text.lower())
                _cool[(pid, model)] = time.time() + (6 * 3600 if daily else 60 if rl else COOLDOWN_S)
            attempts.append({"provider": pid, "model": model, "ok": False, "reason": _reason(ex), "temp": temp,
                             "ms": int((time.time() - t0) * 1000)})
    log({"role": role, "task": task_id, "ok": False, "attempts": attempts})
    fails = [a for a in attempts if not a["ok"] and not a["reason"].startswith("skipped")]
    if fails and all(a.get("temp") for a in fails):
        from .llm import LLMBusy
        raise LLMBusy("; ".join(f"{a['provider']}/{a['model']}: {a['reason']}" for a in fails)[:600], 30)
    raise RuntimeError("all models failed for role %s: %s" % (role, "; ".join(
        f"{a['provider']}/{a['model']}: {a['reason']}" for a in attempts) or "no models configured"))
