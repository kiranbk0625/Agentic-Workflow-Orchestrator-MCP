-- Week 4: security layer. Safe to run on a fresh database (docker runs it automatically after
-- 01 and 02) AND on an existing one:
--   docker compose exec -T db psql -U admin -d supplychain < db/03_week4_security.sql

-- ------------------------------------------------------------------ audit columns
ALTER TABLE action_log ADD COLUMN IF NOT EXISTS thread_id   TEXT;
ALTER TABLE action_log ADD COLUMN IF NOT EXISTS action_ref  TEXT;       -- "A1", "A2" ... inside one workflow
ALTER TABLE action_log ADD COLUMN IF NOT EXISTS executed_at TIMESTAMP;
ALTER TABLE action_log ADD COLUMN IF NOT EXISTS result      TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_action_log_thread_ref ON action_log (thread_id, action_ref);

-- ------------------------------------------------------------------ roles
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_approver') THEN
        CREATE ROLE agent_approver LOGIN PASSWORD 'approver_pw';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_checkpointer') THEN
        CREATE ROLE agent_checkpointer LOGIN PASSWORD 'checkpointer_pw';
    END IF;
END $$;

GRANT CONNECT ON DATABASE supplychain TO agent_approver, agent_checkpointer;
GRANT USAGE ON SCHEMA public TO agent_approver;

-- agent_approver: used ONLY by the host application (the human decision step).
-- The MCP server process never receives these credentials.
GRANT SELECT ON action_log TO agent_approver;
GRANT INSERT ON action_log TO agent_approver;
GRANT UPDATE (status, decided_by, decided_at) ON action_log TO agent_approver;
GRANT USAGE ON SEQUENCE action_log_action_id_seq TO agent_approver;

-- agent_writer: used by the MCP "execute_approved_action" tool. It can apply a change but
-- it can NOT create, approve or reject actions, and it can only touch reorder thresholds.
REVOKE INSERT, UPDATE ON action_log FROM agent_writer;
REVOKE UPDATE ON shipments FROM agent_writer;
GRANT UPDATE (executed_at, result) ON action_log TO agent_writer;

-- agent_checkpointer: LangGraph's own schema, nothing else. It cannot see business tables.
CREATE SCHEMA IF NOT EXISTS langgraph AUTHORIZATION agent_checkpointer;
ALTER ROLE agent_checkpointer SET search_path = langgraph;

-- ------------------------------------------------------------------ last line of defence
-- Even if application code had a bug, the database itself refuses a threshold change unless
-- it matches an action that a human approved and that has not been executed yet.
CREATE OR REPLACE FUNCTION enforce_approved_threshold_change() RETURNS trigger AS $$
DECLARE
    aid bigint;
    a   action_log%ROWTYPE;
    wh  text;
    sk  text;
BEGIN
    IF NEW.reorder_threshold IS NOT DISTINCT FROM OLD.reorder_threshold THEN
        RETURN NEW;
    END IF;
    BEGIN
        aid := current_setting('app.action_id', true)::bigint;
    EXCEPTION WHEN others THEN
        aid := NULL;
    END;
    IF aid IS NULL THEN
        RAISE EXCEPTION 'reorder_threshold change blocked: no approved action referenced';
    END IF;
    SELECT * INTO a FROM action_log WHERE action_id = aid;
    IF NOT FOUND
       OR a.status <> 'approved'
       OR a.executed_at IS NOT NULL
       OR a.decided_by IS NULL OR lower(a.decided_by) IN ('agent', 'system', '')
       OR a.action_type <> 'raise_reorder_threshold' THEN
        RAISE EXCEPTION 'reorder_threshold change blocked: action % is not an approved, unexecuted threshold change', aid;
    END IF;
    SELECT w.name, p.sku INTO wh, sk
      FROM warehouses w, products p
     WHERE w.warehouse_id = NEW.warehouse_id AND p.product_id = NEW.product_id;
    IF a.payload->>'warehouse' IS DISTINCT FROM wh
       OR a.payload->>'sku' IS DISTINCT FROM sk
       OR (a.payload->>'current_threshold')::int <> OLD.reorder_threshold
       OR (a.payload->>'new_threshold')::int <> NEW.reorder_threshold
       OR NEW.reorder_threshold <= OLD.reorder_threshold
       OR NEW.reorder_threshold > floor(OLD.reorder_threshold * 1.5) THEN
        RAISE EXCEPTION 'reorder_threshold change blocked: does not match approved action %', aid;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_enforce_approved_threshold ON inventory;
CREATE TRIGGER trg_enforce_approved_threshold
    BEFORE UPDATE OF reorder_threshold ON inventory
    FOR EACH ROW EXECUTE FUNCTION enforce_approved_threshold_change();
