"""Central configuration, read from environment variables (.env)."""
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("AGENT_DATA_DIR", "/data"))
WORKSPACE = Path(os.getenv("AGENT_WORKSPACE", str(DATA_DIR / "workspace")))
DB_PATH = DATA_DIR / "agent.db"
VAULT_KEY_FILE = DATA_DIR / "vault.key"
GMAIL_TOKEN_FILE = DATA_DIR / "gmail_token.json"
GMAIL_CLIENT_FILE = DATA_DIR / "gmail_client_secret.json"

# LLM
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama")          # ollama | openai_compat | mock
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen2.5:7b")
OPENAI_COMPAT_URL = os.getenv("OPENAI_COMPAT_URL", "")       # optional, only if you approve a paid API
OPENAI_COMPAT_KEY = os.getenv("OPENAI_COMPAT_KEY", "")
# Free Google Gemini API (aistudio.google.com key). Set LLM_PROVIDER=gemini.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
if LLM_PROVIDER == "gemini":
    OPENAI_COMPAT_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
    OPENAI_COMPAT_KEY = GEMINI_API_KEY
    if LLM_MODEL.startswith("qwen"):
        LLM_MODEL = "gemini-2.5-flash"

# FreeLLMAPI router (upstream project, runs as its own container). Set LLM_PROVIDER=freellmapi.
FREELLMAPI_URL = os.getenv("FREELLMAPI_URL", "http://freellmapi:3001")
FREELLMAPI_KEY = os.getenv("FREELLMAPI_KEY", "")
FREELLMAPI_DB = os.getenv("FREELLMAPI_DB", "/freellmapi/freeapi.db")
if LLM_PROVIDER == "freellmapi":
    OPENAI_COMPAT_URL = FREELLMAPI_URL.rstrip("/") + "/v1"
    OPENAI_COMPAT_KEY = FREELLMAPI_KEY
    if LLM_MODEL.startswith(("qwen", "gemini")):
        LLM_MODEL = "auto"

# Dashboard auth (single owner)
DASHBOARD_TOKEN = os.getenv("DASHBOARD_TOKEN", "change-me")

# Agent behaviour
MAX_STEPS_PER_TASK = int(os.getenv("MAX_STEPS_PER_TASK", "60"))
MAX_CONCURRENT = max(1, int(os.getenv("MAX_CONCURRENT", "4")))
SHELL_TIMEOUT = int(os.getenv("SHELL_TIMEOUT", "300"))
BROWSER_HEADLESS = os.getenv("BROWSER_HEADLESS", "0") == "1"
DISPLAY = os.getenv("DISPLAY", ":99")

# X (Twitter) official API, user-context OAuth 1.0a keys
X_API_KEY = os.getenv("X_API_KEY", "")
X_API_SECRET = os.getenv("X_API_SECRET", "")
X_ACCESS_TOKEN = os.getenv("X_ACCESS_TOKEN", "")
X_ACCESS_SECRET = os.getenv("X_ACCESS_SECRET", "")

# Tools that ALWAYS need the owner's approval in the dashboard before they run.
APPROVAL_REQUIRED = {"x_post", "browser_submit_sensitive", "shell_sudo", "create_tool", "selfdev_apply"}

for p in (DATA_DIR, WORKSPACE):
    p.mkdir(parents=True, exist_ok=True)
