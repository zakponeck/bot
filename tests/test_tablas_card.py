"""Tablas estilo Oracle en naranja/negro TKA (/tablas)."""
import io

from PIL import Image

from cogs.tka_oracle import (
    _rankings_rows, render_progression_card, render_rankings_card,
    render_unavailable_card)

PLAYER = {
    "nick_name": "Ejemplo", "kid": 2087, "power": 1_510_000_000,
    "kills": 460_670_000, "furnace_level": 80,
    "ranks": {
        "power_rank": 3, "kills_rank": 2, "furnace_rank": 1,
        "labyrinth_rank": 2, "migrant_score": 5_580_000,
        "migrant_rank": 2,
        "leaderboards": [
            {"name": "labyrinth", "value": 2031, "state_rank": 2},
            {"name": "pet_power", "value": 53_020_000, "state_rank": 2},
            {"name": "island_prosperity", "value": 349_900,
             "state_rank": 2},
        ],
    },
}
STATS = {"stats": {
    "troop_power": {"value": 1_010_000_000, "rank": 4},
    "chief_gear_power": {"value": 36_720_000, "rank": 1},
}}


def test_rankings_rows_oracle_groups_honest_missing():
    rows = _rankings_rows(PLAYER, {}, STATS)
    by_label = {label: (value, rank) for _g, label, value, rank in rows}
    assert by_label["Personal Power"] == ("1.51B", "#3")
    assert by_label["The Labyrinth"] == ("2,031", "#2")
    assert by_label["Total Pet Power"] == ("53.02M", "#2")
    assert by_label["Troops Power"] == ("1.01B", "#4")
    assert by_label["Chief Gear Power"] == ("36.72M", "#1")
    # Sin dato en la API gratis: "—", nunca inventado.
    assert by_label["Cave of Monsters"] == ("—", "—")
    assert len(rows) == 24


def test_render_rankings_png_orange_black():
    png = render_rankings_card(PLAYER, {}, STATS)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    assert img.width == 1200 and img.height > 1400
    colors = img.getcolors(maxcolors=1000000)
    assert any(r > 200 and 80 < g < 180 and b < 60 for _, (r, g, b) in colors)


def test_render_progression_and_unavailable():
    rows = [(1_700_000_000, 2_930_000_000, 1973, 109_360_000,
             5_649_013, "TKA"),
            (1_703_000_000, 3_050_000_000, 2038, 193_140_000,
             5_786_687, "TKA")]
    png = render_progression_card("Ejemplo", rows)
    img = Image.open(io.BytesIO(png))
    assert img.width == 1200
    # Sin snapshots no truena.
    assert render_progression_card("Ejemplo", [])
    png2 = render_unavailable_card(
        "PREP RATING", "Ejemplo", "SvS prep performance · 0-100",
        "No disponible con la llave gratis")
    assert Image.open(io.BytesIO(png2)).width == 1200
