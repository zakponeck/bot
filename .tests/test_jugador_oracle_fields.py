"""Campos estilo Oracle en /jugador + reintento en vivo de /arena.

Mock, sin llave real y sin red. Jugadora de ejemplo: la amiga de Brandon
(FID 337309163, estado 2102, [LGD] Legends, poder 631.33M, FC9, kills
6,084,335, VIP 9, Labyrinth 1,455, Transfer Score 1,619,148, R3), con la
forma DOCUMENTADA de `ranks` en https://api.whiteoutstats.com/:
power/power_rank, kills/kills_rank, furnace_level/furnace_rank,
labyrinth/labyrinth_rank, migrant_score/migrant_rank y leaderboards.

Checks:
1. /jugador con ranks documentados: posiciones "#225 / #380 / #226",
   Laberinto "1,455 · #226", Transfer Score "1,619,148 · #237", cargo
   "R3" (rank_label), escudo "Con escudo" y otros rankings ("pet power:
   #41"). Nada inventado: cada valor viene del mock.
2. /jugador con ranks en forma vieja (solo power/kills/furnace con
   números pequeños): sigue mostrando "#5 / #12 / #3" y no aparecen
   Laberinto ni Transfer Score.
3. /jugador sin ranks ni héroes ni chief_gear (como la copia que
   Whiteout Stats guarda de 337309163: solo base): no aparecen los
   campos de ranks/labyrinth/transfer, no se inventa nada y la tarjeta
   sale igual (poder, horno, kills, VIP, alianza, coordenadas, FID).
4. Laberinto con valor pero sin rank: sale "1,455" sin "#".
5. Helpers: _rank_pos, _rank_field (prefiere *_rank; ignora un valor
   viejo que parezca un poder, no una posición), _player_office
   (rank_label > rank numérico > office > None).
6. Traducciones: las 4 claves nuevas existen en es/en/pl.
7. /arena: si la primera llamada no trae héroes, reintenta UNA vez con
   `wait=60` (búsqueda en vivo, como el "Refresh lineup" de Oracle);
   si el reintento trae héroes, la tarjeta sale; si tampoco, sigue el
   error "Sin datos de arena" sin inventar nada. Sin reintento cuando
   la primera llamada ya trae héroes.
"""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import (
    TkaOracle, _t, _rank_pos, _rank_field, _player_office,
)

class User:
    def __init__(self, uid): self.id = uid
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
    def __init__(self, uid=111):
        self.response=Resp(); self.followup=Followup(); self.user=User(uid)

def fields(emb):
    return {f.name: f.value for f in emb.fields}

def rem_player():
    # Forma documentada de ranks (api.whiteoutstats.com, sección `ranks`).
    return {"player": {
        "fid": 337309163, "nick_name": "Rεʍ", "kid": 2102,
        "power": 631330000, "furnace_level": "FC9", "kills": 6084335,
        "vip": 9, "x": 798, "y": 453,
        "shield_endtime": "2999-01-01T00:00:00Z",
        "alliance": {"abbr": "LGD", "name": "Legends", "rank": 3,
                     "rank_label": "R3"},
        "heroes": [],
        "ranks": {
            "power": 631330000, "power_rank": 225,
            "kills": 6084335, "kills_rank": 380,
            "furnace_level": 79, "furnace_rank": 226,
            "labyrinth": 1455, "labyrinth_rank": 226,
            "migrant_score": 1619148, "migrant_rank": 237,
            "leaderboards": [
                {"name": "pet_power", "value": 12345, "state_rank": 41},
                {"name": "hero_total", "value": 999, "state_rank": None},
            ],
        },
    }}

def legacy_player():
    return {"player": {
        "fid": 343700878, "nick_name": "Zakponeck", "kid": 2087,
        "power": 843450000, "furnace_level": "FC10", "kills": 41670179,
        "vip": 10, "x": 431, "y": 641,
        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
        "heroes": [],
        "ranks": {"power": 5, "kills": 12, "furnace": 3},
    }}

def base_only_player():
    # Solo base, como la copia guardada de 337309163 en Whiteout Stats.
    return {"player": {
        "fid": 337309163, "nick_name": "Rεʍ", "kid": 2102,
        "power": 631330000, "furnace_level": "FC9", "kills": 6084335,
        "vip": 9, "x": 798, "y": 453,
        "alliance": {"abbr": "LGD", "name": "Legends"},
        "heroes": [],
    }}

def heroes_payload(fid="337309163"):
    heroes = [{"name": n, "level": 80, "stars": 30, "skills": [5, 5, 5],
               "gear": {"weapon": 8, "helmet": 10, "gloves": 10,
                        "chest": 10, "boots": 10}}
              for n in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")]
    return {"player": {
        "fid": int(fid), "nick_name": "Rεʍ", "kid": 2102,
        "power": 631330000, "furnace_level": "FC9",
        "alliance": {"abbr": "LGD", "name": "Legends"},
        "labyrinth": 1455, "heroes": heroes}}

async def call(cog, cmd_name, inter, **kw):
    cmd = next(c for c in cog.get_app_commands() if c.name == cmd_name)
    await asyncio.wait_for(cmd.callback(cog, inter, **kw), timeout=10)
    return inter.followup.sent or inter.response.sent

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot)); cog = bot.get_cog("TkaOracle")

    # 5. Helpers.
    assert _rank_pos(225) == "#225" and _rank_pos("37") == "#37"
    assert _rank_pos(None) is None and _rank_pos("FC10") is None
    assert _rank_field({"power_rank": 225, "power": 631330000},
                       "power_rank", "power") == "#225"
    assert _rank_field({"power": 5}, "power_rank", "power") == "#5"
    # Un valor viejo que parece un poder, no una posición: no se usa.
    assert _rank_field({"power": 631330000}, "power_rank", "power") == "—"
    assert _rank_field({}, "power_rank", "power") == "—"
    assert _player_office({"alliance": {"rank_label": "R3", "rank": 3}}) == "R3"
    assert _player_office({"alliance": {"rank": 4}}) == "R4"
    assert _player_office({"alliance": {"rank": "R5"}}) == "R5"
    assert _player_office({"office": "R4"}) == "R4"
    assert _player_office({"alliance": {"abbr": "TKA"}}) is None
    print("HELPERS OK: _rank_pos/_rank_field/_player_office")

    # 6. Traducciones en los 3 idiomas.
    for key in ("f_office", "f_transfer", "f_shield", "f_other_ranks"):
        assert _t("es", key) != key and _t("en", key) != key and _t("pl", key) != key, key
    assert _t("en", "f_transfer") == "✈️ Transfer Score"
    assert _t("pl", "f_transfer") == "✈️ Wynik transferu"
    assert _t("en", "f_office") == "👑 Alliance role"
    print("I18N OK: 4 claves nuevas en es/en/pl")

    # 1. /jugador con ranks documentados (Rem).
    async def get_rem(path, params=None):
        return 200, rem_player()
    cog._get = get_rem
    emb = await call(cog, "jugador", FI(), jugador="337309163")
    f = fields(emb)
    assert f["🏆 Rank poder (estado)"] == "#225", f
    assert f["🏆 Rank kills (estado)"] == "#380", f
    assert f["🏆 Rank horno (estado)"] == "#226", f
    assert f["🌀 Laberinto"] == "1,455 · #226", f
    assert f["✈️ Transfer Score"] == "1,619,148 · #237", f
    assert f["👑 Cargo en la alianza"] == "R3", f
    assert "Con escudo" in f["🛡️ Escudo"], f
    assert f["📊 Otros rankings"] == "pet power: #41", f
    assert "631.33M" in f["⚡ Poder"] and f["🆔 FID"] == "`337309163`", f
    assert "Rεʍ" in emb.title and "2102" in emb.title, emb.title
    print("JUGADOR DOC OK: ranks #225/#380/#226, Laberinto 1,455 · #226, "
          "Transfer 1,619,148 · #237, cargo R3, escudo, otros rankings")

    # /jugador en inglés y polaco: mismos valores, etiquetas traducidas.
    cog._user_lang[111] = "en"
    emb = await call(cog, "jugador", FI(111), jugador="337309163")
    f = fields(emb)
    assert f["🏆 Power rank (state)"] == "#225" and f["🌀 Labyrinth"] == "1,455 · #226", f
    assert f["✈️ Transfer Score"] == "1,619,148 · #237" and f["👑 Alliance role"] == "R3", f
    assert "Shielded" in f["🛡️ Shield"], f
    cog._user_lang[111] = "pl"
    emb = await call(cog, "jugador", FI(111), jugador="337309163")
    f = fields(emb)
    assert f["🏆 Ranking mocy (stan)"] == "#225" and f["🌀 Labirynt"] == "1,455 · #226", f
    assert f["✈️ Wynik transferu"] == "1,619,148 · #237", f
    assert f["👑 Rola w sojuszu"] == "R3" and "Tarcza" in f["🛡️ Tarcza"], f
    cog._user_lang.pop(111, None)
    print("JUGADOR EN/PL OK: etiquetas traducidas, valores iguales")

    # 2. Ranks en forma vieja: posiciones pequeñas, sin laberinto/transfer.
    async def get_legacy(path, params=None):
        return 200, legacy_player()
    cog._get = get_legacy
    emb = await call(cog, "jugador", FI(), jugador="343700878")
    f = fields(emb)
    assert f["🏆 Rank poder (estado)"] == "#5", f
    assert f["🏆 Rank kills (estado)"] == "#12", f
    assert f["🏆 Rank horno (estado)"] == "#3", f
    assert "🌀 Laberinto" not in f and "✈️ Transfer Score" not in f, f
    assert "👑 Cargo en la alianza" not in f and "🛡️ Escudo" not in f, f
    print("JUGADOR LEGACY OK: #5/#12/#3, sin laberinto/transfer/cargo/escudo")

    # 3. Solo base: no se inventa nada.
    async def get_base(path, params=None):
        return 200, base_only_player()
    cog._get = get_base
    emb = await call(cog, "jugador", FI(), jugador="337309163")
    f = fields(emb)
    assert "🏆 Rank poder (estado)" not in f and "🌀 Laberinto" not in f, f
    assert "✈️ Transfer Score" not in f and "📊 Otros rankings" not in f, f
    assert f["⚡ Poder"] == "631.33M" and f["🆔 FID"] == "`337309163`", f
    print("JUGADOR BASE OK: sin ranks no hay campos inventados")

    # 4. Laberinto con valor pero sin rank.
    async def get_lab(path, params=None):
        p = rem_player()
        p["player"]["ranks"] = {"labyrinth": 1455}
        return 200, p
    cog._get = get_lab
    emb = await call(cog, "jugador", FI(), jugador="337309163")
    f = fields(emb)
    assert f["🌀 Laberinto"] == "1,455", f
    assert "🏆 Rank poder (estado)" in f and f["🏆 Rank poder (estado)"] == "—", f
    print("JUGADOR LAB-SIN-RANK OK: '1,455' sin '#', ranks vacíos en '—'")

    # 7. /arena: reintento con wait=60 cuando no hay héroes.
    calls = []
    async def get_arena_retry(path, params=None):
        calls.append(dict(params or {}))
        if params and params.get("wait"):
            return 200, heroes_payload()
        return 200, {"player": {"fid": 337309163, "nick_name": "Rεʍ",
                                "kid": 2102, "power": 631330000,
                                "furnace_level": "FC9",
                                "alliance": {"abbr": "LGD", "name": "Legends"},
                                "heroes": []}}
    cog._get = get_arena_retry
    inter = FI()
    await call(cog, "arena", inter, jugador="337309163")
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "arena-337309163.png", file.filename
    assert "Rεʍ" in caption and "1,455" in caption, caption
    assert file.fp.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(calls) == 2 and calls[0].get("wait") is None, calls
    assert calls[1].get("wait") == 60 and calls[1].get("include") == "base,heroes", calls
    print("ARENA WAIT OK: 1ª llamada sin héroes -> reintento wait=60 -> imagen")

    # 7b. /arena: sin héroes ni con wait -> mismo error, sin inventar.
    async def get_arena_empty(path, params=None):
        return 200, {"player": {"fid": 337309163, "nick_name": "Rεʍ",
                                "kid": 2102, "heroes": []}}
    cog._get = get_arena_empty
    emb = await call(cog, "arena", FI(), jugador="337309163")
    assert emb and "Sin datos de arena" in emb.title, emb
    print("ARENA VACIO OK: sin héroes ni con wait -> 'Sin datos de arena'")

    # 7c. /arena: héroes en la 1ª llamada -> sin reintento.
    calls.clear()
    async def get_arena_direct(path, params=None):
        calls.append(dict(params or {}))
        return 200, heroes_payload()
    cog._get = get_arena_direct
    inter = FI()
    await call(cog, "arena", inter, jugador="337309163")
    assert len(inter.followup.files) == 1, inter.followup.files
    assert inter.followup.files[0][0].filename == "arena-337309163.png"
    assert len(calls) == 1, calls
    print("ARENA DIRECTO OK: héroes en la 1ª llamada, sin reintento")

    await cog.cog_unload(); await bot.close()
    print("ALL JUGADOR ORACLE FIELDS TESTS PASSED")

asyncio.run(main())
