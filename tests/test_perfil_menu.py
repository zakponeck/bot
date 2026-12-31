"""Menú de jugador estilo Oracle (/perfil), sin pago."""
import io
import sqlite3

from PIL import Image

from cogs.tka_oracle import (
    PLAYER_MENU_PAGES, TkaOracle, _PlayerMenuView, _avatar_candidates,
    _normalize_avatar_bytes, _valid_avatar_bytes,
    _progression_rows, _redemption_summary,
    render_island_card, render_location_card,
    render_overview_card, render_redemptions_card)

PLAYER = {
    "nick_name": "Ejemplo", "kid": 2087, "fid": 123456789,
    "power": 1_040_000_000, "kills": 799_000_000, "furnace_level": 80,
    "vip": 12, "alliance": {"abbr": "TKA", "name": "TheKingsAssemble"},
    "ranks": {"labyrinth_rank": 5, "migrant_score": 5_424_204},
    "labyrinth": 2047,
}


def test_menu_pages_oracle_sin_pago():
    values = [v for v, _l, _d in PLAYER_MENU_PAGES]
    assert values == ["overview", "heroes", "standings", "history",
                      "redemptions", "events"]
    # Event Scores ya es gratis para toda llave (30 dic); Crowns/Prep no.
    assert not {"crowns", "prep"} & set(values)


def test_menu_view_select_y_default():
    view = _PlayerMenuView(cog=None, ctx={"owner_id": 1}, page="heroes")
    select = view.children[0]
    assert [o.value for o in select.options] == [
        v for v, _l, _d in PLAYER_MENU_PAGES]
    assert [o.value for o in select.options if o.default] == ["heroes"]


def test_render_overview_y_redemptions_png():
    png = render_overview_card(PLAYER, {}, 123456789)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    # Overview ancho estilo Oracle, primero al abrir /perfil.
    assert (img.width, img.height) == (1600, 640)
    colors = img.getcolors(maxcolors=1000000)
    assert any(r > 200 and 80 < g < 180 and b < 60 for _, (r, g, b) in colors)
    summary = {"registered": True, "ok": 40, "failed": 2, "total": 42,
               "recent": [("WOS2027", "SUCCESS", "2026-12-29"),
                          ("VIEJO", "FAILED", "2026-12-20")]}
    png2 = render_redemptions_card("Ejemplo", summary)
    assert Image.open(io.BytesIO(png2)).width == 1200
    # No registrado no truena.
    assert render_redemptions_card("Ejemplo", {})


def test_redemption_summary_local(tmp_path):
    users = tmp_path / "users.sqlite"
    gift = tmp_path / "giftcode.sqlite"
    with sqlite3.connect(users) as conn:
        conn.execute("CREATE TABLE users (fid INTEGER)")
        conn.execute("INSERT INTO users VALUES (123456789)")
    with sqlite3.connect(gift) as conn:
        conn.execute("CREATE TABLE user_giftcodes "
                     "(fid INTEGER, giftcode TEXT, status TEXT, "
                     "last_attempt_at TEXT)")
        conn.executemany(
            "INSERT INTO user_giftcodes VALUES (?,?,?,?)",
            [(123456789, "A", "SUCCESS", "2026-12-29"),
             (123456789, "B", "RECEIVED", "2026-12-28"),
             (123456789, "C", "FAILED", "2026-12-27"),
             (999, "A", "SUCCESS", "2026-12-29")])
    out = _redemption_summary(123456789, str(users), str(gift))
    assert out["registered"] is True
    assert (out["ok"], out["failed"], out["total"]) == (2, 1, 3)
    assert out["recent"][0][0] == "A"
    out2 = _redemption_summary(555, str(users), str(gift))
    assert out2["registered"] is False and out2["total"] == 0


def test_avatar_candidates_api_y_registro_respaldo():
    player = {"avatar_url": "https://cdn.example.com/vieja.png"}
    data = {"player": {"avatar": "https://cdn.example.com/nueva.png"}}
    out = _avatar_candidates(player, data, "https://cdn.example.com/guardada.png")
    assert out == ["https://cdn.example.com/vieja.png",
                   "https://cdn.example.com/nueva.png",
                   "https://cdn.example.com/guardada.png"]
    assert _avatar_candidates({"avatar_url": "no-url"}, {}, None) == []


def test_history_mezcla_poder_previo_no_solo_hoy(tmp_path):
    secrets = tmp_path / "secrets.sqlite"
    changes = tmp_path / "changes.sqlite"
    with sqlite3.connect(changes) as conn:
        conn.execute("CREATE TABLE power_changes (id INTEGER PRIMARY KEY, "
                     "fid INTEGER, old_power INTEGER, new_power INTEGER, "
                     "change_date TEXT)")
        conn.executemany("INSERT INTO power_changes VALUES (?,?,?,?,?)", [
            (1, 123456789, 900_000_000, 950_000_000, "2026-11-01"),
            (2, 123456789, 950_000_000, 1_000_000_000, "2026-12-01"),
            (3, 999, 1, 2, "2026-12-01")])
    rows = _progression_rows(123456789, str(secrets), str(changes))
    powers = [r[1] for r in rows]
    assert powers == [900_000_000, 950_000_000, 1_000_000_000]
    assert rows[-1][0] - rows[0][0] > 29 * 86400


def test_avatar_candidates_formatos_y_validacion():
    out = _avatar_candidates(
        {"avatar_image": "//cdn.example.com/lord.png",
         "avatar": {"url": "https://cdn.example.com/lord2.png"}},
        {"base": {"head_url": "https://cdn.example.com/lord3.png"}},
        "https://cdn.example.com/guardada.png")
    assert out == ["https://cdn.example.com/lord.png",
                   "https://cdn.example.com/lord2.png",
                   "https://cdn.example.com/lord3.png",
                   "https://cdn.example.com/guardada.png"]
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (255, 122, 0)).save(buf, "PNG")
    assert _valid_avatar_bytes(buf.getvalue()) is True
    # HTML/error del CDN no debe bloquear el respaldo guardado.
    assert _valid_avatar_bytes(b"<html>403</html>") is False
    assert _valid_avatar_bytes(b"") is False


def test_botones_oracle_y_mapa_isla():
    ctx = {"owner_id": 1, "player": PLAYER}
    view = _PlayerMenuView(cog=None, ctx=ctx, page="overview")
    labels = [getattr(c, "label", "") for c in view.children]
    assert labels[1:5] == ["S2087", "[TKA] Alliance",
                           "Locate on map", "Island"]
    player = dict(PLAYER, x=435, y=653, shield_endtime=1,
                  ranks={"island_prosperity": 281200,
                         "island_prosperity_rank": 2})
    for render in (render_location_card, render_island_card):
        png = render(player, {}, 123456789)
        assert Image.open(io.BytesIO(png)).size == (1600, 640)


def test_avatar_foto_grande_no_se_rechaza():
    # Foto personalizada >2 MB (ruido PNG): antes se rechazaba y
    # salía la inicial aunque la URL era buena.
    import os
    img = Image.frombytes("RGB", (900, 900), os.urandom(900 * 900 * 3))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    assert len(buf.getvalue()) > 2_000_000
    assert _valid_avatar_bytes(buf.getvalue()) is True

def test_avatar_normaliza_grande_para_arena():
    # WahNah: /jugador sí (miniatura Discord), /arena salía W.
    # La foto bajada en servidor se reduce, no se rechaza.
    img = Image.new("RGB", (2400, 2400), (200, 80, 40))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    out = _normalize_avatar_bytes(buf.getvalue())
    assert out
    pic = Image.open(io.BytesIO(out))
    assert max(pic.size) == 512
    assert _normalize_avatar_bytes(b"<html>no</html>") is None


def test_avatar_respaldo_base_fresco_si_arena_sin_foto():
    import asyncio
    cog = TkaOracle.__new__(TkaOracle)
    cog._stored_avatar_url = lambda fid: None

    async def fake_get(path, params=None, no_cache=False):
        assert path == "/players/343242492"
        assert params == {"include": "base"} and no_cache is True
        return 200, {"player": {
            "avatar_url": "https://cdn.example.com/wahnah.png"}}

    async def fake_fetch(url):
        return b"foto-real" if url.endswith("wahnah.png") else None

    cog._get = fake_get
    cog._fetch_avatar_bytes = fake_fetch
    out = asyncio.run(cog._player_avatar_bytes(
        {"nick_name": "WahNah", "kid": 2087,
         "alliance": {"abbr": "TKA"}}, {}, 343242492))
    assert out == b"foto-real"


def test_avatar_descarga_completa_por_trozos():
    # Regresión WahNah W: content.read(n) devolvía solo el primer
    # trozo y el PNG de 38 KB llegaba truncado. La descarga debe
    # juntar todos los trozos antes de normalizar.
    import asyncio, os
    img = Image.frombytes("RGB", (220, 220), os.urandom(220 * 220 * 3))
    buf = io.BytesIO(); img.save(buf, "PNG")
    raw = buf.getvalue()
    assert len(raw) > 10_000

    class Content:
        async def iter_chunked(self, n):
            for i in range(0, len(raw), 1024):
                yield raw[i:i + 1024]
    class Resp:
        status = 200; content_type = "image/png"; content = Content()
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
    class Session:
        def get(self, url, timeout=None, headers=None): return Resp()
    cog = TkaOracle.__new__(TkaOracle)
    cog._session_for = lambda: Session()
    out = asyncio.run(cog._fetch_avatar_bytes(
        "https://cdn.example.com/wahnah.png"))
    assert out and _valid_avatar_bytes(out)


def test_avatar_logger_llega_a_bot_txt():
    # bot.* hereda handler de log/bot.txt; tka_oracle a secas se
    # descartaba y los avisos TKA avatar nunca se veían.
    from cogs import tka_oracle, tka_comandos
    assert tka_oracle.logger.name == "bot.tka_oracle"
    assert tka_comandos.logger.name == "bot.tka_comandos"
