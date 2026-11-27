CREATE SCHEMA tariff_tool;

CREATE ROLE skynet_tariff_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD NULL;

ALTER ROLE skynet_tariff_reader SET search_path TO pg_catalog, tariff_tool;
ALTER ROLE skynet_tariff_reader SET default_transaction_read_only TO on;

REVOKE ALL ON SCHEMA tariff_tool FROM PUBLIC;
REVOKE ALL ON SCHEMA call_qa FROM PUBLIC;

-- The migration owner can read the catalogue. The tool reads through this
-- projection and has no privilege on the underlying tables.
CREATE VIEW tariff_tool.tariff_fact WITH (security_barrier = true) AS
SELECT fact.id AS fact_id,
       fact.snapshot_id,
       fact.tariff_code,
       fact.region,
       fact.fact_key,
       fact.value,
       fact.unit,
       fact.valid_from,
       fact.valid_until,
       fact.source_url,
       fact.observed_at,
       snapshot.published_at AS snapshot_published_at
FROM call_qa.tariff_fact AS fact
JOIN call_qa.knowledge_snapshot AS snapshot ON snapshot.id = fact.snapshot_id;

REVOKE ALL ON tariff_tool.tariff_fact FROM PUBLIC;
GRANT USAGE ON SCHEMA tariff_tool TO skynet_tariff_reader;
GRANT SELECT ON tariff_tool.tariff_fact TO skynet_tariff_reader;
