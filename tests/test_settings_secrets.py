"""Settings Secrets: menú, guía, watchlist/escudo y avisos (sin red)."""
import pathlib
import time

from cogs.tka_oracle import (
    _SECRETS_GUIDE, _SECRETS_PAGES, _api_alert_needed,
    _compare_breakdown_embed, _facility_alerts, _shield_state,
    _watch_diff, _watch_snapshot,
)

SRC = pathlib.Path("cogs/tka_oracle.py").read_text(encoding="utf-8")


def test_menu_command_and_pages():
    assert 'name="settings-secrets"' in SRC
    values = [p[0] for p in _SECRETS_PAGES]
    for page in ("guia", "instalaciones", "comparar", "foto", "salud",
                 "cuota", "historial", "watchlist", "resumen"):
        assert page in values
    assert "guias" not in values
    assert "Guías vivas" not in SRC
    assert "guias_draft" not in SRC
    assert "_guide_draft_embed" not in SRC
    assert len(_SECRETS_PAGES) <= 25  # límite de opciones del desplegable
    assert "svs-faceoff" not in SRC
    assert 'name="mejoras"' not in SRC


def test_guide_covers_shield_and_quota_honestly():
    assert "shield_endtime" in _SECRETS_GUIDE["watchlist"][1]
    assert "desconocido" in _SECRETS_GUIDE["watchlist"][1]
    assert "5,000" in _SECRETS_GUIDE["cuota"][1]


def test_shield_state():
    assert _shield_state({}) == ("unknown", None)
    assert _shield_state({"shield_endtime": "basura"})[0] == "unknown"
    future = time.time() + 3600
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(future, timezone.utc).isoformat()
    state, end = _shield_state({"shield_endtime": iso})
    assert state == "on" and abs(end - future) < 2
    past = datetime.fromtimestamp(time.time() - 60, timezone.utc).isoformat()
    assert _shield_state({"shield_endtime": past})[0] == "off"


def test_watch_diff_shield_drop_only_when_known():
    base = {"nick_name": "Rival", "kid": 2087, "power": 100,
            "alliance": {"abbr": "RES"}, "furnace_level": 80, "x": 1, "y": 2}
    from datetime import datetime, timezone
    on = dict(base, shield_endtime=datetime.fromtimestamp(
        time.time() + 3600, timezone.utc).isoformat())
    off = dict(base, shield_endtime=datetime.fromtimestamp(
        time.time() - 60, timezone.utc).isoformat())
    unknown = dict(base)
    snap_on = _watch_snapshot(on, 123)
    assert any("SIN escudo" in x for x in _watch_diff(snap_on, _watch_snapshot(off, 123)))
    # Desconocido nunca se anuncia como caída.
    assert _watch_diff(snap_on, _watch_snapshot(unknown, 123)) == []
    moved = dict(off, kid=1499, alliance={"abbr": "ABC"})
    lines = _watch_diff(snap_on, _watch_snapshot(moved, 123))
    assert any("estado" in x for x in lines) and any("alianza" in x for x in lines)


def test_facility_alerts_seed_then_alert():
    fac = {"name": "Lv. 4 Defense", "x": 1, "y": 2, "state": "protected",
           "owner": {"abbr": "RES"}, "end_time": int(time.time()) + 7200}
    lines, seen = _facility_alerts([fac], {})
    assert lines == []  # primera revisión solo siembra
    vulnerable = dict(fac, state="vulnerable", is_vulnerable=True)
    lines, seen = _facility_alerts([vulnerable], seen)
    assert len(lines) == 1 and "vulnerable" in lines[0].lower()
    lines, _ = _facility_alerts([vulnerable], seen)
    assert lines == []  # no repite
    soon = dict(fac, end_time=int(time.time()) + 1800)
    lines, _ = _facility_alerts([soon], {list(seen)[0]: ("protected", int(time.time()) + 7200)})
    assert len(lines) == 1 and "protección" in lines[0]


def test_api_alert_threshold():
    assert _api_alert_needed({"daily": {"limit": 5000, "remaining": 900}})
    assert not _api_alert_needed({"daily": {"limit": 5000, "remaining": 4000}})
    assert not _api_alert_needed({})
    assert not _api_alert_needed(None)


def test_compare_breakdown_winners():
    d1 = {"stats": {"troop_power": {"value": 200}, "pet_power": {"value": 50}}}
    d2 = {"stats": {"troop_power": {"value": 100}, "pet_power": {"value": 80}}}
    embed = _compare_breakdown_embed("Ana", d1, "Beto", d2)
    assert "Tropas" in embed.description and "Mascotas" in embed.description
    assert any("Ana: **1**" in f.value and "Beto: **1**" in f.value
               for f in embed.fields)
