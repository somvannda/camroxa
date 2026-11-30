#!/usr/bin/env python3
"""Turn the Simple-mode text-quality JSON into an analysis workbook.

Usage:
    python scripts/experiments/build_text_quality_workbook.py \
        artifacts/simple-mode-text-quality.json artifacts/simple-mode-text-quality.xlsx
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="1F2937")
HEADER_FONT = Font(color="FFFFFF", bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def lyric_lines(text: str) -> list[str]:
    return [
        line.strip()
        for line in (text or "").splitlines()
        if line.strip() and not line.strip().startswith("[")
    ]


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def style_sheet(sheet) -> None:
    for cell in sheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    sheet.freeze_panes = "A2"
    for index, column in enumerate(sheet.iter_cols(min_row=1, max_row=1), start=1):
        width = max(12, min(60, len(str(column[0].value or "")) + 6))
        sheet.column_dimensions[get_column_letter(index)].width = width


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    source = Path(sys.argv[1])
    target = Path(sys.argv[2])
    document = json.loads(source.read_text(encoding="utf-8-sig"))
    results = document.get("results", [])

    summary_rows: list[dict] = []
    album_rows: list[dict] = []
    song_rows: list[dict] = []
    lyric_rows: list[dict] = []
    failure_rows: list[dict] = []

    for result in results:
        provider = result["provider"]
        model = result["model"]
        rows = result.get("rows", [])
        failures = result.get("failures", [])

        albums = [r for r in rows if r["kind"] == "album"]
        titles = [r for r in rows if r["kind"] == "title"]
        lyrics = [r for r in rows if r["kind"] == "lyrics"]

        album_counts = Counter(re.sub(r"\s+", " ", r["album"]).strip().lower() for r in albums)
        title_counts = Counter(
            re.sub(r"\s+", " ", r["title"]).strip().lower() for r in titles
        )
        title_by_profile: dict[str, Counter] = defaultdict(Counter)
        for row in titles:
            title_by_profile[row["profile"]][row["title"].strip().lower()] += 1

        lyric_sets = [set(words(r.get("lyrics", ""))) for r in lyrics]
        near_pairs = 0
        for left in range(len(lyric_sets)):
            for right in range(left + 1, len(lyric_sets)):
                if jaccard(lyric_sets[left], lyric_sets[right]) >= 0.6:
                    near_pairs += 1

        line_counts = [len(lyric_lines(r.get("lyrics", ""))) for r in lyrics]
        word_counts = [len(words(r.get("lyrics", ""))) for r in lyrics]
        section_tags = sum(1 for r in lyrics if "[chorus]" in (r.get("lyrics") or "").lower())
        seconds = [r.get("seconds", 0) for r in rows if r.get("seconds")]

        summary_rows.append(
            {
                "provider": provider,
                "model": model,
                "profiles": len({r["profile"] for r in rows}),
                "albums": len(albums),
                "unique_albums": len(album_counts),
                "duplicate_album_rate": round(
                    (len(albums) - len(album_counts)) / len(albums), 3
                ) if albums else 0,
                "titles": len(titles),
                "unique_titles": len(title_counts),
                "duplicate_title_rate": round(
                    (len(titles) - len(title_counts)) / len(titles), 3
                ) if titles else 0,
                "titles_repeated_in_profile": sum(
                    1
                    for counter in title_by_profile.values()
                    for count in counter.values()
                    if count > 1
                ),
                "lyrics": len(lyrics),
                "near_duplicate_lyric_pairs": near_pairs,
                "near_duplicate_pair_rate": round(
                    near_pairs / (len(lyrics) * (len(lyrics) - 1) / 2), 3
                ) if len(lyrics) > 1 else 0,
                "avg_lyric_lines": round(sum(line_counts) / len(line_counts), 1) if line_counts else 0,
                "avg_lyric_words": round(sum(word_counts) / len(word_counts), 1) if word_counts else 0,
                "lyrics_with_chorus_tag": section_tags,
                "avg_seconds_per_call": round(sum(seconds) / len(seconds), 2) if seconds else 0,
                "failures": len(failures),
                "total_seconds": result.get("seconds"),
            }
        )

        for row in albums:
            key = re.sub(r"\s+", " ", row["album"]).strip().lower()
            album_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "profile": row["profile"],
                    "slot": row["slot"],
                    "album": row["album"],
                    "duplicate": album_counts[key] > 1,
                    "seconds": row.get("seconds"),
                    "brief": row.get("brief", "")[:400],
                }
            )

        for row in titles:
            matches = [
                lyric
                for lyric in lyrics
                if lyric["profile"] == row["profile"]
                and lyric["song_number"] == row["song_number"]
            ]
            text = matches[0].get("lyrics", "") if matches else ""
            key = re.sub(r"\s+", " ", row["title"]).strip().lower()
            song_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "profile": row["profile"],
                    "song_number": row.get("song_number"),
                    "album": row.get("album"),
                    "title": row["title"],
                    "duplicate_title_global": title_counts[key] > 1,
                    "duplicate_title_in_profile": title_by_profile[row["profile"]][key] > 1,
                    "lyric_lines": len(lyric_lines(text)),
                    "lyric_words": len(words(text)),
                    "seconds": row.get("seconds"),
                }
            )

        for row in lyrics:
            lyric_rows.append(
                {
                    "provider": provider,
                    "model": model,
                    "profile": row["profile"],
                    "song_number": row.get("song_number"),
                    "album": row.get("album"),
                    "title": row.get("title"),
                    "lyrics": row.get("lyrics"),
                    "seconds": row.get("seconds"),
                }
            )

        for failure in failures:
            failure_rows.append(
                {
                    "provider": failure.get("provider"),
                    "model": failure.get("model"),
                    "profile": failure.get("profile"),
                    "kind": failure.get("kind"),
                    "slot": failure.get("slot") or failure.get("song_number"),
                    "error": failure.get("error"),
                }
            )

    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    summary.append(
        [
            "provider", "model", "profiles", "albums", "unique_albums", "duplicate_album_rate",
            "titles", "unique_titles", "duplicate_title_rate", "titles_repeated_in_profile",
            "lyrics", "near_duplicate_lyric_pairs", "near_duplicate_pair_rate",
            "avg_lyric_lines", "avg_lyric_words", "lyrics_with_chorus_tag",
            "avg_seconds_per_call", "failures", "total_seconds",
        ]
    )
    for row in summary_rows:
        summary.append([row.get(key) for key in summary_rows[0].keys()])
    style_sheet(summary)

    for name, rows, keys in (
        ("Albums", album_rows, ["provider", "model", "profile", "slot", "album", "duplicate", "seconds", "brief"]),
        (
            "Songs",
            song_rows,
            [
                "provider", "model", "profile", "song_number", "album", "title",
                "duplicate_title_global", "duplicate_title_in_profile",
                "lyric_lines", "lyric_words", "seconds",
            ],
        ),
        ("Lyrics", lyric_rows, ["provider", "model", "profile", "song_number", "album", "title", "lyrics", "seconds"]),
        ("Failures", failure_rows, ["provider", "model", "profile", "kind", "slot", "error"]),
    ):
        sheet = workbook.create_sheet(name)
        sheet.append(keys)
        for row in rows:
            sheet.append([row.get(key) for key in keys])
        if name == "Lyrics":
            for cell in sheet["G"][1:]:
                cell.alignment = WRAP
            sheet.column_dimensions["G"].width = 90
        if name == "Albums":
            sheet.column_dimensions["H"].width = 60
        style_sheet(sheet)

    workbook.save(target)
    print(f"workbook written: {target} ({len(summary_rows)} models, {len(song_rows)} songs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
