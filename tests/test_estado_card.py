"""Tarjetas de estado estilo Oracle (/estado), cualquier estado, sin pago."""
import io

from PIL import Image

from cogs.tka_oracle import (
    ALLIANCE_MENU_PAGES, STATE_CARD_SAFE_MARGIN, STATE_MENU_PAGES,
    _AllianceMenuView,
    _StateMenuView, _alliance_rows_merged, _alliances_page_text,
    _hive_list_text, _hive_summary, render_hive_map_card,
    render_state_card, render_state_map_card, render_state_page_card)

STATE = {"kid": 2087, "player_count": 4865, "active_30d": 2100,
         "alliance_count": 120, "power": 9_800_000_000,
         "kills": 4_200_000_000, "avg_power": 2_000_000,
         "age_days": 640, "health": "Buena", "power_rank": 300}
ALLIANCES = [{"abbr": "TKA", "name": "TheKingsAssemble", "score": 900_000_000}]
PLAYERS = [{"nick_name": "Ejemplo", "score": 1_040_000_000}]
FACS = [{"x": 588, "y": 327, "level": 4, "state": "protected",
         "owner": {"abbr": "TKA"}},
        {"x": 200, "y": 900, "level": 3, "state": "vulnerable",
         "is_vulnerable": True, "owner": {"abbr": "HTR"}}]


def test_state_info_png_naranja():
    png = render_state_card(STATE, ALLIANCES, PLAYERS, {"name": "Ejemplo"})
    img = Image.open(io.BytesIO(png)).convert("RGB")
    assert img.size == (1600, 900)
    assert any(px[0] > 150 and px[0] > px[1] + 40 for px in img.resize((160, 90)).getdata())


def test_state_info_contenido_en_zona_segura(monkeypatch):
    """Regresión Discord: STATE/AVG POWER/Top Players no tocan bordes."""
    from PIL import ImageDraw

    import cogs.tka_oracle as oracle

    monkeypatch.setattr(
        oracle, "_arena_bg",
        lambda img, W, H: ImageDraw.Draw(img, "RGBA"))
    state = dict(STATE, name="State 2087 Con Nombre Extremadamente Largo",
                 player_count=882, active_30d=554, alliance_count=376,
                 power=300_810_000_000, kills=9_740_000_000,
                 avg_power=341_000_000, age_days=775,
                 opened_on="2024-11-17")
    alliances = [{"abbr": "TKA", "name": "TheKingsAssemble",
                  "score": 72_520_000_000}]
    players = [{"nick_name": "JugadorConNombreExtremadamenteLargo123",
                "score": 1_270_000_000}]
    png = render_state_card(state, alliances, players,
                            {"name": "Presidente Con Nombre Largo"})
    img = Image.open(io.BytesIO(png)).convert("RGB")
    bbox = img.point(lambda px: 255 if px > 12 else 0).getbbox()
    assert STATE_CARD_SAFE_MARGIN >= 88
    assert bbox[0] >= STATE_CARD_SAFE_MARGIN
    assert bbox[2] <= img.width - STATE_CARD_SAFE_MARGIN + 1
    assert bbox[3] <= img.height - 40


def test_state_map_png_instalaciones():
    png = render_state_map_card(2087, FACS)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    assert img.size == (1400, 1080)


def test_state_menu_botones():
    view = _StateMenuView(cog=None, ctx={"kid": 2087}, page="map")
    assert [o.label for o in view.children[0].options] == [
        "Overview", "State vs State", "Preparación SvS", "Boards", "Alliances", "Furnace",
        "Furnace history", "Activity", "Eventos", "Gobierno",
        "Transfers", "Instalaciones", "Historial"]
    assert [b.label for b in view.children[1:]] == ["State info", "State map", "Top 100 web", "Compare web"]
    assert [p[0] for p in STATE_MENU_PAGES] == [
        "overview", "svs", "prep", "boards", "alliances", "furnace",
        "furnace_history", "activity", "events", "government",
        "transfers", "facilities", "history"]


def test_state_page_card_png():
    png = render_state_page_card(
        1359, "Boards", [("Kill Count", [(1, "Ejemplo", "1.2B")]),
                         ("Activity", ["Activos 7d: 100"])])
    assert Image.open(io.BytesIO(png)).size == (1600, 1000)


def _rows(n=32):
    return _alliance_rows_merged(
        [{"rank": i + 1, "abbr": f"A{i}", "name": f"Alianza {i}",
          "score": 1_000_000_000 - i, "members": 90 - i}
         for i in range(n)],
        [{"abbr": "A0", "score": 7_920_000_000}])


def test_alliances_lista_paginada_y_open():
    rows = _rows()
    assert rows[0]["kills"] == 7_920_000_000
    text, page, total = _alliances_page_text(1359, rows, 1)
    assert (page, total) == (1, 3)
    assert "State 1359 — Alliances" in text and "[A15]" in text
    view = _StateMenuView(cog=None, ctx={"kid": 1359,
                                         "alliance_full": rows},
                          page="alliances", alliance_page=1)
    labels = [getattr(c, "label", None) for c in view.children]
    assert labels[1:5] == ["State info", "State map", "Top 100 web", "Compare web"]
    assert "2 / 3" in labels
    sel = view.children[-1]
    assert sel.placeholder == "Open an alliance"
    assert len(sel.options) == 15
    assert sel.options[0].value == "A15"


def test_alliance_view_open_player_y_vuelta():
    actx = {"kid": 1359, "tag": "HFX", "info": {}, "roster_sorted": [
        {"fid": 111, "nick_name": "Uno", "power": 1_800_000_000,
         "furnace_level": 80},
        {"fid": 222, "nick_name": "Dos", "power": 1_500_000_000,
         "furnace_level": 79}]}
    view = _AllianceMenuView(cog=None, actx=actx)
    assert view.children[0].placeholder == "Open a player..."
    assert [o.value for o in view.children[0].options] == ["111", "222"]
    assert [b.label for b in view.children[1:]] == [
        "Overview", "Members", "Boards", "Activity", "Joined",
        "Furnace", "Hive map", "S1359", "Alliances", "Eventos",
        "Composición", "Auditoría", "Historial", "Whiteout Stats web"]
    assert [p[0] for p in ALLIANCE_MENU_PAGES] == [
        "overview", "members", "boards", "activity", "joined",
        "furnace", "hive", "events", "composition", "audit", "history"]


def test_state_boards_selector_y_hive_map():
    view = _StateMenuView(cog=None, ctx={"kid": 1359}, page="boards")
    assert view.children[-1].placeholder == "Open a board"
    assert len(view.children[-1].options) >= 20
    rows = [
        {"name": "Uno", "power": 1_800_000_000, "furnace": 80,
         "x": 750, "y": 481, "shield": "off", "labyrinth": 2100},
        {"name": "Dos", "power": 1_500_000_000, "furnace": 80,
         "x": 752, "y": 483, "shield": "on", "labyrinth": 2000},
        {"name": "Tres", "power": 1_200_000_000, "furnace": 79,
         "x": None, "y": None, "shield": "unknown"}]
    assert _hive_summary(rows) == {
        "total": 3, "open": 1, "shielded": 1, "unknown": 1,
        "located": 2}
    text, page, total = _hive_list_text(1359, "HFX", "HorizonFoxes",
                                        rows, 0, "2 halls")
    assert (page, total) == (0, 1)
    assert "OPEN" in text and "SHIELDED" in text and "UNKNOWN" in text
    assert "no significa sin escudo" in text
    png = render_hive_map_card(1359, "HFX", "HorizonFoxes", rows)
    assert Image.open(io.BytesIO(png)).size == (1400, 1120)
    hive_view = _AllianceMenuView(
        cog=None,
        actx={"kid": 1359, "tag": "HFX", "info": {},
              "roster_sorted": [], "hive_rows": rows},
        page="hive")
    labels = [getattr(c, "label", None) for c in hive_view.children]
    assert "Hive list" in labels and "1 / 1" in labels


def test_alliance_paginas_oracle_simuladas():
    import asyncio
    from cogs.tka_oracle import TkaOracle
    cog = TkaOracle.__new__(TkaOracle)
    roster = [
        {"fid": 100 + i, "nick_name": f"Jugador{i}",
         "power": 1_000_000_000 - i * 10_000_000,
         "kills": 500_000_000 - i, "furnace_level": 80 - (i % 3),
         "alliance_rank": 4 if i < 3 else 3,
         "labyrinth": 2000 - i}
        for i in range(20)]
    actx = {"kid": 1359, "tag": "HFX",
            "info": {"name": "HorizonFoxes", "power": 20_000_000_000,
                     "kills": 7_000_000_000, "count": 92,
                     "leader_name": "Lider", "power_rank": 1},
            "roster": roster, "state_ctx": {"kid": 1359},
            "hive_rows": [
                {"name": "Jugador0", "power": roster[0]["power"],
                 "furnace": 80, "x": 750, "y": 481, "shield": "off"},
                {"name": "Jugador1", "power": roster[1]["power"],
                 "furnace": 80, "x": 752, "y": 483, "shield": "on"}],
            "hive_structures": "2 halls · 2 traps"}
    captured = {}

    class FakeResponse:
        async def defer(self, **kw):
            pass

    class FakeInteraction:
        response = FakeResponse()

        async def edit_original_response(self, content=None,
                                         attachments=None, view=None):
            captured.update(content=content, attachments=attachments,
                            view=view)

    for page in ("overview", "members", "boards", "activity",
                 "joined", "furnace", "hive"):
        asyncio.run(cog._alliance_show(FakeInteraction(), actx, page))
        assert captured["attachments"], page
        assert captured["view"].page == page, page
        labels = [getattr(c, "label", None)
                  for c in captured["view"].children]
        assert "Hive map" in labels and "Open a player..." not in labels
    assert "HorizonFoxes hive" in captured["content"]
    asyncio.run(cog._alliance_show(
        FakeInteraction(), actx, "members", member_page=1))
    assert "Jugador15" in captured["content"]
    asyncio.run(cog._alliance_show(
        FakeInteraction(), actx, "hive", hive_mode="list"))
    assert "Hive map" in [getattr(c, "label", None)
                          for c in captured["view"].children]
