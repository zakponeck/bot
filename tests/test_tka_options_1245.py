"""Opciones 1,2,4,5: Settings Secrets, nombre/horno, semanal, salud bot."""
import pathlib

from cogs.tka_oracle import (
    _SECRETS_PAGES, _member_change_lines, _weekly_diff_lines,
)

SRC = pathlib.Path("cogs/tka_oracle.py").read_text(encoding="utf-8")


def test_pages_and_health_command():
    values = [p[0] for p in _SECRETS_PAGES]
    assert "avisos" in values and "saludbot" in values
    assert len(_SECRETS_PAGES) <= 25
    assert 'name="salud-bot"' in SRC
    assert 'name="mejoras"' not in SRC and "svs-faceoff" not in SRC
    assert "Guías vivas" not in SRC


def test_member_change_lines_seed_and_changes():
    assert _member_change_lines({}, {1: ("Ana", 30, 100, "TKA")}) == []
    old = {1: ("Ana", 30, 100, "TKA"), 2: ("Beto", 29, 90, "TKA")}
    new = {1: ("Ana2", 31, 120, "TKA"), 2: ("Beto", 29, 90, "TKA")}
    lines = _member_change_lines(old, new)
    assert any("ahora es" in x and "Ana2" in x for x in lines)
    assert any("subió horno" in x for x in lines)
    assert not any("Beto" in x for x in lines)


def test_weekly_diff_altas_bajas_gains_stuck():
    old = {1: ("Ana", 30, 100, "TKA"), 2: ("Beto", 29, 90, "TKA"),
           3: ("Cora", 28, 80, "TKA")}
    new = {1: ("Ana", 30, 150, "TKA"), 2: ("Beto", 29, 90, "TKA"),
           4: ("Dani", 27, 70, "TKA")}
    lines = _weekly_diff_lines(old, new)
    text = "\n".join(lines)
    assert "Altas: **1**" in text and "Dani" in text
    assert "Bajas: **1**" in text and "Cora" in text
    assert "Subieron más" in text and "Ana" in text
    assert "Sin crecer (1)" in text and "Beto" in text
    assert _weekly_diff_lines({}, new) == []


def test_alerts_destination_and_weekly_schedule():
    # DM al dueño por defecto; canal solo si Brandon activa en Settings Secrets.
    assert "_send_owner_dm" in SRC
    assert 'member_alerts' in SRC and 'weekly_alerts' in SRC
    assert "last_weekly_dm_week" in SRC
    assert "now.weekday() == 0 and now.hour >= 14" in SRC
    # No tocar fuente de códigos/Concierge: solo lectura giftcode en semanal.
    assert "_weekly_gift_counts" in SRC


def test_plain_slash_fallback_private_dm():
    from cogs.tka_oracle import _parse_plain_slash
    assert _parse_plain_slash("/find 308523309") == ("find", "308523309")
    assert _parse_plain_slash("/jugador Josephira420") == ("jugador", "Josephira420")
    assert _parse_plain_slash("/salud-bot") == ("salud-bot", "")
    assert _parse_plain_slash("/settings-secrets") == ("settings-secrets", "")
    assert _parse_plain_slash("hola /find 1") is None
    assert _parse_plain_slash("/find") == ("find", "")
    # Respaldo por DM, sin publicar en canal ni vigilar escudo de Josephira.
    assert "_PlainSlashInteraction" in SRC and "await self.user.send" in SRC
    assert "308523309" not in SRC and "Josephira" not in SRC


def test_weekly_and_member_delivery_retry():
    # Marcar/guardar solo tras entregar, para reintentar si DM/canal falla.
    assert "if await self._send_owner_dm_embed" in SRC
    assert "_pending_member_snapshot" in SRC
