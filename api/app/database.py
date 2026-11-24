from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repomind_common.config import get_settings
from repomind_common.migrate import run_with_retry

settings = get_settings()
# pool_pre_ping: hosted Postgres (Neon) suspends after a few idle minutes and drops pooled connections; without
# a ping the first request afterwards failed with "connection is closed" (HTTP 500). pool_recycle retires
# connections before such idle cut-offs.
engine = create_async_engine(settings.database_url, echo=False, pool_size=10, max_overflow=20,
                             pool_pre_ping=True, pool_recycle=240)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db():
    """Apply pending schema migrations (safe to run concurrently with the worker)."""
    await run_with_retry(engine)


async def get_db():
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
