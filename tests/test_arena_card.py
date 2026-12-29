"""Tarjeta /arena opción B naranja/negro TKA."""
from cogs.tka_oracle import _arena_summary, _hero_troop, render_arena_card


def _gear(levels):
    slots = ("weapon", "helmet", "gloves", "chest", "boots")
    return {s: {"level": str(l), "enhancement_level": 10,
                "quality": "legendary", "red": True}
            for s, l in zip(slots, levels)}


HEROES = [
    {"name": "Eleonora", "level": "80", "stars": "5", "skills": "5-5-5",
     "troop": "infantry", "gear": _gear([100, 95, 92, 90, 88])},
    {"name": "Karol", "level": "80", "stars": "4", "skills": "5-5-4",
     "troop": "lancer", "gear": _gear([90, 88, 85, 80, 40])},
]


def test_summary_counts_avg_weakest():
    s = _arena_summary(HEROES)
    assert s["counts"]["infantry"] == 1 and s["counts"]["lancer"] == 1
    assert s["avg"] == 82  # sin arma (otra escala)
    assert s["weakest"] == ("Karol", "boots", 40)


def test_troop_fallback_known_hero_and_gear():
    assert _hero_troop({"name": "Eleonora"}) == "infantry"
    assert _hero_troop({"name": "X", "gear": [{"troop_label": "Lancer"}]}) == "lancer"


def test_render_png_orange_black():
    png = render_arena_card(HEROES, "Zakponeck • [TKA] • FC 10", 123,
                            "es", "Whiteout Stats · confianza alta")
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(png))
    assert img.width == 1200 and img.height > 1000
    colors = img.convert("RGB").getcolors(maxcolors=1000000)
    assert any(r > 200 and 80 < g < 180 and b < 60 for _, (r, g, b) in colors)


def test_render_no_heroes():
    assert render_arena_card([], "x") is None


def test_all_hero_assets_present():
    import os
    import zipfile
    root = os.path.join(os.path.dirname(__file__), "..", "assets")
    portraits = zipfile.ZipFile(
        os.path.join(root, "hero-portraits.zip")).namelist()
    gear = zipfile.ZipFile(os.path.join(root, "hero-gear.zip")).namelist()
    assert len(portraits) == 71
    assert "mia.webp" in portraits and "balor.webp" in portraits
    exclusive = [n for n in gear if n.startswith("exclusive-")]
    assert len(exclusive) == 58
    for slug in ("mia", "gatot", "eleonora", "dominic", "eleanor",
                 "balor", "luca", "aurora"):
        assert f"exclusive-{slug}.png" in gear


def test_mapeo_oracle_maestria_e_insignia():
    """Oracle WahNah: abajo maestría (15), insignia 1/79/100."""
    from cogs.tka_oracle import (
        _enhancement_badge, _gear_tile_bg, _parse_hero,
        _parse_hero_gear_item)
    piece = _parse_hero_gear_item({
        "slot": "gloves", "enhancement_level": 101, "refine_level": 11,
        "gear_level": 101, "quality_key": "mythic", "red": True})
    assert piece["level"] == "11" and piece["refine_level"] == 11
    # Colores por etapa de empowerment según capturas del juego:
    # Legendario 20-39 verde, 40-59 azul, 60-79 morado, 80-99
    # naranja, 100 rojo; 1-19 y Mítico (incl. 100 dorado) blanco.
    white = ((255, 248, 240), (10, 8, 6))
    assert _enhancement_badge(101) == ("1",) + white
    assert _enhancement_badge(119) == ("19",) + white
    assert _enhancement_badge(120)[1] == (34, 197, 94)
    assert _enhancement_badge(139)[1] == (34, 197, 94)
    assert _enhancement_badge(140)[1] == (37, 99, 235)
    assert _enhancement_badge(159)[1] == (37, 99, 235)
    assert _enhancement_badge(160)[1] == (168, 85, 247)
    assert _enhancement_badge(179)[1] == (168, 85, 247)
    assert _enhancement_badge(180)[1] == (249, 115, 22)
    assert _enhancement_badge(199)[1] == (249, 115, 22)
    assert _enhancement_badge(200)[1] == (220, 38, 38)
    assert _enhancement_badge(100) == ("100",) + white
    assert _enhancement_badge(40) == ("40",) + white
    # Rojo manda sobre quality=mythic (botas +179 salían doradas).
    assert _gear_tile_bg(piece) == (168, 42, 48)
    hero = _parse_hero({
        "name": "Gregory", "level": 80, "stars": 4, "troop": 1,
        "skill_levels": [{"id": 3, "level": 5}, {"id": 1, "level": 5},
                         {"id": 2, "level": 5}],
        "exclusive_gear": {"level": 6, "slot": "weapon"},
        "gear": [{"slot": "helmet", "enhancement_level": 100,
                  "refine_level": 10, "gear_level": 100,
                  "quality_key": "mythic", "red": False, "troop": 1}]})
    assert hero["troop"] == "infantry"  # código numérico -> conocido
    assert hero["skills"] == "5-5-5"
    assert hero["gear"]["weapon"]["level"] == "6"
    assert hero["gear"]["helmet"]["level"] == "10"


def test_render_player_avatar_small_five_heroes_no_title_letters():
    """Foto pequeña junto al nombre, 5 héroes, sin ARENA LINEUP /
    THE KINGS ASSEMBLE en la cabecera (Brandon 2026-12-29)."""
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), (20, 180, 255)).save(buf, "PNG")
    five = (HEROES * 3)[:5]
    png = render_arena_card(five, "WahNah • [TKA] • FC 10", 1951,
                            "es", "Whiteout Stats",
                            buf.getvalue(), "WahNah")
    img = Image.open(io.BytesIO(png)).convert("RGB")
    # Centro de la foto pequeña (500..612, 54..166) = color avatar.
    assert img.getpixel((556, 110)) == (20, 180, 255)
    # 5 filas de héroe: altura completa de la tarjeta.
    assert img.height == 470 + 5 * 292 + 84
    # Sin avatar no truena: inicial de respaldo.
    png2 = render_arena_card(five, "WahNah • [TKA]", 1951,
                             "es", "Whiteout Stats",
                             b"no-es-imagen", "WahNah")
    assert png2 and png2[:8] == b"\x89PNG\r\n\x1a\n"
