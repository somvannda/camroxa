"""Latest-row lookups used by the music history endpoint.

Revision ID: 213
Revises: 212
Create Date: 2026-11-29

`GET /api/v1/music/history` joins, per song, the newest `suno_tasks` row and the
newest `youtube_upload_jobs` row (both `ORDER BY updated_at DESC, created_at
DESC LIMIT 1`). Without an index on `(song_id, updated_at, created_at)` those
laterals sort every task for the song, and the endpoint measured 11-12 s before
the reconcile fix and ~3 s after it.
"""

from __future__ import annotations

from alembic import op

revision = "213"
down_revision = "212"
branch_labels = None
depends_on = None

_INDEXES = (
    (
        "idx_suno_tasks_song_latest",
        "suno_tasks",
        "(song_id, updated_at DESC, created_at DESC)",
    ),
    (
        "idx_youtube_jobs_song_latest",
        "youtube_upload_jobs",
        "(song_id, updated_at DESC, created_at DESC)",
    ),
)


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {columns}")


def downgrade() -> None:
    for name, _table, _columns in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
