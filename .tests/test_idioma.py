"""Test: /idioma — idioma por usuario para las tarjetas de TKA Oracle
(1 dic 2026, a petición de Brandon: "que la gente que lo use también
pueda cambiar el idioma", como /mi-idioma de VoxBot).

Mock only: no key, no real network to Whiteout Stats. Sample player:
Zakponeck (FID 343700878, power ~843M, FC10) vs Bagtur (FID 321676017,
Labyrinth 1785, 5 heroes Lv.80 30*).

Checks:
1. 15 commands registered, /idioma presente con 3 opciones (es/en/pl).
2. Por defecto (sin /idioma): /jugador en español.
3. /idioma polaco -> la respuesta sale en polaco, se guarda en memoria
   y en la DB (tabla tka_user_lang de db/users.sqlite) y /jugador sale
   en polaco (Moc, Piec, Ekwipunek gubernatora). /idioma inglés ->
   English. /idioma español -> vuelve el español.
4. Idioma desconocido ("xx") -> error en español y no cambia nada.
5. El idioma es por usuario: otro usuario sin /idioma sigue en español.
6. /arena, /estado, /alianza, /simular y /namewatch también se traducen
   (títulos, campos, errores y pies) en inglés y polaco.
7. _t() cae al español si falta la clave o el idioma.
8. Persistencia: una instancia nueva del cog sobre la misma DB lee el
   idioma guardado; sin DB, el usuario desconocido sigue en español.
"""
import asyncio, os, sqlite3, sys, tempfile
from contextlib import closing
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import TkaOracle, _t

HEROES_BAG = [
    {"name": n, "level": 80, "stars": 30, "skills": [5, 5, 5],
     "gear": {"weapon": 8, "helmet": 10, "gloves": 10, "chest": 10, "boots": 10}}
    for n in ("Gatot", "Sonya", "Flint", "Hendrik", "Molly")
]

def zak_payload():
    return {"player": {
        "fid": 343700878, "nick_name": "Zakponeck", "kid": 2087,
        "power": 843450000, "furnace_level": "FC10", "vip": 10, "kills": 41670179,
        "avatar_url": "https://example.com/z.png", "x": 431, "y": 641,
        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
        "labyrinth": 1200, "heroes": HEROES_BAG[:3],
        "chief_gear": {"helmet": {"level": 6, "tier": "Legendary", "stars": 3},
                       "chest": {"level": 6, "tier": "Legendary", "stars": 3}},
        "troops": {"infantry": {"tier": 10, "fire_crystal": 10}},
        "ranks": {"power": 5, "kills": 12, "furnace": 3},
    }}

def bag_payload():
    return {"player": {
        "fid": 321676017, "nick_name": "Bagtur", "kid": 2087,
        "power": 900000000, "furnace_level": "FC10", "vip": 12,
        "avatar_url": "https://example.com/b.png", "x": 100, "y": 200,
        "alliance": {"abbr": "HTR", "name": "HUNTERS"},
        "labyrinth": 1785, "heroes": HEROES_BAG,
        "chief_gear": {"helmet": {"level": 8, "tier": "Legendary", "stars": 3}},
        "troops": {"infantry": {"tier": 10, "fire_crystal": 10}},
    }}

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
        # /jugador ahora manda la imagen de equipo como follow-up
        # (file=...): no debe borrar el embed ya guardado.
        if embed is not None: self.sent=embed
        if file is not None: self.files.append((file, content))
class FI:
    def __init__(self, uid=111):
        self.response = Resp(); self.followup = Followup(); self.user = User(uid)

def fields_text(emb):
    return "\n".join(f"{f.name}: {f.value}" for f in emb.fields)

async def call(cog, cmd_name, inter, **kw):
    cmd = next(c for c in cog.get_app_commands() if c.name == cmd_name)
    await asyncio.wait_for(cmd.callback(cog, inter, **kw), timeout=10)
    return inter.followup.sent or inter.response.sent

async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")

    # 1. 19 comandos, /idioma con 3 opciones
    cmds = sorted(c.name for c in cog.get_app_commands())
    assert cmds == ["alianza", "arena", "comparar", "equipo", "estado", "find", "hive", "idioma",
                    "jugador", "leaderboard", "namewatch", "prep", "pulse", "restaurar",
                    "simular", "tka-oracle", "top", "top-hornos", "transfers"], cmds
    idioma = next(c for c in cog.get_app_commands() if c.name == "idioma")
    assert [ch.value for ch in idioma.parameters[0].choices] == ["es", "en", "pl"]
    assert [ch.name for ch in idioma.parameters[0].choices] == ["español", "English", "polski"]
    print("COMMANDS OK (18): /idioma es/en/pl")

    async def get_player(path, params=None):
        if "343700878" in path: return 200, zak_payload()
        if "321676017" in path: return 200, bag_payload()
        return 404, None
    cog._get = get_player

    # 2. Por defecto: español
    emb = await call(cog, "jugador", FI(111), jugador="343700878")
    txt = fields_text(emb)
    assert "Poder" in txt and "Horno" in txt and "Equipo de gobernador" in txt, txt
    assert "1 h de retraso" in emb.footer.text and "Casco Legendario T6 3★" in txt, txt
    print("DEFAULT ES OK: /jugador en español, equipo de gobernador traducible")

    # 3. /idioma polaco -> polaco, solo en memoria
    inter = FI(111)
    emb = await call(cog, "idioma", inter, idioma="pl")
    assert inter.response.ephemeral is True
    assert "Język zmieniony" in emb.title and "polski" in (emb.description or ""), emb.title
    assert cog._user_lang.get(111) == "pl" and isinstance(cog._user_lang, dict)
    emb = await call(cog, "jugador", FI(111), jugador="343700878")
    txt = fields_text(emb)
    assert "Moc" in txt and "Piec" in txt and "Ekwipunek gubernatora" in txt, txt
    assert "Czapka Legendarny T6 3★" in txt, txt
    assert "Dane Whiteout Stats" in emb.footer.text
    assert "Poder" not in txt, txt
    print("POLACO OK: /jugador en polaco (Moc, Piec, Czapka Legendarny)")

    # /arena en polaco: imagen con pie en polaco (Skład Areny, Labirynt)
    inter = FI(111)
    await call(cog, "arena", inter, jugador="321676017")
    assert len(inter.followup.files) == 1, inter.followup.files
    file, caption = inter.followup.files[0]
    assert file.filename == "arena-321676017.png", file.filename
    assert "Skład Areny" in caption and "Labirynt" in caption, caption
    print("ARENA PL OK: pie en polaco (Skład Areny, Labirynt)")

    # /simular en inglés (tras cambiar a en): "would win", "ESTIMATE"
    inter = FI(111)
    emb = await call(cog, "idioma", inter, idioma="en")
    assert "Language changed" in emb.title
    assert cog._user_lang.get(111) == "en"
    emb = await call(cog, "simular", FI(111), jugador1="343700878",
                     jugador2="321676017", modo="jugador")
    assert "would win" in emb.description and "Simulator" in emb.title, emb.description
    assert "ESTIMATE" in emb.footer.text
    txt = fields_text(emb)
    assert "Power" in txt and "Governor gear" in txt and "score" in txt, txt
    print("INGLÉS OK: /simular 'would win', footer ESTIMATE, Governor gear")

    # /estado en inglés, /alianza en polaco, /namewatch en inglés
    async def get_state(path, params=None):
        if "/states/2087/ranks" in path:
            return 200, {"ranks": [{"abbr": "TKA", "score": 70000000000}]}
        if "/states/2087" in path:
            return 200, {"state": {"kid": 2087, "player_count": 520,
                                   "alliance_count": 40, "power": 89430000000,
                                   "kills": 4360000000, "avg_power": 170000000,
                                   "age_days": 365},
                         "boards": {"alliance_power": {"entries": [
                             {"abbr": "TKA", "score": 70000000000}]},
                                    "personal_power": {"entries": [
                             {"nick_name": "Zakponeck", "score": 843450000}]}}}
        if "/alliances/2087/TKA" in path:
            return 200, {"info": {"abbr": "TKA", "name": "TheKingsAssemble",
                                  "power": 70870000000, "count": 100,
                                  "power_rank": 1, "leader_name": "Zakponeck"},
                         "roster": [{"nick_name": "Zakponeck", "power": 843450000,
                                     "furnace_level": "FC10"}]}
        return await get_player(path, params)
    cog._get = get_state
    emb = await call(cog, "estado", FI(111), kid=2087)
    txt = fields_text(emb)
    assert "Players" in txt and "Total power" in txt and "State age" in txt, txt
    assert "State 2087" in emb.title
    print("ESTADO EN OK: Players, Total power, State age")
    inter = FI(111)
    await call(cog, "idioma", inter, idioma="pl")
    emb = await call(cog, "alianza", FI(111), estado=2087, tag="TKA")
    txt = fields_text(emb)
    assert "Całkowita moc" in txt and "Członkowie" in txt and "Lider" in txt, txt
    print("ALIANZA PL OK: Całkowita moc, Członkowie, Lider")
    cog._get = get_player
    emb = await call(cog, "namewatch", FI(111), jugador="343700878")
    txt = fields_text(emb)
    assert "Obecna nazwa" in txt and "Nie zapisano" in txt, txt
    print("NAMEWATCH PL OK: Obecna nazwa, 'Nie zapisano...'")

    # /tka-oracle en polaco muestra el idioma actual
    emb = await call(cog, "tka-oracle", FI(111))
    assert "polski" in emb.description and "/idioma" in emb.description, emb.description
    print("HELP PL OK: lista /idioma y 'Twój język: polski'")

    # 4. Idioma desconocido -> error en español, sin cambiar nada
    inter = FI(111)
    emb = await call(cog, "idioma", inter, idioma="xx")
    assert "Idioma no válido" in emb.title, emb.title
    assert cog._user_lang.get(111) == "pl"
    print("IDIOMA DESCONOCIDO OK: error en español, sigue en polaco")

    # 5. Por usuario: otro usuario sin /idioma sigue en español
    emb = await call(cog, "jugador", FI(222), jugador="343700878")
    txt = fields_text(emb)
    assert "Poder" in txt and "Moc" not in txt, txt
    print("POR USUARIO OK: usuario 222 en español mientras 111 está en polaco")

    # 6. /idioma español -> vuelve el español
    inter = FI(111)
    emb = await call(cog, "idioma", inter, idioma="es")
    assert "Idioma cambiado" in emb.title
    emb = await call(cog, "jugador", FI(111), jugador="343700878")
    assert "Poder" in fields_text(emb)
    print("VUELTA A ES OK")

    # 7. Fallback de _t(): idioma/clave que no existe -> español
    assert _t("xx", "f_power") == "⚡ Poder"
    assert _t("en", "clave_que_no_existe") == "clave_que_no_existe"
    assert _t("pl", "err_not_found_t") == "Nie znaleziono"
    print("FALLBACK OK: _t cae al español")

    # 8. Errores también se traducen: /jugador con FID inexistente (404)
    async def get_404(path, params=None): return 404, None
    cog._get = get_404
    inter = FI(111)
    await call(cog, "idioma", inter, idioma="en")
    emb = await call(cog, "jugador", FI(111), jugador="999999999")
    assert emb.title.startswith("TKA BOT — Not found"), emb.title
    assert "No data for player" in (emb.description or ""), emb.description
    print("ERROR 404 EN OK: 'Not found' + 'No data for player'")

    # 9. Persistencia: el idioma quedó en la DB (usuario 111 en "en"
    # tras la sección 8) y una instancia nueva del cog lo lee.
    with closing(sqlite3.connect("db/users.sqlite")) as conn:
        row = conn.execute(
            "SELECT lang FROM tka_user_lang WHERE user_id = 111").fetchone()
    assert row and row[0] == "en", row
    bot2 = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot2.add_cog(TkaOracle(bot2))
    cog2 = bot2.get_cog("TkaOracle")
    assert cog2._lang(FI(111)) == "en", cog2._user_lang
    assert cog2._lang(FI(222)) == "es"
    cog2._get = get_player
    emb = await call(cog2, "jugador", FI(111), jugador="343700878")
    assert "Power" in fields_text(emb), fields_text(emb)
    await cog2.cog_unload()
    await bot2.close()
    print("PERSISTENCIA OK: tka_user_lang en DB, nueva instancia lee 'en', 222 en es")

    # 10. Sin DB: usuario desconocido -> español por defecto.
    os.remove("db/users.sqlite")
    bot3 = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot3.add_cog(TkaOracle(bot3))
    cog3 = bot3.get_cog("TkaOracle")
    assert cog3._lang(FI(111)) == "es"
    await cog3.cog_unload()
    await bot3.close()
    print("SIN DB OK: por defecto español")

    await cog.cog_unload()
    await bot.close()
    print("ALL IDIOMA TESTS PASSED")

asyncio.run(main())
