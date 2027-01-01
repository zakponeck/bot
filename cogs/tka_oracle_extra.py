"""Lote gratis estilo Oracle para TKA bot.

Solo usa la API gratuita de Whiteout Stats (a traves del cog TkaOracle,
que ya guarda llave/cache/limites) y datos locales del propio bot.
No incluye funciones de pago: eventos/matchups/prep en vivo (Frosty),
chat mundial, coronas por jugador ni imagen de isla. Prep-rating solo snapshot verificado.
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


STATE_CRITERIA = (
    ("power", "Poder"), ("no_troop_power", "Poder sin tropas"),
    ("active_7d", "Activos 7d"), ("active_14d", "Activos 14d"),
    ("active_30d", "Activos 30d"), ("active_ratio", "Ratio activo 30d"),
    ("player_count", "Jugadores"), ("avg_power", "Poder promedio"),
    ("health", "Salud"), ("power_gain_7d", "Crecimiento 7d"),
    ("tc_pushers_7d", "Empujando horno 7d"), ("age_days", "Edad"),
    ("alliance_count", "Alianzas"), ("kills", "Kills"),
)


def _state_metric(row, criterio):
    if not isinstance(row, dict):
        return 0
    if criterio == "no_troop_power":
        try:
            return max(0, int(row.get("power") or 0) -
                       int(row.get("troop_power") or 0))
        except (TypeError, ValueError):
            return 0
    if criterio == "active_ratio":
        players = row.get("player_count") or 0
        active = row.get("active_30d") or row.get("active_players") or 0
        return active / players if players else 0
    if criterio == "active_30d":
        return row.get("active_30d") or row.get("active_players") or 0
    return row.get(criterio) or 0


def _sort_states(rows, criterio="power"):
    return sorted([r for r in rows or [] if isinstance(r, dict)],
                  key=lambda r: _state_metric(r, criterio), reverse=True)


def _filter_states(rows, poder_min_millones=0, activos_min=0, texto=""):
    q = (texto or "").strip().lower()
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if (r.get("power") or 0) < poder_min_millones * 1_000_000:
            continue
        if (r.get("active_30d") or r.get("active_players") or 0) < activos_min:
            continue
        if q and q not in str(r.get("kid", "")).lower() and \
                q not in str(r.get("name", "")).lower():
            continue
        out.append(r)
    return out


def _state_line(rank, r, criterio="power"):
    metric = _state_metric(r, criterio)
    metric_txt = (f"{metric:.1%}" if criterio == "active_ratio"
                  else _power(metric) if criterio in
                  ("power", "no_troop_power", "avg_power", "kills",
                   "power_gain_7d") else _num(metric))
    return (f"**#{rank} S{r.get('kid', '—')}** — {metric_txt} • "
            f"Poder {_power(r.get('power'))} • sin tropas "
            f"{_power(_state_metric(r, 'no_troop_power'))} • "
            f"activos7/14/30 {_num(r.get('active_7d'))}/"
            f"{_num(r.get('active_14d'))}/{_num(r.get('active_30d') or r.get('active_players'))} • "
            f"salud {r.get('health', '—')} • edad {_num(r.get('age_days'))}d")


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
    c.execute("CREATE TABLE IF NOT EXISTS tka_whiteout_alerts "
              "(id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER NOT NULL DEFAULT 0,"
              "channel_id INTEGER,estado INTEGER,types TEXT,updated_by INTEGER,"
              "updated_at REAL)")
    c.execute("INSERT OR IGNORE INTO tka_whiteout_alerts"
              "(id,enabled,estado,types) VALUES (1,0,2087,"
              "'gobierno,transfers,eventos,instalaciones')")
    return c


# --- Tablas Oracle verificadas (historial propio, sin datos de pago) ---
SVS_TABLE_ROWS = (
    {"season":48,"date":"2027-01-02","opponent":2412,"prep":"2.27B vs 4.41B (snapshot día 5)","castle":"Pendiente","detail":"Prep revisada 2027-01-01; scores Oracle de 2026-12-30"},
    {"season":47,"date":"2026-12-05","opponent":2162,"prep":"6.25B vs 6.34B","castle":"Perdido","detail":"TKA 0:13:18 · GJT 3:46:43"},
    {"season":46,"date":"2026-11-07","opponent":1978,"prep":"6.13B vs 2.37B","castle":"Ganado","detail":"HTR 2:41:10 · TKA 0:28:46"},
    {"season":45,"date":"2026-10-10","opponent":2151,"prep":"3.40B vs 1.31B","castle":"Ganado","detail":"HTR 3:46:20 · TKA 0:10:00"},
    {"season":44,"date":"2026-09-12","opponent":2008,"prep":"Sin dato verificado","castle":"Perdido","detail":"TKA 0:30:44 · OMG 3:46:27"},
)
PREP_RATING_SNAPSHOT_2087 = {
    "rating":74.6,"tier":"Diamond","rank":"687/3,891","rated":216,
    "components":(("Output",76.7),("Depth",88.7),("Commitment",70.6),
                  ("Discipline",62.4),("Results",67.8)),
    "note":"Snapshot Oracle revisado 2027-01-01, temporada final 47; no es en vivo ni fórmula TKA."}

def _oracle_table_sections(opcion, estado=2087, rival=0):
    if estado != 2087:
        return [("Sin historial verificado",[f"S{estado}: no hay semilla TKA verificada","No se inventan matchups ni rating"])]
    if opcion == "rankings":
        rows=[]
        for r in SVS_TABLE_ROWS:
            rows.append((r["season"],f"vs S{r['opponent']} · prep",r["prep"].split(" (")[0]))
        return [("KvK rankings · prep por temporada",rows),
                ("Castillo",[(r["season"],f"vs S{r['opponent']}",r["castle"]) for r in SVS_TABLE_ROWS])]
    if opcion == "faceoff":
        rows=[r for r in SVS_TABLE_ROWS if not rival or r["opponent"]==rival]
        if not rows:
            return [("Faceoff",[f"Sin historial verificado 2087 vs S{rival}"])]
        return [(f"S2087 vs S{r['opponent']} · T{r['season']}",
                 [f"Fecha {r['date']}",f"Prep {r['prep']}",f"Castillo {r['castle']}",r["detail"]])
                for r in rows[:4]]
    if opcion == "prep-rating":
        d=PREP_RATING_SNAPSHOT_2087
        return [("Prep Rating S2087",[f"{d['rating']} {d['tier']} · #{d['rank']}",f"{d['rated']} rated",d["note"]]),
                ("Componentes",[(i+1,k,v) for i,(k,v) in enumerate(d["components"])])]
    if opcion == "tyrant":
        return [("Tyrant",["Sin endpoint gratis documentado","No se inventa ubicación ni estado"])]
    return [("Matchups SvS",[(r["season"],f"{r['date']} vs S{r['opponent']}",r["castle"]) for r in SVS_TABLE_ROWS]),
            ("Prep",[(r["season"],f"vs S{r['opponent']}",r["prep"].split(" (")[0]) for r in SVS_TABLE_ROWS])]

class _OracleTablesView(discord.ui.View):
    def __init__(self,cog,estado,rival,opcion):
        super().__init__(timeout=900);self.cog=cog;self.estado=estado;self.rival=rival
        for label,val in (("Matchups","matchups"),("Rankings","rankings"),("Faceoff","faceoff"),("Prep Rating","prep-rating"),("Tyrant","tyrant")):
            b=discord.ui.Button(label=label,style=discord.ButtonStyle.primary if val==opcion else discord.ButtonStyle.secondary,row=0)
            b.callback=self._make(val);self.add_item(b)
    def _make(self,val):
        async def cb(interaction):
            embed,file=await self.cog._oracle_table_payload(self.estado,self.rival,val)
            await interaction.response.edit_message(embed=embed,attachments=[file] if file else [],view=_OracleTablesView(self.cog,self.estado,self.rival,val))
        return cb


class _AllianceCompareConfirmView(discord.ui.View):
    """Confirmación de costo para comparar composición de 2 alianzas."""

    def __init__(self, cog, owner_id, estado, tag1, tag2, counts):
        super().__init__(timeout=300)
        self.cog, self.owner_id = cog, owner_id
        self.estado, self.tag1, self.tag2 = estado, tag1, tag2
        confirm = discord.ui.Button(
            label=f"Sí, gastar ~{sum(counts)} consultas",
            style=discord.ButtonStyle.danger, row=0)
        confirm.callback = self._confirm
        self.add_item(confirm)
        cancel = discord.ui.Button(
            label="Cancelar", style=discord.ButtonStyle.secondary, row=0)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction):
        return interaction.user.id == self.owner_id

    async def _confirm(self, interaction):
        await self.cog._alianza_comparar_run(
            interaction, self.estado, self.tag1, self.tag2)

    async def _cancel(self, interaction):
        await interaction.response.edit_message(
            embed=_card("Comparación cancelada", "No se gastó cuota."),
            view=None)


class TkaOracleExtra(commands.Cog):
    """Comandos gratis extra estilo Oracle (lote 1)."""

    def __init__(self, bot):
        self.bot = bot
        self._states_cache = {}  # q -> (ts, rows); 12 h, paginado size=96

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

    async def _all_states(self, interaction, texto=""):
        """Todos los estados paginando size=96 (máximo API), caché 12 h."""
        q = (texto or "").strip()
        hit = self._states_cache.get(q)
        if hit and time.time() - hit[0] < 12 * 3600:
            return hit[1], hit[0], True
        cog = self.oracle
        if cog is None:
            await interaction.followup.send(embed=_card(
                "No disponible", "El modulo TKA Oracle no esta cargado."))
            return None, None, False
        rows, page = [], 1
        while page <= 50:
            params = {"page": page, "size": 96, "max_age": 86400}
            if q:
                params["q"] = q
            status, data = await cog._get("/states", params)
            if status != 200:
                await interaction.followup.send(
                    embed=cog._api_error(status, "/states"))
                return None, None, False
            batch = [r for r in _state_rows(data) if isinstance(r, dict)]
            rows.extend(batch)
            # No se usa total/count: su semántica no está documentada y
            # podría ser el tamaño de página. Página corta = fin.
            if len(batch) < 96:
                break
            page += 1
        # Dedupe por kid conservando la primera fila.
        seen, unique = set(), []
        for r in rows:
            kid = r.get("kid")
            if kid in seen:
                continue
            seen.add(kid); unique.append(r)
        now = time.time()
        self._states_cache[q] = (now, unique)
        return unique, now, False

    @app_commands.command(name="top-estados", description="Top estados global paginado por poder, actividad, salud o sin tropas.")
    @app_commands.choices(criterio=[
        app_commands.Choice(name=label, value=value)
        for value, label in STATE_CRITERIA])
    async def top_estados(self, interaction: discord.Interaction,
                          criterio: str = "power", texto: str = ""):
        await interaction.response.defer(thinking=True)
        rows, cached_at, from_cache = await self._all_states(interaction, texto)
        if rows is None:
            return
        rows = _sort_states(rows, criterio)
        lines = [_state_line(i, r, criterio)
                 for i, r in enumerate(rows[:15], 1)]
        age = f"<t:{int(cached_at)}:R>" if cached_at else "ahora"
        await interaction.followup.send(embed=_card(
            f"Top estados global ({len(rows)} estados)",
            "\n".join(lines) or "Sin datos." +
            f"\n\nPaginado size=96 · caché 12 h ({age}"
            + (", desde caché" if from_cache else "") +
            ") · poder sin tropas = cálculo TKA."))

    @app_commands.command(name="buscar-estados", description="Busca estados global por texto, poder, actividad y criterio.")
    @app_commands.choices(criterio=[
        app_commands.Choice(name=label, value=value)
        for value, label in STATE_CRITERIA])
    async def buscar_estados(self, interaction: discord.Interaction,
                             poder_min_millones: int = 0,
                             activos_min: int = 0, texto: str = "",
                             criterio: str = "power"):
        await interaction.response.defer(thinking=True)
        rows, cached_at, from_cache = await self._all_states(interaction, texto)
        if rows is None:
            return
        found = _sort_states(
            _filter_states(rows, poder_min_millones, activos_min, texto),
            criterio)
        lines = [_state_line(i, r, criterio)
                 for i, r in enumerate(found[:20], 1)]
        await interaction.followup.send(embed=_card(
            f"Estados encontrados ({len(found)} de {len(rows)})",
            "\n".join(lines) or "Ninguno con esos filtros en todos los estados." +
            "\n\nBúsqueda global paginada size=96 · caché 12 h."))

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

    @app_commands.command(name="alianza-comparar", description="Compara composición de 2 alianzas; confirma costo por miembro antes.")
    async def alianza_comparar(self, interaction: discord.Interaction,
                               estado: int, tag1: str, tag2: str):
        await interaction.response.defer(thinking=True)
        cog = self.oracle
        if cog is None:
            await interaction.followup.send(embed=_card("No disponible", "TKA Oracle no cargado."))
            return
        counts = []
        for tag in (tag1, tag2):
            status, data = await cog._get_alliance(estado, tag)
            if status != 200 or not isinstance(data, dict):
                await interaction.followup.send(embed=cog._api_error(status, f"[{tag}]"))
                return
            from .tka_oracle import _alliance_parts
            info, roster = _alliance_parts(data)
            counts.append(int(info.get("count") or len(roster) or 0))
        total = sum(counts)
        view = _AllianceCompareConfirmView(
            self, interaction.user.id, estado, tag1, tag2, counts)
        await interaction.followup.send(embed=_card(
            f"Comparar composición [{tag1}] vs [{tag2}] — confirma costo",
            f"Miembros: {counts[0]} + {counts[1]} = **{total}**. "
            f"Costo aprox. **{total} consultas diarias** y resto del minuto "
            "por cada alianza; puede tardar más de 1 minuto entre ambas. "
            "No se pide nada hasta confirmar."), view=view)

    async def _alianza_comparar_run(self, interaction, estado, tag1, tag2):
        await interaction.response.defer()
        from .tka_oracle import (_POWER_STATS, _alliance_stats_summary,
                                 _alliance_weakness_lines)
        summaries = []
        for index, tag in enumerate((tag1, tag2)):
            if index:
                # Cada stats consume el resto del minuto; espera honesta.
                await asyncio.sleep(61)
            status, data = await self.oracle._get(
                f"/alliances/{estado}/{tag}/stats", {"wait": 30},
                no_cache=True)
            if status != 200 or not isinstance(data, dict):
                await interaction.edit_original_response(embed=_card(
                    "Comparación incompleta",
                    f"No pude leer composición de [{tag}] ahora "
                    f"(status {status}). No invento el resultado."),
                    view=None)
                return
            summaries.append(_alliance_stats_summary(data))
        lines = []
        for key, label in _POWER_STATS:
            v1 = summaries[0]["totals"].get(key)
            v2 = summaries[1]["totals"].get(key)
            if v1 is None and v2 is None:
                continue
            winner = tag1 if (v1 or 0) > (v2 or 0) else tag2 if (v2 or 0) > (v1 or 0) else "empate"
            lines.append(f"{label}: **{_power(v1)}** vs **{_power(v2)}** · {winner}")
        lines.append(f"Debilidades [{tag1}]: " + " · ".join(
            _alliance_weakness_lines(summaries[0])))
        lines.append(f"Debilidades [{tag2}]: " + " · ".join(
            _alliance_weakness_lines(summaries[1])))
        await interaction.edit_original_response(embed=_card(
            f"Composición [{tag1}] vs [{tag2}] — Estado {estado}",
            "\n".join(lines) or "Sin stats de miembros todavía."), view=None)

    @app_commands.command(name="alertas-whiteout", description="Alertas Whiteout opt-in: ver/configurar sin activar.")
    @app_commands.choices(accion=[
        app_commands.Choice(name="Ver", value="view"),
        app_commands.Choice(name="Configurar (sin activar)", value="config"),
        app_commands.Choice(name="Desactivar", value="off")])
    @app_commands.default_permissions(administrator=True)
    async def alertas_whiteout(self, interaction: discord.Interaction,
                               accion: str = "view", estado: int = 2087,
                               canal: discord.TextChannel | None = None,
                               tipos: str = "gobierno,transfers,eventos,instalaciones"):
        def work():
            with closing(_extra_db()) as c:
                if accion == "config":
                    c.execute(
                        "UPDATE tka_whiteout_alerts SET enabled=0,channel_id=?,"
                        "estado=?,types=?,updated_by=?,updated_at=? WHERE id=1",
                        (canal.id if canal else None, estado, tipos[:200],
                         interaction.user.id, time.time()))
                elif accion == "off":
                    c.execute(
                        "UPDATE tka_whiteout_alerts SET enabled=0,updated_by=?,"
                        "updated_at=? WHERE id=1",
                        (interaction.user.id, time.time()))
                c.commit()
                return c.execute(
                    "SELECT enabled,channel_id,estado,types FROM "
                    "tka_whiteout_alerts WHERE id=1").fetchone()
        enabled, channel_id, saved_estado, saved_types = await asyncio.to_thread(work)
        await interaction.response.send_message(embed=_card(
            "Alertas Whiteout — opt-in, NO activadas",
            f"Estado guardado: **S{saved_estado}**\n"
            f"Canal guardado: {f'<#{channel_id}>' if channel_id else 'ninguno'}\n"
            f"Tipos: {saved_types}\n"
            f"Activadas: **{'sí' if enabled else 'no'}**\n\n"
            "No hay loop corriendo ni avisos automáticos. Para activarlas "
            "Brandon debe aprobar canal privado y cuota calculada "
            "(gobierno/transfers/eventos/instalaciones)."),
            ephemeral=True)


    async def _oracle_table_payload(self,estado,rival,opcion):
        sections=_oracle_table_sections(opcion,estado,rival)
        title={"matchups":"KvK Matchups","rankings":"KvK Rankings","faceoff":"KvK Faceoff","prep-rating":"Prep Rating","tyrant":"Tyrant"}[opcion]
        lines=[]
        for sec,rows in sections:
            lines.append(f"**{sec}**")
            for row in rows:
                lines.append(" · ".join(str(x) for x in row) if isinstance(row,tuple) else str(row))
        embed=_card(f"{title} — Estado {estado}","\n".join(lines)+"\n\nHistorial verificado TKA/Oracle revisado 2027-01-01; sin datos de pago ni en vivo inventados.")
        file=None
        try:
            from .tka_oracle import render_state_page_card
            png=await asyncio.to_thread(render_state_page_card,estado,title,sections,"Historial verificado TKA · no en vivo")
            if png:
                import io;file=discord.File(io.BytesIO(png),filename="tka-oracle-tabla.png");embed.set_image(url="attachment://tka-oracle-tabla.png")
        except Exception:
            pass
        return embed,file

    @app_commands.command(name="oracle-tablas",description="Tablas Oracle gratis: matchups, rankings, faceoff, prep rating snapshot y tyrant.")
    @app_commands.choices(opcion=[app_commands.Choice(name=x,value=y) for x,y in (("Matchups","matchups"),("Rankings","rankings"),("Faceoff","faceoff"),("Prep Rating","prep-rating"),("Tyrant","tyrant"))])
    async def oracle_tablas(self,interaction:discord.Interaction,opcion:str="matchups",estado:int=2087,rival:int=0):
        await interaction.response.defer(thinking=True)
        embed,file=await self._oracle_table_payload(estado,rival,opcion)
        await interaction.followup.send(embed=embed,file=file,view=_OracleTablesView(self,estado,rival,opcion))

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
