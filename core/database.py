import os
from pathlib import Path

from sqlalchemy import URL, create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url():
    if os.getenv("SKYNET_PRODUCT_DB"):
        return URL.create("postgresql+psycopg", os.environ["PGUSER"], os.environ["PGPASSWORD"],
                          os.environ["PGHOST"], int(os.environ["PGPORT"]), os.environ["PGDATABASE"])
    return os.getenv("DATABASE_URL", "sqlite:///./data/skynet.db").strip()


def make_engine(url: str | None = None):
    target = url or database_url()
    if str(target).startswith("sqlite"):
        Path("data").mkdir(parents=True, exist_ok=True)
        return create_engine(target, connect_args={"check_same_thread": False})
    return create_engine(target, pool_pre_ping=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_database() -> None:
    if os.getenv("SKYNET_PRODUCT_DB"):
        return  # Flyway owns the product schema.
    from core import models  # noqa: F401 - register ORM models before create_all

    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        # Preserve existing local review workspaces from the transcription branch.
        from sqlalchemy import inspect
        with engine.begin() as conn:
            for table, additions in {"calls": {"model_report": "JSON"},
                    "transcript_segments": {"words": "JSON", "audio_vote": "INTEGER"}}.items():
                existing = {col["name"] for col in inspect(conn).get_columns(table)}
                for name, kind in additions.items():
                    if name not in existing:
                        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
