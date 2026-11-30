"""AI Visualizer Studio sessions, tasks, events, assets and change history.

Revision ID: 214
Revises: 213
Create Date: 2026-11-30

These tables describe the AI orchestration layer only. The native editor
composition stays in the project snapshot; no second composition schema is
introduced here.
"""

from __future__ import annotations

from alembic import op

revision = "214"
down_revision = "213"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_studio_sessions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            composition_id TEXT,
            title TEXT NOT NULL,
            prompt TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'archived', 'failed')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_sessions_user_updated
        ON ai_studio_sessions(user_id, updated_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_sessions_composition
        ON ai_studio_sessions(user_id, composition_id)
        WHERE composition_id IS NOT NULL
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_studio_tasks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL
                REFERENCES ai_studio_sessions(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            task_type TEXT NOT NULL
                CHECK (task_type IN ('generate', 'modify', 'recreate')),
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN (
                    'queued', 'running', 'applying', 'validating',
                    'succeeded', 'failed', 'cancelled'
                )),
            prompt TEXT NOT NULL,
            options JSONB NOT NULL DEFAULT '{}'::jsonb,
            progress DOUBLE PRECISION NOT NULL DEFAULT 0
                CHECK (progress >= 0 AND progress <= 1),
            error TEXT,
            registry_version TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            started_at TIMESTAMPTZ,
            completed_at TIMESTAMPTZ
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_tasks_session
        ON ai_studio_tasks(session_id, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_tasks_user_status
        ON ai_studio_tasks(user_id, status, updated_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_tasks_registry
        ON ai_studio_tasks(registry_version)
        WHERE registry_version IS NOT NULL
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_studio_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL
                REFERENCES ai_studio_sessions(id) ON DELETE CASCADE,
            task_id UUID NOT NULL
                REFERENCES ai_studio_tasks(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            sequence BIGINT NOT NULL CHECK (sequence > 0),
            event_type TEXT NOT NULL,
            payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (task_id, sequence)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_events_task_sequence
        ON ai_studio_events(task_id, sequence)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_events_user_created
        ON ai_studio_events(user_id, created_at DESC)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_studio_assets (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL
                REFERENCES ai_studio_sessions(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            asset_type TEXT NOT NULL,
            name TEXT NOT NULL,
            prompt TEXT NOT NULL,
            provider TEXT,
            model TEXT,
            storage_reference TEXT,
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN (
                    'planned', 'generating', 'ready', 'failed', 'reused'
                )),
            width INTEGER CHECK (width IS NULL OR width >= 0),
            height INTEGER CHECK (height IS NULL OR height >= 0),
            cost NUMERIC(12, 6),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_assets_session
        ON ai_studio_assets(session_id, created_at)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_assets_user_status
        ON ai_studio_assets(user_id, status)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_studio_changes (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL
                REFERENCES ai_studio_sessions(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            task_id UUID REFERENCES ai_studio_tasks(id) ON DELETE SET NULL,
            composition_id TEXT,
            operation TEXT NOT NULL,
            affected_component_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            previous_state JSONB,
            new_state JSONB,
            status TEXT NOT NULL DEFAULT 'applied'
                CHECK (status IN ('applied', 'reverted', 'failed')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_changes_user_composition
        ON ai_studio_changes(user_id, composition_id, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ai_studio_changes_session
        ON ai_studio_changes(session_id, created_at DESC)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS editor_capability_versions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            registry_version TEXT NOT NULL UNIQUE,
            editor_version TEXT NOT NULL,
            registry_data JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_editor_capability_versions_created
        ON editor_capability_versions(created_at DESC)
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS
            editor_capability_versions,
            ai_studio_changes,
            ai_studio_assets,
            ai_studio_events,
            ai_studio_tasks,
            ai_studio_sessions
        CASCADE
        """
    )
