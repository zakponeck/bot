"""TKA Respaldo DM — módulo aparte para el TKA bot.

El respaldo automático del bot (Backup System) guarda LOCAL en la instancia
de Render, así que se pierde en cada reinicio/despliegue junto con la base
(pasó el 2026-12-11: Render reinició y la base amaneció en 0 alianzas).

Este módulo manda periódicamente el ZIP de respaldo al DM del dueño, para
que exista una copia FUERA de Render, restaurable con /restaurar. Reutiliza
la lógica existente: BackupOperations.create_backup(user_id, "AutoDM",
save_locally=False), que crea el mismo ZIP de siempre (db/*.sqlite +
README "Discord Backup") y lo envía por DM. Como el ZIP incluye la llave
de la API, va SOLO al DM del dueño, nunca a un canal.

Intervalo configurable, en este orden:
1. Ajuste guardado con /respaldo-dm-intervalo (db/tka_respaldo.sqlite,
   que viaja dentro de los respaldos y sobrevive al restaurar uno nuevo).
2. Variable de entorno RESPALDO_DM_INTERVAL_HOURS (sobrevive despliegues
   y restauraciones de respaldos viejos; es la fuente principal).
3. Por defecto: 24 horas. Ejemplos: 48 = cada 2 días, 168 = cada 7 días.

Destinatario: variable de entorno RESPALDO_DM_USER_ID si está puesta; si
no, el Global Admin inicial de la base (admin.is_initial = 1), igual que
hace el respaldo automático local. No hay IDs escritos en el código.

Protecciones anti-spam:
- No manda nada hasta que el bot lleva 10 minutos encendido.
- No manda respaldos de una base vacía (0 alianzas): tras un reinicio de
  Render hay que restaurar primero; el primer respaldo sale solo cuando
  ya hay datos.
- Recuerda cuándo mandó el último (last_sent_at) y respeta el intervalo
  aunque el bot se reinicie.
- Si un envío falla, espera al menos 30 minutos antes de reintentar.
"""
import datetime
import logging
import os
import sqlite3
import time
from contextlib import closing

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .permission_handler import PermissionManager

logger = logging.getLogger("bot")

DEFAULT_INTERVAL_HOURS = 24
MIN_INTERVAL_HOURS = 1
MAX_INTERVAL_HOURS = 720  # 30 días
STARTUP_GRACE_SECONDS = 600  # 10 min encendido antes del primer envío
FAILURE_BACKOFF_SECONDS = 1800  # 30 min entre reintentos si el DM falla


def _clamp_interval(hours):
    return max(MIN_INTERVAL_HOURS, min(MAX_INTERVAL_HOURS, int(hours)))


def _env_interval_hours():
    raw = os.environ.get("RESPALDO_DM_INTERVAL_HOURS", "").strip()
    if not raw:
        return None
    try:
        return _clamp_interval(float(raw))
    except ValueError:
        logger.warning("RESPALDO_DM_INTERVAL_HOURS no es un número: %r", raw)
        return None


def _env_user_id():
    raw = os.environ.get("RESPALDO_DM_USER_ID", "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        logger.warning("RESPALDO_DM_USER_ID no es un ID válido: %r", raw)
        return None


class TkaRespaldoDM(commands.Cog):
    """Manda el ZIP de respaldo al DM del dueño cada cierto intervalo."""

    def __init__(self, bot):
        self.bot = bot
        self.db_path = "db/tka_respaldo.sqlite"
        self._started_at = time.monotonic()
        self._setup_database()
        self.respaldo_dm_loop.start()

    # ---------- ajustes propios (db/tka_respaldo.sqlite) ----------

    def _setup_database(self):
        os.makedirs("db", exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS respaldo_dm_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    interval_hours INTEGER,
                    last_sent_at TEXT,
                    last_attempt_at TEXT
                )
                """
            )
            conn.execute("INSERT OR IGNORE INTO respaldo_dm_settings (id) VALUES (1)")
            conn.commit()

    def _get_settings(self):
        try:
            with closing(sqlite3.connect(self.db_path)) as conn, conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT * FROM respaldo_dm_settings WHERE id = 1"
                ).fetchone()
            return dict(row) if row else {}
        except Exception as e:
            logger.error("Respaldo DM: no se pudieron leer ajustes: %s", e)
            return {}

    def _update_settings(self, **kwargs):
        if not kwargs:
            return
        cols = ", ".join(f"{k} = ?" for k in kwargs)
        try:
            with closing(sqlite3.connect(self.db_path)) as conn, conn:
                conn.execute(
                    f"UPDATE respaldo_dm_settings SET {cols} WHERE id = 1",
                    list(kwargs.values()),
                )
                conn.commit()
        except Exception as e:
            logger.error("Respaldo DM: no se pudieron guardar ajustes: %s", e)

    def _effective_interval(self, settings=None):
        """(horas, fuente) — ajuste guardado > variable de entorno > 24 h."""
        if settings is None:
            settings = self._get_settings()
        saved = settings.get("interval_hours")
        if saved:
            return _clamp_interval(saved), "ajuste de /respaldo-dm-intervalo"
        env = _env_interval_hours()
        if env:
            return env, "variable de entorno RESPALDO_DM_INTERVAL_HOURS"
        return DEFAULT_INTERVAL_HOURS, "valor por defecto"

    # ---------- destinatario y estado de la base ----------

    def _owner_id(self):
        env_id = _env_user_id()
        if env_id:
            return env_id
        try:
            with closing(sqlite3.connect("db/settings.sqlite")) as conn, conn:
                row = conn.execute(
                    "SELECT id FROM admin WHERE is_initial = 1"
                ).fetchone()
            return int(row[0]) if row else None
        except Exception:
            return None

    def _has_data(self):
        """True si la base tiene al menos una alianza (no respaldar el vacío)."""
        try:
            with closing(sqlite3.connect("db/alliance.sqlite")) as conn, conn:
                row = conn.execute("SELECT COUNT(*) FROM alliance_list").fetchone()
            return bool(row and row[0] > 0)
        except Exception:
            return False

    async def _allowed(self, interaction):
        """Global Admin o dueño del bot (mismo criterio que /restaurar)."""
        try:
            _, is_global = PermissionManager.is_admin(interaction.user.id)
            if is_global:
                return True
        except Exception:
            pass
        try:
            return await self.bot.is_owner(interaction.user)
        except Exception:
            return False

    # ---------- envío ----------

    async def _send_backup_now(self, reason):
        """Crea el respaldo y lo manda al DM del dueño. Devuelve el nombre
        del archivo si salió bien, o None si falló."""
        owner_id = self._owner_id()
        if not owner_id:
            logger.warning("Respaldo DM: no hay destinatario (sin admin inicial ni RESPALDO_DM_USER_ID)")
            return None
        backup_cog = self.bot.get_cog("BackupOperations")
        if backup_cog is None:
            logger.warning("Respaldo DM: el módulo BackupOperations no está cargado")
            return None

        now = datetime.datetime.utcnow()
        self._update_settings(last_attempt_at=now.isoformat())
        filename = await backup_cog.create_backup(
            str(owner_id), "AutoDM", save_locally=False
        )
        if not filename:
            logger.warning("Respaldo DM: create_backup no pudo crear/enviar el ZIP")
            return None

        self._update_settings(last_sent_at=datetime.datetime.utcnow().isoformat())
        interval, _ = self._effective_interval()
        try:
            user = await self.bot.fetch_user(owner_id)
            dm = user.dm_channel or await user.create_dm()
            await dm.send(
                "💾 **Respaldo automático a DM** "
                f"({reason}). El próximo sale en ~{interval} h. "
                "Para cambiar el intervalo: `/respaldo-dm-intervalo` "
                "(48 = 2 días, 168 = 7 días). "
                "Este ZIP se restaura con `/admin restaurar`."
            )
        except Exception as e:
            # El ZIP ya llegó; la nota es solo informativa.
            logger.warning("Respaldo DM: no se pudo mandar la nota: %s", e)
        logger.info("Respaldo DM enviado: %s", filename)
        return filename

    @tasks.loop(minutes=5)
    async def respaldo_dm_loop(self):
        try:
            if time.monotonic() - self._started_at < STARTUP_GRACE_SECONDS:
                return

            settings = self._get_settings()
            interval_hours, _ = self._effective_interval(settings)
            now = datetime.datetime.utcnow()

            last_sent = settings.get("last_sent_at")
            if last_sent:
                try:
                    last_dt = datetime.datetime.fromisoformat(last_sent)
                    if now - last_dt < datetime.timedelta(hours=interval_hours):
                        return
                except ValueError:
                    pass

            # Si el último intento falló hace poco, no reintentar en bucle.
            last_attempt = settings.get("last_attempt_at")
            if last_attempt and (not last_sent or last_sent < last_attempt):
                try:
                    attempt_dt = datetime.datetime.fromisoformat(last_attempt)
                    if now - attempt_dt < datetime.timedelta(
                        seconds=FAILURE_BACKOFF_SECONDS
                    ):
                        return
                except ValueError:
                    pass

            if not self._has_data():
                # Base vacía (recién reiniciado Render): no respaldar el
                # vacío. Cuando se restaure, el primer respaldo sale solo.
                return

            await self._send_backup_now(f"cada {interval_hours} h")
        except Exception as e:
            logger.error("Respaldo DM: error en el ciclo: %s", e)

    @respaldo_dm_loop.before_loop
    async def before_respaldo_dm(self):
        await self.bot.wait_until_ready()

    async def cog_unload(self):
        self.respaldo_dm_loop.cancel()

    # ---------- comandos ----------

    @app_commands.command(
        name="respaldo-dm",
        description="Estado del respaldo automático a tu DM: intervalo, último envío y próximo.",
    )
    async def respaldo_dm(self, interaction: discord.Interaction):
        if not await self._allowed(interaction):
            await interaction.response.send_message(
                "Este comando es solo para el Global Admin / dueño del bot.",
                ephemeral=True,
            )
            return
        settings = self._get_settings()
        interval, source = self._effective_interval(settings)
        last_sent = settings.get("last_sent_at") or "todavía ninguno"
        next_line = "en cuanto el bot lleve 10 min encendido y la base tenga datos"
        if settings.get("last_sent_at"):
            try:
                last_dt = datetime.datetime.fromisoformat(settings["last_sent_at"])
                next_dt = last_dt + datetime.timedelta(hours=interval)
                next_line = next_dt.strftime("%Y-%m-%d %H:%M UTC")
            except ValueError:
                pass
        await interaction.response.send_message(
            "💾 **Respaldo automático a DM**\n"
            f"• Intervalo: cada **{interval} h** ({source})\n"
            f"• Último envío: {last_sent}\n"
            f"• Próximo: {next_line}\n"
            "• Cambiar intervalo: `/respaldo-dm-intervalo` "
            "(48 = 2 días, 168 = 7 días, 0 = volver a la variable de entorno)\n"
            "• Mandar uno ahora: `/respaldo-dm-ahora`",
            ephemeral=True,
        )

    @app_commands.command(
        name="respaldo-dm-intervalo",
        description="Cada cuántas horas te mando el respaldo a tu DM (48 = 2 días, 168 = 7 días, 0 = entorno).",
    )
    @app_commands.describe(
        horas="Intervalo en horas, de 1 a 720. 0 = usar la variable de entorno (o 24 h)."
    )
    async def respaldo_dm_intervalo(
        self, interaction: discord.Interaction, horas: int
    ):
        if not await self._allowed(interaction):
            await interaction.response.send_message(
                "Este comando es solo para el Global Admin / dueño del bot.",
                ephemeral=True,
            )
            return
        if horas == 0:
            self._update_settings(interval_hours=None)
            interval, source = self._effective_interval()
            await interaction.response.send_message(
                f"Listo: sin ajuste guardado. Intervalo efectivo: cada "
                f"**{interval} h** ({source}).",
                ephemeral=True,
            )
            return
        if horas < MIN_INTERVAL_HOURS or horas > MAX_INTERVAL_HOURS:
            await interaction.response.send_message(
                f"El intervalo debe ser de {MIN_INTERVAL_HOURS} a "
                f"{MAX_INTERVAL_HOURS} horas (48 = 2 días, 168 = 7 días).",
                ephemeral=True,
            )
            return
        self._update_settings(interval_hours=horas)
        dias = horas / 24
        extra = f" (cada {dias:g} días)" if horas % 24 == 0 else ""
        await interaction.response.send_message(
            f"Listo: te mando el respaldo a tu DM cada **{horas} h**{extra}. "
            "Ojo: este ajuste vive en la base; si restauras un respaldo "
            "viejo puede perderse. Para que sobreviva siempre, pon también "
            "la variable de entorno `RESPALDO_DM_INTERVAL_HOURS` en Render.",
            ephemeral=True,
        )

    @app_commands.command(
        name="respaldo-dm-ahora",
        description="Manda un respaldo a tu DM ahora mismo (para probar que funciona).",
    )
    async def respaldo_dm_ahora(self, interaction: discord.Interaction):
        if not await self._allowed(interaction):
            await interaction.response.send_message(
                "Este comando es solo para el Global Admin / dueño del bot.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not self._has_data():
            await interaction.followup.send(
                "La base está vacía (0 alianzas), así que no mando respaldo. "
                "Restaura primero con `/admin restaurar`.",
                ephemeral=True,
            )
            return
        filename = await self._send_backup_now("manual, con /respaldo-dm-ahora")
        if filename:
            await interaction.followup.send(
                f"✅ Respaldo enviado a tu DM: `{filename}`", ephemeral=True
            )
        else:
            await interaction.followup.send(
                "❌ No se pudo crear/enviar el respaldo. Revisa los logs del bot.",
                ephemeral=True,
            )


async def setup(bot):
    await bot.add_cog(TkaRespaldoDM(bot))
