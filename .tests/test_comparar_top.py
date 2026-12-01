"""Test /comparar y /top-hornos (1 dic 2026).

/comparar: imagen 1600x1600 lado a lado (nombre, alianza, horno, poder,
kills, 6 piezas de equipo de gobernador y top 3 héroes por lado) + embed
con los números reales lado a lado y una línea de VENTAJA ESTIMADA con
el MISMO estimador transparente de /simular (sin fórmula nueva). La
imagen es solo datos reales: no lleva ganador ni estimación. Un lado sin
equipo o sin héroes sale como "Sin datos", nunca inventado.
/top-hornos: ranking por horno y luego por poder, de la base LOCAL
(db/users.sqlite, la misma que usa /jugador para resolver nombres), sin
tocar la API; base vacía -> mensaje en español (falta el import de
Player Sync), nunca jugadores inventados. Mock only: sin llave real,
sin red.
"""
import asyncio, io, os, sqlite3, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
TMP = tempfile.mkdtemp()
os.chdir(TMP)
os.environ.pop("WOS_STATS_KEY", None)
os.makedirs("db", exist_ok=True)

# DB local como la del bot: users (fid, nickname, furnace_lv, kid,
# stove_lv_content, alliance=ID numérico) y alliance_list (id -> nombre).
# furnace_lv es el nivel crudo de la API (80 = FC 10).
USERS = [
    (343700878, "Zakponeck", 2087, "1", 843450000, 80),   # FC10, TKA
    (321676017, "Bagtur", 2087, "1", 900000000, 80),      # FC10, TKA
    (254325980, "Grzenio", 2087, "3", 500000000, 80),     # FC10, ZUO
    (201172127, "Zakponeck", 1499, "4", 974650000, 75),   # FC9, tka
    (327950361, "GrzenioFm", 2087, "3", 400000000, 70),   # FC8, ZUO
    (111111111, "SinHorno", 2087, "1", 100000000, 0),     # sin horno
]

def build_db():
    conn = sqlite3.connect("db/users.sqlite")
    conn.execute("CREATE TABLE users (fid INTEGER PRIMARY KEY, nickname TEXT, "
                 "furnace_lv INTEGER DEFAULT 0, kid INTEGER, stove_lv_content TEXT, "
                 "alliance TEXT, power INTEGER)")
    conn.executemany(
        "INSERT INTO users (fid, nickname, kid, alliance, power, furnace_lv) "
        "VALUES (?, ?, ?, ?, ?, ?)", USERS)
    conn.commit(); conn.close()
    conn = sqlite3.connect("db/alliance.sqlite")
    conn.execute("CREATE TABLE alliance_list (alliance_id INTEGER PRIMARY KEY, "
                 "name TEXT UNIQUE NOT NULL, discord_server_id INTEGER, kid INTEGER)")
    conn.executemany("INSERT INTO alliance_list VALUES (?, ?, 1325826176991887500, 2087)",
                     [(1, "[TKA] TheKingsAssemble"), (3, "[ZUO] ZUO"), (4, "[tka] tka mini")])
    conn.commit(); conn.close()

build_db()

import discord
from discord.ext import commands
from PIL import Image
from cogs.tka_oracle import (
    TkaOracle, _parse_chief_gear, _score_player, _win_probability,
    _top_furnaces, render_comparar_card)

SAMPLE_PNG = "/tmp/comparar-test.png"


def gear_full():
    return {
        "weapon": {"tier": "legendary", "tier_level": 6, "stars": 3},
        "cap": {"tier": "LegendaryC6", "tier_level": 6, "stars": 3},
        "coat": {"tier": "mythic_c2", "tier_level": 5, "stars": 2},
        "pants": {"tier": "epic", "tier_level": 4, "stars": 3},
        "ring": {"tier": "rare", "tier_level": 3, "stars": 2},
        "watch": {"tier": "legendary", "tier_level": 6, "stars": 3},
    }


def zak_payload():
    return {"player": {
        "fid": 343700878, "nick_name": "Zakponeck", "kid": 2087,
        "power": 843450000, "furnace_level": 80, "kills": 41670179,
        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
        "heroes": [
            {"name": "Gatot", "level": 70, "stars": 5, "skills": [4, 4, 5]},
            {"name": "Sonya", "level": 65, "stars": 5, "skills": [4, 4, 4]},
            {"name": "Flint", "level": 60, "stars": 4, "skills": [4, 3, 4]},
        ],
        "chief_gear": gear_full(),
    }}


def bag_payload():
    return {"player": {
        "fid": 321676017, "nick_name": "Bagtur", "kid": 2087,
        "power": 900000000, "furnace_level": 80, "kills": 50000000,
        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
        "heroes": [
            {"name": n, "level": 80, "stars": 30, "skills": [5, 5, 5]}
            for n in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")
        ],
        "chief_gear": {slot: {"tier": "legendary", "tier_level": 6, "stars": 3}
                       for slot in ("weapon", "cap", "coat", "pants", "ring", "watch")},
    }}


def thin_payload():
    # Sin equipo de gobernador ni héroes: todo debe salir "Sin datos".
    return {"player": {
        "fid": 254325980, "nick_name": "Grzenio", "kid": 2087,
        "power": 500000000, "furnace_level": 80, "kills": 1000000,
        "alliance": {"abbr": "ZUO", "name": "ZUO"},
    }}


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


def fields_text(embed):
    return "\n".join(f"{f.name}: {f.value}" for f in embed.fields)


def check_png(png, where):
    assert isinstance(png, (bytes, bytearray)) and len(png) > 10000, where
    assert png[:8] == b"\x89PNG\r\n\x1a\n", where
    img = Image.open(io.BytesIO(png))
    assert img.size == (1600, 1600), (where, img.size)
    return img


async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert len(cmds) == 19 and "comparar" in cmds and "top-hornos" in cmds, cmds
    comparar = next(c for c in cog.get_app_commands() if c.name == "comparar")
    assert [p.name for p in comparar.parameters] == ["jugador1", "jugador2"], comparar.parameters
    top_hornos = next(c for c in cog.get_app_commands() if c.name == "top-hornos")
    assert [p.name for p in top_hornos.parameters] == ["limite"], top_hornos.parameters
    print("COMMANDS OK (18): /comparar (jugador1, jugador2) + /top-hornos (limite)")

    # --- helper local: orden por horno y luego por poder ---
    rows = _top_furnaces(10)
    assert [r[0] for r in rows] == [
        321676017, 343700878, 254325980, 201172127, 327950361, 111111111], rows
    assert _top_furnaces(2)[0][0] == 321676017 and len(_top_furnaces(2)) == 2
    assert len(_top_furnaces(100)) == 6  # la DB solo tiene 6
    print("TOP_FURNACES OK (horno desc, luego poder desc; FC10 900M > FC10 843M > FC9 974M)")

    # --- render directo: ambos lados con datos -> PNG 1600x1600 ---
    png = render_comparar_card(zak_payload()["player"], bag_payload()["player"])
    img = check_png(png, "comparar completo")
    with open(SAMPLE_PNG, "wb") as f:
        f.write(png)
    # La primera casilla del lado derecho NO es gris (tiene equipo).
    assert img.getpixel((840, 460)) != (160, 170, 185), "lado con equipo en gris"
    print(f"RENDER COMPLETO OK ({len(png)} bytes) -> {SAMPLE_PNG}")

    # --- render directo: un lado sin equipo ni héroes -> casillas grises ---
    png2 = render_comparar_card(zak_payload()["player"], thin_payload()["player"])
    img2 = check_png(png2, "comparar un lado sin datos")
    assert img2.getpixel((840, 460)) == (160, 170, 185), "lado sin equipo no sale gris"
    assert png2 != png
    print("RENDER SIN DATOS OK (lado sin equipo: casilla gris 'Sin datos', sin tier inventado)")

    # --- /comparar completo: embed + imagen, ventaja estimada ---
    async def get_both(path, params=None):
        if "343700878" in path:
            return 200, zak_payload()
        if "321676017" in path:
            return 200, bag_payload()
        if "254325980" in path:
            return 200, thin_payload()
        return 404, None
    cog._get = get_both
    inter = FI()
    await asyncio.wait_for(
        comparar.callback(cog, inter, jugador1="343700878", jugador2="321676017"),
        timeout=15)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Zakponeck" in emb.title and "Bagtur" in emb.title, emb
    txt = fields_text(emb)
    assert "843.45M" in txt and "900.00M" in txt, txt
    assert "FC 10" in txt and "41,670,179" in txt, txt
    assert "Equipo de gobernador" in txt, txt
    # Ventaja: mismo estimador que /simular, marcada como ESTIMACIÓN.
    assert "Ventaja estimada" in emb.description, emb.description
    assert "Bagtur" in emb.description, emb.description  # el más fuerte
    assert "ESTIMACIÓN" in emb.description, emb.description
    assert "no es un resultado garantizado" in emb.description
    assert "Oracle estima igual" in emb.description
    assert "Confianza de la estimación" in emb.description
    assert "ganaría" not in emb.description, emb.description  # no es /simular
    s_zak = _score_player(zak_payload()["player"], zak_payload(), "jugador", None)
    s_bag = _score_player(bag_payload()["player"], bag_payload(), "jugador", None)
    prob = _win_probability(s_bag["total"], s_zak["total"])
    assert f"{prob:.0%}" in emb.description, (emb.description, prob)
    assert f"{s_bag['total']:.2f}" in emb.description and f"{s_zak['total']:.2f}" in emb.description
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "comparar-343700878-321676017.png", file.filename
    assert "Zakponeck" in caption and "Bagtur" in caption, caption
    check_png(file.fp.getvalue(), "/comparar")
    print(f"COMPARAR OK (embed + PNG, ventaja Bagtur {prob:.0%}, marcada como ESTIMACIÓN)")

    # --- /comparar por nombre: regla de duplicados (TKA primero) + nota ---
    inter = FI()
    await asyncio.wait_for(
        comparar.callback(cog, inter, jugador1="Zakponeck", jugador2="Bagtur"),
        timeout=15)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Zakponeck" in emb.title, emb
    assert len(inter.followup.files) == 1
    assert [f for f in emb.fields if f.name.startswith("⚠️ Nombre duplicado")], emb.fields
    print("COMPARAR POR NOMBRE OK (Zakponeck -> 343700878 [TKA], con nota del otro FID)")

    # --- /comparar con un lado sin datos: "Sin datos", sin inventar ---
    inter = FI()
    await asyncio.wait_for(
        comparar.callback(cog, inter, jugador1="343700878", jugador2="254325980"),
        timeout=15)
    emb = inter.followup.sent or inter.response.sent
    txt = fields_text(emb)
    assert "Grzenio: sin datos" in txt, txt
    assert len(inter.followup.files) == 1
    img3 = check_png(inter.followup.files[0][0].fp.getvalue(), "/comparar sin datos")
    assert img3.getpixel((840, 460)) == (160, 170, 185)
    print("COMPARAR SIN DATOS OK (lado sin equipo/héroes: 'Sin datos' en embed e imagen)")

    # --- /comparar mismo jugador -> error ---
    inter = FI()
    await asyncio.wait_for(
        comparar.callback(cog, inter, jugador1="343700878", jugador2="343700878"),
        timeout=15)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Son el mismo jugador" in emb.title, emb
    assert not inter.followup.files
    print("COMPARAR MISMO JUGADOR OK (error, sin imagen)")

    # --- /top-hornos: orden, límite y tope de 25 ---
    inter = FI()
    await asyncio.wait_for(top_hornos.callback(cog, inter), timeout=15)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Top hornos" in emb.title, emb
    txt = fields_text(emb)
    lines = [l for l in txt.splitlines() if ". **" in l]
    assert len(lines) == 6, lines
    assert "1. **Bagtur**" in lines[0] and "FC 10" in lines[0] and "900.00M" in lines[0], lines[0]
    assert "2. **Zakponeck**" in lines[1] and "843.45M" in lines[1], lines[1]
    assert "3. **Grzenio**" in lines[2] and "500.00M" in lines[2], lines[2]
    assert "4. **Zakponeck**" in lines[3] and "FC 9" in lines[3] and "974.65M" in lines[3], lines[3]
    assert "5. **GrzenioFm**" in lines[4] and "FC 8" in lines[4], lines[4]
    assert "6. **SinHorno**" in lines[5] and "—" in lines[5], lines[5]
    assert "[TKA]" in lines[0] and "[ZUO]" in lines[2] and "[tka]" in lines[3], lines
    assert "/leaderboard" in txt, txt  # el ranking solo por poder es /leaderboard
    print("TOP-HORNOS OK (6 filas: horno desc, luego poder desc, con tag y FC)")

    inter = FI()
    await asyncio.wait_for(top_hornos.callback(cog, inter, limite=2), timeout=15)
    emb = inter.followup.sent or inter.response.sent
    txt = fields_text(emb)
    assert "Bagtur" in txt and "Grzenio" not in txt, txt
    print("TOP-HORNOS LIMITE OK (limite=2 -> 2 filas)")

    inter = FI()
    await asyncio.wait_for(top_hornos.callback(cog, inter, limite=100), timeout=15)
    emb = inter.followup.sent or inter.response.sent
    txt = fields_text(emb)
    assert "SinHorno" in txt, txt  # tope 25, no error con 100
    print("TOP-HORNOS TOPE OK (limite=100 -> tope 25, salen las 6)")

    # --- /top-hornos con base vacía -> mensaje, sin inventar jugadores ---
    conn = sqlite3.connect("db/users.sqlite")
    conn.execute("DELETE FROM users")
    conn.commit(); conn.close()
    inter = FI()
    await asyncio.wait_for(top_hornos.callback(cog, inter), timeout=15)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Sin miembros cargados" in emb.title, emb
    assert "Player Sync" in emb.description, emb.description
    print("TOP-HORNOS VACÍO OK (base vacía -> 'Sin miembros cargados', Player Sync pendiente)")

    # --- /tka-oracle lista los dos comandos nuevos ---
    help_cmd = next(c for c in cog.get_app_commands() if c.name == "tka-oracle")
    inter = FI()
    await asyncio.wait_for(help_cmd.callback(cog, inter), timeout=10)
    emb = inter.response.sent
    assert emb and "/comparar" in emb.description and "/top-hornos" in emb.description, emb
    print("AYUDA OK (/comparar y /top-hornos listados)")

    await cog.cog_unload()
    await bot.close()
    print("ALL COMPARAR TOP TESTS PASSED")


asyncio.run(main())
