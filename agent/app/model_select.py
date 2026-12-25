"""Which provider + model the brain (Codex runner, fast replies, xcproxy) uses.

Picked by the owner from the model menu in the app header (or Admin). Stored in /data/model.json.
Default: Relay (codex-relay.codes) claude-opus-5-5, the strongest Claude on the relay.
Override the default with LSAIX_PROVIDER / LSAIX_MODEL in .env.
"""
import json
import os

from .config import DATA_DIR

FILE = DATA_DIR / "model.json"

# provider id -> models offered in the picker (strongest first)
CATALOG = {
    "relay": ["claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
    "xingchi": ["gpt-6.1-sol"],
}
LABELS = {
    "claude-opus-5-5": "Claude Opus 5.5 (الأقوى)",
    "claude-opus-5": "Claude Opus 5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5 (الأرخص)",
    "gpt-6.1-sol": "GPT-6.1 Sol (XingChi)",
}
DEFAULT = {"provider": os.getenv("LSAIX_PROVIDER", "relay"), "model": os.getenv("LSAIX_MODEL", "claude-opus-5-5")}


def current():
    try:
        d = json.loads(FILE.read_text())
        if d.get("provider") and d.get("model"):
            return {"provider": d["provider"], "model": d["model"]}
    except Exception:
        pass
    try:  # until a Relay key is pasted in Admin > Providers, keep the old XingChi model so nothing breaks
        from . import providers
        if not providers.usable(DEFAULT["provider"])[0] and providers.usable("xingchi")[0]:
            return {"provider": "xingchi", "model": "gpt-6.1-sol"}
    except Exception:
        pass
    return dict(DEFAULT)


def options():
    return [{"provider": p, "model": m, "label": LABELS.get(m, m)} for p, ms in CATALOG.items() for m in ms]


def set_current(provider, model):
    provider, model = (provider or "").strip(), (model or "").strip()
    if not provider or not model:
        raise ValueError("provider and model are required")
    from . import providers
    if not providers.allowed(provider):
        raise ValueError(f"provider {provider} is not enabled (LSAIX_ALLOWED_PROVIDERS)")
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps({"provider": provider, "model": model}))
    return current()


def is_openai_native(provider):
    """xingchi serves OpenAI models natively; anything else (Claude via Relay) gets a translated request."""
    return provider == "xingchi"
