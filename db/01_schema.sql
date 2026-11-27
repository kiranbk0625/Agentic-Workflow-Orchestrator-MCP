-- Supply Chain Bottleneck Triage: normalized schema

CREATE TABLE warehouses (
    warehouse_id SERIAL PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    city         TEXT NOT NULL,
    capacity_units INT NOT NULL CHECK (capacity_units > 0)
);

CREATE TABLE carriers (
    carrier_id SERIAL PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    on_time_rate NUMERIC(4,3) CHECK (on_time_rate BETWEEN 0 AND 1)
);

CREATE TABLE products (
    product_id SERIAL PRIMARY KEY,
    sku        TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL,
    category   TEXT NOT NULL
);

CREATE TABLE inventory (
    inventory_id    SERIAL PRIMARY KEY,
    warehouse_id    INT NOT NULL REFERENCES warehouses(warehouse_id),
    product_id      INT NOT NULL REFERENCES products(product_id),
    quantity        INT NOT NULL CHECK (quantity >= 0),
    reorder_threshold INT NOT NULL CHECK (reorder_threshold >= 0),
    UNIQUE (warehouse_id, product_id)
);

CREATE TABLE shipments (
    shipment_id   SERIAL PRIMARY KEY,
    origin_warehouse_id INT NOT NULL REFERENCES warehouses(warehouse_id),
    carrier_id    INT NOT NULL REFERENCES carriers(carrier_id),
    destination_city TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('pending','in_transit','delayed','delivered','cancelled')),
    shipped_at    TIMESTAMP NOT NULL,
    promised_at   TIMESTAMP NOT NULL,
    delivered_at  TIMESTAMP,
    delay_reason  TEXT
);

CREATE TABLE shipment_items (
    shipment_id INT NOT NULL REFERENCES shipments(shipment_id),
    product_id  INT NOT NULL REFERENCES products(product_id),
    quantity    INT NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (shipment_id, product_id)
);

-- Audit trail for every approved change (used by the human-in-the-loop gate later)
CREATE TABLE action_log (
    action_id    SERIAL PRIMARY KEY,
    proposed_by  TEXT NOT NULL DEFAULT 'agent',
    action_type  TEXT NOT NULL,
    payload      JSONB NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('proposed','approved','rejected','executed')),
    created_at   TIMESTAMP NOT NULL DEFAULT now(),
    decided_by   TEXT,
    decided_at   TIMESTAMP
);

CREATE INDEX idx_shipments_status ON shipments(status);
CREATE INDEX idx_shipments_origin ON shipments(origin_warehouse_id);
CREATE INDEX idx_inventory_wh ON inventory(warehouse_id);

-- Roles: strict separation of read-only vs write access
CREATE ROLE agent_reader LOGIN PASSWORD 'reader_pw';
CREATE ROLE agent_writer LOGIN PASSWORD 'writer_pw';

GRANT CONNECT ON DATABASE supplychain TO agent_reader, agent_writer;
GRANT USAGE ON SCHEMA public TO agent_reader, agent_writer;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_reader;

-- Writer can only touch the specific things approved actions are allowed to change
GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_writer;
GRANT UPDATE (reorder_threshold) ON inventory TO agent_writer;
GRANT UPDATE (status, delay_reason) ON shipments TO agent_writer;
GRANT INSERT, UPDATE ON action_log TO agent_writer;
GRANT USAGE ON SEQUENCE action_log_action_id_seq TO agent_writer;
