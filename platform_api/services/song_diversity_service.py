"""Shared cross-user song text registry for title/lyrics/description uniqueness.

Custom-mode drafts write every generated title, lyrics block and Suno-lyrics
description into one global PostgreSQL table. Entries are claimed with a
unique ``(kind, hash)`` reservation before they are accepted and finalized
when the draft is saved. Near-duplicate lyrics and descriptions are checked
against recent rows so the LLM cannot simply paraphrase a recent song.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Sequence
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

# Registry kinds. ``prompt`` is the short description SLAI sol writes for
# Suno's lyrics API - it is the fastest way to catch repeated song concepts.
KIND_TITLE = "title"
KIND_LYRICS = "lyrics"
KIND_PROMPT = "prompt"

STALE_RESERVATION_SECONDS = 900
LYRICS_SIMILARITY_THRESHOLD = 0.55
PROMPT_SIMILARITY_THRESHOLD = 0.70
SIMHASH_MAX_HAMMING = 16
SIMILARITY_WINDOW_DAYS = 90
SIMILARITY_CANDIDATE_LIMIT = 5000

_RECENT_TITLE_LIMIT = 150
_RECENT_OPENING_LIMIT = 40
_RECENT_PROMPT_LIMIT = 25
_USER_RECENT_LIMIT = 50

_MASK64 = (1 << 64) - 1


@dataclass(frozen=True, slots=True)
class AvoidSnapshot:
    titles: tuple[str, ...] = ()
    openings: tuple[str, ...] = ()
    prompts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RegistryClaim:
    """Result of trying to reserve one registry entry.

    ``unavailable`` means the registry could not be reached (for example a
    rollout before the migration ran). Callers should let generation continue
    rather than fail every draft, but never treat that as a uniqueness check.
    """

    claim_id: int | None = None
    token: str | None = None
    claimed: bool = True
    unavailable: bool = False


@dataclass(frozen=True, slots=True)
class SimilarityMatch:
    similarity: float
    matched_song_id: str = ""


def normalize_unicode(text: Any) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def normalize_text(text: Any) -> str:
    """Lowercase, strip punctuation and collapse whitespace for comparisons."""
    value = normalize_unicode(text).casefold()
    value = re.sub(r"[^\w\s]|_", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def normalize_lyrics(lyrics: Any) -> str:
    """Normalize lyric content lines, ignoring section headers."""
    lines: list[str] = []
    for raw_line in normalize_unicode(lyrics).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            continue
        lines.append(line)
    return normalize_text("\n".join(lines))


def text_hash(norm: str) -> str:
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def fingerprint(text: Any, *, kind: str = KIND_TITLE) -> tuple[str, str]:
    """Return ``(normalized, sha256)`` for a title/prompt/lyrics string."""
    norm = normalize_lyrics(text) if kind == KIND_LYRICS else normalize_text(text)
    return norm, text_hash(norm)


def content_lines(lyrics: Any) -> list[str]:
    lines: list[str] = []
    for raw_line in normalize_unicode(lyrics).splitlines():
        line = raw_line.strip()
        if not line or (line.startswith("[") and line.endswith("]")):
            continue
        lines.append(line)
    return lines


def extract_opening_line(lyrics: Any, *, limit: int = 160) -> str:
    lines = content_lines(lyrics)
    return lines[0][:limit] if lines else ""


def extract_hook(lyrics: Any, *, limit: int = 160) -> str:
    """First content line in a chorus/hook section, falling back to opening."""
    lines = normalize_unicode(lyrics).splitlines()
    in_chorus = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            header = line.strip("[]").casefold()
            in_chorus = "chorus" in header or "hook" in header
            continue
        if in_chorus:
            return line[:limit]
    return extract_opening_line(lyrics, limit=limit)


def word_tokens(norm: str) -> list[str]:
    return re.findall(r"\w+", norm, flags=re.UNICODE)


def word_shingles(norm: str, *, n: int = 3) -> set[str]:
    words = word_tokens(norm)
    if not words:
        return set()
    size = min(max(1, n), len(words))
    return {" ".join(words[i : i + size]) for i in range(0, len(words) - size + 1)}


def text_similarity(left: Any, right: Any, *, kind: str = KIND_LYRICS) -> float:
    """Jaccard similarity on word shingles (1.0 = identical normalized text)."""
    norm_left = normalize_lyrics(left) if kind == KIND_LYRICS else normalize_text(left)
    norm_right = normalize_lyrics(right) if kind == KIND_LYRICS else normalize_text(right)
    if not norm_left or not norm_right:
        return 0.0
    if norm_left == norm_right:
        return 1.0
    left_shingles = word_shingles(norm_left)
    right_shingles = word_shingles(norm_right)
    if not left_shingles or not right_shingles:
        return 0.0
    union = left_shingles | right_shingles
    if not union:
        return 0.0
    return len(left_shingles & right_shingles) / len(union)


def best_text_similarity(
    text: Any,
    candidates: Iterable[str],
    *,
    kind: str = KIND_PROMPT,
) -> float:
    best = 0.0
    for candidate in candidates:
        score = text_similarity(text, candidate, kind=kind)
        if score > best:
            best = score
            if best >= 1.0:
                break
    return best


def simhash64(norm: str) -> int:
    """Return a signed 64-bit SimHash over word 3-gram shingles."""
    shingles = word_shingles(norm)
    if not shingles:
        return 0
    weights = [0] * 64
    for shingle in shingles:
        digest = hashlib.blake2b(shingle.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        for bit in range(64):
            if value & (1 << bit):
                weights[bit] += 1
            else:
                weights[bit] -= 1
    unsigned = 0
    for bit, weight in enumerate(weights):
        if weight > 0:
            unsigned |= 1 << bit
    return unsigned - (1 << 64) if unsigned >= (1 << 63) else unsigned


def hamming64(left: int, right: int) -> int:
    return ((int(left) & _MASK64) ^ (int(right) & _MASK64)).bit_count()


def _as_uuid(value: Any) -> UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _get_pool() -> Any | None:
    try:
        from platform_api.dependencies import get_db_pool

        return get_db_pool()
    except Exception:
        return None


def _dedupe(values: Iterable[str], *, limit: int | None = None) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        value = str(raw or "").strip()
        if not value:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
        if limit is not None and len(out) >= limit:
            break
    return tuple(out)


async def get_avoid_snapshot(
    user_id: str | None = None,
    *,
    language: str | None = None,
    title_limit: int = _RECENT_TITLE_LIMIT,
    opening_limit: int = _RECENT_OPENING_LIMIT,
    prompt_limit: int = _RECENT_PROMPT_LIMIT,
    user_limit: int = _USER_RECENT_LIMIT,
) -> AvoidSnapshot:
    """Load the compact recent-text avoid lists used in generation prompts."""
    del language  # Global uniqueness ignores language; kept for a future filter.
    pool = _get_pool()
    if pool is None:
        return AvoidSnapshot()
    try:
        title_rows = await pool.fetch(
            """
            SELECT text FROM song_text_registry
            WHERE kind = $1 AND status = 'final'
            ORDER BY finalized_at DESC NULLS LAST, id DESC
            LIMIT $2
            """,
            KIND_TITLE,
            max(0, int(title_limit)),
        )
        user_titles: list[str] = []
        user_uuid = _as_uuid(user_id)
        if user_uuid is not None:
            user_rows = await pool.fetch(
                """
                SELECT text FROM song_text_registry
                WHERE kind = $1 AND status = 'final' AND user_id = $2
                ORDER BY finalized_at DESC NULLS LAST, id DESC
                LIMIT $3
                """,
                KIND_TITLE,
                user_uuid,
                max(0, int(user_limit)),
            )
            user_titles = [str(row["text"] or "") for row in user_rows]
        opening_rows = await pool.fetch(
            """
            SELECT opening_line, hook FROM song_text_registry
            WHERE kind = $1 AND status = 'final'
            ORDER BY finalized_at DESC NULLS LAST, id DESC
            LIMIT $2
            """,
            KIND_LYRICS,
            max(0, int(opening_limit)),
        )
        prompt_rows = await pool.fetch(
            """
            SELECT text FROM song_text_registry
            WHERE kind = $1 AND status = 'final'
            ORDER BY finalized_at DESC NULLS LAST, id DESC
            LIMIT $2
            """,
            KIND_PROMPT,
            max(0, int(prompt_limit)),
        )
    except Exception:
        logger.warning(
            "Song diversity snapshot lookup failed; continuing with empty avoid lists.",
            exc_info=True,
        )
        return AvoidSnapshot()

    titles = _dedupe(
        [
            *user_titles,
            *(str(row["text"] or "") for row in title_rows),
        ],
        limit=max(title_limit + user_limit, 1),
    )
    openings = _dedupe(
        [
            *(str(row["opening_line"] or "") for row in opening_rows),
            *(str(row["hook"] or "") for row in opening_rows),
        ],
        limit=max(opening_limit * 2, 1),
    )
    prompts = _dedupe(
        (str(row["text"] or "") for row in prompt_rows),
        limit=max(prompt_limit, 1),
    )
    return AvoidSnapshot(titles=titles, openings=openings, prompts=prompts)


async def reserve_text_claim(
    *,
    kind: str,
    text: str,
    user_id: str | None = None,
    batch_id: str | None = None,
    song_id: str | None = None,
    source: str = "custom_draft",
    provider: str | None = None,
    model: str | None = None,
    language: str | None = None,
    opening_line: str = "",
    hook: str = "",
    simhash: int | None = None,
    token: str | None = None,
) -> RegistryClaim:
    """Reserve a (kind, normalized-hash) entry, or report a collision."""
    norm = normalize_lyrics(text) if kind == KIND_LYRICS else normalize_text(text)
    if not norm:
        return RegistryClaim(claimed=False)
    digest = text_hash(norm)
    reservation_token = str(token or uuid4())
    pool = _get_pool()
    if pool is None:
        return RegistryClaim(claim_id=None, token=None, claimed=True, unavailable=True)
    try:
        row = await pool.fetchrow(
            """
            INSERT INTO song_text_registry (
                kind, hash, text, norm, opening_line, hook, simhash, language,
                user_id, batch_id, song_id, source, provider, model,
                status, reservation_token, reserved_at
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8,
                $9, $10, $11, $12, $13, $14,
                'reserved', $15, NOW()
            )
            ON CONFLICT (kind, hash) DO UPDATE SET
                text = EXCLUDED.text,
                norm = EXCLUDED.norm,
                opening_line = EXCLUDED.opening_line,
                hook = EXCLUDED.hook,
                simhash = EXCLUDED.simhash,
                language = EXCLUDED.language,
                user_id = EXCLUDED.user_id,
                batch_id = EXCLUDED.batch_id,
                song_id = EXCLUDED.song_id,
                source = EXCLUDED.source,
                provider = EXCLUDED.provider,
                model = EXCLUDED.model,
                status = 'reserved',
                reservation_token = EXCLUDED.reservation_token,
                reserved_at = NOW(),
                finalized_at = NULL
            WHERE song_text_registry.status = 'reserved'
              AND song_text_registry.reserved_at IS NOT NULL
              AND song_text_registry.reserved_at
                  < NOW() - ($16::int * interval '1 second')
            RETURNING id
            """,
            kind,
            digest,
            str(text or "").strip(),
            norm,
            str(opening_line or "")[:400],
            str(hook or "")[:400],
            simhash,
            (str(language or "").strip()[:20] or None),
            _as_uuid(user_id),
            _as_uuid(batch_id),
            _as_uuid(song_id),
            str(source or "custom_draft")[:40],
            (str(provider or "").strip()[:60] or None),
            (str(model or "").strip()[:120] or None),
            reservation_token,
            int(STALE_RESERVATION_SECONDS),
        )
    except Exception:
        logger.warning(
            "Song diversity reservation failed for kind=%s; continuing without registry.",
            kind,
            exc_info=True,
        )
        return RegistryClaim(claim_id=None, token=None, claimed=True, unavailable=True)
    if row is None:
        return RegistryClaim(claimed=False)
    return RegistryClaim(claim_id=int(row["id"]), token=reservation_token, claimed=True)


async def finalize_claims(claims: Sequence[RegistryClaim]) -> None:
    """Mark reserved entries as final after the draft is accepted."""
    pool = _get_pool()
    if pool is None:
        return
    for claim in claims:
        if claim.claim_id is None or not claim.token or claim.unavailable:
            continue
        try:
            await pool.execute(
                """
                UPDATE song_text_registry
                SET status = 'final',
                    finalized_at = NOW(),
                    reservation_token = NULL,
                    reserved_at = NULL
                WHERE id = $1 AND reservation_token = $2 AND status = 'reserved'
                """,
                claim.claim_id,
                claim.token,
            )
        except Exception:
            logger.warning(
                "Failed to finalize song diversity claim id=%s",
                claim.claim_id,
                exc_info=True,
            )


async def release_claims(claims: Sequence[RegistryClaim]) -> None:
    """Drop still-reserved entries when an attempt is rejected or fails."""
    pool = _get_pool()
    if pool is None:
        return
    for claim in claims:
        if claim.claim_id is None or not claim.token or claim.unavailable:
            continue
        try:
            await pool.execute(
                """
                DELETE FROM song_text_registry
                WHERE id = $1 AND reservation_token = $2 AND status = 'reserved'
                """,
                claim.claim_id,
                claim.token,
            )
        except Exception:
            logger.warning(
                "Failed to release song diversity claim id=%s",
                claim.claim_id,
                exc_info=True,
            )


async def check_lyrics_similarity(
    lyrics: str,
    *,
    exclude_song_id: str | None = None,
    threshold: float = LYRICS_SIMILARITY_THRESHOLD,
    window_days: int = SIMILARITY_WINDOW_DAYS,
    candidate_limit: int = SIMILARITY_CANDIDATE_LIMIT,
) -> SimilarityMatch | None:
    """Return the first recent lyrics row that is too close to ``lyrics``."""
    norm = normalize_lyrics(lyrics)
    if not norm:
        return None
    candidate_hash = text_hash(norm)
    candidate_simhash = simhash64(norm)
    pool = _get_pool()
    if pool is None:
        return None
    try:
        rows = await pool.fetch(
            """
            SELECT song_id, norm, simhash, hash FROM song_text_registry
            WHERE kind = $1
              AND (
                status = 'final'
                OR (
                  status = 'reserved'
                  AND reserved_at >= NOW() - ($3::int * interval '1 second')
                )
              )
              AND COALESCE(finalized_at, reserved_at, created_at)
                  > NOW() - ($4::int * interval '1 day')
            ORDER BY COALESCE(finalized_at, reserved_at, created_at) DESC
            LIMIT $2
            """,
            KIND_LYRICS,
            int(candidate_limit),
            int(STALE_RESERVATION_SECONDS),
            int(window_days),
        )
    except Exception:
        logger.warning(
            "Song diversity lyrics similarity lookup failed; skipping check.",
            exc_info=True,
        )
        return None
    excluded = _as_uuid(exclude_song_id)
    for row in rows:
        row_song = row["song_id"] if hasattr(row, "__getitem__") else None
        if excluded is not None and row_song is not None:
            try:
                if UUID(str(row_song)) == excluded:
                    continue
            except (TypeError, ValueError):
                pass
        try:
            if str(row["hash"] or "") == candidate_hash:
                return SimilarityMatch(similarity=1.0, matched_song_id=str(row_song or ""))
            row_simhash = row["simhash"]
            if row_simhash is not None and hamming64(int(row_simhash), candidate_simhash) > SIMHASH_MAX_HAMMING:
                continue
            score = text_similarity(norm, str(row["norm"] or ""), kind=KIND_LYRICS)
        except Exception:
            continue
        if score >= threshold:
            return SimilarityMatch(similarity=score, matched_song_id=str(row_song or ""))
    return None


async def replace_song_text(
    *,
    song_id: str,
    user_id: str | None = None,
    batch_id: str | None = None,
    kind: str,
    text: str,
    source: str = "rewrite",
    provider: str | None = None,
    model: str | None = None,
    language: str | None = None,
) -> bool:
    """Replace a song's registry row for one kind; False means hash collision."""
    norm = normalize_lyrics(text) if kind == KIND_LYRICS else normalize_text(text)
    if not norm:
        return True
    digest = text_hash(norm)
    song_uuid = _as_uuid(song_id)
    if song_uuid is None:
        return True
    pool = _get_pool()
    if pool is None:
        return True
    opening = extract_opening_line(text) if kind == KIND_LYRICS else ""
    hook = extract_hook(text) if kind == KIND_LYRICS else ""
    sim_hash = simhash64(norm) if kind == KIND_LYRICS else None
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                conflict = await conn.fetchrow(
                    """
                    SELECT id FROM song_text_registry
                    WHERE kind = $1 AND hash = $2
                      AND (song_id IS NULL OR song_id <> $3)
                    LIMIT 1
                    """,
                    kind,
                    digest,
                    song_uuid,
                )
                if conflict is not None:
                    return False
                await conn.execute(
                    "DELETE FROM song_text_registry WHERE song_id = $1 AND kind = $2",
                    song_uuid,
                    kind,
                )
                await conn.execute(
                    """
                    INSERT INTO song_text_registry (
                        kind, hash, text, norm, opening_line, hook, simhash,
                        language, user_id, batch_id, song_id, source,
                        provider, model, status, finalized_at
                    )
                    VALUES (
                        $1, $2, $3, $4, $5, $6, $7,
                        $8, $9, $10, $11, $12,
                        $13, $14, 'final', NOW()
                    )
                    ON CONFLICT (kind, hash) DO UPDATE SET
                        text = EXCLUDED.text,
                        norm = EXCLUDED.norm,
                        opening_line = EXCLUDED.opening_line,
                        hook = EXCLUDED.hook,
                        simhash = EXCLUDED.simhash,
                        language = EXCLUDED.language,
                        user_id = EXCLUDED.user_id,
                        batch_id = EXCLUDED.batch_id,
                        song_id = EXCLUDED.song_id,
                        source = EXCLUDED.source,
                        provider = EXCLUDED.provider,
                        model = EXCLUDED.model,
                        status = 'final',
                        reservation_token = NULL,
                        reserved_at = NULL,
                        finalized_at = NOW()
                    """,
                    kind,
                    digest,
                    str(text or "").strip(),
                    norm,
                    opening[:400],
                    hook[:400],
                    sim_hash,
                    (str(language or "").strip()[:20] or None),
                    _as_uuid(user_id),
                    _as_uuid(batch_id),
                    song_uuid,
                    str(source or "rewrite")[:40],
                    (str(provider or "").strip()[:60] or None),
                    (str(model or "").strip()[:120] or None),
                )
        return True
    except Exception:
        logger.warning(
            "Song diversity replace failed for kind=%s; continuing without registry.",
            kind,
            exc_info=True,
        )
        return True


def build_backfill_rows(
    *,
    song_id: Any,
    user_id: Any,
    batch_id: Any,
    title: Any,
    lyrics: Any,
) -> list[dict[str, Any]]:
    """Build final registry rows for one existing catalog song."""
    rows: list[dict[str, Any]] = []
    title_text = str(title or "").strip()
    title_norm = normalize_text(title_text)
    if title_norm:
        rows.append(
            {
                "kind": KIND_TITLE,
                "hash": text_hash(title_norm),
                "text": title_text,
                "norm": title_norm,
                "opening_line": "",
                "hook": "",
                "simhash": None,
                "song_id": _as_uuid(song_id),
                "user_id": _as_uuid(user_id),
                "batch_id": _as_uuid(batch_id),
                "source": "backfill",
            }
        )
    lyrics_text = str(lyrics or "").strip()
    lyrics_norm = normalize_lyrics(lyrics_text)
    if lyrics_norm:
        rows.append(
            {
                "kind": KIND_LYRICS,
                "hash": text_hash(lyrics_norm),
                "text": lyrics_text,
                "norm": lyrics_norm,
                "opening_line": extract_opening_line(lyrics_text)[:400],
                "hook": extract_hook(lyrics_text)[:400],
                "simhash": simhash64(lyrics_norm),
                "song_id": _as_uuid(song_id),
                "user_id": _as_uuid(user_id),
                "batch_id": _as_uuid(batch_id),
                "source": "backfill",
            }
        )
    return rows


async def backfill_registry_from_songs(
    *,
    pool: Any | None = None,
    limit: int | None = None,
) -> dict[str, int]:
    """One-time backfill of existing song titles/lyrics into the registry.

    Duplicate hashes already present are skipped (ON CONFLICT DO NOTHING); the
    first row wins. Returns counts for logging.
    """
    db = pool if pool is not None else _get_pool()
    result = {"songs": 0, "inserted": 0, "skipped": 0}
    if db is None:
        return result
    try:
        rows = await db.fetch(
            """
            SELECT id, user_id, batch_id, title, lyrics
            FROM songs
            WHERE (title IS NOT NULL AND BTRIM(title) <> '')
               OR (lyrics IS NOT NULL AND BTRIM(lyrics) <> '')
            ORDER BY created_at ASC NULLS LAST, id ASC
            """
        )
    except Exception:
        logger.warning("Song diversity backfill could not read songs.", exc_info=True)
        return result
    if limit is not None:
        rows = rows[: max(0, int(limit))]
    for row in rows:
        result["songs"] += 1
        entries = build_backfill_rows(
            song_id=row["id"],
            user_id=row["user_id"],
            batch_id=row["batch_id"],
            title=row["title"],
            lyrics=row["lyrics"],
        )
        for entry in entries:
            try:
                status = await db.execute(
                    """
                    INSERT INTO song_text_registry (
                        kind, hash, text, norm, opening_line, hook, simhash,
                        language, user_id, batch_id, song_id, source,
                        status, finalized_at
                    )
                    VALUES (
                        $1, $2, $3, $4, $5, $6, $7,
                        NULL, $8, $9, $10, $11,
                        'final', NOW()
                    )
                    ON CONFLICT (kind, hash) DO NOTHING
                    """,
                    entry["kind"],
                    entry["hash"],
                    entry["text"],
                    entry["norm"],
                    entry["opening_line"],
                    entry["hook"],
                    entry["simhash"],
                    entry["user_id"],
                    entry["batch_id"],
                    entry["song_id"],
                    entry["source"],
                )
            except Exception:
                logger.warning(
                    "Song diversity backfill insert failed for song %s kind=%s",
                    row["id"],
                    entry["kind"],
                    exc_info=True,
                )
                result["skipped"] += 1
                continue
            if isinstance(status, str) and status.endswith(" 1"):
                result["inserted"] += 1
            else:
                result["skipped"] += 1
    return result
