"""Tarjetas de estado estilo Oracle (/estado), cualquier estado, sin pago."""
import io

from PIL import Image

from cogs.tka_oracle import (
    STATE_MENU_PAGES, _StateMenuView, render_state_card,
    render_state_map_card, render_state_page_card)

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


def test_state_map_png_instalaciones():
    png = render_state_map_card(2087, FACS)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    assert img.size == (1400, 1080)


def test_state_menu_botones():
    view = _StateMenuView(cog=None, ctx={"kid": 2087}, page="map")
    assert [o.label for o in view.children[0].options] == [
        "Overview", "Boards", "Alliances", "Furnace",
        "Furnace history", "Activity"]
    assert [b.label for b in view.children[1:]] == ["State info", "State map"]
    assert [p[0] for p in STATE_MENU_PAGES] == [
        "overview", "boards", "alliances", "furnace",
        "furnace_history", "activity"]


def test_state_page_card_png():
    png = render_state_page_card(
        1359, "Boards", [("Kill Count", [(1, "Ejemplo", "1.2B")]),
                         ("Activity", ["Activos 7d: 100"])])
    assert Image.open(io.BytesIO(png)).size == (1600, 1000)
