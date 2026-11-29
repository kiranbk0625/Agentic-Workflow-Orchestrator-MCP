"""Start the dashboard:  python app/serve.py   then open http://127.0.0.1:8000

It listens on this computer only. To listen on a network address you must set
TRIAGE_API_TOKEN, because anyone who can reach the page can approve changes.
"""
import argparse
import asyncio
import ipaddress
import os
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn  # noqa: E402

from api import create_app  # noqa: E402


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main() -> None:
    p = argparse.ArgumentParser(description="Triage Desk dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    if not is_loopback(args.host) and not os.environ.get("TRIAGE_API_TOKEN"):
        sys.exit("Refusing to listen on a network address without TRIAGE_API_TOKEN set. "
                 "Anyone who can open the page could approve changes.")
    # loop="none": keep the event-loop policy chosen above (psycopg async needs the selector loop on Windows)
    uvicorn.run(create_app(), host=args.host, port=args.port, loop="none", log_level="info")


if __name__ == "__main__":
    main()
