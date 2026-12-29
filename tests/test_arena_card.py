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
    assert s["avg"] == 85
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


def test_render_player_avatar_small_next_to_name():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), (20, 180, 255)).save(buf, "PNG")
    png = render_arena_card(HEROES, "MiaFan • [TKA] • FC 10", 123,
                            "es", "Whiteout Stats",
                            buf.getvalue(), "MiaFan")
    img = Image.open(io.BytesIO(png)).convert("RGB")
    # Centro de la foto pequeña (500..612, 54..166) = color del avatar.
    assert img.getpixel((556, 110)) == (20, 180, 255)
    # Sin avatar no truena: inicial de respaldo.
    png2 = render_arena_card(HEROES, "MiaFan • [TKA]", 123, "es",
                             "Whiteout Stats", b"no-es-imagen", "MiaFan")
    assert png2 and png2[:8] == b"\x89PNG\r\n\x1a\n"
