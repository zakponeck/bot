"""Tarjeta /jugador robusta ante formas de Whiteout Stats.

Caso Josephira420 (FID 308523309, 23 dic 2026): /find respondió con
solo base (682,606, sin escudo escaneado, alianza sin dato), pero
/jugador caía con "No se pudo armar la tarjeta" al incluir
ranks/chief_gear/troops. La causa plausible: troops como LISTA de
filas (forma que _troop_total ya aceptaba) contra el .items() de
dict que asumía /jugador. Estos tests fijan que ninguna forma rara
tumbe la tarjeta completa.
"""
from cogs.tka_oracle import _jugador_embed, _player_from, _troops_lines


def _fields(embed):
    return {f.name: f.value for f in embed.fields}


def test_troops_como_lista_no_rompe():
    raw = [
        {"type": "infantry", "tier": 11, "fire_crystal": 5, "count": 120000},
        {"name": "lancer", "tier": 10, "fc": 4},
        {"type": "marksman", "count": 80000},
        "basura",
        None,
    ]
    lines = _troops_lines(raw)
    assert lines[0] == "infantry: T11 FC5 120,000"
    assert lines[1] == "lancer: T10 FC4"
    assert lines[2] == "marksman: 80,000"
    assert len(lines) == 3


def test_troops_como_dict_sigue_igual():
    raw = {"infantry": {"tier": 11, "fire_crystal": 5},
           "lancer": 50000, "marksman": {"count": 10}}
    assert _troops_lines(raw) == [
        "infantry: T11 FC5", "lancer: 50,000", "marksman: 10"]


def test_troops_formas_raras():
    assert _troops_lines(None) == []
    assert _troops_lines("muchas") == []
    assert _troops_lines(123456) == ["Tropas: 123,456"]
    assert _troops_lines([]) == []
    assert _troops_lines({}) == []


def test_jugador_josephira_troops_lista_sin_alianza_ni_escudo():
    data = {
        "player": {
            "nick_name": "Josephira420", "kid": 2087, "fid": 308523309,
            "power": 374702547, "furnace_level": 38, "kills": 12345,
            "vip": {"level": 9}, "alliance": None,
            "x": 682, "y": 606, "shield_endtime": None,
            "avatar_url": "no-es-url",
        },
        "ranks": {"power_rank": 300, "kills_rank": "450",
                  "leaderboards": [{"name": "pet_power", "state_rank": 12}]},
        "chief_gear": {"hidden": True},
        "troops": [{"type": "infantry", "tier": 11, "fire_crystal": 5,
                    "count": 120000}],
    }
    p = _player_from(data)
    embed = _jugador_embed(p, data, 308523309, "es")
    fields = _fields(embed)
    assert "Josephira420" in embed.title
    assert fields["📍 Coordenadas"] == "(682, 606)"
    assert fields["🏰 Alianza"] == "[—]"
    assert fields["🪖 Tropas"] == "infantry: T11 FC5 120,000"
    assert any("308523309" in v for v in fields.values())
    # Sin escudo escaneado no se inventa campo de escudo.
    assert not any("Escudo" in k for k in fields)


def test_jugador_formas_no_dict_en_todo():
    data = {"player": {
        "nick_name": None, "kid": "2087", "alliance": "ZUO",
        "ranks": [{"board": "power"}], "troops": "muchas",
        "chief_gear": [None, 3, "raro"], "vip": [9],
        "avatar_url": 123, "shield_endtime": 1799999999,
    }}
    p = _player_from(data)
    embed = _jugador_embed(p, data, 1, "es", stats_data={"stats": "raro"})
    assert embed.title
    assert _fields(embed)["🏰 Alianza"] == "[—]"


def test_jugador_normal_dict_sigue_completo():
    data = {
        "player": {"nick_name": "Zakponeck", "kid": 2087, "fid": 343700878,
                   "power": 500000000, "furnace_level": 40, "kills": 999,
                   "vip": 12, "alliance": {"abbr": "TKA", "name": "TheKings"},
                   "x": 1, "y": 2},
        "ranks": {"power_rank": 10},
        "troops": {"infantry": {"tier": 11, "fire_crystal": 6}},
        "chief_gear": {"weapon": {"tier": "legendary", "tier_level": 6,
                                  "stars": 3}},
    }
    embed = _jugador_embed(_player_from(data), data, 343700878, "es")
    fields = _fields(embed)
    assert fields["🏰 Alianza"] == "[TKA] TheKings"
    assert fields["🪖 Tropas"] == "infantry: T11 FC6"
    assert "Arma" in fields["🛡️ Equipo de gobernador"]
