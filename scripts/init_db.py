"""Create the pgvector extension, all tables and vector indexes.

Usage:  python -m scripts.init_db
This is a quick-start alternative to running Alembic migrations.
"""
from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.core.database import engine
from app.core.logging import get_logger
from app.models import Base  # noqa: F401 - registers all tables

logger = get_logger("init_db")

VECTOR_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS ix_corpus_embeddings_vector
ON corpus_embeddings
USING hnsw (embedding vector_cosine_ops);
"""

# Idempotent column additions so existing databases (created before these
# fields were added) get upgraded without a full Alembic migration.
UPGRADE_SQL = [
    "ALTER TABLE construction_properties ADD COLUMN IF NOT EXISTS post_url VARCHAR(1024) DEFAULT '' NOT NULL",
    "ALTER TABLE construction_properties ADD COLUMN IF NOT EXISTS candidate JSONB DEFAULT '{}'::jsonb NOT NULL",
    "ALTER TABLE construction_properties ADD COLUMN IF NOT EXISTS checked_on DATE",
    "ALTER TABLE construction_properties ADD COLUMN IF NOT EXISTS retry_after DATE",
    "ALTER TABLE stores ADD COLUMN IF NOT EXISTS article_config JSONB DEFAULT '{}'::jsonb",
    "ALTER TABLE purchases ADD COLUMN IF NOT EXISTS purchase_date VARCHAR(64)",
    "ALTER TABLE purchases ADD COLUMN IF NOT EXISTS purchase_method VARCHAR(32)",
    "ALTER TABLE purchases ADD COLUMN IF NOT EXISTS purchase_area VARCHAR(255)",
    "ALTER TABLE purchases ADD COLUMN IF NOT EXISTS quantity INTEGER DEFAULT 1 NOT NULL",
    "ALTER TABLE purchases ADD COLUMN IF NOT EXISTS quantity_unit VARCHAR(16) DEFAULT '点' NOT NULL",
    "ALTER TABLE article_versions ADD COLUMN IF NOT EXISTS rendered_html TEXT DEFAULT ''",
    "ALTER TABLE purchase_images ADD COLUMN IF NOT EXISTS product_index INTEGER",
    "ALTER TABLE stores ADD COLUMN IF NOT EXISTS sort_order INTEGER DEFAULT 0 NOT NULL",
    "ALTER TABLE articles ADD COLUMN IF NOT EXISTS related_posts JSONB DEFAULT '[]'::jsonb",
    # Staff blog (NEWS from staff photos)
    "ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS persona_id UUID REFERENCES personas(id) ON DELETE SET NULL",
    "ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS photos JSONB DEFAULT '[]'::jsonb NOT NULL",
    "ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS staff_note TEXT DEFAULT '' NOT NULL",
    "ALTER TABLE news_articles ADD COLUMN IF NOT EXISTS closing_line TEXT DEFAULT '' NOT NULL",
]

# New values for the native ``job_type`` enum (Phase 3 NEWS). create_all only
# creates the type on a fresh database, so existing ones need ALTER TYPE. Run
# in AUTOCOMMIT: a failed statement must not abort the main transaction.
ENUM_UPGRADE_SQL = [
    "ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'NEWS_RESEARCH'",
    "ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'NEWS_ARTICLE'",
    "ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'NEWS_WORDPRESS'",
    "ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'NEWS_STOCK'",
    "ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'NEWS_STAFF_BLOG'",
]


async def init() -> None:
    async with engine.begin() as conn:
        logger.info("Ensuring pgvector extension...")
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        logger.info("Creating tables...")
        await conn.run_sync(Base.metadata.create_all)
        logger.info("Applying idempotent column upgrades...")
        for stmt in UPGRADE_SQL:
            try:
                await conn.execute(text(stmt))
            except Exception as exc:  # pragma: no cover
                logger.warning("Upgrade skipped (%s): %s", stmt[:60], exc)
        logger.info("Creating vector index...")
        try:
            await conn.execute(text(VECTOR_INDEX_SQL))
        except Exception as exc:  # pragma: no cover
            logger.warning("Could not create HNSW index (continuing): %s", exc)
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        logger.info("Applying enum upgrades...")
        for stmt in ENUM_UPGRADE_SQL:
            try:
                await conn.execute(text(stmt))
            except Exception as exc:  # pragma: no cover
                logger.warning("Enum upgrade skipped (%s): %s", stmt[:60], exc)
    await engine.dispose()
    logger.info("Database initialization complete.")


if __name__ == "__main__":
    asyncio.run(init())
