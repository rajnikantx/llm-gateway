"""Async SQLAlchemy 2.0 engine and session lifecycle management."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from gateway.config import Settings


class DatabaseManager:
    """Manages the async SQLAlchemy engine and session factory."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.engine: AsyncEngine | None = None
        self.session_factory: async_sessionmaker[AsyncSession] | None = None

    def init(self) -> None:
        """Create the async engine and session maker."""
        url = self._settings.database_url
        if not url:
            self.engine = None
            self.session_factory = None
            return
        if url.startswith("sqlite"):
            engine_kwargs: dict[str, object] = {"future": True}
            if ":memory:" in url:
                engine_kwargs["poolclass"] = StaticPool
                engine_kwargs["connect_args"] = {"check_same_thread": False}
            self.engine = create_async_engine(url, **engine_kwargs)
        else:
            connect_args: dict[str, object] = {}
            if "pooler.supabase.com" in url:
                # Required for Supabase Supavisor / PgBouncer compatibility with asyncpg
                connect_args["statement_cache_size"] = 0
            self.engine = create_async_engine(
                url,
                pool_size=self._settings.db_pool_size,
                max_overflow=self._settings.db_max_overflow,
                pool_pre_ping=True,
                connect_args=connect_args,
                future=True,
            )
        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    async def close(self) -> None:
        """Dispose the underlying connection pool."""
        if self.engine is not None:
            await self.engine.dispose()
            self.engine = None
            self.session_factory = None

    async def ping(self) -> tuple[bool, str | None]:
        """Run a lightweight connectivity check against PostgreSQL."""
        if self.engine is None:
            return False, "database engine not initialized"
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True, None
        except Exception as exc:
            return False, str(exc)
