import os

# Read-only role: every diagnostic tool uses this connection.
READONLY_URL = os.environ.get(
    "DATABASE_URL_READONLY",
    "postgresql://agent_reader:reader_pw@localhost:5432/supplychain",
)

# Hard ceiling on rows any tool can return, whatever the caller asks for.
MAX_ROWS = 50

# Kill any query that runs longer than this (milliseconds).
STATEMENT_TIMEOUT_MS = 5000

WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
