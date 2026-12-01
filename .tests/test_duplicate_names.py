"""Test: nombres duplicados (1 dic 2026). Brandon tiene varias cuentas con
el mismo nombre: dos 'Zakponeck' en la base del bot — su cuenta principal
FID 343700878 (Estado 2087, [TKA], 843.45M) y otra FID 201172127
(Estado 1499, [IMP] en el juego, registrada bajo tka, 974.65M).
Antes, /jugador Zakponeck devolvía la de 1499 (primera por poder).

Regla nueva (documentada en el código y en el README): coincidencia
EXACTA con varios jugadores -> 1º estado 2087, 2º alianza TKA, 3º mayor
poder; la tarjeta avisa con una nota "Nombre duplicado" y el FID del
otro. Coincidencias parciales con varios resultados siguen pidiendo
el FID exacto, como antes. Mock only: sin llave real, sin red.
"""
import asyncio, os, sqlite3, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
TMP = tempfile.mkdtemp()
os.chdir(TMP)
os.environ.pop("WOS_STATS_KEY", None)
os.makedirs("db", exist_ok=True)

# DB local como la del bot: users (fid, nickname, furnace_lv, kid,
# stove_lv_content, alliance=ID numérico) y alliance_list (id -> nombre).
conn = sqlite3.connect("db/users.sqlite")
conn.execute("CREATE TABLE users (fid INTEGER PRIMARY KEY, nickname TEXT, "
             "furnace_lv INTEGER DEFAULT 0, kid INTEGER, stove_lv_content TEXT, "
             "alliance TEXT, power INTEGER)")
conn.executemany(
    "INSERT INTO users (fid, nickname, furnace_lv, kid, alliance, power) "
    "VALUES (?, ?, 10, ?, ?, ?)",
    [
        (343700878, "Zakponeck", 2087, "1", 843450000),   # principal, TKA
        (201172127, "Zakponeck", 1499, "4", 974650000),   # otra cuenta, tka
        (321676017, "Bagtur", 2087, "1", 900000000),
        (254325980, "Grzenio", 2087, "3", 500000000),
        (327950361, "GrzenioFm", 2087, "3", 400000000),
    ],
)
conn.commit(); conn.close()
conn = sqlite3.connect("db/alliance.sqlite")
conn.execute("CREATE TABLE alliance_list (alliance_id INTEGER PRIMARY KEY, "
             "name TEXT UNIQUE NOT NULL, discord_server_id INTEGER, kid INTEGER)")
conn.executemany("INSERT INTO alliance_list VALUES (?, ?, 1325826176991887500, 2087)",
                 [(1, "[TKA] TheKingsAssemble"), (3, "[ZUO] ZUO"), (4, "[tka] tka mini")])
conn.commit(); conn.close()

import discord
from discord.ext import commands
import cogs.tka_oracle as m
from cogs.tka_oracle import TkaOracle

# --- helpers puros ---
mapping = m._alliance_map()
assert mapping == {"1": "[TKA] TheKingsAssemble", "3": "[ZUO] ZUO", "4": "[tka] tka mini"}, mapping
assert m._alliance_tag("1", mapping) == "TKA"
assert m._alliance_tag("4", mapping) == "tka"
rows = m._resolve_name("Zakponeck")
assert len(rows) == 2, rows
ranked = m._rank_matches(rows, mapping)
assert ranked[0][0] == 343700878, ranked  # 2087 gana aunque tenga menos poder
assert ranked[1][0] == 201172127
note = m._duplicate_note("Zakponeck", ranked[0], ranked[1:], mapping)
assert "2 jugadores" in note and "2087" in note and "[TKA]" in note
assert "201172127" in note and "/jugador 201172127" in note, note
print("HELPERS OK:", note.replace("\n", " | "))


class Resp:
    def __init__(self): self.sent = None; self.deferred = False
    def is_done(self): return self.deferred
    async def defer(self, thinking=False): self.deferred = True
    async def send_message(self, embed=None, **kw): self.sent = embed
class Followup:
    def __init__(self): self.sent = None; self.files = []
    async def send(self, embed=None, file=None, content=None, **kw):
        if embed is not None: self.sent = embed
        if file is not None: self.files.append((file, content))
class FI:
    def __init__(self): self.response = Resp(); self.followup = Followup()

def fields_text(emb):
    return "\n".join(f"{f.name}: {f.value}" for f in emb.fields)

def note_field(emb):
    return [f for f in emb.fields if f.name == "⚠️ Nombre duplicado"]

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    cog = TkaOracle(bot)
    await bot.add_cog(cog)
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert len(cmds) == 19, cmds
    print(f"COMMANDS OK (18): {cmds}")

    # _resolve_fid directo: duplicado exacto -> principal 2087 + nota
    fid, err, n = await cog._resolve_fid("Zakponeck")
    assert fid == 343700878 and err is None and n and "201172127" in n, (fid, err, n)
    # FID directo: sin nota
    fid, err, n = await cog._resolve_fid("201172127")
    assert fid == 201172127 and err is None and n is None
    # Nombre único: sin nota
    fid, err, n = await cog._resolve_fid("Bagtur")
    assert fid == 321676017 and n is None
    # Parcial con varios y sin nombre exacto: sigue pidiendo el FID exacto
    fid, err, n = await cog._resolve_fid("Grzen")
    assert fid is None and err and "FID" in err, err
    # Inexistente
    fid, err, n = await cog._resolve_fid("NadieAsi")
    assert fid is None and err
    print("RESOLVE_FID OK")

    # Autocomplete: etiqueta con estado y alianza
    choices = await cog._jugador_autocomplete(FI(), "Zak")
    labels = [c.name for c in choices]
    assert "Zakponeck — Estado 2087 [TKA]" in labels, labels
    assert "Zakponeck — Estado 1499 [tka]" in labels, labels
    assert {c.value for c in choices if "Zakponeck" in c.name} == {"343700878", "201172127"}
    print("AUTOCOMPLETE OK:", labels)

    # Mock _get según FID
    async def get_player(path, params=None):
        fid = int(path.rsplit("/", 1)[-1])
        data = {
            343700878: {"fid": 343700878, "nick_name": "Zakponeck", "kid": 2087,
                        "power": 843450000, "furnace_level": "FC10", "kills": 41670179,
                        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
                        "avatar_url": "https://x/avatar.png",
                        "labyrinth": 1200, "heroes": [
                            {"name": h, "level": 80, "stars": 30, "skills": [5, 5, 5],
                             "gear": {"weapon": 8, "helmet": 10, "gloves": 10,
                                      "chest": 10, "boots": 10}}
                            for h in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")]},
            321676017: {"fid": 321676017, "nick_name": "Bagtur", "kid": 2087,
                        "power": 900000000, "furnace_level": "FC10", "kills": 59082139,
                        "alliance": {"abbr": "HTR", "name": "HUNTERS"},
                        "labyrinth": 1785, "heroes": [
                            {"name": h, "level": 80, "stars": 30, "skills": [5, 5, 5],
                             "gear": {"weapon": 8, "helmet": 10, "gloves": 10,
                                      "chest": 10, "boots": 10}}
                            for h in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")]},
        }[fid]
        return 200, {"player": data}
    cog._get = get_player

    # /jugador Zakponeck -> principal 2087, con nota del duplicado
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "jugador")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="Zakponeck"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "343700878" in fields_text(emb), fields_text(emb)
    assert "2087" in emb.title, emb.title
    nf = note_field(emb)
    assert len(nf) == 1 and "201172127" in nf[0].value and "2087" in nf[0].value, fields_text(emb)
    print("JUGADOR DUPLICADO OK")

    # /jugador Bagtur (único) -> sin nota
    inter = FI()
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="Bagtur"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    assert emb and note_field(emb) == [], fields_text(emb)
    print("JUGADOR ÚNICO OK (sin nota)")

    # /arena Zakponeck -> imagen del principal + nota del duplicado en el pie
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "arena")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="Zakponeck"), timeout=10)
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "arena-343700878.png", file.filename
    assert "343700878" in caption and "201172127" in caption, caption
    print("ARENA DUPLICADO OK")

    # /simular Zakponeck Bagtur -> resuelve al principal, nota en jugador 1
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "simular")
    await asyncio.wait_for(
        cmd.callback(cog, inter, jugador1="Zakponeck", jugador2="Bagtur"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Zakponeck vs Bagtur" in emb.title, emb.title
    dup = [f for f in emb.fields if "Nombre duplicado" in f.name]
    assert len(dup) == 1 and "jugador 1" in dup[0].name and "201172127" in dup[0].value, fields_text(emb)
    print("SIMULAR DUPLICADO OK")

    # /namewatch Zakponeck -> FID principal en el título + nota
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "namewatch")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="Zakponeck"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "343700878" in emb.title, emb.title
    assert len(note_field(emb)) == 1, fields_text(emb)
    print("NAMEWATCH DUPLICADO OK")

    await cog.cog_unload()
    await bot.close()
    print("ALL DUPLICATE-NAME TESTS PASSED")

asyncio.run(main())
