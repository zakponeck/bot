import sqlite3
import time

from cogs.tka_comandos import MAPA
from cogs.tka_oracle import (
    ALLIANCE_MENU_PAGES, STATE_MENU_PAGES, _alliance_stats_summary,
    _alliance_weakness_lines, _exclusive_ratio_lines, _members_full_summary,
    _merged_notice, _player_fine_lines, _state_history_payload,
    _whiteout_history_record, _whiteout_history_rows)
from cogs.tka_oracle_extra import (
    STATE_CRITERIA, _extra_db, _filter_states, _sort_states, _state_metric)


def test_states_global_criteria_and_filter():
    rows = [
        {"kid": 2087, "name": "A", "power": 100, "troop_power": 30,
         "active_30d": 50, "player_count": 100, "health": 80},
        {"kid": 1359, "name": "B", "power": 90, "troop_power": 10,
         "active_30d": 90, "player_count": 100, "health": 70},
    ]
    assert _state_metric(rows[0], "no_troop_power") == 70
    assert _sort_states(rows, "no_troop_power")[0]["kid"] == 1359
    assert _sort_states(rows, "active_ratio")[0]["kid"] == 1359
    assert [r["kid"] for r in _filter_states(rows, 0, 60)] == [1359]
    assert len(STATE_CRITERIA) >= 12


def test_alliance_composition_and_audit():
    data = {"members": [
        {"nick_name": "Uno", "stats": {
            "troop_power": {"value": 100}, "hero_total_power": {"value": 10},
            "chief_gear_power": {"value": 50}}},
        {"nick_name": "Dos", "stats": {
            "troop_power": {"value": 50}, "hero_total_power": {"value": 20},
            "chief_gear_power": None}},
    ]}
    summary = _alliance_stats_summary(data)
    assert summary["totals"]["troop_power"] == 150
    assert summary["top"]["hero_total_power"] == ("Dos", 20)
    assert any("héroes" in x for x in _alliance_weakness_lines(summary))

    full = {"members_full": [
        {"nick_name": "Uno", "furnace_level": 30, "alliance_rank": 4,
         "x": 1, "y": 2, "shield_endtime": time.time() + 3600,
         "heroes": [{"name": "Mia"}],
         "troops": [{"type": "infantry", "tier": 11}]},
        {"nick_name": "Dos", "furnace_level": 29, "alliance_rank": 3,
         "heroes": [], "troops": []},
    ]}
    audit = _members_full_summary(full)
    assert audit["located"] == 1
    assert audit["shields"]["on"] == 1
    assert audit["no_gear"] == 1 and audit["no_troops"] == 1
    assert audit["troops"]["infantry T11"] == 1


def test_fine_fields_merged_and_ratios():
    player = {"language": "es", "office": 2, "chief_id": 123,
              "burn_endtime": time.time() + 3600,
              "heroes": [{"name": "Mia", "exclusive_gear": {
                  "name": "Arma", "atk_ratio": 1.2, "hp_ratio": 0.8}}]}
    appointments = {"ministers": [{
        "title": "Vice President", "office_id": 2,
        "player": {"chief_id": 123, "nick_name": "Uno"}}]}
    lines = _player_fine_lines(player, appointments)
    assert any("Idioma" in x for x in lines)
    assert any("quemándose" in x for x in lines)
    assert any("Vice President" in x for x in lines)
    assert "ATK 1.2" in _exclusive_ratio_lines(player)[0]
    assert "fusionado en S2087" in _merged_notice(
        {"kid": 2087, "merged_from": 2000}, 2000)


def test_history_and_menu_pages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "db").mkdir()
    assert _whiteout_history_record(
        "state", 2087, _state_history_payload(
            {"kid": 2087, "power": 100, "troop_power": 30}), min_gap=0)
    rows = _whiteout_history_rows("state", 2087)
    assert rows[-1][1]["no_troop_power"] == 70
    assert "history" in [p[0] for p in STATE_MENU_PAGES]
    assert {"composition", "audit", "history"} <= {
        p[0] for p in ALLIANCE_MENU_PAGES}
    assert MAPA["alianza-comparar"][:2] == ("alianza", "comparar")
    assert MAPA["alertas-whiteout"][:2] == ("admin", "alertas-whiteout")


def test_alerts_default_disabled(tmp_path, monkeypatch):
    import cogs.tka_oracle_extra as extra
    monkeypatch.setattr(extra, "DB", str(tmp_path / "users.sqlite"))
    with _extra_db() as conn:
        row = conn.execute(
            "SELECT enabled,estado FROM tka_whiteout_alerts WHERE id=1"
        ).fetchone()
    assert row == (0, 2087)
