from cogs.tka_oracle import (
    _StateMenuView, _svs_castle_battles, _svs_hms, render_svs_castle_card)


def test_verified_castle_history_seed():
    battles = _svs_castle_battles(2087)
    assert [b["date"] for b in battles] == [
        "2026-12-05", "2026-11-07", "2026-10-10", "2026-09-12"]
    sep = battles[-1]
    rows = {r["tag"]: r["seconds"] for r in sep["alliances"]}
    assert rows == {"OMG": 13587, "TKA": 1844, "HTR": 1672, "CAT": 889}
    assert _svs_hms(rows["TKA"]) == "0:30:44"


def test_castle_card_renders_both_perspectives():
    battle = _svs_castle_battles(2087)[-1]
    for perspective in (2087, 2008):
        png = render_svs_castle_card(battle, perspective)
        assert png and png.startswith(b"\x89PNG") and len(png) > 50_000


def test_future_api_control_times_are_parsed():
    history = {"svs": [{
        "opponent": 2412, "date": "2027-01-02T12:00:00Z",
        "castle": "held",
        "castle_alliances": [
            {"tag": "TKA", "name": "TheKingsAssemble", "kid": 2087,
             "hold_time": "2:31:00"},
            {"tag": "FOL", "name": "FreaksOnLeash", "kid": 2412,
             "seconds": 3600},
        ]}]}
    battles = _svs_castle_battles(2087, history)
    assert battles[0]["opponent"] == 2412
    assert battles[0]["alliances"][0]["seconds"] == 9060


def test_state_svs_view_has_selector_and_buttons():
    ctx = {"kid": 2087, "history": None, "boards_cache": {}}
    view = _StateMenuView(object(), ctx, "svs")
    labels = [getattr(item, "label", None) for item in view.children]
    placeholders = [getattr(item, "placeholder", None) for item in view.children]
    assert "Abrir batalla del castillo" in placeholders
    assert "Última batalla" in labels
    assert "Ver como S2162" in labels
    assert "Abrir S2087" in labels
    assert "Abrir S2162" in labels
