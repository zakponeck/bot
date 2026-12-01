"""Test: /alianza y /hive — reintento en vivo cuando Whiteout Stats
devuelve la alianza vacía (1 dic 2026, deploy #8, a petición de
Brandon: "/alianza HTR salía con 0 miembros y todo en guiones").

Mock only: no key, no real network to Whiteout Stats. La API responde
enseguida con la copia guardada: si nunca escaneó el roster de una
alianza, la primera llamada trae `info` sin poder y `roster` vacío.
El helper _get_alliance reintenta UNA vez con wait=20; solo entonces
llega el roster real. /alianza y /hive usan ese helper.

Checks:
1. Roster vacío + sin poder -> reintento con wait=20 y sale la tarjeta
   completa (2 llamadas; la 2ª lleva wait=20).
2. Primera llamada completa -> una sola llamada, sin reintento.
3. Las dos llamadas vacías -> tarjeta vacía, sin crash (2 llamadas).
4. /hive también reintenta (2 llamadas a la alianza + las de los
   miembros del top 10).
5. Roster vacío pero CON poder -> no hay reintento (la condición es
   roster vacío Y poder None, no una sola de las dos).
"""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import TkaOracle

EMPTY = {"info": {"abbr": "HTR", "name": "HUNTERS", "power": None, "count": 0},
         "roster": []}
FULL = {"info": {"abbr": "HTR", "name": "HUNTERS", "power": 50000000000,
                 "count": 25, "power_rank": 3, "leader_name": "Jugador"},
        "roster": [
            {"fid": 111, "nick_name": "Jugador", "power": 900000000,
             "furnace_level": "FC10"},
            {"fid": 222, "nick_name": "Segundo", "power": 800000000,
             "furnace_level": "FC9"},
            {"fid": 333, "nick_name": "Tercero", "power": 700000000,
             "furnace_level": "FC9"},
        ]}
INFO_ONLY = {"info": {"abbr": "HTR", "name": "HUNTERS",
                      "power": 50000000000, "count": 25},
             "roster": []}

calls = []

def make_get(first_alliance, retry_alliance):
    async def fake_get(path, params=None):
        calls.append((path, dict(params or {})))
        if "/alliances/" in path:
            if params and params.get("wait") == 20:
                return 200, retry_alliance
            return 200, first_alliance
        if "/players/" in path:
            return 200, {"player": {"fid": 1, "nick_name": "Jugador",
                                    "x": 10, "y": 20}}
        return 404, None
    return fake_get

class User:
    def __init__(self, uid): self.id = uid
class Resp:
    def __init__(self): self.sent = None; self.deferred = False; self.ephemeral = None
    def is_done(self): return self.deferred
    async def defer(self, thinking=False): self.deferred = True
    async def send_message(self, embed=None, **kw):
        self.sent = embed; self.ephemeral = kw.get("ephemeral")
class Followup:
    def __init__(self): self.sent=None; self.files=[]
    async def send(self, embed=None, file=None, content=None, **kw):
        if embed is not None: self.sent=embed
        if file is not None: self.files.append((file, content))
class FI:
    def __init__(self, uid=111):
        self.response = Resp(); self.followup = Followup(); self.user = User(uid)

def fields_text(emb):
    return "\n".join(f"{f.name}: {f.value}" for f in emb.fields)

async def call(cog, cmd_name, inter, **kw):
    cmd = next(c for c in cog.get_app_commands() if c.name == cmd_name)
    await asyncio.wait_for(cmd.callback(cog, inter, **kw), timeout=30)
    return inter.followup.sent or inter.response.sent

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")

    # 1. Vacío + sin poder -> reintento con wait=20, tarjeta completa.
    calls.clear()
    cog._get = make_get(EMPTY, FULL)
    emb = await call(cog, "alianza", FI(), estado=2087, tag="HTR")
    assert len(calls) == 2, calls
    assert calls[0][1].get("wait") is None, calls
    assert calls[1][1].get("wait") == 20, calls
    assert calls[1][0] == "/alliances/2087/HTR", calls
    assert "HUNTERS" in emb.title, emb.title
    txt = fields_text(emb)
    assert "Miembros" in txt and "25" in txt, txt
    assert "Jugador" in txt and "Segundo" in txt, txt
    print("REINTENTO OK: vacío -> wait=20 -> tarjeta completa (25 miembros)")

    # 2. Primera llamada completa -> una sola llamada, sin reintento.
    calls.clear()
    cog._get = make_get(FULL, FULL)
    emb = await call(cog, "alianza", FI(), estado=2087, tag="HTR")
    assert len(calls) == 1, calls
    assert calls[0][1].get("wait") is None, calls
    assert "HUNTERS" in emb.title, emb.title
    print("SIN REINTENTO OK: primera llamada completa, 1 llamada")

    # 3. Las dos vacías -> tarjeta vacía, sin crash.
    calls.clear()
    cog._get = make_get(EMPTY, EMPTY)
    emb = await call(cog, "alianza", FI(), estado=2087, tag="HTR")
    assert len(calls) == 2, calls
    assert "HTR" in emb.title, emb.title
    txt = fields_text(emb)
    assert "Miembros" in txt, txt
    assert "Top 10" not in txt, txt
    print("VACÍO OK: dos llamadas vacías, tarjeta vacía sin crash")

    # 4. /hive también reintenta.
    calls.clear()
    cog._get = make_get(EMPTY, FULL)
    emb = await call(cog, "hive", FI(), estado=2087, tag="HTR")
    alliance_calls = [c for c in calls if "/alliances/" in c[0]]
    assert len(alliance_calls) == 2, calls
    assert alliance_calls[1][1].get("wait") == 20, calls
    assert "HUNTERS" in emb.title, emb.title
    txt = fields_text(emb)
    assert "Top 10" in txt and "Jugador" in txt, txt
    print("HIVE OK: también reintenta con wait=20 y muestra el top 10")

    # 5. Roster vacío pero CON poder -> no hay reintento.
    calls.clear()
    cog._get = make_get(INFO_ONLY, FULL)
    emb = await call(cog, "alianza", FI(), estado=2087, tag="HTR")
    assert len(calls) == 1, calls
    txt = fields_text(emb)
    assert "25" in txt, txt
    print("SOLO-INFO OK: roster vacío con poder, 1 llamada (sin reintento)")

    await cog.cog_unload()
    await bot.close()
    print("ALL ALIANZA REINTENTO TESTS PASSED")

asyncio.run(main())
