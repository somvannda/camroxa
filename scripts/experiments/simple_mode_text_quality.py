#!/usr/bin/env python3
"""Measure title/lyric/album quality of our text models for Simple mode.

Reads each profile's latest description prompt, then asks every configured text
model for 10 song titles + lyrics and 2 album names per profile, with running
avoid lists (the way production would). Writes one JSON document that the Excel
builder turns into a workbook.

This is a measurement harness: it never creates batches, songs or Suno tasks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import redis.asyncio as aioredis

from platform_api.config import get_settings
from platform_api.dependencies import get_key_pool_service, set_db_pool, set_redis

DEFAULT_MODELS = [
    "slai:gpt-5.6-luna",
    "slai:gpt-5.6-sol",
    "slai:gpt-5.6-terra",
    "deepseek:deepseek-v4-flash",
    "deepseek:deepseek-v4-pro",
]

ALBUM_SYSTEM = "You are a senior A&R at a music label. Reply with JSON only."
ALBUM_USER = """\
Write ONE album name for a release built from this production brief.
- 2 to 5 words, title case, no quotes, no numbering, no genre word in brackets.
- It must feel distinct from these already-used names: {avoid}.
- Brief: {brief}
Reply exactly as {{"album": "..."}}."""

TITLE_SYSTEM = "You are a professional songwriter and A&R. Reply with JSON only."
TITLE_USER = """\
Write ONE song title for track {song_number} of {song_count} on the album "{album}".
- 1 to 5 words, no quotes, no numbering, no "(feat ...)".
- The ten tracks must feel like different songs on the same album.
- Avoid these titles already used: {avoid}.
- Production brief: {brief}
Reply exactly as {{"title": "..."}}."""

LYRIC_SYSTEM = "You are a professional songwriter writing original, singable lyrics."
LYRIC_USER = """\
Write the complete lyrics for the song "{title}" from the album "{album}".
Production brief: {brief}

Rules:
- Language: English.
- {line_count} lines, with [Verse], [Chorus] and [Bridge] section tags.
- Make this song clearly different from the other tracks on the album: give it its
  own angle, imagery and chorus hook.
- Do not reuse these titles as lines: {avoid}.
- No explanations before or after the lyrics; output only the lyrics."""


def clean_json_text(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    return text


def extract_name(raw: str, field: str) -> str:
    text = clean_json_text(raw)
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            value = payload.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    except Exception:
        pass
    match = re.search(rf'"{field}"\s*:\s*"([^"]+)"', text, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first.strip('"').strip()


def normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).strip()


class TextClient:
    def __init__(self, settings: Any, service: Any) -> None:
        self._settings = settings
        self._service = service
        self._http = httpx.AsyncClient(timeout=180)
        self._keys: dict[str, str] = {}
        self._bases: dict[str, str] = {}

    async def base(self, provider: str) -> str:
        if provider not in self._bases:
            if provider == "openai":
                base = "https://api.openai.com"
            else:
                base = await self._service.active_base_url(provider) or (
                    self._settings.slai_api_base_url
                    if provider == "slai"
                    else self._settings.deepseek_api_base_url
                )
            self._bases[provider] = str(base or "")
        return self._bases[provider]

    async def key(self, provider: str) -> str:
        # Always ask the pool so concurrent calls rotate across keys.
        return await self._service.get_key(provider)

    async def chat(
        self,
        *,
        provider: str,
        model: str,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float = 0.9,
    ) -> tuple[str, float]:
        started = time.perf_counter()
        last_error = ""
        for attempt in range(6):
            try:
                url = (await self.base(provider)).rstrip("/") + "/chat/completions"
                headers = {"Authorization": "Bearer " + await self.key(provider)}
                body = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                }
                content = ""
                if provider == "slai":
                    # SLAI's bridge aborts non-streaming calls after ~5 s.
                    body["stream"] = True
                    async with self._http.stream(
                        "POST", url, headers=headers, json=body
                    ) as response:
                        if response.status_code != 200:
                            await response.aread()
                            last_error = f"{response.status_code}: stream rejected"
                            await asyncio.sleep(1.5 * (attempt + 1))
                            continue
                        parts: list[str] = []
                        async for line in response.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                event = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            delta = ((event.get("choices") or [{}])[0].get("delta") or {})
                            piece = delta.get("content") or ""
                            if piece:
                                parts.append(str(piece))
                        content = "".join(parts).strip()
                else:
                    response = await self._http.post(url, headers=headers, json=body)
                    if response.status_code in (401, 403):
                        self._keys.pop(provider, None)
                    if response.status_code != 200:
                        last_error = f"{response.status_code}: {response.text[:160]}"
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    payload = response.json()
                    choice = (payload.get("choices") or [{}])[0]
                    message = choice.get("message") or {}
                    content = str(message.get("content") or "").strip()
                    if not content:
                        content = str(message.get("reasoning_content") or "").strip()
                if not content:
                    last_error = "empty content"
                    await asyncio.sleep(1.0)
                    continue
                return content, time.perf_counter() - started
            except Exception as exc:  # noqa: BLE001 - measurement harness
                last_error = str(exc)
                await asyncio.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"{provider}:{model} failed: {last_error}")

    async def close(self) -> None:
        await self._http.aclose()


async def load_profiles(pool: Any) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """
        select p.name as profile, p.folder_name, md.id as description_id,
               md.name as description_name, md.content as brief, md.genres
        from channel_profiles p
        left join lateral (
            select s.description_id
            from songs s
            join batches b on b.id = s.batch_id
            where (b.ok_profile_id = p.id or b.alt_profile_id = p.id)
              and s.description_id is not null
            order by s.created_at desc
            limit 1
        ) d on true
        left join music_descriptions md on md.id = d.description_id
        order by p.folder_name
        """
    )
    return [
        {
            "profile": r["folder_name"] or r["profile"],
            "description_id": str(r["description_id"]) if r["description_id"] else None,
            "description_name": r["description_name"],
            "brief": r["brief"] or "",
            "genres": r["genres"],
        }
        for r in rows
    ]


async def run_model(
    *,
    provider: str,
    model: str,
    profiles: list[dict[str, Any]],
    songs: int,
    client: TextClient,
    album_avoid: list[str],
    album_lock: asyncio.Lock,
    lyric_max_tokens: int = 1200,
    lyric_lines: int = 32,
    concurrency: int = 2,
    skip_lyrics: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    rows: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    async def one_profile(profile: dict[str, Any]) -> None:
        brief = profile["brief"] or "high-energy bass music"
        albums: list[str] = []
        # Two albums per profile (OK + ALT), globally unique per model.
        for slot in ("OK", "ALT"):
            try:
                async with album_lock:
                    avoid = list(album_avoid)
                raw, seconds = await client.chat(
                    provider=provider,
                    model=model,
                    system=ALBUM_SYSTEM,
                    user=ALBUM_USER.format(avoid=", ".join(avoid[-40:]) or "none", brief=brief),
                    max_tokens=256,
                )
                name = extract_name(raw, "album")
                albums.append(name)
                async with album_lock:
                    album_avoid.append(name)
                rows.append(
                    {
                        "kind": "album",
                        "provider": provider,
                        "model": model,
                        "profile": profile["profile"],
                        "slot": slot,
                        "album": name,
                        "brief": brief,
                        "seconds": round(seconds, 2),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                failures.append(
                    {"kind": "album", "provider": provider, "model": model,
                     "profile": profile["profile"], "slot": slot, "error": str(exc)[:300]}
                )

        album = albums[0] if albums else f"{profile['profile']} album"
        titles: list[str] = []
        for index in range(1, songs + 1):
            try:
                raw, seconds = await client.chat(
                    provider=provider,
                    model=model,
                    system=TITLE_SYSTEM,
                    user=TITLE_USER.format(
                        song_number=index,
                        song_count=songs,
                        album=album,
                        avoid=", ".join(titles) or "none",
                        brief=brief,
                    ),
                    max_tokens=256,
                )
                title = extract_name(raw, "title")
                titles.append(title)
                rows.append(
                    {
                        "kind": "title",
                        "provider": provider,
                        "model": model,
                        "profile": profile["profile"],
                        "song_number": index,
                        "album": album,
                        "title": title,
                        "brief": brief,
                        "seconds": round(seconds, 2),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                failures.append(
                    {"kind": "title", "provider": provider, "model": model,
                     "profile": profile["profile"], "song_number": index, "error": str(exc)[:300]}
                )
                continue

            if skip_lyrics:
                continue
            try:
                lyrics, seconds = await client.chat(
                    provider=provider,
                    model=model,
                    system=LYRIC_SYSTEM,
                    user=LYRIC_USER.format(
                        title=title,
                        album=album,
                        brief=brief,
                        avoid=", ".join(titles[:-1]) or "none",
                        line_count=lyric_lines,
                    ),
                    max_tokens=lyric_max_tokens,
                )
                rows.append(
                    {
                        "kind": "lyrics",
                        "provider": provider,
                        "model": model,
                        "profile": profile["profile"],
                        "song_number": index,
                        "album": album,
                        "title": title,
                        "lyrics": lyrics,
                        "brief": brief,
                        "seconds": round(seconds, 2),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                failures.append(
                    {"kind": "lyrics", "provider": provider, "model": model,
                     "profile": profile["profile"], "song_number": index, "error": str(exc)[:300]}
                )

    gate = asyncio.Semaphore(concurrency)

    async def limited(profile: dict[str, Any]) -> None:
        async with gate:
            await one_profile(profile)

    await asyncio.gather(*(limited(profile) for profile in profiles))
    return {
        "provider": provider,
        "model": model,
        "seconds": round(time.perf_counter() - started, 1),
        "rows": rows,
        "failures": failures,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS))
    parser.add_argument("--songs", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--lyric-max-tokens", type=int, default=1200)
    parser.add_argument("--lyric-lines", type=int, default=32)
    parser.add_argument("--skip-lyrics", action="store_true")
    parser.add_argument("--out", default="/tmp/simple-mode-text-quality.json")
    args = parser.parse_args()

    settings = get_settings()
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=6)
    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    set_db_pool(pool)
    set_redis(redis)
    client = TextClient(settings, get_key_pool_service())
    try:
        profiles = await load_profiles(pool)
        profiles = [p for p in profiles if p["brief"]][:10]
        print(f"profiles: {len(profiles)}; songs/profile: {args.songs}")

        models = [tuple(item.split(":", 1)) for item in args.models.split(",") if ":" in item]
        results: list[dict] = []
        result_lock = asyncio.Lock()
        profiles_payload = [
            {k: v for k, v in p.items() if k != "brief"} | {"brief": p["brief"]}
            for p in profiles
        ]

        def write_partial() -> None:
            document = {
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "songs_per_profile": args.songs,
                "profiles": profiles_payload,
                "results": list(results),
                "running": True,
            }
            Path(args.out).write_text(json.dumps(document, indent=2), encoding="utf-8")

        async def one(provider: str, model: str) -> None:
            print(f"=== {provider}:{model} ===", flush=True)
            result = await run_model(
                provider=provider,
                model=model,
                profiles=profiles,
                songs=args.songs,
                client=client,
                album_avoid=[],
                album_lock=asyncio.Lock(),
                lyric_max_tokens=args.lyric_max_tokens,
                lyric_lines=args.lyric_lines,
                concurrency=args.concurrency,
                skip_lyrics=args.skip_lyrics,
            )
            async with result_lock:
                results.append(result)
                write_partial()
            print(
                f"    rows={len(result['rows'])} failures={len(result['failures'])} "
                f"in {result['seconds']}s",
                flush=True,
            )

        await asyncio.gather(*(one(provider, model) for provider, model in models))

        document = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "songs_per_profile": args.songs,
            "profiles": profiles_payload,
            "results": results,
        }
        Path(args.out).write_text(json.dumps(document, indent=2), encoding="utf-8")
        print(f"written {args.out}")
        return 0
    finally:
        await client.close()
        await pool.close()
        await redis.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
