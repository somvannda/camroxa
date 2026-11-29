"""Lookup indexes for the polled progress endpoint.

Revision ID: 212
Revises: 211
Create Date: 2026-11-29

`GET /api/v1/progress` filters batches, songs, suno tasks, image jobs and
publish/upload rows by ``user_id`` + ``batch_id``. None of those columns were
indexed together, so every poll ran sequential scans (141 ms on songs alone with
12k rows) and the desktop's frequent polling pushed p90 to ~6 s, which surfaced
as "Unable to load progress rows ... stale" in the app.
"""

from __future__ import annotations

from alembic import op

revision = "212"
down_revision = "211"
branch_labels = None
depends_on = None

_INDEXES = (
    ("idx_songs_user_batch", "songs", "(user_id, batch_id)"),
    ("idx_suno_tasks_user_batch", "suno_tasks", "(user_id, batch_id)"),
    ("idx_image_jobs_user_batch", "image_jobs", "(user_id, batch_id)"),
    ("idx_batches_user_created", "batches", "(user_id, created_at DESC)"),
)


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {columns}")


def downgrade() -> None:
    for name, _table, _columns in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
