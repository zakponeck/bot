"""TheCat poder 0 + /actualizar-bot: helpers puros, sin red ni Discord."""
import pathlib

import cogs.tka_oracle as oracle
from cogs.tka_oracle import _member_field, _power, _rank_lines, _rank_row

SRC = pathlib.Path("cogs/tka_oracle.py").read_text(encoding="utf-8")
SCRIPT = pathlib.Path("scripts/actualizar_tka.sh").read_text(encoding="utf-8")
INSTALLER = pathlib.Path("scripts/instalar_actualizar_tka.sh").read_text(encoding="utf-8")


def test_thecat_score_cero_no_gana_sobre_poder_real():
    row = {"nick_name": "༒TheCat༒", "score": 0, "power": 1_200_000_000}
    assert _rank_row(row) == ("༒TheCat༒", 1_200_000_000)
    nested = {"nick_name": "༒TheCat༒", "score": 0,
              "player": {"nick_name": "༒TheCat༒", "total_power": 1_150_000_000}}
    assert _rank_row(nested)[1] == 1_150_000_000
    stats = {"nick_name": "X", "score": 0,
             "stats": {"personal_power": {"value": 900_000_000}}}
    assert _rank_row(stats)[1] == 900_000_000


def test_top_sin_poder_no_sale_como_numero_uno_con_cero():
    rows = [
        {"nick_name": "༒TheCat༒", "score": 0},
        {"nick_name": "§Falcon§", "score": 1_170_000_000},
        {"nick_name": "WahNah", "score": 1_070_000_000},
    ]
    lines = _rank_lines(rows)
    assert lines[0].startswith("1. **§Falcon§**")
    assert not any("TheCat" in line or "— 0" in line for line in lines)
    assert _rank_lines([{"nick_name": "SinDato", "score": 0}]) is None
    assert _power(0) == "—"


def test_member_field_salta_poder_cero():
    member = {"power": 0, "player": {"total_power": 500_000_000}}
    assert _member_field(member, "power", "total_power") == 500_000_000


def test_actualizar_bot_solo_owner_con_confirmacion():
    assert 'name="actualizar-bot"' in SRC
    assert "bot.is_owner" in SRC
    assert "_ActualizarConfirmView" in SRC
    assert "ephemeral=True" in SRC
    # Sin shell libre: el comando solo deja el trigger para systemd.
    assert "_update_request_write" in SRC
    assert "create_subprocess_shell" not in SRC


def test_update_trigger_atomico_y_sin_duplicar(tmp_path, monkeypatch):
    trigger = tmp_path / ".actualizar-trigger"
    monkeypatch.setattr(oracle, "_UPDATE_TRIGGER", str(trigger))
    oracle._update_request_write(123)
    assert "requested_by=123" in trigger.read_text(encoding="utf-8")
    try:
        oracle._update_request_write(123)
        raise AssertionError("debió rechazar el segundo trigger")
    except FileExistsError:
        pass


def test_script_actualizar_seguro():
    assert "flock -n" in SCRIPT
    assert "codeload.github.com" in SCRIPT
    assert "backup-$STAMP" in SCRIPT or "backup-" in SCRIPT
    assert "compileall" in SCRIPT
    assert "rollback" in SCRIPT
    assert "Members:" in SCRIPT
    # Nunca instala sobre db/ ni .env: solo copia código listado.
    assert 'CODE_DIRS="cogs assets fonts scripts"' in SCRIPT
    assert "rm -rf \"$BOT_DIR/db\"" not in SCRIPT
    assert "/usr/local/sbin/actualizar-tka.sh" in INSTALLER
    assert "tka-actualizar.path" in INSTALLER
    assert "NOPASSWD" not in INSTALLER
