"""Lote gratis estilo Oracle para TKA bot.

Solo usa la API gratuita de Whiteout Stats (a traves del cog TkaOracle,
que ya guarda llave/cache/limites) y datos locales del propio bot.
No incluye funciones de pago: eventos/matchups/prep en vivo (Frosty),
chat mundial, prep-rating, coronas por jugador ni imagen de isla.
"""
import asyncio
import os
import sqlite3
import time
from contextlib import closing

import discord
from discord import app_commands
from discord.ext import commands

ORANGE = 0xFF7A00
FOOTER = "TKA BOT • Gratis • Whiteout Stats/local, puede llevar retraso"
DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "db", "users.sqlite")
GIFT_DB = os.path.join(os.path.dirname(DB), "giftcode.sqlite")
CHANGES_DB = os.path.join(os.path.dirname(DB), "changes.sqlite")


def _num(v):
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return "—"


def _power(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return "—"
    if n >= 1_000_000_000:
        return f"{n/1e9:.2f}B"
    if n >= 1_000_000:
        return f"{n/1e6:.2f}M"
    return f"{n:,}" if n > 0 else "—"


def _card(title, description=""):
    e = discord.Embed(title=f"🟠 {title}", description=description[:4096],
                      color=ORANGE)
    e.set_footer(text=FOOTER)
    return e


def _rows_from(data, *keys):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k]
        # boards: {board: [rows]} o {boards:{...}}
        boards = data.get("boards")
        if isinstance(boards, dict):
            for v in boards.values():
                if isinstance(v, list):
                    return v
    return []


def _state_rows(data):
    return _rows_from(data, "states", "results", "items", "data")


def _rank_rows(data, board=None):
    if isinstance(data, dict) and isinstance(data.get("boards"), dict) and board:
        v = data["boards"].get(board)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            return _rows_from(v, "rows", "players", "ranks", "top")
    return _rows_from(data, "rows", "players", "ranks", "top", "leaderboard")


def _facility_rows(data):
    return _rows_from(data, "facilities", "results", "items")


def _nearest_facility(rows, x, y):
    def dist(r):
        try:
            return (int(r.get("x")) - x) ** 2 + (int(r.get("y")) - y) ** 2
        except (TypeError, ValueError):
            return 10 ** 18
    return min(rows, key=dist) if rows else None


def _weak_gear(heroes):
    """Piezas mas debiles por maestria (refine) y mejora (+N)."""
    out = []
    for h in heroes or []:
        if not isinstance(h, dict):
            continue
        for g in h.get("gear") or []:
            if not isinstance(g, dict):
                continue
            try:
                refine = int(g.get("refine_level") or 0)
            except (TypeError, ValueError):
                refine = 0
            try:
                enh = int(g.get("enhancement_level") or 0)
            except (TypeError, ValueError):
                enh = 0
            out.append((refine, enh, h.get("name") or "Heroe",
                        g.get("name") or g.get("slot") or "Pieza"))
    return sorted(out)


def _local_codes(limit=12):
    try:
        with closing(sqlite3.connect(GIFT_DB, timeout=30)) as c:
            cols = [r[1] for r in c.execute("PRAGMA table_info(gift_codes)")]
            if "giftcode" not in cols:
                return []
            date_col = "date" if "date" in cols else "rowid"
            status = "validation_status" if "validation_status" in cols else "''"
            return c.execute(
                f"SELECT giftcode,{date_col},{status} FROM gift_codes "
                f"ORDER BY {date_col} DESC LIMIT ?", (limit,)).fetchall()
    except sqlite3.Error:
        return []


def _recent_name_changes(limit=15):
    try:
        with closing(sqlite3.connect(CHANGES_DB, timeout=30)) as c:
            return c.execute(
                "SELECT fid,old_nickname,new_nickname,change_date "
                "FROM nickname_changes ORDER BY change_date DESC LIMIT ?",
                (limit,)).fetchall()
    except sqlite3.Error:
        return []


def _extra_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS tka_feedback "
              "(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,"
              "texto TEXT,ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS tka_recruiting "
              "(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,"
              "estado INTEGER,alianza TEXT,texto TEXT,ts REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS tka_watchlist "
              "(fid INTEGER PRIMARY KEY,label TEXT,added_by INTEGER,"
              "added_at REAL,last_json TEXT,last_checked REAL)")
    return c


class TkaOracleExtra(commands.Cog):
    """Comandos gratis extra estilo Oracle (lote 1)."""

    def __init__(self, bot):
        self.bot = bot

    @property
    def oracle(self):
        return self.bot.get_cog("TkaOracle")

    async def _get(self, interaction, path, params=None):
        cog = self.oracle
        if cog is None:
            await interaction.followup.send(
                embed=_card("No disponible", "El modulo TKA Oracle no esta cargado."))
            return None, None
        status, data = await cog._get(path, params or {})
        if status != 200:
            await interaction.followup.send(embed=cog._api_error(status, path))
            return status, None
        return status, data

    async def _player(self, interaction, jugador, include="base,ranks,heroes"):
        cog = self.oracle
        fid, error, _note = await cog._resolve_fid(jugador, "es")
        if error:
            await interaction.followup.send(embed=_card("No lo encontre", error))
            return None, None
        status, data = await self._get(
            interaction, f"/players/{fid}", {"include": include})
        if data is None:
            return fid, None
        p = data.get("player") if isinstance(data, dict) else None
        return fid, (p if isinstance(p, dict) else data)

    @app_commands.command(name="codigos", description="Códigos de regalo recientes registrados por TKA bot.")
    async def codigos(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        rows = await asyncio.to_thread(_local_codes)
        if not rows:
            await interaction.followup.send(embed=_card(
                "Codigos", "No hay codigos registrados localmente todavia."))
            return
        lines = [f"• `{code}` — {date or 'sin fecha'}"
                 + (f" • {status}" if status else "")
                 for code, date, status in rows]
        await interaction.followup.send(embed=_card(
            "Codigos recientes", "\n".join(lines) +
            "\n\nRegistro local de TKA bot; no toca la fuente de codigos."))

    @app_commands.command(name="top-estados", description="Top estados por poder o actividad (API gratis).")
    @app_commands.choices(criterio=[
        app_commands.Choice(name="Poder", value="power"),
        app_commands.Choice(name="Actividad 30d", value="active_30d"),
        app_commands.Choice(name="Jugadores", value="player_count")])
    async def top_estados(self, interaction: discord.Interaction,
                          criterio: str = "power"):
        await interaction.response.defer(thinking=True)
        _s, data = await self._get(interaction, "/states",
                                   {"page": 1, "size": 100})
        if data is None:
            return
        rows = [r for r in _state_rows(data) if isinstance(r, dict)]
        rows.sort(key=lambda r: r.get(criterio) or 0, reverse=True)
        lines = []
        for i, r in enumerate(rows[:15], 1):
            lines.append(f"**#{i} S{r.get('kid','—')}** — "
                         f"Poder {_power(r.get('power'))} • "
                         f"Activos30d {_num(r.get('active_30d') or r.get('active_players'))} • "
                         f"Jugadores {_num(r.get('player_count'))} • "
                         f"Edad {_num(r.get('age_days'))}d")
        await interaction.followup.send(embed=_card(
            "Top estados", "\n".join(lines) or "Sin datos."))

    @app_commands.command(name="buscar-estados", description="Busca estados por rango de poder/actividad (API gratis).")
    async def buscar_estados(self, interaction: discord.Interaction,
                             poder_min_millones: int = 0,
                             activos_min: int = 0):
        await interaction.response.defer(thinking=True)
        _s, data = await self._get(interaction, "/states",
                                   {"page": 1, "size": 100})
        if data is None:
            return
        rows = [r for r in _state_rows(data) if isinstance(r, dict)
                and (r.get("power") or 0) >= poder_min_millones * 1_000_000
                and (r.get("active_30d") or r.get("active_players") or 0) >= activos_min]
        rows.sort(key=lambda r: r.get("power") or 0, reverse=True)
        lines = [f"**S{r.get('kid','—')}** — {_power(r.get('power'))} • "
                 f"activos {_num(r.get('active_30d') or r.get('active_players'))} • "
                 f"salud {r.get('health','—')}" for r in rows[:20]]
        await interaction.followup.send(embed=_card(
            f"Estados encontrados ({len(rows)})",
            "\n".join(lines) or "Ninguno con esos filtros en la primera pagina."))

    @app_commands.command(name="top-islas", description="Top isla/prosperidad de un estado (sin imagen de isla).")
    async def top_islas(self, interaction: discord.Interaction, estado: int = 2087):
        await interaction.response.defer(thinking=True)
        _s, data = await self._get(
            interaction, f"/states/{estado}/ranks",
            {"board": "island_prosperity", "limit": 15})
        if data is None:
            return
        rows = _rank_rows(data, "island_prosperity")
        lines = [f"**#{i} {r.get('nick_name') or r.get('name') or '—'}** — "
                 f"{_num(r.get('score') or r.get('value'))}"
                 for i, r in enumerate(rows[:15], 1) if isinstance(r, dict)]
        await interaction.followup.send(embed=_card(
            f"Top islas — Estado {estado}",
            ("\n".join(lines) or "Sin datos.") +
            "\n\nLa imagen/layout de la isla no viene en la API gratis."))

    @app_commands.command(name="isla", description="Prosperidad y rango de isla de un jugador (sin imagen).")
    async def isla(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        fid, p = await self._player(interaction, jugador, "base,ranks")
        if p is None:
            return
        ranks = p.get("ranks") or {}
        board = next((b for b in ranks.get("leaderboards") or []
                      if "island" in str(b.get("name", "")).lower()), {})
        await interaction.followup.send(embed=_card(
            f"Isla — {p.get('nick_name') or fid}",
            f"Prosperidad: **{_num(board.get('value'))}**\n"
            f"Rango estado: **#{board.get('state_rank','—')}**\n\n"
            "La imagen de instalaciones no esta en la API gratis; no la invento."))

    @app_commands.command(name="casilla", description="Que hay cerca de una coordenada: instalacion mas cercana del estado.")
    async def casilla(self, interaction: discord.Interaction, estado: int,
                      x: int, y: int):
        await interaction.response.defer(thinking=True)
        _s, data = await self._get(interaction, f"/states/{estado}/facilities",
                                   {"wait": 5})
        if data is None:
            return
        rows = [r for r in _facility_rows(data) if isinstance(r, dict)]
        near = _nearest_facility(rows, x, y)
        if not near:
            await interaction.followup.send(embed=_card("Casilla", "Sin instalaciones."))
            return
        owner = near.get("owner") or {}
        await interaction.followup.send(embed=_card(
            f"Casilla ({x}, {y}) — Estado {estado}",
            f"Instalacion mas cercana: **{near.get('name','—')}** "
            f"Nv.{near.get('level','—')} en ({near.get('x')}, {near.get('y')})\n"
            f"Dueno: [{owner.get('abbr','—')}] {owner.get('name','—')}\n"
            f"Estado: {near.get('state','—')} • Buff: "
            f"{(near.get('buff') or {}).get('name','—')}\n\n"
            "La API gratis no dice que jugador ocupa una casilla exacta."))

    @app_commands.command(name="transferencias", description="Transferencias gratis: reales in/out, meses, grupo, guia, top migrant y reclutamiento.")
    @app_commands.choices(opcion=[
        app_commands.Choice(name="Guia", value="guide"),
        app_commands.Choice(name="Top migrant del estado", value="leading"),
        app_commands.Choice(name="Reclutamiento local", value="recruiting"),
        app_commands.Choice(name="Pases (honesto)", value="passes"),
        app_commands.Choice(name="Entraron (real)", value="in"),
        app_commands.Choice(name="Salieron (real)", value="out"),
        app_commands.Choice(name="Meses", value="months"),
        app_commands.Choice(name="Grupo completo", value="group")])
    async def transferencias(self, interaction: discord.Interaction,
                             opcion: str = "guide", estado: int = 2087, mes: str = "latest"):
        await interaction.response.defer(thinking=True)
        if opcion == "guide":
            text = ("Desde el update Whiteout Stats 30 dic, la API gratis si da "
                    "transfers reales in/out, meses y grupo. Leading/Ordinary y "
                    "pases siguen sin venir gratis; no inventa calendario ni "
                    "prediccion oficial. Usa Entraron/Salieron/Meses/Grupo.")
            await interaction.followup.send(embed=_card("Transferencias — guia", text))
            return
        if opcion == "passes":
            await interaction.followup.send(embed=_card(
                "Pases de transferencia",
                "El costo en pases por jugador no viene en la API gratis. "
                "Usa /perfil para ver Transfer Score y rango del estado."))
            return
        if opcion == "recruiting":
            def load():
                with closing(_extra_db()) as c:
                    return c.execute(
                        "SELECT estado,alianza,texto,ts FROM tka_recruiting "
                        "ORDER BY ts DESC LIMIT 10").fetchall()
            rows = await asyncio.to_thread(load)
            lines = [f"**S{e} [{a}]** {t}" for e, a, t, _ts in rows]
            await interaction.followup.send(embed=_card(
                "Reclutamiento local",
                "\n".join(lines) or "Sin anuncios. Publica con /reclutar."))
            return
        if opcion in ("in", "out", "months", "group"):
            if opcion == "months":
                _s, data = await self._get(interaction, f"/states/{estado}/transfers", {"max_age": 86400})
                if data is None: return
                rows = data.get("transfers") or []
                lines=[]
                for r in rows[:15]:
                    if isinstance(r,dict):
                        t=r.get("totals") or {};g=r.get("group") or {}
                        lines.append(f"**{r.get('name') or r.get('month')}** ({r.get('month')}) · in {t.get('in','—')} / out {t.get('out','—')} · neto {t.get('net','—')} · grupo {g.get('group','—')}")
                await interaction.followup.send(embed=_card(f"Transfers meses — Estado {estado}", "\n".join(lines) or "Sin meses registrados."))
                return
            _s, data = await self._get(interaction, f"/states/{estado}/transfers/{mes}", {"max_age": 3600})
            if data is None: return
            totals=data.get("totals") or {};group=data.get("group") or {}
            if opcion == "group":
                if not group.get("group"):
                    await interaction.followup.send(embed=_card("Grupo de transferencia", "La API no conoce el grupo de ese mes/estado."));return
                month=data.get("month") or mes
                _s, gdata = await self._get(interaction, f"/transfers/{month}/groups/{group['group']}", {"max_age": 3600})
                if gdata is None: return
                rows=(gdata.get("in") or [])+(gdata.get("out") or []) or gdata.get("transfers") or gdata.get("players") or []
                rows=sorted([r for r in rows if isinstance(r,dict)],key=lambda r:r.get("power") or 0,reverse=True)
                lines=[f"**{r.get('nick_name') or '?'}** · {_power(r.get('power'))} · S{r.get('from_state','—')}→S{r.get('to_state','—')}" for r in rows[:20]]
                await interaction.followup.send(embed=_card(f"Grupo {group['group']} — {month}", "\n".join(lines) or "Sin movimientos en el grupo."));return
            rows=[r for r in (data.get(opcion) or []) if isinstance(r,dict)]
            lines=[f"**{r.get('nick_name') or '?'}** · {_power(r.get('power'))} · horno {r.get('furnace_level','—')} · S{r.get('from_state','—')}→S{r.get('to_state','—')}" for r in rows[:20]]
            title="Entraron" if opcion=="in" else "Salieron"
            await interaction.followup.send(embed=_card(f"{title} — Estado {estado} {data.get('month') or mes}", f"In {totals.get('in','—')} ({_power(totals.get('power_in'))}) · Out {totals.get('out','—')} ({_power(totals.get('power_out'))}) · Neto {totals.get('net','—')}\n"+"\n".join(lines)+"\n\nSolo lo ya detectado; no fuerza escaneo completo."))
            return
        _s, data = await self._get(
            interaction, f"/states/{estado}/ranks",
            {"board": "migrant_score", "limit": 15})
        if data is None:
            return
        rows = _rank_rows(data, "migrant_score")
        lines = [f"**#{i} {r.get('nick_name') or '—'}** — "
                 f"{_num(r.get('score') or r.get('value'))}"
                 for i, r in enumerate(rows[:15], 1) if isinstance(r, dict)]
        await interaction.followup.send(embed=_card(
            f"Top migrant — Estado {estado}", "\n".join(lines) or "Sin datos."))

    @app_commands.command(name="reclutar", description="Publica reclutamiento de transferencia en TKA (local).")
    async def reclutar(self, interaction: discord.Interaction, estado: int,
                       alianza: str, texto: str):
        def save():
            with closing(_extra_db()) as c:
                c.execute("INSERT INTO tka_recruiting(user_id,estado,alianza,texto,ts) "
                          "VALUES (?,?,?,?,?)",
                          (interaction.user.id, estado, alianza[:20],
                           texto[:300], time.time()))
                c.commit()
        await asyncio.to_thread(save)
        await interaction.response.send_message(embed=_card(
            "Reclutamiento publicado", f"S{estado} [{alianza}] {texto[:300]}"))

    @app_commands.command(name="kvk", description="KvK/SvS gratis: historial del estado.")
    async def kvk(self, interaction: discord.Interaction, estado: int = 2087):
        await interaction.response.defer(thinking=True)
        _s, data = await self._get(interaction, f"/states/{estado}/svs/history")
        if data is None:
            return
        rows = _rows_from(data, "svs", "history", "rows")
        lines = []
        for r in rows[:10]:
            if isinstance(r, dict):
                king = (r.get("king") or {}).get("name") if isinstance(r.get("king"), dict) else None
                lines.append(f"**S{r.get('season','—')} vs {r.get('opponent','—')}** — "
                             f"prep {r.get('prep','—')} • castillo {r.get('castle','—')}"
                             + (f" • rey {king}" if king else ""))
        await interaction.followup.send(embed=_card(
            f"KvK historial — Estado {estado}",
            "\n".join(lines) or "Sin historial."))

    @app_commands.command(name="optimizar", description="Piezas de heroe mas debiles para mejorar primero.")
    async def optimizar(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        fid, p = await self._player(interaction, jugador, "base,heroes")
        if p is None:
            return
        weak = _weak_gear(p.get("heroes") or [])
        lines = [f"• **{hero} — {piece}**: maestria Nv.{refine}, mejora +{enh}"
                 for refine, enh, hero, piece in weak[:10]]
        await interaction.followup.send(embed=_card(
            f"Optimizar — {p.get('nick_name') or fid}",
            "\n".join(lines) or "Sin equipo de heroes escaneado."))

    @app_commands.command(name="reporte", description="Reporte corto de jugador: poder, ranks y pieza debil.")
    async def reporte(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        fid, p = await self._player(interaction, jugador, "base,ranks,heroes")
        if p is None:
            return
        ranks = p.get("ranks") or {}
        weak = _weak_gear(p.get("heroes") or [])
        weak_text = (f"{weak[0][2]} — {weak[0][3]} Nv.{weak[0][0]}"
                     if weak else "sin datos")
        await interaction.followup.send(embed=_card(
            f"Reporte — {p.get('nick_name') or fid}",
            f"Poder **{_power(p.get('power'))}** (#{ranks.get('power_rank','—')}) • "
            f"Kills **{_num(p.get('kills'))}** (#{ranks.get('kills_rank','—')})\n"
            f"Horno {p.get('furnace_level','—')} • Laberinto "
            f"{_num(ranks.get('labyrinth'))} (#{ranks.get('labyrinth_rank','—')})\n"
            f"Transfer {_num(ranks.get('migrant_score'))} "
            f"(#{ranks.get('migrant_rank','—')})\nPieza debil: {weak_text}"))

    @app_commands.command(name="namewatch-recientes", description="Cambios de nombre recientes registrados por TKA.")
    async def namewatch_recientes(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        rows = await asyncio.to_thread(_recent_name_changes)
        lines = [f"• `{old}` ➜ `{new}` — {date} (FID {fid})"
                 for fid, old, new, date in rows]
        await interaction.followup.send(embed=_card(
            "Namewatch recientes",
            "\n".join(lines) or "Sin cambios registrados todavia."))

    @app_commands.command(name="tracker", description="Tracker local TKA: ver/agregar/quitar vigilados.")
    @app_commands.choices(accion=[
        app_commands.Choice(name="Ver", value="view"),
        app_commands.Choice(name="Agregar FID", value="add"),
        app_commands.Choice(name="Quitar FID", value="remove")])
    @app_commands.default_permissions(administrator=True)
    async def tracker(self, interaction: discord.Interaction, accion: str = "view",
                      fid: int = 0, etiqueta: str = ""):
        def work():
            with closing(_extra_db()) as c:
                if accion == "add" and fid:
                    c.execute("INSERT OR REPLACE INTO tka_watchlist"
                              "(fid,label,added_by,added_at) VALUES (?,?,?,?)",
                              (fid, etiqueta[:60], interaction.user.id, time.time()))
                elif accion == "remove" and fid:
                    c.execute("DELETE FROM tka_watchlist WHERE fid=?", (fid,))
                c.commit()
                return c.execute("SELECT fid,label,last_checked FROM tka_watchlist "
                                 "ORDER BY added_at DESC LIMIT 20").fetchall()
        rows = await asyncio.to_thread(work)
        lines = [f"• `{f}` {label or ''}" for f, label, _lc in rows]
        await interaction.response.send_message(embed=_card(
            "Tracker TKA", "\n".join(lines) or "Sin vigilados."),
            ephemeral=True)

    @app_commands.command(name="feedback", description="Manda una idea o fallo para TKA bot (queda local).")
    async def feedback(self, interaction: discord.Interaction, texto: str):
        def save():
            with closing(_extra_db()) as c:
                c.execute("INSERT INTO tka_feedback(user_id,texto,ts) VALUES (?,?,?)",
                          (interaction.user.id, texto[:500], time.time()))
                c.commit()
        await asyncio.to_thread(save)
        await interaction.response.send_message(embed=_card(
            "Feedback guardado", texto[:500]), ephemeral=True)


async def setup(bot):
    await bot.add_cog(TkaOracleExtra(bot))
