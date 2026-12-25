"""LLM backends. Default: local Ollama (free, open-source models, native tool calling)."""
import asyncio
import json
import re
import uuid
import httpx
from .config import LLM_PROVIDER, OLLAMA_URL, LLM_MODEL, OPENAI_COMPAT_URL, OPENAI_COMPAT_KEY, DATA_DIR


class LLMBusy(Exception):
    """v2.3: every free model is rate-limited / busy right now (HTTP 429/5xx/timeout). Temporary: the agent waits
    and continues by itself instead of showing a raw HTTP error to the user."""
    def __init__(self, detail="", wait=30):
        super().__init__(detail)
        self.detail, self.wait = detail, wait


def _retry_after(r, default):
    try:
        return max(2, min(90, int(float(r.headers.get("retry-after", default)))))
    except (TypeError, ValueError):
        return default


_TOOL_TEXT = [
    re.compile(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>"),                      # <tool_call>{...}</tool_call>
    re.compile(r"(?:^|\n)\s*`*\s*(?:tool|call|function|TOOL)\s*[:=]?\s*([A-Za-z_][\w]*)\s*\(?\s*(\{[\s\S]*\})"),  # tool ask_form {...}
    re.compile(r"(?:^|\n)\s*([A-Za-z_][\w]*)\s*\(\s*(\{[\s\S]*\})\s*\)"),          # ask_form({...})
]


def _json_prefix(text):
    """Parse the first JSON object at the start of text (ignores trailing junk like ``` or ')')."""
    try:
        obj, end = json.JSONDecoder().raw_decode(text.strip())
        return obj
    except ValueError:
        return None


def _parse_fallback(content, names=None):
    """Small models sometimes write the tool call as text instead of a real tool call
    ('tool ask_form {...}', 'ask_form({...})', <tool_call>{...}</tool_call>, or {"name":..,"arguments":..}).
    Returns real tool calls; with known tool names only those are accepted."""
    content = content or ""
    ok = (lambda n: bool(n) and (not names or n in names))
    for rx in _TOOL_TEXT:
        m = rx.search(content)
        if not m:
            continue
        if m.lastindex == 2:
            name, args = m.group(1), _json_prefix(m.group(2))
            if isinstance(args, dict) and ("name" in args and "arguments" in args):
                name, args = args["name"], args["arguments"]
        else:
            d = _json_prefix(m.group(1)) or {}
            name, args = d.get("name") or d.get("tool"), d.get("arguments") or d.get("args") or d.get("parameters") or {}
        if isinstance(args, str):
            args = _json_prefix(args) or {}
        if ok(name) and isinstance(args, dict):
            return [{"id": str(uuid.uuid4())[:8], "name": name, "arguments": args}]
    m = re.search(r"\{[\s\S]*\"(?:name|tool)\"[\s\S]*\}", content)
    if not m:
        return []
    try:
        d = json.loads(m.group(0))
        name = d.get("name") or d.get("tool")
        args = d.get("arguments") or d.get("args") or d.get("parameters") or {}
        if isinstance(args, str):
            args = json.loads(args)
        return [{"id": str(uuid.uuid4())[:8], "name": name, "arguments": args}] if ok(name) and isinstance(args, dict) else []
    except Exception:
        return []


def looks_like_tool_text(content, names):
    """True when a plain-text reply is really a (broken) tool call: it must never be shown to the user."""
    c = (content or "").strip().strip("`").strip()
    if not c:
        return False
    if re.match(r"^(?:json\s*)?\{[\s\S]*\"(?:name|tool|arguments|fields)\"", c) or "<tool_call>" in c:
        return True
    m = re.match(r"^(?:tool|call|function)?\s*[:=]?\s*([A-Za-z_]\w*)\s*\(?\s*\{", c)
    return bool(m and m.group(1) in (names or ()))


def _names(tools):
    return {t["function"]["name"] for t in tools or [] if isinstance(t, dict) and t.get("function")}


def _parse_openai(data, default_model, tools=None):
    msg = data["choices"][0]["message"]
    calls = [{"id": tc.get("id") or str(uuid.uuid4())[:8], "name": tc["function"]["name"],
              "arguments": _args(tc["function"].get("arguments")),
              # v2.5: Gemini 3 thought signatures must be sent back with the tool call, or the next step fails (HTTP 400)
              **({"extra_content": tc["extra_content"]} if tc.get("extra_content") else {})}
             for tc in msg.get("tool_calls") or []]
    content = msg.get("content") or ""
    if not calls and tools:
        calls = _parse_fallback(content, _names(tools))
        if calls:
            content = ""  # the text WAS the tool call: never show it
    return {"content": content, "tool_calls": calls,
            "usage": data.get("usage"), "model": data.get("_model") or data.get("model", default_model)}


def _args(a):
    if isinstance(a, dict):
        return a
    try:
        return json.loads(a or "{}")
    except ValueError:
        return {}


async def chat(messages, tools, role=None, task_id=None):
    """Returns {"content": str, "tool_calls": [{"id","name","arguments"}], "usage", "model", "provider"?}.
    v2.2: when the Model Router has models for this role (or for "general"), they are tried in order with
    failover. With no router config this is exactly the v2.1 behaviour (single LLM_MODEL)."""
    if LLM_PROVIDER == "mock":
        return _mock()
    from . import router
    role = role if role in router.ROLES else "general"
    if router.active(role):
        data = await router.call(role, messages, tools, task_id)
        out = _parse_openai(data, data.get("_model"), tools)
        out.update(provider=data["_provider"], attempts=data["_attempts"], role=role)
        return out
    out = await _legacy_chat(messages, tools)
    if LLM_PROVIDER == "freellmapi":  # count it in the v2.2 usage table too
        try:
            from . import providers
            providers.record("freellmapi", out.get("model") or LLM_MODEL, out.get("usage"), True)
        except Exception:
            pass
        out["provider"] = "freellmapi"
    return out


async def _legacy_chat(messages, tools):
    if LLM_PROVIDER in ("openai_compat", "gemini", "freellmapi"):
        # v2.3: short, fast retries (FreeLLMAPI already fails over between providers itself). When the whole pool is
        # still busy we raise LLMBusy and the agent loop waits in the background, instead of blocking ~85 s here.
        delays = [0, 3, 8] if LLM_PROVIDER == "freellmapi" else [0, 3]
        last = ""
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10), trust_env=False) as c:
            for i, d in enumerate(delays):
                if d:
                    await asyncio.sleep(d)
                try:
                    r = await c.post(f"{OPENAI_COMPAT_URL}/chat/completions",
                                     headers={"Authorization": f"Bearer {OPENAI_COMPAT_KEY}"},
                                     json={"model": LLM_MODEL, "messages": messages, **({"tools": tools} if tools else {})})
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last = f"{type(e).__name__}"
                    continue
                if r.status_code in (408, 429, 500, 502, 503, 504):
                    last = f"HTTP {r.status_code}: {r.text[:200]}"
                    if r.status_code == 429 and i < len(delays) - 1:
                        await asyncio.sleep(min(_retry_after(r, 0), 10))
                    continue
                r.raise_for_status()
                data = r.json()
                data["model"] = r.headers.get("x-routed-via") or data.get("model", LLM_MODEL)
                return _parse_openai(data, LLM_MODEL, tools)
        raise LLMBusy(last, 30)
    # Ollama
    async with httpx.AsyncClient(timeout=900, trust_env=False) as c:  # internal service, never via proxy
        r = await c.post(f"{OLLAMA_URL}/api/chat", json={
            "model": LLM_MODEL, "messages": messages, **({"tools": tools} if tools else {}), "stream": False,
            "options": {"num_ctx": 16384, "temperature": 0.2}})
        r.raise_for_status()
        data = r.json()
        msg = data["message"]
        calls = [{"id": str(uuid.uuid4())[:8], "name": tc["function"]["name"],
                  "arguments": tc["function"].get("arguments") or {}} for tc in msg.get("tool_calls") or []]
        usage = {"prompt_tokens": data.get("prompt_eval_count", 0), "completion_tokens": data.get("eval_count", 0)}
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        content = msg.get("content") or ""
        if not calls and tools:
            calls = _parse_fallback(content, _names(tools))
            content = "" if calls else content
        return {"content": content, "tool_calls": calls, "usage": usage, "model": data.get("model", LLM_MODEL)}


# ---- mock provider for automated tests: replays data/mock_script.json step by step
_mock_i = 0


def _mock():
    global _mock_i
    script = json.loads((DATA_DIR / "mock_script.json").read_text())
    step = script[min(_mock_i, len(script) - 1)]
    _mock_i += 1
    return {"content": step.get("content", ""), "tool_calls": [
        {"id": f"m{_mock_i}", "name": step["tool"], "arguments": step.get("args", {})}] if step.get("tool") else []}
