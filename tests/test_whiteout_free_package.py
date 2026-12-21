"""Paquete gratis Whiteout Stats: helpers puros, sin red ni Discord en vivo."""
import pathlib

from cogs.tka_oracle import (
    _BOARD_LABELS, _PLAYER_BOARDS, _alliance_trend, _embed_plain_text,
    _embed_text_len, _facility_line, _latest_king,
    _power_breakdown_lines, _sanitize_embed, _state_diagnosis,
    _state_health_fields, _card,
)

SRC = pathlib.Path("cogs/tka_oracle.py").read_text(encoding="utf-8")


def test_removed_features_stay_removed():
    assert "svs-faceoff" not in SRC
    assert 'name="mejoras"' not in SRC


def test_new_commands_registered():
    for name in ("poder", "instalaciones", "svs-historial", "api-uso"):
        assert f'name="{name}"' in SRC
    # Endpoints gratuitos documentados; nada de Frosty nuevo.
    for path in ("/stats", "/facilities", "/svs/history", '"/usage"'):
        assert path in SRC
    assert "/events" not in SRC


def test_power_breakdown():
    data = {"stats": {
        "troop_power": {"value": 26153914, "rank": 730},
        "pet_power": {"value": 2804100, "rank": 655},
        "expert_power": None,
    }}
    lines = _power_breakdown_lines(data)
    assert any("Tropas" in x and "#730" in x for x in lines)
    assert any("Mascotas" in x for x in lines)
    assert not any("Expertos" in x for x in lines)
    assert _power_breakdown_lines({"stats": None}) == []
    assert _power_breakdown_lines(None) == []


def test_facility_line():
    line = _facility_line({
        "name": "Lv. 4 Defense Facility", "x": 588, "y": 327,
        "state": "vulnerable", "is_vulnerable": True,
        "owner": {"abbr": "RES"},
        "buff": {"name": "Troops' Defense", "pct": 8.0},
        "end_time": 1796360687,
    })
    assert "[RES]" in line and "VULNERABLE" in line and "(588, 327)" in line
    assert "Troops' Defense +8.0%" in line


def test_state_health_fields():
    embed = _card("Estado 2087")
    _state_health_fields(embed, {
        "health": 82, "active_7d": 400, "active_14d": 450, "active_30d": 480,
        "located": 500, "player_count": 1000, "power": 100_000_000,
        "power_gain_7d": 2_000_000, "tc_pushers_7d": 40,
        "power_rank": 12, "activity_rank": 34,
        "opened_on": "2024-01-15", "age_days": 700,
        "gov_power": 5_000_000, "alliance_power": 80_000_000,
        "alliance_kills": 9_000_000, "troop_power": 30_000_000,
        "hero_total": 20_000_000, "pet_power": 3_000_000,
    }, alliance_rows=[{"abbr": "TKA", "score": 40_000_000},
                      {"abbr": "HTR", "score": 24_000_000},
                      {"abbr": "HOP", "score": 8_000_000}],
        king={"name": "Rey", "alliance": "TKA"},
        meta={"cached_at": 1797411600, "fresh": True})
    names = [f.name for f in embed.fields]
    text = "\n".join(f"{f.name}: {f.value}" for f in embed.fields)
    assert any("Diagnóstico" in n for n in names)
    assert "Muy activo" in text and "80.0%" in text
    assert "escala no publicada" in text
    assert "Sin subir en 30d" in text and "20 (4.0%" in text
    assert "+2.04% vs hace 7d" in text
    assert "2024-01-15" in text and "Frescura" in text
    assert "👑 Rey [TKA]" in text
    assert "top 1: 50.0%" in text and "top 3: 90.0%" in text
    assert "Totales estratégicos" in text and "Tropas" in text
    assert len(embed.fields) <= 25


def test_state_diagnosis_and_king_and_trend():
    assert "Poco activo" in _state_diagnosis(
        {"located": 100, "active_7d": 10, "active_30d": 20})
    assert _state_diagnosis({"located": 0, "active_7d": 0}) == ""
    history = {"svs": [{"king": None},
                       {"king": {"name": "Ana", "alliance": "ZUO"}}]}
    assert _latest_king(history)["name"] == "Ana"
    rows = [("TKA", 97, 110, 1, 40)]
    lines, save = _alliance_trend(rows, None, 1_000_000)
    assert save and "Foto guardada" in lines[0]
    prev = {"ts": 1_000_000 - 7 * 86400, "rows": {"TKA": [95, 100]}}
    lines, save = _alliance_trend(rows, prev, 1_000_000)
    assert save and "95→97 (+2)" in lines[0] and "+10.00%" in lines[0]


def test_board_choices_within_discord_limit():
    assert len(_PLAYER_BOARDS) <= 25
    assert "pet_power" in _PLAYER_BOARDS
    assert "master_power" in _PLAYER_BOARDS
    assert "migrant_score" in _PLAYER_BOARDS
    assert all(k in _BOARD_LABELS for k in _PLAYER_BOARDS)

def test_full_player_card_embed_fits_discord_limit():
    # Boruta4: tarjeta completa con varios campos de 1024 pasaba de
    # 6000 caracteres totales y Discord rechazaba el embed entero.
    embed = _card("Boruta4  •  Estado 2087")
    embed.set_thumbnail(url="no-es-url")
    for i in range(14):
        embed.add_field(name=f"Campo corto número {i}", value="123,456,789 · dato completo del jugador", inline=True)
    for name in ("Otros ranks", "Tropas", "Equipo del jefe", "Desglose", "Duplicado"):
        embed.add_field(name=name, value="x" * 1024, inline=False)
    embed.add_field(name="FID", value="`123456789`", inline=False)
    assert _embed_text_len(embed) > 6000
    clean = _sanitize_embed(embed)
    assert _embed_text_len(clean) <= 6000
    assert len(clean.fields) == len(embed.fields)
    assert clean.fields[-1].value == "`123456789`"
    assert not clean.thumbnail.url
    plain = _embed_plain_text(clean)
    assert "Boruta4" in plain and "FID" in plain and "123456789" in plain


def test_documented_wrapper_shapes():
    from cogs.tka_oracle import (
        _alliance_parts, _chief_gear_hidden, _parse_chief_gear,
        _parse_heroes, _player_from, _prep_countdown_field, _card,
        _latest_svs_row,
    )
    # Alianza documentada {alliance, members}, no {info, roster}
    info, roster = _alliance_parts({
        "alliance": {"abbr": "TKA", "name": "TheKingsAssemble",
                     "power": 69_480_000_000, "count": 96,
                     "leader_name": "Zakponeck", "power_rank": 1},
        "members": [{"nick_name": "WahNah", "power": 1_070_000_000,
                     "furnace_level": 55}]})
    assert info["power"] == 69_480_000_000 and len(roster) == 1
    # Equipo documentado {hidden, items:[slot,quality,tier,star]}
    player = _player_from({"player": {"nick_name": "Zakponeck"},
                           "chief_gear": {"hidden": False, "items": [
                               {"slot": "cap", "name": "Cap", "quality": "legendary",
                                "tier": 6, "star": 3, "strength_level": 3},
                               {"slot": "weapon", "name": "Sword",
                                "quality": "mythic", "tier": 6, "star": 2}]},
                           "heroes": [{"name": "Molly", "level": 80,
                                       "star": 5, "skill_levels": []}]})
    pieces = _parse_chief_gear(player)
    assert len(pieces) == 2 and pieces[0]["slot"] == "weapon"
    assert not _chief_gear_hidden(player)
    assert _chief_gear_hidden({"chief_gear": {"hidden": True, "items": []}})
    assert _parse_chief_gear({"chief_gear": {"hidden": True, "items": []}}) == []
    heroes = _parse_heroes(player)
    assert heroes and heroes[0]["name"] == "Molly"
    # Prep: historial pasado se etiqueta último, no próxima batalla
    embed = _card("SvS")
    history = {"svs": [{"opponent": 2162, "date": "2026-12-05T12:00:00Z",
                        "prep": "won", "castle": "held",
                        "prep_score": 1000, "opponent_prep_score": 900}]}
    assert _latest_svs_row(history)["opponent"] == 2162
    _prep_countdown_field(embed, "es", history=history)
    text = "\n".join(f"{f.name}: {f.value}" for f in embed.fields)
    assert "Último SvS registrado" in text
    assert "Próxima batalla" not in text
    assert "No es el rival actual" in text
