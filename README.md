# Agentic Workflow Orchestrator (MCP + LangGraph)

A stateful, human-in-the-loop agent that diagnoses supply-chain bottlenecks from a PostgreSQL
database and external APIs, proposes fixes, and **never changes data without human approval**.

**Domain:** Supply Chain Bottleneck Triage

## Architecture (Week 1)

```mermaid
flowchart LR
    U[User / Dashboard] --> G[LangGraph Orchestrator]
    G <--> C[MCP Client]
    C <--> S[MCP Server]
    S -->|read-only role: agent_reader| DB[(PostgreSQL)]
    S -->|guarded role: agent_writer| DB
    S --> API[External APIs: weather / carrier status]
    G -->|checkpoints| DB
    G -.->|interrupt before any write| H{Human Approve / Reject}
    H -.-> G
```

### Read vs write boundary
- `agent_reader`: SELECT only. Used by all diagnostic tools.
- `agent_writer`: can only update `inventory.reorder_threshold`, `shipments.status/delay_reason`,
  and write to `action_log`. Only reachable **after** human approval.

## Run it

```bash
docker compose up -d db
docker compose exec db psql -U admin -d supplychain -c "SELECT count(*) FROM shipments;"
```

## Verify the seeded problems exist

```sql
-- Low stock vs reorder threshold
SELECT w.name, p.sku, i.quantity, i.reorder_threshold
FROM inventory i JOIN warehouses w USING (warehouse_id) JOIN products p USING (product_id)
WHERE i.quantity < i.reorder_threshold;

-- Delayed shipments by carrier
SELECT c.name, count(*) FROM shipments s JOIN carriers c USING (carrier_id)
WHERE s.status = 'delayed' GROUP BY c.name;
```

## Week 3: run the triage workflow

```bash
pip install -r requirements.txt
docker compose up -d db
python app/run_triage.py "Why are Chennai shipments delayed?" --thread demo-1 --show-trace
python app/run_triage.py --history demo-1             # every saved step
python app/run_triage.py "Why is stock low?" --thread demo-2 --pause-after retrieve
python app/run_triage.py --resume demo-2              # continues from PostgreSQL
python app/run_triage.py "..." --json                 # JSON proposal instead of Markdown
```

Flow: `intake -> retrieve -> diagnose -> (loop while evidence is missing) -> draft`.
The workflow calls the MCP server over stdio and saves a checkpoint after every node.
It uses a free rule-based reasoner by default; set `ANTHROPIC_API_KEY` to use Claude
(falls back to the rules on any error). It only *proposes* actions; nothing is executed
until the Week 4 approval gate exists.

## Week 4: approval gate, security, evaluation

**One-time upgrade of an existing database** (keeps your data; safe to run twice):
```bash
docker compose exec -T db psql -U admin -d supplychain < db/03_week4_security.sql
```
(Windows Command Prompt: `type db\03_week4_security.sql | docker compose exec -T db psql -U admin -d supplychain`)

```bash
python app/run_triage.py "Why are Chennai shipments delayed?" --thread demo-1
# -> pauses and lists the changes that need approval. Nothing has changed yet.
python app/run_triage.py --decide demo-1 "A1=approve,A2=reject" --by yourname
python app/run_triage.py --review demo-1            # or answer interactively
python app/eval_suite.py --report docs/evaluation_report.md
```

Defence in depth, each layer independent of the others:
1. **Input screening**: requests that try to override rules, bypass approval, name internal tools or inject SQL are rejected before any tool runs.
2. **Data sanitising**: instructions planted in database text are redacted before any reasoner or report sees them.
3. **Tool allowlist**: five read tools; the single write tool is reachable only from the execute step.
4. **Human gate**: LangGraph `interrupt` before any state change. Anything other than an exact `approve` is a rejection.
5. **Separation of duties**: `agent_approver` (host only) records decisions; `agent_writer` (MCP server) can apply a change but cannot create or approve one; `agent_checkpointer` sees only its own schema; `agent_reader` is read-only.
6. **Database trigger**: refuses any threshold change that does not match an approved, unexecuted record (+0% to +50% only).

## Roadmap
- [x] Week 1: Schema, seed data, Docker, architecture diagram
- [x] Week 2: MCP server (tools, resources, prompts) + unit tests
- [x] Week 3: LangGraph workflow with Postgres checkpointing
- [x] Week 4: Human-in-the-loop gate, security, 20-scenario evaluation (see docs/evaluation_report.md)
- [ ] Week 5: Dashboard, AWS deploy, bilingual demo video

## Week 5 (part 1): FastAPI backend + web dashboard ("Triage Desk")

Start it:

```
pip install -r requirements.txt
python app/serve.py
```

Open http://127.0.0.1:8000. Docker must be running with the database up (`docker compose up -d db`).

What you can do on the page:
- Type a question and start an investigation. The route map shows the agent moving through Intake, Gather data, Diagnose, Draft plan, Your approval, Apply.
- When the agent proposes changes it stops at the approval step. Nothing is changed yet. Click **Review changes**, choose Approve or Reject for each action (Reject is the default), enter your name and confirm.
- Tabs: Result (report and decisions), Evidence (raw data), Steps (every saved checkpoint), JSON.
- The Reorder thresholds table on the left reads live from the database, so you can see a change land.

API (all under `/api`): `POST /runs`, `GET /runs`, `GET /runs/{id}`, `GET /runs/{id}/steps`, `POST /runs/{id}/decisions`, `POST /runs/{id}/resume`, `GET /thresholds`, `GET /health`. Interactive docs at `/docs`.

Safety on the web layer:
- Listens on 127.0.0.1 only. A non-local `--host` is refused unless `TRIAGE_API_TOKEN` is set; with a token, every data route needs `Authorization: Bearer <token>` (the page asks for it).
- Requests are screened before a run starts (422 with reasons). Decisions must be exactly approve or reject, from a real name, for known action ids, and only while the run is waiting (409 otherwise).
- The page never inserts server text as HTML, and sends CSP and anti-framing headers.

Tests: `python -m pytest tests/test_api.py`.

Deployment (AWS or similar) and the demo video are the remaining Week 5 parts.
