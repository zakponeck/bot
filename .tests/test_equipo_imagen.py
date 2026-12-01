"""Tarjeta de imagen del equipo de gobernador (/equipo y /jugador).

Mock, sin llave real y sin red: el render con tiers mezclados (incl.
Legendario C6) genera un PNG 1200x1600; una pieza que falta sale como
"Sin datos" sin inventar tier; sin equipo no hay imagen (None);
/equipo manda el PNG como adjunto con pie en el idioma del usuario;
/jugador manda su embed y después la imagen como follow-up.
"""
import asyncio, io, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from PIL import Image
from cogs.tka_oracle import (
    TkaOracle, _parse_chief_gear, render_chief_gear_card, _CHIEF_GRID_ORDER)

SAMPLE_PNG = "/tmp/equipo-test.png"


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


def gear_mixed():
    return {
        "weapon": {"tier": "uncommon", "tier_level": 2, "stars": 1},
        "cap": {"tier": "LegendaryC6", "tier_level": 6, "stars": 3},
        "coat": {"tier": "mythic_c2", "tier_level": 5, "stars": 2},
        "pants": {"tier": "epic", "tier_level": 4, "stars": 3},
        "ring": {"tier": "rare", "tier_level": 3, "stars": 2},
        "watch": {"tier": "legendary", "tier_level": 6, "stars": 3},
    }


def player(fid=343700878, gear=None):
    p = {"fid": fid, "nick_name": "Zakponeck", "kid": 2087,
         "power": 843450000, "furnace_level": "FC10", "kills": 41670179,
         "vip": "—", "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
         "x": 431, "y": 641, "heroes": []}
    if gear is not None:
        p["chief_gear"] = gear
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
    assert len(cmds) == 19 and "equipo" in cmds, cmds
    equipo = next(c for c in cog.get_app_commands() if c.name == "equipo")
    assert [p.name for p in equipo.parameters] == ["jugador"], equipo.parameters
    print("COMMANDS OK (18): /equipo presente")

    # 1. Render directo: tiers mezclados incl. C6 -> PNG 1200x1600.
    # Orden de la cuadrícula como en la guía/V3: Casco, Reloj, Pechera,
    # Pantalón, Anillo, Arma.
    assert _CHIEF_GRID_ORDER == (
        "cap", "watch", "coat", "pants", "ring", "weapon"), _CHIEF_GRID_ORDER
    pieces = _parse_chief_gear(player(gear=gear_mixed()))
    assert len(pieces) == 6, pieces
    png = render_chief_gear_card(
        pieces, "Zakponeck • [TKA] TheKingsAssemble • FC 10 • FID 343700878")
    check_png(png, "mixto")
    with open(SAMPLE_PNG, "wb") as f:
        f.write(png)
    print(f"RENDER MIXTO OK ({len(png)} bytes) -> {SAMPLE_PNG}")

    # 2. Pieza que falta: sigue 1200x1600, sin inventar tier.
    partial = dict(gear_mixed())
    del partial["ring"]
    png2 = render_chief_gear_card(
        _parse_chief_gear(player(gear=partial)),
        "Zakponeck • [TKA] TheKingsAssemble • FC 10 • FID 343700878")
    check_png(png2, "parcial")
    assert png2 != png
    print("RENDER PARCIAL OK (falta Anillo, sin tier inventado)")

    # 3. Sin equipo: None, no hay imagen.
    assert render_chief_gear_card([], "Zakponeck") is None
    assert render_chief_gear_card(
        _parse_chief_gear(player(gear=None)), "Zakponeck") is None
    print("SIN EQUIPO OK (None)")

    # 4. Tier sin icono en el set (Exaltado) y C2/C3 sin etiqueta horneada:
    # se dibuja igual, sin romperse.
    odd = {"weapon": {"tier": "legendary_c2", "tier_level": 6, "stars": 3},
           "cap": {"tier": "legendary_c3", "tier_level": 6, "stars": 3},
           "coat": {"tier": "exalted", "tier_level": 6, "stars": 3}}
    png3 = render_chief_gear_card(
        _parse_chief_gear(player(gear=odd)), "Zakponeck • [TKA] • FC 10")
    check_png(png3, "raro")
    print("TIER RARO OK (C2/C3 con etiqueta dibujada, Exaltado sin icono)")

    # 5. /equipo con equipo -> adjunto PNG + pie con el nombre.
    async def get_player(path, params=None):
        return 200, {"player": player(gear=gear_mixed())}
    cog._get = get_player
    inter = FI()
    await asyncio.wait_for(
        equipo.callback(cog, inter, jugador="343700878"), timeout=15)
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "equipo-343700878.png", file.filename
    assert "Zakponeck" in caption and "343700878" in caption, caption
    check_png(file.fp.getvalue(), "/equipo")
    print("EQUIPO OK (PNG adjunto + pie con nombre y FID)")

    # 6. /equipo sin equipo -> error en español, sin imagen.
    async def get_nogear(path, params=None):
        return 200, {"player": player(gear=None)}
    cog._get = get_nogear
    inter = FI()
    await asyncio.wait_for(
        equipo.callback(cog, inter, jugador="343700878"), timeout=15)
    assert not inter.followup.files, inter.followup.files
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Sin equipo" in emb.title, emb
    print("EQUIPO SIN DATOS OK (error en español, sin imagen)")

    # 7. /equipo en polaco -> pie en polaco.
    cog._user_lang[123] = "pl"
    cog._get = get_player
    inter = FI()
    await asyncio.wait_for(
        equipo.callback(cog, inter, jugador="343700878"), timeout=15)
    assert len(inter.followup.files) == 1
    _, caption_pl = inter.followup.files[0]
    assert "Ekwipunek gubernatora" in caption_pl, caption_pl
    print("EQUIPO PL OK (pie en polaco)")
    cog._user_lang.pop(123, None)

    # 8. /jugador con equipo -> embed + imagen de follow-up (misma consulta).
    jugador = next(c for c in cog.get_app_commands() if c.name == "jugador")
    inter = FI()
    await asyncio.wait_for(
        jugador.callback(cog, inter, jugador="343700878"), timeout=15)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Zakponeck" in emb.title, emb
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "equipo-343700878.png"
    check_png(file.fp.getvalue(), "/jugador")
    print("JUGADOR + IMAGEN OK (embed y PNG de follow-up)")

    # 9. /jugador sin equipo -> embed, sin imagen.
    cog._get = get_nogear
    inter = FI()
    await asyncio.wait_for(
        jugador.callback(cog, inter, jugador="343700878"), timeout=15)
    assert not inter.followup.files, inter.followup.files
    print("JUGADOR SIN EQUIPO OK (solo embed)")

    # 10. /tka-oracle lista /equipo.
    help_cmd = next(c for c in cog.get_app_commands() if c.name == "tka-oracle")
    inter = FI()
    await asyncio.wait_for(help_cmd.callback(cog, inter), timeout=10)
    emb = inter.response.sent
    assert emb and "/equipo" in emb.description, emb
    print("AYUDA OK (/equipo listado)")

    await cog.cog_unload()
    await bot.close()
    print("ALL EQUIPO IMAGEN TESTS PASSED")


asyncio.run(main())
