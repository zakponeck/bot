"""Tarjeta de imagen Arena Lineup (/arena como foto).

Mock, sin llave real y sin red: el render con los 5 héroes de la
amiga de Brandon (FID 337309163, Rem, estado 2102, [LGD] Legends,
Laberinto 1,455) genera un PNG 1200x1600 con retratos, Nv/estrellas/
habilidades y las 5 piezas de equipo con su nivel; un héroe sin
retrato (Balor, Gen 19) sale con su inicial y un héroe sin equipo
sale con casillas grises, sin inventar nada; sin héroes no hay imagen
(None) y /arena dice "Sin datos de arena" (con el reintento wait=60);
los iconos del equipo de héroe se cargan desde assets/hero-gear/ si
existen (también con nombres equivalentes) y si no, se dibuja un
glifo con PIL.
"""
import asyncio, io, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from PIL import Image
import cogs.tka_oracle as mod
from cogs.tka_oracle import (
    TkaOracle, _parse_heroes, _parse_hero, _parse_hero_gear,
    render_arena_card, _hero_portrait_path, _hero_gear_icon_path,
    _ensure_hero_portraits, _ensure_hero_gear_assets,
    _HERO_GEAR_DIR)
from pathlib import Path


class Resp:
    def __init__(self):
        self.sent = None
        self.deferred = False
        self.files = []

    def is_done(self):
        return self.deferred

    async def defer(self, thinking=False):
        self.deferred = True

    async def send_message(self, embed=None, file=None, content=None, **kw):
        self.sent = embed
        if file is not None:
            self.files.append((file, content))


class Followup:
    def __init__(self):
        self.sent = None
        self.files = []

    async def send(self, embed=None, file=None, content=None, **kw):
        if embed is not None:
            self.sent = embed
        if file is not None:
            self.files.append((file, content))


class FI:
    def __init__(self):
        self.response = Resp()
        self.followup = Followup()
        self.user = type("U", (), {"id": 123})()


def rem_heroes():
    return [
        {"name": "Gatot", "level": 4, "stars": 28, "skills": [5, 5, 5],
         "gear": {"weapon": 2, "helmet": 5, "gloves": 13, "chest": 13,
                  "boots": 4}},
        {"name": "Sonya", "level": 1, "stars": 22, "skills": [4, 4, 4],
         "gear": {"weapon": 3, "helmet": 2, "gloves": 3, "chest": 3,
                  "boots": 3}},
        {"name": "Hendrik", "level": 1, "stars": 30, "skills": [5, 5, 5],
         "gear": {"weapon": 7, "helmet": 15, "gloves": 4, "chest": 4,
                  "boots": 12}},
        {"name": "Freya", "level": 1, "stars": 25, "skills": [5, 5, 5],
         "gear": {}},
        {"name": "Balor", "level": 52, "stars": 25, "skills": [5, 5, 5],
         "gear": {"weapon": 2, "helmet": 12, "gloves": 3, "chest": 3,
                  "boots": 12}},
    ]


def rem_player(heroes=True):
    p = {"fid": 337309163, "nick_name": "Rεʍ", "kid": 2102,
         "power": 631330000, "furnace_level": "FC9", "kills": 6084335,
         "vip": 9, "alliance": {"abbr": "LGD", "name": "Legends"},
         "x": 798, "y": 453,
         "ranks": {"labyrinth": 1455, "labyrinth_rank": 226}}
    if heroes:
        p["heroes"] = rem_heroes()
    return p


def check_png(png, where):
    assert isinstance(png, (bytes, bytearray)) and len(png) > 10000, where
    assert png[:8] == b"\x89PNG\r\n\x1a\n", where
    img = Image.open(io.BytesIO(png))
    assert img.size == (1200, 1600), (where, img.size)
    return img


async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert "arena" in cmds, cmds
    arena = next(c for c in cog.get_app_commands() if c.name == "arena")
    print("COMMAND OK: /arena presente")

    # 1. Retratos: con archivo (Gatot) y sin archivo (Balor, Gen 19).
    assert _ensure_hero_portraits()
    assert _hero_portrait_path("Gatot") is not None
    assert _hero_portrait_path("Balor") is None
    assert _hero_portrait_path("NoExiste") is None
    print("RETRATOS OK (Gatot con archivo, Balor sin retrato)")

    # 2. Iconos reales del juego: genéricos calidad 5 por clase y
    # exclusivos por héroe (sin héroe ni clase -> Infantería).
    assert _hero_gear_icon_path("helmet") == str(
        Path(_HERO_GEAR_DIR) / "goggles-infantry-5.png")
    assert _hero_gear_icon_path("gloves") == str(
        Path(_HERO_GEAR_DIR) / "gauntlets-infantry-5.png")
    assert _hero_gear_icon_path("chest") == str(
        Path(_HERO_GEAR_DIR) / "belt-infantry-5.png")
    assert _hero_gear_icon_path("boots") == str(
        Path(_HERO_GEAR_DIR) / "boots-infantry-5.png")
    assert _hero_gear_icon_path("weapon") is None
    assert _hero_gear_icon_path(None) is None
    assert _hero_gear_icon_path("helmet", "Gatot", "lancer") == str(
        Path(_HERO_GEAR_DIR) / "goggles-lancer-5.png")
    assert _hero_gear_icon_path("boots", "Gatot", "marksman") == str(
        Path(_HERO_GEAR_DIR) / "boots-marksman-5.png")
    assert _hero_gear_icon_path("helmet", "Gatot", "mago") == str(
        Path(_HERO_GEAR_DIR) / "goggles-infantry-5.png")
    assert _hero_gear_icon_path("weapon", "Sonya") == str(
        Path(_HERO_GEAR_DIR) / "exclusive-sonya.png")
    assert _hero_gear_icon_path("weapon", "Hendrik") == str(
        Path(_HERO_GEAR_DIR) / "exclusive-hendrik.png")
    assert _hero_gear_icon_path("weapon", "Freya") == str(
        Path(_HERO_GEAR_DIR) / "exclusive-freya.png")
    assert _hero_gear_icon_path("weapon", "Wu Ming") == str(
        Path(_HERO_GEAR_DIR) / "exclusive-wu-ming.png")
    # Gatot y Balor no tienen imagen de arma exclusiva en gacha-data
    # (Golden Fang y Gen 19 sin imagen) -> None (glifo PIL).
    assert _hero_gear_icon_path("weapon", "Gatot") is None
    assert _hero_gear_icon_path("weapon", "Balor") is None
    print("ICONOS REALES OK (calidad 5 + exclusivos por héroe)")

    # 2c. Huecos reales del juego (goggles/gauntlets/belt/boots) y
    # clase de tropa del héroe. Cada pieza es un dict con nivel,
    # mejora, forja, calidad y red (None si no viene).
    none_piece = lambda lvl: {"level": lvl, "enhancement_level": None,
                              "refine_level": None, "quality": None,
                              "red": None}
    assert _parse_hero_gear({"gear": {"goggles": 5, "gauntlets": 3,
                                      "belt": 4, "boots": 2,
                                      "exclusive": 7}}) == {
        "helmet": none_piece("5"), "gloves": none_piece("3"),
        "chest": none_piece("4"), "boots": none_piece("2"),
        "weapon": none_piece("7")}
    assert _parse_hero({"name": "X", "class": "Lancer"})["troop"] == "lancer"
    assert _parse_hero(
        {"name": "X", "troop_type": "Marksman"})["troop"] == "marksman"
    assert _parse_hero(
        {"name": "X", "troop": "Infantería"})["troop"] == "infantry"
    assert _parse_hero({"name": "X"})["troop"] is None
    assert _parse_hero({"name": "X", "class": "Mago"})["troop"] is None
    print("HUECOS REALES + TROPA OK")

    # 2b. Zip de respaldo: si la carpeta está vacía y hay zip con PNGs,
    # se extrae (misma lógica que chief-gear); zip corrupto -> False.
    import zipfile
    zdir = tempfile.mkdtemp()
    zd = os.path.join(zdir, "hero-gear")
    os.makedirs(zd)
    zpath = os.path.join(zdir, "hero-gear.zip")
    red2 = Image.new("RGBA", (64, 64), (255, 0, 0, 255))
    red2.save(os.path.join(zdir, "weapon.png"))
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.write(os.path.join(zdir, "weapon.png"), "weapon.png")
    old_dir, old_zip = mod._HERO_GEAR_DIR, mod._HERO_GEAR_ZIP
    mod._HERO_GEAR_DIR, mod._HERO_GEAR_ZIP = zd, zpath
    try:
        assert _ensure_hero_gear_assets() is True
        assert _hero_gear_icon_path("weapon") is not None
        assert _hero_gear_icon_path("weapon").endswith("weapon.png")
    finally:
        mod._HERO_GEAR_DIR, mod._HERO_GEAR_ZIP = old_dir, old_zip
    bad = os.path.join(zdir, "bad.zip")
    open(bad, "wb").write(b"no es un zip")
    mod._HERO_GEAR_DIR, mod._HERO_GEAR_ZIP = os.path.join(zdir, "vacia"), bad
    try:
        assert _ensure_hero_gear_assets() is False
    finally:
        mod._HERO_GEAR_DIR, mod._HERO_GEAR_ZIP = old_dir, old_zip
    print("ZIP RESPALDO OK (extrae PNGs; zip corrupto -> False sin fallar)")

    # 3. Iconos de archivo (también con nombre equivalente): se usan.
    tmp = tempfile.mkdtemp()
    red = Image.new("RGBA", (64, 64), (255, 0, 0, 255))
    red.save(os.path.join(tmp, "sword.png"))
    old_dir = mod._HERO_GEAR_DIR
    mod._HERO_GEAR_DIR = tmp
    try:
        assert _hero_gear_icon_path("weapon").endswith("sword.png")
        assert _hero_gear_icon_path("helmet") is None
        heroes = _parse_heroes(rem_player())
        png = render_arena_card(
            heroes, "Rεʍ • [LGD] Legends • FC 9 • FID 337309163", 1455, "es")
        img = check_png(png, "icono-archivo")
        # La casilla del arma del primer héroe lleva el icono rojo.
        r, g, b = img.convert("RGB").getpixel((340, 367))[:3]
        assert r > 200 and g < 80 and b < 80, (r, g, b)
    finally:
        mod._HERO_GEAR_DIR = old_dir
    print("ICONO DE ARCHIVO OK (sword.png usado en la casilla del arma)")

    # 4. Render directo: 5 héroes, sin retrato en Balor, sin equipo en
    # Freya -> PNG 1200x1600, sin inventar nada.
    heroes = _parse_heroes(rem_player())
    assert len(heroes) == 5, heroes
    assert heroes[0]["gear"] == {
        "weapon": none_piece("2"), "helmet": none_piece("5"),
        "gloves": none_piece("13"), "chest": none_piece("13"),
        "boots": none_piece("4")}, heroes[0]
    assert heroes[3]["gear"] == {}, heroes[3]
    png = render_arena_card(
        heroes, "Rεʍ • [LGD] Legends • FC 9 • FID 337309163", 1455, "es")
    check_png(png, "rem")
    print(f"RENDER OK ({len(png)} bytes, 5 héroes, Balor con inicial)")

    # 5. Sin héroes -> None; un solo héroe -> imagen igual.
    assert render_arena_card([], "x") is None
    assert render_arena_card(None, "x") is None
    check_png(render_arena_card(heroes[:1], "x", None, "es"), "uno")
    print("SIN HÉROES OK (None) y UN HÉROE OK")

    # 6. /arena con héroes -> PNG adjunto arena-<FID>.png + pie.
    async def get_rem(path, params=None):
        return 200, {"player": rem_player()}
    cog._get = get_rem
    inter = FI()
    await asyncio.wait_for(
        arena.callback(cog, inter, jugador="337309163"), timeout=20)
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "arena-337309163.png", file.filename
    assert "Rεʍ" in caption and "337309163" in caption, caption
    assert "1,455" in caption, caption
    check_png(file.fp.getvalue(), "/arena")
    print("ARENA OK (PNG adjunto + pie con nombre, Laberinto y FID)")

    # 7. /arena sin héroes -> reintento con wait=60 y luego el mensaje
    # de siempre, sin imagen y sin inventar nada.
    calls = []

    async def get_base(path, params=None):
        calls.append(dict(params or {}))
        return 200, {"player": rem_player(heroes=False)}
    cog._get = get_base
    inter = FI()
    await asyncio.wait_for(
        arena.callback(cog, inter, jugador="337309163"), timeout=20)
    assert not inter.followup.files, inter.followup.files
    assert len(calls) == 2, calls
    assert calls[1].get("wait") == 60, calls
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Sin datos de arena" in emb.title, emb
    print("ARENA SIN DATOS OK (reintento wait=60, mensaje, sin imagen)")

    # 8. /arena en polaco -> pie en polaco.
    cog._user_lang[123] = "pl"
    cog._get = get_rem
    inter = FI()
    await asyncio.wait_for(
        arena.callback(cog, inter, jugador="337309163"), timeout=20)
    assert len(inter.followup.files) == 1
    _, caption_pl = inter.followup.files[0]
    assert "Skład Areny" in caption_pl, caption_pl
    print("ARENA PL OK (pie en polaco)")
    cog._user_lang.pop(123, None)

    await cog.cog_unload()
    await bot.close()
    print("ALL ARENA IMAGEN TESTS PASSED")


asyncio.run(main())
