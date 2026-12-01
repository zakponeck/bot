"""TKA Oracle — módulo aparte estilo Oracle para el TKA bot.

Reconstruye las funciones GRATUITAS de WoS Oracle con datos públicos de la
API de Whiteout Stats (https://api.whiteoutstats.com/v1). No es código de
Oracle (Oracle es cerrado y no publica su código): solo se consultan los
mismos datos públicos que cualquier bot puede consultar con una llave.

La llave de Whiteout Stats NO está en este archivo. Se reutiliza la llave
que Brandon ya configuró en /settings -> Player Sync -> API Key, con el
loader de cogs/alliance_api_sync.py (load_connection). Si esa llave no está,
se usa la variable de entorno WOS_STATS_KEY. Nunca se registra ni se muestra
el valor de la llave.

Límites del plan gratis de Whiteout Stats: 60 consultas/min, 5.000/día.
Este módulo guarda cada respuesta en caché 10 minutos (el mismo plazo en
que Whiteout Stats repite una consulta gratis) y no pide el roster completo
(members_base) por comando, porque eso cuesta 1 consulta diaria por miembro.
"""
import asyncio
import logging
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from . import alliance_api_sync
from .bot_level_mapping import format_furnace_level

logger = logging.getLogger("tka_oracle")

BASE_URL = "https://api.whiteoutstats.com/v1"
DEFAULT_KID = 2087
CACHE_TTL = 600  # 10 minutos, igual que el follow-up gratis de Whiteout Stats
MIN_INTERVAL = 1.1  # ~55 consultas/min, por debajo del límite gratis (60/min)
BLUE = 0x006EFF
ACCENT = 0x00C8FF
DARK = 0x0A1830

# --- Textos de error, todos en español ---------------------------------------


def _error_embed(title: str, text: str) -> discord.Embed:
    embed = discord.Embed(title=f"TKA BOT — {title}", description=text, color=BLUE)
    embed.set_footer(text="TKA BOT • Datos de Whiteout Stats (whiteoutstats.com)")
    return embed


ERR_NO_KEY = _error_embed(
    "Falta la llave de la API",
    "No hay una llave de Whiteout Stats configurada.\n\n"
    "Ponla en **/settings → Player Sync → API Key** (es la misma llave que "
    "usa el sync diario), o como variable de entorno `WOS_STATS_KEY` en Render. "
    "Sin llave no puedo consultar jugadores, alianzas ni estados.",
)
ERR_RATE_LIMIT = _error_embed(
    "Límite de consultas alcanzado",
    "Whiteout Stats me dijo que esperemos un poco (demasiadas consultas). "
    "Inténtalo de nuevo en un minuto. Los datos quedan en caché 10 minutos, "
    "así que la próxima consulta igual puede salir de ahí.",
)
ERR_SERVICE = _error_embed(
    "Whiteout Stats no responde",
    "El servicio de datos está saturado o no disponible en este momento "
    "(error 503). Inténtalo de nuevo en un minuto.",
)


def _frosty_embed(what: str) -> discord.Embed:
    return _error_embed(
        "Eso necesita Frosty ($4 al mes)",
        f"{what} es un dato de pago en Whiteout Stats (plan Frosty, $4 al mes). "
        "Con la llave gratis no me lo dan, así que no lo voy a inventar. "
        "Si algún día se contrata Frosty, este mismo comando lo mostrará solo.",
    )


# --- Formato -----------------------------------------------------------------


def _num(value) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "—"


def _power(value) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return "—"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    return f"{n:,}"


def _furnace(raw) -> str:
    try:
        return format_furnace_level(raw)
    except Exception:
        return str(raw) if raw is not None else "—"


def _shield_text(player: dict) -> str:
    end = player.get("shield_endtime")
    if not end:
        return "Sin datos de escudo (no se ha escaneado esa ciudad)"
    try:
        dt = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        if dt > now:
            return f"🛡️ Con escudo hasta <t:{int(dt.timestamp())}:R>"
        return "🔓 Sin escudo (escudo vencido)"
    except (ValueError, OSError):
        return f"Escudo hasta: {end}"


def _coords(player: dict) -> str:
    x, y = player.get("x"), player.get("y")
    if x is None or y is None:
        return "Coordenadas no disponibles"
    return f"({x}, {y})"


def _card(title: str, description: str = "") -> discord.Embed:
    embed = discord.Embed(title=f"🔵 {title}", description=description, color=BLUE)
    embed.set_footer(text="TKA BOT • Datos de Whiteout Stats • Pueden tener hasta 1 h de retraso")
    return embed


def _field(embed: discord.Embed, name: str, value, inline: bool = True) -> None:
    embed.add_field(name=name, value=str(value) if value not in (None, "") else "—", inline=inline)


# --- Base de datos local (solo lectura) ---------------------------------------


def _resolve_name(name: str, limit: int = 5):
    """Nombre -> [(fid, nickname, kid, alliance, power)] en db/users.sqlite."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            return conn.execute(
                "SELECT fid, nickname, kid, alliance, power FROM users "
                "WHERE nickname LIKE ? COLLATE NOCASE ORDER BY power DESC LIMIT ?",
                (f"%{name}%", limit),
            ).fetchall()
    except sqlite3.Error:
        return []


def _member_count_by_state():
    """Cuántos jugadores rastreados hay en cada estado (tabla users)."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            return conn.execute(
                "SELECT kid, COUNT(*) FROM users GROUP BY kid ORDER BY COUNT(*) DESC"
            ).fetchall()
    except sqlite3.Error:
        return []


def _local_total_members() -> int:
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
            return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


# --- Cog ----------------------------------------------------------------------


class TkaOracle(commands.Cog):
    """Comandos estilo Oracle (jugador, alianza, estado, SvS, mapa)."""

    def __init__(self, bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, int, dict | list | None]] = {}
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    # -- sesión y llave --

    def _session_for(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def cog_unload(self):
        if self._session and not self._session.closed:
            await self._session.close()

    def _load_key_sync(self) -> str:
        """Llave de Player Sync (settings DB) o WOS_STATS_KEY. Nunca se registra."""
        try:
            _profile, key = alliance_api_sync.load_connection()
            if key and str(key).strip():
                return str(key).strip()
        except Exception as exc:  # la DB puede no existir en un entorno de pruebas
            logger.warning("TKA Oracle: no se pudo leer la llave de Player Sync: %s", exc)
        return os.environ.get("WOS_STATS_KEY", "").strip()

    async def _key(self) -> str:
        return await asyncio.to_thread(self._load_key_sync)

    # -- HTTP con caché y respeto al límite --

    async def _get(self, path: str, params: dict | None = None):
        """Devuelve (status, json). status 0 = sin llave; 429/503 ya mapeados."""
        key = await self._key()
        if not key:
            return 0, None
        cache_key = f"{path}?{sorted((params or {}).items())}"
        hit = self._cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1], hit[2]
        async with self._lock:
            wait = MIN_INTERVAL - (time.monotonic() - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()
            headers = {"Authorization": f"Bearer {key}"}
            try:
                async with self._session_for().get(
                    f"{BASE_URL}{path}", params=params, headers=headers, timeout=75
                ) as resp:
                    status = resp.status
                    try:
                        data = await resp.json()
                    except Exception:
                        data = None
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("TKA Oracle: error de red en %s: %s", path, exc)
                return 503, None
        if status == 429:
            return 429, None
        if status in (200, 202, 401, 403, 404):
            self._cache[cache_key] = (time.monotonic(), status, data)
        return status, data

    def _api_error(self, status: int, what: str) -> discord.Embed | None:
        if status == 0:
            return ERR_NO_KEY
        if status == 401:
            return _error_embed(
                "La llave no fue aceptada",
                "Whiteout Stats rechazó la llave guardada en Player Sync. "
                "Revísala en **/settings → Player Sync → API Key** y vuelve a guardarla.",
            )
        if status == 403:
            return _frosty_embed(what)
        if status == 404:
            return _error_embed(
                "No lo encontré",
                f"No hay datos de {what} en Whiteout Stats. Revisa que el nombre, "
                "el FID, el estado o el tag de la alianza estén bien escritos. "
                "El tag de la alianza distingue mayúsculas y minúsculas.",
            )
        if status == 202:
            return _error_embed(
                "Jugador nuevo, todavía no hay datos",
                "Whiteout Stats todavía está buscando a ese jugador por primera vez. "
                "Inténtalo de nuevo en unos minutos.",
            )
        if status == 429:
            return ERR_RATE_LIMIT
        if status == 503:
            return ERR_SERVICE
        return _error_embed(
            "No se pudo consultar",
            f"Whiteout Stats devolvió un error ({status}). Inténtalo de nuevo en un rato.",
        )

    async def _send(self, interaction: discord.Interaction, embed: discord.Embed):
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed)
        else:
            await interaction.response.send_message(embed=embed)

    async def _resolve_fid(self, texto: str):
        """'123456' -> FID; un nombre -> FID de la DB local; si no, None."""
        texto = (texto or "").strip()
        if texto.isdigit():
            return int(texto), None
        matches = await asyncio.to_thread(_resolve_name, texto)
        if len(matches) == 1:
            return int(matches[0][0]), None
        if len(matches) > 1:
            lista = "\n".join(f"• {name} — FID `{fid}`" for fid, name, *_ in matches)
            return None, (
                f"Hay varios jugadores con ese nombre en la base del bot. "
                f"Usa el FID exacto:\n{lista}"
            )
        return None, (
            f"No encontré a **{texto}** en la base del bot (TKA, ZUO y tka). "
            "Whiteout Stats no tiene búsqueda por nombre, solo por FID. "
            "Pásame su FID (el número que sale debajo de su foto en el juego) "
            "y te lo busco directo."
        )

    # -- /jugador --

    @app_commands.command(name="jugador", description="Tarjeta estilo Oracle de un jugador: poder, horno, kills, alianza.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    async def jugador(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        fid, error = await self._resolve_fid(jugador)
        if error:
            await self._send(interaction, _error_embed("No lo encontré", error))
            return
        status, data = await self._get(
            f"/players/{fid}", {"include": "base,heroes,ranks,chief_gear,troops"}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el jugador `{fid}`"))
            return
        p = data.get("player", data)
        alliance = p.get("alliance") or {}
        embed = _card(f"{p.get('nick_name', 'Jugador')}  •  Estado {p.get('kid', '—')}")
        if p.get("avatar_url"):
            embed.set_thumbnail(url=p["avatar_url"])
        _field(embed, "⚡ Poder", _power(p.get("power")))
        _field(embed, "🔥 Horno", _furnace(p.get("furnace_level")))
        _field(embed, "⚔️ Kills", _num(p.get("kills")))
        _field(embed, "👑 VIP", p.get("vip", "—"))
        _field(embed, "🏰 Alianza", f"[{alliance.get('abbr', '—')}] {alliance.get('name', '')}".strip())
        _field(embed, "📍 Coordenadas", _coords(p))
        ranks = p.get("ranks") or {}
        if ranks:
            _field(embed, "🏆 Rank poder (estado)", ranks.get("power", "—"))
            _field(embed, "🏆 Rank kills (estado)", ranks.get("kills", "—"))
            _field(embed, "🏆 Rank horno (estado)", ranks.get("furnace", "—"))
        troops = p.get("troops") or {}
        if troops:
            partes = []
            for nombre, info in troops.items():
                if isinstance(info, dict):
                    partes.append(f"{nombre}: T{info.get('tier', '?')} FC{info.get('fire_crystal', '?')}")
            if partes:
                embed.add_field(name="🪖 Tropas", value="\n".join(partes), inline=False)
        embed.add_field(name="🆔 FID", value=f"`{p.get('fid', fid)}`", inline=False)
        embed.set_footer(text="TKA BOT • Datos de Whiteout Stats • Pueden tener hasta 1 h de retraso")
        await self._send(interaction, embed)

    @jugador.autocomplete("jugador")
    async def _jugador_autocomplete(self, interaction: discord.Interaction, current: str):
        try:
            matches = await asyncio.to_thread(_resolve_name, current or "", 25)
            return [
                app_commands.Choice(name=f"{name} ({fid})", value=str(fid))
                for fid, name, *_ in matches
            ]
        except Exception:
            return []

    # -- /alianza --

    @app_commands.command(name="alianza", description="Tarjeta de una alianza: poder, miembros, líder y top 10.")
    @app_commands.describe(estado="Número del estado, por ejemplo 2087", tag="Tag de la alianza, tal como se escribe (TKA, HTR...)")
    async def alianza(self, interaction: discord.Interaction, estado: int, tag: str):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(
            f"/alliances/{estado}/{tag}", {"include": "info,roster"}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"la alianza [{tag}] del estado {estado}"))
            return
        info = data.get("info", data)
        roster = data.get("roster", []) or []
        top = sorted(roster, key=lambda m: int(m.get("power") or 0), reverse=True)[:10]
        embed = _card(f"[{info.get('abbr', tag)}] {info.get('name', '')}  •  Estado {estado}")
        _field(embed, "⚡ Poder total", _power(info.get("power")))
        _field(embed, "👥 Miembros", info.get("count", len(roster)))
        _field(embed, "🏆 Rank de poder", info.get("power_rank", "—"))
        _field(embed, "👑 Líder", info.get("leader_name", "—"))
        if top:
            lineas = [
                f"{i + 1}. **{m.get('nick_name', '?')}** — {_power(m.get('power'))} • {_furnace(m.get('furnace_level'))}"
                for i, m in enumerate(top)
            ]
            embed.add_field(name="🔝 Top 10 por poder", value="\n".join(lineas), inline=False)
        embed.set_footer(text="TKA BOT • Datos de Whiteout Stats • Roster en caché hasta 10 min")
        await self._send(interaction, embed)

    # -- /estado --

    @app_commands.command(name="estado", description="Resumen de un estado: jugadores, alianzas, poder y tops.")
    @app_commands.describe(kid="Número del estado, por ejemplo 2087")
    async def estado(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(f"/states/{kid}", {"include": "boards", "limit": 10})
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el estado {kid}"))
            return
        s = data.get("state", data)
        boards = data.get("boards", {}) or {}
        embed = _card(f"Estado {kid}")
        _field(embed, "👥 Jugadores", _num(s.get("player_count")))
        _field(embed, "🏰 Alianzas", _num(s.get("alliance_count")))
        _field(embed, "⚡ Poder total", _power(s.get("power")))
        _field(embed, "⚔️ Kills totales", _power(s.get("kills")))
        _field(embed, "📈 Poder promedio", _power(s.get("avg_power")))
        _field(embed, "🎂 Edad del estado", f"{s.get('age_days', '—')} días")
        for titulo, key in (("🔝 Top alianzas por poder", "alliance_power"),
                            ("🔝 Top jugadores por poder", "personal_power")):
            filas = boards.get(key) or []
            if filas:
                lineas = [
                    f"{i + 1}. **{f.get('abbr') or f.get('nick_name', '?')}** — {_power(f.get('score'))}"
                    for i, f in enumerate(filas[:10])
                ]
                embed.add_field(name=titulo, value="\n".join(lineas), inline=False)
        await self._send(interaction, embed)

    # -- /prep (SvS) --

    @app_commands.command(name="prep", description="Puntos de preparación SvS de un estado (detalle = Frosty $4/mes).")
    @app_commands.describe(kid="Número del estado, por ejemplo 2087")
    async def prep(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(f"/states/{kid}/svs")
        if status == 403:
            await self._send(interaction, _frosty_embed("Los puntos de preparación SvS por día"))
            return
        if status == 404:
            await self._send(interaction, _error_embed(
                "Sin SvS publicado todavía",
                f"Whiteout Stats todavía no publica el SvS del estado {kid} "
                "(o no hay temporada en curso). Inténtalo más cerca de la pelea.",
            ))
            return
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el SvS del estado {kid}"))
            return
        svs = data.get("svs", data)
        embed = _card(f"SvS — Estado {kid}")
        _field(embed, "🆚 Rival", svs.get("opponent_kid", svs.get("opponent", "—")))
        _field(embed, "📅 Temporada", svs.get("season", "—"))
        _field(embed, "📌 Etapa", svs.get("stage", "—"))
        scores_status, scores = await self._get(f"/states/{kid}/svs/scores")
        if scores_status == 403:
            embed.add_field(
                name="📊 Puntos por día",
                value="Detalle de puntos por día: necesita Frosty ($4/mes) en Whiteout Stats, "
                      "así que no lo puedo mostrar. El rival y la temporada de arriba sí son gratis.",
                inline=False,
            )
        elif scores_status == 200 and isinstance(scores, dict):
            total = scores.get("totals") or scores
            embed.add_field(
                name="📊 Puntos totales",
                value=f"Estado {kid}: **{_power(total.get('state_score'))}**\n"
                      f"Rival: **{_power(total.get('opponent_score'))}**",
                inline=False,
            )
            days = scores.get("days") or []
            if days:
                lineas = [
                    f"Día {d.get('day', i + 1)}: {kid} {_power(d.get('state_score'))} vs "
                    f"{_power(d.get('opponent_score'))} ({d.get('status', '')})"
                    for i, d in enumerate(days)
                ]
                embed.add_field(name="Por día", value="\n".join(lineas), inline=False)
        await self._send(interaction, embed)

    # -- /find --

    @app_commands.command(name="find", description="Ubicación de un jugador: coordenadas y escudo.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    async def find(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        fid, error = await self._resolve_fid(jugador)
        if error:
            await self._send(interaction, _error_embed("No lo encontré", error))
            return
        status, data = await self._get(f"/players/{fid}", {"include": "base"})
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el jugador `{fid}`"))
            return
        p = data.get("player", data)
        alliance = p.get("alliance") or {}
        embed = _card(f"{p.get('nick_name', 'Jugador')}  •  {_coords(p)}")
        if p.get("avatar_url"):
            embed.set_thumbnail(url=p["avatar_url"])
        _field(embed, "📍 Coordenadas", _coords(p))
        _field(embed, "🛡️ Escudo", _shield_text(p))
        _field(embed, "🔥 Horno", _furnace(p.get("furnace_level")))
        _field(embed, "🏰 Alianza", f"[{alliance.get('abbr', '—')}] {alliance.get('name', '')}".strip())
        _field(embed, "🌍 Estado", p.get("kid", "—"))
        embed.add_field(
            name="⚠️ Ojo",
            value="Es una foto del último escaneo, no un seguimiento en vivo. "
                  "Si la ciudad no se ha escaneado, el escudo sale como desconocido, "
                  "no como que no tenga escudo.",
            inline=False,
        )
        await self._send(interaction, embed)

    @find.autocomplete("jugador")
    async def _find_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    # -- /leaderboard --

    @app_commands.command(name="leaderboard", description="Top 10 de jugadores por poder de un estado (por defecto 2087).")
    @app_commands.describe(kid="Número del estado, por ejemplo 2087")
    async def leaderboard(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(
            f"/states/{kid}/ranks", {"board": "personal_power", "limit": 10}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el tablero de poder del estado {kid}"))
            return
        rows = data.get("ranks") or data.get("entries") or data.get("board") or []
        if not rows and isinstance(data, list):
            rows = data
        embed = _card(f"Top 10 por poder — Estado {kid}")
        if not rows:
            embed.description = "No hay filas en el tablero por ahora."
        else:
            embed.add_field(
                name="🏆 Jugadores",
                value="\n".join(
                    f"{i + 1}. **{r.get('nick_name', '?')}** — {_power(r.get('score'))}"
                    for i, r in enumerate(rows[:10])
                ),
                inline=False,
            )
        await self._send(interaction, embed)

    # -- /top --

    @app_commands.command(name="top", description="Top 10 de alianzas por poder de un estado (por defecto 2087).")
    @app_commands.describe(kid="Número del estado, por ejemplo 2087")
    async def top(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(
            f"/states/{kid}/ranks", {"board": "alliance_power", "limit": 10}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el tablero de alianzas del estado {kid}"))
            return
        rows = data.get("ranks") or data.get("entries") or data.get("board") or []
        if not rows and isinstance(data, list):
            rows = data
        embed = _card(f"Top 10 alianzas por poder — Estado {kid}")
        if not rows:
            embed.description = "No hay filas en el tablero por ahora."
        else:
            embed.add_field(
                name="🏆 Alianzas",
                value="\n".join(
                    f"{i + 1}. **[{r.get('abbr', '?')}] {r.get('name', '')}** — {_power(r.get('score'))}"
                    for i, r in enumerate(rows[:10])
                ),
                inline=False,
            )
        await self._send(interaction, embed)

    # -- /pulse --

    @app_commands.command(name="pulse", description="Resumen de la red que sí podemos medir: estado 2087 y la base del bot.")
    async def pulse(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(f"/states/{DEFAULT_KID}")
        total = await asyncio.to_thread(_local_total_members)
        by_state = await asyncio.to_thread(_member_count_by_state)
        embed = _card("Pulso TKA — lo que sí medimos")
        if status == 200 and isinstance(data, dict):
            s = data.get("state", data)
            _field(embed, "👥 Jugadores (estado 2087)", _num(s.get("player_count")))
            _field(embed, "🏰 Alianzas (estado 2087)", _num(s.get("alliance_count")))
            _field(embed, "⚡ Poder total (estado 2087)", _power(s.get("power")))
        _field(embed, "🤖 Jugadores rastreados por el bot", total)
        if by_state:
            embed.add_field(
                name="Por estado (base del bot)",
                value="\n".join(f"Estado {kid}: {n} jugadores" for kid, n in by_state),
                inline=False,
            )
        embed.add_field(
            name="⚠️ Ojo",
            value="Oracle muestra totales de toda su red (millones de jugadores, "
                  "miles de estados). Eso es de su propia base de datos, no es un "
                  "dato público de Whiteout Stats, así que no lo invento aquí. "
                  "Este pulso solo usa el estado 2087 y la base de tu bot.",
            inline=False,
        )
        await self._send(interaction, embed)

    # -- /transfers --

    @app_commands.command(name="transfers", description="Ventana de transferencias: lo que sí sabemos (sin inventar calendario).")
    async def transfers(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        by_state = await asyncio.to_thread(_member_count_by_state)
        embed = _card("Transferencias — lo que sí sabemos")
        embed.description = (
            "Whiteout Stats **no tiene un endpoint público de ventana de "
            "transferencias**, así que no hay un calendario oficial que copiar. "
            "Lo que Oracle muestra como \"próxima ventana\" es su propia estimación, "
            "no un dato del juego. Aquí no invento fechas."
        )
        if by_state:
            embed.add_field(
                name="Jugadores rastreados por estado (ahora mismo)",
                value="\n".join(f"Estado {kid}: {n} jugadores" for kid, n in by_state),
                inline=False,
            )
        embed.add_field(
            name="Cómo se detecta un cambio de estado",
            value="El sync diario del bot ya detecta cuando un jugador cambia de "
                  "estado y lo avisa en el Sync Log de #alliance-log. "
                  "Para una ventana futura, lo único fiable es el aviso del juego.",
            inline=False,
        )
        await self._send(interaction, embed)

    # -- /hive --

    @app_commands.command(name="hive", description="Colmena de una alianza: miembros con coordenadas y escudo (texto, no imagen).")
    @app_commands.describe(estado="Número del estado, por ejemplo 2087", tag="Tag de la alianza, tal como se escribe")
    async def hive(self, interaction: discord.Interaction, estado: int, tag: str):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(
            f"/alliances/{estado}/{tag}", {"include": "info,roster"}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"la alianza [{tag}] del estado {estado}"))
            return
        info = data.get("info", data)
        roster = data.get("roster", []) or []
        embed = _card(f"Colmena [{info.get('abbr', tag)}] {info.get('name', '')}  •  Estado {estado}")
        embed.description = (
            "Mapa en texto: no genero una imagen falsa de la colmena. "
            "Cada miembro sale con sus coordenadas y su escudo, si Whiteout Stats "
            "lo tiene. Si dice \"sin datos\", es que esa ciudad no se ha escaneado, "
            "no que no tenga escudo."
        )
        # El roster básico no trae x/y ni escudo por miembro; se pide por jugador
        # solo para los primeros 10, para no gastar consultas.
        lineas = []
        for m in sorted(roster, key=lambda x: int(x.get("power") or 0), reverse=True)[:10]:
            fid = m.get("fid") or m.get("chief_id")
            coord, shield = "—", "sin datos"
            if fid:
                st, pdata = await self._get(f"/players/{fid}", {"include": "base"})
                if st == 200 and isinstance(pdata, dict):
                    p = pdata.get("player", pdata)
                    coord = _coords(p)
                    shield = _shield_text(p)
            lineas.append(
                f"**{m.get('nick_name', '?')}** — {_power(m.get('power'))} • {coord} • {shield}"
            )
        if lineas:
            embed.add_field(name="🔝 Top 10 (coordenadas y escudo)", value="\n".join(lineas), inline=False)
        embed.add_field(
            name="Miembros en total",
            value=f"{info.get('count', len(roster))} (aquí solo se muestran los 10 con más poder, "
                  "para no gastar las 5.000 consultas diarias)",
            inline=False,
        )
        await self._send(interaction, embed)

    # -- /tka-oracle (ayuda) --

    @app_commands.command(name="tka-oracle", description="Ayuda: qué hace el módulo TKA Oracle y sus comandos.")
    async def tka_oracle(self, interaction: discord.Interaction):
        embed = _card("TKA Oracle — ayuda")
        embed.description = (
            "Comandos estilo Oracle, con datos públicos de Whiteout Stats. "
            "Todo sale como tarjeta azul hielo de **TKA BOT**.\n\n"
            "• **/jugador** `Zakponeck` — tarjeta de un jugador\n"
            "• **/alianza** `2087` `TKA` — tarjeta de una alianza y su top 10\n"
            "• **/estado** `2087` — resumen del estado y sus tops\n"
            "• **/prep** `2087` — SvS (el detalle por día necesita Frosty $4/mes)\n"
            "• **/find** `Zakponeck` — coordenadas y escudo de un jugador\n"
            "• **/leaderboard** `2087` — top 10 de jugadores por poder\n"
            "• **/top** `2087` — top 10 de alianzas por poder\n"
            "• **/pulse** — resumen del estado 2087 y de la base del bot\n"
            "• **/transfers** — lo que sí sabemos de transferencias (sin inventar fechas)\n"
            "• **/hive** `2087` `TKA` — colmena en texto, con coordenadas y escudo\n\n"
            "Los datos pueden tener hasta 1 hora de retraso y quedan en caché "
            "10 minutos. La llave es la misma de Player Sync (/settings → API Key)."
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(TkaOracle(bot))
