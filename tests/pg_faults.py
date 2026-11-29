"""Transient faults in only the session-private additive workspace namespace."""

from contextlib import contextmanager
from uuid import uuid4

from psycopg import sql


@contextmanager
def reject_bridge_inserts(connect):
    name = "qa_reject_" + uuid4().hex
    with connect() as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname NOT IN "
            "('pg_catalog','information_schema','call_qa','tariff_tool') "
            "AND schemaname NOT LIKE 'pg_toast%' ORDER BY 1,2"
        ).fetchall()
        assert tables, "D6 requires an additive workspace bridge, separate from call_qa"
        function = sql.SQL("{}.{}").format(
            sql.Identifier(tables[0][0]), sql.Identifier(name)
        )
        conn.execute(
            sql.SQL(
                "CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'Synthetic workspace indexing failure'; END $$"
            ).format(function)
        )
        for schema, table in tables:
            conn.execute(
                sql.SQL(
                    "CREATE TRIGGER {} BEFORE INSERT ON {}.{} "
                    "FOR EACH ROW EXECUTE FUNCTION {}()"
                ).format(
                    sql.Identifier(name),
                    sql.Identifier(schema),
                    sql.Identifier(table),
                    function,
                )
            )
        conn.commit()
        try:
            yield
        finally:
            for schema, table in tables:
                conn.execute(
                    sql.SQL("DROP TRIGGER {} ON {}.{}").format(
                        sql.Identifier(name),
                        sql.Identifier(schema),
                        sql.Identifier(table),
                    )
                )
            conn.execute(sql.SQL("DROP FUNCTION {}()").format(function))
            conn.commit()
