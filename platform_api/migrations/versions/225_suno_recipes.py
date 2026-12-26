"""Song descriptions that carry a full Suno setup, plus the three tested ones."""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "225"
down_revision = "224"
branch_labels = None
depends_on = None

_EXCLUDE = (
    "ballad, acoustic guitar, piano ballad, folk, lo-fi, soft romantic vocals, "
    "storytelling verses, spoken intro, orchestral"
)

_STYLE_A = (
    "Bass-boosted EDM car music, 128 BPM, minor key. Starts on the main hook with full bass "
    "in the first 8 seconds. Deep sustained sub-bass under a punchy side-chained kick, "
    "growling mid-bass, tight claps and crisp hats. Short build, then a heavy drop with a "
    "simple, catchy synth lead. Vocals are short chopped hooks, repeated. The second drop is "
    "bigger, with a new bass pattern. Dark, confident night-drive and gym energy. Loud, clean "
    "club mix with kick and bass clearly separated, mono sub and wide synths."
)
_STYLE_B = (
    "Bass-boosted EDM car music, 140 BPM, minor key, dark and powerful. Sub-bass is the "
    "loudest part of the mix. Tension intro with no sub-bass: filtered synth riff, short "
    "chopped vocal hook, rising snare roll. At about 25 seconds, one beat of silence, then a "
    "massive drop: deep sustained 40 Hz sub-bass, punchy side-chained kick, growling mid-bass "
    "and a simple catchy synth lead. After each drop the bass cuts out completely for 8 bars, "
    "then slams back harder. Three drops, each with a new bass pattern. Soft, rolled-off "
    "highs. Very loud, clean club master, mono sub."
)
_STYLE_C = (
    "Bass-boosted EDM car music, 140 BPM, minor key, dark and powerful. Sub-bass is the "
    "loudest part of the mix. The intro and every build have no kick and no bass: only a "
    "filtered synth riff, a short chopped vocal hook and a rising snare roll. One beat of "
    "silence, then a massive drop: deep sustained 40 Hz sub-bass, punchy side-chained kick, "
    "growling mid-bass and a simple catchy synth lead. After each drop, kick and bass cut out "
    "completely for 8 bars, then slam back harder. Three long drops, each with a new bass "
    "pattern. Soft, rolled-off highs. Very loud, clean club master, mono sub."
)

_LAYOUT_A = """[Hook]
{hook}

[Build]

[Drop]

[Hook]
{hook}

[Break]

[Build]

[Drop]

[Outro]"""
_LAYOUT_B = """[Intro]

[Hook]
{hook}

[Build]
Hold it, hold it

[Drop]

[Break]
{hook_line}

[Build]
Hold it, hold it

[Drop]

[Break]

[Drop]

[Outro]"""
_LAYOUT_C = """[Intro: filtered synth riff, no kick, no bass, 8 bars]

[Vocal Hook: no kick, no bass]
{hook}

[Build: snare roll rising, 8 bars]
Hold it, hold it

[Silence]

[Drop: massive sub-bass, 16 bars]

[Drop continues: synth lead joins, 16 bars]

[Break: no kick, no bass, 8 bars]
{hook}

[Build: snare roll rising, 8 bars]
Hold it, hold it

[Drop 2: new bass pattern, heavier, 32 bars]

[Break: no kick, no bass, 8 bars]
{hook_line}

[Build]
Hold it, hold it

[Final Drop: biggest bass, 32 bars]

[Outro: kick and bass only]

[End]"""

PRESETS = (
    ("Bass Recipe A - Fast Drop (128 BPM)", _STYLE_A, _LAYOUT_A),
    ("Bass Recipe B - Long Build (140 BPM)", _STYLE_B, _LAYOUT_B),
    ("Bass Recipe C - Long Build Extended (140 BPM)", _STYLE_C, _LAYOUT_C),
)


def upgrade() -> None:
    op.execute("ALTER TABLE music_descriptions ADD COLUMN IF NOT EXISTS suno_recipe JSONB")
    insert = sa.text(
        """
        INSERT INTO music_descriptions (id, name, content, is_active, suno_recipe)
        SELECT gen_random_uuid(), CAST(:name AS VARCHAR), :content, TRUE, CAST(:recipe AS JSONB)
        WHERE NOT EXISTS (
            SELECT 1 FROM music_descriptions
            WHERE user_id IS NULL AND name = CAST(:name AS VARCHAR)
        )
        """
    )
    for name, style, layout in PRESETS:
        recipe = {
            "layout": layout,
            "negative_tags": _EXCLUDE,
            "style_weight": 0.5,
            "weirdness": 0.5,
        }
        op.get_bind().execute(
            insert, {"name": name, "content": style, "recipe": json.dumps(recipe)}
        )


def downgrade() -> None:
    # Songs may point at a preset, so only unused ones are removed.
    op.execute(
        """
        DELETE FROM music_descriptions d
        WHERE d.user_id IS NULL AND d.suno_recipe IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM songs s WHERE s.description_id = d.id)
        """
    )
    op.execute("ALTER TABLE music_descriptions DROP COLUMN IF EXISTS suno_recipe")
