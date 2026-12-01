"""Test: esperas largas + aviso de reintento en /arena y /equipo
(1 dic 2026, deploy #8, a petición de Brandon: "con esperas más
largas ya podré ver el equipo?").

Mock only: no key, no real network to Whiteout Stats. Whiteout Stats
retiene la llamada con `wait` hasta que termina la búsqueda en vivo
(hasta 60 s); el timeout del módulo es 75 s, así que un wait=60 cabe.
El /arena ya reintentaba con wait=20; ahora es wait=60 y /equipo hace
lo mismo cuando la primera llamada no trae equipo de gobernador.
Cuando la API devuelve retry_after o la edad de los datos
(age_seconds/cached_at), el embed de "sin datos" lo dice; si no los
devuelve, no se inventa nada.

Checks:
1. /arena reintenta con wait=60 (1ª sin wait, 2ª con wait=60) y sale
   la imagen cuando el reintento trae héroes.
2. /equipo reintenta una vez con wait=60 cuando no hay equipo, y sale
   la imagen cuando el reintento trae piezas.
3. /equipo NO reintenta cuando la primera llamada ya trae equipo
   (1 llamada).
4. /arena sin datos MUESTRA "inténtalo de nuevo en 5 min" y
   "Datos de hace 2 h" cuando la API devuelve retry_after=300 y
   age_seconds=7200.
5. /arena sin datos NO inventa aviso de reintento cuando la API no
   devuelve retry_after ni edad.
6. Helpers: _fmt_seconds (45 s, 2 min, 1 h, 2 días), _retry_info_text
   con cached_at, y las claves nuevas en los 3 idiomas.
7. HTTP_TIMEOUT total es 75; MIN_INTERVAL (1.1) y CACHE_TTL (600)
   no cambiaron. /jugador sigue sin wait (su llamada queda como está).
"""
import asyncio, os, sys, tempfile
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import (
    TkaOracle, _fmt_seconds, _retry_info_text,
    HTTP_TIMEOUT, MIN_INTERVAL, CACHE_TTL,
)

HEROES = [
    {"name": n, "level": 80, "stars": 30, "skills": [5, 5, 5],
     "gear": {"weapon": 8, "helmet": 10, "gloves": 10, "chest": 10, "boots": 10}}
    for n in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")
]
GEAR = {"helmet": {"level": 6, "tier": "Legendary", "stars": 3},
        "chest": {"level": 6, "tier": "Legendary", "stars": 3}}

def player(fid, name, heroes=None, gear=None, extra=None):
    p = {"fid": fid, "nick_name": name, "kid": 2087, "power": 843450000,
         "furnace_level": "FC10", "vip": 10, "kills": 41670179,
         "avatar_url": "https://example.com/z.png", "x": 431, "y": 641,
         "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
         "labyrinth": 1200, "ranks": {"power_rank": 5}}
    if heroes is not None:
        p["heroes"] = heroes
    if gear is not None:
        p["chief_gear"] = gear
    if extra:
        p.update(extra)
    return {"player": p}

def resp(payload, **wrapper):
    d = dict(payload)
    d.update(wrapper)
    return d

calls = []
queues = {}

async def fake_get(path, params=None):
    calls.append((path, dict(params or {})))
    for fid, queue in queues.items():
        if str(fid) in path and queue:
            return queue.pop(0)
    return 404, None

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

async def call(cog, cmd_name, inter, **kw):
    cmd = next(c for c in cog.get_app_commands() if c.name == cmd_name)
    await asyncio.wait_for(cmd.callback(cog, inter, **kw), timeout=30)
    return inter.followup.sent or inter.response.sent

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")
    cog._get = fake_get

    # 1. /arena reintenta con wait=60 y sale la imagen.
    calls.clear()
    queues.clear()
    queues[100000001] = [
        (200, player(100000001, "Jugador")),
        (200, player(100000001, "Jugador", heroes=HEROES)),
    ]
    inter = FI()
    await call(cog, "arena", inter, jugador="100000001")
    assert len(calls) == 2, calls
    assert calls[0][1].get("wait") is None, calls
    assert calls[1][1].get("wait") == 60, calls
    assert len(inter.followup.files) == 1, inter.followup.files
    assert inter.followup.files[0][0].filename == "arena-100000001.png"
    print("ARENA WAIT=60 OK: 1ª sin wait, reintento con wait=60, imagen")

    # 2. /equipo reintenta una vez con wait=60 cuando no hay equipo.
    calls.clear()
    queues.clear()
    queues[100000002] = [
        (200, player(100000002, "Jugador")),
        (200, player(100000002, "Jugador", gear=GEAR)),
    ]
    inter = FI()
    await call(cog, "equipo", inter, jugador="100000002")
    assert len(calls) == 2, calls
    assert calls[0][1].get("wait") is None, calls
    assert calls[1][1].get("wait") == 60, calls
    assert len(inter.followup.files) == 1, inter.followup.files
    assert inter.followup.files[0][0].filename == "equipo-100000002.png"
    print("EQUIPO WAIT=60 OK: sin equipo -> reintento wait=60 -> imagen")

    # 3. /equipo NO reintenta cuando la primera llamada ya trae equipo.
    calls.clear()
    queues.clear()
    queues[100000003] = [(200, player(100000003, "Jugador", gear=GEAR))]
    inter = FI()
    await call(cog, "equipo", inter, jugador="100000003")
    assert len(calls) == 1, calls
    assert len(inter.followup.files) == 1, inter.followup.files
    print("EQUIPO SIN REINTENTO OK: equipo en la 1ª, 1 llamada")

    # 4. Sin datos: se muestra el aviso con retry_after y la edad.
    calls.clear()
    queues.clear()
    queues[100000004] = [
        (200, player(100000004, "Jugador")),
        (200, resp(player(100000004, "Jugador"),
                   retry_after=300, age_seconds=7200)),
    ]
    emb = await call(cog, "arena", FI(), jugador="100000004")
    desc = emb.description or ""
    assert "Sin datos de arena" in emb.title, emb.title
    assert "inténtalo de nuevo en 5 min" in desc, desc
    assert "Datos de hace 2 h" in desc, desc
    print("RETRY_AFTER OK: 'en 5 min' + 'Datos de hace 2 h' en el embed")

    # 5. Sin datos y sin retry_after ni edad: no se inventa aviso.
    calls.clear()
    queues.clear()
    queues[100000005] = [
        (200, player(100000005, "Jugador")),
        (200, player(100000005, "Jugador")),
    ]
    emb = await call(cog, "arena", FI(), jugador="100000005")
    desc = emb.description or ""
    assert "en un rato" in desc, desc  # texto base, no el aviso nuevo
    assert "Datos de hace" not in desc, desc
    assert "está escaneando" not in desc, desc
    print("SIN INVENTAR OK: sin retry_after ni edad, no hay aviso nuevo")

    # 6. Helpers y claves en los 3 idiomas.
    assert HTTP_TIMEOUT.total == 75, HTTP_TIMEOUT
    assert MIN_INTERVAL == 1.1 and CACHE_TTL == 600
    assert _fmt_seconds(45, "es") == "45 s"
    assert _fmt_seconds(90, "es") == "2 min"
    assert _fmt_seconds(3600, "en") == "1 h"
    assert _fmt_seconds(90000, "es") == "2 días"
    assert _fmt_seconds(None, "es") is None
    assert _fmt_seconds("xx", "es") is None
    assert _retry_info_text({}, "es") == ""
    assert _retry_info_text(None, "es") == ""
    assert _retry_info_text({"retry_after": 45}, "es") == (
        " Whiteout Stats está escaneando a este jugador:"
        " inténtalo de nuevo en 45 s.")
    ts = (datetime.now(timezone.utc) - timedelta(seconds=700)
          ).isoformat().replace("+00:00", "Z")
    assert "Datos de hace 12 min" in _retry_info_text({"cached_at": ts}, "es")
    assert "try again in 5 min" in _retry_info_text({"retry_after": 300}, "en")
    assert "spróbuj ponownie za 5 min" in _retry_info_text(
        {"retry_after": 300}, "pl")
    print("HELPERS OK: _fmt_seconds, _retry_info_text, 3 idiomas, 75 s")

    # 7. /jugador sigue sin wait (su llamada queda como está).
    calls.clear()
    queues.clear()
    queues[100000006] = [
        (200, player(100000006, "Jugador", heroes=HEROES, gear=GEAR)),
    ]
    emb = await call(cog, "jugador", FI(), jugador="100000006")
    assert emb is not None, emb
    assert all("wait" not in (p or {}) for _, p in calls), calls
    print("JUGADOR OK: sin wait en ninguna llamada")

    await cog.cog_unload()
    await bot.close()
    print("ALL ESPERA LARGA TESTS PASSED")

asyncio.run(main())
