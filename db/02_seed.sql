-- Realistic seed data (small but with built-in problems for the agent to find)

INSERT INTO warehouses (name, city, capacity_units) VALUES
 ('Chennai Hub',    'Chennai',    50000),
 ('Bengaluru Hub',  'Bengaluru',  40000),
 ('Hyderabad Hub',  'Hyderabad',  35000),
 ('Coimbatore DC',  'Coimbatore', 15000);

INSERT INTO carriers (name, on_time_rate) VALUES
 ('FastTrack Logistics', 0.930),
 ('SouthLine Freight',   0.780),
 ('RoadRunner Cargo',    0.880);

INSERT INTO products (sku, name, category) VALUES
 ('EL-1001', 'LED Panel 32in',      'electronics'),
 ('EL-1002', 'Router AX3000',       'electronics'),
 ('GR-2001', 'Rice 25kg Bag',       'grocery'),
 ('GR-2002', 'Cooking Oil 15L',     'grocery'),
 ('AP-3001', 'Rain Jacket',         'apparel'),
 ('IN-4001', 'Pump Motor 1HP',      'industrial');

-- Inventory: some rows are deliberately BELOW their reorder threshold
INSERT INTO inventory (warehouse_id, product_id, quantity, reorder_threshold) VALUES
 (1, 1, 1200, 300), (1, 2,  150, 200), (1, 3, 5000, 1000), (1, 4,   90, 400),
 (2, 1,  800, 300), (2, 2,  600, 200), (2, 5,  700, 150),
 (3, 3, 2500, 800), (3, 4,  950, 400), (3, 6,   40, 100),
 (4, 3,  300, 500), (4, 5,  210, 100);

-- Shipments: Chennai + SouthLine Freight show a delay pattern (monsoon-style)
INSERT INTO shipments (origin_warehouse_id, carrier_id, destination_city, status, shipped_at, promised_at, delivered_at, delay_reason) VALUES
 (1, 2, 'Madurai',    'delayed',    now() - interval '6 days', now() - interval '3 days', NULL, 'heavy rain on NH44'),
 (1, 2, 'Trichy',     'delayed',    now() - interval '5 days', now() - interval '2 days', NULL, 'heavy rain on NH44'),
 (1, 2, 'Salem',      'delayed',    now() - interval '4 days', now() - interval '1 day',  NULL, 'carrier capacity shortage'),
 (1, 1, 'Bengaluru',  'delivered',  now() - interval '7 days', now() - interval '4 days', now() - interval '4 days', NULL),
 (1, 3, 'Hyderabad',  'in_transit', now() - interval '2 days', now() + interval '1 day',  NULL, NULL),
 (2, 1, 'Mysuru',     'delivered',  now() - interval '5 days', now() - interval '3 days', now() - interval '3 days', NULL),
 (2, 3, 'Chennai',    'in_transit', now() - interval '1 day',  now() + interval '2 days', NULL, NULL),
 (3, 3, 'Vijayawada', 'delivered',  now() - interval '6 days', now() - interval '4 days', now() - interval '4 days', NULL),
 (3, 2, 'Warangal',   'delayed',    now() - interval '3 days', now() - interval '1 day',  NULL, 'carrier capacity shortage'),
 (4, 1, 'Kochi',      'pending',    now(),                      now() + interval '3 days', NULL, NULL);

INSERT INTO shipment_items (shipment_id, product_id, quantity) VALUES
 (1, 2, 80), (1, 4, 120),
 (2, 4, 200),
 (3, 2, 60),
 (4, 1, 150),
 (5, 3, 400),
 (6, 5, 100),
 (7, 1, 90),
 (8, 3, 300),
 (9, 6, 25),
 (10, 3, 150);
