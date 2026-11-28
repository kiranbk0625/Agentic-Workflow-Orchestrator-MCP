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

## Roadmap
- [x] Week 1: Schema, seed data, Docker, architecture diagram
- [x] Week 2: MCP server (tools, resources, prompts) + unit tests
- [x] Week 3: LangGraph workflow with Postgres checkpointing
- [ ] Week 4: Human-in-the-loop gate, security, 15–20 test evaluation
- [ ] Week 5: Dashboard, AWS deploy, bilingual demo video
