"""Smoke regression: /arena and /estado still work after /simular was added."""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import TkaOracle

class Resp:
    def __init__(self): self.sent=None; self.deferred=False
    def is_done(self): return self.deferred
    async def defer(self, thinking=False): self.deferred=True
    async def send_message(self, embed=None, **kw): self.sent=embed
class Followup:
    def __init__(self): self.sent=None; self.files=[]
    async def send(self, embed=None, file=None, content=None, **kw):
        if embed is not None: self.sent=embed
        if file is not None: self.files.append((file, content))
class FI:
    def __init__(self): self.response=Resp(); self.followup=Followup()

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot)); cog = bot.get_cog("TkaOracle")
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert len(cmds)==19 and "simular" in cmds and "arena" in cmds and "estado" in cmds and "namewatch" in cmds and "idioma" in cmds, cmds
    # /arena Bagtur payload (dict-gear shape)
    heroes=[{"name":n,"level":80,"stars":30,"skills":[5,5,5],
             "gear":{"weapon":8,"helmet":10,"gloves":10,"chest":10,"boots":10}}
            for n in ("Gatot","Sonya","Flint","Hendrik","Molly")]
    async def get_arena(path, params=None):
        return 200, {"player":{"fid":321676017,"nick_name":"Bagtur","kid":2087,
            "power":900000000,"furnace_level":"FC10","alliance":{"abbr":"HTR","name":"HUNTERS"},
            "labyrinth":1785,"heroes":heroes}}
    cog._get=get_arena
    inter=FI(); cmd=next(c for c in cog.get_app_commands() if c.name=="arena")
    await asyncio.wait_for(cmd.callback(cog, inter, jugador="321676017"), timeout=10)
    assert len(inter.followup.files)==1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename=="arena-321676017.png", file.filename
    assert "Bagtur" in caption and "1,785" in caption, caption
    print("REGRESSION ARENA OK")
    # /estado: summary + ranks in parallel (mock)
    async def get_estado(path, params=None):
        if "ranks" in path: return 200, {"ranks":[{"nick_name":"Lord Stachu","score":1040000000}]}
        return 200, {"kid":2087,"player_count":520,"alliance_count":22,"power":89430000000,
                     "kills":9320000000,"avg_power":170000000,"age_days":400}
    cog._get=get_estado
    inter=FI(); cmd=next(c for c in cog.get_app_commands() if c.name=="estado")
    await asyncio.wait_for(cmd.callback(cog, inter, kid=2087), timeout=10)
    emb=inter.followup.sent or inter.response.sent
    assert emb and "2087" in emb.title, emb
    txt="".join(f.name+f.value for f in emb.fields)
    assert "Lord Stachu" in txt and "?" not in txt, txt
    print("REGRESSION ESTADO OK")
    await cog.cog_unload(); await bot.close()
    print("REGRESSION SMOKE PASSED")
asyncio.run(main())
