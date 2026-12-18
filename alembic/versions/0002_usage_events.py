"""Local AI usage metering events.

Revision ID: 0002_usage_events
Revises: 0001_initial
Create Date: 2026-12-15

The application creates this table lazily with ``CREATE TABLE IF NOT EXISTS``
on first use (see ``app/usage.py``). This migration reproduces exactly the
same schema and index so ``alembic upgrade head`` works for both a fresh
database and an existing database created by older builds. All statements are
idempotent.
"""

from __future__ import annotations

from alembic import op

revision = "0002_usage_events"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            day TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            source TEXT,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL,
            estimated INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_day ON usage_events(day)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_usage_events_day")
    op.execute("DROP TABLE IF EXISTS usage_events")
