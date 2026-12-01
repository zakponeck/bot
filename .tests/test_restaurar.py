"""Restaurar respaldo (/restaurar): el botón de restaurar del bot.

Un despliegue en Render borra db/*.sqlite y el menú Backup System del
bot base no tiene restaurar: su README dice "extrae el ZIP, reemplaza
db/ y reinicia". /restaurar hace eso desde Discord (módulo aparte, sin
tocar el código base): valida el ZIP, lee del respaldo alianzas /
miembros / si trae la llave, reemplaza db/*.sqlite y reinicia el
proceso (os.execl, como el botón Restart). La llave vuelve sola porque
vive en settings.sqlite dentro del respaldo.

Checks:
1. _restore_inspect: ZIP bueno -> resumen correcto (alianzas, miembros,
   llave presente, fecha del README); rechaza no-ZIP, >10 MB, cifrado,
   rutas raras, faltantes, README ajeno y sqlite corrupto.
2. /restaurar con base vacía: reemplaza los archivos, escribe el
   restart_marker y llama a restart_process (sin reiniciar de verdad).
3. /restaurar con base vacía y tabla de admins vacía: el dueño del bot
   puede restaurar (tras un despliegue is_admin dice que no a todos).
4. /restaurar con base poblada: se niega sin confirmar y restaura con
   confirmar=True.
5. /restaurar: no-admin -> denegado; en servidor (no DM) -> denegado.
6. _restore_apply: si falla a mitad del reemplazo, vuelve a poner lo
   que había (rollback) y no reinicia.
"""
import asyncio, io, os, shutil, sqlite3, sys, tempfile, zipfile
sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
import cogs.tka_oracle as mod
from cogs.tka_oracle import (
    TkaOracle, _restore_inspect, _restore_apply, _restore_write_marker,
)
from cogs.permission_handler import PermissionManager


class User:
    def __init__(self, uid): self.id = uid
class Resp:
    def __init__(self): self.sent = None; self.deferred = False
    def is_done(self): return self.deferred
    async def defer(self, thinking=False): self.deferred = True
    async def send_message(self, embed=None, **kw): self.sent = embed
class Msg:
    def __init__(self): self.id = 4242; self.embed = None
    async def edit(self, embed=None, **kw): self.embed = embed
class Followup:
    def __init__(self): self.sent = None; self.msg = Msg()
    async def send(self, embed=None, file=None, content=None, **kw):
        if embed is not None: self.sent = embed
        return self.msg
class FI:
    def __init__(self, uid=111, guild=None, channel_id=777):
        self.response = Resp(); self.followup = Followup(); self.user = User(uid)
        self.guild = guild; self.channel_id = channel_id
class Attach:
    def __init__(self, data, filename="manual_20261201_195734.zip"):
        self._data = data; self.filename = filename; self.size = len(data)
    async def read(self): return self._data


ALLIANCES = [(1, "[TKA] TheKingsAssemble", 1325826176991887500, 2087),
             (2, "[ZUO]", 1325826176991887500, 2087)]
USERS = [(343700878, "Zakponeck", 2087, "1", 843477038),
         (337309163, "Rem", 2102, "2", 631330000),
         (321676017, "Bagtur", 2087, "1", 500000000)]


def make_db(dirpath, alliances, users, api_key=True, admins=()):
    os.makedirs(dirpath, exist_ok=True)
    with sqlite3.connect(os.path.join(dirpath, "alliance.sqlite")) as c:
        c.execute("CREATE TABLE alliance_list (alliance_id INTEGER PRIMARY KEY, name TEXT, discord_server_id INTEGER, kid INTEGER)")
        c.execute("CREATE TABLE alliancesettings (alliance_id INTEGER PRIMARY KEY, channel_id INTEGER, interval INTEGER)")
        c.executemany("INSERT INTO alliance_list VALUES (?,?,?,?)", alliances)
        c.commit()
    with sqlite3.connect(os.path.join(dirpath, "users.sqlite")) as c:
        c.execute("CREATE TABLE users (fid INTEGER PRIMARY KEY, nickname TEXT, furnace_lv INTEGER DEFAULT 0, kid INTEGER, stove_lv_content TEXT, alliance TEXT, power INTEGER)")
        c.executemany("INSERT INTO users (fid, nickname, kid, alliance, power) VALUES (?,?,?,?,?)", users)
        c.commit()
    with sqlite3.connect(os.path.join(dirpath, "settings.sqlite")) as c:
        c.execute("CREATE TABLE bot_global_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT)")
        if api_key:
            c.execute("INSERT INTO bot_global_settings VALUES ('api_sync_key', 'wos_TESTKEY')")
        c.execute("CREATE TABLE restart_marker (id INTEGER PRIMARY KEY CHECK (id = 1), channel_id INTEGER, message_id INTEGER, initiated_at REAL)")
        c.execute("CREATE TABLE admin (id INTEGER PRIMARY KEY, is_initial INTEGER, is_owner INTEGER)")
        c.executemany("INSERT INTO admin VALUES (?,?,?)", admins)
        c.commit()


def make_backup_zip(alliances=ALLIANCES, users=USERS, api_key=True,
                    readme=True, skip=(), corrupt=False, encrypted=False):
    src = tempfile.mkdtemp()
    make_db(src, alliances, users, api_key)
    if corrupt:
        open(os.path.join(src, "users.sqlite"), "wb").write(b"not a database at all")
    buf = io.BytesIO()
    if encrypted:
        import pyzipper
        with pyzipper.AESZipFile(buf, "w", compression=pyzipper.ZIP_LZMA,
                                 encryption=pyzipper.WZ_AES) as zf:
            zf.setpassword(b"secreto")
            for name in ("alliance.sqlite", "users.sqlite", "settings.sqlite"):
                zf.write(os.path.join(src, name), name)
            zf.writestr("README.txt", "Discord Backup\nCreated: 2026-12-01 13:50:08\n")
    else:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in ("alliance.sqlite", "users.sqlite", "settings.sqlite"):
                if name in skip:
                    continue
                zf.write(os.path.join(src, name), name)
            if readme:
                zf.writestr("README.txt",
                            "Discord Backup\n" + "━" * 10 + "\nCreated: 2026-12-01 13:50:08\n"
                            "User ID: 829335153574019072\nType: Manual\n"
                            "Contains: All SQLite database files\n")
            else:
                zf.writestr("README.txt", "otra cosa\n")
    shutil.rmtree(src, ignore_errors=True)
    return buf.getvalue()


def reset_live(alliances=(), users=(), api_key=False, admins=()):
    shutil.rmtree("db", ignore_errors=True)
    make_db("db", alliances, users, api_key, admins)
    PermissionManager._admin_cache = None


async def call_restaurar(cog, inter, archivo, confirmar=False):
    cmd = next(c for c in cog.get_app_commands() if c.name == "restaurar")
    await asyncio.wait_for(
        cmd.callback(cog, inter, archivo, confirmar), timeout=15)
    return inter.followup.msg.embed or inter.followup.sent or inter.response.sent


async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")
    restarts = []
    real_restart = mod.restart_process
    mod.restart_process = lambda *a, **k: restarts.append(True)
    try:
        # 1. ZIP bueno -> resumen correcto.
        data = make_backup_zip()
        info, err = _restore_inspect(data)
        assert err is None, err
        assert info["summary"]["alliances"] == 2, info["summary"]
        assert info["summary"]["members"] == 3, info["summary"]
        assert info["summary"]["has_api_key"] is True
        assert info["created"] == "2026-12-01 13:50", info["created"]
        assert "[TKA] TheKingsAssemble" in info["summary"]["alliance_names"]
        assert sorted(info["files"]) == ["alliance.sqlite", "settings.sqlite", "users.sqlite"]
        shutil.rmtree(info["tmpdir"], ignore_errors=True)

        # 1b. Rechazos.
        assert _restore_inspect(b"hola")[1] == "not_zip"
        assert _restore_inspect(b"x" * (10 * 1024 * 1024 + 1))[1] == "too_big"
        assert _restore_inspect(make_backup_zip(skip=("users.sqlite",)))[1] == "missing"
        assert _restore_inspect(make_backup_zip(readme=False))[1] == "bad_readme"
        assert _restore_inspect(make_backup_zip(corrupt=True))[1] == "corrupt"
        assert _restore_inspect(make_backup_zip(encrypted=True))[1] == "encrypted"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.sqlite", b"x")
            zf.writestr("alliance.sqlite", b"x")
            zf.writestr("users.sqlite", b"x")
            zf.writestr("settings.sqlite", b"x")
            zf.writestr("README.txt", "Discord Backup\n")
        assert _restore_inspect(buf.getvalue())[1] == "bad_path"

        # 2. Base vacía + admin global -> restaura, marca y reinicia.
        reset_live(admins=[(111, 1, 0)])
        emb = await call_restaurar(cog, FI(uid=111), Attach(make_backup_zip()))
        assert "Respaldo restaurado" in (emb.title or ""), emb.title
        assert "3 miembros" in (emb.description or ""), emb.description
        assert "llave de la API: sí" in (emb.description or ""), emb.description
        assert len(restarts) == 1
        with sqlite3.connect("db/users.sqlite") as c:
            assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3
        with sqlite3.connect("db/alliance.sqlite") as c:
            assert c.execute("SELECT COUNT(*) FROM alliance_list").fetchone()[0] == 2
        with sqlite3.connect("db/settings.sqlite") as c:
            row = c.execute("SELECT channel_id, message_id FROM restart_marker WHERE id = 1").fetchone()
            assert row == (777, 4242), row
            assert c.execute("SELECT setting_value FROM bot_global_settings WHERE setting_key = 'api_sync_key'").fetchone()[0] == "wos_TESTKEY"

        # 3. Base vacía + admins vacíos + dueño del bot -> puede restaurar.
        reset_live()
        bot.owner_id = 111
        emb = await call_restaurar(cog, FI(uid=111), Attach(make_backup_zip()))
        assert "Respaldo restaurado" in (emb.title or ""), emb.title
        assert len(restarts) == 2
        bot.owner_id = None

        # 4. Base poblada: sin confirmar se niega, con confirmar restaura.
        reset_live(alliances=[(9, "[VIEJA]", 1, 2087)],
                   users=[(1, "Viejo", 2087, "9", 100)],
                   admins=[(111, 1, 0)])
        emb = await call_restaurar(cog, FI(uid=111), Attach(make_backup_zip()))
        assert "ya tiene datos" in (emb.title or ""), emb.title
        assert len(restarts) == 2
        with sqlite3.connect("db/users.sqlite") as c:
            assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        emb = await call_restaurar(cog, FI(uid=111), Attach(make_backup_zip()), confirmar=True)
        assert "Respaldo restaurado" in (emb.title or ""), emb.title
        assert len(restarts) == 3
        with sqlite3.connect("db/users.sqlite") as c:
            assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3

        # 5. No-admin -> denegado; en servidor (no DM) -> denegado.
        reset_live(admins=[(111, 1, 0)])
        emb = await call_restaurar(cog, FI(uid=222), Attach(make_backup_zip()))
        assert "Solo el admin global" in (emb.title or ""), emb.title
        assert len(restarts) == 3
        emb = await call_restaurar(cog, FI(uid=111, guild=object()), Attach(make_backup_zip()))
        assert "mensaje directo" in (emb.title or "").lower(), emb.title
        assert len(restarts) == 3

        # 6. Rollback: si falla a mitad, vuelve lo que había.
        reset_live(alliances=[(9, "[VIEJA]", 1, 2087)], users=[(1, "Viejo", 2087, "9", 100)])
        os.remove("db/users.sqlite")
        os.makedirs("db/users.sqlite")  # os.replace sobre un directorio falla
        info, err = _restore_inspect(make_backup_zip())
        assert err is None, err
        try:
            _restore_apply(info["tmpdir"])
            raise AssertionError("debió fallar")
        except RuntimeError:
            pass
        finally:
            shutil.rmtree(info["tmpdir"], ignore_errors=True)
        with sqlite3.connect("db/alliance.sqlite") as c:
            assert c.execute("SELECT name FROM alliance_list").fetchone()[0] == "[VIEJA]"
        shutil.rmtree("db/users.sqlite", ignore_errors=True)

        # 7. Marker sin ids no hace nada (no revienta).
        _restore_write_marker(None, None)
        print("test_restaurar OK")
    finally:
        mod.restart_process = real_restart


asyncio.run(main())
