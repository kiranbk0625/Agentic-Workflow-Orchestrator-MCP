import os

# Read-only role: every diagnostic tool uses this connection.
READONLY_URL = os.environ.get(
    "DATABASE_URL_READONLY",
    "postgresql://agent_reader:reader_pw@localhost:5432/supplychain",
)

# Role used ONLY by LangGraph to store workflow checkpoints (its own tables).
# It is never used by the MCP tools. Week 4 replaces this with a locked-down role.
CHECKPOINT_URL = os.environ.get(
    "DATABASE_URL_CHECKPOINT",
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
