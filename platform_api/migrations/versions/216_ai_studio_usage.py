"""AI Studio usage telemetry: one row per provider call.

Revision ID: 216
Revises: 215
Create Date: 2026-11-30

Cost is an estimate derived from the model registry cost tier. Token counts come
from the provider response when present and are marked `estimatedTokens` when the
provider does not report usage.
"""

from __future__ import annotations

from alembic import op

revision = "216"
down_revision = "215"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_studio_usage (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL
                REFERENCES ai_studio_sessions(id) ON DELETE CASCADE,
            task_id UUID NOT NULL
                REFERENCES ai_studio_tasks(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'text'
                CHECK (kind IN ('text', 'image')),
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0
                CHECK (input_tokens >= 0),
            output_tokens INTEGER NOT NULL DEFAULT 0
                CHECK (output_tokens >= 0),
            cost NUMERIC(12, 6) NOT NULL DEFAULT 0
                CHECK (cost >= 0),
            latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_usage_task
        ON ai_studio_usage(task_id, created_at)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_usage_session
        ON ai_studio_usage(session_id, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_usage_user_created
        ON ai_studio_usage(user_id, created_at DESC)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_studio_usage CASCADE")
