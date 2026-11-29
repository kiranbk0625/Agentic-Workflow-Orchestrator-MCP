"""FastAPI backend for the dashboard.

  POST /api/runs                      start an investigation (request is screened first)
  GET  /api/runs                      recent runs
  GET  /api/runs/{id}                 live status, trace, evidence, proposal, pending approvals
  GET  /api/runs/{id}/steps           every saved checkpoint of the run
  POST /api/runs/{id}/decisions       the human's answer at the approval gate
  POST /api/runs/{id}/resume          continue a run that was interrupted (e.g. server restart)
  GET  /api/thresholds                current reorder thresholds (read-only view)
  GET  /api/health                    liveness + whether a token is required

Run it with:  python app/serve.py
"""
import asyncio
import hmac
import os
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field

from approvals import _FORBIDDEN_DECIDERS, DbApprovals
from config import CHECKPOINT_URL
from graph import build_graph, initial_state
from llm import make_reasoner
from mcp_client import MCPToolClient
from security import RequestRejected

# psycopg's async mode needs this on Windows (same reason as in run_triage.py).
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

WEB_DIR = Path(os.environ.get("TRIAGE_WEB_DIR") or Path(__file__).resolve().parent.parent / "web")
MAX_ACTIVE_RUNS = 3
HIDDEN_THREAD_PREFIXES = ("eval-", "test-", "it-")
THREAD_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


# ---------------------------------------------------------------------------- dependencies
@dataclass
class Deps:
    client: object
    saver: object
    approvals: object
    reasoner: object
    read_thresholds: Callable[[], Awaitable[list]]


async def read_thresholds() -> list:
    from db import run_query  # read-only role

    return await asyncio.to_thread(
        run_query,
        """SELECT w.name AS warehouse, w.city, p.sku, p.name AS product, i.quantity, i.reorder_threshold
             FROM inventory i JOIN warehouses w USING (warehouse_id) JOIN products p USING (product_id)
            ORDER BY w.name, p.sku""",
        None,
        50,
    )


@asynccontextmanager
async def real_deps():
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver:
        await saver.setup()
        async with MCPToolClient() as client:
            yield Deps(client, saver, DbApprovals(), make_reasoner(), read_thresholds)


# ---------------------------------------------------------------------------- request models
class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=1, max_length=4000)


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: dict[str, Literal["approve", "reject"]] = Field(max_length=20)
    decided_by: str = Field(min_length=2, max_length=40)


def require_token(request: Request) -> None:
    token = os.environ.get("TRIAGE_API_TOKEN")
    if not token:
        return
    supplied = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied.encode(), token.encode()):
        raise HTTPException(401, "Missing or wrong access token.")


# ---------------------------------------------------------------------------- app
def create_app(deps_cm=real_deps) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with deps_cm() as deps:
            app.state.s = SimpleNamespace(
                deps=deps,
                graph=build_graph(deps.client, deps.reasoner, deps.approvals).compile(checkpointer=deps.saver),
                tasks={},
                errors={},
            )
            yield
            for task in app.state.s.tasks.values():
                task.cancel()

    app = FastAPI(title="Triage Desk API", lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
            response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'"
        return response

    def S(request: Request) -> SimpleNamespace:
        return request.app.state.s

    def launch(request: Request, thread: str, make_coro) -> None:
        s = S(request)
        s.errors.pop(thread, None)

        async def runner():
            try:
                await make_coro()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # shown in the dashboard; the run can be resumed
                s.errors[thread] = f"{type(exc).__name__}: {str(exc)[:300]}"

        s.tasks[thread] = asyncio.create_task(runner())

    async def snapshot(request: Request, thread: str, full: bool = True) -> dict:
        if not THREAD_ID.match(thread):
            raise HTTPException(404, "No such run.")
        s = S(request)
        config = {"configurable": {"thread_id": thread}}
        state = await s.graph.aget_state(config)
        values = state.values or {}
        task = s.tasks.get(thread)
        active = task is not None and not task.done()
        if not values and not active and thread not in s.errors:
            raise HTTPException(404, "No such run.")
        pending = [a for t in state.tasks for i in t.interrupts for a in i.value.get("actions", [])]
        if thread in s.errors:
            status = "error"
        elif active:
            status = "running"
        elif pending:
            status = "waiting_approval"
        elif state.next:
            status = "interrupted"
        elif "proposal" in values:
            status = "done"
        else:
            status = "running"
        out = {
            "thread_id": thread,
            "status": status,
            "request": values.get("request"),
            "next": list(state.next),
            "iteration": values.get("iteration", 0),
            "trace": values.get("trace", []),
            "pending": pending,
            "error": s.errors.get(thread),
        }
        if full:
            out.update(
                category=values.get("category"),
                focus=values.get("focus"),
                diagnosis=values.get("diagnosis"),
                proposal=values.get("proposal"),
                report_md=values.get("report_md"),
                evidence=values.get("evidence", {}),
                security=values.get("security", []),
                execution=values.get("execution", []),
            )
        return out

    api = APIRouter(prefix="/api", dependencies=[Depends(require_token)])

    @api.post("/runs", status_code=202)
    async def start_run(body: StartRun, request: Request):
        s = S(request)
        if sum(1 for t in s.tasks.values() if not t.done()) >= MAX_ACTIVE_RUNS:
            raise HTTPException(429, "Too many investigations are running. Wait for one to finish.")
        try:
            start = initial_state(body.request)
        except RequestRejected as exc:
            raise HTTPException(422, {"message": "This request was blocked by security screening.", "flags": exc.flags})
        except ValueError as exc:
            raise HTTPException(422, {"message": str(exc), "flags": []})
        thread = time.strftime("run-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        config = {"configurable": {"thread_id": thread}}
        launch(request, thread, lambda: s.graph.ainvoke(start, config))
        return {"thread_id": thread, "status": "running"}

    @api.get("/runs")
    async def list_runs(request: Request, all: bool = False):
        s = S(request)
        seen: list[str] = [t for t, task in s.tasks.items() if not task.done()]
        async for tup in s.deps.saver.alist(None, limit=400):
            tid = tup.config["configurable"]["thread_id"]
            if tid in seen or (not all and tid.startswith(HIDDEN_THREAD_PREFIXES)):
                continue
            seen.append(tid)
            if len(seen) >= 20:
                break
        runs = []
        for tid in seen:
            try:
                runs.append(await snapshot(request, tid, full=False))
            except HTTPException:
                continue
        return {"runs": runs}

    @api.get("/runs/{thread}")
    async def get_run(thread: str, request: Request):
        return await snapshot(request, thread)

    @api.get("/runs/{thread}/steps")
    async def get_steps(thread: str, request: Request):
        await snapshot(request, thread, full=False)
        steps = []
        async for snap in S(request).graph.aget_state_history({"configurable": {"thread_id": thread}}):
            trace = snap.values.get("trace", [])
            steps.append({"step": snap.metadata.get("step"), "next": list(snap.next),
                          "note": trace[-1] if trace else "start", "at": snap.created_at})
        steps.reverse()
        return {"steps": steps}

    @api.post("/runs/{thread}/decisions", status_code=202)
    async def decide(thread: str, body: Decide, request: Request):
        snap = await snapshot(request, thread, full=False)
        if snap["status"] != "waiting_approval":
            raise HTTPException(409, "This run is not waiting for approval.")
        who = body.decided_by.strip()
        if who.lower() in _FORBIDDEN_DECIDERS or len(who) < 2:
            raise HTTPException(422, "Enter your own name so the decision can be recorded.")
        known = {a["id"] for a in snap["pending"]}
        unknown = set(body.decisions) - known
        if unknown:
            raise HTTPException(422, f"Unknown action(s): {', '.join(sorted(unknown))}")
        s = S(request)
        config = {"configurable": {"thread_id": thread}}
        answer = Command(resume={"decisions": body.decisions, "decided_by": who})
        launch(request, thread, lambda: s.graph.ainvoke(answer, config))
        return {"thread_id": thread, "status": "running"}

    @api.post("/runs/{thread}/resume", status_code=202)
    async def resume(thread: str, request: Request):
        snap = await snapshot(request, thread, full=False)
        if snap["status"] not in ("interrupted", "error"):
            raise HTTPException(409, "This run does not need to be resumed.")
        s = S(request)
        config = {"configurable": {"thread_id": thread}}
        launch(request, thread, lambda: s.graph.ainvoke(None, config))
        return {"thread_id": thread, "status": "running"}

    @api.get("/thresholds")
    async def thresholds(request: Request):
        return {"items": await S(request).deps.read_thresholds()}

    app.include_router(api)

    @app.get("/api/health")
    async def health(request: Request):
        return {"ok": True, "auth_required": bool(os.environ.get("TRIAGE_API_TOKEN")),
                "reasoner": getattr(S(request).deps.reasoner, "name", "unknown")}

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(WEB_DIR / "index.html")

    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app


app = None  # created by serve.py (importing this module must not open any connection)
