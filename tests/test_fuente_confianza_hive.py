"""Opciones 3 y 4 (23 dic 2026): fuente/hora/confianza en tarjetas
y cobertura real de escudos en /hive.

Caso Josephira: horno/alianza distintos según la fuente y escudo sin
escanear. La tarjeta debe decir fuente, hora si la API la publica
(nunca inventada), qué falta y por qué, y la discrepancia con el
registro local. En hive, 'sin datos' jamás cuenta como sin escudo.
"""
from datetime import datetime, timedelta, timezone

from cogs.tka_oracle import (
    _data_timestamp, _hive_shield_coverage, _jugador_embed,
    _local_discrepancies, _parse_ts, _player_from, _shield_state,
    _source_confidence_text,
)

NOW = datetime(2026, 12, 23, 17, 0, tzinfo=timezone.utc)


def _fields(embed):
    return {f.name: f.value for f in embed.fields}


def test_parse_ts_epoch_iso_ms_y_basura():
    assert _parse_ts(1799999999).year == 2027
    assert _parse_ts(1799999999000).year == 2027
    assert _parse_ts("2026-12-23T16:00:00Z") == datetime(
        2026, 12, 23, 16, 0, tzinfo=timezone.utc)
    assert _parse_ts("no-es-fecha") is None
    assert _parse_ts(None) is None
    assert _parse_ts(True) is None


def test_data_timestamp_no_inventa_hora():
    assert _data_timestamp({"player": {}}, {}, now=NOW) is None
    assert _data_timestamp({"age_seconds": 1800}, {}, now=NOW) == \
        NOW - timedelta(minutes=30)
    assert _data_timestamp({"meta": {"cached_at": 1799999999}}, {},
                           now=NOW).year == 2027
    assert _data_timestamp({}, {"scanned_at": "2026-12-23T16:30:00Z"},
                           now=NOW).hour == 16


def test_shield_state_tres_estados():
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    assert _shield_state({"shield_endtime": future})[0] == "on"
    assert _shield_state({"shield_endtime": past})[0] == "off"
    assert _shield_state({"shield_endtime": None}) == ("unknown", None)
    assert _shield_state({}) == ("unknown", None)


def test_confianza_alta_solo_con_hora_reciente_sin_huecos():
    data = {"cached_at": int((NOW - timedelta(minutes=20)).timestamp())}
    text = _source_confidence_text(data, {}, "es", now=NOW)
    assert "Whiteout Stats" in text and "confianza alta" in text
    assert "<t:" in text


def test_confianza_media_sin_hora_publicada():
    text = _source_confidence_text({}, {}, "es", now=NOW)
    assert "no publicó la hora" in text and "confianza media" in text


def test_confianza_baja_con_hueco_oculto_o_no_escaneado():
    text = _source_confidence_text(
        {}, {}, "es", missing=["escudo (ciudad no escaneada)"], now=NOW)
    assert "confianza baja" in text
    assert "Falta: escudo (ciudad no escaneada)" in text


def test_discrepancia_local_nombre_alianza_horno():
    player = {"nick_name": "Josephira420", "kid": 2087,
              "alliance": {"abbr": "ZUO"}, "furnace_level": 38}
    local = (308523309, "Josephira420", 2087, 1, 100, 37)
    diffs = _local_discrepancies(player, local, "TKA")
    assert any("alianza API [ZUO] vs local [TKA]" in d for d in diffs)
    assert len(diffs) >= 1
    text = _source_confidence_text({}, player, "es", local=local,
                                   alliance_tag="TKA", now=NOW)
    assert "Discrepancia con el registro local" in text
    assert "confianza baja" in text


def test_local_coincide_y_sin_fila():
    player = {"nick_name": "Zakponeck", "kid": 2087,
              "alliance": {"abbr": "TKA"}, "furnace_level": 40}
    local = (343700878, "Zakponeck", 2087, 1, 100, 40)
    assert _local_discrepancies(player, local, "TKA") == []
    text = _source_confidence_text({}, player, "es", local=local,
                                   alliance_tag="TKA", now=NOW)
    assert "coincide" in text


def test_jugador_josephira_muestra_fuente_y_huecos():
    data = {"player": {
        "nick_name": "Josephira420", "kid": 2087, "fid": 308523309,
        "power": 374702547, "furnace_level": 38, "alliance": None,
        "x": 682, "y": 606, "shield_endtime": None,
    }, "chief_gear": {"hidden": True}}
    embed = _jugador_embed(_player_from(data), data, 308523309, "es")
    fields = _fields(embed)
    assert "🧭 Fuente y confianza" in fields
    bloque = fields["🧭 Fuente y confianza"]
    assert "escudo (ciudad no escaneada)" in bloque
    assert "alianza" in bloque
    assert "equipo de gobernador (oculto)" in bloque
    assert "confianza baja" in bloque


def test_cobertura_hive_no_cuenta_sin_datos_como_sin_escudo():
    rows = [("on", NOW - timedelta(minutes=10)),
            ("on", NOW - timedelta(hours=2)),
            ("off", NOW - timedelta(minutes=30)),
            ("unscanned", None), ("unscanned", None), ("error", None)]
    text = _hive_shield_coverage(rows)
    assert "Con escudo confirmado: **2**" in text
    assert "Sin escudo confirmado (escudo vencido): **1**" in text
    assert "No escaneados (sin dato, NO significa sin escudo): **2**" in text
    assert "Sin respuesta de la API" in text and "**1**" in text
    assert "más viejo" in text and "más nuevo" in text
    assert "3/6 con hora publicada" in text


def test_cobertura_hive_sin_horas_no_inventa():
    text = _hive_shield_coverage([("unscanned", None)] * 3)
    assert "no publicó la hora" in text
    assert "No escaneados" in text and "**3**" in text
