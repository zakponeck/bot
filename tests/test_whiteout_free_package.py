"""Paquete gratis Whiteout Stats: helpers puros, sin red ni Discord en vivo."""
import pathlib

from cogs.tka_oracle import (
    _BOARD_LABELS, _PLAYER_BOARDS, _embed_plain_text, _embed_text_len,
    _facility_line, _power_breakdown_lines, _sanitize_embed,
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
        "health": 82, "active_7d": 10, "active_14d": 20, "active_30d": 30,
        "located": 500, "power_gain_7d": 1234567, "tc_pushers_7d": 4,
        "power_rank": 12, "activity_rank": 34,
    })
    names = [f.name for f in embed.fields]
    assert any("Salud" in n for n in names)
    assert any("Activos" in n for n in names)
    assert any("Ganancia" in n for n in names)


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
