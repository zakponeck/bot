from cogs.tka_oracle_extra import (
    TkaOracleExtra, _nearest_facility, _rank_rows, _state_rows, _weak_gear)


def test_rows_parsers():
    assert _state_rows({"states": [{"kid": 2087}]})[0]["kid"] == 2087
    assert _rank_rows({"boards": {"island_prosperity": [{"score": 5}]}},
                      "island_prosperity")[0]["score"] == 5


def test_nearest_and_weak():
    rows = [{"name": "A", "x": 10, "y": 10}, {"name": "B", "x": 100, "y": 100}]
    assert _nearest_facility(rows, 12, 9)["name"] == "A"
    heroes = [{"name": "Freya", "gear": [
        {"name": "Botas", "refine_level": 8, "enhancement_level": 99},
        {"name": "Guantes", "refine_level": 20, "enhancement_level": 100}]}]
    assert _weak_gear(heroes)[0][3] == "Botas"


def test_commands_registered_no_paid_names():
    names = {c.name for c in TkaOracleExtra.__cog_app_commands__}
    assert {"codigos", "top-estados", "buscar-estados", "top-islas", "isla",
            "casilla", "transferencias", "reclutar", "kvk", "optimizar",
            "reporte", "namewatch-recientes", "tracker", "feedback"} <= names
    assert not any("prep-rating" in n or "chat" in n for n in names)

from cogs.tka_oracle_extra import _oracle_table_sections

def test_oracle_tables_verified_no_invented():
    assert _oracle_table_sections("matchups")[0][1][0][2] == "Pendiente"
    assert "74.6" in str(_oracle_table_sections("prep-rating"))
    assert "Sin endpoint" in str(_oracle_table_sections("tyrant"))
    assert "Sin historial" in str(_oracle_table_sections("faceoff",2087,9999))
    names={c.name for c in TkaOracleExtra.__cog_app_commands__}
    assert "oracle-tablas" in names
