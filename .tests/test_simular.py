"""Test /simular (battle simulator, ESTIMATOR). Mock only: no key, no real
network to Whiteout Stats. Sample players: Zakponeck (FID 343700878,
power ~843M, FC10) vs Bagtur (FID 321676017, Labyrinth 1785, 5 heroes
Lv.80 30* — public card data, layout reference only)."""
import asyncio, math, os, sys, tempfile, time
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import (TkaOracle, _score_player, _win_probability,
                             _confidence, _hero_score, _chief_gear_score,
                             _troop_total, _parse_tropas)

HEROES_ZAK = [
    {"name": "Gatot", "level": 70, "stars": 5, "skills": [4, 4, 5],
     "gear": {"weapon": 10, "helmet": 10, "gloves": 9, "chest": 10, "boots": 9}},
    {"name": "Sonya", "level": 65, "stars": 5, "skills": [4, 4, 4],
     "gear": {"weapon": 9, "helmet": 9, "gloves": 9, "chest": 9, "boots": 9}},
    {"name": "Flint", "level": 60, "stars": 4, "skills": [4, 3, 4],
     "gear": {"weapon": 8, "helmet": 8, "gloves": 8, "chest": 8, "boots": 8}},
]
HEROES_BAG = [
    {"name": n, "level": 80, "stars": 30, "skills": [5, 5, 5],
     "gear": {"weapon": 8, "helmet": 10, "gloves": 10, "chest": 10, "boots": 10}}
    for n in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")
]

def zak_payload():
    return {"player": {
        "fid": 343700878, "nick_name": "Zakponeck", "kid": 2087,
        "power": 843450000, "furnace_level": "FC10", "vip": 10,
        "avatar_url": "https://example.com/z.png",
        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
        "labyrinth": 1200, "heroes": HEROES_ZAK,
        "chief_gear": {"coat": {"level": 5, "tier": "Legendary"},
                       "helmet": {"level": 5, "tier": "Legendary"},
                       "gloves": {"level": 4, "tier": "Epic"}},
        "troops": {"infantry": {"tier": 10, "count": 50000},
                   "lancer": {"tier": 10, "count": 40000},
                   "marksman": {"tier": 10, "count": 30000}},
    }}

def bag_payload():
    return {"player": {
        "fid": 321676017, "nick_name": "Bagtur", "kid": 2087,
        "power": 900000000, "furnace_level": "FC10", "vip": 12,
        "avatar_url": "https://example.com/b.png",
        "alliance": {"abbr": "HTR", "name": "HUNTERS"},
        "labyrinth": 1785, "heroes": HEROES_BAG,
        "chief_gear": {"coat": {"level": 8, "tier": "Legendary"},
                       "helmet": {"level": 8, "tier": "Legendary"},
                       "gloves": {"level": 8, "tier": "Legendary"},
                       "boots": {"level": 8, "tier": "Legendary"}},
        "troops": {"infantry": {"tier": 10, "count": 80000},
                   "lancer": {"tier": 10, "count": 70000},
                   "marksman": {"tier": 10, "count": 60000}},
    }}

class Resp:
    def __init__(self): self.sent = None; self.deferred = False
    def is_done(self): return self.deferred
    async def defer(self, thinking=False): self.deferred = True
    async def send_message(self, embed=None, **kw): self.sent = embed
class Followup:
    def __init__(self): self.sent = None
    async def send(self, embed=None, **kw): self.sent = embed
class FakeInteraction:
    def __init__(self): self.response = Resp(); self.followup = Followup()

def fields_text(embed):
    return "\n".join(f"{f.name}: {f.value}" for f in embed.fields)

async def call_simular(cog, payloads, **kwargs):
    async def fake_get(path, params=None):
        if "343700878" in path: return payloads.get("zak", (200, zak_payload()))
        if "321676017" in path: return payloads.get("bag", (200, bag_payload()))
        return 404, None
    cog._get = fake_get
    inter = FakeInteraction()
    cmd = next(c for c in cog.get_app_commands() if c.name == "simular")
    await asyncio.wait_for(cmd.callback(cog, inter, **kwargs), timeout=10)
    sent = inter.followup.sent or inter.response.sent
    assert sent is not None, "NO REPLY from /simular — hang symptom"
    return sent

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert cmds == ["alianza", "arena", "comparar", "equipo", "estado", "find", "hive", "idioma",
                    "jugador", "leaderboard", "namewatch", "prep", "pulse", "restaurar",
                    "simular", "tka-oracle", "top", "top-hornos", "transfers"], cmds
    print("COMMANDS OK: 18 registered, /simular + /idioma present")
    sim = next(c for c in cog.get_app_commands() if c.name == "simular")
    params = [(p.name, str(p.type)) for p in sim.parameters]
    assert params[0][0] == "jugador1" and params[1][0] == "jugador2"
    assert params[2][0] == "modo" and params[3][0] == "tropas1" and params[4][0] == "tropas2", params
    assert [ch.value for ch in sim.parameters[2].choices] == ["jugador", "rally", "arena"]
    print("PARAMS OK: jugador1, jugador2, modo (jugador/rally/arena), tropas1, tropas2")

    assert _parse_tropas("120000") == 120000 and _parse_tropas("120.000") == 120000
    assert _parse_tropas(None) is None
    assert _troop_total(zak_payload()["player"]) == 120000
    assert _troop_total(bag_payload()["player"]) == 210000
    hs, _ = _hero_score(HEROES_BAG)
    assert 0.8 < hs <= 1.0, hs
    gs, _ = _chief_gear_score(bag_payload()["player"])
    assert gs is not None and 0 < gs <= 1.0
    assert _win_probability(0.5, 0.5) == 0.5
    assert _win_probability(1.0, 0.0) == 0.95
    assert _win_probability(0.0, 1.0) == 0.05
    assert _confidence(5) == "alta" and _confidence(3) == "media" and _confidence(1) == "baja"
    print("UNITS OK: tropas parse/total, hero/chief-gear scores, prob capped 5-95%, confidence")

    s_zak = _score_player(zak_payload()["player"], zak_payload(), "jugador", None)
    s_bag = _score_player(bag_payload()["player"], bag_payload(), "jugador", None)
    assert s_bag["total"] > s_zak["total"], (s_zak["total"], s_bag["total"])
    print(f"SCORE OK (jugador): Bagtur {s_bag['total']:.2f} > Zakponeck {s_zak['total']:.2f}")

    emb = await call_simular(cog, {}, jugador1="343700878", jugador2="321676017", modo="jugador")
    txt = fields_text(emb)
    assert "Bagtur" in emb.description and "ganaría" in emb.description, emb.description
    assert "ESTIMACIÓN" in emb.footer.text and "no es un resultado garantizado" in emb.footer.text, emb.footer.text
    assert "Oracle estima igual" in emb.footer.text
    assert "Poder" in txt and "Héroes" in txt and "peso" in txt, txt
    assert "puntaje" in txt
    print(f"SIMULAR JUGADOR OK: {emb.description.splitlines()[1]}")

    emb = await call_simular(cog, {}, jugador1="343700878", jugador2="321676017",
                             modo="rally", tropas1="120000", tropas2="80000")
    txt = fields_text(emb)
    assert "Rally contra rally" in emb.description, emb.description
    assert "120,000 tropas (indicadas por ti)" in txt, txt
    assert "ganaría" in emb.description
    print("SIMULAR RALLY OK: tropas indicadas usadas, Zakponeck 120k vs Bagtur 80k")
    emb = await call_simular(cog, {}, jugador1="343700878", jugador2="321676017", modo="rally")
    assert "Faltan las tropas" in emb.title, emb.title
    print("SIMULAR RALLY NO-TROOPS OK: Spanish error asking for tropas1/tropas2")

    emb = await call_simular(cog, {}, jugador1="343700878", jugador2="321676017", modo="arena")
    assert "Arena contra arena" in emb.description
    assert "Bagtur" in emb.description
    txt = fields_text(emb)
    assert "peso 70%" in txt, txt
    print("SIMULAR ARENA OK: heroes 70% weight, Bagtur wins on Lv.80 30* lineup")

    thin = {"player": {"fid": 1, "nick_name": "Nuevo", "kid": 2087,
                       "power": 100000000, "furnace_level": "FC5"}}
    emb = await call_simular(cog, {"zak": (200, thin)}, jugador1="343700878",
                             jugador2="321676017", modo="jugador")
    assert "baja" in emb.description, emb.description
    nuevo_field = next(f for f in emb.fields if f.name.startswith("Nuevo"))
    assert "Sin datos" in nuevo_field.value and "Gatot" not in nuevo_field.value, nuevo_field.value
    print("SIMULAR MISSING-DATA OK: confianza baja, 'Sin datos', no invented heroes")

    emb = await call_simular(cog, {}, jugador1="343700878", jugador2="343700878", modo="jugador")
    assert "mismo jugador" in emb.title, emb.title
    print("SIMULAR SAME-PLAYER OK: Spanish error")

    t0 = time.monotonic()
    emb = await call_simular(cog, {"zak": (503, None)}, jugador1="343700878",
                             jugador2="321676017", modo="jugador")
    assert "no responde" in (emb.title + emb.description)
    assert time.monotonic() - t0 < 5
    async def boom_get(path, params=None): raise RuntimeError("boom simulado")
    cog._get = boom_get
    t0 = time.monotonic()
    inter = FakeInteraction()
    cmd = next(c for c in cog.get_app_commands() if c.name == "simular")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador1="343700878",
                                        jugador2="321676017", modo="jugador"), timeout=10)
    sent = inter.followup.sent or inter.response.sent
    assert sent is not None and "No se pudo armar" in sent.title
    assert time.monotonic() - t0 < 5
    print("SIMULAR ERROR OK: 503 and unexpected exception reply fast with Spanish embed")

    async def slow_get(path, params=None):
        await asyncio.sleep(0.6)
        return (200, zak_payload()) if "343700878" in path else (200, bag_payload())
    cog._get = slow_get
    t0 = time.monotonic()
    inter = FakeInteraction()
    cmd = next(c for c in cog.get_app_commands() if c.name == "simular")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador1="343700878",
                                        jugador2="321676017", modo="jugador"), timeout=10)
    dt = time.monotonic() - t0
    sent = inter.followup.sent or inter.response.sent
    assert sent is not None and dt < 1.0, f"parallel too slow: {dt:.2f}s"
    print(f"PARALLEL OK: /simular with two 0.6s fetches took {dt:.2f}s")

    inter = FakeInteraction()
    cmd = next(c for c in cog.get_app_commands() if c.name == "tka-oracle")
    await cmd.callback(cog, inter)
    assert "/simular" in inter.response.sent.description
    print("HELP OK: /tka-oracle lists /simular")
    await cog.cog_unload()
    await bot.close()
    print("ALL SIMULAR TESTS PASSED")

asyncio.run(main())
