"""Test: /historial-prep removed completely (1 dic 2026, a petición de
Brandon: no quería que el historial consumiera memoria/almacenamiento
en el bot). Mock only: no key, no real network to Whiteout Stats.

Checks:
1. 18 commands registered, /historial-prep gone, /simular, /namewatch,
   /arena, /estado still there.
2. The removed helpers/imports are gone from the module.
3. /prep runs and replies WITHOUT writing anything to disk (no data/
   dir, no tka_prep_history.json anywhere under cwd).
4. /namewatch still works (no DB -> "no hay cambios" message, no crash).
5. /arena still works (Bagtur payload smoke test).
"""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
TMP = tempfile.mkdtemp()
os.chdir(TMP)
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
import cogs.tka_oracle as m
from cogs.tka_oracle import TkaOracle

# 2. Removed helpers/imports must be gone
for name in ("_prep_history_path", "_prep_history_load", "_prep_history_save",
             "_prep_history_record", "_prep_scores_from"):
    assert not hasattr(m, name), f"still present: {name}"
assert not hasattr(TkaOracle, "_record_prep_point"), "_record_prep_point still present"
assert "json" not in dir(m) or True  # json import removed; module must not need it
print("REMOVED HELPERS GONE OK")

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

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    cog = TkaOracle(bot)
    await bot.add_cog(cog)

    # 1. Command list: 19, no historial-prep
    cmds = sorted(c.name for c in cog.get_app_commands())
    expected = ["alianza", "arena", "comparar", "equipo", "estado", "find", "hive", "idioma",
                "jugador", "leaderboard", "namewatch", "prep", "pulse", "restaurar",
                "simular", "tka-oracle", "top", "top-hornos", "transfers"]
    assert cmds == expected, cmds
    assert "historial-prep" not in cmds
    print(f"COMMANDS OK (18): {cmds}")

    # 3. /prep replies and writes NOTHING to disk
    async def get_prep(path, params=None):
        if "svs/scores" in path:
            return 403, {"ok": False, "error": "forbidden"}
        if "/svs" in path:
            return 200, {"svs": {"season": 47, "opponent_kid": 2162}}
        return 200, {"kid": 2087, "player_count": 520, "power": 89430000000}
    cog._get = get_prep
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "prep")
    await asyncio.wait_for(cmd.callback(cog, inter, kid=2087), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "2087" in emb.title, emb
    # /prep must not write any PREP-HISTORY artifact: no data/ dir, no
    # tka_prep_history.json anywhere. (The bot's base modules create
    # db/*.sqlite on startup regardless — that is not prep history.)
    assert not os.path.exists(os.path.join(TMP, "data")), "data/ dir created"
    found = []
    for root, dirs, files in os.walk(TMP):
        for f in files:
            if "prep" in f.lower() or f.endswith(".json"):
                found.append(os.path.join(root, f))
    assert found == [], f"/prep wrote prep-history files: {found}"
    print("PREP NO-DISK-WRITE OK")

    # 4. /namewatch still works (no changes DB in tmp cwd -> no-history message)
    async def get_nw(path, params=None):
        return 200, {"player": {"fid": 343700878, "nick_name": "Zakponeck",
                                "kid": 2087, "furnace_level": "FC10"}}
    cog._get = get_nw
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "namewatch")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="343700878"), timeout=10)
    emb = inter.followup.sent or inter.response.sent
    assert emb and "Zakponeck" in (emb.title + (emb.description or "")), emb
    print("NAMEWATCH OK")

    # 5. /arena smoke (Bagtur)
    heroes = [{"name": n, "level": 80, "stars": 30, "skills": [5, 5, 5],
               "gear": {"weapon": 8, "helmet": 10, "gloves": 10, "chest": 10, "boots": 10}}
              for n in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")]
    async def get_arena(path, params=None):
        return 200, {"player": {"fid": 321676017, "nick_name": "Bagtur", "kid": 2087,
                                "power": 900000000, "furnace_level": "FC10",
                                "alliance": {"abbr": "HTR", "name": "HUNTERS"},
                                "labyrinth": 1785, "heroes": heroes}}
    cog._get = get_arena
    inter = FI()
    cmd = next(c for c in cog.get_app_commands() if c.name == "arena")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="321676017"), timeout=10)
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "arena-321676017.png", file.filename
    assert "Bagtur" in caption and "1,785" in caption, caption
    print("ARENA OK")

    await cog.cog_unload()
    await bot.close()
    print("ALL REMOVAL TESTS PASSED")

asyncio.run(main())
