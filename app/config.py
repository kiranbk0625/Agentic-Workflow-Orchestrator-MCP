import os

# Read-only role: every diagnostic tool uses this connection.
READONLY_URL = os.environ.get(
    "DATABASE_URL_READONLY",
    "postgresql://agent_reader:reader_pw@localhost:5432/supplychain",
)

# Role used ONLY by LangGraph to store workflow checkpoints. It lives in its own schema
# ("langgraph") and cannot see any business table.
CHECKPOINT_URL = os.environ.get(
    "DATABASE_URL_CHECKPOINT",
    "postgresql://agent_checkpointer:checkpointer_pw@localhost:5432/supplychain",
)

# Used ONLY by the MCP "execute_approved_action" tool. Can change reorder thresholds, and only
# through an action a human approved (a database trigger enforces this).
WRITER_URL = os.environ.get(
    "DATABASE_URL_WRITER",
    "postgresql://agent_writer:writer_pw@localhost:5432/supplychain",
)

# Used ONLY by the host application to record human decisions. The MCP server process
# never receives this URL, so a tool can not approve its own action.
APPROVER_URL = os.environ.get(
    "DATABASE_URL_APPROVER",
    "postgresql://agent_approver:approver_pw@localhost:5432/supplychain",
)

# Superuser: used only by the evaluation suite and tests to reset demo data. Never by the agent.
ADMIN_URL = os.environ.get(
    "DATABASE_URL_ADMIN",
    "postgresql://admin:admin_pw@localhost:5432/supplychain",
)

# Hard ceiling on rows any tool can return, whatever the caller asks for.
MAX_ROWS = 50

# Kill any query that runs longer than this (milliseconds).
STATEMENT_TIMEOUT_MS = 5000

WEATHER_URL = "https://api.open-meteo.com/v1/forecast"

# LangGraph loop guard: maximum number of retrieve -> diagnose rounds per workflow run.
MAX_ITERATIONS = 3

# Optional LLM reasoner (used only if ANTHROPIC_API_KEY is set).
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
