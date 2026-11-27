import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    return os.getenv("DATABASE_URL", "sqlite:///./data/skynet.db").strip()


def make_engine(url: str | None = None):
    target = url or database_url()
    if target.startswith("sqlite"):
        Path("data").mkdir(parents=True, exist_ok=True)
        return create_engine(target, connect_args={"check_same_thread": False})
    return create_engine(target, pool_pre_ping=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_database() -> None:
    from core import models  # noqa: F401 - register ORM models before create_all

    Base.metadata.create_all(bind=engine)
