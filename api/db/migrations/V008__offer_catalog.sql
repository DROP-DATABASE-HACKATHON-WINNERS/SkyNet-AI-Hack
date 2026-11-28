SET LOCAL search_path TO call_qa, pg_catalog;

CREATE TABLE catalog_offer (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    region text NOT NULL CHECK (btrim(region) <> ''),
    tariff_code text NOT NULL CHECK (btrim(tariff_code) <> ''),
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, region, tariff_code)
);

CREATE VIEW tariff_tool.catalog_offer WITH (security_barrier = true) AS
SELECT * FROM call_qa.catalog_offer;

GRANT SELECT ON tariff_tool.catalog_offer TO skynet_tariff_reader;

CREATE TABLE address_availability (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    region text NOT NULL CHECK (btrim(region) <> ''),
    tariff_code text NOT NULL CHECK (btrim(tariff_code) <> ''),
    house_key text NOT NULL CHECK (btrim(house_key) <> ''),
    display_address text NOT NULL,
    available boolean NOT NULL,
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, region, tariff_code, house_key),
    FOREIGN KEY (snapshot_id, region, tariff_code) REFERENCES catalog_offer (snapshot_id, region, tariff_code)
);

CREATE VIEW tariff_tool.address_availability WITH (security_barrier = true) AS
SELECT * FROM call_qa.address_availability;

GRANT SELECT ON tariff_tool.address_availability TO skynet_tariff_reader;

CREATE TABLE equipment (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    equipment_code text NOT NULL CHECK (btrim(equipment_code) <> ''),
    model_name text NOT NULL,
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, equipment_code)
);

CREATE VIEW tariff_tool.equipment WITH (security_barrier = true) AS
SELECT * FROM call_qa.equipment;

GRANT SELECT ON tariff_tool.equipment TO skynet_tariff_reader;

CREATE TABLE equipment_offer (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    region text NOT NULL CHECK (btrim(region) <> ''),
    tariff_code text NOT NULL CHECK (btrim(tariff_code) <> ''),
    equipment_code text NOT NULL CHECK (btrim(equipment_code) <> ''),
    acquisition text NOT NULL CHECK (btrim(acquisition) <> ''),
    CHECK (acquisition IN ('purchase','monthly_rental','included')),
    price_rub numeric(12,2) NOT NULL CHECK (price_rub >= 0 AND (acquisition <> 'included' OR price_rub = 0)),
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, region, tariff_code, equipment_code, acquisition),
    FOREIGN KEY (snapshot_id, region, tariff_code) REFERENCES catalog_offer (snapshot_id, region, tariff_code),
    FOREIGN KEY (snapshot_id, equipment_code) REFERENCES equipment (snapshot_id, equipment_code)
);

CREATE VIEW tariff_tool.equipment_offer WITH (security_barrier = true) AS
SELECT * FROM call_qa.equipment_offer;

GRANT SELECT ON tariff_tool.equipment_offer TO skynet_tariff_reader;

CREATE TABLE tv_package (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    package_code text NOT NULL CHECK (btrim(package_code) <> ''),
    package_name text NOT NULL,
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, package_code)
);

CREATE VIEW tariff_tool.tv_package WITH (security_barrier = true) AS
SELECT * FROM call_qa.tv_package;

GRANT SELECT ON tariff_tool.tv_package TO skynet_tariff_reader;

CREATE TABLE tariff_tv_package (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    region text NOT NULL CHECK (btrim(region) <> ''),
    tariff_code text NOT NULL CHECK (btrim(tariff_code) <> ''),
    package_code text NOT NULL CHECK (btrim(package_code) <> ''),
    monthly_price_rub numeric(12,2) CHECK (monthly_price_rub >= 0),
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, region, tariff_code, package_code),
    FOREIGN KEY (snapshot_id, region, tariff_code) REFERENCES catalog_offer (snapshot_id, region, tariff_code),
    FOREIGN KEY (snapshot_id, package_code) REFERENCES tv_package (snapshot_id, package_code)
);

CREATE VIEW tariff_tool.tariff_tv_package WITH (security_barrier = true) AS
SELECT * FROM call_qa.tariff_tv_package;

GRANT SELECT ON tariff_tool.tariff_tv_package TO skynet_tariff_reader;

CREATE TABLE tv_package_channel (
    snapshot_id bigint NOT NULL REFERENCES knowledge_snapshot,
    package_code text NOT NULL CHECK (btrim(package_code) <> ''),
    channel_code text NOT NULL CHECK (btrim(channel_code) <> ''),
    channel_name text NOT NULL,
    source_url text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (snapshot_id, package_code, channel_code),
    FOREIGN KEY (snapshot_id, package_code) REFERENCES tv_package (snapshot_id, package_code)
);

CREATE VIEW tariff_tool.tv_package_channel WITH (security_barrier = true) AS
SELECT * FROM call_qa.tv_package_channel;

GRANT SELECT ON tariff_tool.tv_package_channel TO skynet_tariff_reader;
