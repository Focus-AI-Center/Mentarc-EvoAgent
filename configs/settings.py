import json
import os

from dotenv import load_dotenv

load_dotenv()

# --- LLM ---
MODEL = os.getenv("MODEL", "gpt-5.2")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_API_BASE = os.getenv("OPENAI_API_BASE") or "https://api.openai.com/v1"
OPENAI_API_BASE_SECONDARY = os.getenv("OPENAI_API_BASE_SECONDARY") or OPENAI_API_BASE
MODEL_VISION = os.getenv("MODEL_VISION", "gpt-5.4-mini")
OPENAI_API_BASE_VISION = os.getenv("OPENAI_API_BASE_VISION") or OPENAI_API_BASE
PROXY_SERVER = os.getenv("PROXY_SERVER")  # e.g. https://proxy.example.com

# --- Server ---
SERVER_BASE_URL = os.getenv("SERVER_BASE_URL", "http://localhost:8194")

# --- Workspace ---
DEFAULT_PROMPTS_DIR = os.getenv("DEFAULT_PROMPTS_DIR", "configs/prompts")
DEFAULT_SKILLS_DIR = os.getenv("DEFAULT_SKILLS_DIR", "configs/skills")
DEFAULT_AGENTS_DIR = os.getenv("DEFAULT_AGENTS_DIR", "configs/agents")
WORKSPACE_ROOT = os.getenv("WORKSPACE_ROOT", "data/workspace")

# --- Agent ---
SKILL_EXTRACT_GATE_MODEL = os.getenv("SKILL_EXTRACT_GATE_MODEL", "gpt-6-luna")
AUTO_SKILL_EXTRACTION = os.getenv("AUTO_SKILL_EXTRACTION", "true").lower() == "true"
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "2"))
LLM_RETRY_DELAY = float(os.getenv("LLM_RETRY_DELAY", "2.0"))
ENABLE_METRICS = os.getenv("ENABLE_METRICS", "true").lower() == "true"
MAX_STEPS = int(os.getenv("MAX_STEPS", "100"))
MAX_HISTORY_TOKENS = int(os.getenv("MAX_HISTORY_TOKENS", "128000"))
CONTEXT_WINDOW_MODE = os.getenv("CONTEXT_WINDOW_MODE", "auto").lower()
MODEL_CONTEXT_WINDOWS = json.loads(os.getenv("MODEL_CONTEXT_WINDOWS", "{}"))
CONTEXT_SAFETY_TOKENS = int(os.getenv("CONTEXT_SAFETY_TOKENS", "8000"))
COMPRESSION_THRESHOLD = float(os.getenv("COMPRESSION_THRESHOLD", "0.8"))
COMPRESSION_TARGET_RATIO = float(os.getenv("COMPRESSION_TARGET_RATIO", "0.3"))
HOT_TAIL_RATIO = float(os.getenv("HOT_TAIL_RATIO", "0.1"))
SKILL_BODY_CLEAR_RATIO = float(os.getenv("SKILL_BODY_CLEAR_RATIO", "0.5"))
COMPACTION_KEEP_SKILL_TOKENS = int(os.getenv("COMPACTION_KEEP_SKILL_TOKENS", "80000"))
COMPRESSION_MIN_SECONDS = float(os.getenv("COMPRESSION_MIN_SECONDS", "45"))
TOOL_RESULT_STORAGE_ENABLED = os.getenv("TOOL_RESULT_STORAGE_ENABLED", "true").lower() == "true"
TOOL_RESULT_MAX_INLINE_BYTES = int(os.getenv("TOOL_RESULT_MAX_INLINE_BYTES", "24000"))
if TOOL_RESULT_MAX_INLINE_BYTES < 2048:
    raise ValueError("TOOL_RESULT_MAX_INLINE_BYTES must be at least 2048")
if CONTEXT_WINDOW_MODE not in ("auto", "fixed") or not isinstance(MODEL_CONTEXT_WINDOWS, dict):
    raise ValueError("Invalid context window mode or model window mapping")
if not (
    0 < COMPRESSION_THRESHOLD <= 1
    and 0 < COMPRESSION_TARGET_RATIO < 1
    and 0 <= HOT_TAIL_RATIO <= 1
    and 0 <= SKILL_BODY_CLEAR_RATIO <= 1
):
    raise ValueError("Invalid context budget ratios")
if min(COMPACTION_KEEP_SKILL_TOKENS, CONTEXT_SAFETY_TOKENS, COMPRESSION_MIN_SECONDS) < 0:
    raise ValueError("Context budgets must be non-negative")
COMPRESSION_LEVEL = os.getenv("COMPRESSION_LEVEL", "moderate")
COMPRESSION_MODEL = os.getenv("COMPRESSION_MODEL", "gpt-5.4-mini")
MIN_MESSAGES_TO_KEEP = int(os.getenv("MIN_MESSAGES_TO_KEEP", "10"))
MAX_HOT_TAIL_MESSAGES = int(os.getenv("MAX_HOT_TAIL_MESSAGES", os.getenv("MIN_MESSAGES_TO_KEEP", "4")))
COMPRESSION_HOT_TAIL_TOKENS = (
    int(os.environ["COMPRESSION_HOT_TAIL_TOKENS"]) if os.getenv("COMPRESSION_HOT_TAIL_TOKENS") else None
)
COMPRESSION_MAX_INPUT_TOKENS = (
    int(os.environ["COMPRESSION_MAX_INPUT_TOKENS"]) if os.getenv("COMPRESSION_MAX_INPUT_TOKENS") else None
)
COMPRESSION_OUTPUT_TOKENS = int(os.getenv("COMPRESSION_OUTPUT_TOKENS", "8000"))
COMPRESSION_TIMEOUT_SECONDS = float(os.getenv("COMPRESSION_TIMEOUT_SECONDS", "120"))
COMPRESSION_ASSET_INDEX_CHARS = int(os.getenv("COMPRESSION_ASSET_INDEX_CHARS", "12000"))
SESSION_SAVE_TIMEOUT_SECONDS = float(os.getenv("SESSION_SAVE_TIMEOUT_SECONDS", "15"))

# Request-local workers share one budget, including queueing and result collection.
WORKER_ENABLED = os.getenv("WORKER_ENABLED", "true").lower() == "true"
WORKER_MAX_PER_TURN = int(os.getenv("WORKER_MAX_PER_TURN", "8"))
WORKER_MAX_CONCURRENCY = int(os.getenv("WORKER_MAX_CONCURRENCY", "4"))
WORKER_TURN_TIMEOUT_SECONDS = float(os.getenv("WORKER_TURN_TIMEOUT_SECONDS", "540"))
WORKER_REPLY_RESERVE_SECONDS = float(os.getenv("WORKER_REPLY_RESERVE_SECONDS", "60"))
WORKER_WAIT_SECONDS = float(os.getenv("WORKER_WAIT_SECONDS", "30"))
WORKER_CANCEL_TIMEOUT_SECONDS = float(os.getenv("WORKER_CANCEL_TIMEOUT_SECONDS", "20"))

# --- Plugins ---
# Conservative default: web-only, no code execution, no image tools. Users opt
# into the full set (incl. execute_code) by setting DEFAULT_PLUGINS=all in .env
# — see the comments in .env.example.
DEFAULT_PLUGINS = os.getenv("DEFAULT_PLUGINS", "web_search,fetch_url")

# Tool discovery controls schema visibility, not plugin/MCP authorization.
TOOLSEARCH_ENABLED = os.getenv("TOOLSEARCH_ENABLED", "true").lower() == "true"
TOOL_SEARCH_RERANK = os.getenv("TOOL_SEARCH_RERANK", "decisions").strip().lower()
TOOL_SEARCH_DECISIONS_MODEL = os.getenv("TOOL_SEARCH_DECISIONS_MODEL", "gpt-6-luna")
TOOL_SEARCH_DECISIONS_TIMEOUT_SEC = float(os.getenv("TOOL_SEARCH_DECISIONS_TIMEOUT_SEC", "5"))
TOOL_SEARCH_DECISIONS_MAX_CANDIDATES = int(os.getenv("TOOL_SEARCH_DECISIONS_MAX_CANDIDATES", "80"))
if TOOL_SEARCH_RERANK not in {"off", "decisions"}:
    raise ValueError("TOOL_SEARCH_RERANK must be off or decisions")
if not 0 < TOOL_SEARCH_DECISIONS_TIMEOUT_SEC < float("inf") or TOOL_SEARCH_DECISIONS_MAX_CANDIDATES < 1:
    raise ValueError("Tool search timeout and candidate count must be positive")
TOOLSEARCH_SEARCH_SCHEMA_CHARS = int(os.getenv("TOOLSEARCH_SEARCH_SCHEMA_CHARS", "24000"))
TOOLSEARCH_ACTIVE_SCHEMA_CHARS = int(os.getenv("TOOLSEARCH_ACTIVE_SCHEMA_CHARS", "64000"))
TOOLSEARCH_ALWAYS_LOADED = tuple(
    name.strip()
    for name in os.getenv(
        "TOOLSEARCH_ALWAYS_LOADED",
        "memory,skill,update_user_profile,todo_manager,ask_user_question,sub_agent,parent_history,"
        "worker,worker_status,workspace_file",
    ).split(",")
    if name.strip()
)

# --- Skill ---
SKILL_CATALOG_TOKEN_BUDGET = int(os.getenv("SKILL_CATALOG_TOKEN_BUDGET", "7000"))
if SKILL_CATALOG_TOKEN_BUDGET < 512:
    raise ValueError("SKILL_CATALOG_TOKEN_BUDGET must be at least 512")
SKILL_MATCH_EMBEDDING_ENABLED = os.getenv("SKILL_MATCH_EMBEDDING_ENABLED", "false").lower() == "true"
SKILL_MATCH_EMBEDDING_THRESHOLD = float(os.getenv("SKILL_MATCH_EMBEDDING_THRESHOLD", "0.75"))

# --- Image (Doubao / Volcengine) ---
DOUBAO_API_KEY = os.getenv("DOUBAO_API_KEY", "")
DOUBAO_MODEL = os.getenv("DOUBAO_MODEL", "doubao-seedream-4-5-251128")

# --- Search (Tavily) ---
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "")
