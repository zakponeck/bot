#!/usr/bin/env bash
# Actualización rápida de TKA bot en Oracle mini-2.
#
# Lo dispara /actualizar-bot (solo el dueño) dejando .actualizar-trigger;
# systemd path corre este script FUERA del proceso del bot. También se
# puede correr a mano en mini-2. No acepta argumentos libres: siempre
# baja GitHub main de zakponeck/bot, respalda el código actual con
# fecha, instala solo código (nunca db/, .env ni datos), verifica
# sintaxis, reinicia solo tka-bot, revisa logs y revierte si falla.
#
# Config opcional root-owned: /etc/tka-actualizar.conf con
#   BOT_DIR=/home/ubuntu/tka-bot
#   EXPECTED_MEMBERS=127
#   SERVICE=tka-bot
# Prueba sin instalar/reiniciar: TKA_ACTUALIZAR_DRY_RUN=1 ./actualizar_tka.sh
set -u

SERVICE="tka-bot"
EXPECTED_MEMBERS="127"
REPO="zakponeck/bot"
BOT_DIR="${TKA_BOT_DIR:-}"
if [ -r /etc/tka-actualizar.conf ]; then
  # shellcheck disable=SC1091
  . /etc/tka-actualizar.conf
fi

# Detectar la raíz del bot sin depender de git (mini-2 puede tener un
# HEAD viejo con cogs modificados sin commit).
if [ -z "${BOT_DIR:-}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  for cand in "$(dirname "$SCRIPT_DIR")" /home/ubuntu/tka-bot /home/ubuntu/bot "$PWD"; do
    if [ -f "$cand/main.py" ] && [ -d "$cand/cogs" ]; then
      BOT_DIR="$cand"
      break
    fi
  done
fi
if [ -z "${BOT_DIR:-}" ] || [ ! -f "$BOT_DIR/main.py" ]; then
  echo "RESULTADO=FALLO no encontré la raíz del bot (define BOT_DIR en /etc/tka-actualizar.conf)"
  exit 1
fi
cd "$BOT_DIR" || exit 1

OWNER="$(stat -c %U "$BOT_DIR" 2>/dev/null || echo ubuntu)"
RESULT_FILE="$BOT_DIR/.actualizar-resultado.txt"
TRIGGER_FILE="$BOT_DIR/.actualizar-trigger"
BACKUP_ROOT="$BOT_DIR/.actualizar-backups"
STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$BACKUP_ROOT/backup-$STAMP"
CODE_DIRS="cogs assets fonts scripts"
CODE_FILES="main.py app.py requirements.txt README.md LICENSE .gitattributes"
TMPDIR_WORK="$(mktemp -d /tmp/tka-actualizar.XXXXXX)"

log() { echo "[actualizar-tka] $*"; }

write_result() {
  local estado="$1"; shift
  local tmp="$RESULT_FILE.tmp"
  {
    echo "RESULTADO=$estado"
    echo "fecha=$(date '+%Y-%m-%d %H:%M:%S %Z')"
    echo "commit=${COMMIT:-desconocido}"
    echo "respaldo=$BACKUP_DIR"
    for linea in "$@"; do echo "$linea"; done
  } > "$tmp"
  mv "$tmp" "$RESULT_FILE"
  chown "$OWNER" "$RESULT_FILE" 2>/dev/null || true
}

cleanup() { rm -rf "$TMPDIR_WORK"; }
trap cleanup EXIT

# Lock anti-doble-ejecución.
exec 9>/tmp/tka-actualizar.lock
if ! flock -n 9; then
  log "ya hay una actualización en curso; salgo"
  exit 0
fi
rm -f "$TRIGGER_FILE"

restart_service() {
  systemctl restart "$SERVICE" 2>/dev/null || sudo -n systemctl restart "$SERVICE"
}

verify_logs() {
  # Espera hasta 90 s a que el bot arranque y deja en $VERIFY_MSG el
  # resumen. Éxito: servicio activo, módulos X/X, slash sincronizados,
  # registro esperado y sin Traceback desde el reinicio.
  local since_epoch="$1" deadline=$(( $(date +%s) + 90 )) journal=""
  VERIFY_MSG=""
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if systemctl is-active --quiet "$SERVICE"; then
      journal="$(journalctl -u "$SERVICE" --since "@$since_epoch" --no-pager 2>/dev/null || true)"
      if printf '%s' "$journal" | grep -q "Slash commands synced"; then
        break
      fi
    fi
    sleep 3
  done
  journal="$(journalctl -u "$SERVICE" --since "@$since_epoch" --no-pager 2>/dev/null || true)"
  if ! systemctl is-active --quiet "$SERVICE"; then
    VERIFY_MSG="servicio $SERVICE no quedó activo"
    return 1
  fi
  local modules loaded total
  modules="$(printf '%s' "$journal" | grep -oE '[0-9]+/[0-9]+ modules loaded' | tail -1)"
  loaded="${modules%%/*}"; total="${modules#*/}"; total="${total%% *}"
  if [ -z "$modules" ] || [ "$loaded" != "$total" ]; then
    VERIFY_MSG="módulos no completos: ${modules:-sin línea de módulos}"
    return 1
  fi
  if ! printf '%s' "$journal" | grep -q "Slash commands synced"; then
    VERIFY_MSG="comandos slash no sincronizados según logs"
    return 1
  fi
  if [ -n "${EXPECTED_MEMBERS:-}" ] && \
     ! printf '%s' "$journal" | grep -qE "Members: ${EXPECTED_MEMBERS}([^0-9]|\$)"; then
    VERIFY_MSG="registro no coincide: esperaba Members: $EXPECTED_MEMBERS en logs"
    return 1
  fi
  if printf '%s' "$journal" | grep -q "Traceback"; then
    VERIFY_MSG="hay Traceback en logs tras el reinicio"
    return 1
  fi
  VERIFY_MSG="módulos $modules, slash sincronizados, registro $EXPECTED_MEMBERS, sin traceback"
  return 0
}

rollback() {
  log "revirtiendo desde $BACKUP_DIR"
  for d in $CODE_DIRS; do
    if [ -d "$BACKUP_DIR/$d" ]; then
      rm -rf "$BOT_DIR/$d"
      cp -a "$BACKUP_DIR/$d" "$BOT_DIR/$d"
    fi
  done
  for f in $CODE_FILES; do
    [ -f "$BACKUP_DIR/$f" ] && cp -a "$BACKUP_DIR/$f" "$BOT_DIR/$f"
  done
  chown -R "$OWNER" $CODE_DIRS $CODE_FILES 2>/dev/null || true
  local epoch; epoch="$(date +%s)"
  restart_service || return 1
  sleep 5
  systemctl is-active --quiet "$SERVICE"
}

fail() {
  local msg="$1"
  log "FALLO: $msg"
  if [ "${INSTALLED:-0}" = "1" ]; then
    if rollback; then
      write_result "FALLO_CON_ROLLBACK" "detalle=$msg" "rollback=versión anterior restaurada y servicio activo"
    else
      write_result "FALLO_ROLLBACK_FALLO" "detalle=$msg" "rollback=no se pudo verificar; revisar mini-2 a mano"
    fi
  else
    write_result "FALLO_SIN_TOCAR" "detalle=$msg" "rollback=no hizo falta; no se instaló nada"
  fi
  exit 1
}

# 1) Bajar solo GitHub main (tarball; no depende del git local).
COMMIT="$(git ls-remote "https://github.com/$REPO.git" refs/heads/main 2>/dev/null \
  | cut -c1-7 || true)"
[ -n "$COMMIT" ] || COMMIT="desconocido"
log "bajando $REPO main (commit $COMMIT)"
curl -fsSL --max-time 180 \
  "https://codeload.github.com/$REPO/tar.gz/refs/heads/main" \
  -o "$TMPDIR_WORK/main.tar.gz" || fail "no se pudo bajar el tarball de GitHub main"
mkdir -p "$TMPDIR_WORK/src"
tar -xzf "$TMPDIR_WORK/main.tar.gz" -C "$TMPDIR_WORK/src" --strip-components=1 \
  || fail "el tarball de GitHub no se pudo descomprimir"
SRC="$TMPDIR_WORK/src"
[ -f "$SRC/main.py" ] && [ -f "$SRC/cogs/tka_oracle.py" ] \
  || fail "el tarball no trae main.py/cogs/tka_oracle.py"
# Nunca desplegar funciones retiradas aunque alguien las suba por error.
if [ -e "$SRC/cogs/mejoras.py" ] || grep -qs 'name="mejoras"' "$SRC/cogs/tka_oracle.py" \
   || grep -qs "svs-faceoff" "$SRC/cogs/tka_oracle.py"; then
  fail "main trae una función retirada (/mejoras o /svs-faceoff); no despliego"
fi
python3 -m compileall -q "$SRC/main.py" "$SRC/app.py" "$SRC/cogs" \
  || fail "sintaxis inválida en el código nuevo; no se instaló nada"

if [ "${TKA_ACTUALIZAR_DRY_RUN:-0}" = "1" ]; then
  log "dry-run OK: commit $COMMIT, sintaxis válida, no se instaló ni reinició nada"
  write_result "DRY_RUN_OK" "detalle=descarga y sintaxis verificadas; sin instalar"
  exit 0
fi

systemctl cat "$SERVICE" >/dev/null 2>&1 \
  || fail "no existe el servicio systemd $SERVICE; instala primero la ruta rápida"

# 2) Respaldo del código actual con fecha (nunca db/ ni .env).
mkdir -p "$BACKUP_DIR" || fail "no se pudo crear el respaldo"
for d in $CODE_DIRS; do
  [ -d "$BOT_DIR/$d" ] && cp -a "$BOT_DIR/$d" "$BACKUP_DIR/$d"
done
for f in $CODE_FILES; do
  [ -f "$BOT_DIR/$f" ] && cp -a "$BOT_DIR/$f" "$BACKUP_DIR/$f"
done
chown -R "$OWNER" "$BACKUP_ROOT" 2>/dev/null || true
# Conservar solo los últimos 5 respaldos.
ls -dt "$BACKUP_ROOT"/backup-* 2>/dev/null | tail -n +6 | while read -r old; do
  rm -rf "$old"
done
log "respaldo en $BACKUP_DIR"

# 3) Instalar solo código. db/, .env y datos quedan intactos.
INSTALLED=1
for d in $CODE_DIRS; do
  if [ -d "$SRC/$d" ]; then
    rm -rf "$BOT_DIR/$d"
    cp -a "$SRC/$d" "$BOT_DIR/$d"
  fi
done
for f in $CODE_FILES; do
  [ -f "$SRC/$f" ] && cp -a "$SRC/$f" "$BOT_DIR/$f"
done
find "$BOT_DIR/cogs" "$BOT_DIR/scripts" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
chmod +x "$BOT_DIR/scripts/"*.sh 2>/dev/null || true
chown -R "$OWNER" $CODE_DIRS $CODE_FILES 2>/dev/null || true
python3 -m compileall -q "$BOT_DIR/main.py" "$BOT_DIR/app.py" "$BOT_DIR/cogs" \
  || fail "sintaxis inválida ya instalado"

# 4) Reiniciar solo tka-bot y verificar logs; si falla, rollback.
EPOCH="$(date +%s)"
log "reiniciando $SERVICE"
restart_service || fail "no se pudo reiniciar $SERVICE"
if verify_logs "$EPOCH"; then
  log "OK: $VERIFY_MSG"
  write_result "OK" "detalle=$VERIFY_MSG" "rollback=no hizo falta"
  exit 0
fi
fail "verificación tras reinicio falló: $VERIFY_MSG"
