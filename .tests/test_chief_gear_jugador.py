"""Equipo de gobernador en /jugador (y visible en /simular).

Mock, sin llave real y sin red: /jugador con chief_gear en forma dict y
en forma lista muestra las 6 piezas; sin chief_gear dice "No disponible"
sin inventar piezas; /simular muestra la línea de equipo de gobernador
en el desglose de cada jugador."""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import TkaOracle, _chief_gear_text, _parse_chief_gear

class Resp:
    def __init__(self): self.sent=None; self.deferred=False
    def is_done(self): return self.deferred
    async def defer(self, thinking=False): self.deferred=True
    async def send_message(self, embed=None, **kw): self.sent=embed
class Followup:
    def __init__(self): self.sent=None; self.files=[]
    async def send(self, embed=None, file=None, content=None, **kw):
        # /jugador ahora manda la imagen de equipo como follow-up
        # (file=...): no debe borrar el embed ya guardado.
        if embed is not None: self.sent=embed
        if file is not None: self.files.append((file, content))
class FI:
    def __init__(self): self.response=Resp(); self.followup=Followup()

def fields(emb):
    return {f.name: f.value for f in emb.fields}

def gear_dict():
    return {
        "weapon": {"tier": "legendary", "tier_level": 6, "stars": 3},
        "cap": {"tier": "legendary", "tier_level": 6, "stars": 3},
        "coat": {"tier": "legendary", "tier_level": 6, "stars": 3},
        "pants": {"tier": "legendary", "tier_level": 5, "stars": 3},
        "ring": {"tier": "epic", "tier_level": 4, "stars": 3},
        "watch": {"tier": "legendary", "tier_level": 6, "stars": 3},
    }

def gear_list():
    return [
        {"slot": "Weapon", "tier": "legendary", "level": 6, "stars": 3},
        {"slot": "Cap", "tier": "legendary", "level": 6, "stars": 3},
        {"slot": "Coat", "tier": "legendary", "level": 6, "stars": 3},
        {"slot": "Pants", "tier": "legendary", "level": 5, "stars": 3},
        {"slot": "Ring", "tier": "epic", "level": 4, "stars": 3},
        {"slot": "Watch", "tier": "legendary", "level": 6, "stars": 3},
    ]

def player(fid, name, gear):
    p = {"fid": fid, "nick_name": name, "kid": 2087, "power": 843450000,
         "furnace_level": "FC10", "kills": 41670179, "vip": "—",
         "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
         "x": 431, "y": 641, "heroes": []}
    if gear is not None:
        p["chief_gear"] = gear
    return p

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot)); cog = bot.get_cog("TkaOracle")
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert len(cmds) == 19 and "jugador" in cmds and "simular" in cmds and "idioma" in cmds, cmds
    print("COMMANDS OK (18):", cmds)

    # Parser directo: forma dict y forma lista, y sin equipo.
    t = _chief_gear_text({"chief_gear": gear_dict()})
    assert t == ("Arma Legendario T6 3★ • Casco Legendario T6 3★ • "
                 "Pechera Legendario T6 3★ • Pantalón Legendario T5 3★ • "
                 "Anillo Épico T4 3★ • Reloj Legendario T6 3★"), t
    t2 = _chief_gear_text({"chief_gear": gear_list()})
    assert t2 == t, t2
    # Tier LegendarioC6 en sus tres escrituras -> "Legendario C6".
    t3 = _chief_gear_text({"chief_gear": {
        "weapon": {"tier": "LegendaryC6", "tier_level": 6, "stars": 3},
        "cap": {"tier": "legendary_c6", "tier_level": 6, "stars": 2},
        "coat": {"tier": "Legendary C6", "tier_level": 6, "stars": 1},
    }})
    assert t3 == ("Arma Legendario C6 T6 3★ • Casco Legendario C6 T6 2★ • "
                  "Pechera Legendario C6 T6 1★"), t3
    # Una clave vieja de héroe ("helmet") sigue resolviendo a Casco.
    t4 = _chief_gear_text({"chief_gear": {"helmet": {"tier": "legendary", "tier_level": 6, "stars": 3}}})
    assert t4 == "Casco Legendario T6 3★", t4
    assert _parse_chief_gear({}) == []
    assert _chief_gear_text({}) is None
    assert _chief_gear_text({"chief_gear": {}}) is None
    print("PARSER OK (dict y lista, 6 piezas, sin equipo -> None)")

    cmd = next(c for c in cog.get_app_commands() if c.name == "jugador")

    # /jugador con chief_gear en forma dict.
    async def get_dict(path, params=None):
        return 200, {"player": player(343700878, "Zakponeck", gear_dict())}
    cog._get = get_dict
    inter = FI()
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="343700878"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    f = fields(emb)
    assert "🛡️ Equipo de gobernador" in f, f
    assert "Arma Legendario T6 3★" in f["🛡️ Equipo de gobernador"], f
    assert "Anillo Épico T4 3★" in f["🛡️ Equipo de gobernador"], f
    print("JUGADOR DICT OK:", f["🛡️ Equipo de gobernador"])

    # /jugador con chief_gear en forma lista.
    async def get_list(path, params=None):
        return 200, {"player": player(343700878, "Zakponeck", gear_list())}
    cog._get = get_list
    inter = FI()
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="343700878"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    f = fields(emb)
    assert "Arma Legendario T6 3★" in f["🛡️ Equipo de gobernador"], f
    print("JUGADOR LISTA OK")

    # /jugador sin chief_gear: no inventa piezas.
    async def get_none(path, params=None):
        return 200, {"player": player(343700878, "Zakponeck", None)}
    cog._get = get_none
    inter = FI()
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="343700878"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    f = fields(emb)
    assert f["🛡️ Equipo de gobernador"] == "No disponible en Whiteout Stats", f
    assert "Legendario" not in f["🛡️ Equipo de gobernador"], f
    print("JUGADOR SIN EQUIPO OK")

    # /simular: la línea de equipo de gobernador sale en el desglose.
    async def get_sim(path, params=None):
        if "343700878" in path:
            return 200, {"player": player(343700878, "Zakponeck", gear_dict())}
        return 200, {"player": player(321676017, "Bagtur", gear_list())}
    cog._get = get_sim
    cmd_s = next(c for c in cog.get_app_commands() if c.name == "simular")
    inter = FI()
    await asyncio.wait_for(
        cmd_s.callback(cog, inter, jugador1="343700878", jugador2="321676017"),
        timeout=10)
    emb = inter.followup.sent or inter.response.sent
    texto = "\n".join(fld.value for fld in emb.fields)
    assert "🛡️ Equipo: Arma Legendario T6 3★" in texto, texto
    assert texto.count("🛡️ Equipo:") == 2, texto
    print("SIMULAR OK (equipo visible en los dos desgloses)")
    await cog.cog_unload(); await bot.close()
    print("ALL CHIEF GEAR TESTS PASSED")

asyncio.run(main())
