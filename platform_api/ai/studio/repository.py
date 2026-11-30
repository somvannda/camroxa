"""Repository for AI Studio sessions, tasks, events, assets and changes."""

from __future__ import annotations

import json
from typing import Any, Protocol
from uuid import UUID, uuid4

from platform_api.ai.studio.models import (
    AiStudioAssetRow,
    AiStudioCapabilityVersionRow,
    AiStudioChangeRow,
    AiStudioEventRow,
    AiStudioSessionRow,
    AiStudioTaskRow,
    AiStudioUsageRow,
    AiStudioUsageTotals,
)


class DatabaseProtocol(Protocol):
    async def execute(self, query: str, *args: Any) -> str: ...
    async def fetch(self, query: str, *args: Any) -> list[Any]: ...
    async def fetchrow(self, query: str, *args: Any) -> Any: ...
    async def fetchval(self, query: str, *args: Any) -> Any: ...


def _json(value: Any) -> str:
    return json.dumps(value if value is not None else {}, separators=(",", ":"))


def _load(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return fallback
    return value


def _uuid(value: Any) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


SESSION_COLUMNS = """
    id, user_id, composition_id, title, prompt, status, created_at, updated_at
"""

TASK_COLUMNS = """
    id, session_id, user_id, task_type, status, prompt, options, progress,
    error, registry_version, created_at, updated_at, started_at, completed_at
"""

EVENT_COLUMNS = """
    sequence, session_id, task_id, user_id, event_type, payload, created_at
"""

ASSET_COLUMNS = """
    id, session_id, user_id, asset_type, name, prompt, provider, model,
    storage_reference, status, width, height, cost, metadata, created_at,
    dedupe_key
"""

CHANGE_COLUMNS = """
    id, session_id, user_id, task_id, composition_id, operation,
    affected_component_ids, previous_state, new_state, status, created_at
"""

USAGE_COLUMNS = """
    id, session_id, task_id, user_id, kind, provider, model, input_tokens,
    output_tokens, cost, latency_ms, metadata, created_at
"""


def _session(row: Any) -> AiStudioSessionRow:
    return AiStudioSessionRow(
        id=_uuid(row["id"]),
        user_id=_uuid(row["user_id"]),
        composition_id=row["composition_id"],
        title=row["title"],
        prompt=row["prompt"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _task(row: Any) -> AiStudioTaskRow:
    return AiStudioTaskRow(
        id=_uuid(row["id"]),
        session_id=_uuid(row["session_id"]),
        user_id=_uuid(row["user_id"]),
        task_type=row["task_type"],
        status=row["status"],
        prompt=row["prompt"],
        options=_load(row["options"], {}),
        progress=float(row["progress"] or 0.0),
        error=row["error"],
        registry_version=row["registry_version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
    )


def _event(row: Any) -> AiStudioEventRow:
    return AiStudioEventRow(
        sequence=int(row["sequence"]),
        session_id=_uuid(row["session_id"]),
        task_id=_uuid(row["task_id"]),
        user_id=_uuid(row["user_id"]),
        event_type=row["event_type"],
        payload=_load(row["payload"], {}),
        created_at=row["created_at"],
    )


def _asset(row: Any) -> AiStudioAssetRow:
    return AiStudioAssetRow(
        id=_uuid(row["id"]),
        session_id=_uuid(row["session_id"]),
        user_id=_uuid(row["user_id"]),
        asset_type=row["asset_type"],
        name=row["name"],
        prompt=row["prompt"],
        provider=row["provider"],
        model=row["model"],
        storage_reference=row["storage_reference"],
        status=row["status"],
        width=row["width"],
        height=row["height"],
        cost=float(row["cost"]) if row["cost"] is not None else None,
        metadata=_load(row["metadata"], {}),
        created_at=row["created_at"],
        dedupe_key=row["dedupe_key"],
    )


def _change(row: Any) -> AiStudioChangeRow:
    return AiStudioChangeRow(
        id=_uuid(row["id"]),
        session_id=_uuid(row["session_id"]),
        user_id=_uuid(row["user_id"]),
        task_id=_uuid(row["task_id"]) if row["task_id"] else None,
        composition_id=row["composition_id"],
        operation=row["operation"],
        affected_component_ids=list(_load(row["affected_component_ids"], [])),
        previous_state=_load(row["previous_state"], None),
        new_state=_load(row["new_state"], None),
        status=row["status"],
        created_at=row["created_at"],
    )


def _usage(row: Any) -> AiStudioUsageRow:
    return AiStudioUsageRow(
        id=_uuid(row["id"]),
        session_id=_uuid(row["session_id"]),
        task_id=_uuid(row["task_id"]),
        user_id=_uuid(row["user_id"]),
        kind=row["kind"],
        provider=row["provider"],
        model=row["model"],
        input_tokens=int(row["input_tokens"] or 0),
        output_tokens=int(row["output_tokens"] or 0),
        cost=float(row["cost"] or 0.0),
        latency_ms=int(row["latency_ms"]) if row["latency_ms"] is not None else None,
        metadata=_load(row["metadata"], {}),
        created_at=row["created_at"],
    )


class AiStudioRepository:
    def __init__(self, db: DatabaseProtocol) -> None:
        self._db = db

    async def create_session(
        self,
        *,
        user_id: UUID,
        title: str,
        prompt: str,
        composition_id: str | None = None,
        status: str = "active",
    ) -> AiStudioSessionRow:
        row = await self._db.fetchrow(
            f"""
            INSERT INTO ai_studio_sessions
                (id, user_id, composition_id, title, prompt, status)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING {SESSION_COLUMNS}
            """,
            str(uuid4()),
            str(user_id),
            composition_id,
            title,
            prompt,
            status,
        )
        return _session(row)

    async def get_session(
        self, session_id: UUID, user_id: UUID
    ) -> AiStudioSessionRow | None:
        row = await self._db.fetchrow(
            f"""
            SELECT {SESSION_COLUMNS}
            FROM ai_studio_sessions
            WHERE id = $1 AND user_id = $2
            """,
            str(session_id),
            str(user_id),
        )
        return _session(row) if row else None

    async def list_sessions(
        self,
        user_id: UUID,
        *,
        composition_id: str | None = None,
        limit: int = 50,
    ) -> list[AiStudioSessionRow]:
        if composition_id is None:
            rows = await self._db.fetch(
                f"""
                SELECT {SESSION_COLUMNS}
                FROM ai_studio_sessions
                WHERE user_id = $1
                ORDER BY updated_at DESC
                LIMIT $2
                """,
                str(user_id),
                max(1, min(200, limit)),
            )
        else:
            rows = await self._db.fetch(
                f"""
                SELECT {SESSION_COLUMNS}
                FROM ai_studio_sessions
                WHERE user_id = $1 AND composition_id = $2
                ORDER BY updated_at DESC
                LIMIT $3
                """,
                str(user_id),
                composition_id,
                max(1, min(200, limit)),
            )
        return [_session(row) for row in rows]

    async def touch_session(self, session_id: UUID, user_id: UUID) -> None:
        await self._db.execute(
            """
            UPDATE ai_studio_sessions
            SET updated_at = NOW()
            WHERE id = $1 AND user_id = $2
            """,
            str(session_id),
            str(user_id),
        )

    async def create_task(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        task_type: str,
        prompt: str,
        options: dict[str, Any] | None = None,
        registry_version: str | None = None,
        status: str = "queued",
    ) -> AiStudioTaskRow:
        row = await self._db.fetchrow(
            f"""
            INSERT INTO ai_studio_tasks
                (id, session_id, user_id, task_type, status, prompt, options,
                 registry_version)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8)
            RETURNING {TASK_COLUMNS}
            """,
            str(uuid4()),
            str(session_id),
            str(user_id),
            task_type,
            status,
            prompt,
            _json(options),
            registry_version,
        )
        return _task(row)

    async def get_task(self, task_id: UUID, user_id: UUID) -> AiStudioTaskRow | None:
        row = await self._db.fetchrow(
            f"""
            SELECT {TASK_COLUMNS}
            FROM ai_studio_tasks
            WHERE id = $1 AND user_id = $2
            """,
            str(task_id),
            str(user_id),
        )
        return _task(row) if row else None

    async def list_tasks(
        self, session_id: UUID, user_id: UUID, *, limit: int = 100
    ) -> list[AiStudioTaskRow]:
        rows = await self._db.fetch(
            f"""
            SELECT {TASK_COLUMNS}
            FROM ai_studio_tasks
            WHERE session_id = $1 AND user_id = $2
            ORDER BY created_at ASC
            LIMIT $3
            """,
            str(session_id),
            str(user_id),
            max(1, min(500, limit)),
        )
        return [_task(row) for row in rows]

    async def update_task_status(
        self,
        task_id: UUID,
        user_id: UUID,
        *,
        status: str,
        error: str | None = None,
        progress: float | None = None,
    ) -> AiStudioTaskRow | None:
        row = await self._db.fetchrow(
            f"""
            UPDATE ai_studio_tasks
            SET status = $3,
                error = $4,
                progress = COALESCE($5, progress),
                started_at = CASE
                    WHEN $3 IN ('running', 'applying', 'validating')
                         AND started_at IS NULL THEN NOW()
                    ELSE started_at END,
                completed_at = CASE
                    WHEN $3 IN ('succeeded', 'failed', 'cancelled') THEN NOW()
                    ELSE completed_at END,
                updated_at = NOW()
            WHERE id = $1 AND user_id = $2
            RETURNING {TASK_COLUMNS}
            """,
            str(task_id),
            str(user_id),
            status,
            error,
            progress,
        )
        return _task(row) if row else None

    async def update_task_progress(
        self, task_id: UUID, user_id: UUID, progress: float
    ) -> None:
        await self._db.execute(
            """
            UPDATE ai_studio_tasks
            SET progress = $3, updated_at = NOW()
            WHERE id = $1 AND user_id = $2
            """,
            str(task_id),
            str(user_id),
            max(0.0, min(1.0, float(progress))),
        )

    async def append_event(
        self,
        *,
        task_id: UUID,
        session_id: UUID,
        user_id: UUID,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> AiStudioEventRow:
        row = await self._db.fetchrow(
            f"""
            INSERT INTO ai_studio_events
                (id, session_id, task_id, user_id, sequence, event_type, payload)
            SELECT $1, $2, $3, $4,
                   COALESCE(MAX(sequence), 0) + 1,
                   $5, $6::jsonb
            FROM ai_studio_events
            WHERE task_id = $3
            RETURNING {EVENT_COLUMNS}
            """,
            str(uuid4()),
            str(session_id),
            str(task_id),
            str(user_id),
            event_type,
            _json(payload),
        )
        return _event(row)

    async def list_events(
        self,
        task_id: UUID,
        user_id: UUID,
        *,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> list[AiStudioEventRow]:
        rows = await self._db.fetch(
            f"""
            SELECT {EVENT_COLUMNS}
            FROM ai_studio_events
            WHERE task_id = $1 AND user_id = $2 AND sequence > $3
            ORDER BY sequence ASC
            LIMIT $4
            """,
            str(task_id),
            str(user_id),
            int(after_sequence),
            max(1, min(1_000, limit)),
        )
        return [_event(row) for row in rows]

    async def create_asset(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        asset_type: str,
        name: str,
        prompt: str,
        status: str = "planned",
        provider: str | None = None,
        model: str | None = None,
        storage_reference: str | None = None,
        width: int | None = None,
        height: int | None = None,
        cost: float | None = None,
        metadata: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
    ) -> AiStudioAssetRow:
        row = await self._db.fetchrow(
            f"""
            INSERT INTO ai_studio_assets
                (id, session_id, user_id, asset_type, name, prompt, provider,
                 model, storage_reference, status, width, height, cost, metadata,
                 dedupe_key)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,
                    $14::jsonb, $15)
            RETURNING {ASSET_COLUMNS}
            """,
            str(uuid4()),
            str(session_id),
            str(user_id),
            asset_type,
            name,
            prompt,
            provider,
            model,
            storage_reference,
            status,
            width,
            height,
            cost,
            _json(metadata),
            dedupe_key,
        )
        return _asset(row)

    async def get_asset(
        self, asset_id: UUID, user_id: UUID
    ) -> AiStudioAssetRow | None:
        row = await self._db.fetchrow(
            f"""
            SELECT {ASSET_COLUMNS}
            FROM ai_studio_assets
            WHERE id = $1 AND user_id = $2
            """,
            str(asset_id),
            str(user_id),
        )
        return _asset(row) if row else None

    async def find_reusable_asset(
        self,
        user_id: UUID,
        dedupe_key: str,
    ) -> AiStudioAssetRow | None:
        """Oldest ready asset for this user and key; the bytes are shared."""
        if not dedupe_key:
            return None
        row = await self._db.fetchrow(
            f"""
            SELECT {ASSET_COLUMNS}
            FROM ai_studio_assets
            WHERE user_id = $1
              AND dedupe_key = $2
              AND status IN ('ready', 'reused')
              AND storage_reference IS NOT NULL
            ORDER BY created_at ASC
            LIMIT 1
            """,
            str(user_id),
            dedupe_key,
        )
        return _asset(row) if row else None

    async def list_assets(
        self, session_id: UUID, user_id: UUID
    ) -> list[AiStudioAssetRow]:
        rows = await self._db.fetch(
            f"""
            SELECT {ASSET_COLUMNS}
            FROM ai_studio_assets
            WHERE session_id = $1 AND user_id = $2
            ORDER BY created_at ASC
            """,
            str(session_id),
            str(user_id),
        )
        return [_asset(row) for row in rows]

    async def update_asset(
        self,
        asset_id: UUID,
        user_id: UUID,
        *,
        status: str | None = None,
        storage_reference: str | None = None,
        cost: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AiStudioAssetRow | None:
        row = await self._db.fetchrow(
            f"""
            UPDATE ai_studio_assets
            SET status = COALESCE($3, status),
                storage_reference = COALESCE($4, storage_reference),
                cost = COALESCE($5, cost),
                metadata = COALESCE($6::jsonb, metadata)
            WHERE id = $1 AND user_id = $2
            RETURNING {ASSET_COLUMNS}
            """,
            str(asset_id),
            str(user_id),
            status,
            storage_reference,
            cost,
            _json(metadata) if metadata is not None else None,
        )
        return _asset(row) if row else None

    async def record_change(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        task_id: UUID | None,
        composition_id: str | None,
        operation: str,
        affected_component_ids: list[str],
        previous_state: dict[str, Any] | None,
        new_state: dict[str, Any] | None,
        status: str = "applied",
    ) -> AiStudioChangeRow:
        row = await self._db.fetchrow(
            f"""
            INSERT INTO ai_studio_changes
                (id, session_id, user_id, task_id, composition_id, operation,
                 affected_component_ids, previous_state, new_state, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9::jsonb, $10)
            RETURNING {CHANGE_COLUMNS}
            """,
            str(uuid4()),
            str(session_id),
            str(user_id),
            str(task_id) if task_id else None,
            composition_id,
            operation,
            _json(affected_component_ids),
            _json(previous_state) if previous_state is not None else None,
            _json(new_state) if new_state is not None else None,
            status,
        )
        return _change(row)

    async def list_changes(
        self,
        *,
        user_id: UUID,
        composition_id: str | None = None,
        limit: int = 100,
    ) -> list[AiStudioChangeRow]:
        if composition_id is None:
            rows = await self._db.fetch(
                f"""
                SELECT {CHANGE_COLUMNS}
                FROM ai_studio_changes
                WHERE user_id = $1
                ORDER BY created_at DESC
                LIMIT $2
                """,
                str(user_id),
                max(1, min(500, limit)),
            )
        else:
            rows = await self._db.fetch(
                f"""
                SELECT {CHANGE_COLUMNS}
                FROM ai_studio_changes
                WHERE user_id = $1 AND composition_id = $2
                ORDER BY created_at DESC
                LIMIT $3
                """,
                str(user_id),
                composition_id,
                max(1, min(500, limit)),
            )
        return [_change(row) for row in rows]

    async def get_change(
        self, change_id: UUID, user_id: UUID
    ) -> AiStudioChangeRow | None:
        row = await self._db.fetchrow(
            f"""
            SELECT {CHANGE_COLUMNS}
            FROM ai_studio_changes
            WHERE id = $1 AND user_id = $2
            """,
            str(change_id),
            str(user_id),
        )
        return _change(row) if row else None

    async def mark_change_reverted(self, change_id: UUID, user_id: UUID) -> None:
        await self._db.execute(
            """
            UPDATE ai_studio_changes
            SET status = 'reverted'
            WHERE id = $1 AND user_id = $2
            """,
            str(change_id),
            str(user_id),
        )

    async def record_capability_version(
        self,
        *,
        registry_version: str,
        editor_version: str,
        registry_data: dict[str, Any],
    ) -> AiStudioCapabilityVersionRow:
        row = await self._db.fetchrow(
            """
            INSERT INTO editor_capability_versions
                (id, registry_version, editor_version, registry_data)
            VALUES ($1, $2, $3, $4::jsonb)
            ON CONFLICT (registry_version) DO UPDATE
                SET editor_version = EXCLUDED.editor_version,
                    registry_data = EXCLUDED.registry_data
            RETURNING id, registry_version, editor_version, registry_data,
                      created_at
            """,
            str(uuid4()),
            registry_version,
            editor_version,
            _json(registry_data),
        )
        return AiStudioCapabilityVersionRow(
            id=_uuid(row["id"]),
            registry_version=row["registry_version"],
            editor_version=row["editor_version"],
            registry_data=_load(row["registry_data"], {}),
            created_at=row["created_at"],
        )

    async def get_latest_capability_version(
        self,
    ) -> AiStudioCapabilityVersionRow | None:
        row = await self._db.fetchrow(
            """
            SELECT id, registry_version, editor_version, registry_data, created_at
            FROM editor_capability_versions
            ORDER BY created_at DESC
            LIMIT 1
            """
        )
        if not row:
            return None
        return AiStudioCapabilityVersionRow(
            id=_uuid(row["id"]),
            registry_version=row["registry_version"],
            editor_version=row["editor_version"],
            registry_data=_load(row["registry_data"], {}),
            created_at=row["created_at"],
        )

    async def get_capability_version(
        self, registry_version: str
    ) -> AiStudioCapabilityVersionRow | None:
        row = await self._db.fetchrow(
            """
            SELECT id, registry_version, editor_version, registry_data, created_at
            FROM editor_capability_versions
            WHERE registry_version = $1
            """,
            registry_version,
        )
        if not row:
            return None
        return AiStudioCapabilityVersionRow(
            id=_uuid(row["id"]),
            registry_version=row["registry_version"],
            editor_version=row["editor_version"],
            registry_data=_load(row["registry_data"], {}),
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------------
    # Usage telemetry
    # ------------------------------------------------------------------

    async def record_usage(
        self,
        *,
        session_id: UUID,
        task_id: UUID,
        user_id: UUID,
        provider: str,
        model: str,
        kind: str = "text",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost: float = 0.0,
        latency_ms: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AiStudioUsageRow:
        row = await self._db.fetchrow(
            f"""
            INSERT INTO ai_studio_usage
                (id, session_id, task_id, user_id, kind, provider, model,
                 input_tokens, output_tokens, cost, latency_ms, metadata)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::jsonb)
            RETURNING {USAGE_COLUMNS}
            """,
            str(uuid4()),
            str(session_id),
            str(task_id),
            str(user_id),
            kind,
            provider,
            model,
            max(0, int(input_tokens)),
            max(0, int(output_tokens)),
            max(0.0, float(cost)),
            latency_ms,
            _json(metadata),
        )
        return _usage(row)

    async def usage_totals(
        self,
        user_id: UUID,
        session_id: UUID | None = None,
    ) -> AiStudioUsageTotals:
        where = "user_id = $1"
        args: list[Any] = [str(user_id)]
        if session_id is not None:
            where += " AND session_id = $2"
            args.append(str(session_id))
        row = await self._db.fetchrow(
            f"""
            SELECT
                COUNT(*) AS calls,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens,
                COALESCE(SUM(cost), 0) AS cost
            FROM ai_studio_usage
            WHERE {where}
            """,
            *args,
        )
        if not row:
            return AiStudioUsageTotals()
        return AiStudioUsageTotals(
            calls=int(row["calls"] or 0),
            input_tokens=int(row["input_tokens"] or 0),
            output_tokens=int(row["output_tokens"] or 0),
            cost=float(row["cost"] or 0.0),
        )

    async def list_usage(
        self,
        session_id: UUID,
        user_id: UUID,
        *,
        limit: int = 50,
    ) -> list[AiStudioUsageRow]:
        rows = await self._db.fetch(
            f"""
            SELECT {USAGE_COLUMNS}
            FROM ai_studio_usage
            WHERE session_id = $1 AND user_id = $2
            ORDER BY created_at DESC
            LIMIT $3
            """,
            str(session_id),
            str(user_id),
            max(1, min(200, limit)),
        )
        return [_usage(row) for row in rows]
