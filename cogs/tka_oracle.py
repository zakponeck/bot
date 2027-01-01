"""TKA Oracle — módulo aparte estilo Oracle para el TKA bot.

Reconstruye las funciones GRATUITAS de WoS Oracle con datos públicos de la
API de Whiteout Stats (https://api.whiteoutstats.com/v1). No es código de
Oracle (Oracle es cerrado y no publica su código): solo se consultan los
mismos datos públicos que cualquier bot puede consultar con una llave.

La llave de Whiteout Stats NO está en este archivo. Se reutiliza la llave
que Brandon ya configuró en /alianza ajustes -> Player Sync -> API Key, con el
loader de cogs/alliance_api_sync.py (load_connection). Si esa llave no está,
se usa la variable de entorno WOS_STATS_KEY. Nunca se registra ni se muestra
el valor de la llave.

Límites del plan gratis de Whiteout Stats: 60 consultas/min, 5.000/día.
Este módulo guarda cada respuesta en caché 10 minutos (el mismo plazo en
que Whiteout Stats repite una consulta gratis) y no pide el roster completo
(members_base) por comando, porque eso cuesta 1 consulta diaria por miembro.
"""
import asyncio
import functools
import inspect
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from . import alliance_api_sync
from .bot_level_mapping import format_furnace_level
from .bot_restart import restart_process
from .permission_handler import PermissionManager
from .pimp_my_bot import confirm_timeout, menu_timeout

# bot.* hereda el handler de log/bot.txt en main.setup_logging;
# "tka_oracle" a secas caía al root ERROR sin handler y los avisos
# TKA avatar se descartaban en silencio (foto W sin rastro).
logger = logging.getLogger("bot.tka_oracle")

BASE_URL = "https://api.whiteoutstats.com/v1"
DEFAULT_KID = 2087
CACHE_TTL = 600  # 10 minutos, igual que el follow-up gratis de Whiteout Stats
MIN_INTERVAL = 1.1  # ~55 consultas/min, por debajo del límite gratis (60/min)
# La llamada no debe colgar el comando: 75 s en total cubre un `wait=60`
# de Whiteout Stats (la búsqueda en vivo de un jugador) más el margen
# de la red; un error a los 75 s es mejor que un "pensando..." infinito.
# Las interacciones diferidas de Discord aguantan minutos, así que una
# espera de 60 s no rompe el comando.
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=75, connect=10)
BLUE = 0x006EFF
ACCENT = 0x00C8FF
DARK = 0x0A1830

# --- Idiomas por usuario (como /mi-idioma de VoxBot) ------------------------
# Cada usuario elige su idioma con /idioma (español, inglés o polaco).
# Se guarda SOLO en memoria (dict user_id -> "es"/"en"/"pl"): se pierde
# cuando el bot se reinicia, igual que /mi-idioma de VoxBot. El idioma
# por defecto es español. _t() cae al español si falta una clave, así
# que una traducción incompleta nunca deja una tarjeta vacía.
LANGS = {"es": "español", "en": "English", "pl": "polski"}
LANG_DISPLAY = {
    "es": {"es": "español", "en": "inglés", "pl": "polaco"},
    "en": {"es": "Spanish", "en": "English", "pl": "Polish"},
    "pl": {"es": "hiszpański", "en": "angielski", "pl": "polski"},
}
I18N = {
    "es": {
        "footer_card": "TKA BOT • Datos de Whiteout Stats • Pueden tener hasta 1 h de retraso",
        "footer_error": "TKA BOT • Datos de Whiteout Stats (whiteoutstats.com)",
        "footer_alianza": "TKA BOT • Datos de Whiteout Stats • Roster en caché hasta 10 min",
        "footer_namewatch": "TKA BOT • Historial del bot (Player Sync) • El nombre actual es de Whiteout Stats",
        "footer_simular": "TKA BOT • ESTIMACIÓN, no es un resultado garantizado • Datos de Whiteout Stats • Oracle estima igual: con datos escaneados, no con el motor del juego",
        "err_no_key_t": "Falta la llave de la API",
        "err_no_key_x": "No hay una llave de Whiteout Stats configurada.\n\nPonla en **/alianza ajustes → Player Sync → API Key** (es la misma llave que usa el sync diario), o como variable de entorno `WOS_STATS_KEY` en Render. Sin llave no puedo consultar jugadores, alianzas ni estados.",
        "err_rate_t": "Límite de consultas alcanzado",
        "err_rate_x": "Whiteout Stats me dijo que esperemos un poco (demasiadas consultas). Inténtalo de nuevo en un minuto. Los datos quedan en caché 10 minutos, así que la próxima consulta igual puede salir de ahí.",
        "err_service_t": "Whiteout Stats no responde",
        "err_service_x": "El servicio de datos está saturado o no disponible en este momento (error 503). Inténtalo de nuevo en un minuto.",
        "err_frosty_t": "Eso necesita Frosty ($4 al mes)",
        "err_frosty_x": "{what} es un dato de pago en Whiteout Stats (plan Frosty, $4 al mes). Con la llave gratis no me lo dan, así que no lo voy a inventar. Si algún día se contrata Frosty, este mismo comando lo mostrará solo.",
        "err_generic_t": "No se pudo armar la tarjeta",
        "err_generic_x": "Algo falló al leer los datos de Whiteout Stats. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
        "err_timeout_t": "Whiteout Stats tardó demasiado",
        "err_timeout_x": "La consulta pasó de 30 segundos y la cancelé para no dejarte esperando. Inténtalo de nuevo en un minuto.",
        "err_not_found_t": "No lo encontré",
        "err_key_t": "La llave no fue aceptada",
        "err_key_x": "Whiteout Stats rechazó la llave guardada en Player Sync. Revísala en **/alianza ajustes → Player Sync → API Key** y vuelve a guardarla.",
        "err_404_x": "No hay datos de {what} en Whiteout Stats. Revisa que el nombre, el FID, el estado o el tag de la alianza estén bien escritos. El tag de la alianza distingue mayúsculas y minúsculas.",
        "err_202_t": "Jugador nuevo, todavía no hay datos",
        "err_202_x": "Whiteout Stats todavía está buscando a ese jugador por primera vez. Inténtalo de nuevo en unos minutos.",
        "err_api_t": "No se pudo consultar",
        "err_api_x": "Whiteout Stats devolvió un error ({status}). Inténtalo de nuevo en un rato.",
        "resolve_not_found": "No encontré a **{name}** en la base del bot (TKA, ZUO y tka). Whiteout Stats no tiene búsqueda por nombre, solo por FID. Pásame su FID (el número que sale debajo de su foto en el juego) y te lo busco directo.",
        "resolve_several": "Hay varios jugadores con ese nombre en la base del bot. Usa el FID exacto:\n{lista}",
        "dup_note": "Hay **{total} jugadores** llamados **{name}**; te muestro el de {label} (FID `{fid}`).",
        "dup_other": "• El otro: {label} — para verlo usa `/jugador tarjeta {fid}`.",
        "shield_no_data": "Sin datos de escudo (no se ha escaneado esa ciudad)",
        "shield_on": "🛡️ Con escudo hasta <t:{ts}:R>",
        "shield_off": "🔓 Sin escudo (escudo vencido)",
        "shield_until": "Escudo hasta: {end}",
        "f_power": "⚡ Poder", "f_furnace": "🔥 Horno", "f_kills": "⚔️ Kills",
        "f_vip": "👑 VIP", "f_alliance": "🏰 Alianza", "f_coords": "📍 Coordenadas",
        "f_rank_power": "🏆 Rank poder (estado)", "f_rank_kills": "🏆 Rank kills (estado)",
        "f_rank_furnace": "🏆 Rank horno (estado)", "f_troops": "🪖 Tropas",
        "f_chief": "🛡️ Equipo de gobernador", "f_fid": "🆔 FID",
        "f_dup": "⚠️ Nombre duplicado", "f_labyrinth": "🌀 Laberinto",
        "f_office": "👑 Cargo en la alianza", "f_transfer": "✈️ Transfer Score",
        "f_shield": "🛡️ Escudo", "f_other_ranks": "📊 Otros rankings",
        "f_players": "👥 Jugadores", "f_alliances": "🏰 Alianzas",
        "f_total_power": "⚡ Poder total", "f_total_kills": "⚔️ Kills totales",
        "f_avg_power": "📈 Poder promedio", "f_state_age": "🎂 Edad del estado",
        "f_days": "{n} días", "f_top_alliances": "🔝 Top alianzas por poder",
        "f_top_players": "🔝 Top jugadores por poder", "f_top10": "🔝 Top 10 por poder",
        "f_leader": "👑 Líder", "f_members": "👥 Miembros",
        "f_current_name": "📛 Nombre actual", "f_name_changes": "📜 Cambios de nombre ({n})",
        "f_name_changes_list": "📜 Cambios registrados",
        "f_no_name_changes": "No hay cambios de nombre registrados todavía para este jugador. El bot solo guarda los cambios desde que lo vigila (Player Sync): si cambió de nombre antes de entrar al registro, ese cambio no quedó guardado.",
        "gear_unavailable": "No disponible en Whiteout Stats",
        "hero_gear_unavailable": "Equipo no disponible en Whiteout Stats",
        "equipo_title": "EQUIPO DE GOBERNADOR",
        "equipo_subtitle": "CHIEF GEAR  •  GUÍA DE EQUIPOS",
        "equipo_caption": "🛡️ Equipo de gobernador de **{name}** • [{tag}] {alliance} • {furnace} • FID `{fid}`",
        "equipo_no_data_t": "Sin equipo de gobernador",
        "equipo_no_data_x": "Whiteout Stats no tiene el equipo de gobernador de **{name}** (FID `{fid}`) escaneado todavía. No invento piezas: inténtalo de nuevo en un rato, o prueba con otro jugador.",
        "equipo_no_piece": "Sin datos",
        "equipo_star_note": "★ = estrellas (esquina inferior izquierda, como en el juego).",
        "equipo_no_file": "No se pudo dibujar la tarjeta de equipo (faltan los iconos en el bot). La tarjeta de texto sí salió arriba.",
        "arena_no_data_t": "Sin datos de arena",
        "arena_no_data_x": "Whiteout Stats no tiene el equipo de arena de **{name}** (FID `{fid}`). Eso pasa cuando su alineación todavía no se ha escaneado, o cuando el jugador la tiene oculta. No invento héroes ni equipo: inténtalo de nuevo en un rato, o prueba con otro jugador.",
        "retry_hint": "Whiteout Stats está escaneando a este jugador: inténtalo de nuevo en {when}.",
        "data_age": "Datos de hace {age}.",
        "dur_s": "{n} s", "dur_m": "{n} min", "dur_h": "{n} h",
        "arena_img_title": "ARENA LINEUP",
        "arena_caption": "⚔️ Arena Lineup de **{name}** • Estado {kid} • Laberinto {lab} • FID `{fid}`",
        "arena_fail_t": "No se pudo armar la tarjeta de arena",
        "arena_fail_x": "Whiteout Stats respondió algo que no supe leer para este jugador. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
        "estado_fail_t": "No se pudo armar la tarjeta del estado",
        "estado_fail_x": "Whiteout Stats respondió algo que no supe leer para el estado {kid}. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
        "namewatch_fail_t": "No se pudo armar el historial de nombres",
        "namewatch_fail_x": "No pude leer el historial de este jugador. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
        "sim_same_t": "Son el mismo jugador",
        "sim_same_x": "Para simular necesito dos jugadores distintos.",
        "sim_no_troops_t": "Faltan las tropas del rally",
        "sim_no_troops_x": "En modo rally dime cuántas tropas manda cada uno (tropas1 y tropas2, por ejemplo 120000). Si no las pones, usa el modo jugador, que usa las tropas escaneadas si las hay.",
        "sim_fail_t": "No se pudo armar la simulación",
        "sim_fail_x": "Whiteout Stats respondió algo que no supe leer para uno de los dos jugadores. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
        "sim_mode_jugador": "Jugador contra jugador", "sim_mode_rally": "Rally contra rally",
        "sim_mode_arena": "Arena contra arena", "sim_score_label": "puntaje",
        "sim_title_prefix": "Simulador", "sim_weight": "peso",
        "dup_p1": "(jugador 1)", "dup_p2": "(jugador 2)",
        "sim_no_data": "Sin datos: {lista}", "sim_gear_line": "🛡️ Equipo: {gear}",
        "comparar_title": "Comparación",
        "comparar_gear_title": "Equipo de gobernador",
        "comparar_heroes_title": "Top 3 héroes",
        "comparar_caption": "Comparación: **{n1}** vs **{n2}**",
        "comparar_ventaja": "Ventaja estimada: **{winner}** ({prob} de probabilidad estimada, puntaje {sw:.2f} vs {sl:.2f}). ESTIMACIÓN, no es un resultado garantizado • Oracle estima igual: con datos escaneados, no con el motor del juego",
        "comparar_fail_t": "No se pudo armar la comparación",
        "comparar_fail_x": "Whiteout Stats respondió algo que no supe leer para uno de los dos jugadores. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
        "comparar_gear_score": "🛡️ Equipo de gobernador",
        "tophornos_title": "Top hornos — base del bot",
        "tophornos_list": "🔝 Top {n} por horno",
        "tophornos_empty_t": "Sin miembros cargados",
        "tophornos_empty_x": "Todavía no hay miembros cargados en la base del bot. Falta importar con Player Sync (/alianza ajustes → Player Sync): cuando el sync cargue los miembros, este ranking saldrá de ahí.",
        "tophornos_note": "De la base local del bot (Player Sync), no de Whiteout Stats. El ranking solo por poder es /leaderboard.",
        "prep_battle_f": "⏳ Próxima batalla SvS",
        "prep_rival_line": "🆚 Rival: Estado {kid}",
        "prep_countdown": "⏳ Faltan: {countdown}",
        "prep_passed": "⏳ La hora de la batalla ya pasó",
        "prep_last_f": "🕘 Último SvS registrado",
        "prep_last_rival": "🆚 Rival de ese SvS: Estado {kid}",
        "prep_last_note": "No es el rival actual: el emparejamiento en vivo es Frosty en Whiteout Stats y no lo invento con la llave gratis.",
        "equipo_hidden_x": "El equipo de gobernador de **{name}** (FID `{fid}`) está **oculto** en el juego, así que Whiteout Stats no puede mostrar las piezas. No es un fallo del bot ni se puede revelar.",
        "prep_fallback_note": "(fecha guardada en el bot, no de la API)",
        "prep_cd_dhm": "{d} días, {h} h y {m} min",
        "prep_cd_hm": "{h} h y {m} min",
        "prep_cd_m": "{m} min",
        "prep_frosty_note": "Puntos por día: necesitan Frosty ($4/mes) en Whiteout Stats, así que no los puedo mostrar. No invento puntos.",
        "prep_no_svs_x": "Whiteout Stats todavía no publica el SvS de este estado (o no hay temporada en curso). Inténtalo más cerca de la pelea.",
        "sim_desc_mode": "Modo: {mode}",
        "sim_desc_est": "Estimación: {winner} ganaría con **{prob}** de probabilidad estimada.",
        "sim_desc_conf": "Confianza de la estimación: {conf} ({n} factores con datos de los dos lados).",
        "state_label": "Estado", "lvl_abbr": "Nv.", "skills_label": "Skills",
        "coords_unavailable": "Coordenadas no disponibles",
        "no_data": "sin datos", "pieces_n": "{n} piezas",
        "power_detail": "poder {power}", "furnace_detail": "horno FC{n}",
        "lab_detail": "Laberinto {n}", "troops_detail": "{n} tropas",
        "troops_detail_you": "{n} tropas (indicadas por ti)",
        "conf_high": "alta", "conf_medium": "media", "conf_low": "baja",
        "what_player": "el jugador `{fid}`",
        "what_alliance": "la alianza [{tag}] del estado {kid}",
        "what_state": "el estado {kid}",
        "what_board_power": "el tablero de poder del estado {kid}",
        "what_board_alliance": "el tablero de alianzas del estado {kid}",
        "help_lang_line": "Tu idioma: **español** (cámbialo con /idioma). Solo tuyo: guardado en la base del bot.",
        "idioma_ok_t": "Idioma cambiado",
        "idioma_ok_x": "De ahora en adelante tus tarjetas de TKA Oracle salen en **{lang_name}**. Solo para ti: queda guardado en la base del bot, así que sobrevive a reinicios.",
        "idioma_bad_t": "Idioma no válido",
        "idioma_bad_x": "Elige uno: español, inglés o polaco.",
        "restore_no_admin_t": "Solo el admin global",
        "restore_no_admin_x": "Restaurar un respaldo solo lo puede hacer el admin global del bot.",
        "restore_not_dm_t": "Solo en mensaje directo",
        "restore_not_dm_x": "Usa /restaurar en tu mensaje directo con el bot: el archivo del respaldo trae la llave de la API y no debe subirse a un canal del servidor.",
        "restore_bad_t": "Ese archivo no es un respaldo válido",
        "restore_err_too_big": "El archivo pesa más de 10 MB. Un respaldo manual del bot ronda 1 MB.",
        "restore_err_not_zip": "El archivo no es un .zip. Sube el archivo .zip que el bot manda al crear un respaldo.",
        "restore_err_encrypted": "Ese respaldo tiene contraseña y no lo puedo leer. Crea un respaldo sin contraseña y súbelo.",
        "restore_err_bad_path": "El ZIP trae rutas raras y no lo voy a extraer. Usa un respaldo creado por el propio bot.",
        "restore_err_missing": "Al respaldo le faltan archivos (debe traer alliance.sqlite, users.sqlite y settings.sqlite). Usa un respaldo completo del bot.",
        "restore_err_readme": "El archivo no parece un respaldo del bot (falta su README). Usa un respaldo creado por el propio bot.",
        "restore_err_corrupt": "Una de las bases del respaldo está dañada y no se puede leer. Prueba con otro respaldo.",
        "restore_refuse_t": "La base actual ya tiene datos",
        "restore_refuse_x": "El respaldo trae {b_members} miembros y la base actual ya tiene {members} miembros ({alliances} alianzas). Para no pisar datos nuevos con un respaldo viejo, vuelve a correr el comando con la opción confirmar activada.",
        "restore_summary": "Respaldo del {created}: {alliances} alianzas ({names}), {members} miembros, llave de la API: {api_key}.",
        "restore_key_yes": "sí",
        "restore_key_no": "no",
        "restore_reading_t": "Leyendo el respaldo…",
        "restore_done_t": "Respaldo restaurado",
        "restore_done_x": "{summary}\n\nYa reemplacé las bases del bot y voy a reiniciar para que todo se cargue limpio. Al volver te confirmo aquí mismo.",
        "restore_fail_t": "No se pudo restaurar",
        "restore_fail_x": "No reinicié el bot y dejé las bases como estaban. Inténtalo de nuevo en un minuto; si sigue pasando, avisa.",
    },
    "en": {
        "footer_card": "TKA BOT • Whiteout Stats data • May be up to 1 h old",
        "footer_error": "TKA BOT • Whiteout Stats data (whiteoutstats.com)",
        "footer_alianza": "TKA BOT • Whiteout Stats data • Roster cached up to 10 min",
        "footer_namewatch": "TKA BOT • Bot history (Player Sync) • Current name is from Whiteout Stats",
        "footer_simular": "TKA BOT • ESTIMATE, not a guaranteed result • Whiteout Stats data • Oracle estimates the same way: from scanned data, not the game engine",
        "err_no_key_t": "API key missing",
        "err_no_key_x": "No Whiteout Stats API key is configured.\n\nSet it in **/alianza ajustes → Player Sync → API Key** (the same key the daily sync uses), or as the `WOS_STATS_KEY` environment variable in Render. Without a key I cannot look up players, alliances or states.",
        "err_rate_t": "Query limit reached",
        "err_rate_x": "Whiteout Stats asked us to wait a bit (too many queries). Try again in a minute. Data stays cached for 10 minutes, so the next query may come from there.",
        "err_service_t": "Whiteout Stats is not responding",
        "err_service_x": "The data service is overloaded or unavailable right now (error 503). Try again in a minute.",
        "err_frosty_t": "That needs Frosty ($4/month)",
        "err_frosty_x": "{what} is paid data in Whiteout Stats (Frosty plan, $4/month). The free key does not give it to me, so I will not make it up. If Frosty is ever bought, this same command will show it on its own.",
        "err_generic_t": "Could not build the card",
        "err_generic_x": "Something failed while reading Whiteout Stats data. Try again in a minute; if it keeps happening, let us know.",
        "err_timeout_t": "Whiteout Stats took too long",
        "err_timeout_x": "The lookup exceeded 30 seconds and was cancelled so it would not hang. Try again in a minute.",
        "err_not_found_t": "Not found",
        "err_key_t": "The key was not accepted",
        "err_key_x": "Whiteout Stats rejected the key saved in Player Sync. Check it in **/alianza ajustes → Player Sync → API Key** and save it again.",
        "err_404_x": "No data for {what} in Whiteout Stats. Check that the name, FID, state or alliance tag is spelled correctly. The alliance tag is case-sensitive.",
        "err_202_t": "New player, no data yet",
        "err_202_x": "Whiteout Stats is still looking up that player for the first time. Try again in a few minutes.",
        "err_api_t": "Could not fetch",
        "err_api_x": "Whiteout Stats returned an error ({status}). Try again in a while.",
        "resolve_not_found": "I did not find **{name}** in the bot's database (TKA, ZUO and tka). Whiteout Stats has no name search, only FID. Give me their FID (the number under their photo in the game) and I will look them up directly.",
        "resolve_several": "There are several players with that name in the bot's database. Use the exact FID:\n{lista}",
        "dup_note": "There are **{total} players** called **{name}**; I am showing you the one from {label} (FID `{fid}`).",
        "dup_other": "• The other one: {label} — to see it use `/jugador tarjeta {fid}`.",
        "shield_no_data": "No shield data (that city has not been scanned)",
        "shield_on": "🛡️ Shielded until <t:{ts}:R>",
        "shield_off": "🔓 No shield (shield expired)",
        "shield_until": "Shield until: {end}",
        "f_power": "⚡ Power", "f_furnace": "🔥 Furnace", "f_kills": "⚔️ Kills",
        "f_vip": "👑 VIP", "f_alliance": "🏰 Alliance", "f_coords": "📍 Coordinates",
        "f_rank_power": "🏆 Power rank (state)", "f_rank_kills": "🏆 Kills rank (state)",
        "f_rank_furnace": "🏆 Furnace rank (state)", "f_troops": "🪖 Troops",
        "f_chief": "🛡️ Governor gear", "f_fid": "🆔 FID",
        "f_dup": "⚠️ Duplicate name", "f_labyrinth": "🌀 Labyrinth",
        "f_office": "👑 Alliance role", "f_transfer": "✈️ Transfer Score",
        "f_shield": "🛡️ Shield", "f_other_ranks": "📊 Other rankings",
        "f_players": "👥 Players", "f_alliances": "🏰 Alliances",
        "f_total_power": "⚡ Total power", "f_total_kills": "⚔️ Total kills",
        "f_avg_power": "📈 Average power", "f_state_age": "🎂 State age",
        "f_days": "{n} days", "f_top_alliances": "🔝 Top alliances by power",
        "f_top_players": "🔝 Top players by power", "f_top10": "🔝 Top 10 by power",
        "f_leader": "👑 Leader", "f_members": "👥 Members",
        "f_current_name": "📛 Current name", "f_name_changes": "📜 Name changes ({n})",
        "f_name_changes_list": "📜 Recorded changes",
        "f_no_name_changes": "No name changes recorded yet for this player. The bot only saves changes from when it started tracking them (Player Sync): if they changed their name before entering the records, that change was not saved.",
        "gear_unavailable": "Not available in Whiteout Stats",
        "hero_gear_unavailable": "Gear not available in Whiteout Stats",
        "equipo_title": "GOVERNOR GEAR",
        "equipo_subtitle": "CHIEF GEAR  •  GEAR GUIDE",
        "equipo_caption": "🛡️ Governor gear of **{name}** • [{tag}] {alliance} • {furnace} • FID `{fid}`",
        "equipo_no_data_t": "No governor gear",
        "equipo_no_data_x": "Whiteout Stats has no governor gear scanned yet for **{name}** (FID `{fid}`). I do not make up pieces: try again in a while, or try another player.",
        "equipo_no_piece": "No data",
        "equipo_star_note": "★ = stars (bottom-left corner, as in the game).",
        "equipo_no_file": "Could not draw the gear card (the icons are missing in the bot). The text card above did come out.",
        "arena_no_data_t": "No arena data",
        "arena_no_data_x": "Whiteout Stats has no arena lineup for **{name}** (FID `{fid}`). That happens when their lineup has not been scanned yet, or when the player keeps it hidden. I do not make up heroes or gear: try again in a while, or try another player.",
        "retry_hint": "Whiteout Stats is still scanning this player: try again in {when}.",
        "data_age": "Data from {age} ago.",
        "dur_s": "{n} s", "dur_m": "{n} min", "dur_h": "{n} h",
        "arena_img_title": "ARENA LINEUP",
        "arena_caption": "⚔️ Arena Lineup of **{name}** • State {kid} • Labyrinth {lab} • FID `{fid}`",
        "arena_fail_t": "Could not build the arena card",
        "arena_fail_x": "Whiteout Stats answered something I could not read for this player. Try again in a minute; if it keeps happening, let us know.",
        "estado_fail_t": "Could not build the state card",
        "estado_fail_x": "Whiteout Stats answered something I could not read for state {kid}. Try again in a minute; if it keeps happening, let us know.",
        "namewatch_fail_t": "Could not build the name history",
        "namewatch_fail_x": "I could not read this player's history. Try again in a minute; if it keeps happening, let us know.",
        "sim_same_t": "They are the same player",
        "sim_same_x": "To simulate I need two different players.",
        "sim_no_troops_t": "Rally troops missing",
        "sim_no_troops_x": "In rally mode tell me how many troops each side sends (tropas1 and tropas2, for example 120000). If you do not set them, use player mode, which uses the scanned troops if there are any.",
        "sim_fail_t": "Could not build the simulation",
        "sim_fail_x": "Whiteout Stats answered something I could not read for one of the two players. Try again in a minute; if it keeps happening, let us know.",
        "sim_mode_jugador": "Player vs player", "sim_mode_rally": "Rally vs rally",
        "sim_mode_arena": "Arena vs arena", "sim_score_label": "score",
        "sim_title_prefix": "Simulator", "sim_weight": "weight",
        "dup_p1": "(player 1)", "dup_p2": "(player 2)",
        "sim_no_data": "No data: {lista}", "sim_gear_line": "🛡️ Gear: {gear}",
        "comparar_title": "Comparison",
        "comparar_gear_title": "Governor gear",
        "comparar_heroes_title": "Top 3 heroes",
        "comparar_caption": "Comparison: **{n1}** vs **{n2}**",
        "comparar_ventaja": "Estimated advantage: **{winner}** ({prob} estimated probability, score {sw:.2f} vs {sl:.2f}). ESTIMATE, not a guaranteed result • Oracle estimates the same way: from scanned data, not the game engine",
        "comparar_fail_t": "Could not build the comparison",
        "comparar_fail_x": "Whiteout Stats answered something I could not read for one of the two players. Try again in a minute; if it keeps happening, let us know.",
        "comparar_gear_score": "🛡️ Governor gear",
        "tophornos_title": "Top furnaces — bot database",
        "tophornos_list": "🔝 Top {n} by furnace",
        "tophornos_empty_t": "No members loaded",
        "tophornos_empty_x": "There are no members loaded in the bot's database yet. Player Sync import is pending (/alianza ajustes → Player Sync): once the sync loads the members, this ranking will come from there.",
        "tophornos_note": "From the bot's local database (Player Sync), not Whiteout Stats. The power-only ranking is /leaderboard.",
        "prep_battle_f": "⏳ Next SvS battle",
        "prep_rival_line": "🆚 Opponent: State {kid}",
        "prep_countdown": "⏳ Remaining: {countdown}",
        "prep_passed": "⏳ The battle time has already passed",
        "prep_last_f": "🕘 Last recorded SvS",
        "prep_last_rival": "🆚 Opponent in that SvS: State {kid}",
        "prep_last_note": "This is not the current opponent: the live matchup is Frosty in Whiteout Stats and I do not make it up with the free key.",
        "equipo_hidden_x": "Governor gear of **{name}** (FID `{fid}`) is **hidden** in game, so Whiteout Stats cannot show the pieces. It is not a bot failure and cannot be revealed.",
        "prep_fallback_note": "(date saved in the bot, not from the API)",
        "prep_cd_dhm": "{d} days, {h} h and {m} min",
        "prep_cd_hm": "{h} h and {m} min",
        "prep_cd_m": "{m} min",
        "prep_frosty_note": "Daily points need Frosty ($4/month) in Whiteout Stats, so I cannot show them. I do not make up points.",
        "prep_no_svs_x": "Whiteout Stats does not publish this state's SvS yet (or there is no season in progress). Try again closer to the battle.",
        "sim_desc_mode": "Mode: {mode}",
        "sim_desc_est": "Estimate: {winner} would win with an estimated probability of **{prob}**.",
        "sim_desc_conf": "Estimate confidence: {conf} ({n} factors with data on both sides).",
        "state_label": "State", "lvl_abbr": "Lv.", "skills_label": "Skills",
        "coords_unavailable": "Coordinates not available",
        "no_data": "no data", "pieces_n": "{n} pieces",
        "power_detail": "power {power}", "furnace_detail": "furnace FC{n}",
        "lab_detail": "Labyrinth {n}", "troops_detail": "{n} troops",
        "troops_detail_you": "{n} troops (given by you)",
        "conf_high": "high", "conf_medium": "medium", "conf_low": "low",
        "what_player": "player `{fid}`",
        "what_alliance": "alliance [{tag}] in state {kid}",
        "what_state": "state {kid}",
        "what_board_power": "the power leaderboard of state {kid}",
        "what_board_alliance": "the alliance leaderboard of state {kid}",
        "help_lang_line": "Your language: **English** (change it with /idioma). Just for you: saved in the bot's database.",
        "idioma_ok_t": "Language changed",
        "idioma_ok_x": "From now on your TKA Oracle cards will be in **{lang_name}**. Just for you: saved in the bot's database, so it survives restarts.",
        "idioma_bad_t": "Invalid language",
        "idioma_bad_x": "Choose one: Spanish, English or Polish.",
        "restore_no_admin_t": "Global admins only",
        "restore_no_admin_x": "Only the bot's global admin can restore a backup.",
        "restore_not_dm_t": "Direct messages only",
        "restore_not_dm_x": "Use /restaurar in your direct message with the bot: the backup file contains the API key and must not be uploaded to a server channel.",
        "restore_bad_t": "That file is not a valid backup",
        "restore_err_too_big": "The file is over 10 MB. A manual bot backup is around 1 MB.",
        "restore_err_not_zip": "The file is not a .zip. Upload the .zip file the bot sends when creating a backup.",
        "restore_err_encrypted": "That backup has a password and I cannot read it. Create a backup without a password and upload it.",
        "restore_err_bad_path": "The ZIP contains odd paths and I will not extract it. Use a backup created by the bot itself.",
        "restore_err_missing": "The backup is missing files (it must contain alliance.sqlite, users.sqlite and settings.sqlite). Use a complete bot backup.",
        "restore_err_readme": "The file does not look like a bot backup (its README is missing). Use a backup created by the bot itself.",
        "restore_err_corrupt": "One of the backup's databases is damaged and cannot be read. Try another backup.",
        "restore_refuse_t": "The current database already has data",
        "restore_refuse_x": "The backup has {b_members} members and the current database already has {members} members ({alliances} alliances). To avoid overwriting new data with an old backup, run the command again with confirmar turned on.",
        "restore_summary": "Backup from {created}: {alliances} alliances ({names}), {members} members, API key: {api_key}.",
        "restore_key_yes": "yes",
        "restore_key_no": "no",
        "restore_reading_t": "Reading the backup…",
        "restore_done_t": "Backup restored",
        "restore_done_x": "{summary}\n\nI replaced the bot's databases and I am restarting so everything loads clean. I will confirm here when I am back.",
        "restore_fail_t": "Restore failed",
        "restore_fail_x": "I did not restart the bot and I left the databases as they were. Try again in a minute; if it keeps happening, let me know.",
    },
    "pl": {
        "footer_card": "TKA BOT • Dane Whiteout Stats • Mogą mieć do 1 h opóźnienia",
        "footer_error": "TKA BOT • Dane Whiteout Stats (whiteoutstats.com)",
        "footer_alianza": "TKA BOT • Dane Whiteout Stats • Skład w pamięci podręcznej do 10 min",
        "footer_namewatch": "TKA BOT • Historia bota (Player Sync) • Obecna nazwa pochodzi z Whiteout Stats",
        "footer_simular": "TKA BOT • SZACUNEK, a nie gwarantowany wynik • Dane Whiteout Stats • Oracle szacuje tak samo: na podstawie zeskanowanych danych, a nie silnika gry",
        "err_no_key_t": "Brak klucza API",
        "err_no_key_x": "Nie skonfigurowano klucza API Whiteout Stats.\n\nUstaw go w **/alianza ajustes → Player Sync → API Key** (ten sam klucz, którego używa codzienna synchronizacja) lub jako zmienną środowiskową `WOS_STATS_KEY` w Render. Bez klucza nie mogę wyszukiwać graczy, sojuszy ani stanów.",
        "err_rate_t": "Osiągnięto limit zapytań",
        "err_rate_x": "Whiteout Stats poprosiło, żebyśmy chwilę poczekali (za dużo zapytań). Spróbuj ponownie za minutę. Dane zostają w pamięci podręcznej przez 10 minut, więc następne zapytanie może pochodzić stamtąd.",
        "err_service_t": "Whiteout Stats nie odpowiada",
        "err_service_x": "Usługa danych jest przeciążona lub niedostępna (błąd 503). Spróbuj ponownie za minutę.",
        "err_frosty_t": "To wymaga Frosty (4 $ miesięcznie)",
        "err_frosty_x": "{what} to płatne dane w Whiteout Stats (plan Frosty, 4 $ miesięcznie). Darmowy klucz mi ich nie daje, więc nie będę ich wymyślać. Jeśli Frosty zostanie kiedyś wykupione, ta sama komenda pokaże je sama.",
        "err_generic_t": "Nie udało się utworzyć karty",
        "err_generic_x": "Coś poszło nie tak podczas odczytu danych Whiteout Stats. Spróbuj ponownie za minutę; jeśli problem będzie się powtarzał, daj znać.",
        "err_timeout_t": "Whiteout Stats trwało zbyt długo",
        "err_timeout_x": "Zapytanie przekroczyło 30 sekund i zostało anulowane. Spróbuj ponownie za minutę.",
        "err_not_found_t": "Nie znaleziono",
        "err_key_t": "Klucz nie został zaakceptowany",
        "err_key_x": "Whiteout Stats odrzuciło klucz zapisany w Player Sync. Sprawdź go w **/alianza ajustes → Player Sync → API Key** i zapisz ponownie.",
        "err_404_x": "Brak danych dla {what} w Whiteout Stats. Sprawdź, czy nazwa, FID, stan lub tag sojuszu są poprawnie napisane. Tag sojuszu rozróżnia wielkie i małe litery.",
        "err_202_t": "Nowy gracz, brak danych",
        "err_202_x": "Whiteout Stats dopiero szuka tego gracza po raz pierwszy. Spróbuj ponownie za kilka minut.",
        "err_api_t": "Nie udało się pobrać",
        "err_api_x": "Whiteout Stats zwróciło błąd ({status}). Spróbuj ponownie za chwilę.",
        "resolve_not_found": "Nie znalazłem gracza **{name}** w bazie bota (TKA, ZUO i tka). Whiteout Stats nie ma wyszukiwania po nazwie, tylko po FID. Podaj mi jego FID (numer pod jego zdjęciem w grze), a wyszukam go bezpośrednio.",
        "resolve_several": "W bazie bota jest kilku graczy o tym imieniu. Użyj dokładnego FID:\n{lista}",
        "dup_note": "Jest **{total} graczy** o imieniu **{name}**; pokazuję tego z {label} (FID `{fid}`).",
        "dup_other": "• Ten drugi: {label} — żeby go zobaczyć, użyj `/jugador tarjeta {fid}`.",
        "shield_no_data": "Brak danych o tarczy (to miasto nie zostało zeskanowane)",
        "shield_on": "🛡️ Tarcza do <t:{ts}:R>",
        "shield_off": "🔓 Brak tarczy (tarcza wygasła)",
        "shield_until": "Tarcza do: {end}",
        "f_power": "⚡ Moc", "f_furnace": "🔥 Piec", "f_kills": "⚔️ Zabójstwa",
        "f_vip": "👑 VIP", "f_alliance": "🏰 Sojusz", "f_coords": "📍 Współrzędne",
        "f_rank_power": "🏆 Ranking mocy (stan)", "f_rank_kills": "🏆 Ranking zabójstw (stan)",
        "f_rank_furnace": "🏆 Ranking pieca (stan)", "f_troops": "🪖 Oddziały",
        "f_chief": "🛡️ Ekwipunek gubernatora", "f_fid": "🆔 FID",
        "f_dup": "⚠️ Zduplikowana nazwa", "f_labyrinth": "🌀 Labirynt",
        "f_office": "👑 Rola w sojuszu", "f_transfer": "✈️ Wynik transferu",
        "f_shield": "🛡️ Tarcza", "f_other_ranks": "📊 Inne rankingi",
        "f_players": "👥 Gracze", "f_alliances": "🏰 Sojusze",
        "f_total_power": "⚡ Całkowita moc", "f_total_kills": "⚔️ Całkowite zabójstwa",
        "f_avg_power": "📈 Średnia moc", "f_state_age": "🎂 Wiek stanu",
        "f_days": "{n} dni", "f_top_alliances": "🔝 Najlepsze sojusze według mocy",
        "f_top_players": "🔝 Najlepsi gracze według mocy", "f_top10": "🔝 Top 10 według mocy",
        "f_leader": "👑 Lider", "f_members": "👥 Członkowie",
        "f_current_name": "📛 Obecna nazwa", "f_name_changes": "📜 Zmiany nazwy ({n})",
        "f_name_changes_list": "📜 Zapisane zmiany",
        "f_no_name_changes": "Nie zapisano jeszcze żadnych zmian nazwy tego gracza. Bot zapisuje zmiany tylko od momentu, gdy zaczął go obserwować (Player Sync): jeśli zmienił nazwę przed trafieniem do rejestru, ta zmiana nie została zapisana.",
        "gear_unavailable": "Niedostępne w Whiteout Stats",
        "hero_gear_unavailable": "Ekwipunek niedostępny w Whiteout Stats",
        "equipo_title": "EKWIPUNEK GUBERNATORA",
        "equipo_subtitle": "CHIEF GEAR  •  PRZEWODNIK EKWIPUNKU",
        "equipo_caption": "🛡️ Ekwipunek gubernatora: **{name}** • [{tag}] {alliance} • {furnace} • FID `{fid}`",
        "equipo_no_data_t": "Brak ekwipunku gubernatora",
        "equipo_no_data_x": "Whiteout Stats nie ma jeszcze zeskanowanego ekwipunku gubernatora gracza **{name}** (FID `{fid}`). Nie wymyślam części: spróbuj ponownie za chwilę albo spróbuj innego gracza.",
        "equipo_no_piece": "Brak danych",
        "equipo_star_note": "★ = gwiazdki (lewy dolny róg, jak w grze).",
        "equipo_no_file": "Nie udało się narysować karty ekwipunku (w bocie brakuje ikon). Karta tekstowa powyżej się ukazała.",
        "arena_no_data_t": "Brak danych z areny",
        "arena_no_data_x": "Whiteout Stats nie ma składu areny dla gracza **{name}** (FID `{fid}`). Dzieje się tak, gdy jego skład nie został jeszcze zeskanowany albo gdy gracz go ukrywa. Nie wymyślam bohaterów ani ekwipunku: spróbuj ponownie za chwilę albo spróbuj innego gracza.",
        "retry_hint": "Whiteout Stats wciąż skanuje tego gracza: spróbuj ponownie za {when}.",
        "data_age": "Dane sprzed {age}.",
        "dur_s": "{n} s", "dur_m": "{n} min", "dur_h": "{n} godz.",
        "arena_img_title": "ARENA LINEUP",
        "arena_caption": "⚔️ Skład Areny: **{name}** • Stan {kid} • Labirynt {lab} • FID `{fid}`",
        "arena_fail_t": "Nie udało się utworzyć karty areny",
        "arena_fail_x": "Whiteout Stats odpowiedziało czymś, czego nie potrafiłem odczytać dla tego gracza. Spróbuj ponownie za minutę; jeśli problem będzie się powtarzał, daj znać.",
        "estado_fail_t": "Nie udało się utworzyć karty stanu",
        "estado_fail_x": "Whiteout Stats odpowiedziało czymś, czego nie potrafiłem odczytać dla stanu {kid}. Spróbuj ponownie za minutę; jeśli problem będzie się powtarzał, daj znać.",
        "namewatch_fail_t": "Nie udało się utworzyć historii nazw",
        "namewatch_fail_x": "Nie mogłem odczytać historii tego gracza. Spróbuj ponownie za minutę; jeśli problem będzie się powtarzał, daj znać.",
        "sim_same_t": "To ten sam gracz",
        "sim_same_x": "Do symulacji potrzebuję dwóch różnych graczy.",
        "sim_no_troops_t": "Brakuje oddziałów rajdu",
        "sim_no_troops_x": "W trybie rajdu podaj, ile oddziałów wysyła każda strona (tropas1 i tropas2, na przykład 120000). Jeśli ich nie podasz, użyj trybu gracza, który używa zeskanowanych oddziałów, jeśli są.",
        "sim_fail_t": "Nie udało się utworzyć symulacji",
        "sim_fail_x": "Whiteout Stats odpowiedziało czymś, czego nie potrafiłem odczytać dla jednego z dwóch graczy. Spróbuj ponownie za minutę; jeśli problem będzie się powtarzał, daj znać.",
        "sim_mode_jugador": "Gracz kontra gracz", "sim_mode_rally": "Rajd kontra rajd",
        "sim_mode_arena": "Arena kontra arena", "sim_score_label": "wynik",
        "sim_title_prefix": "Symulator", "sim_weight": "waga",
        "dup_p1": "(gracz 1)", "dup_p2": "(gracz 2)",
        "sim_no_data": "Brak danych: {lista}", "sim_gear_line": "🛡️ Ekwipunek: {gear}",
        "comparar_title": "Porównanie",
        "comparar_gear_title": "Ekwipunek gubernatora",
        "comparar_heroes_title": "Top 3 bohaterów",
        "comparar_caption": "Porównanie: **{n1}** vs **{n2}**",
        "comparar_ventaja": "Szacowana przewaga: **{winner}** ({prob} szacowanego prawdopodobieństwa, wynik {sw:.2f} vs {sl:.2f}). SZACUNEK, a nie gwarantowany wynik • Oracle szacuje tak samo: na podstawie zeskanowanych danych, a nie silnika gry",
        "comparar_fail_t": "Nie udało się utworzyć porównania",
        "comparar_fail_x": "Whiteout Stats odpowiedziało czymś, czego nie potrafiłem odczytać dla jednego z dwóch graczy. Spróbuj ponownie za minutę; jeśli problem będzie się powtarzał, daj znać.",
        "comparar_gear_score": "🛡️ Ekwipunek gubernatora",
        "tophornos_title": "Top pieców — baza bota",
        "tophornos_list": "🔝 Top {n} według pieca",
        "tophornos_empty_t": "Brak wczytanych członków",
        "tophornos_empty_x": "W bazie bota nie ma jeszcze wczytanych członków. Import Player Sync oczekuje (/alianza ajustes → Player Sync): gdy synchronizacja wczyta członków, ten ranking będzie pochodził stamtąd.",
        "tophornos_note": "Z lokalnej bazy bota (Player Sync), a nie z Whiteout Stats. Ranking tylko według mocy to /leaderboard.",
        "prep_battle_f": "⏳ Następna bitwa SvS",
        "prep_rival_line": "🆚 Rywal: Stan {kid}",
        "prep_countdown": "⏳ Pozostało: {countdown}",
        "prep_passed": "⏳ Czas bitwy już minął",
        "prep_last_f": "🕘 Ostatni zapisany SvS",
        "prep_last_rival": "🆚 Rywal w tamtym SvS: Stan {kid}",
        "prep_last_note": "To nie jest obecny rywal: bieżące zestawienie jest Frosty w Whiteout Stats i nie wymyślam go darmowym kluczem.",
        "equipo_hidden_x": "Ekwipunek gubernatora gracza **{name}** (FID `{fid}`) jest **ukryty** w grze, więc Whiteout Stats nie może pokazać części. To nie awaria bota i nie da się go ujawnić.",
        "prep_fallback_note": "(data zapisana w bocie, nie z API)",
        "prep_cd_dhm": "{d} dni, {h} godz. i {m} min",
        "prep_cd_hm": "{h} godz. i {m} min",
        "prep_cd_m": "{m} min",
        "prep_frosty_note": "Dzienne punkty wymagają Frosty (4 $/mies.) w Whiteout Stats, więc nie mogę ich pokazać. Nie wymyślam punktów.",
        "prep_no_svs_x": "Whiteout Stats nie publikuje jeszcze SvS tego stanu (albo nie trwa żaden sezon). Spróbuj ponownie bliżej bitwy.",
        "sim_desc_mode": "Tryb: {mode}",
        "sim_desc_est": "Szacunek: {winner} wygrałby z szacowanym prawdopodobieństwem **{prob}**.",
        "sim_desc_conf": "Pewność szacunku: {conf} ({n} czynników z danymi po obu stronach).",
        "state_label": "Stan", "lvl_abbr": "Poz.", "skills_label": "Umiejętności",
        "coords_unavailable": "Współrzędne niedostępne",
        "no_data": "brak danych", "pieces_n": "{n} części",
        "power_detail": "moc {power}", "furnace_detail": "piec FC{n}",
        "lab_detail": "Labirynt {n}", "troops_detail": "{n} oddziałów",
        "troops_detail_you": "{n} oddziałów (podanych przez Ciebie)",
        "conf_high": "wysoka", "conf_medium": "średnia", "conf_low": "niska",
        "what_player": "gracz `{fid}`",
        "what_alliance": "sojusz [{tag}] w stanie {kid}",
        "what_state": "stan {kid}",
        "what_board_power": "ranking mocy stanu {kid}",
        "what_board_alliance": "ranking sojuszy stanu {kid}",
        "help_lang_line": "Twój język: **polski** (zmień go komendą /idioma). Tylko dla Ciebie: zapisany w bazie bota.",
        "idioma_ok_t": "Język zmieniony",
        "idioma_ok_x": "Od teraz Twoje karty TKA Oracle będą w języku **{lang_name}**. Tylko dla Ciebie: zapisane w bazie bota, więc przetrwają ponowne uruchomienie.",
        "idioma_bad_t": "Nieprawidłowy język",
        "idioma_bad_x": "Wybierz jeden: hiszpański, angielski lub polski.",
        "restore_no_admin_t": "Tylko administrator globalny",
        "restore_no_admin_x": "Kopię zapasową może przywrócić tylko administrator globalny bota.",
        "restore_not_dm_t": "Tylko w wiadomości prywatnej",
        "restore_not_dm_x": "Użyj /restaurar w wiadomości prywatnej z botem: plik kopii zapasowej zawiera klucz API i nie wolno go wysyłać na kanał serwera.",
        "restore_bad_t": "Ten plik nie jest prawidłową kopią zapasową",
        "restore_err_too_big": "Plik waży ponad 10 MB. Ręczna kopia zapasowa bota waży około 1 MB.",
        "restore_err_not_zip": "Plik nie jest archiwum .zip. Wyślij plik .zip, który bot wysyła przy tworzeniu kopii zapasowej.",
        "restore_err_encrypted": "Ta kopia zapasowa ma hasło i nie mogę jej odczytać. Utwórz kopię zapasową bez hasła i wyślij ją.",
        "restore_err_bad_path": "ZIP zawiera dziwne ścieżki i nie rozpakuję go. Użyj kopii zapasowej utworzonej przez samego bota.",
        "restore_err_missing": "Kopii zapasowej brakuje plików (musi zawierać alliance.sqlite, users.sqlite i settings.sqlite). Użyj pełnej kopii zapasowej bota.",
        "restore_err_readme": "Plik nie wygląda na kopię zapasową bota (brakuje README). Użyj kopii zapasowej utworzonej przez samego bota.",
        "restore_err_corrupt": "Jedna z baz danych kopii zapasowej jest uszkodzona i nie można jej odczytać. Spróbuj inną kopię zapasową.",
        "restore_refuse_t": "Obecna baza danych ma już dane",
        "restore_refuse_x": "Kopia zapasowa ma {b_members} członków, a obecna baza danych ma już {members} członków ({alliances} sojuszy). Żeby nie nadpisać nowych danych starą kopią zapasową, uruchom komendę ponownie z włączoną opcją confirmar.",
        "restore_summary": "Kopia zapasowa z {created}: {alliances} sojuszy ({names}), {members} członków, klucz API: {api_key}.",
        "restore_key_yes": "tak",
        "restore_key_no": "nie",
        "restore_reading_t": "Czytanie kopii zapasowej…",
        "restore_done_t": "Kopia zapasowa przywrócona",
        "restore_done_x": "{summary}\n\nZamieniłem bazy danych bota i restartuję się, żeby wszystko wczytało się na czysto. Po powrocie potwierdzę tutaj.",
        "restore_fail_t": "Nie udało się przywrócić",
        "restore_fail_x": "Nie zrestartowałem bota i zostawiłem bazy danych bez zmian. Spróbuj ponownie za minutę; jeśli to się powtarza, daj znać.",
    },
}


def _t(lang: str, key: str, **kw) -> str:
    """Texto en el idioma del usuario; si falta la clave, español."""
    table = I18N.get(lang) or I18N["es"]
    text = table.get(key) or I18N["es"].get(key) or key
    return text.format(**kw) if kw else text


def _fmt_seconds(seconds, lang: str = "es") -> str | None:
    """Segundos -> '45 s', '5 min', '2 h' o '3 días', en el idioma.
    Los minutos y las horas se redondean hacia arriba: si la API dice
    que faltan 90 s para reintentar, mejor decir 2 min que 1."""
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return None
    if s < 0:
        return None
    if s < 60:
        return _t(lang, "dur_s", n=s)
    if s < 3600:
        return _t(lang, "dur_m", n=max(1, -(-s // 60)))
    if s < 86400:
        return _t(lang, "dur_h", n=max(1, -(-s // 3600)))
    return _t(lang, "f_days", n=max(1, -(-s // 86400)))


def _retry_info_text(data, lang: str = "es") -> str:
    """Texto extra para los embeds de 'sin datos': cuándo reintentar
    (retry_after de la API) y de cuándo son los datos (age_seconds o
    cached_at). Solo usa valores que la API devolvió de verdad: si no
    hay ninguno, devuelve '' y no se inventa nada."""
    if not isinstance(data, dict):
        return ""
    parts = []
    when = _fmt_seconds(data.get("retry_after"), lang)
    if when:
        parts.append(_t(lang, "retry_hint", when=when))
    age = None
    age_seconds = data.get("age_seconds")
    if isinstance(age_seconds, (int, float)):
        age = _fmt_seconds(age_seconds, lang)
    elif isinstance(data.get("cached_at"), str):
        try:
            dt = datetime.fromisoformat(data["cached_at"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age = _fmt_seconds(
                (datetime.now(timezone.utc) - dt).total_seconds(), lang)
        except ValueError:
            age = None
    if age:
        parts.append(_t(lang, "data_age", age=age))
    return (" " + " ".join(parts)) if parts else ""


# Etiquetas de huecos de equipo por idioma (los nombres de los jugadores,
# alianzas y héroes nunca se traducen: solo las etiquetas de la tarjeta).
_TIER_NAME = {
    "es": {"common": "Común", "uncommon": "Poco común", "rare": "Raro",
           "epic": "Épico", "epicc1": "Épico C1",
           "legendary": "Legendario", "legendaryc1": "Legendario C1",
           "legendaryc2": "Legendario C2", "legendaryc3": "Legendario C3",
           "legendaryc4": "Legendario C4", "legendaryc5": "Legendario C5",
           "mythic": "Mítico", "mythicc1": "Mítico C1", "mythicc2": "Mítico C2",
           "exalted": "Exaltado", "legendaryc6": "Legendario C6"},
    "en": {"common": "Common", "uncommon": "Uncommon", "rare": "Rare",
           "epic": "Epic", "epicc1": "Epic C1",
           "legendary": "Legendary", "legendaryc1": "Legendary C1",
           "legendaryc2": "Legendary C2", "legendaryc3": "Legendary C3",
           "legendaryc4": "Legendary C4", "legendaryc5": "Legendary C5",
           "mythic": "Mythic", "mythicc1": "Mythic C1", "mythicc2": "Mythic C2",
           "exalted": "Exalted", "legendaryc6": "Legendary C6"},
    "pl": {"common": "Zwykły", "uncommon": "Niezwykły", "rare": "Rzadki",
           "epic": "Epicki", "epicc1": "Epicki C1",
           "legendary": "Legendarny", "legendaryc1": "Legendarny C1",
           "legendaryc2": "Legendarny C2", "legendaryc3": "Legendarny C3",
           "legendaryc4": "Legendarny C4", "legendaryc5": "Legendarny C5",
           "mythic": "Mityczny", "mythicc1": "Mityczny C1", "mythicc2": "Mityczny C2",
           "exalted": "Wywyższony", "legendaryc6": "Legendarny C6"},
}
_CHIEF_LABELS_I18N = {
    "es": {"weapon": "Arma", "cap": "Casco", "coat": "Pechera",
           "pants": "Pantalón", "ring": "Anillo", "watch": "Reloj"},
    "en": {"weapon": "Weapon", "cap": "Cap", "coat": "Coat",
           "pants": "Pants", "ring": "Ring", "watch": "Watch"},
    "pl": {"weapon": "Broń", "cap": "Czapka", "coat": "Płaszcz",
           "pants": "Spodnie", "ring": "Pierścień", "watch": "Zegarek"},
}
_GEAR_LABELS_I18N = {
    "es": {"weapon": "Arma", "helmet": "Casco", "gloves": "Guantes",
           "chest": "Pecho", "boots": "Botas"},
    "en": {"weapon": "Weapon", "helmet": "Helmet", "gloves": "Gloves",
           "chest": "Chest", "boots": "Boots"},
    "pl": {"weapon": "Broń", "helmet": "Hełm", "gloves": "Rękawice",
           "chest": "Pancerz", "boots": "Buty"},
}
_FACTOR_LABEL_I18N = {
    "es": {"power": "⚡ Poder", "furnace": "🔥 Horno", "heroes": "🦸 Héroes",
           "chief_gear": "🛡️ Equipo de gobernador", "troops": "🪖 Tropas",
           "labyrinth": "🌀 Laberinto"},
    "en": {"power": "⚡ Power", "furnace": "🔥 Furnace", "heroes": "🦸 Heroes",
           "chief_gear": "🛡️ Governor gear", "troops": "🪖 Troops",
           "labyrinth": "🌀 Labyrinth"},
    "pl": {"power": "⚡ Moc", "furnace": "🔥 Piec", "heroes": "🦸 Bohaterowie",
           "chief_gear": "🛡️ Ekwipunek gubernatora", "troops": "🪖 Oddziały",
           "labyrinth": "🌀 Labirynt"},
}

# Texto de ayuda de /tka-oracle por idioma. Los nombres de los comandos
# y sus parámetros no se traducen: solo la explicación. La opción de
# /idioma se muestra en su propio idioma (español, English, polski).
HELP_BODY = {
    "es": (
        "Comandos de **TKA BOT** por grupo: escribe el grupo y elige. "
        "Datos públicos de Whiteout Stats, gratis.\n\n"
        "• **/jugador** — perfil (Overview/Heroes/Standings/History/Redemptions/Eventos/Map/Island) · tarjeta · equipo · poder · tablas · isla · reporte · mejorar · ubicar · nombres · comparar · simular · registro\n"
        "• **/estado** — info (Overview/SvS/Boards/Alliances/Furnace/Activity/Eventos/Gobierno/Transfers/Instalaciones/Historial/Map) · buscar · ranking · comparar · top-jugadores · top-alianzas · top-hornos · top-islas · instalaciones · casilla · resumen · prep · svs\n"
        "• **/alianza** — info (Overview/Members/Boards/Activity/Joined/Furnace/Hive map/Eventos/Composición/Auditoría/Historial) · comparar · colmena · registrar · salir · ajustes\n"
        "• **/transferencias** — ventana · guia · reclutar\n"
        "• **/codigos** — códigos de regalo recientes\n"
        "• **/oso** — agregar · ver · historial\n"
        "• **/ministro** — apartar · cancelar · lista · archivos\n"
        "• **/bot** — ayuda · idioma · idea · canal · cuota\n"
        "• **/admin** — menu · salud · actualizar · restaurar · vigilancia · respaldo · alertas-whiteout (opt-in, no activadas)\n"
        "• **/tema** — tema visual del bot\n\n"
        "Ejemplo: `/jugador perfil` con nombre o ID. Los datos pueden "
        "llevar hasta 1 hora de retraso. La llave es la misma de "
        "Player Sync (/alianza ajustes)."
    ),
    "en": (
        "**TKA BOT** commands by group: type the group and pick. "
        "Public Whiteout Stats data, free.\n\n"
        "• **/jugador** — perfil (Overview/Heroes/Standings/History/Redemptions/Eventos/Map/Island) · tarjeta · equipo · poder · tablas · isla · reporte · mejorar · ubicar · nombres · comparar · simular · registro\n"
        "• **/estado** — info (with map) · buscar · ranking · top-jugadores · top-alianzas · top-hornos · top-islas · instalaciones · casilla · resumen · prep · svs\n"
        "• **/alianza** — info (Overview/Members/Boards/Activity/Joined/Furnace/Hive map/Eventos/Composición/Auditoría/Historial) · comparar · colmena · registrar · salir · ajustes\n"
        "• **/transferencias** — ventana · guia · reclutar\n"
        "• **/codigos** — recent gift codes\n"
        "• **/oso** — agregar · ver · historial\n"
        "• **/ministro** — apartar · cancelar · lista · archivos\n"
        "• **/bot** — ayuda · idioma · idea · canal · cuota\n"
        "• **/admin** — menu · salud · actualizar · restaurar · vigilancia · respaldo (admins only)\n"
        "• **/tema** — bot visual theme\n\n"
        "Example: `/jugador perfil` with a name or ID. Data may be up "
        "to 1 hour old. The key is the same as Player Sync "
        "(/alianza ajustes)."
    ),
    "pl": (
        "Komendy **TKA BOT** według grup: wpisz grupę i wybierz. "
        "Publiczne dane Whiteout Stats, za darmo.\n\n"
        "• **/jugador** — perfil (Overview/Heroes/Standings/History/Redemptions/Eventos/Map/Island) · tarjeta · equipo · poder · tablas · isla · reporte · mejorar · ubicar · nombres · comparar · simular · registro\n"
        "• **/estado** — info (z mapą) · buscar · ranking · top-jugadores · top-alianzas · top-hornos · top-islas · instalaciones · casilla · resumen · prep · svs\n"
        "• **/alianza** — info (Overview/Members/Boards/Activity/Joined/Furnace/Hive map/Eventos/Composición/Auditoría/Historial) · comparar · colmena · registrar · salir · ajustes\n"
        "• **/transferencias** — ventana · guia · reclutar\n"
        "• **/codigos** — ostatnie kody prezentowe\n"
        "• **/oso** — agregar · ver · historial\n"
        "• **/ministro** — apartar · cancelar · lista · archivos\n"
        "• **/bot** — ayuda · idioma · idea · canal · cuota\n"
        "• **/admin** — menu · salud · actualizar · restaurar · vigilancia · respaldo (tylko admini)\n"
        "• **/tema** — motyw wizualny bota\n\n"
        "Przykład: `/jugador perfil` z nazwą lub ID. Dane mogą mieć "
        "do 1 godziny opóźnienia. Klucz jest ten sam co w Player Sync "
        "(/alianza ajustes)."
    ),
}

# --- Textos de error, todos en español ---------------------------------------


def _error_embed(title: str, text: str, lang: str = "es") -> discord.Embed:
    embed = discord.Embed(title=f"TKA BOT — {title}", description=text, color=BLUE)
    embed.set_footer(text=_t(lang, "footer_error"))
    return embed


ERR_NO_KEY = _error_embed(
    "Falta la llave de la API",
    "No hay una llave de Whiteout Stats configurada.\n\n"
    "Ponla en **/alianza ajustes → Player Sync → API Key** (es la misma llave que "
    "usa el sync diario), o como variable de entorno `WOS_STATS_KEY` en Render. "
    "Sin llave no puedo consultar jugadores, alianzas ni estados.",
)
ERR_RATE_LIMIT = _error_embed(
    "Límite de consultas alcanzado",
    "Whiteout Stats me dijo que esperemos un poco (demasiadas consultas). "
    "Inténtalo de nuevo en un minuto. Los datos quedan en caché 10 minutos, "
    "así que la próxima consulta igual puede salir de ahí.",
)
ERR_SERVICE = _error_embed(
    "Whiteout Stats no responde",
    "El servicio de datos está saturado o no disponible en este momento "
    "(error 503). Inténtalo de nuevo en un minuto.",
)


def _frosty_embed(what: str, lang: str = "es") -> discord.Embed:
    return _error_embed(
        _t(lang, "err_frosty_t"),
        _t(lang, "err_frosty_x", what=what),
        lang,
    )


# --- Formato -----------------------------------------------------------------


def _num(value) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "—"


def _power(value) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return "—"
    if n <= 0:
        # Un 0 de la API en un top no es un dato real (p. ej. TheCat
        # salió #1 con poder "0" el 22 dic 2026): se muestra como
        # sin datos, nunca como poder cero.
        return "—"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    return f"{n:,}"


def _furnace(raw) -> str:
    try:
        return format_furnace_level(raw)
    except Exception:
        return str(raw) if raw is not None else "—"


def _shield_text(player: dict, lang: str = "es") -> str:
    end = player.get("shield_endtime")
    if not end:
        return _t(lang, "shield_no_data")
    dt = _parse_ts(end)
    if dt is None:
        return _t(lang, "shield_until", end=end)
    if dt > datetime.now(timezone.utc):
        return _t(lang, "shield_on", ts=int(dt.timestamp()))
    return _t(lang, "shield_off")


def _coords(player: dict, lang: str = "es") -> str:
    x, y = player.get("x"), player.get("y")
    if x is None or y is None:
        return _t(lang, "coords_unavailable")
    return f"({x}, {y})"


# --- Fuente, hora y confianza (opción 3, 23 dic 2026) -----------------------
# Una tarjeta puede mezclar datos de distinta antigüedad (horno/alianza
# distintos según la fuente y escudo sin escanear). Cada tarjeta
# importante dice de dónde sale, de cuándo es si la API lo publica, qué
# falta y por qué (oculto / no escaneado / no consta) y si el registro
# local del bot no coincide. Nunca se inventa una hora: si Whiteout Stats
# no la publica, se dice y la confianza baja a media.
_SRC_LABELS = {
    "es": {"field": "🧭 Fuente y confianza", "source": "Fuente: Whiteout Stats",
           "at": "dato de <t:{ts}:F> (<t:{ts}:R>)",
           "no_time": "la API no publicó la hora del escaneo (puede llevar hasta ~1 h de retraso)",
           "stale": "copia guardada, actualización en cola",
           "fresh": "marcado al día por la API",
           "conf": "confianza {level}", "high": "alta", "medium": "media",
           "low": "baja", "missing": "Falta: {what}",
           "local_ok": "Registro local del bot: coincide en nombre/estado/alianza/horno.",
           "local_none": "Registro local del bot: sin fila para este FID (no está en el registro o aún no sincroniza).",
           "local_diff": "⚠️ Discrepancia con el registro local: {what}. Se muestra Whiteout Stats; el local puede ir atrasado (sync diario)."},
    "en": {"field": "🧭 Source and confidence", "source": "Source: Whiteout Stats",
           "at": "data from <t:{ts}:F> (<t:{ts}:R>)",
           "no_time": "the API did not publish the scan time (may lag up to ~1 h)",
           "stale": "stored copy, refresh queued",
           "fresh": "marked up to date by the API",
           "conf": "confidence {level}", "high": "high", "medium": "medium",
           "low": "low", "missing": "Missing: {what}",
           "local_ok": "Bot local registry: name/state/alliance/furnace match.",
           "local_none": "Bot local registry: no row for this FID (not registered or not synced yet).",
           "local_diff": "⚠️ Differs from the local registry: {what}. Showing Whiteout Stats; local may lag (daily sync)."},
    "pl": {"field": "🧭 Źródło i pewność", "source": "Źródło: Whiteout Stats",
           "at": "dane z <t:{ts}:F> (<t:{ts}:R>)",
           "no_time": "API nie podało czasu skanu (może mieć do ~1 h opóźnienia)",
           "stale": "zapisana kopia, odświeżenie w kolejce",
           "fresh": "API oznacza jako aktualne",
           "conf": "pewność {level}", "high": "wysoka", "medium": "średnia",
           "low": "niska", "missing": "Brakuje: {what}",
           "local_ok": "Lokalny rejestr bota: nazwa/stan/sojusz/piec zgodne.",
           "local_none": "Lokalny rejestr bota: brak wiersza dla tego FID.",
           "local_diff": "⚠️ Różnica względem rejestru lokalnego: {what}. Pokazano Whiteout Stats; lokalny może się spóźniać (sync dzienny)."},
}
_TS_KEYS = ("scanned_at", "last_scanned_at", "last_scan_at", "scan_time",
            "cached_at", "updated_at", "last_updated_at", "fetched_at",
            "generated_at", "as_of", "timestamp")


def _parse_ts(value):
    """Epoch (s o ms) o ISO -> datetime UTC, o None. Nunca inventa."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 10_000_000_000:  # milisegundos
            ts /= 1000.0
        if ts <= 0:
            return None
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            return _parse_ts(float(text))
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def _data_timestamp(data, player=None, now=None):
    """Hora del dato según la API, o None si no la publica.

    Busca en la respuesta, su `meta` y el jugador; `age_seconds` se
    convierte restándolo de ahora. La hora de la CONSULTA no se usa
    como hora del escaneo: eso sería inventar frescura."""
    now = now or datetime.now(timezone.utc)
    containers = []
    if isinstance(data, dict):
        containers.append(data)
        if isinstance(data.get("meta"), dict):
            containers.append(data["meta"])
    if isinstance(player, dict):
        containers.append(player)
    for box in containers:
        for key in _TS_KEYS:
            dt = _parse_ts(box.get(key))
            if dt is not None:
                return dt
        age = box.get("age_seconds")
        if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 0:
            return now - timedelta(seconds=float(age))
    return None


def _local_discrepancies(player, local, alliance_tag=None) -> list:
    """Diferencias nombre/estado/alianza/horno API vs registro local.

    `local` = (fid, nickname, kid, alliance_id, power, furnace_lv) o
    None. El poder no se compara: cambia a cada rato y solo haría
    ruido. Devuelve textos cortos 'campo: API X vs local Y'."""
    if not local or not isinstance(player, dict):
        return []
    _fid, nick, kid, _alliance, _power_lv, furnace_lv = (list(local) + [None] * 6)[:6]
    diffs = []
    api_name = str(player.get("nick_name") or "").strip()
    if api_name and nick and api_name.lower() != str(nick).strip().lower():
        diffs.append(f"nombre API «{api_name}» vs local «{nick}»")
    if player.get("kid") is not None and kid is not None \
            and str(player["kid"]) != str(kid):
        diffs.append(f"estado API {player['kid']} vs local {kid}")
    api_tag = str(_alliance_dict(player).get("abbr") or "").strip()
    if api_tag and alliance_tag and alliance_tag != "—" \
            and api_tag.lower() != str(alliance_tag).lower():
        diffs.append(f"alianza API [{api_tag}] vs local [{alliance_tag}]")
    api_furnace = _furnace(player.get("furnace_level"))
    local_furnace = _furnace(furnace_lv) if furnace_lv else "—"
    if api_furnace != "—" and local_furnace != "—" and api_furnace != local_furnace:
        diffs.append(f"horno API {api_furnace} vs local {local_furnace}")
    return diffs


def _source_confidence_text(data=None, player=None, lang="es", missing=None,
                            local=None, alliance_tag=None, now=None) -> str:
    """Bloque fuente/hora/confianza para una tarjeta.

    Confianza alta solo con hora publicada reciente (≤1 h) y sin
    huecos; media si la API no da hora o el dato es viejo; baja si
    falta algo importante (oculto/no escaneado) o hay discrepancia
    con el registro local."""
    labels = _SRC_LABELS.get(lang) or _SRC_LABELS["es"]
    now = now or datetime.now(timezone.utc)
    dt = _data_timestamp(data, player, now=now)
    parts = [labels["source"]]
    if dt is not None:
        parts.append(labels["at"].format(ts=int(dt.timestamp())))
    else:
        parts.append(labels["no_time"])
    fresh = data.get("fresh") if isinstance(data, dict) else None
    if fresh is False:
        parts.append(labels["stale"])
    elif fresh is True:
        parts.append(labels["fresh"])
    diffs = _local_discrepancies(player, local, alliance_tag)
    if missing or diffs:
        level = labels["low"]
    elif dt is not None and (now - dt) <= timedelta(hours=1) and fresh is not False:
        level = labels["high"]
    else:
        level = labels["medium"]
    parts.append(labels["conf"].format(level=level))
    lines = [" · ".join(parts) + "."]
    if missing:
        lines.append(labels["missing"].format(what="; ".join(missing)) + ".")
    if local is not None:
        if diffs:
            lines.append(labels["local_diff"].format(what="; ".join(diffs)))
        else:
            lines.append(labels["local_ok"])
    return "\n".join(lines)[:1024]


def _add_source_field(embed, data=None, player=None, lang="es", missing=None,
                      local=None, alliance_tag=None) -> None:
    labels = _SRC_LABELS.get(lang) or _SRC_LABELS["es"]
    embed.add_field(
        name=labels["field"],
        value=_source_confidence_text(data, player, lang, missing, local,
                                      alliance_tag),
        inline=False)


def _hive_shield_coverage(rows, lang="es") -> str:
    """Cobertura de escudos de los miembros CONSULTADOS en /hive.

    `rows` = [(estado_escudo, hora_dato_o_None), ...] con estado
    'on'/'off'/'unscanned'/'error'. 'Sin datos' nunca se cuenta como
    sin escudo. Horas: solo las que la API publicó de verdad."""
    total = len(rows)
    on = sum(1 for s, _ in rows if s == "on")
    off = sum(1 for s, _ in rows if s == "off")
    unscanned = sum(1 for s, _ in rows if s == "unscanned")
    error = sum(1 for s, _ in rows if s == "error")
    lines = [
        f"De los **{total}** miembros consultados (top 10 por poder, para "
        f"no gastar cuota en todo el roster):",
        f"🛡️ Con escudo confirmado: **{on}**",
        f"🔓 Sin escudo confirmado (escudo vencido): **{off}**",
        f"❔ No escaneados (sin dato, NO significa sin escudo): **{unscanned}**",
    ]
    if error:
        lines.append(f"⚠️ Sin respuesta de la API en esta consulta: **{error}**")
    stamps = [dt for _s, dt in rows if dt is not None]
    if stamps:
        oldest, newest = min(stamps), max(stamps)
        lines.append(
            f"🕒 Hora del dato: más viejo <t:{int(oldest.timestamp())}:R>, "
            f"más nuevo <t:{int(newest.timestamp())}:R> "
            f"({len(stamps)}/{total} con hora publicada).")
    else:
        lines.append("🕒 La API no publicó la hora de escaneo de estos "
                     "miembros; el dato puede llevar hasta ~1 h de retraso.")
    return "\n".join(lines)[:1024]


def _card(title: str, description: str = "", lang: str = "es") -> discord.Embed:
    embed = discord.Embed(title=f"🔵 {title}", description=description, color=BLUE)
    embed.set_footer(text=_t(lang, "footer_card"))
    return embed


def _field(embed: discord.Embed, name: str, value, inline: bool = True) -> None:
    v = str(value).strip() if value not in (None, "") else "—"
    n = str(name).strip() or "—"
    embed.add_field(name=n[:256], value=(v or "—")[:1024], inline=inline)


def _embed_text_len(embed: discord.Embed) -> int:
    total = len(embed.title or "") + len(embed.description or "")
    total += len((embed.footer.text if embed.footer else "") or "")
    total += len((embed.author.name if embed.author else "") or "")
    total += sum(len(f.name or "") + len(f.value or "") for f in embed.fields)
    return total


def _sanitize_embed(embed: discord.Embed) -> discord.Embed:
    """Devuelve una copia que Discord acepta: <=25 campos y <=6000
    caracteres totales. Una tarjeta completa (p. ej. Boruta4, con
    equipo, tropas, ranks, desglose y nota de duplicado) puede pasar
    de 6000 aunque cada campo respete su límite de 1024; Discord
    rechazaba el embed entero y solo salía el título. Aquí los
    campos cortos quedan intactos y los largos comparten el
    presupuesto restante, sin perder ningún campo."""
    title = (embed.title or "").strip()[:256] or None
    description = (embed.description or "").strip()[:4096] or None
    footer = ((embed.footer.text if embed.footer else "") or "").strip()[:2048]
    author = ((embed.author.name if embed.author else "") or "").strip()[:256]
    fields = []
    for f in list(embed.fields)[:25]:
        name = (f.name or "").strip()[:256] or "—"
        value = (f.value or "").strip()[:1024] or "—"
        fields.append([name, value, bool(f.inline)])
    budget = 5900 - len(title or "") - len(description or "") - len(footer) - len(author)
    budget -= sum(len(name) for name, _value, _inline in fields)
    if fields and sum(len(value) for _name, value, _inline in fields) > budget:
        # Water-filling: primero se recortan solo los valores largos.
        remaining = max(budget, len(fields))
        pending = list(range(len(fields)))
        caps = [0] * len(fields)
        while pending:
            share = max(1, remaining // len(pending))
            short = [i for i in pending if len(fields[i][1]) <= share]
            if not short:
                for i in pending:
                    caps[i] = share
                break
            for i in short:
                caps[i] = len(fields[i][1])
                remaining -= caps[i]
                pending.remove(i)
        for i, cap in enumerate(caps):
            if len(fields[i][1]) > cap:
                fields[i][1] = (fields[i][1][:max(1, cap - 1)].rstrip() + "…")[:cap] or "—"
    clean = discord.Embed(title=title, description=description, color=embed.color)
    if author:
        icon = embed.author.icon_url if embed.author else None
        clean.set_author(name=author, icon_url=icon if str(icon or "").startswith(("http://", "https://")) else None)
    for name, value, inline in fields:
        clean.add_field(name=name, value=value, inline=inline)
    thumb = embed.thumbnail.url if embed.thumbnail else None
    if str(thumb or "").startswith(("http://", "https://")):
        clean.set_thumbnail(url=thumb)
    image = embed.image.url if embed.image else None
    if str(image or "").startswith(("http://", "https://")):
        clean.set_image(url=image)
    if footer:
        icon = embed.footer.icon_url if embed.footer else None
        clean.set_footer(text=footer, icon_url=icon if str(icon or "").startswith(("http://", "https://")) else None)
    return clean


def _embed_plain_text(embed: discord.Embed) -> str:
    """Respaldo en texto con TODOS los datos, no solo el título."""
    lines = []
    if embed.title:
        lines.append(f"**{embed.title}**")
    if embed.description:
        lines.append(embed.description)
    fields = list(embed.fields)
    if fields:
        used = sum(len(line) + 1 for line in lines)
        footer_len = len(embed.footer.text) + 1 if embed.footer and embed.footer.text else 0
        cap = max(40, (1880 - used - footer_len) // len(fields))
        for f in fields:
            value = f.value or "—"
            if len(value) > cap:
                value = value[:max(1, cap - 1)].rstrip() + "…"
            lines.append(f"**{f.name}:** {value}")
    if embed.footer and embed.footer.text:
        lines.append(embed.footer.text)
    return "\n".join(lines)[:1900] or "TKA Oracle"


def _as_list(value) -> list:
    """Cualquier cosa parecida a una lista de filas -> lista de dicts."""
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        for key in ("entries", "rows", "ranks", "board", "data", "items"):
            if isinstance(value.get(key), list):
                return [v for v in value[key] if isinstance(v, dict)]
        return []
    return []


def _board_rows(boards, key: str) -> list:
    """Filas de un tablero (`alliance_power`, `personal_power`, ...) en
    cualquier forma que Whiteout Stats pueda devolverlo. La documentación
    de https://api.whiteoutstats.com/ sí especifica las FILAS (alianzas:
    aid/abbr/name/score; jugadores: uid/chief_id/nick_name/score), pero
    el envoltorio varía: dict por slug, lista de {type/key, entries/rows}
    o dict con `entries` dentro. El resumen del tablero (p. ej. un dict
    con label/title "Alliance Power") NUNCA es una fila: si un tablero
    no trae entradas, se devuelve [] para que el llamador pida
    GET /v1/states/{kid}/ranks. El código anterior hacía `boards.get(key)`
    y se rompía con AttributeError si `boards` era una lista — después de
    `defer()`, sin try/except, eso dejaba al bot en "pensando..." para
    siempre. Aquí nunca se levanta una excepción por la forma."""
    if isinstance(boards, dict):
        return _as_list(boards.get(key))
    if isinstance(boards, list):
        for board in boards:
            if not isinstance(board, dict):
                continue
            slug = board.get("type") or board.get("key") or board.get("board") or board.get("name")
            if slug == key:
                return _as_list(
                    board.get("entries") or board.get("rows") or board.get("ranks")
                    or board.get("data") or board.get("board") or board.get("items")
                )
        return []
    return []


def _rows_from(data) -> list:
    """Filas de GET /v1/states/{kid}/ranks en cualquier forma plausible:
    lista directa, {"ranks": [...]}, {"entries": [...]}, {"rows": [...]},
    {"board": {"rows": [...]}}, {"boards": [{..., "rows": [...]}]}.
    El resumen de un tablero NUNCA es una fila: si la respuesta trae
    una lista de tableros (p. ej. [{"key": "alliance_power", "title":
    "Alliance Power", "rows": [...]}]), se baja hasta las entradas del
    tablero en vez de tomar el resumen como si fuera una alianza (eso
    pintaba "1. Alliance Power — —" en /top y /estado el 1 dic 2026).
    Una lista candidata solo se acepta si al menos una de sus filas
    tiene nombre usable según _rank_row; si ninguna forma trae
    entradas reales, []."""
    if isinstance(data, list):
        return _as_list(data)
    if not isinstance(data, dict):
        return []
    candidates = []
    for key in ("ranks", "entries", "rows", "data"):
        value = data.get(key)
        if isinstance(value, list):
            candidates.append(value)
    board = data.get("board")
    if isinstance(board, dict):
        for key in ("entries", "rows", "ranks", "data"):
            value = board.get(key)
            if isinstance(value, list):
                candidates.append(value)
    boards = data.get("boards")
    if isinstance(boards, list):
        for item in boards:
            if not isinstance(item, dict):
                continue
            for key in ("entries", "rows", "ranks", "data"):
                value = item.get(key)
                if isinstance(value, list):
                    candidates.append(value)
    for cand in candidates:
        rows = _as_list(cand)
        if rows and any(_rank_row(r) is not None for r in rows[:10]):
            return rows
    return []


_RANK_NAME_KEYS = ("nick_name", "nickname", "name", "player_name",
                   "alliance_name", "tag", "abbr")
_RANK_POWER_KEYS = ("score", "power", "total_power", "personal_power",
                    "chief_power", "value", "points")


def _positive_number(value):
    """Número positivo o None. Acepta dicts {"value": N} de stats."""
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _rank_power_value(*mappings):
    """Mayor poder positivo entre todas las claves plausibles.

    Whiteout Stats a veces manda `score: 0` en la fila de un top pero
    el poder real en otro campo (`power`/`total_power`, o dentro del
    dict anidado player/alliance). Tomar la primera clave presente
    pintaba "1. TheCat — 0" (22 dic 2026). Aquí un 0 nunca gana: si
    ningún campo trae un número positivo, devuelve None (sin datos).
    """
    best = None
    for mapping in mappings:
        if not isinstance(mapping, dict):
            continue
        for key in _RANK_POWER_KEYS:
            n = _positive_number(mapping.get(key))
            if n is not None and (best is None or n > best):
                best = n
        stats = mapping.get("stats")
        if isinstance(stats, dict):
            for key in ("personal_power", "total_power", "power"):
                n = _positive_number(stats.get(key))
                if n is not None and (best is None or n > best):
                    best = n
    return best

# Slugs de tablero de https://api.whiteoutstats.com/ (State): un dict
# con type/key igual a uno de estos y sin identificadores de entrada
# es el resumen del tablero, no una fila.
_BOARD_SLUGS = (
    "alliance_power", "alliance_kills", "personal_power", "kills",
    "furnace", "rebel_conquest", "single_hero", "hero_total",
    "troop_power", "building_power", "research_power", "hero_no_equip",
    "hero_equip", "chief_gear", "chief_charm", "pet_power",
    "island_prosperity", "migrant_score", "labyrinth", "land_of_heroes",
    "cave_of_monsters", "charm_mine", "research_center", "gear_forge",
    "gaia_heart", "master_power",
)


def _is_board_summary(row: dict) -> bool:
    """True si el dict es el resumen de un tablero (label/title de
    tablero, o type/key con el slug de un tablero) y NO una entrada:
    no trae identificadores de entrada (aid/abbr/uid/chief_id/nick_name).
    Un resumen así tomado como fila pintaba "1. Alliance Power — —"."""
    if not isinstance(row, dict):
        return False
    has_entry_id = (
        row.get("aid") is not None or row.get("uid") is not None
        or row.get("chief_id") is not None
        or (isinstance(row.get("abbr"), str) and row["abbr"].strip())
        or (isinstance(row.get("nick_name"), str) and row["nick_name"].strip())
    )
    if has_entry_id:
        return False
    if "label" in row or "title" in row:
        return True
    slug = row.get("type") or row.get("key")
    return isinstance(slug, str) and slug in _BOARD_SLUGS


def _rank_row(row):
    """Normaliza una fila de un tablero de ranks a (nombre, poder).

    La documentación de https://api.whiteoutstats.com/ especifica las
    filas (alianzas: aid/abbr/name/score; jugadores: uid/chief_id/
    nick_name/score), pero en vivo (1 dic 2026) la respuesta llegó
    envuelta en una lista de tableros y el código tomaba el resumen del
    tablero ("Alliance Power") como si fuera una entrada. Aquí se buscan
    el nombre y el poder en todas las claves plausibles, incluido un dict
    anidado `player`/`alliance` y filas en forma de lista [nombre, poder];
    un resumen de tablero nunca es una fila (ver _is_board_summary).
    Devuelve None si la fila no tiene un nombre usable: esa fila no se
    pinta (y si ninguna fila sirve, el tablero dice "Sin datos" en vez
    de "?"s). El poder puede faltar: entonces se muestra "—". Nunca se
    inventa un nombre ni un poder."""
    if isinstance(row, (list, tuple)):
        name = next((v for v in row if isinstance(v, str) and v.strip()), None)
        numeros = [n for n in (_positive_number(v) for v in row) if n]
        power = max(numeros) if numeros else None
        return (name.strip(), power) if name else None
    if not isinstance(row, dict):
        return None
    if _is_board_summary(row):
        return None
    inner = row
    for nest in ("player", "alliance"):
        if isinstance(row.get(nest), dict):
            inner = row[nest]
            break
    name = None
    for mapping in (inner, row):
        for key in _RANK_NAME_KEYS:
            value = mapping.get(key)
            if isinstance(value, str) and value.strip():
                name = value.strip()
                break
        if name:
            break
    # Alianza con abbr y nombre distintos: "[TKA] TheKingsAssemble".
    abbr = inner.get("abbr") or row.get("abbr")
    full = inner.get("name") or row.get("name")
    if (isinstance(abbr, str) and abbr.strip()
            and isinstance(full, str) and full.strip()
            and abbr.strip() != full.strip()):
        name = f"[{abbr.strip()}] {full.strip()}"
    power = _rank_power_value(inner, row)
    if not name:
        return None
    return (name, power)


def _rank_lines(rows, lang: str = "es") -> list | None:
    """Líneas "1. **Nombre** — 1.05B" de un tablero de ranks, o None si
    ninguna fila tiene un nombre usable (el llamador pone "Sin datos").
    La numeración es continua: las filas sin nombre no dejan huecos."""
    lineas = []
    for row in (rows or []):
        if len(lineas) >= 10:
            break
        parsed = _rank_row(row)
        if parsed is None:
            continue
        name, power = parsed
        if not power:
            # Sin poder positivo no es una fila de top: no se pinta
            # como #1 con "0"/"—" (caso TheCat, 22 dic 2026).
            continue
        lineas.append(f"{len(lineas) + 1}. **{name}** — {_power(power)}")
    return lineas or None


def _int0(value) -> int:
    """Entero o 0 si el valor no es un número (para ordenar sin romper
    el comando si la API manda un poder como texto raro)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _ci_get(mapping: dict, *keys):
    """Primer valor no nulo buscando las claves sin distinguir
    mayúsculas/minúsculas (la forma exacta de los campos de héroes no
    está documentada en https://api.whiteoutstats.com/)."""
    if not isinstance(mapping, dict):
        return None
    lowered = {str(k).lower(): v for k, v in mapping.items()}
    for key in keys:
        value = lowered.get(str(key).lower())
        if value is not None:
            return value
    return None


# --- Héroes / equipo de arena (forma tolerante, nunca se inventa nada) --------

GEAR_SLOTS = ("weapon", "helmet", "gloves", "chest", "boots")
GEAR_LABELS = {
    "weapon": "Arma",
    "helmet": "Casco",
    "gloves": "Guantes",
    "chest": "Pecho",
    "boots": "Botas",
}
# Palabras que delatan el hueco de equipo cuando viene en lista con
# nombres de pieza en vez de huecos ("Sword of...", "Helmet", ...).
# Incluye los nombres reales del juego: Goggles (gafas), Gauntlets
# (guantes), Belt (cinturón) y el arma exclusiva de cada héroe.
GEAR_KEYWORDS = {
    "weapon": ("weapon", "sword", "dagger", "bow", "staff", "gun", "blade",
               "arma", "exclusive"),
    "helmet": ("helmet", "helm", "casco", "hat", "crown", "goggle", "gafa"),
    "gloves": ("glove", "gauntlet", "guante"),
    "chest": ("chest", "armor", "armour", "pecho", "plate", "coat", "belt",
              "cintur"),
    "boots": ("boot", "bota", "shoe", "greave"),
}


def _gear_level(item) -> str | None:
    """Nivel de una pieza de equipo: un número, o un dict con level/lv."""
    if isinstance(item, (int, float)):
        return str(int(item))
    if isinstance(item, str) and item.strip().isdigit():
        return item.strip()
    if isinstance(item, dict):
        level = _ci_get(item, "level", "lv", "lvl", "gear_level", "tier_level")
        if level is not None:
            return str(level)
    return None


def _gear_slot_for(item: dict) -> str | None:
    """A qué hueco pertenece una pieza que viene en lista."""
    text = " ".join(
        str(_ci_get(item, "slot", "type", "name", "key", "piece") or "")
        for _ in [0]
    ).lower()
    for slot, words in GEAR_KEYWORDS.items():
        if any(word in text for word in words):
            return slot
    return None


def _gear_int(value) -> int | None:
    """Entero de un campo de equipo (enhancement/refine), o None si no
    viene o no es un número. Los bool no cuentan."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return None


# Calidad de una pieza de equipo de héroe -> color de fondo de la
# casilla, como Oracle y como el juego: Común gris, Poco común verde,
# Raro azul, Épico morado, Mítico dorado, Legendario rojo.
_HERO_GEAR_TILE_NEUTRAL = (58, 130, 200)
_HERO_GEAR_QUALITY_BG = {
    "common": (118, 122, 130),
    "uncommon": (46, 160, 67),
    "rare": (52, 120, 220),
    "epic": (150, 80, 200),
    "mythic": (198, 152, 48),
    "legendary": (168, 42, 48),
}
_HERO_GEAR_QUALITY_WORDS = {
    "common": ("common", "comun", "grey", "gray", "gris", "1"),
    "uncommon": ("uncommon", "pococomun", "green", "verde", "2"),
    "rare": ("rare", "raro", "blue", "azul", "3"),
    "epic": ("epic", "epico", "purple", "morado", "4"),
    "mythic": ("mythic", "mitico", "gold", "golden", "dorado", "5"),
    "legendary": ("legendary", "legendario", "red", "rojo", "6"),
}


def _gear_quality(item) -> str | None:
    """Calidad canónica de una pieza ("common".."legendary") desde
    quality_key / quality / quality_label, en cualquier
    capitalización o como número 1-6. None si no viene o no se
    reconoce: nunca se inventa una calidad."""
    if not isinstance(item, dict):
        return None
    raw = _ci_get(item, "quality_key", "quality", "quality_label")
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = str(int(raw))
    text = str(raw).lower().replace(" ", "").replace("_", "").replace("-", "")
    # Quita acentos ("Épico" -> "epico") para comparar con las claves.
    import unicodedata
    text = "".join(
        ch for ch in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(ch))
    for quality, words in _HERO_GEAR_QUALITY_WORDS.items():
        if text in words:
            return quality
    return None


def _parse_hero_gear_item(item) -> dict | None:
    """Una pieza de equipo normalizada:
    {level, enhancement_level, refine_level, quality, red}.

    - level es el "Nv. X" de abajo, igual que el "Lv. X" de Oracle:
      en las 4 piezas es refine_level (maestría, 0-20; ej. 10/11/15),
      NO gear_level. En la API gear_level duplica el enhancement
      total (100-200), y usarlo abajo repetía la insignia (+179 y
      Nv. 179). El arma exclusiva no trae refine: su level es el
      nivel del widget (ej. 6/8/10).
    - enhancement_level es la mejora total de la API (0-200): la
      insignia se muestra como en el juego/Oracle, restando 100 si
      ya ascendió a rojo (101 -> 1, 179 -> 79, 200 -> 100).
    - refine_level es la forja de maestría; red es true con
      enhancement 101+ (equipo Legendario/rojo).
    Cualquier campo puede faltar -> None, nunca se inventa. Solo se
    devuelve la pieza si trae nivel o enhancement; sin nada no hay
    casilla."""
    if isinstance(item, dict):
        red_raw = _ci_get(item, "red", "is_red")
        enhancement = _gear_int(
            _ci_get(item, "enhancement_level", "enhancement",
                    "enhance_level", "upgrade_level"))
        refine = _gear_int(
            _ci_get(item, "refine_level", "refinement_level",
                    "mastery_level", "mastery"))
        if refine is not None:
            level = str(refine)
        elif enhancement is not None:
            # Pieza sin maestría registrada: abajo no se inventa un
            # nivel; la casilla sale con la insignia y Nv. —.
            level = None
        else:
            level = _gear_level(item)
        if level is None and enhancement is None:
            return None
        return {
            "level": level,
            "enhancement_level": enhancement,
            "refine_level": refine,
            "quality": _gear_quality(item),
            "red": red_raw if isinstance(red_raw, bool) else None,
        }
    level = _gear_level(item)
    if level is None:
        return None
    return {"level": level, "enhancement_level": None,
            "refine_level": None, "quality": None, "red": None}


def _gear_level_of(value) -> str | None:
    """El nivel "Nv. X" de una pieza, valga la forma vieja (número o
    texto) o la nueva (dict de _parse_hero_gear_item)."""
    if isinstance(value, dict):
        return value.get("level")
    return _gear_level(value)


def _gear_tile_bg(value) -> tuple:
    """Color de fondo de la casilla de una pieza de equipo (no el
    arma): por calidad; si no trae calidad pero red es true, rojo
    Legendario; si no trae nada, el azul-hielo neutro de antes. El
    arma exclusiva siempre usa azul-hielo (no tiene calidad/mejora
    en el esquema)."""
    if isinstance(value, dict):
        # Rojo manda sobre la calidad: una pieza ascendida puede
        # seguir viniendo quality=mythic con red=true (ej. botas
        # +179 de Blanchette salían doradas y en Oracle van rojas).
        enh = value.get("enhancement_level")
        if value.get("red") is True or (isinstance(enh, int) and enh > 100):
            return _HERO_GEAR_QUALITY_BG["legendary"]
        quality = value.get("quality")
        if quality in _HERO_GEAR_QUALITY_BG:
            return _HERO_GEAR_QUALITY_BG[quality]
    return _HERO_GEAR_TILE_NEUTRAL


# Color de la insignia de mejora por etapa de empowerment, según
# capturas del juego (Brandon 2026-12-29 y mochilas públicas):
# Legendario +20/+35/+39 verde, +59 azul, +60/+79 morado,
# +80/+88/+99 naranja, +100 rojo. Sin empowerment todavía
# (Legendario +1..19 y todo Mítico, incl. +100 dorado) la insignia
# va blanca, como el +40/+74/+100 mítico de las capturas.
_ENHANCEMENT_BADGE_WHITE = ((255, 248, 240), (10, 8, 6))
_ENHANCEMENT_BADGE_STAGES = (
    (20, 39, (34, 197, 94)),    # verde, 1.er empowerment
    (40, 59, (37, 99, 235)),    # azul, 2.º
    (60, 79, (168, 85, 247)),   # morado, 3.º
    (80, 99, (249, 115, 22)),   # naranja, 4.º
    (100, 100, (220, 38, 38)),  # rojo, 5.º
)


def _enhancement_badge(enh) -> tuple[str, tuple, tuple] | None:
    """Insignia de mejora como en el juego: (texto, fondo, texto).

    La API trae el total 0-200; al ascender a rojo la cuenta vuelve
    a empezar (101 -> "1", 179 -> "79", 200 -> "100"). Solo el
    Legendario (total >100) lleva color por etapa de empowerment:
    20-39 verde, 40-59 azul, 60-79 morado, 80-99 naranja y 100
    rojo. Legendario 1-19 (sin empowerment) y Mítico (total <=100,
    incluido el 100 dorado) van blancos."""
    if not isinstance(enh, int) or isinstance(enh, bool) or enh < 0:
        return None
    if enh <= 100:
        return (str(enh),) + _ENHANCEMENT_BADGE_WHITE
    shown = enh - 100
    for low, high, color in _ENHANCEMENT_BADGE_STAGES:
        if low <= shown <= high:
            return str(shown), color, (255, 255, 255)
    return (str(shown),) + _ENHANCEMENT_BADGE_WHITE


def _parse_hero_gear(hero: dict) -> dict:
    """Hueco -> pieza de equipo ({level, enhancement_level,
    refine_level, quality, red}), en cualquier forma que venga:
    dict por hueco, lista de piezas (según
    https://api.whiteoutstats.com/, Player -> heroes -> gear:
    [{eid, sid, slot, name, enhancement_level, refine_level,
    gear_level, quality, quality_key, quality_label, red, troop,
    troop_label}]), o nada (entonces {}). El arma exclusiva puede
    venir aparte en `exclusive_gear` con su propio nivel."""
    gear = {}
    raw = _ci_get(hero, "gear", "equipment", "hero_gear", "items", "loadout")
    if isinstance(raw, dict):
        for slot in GEAR_SLOTS:
            piece = _parse_hero_gear_item(_ci_get(raw, slot)) \
                or _parse_hero_gear_item(raw.get(slot))
            if piece is not None:
                gear[slot] = piece
        # Claves con nombres de pieza en vez de huecos.
        for key, item in raw.items():
            slot = _gear_slot_for({"slot": key, "name": key})
            if slot and slot not in gear:
                piece = _parse_hero_gear_item(item)
                if piece is not None:
                    gear[slot] = piece
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            slot = _gear_slot_for(item)
            if slot and slot not in gear:
                piece = _parse_hero_gear_item(item)
                if piece is not None:
                    gear[slot] = piece
    # Arma exclusiva aparte (exclusive_gear, solo nivel, sin
    # calidad/mejora en el esquema): solo si no vino en `gear`.
    if "weapon" not in gear:
        piece = _parse_hero_gear_item(
            _ci_get(hero, "exclusive_gear", "exclusive",
                    "exclusive_weapon"))
        if piece is not None:
            gear["weapon"] = piece
    return gear


# Clase conocida de TODOS los héroes (71, Gen 1-19 + épicos/raros,
# guía verificada 2026-12-29); solo respaldo si la API no trae la
# clase en el héroe ni en su equipo.
_HERO_TROOP_KNOWN = {
    "jeronimo": "infantry", "natalia": "infantry", "molly": "lancer",
    "zinman": "marksman", "flint": "infantry", "philly": "lancer",
    "alonso": "marksman", "logan": "infantry", "mia": "lancer",
    "greg": "marksman", "ahmose": "infantry", "reina": "lancer",
    "lynn": "marksman", "hector": "infantry", "norah": "lancer",
    "gwen": "marksman", "wu ming": "infantry", "renee": "lancer",
    "wayne": "marksman", "edith": "infantry", "gordon": "lancer",
    "bradley": "marksman", "sergey": "infantry", "jessie": "lancer",
    "patrick": "lancer", "lumak bokan": "lancer",
    "ling xue": "lancer", "bahiti": "marksman", "gina": "marksman",
    "jasser": "marksman", "seo-yoon": "marksman", "smith": "infantry",
    "eugene": "infantry", "charlie": "lancer", "cloris": "marksman",
    "gatot": "infantry", "sonya": "lancer", "hendrik": "marksman",
    "magnus": "infantry", "fred": "lancer", "xura": "marksman",
    "gregory": "infantry", "freya": "lancer", "blanchette": "marksman",
    "eleonora": "infantry", "lloyd": "lancer", "rufus": "marksman",
    "hervor": "infantry", "karol": "lancer", "ligeia": "marksman",
    "gisela": "infantry", "flora": "lancer", "vulcanus": "marksman",
    "elif": "infantry", "dominic": "lancer", "cara": "marksman",
    "hank": "infantry", "estrella": "lancer", "viveca": "marksman",
    "seigel": "infantry", "ursar": "lancer", "aisling": "marksman",
    "aiden": "infantry", "bertha": "lancer", "eleanor": "marksman",
    "jordan": "infantry", "nikola": "lancer", "aisha": "marksman",
    "balor": "infantry", "luca": "lancer", "aurora": "marksman",
}


def _hero_troop(entry: dict) -> str | None:
    """Clase de tropa del héroe (infantry/lancer/marksman), si la API
    la trae (claves "class"/"troop"/...). Solo se usa para elegir el
    set de iconos de equipo correcto; si no viene, None (el render
    usa Infantería). Nunca se inventa una clase."""
    if not isinstance(entry, dict):
        return None
    raw = _ci_get(entry, "class", "troop", "troop_type", "troop_class",
                  "class_type", "troop_label")
    if raw is None:
        # El equipo de la API trae troop/troop_label por pieza.
        gear_raw = _ci_get(entry, "gear", "equipment", "hero_gear")
        if isinstance(gear_raw, list):
            for item in gear_raw:
                if isinstance(item, dict):
                    raw = _ci_get(item, "troop", "troop_label", "class")
                    if raw is not None:
                        break
    if raw is not None:
        text = str(raw).lower()
        for troop, words in (("infantry", ("infantr", "infanter")),
                             ("lancer", ("lancer", "lancero")),
                             ("marksman", ("marksman", "tirador", "marks"))):
            if any(w in text for w in words):
                return troop
        # Valor no reconocido (ej. código numérico de la API): no
        # dejar "TROPA —" si el héroe es conocido.
    name = str(_ci_get(entry, "name", "hero_name") or "").strip().lower()
    return _HERO_TROOP_KNOWN.get(name)


def _hero_slug(name) -> str:
    """Nombre de héroe normalizado para buscar su arma exclusiva
    ("Wu Ming" -> "wu-ming", "Natalia" -> "natalia")."""
    s = str(name or "").strip().lower().replace("'", "")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def _parse_skills(hero: dict) -> str | None:
    """Skills como "5-5-5" en cualquier forma: lista, dict o texto."""
    raw = _ci_get(hero, "skills", "skill_levels", "skill_level", "skill")
    if isinstance(raw, (list, tuple)):
        # API: skill_levels = [{id, level}, ...] en orden de id.
        dicts = [v for v in raw if isinstance(v, dict)]
        if dicts:
            dicts.sort(key=lambda v: _gear_int(
                _ci_get(v, "id", "skill_id")) or 0)
            nums = [str(int(lv)) for lv in
                    (_gear_int(_ci_get(v, "level", "lv")) for v in dicts)
                    if lv is not None]
            return "-".join(nums) if nums else None
        nums = [str(int(v)) for v in raw if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().isdigit())]
        return "-".join(nums) if nums else None
    if isinstance(raw, dict):
        nums = [str(int(v)) for v in raw.values() if isinstance(v, (int, float))]
        return "-".join(nums) if nums else None
    if isinstance(raw, str) and any(ch.isdigit() for ch in raw):
        return raw.strip()
    return None


def _parse_hero(entry) -> dict | None:
    """Un héroe normalizado: {name, level, stars, skills, gear}.
    La entrada puede venir anidada bajo "hero" o ser el héroe directo."""
    if isinstance(entry, dict) and isinstance(entry.get("hero"), dict):
        entry = entry["hero"]
    if not isinstance(entry, dict):
        return None
    name = _ci_get(entry, "name", "hero_name", "nick_name", "title")
    if name is None:
        name = str(_ci_get(entry, "id", "hero_id", "key") or "?")
    level = _ci_get(entry, "level", "lv", "lvl", "hero_level")
    stars = _ci_get(entry, "stars", "star", "star_level", "rarity")
    return {
        "name": str(name),
        "level": str(level) if level is not None else "—",
        "stars": str(stars) if stars is not None else "—",
        "skills": _parse_skills(entry) or "—",
        "gear": _parse_hero_gear(entry),
        "troop": _hero_troop(entry),
    }


def _parse_heroes(player: dict) -> list:
    """Equipo de arena de un jugador en cualquier forma plausible:
    lista directa, {"heroes": [...]}, {"arena": [...]}, {"team": [...]},
    {"defence": [...]}, o un dict con la alineación dentro. Los héroes
    sin nombre ni nivel no cuentan; si no hay ninguno, la lista queda
    vacía y el comando lo dice en español en vez de inventar héroes."""
    if not isinstance(player, dict):
        return []
    raw = _ci_get(player, "heroes", "arena", "team", "lineup", "defence", "defense")
    if raw is None:
        raw = player.get("heroes")
    if isinstance(raw, dict):
        for key in ("arena", "defence", "defense", "team", "lineup", "list", "heroes"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
    if not isinstance(raw, list):
        return []
    heroes = []
    for entry in raw:
        hero = _parse_hero(entry)
        if hero and (hero["name"] != "?" or hero["level"] != "—"):
            heroes.append(hero)
    return heroes


def _labyrinth_score(player: dict, data: dict) -> int | None:
    """Puntaje de Laberinto: puede venir como campo del jugador, como
    rank en `ranks`, o como entrada de `leaderboards`. Si no está en
    ningún lado, None (no se inventa)."""
    if not isinstance(player, dict):
        return None
    for value in (_ci_get(player, "labyrinth", "labyrinth_score"),
                  _ci_get(player.get("ranks") or {}, "labyrinth")):
        if isinstance(value, (int, float)):
            return int(value)
    boards = player.get("leaderboards") or data.get("leaderboards") or []
    for row in _as_list(boards):
        key = str(_ci_get(row, "type", "key", "board", "name") or "").lower()
        if "labyrinth" in key:
            score = _ci_get(row, "score", "value", "total")
            if isinstance(score, (int, float)):
                return int(score)
    return None


def _rank_pos(value) -> str | None:
    """Posición de ranking estilo Oracle: 225 -> "#225". None si no es
    un número (nunca se inventa una posición)."""
    if isinstance(value, bool):
        return None
    try:
        return f"#{int(value)}"
    except (TypeError, ValueError):
        return None


def _rank_field(ranks: dict, rank_key: str, *legacy_keys: str) -> str:
    """Posición "#N" de un tablero de `ranks` (https://api.whiteoutstats.com/,
    sección `ranks`: power_rank, kills_rank, furnace_rank, labyrinth_rank,
    migrant_rank).

    Prefiere la clave *_rank de la documentación. Si solo vienen las
    claves viejas (power, kills, furnace) y su valor parece una posición
    (número pequeño, no un poder), usa ese valor. Si no hay nada usable,
    "—"."""
    if not isinstance(ranks, dict):
        return "—"
    pos = _rank_pos(_ci_get(ranks, rank_key))
    if pos is not None:
        return pos
    for key in legacy_keys:
        value = _ci_get(ranks, key)
        try:
            n = int(value)
        except (TypeError, ValueError):
            continue
        if 0 < n < 100000:
            return f"#{n}"
    return "—"


def _player_office(player: dict) -> str | None:
    """Cargo del jugador en su alianza (R3, R4, R5...): `alliance.rank` /
    `rank_label` de base, o el campo `office`. None si no viene."""
    if not isinstance(player, dict):
        return None
    alliance = player.get("alliance") or {}
    label = _ci_get(alliance, "rank_label")
    if label is not None and str(label).strip():
        return str(label).strip()
    rank = _ci_get(alliance, "rank")
    if isinstance(rank, (int, float)) and not isinstance(rank, bool):
        return f"R{int(rank)}"
    if isinstance(rank, str) and rank.strip():
        text = rank.strip()
        return text if text.upper().startswith("R") else f"R{text}"
    office = _ci_get(player, "office")
    if office is not None and str(office).strip():
        return str(office).strip()
    return None


def _other_rank_lines(ranks: dict) -> list | None:
    """Líneas "nombre: #posición" de `ranks.leaderboards` (tableros extra
    como pet_power o hero_total, cada uno con `state_rank`). None si no
    hay ninguna usable."""
    if not isinstance(ranks, dict):
        return None
    lines = []
    for row in _as_list(ranks.get("leaderboards")):
        if not isinstance(row, dict):
            continue
        name = _ci_get(row, "name", "key", "board", "type")
        pos = _rank_pos(_ci_get(row, "state_rank", "rank"))
        if name and pos:
            lines.append(f"{str(name).replace('_', ' ')}: {pos}")
    return lines or None



# --- Simulador de batalla (ESTIMADOR, no predicción exacta) ------------------
# Whiteout Survival NO publica un motor ni una fórmula de batalla: el
# resultado real depende de cosas que Whiteout Stats no ve (composición
# exacta de la marcha, orden de los héroes, buffs de alianza, terreno,
# RNG). El /simulate de Oracle es igual: una estimación a partir de los
# datos escaneados, no un resultado garantizado. Por eso aquí:
#   1. La fórmula es transparente: cada factor y su peso se muestran.
#   2. Nada se inventa: un factor sin datos se excluye y baja la
#      confianza (baja/media/alta según cuántos factores había).
#   3. La probabilidad sale de la diferencia de puntaje con una
#      logística y se limita a 5%-95%: nunca se promete 100% ni 0%.

import math

_TIER_RANK = {"common": 1, "uncommon": 2, "rare": 3, "epic": 4,
              "legendary": 5, "mythic": 6, "exalted": 7,
              "legendaryc6": 6}


def _digits_int(value):
    """Primer número entero que aparezca en un valor ("FC10" -> 10)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        digits = "".join(ch for ch in value if ch.isdigit())
        return int(digits) if digits else None
    return None


def _clip01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _hero_score(heroes: list, lang: str = "es") -> tuple[float | None, str]:
    """Puntaje 0-1 de la alineación: nivel (40%), estrellas (30%),
    skills (20%), equipo de héroe (10%). Devuelve (puntaje, detalle)."""
    if not heroes:
        return None, _t(lang, "no_data")
    scores, parts = [], []
    for hero in heroes[:5]:
        level = _digits_int(hero.get("level"))
        stars = _digits_int(hero.get("stars"))
        skills = _parse_skills(hero) or "—"
        nums = [int(x) for x in str(skills).split("-") if x.strip().isdigit()]
        gear = hero.get("gear") or {}
        gear_levels = [_digits_int(_gear_level_of(v)) for v in gear.values()]
        gear_levels = [v for v in gear_levels if v is not None]
        level_s = _clip01((level or 0) / 80)
        star_s = _clip01((stars or 0) / 30) if (stars or 0) > 5 else _clip01((stars or 0) / 5)
        skill_s = _clip01(sum(nums) / 15) if nums else 0.0
        gear_s = _clip01((sum(gear_levels) / len(gear_levels)) / 20) if gear_levels else 0.0
        scores.append(0.4 * level_s + 0.3 * star_s + 0.2 * skill_s + 0.1 * gear_s)
        parts.append(f"{hero['name']} {_t(lang, 'lvl_abbr')}{level or '—'}")
    return sum(scores) / len(scores), ", ".join(parts)


def _chief_gear_score(player: dict, lang: str = "es") -> tuple[float | None, str]:
    """Puntaje 0-1 del equipo de gobernador (chief_gear): por pieza,
    nivel (si hay) y tier (Común..Exaltado). Forma tolerante."""
    raw = _ci_get(player, "chief_gear", "chiefgear", "governor_gear",
                  "governor_equipment", "chiefgear_set")
    pieces = []
    if isinstance(raw, dict):
        for item in raw.values():
            pieces.append(item)
    elif isinstance(raw, list):
        pieces = raw
    if not pieces:
        return None, _t(lang, "no_data")
    scores = []
    for item in pieces:
        if isinstance(item, (int, float)):
            scores.append(_clip01(item / 20))
            continue
        if not isinstance(item, dict):
            continue
        level = _digits_int(_ci_get(item, "level", "lv", "lvl", "tier_level"))
        tier = str(_ci_get(item, "tier", "rarity", "quality") or "").lower()
        tier = tier.replace(" ", "").replace("_", "").replace("-", "")
        level_s = _clip01(level / 20) if level is not None else None
        tier_s = _clip01(_TIER_RANK.get(tier, 0) / 7) if tier in _TIER_RANK else None
        vals = [v for v in (level_s, tier_s) if v is not None]
        if vals:
            scores.append(sum(vals) / len(vals))
    if not scores:
        return None, _t(lang, "no_data")
    return sum(scores) / len(scores), _t(lang, "pieces_n", n=len(scores))


# --- Equipo de gobernador para mostrar en la tarjeta --------------------------
# El equipo de gobernador (chief_gear) tiene 6 piezas reales, según la
# "Guía de equipos" del juego: Arma, Casco, Pechera, Pantalón, Anillo y
# Reloj. Sus nombres de hueco no están documentados en la API, así que se
# detectan por palabras clave (inglés/español) y se muestra lo que venga:
# tier, nivel (T1-T6) y estrellas. Si una pieza no trae un dato, ese dato
# no se inventa: la pieza sale solo con lo que sí trae. El orden es el
# canónico del juego (arma, casco, pechera, pantalón, anillo, reloj) y
# cualquier hueco desconocido sale al final, con su nombre tal cual venga.
# OJO: no confundir con el equipo de héroes (/arena), que sí usa
# Guantes y Botas — esas piezas NO existen en el equipo de gobernador.
_CHIEF_SLOTS = ("weapon", "cap", "coat", "pants", "ring", "watch")
_CHIEF_LABELS = {
    "weapon": "Arma", "cap": "Casco", "coat": "Pechera",
    "pants": "Pantalón", "ring": "Anillo", "watch": "Reloj",
}
_CHIEF_KEYWORDS = {
    "weapon": ("weapon", "sword", "dagger", "bow", "staff", "gun", "blade",
               "arma", "scepter", "sceptre", "mace", "hammer"),
    "cap": ("cap", "helmet", "helm", "casco", "hat", "crown", "ushanka"),
    "coat": ("coat", "chest", "armor", "armour", "pecho", "plate", "torso",
             "pechera", "jacket"),
    "pants": ("pants", "trousers", "pantalón", "pantalon", "legs",
              "legging", "trouser"),
    "ring": ("ring", "anillo", "band"),
    "watch": ("watch", "reloj", "pocket", "timepiece", "compass"),
}
_TIER_ES = {
    "common": "Común", "uncommon": "Poco común", "rare": "Raro",
    "epic": "Épico", "epicc1": "Épico C1",
    "legendary": "Legendario", "legendaryc1": "Legendario C1",
    "legendaryc2": "Legendario C2", "legendaryc3": "Legendario C3",
    "legendaryc4": "Legendario C4", "legendaryc5": "Legendario C5",
    "mythic": "Mítico", "mythicc1": "Mítico C1", "mythicc2": "Mítico C2",
    "exalted": "Exaltado", "legendaryc6": "Legendario C6",
}


def _chief_slot_for(text: str) -> str | None:
    """Hueco de equipo de gobernador que delata un nombre/clave."""
    lowered = (text or "").lower()
    for slot, words in _CHIEF_KEYWORDS.items():
        if any(word in lowered for word in words):
            return slot
    return None


def _chief_piece(item, fallback_label: str | None = None) -> dict | None:
    """Una pieza normalizada: {label, tier, tier_level, stars}.
    `tier` guarda la clave en inglés en minúsculas ("legendary") y se
    traduce al mostrarla (_chief_gear_text); `tier_level` el número T
    (6 = T6), `stars` el número de estrellas (3 = 3★)."""
    if isinstance(item, (int, float)):
        return {"label": fallback_label, "tier": None,
                "tier_level": int(item), "stars": None}
    if isinstance(item, str):
        if item.strip().isdigit():
            return {"label": fallback_label, "tier": None,
                    "tier_level": int(item.strip()), "stars": None}
        return {"label": fallback_label or item, "tier": None,
                "tier_level": None, "stars": None}
    if not isinstance(item, dict):
        return None
    tier_raw = _ci_get(item, "tier", "rarity", "quality")
    quality_raw = _ci_get(item, "quality", "rarity")
    tier = None
    tier_level = None
    if isinstance(quality_raw, str) and quality_raw.strip():
        tier = quality_raw.lower().replace(" ", "").replace("_", "").replace("-", "")
    if isinstance(tier_raw, str):
        # "LegendaryC6" / "legendary_c6" / "Legendary C6" -> "legendaryc6"
        tier = tier_raw.lower().replace(" ", "").replace("_", "").replace("-", "")
        tier_level = _digits_int(_ci_get(item, "tier_level", "tierlevel"))
    elif isinstance(tier_raw, (int, float)):
        tier_level = int(tier_raw)
    if tier_level is None:
        tier_level = _digits_int(_ci_get(item, "tier_level", "tierlevel", "t"))
    level = _digits_int(_ci_get(item, "level", "lv", "lvl"))
    if tier_level is None and level is not None:
        # En chief gear el "level" suele ser el tier (T1-T6), no un nivel
        # de pieza: si no hay otro número, se muestra como T.
        tier_level = level
    stars = _digits_int(_ci_get(item, "stars", "star", "star_level",
                                "strength_level"))
    label = fallback_label
    if label is None:
        label = _ci_get(item, "name", "piece", "slot", "type", "key")
        label = str(label) if label is not None else None
    return {"label": label, "tier": tier,
            "tier_level": tier_level, "stars": stars}


def _parse_chief_gear(player: dict) -> list:
    """Piezas de equipo de gobernador en cualquier forma plausible:
    dict por hueco/pieza, lista de piezas, o nada (entonces [])."""
    if not isinstance(player, dict):
        return []
    raw = _ci_get(player, "chief_gear", "chiefgear", "governor_gear",
                  "governor_equipment", "chiefgear_set")
    found: dict[str, dict] = {}
    extra: list[dict] = []

    def add(slot: str | None, piece: dict | None):
        if not piece:
            return
        # El hueco se guarda en la pieza: lo necesita el dibujo de la
        # tarjeta de imagen para elegir el icono (cap, watch...).
        piece["slot"] = slot
        if slot and slot not in found:
            found[slot] = piece
        elif slot is None:
            extra.append(piece)

    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        raw = raw["items"]
    if isinstance(raw, dict):
        for key, item in raw.items():
            if str(key).lower() in ("hidden", "message", "items"):
                continue
            slot = _chief_slot_for(str(key))
            label = _CHIEF_LABELS.get(slot) if slot else str(key)
            add(slot, _chief_piece(item, label))
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                add(None, _chief_piece(item))
                continue
            slot = _chief_slot_for(str(
                _ci_get(item, "slot", "type", "name", "key", "piece") or ""))
            label = _CHIEF_LABELS.get(slot) if slot else None
            add(slot, _chief_piece(item, label))
    pieces = [found[slot] for slot in _CHIEF_SLOTS if slot in found]
    pieces.extend(extra)
    # Solo cuentan las piezas que traen algo: un hueco vacío no es una pieza.
    return [p for p in pieces
            if p.get("label") or p.get("tier") or p.get("tier_level") is not None
            or p.get("stars") is not None]


def _player_from(data) -> dict:
    """Jugador con secciones del envoltorio fusionadas (API documentada:
    {player, heroes, chief_gear, ranks, troops})."""
    if not isinstance(data, dict):
        return {}
    player = data.get("player") if isinstance(data.get("player"), dict) else data
    out = dict(player)
    for key in ("heroes", "chief_gear", "ranks", "troops"):
        if not out.get(key) and data.get(key):
            out[key] = data[key]
    return out


def _avatar_candidates(player, data=None, stored=None):
    """URLs de foto candidatas en orden: API (varios nombres/niveles)
    y al final la guardada en el registro. Antes solo se probaba una:
    si esa URL caducaba o el CDN la rechazaba, salía la inicial aunque
    el registro sí tenía foto buena (foto que no sale)."""
    out = []
    keys = ("avatar_url", "avatar_image", "avatar", "profile_picture",
            "profile_image", "image_url", "icon_url", "photo_url",
            "head_url", "head_image", "portrait_url")
    def add(v):
        if isinstance(v, dict):
            for key in keys + ("url", "src"):
                add(v.get(key))
            return
        if not isinstance(v, str):
            return
        v = v.strip()
        if v.startswith("//"):
            v = "https:" + v
        if v.startswith(("http://", "https://")) and v not in out:
            out.append(v)
    def scan(src):
        if not isinstance(src, dict):
            return
        for key in keys:
            add(src.get(key))
        for nest in ("player", "base", "profile"):
            if isinstance(src.get(nest), dict):
                scan(src[nest])
    scan(player or {})
    scan(data or {})
    add(stored)
    return out


def _valid_avatar_bytes(data):
    """True solo si PIL puede decodificar la foto completa.

    Antes bastaba descargar bytes: si la primera URL devolvía HTML,
    un error del CDN o una imagen truncada, se aceptaba, el render
    fallaba y salía la inicial sin probar la foto guardada."""
    if not data or len(data) > 25_000_000:
        return False
    try:
        import io as _io
        from PIL import Image
        with Image.open(_io.BytesIO(data)) as pic:
            pic.load()
            return pic.width > 0 and pic.height > 0
    except Exception:
        return False


def _normalize_avatar_bytes(data):
    """Foto lista para tarjeta: primer cuadro, máximo 512 px, PNG.

    /jugador solo pone la URL como miniatura y Discord la baja; en
    /arena la baja mini-2. Fotos personalizadas grandes o en
    formatos raros (WebP/animadas/CMYK) deben reducirse aquí, no
    rechazarse y caer a la inicial (caso WahNah: jugador sí, arena W).
    No se guarda en disco: solo memoria para dibujar la tarjeta."""
    if not data or len(data) > 25_000_000:
        return None
    try:
        import io as _io
        from PIL import Image, ImageOps
        with Image.open(_io.BytesIO(data)) as pic:
            pic.seek(0)
            pic.load()
            pic = ImageOps.exif_transpose(pic).convert("RGBA")
            pic.thumbnail((512, 512), Image.LANCZOS)
            out = _io.BytesIO()
            pic.save(out, "PNG", optimize=True)
            return out.getvalue()
    except Exception:
        return None


def _chief_gear_hidden(player) -> bool:
    raw = _ci_get(player or {}, "chief_gear", "chiefgear",
                  "governor_gear", "governor_equipment")
    return isinstance(raw, dict) and bool(raw.get("hidden"))


def _alliance_parts(data):
    """(info, roster) de {alliance, members} documentado o {info, roster}."""
    if not isinstance(data, dict):
        return {}, []
    info = data.get("alliance") or data.get("info") or {}
    if not isinstance(info, dict) or not info:
        info = data if data.get("abbr") or data.get("power") is not None else {}
    roster = (data.get("members") or data.get("roster")
              or data.get("members_base") or data.get("members_full") or [])
    return info, [m for m in roster if isinstance(m, dict)] if isinstance(roster, list) else []


def _chief_gear_text(player: dict, lang: str = "es") -> str | None:
    """Texto para la tarjeta, p. ej. "Casco Legendario T6 3★ • Pechera
    Legendario T6 3★ …". None si no hay equipo escaneado. Las etiquetas
    de hueco y los nombres de tier se traducen; los nombres de pieza
    que vengan de la API tal cual se dejan como vienen."""
    pieces = _parse_chief_gear(player)
    if not pieces:
        return None
    labels = _CHIEF_LABELS_I18N.get(lang) or _CHIEF_LABELS_I18N["es"]
    tiers = _TIER_NAME.get(lang) or _TIER_NAME["es"]
    parts = []
    for piece in pieces:
        label = piece.get("label") or "Pieza"
        # La etiqueta guardada es la española del hueco: se traduce por hueco.
        for slot, es_label in _CHIEF_LABELS.items():
            if label == es_label:
                label = labels.get(slot, label)
                break
        bits = [label]
        tier = piece.get("tier")
        if tier:
            tier_key = str(tier).lower().replace(" ", "").replace("_", "").replace("-", "")
            bits.append(tiers.get(tier_key, str(tier)))
        if piece.get("tier_level") is not None:
            bits.append(f"T{piece['tier_level']}")
        if piece.get("stars") is not None:
            bits.append(f"{piece['stars']}★")
        parts.append(" ".join(bits))
    return " • ".join(parts)


# --- Tarjeta de imagen del equipo de gobernador (/equipo, /jugador) ---------
# Oracle NO tiene tarjeta de equipo de gobernador: Brandon pidió que el
# bot sí la tenga, con la imagen de cada pieza y los datos del jugador.
# La tarjeta se dibuja con PIL en el mismo estilo de la muestra V3
# (cabecera azul hielo de TKA BOT, 1200x1600, 6 piezas en 2 filas de 3,
# estrellas abajo a la izquierda, etiqueta C arriba a la izquierda).
# Los iconos viven en el repo: assets/chief-gear/ (96 PNG, 14 tiers x 6
# piezas, recortados de la "Guía de equipos" del juego y de reportes de
# batalla limpios; ~2,5 MB en total) y el logo en assets/tka-logo-azul.png.
# El icono ya trae su fondo de casilla; aquí solo se le pone el borde del
# color del tier, las estrellas y la etiqueta C cuando el icono no la trae
# ya horneada. Colores de tier según la guía verificada: Poco común verde,
# Raro azul, Épico morado, Mítico marrón/dorado, Legendario y todos sus
# C rojo oscuro — EXCEPTO Legendario C6, azul hielo. Una pieza que falte
# en los datos sale como "Sin datos", nunca con un tier inventado; si no
# hay equipo escaneado en absoluto, no se genera imagen (None).
# Talismanes: NO incluidos (Whiteout Stats no da niveles de talismán por
# jugador, solo un total del estado), a petición de Brandon.
_CHIEF_GEAR_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "chief-gear")
_CHIEF_LOGO = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "tka-logo-azul.png")
# Respaldo para el despliegue por la web de GitHub (que no sube 96
# archivos sueltos con facilidad): assets/chief-gear.zip con los mismos
# 96 iconos en su nivel superior. Si la carpeta de iconos falta o está
# vacía en Render, el render la reconstruye desde este zip (ver
# _ensure_chief_gear_assets); si tampoco hay zip o está corrupto, la
# tarjeta se dibuja igual con casillas lisas del color del tier.
_CHIEF_GEAR_ZIP = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "chief-gear.zip")
# Retratos de héroes para la tarjeta /arena (imagen): 71 retratos de la
# guía de héroes (todos: Gen 1-19 + épicos/raros, incl. Mia).
# Igual que el equipo de gobernador: el zip es lo que se sube a GitHub
# y el render lo extrae si falta la carpeta (ver
# _ensure_hero_portraits); sin retrato, la casilla lleva la inicial.
_HERO_PORTRAITS_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "hero-portraits")
_HERO_PORTRAITS_ZIP = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "hero-portraits.zip")
# Iconos del equipo de héroe para /arena (imagen): iconos REALES del
# juego (gacha-data.com, 1 dic 2026) en assets/hero-gear/: las 4 piezas
# genéricas en calidad 5 por clase (goggles/gauntlets/belt/boots-
# <infantry|lancer|marksman>-5.png) y el arma exclusiva de cada héroe
# legendario (exclusive-<heroe>.png, 58 héroes míticos Gen 1-19;
# épicos/raros no tienen equipo exclusivo en el juego). Whiteout
# Stats solo da el NIVEL del equipo, no la calidad: se usa siempre la
# calidad 5. Sin clase conocida se usa Infantería; sin icono de archivo
# el render dibuja un glifo simple con PIL (ver
# assets/hero-gear/README.md). Respaldo: assets/hero-gear.zip con los
# mismos PNG (se reconstruye cada vez que cambien los iconos).
_HERO_GEAR_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "hero-gear")
_HERO_GEAR_ZIP = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "assets", "hero-gear.zip")
_CHIEF_ICON_SUFFIX = {
    "uncommon": "poco-comun", "rare": "raro", "epic": "epico",
    "epicc1": "epico-c1", "mythic": "mitico", "mythicc1": "mitico-c1",
    "mythicc2": "mitico-c2", "legendary": "legendario",
    "legendaryc1": "legendario-c1", "legendaryc2": "legendario-c2",
    "legendaryc3": "legendario-c3", "legendaryc4": "legendario-c4",
    "legendaryc5": "legendario-c5", "legendaryc6": "legendario-c6",
}
_TIER_COLOR = {
    "common": (27, 120, 66), "uncommon": (39, 174, 96),
    "rare": (46, 134, 193), "epic": (142, 68, 173),
    "epicc1": (142, 68, 173),
    "mythic": (183, 134, 11), "mythicc1": (183, 134, 11),
    "mythicc2": (183, 134, 11),
    "legendary": (229, 57, 53), "legendaryc1": (229, 57, 53),
    "legendaryc2": (229, 57, 53), "legendaryc3": (229, 57, 53),
    "legendaryc4": (229, 57, 53), "legendaryc5": (229, 57, 53),
    "legendaryc6": (0, 180, 255), "exalted": (212, 175, 55),
}
# Orden de la cuadrícula en la tarjeta (como en la "Guía de equipos" del
# juego y en la muestra V3): fila 1 Casco, Reloj, Pechera; fila 2
# Pantalón, Anillo, Arma. Distinto del orden canónico de _CHIEF_SLOTS.
_CHIEF_GRID_ORDER = ("cap", "watch", "coat", "pants", "ring", "weapon")
# Legendario base): se les dibuja encima. El resto de C-tiers sí la trae.
_NO_BAKED_C_LABEL = {("weapon", "legendaryc1")}
_NO_BAKED_C_LABEL |= {(slot, "legendaryc2") for slot in _CHIEF_SLOTS}
_NO_BAKED_C_LABEL |= {(slot, "legendaryc3") for slot in _CHIEF_SLOTS}


def _chief_tier_key(tier) -> str:
    return str(tier or "").lower().replace(" ", "").replace("_", "").replace("-", "")


def _chief_icon_path(slot: str | None, tier) -> str | None:
    suffix = _CHIEF_ICON_SUFFIX.get(_chief_tier_key(tier))
    if not slot or not suffix:
        return None
    path = os.path.join(_CHIEF_GEAR_DIR, f"{slot}-{suffix}.png")
    return path if os.path.isfile(path) else None


def _ensure_chief_gear_assets() -> bool:
    """Garantiza la carpeta de iconos antes de dibujar una tarjeta.

    Llamado en tiempo de render (no en import) para no pesar el arranque:
    si assets/chief-gear/ ya tiene PNGs, no hace nada. Si falta o está
    vacía y existe assets/chief-gear.zip, lo extrae ahí (el zip lleva
    los 96 iconos en su nivel superior). Nunca levanta una excepción:
    si no hay zip, está corrupto o la extracción falla, devuelve False
    y el render usa casillas lisas del color del tier."""
    try:
        if os.path.isdir(_CHIEF_GEAR_DIR) and any(
                f.endswith(".png")
                for f in os.listdir(_CHIEF_GEAR_DIR)):
            return True
    except Exception:
        pass
    if not os.path.isfile(_CHIEF_GEAR_ZIP):
        return False
    try:
        import zipfile
        os.makedirs(_CHIEF_GEAR_DIR, exist_ok=True)
        with zipfile.ZipFile(_CHIEF_GEAR_ZIP) as zf:
            zf.extractall(_CHIEF_GEAR_DIR)
        return any(f.endswith(".png")
                   for f in os.listdir(_CHIEF_GEAR_DIR))
    except Exception:
        logger.warning(
            "TKA Oracle: no se pudo extraer assets/chief-gear.zip, "
            "tarjetas sin iconos")
        return False


def _chief_tier_color(tier) -> tuple:
    return _TIER_COLOR.get(_chief_tier_key(tier), (120, 120, 120))


def _chief_card_font(size: int, bold: bool = False):
    from PIL import ImageFont
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for base in ("/usr/share/fonts/truetype/dejavu",
                 "/usr/share/fonts/truetype/liberation"):
        path = os.path.join(base, name)
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _chief_card_star(draw, cx: int, cy: int, r: int, fill) -> None:
    import math
    pts = []
    for i in range(10):
        ang = math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rr * math.cos(ang), cy - rr * math.sin(ang)))
    draw.polygon(pts, fill=fill, outline=(120, 80, 0))


def _chief_card_label(piece: dict, lang: str) -> str:
    slot = piece.get("slot")
    labels = _CHIEF_LABELS_I18N.get(lang) or _CHIEF_LABELS_I18N["es"]
    if slot and slot in labels:
        return labels[slot]
    return piece.get("label") or "Pieza"


def _ensure_hero_portraits() -> bool:
    """Garantiza la carpeta de retratos antes de dibujar /arena (imagen).

    Igual que _ensure_chief_gear_assets: si assets/hero-portraits/ ya
    tiene imágenes, no hace nada; si falta o está vacía y existe
    assets/hero-portraits.zip, lo extrae ahí. Nunca levanta una
    excepción: si no hay zip o falla, devuelve False y el render usa
    iniciales en vez de retratos."""
    if not os.path.isfile(_HERO_PORTRAITS_ZIP):
        return os.path.isdir(_HERO_PORTRAITS_DIR) and any(
            f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
            for f in os.listdir(_HERO_PORTRAITS_DIR))
    try:
        import zipfile
        os.makedirs(_HERO_PORTRAITS_DIR, exist_ok=True)
        with zipfile.ZipFile(_HERO_PORTRAITS_ZIP) as zf:
            # Extrae también los que falten si la carpeta ya existía
            # de una versión anterior (p. ej. Mia en mini-2).
            for name in zf.namelist():
                if not os.path.isfile(
                        os.path.join(_HERO_PORTRAITS_DIR, name)):
                    zf.extract(name, _HERO_PORTRAITS_DIR)
        return any(f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
                   for f in os.listdir(_HERO_PORTRAITS_DIR))
    except Exception:
        logger.warning(
            "TKA Oracle: no se pudo extraer assets/hero-portraits.zip, "
            "tarjeta de arena sin retratos")
        return False


def _hero_portrait_path(name) -> str | None:
    """Ruta del retrato de un héroe por su nombre ("Gatot" ->
    assets/hero-portraits/gatot.webp). Sin archivo (héroe futuro
    sin retrato todavía) -> None: la casilla lleva la
    inicial, nunca se inventa un retrato."""
    stem = _hero_slug(name)
    if not stem or not os.path.isdir(_HERO_PORTRAITS_DIR):
        return None
    try:
        for fname in os.listdir(_HERO_PORTRAITS_DIR):
            if os.path.splitext(fname)[0].lower() == stem:
                return os.path.join(_HERO_PORTRAITS_DIR, fname)
    except Exception:
        pass
    return None


# Nombres de archivo aceptados para el icono de cada hueco de equipo
# de héroe (el primero que exista en assets/hero-gear/).
# Iconos REALES del juego (gacha-data.com, 1 dic 2026): las 4 piezas
# genéricas en calidad 5 por clase (goggles/gauntlets/belt/boots-
# <infantry|lancer|marksman>-5.png) y el arma exclusiva de cada héroe
# legendario (exclusive-<heroe>.png, 58 héroes). Si la clase del héroe
# no viene en los datos se usa Infantería; sin arma exclusiva conocida
# (épicos/raros, sin exclusivo en el juego) el hueco dibuja el
# glifo con PIL, nunca un icono inventado. Los nombres viejos
# (weapon.png, sword.png...) se conservan como respaldo, por si los
# iconos generados con Gemini llegan con ese nombre.
_HERO_GEAR_NAMES = {
    "weapon": ("weapon.png", "sword.png", "arma.png"),
    "helmet": ("helmet.png", "helm.png", "casco.png"),
    "gloves": ("gloves.png", "glove.png", "gauntlets.png", "guantes.png"),
    "chest": ("chest.png", "armor.png", "armour.png", "pechera.png",
              "coat.png"),
    "boots": ("boots.png", "boot.png", "botas.png"),
}
# Hueco -> archivo genérico real por clase (calidad 5). Whiteout Stats
# solo da el NIVEL del equipo, no la calidad: se usa siempre la
# calidad 5 (la más alta, la que más se parece a la tarjeta de Oracle).
_HERO_GEAR_REAL = {
    "helmet": "goggles-{cls}-5.png",
    "gloves": "gauntlets-{cls}-5.png",
    "chest": "belt-{cls}-5.png",
    "boots": "boots-{cls}-5.png",
}


def _ensure_hero_gear_assets() -> bool:
    """Garantiza la carpeta de iconos de equipo de héroe antes de
    dibujar una tarjeta de arena. Misma lógica que
    _ensure_chief_gear_assets(): llamado en tiempo de render (no en
    import); si assets/hero-gear/ ya tiene PNGs, no hace nada. Si falta
    o está vacía y existe assets/hero-gear.zip, lo extrae ahí (el zip
    lleva los 5 iconos en su nivel superior). Nunca levanta una
    excepción: si no hay zip, está corrupto o la extracción falla,
    devuelve False y el render dibuja los glifos con PIL."""
    if not os.path.isfile(_HERO_GEAR_ZIP):
        return os.path.isdir(_HERO_GEAR_DIR) and any(
            f.endswith(".png") for f in os.listdir(_HERO_GEAR_DIR))
    try:
        import zipfile
        os.makedirs(_HERO_GEAR_DIR, exist_ok=True)
        with zipfile.ZipFile(_HERO_GEAR_ZIP) as zf:
            for name in zf.namelist():
                if not os.path.isfile(os.path.join(_HERO_GEAR_DIR, name)):
                    zf.extract(name, _HERO_GEAR_DIR)
        return any(f.endswith(".png")
                   for f in os.listdir(_HERO_GEAR_DIR))
    except Exception:
        logger.warning(
            "TKA Oracle: no se pudo extraer assets/hero-gear.zip, "
            "tarjeta de arena con glifos dibujados")
        return False


def _hero_gear_icon_path(slot: str | None, hero_name=None,
                         hero_class: str | None = None) -> str | None:
    """Icono de archivo para una pieza de equipo de héroe.
    - Arma: el arma exclusiva del héroe (exclusive-<heroe>.png) si se
      conoce; si no, los nombres genéricos viejos (weapon.png...).
    - Casco/Guantes/Pecho/Botas: el icono real del juego en calidad 5
      de la clase del héroe (goggles/gauntlets/belt/boots-<clase>-5.png);
      sin clase conocida se usa Infantería.
    Sin archivo -> None y el render dibuja un glifo con PIL: unos
    iconos generados (p. ej. con Gemini) pueden sustituir a los
    dibujados sin tocar el código."""
    if not slot:
        return None
    if slot == "weapon" and hero_name:
        path = os.path.join(_HERO_GEAR_DIR,
                            f"exclusive-{_hero_slug(hero_name)}.png")
        if os.path.isfile(path):
            return path
    if slot in _HERO_GEAR_REAL:
        cls = (hero_class if hero_class in ("infantry", "lancer",
                                            "marksman")
               else "infantry")
        path = os.path.join(_HERO_GEAR_DIR,
                            _HERO_GEAR_REAL[slot].format(cls=cls))
        if os.path.isfile(path):
            return path
    for fname in _HERO_GEAR_NAMES.get(slot, (f"{slot}.png",)):
        path = os.path.join(_HERO_GEAR_DIR, fname)
        if os.path.isfile(path):
            return path
    return None


def _draw_hero_gear_glyph(draw, slot: str, x: int, y: int, size: int,
                          color) -> None:
    """Glifo simple de una pieza de equipo de héroe, dibujado con PIL
    dentro del cuadrado (x, y, size). Solo se usa si no hay icono de
    archivo en assets/hero-gear/."""
    s = size
    if slot == "weapon":
        # Espada en diagonal: hoja, guarda y empuñadura.
        draw.line([(x + 0.24 * s, y + 0.76 * s), (x + 0.68 * s, y + 0.32 * s)],
                  fill=color, width=max(6, size // 9))
        draw.line([(x + 0.20 * s, y + 0.68 * s), (x + 0.36 * s, y + 0.84 * s)],
                  fill=color, width=max(5, size // 12))
        draw.line([(x + 0.68 * s, y + 0.32 * s), (x + 0.80 * s, y + 0.20 * s)],
                  fill=color, width=max(6, size // 9))
    elif slot == "helmet":
        # Cúpula + visera.
        draw.pieslice([x + 0.18 * s, y + 0.16 * s, x + 0.82 * s, y + 0.78 * s],
                      start=180, end=360, fill=color)
        draw.rounded_rectangle([x + 0.12 * s, y + 0.66 * s,
                                x + 0.88 * s, y + 0.80 * s],
                               radius=max(4, size // 20), fill=color)
    elif slot == "gloves":
        # Manopla: palma redondeada + pulgar.
        draw.rounded_rectangle([x + 0.26 * s, y + 0.18 * s,
                                x + 0.74 * s, y + 0.82 * s],
                               radius=max(8, size // 8), fill=color)
        draw.ellipse([x + 0.12 * s, y + 0.42 * s,
                      x + 0.32 * s, y + 0.66 * s], fill=color)
    elif slot == "chest":
        # Pechera: hombros anchos, cuerpo recto.
        draw.polygon([(x + 0.20 * s, y + 0.22 * s), (x + 0.80 * s, y + 0.22 * s),
                      (x + 0.88 * s, y + 0.42 * s), (x + 0.76 * s, y + 0.82 * s),
                      (x + 0.24 * s, y + 0.82 * s), (x + 0.12 * s, y + 0.42 * s)],
                     fill=color)
    elif slot == "boots":
        # Bota en L: caña + pie.
        draw.polygon([(x + 0.30 * s, y + 0.16 * s), (x + 0.56 * s, y + 0.16 * s),
                      (x + 0.56 * s, y + 0.58 * s), (x + 0.82 * s, y + 0.64 * s),
                      (x + 0.82 * s, y + 0.82 * s), (x + 0.30 * s, y + 0.82 * s)],
                     fill=color)
    else:
        draw.ellipse([x + 0.25 * s, y + 0.25 * s,
                      x + 0.75 * s, y + 0.75 * s], fill=color)


def _premium_bg(img, W, H):
    """Fondo premium TKA: degradado azul profundo, brillos hielo/dorados
    y marco fino. Solo decoración; ningún dato se dibuja aquí."""
    from PIL import ImageDraw
    top, bottom = (7, 18, 42), (16, 42, 82)
    px = img.load()
    for yy in range(H):
        t = yy / max(H - 1, 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for xx in range(W):
            px[xx, yy] = c
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse([W - 420, -260, W + 260, 420], fill=(0, 200, 255, 34))
    d.ellipse([-300, H - 420, 360, H + 240], fill=(245, 179, 1, 26))
    for i in range(7):
        x = -200 + i * 230
        d.line([(x, H), (x + 520, 0)], fill=(120, 200, 255, 16), width=26)
    d.rounded_rectangle([18, 18, W - 19, H - 19], radius=34,
                        outline=(245, 179, 1, 190), width=4)
    d.rounded_rectangle([30, 30, W - 31, H - 31], radius=28,
                        outline=(0, 200, 255, 90), width=2)
    return d


def _premium_panel(d, box, radius=28, fill=(13, 34, 68, 218),
                   outline=(0, 200, 255, 120), width=3):
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline,
                        width=width)


# --- Tarjeta de arena naranja/negro TKA (opción B, 2026-12-29) ----------
# Resumen de composición, chip de tropa + posición, barra por pieza
# hasta Nv. 100 y fuente/confianza DENTRO de la imagen. Retratos e
# iconos reales del juego (assets/), recortados sin deformar.
_TROOP_LABELS = {
    "es": {"infantry": "INFANTERÍA", "lancer": "LANCERO",
           "marksman": "TIRADOR", None: "TROPA —"},
    "en": {"infantry": "INFANTRY", "lancer": "LANCER",
           "marksman": "MARKSMAN", None: "TROOP —"},
    "pl": {"infantry": "PIECHOTA", "lancer": "LANCER",
           "marksman": "STRZELEC", None: "WOJSKO —"},
}
_TROOP_CHIP = {"infantry": (255, 122, 0), "lancer": (230, 57, 70),
               "marksman": (255, 176, 0), None: (90, 90, 90)}


def _arena_summary(heroes: list, lang: str = "es") -> dict:
    """Resumen honesto de la alineación: conteo por tropa (solo clases
    conocidas), promedio de nivel de equipo y pieza más débil. Sin
    datos de equipo -> promedio/débil en None, nunca inventados."""
    counts = {"infantry": 0, "lancer": 0, "marksman": 0, None: 0}
    levels, weakest = [], None
    for hero in heroes or []:
        counts[hero.get("troop") if hero.get("troop") in counts else None] += 1
        for slot in GEAR_SLOTS:
            if slot == "weapon":
                continue  # widget 0-10, otra escala que la maestría
            piece = (hero.get("gear") or {}).get(slot)
            lvl = _gear_int(_gear_level_of(piece)) if piece else None
            if lvl is None:
                continue
            levels.append(lvl)
            if weakest is None or lvl < weakest[2]:
                weakest = (hero.get("name", "?"), slot, lvl)
    return {"counts": counts,
            "avg": round(sum(levels) / len(levels)) if levels else None,
            "weakest": weakest, "pieces": len(levels)}


def _arena_source_plain(data=None, player=None, lang: str = "es") -> str:
    """Fuente/confianza en texto plano para dibujar dentro de la imagen
    (sin marcas <t:...> de Discord)."""
    labels = _SRC_LABELS.get(lang) or _SRC_LABELS["es"]
    now = datetime.now(timezone.utc)
    dt = _data_timestamp(data, player, now=now)
    parts = ["Whiteout Stats"]
    if dt is not None:
        parts.append(dt.strftime("%Y-%m-%d %H:%M UTC"))
        level = labels["high"] if (now - dt) <= timedelta(hours=1) \
            else labels["medium"]
    else:
        parts.append("sin hora de escaneo")
        level = labels["medium"]
    fresh = data.get("fresh") if isinstance(data, dict) else None
    if fresh is False:
        parts.append(labels["stale"])
        level = labels["medium"]
    parts.append(labels["conf"].format(level=level))
    return " · ".join(parts)


def _arena_bg(img, W, H):
    """Fondo negro con degradado, resplandor y marco naranja TKA."""
    from PIL import ImageDraw
    top, bottom = (5, 5, 8), (26, 14, 6)
    px = img.load()
    for yy in range(H):
        t = yy / max(H - 1, 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for xx in range(W):
            px[xx, yy] = c
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse([W - 460, -300, W + 300, 460], fill=(255, 122, 0, 52))
    d.ellipse([-340, H - 460, 420, H + 260], fill=(255, 90, 0, 36))
    for i in range(7):
        x = -200 + i * 230
        d.line([(x, H), (x + 520, 0)], fill=(255, 140, 0, 18), width=26)
    d.rounded_rectangle([16, 16, W - 17, H - 17], radius=36,
                        outline=(255, 122, 0, 230), width=5)
    d.rounded_rectangle([29, 29, W - 30, H - 30], radius=30,
                        outline=(255, 176, 0, 100), width=2)
    return d


def _tka_logo_orange(size: int):
    """Logo TKA recoloreado azul->naranja y fondo azul marino->negro,
    para que reluzca sobre la tarjeta naranja/negro. None si falta."""
    if not os.path.isfile(_CHIEF_LOGO):
        return None
    try:
        from PIL import Image
        logo = Image.open(_CHIEF_LOGO).convert("RGBA")
        # Recorta el círculo (la imagen trae aire blanco alrededor).
        bbox = logo.getbbox()
        if bbox:
            logo = logo.crop(bbox)
        px = logo.load()
        for yy in range(logo.height):
            for xx in range(logo.width):
                r, g, b, a = px[xx, yy]
                if a < 10 or (r > 235 and g > 235 and b > 235):
                    px[xx, yy] = (0, 0, 0, 0)  # blanco de fondo fuera
                elif b > 90 and b > r + 30 and g > r + 10:
                    # azules del logo -> naranjas, conservando brillo
                    px[xx, yy] = (255, min(255, 90 + g // 2), 0, a)
                elif b > 40 and r < 60 and g < 90:
                    px[xx, yy] = (8, 8, 10, a)  # marino -> negro
        h = max(1, int(logo.height * size / logo.width))
        return logo.resize((size, h), Image.LANCZOS)
    except Exception:
        return None


def _paste_cover(img, pic, x, y, w, h, radius=24):
    """Pega una imagen recortada al centro (sin deformar) con esquinas
    redondeadas, como los retratos de Oracle."""
    from PIL import Image, ImageDraw, ImageOps
    pic = ImageOps.fit(pic.convert("RGBA"), (w, h), Image.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, w - 1, h - 1], radius=radius, fill=255)
    img.paste(pic, (x, y), mask)


def _paste_avatar(img, avatar_bytes, x, y, size, radius):
    """Pega la foto real; si falla, lo deja en el log (antes la
    excepción se tragaba y salía la inicial sin ningún rastro)."""
    if not avatar_bytes:
        return False
    try:
        import io as _io
        from PIL import Image
        with Image.open(_io.BytesIO(avatar_bytes)) as pic:
            pic.load()
            _paste_cover(img, pic, x, y, size, size, radius=radius)
        return True
    except Exception as exc:
        logger.warning("TKA avatar render: %s (%s bytes)",
                       type(exc).__name__, len(avatar_bytes))
        return False


def _paste_icon_fit(img, icon, x, y, box):
    """Icono real del juego centrado y lo más grande posible en su
    casilla, recortando el aire transparente."""
    from PIL import Image
    icon = icon.convert("RGBA")
    bbox = icon.getbbox()
    if bbox:
        icon = icon.crop(bbox)
    scale = min(box / icon.width, box / icon.height)
    nw, nh = max(1, int(icon.width * scale)), max(1, int(icon.height * scale))
    icon = icon.resize((nw, nh), Image.LANCZOS)
    img.paste(icon, (x + (box - nw) // 2, y + (box - nh) // 2), icon)


def render_arena_card(heroes: list, player_line: str,
                      labyrinth=None, lang: str = "es",
                      source_line: str | None = None,
                      avatar_bytes: bytes | None = None,
                      player_name: str | None = None) -> bytes | None:
    """Tarjeta arena naranja/negro TKA (1200 px de ancho).

    Opción B: franja resumen (composición por tropa, promedio de
    equipo, punto débil), chip de tropa y número de posición por
    héroe, barra de progreso de cada pieza hasta Nv. 100 y
    fuente/confianza dentro de la imagen. Retratos e iconos son los
    reales del juego; sin retrato va la inicial y sin pieza la
    casilla gris, nunca se inventa nada. Sin héroes -> None."""
    heroes = [h for h in (heroes or []) if isinstance(h, dict)][:5]
    if not heroes:
        return None
    try:
        from PIL import Image, ImageDraw
    except Exception:
        logger.warning("TKA Oracle: PIL no disponible, sin tarjeta de arena")
        return None
    _ensure_hero_portraits()
    _ensure_hero_gear_assets()
    ORANGE, AMBER = (255, 122, 0), (255, 176, 0)
    INK, LIGHT = (10, 8, 6), (255, 226, 196)
    W = 1200
    H = 470 + len(heroes) * 292 + 84
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)

    # --- Cabecera: TKA reluciente ---
    d.rounded_rectangle([42, 42, 1158, 228], radius=32,
                        fill=(12, 10, 10, 232), outline=ORANGE, width=4)
    logo = _tka_logo_orange(190)
    if logo is not None:
        img.paste(logo, (46, 46), logo)
    # Resplandor del TKA grande.
    for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (2, 2)):
        d.text((252 + dx, 52 + dy), "TKA",
               font=_chief_card_font(96, True), fill=(160, 60, 0))
    d.text((252, 52), "TKA", font=_chief_card_font(96, True), fill=ORANGE)
    # Foto pequeña del jugador seleccionado junto a su nombre, donde
    # antes iban "ARENA LINEUP / THE KINGS ASSEMBLE" (Brandon pidió
    # quitar esas letras y poner la foto para saber bien quién es).
    # Sin foto real disponible: inicial naranja/negro, nunca inventada.
    import io as _io
    pname = _plain(player_name or str(player_line).split("•")[0].strip()
                   or "Jugador")
    ax, ay, asz = 500, 54, 112
    pasted_avatar = _paste_avatar(img, avatar_bytes, ax, ay, asz, 28)
    if not pasted_avatar:
        d.rounded_rectangle([ax, ay, ax + asz - 1, ay + asz - 1],
                            radius=28, fill=(52, 30, 10))
        d.text((ax + asz // 2, ay + 22), (pname[:1] or "?").upper(),
               font=_chief_card_font(64, True), fill=AMBER, anchor="ma")
    d.rounded_rectangle([ax, ay, ax + asz - 1, ay + asz - 1],
                        radius=28, outline=ORANGE, width=5)
    name_max = 886 - 632 if labyrinth is not None else 1132 - 632
    d.text((632, 84),
           _fit_text(d, pname, _chief_card_font(38, True), name_max),
           font=_chief_card_font(38, True), fill="white")
    d.text((60, 182),
           _fit_text(d, _plain(player_line), _chief_card_font(28, True), 1090),
           font=_chief_card_font(28, True), fill=LIGHT)
    if labyrinth is not None:
        d.rounded_rectangle([902, 58, 1138, 162], radius=20,
                            fill=(24, 14, 4, 240), outline=AMBER, width=4)
        d.text((1020, 66), _plain(_t(lang, "f_labyrinth")),
               font=_chief_card_font(25, True), fill=LIGHT, anchor="ma")
        d.text((1020, 98), _num(labyrinth),
               font=_chief_card_font(42, True), fill=ORANGE, anchor="ma")

    # --- Franja resumen + fuente dentro de la imagen ---
    summary = _arena_summary(heroes, lang)
    labels = _TROOP_LABELS.get(lang) or _TROOP_LABELS["es"]
    comp = " • ".join(
        f"{summary['counts'][t]} {labels[t].title()}"
        for t in ("infantry", "lancer", "marksman")
        if summary["counts"][t])
    if summary["counts"][None]:
        comp = (comp + " • " if comp else "") + \
            f"{summary['counts'][None]} {labels[None].title()}"
    avg = summary["avg"]
    line1 = comp + (f"  |  Prom. maestría Nv. {avg}" if avg is not None else "")
    weak = summary["weakest"]
    slot_labels = _GEAR_LABELS_I18N.get(lang) or _GEAR_LABELS_I18N["es"]
    line2 = ""
    if weak:
        line2 = (f"Débil: {slot_labels.get(weak[1], weak[1])} "
                 f"{_plain(weak[0])} Nv. {weak[2]}")
    src = _plain(source_line) if source_line else \
        "Fuente: Whiteout Stats"
    line2 = f"{line2}  •  {src}" if line2 else src
    d.rounded_rectangle([42, 244, 1158, 356], radius=26,
                        fill=(20, 12, 4, 232), outline=AMBER, width=3)
    d.text((66, 258), _fit_text(d, line1, _chief_card_font(30, True), 1070),
           font=_chief_card_font(30, True), fill="white")
    d.text((66, 308), _fit_text(d, line2, _chief_card_font(24, True), 1070),
           font=_chief_card_font(24, True), fill=LIGHT)

    # --- Filas de héroe ---
    y = 372
    for idx, hero in enumerate(heroes):
        d.rounded_rectangle([42, y, 1158, y + 276], radius=28,
                            fill=(14, 11, 10, 222),
                            outline=(255, 122, 0, 150), width=3)
        name = _plain(hero.get("name", "?"))
        px, py, ps = 62, y + 28, 220
        portrait = _hero_portrait_path(hero.get("name"))
        pasted = False
        if portrait:
            try:
                _paste_cover(img, Image.open(portrait), px, py, ps, ps)
                pasted = True
            except Exception:
                pasted = False
        if not pasted:
            d.rounded_rectangle([px, py, px + ps - 1, py + ps - 1],
                                radius=24, fill=(52, 30, 10))
            d.text((px + ps // 2, py + ps // 2 - 72),
                   (name[:1] or "?").upper(),
                   font=_chief_card_font(120, True), fill=AMBER, anchor="ma")
        d.rounded_rectangle([px, py, px + ps - 1, py + ps - 1],
                            radius=24, outline=ORANGE, width=5)
        # Número de posición.
        cx, cy = px + ps - 6, py + 6
        d.ellipse([cx - 30, cy - 30, cx + 30, cy + 30],
                  fill=ORANGE, outline="white", width=4)
        d.text((cx, cy - 24), str(idx + 1),
               font=_chief_card_font(38, True), fill=INK, anchor="ma")
        # Nombre, chip de tropa y línea de nivel.
        troop = hero.get("troop") if hero.get("troop") in _TROOP_CHIP else None
        chip_text = labels[troop]
        chip_font = _chief_card_font(27, True)
        chip_w = int(d.textlength(chip_text, font=chip_font)) + 44
        chip_x = 1132 - chip_w
        d.rounded_rectangle([chip_x, y + 22, 1132, y + 72], radius=25,
                            fill=_TROOP_CHIP[troop])
        d.text(((chip_x + 1132) // 2, y + 31), chip_text,
               font=chip_font, fill="white", anchor="ma")
        d.text((308, y + 16),
               _fit_text(d, name, _chief_card_font(44, True),
                         chip_x - 330),
               font=_chief_card_font(44, True), fill="white")
        line = (f"{_t(lang, 'lvl_abbr')} {hero.get('level', '—')}  •  "
                f"{hero.get('stars', '—')}★  •  "
                f"{_t(lang, 'skills_label')} {hero.get('skills', '—')}")
        d.text((308, y + 76), _plain(line),
               font=_chief_card_font(33, True), fill=LIGHT)
        # 5 casillas reales + barra hasta Nv. 100.
        gear = hero.get("gear") or {}
        for i, slot in enumerate(GEAR_SLOTS):
            tx, ty, ts = 308 + i * 168, y + 122, 150
            piece = gear.get(slot)
            level = _gear_int(_gear_level_of(piece)) if piece else None
            if level is None and not (
                    isinstance(piece, dict)
                    and piece.get("enhancement_level") is not None):
                d.rounded_rectangle([tx, ty, tx + ts - 1, ty + ts - 1],
                                    radius=20, fill=(70, 66, 62),
                                    outline=(110, 104, 98), width=4)
                d.text((tx + ts // 2, ty + ts // 2 - 24), "—",
                       font=_chief_card_font(42, True),
                       fill=(200, 194, 186), anchor="ma")
                continue
            bg = (150, 62, 0) if slot == "weapon" else _gear_tile_bg(piece)
            d.rounded_rectangle([tx, ty, tx + ts - 1, ty + ts - 1],
                                radius=20, fill=bg, outline=ORANGE, width=4)
            icon_path = _hero_gear_icon_path(
                slot, hero.get("name"), hero.get("troop"))
            drawn = False
            if icon_path:
                try:
                    _paste_icon_fit(img, Image.open(icon_path),
                                    tx + 13, ty + 4, 124)
                    drawn = True
                except Exception:
                    drawn = False
            if not drawn:
                _draw_hero_gear_glyph(d, slot, tx + 23, ty + 8, 104,
                                      (255, 240, 224))
            enh = piece.get("enhancement_level") \
                if isinstance(piece, dict) else None
            badge = _enhancement_badge(enh) if slot != "weapon" else None
            if badge is not None:
                text, badge_color, badge_text = badge
                bfont = _chief_card_font(24, True)
                tw = d.textbbox((0, 0), text, font=bfont)[2]
                bw, bh = max(tw + 16, 40), 34
                bx2, by1 = tx + ts - 6, ty + 6
                d.rounded_rectangle(
                    [bx2 - bw, by1, bx2, by1 + bh], radius=14,
                    fill=badge_color)
                d.text((bx2 - bw // 2, by1 + 3), text,
                       font=bfont, fill=badge_text, anchor="ma")
            d.rounded_rectangle([tx + 4, ty + 106, tx + ts - 5, ty + ts - 5],
                                radius=12, fill=INK)
            # Maestría en amarillo, como en el juego; el arma
            # exclusiva no es maestría y su nivel va blanco.
            d.text((tx + ts // 2, ty + 112),
                   f"{_t(lang, 'lvl_abbr')} {level if level is not None else '—'}",
                   font=_chief_card_font(30, True),
                   fill="white" if slot == "weapon" else (255, 214, 64),
                   anchor="ma")
            # Barra: maestría hasta 20 (arma exclusiva hasta 10).
            bar_y = ty + ts + 8
            d.rounded_rectangle([tx, bar_y, tx + ts - 1, bar_y + 14],
                                radius=7, fill=(52, 44, 38))
            top = 10 if slot == "weapon" else 20
            frac = max(0.0, min(1.0, (level or 0) / top))
            if frac > 0:
                fill = (46, 204, 113) if frac >= 0.9 else \
                    ORANGE if frac >= 0.7 else (230, 57, 70)
                d.rounded_rectangle(
                    [tx, bar_y, tx + max(14, int(ts * frac)) - 1, bar_y + 14],
                    radius=7, fill=fill)
        y += 292

    d.text((60, H - 66), "TKA",
           font=_chief_card_font(34, True), fill=ORANGE)
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_chief_gear_card(pieces: list, player_line: str,
                           lang: str = "es") -> bytes | None:
    """Dibuja la tarjeta de imagen del equipo de gobernador (1200x1600 PNG).

    `pieces` es la lista de _parse_chief_gear; `player_line` ya viene
    armada ("Zakponeck • [TKA] TheKingsAssemble • FC 10 • FID 343700878").
    Devuelve los bytes del PNG, o None si no hay ninguna pieza (no hay
    nada que dibujar) o si falta PIL. Nunca inventa piezas ni niveles."""
    if not pieces:
        return None
    try:
        from PIL import Image, ImageDraw
    except Exception:
        logger.warning("TKA Oracle: PIL no disponible, sin tarjeta de imagen")
        return None
    _ensure_chief_gear_assets()
    by_slot = {p.get("slot"): p for p in pieces if p.get("slot")}
    extra = [p for p in pieces if not p.get("slot")]
    grid = [by_slot.get(slot) for slot in _CHIEF_GRID_ORDER]
    # Huecos desconocidos de la API (no son de los 6 canónicos) salen al
    # final solo si queda hueco libre; si no, se ignoran en la imagen
    # (el texto de /jugador sí los lista).
    for i, piece in enumerate(grid):
        if piece is None and extra:
            grid[i] = extra.pop(0)
    if not any(grid):
        return None

    W, H = 1200, 1520
    NAVY = (10, 24, 48)
    PANEL = (13, 34, 68)
    LIGHT = (214, 231, 250)
    BLUE = (0, 200, 255)
    GOLD = (245, 179, 1)
    img = Image.new("RGB", (W, H), NAVY)
    d = _premium_bg(img, W, H)
    _premium_panel(d, [42, 42, 1158, 205], radius=30)

    # Cabecera
    if os.path.isfile(_CHIEF_LOGO):
        try:
            logo = Image.open(_CHIEF_LOGO).convert("RGBA")
            logo = logo.resize((140, 140), Image.LANCZOS)
            img.paste(logo, (55, 28), logo)
        except Exception:
            pass
    d.text((220, 62), _t(lang, "equipo_title"),
           font=_chief_card_font(54, True), fill="white")
    d.text((222, 128), _t(lang, "equipo_subtitle"),
           font=_chief_card_font(30), fill=LIGHT)

    # Línea del jugador (nombre, alianza, horno, FID; nunca se traduce)
    _premium_panel(d, [42, 218, 1158, 282], radius=22,
                   fill=(8, 28, 58, 225), outline=(245, 179, 1, 150))
    _psize = 32
    while _psize > 24 and d.textlength(
            _plain(player_line), font=_chief_card_font(_psize, True)) > 1070:
        _psize -= 2
    d.text((64, 232), _plain(player_line),
           font=_chief_card_font(_psize, True), fill="white")

    # Panel de piezas
    _premium_panel(d, [42, 298, 1158, 1212], radius=30, fill=(13, 34, 68, 218))
    TILE = 320
    XS = [70, 440, 810]
    YS = [325, 755]
    tiers_seen: list[str] = []
    for idx, piece in enumerate(grid):
        col, row = idx % 3, idx // 3
        x, y = XS[col], YS[row]
        if piece is None:
            # Hueco sin datos: casilla gris, sin icono ni tier inventado.
            d.rounded_rectangle([x, y, x + TILE - 1, y + TILE - 1],
                                radius=28, fill=(160, 170, 185),
                                outline=(120, 130, 145), width=5)
            d.text((x + TILE // 2, y + TILE // 2 - 20),
                   _t(lang, "equipo_no_piece"),
                   font=_chief_card_font(34, True), fill=(70, 80, 95),
                   anchor="ma")
            cx = x + TILE // 2
            d.text((cx, y + TILE + 14), _chief_card_label(
                {"slot": _CHIEF_GRID_ORDER[idx]}, lang),
                font=_chief_card_font(38, True), fill="white", anchor="ma")
            d.text((cx, y + TILE + 60), _t(lang, "equipo_no_piece"),
                   font=_chief_card_font(29), fill=(120, 130, 145),
                   anchor="ma")
            continue
        tier_key = _chief_tier_key(piece.get("tier"))
        colour = _chief_tier_color(tier_key)
        if tier_key and tier_key not in tiers_seen:
            tiers_seen.append(tier_key)
        icon_path = _chief_icon_path(piece.get("slot"), tier_key)
        if icon_path:
            try:
                icon = Image.open(icon_path).convert("RGBA")
                icon = icon.resize((TILE, TILE), Image.LANCZOS)
                mask = Image.new("L", (TILE, TILE), 0)
                md = ImageDraw.Draw(mask)
                md.rounded_rectangle([0, 0, TILE - 1, TILE - 1],
                                     radius=28, fill=255)
                img.paste(icon, (x, y), mask)
            except Exception:
                icon_path = None
        if not icon_path:
            # Tier sin icono en el set (p. ej. Común o Exaltado): casilla
            # lisa del color del tier, sin dibujo inventado.
            d.rounded_rectangle([x, y, x + TILE - 1, y + TILE - 1],
                                radius=28, fill=colour)
        d.rounded_rectangle([x, y, x + TILE - 1, y + TILE - 1], radius=28,
                            outline=colour, width=7)
        # Etiqueta C arriba a la izquierda, solo si el icono no la trae.
        if (piece.get("slot"), tier_key) in _NO_BAKED_C_LABEL:
            cnum = (tier_key[-1] if len(tier_key) >= 2
                    and tier_key[-2] == "c" and tier_key[-1].isdigit()
                    else None)
            if cnum:
                d.text((x + 16, y + 8), f"C{cnum}",
                       font=_chief_card_font(52, True), fill=(255, 200, 0),
                       stroke_width=2, stroke_fill=(90, 60, 0))
        # Estrellas abajo a la izquierda, apiladas (como en el juego).
        stars = piece.get("stars")
        if isinstance(stars, int):
            for s in range(max(0, min(3, stars))):
                _chief_card_star(d, x + 34, y + TILE - 34 - s * 56, 26,
                                 (255, 200, 0))
        # Etiquetas debajo de la casilla.
        cx = x + TILE // 2
        d.text((cx, y + TILE + 14), _chief_card_label(piece, lang),
               font=_chief_card_font(38, True), fill="white", anchor="ma")
        tiers = _TIER_NAME.get(lang) or _TIER_NAME["es"]
        tier_name = tiers.get(tier_key, str(piece.get("tier") or "—"))
        level = piece.get("tier_level")
        sub = f"{tier_name}  •  T{level}" if level is not None else tier_name
        d.text((cx, y + TILE + 60), sub, font=_chief_card_font(29),
               fill=colour, anchor="ma")

    # Pie: leyenda de los tiers que salen + nota de estrellas + TKA BOT.
    fy = 1242
    d.text((60, fy), _t(lang, "equipo_star_note"),
           font=_chief_card_font(28), fill=(255, 210, 90))
    ly = fy + 48
    tiers = _TIER_NAME.get(lang) or _TIER_NAME["es"]
    for i, tier_key in enumerate(tiers_seen[:6]):
        lx = 60 + (i % 3) * 380
        ly2 = ly + (i // 3) * 48
        d.rounded_rectangle([lx, ly2, lx + 34, ly2 + 34], radius=7,
                            fill=_chief_tier_color(tier_key))
        d.text((lx + 46, ly2 - 2), tiers.get(tier_key, tier_key),
               font=_chief_card_font(29, True), fill="white")
    d.text((60, ly + 112), "TKA BOT  •  The Kings Assemble",
           font=_chief_card_font(32, True), fill=GOLD)

    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _plain(text: str) -> str:
    """Texto sin emojis para dibujar con PIL (DejaVu no trae glifos de
    emoji: ⚡/🔥/🛡️ saldrían como cuadros vacíos). Se queda con letras
    (incluidos diacríticos polacos), números y puntuación común."""
    return "".join(
        ch for ch in str(text)
        if ch.isalnum() or ch in " •·-–—:/()[]%★.,'"
    ).strip()


def _fit_text(draw, text: str, font, max_w: int) -> str:
    """Recorta un texto con … para que quepa en max_w píxeles."""
    text = str(text)
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…" if text else text



# --- Tablas estilo Oracle en colores TKA (/tablas) ------------------------
# Brandon pidió las tablas de Oracle (Leaderboard Standings, Progression,
# Prep Rating, Crowns) igual de diseño, cambiando solo el color a
# naranja/negro TKA y que diga TKA BOT. Datos honestos con la llave
# gratis: rankings sí (ranks.leaderboards + /stats), progresión solo
# desde los snapshots propios del bot (la API no da historial pasado),
# prep rating y coronas NO están en la API gratis: se marcan no
# disponibles, nunca se inventan. Rango global y edad del dato tampoco
# vienen documentados: salen "—".
_ORACLE_BOARD_GROUPS = (
    ("CORE", (
        ("personal_power", "Personal Power", "power"),
        ("kills", "Kill Count", "power"),
        ("furnace", "Furnace Level", "raw"),
        ("rebel_conquest", "Rebel Conquest Stage", "num"),
    )),
    ("THE LABYRINTH", (
        ("labyrinth", "The Labyrinth", "num"),
        ("land_of_heroes", "Land of Heroes", "num"),
        ("cave_of_monsters", "Cave of Monsters", "num"),
        ("charm_mine", "Charm Mine", "num"),
        ("research_center", "Research Center", "num"),
        ("gear_forge", "Gear Forge", "num"),
        ("gaia_heart", "Gaia Heart", "num"),
    )),
    ("HEROES AND PETS", (
        ("hero_power", "Hero Power", "power"),
        ("hero_total", "Hero's Total Power", "power"),
        ("pet_power", "Total Pet Power", "power"),
        ("master_power", "Master Total Power", "power"),
    )),
    ("ISLAND", (
        ("island_prosperity", "Island Prosperity", "num"),
    )),
    ("OTHER", (
        ("troop_power", "Troops Power", "power"),
        ("building_power", "Building Power", "power"),
        ("research_power", "Science Power", "power"),
        ("chief_gear", "Chief Gear Power", "power"),
        ("chief_charm", "Chief Charm Power", "power"),
        ("migrant_score", "Transfer Score", "power"),
        ("hero_equip", "Hero Power with Exclusive Gear", "power"),
        ("hero_gear_power", "Normal Hero Gear Power", "power"),
    )),
)
_BOARD_ALIASES = {
    "personal_power": ("personal_power", "power"),
    "kills": ("kills", "kill_count"),
    "furnace": ("furnace", "furnace_level"),
    "hero_total": ("hero_total", "hero_total_power"),
    "master_power": ("master_power", "expert_power", "master_total_power"),
    "chief_gear": ("chief_gear", "chief_gear_power"),
    "chief_charm": ("chief_charm", "chief_charm_power"),
    "migrant_score": ("migrant_score", "transfer_score"),
    "hero_equip": ("hero_equip", "hero_with_exclusive_gear",
                   "hero_power_with_exclusive_gear"),
}


def _board_entries(player, data):
    """{clave_normalizada: fila} de ranks.leaderboards y leaderboards."""
    out = {}
    ranks = player.get("ranks") if isinstance(player.get("ranks"), dict) else {}
    for source in (ranks.get("leaderboards"), player.get("leaderboards"),
                   (data or {}).get("leaderboards")):
        for row in _as_list(source):
            if not isinstance(row, dict):
                continue
            key = str(_ci_get(row, "name", "key", "board", "type") or "")
            key = key.strip().lower().replace(" ", "_").replace("-", "_")
            if key and key not in out:
                out[key] = row
    return out


def _rankings_rows(player, data=None, stats_data=None):
    """Filas (grupo, etiqueta, valor, rango_estado) estilo Oracle.

    Valor/rango salen de leaderboards, de /stats o de campos base;
    lo que no venga sale "—", nunca inventado."""
    player = player if isinstance(player, dict) else {}
    ranks = player.get("ranks") if isinstance(player.get("ranks"), dict) else {}
    stats = (stats_data or {}).get("stats") if isinstance(stats_data, dict) else {}
    stats = stats if isinstance(stats, dict) else {}
    boards = _board_entries(player, data)
    core_rank = {"personal_power": "power_rank", "kills": "kills_rank",
                 "furnace": "furnace_rank", "labyrinth": "labyrinth_rank",
                 "migrant_score": "migrant_rank"}
    core_value = {"personal_power": player.get("power"),
                  "kills": player.get("kills"),
                  "furnace": player.get("furnace_level"),
                  "labyrinth": _labyrinth_score(player, data or {}),
                  "migrant_score": _ci_get(ranks, "migrant_score",
                                           "transfer_score")}
    rows = []
    for group, boards_def in _ORACLE_BOARD_GROUPS:
        for key, label, fmt in boards_def:
            aliases = _BOARD_ALIASES.get(key, (key,))
            value = rank = None
            for alias in aliases:
                row = boards.get(alias)
                if row:
                    if value is None:
                        value = _ci_get(row, "value", "score", "total")
                    if rank is None:
                        rank = _ci_get(row, "state_rank", "rank")
                item = stats.get(alias)
                if isinstance(item, dict):
                    if value is None:
                        value = item.get("value")
                    if rank is None:
                        rank = item.get("rank")
            if value is None:
                value = core_value.get(key)
            if rank is None and key in core_rank:
                rank = _ci_get(ranks, core_rank[key])
            if fmt == "power":
                value_s = _power(value)
            elif fmt == "raw":
                value_s = str(value) if value not in (None, "") else "—"
            else:
                value_s = _num(value)
            rows.append((group, label, value_s,
                         _rank_pos(rank) or "—"))
    return rows


def _tablas_header(d, img, eyebrow, name, right_top=None, avatar_bytes=None):
    """Cabecera estilo Oracle en naranja/negro TKA."""
    ORANGE, AMBER, LIGHT = (255, 122, 0), (255, 176, 0), (255, 226, 196)
    ax, ay, asz = 56, 48, 96
    pasted = _paste_avatar(img, avatar_bytes, ax, ay, asz, 48)
    if not pasted:
        d.ellipse([ax, ay, ax + asz - 1, ay + asz - 1], fill=(52, 30, 10),
                  outline=ORANGE, width=4)
        d.text((ax + asz // 2, ay + 18), (_plain(name)[:1] or "?").upper(),
               font=_chief_card_font(52, True), fill=AMBER, anchor="ma")
    else:
        d.ellipse([ax, ay, ax + asz - 1, ay + asz - 1],
                  outline=ORANGE, width=4)
    d.text((176, 52), eyebrow, font=_chief_card_font(26, True), fill=AMBER)
    d.text((176, 86), _fit_text(d, _plain(name), _chief_card_font(46, True),
                                 700 if right_top else 960),
           font=_chief_card_font(46, True), fill="white")
    if right_top:
        for i, (label, value) in enumerate(right_top):
            x = 920 + i * 150
            d.text((x, 52), label, font=_chief_card_font(22, True),
                   fill=LIGHT, anchor="ma")
            d.text((x, 82), str(value), font=_chief_card_font(44, True),
                   fill=ORANGE if i else "white", anchor="ma")


def _tablas_footer(d, W, H, note):
    d.text((56, H - 52), "TKA BOT", font=_chief_card_font(24, True),
           fill=(255, 176, 0))
    d.text((W - 56, H - 52),
           _fit_text(d, _plain(note), _chief_card_font(22, True), 820),
           font=_chief_card_font(22, True), fill=(255, 226, 196),
           anchor="ra")


def render_rankings_card(player, data=None, stats_data=None,
                         avatar_bytes=None) -> bytes | None:
    """Leaderboard Standings estilo Oracle, naranja/negro, TKA BOT."""
    try:
        from PIL import Image
    except Exception:
        return None
    rows = _rankings_rows(player, data, stats_data)
    groups = []
    for group, *_ in rows:
        if group not in groups:
            groups.append(group)
    W = 1200
    H = 250 + len(rows) * 54 + len(groups) * 52 + 90
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    name = f"{player.get('nick_name') or 'Jugador'}  •  State {player.get('kid', '—')}"
    top10 = sum(1 for *_x, r in rows
                if r.startswith("#") and r[1:].isdigit() and int(r[1:]) <= 10)
    _tablas_header(d, img, "LEADERBOARD STANDINGS", name,
                   (("BOARDS", len(rows)), ("IN TOP 10", top10)),
                   avatar_bytes)
    y = 176
    for x, label in ((56, "BOARD"), (560, "SCORE"), (760, "STATE"),
                     (920, "GLOBAL"), (1144, "AGE")):
        d.text((x, y), label, font=_chief_card_font(22, True),
               fill=(255, 226, 196), anchor="ra" if x > 900 else "la")
    y += 44
    current = None
    for group, label, value, rank in rows:
        if group != current:
            current = group
            d.rounded_rectangle([42, y, 1158, y + 44], radius=14,
                                fill=(52, 30, 10, 235))
            d.text((56, y + 8), group, font=_chief_card_font(24, True),
                   fill=(255, 176, 0))
            y += 52
        d.text((56, y + 6),
               _fit_text(d, label, _chief_card_font(28, True), 490),
               font=_chief_card_font(28, True), fill="white")
        d.text((560, y + 6), value, font=_chief_card_font(28, True),
               fill="white")
        d.text((760, y + 6), rank, font=_chief_card_font(28, True),
               fill=(255, 122, 0))
        if rank.startswith("#"):
            d.line([(760, y + 46), (830, y + 46)],
                   fill=(255, 122, 0), width=3)
        d.text((920, y + 6), "—", font=_chief_card_font(28, True),
               fill=(160, 140, 120))
        d.text((1144, y + 6), "—", font=_chief_card_font(28, True),
               fill=(160, 140, 120), anchor="ra")
        y += 54
    _tablas_footer(d, W, H, "Global/edad: no vienen en la API gratis • "
                            "Whiteout Stats, puede llevar ~1 h de retraso")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _progression_metrics(player, data=None):
    ranks = player.get("ranks") if isinstance(player.get("ranks"), dict) else {}
    return {
        "power": _int0(player.get("power")) or None,
        "labyrinth": _labyrinth_score(player, data or {}),
        "kills": _int0(player.get("kills")) or None,
        "transfer": (_int0(_ci_get(ranks, "migrant_score",
                                   "transfer_score")) or None),
    }


def _record_progression(fid, player, data=None):
    """Snapshot propio de progresión (la API no da historial pasado).
    Máximo uno cada 6 h por jugador para no inflar la base."""
    metrics = _progression_metrics(player, data)
    if not any(metrics.values()):
        return
    alliance = _alliance_dict(player)
    try:
        with closing(_secrets_db()) as conn:
            last = conn.execute(
                "SELECT MAX(ts) FROM tka_progression_snapshots WHERE fid=?",
                (int(fid),)).fetchone()[0]
            if last and time.time() - float(last) < 6 * 3600:
                return
            conn.execute(
                "INSERT OR REPLACE INTO tka_progression_snapshots "
                "VALUES (?,?,?,?,?,?,?)",
                (int(fid), time.time(), metrics["power"],
                 metrics["labyrinth"], metrics["kills"],
                 metrics["transfer"], alliance.get("abbr") or ""))
            conn.commit()
    except sqlite3.Error:
        pass


def _progression_rows(fid, secrets_db=None, changes_db="db/changes.sqlite"):
    """History real del bot, no solo hoy: snapshots /perfil + cambios de
    poder que Player Sync ya guardaba (db/changes.sqlite) + fotos
    semanales. Labyrinth/kills/transfer solo existen desde /perfil;
    el poder sí trae pasado. Nunca se inventan fechas."""
    by_ts = {}
    try:
        with closing(_secrets_db(secrets_db) if secrets_db else _secrets_db()) as conn:
            for ts, power, lab, kills, transfer, alliance in conn.execute(
                    "SELECT ts, power, labyrinth, kills, transfer, alliance "
                    "FROM tka_progression_snapshots WHERE fid=? ORDER BY ts",
                    (int(fid),)):
                by_ts[float(ts)] = [float(ts), power, lab, kills, transfer, alliance]
            try:
                for ts, power, alliance in conn.execute(
                        "SELECT ts, power, alliance FROM tka_weekly_snapshot "
                        "WHERE fid=? ORDER BY ts", (int(fid),)):
                    row = by_ts.setdefault(float(ts), [float(ts), None, None, None, None, alliance or ""])
                    if row[1] is None and power:
                        row[1] = power
            except sqlite3.Error:
                pass
            conn.commit()
    except sqlite3.Error:
        pass
    try:
        with closing(sqlite3.connect(changes_db, timeout=30.0)) as conn:
            changes = conn.execute(
                "SELECT old_power, new_power, change_date FROM power_changes "
                "WHERE fid=? ORDER BY change_date, id", (int(fid),)).fetchall()
        for old_power, new_power, change_date in changes:
            try:
                dt = datetime.fromisoformat(str(change_date).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.timestamp()
            except (ValueError, TypeError):
                continue
            # old_power es el valor antes del cambio: punto un segundo antes
            # si no hay otro registro ese día, para que la línea tenga pasado.
            if old_power and not any(t < ts for t in by_ts):
                by_ts[ts - 1] = [ts - 1, old_power, None, None, None, ""]
            row = by_ts.setdefault(ts, [ts, None, None, None, None, ""])
            if new_power:
                row[1] = new_power
    except sqlite3.Error:
        pass
    return [tuple(by_ts[t]) for t in sorted(by_ts)]


def render_progression_card(name, rows, avatar_bytes=None) -> bytes | None:
    """Progression estilo Oracle con snapshots propios del bot."""
    try:
        from PIL import Image
    except Exception:
        return None
    rows = [r for r in (rows or [])]
    W, H = 1200, 1240
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    counts = " • ".join(
        f"{sum(1 for r in rows if r[i] is not None)} {label}"
        for i, label in ((1, "power"), (2, "the labyrinth"),
                         (3, "kill count"), (4, "transfer score"))
        if any(r[i] is not None for r in rows))
    _tablas_header(d, img, "PROGRESSION", name, None, avatar_bytes)
    if rows:
        first = datetime.fromtimestamp(rows[0][0], timezone.utc)
        last = datetime.fromtimestamp(rows[-1][0], timezone.utc)
        sub = (f"{first:%Y-%m-%d} → {last:%Y-%m-%d}  •  {counts} snapshots"
               if counts else f"{first:%Y-%m-%d} → {last:%Y-%m-%d}")
    else:
        sub = "Sin snapshots todavía"
    d.text((176, 140), _fit_text(d, sub, _chief_card_font(24, True), 960),
           font=_chief_card_font(24, True), fill=(255, 226, 196))
    series = (("POWER", 1, (255, 122, 0), _power),
              ("THE LABYRINTH", 2, (255, 176, 0), _num),
              ("KILL COUNT", 3, (255, 90, 60), _power),
              ("TRANSFER SCORE", 4, (255, 205, 90), _num))
    y = 210
    for label, idx, colour, fmt in series:
        pts = [(r[0], r[idx]) for r in rows if r[idx] is not None]
        d.rounded_rectangle([42, y, 1158, y + 205], radius=24,
                            fill=(14, 11, 10, 222),
                            outline=(255, 122, 0, 150), width=3)
        d.text((66, y + 14), label, font=_chief_card_font(24, True),
               fill=colour)
        if not pts:
            d.text((66, y + 80), "Sin datos guardados todavía",
                   font=_chief_card_font(28, True), fill=(160, 140, 120))
        else:
            x0, x1, y0, y1 = 90, 1110, y + 60, y + 150
            # Eje temporal global: un punto de hoy va a la derecha,
            # no a la izquierda como si fuera el inicio.
            t0 = rows[0][0] if rows else pts[0][0]
            t1 = rows[-1][0] if rows else pts[-1][0]
            vmin = min(v for _t, v in pts)
            vmax = max(v for _t, v in pts)
            span_t = max(t1 - t0, 1)
            span_v = max(vmax - vmin, 1)
            xy = [(x0 + (t - t0) / span_t * (x1 - x0),
                   y1 - (v - vmin) / span_v * (y1 - y0)) for t, v in pts]
            if len(xy) > 1:
                d.polygon([(x0, y1)] + xy + [(x1, y1)],
                          fill=colour + (45,))
                d.line(xy, fill=colour, width=4)
            for px, py in xy:
                d.ellipse([px - 6, py - 6, px + 6, py + 6], fill=colour)
            d.text((66, y + 158), fmt(pts[0][1]),
                   font=_chief_card_font(24, True), fill="white")
            d.text((66, y + 182),
                   datetime.fromtimestamp(pts[0][0], timezone.utc)
                   .strftime("%b %d"),
                   font=_chief_card_font(20, True), fill=(255, 226, 196))
            d.text((1134, y + 182),
                   datetime.fromtimestamp(pts[-1][0], timezone.utc)
                   .strftime("%b %d"),
                   font=_chief_card_font(20, True), fill=(255, 226, 196),
                   anchor="ra")
            delta = pts[-1][1] - pts[0][1]
            d.text((1134, y + 158),
                   f"{fmt(pts[-1][1])}  ({'+' if delta >= 0 else ''}"
                   f"{fmt(delta) if delta >= 0 else '-' + fmt(-delta)})",
                   font=_chief_card_font(24, True), fill=colour, anchor="ra")
        y += 225
    note = "Poder con pasado del bot; lo demás desde /perfil"
    if len(rows) < 2:
        note = "Sin historial previo guardado; la gráfica crece con /perfil"
    _tablas_footer(d, W, H, note)
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_unavailable_card(eyebrow, name, subtitle, reason,
                            avatar_bytes=None) -> bytes | None:
    """Prep Rating / Crowns estilo Oracle, marcados no disponibles."""
    try:
        from PIL import Image
    except Exception:
        return None
    W, H = 1200, 560
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    _tablas_header(d, img, eyebrow, name, None, avatar_bytes)
    d.text((176, 140), _fit_text(d, _plain(subtitle),
                                 _chief_card_font(26, True), 960),
           font=_chief_card_font(26, True), fill=(255, 226, 196))
    d.rounded_rectangle([42, 210, 1158, 450], radius=28,
                        fill=(14, 11, 10, 222),
                        outline=(255, 122, 0, 180), width=3)
    d.text((600, 250), "—", font=_chief_card_font(90, True),
           fill=(255, 122, 0), anchor="ma")
    lines, line = [], ""
    for word in _plain(reason).split():
        if d.textlength(line + " " + word,
                        font=_chief_card_font(28, True)) > 1020:
            lines.append(line)
            line = word
        else:
            line = (line + " " + word).strip()
    if line:
        lines.append(line)
    for i, text in enumerate(lines[:4]):
        d.text((600, 360 + i * 36), text,
               font=_chief_card_font(28, True), fill="white", anchor="ma")
    _tablas_footer(d, W, H, "No disponible con la llave gratis • "
                            "no se inventa")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

# --- Menú de jugador estilo Oracle (/perfil) ------------------------------
# Brandon pidió el menú desplegable de Oracle (Overview / Heroes /
# Standings / History / Redemptions) en colores TKA, sin nada de pago:
# fuera Events (Oracle+), Crowns y Prep Rating (no salen gratis).
# History = snapshots propios; Redemptions = registro local de canjes
# del propio TKA bot (db/giftcode.sqlite), nunca datos inventados.
PLAYER_MENU_PAGES = (
    ("overview", "Overview", "Resumen: poder, horno, kills, alianza"),
    ("heroes", "Heroes & Gear", "Arena Lineup: 5 héroes y su equipo"),
    ("standings", "Standings", "Rankings del estado, tabla por tabla"),
    ("history", "History", "Progresión con snapshots propios"),
    ("redemptions", "Redemptions", "Canjes de códigos en TKA BOT"),
    ("events", "Eventos", "Event Scores gratis: Officer, Armament, Brothers, King"),
)


def _board_rank(player, *names):
    """(valor, rango estado) de ranks/leaderboards; (None, None) si no."""
    ranks = player.get("ranks") if isinstance(player.get("ranks"), dict) else {}
    for name in names:
        v = _ci_get(ranks, name)
        r = _ci_get(ranks, name + "_rank")
        if r is None and name == "migrant_score":
            r = _ci_get(ranks, "migrant_rank")
        if v is not None or r is not None:
            return v, r
    boards = ranks.get("leaderboards") or player.get("leaderboards") or []
    if isinstance(boards, list):
        wanted = {n.lower().replace("_", " ") for n in names}
        for row in boards:
            if not isinstance(row, dict):
                continue
            label = str(row.get("name") or row.get("key") or "").lower()
            if label in wanted or label.replace(" ", "_") in names:
                return row.get("value"), row.get("state_rank") or row.get("rank")
    return None, None


def _wide_header(d, img, name, tag, sub, avatar_bytes, badge="TKA BOT"):
    """Cabecera ancha estilo Oracle: foto redonda grande + nombre."""
    ORANGE, AMBER, LIGHT = (255, 122, 0), (255, 176, 0), (255, 226, 196)
    ax, ay, asz = 56, 52, 150
    pasted = _paste_avatar(img, avatar_bytes, ax, ay, asz, 75)
    if not pasted:
        d.ellipse([ax, ay, ax + asz - 1, ay + asz - 1], fill=(52, 30, 10),
                  outline=ORANGE, width=5)
        d.text((ax + asz // 2, ay + 34), (_plain(name)[:1] or "?").upper(),
               font=_chief_card_font(78, True), fill=AMBER, anchor="ma")
    else:
        d.ellipse([ax, ay, ax + asz - 1, ay + asz - 1],
                  outline=ORANGE, width=5)
    title = _plain(name) + (f"  [{tag}]" if tag and tag != "—" else "")
    d.text((238, 58), _fit_text(d, title, _chief_card_font(58, True), 1050),
           font=_chief_card_font(58, True), fill="white")
    d.text((238, 138), _fit_text(d, _plain(sub), _chief_card_font(28, True), 1250),
           font=_chief_card_font(28, True), fill=LIGHT)
    d.rounded_rectangle([1330, 56, 1544, 116], radius=30,
                        fill=(52, 30, 10), outline=ORANGE, width=3)
    d.text((1437, 70), badge, font=_chief_card_font(28, True),
           fill=AMBER, anchor="ma")


def render_overview_card(player, data, fid, avatar_bytes=None) -> bytes | None:
    """Overview ANCHO estilo Oracle (primero al abrir /perfil), TKA.

    Foto grande, nombre+[TAG], Chief ID/R/VIP y fila de stats con
    rango de estado. Sin Prep Rating/Crowns/global: no salen gratis.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    player = player if isinstance(player, dict) else {}
    alliance = _alliance_dict(player)
    ranks = player.get("ranks") if isinstance(player.get("ranks"), dict) else {}
    lab = _labyrinth_score(player, data or {})
    transfer = _ci_get(ranks, "migrant_score", "transfer_score")
    office = _player_office(player)
    kid = player.get("kid", "—")
    W, H = 1600, 640
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    name = player.get("nick_name") or "Jugador"
    sub = (f"Chief ID {player.get('fid', fid)}"
           + (f"  •  {office} of {alliance.get('name', '')}" if office
              else f"  •  {alliance.get('name', '')}")
           + f"  •  VIP {_plain(_vip_text(player.get('vip'))) or '—'}"
           + f"  •  State {kid}")
    _wide_header(d, img, name, alliance.get("abbr", "—"), sub, avatar_bytes)
    d.line([(56, 238), (W - 56, 238)], fill=(255, 122, 0, 140), width=3)
    def rank_line(*names):
        _v, r = _board_rank(player, *names)
        return f"#{r} · S{kid}" if r else "—"
    island_v, island_r = _board_rank(player, "island_prosperity")
    stats = [
        ("POWER", _power(player.get("power")), rank_line("power", "personal_power")),
        ("KILLS", _power(player.get("kills")), rank_line("kills", "kill_count")),
        ("FURNACE", _furnace(player.get("furnace_level")),
         rank_line("furnace_level", "furnace")),
        ("LABYRINTH", _num(lab) if lab is not None else "—",
         rank_line("labyrinth")),
        ("TRANSFER SCORE",
         _num(transfer) if isinstance(transfer, (int, float)) else "—",
         rank_line("migrant_score", "transfer_score")),
        ("ISLAND", _num(island_v) if isinstance(island_v, (int, float)) else "—",
         f"#{island_r} · S{kid}" if island_r else "Prosperity"),
    ]
    for i, (label, value, sub2) in enumerate(stats):
        x = 56 + i * 252
        d.text((x, 278), label, font=_chief_card_font(23, True),
               fill=(255, 176, 0))
        size = 52 if len(str(value)) <= 6 else 42
        d.text((x, 322), _fit_text(d, str(value), _chief_card_font(size, True), 238),
               font=_chief_card_font(size, True), fill="white")
        d.text((x, 402), sub2, font=_chief_card_font(24, True),
               fill=(255, 226, 196))
    d.text((56, 478), _fit_text(
        d, _plain(f"Coords {_coords(player)}  •  Shield: "
                  f"{_shield_text(player)}"),
        _chief_card_font(26, True), 1480),
        font=_chief_card_font(26, True), fill=(255, 176, 0))
    _tablas_footer(d, W, H, "Whiteout Stats gratis • sin pago")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_location_card(player, data, fid, avatar_bytes=None) -> bytes | None:
    """Locate on map estilo Oracle: coords, escudo y estado.

    War-lock/wall integrity no vienen en la API gratis: salen —.
    Es foto del último escaneo, no seguimiento en vivo.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    player = player if isinstance(player, dict) else {}
    alliance = _alliance_dict(player)
    kid = player.get("kid", "—")
    W, H = 1600, 640
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    name = player.get("nick_name") or "Jugador"
    sub = (f"Chief ID {player.get('fid', fid)}  •  State {kid}  •  "
           f"{_furnace(player.get('furnace_level'))}  •  "
           f"[{alliance.get('abbr', '—')}] {alliance.get('name', '')}")
    _wide_header(d, img, name, alliance.get("abbr", "—"), sub,
                 avatar_bytes, badge="MAPA")
    shield = _plain(_shield_text(player))
    state = _shield_state(player)[0]
    if state == "unknown":
        shield_v, status = "Sin datos", "Sin escanear"
    elif state == "on":
        shield_v, status = "Up", "Protected"
    else:
        shield_v, status = "Down", "Exposed"
    # Pin de mapa dibujado (sin emoji: PIL no trae glifos).
    d.ellipse([86, 292, 146, 352], fill=(255, 122, 0))
    d.polygon([(96, 338), (136, 338), (116, 392)], fill=(255, 122, 0))
    d.ellipse([104, 310, 128, 334], fill=(5, 5, 8))
    d.text((176, 278), "MAP LOCATION", font=_chief_card_font(24, True),
           fill=(255, 176, 0))
    d.text((176, 322), _plain(_coords(player)),
           font=_chief_card_font(72, True), fill="white")
    cols = [("SHIELD", shield_v), ("WAR-LOCK", "—"),
            ("STATUS", status), ("WALL", "—")]
    for i, (label, value) in enumerate(cols):
        x = 760 + i * 205
        d.text((x, 278), label, font=_chief_card_font(23, True),
               fill=(255, 176, 0))
        color = (255, 90, 60) if value in ("Down", "Exposed") else "white"
        d.text((x, 322), value, font=_chief_card_font(40, True), fill=color)
    d.text((56, 478), _fit_text(d, _plain(shield), _chief_card_font(26, True), 1480),
           font=_chief_card_font(26, True), fill=(255, 226, 196))
    _tablas_footer(d, W, H, "Último escaneo, no en vivo")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_island_card(player, data, fid, avatar_bytes=None) -> bytes | None:
    """Isla honesta: prosperidad sí (gratis); imagen/layout no.

    La API gratis documentada solo trae island_prosperity en boards;
    no hay endpoint de imagen de isla (Oracle la genera con cola y
    suscriptores primero). No se inventa una isla.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    player = player if isinstance(player, dict) else {}
    alliance = _alliance_dict(player)
    kid = player.get("kid", "—")
    W, H = 1600, 640
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    name = player.get("nick_name") or "Jugador"
    sub = f"Chief ID {player.get('fid', fid)}  •  State {kid}  •  Island"
    _wide_header(d, img, name, alliance.get("abbr", "—"), sub,
                 avatar_bytes, badge="ISLA")
    value, rank = _board_rank(player, "island_prosperity")
    d.text((56, 278), "ISLAND PROSPERITY", font=_chief_card_font(26, True),
           fill=(255, 176, 0))
    d.text((56, 330), _num(value) if isinstance(value, (int, float)) else "—",
           font=_chief_card_font(84, True), fill="white")
    d.text((56, 446), f"#{rank} · S{kid}" if rank else "Sin rango en la copia gratis",
           font=_chief_card_font(30, True), fill=(255, 226, 196))
    d.rounded_rectangle([760, 268, 1544, 478], radius=28,
                        fill=(14, 11, 10, 222),
                        outline=(255, 122, 0, 170), width=3)
    lines = ["Imagen de la isla: no disponible gratis.",
             "La API solo da la prosperidad;",
             "el layout/instalaciones no vienen",
             "en ningún endpoint documentado."]
    for i, line in enumerate(lines):
        d.text((796, 300 + i * 44), line,
               font=_chief_card_font(28, True), fill="white")
    _tablas_footer(d, W, H, "Whiteout Stats gratis • isla sin inventar")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _redemption_summary(fid, users_db="db/users.sqlite",
                        gift_db="db/giftcode.sqlite"):
    """Canjes locales de un FID en el propio TKA bot. Solo lectura."""
    out = {"registered": False, "ok": 0, "failed": 0, "total": 0,
           "recent": []}
    try:
        with closing(sqlite3.connect(users_db, timeout=30.0)) as conn:
            out["registered"] = conn.execute(
                "SELECT 1 FROM users WHERE fid = ?",
                (int(fid),)).fetchone() is not None
    except sqlite3.Error:
        pass
    try:
        with closing(sqlite3.connect(gift_db, timeout=30.0)) as conn:
            rows = conn.execute(
                "SELECT giftcode, status, last_attempt_at "
                "FROM user_giftcodes WHERE fid = ? "
                "ORDER BY last_attempt_at DESC", (int(fid),)).fetchall()
        ok = {"SUCCESS", "RECEIVED", "SAME TYPE EXCHANGE"}
        out["total"] = len(rows)
        out["ok"] = sum(1 for _c, st, _t2 in rows if st in ok)
        out["failed"] = out["total"] - out["ok"]
        out["recent"] = [(str(c), str(st), str(t or "")[:10])
                         for c, st, t in rows[:8]]
    except sqlite3.Error:
        pass
    return out


def render_redemptions_card(name, summary, avatar_bytes=None) -> bytes | None:
    """Redemptions estilo Oracle con el registro local de TKA BOT."""
    try:
        from PIL import Image
    except Exception:
        return None
    summary = summary or {}
    W, H = 1200, 980
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    _tablas_header(d, img, "REDEMPTIONS", name, None, avatar_bytes)
    registered = bool(summary.get("registered"))
    status = ("Canjeando en TKA BOT" if registered
              else "No registrado en TKA BOT")
    d.text((176, 140), status, font=_chief_card_font(30, True),
           fill=(255, 176, 0) if registered else (255, 90, 60))
    boxes = (("CANJEADOS", summary.get("ok", 0)),
             ("FALLIDOS", summary.get("failed", 0)),
             ("TOTAL", summary.get("total", 0)))
    for i, (label, value) in enumerate(boxes):
        x = 42 + i * 378
        d.rounded_rectangle([x, 210, x + 356, 378], radius=28,
                            fill=(14, 11, 10, 222),
                            outline=(255, 122, 0, 170), width=3)
        d.text((x + 28, 232), label, font=_chief_card_font(24, True),
               fill=(255, 176, 0))
        d.text((x + 28, 276), _num(value),
               font=_chief_card_font(56, True), fill="white")
    d.text((56, 430), "ÚLTIMOS CÓDIGOS", font=_chief_card_font(26, True),
           fill=(255, 176, 0))
    recent = summary.get("recent") or []
    if not recent:
        d.text((56, 490),
               "Sin canjes registrados todavía en este bot"
               if registered else
               "Este jugador no está en el registro de canjes",
               font=_chief_card_font(30, True), fill=(255, 226, 196))
    y = 480
    for code, st, when in recent[:8]:
        ok = st in ("SUCCESS", "RECEIVED", "SAME TYPE EXCHANGE")
        d.text((56, y), _fit_text(d, _plain(code),
                                  _chief_card_font(30, True), 520),
               font=_chief_card_font(30, True), fill="white")
        d.text((620, y), "OK" if ok else _plain(st)[:22],
               font=_chief_card_font(30, True),
               fill=(120, 220, 120) if ok else (255, 90, 60))
        d.text((1144, y), when, font=_chief_card_font(26, True),
               fill=(255, 226, 196), anchor="ra")
        y += 52
    _tablas_footer(d, W, H, "Registro local de canjes de TKA BOT")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

def _state_top_lines(rows, limit=5):
    out = []
    for i, r in enumerate((rows or [])[:limit]):
        if not isinstance(r, dict):
            continue
        name = r.get("nick_name") or r.get("name") or "?"
        abbr = r.get("abbr")
        label = f"[{abbr}] {name}" if abbr and not str(name).startswith("[") else str(name)
        score = r.get("score", r.get("power"))
        out.append((i + 1, label, _power(score)))
    return out


ALLIANCES_PAGE_SIZE = 15


def _alliance_rows_merged(power_rows, kills_rows=None):
    """Filas de alianzas para la lista estilo Oracle: poder + kills.

    Solo datos gratis de los tableros alliance_power/alliance_kills;
    miembros solo si la fila los trae (nunca se inventan)."""
    kills = {}
    for r in kills_rows or []:
        if isinstance(r, dict) and r.get("abbr"):
            kills[str(r["abbr"])] = r.get("score", r.get("kills"))
    out = []
    for i, r in enumerate(power_rows or []):
        if not isinstance(r, dict) or not r.get("abbr"):
            continue
        out.append({
            "rank": r.get("rank") or i + 1,
            "abbr": str(r["abbr"]),
            "name": r.get("name") or "",
            "power": r.get("score", r.get("power")),
            "kills": kills.get(str(r["abbr"]), r.get("kills")),
            "members": r.get("members", r.get("count")),
        })
    return out


def _alliances_page_text(kid, rows, page=0):
    """Texto paginado State <kid> — Alliances como Oracle."""
    total_pages = max(1, (len(rows) + ALLIANCES_PAGE_SIZE - 1)
                      // ALLIANCES_PAGE_SIZE)
    page = min(max(0, page), total_pages - 1)
    chunk = rows[page * ALLIANCES_PAGE_SIZE:(page + 1) * ALLIANCES_PAGE_SIZE]
    lines = [f"**State {kid} — Alliances**"]
    for r in chunk:
        bits = [f"`#{int(r['rank']):03d}` **[{r['abbr']}] {r['name']}**",
                _power(r.get("power"))]
        if r.get("members") is not None:
            bits.append(f"{_num(r['members'])} members")
        if r.get("kills") is not None:
            bits.append(f"{_power(r['kills'])} kills")
        lines.append(" · ".join(bits))
    if not chunk:
        lines.append("Sin alianzas en el tablero gratis.")
    lines.append(f"Página {page + 1}/{total_pages} · Whiteout Stats gratis")
    return "\n".join(lines), page, total_pages


STATE_CARD_SAFE_MARGIN = 96


def render_state_card(state, alliance_rows=None, player_rows=None,
                      king=None) -> bytes | None:
    """State info estilo Oracle para CUALQUIER estado, naranja TKA.

    Datos gratis GET /states/{kid} + ranks: jugadores, activos,
    alianzas, poder, kills, edad, salud, tops. Sin eventos/SvS en
    vivo (Frosty pago): no se inventan.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    s = state if isinstance(state, dict) else {}
    kid = s.get("kid", "—")
    W, H = 1600, 900
    # Discord puede recortar visualmente los bordes de la vista previa:
    # todo el contenido vive dentro de una zona segura amplia.
    margin = STATE_CARD_SAFE_MARGIN
    content_w = W - margin * 2
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    # Escudo de estado dibujado con el número.
    d.rounded_rectangle([margin, 48, margin + 150, 198], radius=34,
                        fill=(52, 30, 10), outline=(255, 122, 0), width=5)
    d.text((margin + 75, 78), "STATE", font=_chief_card_font(24, True),
           fill=(255, 176, 0), anchor="ma")
    _ks = 54 if len(str(kid)) <= 3 else 42
    d.text((margin + 75, 116), str(kid), font=_chief_card_font(_ks, True),
           fill="white", anchor="ma")
    name = s.get("name") or f"State {kid}"
    title_x = margin + 182
    d.text((title_x, 56),
           _fit_text(d, str(name), _chief_card_font(58, True),
                     W - margin - title_x),
           font=_chief_card_font(58, True), fill="white")
    age = s.get("age_days")
    sub = f"State {kid}"
    if age is not None:
        sub += f"  •  {age} días"
    if s.get("opened_on"):
        sub += f"  •  desde {s['opened_on']}"
    if king and king.get("name"):
        sub += f"  •  Rey/Presidente: {king['name']}"
    d.text((title_x, 140),
           _fit_text(d, sub, _chief_card_font(28, True),
                     W - margin - title_x),
           font=_chief_card_font(28, True), fill=(255, 226, 196))
    d.line([(margin, 238), (W - margin, 238)],
           fill=(255, 122, 0, 140), width=3)
    stats = [
        ("PLAYERS", _num(s.get("player_count"))),
        ("ACTIVE 30D", _num(s.get("active_30d", s.get("active_players")))),
        ("ALLIANCES", _num(s.get("alliance_count"))),
        ("POWER", _power(s.get("power"))),
        ("KILLS", _power(s.get("kills"))),
        ("AVG POWER", _power(s.get("avg_power"))),
    ]
    stat_w = content_w // len(stats)
    for i, (label, value) in enumerate(stats):
        x = margin + i * stat_w
        d.text((x, 268),
               _fit_text(d, label, _chief_card_font(21, True), stat_w - 18),
               font=_chief_card_font(21, True), fill=(255, 176, 0))
        size = 46 if len(str(value)) <= 6 else 38
        d.text((x, 310), _fit_text(d, str(value),
               _chief_card_font(size, True), stat_w - 18),
               font=_chief_card_font(size, True), fill="white")
    health = s.get("health")
    extra = []
    if health is not None:
        extra.append(f"Salud: {health}")
    if s.get("power_rank") is not None:
        extra.append(f"Power rank global: #{s['power_rank']}")
    if s.get("activity_rank") is not None:
        extra.append(f"Actividad rank: #{s['activity_rank']}")
    if s.get("power_gain_7d") is not None:
        extra.append(f"Poder +7d: {_power(s['power_gain_7d'])}")
    if extra:
        d.text((margin, 408), _fit_text(d, "  •  ".join(extra),
               _chief_card_font(25, True), content_w),
               font=_chief_card_font(25, True), fill=(255, 176, 0))
    panel_gap = 32
    panel_w = (content_w - panel_gap) // 2
    for col, (title, rows) in enumerate(
            (("TOP ALLIANCES", alliance_rows), ("TOP PLAYERS", player_rows))):
        x = margin + col * (panel_w + panel_gap)
        d.rounded_rectangle([x, 462, x + panel_w, 790], radius=24,
                            fill=(12, 10, 10, 232),
                            outline=(255, 122, 0), width=3)
        d.text((x + 32, 484), title, font=_chief_card_font(26, True),
               fill=(255, 176, 0))
        lines = _state_top_lines(rows)
        if not lines:
            d.text((x + 32, 540), "Sin datos",
                   font=_chief_card_font(28, True), fill=(160, 140, 120))
        for j, (rank, label, score) in enumerate(lines):
            y = 532 + j * 50
            score_font = _chief_card_font(28, True)
            score_w = d.textlength(str(score), font=score_font)
            label_x = x + 96
            label_w = max(80, panel_w - 96 - 32 - score_w - 24)
            d.text((x + 32, y), f"#{rank}",
                   font=_chief_card_font(28, True), fill=(255, 122, 0))
            d.text((label_x, y),
                   _fit_text(d, label, _chief_card_font(28, True), label_w),
                   font=_chief_card_font(28, True), fill="white")
            d.text((x + panel_w - 32, y), score, font=score_font,
                   fill=(255, 226, 196), anchor="ra")
    # Pie dentro de la misma zona segura; el helper general usa 56 px y
    # quedaba pegado al marco inferior en la vista previa de Discord.
    d.text((margin, H - 72), "TKA BOT",
           font=_chief_card_font(23, True), fill=(255, 176, 0))
    footer = "Whiteout Stats gratis • cualquier estado • sin pago"
    d.text((W - margin, H - 72),
           _fit_text(d, footer, _chief_card_font(21, True), 760),
           font=_chief_card_font(21, True), fill=(255, 226, 196),
           anchor="ra")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()



# --- Batallas del castillo SvS: historial propio verificado ---------------
# Whiteout Stats gratis (/states/{kid}/svs/history) confirma rival/resultado,
# pero no publica tiempos de control por alianza. Por eso TKA guarda una
# semilla verificada (Oracle/WoS Guru revisados el 2027-01-01) y el parser
# acepta campos futuros castle_alliances/control_times si la API los agrega.
# Para registrar una batalla nueva basta añadir un dict con el mismo formato;
# nunca se inventan alianzas/tiempos que la fuente no haya mostrado.
SVS_CASTLE_SOURCE = ("Historial verificado TKA (Oracle/WoS Guru, "
                     "revisado 2027-01-01); Whiteout Stats gratis no "
                     "publica tiempos por alianza")
SVS_CASTLE_BATTLES = (
    {"id": "2026-12-05-2162", "date": "2026-12-05", "kid": 2087,
     "opponent": 2162, "result": "Perdimos el castillo",
     "left_label": "DERROTA", "right_label": "CONQUISTÓ",
     "alliances": (
         {"tag": "GJT", "name": "GJT", "kid": 2162, "seconds": 13603},
         {"tag": "TKA", "name": "TheKingsAssemble", "kid": 2087, "seconds": 798},
         {"tag": "HTR", "name": "HUNTERS", "kid": 2087, "seconds": 289},
     )},
    {"id": "2026-11-07-1978", "date": "2026-11-07", "kid": 2087,
     "opponent": 1978, "result": "2087 conquistó",
     "left_label": "CONQUISTÓ", "right_label": "PERDIÓ",
     "alliances": (
         {"tag": "HTR", "name": "HUNTERS", "kid": 2087, "seconds": 9670},
         {"tag": "TKA", "name": "TheKingsAssemble", "kid": 2087, "seconds": 1726},
         {"tag": "S1978", "name": "Mejor tiempo rival registrado", "kid": 1978, "seconds": 2280},
     )},
    {"id": "2026-10-10-2151", "date": "2026-10-10", "kid": 2087,
     "opponent": 2151, "result": "2087 conquistó",
     "left_label": "CONQUISTÓ", "right_label": "PERDIÓ",
     "alliances": (
         {"tag": "HTR", "name": "HUNTERS", "kid": 2087, "seconds": 13580},
         {"tag": "TKA", "name": "TheKingsAssemble", "kid": 2087, "seconds": 600},
         {"tag": "S2151", "name": "Mejor tiempo rival registrado", "kid": 2151, "seconds": 2038},
     )},
    {"id": "2026-09-12-2008", "date": "2026-09-12", "kid": 2087,
     "opponent": 2008, "result": "S2008 defendió · 2087 repelido",
     "left_label": "REPELIDO", "right_label": "DEFENDIÓ",
     "alliances": (
         {"tag": "OMG", "name": "2008", "kid": 2008, "seconds": 13587},
         {"tag": "TKA", "name": "TheKingsAssemble", "kid": 2087, "seconds": 1844},
         {"tag": "HTR", "name": "HUNTERS", "kid": 2087, "seconds": 1672},
         {"tag": "CAT", "name": "CatGang", "kid": 2008, "seconds": 889},
     )},
)

def _svs_seconds(value):
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    if len(parts) == 3 and all(x.isdigit() for x in parts):
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return 0

def _svs_hms(seconds):
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"

def _svs_castle_battles(kid, history=None):
    """Semilla verificada + campos futuros de la API, sin inventar datos."""
    battles = [dict(b) for b in SVS_CASTLE_BATTLES if b["kid"] == kid]
    seen = {b["id"] for b in battles}
    for row in ((history or {}).get("svs") or []):
        if not isinstance(row, dict):
            continue
        raw = row.get("castle_alliances") or row.get("control_times") or []
        opponent = row.get("opponent_kid") or row.get("opponent")
        date = str(row.get("date") or row.get("battle_date") or "")[:10]
        if not raw or not opponent or not date:
            continue
        alliances = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            seconds = _svs_seconds(item.get("seconds") or item.get("control_seconds") or item.get("hold_time") or item.get("time"))
            if seconds:
                alliances.append({
                    "tag": str(item.get("tag") or item.get("abbr") or "?")[:12],
                    "name": str(item.get("name") or item.get("tag") or "?"),
                    "kid": int(item.get("kid") or item.get("state") or kid),
                    "seconds": seconds})
        bid = f"{date}-{opponent}"
        if alliances and bid not in seen:
            battles.append({"id": bid, "date": date, "kid": kid,
                            "opponent": int(opponent),
                            "result": str(row.get("castle") or "Resultado registrado"),
                            "left_label": "CASTILLO", "right_label": "CASTILLO",
                            "alliances": tuple(alliances)})
            seen.add(bid)
    return sorted(battles, key=lambda b: b["date"], reverse=True)

def render_svs_castle_card(battle, perspective=None):
    """Tarjeta naranja/negro de batalla del castillo, estilo TKA propio."""
    try:
        from PIL import Image
    except Exception:
        return None
    kid = int(battle["kid"]); opponent = int(battle["opponent"])
    perspective = int(perspective or kid)
    left, right = (kid, opponent) if perspective == kid else (opponent, kid)
    rows = sorted(battle.get("alliances") or (), key=lambda r: -r["seconds"])
    def best(state):
        own = [r for r in rows if int(r["kid"]) == state]
        return max(own, key=lambda r: r["seconds"]) if own else {"tag": "—", "name": "Sin dato", "seconds": 0}
    lb, rb = best(left), best(right)
    winner = rows[0] if rows else {"tag": "—", "seconds": 0}
    W, H = 1600, 1080
    img = Image.new("RGB", (W, H), (5, 5, 8)); d = _arena_bg(img, W, H)
    d.text((56, 42), "TKA BOT  •  HISTORIAL VERIFICADO", font=_chief_card_font(27, True), fill=(255,176,0))
    d.text((56, 82), "BATALLA DEL CASTILLO SUNFIRE", font=_chief_card_font(43, True), fill=(255,122,0))
    d.text((56, 132), f"S{left}  vs  S{right}", font=_chief_card_font(76, True), fill="white")
    d.rounded_rectangle([1240, 92, 1544, 162], radius=35, outline=(255,122,0), width=4)
    d.text((1392, 112), "HISTORIAL", font=_chief_card_font(31, True), fill=(255,176,0), anchor="ma")
    months = ("ene","feb","mar","abr","may","jun","jul","ago","sep","oct","nov","dic")
    try:
        y,m,day = battle["date"].split("-"); date_text = f"{int(day)} {months[int(m)-1]} {y}"
    except Exception:
        date_text = battle["date"]
    d.text((56, 224), f"{date_text}  •  {battle['result']}", font=_chief_card_font(31, True), fill=(210,210,215))
    labels = {kid: battle.get("left_label","CASTILLO"), opponent: battle.get("right_label","CASTILLO")}
    for x, state, row in ((56,left,lb),(902,right,rb)):
        d.rounded_rectangle([x,286,x+642,486], radius=28, fill=(28,18,8,235), outline=(255,122,0), width=4)
        d.text((x+34,316), f"S{state}", font=_chief_card_font(44,True), fill=(255,176,0) if state==kid else "white")
        label = labels.get(state,"CASTILLO")
        tw = d.textlength(label, font=_chief_card_font(25,True)) + 42
        d.rounded_rectangle([x+212,312,x+212+tw,362], radius=25, fill=(255,122,0) if state==kid else (235,235,240))
        d.text((x+212+tw/2,323), label, font=_chief_card_font(25,True), fill=(15,10,5), anchor="ma")
        d.text((x+34,374), _svs_hms(row["seconds"]), font=_chief_card_font(72,True), fill="white")
        d.text((x+34,452), _fit_text(d, f"[{row['tag']}] mejor alianza · {row['name']}", _chief_card_font(25,True), 570), font=_chief_card_font(25,True), fill=(225,225,230))
    d.text((800,350), "VS", font=_chief_card_font(38,True), fill=(190,190,198), anchor="ma")
    d.text((800,402), "meta 2:30:00", font=_chief_card_font(25,True), fill=(190,190,198), anchor="ma")
    d.text((56,526), "CONTROL DEL CASTILLO", font=_chief_card_font(30,True), fill=(255,176,0))
    total = sum(r["seconds"] for r in rows) or 1
    colors = [(255,122,0),(255,190,70),(225,225,232),(120,120,132),(255,90,40),(190,150,90)]
    x = 56
    for i,row in enumerate(rows):
        width = max(54, int(1488 * row["seconds"] / total))
        if i == len(rows)-1: width = 1544-x
        d.rounded_rectangle([x,568,x+width,622], radius=18, fill=colors[i % len(colors)])
        if width > 92:
            d.text((x+width/2,580), row["tag"], font=_chief_card_font(27,True), fill=(15,10,5), anchor="ma")
        x += width
    over = winner["seconds"] - 9000
    note = (f"[{winner['tag']}] superó la meta por +{_svs_hms(over)}" if over > 0 else f"[{winner['tag']}] ganó por mayor tiempo acumulado")
    d.text((56,640), note, font=_chief_card_font(27,True), fill=(220,220,226))
    d.text((1544,640), f"{left}  vs  {right}", font=_chief_card_font(27,True), fill=(255,176,0), anchor="ra")
    d.text((56,692), f"TIEMPO DE CONTROL · {len(rows)} ALIANZAS", font=_chief_card_font(30,True), fill=(255,176,0))
    max_seconds = max((r["seconds"] for r in rows), default=1)
    for i,row in enumerate(rows[:5]):
        y = 738 + i*52
        d.rounded_rectangle([56,y,1544,y+42], radius=14, fill=(24,24,30,235))
        d.rectangle([56,y,66,y+42], fill=colors[i % len(colors)])
        d.text((84,y+6), row["tag"], font=_chief_card_font(27,True), fill=(255,122,0) if row["tag"]=="TKA" else "white")
        d.text((250,y+7), _fit_text(d,row["name"],_chief_card_font(25,True),330), font=_chief_card_font(25,True), fill=(215,215,220))
        d.rounded_rectangle([610,y+6,730,y+36], radius=15, fill=(55,55,64))
        d.text((670,y+9), f"S{row['kid']}", font=_chief_card_font(21,True), fill="white", anchor="ma")
        d.rounded_rectangle([770,y+15,1210,y+27], radius=6, fill=(55,55,64))
        d.rounded_rectangle([770,y+15,770+max(12,int(440*row["seconds"]/max_seconds)),y+27], radius=6, fill=colors[i % len(colors)])
        if i == 0:
            d.rounded_rectangle([1230,y+5,1365,y+37], radius=16, outline=(235,235,240), width=2)
            d.text((1297,y+9), "GANADOR", font=_chief_card_font(20,True), fill="white", anchor="ma")
        d.text((1520,y+5), _svs_hms(row["seconds"]), font=_chief_card_font(29,True), fill="white", anchor="ra")
    _tablas_footer(d,W,H,"Historial verificado TKA · tiempos de control, no puntos")
    import io; buf=io.BytesIO(); img.save(buf,format="PNG"); return buf.getvalue()

# --- Preparación SvS: historial verificado --------------------------------
SVS_PREP_SOURCE = ("Historial verificado TKA (WoS Oracle, revisado "
                   "2027-01-01; scores 30 dic 2026 13:19 UTC); "
                   "Whiteout Stats gratis no da prep en vivo completa")
SVS_PREP_SEASONS = (
    {"season":48,"kid":2087,"opponent":2412,"day":5,"days_total":5,
     "left":2273931940,"right":4405178816,"exact":True,
     "period":"28 dic 2026 00:00 → 2 ene 2027 10:00 UTC",
     "note":"S2087 va atrás por 2.13B; promedio día terminado 887.7M.",
     "days":(
       {"label":"I","left":1170000000,"right":2150000000,"left_text":"1.17B","right_text":"2.15B","status":"S2412 LED","margin":"+986.48M","period":"28 dic 00:00 → 29 dic 00:00 UTC"},
       {"label":"II","left":608740000,"right":1620000000,"left_text":"608.74M","right_text":"1.62B","status":"S2412 LED","margin":"+1.02B","period":"29 dic 00:00 → 30 dic 00:00 UTC"},
       {"label":"III","left":498530000,"right":627090000,"left_text":"498.53M","right_text":"627.09M","status":"PARTIAL READ","margin":"+128.56M","period":"30 dic 00:00 → 31 dic 00:00 UTC"},
       {"label":"IV","left":None,"right":None,"status":"NOT CAPTURED","period":"31 dic 00:00 → 1 ene 00:00 UTC"},
       {"label":"V","left":None,"right":None,"status":"LIVE","period":"1 ene 00:00 → 2 ene 10:00 UTC · 34h"},
     )},
    {"season":47,"kid":2087,"opponent":2162,"left":6250000000,"right":6340000000,"exact":False,"period":"Temporada 47 · total registrado","note":"Total aproximado verificado; desglose por día no capturado.","days":()},
    {"season":46,"kid":2087,"opponent":1978,"left":6130000000,"right":2370000000,"exact":False,"period":"Temporada 46 · total registrado","note":"Total aproximado verificado; desglose por día no capturado.","days":()},
    {"season":45,"kid":2087,"opponent":2151,"left":3400000000,"right":1310000000,"exact":False,"period":"Temporada 45 · total registrado","note":"Total aproximado verificado; desglose por día no capturado.","days":()},
)
def _svs_prep_seasons(kid):
    return [dict(x) for x in SVS_PREP_SEASONS if x["kid"]==kid]
def _prep_short(v):
    if v is None: return "—"
    return f"{v/1e9:.2f}B" if abs(v)>=1e9 else f"{v/1e6:.2f}M"
def render_svs_prep_card(season):
    try:
        from PIL import Image
    except Exception:
        return None
    kid,opp=int(season["kid"]),int(season["opponent"])
    left,right=int(season["left"]),int(season["right"]); total=left+right or 1
    lp=round(left*100/total); rp=100-lp; lead=abs(right-left)
    W,H=1600,1620; img=Image.new("RGB",(W,H),(5,5,8)); d=_arena_bg(img,W,H)
    d.text((56,42),f"SVS · SEASON {season['season']}",font=_chief_card_font(27,True),fill=(255,176,0))
    d.text((56,80),"Puntos de preparación",font=_chief_card_font(64,True),fill="white")
    daytxt=f"Day {season.get('day','—')} of {season.get('days_total','—')}" if season.get('day') else "Historial de temporada"
    d.text((56,156),daytxt,font=_chief_card_font(32,True),fill=(210,210,215))
    d.rounded_rectangle([1240,70,1544,140],radius=35,outline=(255,122,0),width=4)
    d.text((1392,90),"TKA BOT",font=_chief_card_font(31,True),fill=(255,176,0),anchor="ma")
    for x,state,val,align in ((56,kid,left,"la"),(1544,opp,right,"ra")):
        d.text((x,218),f"S{state}",font=_chief_card_font(42,True),fill=(255,176,0) if state==kid else "white",anchor=align)
        d.text((x,268),_prep_short(val),font=_chief_card_font(88,True),fill=(255,122,0) if state==kid else "white",anchor=align)
        exact=f"{val:,} points" if season.get("exact") else f"≈ {_prep_short(val)} points"
        d.text((x,370),exact,font=_chief_card_font(29,True),fill=(215,215,220),anchor=align)
    d.text((800,292),"VS",font=_chief_card_font(36,True),fill=(190,190,198),anchor="ma")
    leader=opp if right>left else kid
    d.rounded_rectangle([1120,414,1544,466],radius=26,fill=(255,122,0))
    d.text((1332,426),f"LEADING +{_prep_short(lead)}",font=_chief_card_font(27,True),fill=(15,10,5),anchor="ma")
    d.text((56,488),f"{lp}%",font=_chief_card_font(36,True),fill=(255,176,0))
    d.text((1544,488),f"{rp}%",font=_chief_card_font(36,True),fill="white",anchor="ra")
    bx,bw=220,1160; lw=int(bw*left/total)
    d.rounded_rectangle([bx,496,bx+bw,528],radius=16,fill=(225,225,232))
    d.rounded_rectangle([bx,496,bx+lw,528],radius=16,fill=(255,122,0))
    d.text((56,552),f"S{leader} lidera por {lead:,} puntos." if season.get("exact") else f"S{leader} lideró por ≈{_prep_short(lead)} puntos.",font=_chief_card_font(34,True),fill="white")
    d.text((56,600),f"Prep: {season.get('period','—')}",font=_chief_card_font(28,True),fill=(205,205,212))
    d.text((56,640),_fit_text(d,season.get("note",""),_chief_card_font(28,True),1488),font=_chief_card_font(28,True),fill=(255,226,196))
    d.line([(56,692),(1544,692)],fill=(255,122,0,140),width=3)
    d.text((56,716),"DAY BY DAY",font=_chief_card_font(29,True),fill=(255,176,0))
    d.text((1544,716),"Puntos de ese día · UTC",font=_chief_card_font(25,True),fill=(200,200,208),anchor="ra")
    days=list(season.get("days") or ())
    if not days:
        d.rounded_rectangle([56,770,1544,900],radius=24,fill=(24,24,30,235),outline=(255,122,0),width=3)
        d.text((800,812),"Desglose por día no capturado en la fuente verificada",font=_chief_card_font(34,True),fill="white",anchor="ma")
        d.text((800,862),"No se inventan días ni top personal/alianza.",font=_chief_card_font(28,True),fill=(255,226,196),anchor="ma")
    for i,row in enumerate(days):
        y=766+i*104
        d.rounded_rectangle([56,y,150,y+72],radius=18,fill=(255,122,0) if row.get("status")=="LIVE" else (42,42,52),outline=(255,176,0),width=3)
        d.text((103,y+18),row["label"],font=_chief_card_font(32,True),fill=(15,10,5) if row.get("status")=="LIVE" else "white",anchor="ma")
        if row.get("left") is None:
            d.text((190,y+8),"—",font=_chief_card_font(36,True),fill="white")
        else:
            d.text((190,y+2),row.get("left_text") or _prep_short(row["left"]),font=_chief_card_font(36,True),fill=(255,176,0))
            d.text((1110,y+2),row.get("right_text") or _prep_short(row["right"]),font=_chief_card_font(36,True),fill="white",anchor="ra")
            bx2,bw2=190,920; lw2=int(bw2*row["left"]/(row["left"]+row["right"]))
            d.rounded_rectangle([bx2,y+52,bx2+bw2,y+68],radius=8,fill=(225,225,232))
            d.rounded_rectangle([bx2,y+52,bx2+lw2,y+68],radius=8,fill=(255,122,0))
        status=str(row.get("status") or "")
        d.rounded_rectangle([1160,y+4,1544,y+52],radius=24,outline=(255,176,0),width=3)
        d.text((1352,y+14),status,font=_chief_card_font(23,True),fill=(255,226,196),anchor="ma")
        d.text((190,y+76),row.get("period",""),font=_chief_card_font(22,True),fill=(180,180,188))
        if row.get("margin"): d.text((1110,y+76),row["margin"],font=_chief_card_font(22,True),fill=(255,176,0),anchor="ra")
    my=1360
    d.line([(56,my-24),(1544,my-24)],fill=(255,122,0,140),width=3)
    d.text((56,my),"MOMENTUM",font=_chief_card_font(28,True),fill=(255,176,0))
    d.text((1544,my),"Barras: margen del día · Línea: ventaja acumulada",font=_chief_card_font(24,True),fill=(200,200,208),anchor="ra")
    pts=[]; cum=0
    for i,row in enumerate(days):
        x=250+i*300
        if row.get("left") is not None:
            margin=row["right"]-row["left"]; cum+=margin
            h=max(18,min(70,int(abs(margin)/12000000)))
            d.rounded_rectangle([x-70,my+126-h,x+70,my+126],radius=12,fill=(255,122,0))
            pts.append((x,my+126-min(72,int(cum/30000000))))
        d.text((x,my+138),row["label"],font=_chief_card_font(25,True),fill=(200,200,208),anchor="ma")
    if len(pts)>1: d.line(pts,fill="white",width=4)
    for x,y in pts: d.ellipse([x-8,y-8,x+8,y+8],fill="white")
    if not days: d.text((800,my+54),"Sin momentum: no hay desglose diario capturado",font=_chief_card_font(28,True),fill=(200,200,208),anchor="ma")
    _tablas_footer(d,W,H,"Historial verificado TKA · no es prep en vivo")
    import io; buf=io.BytesIO(); img.save(buf,format="PNG"); return buf.getvalue()


STATE_MENU_PAGES = (
    ("overview", "Overview", "Resumen del estado"),
    ("svs", "State vs State", "Historial SvS/rey gratis"),
    ("prep", "Preparación SvS", "Puntos prep verificados por temporada"),
    ("boards", "Boards", "Tableros gratis del estado"),
    ("alliances", "Alliances", "Top alianzas poder/kills"),
    ("furnace", "Furnace", "Top horno del estado"),
    ("furnace_history", "Furnace history", "Historial SvS/rey gratis"),
    ("activity", "Activity", "Actividad 7/14/30 días"),
    ("events", "Eventos", "Event Scores gratis por estado"),
    ("government", "Gobierno", "Presidente, ministros y castigos reales"),
    ("transfers", "Transfers", "Entraron/salieron reales, meses y grupo"),
    ("facilities", "Instalaciones", "Filtros: vulnerables, nivel, dueño y timers"),
    ("history", "Historial", "Snapshots propios de estado de TKA"),
)

def render_state_page_card(kid, title, sections, note="Whiteout Stats gratis"):
    """Página genérica naranja TKA para el menú de estado estilo Oracle.
    sections: [(titulo, [(rank,label,score),...] o [texto,...])]"""
    try:
        from PIL import Image
    except Exception:
        return None
    W,H=1600,1000
    img=Image.new("RGB",(W,H),(5,5,8)); d=_arena_bg(img,W,H)
    d.text((56,44),"STATE "+str(kid),font=_chief_card_font(30,True),fill=(255,176,0))
    d.text((56,84),title,font=_chief_card_font(62,True),fill="white")
    d.line([(56,176),(W-56,176)],fill=(255,122,0,140),width=3)
    secs=[x for x in (sections or [])][:4]
    cols=2 if len(secs)>1 else 1
    cw=720 if cols==2 else 1488
    for idx,(sec_title,rows) in enumerate(secs):
        x=56+(idx%cols)*(cw+48); y=210+(idx//cols)*360
        d.rounded_rectangle([x,y,x+cw,y+330],radius=24,fill=(12,10,10,232),outline=(255,122,0),width=3)
        d.text((x+28,y+22),str(sec_title).upper()[:42],font=_chief_card_font(27,True),fill=(255,176,0))
        if not rows:
            d.text((x+28,y+84),"Sin datos gratis",font=_chief_card_font(30,True),fill=(160,140,120))
        for j,row in enumerate(list(rows)[:5]):
            yy=y+76+j*50
            if isinstance(row,(tuple,list)) and len(row)>=3:
                rank,label,score=row[:3]
                d.text((x+28,yy),f"#{rank}",font=_chief_card_font(29,True),fill=(255,122,0))
                d.text((x+104,yy),_fit_text(d,str(label),_chief_card_font(29,True),cw-300),font=_chief_card_font(29,True),fill="white")
                d.text((x+cw-28,yy),str(score),font=_chief_card_font(29,True),fill=(255,226,196),anchor="ra")
            else:
                d.text((x+28,yy),_fit_text(d,str(row),_chief_card_font(29,True),cw-56),font=_chief_card_font(29,True),fill="white")
    _tablas_footer(d,W,H,note)
    import io; buf=io.BytesIO(); img.save(buf,format="PNG"); return buf.getvalue()


def render_state_map_card(kid, facilities) -> bytes | None:
    """State map propio: instalaciones gratis con coordenadas.

    La API no da imagen del mapa ni posiciones de todos los
    jugadores; se dibuja la cuadrícula 0-1199 con las 74
    instalaciones (dueño/nivel/estado). Nada inventado.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    facs = [f for f in (facilities or []) if isinstance(f, dict)
            and f.get("x") is not None and f.get("y") is not None]
    W, H = 1400, 1080
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    d.text((56, 44), "STATE MAP", font=_chief_card_font(30, True),
           fill=(255, 176, 0))
    d.text((56, 84), f"State {kid}", font=_chief_card_font(64, True),
           fill="white")
    vuln = sum(1 for f in facs if f.get("is_vulnerable")
               or f.get("state") == "vulnerable")
    d.text((W - 56, 60), f"{len(facs)} instalaciones",
           font=_chief_card_font(34, True), fill="white", anchor="ra")
    d.text((W - 56, 108), f"{vuln} vulnerables",
           font=_chief_card_font(30, True),
           fill=(255, 90, 60) if vuln else (120, 220, 120), anchor="ra")
    mx, my, ms = 56, 180, 800
    d.rounded_rectangle([mx, my, mx + ms, my + ms], radius=18,
                        fill=(18, 22, 26), outline=(255, 122, 0), width=4)
    for i in range(1, 6):
        p = mx + ms * i // 6
        d.line([(p, my), (p, my + ms)], fill=(70, 60, 50), width=2)
        p = my + ms * i // 6
        d.line([(mx, p), (mx + ms, p)], fill=(70, 60, 50), width=2)
    # Centro (castillo) marcado, sin inventar dueño.
    cx, cy = mx + ms // 2, my + ms // 2
    d.ellipse([cx - 16, cy - 16, cx + 16, cy + 16],
              fill=(255, 210, 0), outline="white", width=3)
    for f in sorted(facs, key=lambda z: _int0(z.get("level"))):
        try:
            fx = mx + int(f["x"]) * ms // 1199
            fy = my + ms - int(f["y"]) * ms // 1199
        except (TypeError, ValueError):
            continue
        level = _int0(f.get("level")) or 1
        r = 7 + level * 4
        if f.get("is_vulnerable") or f.get("state") == "vulnerable":
            color = (255, 60, 50)
        elif f.get("state") == "capturing":
            color = (255, 210, 0)
        elif f.get("owner"):
            color = (255, 122, 0)
        else:
            color = (150, 150, 150)
        d.ellipse([fx - r, fy - r, fx + r, fy + r], fill=color,
                  outline="white", width=2)
        if level >= 4:
            owner = f.get("owner") or {}
            abbr = owner.get("abbr") if isinstance(owner, dict) else None
            if abbr:
                d.text((fx + r + 4, fy - 14), str(abbr)[:6],
                       font=_chief_card_font(22, True), fill="white")
    lx = 900
    d.text((lx, 196), "LEYENDA", font=_chief_card_font(28, True),
           fill=(255, 176, 0))
    legend = [((255, 122, 0), "Con dueño"), ((255, 60, 50), "Vulnerable"),
              ((255, 210, 0), "Capturando / centro"),
              ((150, 150, 150), "Sin dueño")]
    for i, (color, label) in enumerate(legend):
        y = 248 + i * 52
        d.ellipse([lx, y, lx + 26, y + 26], fill=color, outline="white", width=2)
        d.text((lx + 42, y - 2), label, font=_chief_card_font(27, True),
               fill="white")
    d.text((lx, 480), "Tamaño = nivel", font=_chief_card_font(26, True),
           fill=(255, 226, 196))
    d.text((lx, 530), "Etiqueta = dueño\n(instalaciones Nv.4)",
           font=_chief_card_font(26, True), fill=(255, 226, 196))
    owners = {}
    for f in facs:
        owner = f.get("owner") or {}
        abbr = owner.get("abbr") if isinstance(owner, dict) else None
        if abbr:
            owners[abbr] = owners.get(abbr, 0) + 1
    top_owners = sorted(owners.items(), key=lambda kv: -kv[1])[:6]
    if top_owners:
        d.text((lx, 640), "DUEÑOS", font=_chief_card_font(28, True),
               fill=(255, 176, 0))
        for i, (abbr, count) in enumerate(top_owners):
            d.text((lx, 688 + i * 46), f"[{abbr}]  {count}",
                   font=_chief_card_font(29, True), fill="white")
    _tablas_footer(d, W, H, "Instalaciones gratis • no es imagen del juego")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


ALLIANCE_MENU_PAGES = (
    ("overview", "Overview"), ("members", "Members"),
    ("boards", "Boards"), ("activity", "Activity"),
    ("joined", "Joined"), ("furnace", "Furnace"),
    ("hive", "Hive map"), ("events", "Eventos"),
    ("composition", "Composición"), ("audit", "Auditoría"),
    ("history", "Historial"),
)
HIVE_PAGE_SIZE = 10
HIVE_FETCH_LIMIT = 25

EVENT_NAMES = {
    "officer_project": "Officer Project",
    "armament_competition": "Armament Competition",
    "brothers_in_arms": "Brothers in Arms",
    "king_of_icefield": "King of Icefield",
}

def _event_rows(data):
    if isinstance(data, dict):
        for k in ("events", "event_scores", "results", "items", "rows"):
            if isinstance(data.get(k), list):
                return [r for r in data[k] if isinstance(r, dict)]
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

def _event_label(row):
    slug = row.get("slug") or row.get("event") or ""
    return str(row.get("title") or row.get("name") or EVENT_NAMES.get(slug, slug) or "Evento")

def _event_board_rows(data, board="overall"):
    boards = data.get("boards") if isinstance(data, dict) else None
    if isinstance(boards, list):
        chosen = next((b for b in boards if isinstance(b, dict) and b.get("key") == board), None) or (boards[0] if boards else {})
        return [r for r in (chosen.get("rows") or []) if isinstance(r, dict)], chosen
    if isinstance(boards, dict):
        chosen = boards.get(board) or next(iter(boards.values()), {})
        rows = chosen.get("rows") if isinstance(chosen, dict) else chosen
        return [r for r in (rows or []) if isinstance(r, dict)], chosen if isinstance(chosen, dict) else {}
    return _event_rows(data), {}

def _event_player_line(row):
    cur = row.get("current") if isinstance(row.get("current"), dict) else {}
    name = cur.get("nick_name") or row.get("nick_name") or row.get("name") or "?"
    tag = cur.get("alliance_abbr") or row.get("alliance_abbr")
    return f"[{tag}] {name}" if tag else str(name)

def _appointment_rows(data):
    if not isinstance(data, dict): return []
    rows=[]
    if isinstance(data.get("president"), dict): rows.append(("Presidente", data["president"]))
    for key,label in (("ministers","Ministro"),("punishments","Castigo")):
        for seat in data.get(key) or []:
            if isinstance(seat, dict): rows.append((label, seat))
    return rows

def _transfer_rows(data, direction):
    rows = data.get(direction) if isinstance(data, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict)]

def _state_no_troop_power(state):
    try: return max(0, int(state.get("power") or 0)-int(state.get("troop_power") or 0))
    except (TypeError,ValueError): return None

def _facility_filter(rows, mode="vulnerables"):
    rows=[r for r in (rows or []) if isinstance(r,dict)]
    if mode=="vulnerables": return [r for r in rows if r.get("is_vulnerable") or r.get("state")=="vulnerable"]
    if mode=="nivel": return sorted(rows,key=lambda r:_int0(r.get("level")),reverse=True)
    if mode=="dueno": return sorted(rows,key=lambda r:str(((r.get("owner") or {}).get("abbr") if isinstance(r.get("owner"),dict) else "") or "ZZZ"))
    if mode=="timers": return sorted(rows,key=lambda r:_int0(r.get("vulnerable_until") or r.get("protected_until") or r.get("ends_at") or r.get("timer")) or 10**18)
    return rows

# --- Segunda tanda gratis Whiteout Stats (31 dic 2026) -------------------
WHITEOUT_WEB = "https://whiteoutstats.com/"
WHITEOUT_COMPARE_WEB = "https://whiteoutstats.com/compare/players"

def _merged_notice(data, requested=None):
    """Aviso de estado fusionado desde merged_from, sin inventar destino."""
    if not isinstance(data, dict):
        return ""
    merged = data.get("merged_from")
    if merged is None and isinstance(data.get("state"), dict):
        merged = data["state"].get("merged_from")
    if merged is None:
        return ""
    dest = data.get("kid")
    if dest is None and isinstance(data.get("state"), dict):
        dest = data["state"].get("kid")
    if dest is None:
        dest = requested
    return (f"⚠️ S{merged} está fusionado en S{dest}; muestro S{dest}, "
            "no un estado separado.")

def _burn_text(player, now=None):
    dt = _parse_ts((player or {}).get("burn_endtime"))
    if dt is None:
        return ""
    now = now or datetime.now(timezone.utc)
    if dt <= now:
        return ""
    return f"🔥 Ciudad quemándose hasta <t:{int(dt.timestamp())}:F> (<t:{int(dt.timestamp())}:R>)"

def _state_office_text(player, appointments=None):
    """Cargo estatal exacto si appointments lo confirma; si no, número."""
    if not isinstance(player, dict):
        return ""
    office = player.get("office")
    fid = player.get("chief_id") or player.get("fid")
    uid = player.get("uid")
    for _kind, seat in _appointment_rows(appointments or {}):
        holder = seat.get("player") if isinstance(seat.get("player"), dict) else {}
        if holder and ((fid and str(holder.get("chief_id")) == str(fid)) or
                       (uid and str(holder.get("uid")) == str(uid)) or
                       (office is not None and str(seat.get("office_id")) == str(office))):
            return str(seat.get("title") or "")
    if office in (None, "", 0, "0"):
        return ""
    return f"Cargo estatal #{office} (título exacto al abrir Gobierno)"

def _player_fine_lines(player, appointments=None):
    lines = []
    if isinstance(player, dict) and player.get("language"):
        lines.append(f"🌐 Idioma del jugador: {player['language']}")
    burn = _burn_text(player)
    if burn:
        lines.append(burn)
    office = _state_office_text(player, appointments)
    if office:
        lines.append(f"👑 {office}")
    return lines

def _exclusive_ratio_lines(player):
    lines = []
    heroes = player.get("heroes") if isinstance(player, dict) else None
    if isinstance(heroes, dict):
        heroes = heroes.get("heroes") or heroes.get("arena") or []
    for hero in heroes or []:
        if not isinstance(hero, dict):
            continue
        gear = hero.get("exclusive_gear") or hero.get("exclusive_weapon")
        if not isinstance(gear, dict):
            continue
        ratios = []
        for key, label in (("atk_ratio", "ATK"), ("hp_ratio", "HP"),
                           ("def_ratio", "DEF"), ("power_ratio", "Poder")):
            if gear.get(key) is not None:
                ratios.append(f"{label} {gear[key]}")
        if ratios:
            lines.append(f"{hero.get('name') or 'Héroe'} · "
                         f"{gear.get('name') or 'arma exclusiva'}: " +
                         " · ".join(ratios))
    return lines

def _stat_value(item):
    if isinstance(item, dict):
        return item.get("value")
    return item if isinstance(item, (int, float)) else None

def _alliance_stats_members(data):
    if not isinstance(data, dict):
        return []
    rows = data.get("members") or data.get("players") or []
    return [r for r in rows if isinstance(r, dict)]

def _alliance_stats_summary(data):
    """Resumen composición alianza desde /alliances/.../stats."""
    members = _alliance_stats_members(data)
    totals, counts, top = {}, {}, {}
    for member in members:
        stats = member.get("stats") if isinstance(member.get("stats"), dict) else member
        name = member.get("nick_name") or member.get("name") or "?"
        for key, _label in _POWER_STATS:
            value = _stat_value(stats.get(key)) if isinstance(stats, dict) else None
            if value is None:
                continue
            value = _int0(value)
            totals[key] = totals.get(key, 0) + value
            counts[key] = counts.get(key, 0) + 1
            if key not in top or value > top[key][1]:
                top[key] = (name, value)
    return {"members": members, "totals": totals, "counts": counts, "top": top}

def _alliance_weakness_lines(summary):
    totals = summary.get("totals") or {}
    base = totals.get("troop_power") or 0
    lines = []
    if base:
        for key, label in (("hero_total_power", "héroes total"),
                           ("chief_gear_power", "chief gear"),
                           ("chief_charm_power", "charms"),
                           ("research_power", "investigación")):
            value = totals.get(key)
            if value is not None and value < base * 0.25:
                lines.append(f"{label} bajo frente a tropas ({_power(value)} vs {_power(base)})")
    return lines or ["Sin debilidad obvia con la regla simple TKA (<25% de tropas)."]

def _members_full_summary(data):
    members = []
    if isinstance(data, dict):
        members = data.get("members_full") or data.get("members") or []
    members = [m for m in members if isinstance(m, dict)]
    furnaces, troops, ranks, shields = {}, {}, {}, {"on": 0, "off": 0, "unknown": 0}
    no_gear = no_troops = located = 0
    for member in members:
        player = member.get("player") if isinstance(member.get("player"), dict) else member
        furnace = _furnace(_member_field(member, "furnace_level", "furnace"))
        furnaces[furnace] = furnaces.get(furnace, 0) + 1
        rank = _member_field(member, "alliance_rank", "rank", "role")
        if rank is not None:
            label = f"R{rank}" if str(rank).isdigit() else str(rank)
            ranks[label] = ranks.get(label, 0) + 1
        shields[_shield_state(player)[0]] += 1
        if _member_field(member, "x") is not None and _member_field(member, "y") is not None:
            located += 1
        hero_rows = player.get("heroes") if isinstance(player, dict) else None
        if isinstance(hero_rows, dict):
            hero_rows = hero_rows.get("heroes") or hero_rows.get("arena") or []
        if not hero_rows:
            no_gear += 1
        troop_rows = player.get("troops") if isinstance(player, dict) else None
        if isinstance(troop_rows, dict):
            troop_rows = troop_rows.get("troops") or []
        if not troop_rows:
            no_troops += 1
        for troop in troop_rows or []:
            if isinstance(troop, dict) and troop.get("tier") is not None:
                label = f"{troop.get('type') or 'tropa'} T{troop['tier']}"
                troops[label] = troops.get(label, 0) + 1
    return {"members": members, "furnaces": furnaces, "troops": troops,
            "ranks": ranks, "shields": shields, "located": located,
            "no_gear": no_gear, "no_troops": no_troops}

def _whiteout_history_record(kind, key, payload, min_gap=6 * 3600):
    """Snapshot propio TKA; la API no guarda historial de composición."""
    try:
        with closing(_secrets_db()) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS tka_whiteout_history "
                "(kind TEXT, key TEXT, ts REAL, json TEXT, "
                "PRIMARY KEY(kind, key, ts))")
            last = conn.execute(
                "SELECT MAX(ts) FROM tka_whiteout_history WHERE kind=? AND key=?",
                (str(kind), str(key))).fetchone()[0]
            if last and time.time() - float(last) < min_gap:
                row = conn.execute(
                    "SELECT json FROM tka_whiteout_history "
                    "WHERE kind=? AND key=? AND ts=?",
                    (str(kind), str(key), float(last))).fetchone()
                try:
                    merged = json.loads(row[0] or "{}") if row else {}
                except (TypeError, ValueError):
                    merged = {}
                if isinstance(merged, dict):
                    merged.update(payload or {})
                    conn.execute(
                        "UPDATE tka_whiteout_history SET json=? "
                        "WHERE kind=? AND key=? AND ts=?",
                        (json.dumps(merged, ensure_ascii=False, default=str),
                         str(kind), str(key), float(last)))
                conn.commit(); return False
            conn.execute(
                "INSERT OR REPLACE INTO tka_whiteout_history VALUES (?,?,?,?)",
                (str(kind), str(key), time.time(),
                 json.dumps(payload or {}, ensure_ascii=False, default=str)))
            conn.commit(); return True
    except (sqlite3.Error, TypeError, ValueError):
        return False

def _whiteout_history_rows(kind, key, limit=12):
    try:
        with closing(_secrets_db()) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS tka_whiteout_history "
                "(kind TEXT, key TEXT, ts REAL, json TEXT, "
                "PRIMARY KEY(kind, key, ts))")
            rows = conn.execute(
                "SELECT ts,json FROM tka_whiteout_history "
                "WHERE kind=? AND key=? ORDER BY ts DESC LIMIT ?",
                (str(kind), str(key), int(limit))).fetchall()
            conn.commit()
        out = []
        for ts, raw in reversed(rows):
            try:
                payload = json.loads(raw or "{}")
            except (TypeError, ValueError):
                payload = {}
            out.append((float(ts), payload if isinstance(payload, dict) else {}))
        return out
    except sqlite3.Error:
        return []

def _state_history_payload(state):
    state = state if isinstance(state, dict) else {}
    return {k: state.get(k) for k in (
        "kid", "power", "kills", "player_count", "alliance_count",
        "active_7d", "active_14d", "active_30d", "health",
        "power_gain_7d", "tc_pushers_7d") if state.get(k) is not None} | {
        "no_troop_power": _state_no_troop_power(state)}

def _alliance_history_payload(info, roster=None, summary=None):
    info = info if isinstance(info, dict) else {}
    payload = {k: info.get(k) for k in (
        "aid", "abbr", "name", "kid", "power", "kills", "count",
        "power_rank") if info.get(k) is not None}
    if roster is not None:
        payload["roster_scanned"] = len(roster or [])
    if summary:
        payload["composition"] = summary.get("totals") or {}
        payload["composition_members"] = len(summary.get("members") or [])
    return payload


def _hive_summary(rows):
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    return {
        "total": len(rows),
        "open": sum(1 for r in rows if r.get("shield") == "off"),
        "shielded": sum(1 for r in rows if r.get("shield") == "on"),
        "unknown": sum(1 for r in rows if r.get("shield") not in ("on", "off")),
        "located": sum(1 for r in rows
                       if r.get("x") is not None and r.get("y") is not None),
    }


def _hive_list_text(kid, tag, name, rows, page=0, structures=None):
    """Lista hive estilo Oracle: OPEN/SHIELDED/UNKNOWN + coords.

    UNKNOWN = no escaneado, nunca se presenta como sin escudo.
    """
    rows = list(rows or [])
    total_pages = max(1, (len(rows) + HIVE_PAGE_SIZE - 1) // HIVE_PAGE_SIZE)
    page = min(max(0, page), total_pages - 1)
    c = _hive_summary(rows)
    lines = [
        f"**[{tag}] {name} hive** · State {kid}",
        f"**{c['open']}** open · **{c['shielded']}** shielded · "
        f"**{c['unknown']}** unknown · {c['located']} con coordenadas "
        f"de {c['total']} consultados (top {HIVE_FETCH_LIMIT} por poder, "
        "para cuidar la cuota gratis)",
    ]
    if structures:
        lines.append("Structures (instalaciones del estado con esta "
                     f"alianza como dueña): {structures}")
    lines.append(f"Members {page * HIVE_PAGE_SIZE + 1}–"
                 f"{min(len(rows), (page + 1) * HIVE_PAGE_SIZE)} "
                 f"of {len(rows)} · página {page + 1}/{total_pages}")
    icons = {"off": "🔴 OPEN", "on": "🛡️ SHIELDED"}
    for r in rows[page * HIVE_PAGE_SIZE:(page + 1) * HIVE_PAGE_SIZE]:
        coord = (f"({r['x']},{r['y']})"
                 if r.get("x") is not None and r.get("y") is not None
                 else "sin coordenadas")
        lab = (f" · Labyrinth {_num(r['labyrinth'])}"
               if r.get("labyrinth") is not None else "")
        seen = (f" · seen <t:{int(r['seen_ts'])}:R>"
                if r.get("seen_ts") else " · seen: hora no publicada")
        lines.append(
            f"{icons.get(r.get('shield'), '⚪ UNKNOWN')} · "
            f"**{r.get('name') or '?'}** {_furnace(r.get('furnace'))} · "
            f"{_power(r.get('power'))} · {coord}{lab}{seen}")
    lines.append("UNKNOWN = ciudad no escaneada, no significa sin escudo. "
                 "Último escaneo gratis, no en vivo.")
    return "\n".join(lines)[:1950], page, total_pages


def render_hive_map_card(kid, tag, name, rows) -> bytes | None:
    """Hive map propio estilo Oracle: casitas por coordenadas reales.

    Solo se dibujan miembros con x/y del último escaneo gratis.
    Rojo=open confirmado, azul=shielded, gris=unknown (no escaneado).
    Sin coordenadas no se inventa posición: quedan fuera y se cuentan.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    located = [r for r in rows
               if isinstance(r.get("x"), (int, float))
               and isinstance(r.get("y"), (int, float))]
    c = _hive_summary(rows)
    W, H = 1400, 1120
    img = Image.new("RGB", (W, H), (5, 5, 8))
    d = _arena_bg(img, W, H)
    d.text((56, 40), "HIVE MAP", font=_chief_card_font(28, True),
           fill=(255, 176, 0))
    d.text((56, 78), _fit_text(d, f"[{tag}] {name}",
           _chief_card_font(56, True), 900),
           font=_chief_card_font(56, True), fill="white")
    d.text((W - 56, 52), f"State {kid}", font=_chief_card_font(34, True),
           fill="white", anchor="ra")
    d.text((W - 56, 98),
           f"{c['open']} open · {c['shielded']} shielded · "
           f"{c['unknown']} unknown",
           font=_chief_card_font(27, True), fill=(255, 226, 196),
           anchor="ra")
    mx, my, ms = 56, 170, 820
    d.rounded_rectangle([mx, my, mx + ms, my + ms], radius=18,
                        fill=(24, 58, 34), outline=(255, 122, 0), width=4)
    for i in range(1, 8):
        p = mx + ms * i // 8
        d.line([(p, my), (p, my + ms)], fill=(38, 84, 48), width=2)
        p = my + ms * i // 8
        d.line([(mx, p), (mx + ms, p)], fill=(38, 84, 48), width=2)
    if located:
        xs = [float(r["x"]) for r in located]
        ys = [float(r["y"]) for r in located]
        # Marco de la colmena con margen; un solo punto no rompe escala.
        pad_x = max(8.0, (max(xs) - min(xs)) * 0.18)
        pad_y = max(8.0, (max(ys) - min(ys)) * 0.18)
        x0, x1 = min(xs) - pad_x, max(xs) + pad_x
        y0, y1 = min(ys) - pad_y, max(ys) + pad_y
        anchor_x = sorted(xs)[len(xs) // 2]
        anchor_y = sorted(ys)[len(ys) // 2]
        d.text((mx + 18, my + 14),
               f"Watch anchor ({int(anchor_x)},{int(anchor_y)}) · "
               f"{len(located)} en el marco · "
               f"{len(rows) - len(located)} sin coordenadas",
               font=_chief_card_font(24, True), fill=(220, 245, 220))
        for r in located:
            px = mx + (float(r["x"]) - x0) / max(1.0, x1 - x0) * ms
            py = my + ms - (float(r["y"]) - y0) / max(1.0, y1 - y0) * ms
            color = ((255, 70, 55) if r.get("shield") == "off" else
                     (70, 170, 255) if r.get("shield") == "on" else
                     (185, 190, 195))
            # Casita: tejado + cuerpo, como las ciudades de Oracle.
            d.polygon([(px - 13, py), (px, py - 15), (px + 13, py)],
                      fill=color, outline="white")
            d.rectangle([px - 10, py, px + 10, py + 14],
                        fill=(245, 225, 190), outline=color, width=2)
            d.rectangle([px - 3, py + 5, px + 3, py + 14], fill=color)
    else:
        d.text((mx + ms // 2, my + ms // 2 - 30),
               "Sin coordenadas escaneadas",
               font=_chief_card_font(42, True), fill="white", anchor="ma")
        d.text((mx + ms // 2, my + ms // 2 + 30),
               "No se inventan posiciones",
               font=_chief_card_font(30, True), fill=(220, 245, 220),
               anchor="ma")
    lx = 930
    d.text((lx, 190), "LEYENDA", font=_chief_card_font(28, True),
           fill=(255, 176, 0))
    for i, (color, label) in enumerate((
            ((255, 70, 55), "Open confirmado"),
            ((70, 170, 255), "Shielded"),
            ((185, 190, 195), "Unknown / no escaneado"))):
        y = 240 + i * 58
        d.polygon([(lx, y + 14), (lx + 14, y), (lx + 28, y + 14)],
                  fill=color, outline="white")
        d.rectangle([lx + 4, y + 14, lx + 24, y + 28],
                    fill=(245, 225, 190), outline=color, width=2)
        d.text((lx + 42, y), label, font=_chief_card_font(25, True),
               fill="white")
    notes = [
        f"Consultados: {c['total']}",
        f"Con coordenadas: {c['located']}",
        f"Sin coordenadas: {c['total'] - c['located']}",
        "",
        "Top por poder para",
        "cuidar cuota gratis.",
        "",
        "Unknown no es",
        "sin escudo.",
        "",
        "Último escaneo,",
        "no en vivo.",
    ]
    for i, line in enumerate(notes):
        d.text((lx, 450 + i * 42), line,
               font=_chief_card_font(27, True), fill=(255, 226, 196))
    _tablas_footer(d, W, H, "Hive map TKA • coordenadas gratis • sin pago")
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()



def _comparar_tile(img, draw, x: int, y: int, size: int, piece: dict | None,
                   lang: str = "es") -> None:
    """Una casilla pequeña de equipo de gobernador para /comparar (como
    en render_chief_gear_card, pero de 210 px): icono del tier, borde
    del color del tier, estrellas y etiqueta C. Sin pieza: casilla gris
    con "Sin datos", nunca con un tier inventado."""
    if piece is None:
        draw.rounded_rectangle([x, y, x + size - 1, y + size - 1],
                               radius=22, fill=(160, 170, 185),
                               outline=(120, 130, 145), width=4)
        draw.text((x + size // 2, y + size // 2 - 16),
                  _t(lang, "equipo_no_piece"),
                  font=_chief_card_font(28, True), fill=(70, 80, 95),
                  anchor="ma")
        return
    tier_key = _chief_tier_key(piece.get("tier"))
    colour = _chief_tier_color(tier_key)
    icon_path = _chief_icon_path(piece.get("slot"), tier_key)
    if icon_path:
        try:
            from PIL import Image, ImageDraw
            icon = Image.open(icon_path).convert("RGBA")
            icon = icon.resize((size, size), Image.LANCZOS)
            mask = Image.new("L", (size, size), 0)
            md = ImageDraw.Draw(mask)
            md.rounded_rectangle([0, 0, size - 1, size - 1], radius=22, fill=255)
            img.paste(icon, (x, y), mask)
        except Exception:
            icon_path = None
    if not icon_path:
        # Tier sin icono en el set (Común, Exaltado): casilla lisa del
        # color del tier, sin dibujo inventado.
        draw.rounded_rectangle([x, y, x + size - 1, y + size - 1],
                               radius=22, fill=colour)
    draw.rounded_rectangle([x, y, x + size - 1, y + size - 1], radius=22,
                           outline=colour, width=5)
    if (piece.get("slot"), tier_key) in _NO_BAKED_C_LABEL:
        cnum = (tier_key[-1] if len(tier_key) >= 2
                and tier_key[-2] == "c" and tier_key[-1].isdigit()
                else None)
        if cnum:
            draw.text((x + 12, y + 6), f"C{cnum}",
                      font=_chief_card_font(36, True), fill=(255, 200, 0),
                      stroke_width=2, stroke_fill=(90, 60, 0))
    stars = piece.get("stars")
    if isinstance(stars, int):
        for s in range(max(0, min(3, stars))):
            _chief_card_star(draw, x + 26, y + size - 26 - s * 42, 19,
                             (255, 200, 0))


def _comparar_side_lines(player: dict) -> tuple[str, str]:
    """Nombre y línea de alianza de un lado de la comparación.
    Nombres, alianzas y números nunca se traducen."""
    alliance = player.get("alliance") or {}
    name = str(player.get("nick_name", "Jugador"))
    tag = alliance.get("abbr", "—")
    aname = alliance.get("name", "")
    return name, f"[{tag}] {aname}".strip()


def render_comparar_card(p1: dict, p2: dict, lang: str = "es") -> bytes | None:
    """Imagen de comparación lado a lado (1600x1600 PNG), estilo reporte
    de batalla: cada lado con nombre, alianza, horno, poder y kills,
    sus 6 piezas de equipo de gobernador en casillas pequeñas y su top
    3 de héroes (nombre, nivel, estrellas).

    SOLO datos reales: la imagen nunca dice quién gana ni estima nada.
    La ventaja estimada va solo en el texto del comando /comparar (mismo
    estimador que /simular). Un lado sin equipo o sin héroes sale como
    "Sin datos" en esa sección, nunca inventado. Devuelve los bytes del
    PNG, o None si falta PIL."""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        logger.warning("TKA Oracle: PIL no disponible, sin tarjeta de comparación")
        return None
    _ensure_chief_gear_assets()

    W, H = 1600, 1600
    NAVY = (10, 24, 48)
    LIGHT = (200, 220, 245)
    BLUE = (0, 200, 255)
    img = Image.new("RGB", (W, H), NAVY)
    d = ImageDraw.Draw(img, "RGBA")

    # Cabecera
    if os.path.isfile(_CHIEF_LOGO):
        try:
            logo = Image.open(_CHIEF_LOGO).convert("RGBA")
            logo = logo.resize((140, 140), Image.LANCZOS)
            img.paste(logo, (55, 28), logo)
        except Exception:
            pass
    d.text((220, 62), _t(lang, "comparar_title").upper(),
           font=_chief_card_font(54, True), fill="white")
    d.text((222, 128), "TKA BOT  •  The Kings Assemble",
           font=_chief_card_font(30), fill=LIGHT)

    # "VS" en el centro + línea divisoria entre los dos lados.
    d.ellipse([745, 220, 855, 330], fill=BLUE)
    d.text((800, 275), "VS", font=_chief_card_font(56, True),
           fill="white", anchor="mm")
    d.line([(800, 380), (800, 1480)], fill=(40, 60, 90), width=3)

    tiers = _TIER_NAME.get(lang) or _TIER_NAME["es"]
    for side, player, x0, anchor in ((0, p1, 60, "la"), (1, p2, 1540, "ra")):
        name, alliance_line = _comparar_side_lines(player)
        name = _fit_text(d, name, _chief_card_font(46, True), 690)
        d.text((x0, 215), name, font=_chief_card_font(46, True),
               fill="white", anchor=anchor)
        d.text((x0, 278), _fit_text(d, alliance_line, _chief_card_font(30), 690),
               font=_chief_card_font(30), fill=LIGHT, anchor=anchor)
        stats = (
            f"{_plain(_t(lang, 'f_power'))} {_power(player.get('power'))}  •  "
            f"{_furnace(player.get('furnace_level'))}  •  "
            f"{_plain(_t(lang, 'f_kills'))} {_num(player.get('kills'))}"
        )
        d.text((x0, 322), _fit_text(d, stats, _chief_card_font(30), 690),
               font=_chief_card_font(30), fill=(220, 230, 245), anchor=anchor)

        # Equipo de gobernador: 6 casillas en 2 filas de 3.
        gx = 60 if side == 0 else 830
        d.text((gx, 400), _plain(_t(lang, "comparar_gear_title")),
               font=_chief_card_font(34, True), fill="white")
        pieces = _parse_chief_gear(player)
        by_slot = {p.get("slot"): p for p in pieces if p.get("slot")}
        grid = [by_slot.get(slot) for slot in _CHIEF_GRID_ORDER]
        TILE = 210
        for idx, piece in enumerate(grid):
            tx = gx + (idx % 3) * (TILE + 20)
            ty = 450 + (idx // 3) * 290
            _comparar_tile(img, d, tx, ty, TILE, piece, lang)
            slot = _CHIEF_GRID_ORDER[idx]
            cx = tx + TILE // 2
            d.text((cx, ty + TILE + 10), _chief_card_label(
                {"slot": slot}, lang),
                font=_chief_card_font(26, True), fill="white", anchor="ma")
            if piece is None:
                sub = _t(lang, "equipo_no_piece")
                colour = (160, 170, 185)
            else:
                tier_key = _chief_tier_key(piece.get("tier"))
                colour = _chief_tier_color(tier_key)
                tier_name = tiers.get(tier_key, str(piece.get("tier") or "—"))
                level = piece.get("tier_level")
                sub = f"{tier_name}  •  T{level}" if level is not None else tier_name
            d.text((cx, ty + TILE + 42), _fit_text(
                d, sub, _chief_card_font(23), TILE),
                font=_chief_card_font(23), fill=colour, anchor="ma")

        # Top 3 héroes: por nivel y luego por estrellas.
        heroes = _parse_heroes(player)
        heroes.sort(key=lambda h: (_digits_int(h.get("level")) or 0,
                                   _digits_int(h.get("stars")) or 0),
                    reverse=True)
        d.text((gx, 1070), _plain(_t(lang, "comparar_heroes_title")),
               font=_chief_card_font(34, True), fill="white")
        if not heroes:
            d.text((gx, 1125), _t(lang, "equipo_no_piece"),
                   font=_chief_card_font(30), fill=(160, 170, 185))
        for i, hero in enumerate(heroes[:3]):
            level = hero.get("level", "—")
            stars = _digits_int(hero.get("stars"))
            line = f"{i + 1}. {hero['name']} — {_t(lang, 'lvl_abbr')} {level}"
            if stars is not None:
                line += f" • {stars}★"
            d.text((gx, 1125 + i * 55), _fit_text(
                d, _plain(line), _chief_card_font(30), 700),
                font=_chief_card_font(30), fill=(220, 230, 245))

    d.text((60, 1510), "TKA BOT  •  The Kings Assemble",
           font=_chief_card_font(30, True), fill=BLUE)

    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _gear_player_line(p: dict, fid: int) -> str:
    """Línea del jugador para la tarjeta de imagen y el pie:
    "Zakponeck • [TKA] TheKingsAssemble • FC 10 • FID 343700878".
    Nombre, alianza y números nunca se traducen."""
    alliance = p.get("alliance") or {}
    tag = alliance.get("abbr", "—")
    name = alliance.get("name", "")
    line = f"{p.get('nick_name', 'Jugador')} • [{tag}] {name}".strip()
    return f"{line} • {_furnace(p.get('furnace_level'))} • FID {p.get('fid', fid)}"


def _gear_caption_args(p: dict, fid: int) -> dict:
    alliance = p.get("alliance") or {}
    return {"name": p.get("nick_name", "Jugador"),
            "tag": alliance.get("abbr", "—"),
            "alliance": alliance.get("name", ""),
            "furnace": _furnace(p.get("furnace_level")),
            "fid": p.get("fid", fid)}


def _troop_total(player: dict) -> int | None:
    """Total de tropas escaneadas, en cualquier forma plausible."""
    raw = player.get("troops")
    if raw is None:
        return None
    total = 0
    if isinstance(raw, dict):
        for value in raw.values():
            if isinstance(value, (int, float)):
                total += int(value)
            elif isinstance(value, dict):
                n = _digits_int(_ci_get(value, "count", "amount", "number", "total", "troops"))
                if n is not None:
                    total += n
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                n = _digits_int(_ci_get(item, "count", "amount", "number", "total", "troops"))
                if n is not None:
                    total += n
    return total if total > 0 else None


def _parse_tropas(texto: str | None) -> int | None:
    """"120000" / "120.000" / "120,000" -> 120000."""
    if not texto:
        return None
    digits = "".join(ch for ch in str(texto) if ch.isdigit())
    return int(digits) if digits else None


def _score_player(player: dict, data: dict, modo: str,
                  tropas_indicadas: int | None, lang: str = "es") -> dict:
    """Puntaje ponderado 0-1 por factor, solo con los factores que
    existen. Devuelve {factor: (puntaje, detalle)} y el total."""
    power = _int0(player.get("power"))
    furnace = _digits_int(player.get("furnace_level"))
    heroes = _parse_heroes(player)
    hero_s, hero_d = _hero_score(heroes, lang)
    gear_s, gear_d = _chief_gear_score(player, lang)
    lab = _labyrinth_score(player, data)
    scanned = _troop_total(player)
    troops_n = tropas_indicadas if tropas_indicadas is not None else scanned
    factors: dict[str, tuple[float, str]] = {}
    if power:
        factors["power"] = (_clip01((math.log10(power) - 7) / 2.5),
                            _t(lang, "power_detail", power=_power(power)))
    if furnace is not None:
        fv = furnace if furnace <= 10 else 10
        factors["furnace"] = (_clip01(fv / 10), _t(lang, "furnace_detail", n=fv))
    if hero_s is not None:
        factors["heroes"] = (hero_s, hero_d)
    if gear_s is not None:
        factors["chief_gear"] = (gear_s, gear_d)
    if troops_n:
        factors["troops"] = (_clip01((math.log10(troops_n) - 4) / 2),
                             _t(lang, "troops_detail_you" if tropas_indicadas is not None else "troops_detail",
                                n=_num(troops_n)))
    if lab is not None:
        factors["labyrinth"] = (_clip01(lab / 2000), _t(lang, "lab_detail", n=lab))
    weights = {
        "jugador": {"power": 0.40, "furnace": 0.10, "heroes": 0.30,
                    "chief_gear": 0.10, "troops": 0.10},
        "rally": {"troops": 0.45, "power": 0.25, "heroes": 0.15,
                  "chief_gear": 0.10, "furnace": 0.05},
        "arena": {"heroes": 0.70, "labyrinth": 0.15, "power": 0.10,
                  "furnace": 0.05},
    }[modo]
    # Un factor solo cuenta si el modo lo usa (si no, saldría con peso
    # 0% en la tarjeta y confundiría). Los factores sin datos nunca
    # entran: se excluyen y bajan la confianza, nunca se inventan.
    factors = {k: v for k, v in factors.items() if k in weights}
    # Solo pesan los factores que existen: se renormalizan los pesos.
    present = {k: w for k, w in weights.items() if k in factors}
    total_w = sum(present.values()) or 1.0
    total = sum(factors[k][0] * w for k, w in present.items()) / total_w
    return {"factors": factors, "weights": present, "all_weights": weights,
            "total_w": total_w, "total": total}


def _win_probability(score1: float, score2: float) -> float:
    """Diferencia de puntaje -> probabilidad estimada (logística,
    limitada a 5%-95%: nunca se promete un resultado seguro)."""
    diff = score1 - score2
    prob = 1.0 / (1.0 + math.exp(-diff * 8.0))
    return max(0.05, min(0.95, prob))


def _confidence(n_factors: int, lang: str = "es") -> str:
    key = "conf_high" if n_factors >= 5 else ("conf_medium" if n_factors >= 3 else "conf_low")
    return _t(lang, key)


def _factor_label(factor: str, lang: str = "es") -> str:
    return (_FACTOR_LABEL_I18N.get(lang) or _FACTOR_LABEL_I18N["es"]).get(
        factor, _FACTOR_LABEL.get(factor, factor))


_FACTOR_LABEL = {
    "power": "⚡ Poder",
    "furnace": "🔥 Horno",
    "heroes": "🦸 Héroes",
    "chief_gear": "🛡️ Equipo de gobernador",
    "troops": "🪖 Tropas",
    "labyrinth": "🌀 Laberinto",
}


def _always_reply(fn=None, *, timeout=90):
    """Red de seguridad para todos los comandos: si algo se rompe DESPUÉS
    del defer (una forma de la API que no esperábamos, un valor raro...),
    el bot manda un mensaje de error en español en vez de quedarse en
    "pensando..." para siempre. Probado: discord.py conserva los
    parámetros del comando porque se preserva __signature__."""
    if fn is None:
        return lambda f: _always_reply(f, timeout=timeout)
    @functools.wraps(fn)
    async def wrapper(self, interaction, *args, **kwargs):
        try:
            return await asyncio.wait_for(
                fn(self, interaction, *args, **kwargs), timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning("TKA Oracle: /%s timeout %ss", fn.__name__, timeout)
            try:
                lang = self._lang(interaction)
            except Exception:
                lang = "es"
            await self._send(interaction, _error_embed(
                _t(lang, "err_timeout_t"), _t(lang, "err_timeout_x"), lang))
        except Exception as exc:
            logger.exception("TKA Oracle: /%s falló: %s", fn.__name__, exc)
            try:
                lang = self._lang(interaction)
            except Exception:
                lang = "es"
            await self._send(interaction, _error_embed(
                _t(lang, "err_generic_t"),
                _t(lang, "err_generic_x"),
                lang,
            ))
    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


_PLAIN_SLASH_RE = re.compile(
    r"^/(find|jugador|salud-bot|settings-secrets)(?:\s+(.+?))?\s*$",
    re.IGNORECASE)


def _parse_plain_slash(content):
    """Discord móvil/web a veces manda el slash como texto plano.

    Devuelve (comando, argumento) solo para los comandos nuevos que
    Brandon pidió probar; cualquier otro texto se ignora. El respaldo
    responde por DM, nunca publica en el canal donde se escribió.
    """
    m = _PLAIN_SLASH_RE.match(str(content or "").strip())
    if not m:
        return None
    return m.group(1).lower(), (m.group(2) or "").strip()


class _PlainSlashResponse:
    def __init__(self, owner):
        self.owner = owner
    def is_done(self):
        return self.owner.done
    async def defer(self, **_kwargs):
        self.owner.done = True
    async def send_message(self, content=None, embed=None, view=None, **_kwargs):
        self.owner.done = True
        await self.owner._dm(content=content, embed=embed, view=view)


class _PlainSlashFollowup:
    def __init__(self, owner):
        self.owner = owner
    async def send(self, content=None, embed=None, view=None, file=None, **_kwargs):
        await self.owner._dm(content=content, embed=embed, view=view, file=file)


class _PlainSlashInteraction:
    """Adaptador mínimo: reutiliza el callback slash real, pero entrega
    todo por DM al autor. Así un /find en texto plano no queda sin
    respuesta ni publica datos en un canal."""
    def __init__(self, message):
        self.user = message.author
        self.guild = getattr(message, "guild", None)
        self.channel = getattr(message, "channel", None)
        self.done = False
        self.response = _PlainSlashResponse(self)
        self.followup = _PlainSlashFollowup(self)
    async def _dm(self, content=None, embed=None, view=None, file=None):
        kwargs = {}
        if content:
            kwargs["content"] = str(content)[:2000]
        if embed is not None:
            kwargs["embed"] = _sanitize_embed(embed)
        if view is not None:
            kwargs["view"] = view
        if file is not None:
            kwargs["file"] = file
        if kwargs:
            await self.user.send(**kwargs)


# --- Base de datos local (solo lectura) ---------------------------------------


def _resolve_name(name: str, limit: int = 5):
    """Nombre -> [(fid, nickname, kid, alliance, power)] en db/users.sqlite."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            return conn.execute(
                "SELECT fid, nickname, kid, alliance, power FROM users "
                "WHERE nickname LIKE ? COLLATE NOCASE ORDER BY power DESC LIMIT ?",
                (f"%{name}%", limit),
            ).fetchall()
    except sqlite3.Error:
        return []


def _alliance_map() -> dict:
    """id de alianza (str) -> nombre, de db/alliance.sqlite (alliance_list).

    En users.alliance solo se guarda el ID numérico de la alianza
    (1 = TKA, 3 = ZUO, 4 = tka); el nombre/tag vive aquí. Si la DB no
    existe, devuelve {} y el ranking cae al estado y al poder."""
    try:
        with closing(sqlite3.connect("db/alliance.sqlite", timeout=30.0)) as conn:
            return {
                str(aid): str(name)
                for aid, name in conn.execute(
                    "SELECT alliance_id, name FROM alliance_list"
                ).fetchall()
            }
    except sqlite3.Error:
        return {}


def _alliance_tag(alliance, mapping: dict) -> str:
    """Tag de una alianza a partir de su ID: '[TKA] TheKingsAssemble' -> 'TKA'."""
    name = mapping.get(str(alliance), "") if alliance is not None else ""
    if name.startswith("[") and "]" in name:
        return name[1:name.index("]")]
    return name.strip().upper() or "—"


def _match_label(match, mapping: dict, lang: str = "es") -> str:
    """'Zakponeck — Estado 2087 [TKA]' (para autocomplete y notas)."""
    fid, name, kid, alliance, _power = match
    tag = _alliance_tag(alliance, mapping)
    estado = f"{_t(lang, 'state_label')} {kid}" if kid else f"{_t(lang, 'state_label')} —"
    return f"{name} — {estado} [{tag}]" if tag != "—" else f"{name} — {estado}"


def _rank_matches(matches, mapping: dict):
    """Ordena coincidencias de un mismo nombre exacto.

    Regla (Brandon tiene varias cuentas con el mismo nombre, p. ej.
    dos 'Zakponeck'): 1º estado 2087 (su estado), 2º alianza TKA
    (su alianza principal), 3º mayor poder. El primero de la lista es
    el que se muestra; los demás se avisan en la tarjeta con su FID
    para que se puedan pedir directos."""
    def key(m):
        _fid, _name, kid, alliance, power = m
        return (
            1 if kid == DEFAULT_KID else 0,
            1 if _alliance_tag(alliance, mapping) == "TKA" else 0,
            _int0(power),
        )
    return sorted(matches, key=key, reverse=True)


def _duplicate_note(name: str, chosen, others, mapping: dict, lang: str = "es") -> str:
    """Texto para la tarjeta cuando un nombre exacto tiene varios jugadores."""
    total = len(others) + 1
    lineas = [
        _t(lang, "dup_note", total=total, name=name,
           label=_match_label(chosen, mapping, lang), fid=chosen[0])
    ]
    for other in others:
        lineas.append(
            _t(lang, "dup_other", label=_match_label(other, mapping, lang), fid=other[0])
        )
    return "\n".join(lineas)


def _member_count_by_state():
    """Cuántos jugadores rastreados hay en cada estado (tabla users)."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            return conn.execute(
                "SELECT kid, COUNT(*) FROM users GROUP BY kid ORDER BY COUNT(*) DESC"
            ).fetchall()
    except sqlite3.Error:
        return []


def _local_total_members() -> int:
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
            return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def _top_furnaces(limit: int = 10):
    """Top jugadores por horno y luego por poder, de db/users.sqlite.

    Devuelve [(fid, nickname, kid, alliance, power, furnace_lv)].
    `furnace_lv` es el nivel crudo de la API (80 = FC 10, lo que
    format_furnace_level muestra como "FC 10"). Si la DB no existe o
    está vacía, devuelve []: el comando lo dice, nunca inventa
    jugadores. NO toca la API: funciona con los 131 miembros
    recuperados por Player Sync aunque Whiteout Stats no responda."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            return conn.execute(
                "SELECT fid, nickname, kid, alliance, power, furnace_lv "
                "FROM users ORDER BY furnace_lv DESC, power DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
    except sqlite3.Error:
        return []


def _local_player(fid: int):
    """Fila local (fid, nickname, kid, alliance, power, furnace_lv)
    de db/users.sqlite, o None si ese FID no está en el registro.
    Solo lectura, sin cuota: sirve para mostrar discrepancias entre
    Whiteout Stats y el registro del bot en la tarjeta."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            return conn.execute(
                "SELECT fid, nickname, kid, alliance, power, furnace_lv "
                "FROM users WHERE fid = ?", (fid,),
            ).fetchone()
    except sqlite3.Error:
        return None


def _local_nickname(fid: int):
    """Nombre actual de un jugador según db/users.sqlite, o None."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            row = conn.execute(
                "SELECT nickname FROM users WHERE fid = ?", (fid,)
            ).fetchone()
            return row[0] if row and row[0] else None
    except sqlite3.Error:
        return None


def _name_history(fid: int, limit: int = 10):
    """Historial de cambios de nombre de Player Sync.

    Tabla nickname_changes de db/changes.sqlite, que el sync y las
    ediciones manuales escriben como (fid, old_nickname, new_nickname,
    change_date). Devuelve [(old, new, date)] del más reciente al más
    viejo. Si la DB o la tabla no existen, devuelve [] (no hay historial
    registrado, no un error)."""
    try:
        with closing(sqlite3.connect("db/changes.sqlite", timeout=30.0)) as conn:
            rows = conn.execute(
                "SELECT old_nickname, new_nickname, change_date "
                "FROM nickname_changes WHERE fid = ? "
                "ORDER BY change_date DESC LIMIT ?",
                (fid, limit),
            ).fetchall()
            return [(str(o), str(n), str(d)) for o, n, d in rows]
    except sqlite3.Error:
        return []


# Idioma por usuario: misma DB que usa /jugador para resolver nombres
# (db/users.sqlite), tabla tka_user_lang (user_id INTEGER PRIMARY KEY,
# lang TEXT). La crea /idioma al guardar; _lang la lee al arrancar.
_USER_LANG_DB = "db/users.sqlite"


# --- Cuenta atrás SvS para /prep -------------------------------------------
# FALLBACK de la próxima batalla (dato conocido el 1 dic 2026, NO de la
# API): TKA (estado 2087) vs S2162, sábado 5 dic 2026, 04:00 CST
# (10:00 UTC), temporada 47. /prep usa el rival y la fecha de la
# respuesta de Whiteout Stats cuando vienen; cuando no vienen, muestra
# este fallback y lo marca como tal en la tarjeta. Si cambia el
# calendario SvS hay que actualizarlo aquí.
_SVS_FALLBACK_OPPONENT = 2162
_SVS_FALLBACK_SEASON = 47
_SVS_FALLBACK_BATTLE = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
# Claves plausibles de la respuesta SvS (la API no documenta el formato
# del horario): se buscan en el objeto svs, en el de scores y en
# subobjetos next_battle/schedule/battle.
_SVS_BATTLE_TIME_KEYS = (
    "battle_at", "battle_time", "battle_date", "fight_at", "fight_date",
    "start_time", "starts_at", "scheduled_at", "event_date",
    "next_battle_at", "date", "time",
)
_SVS_OPPONENT_KEYS = (
    "opponent_kid", "opponent", "opponent_state", "opponent_state_id",
    "rival_kid", "rival", "enemy_kid",
)
_WEEKDAYS = {
    "es": ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"),
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "pl": ("poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela"),
}
_MONTHS = {
    "es": ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"),
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "pl": ("sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź", "lis", "gru"),
}


def _parse_svs_time(value):
    """ISO 8601 / epoch (s o ms) / 'YYYY-MM-DD HH:MM' -> datetime UTC o None.
    Sin zona horaria se asume UTC. Nunca levanta."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts > 1e12:  # milisegundos
                ts /= 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, dict):
        for key in _SVS_BATTLE_TIME_KEYS:
            got = _parse_svs_time(value.get(key))
            if got is not None:
                return got
        for nested in value.values():
            if isinstance(nested, dict):
                got = _parse_svs_time(nested)
                if got is not None:
                    return got
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def _svs_battle_info(svs: dict, data: dict | None = None):
    """(rival:int|None, batalla:datetime UTC|None) de la respuesta SvS.
    Busca en svs, en data y en subobjetos next_battle/schedule/battle.
    Nunca levanta; lo que no venga es None y /prep usa el fallback."""
    opponent = None
    battle = None
    sources = [svs]
    if isinstance(data, dict):
        sources.append(data)
    for src in sources:
        if not isinstance(src, dict):
            continue
        if opponent is None:
            for key in _SVS_OPPONENT_KEYS:
                got = _digits_int(src.get(key))
                if got is not None:
                    opponent = got
                    break
        if battle is None:
            for key in _SVS_BATTLE_TIME_KEYS:
                battle = _parse_svs_time(src.get(key))
                if battle is not None:
                    break
        if battle is None:
            for key in ("next_battle", "schedule", "battle", "upcoming", "event"):
                battle = _parse_svs_time(src.get(key))
                if battle is not None:
                    break
        if opponent is not None and battle is not None:
            break
    return opponent, battle


def _format_battle_time(battle_utc, lang: str = "es") -> str:
    """'sábado, 5 dic 2026, 04:00 CST (10:00 UTC)'. La hora de México es
    UTC-6 todo el año desde que se abolió el horario de verano (2022),
    así que la conversión es un -6 h fijo."""
    cst = battle_utc - timedelta(hours=6)
    wd = (_WEEKDAYS.get(lang) or _WEEKDAYS["es"])[battle_utc.weekday()]
    mo = (_MONTHS.get(lang) or _MONTHS["es"])[battle_utc.month - 1]
    return (f"{wd}, {battle_utc.day} {mo} {battle_utc.year}, "
            f"{cst.hour:02d}:{cst.minute:02d} CST "
            f"({battle_utc.hour:02d}:{battle_utc.minute:02d} UTC)")


def _svs_countdown_text(battle_utc, lang: str = "es", now=None) -> str:
    """'⏳ Faltan: 3 días, 5 h y 30 min' (o la línea de 'ya pasó').
    `now` solo existe para las pruebas; en vivo es ahora (UTC)."""
    now = now or datetime.now(timezone.utc)
    secs = (battle_utc - now).total_seconds()
    if secs <= 0:
        return _t(lang, "prep_passed")
    days = int(secs // 86400)
    hours = int((secs % 86400) // 3600)
    mins = int((secs % 3600) // 60)
    if days > 0:
        cd = _t(lang, "prep_cd_dhm", d=days, h=hours, m=mins)
    elif hours > 0:
        cd = _t(lang, "prep_cd_hm", h=hours, m=mins)
    else:
        cd = _t(lang, "prep_cd_m", m=max(mins, 1))
    return _t(lang, "prep_countdown", countdown=cd)


def _latest_svs_row(history):
    for row in ((history or {}).get("svs") or []):
        if isinstance(row, dict) and (row.get("opponent") or row.get("date")):
            return row
    return {}


def _prep_countdown_field(embed, lang: str = "es", svs=None, data=None,
                          history=None):
    """Añade a un embed de /prep el campo de cuenta atrás SvS.

    Usa el rival y la fecha de la API cuando vienen; si no, el
    fallback guardado (S2162, 5 dic 2026), marcado como tal. Este
    campo solo habla de la próxima batalla, nunca de puntos: por eso
    /prep lo muestra aunque la llamada de puntos falle con 403
    (llave gratis, sin Frosty) o con cualquier otro error, en vez de
    devolver solo el error y esconder la cuenta atrás."""
    svs = svs if isinstance(svs, dict) else {}
    opp, battle = _svs_battle_info(svs, data)
    now = datetime.now(timezone.utc)
    if battle is not None and battle > now and opp is not None:
        lines = [
            _t(lang, "prep_rival_line", kid=opp),
            f"📅 {_format_battle_time(battle, lang)}",
            _svs_countdown_text(battle, lang),
        ]
        embed.add_field(name=_t(lang, "prep_battle_f"),
                        value="\n".join(lines), inline=False)
        return
    # Sin emparejamiento futuro gratis: último SvS del historial
    # gratuito, etiquetado como pasado. Nunca rival actual inventado.
    row = _latest_svs_row(history)
    last_opp = _digits_int(row.get("opponent")) or opp or _SVS_FALLBACK_OPPONENT
    last_battle = _parse_svs_time(row.get("date")) or battle or _SVS_FALLBACK_BATTLE
    lines = [
        _t(lang, "prep_last_rival", kid=last_opp),
        f"📅 {_format_battle_time(last_battle, lang)}",
    ]
    if row.get("prep") or row.get("castle"):
        lines.append(f"Prep: {row.get('prep') or '—'} · Castillo: {row.get('castle') or '—'}")
    if row.get("prep_score") is not None:
        lines.append(f"Puntos prep registrados: {_power(row.get('prep_score'))} vs "
                     f"{_power(row.get('opponent_prep_score'))}")
    lines.append(_t(lang, "prep_last_note"))
    embed.add_field(name=_t(lang, "prep_last_f"),
                    value="\n".join(lines), inline=False)


# --- Restaurar respaldo (/restaurar) ------------------------------------------
#
# Un despliegue en Render borra la base del bot (db/*.sqlite). El menú
# Backup System del bot base sabe CREAR respaldos pero no restaurarlos:
# su README dice "extrae el ZIP, reemplaza db/ y reinicia el bot".
# /restaurar hace exactamente eso desde Discord, sin tocar el código base:
#   1. Valida el ZIP (respaldos del bot: *.sqlite + README "Discord Backup").
#   2. Lee del respaldo cuántas alianzas/miembros trae y si trae la llave.
#   3. Reemplaza db/*.sqlite (con copia de seguridad por si algo falla).
#   4. Deja un restart_marker y reinicia el proceso (os.execl, como el
#      botón Restart del bot base): al volver, el bot confirma en el
#      mensaje original. La llave de la API vuelve sola, porque vive en
#      settings.sqlite dentro del respaldo.
#
# Reglas de seguridad: solo Global Admin (PermissionManager.is_admin),
# solo en DM (el ZIP trae la llave de la API), y si la base actual ya
# tiene datos, se niega salvo que se pase confirmar=True (un respaldo
# viejo no debe pisar datos nuevos por accidente). Nunca se muestra la
# llave: solo si está presente o no.

_RESTORE_REQUIRED = ("alliance.sqlite", "users.sqlite", "settings.sqlite")
_RESTORE_MAX_BYTES = 10 * 1024 * 1024  # 10 MB; un respaldo manual ronda 1 MB
_RESTORE_DB_DIR = "db"


def _restore_readme_date(text: str) -> str | None:
    """'Created: 2026-12-01 13:50:08' del README -> '2026-12-01 13:50'."""
    match = re.search(r"Created:\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})", text or "")
    return match.group(1) if match else None


def _restore_counts(db_dir: str) -> dict:
    """Alianzas y miembros que hay en los sqlite de un directorio."""
    out = {"alliances": 0, "alliance_names": [], "members": 0,
           "members_by_alliance": {}, "has_api_key": False}
    try:
        with closing(sqlite3.connect(
                os.path.join(db_dir, "alliance.sqlite"), timeout=30.0)) as conn:
            out["alliance_names"] = [
                str(name) for (name,) in conn.execute(
                    "SELECT name FROM alliance_list ORDER BY alliance_id"
                ).fetchall()
            ]
            out["alliances"] = len(out["alliance_names"])
    except sqlite3.Error:
        pass
    try:
        with closing(sqlite3.connect(
                os.path.join(db_dir, "users.sqlite"), timeout=30.0)) as conn:
            out["members"] = conn.execute(
                "SELECT COUNT(*) FROM users").fetchone()[0]
            out["members_by_alliance"] = {
                str(aid): n for aid, n in conn.execute(
                    "SELECT alliance, COUNT(*) FROM users GROUP BY alliance"
                ).fetchall()
            }
    except sqlite3.Error:
        pass
    try:
        with closing(sqlite3.connect(
                os.path.join(db_dir, "settings.sqlite"), timeout=30.0)) as conn:
            row = conn.execute(
                "SELECT setting_value FROM bot_global_settings "
                "WHERE setting_key = 'api_sync_key'").fetchone()
            out["has_api_key"] = bool(row and row[0])
    except sqlite3.Error:
        pass
    return out


def _restore_inspect(data: bytes) -> tuple[dict | None, str | None]:
    """Valida un ZIP de respaldo y lo extrae a un directorio temporal.

    Devuelve (info, None) con info = {"tmpdir", "files", "summary",
    "created"} o (None, "clave de error") con una de: "too_big",
    "not_zip", "encrypted", "bad_path", "missing", "bad_readme",
    "corrupt". El llamador borra tmpdir con shutil.rmtree(...,
    ignore_errors=True). El tmpdir se crea en el directorio actual
    (no en /tmp) para que os.replace a db/ no cruce filesystems."""
    import io

    if not isinstance(data, (bytes, bytearray)) or len(data) > _RESTORE_MAX_BYTES:
        return None, "too_big"
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    except zipfile.BadZipFile:
        return None, "not_zip"
    names = zf.namelist()
    for info in zf.infolist():
        if info.flag_bits & 0x1:
            return None, "encrypted"
    for name in names:
        if not name or name.startswith("/") or ".." in name.split("/"):
            return None, "bad_path"
    missing = [n for n in _RESTORE_REQUIRED if n not in names]
    if missing:
        return None, "missing"
    readme = ""
    if "README.txt" in names:
        try:
            readme = zf.read("README.txt").decode("utf-8", "replace")
        except (KeyError, ValueError):
            readme = ""
    if "Discord Backup" not in readme:
        return None, "bad_readme"
    tmpdir = tempfile.mkdtemp(prefix="tka-restore-", dir=".")
    try:
        for name in names:
            if not name.endswith(".sqlite"):
                continue
            target = os.path.join(tmpdir, os.path.basename(name))
            with zf.open(name) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        # Cada sqlite debe abrir y pasar integrity_check.
        for name in os.listdir(tmpdir):
            path = os.path.join(tmpdir, name)
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                         timeout=30.0)) as conn:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                if not row or row[0] != "ok":
                    raise sqlite3.DatabaseError(f"integrity_check: {name}")
    except (zipfile.BadZipFile, sqlite3.Error, OSError, ValueError) as exc:
        shutil.rmtree(tmpdir, ignore_errors=True)
        logger.warning("TKA Oracle: respaldo inválido: %s", exc)
        return None, "corrupt"
    summary = _restore_counts(tmpdir)
    return {
        "tmpdir": tmpdir,
        "files": sorted(n for n in names if n.endswith(".sqlite")),
        "summary": summary,
        "created": _restore_readme_date(readme),
    }, None


def _restore_live_counts() -> dict:
    """Alianzas y miembros de la base actual (0 si no hay DB)."""
    if not os.path.isdir(_RESTORE_DB_DIR):
        return {"alliances": 0, "members": 0}
    return _restore_counts(_RESTORE_DB_DIR)


def _restore_apply(tmpdir: str) -> None:
    """Reemplaza db/*.sqlite por los del respaldo (ya validados).

    Primero copia la base actual a un respaldo temporal: si algo falla
    a mitad del reemplazo, se vuelve a poner lo que había y se avisa
    sin reiniciar. Los sidecars -wal/-shm/-journal de cada DB se
    borran, para que el proceso nuevo no aplique un WAL viejo."""
    os.makedirs(_RESTORE_DB_DIR, exist_ok=True)
    rollback_dir = tempfile.mkdtemp(prefix="tka-restore-rollback-", dir=".")
    replaced: list[str] = []
    try:
        for name in os.listdir(_RESTORE_DB_DIR):
            if not name.endswith(".sqlite"):
                continue
            src = os.path.join(_RESTORE_DB_DIR, name)
            shutil.copy2(src, os.path.join(rollback_dir, name))
        for name in sorted(os.listdir(tmpdir)):
            if not name.endswith(".sqlite"):
                continue
            os.replace(os.path.join(tmpdir, name),
                       os.path.join(_RESTORE_DB_DIR, name))
            replaced.append(name)
            for suffix in ("-wal", "-shm", "-journal"):
                try:
                    os.remove(os.path.join(_RESTORE_DB_DIR, name + suffix))
                except FileNotFoundError:
                    pass
    except OSError as exc:
        for name in replaced:
            backup = os.path.join(rollback_dir, name)
            if os.path.isfile(backup):
                os.replace(backup, os.path.join(_RESTORE_DB_DIR, name))
        raise RuntimeError(f"no se pudo reemplazar db/{name}: {exc}") from exc
    finally:
        shutil.rmtree(rollback_dir, ignore_errors=True)


def _restore_write_marker(channel_id: int | None, message_id: int | None) -> None:
    """Deja el restart_marker para que al volver el bot confirme en el
    mensaje original (mismo mecanismo del botón Restart del bot base)."""
    if not channel_id or not message_id:
        return
    try:
        with closing(sqlite3.connect(
                os.path.join(_RESTORE_DB_DIR, "settings.sqlite"),
                timeout=30.0)) as conn:
            conn.execute(
                "REPLACE INTO restart_marker (id, channel_id, message_id, initiated_at) "
                "VALUES (1, ?, ?, ?)",
                (channel_id, message_id,
                 datetime.now(timezone.utc).timestamp()),
            )
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("TKA Oracle: no se pudo dejar restart_marker: %s", exc)


# --- Cog ----------------------------------------------------------------------



# --- Paquete gratis Whiteout Stats (2026-12-21) ------------------------------
# Endpoints documentados en https://api.whiteoutstats.com/ y gratuitos con
# cualquier llave: /usage, /players/{id}/stats, /states/{kid} (salud y
# actividad), /states/{kid}/ranks?board=..., /states/{kid}/facilities y
# /states/{kid}/svs/history. Eventos del estado, SvS en vivo/puntos/ranks
# son Frosty; no hay endpoint de event scores (Officer/Armament/Brothers/
# King) ni de ventana de transfers en la API documentada.

_POWER_STATS = (
    ("troop_power", "🪖 Tropas"), ("building_power", "🏠 Edificios"),
    ("research_power", "🔬 Investigación"), ("hero_power", "🦸 Héroes"),
    ("hero_gear_power", "⚙️ Equipo de héroe"),
    ("hero_total_power", "🦸 Héroes total"),
    ("chief_gear_power", "🛡️ Equipo del jefe"),
    ("chief_charm_power", "🔮 Amuletos del jefe"),
    ("pet_power", "🐾 Mascotas"), ("expert_power", "🎓 Expertos"),
)

_BOARD_LABELS = {
    "alliance_power": "Poder de alianza", "alliance_kills": "Kills de alianza",
    "personal_power": "Poder personal", "kills": "Kills", "furnace": "Horno",
    "rebel_conquest": "Conquista rebelde", "single_hero": "Héroe individual",
    "hero_total": "Héroes total", "troop_power": "Poder de tropas",
    "building_power": "Poder de edificios", "research_power": "Investigación",
    "hero_no_equip": "Héroes sin equipo", "hero_equip": "Héroes con equipo",
    "chief_gear": "Equipo del jefe", "chief_charm": "Amuletos del jefe",
    "pet_power": "Mascotas", "island_prosperity": "Prosperidad de isla",
    "migrant_score": "Migrante / transfer", "labyrinth": "Laberinto",
    "land_of_heroes": "Tierra de héroes", "cave_of_monsters": "Cueva de monstruos",
    "charm_mine": "Mina de amuletos", "research_center": "Centro de investigación",
    "gear_forge": "Forja de equipo", "gaia_heart": "Corazón de Gaia",
    "master_power": "Expertos / maestros",
}
_PLAYER_BOARDS = [k for k in _BOARD_SLUGS if not k.startswith("alliance_")]

def _power_breakdown_lines(data) -> list:
    """Líneas del desglose /players/{id}/stats; [] si aún no hay stats."""
    stats = (data or {}).get("stats") if isinstance(data, dict) else None
    if not isinstance(stats, dict):
        return []
    lines = []
    for key, label in _POWER_STATS:
        item = stats.get(key)
        if not isinstance(item, dict) or item.get("value") is None:
            continue
        rank = item.get("rank")
        suffix = f" · #{_num(rank)} en el estado" if rank else ""
        lines.append(f"{label}: **{_power(item.get('value'))}**{suffix}")
    return lines


def _alliance_dict(player: dict) -> dict:
    """Alianza como dict o {}: la API a veces manda texto/lista/null
    (jugador sin alianza escaneada) y alliance.get() rompía la tarjeta."""
    alliance = player.get("alliance") if isinstance(player, dict) else None
    return alliance if isinstance(alliance, dict) else {}


def _vip_text(value) -> str:
    """VIP como texto: número, texto, o dict {level/vip_level/value}."""
    if isinstance(value, dict):
        value = _ci_get(value, "level", "vip_level", "value", "vip")
    if value is None or (isinstance(value, str) and not value.strip()):
        return "—"
    return str(value).strip()


def _troops_lines(raw) -> list:
    """Líneas de tropas en cualquier forma plausible de la API.

    Whiteout Stats puede mandar troops como LISTA de filas
    [{type/name, tier, fire_crystal, count}] o como dict por tipo
    {infantry: {tier, fire_crystal}}. /jugador asumía dict y llamaba
    .items(): con lista (forma que _troop_total ya aceptaba para el
    simulador) la tarjeta entera caía en "No se pudo armar la tarjeta"
    aunque /find (solo base) sí respondía. Nunca se inventa un dato:
    cada línea lleva solo lo que la fila trae."""
    rows = []
    if isinstance(raw, dict):
        rows = [(str(name), info) for name, info in raw.items()]
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = _ci_get(item, "type", "name", "troop", "key")
                rows.append((str(name) if name else "Tropas", item))
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                rows.append(("Tropas", {"count": item}))
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        rows = [("Tropas", {"count": raw})]
    lines = []
    for name, info in rows:
        if isinstance(info, (int, float)) and not isinstance(info, bool):
            lines.append(f"{name}: {_num(info)}")
            continue
        if not isinstance(info, dict):
            continue
        bits = []
        tier = _ci_get(info, "tier", "level")
        if tier is not None and str(tier).strip():
            bits.append(f"T{tier}")
        fc = _ci_get(info, "fire_crystal", "fc", "fire_crystal_level")
        if fc is not None and str(fc).strip():
            bits.append(f"FC{fc}")
        count = _ci_get(info, "count", "amount", "number", "total", "troops")
        if isinstance(count, (int, float)) and not isinstance(count, bool):
            bits.append(_num(count))
        lines.append(f"{name}: {' '.join(bits)}" if bits else name)
    return lines


def _jugador_embed(p, data, fid, lang="es", note=None, stats_data=None,
                   local=None, alliance_tag=None):
    """Tarjeta de /jugador (función pura, testeable sin Discord).

    Robusta ante formas no documentadas de Whiteout Stats: alliance,
    ranks o troops que no sean dict, avatar no-http, vip dict, equipo
    oculto. Una sección rara se omite o sale "—"; nunca tumba la
    tarjeta completa (caso 23 dic 2026: /find OK con solo base,
    /jugador caía al armar ranks/troops/equipo)."""
    if not isinstance(p, dict):
        p = {}
    if not isinstance(data, dict):
        data = {}
    alliance = _alliance_dict(p)
    embed = _card(
        f"👑 {p.get('nick_name') or 'Jugador'}  •  {_t(lang, 'state_label')} {p.get('kid', '—')}",
        description=(
            f"**[{alliance.get('abbr', '—')}] {alliance.get('name', '')}**"
            f"  •  {_furnace(p.get('furnace_level'))}"
            f"  •  ⚡ **{_power(p.get('power'))}**"
            f"  •  ⚔️ **{_num(p.get('kills'))}**").strip(),
        lang=lang,
    )
    embed.color = 0xF5B301
    embed.set_author(name="TKA BOT  •  The Kings Assemble")
    avatar = p.get("avatar_url")
    if isinstance(avatar, str) and avatar.startswith(("http://", "https://")):
        embed.set_thumbnail(url=avatar)
    _field(embed, _t(lang, "f_power"), f"**{_power(p.get('power'))}**")
    _field(embed, _t(lang, "f_furnace"), f"**{_furnace(p.get('furnace_level'))}**")
    _field(embed, _t(lang, "f_kills"), f"**{_num(p.get('kills'))}**")
    _field(embed, _t(lang, "f_vip"), _vip_text(p.get("vip")))
    _field(embed, _t(lang, "f_alliance"),
           f"[{alliance.get('abbr', '—')}] {alliance.get('name', '')}".strip())
    office = _player_office(p)
    if office:
        _field(embed, _t(lang, "f_office"), office)
    fine = _player_fine_lines(p)
    if fine:
        embed.add_field(name="🧩 Datos finos", value="\n".join(fine)[:1024],
                        inline=False)
    ratios = _exclusive_ratio_lines(p)
    if ratios:
        embed.add_field(name="🗡️ Ratios arma exclusiva",
                        value="\n".join(ratios[:5])[:1024], inline=False)
    _field(embed, _t(lang, "f_coords"), _coords(p, lang))
    if p.get("shield_endtime"):
        _field(embed, _t(lang, "f_shield"), _shield_text(p, lang))
    ranks = p.get("ranks") if isinstance(p.get("ranks"), dict) else {}
    if ranks:
        _field(embed, _t(lang, "f_rank_power"), _rank_field(ranks, "power_rank", "power"))
        _field(embed, _t(lang, "f_rank_kills"), _rank_field(ranks, "kills_rank", "kills"))
        _field(embed, _t(lang, "f_rank_furnace"), _rank_field(ranks, "furnace_rank", "furnace"))
        lab = _labyrinth_score(p, data)
        lab_rank = _rank_field(ranks, "labyrinth_rank")
        if lab is not None or lab_rank != "—":
            value = _num(lab) if lab is not None else "—"
            if lab_rank != "—":
                value = f"{value} · {lab_rank}"
            _field(embed, _t(lang, "f_labyrinth"), value)
        migrant = _ci_get(ranks, "migrant_score", "transfer_score")
        migrant_rank = _rank_field(ranks, "migrant_rank")
        if migrant is not None or migrant_rank != "—":
            value = _num(migrant) if isinstance(migrant, (int, float)) else "—"
            if migrant_rank != "—":
                value = f"{value} · {migrant_rank}"
            _field(embed, _t(lang, "f_transfer"), value)
        other = _other_rank_lines(ranks)
        if other:
            embed.add_field(name=_t(lang, "f_other_ranks"),
                            value="\n".join(other[:5])[:1024], inline=False)
    troops = _troops_lines(p.get("troops"))
    if troops:
        embed.add_field(name=_t(lang, "f_troops"),
                        value="\n".join(troops)[:1024], inline=False)
    try:
        gear_text = _chief_gear_text(p, lang)
    except Exception:
        gear_text = None
    embed.add_field(
        name=_t(lang, "f_chief"),
        value=(gear_text[:1024] if gear_text else _t(lang, "gear_unavailable")),
        inline=False,
    )
    try:
        breakdown = _power_breakdown_lines(stats_data)
    except Exception:
        breakdown = []
    if breakdown:
        embed.add_field(name="⚡ Desglose de poder",
                        value="\n".join(breakdown)[:1024], inline=False)
    embed.add_field(name=_t(lang, "f_fid"),
                    value=f"`{p.get('fid', fid)}`", inline=False)
    if note:
        embed.add_field(name=_t(lang, "f_dup"),
                        value=str(note)[:1024], inline=False)
    # Fuente/hora/confianza (opción 3): qué falta y por qué, sin
    # inventar. Escudo sin dato = ciudad no escaneada, no "sin escudo".
    missing = []
    if _shield_state(p)[0] == "unknown":
        missing.append("escudo (ciudad no escaneada)")
    if not alliance.get("abbr"):
        missing.append("alianza (no escaneada o sin alianza; no se puede distinguir)")
    if not gear_text:
        missing.append("equipo de gobernador (oculto)" if _chief_gear_hidden(p)
                       else "equipo de gobernador (no escaneado)")
    if not troops:
        missing.append("tropas (no escaneadas)")
    if not ranks:
        missing.append("rankings (no escaneados)")
    _add_source_field(embed, data, p, lang, missing or None, local,
                      alliance_tag)
    embed.set_footer(text=_t(lang, "footer_card"))
    return embed


def _pct(part, whole) -> str:
    """Porcentaje legible; '' si no se puede calcular sin inventar."""
    try:
        part, whole = float(part), float(whole)
    except (TypeError, ValueError):
        return ""
    if whole <= 0:
        return ""
    return f"{part / whole * 100:.1f}%"


def _state_diagnosis(s: dict) -> str:
    """Lectura del bot (no escala oficial de Whiteout Stats).

    Whiteout Stats publica `health` sin escala en su documentación, así
    que el veredicto sale de lo sí interpretable: qué parte de los jefes
    en el mapa subió poder/horno en 7 días y cuánto creció el poder.
    """
    located = _int0(s.get("located"))
    active7 = _int0(s.get("active_7d"))
    if not located or s.get("active_7d") is None:
        return ""
    ratio = active7 / located * 100
    if ratio >= 70:
        verdict = "🟢 Muy activo"
    elif ratio >= 50:
        verdict = "🟢 Activo"
    elif ratio >= 30:
        verdict = "🟡 Regular, enfriándose"
    else:
        verdict = "🔴 Poco activo"
    reasons = [f"{ratio:.1f}% de los jefes en el mapa subió poder/horno en 7d"]
    gain, power = _int0(s.get("power_gain_7d")), _int0(s.get("power"))
    if s.get("power_gain_7d") is not None and power > gain:
        reasons.append(f"poder {gain / (power - gain) * 100:+.2f}% en 7d")
    if s.get("active_30d") is not None:
        inactive = max(located - _int0(s.get("active_30d")), 0)
        reasons.append(f"{inactive:,} en el mapa sin subir en 30d "
                       f"({_pct(inactive, located)})")
    return f"**{verdict}** — " + " · ".join(reasons) + \
        "\nLectura del bot: Whiteout Stats no publica la escala de `health`."


def _king_text(king) -> str:
    if not isinstance(king, dict) or not king.get("name"):
        return ""
    alliance = f" [{king['alliance']}]" if king.get("alliance") else ""
    high = " · Alto Rey" if king.get("high_king") else ""
    return f"👑 {king['name']}{alliance}{high}"


def _latest_king(history) -> dict:
    """Rey/presidente del SvS más reciente que lo traiga; {} si no consta."""
    for row in ((history or {}).get("svs") or []):
        if isinstance(row, dict) and isinstance(row.get("king"), dict) \
                and row["king"].get("name"):
            return row["king"]
    return {}


def _state_health_fields(embed, s: dict, alliance_rows=None, king=None,
                         meta=None) -> None:
    """Salud/actividad/crecimiento del estado (campos gratis de /states).

    No basta el número suelto: se añade diagnóstico, porcentajes sobre
    jefes en el mapa y registrados, inactivos, crecimiento %, apertura,
    frescura, gobierno, concentración y totales estratégicos que la API
    gratuita ya devuelve en la misma respuesta.
    """
    if not isinstance(s, dict):
        return
    diagnosis = _state_diagnosis(s)
    if diagnosis:
        embed.add_field(name="🩺 Diagnóstico del estado", value=diagnosis,
                        inline=False)
    if s.get("health") is not None:
        _field(embed, "❤️ Salud (índice Whiteout Stats)",
               f"{_num(s.get('health'))} · escala no publicada")
    located, registered = s.get("located"), s.get("player_count")
    activos = []
    for d in ("7", "14", "30"):
        value = s.get("active_" + d + "d")
        if value is None:
            continue
        pcts = " / ".join(p for p in (_pct(value, located),
                                      _pct(value, registered)) if p)
        activos.append(f"{d}d: {_num(value)}" + (f" ({pcts})" if pcts else ""))
    if activos:
        _field(embed, "👥 Activos (poder/horno subió)",
               " · ".join(activos) + "\n% de en el mapa / registrados")
    if located is not None:
        extra = _pct(located, registered)
        _field(embed, "📍 En el mapa",
               _num(located) + (f" ({extra} de registrados)" if extra else ""))
    if located is not None and s.get("active_30d") is not None:
        inactive = max(_int0(located) - _int0(s.get("active_30d")), 0)
        _field(embed, "💤 Sin subir en 30d",
               f"{inactive:,} ({_pct(inactive, located)} de en el mapa)")
    gain, power = s.get("power_gain_7d"), _int0(s.get("power"))
    if gain is not None:
        pct = f" ({_int0(gain) / (power - _int0(gain)) * 100:+.2f}% vs hace 7d)" \
            if power > _int0(gain) else ""
        _field(embed, "📈 Ganancia de poder 7d", f"{_power(gain)}{pct}")
    if s.get("tc_pushers_7d") is not None:
        pct = _pct(s.get("tc_pushers_7d"), s.get("active_7d"))
        _field(embed, "🔥 Empujando horno 7d",
               _num(s.get("tc_pushers_7d")) +
               (f" ({pct} de activos 7d)" if pct else ""))
    ranks = []
    if s.get("power_rank") is not None:
        ranks.append(f"poder #{_num(s.get('power_rank'))}")
    if s.get("activity_rank") is not None:
        ranks.append(f"actividad #{_num(s.get('activity_rank'))}")
    if ranks:
        _field(embed, "🏆 Rank global", " · ".join(ranks))
    if s.get("opened_on") or s.get("age_days") is not None:
        opened = str(s.get("opened_on") or "")[:10]
        age = f"{_num(s.get('age_days'))} días" if s.get("age_days") is not None else ""
        _field(embed, "🎂 Apertura del estado",
               " · ".join(x for x in (opened, age) if x))
    meta = meta if isinstance(meta, dict) else {}
    freshness = []
    if meta.get("cached_at"):
        try:
            freshness.append(f"datos de <t:{int(float(meta['cached_at']))}:R>")
        except (TypeError, ValueError):
            pass
    if meta.get("fresh") is False:
        freshness.append("copia guardada, actualización en cola")
    elif meta.get("fresh") is True:
        freshness.append("al día (máx. ~1 h de retraso)")
    if freshness:
        _field(embed, "🕒 Frescura", " · ".join(freshness))
    gov = []
    king_txt = _king_text(king)
    if king_txt:
        gov.append(king_txt + " (último SvS registrado)")
    if s.get("gov_power") is not None:
        gov.append(f"poder de gobierno {_power(s.get('gov_power'))}")
    if s.get("alliance_power") is not None:
        gov.append(f"poder en alianzas {_power(s.get('alliance_power'))}")
    if s.get("alliance_kills") is not None:
        gov.append(f"kills de alianza {_power(s.get('alliance_kills'))}")
    if gov:
        embed.add_field(name="👑 Gobierno y alianzas", value=" · ".join(gov),
                        inline=False)
    scores = []
    for row in (alliance_rows or []):
        if isinstance(row, dict):
            score = _rank_power_value(row)
            if score:
                scores.append(score)
    scores.sort(reverse=True)
    denominator = _int0(s.get("alliance_power")) or power
    if scores and denominator:
        parts = [f"top {n}: {_pct(sum(scores[:n]), denominator)}"
                 for n in (1, 3, 10) if len(scores) >= n]
        embed.add_field(
            name="🏰 Concentración de poder",
            value=" · ".join(parts) +
                  " del poder en alianzas" if s.get("alliance_power") else
                  " · ".join(parts) + " del poder total",
            inline=False)
    strategic = []
    for key, label in (("troop_power", "🪖 Tropas"),
                       ("hero_total", "🦸 Héroes total"),
                       ("building_power", "🏠 Edificios"),
                       ("research_power", "🔬 Investigación"),
                       ("chief_gear_power", "🛡️ Equipo del jefe"),
                       ("chief_charm_power", "🔮 Amuletos"),
                       ("pet_power", "🐾 Mascotas"),
                       ("master_power", "🎓 Expertos")):
        value = s.get(key)
        if value is None and key == "research_power":
            value = s.get("science_power")
        if value is not None:
            strategic.append(f"{label}: {_power(value)}")
    if strategic:
        embed.add_field(name="⚔️ Totales estratégicos del estado",
                        value=" · ".join(strategic), inline=False)

def _facility_line(f: dict) -> str:
    owner = f.get("owner") or {}
    dueno = f"[{owner.get('abbr')}]" if owner.get("abbr") else "sin dueño"
    buff = f.get("buff") or {}
    buff_txt = ""
    if buff.get("name"):
        buff_txt = f" · {buff['name']}" + (f" +{buff['pct']}%" if buff.get("pct") is not None else "")
    estado = {"protected": "🛡️ protegida", "vulnerable": "⚔️ VULNERABLE",
              "capturing": "⏳ en captura", "unoccupied": "⚪ desocupada",
              "locked": "🔒 bloqueada"}.get(f.get("state"), f.get("state") or "?")
    tiempo = ""
    if f.get("end_time"):
        tiempo = f" · termina <t:{int(f['end_time'])}:R>"
    elif f.get("time_remaining_s") is not None:
        tiempo = f" · quedan {_fmt_seconds(f['time_remaining_s']) or f['time_remaining_s']}"
    return (f"**{f.get('name') or 'Instalación'}** ({f.get('x')}, {f.get('y')}) — "
            f"{dueno} · {estado}{tiempo}{buff_txt}")



# --- Settings Secrets (2026-12-21) -------------------------------------------
# Menú grande estilo Settings de WOSLand para las funciones extra gratuitas,
# sin llenar Discord de comandos sueltos. Todo vive en db/users.sqlite
# (tablas tka_secrets_*): sobrevive reinicios y entra en los respaldos.
# Avisos SOLO si Brandon los activa en el menú y en el canal que él elija
# (el canal donde pulse activar); por defecto todo apagado, cuota cuidada:
# instalaciones cada 10 min (144/día), watchlist cada 30 min (máx. 12 FID,
# 576/día peor caso) y uso de API sin gasto. Datos hasta ~1 h de retraso:
# el escudo es el del último escaneo, no un radar en vivo.

_SECRETS_PAGES = (
    ("inicio", "🏠 Inicio", "Panel principal"),
    ("guia", "📖 Guía de uso", "Cómo usar cada función"),
    ("instalaciones", "🏰 Avisos instalaciones", "Vulnerables y por vencer"),
    ("comparar", "⚖️ Comparar desglose", "Quién gana en cada apartado"),
    ("foto", "📸 Foto de alianza", "Manual, con aviso de costo"),
    ("salud", "❤️ Salud de alianzas", "Crecimiento y actividad"),
    ("cuota", "📊 Cuota API", "Saldo y alerta de poca cuota"),
    ("historial", "📈 Historial de poder", "Snapshots y cambio semanal"),
    ("watchlist", "👀 Watchlist", "Jugadores y escudo vigilados"),
    ("resumen", "🗓️ Resumen semanal", "Lo de la semana en una tarjeta"),
    ("profunda", "🔬 Alianza profunda", "Manual, con aviso de costo"),
    ("rankings", "🏆 Rankings 100", "Hasta 100 y buscables"),
    ("percentiles", "📐 Percentiles jugador", "Composición y posición"),
    ("svs", "⚔️ Analítica SvS", "Historial gratuito analizado"),
    ("vecinos", "🗺️ Estados vecinos", "Salud y actividad cercanas"),
    ("avisos", "🔔 Nombre y horno", "Cambios en TKA por DM/canal"),
    ("saludbot", "🩺 Salud del bot", "Servicio, memoria, errores y cuota"),
)
_SECRETS_GUIDE = {
    "inicio": ("📖 Guía — Settings Secrets",
               "Este menú junta las funciones extra gratuitas sin comandos sueltos. "
               "Elige una sección en el desplegable. Solo administradores pueden abrirlo "
               "y solo quien lo abrió puede pulsar sus botones.\n\n"
               "• **Avisos instalaciones**: avisa en el canal que elijas cuando una "
               "instalación entre vulnerable o esté a <1 h de salir de protección.\n"
               "• **Comparar desglose**: dos jugadores, apartado por apartado.\n"
               "• **Foto de alianza**: manual y con confirmación; el desglose completo "
               "cuesta 1 consulta diaria por miembro.\n"
               "• **Salud de alianzas**: nuestras alianzas desde la base local + salud del estado.\n"
               "• **Cuota API**: saldo gratis y alerta si queda poco.\n"
               "• **Historial de poder**: guarda una foto al consultarlo y compara con la de hace ~7 días.\n"
               "• **Watchlist**: vigila nombre, estado, alianza, horno, poder y escudo.\n"
               "• **Resumen semanal**: tarjeta con lo medible de la semana.\n"
               "• **Nombre y horno**: avisa cambios de nombre y subidas de horno "
               "detectados en la base local tras el sync diario, por DM al dueño "
               "o en el canal privado donde lo actives. Primera revisión siembra "
               "la foto y no avisa.\n"
               "• **Salud del bot**: /admin salud privado (admins) con servicio, "
               "memoria, errores recientes, última sync, cuota y registro.\n"
               "• **Alianza profunda**: manual con confirmación; mediana, concentración, "
               "hornos, rangos, escudos y desglose agregado de Whiteout Stats.\n"
               "• **Rankings 100**: tableros gratuitos hasta 100, con búsqueda.\n"
               "• **Percentiles jugador**: composición de poder y posición en el estado.\n"
               "• **Analítica SvS**: victorias, rachas, rivales y reyes del historial gratis.\n"
               "• **Estados vecinos**: salud/actividad/poder de estados cercanos.\n"
               "Todo sale de la API gratuita de Whiteout Stats; lo manual solo es "
               "pulsar el botón y confirmar cuando una consulta gasta cuota."),
    "watchlist": ("👀 Guía — Watchlist y escudo",
                  "Agrega por FID (más exacto) o nombre de TKA/ZUO/tka, máximo 12. "
                  "Revisión cada 30 minutos solo si activas los avisos en un canal.\n\n"
                  "El escudo sale de `shield_endtime` del último escaneo de Whiteout Stats: "
                  "si está activo verás hasta cuándo; si ya venció, avisa que cayó; si no hay "
                  "dato, dice **desconocido**, nunca que no tiene escudo. Los datos pueden "
                  "tener hasta ~1 h de retraso, así que el aviso puede llegar tarde: no es "
                  "un radar perfecto en vivo."),
    "cuota": ("📊 Guía — Cuota y costos",
              "Plan gratis: 60 consultas/min y 5,000/día por cuenta de Discord, "
              "compartidas entre TKA bot y ORA TKA si usan la misma cuenta.\n\n"
              "Costos de este menú si activas todo: instalaciones 144/día, watchlist "
              "hasta 576/día (12 FID cada 30 min), uso de API 0. La foto de alianza "
              "completa cuesta 1 por miembro y por eso pide confirmación. "
              "La alerta avisa una vez al día si el saldo diario baja del 20%."),
    "foto": ("📸 Guía — Foto de alianza",
             "Primero se lee el roster para contar miembros y mostrar el costo. "
             "Solo si confirmas se pide el desglose completo (`members_base`), que "
             "cuesta 1 consulta diaria por miembro: TKA ≈97, las 127 cuentas ≈127. "
             "Nunca se hace automático a diario."),
}

def _secrets_db(path=None):
    if not path:
        os.makedirs("db", exist_ok=True)
    conn = sqlite3.connect(path or _USER_LANG_DB, timeout=30.0)
    conn.execute("CREATE TABLE IF NOT EXISTS tka_secrets_config "
                 "(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS tka_watchlist "
                 "(fid INTEGER PRIMARY KEY, label TEXT, added_by INTEGER, "
                 "added_at REAL, last_json TEXT, last_checked REAL)")
    conn.execute("CREATE TABLE IF NOT EXISTS tka_power_snapshots "
                 "(fid INTEGER, ts REAL, total INTEGER, json TEXT, "
                 "PRIMARY KEY (fid, ts))")
    conn.execute("CREATE TABLE IF NOT EXISTS tka_facility_seen "
                 "(fkey TEXT PRIMARY KEY, state TEXT, end_time INTEGER, seen_at REAL)")
    conn.execute("CREATE TABLE IF NOT EXISTS tka_member_snapshot "
                 "(fid INTEGER PRIMARY KEY, nickname TEXT, furnace_lv INTEGER, "
                 "power INTEGER, alliance TEXT, seen_at REAL)")
    conn.execute("CREATE TABLE IF NOT EXISTS tka_progression_snapshots "
                 "(fid INTEGER, ts REAL, power INTEGER, labyrinth INTEGER, "
                 "kills INTEGER, transfer INTEGER, alliance TEXT, "
                 "PRIMARY KEY (fid, ts))")
    conn.execute("CREATE TABLE IF NOT EXISTS tka_weekly_snapshot "
                 "(ts REAL, fid INTEGER, nickname TEXT, furnace_lv INTEGER, "
                 "power INTEGER, alliance TEXT, PRIMARY KEY (ts, fid))")
    return conn

def _secrets_config_get(key, default=""):
    try:
        with closing(_secrets_db()) as conn:
            row = conn.execute("SELECT value FROM tka_secrets_config WHERE key=?",
                               (key,)).fetchone()
            conn.commit()
        return row[0] if row and row[0] is not None else default
    except sqlite3.Error:
        return default

def _secrets_config_set(key, value):
    try:
        with closing(_secrets_db()) as conn:
            conn.execute("INSERT OR REPLACE INTO tka_secrets_config VALUES (?,?)",
                         (key, str(value)))
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("Settings Secrets: no se pudo guardar %s: %s", key, exc)

def _shield_state(player, now=None):
    """('on'|'off'|'unknown', end_ts|None) desde shield_endtime.
    'unknown' = ciudad no escaneada, nunca 'sin escudo'."""
    dt = _parse_ts((player or {}).get("shield_endtime"))
    if dt is None:
        return "unknown", None
    now = now or datetime.now(timezone.utc)
    return ("on" if dt > now else "off"), int(dt.timestamp())

def _watch_snapshot(player, fid):
    alliance = player.get("alliance") or {}
    state, end_ts = _shield_state(player)
    return {
        "fid": int(fid), "name": player.get("nick_name") or str(fid),
        "kid": player.get("kid"), "alliance": alliance.get("abbr") or "",
        "furnace": player.get("furnace_level"), "power": _int0(player.get("power")),
        "shield": state, "shield_end": end_ts,
        "x": player.get("x"), "y": player.get("y"),
    }

def _watch_diff(old, new):
    """Líneas de cambio entre dos snapshots de watchlist; [] si nada cambió.
    El escudo desconocido nunca se anuncia como caída."""
    if not old:
        return []
    lines = []
    name = new.get("name") or new.get("fid")
    if old.get("name") != new.get("name"):
        lines.append(f"✏️ **{old.get('name')}** ahora es **{name}**")
    if old.get("kid") != new.get("kid"):
        lines.append(f"🌍 **{name}** cambió de estado {old.get('kid')} → {new.get('kid')}")
    if (old.get("alliance") or "") != (new.get("alliance") or ""):
        lines.append(f"🏰 **{name}** cambió de alianza [{old.get('alliance') or '—'}] → [{new.get('alliance') or '—'}]")
    if old.get("furnace") != new.get("furnace"):
        lines.append(f"🔥 **{name}** horno {_furnace(old.get('furnace'))} → {_furnace(new.get('furnace'))}")
    if old.get("shield") == "on" and new.get("shield") == "off":
        lines.append(f"🛡️⚠️ **{name}** se quedó SIN escudo (vencía <t:{old.get('shield_end')}:R>) "
                     f"en ({new.get('x')}, {new.get('y')}) · dato con hasta ~1 h de retraso")
    elif old.get("shield") == "off" and new.get("shield") == "on":
        lines.append(f"🛡️ **{name}** volvió a ponerse escudo hasta <t:{new.get('shield_end')}:R>")
    return lines

def _facility_key(kid, f):
    return f"{kid}:{f.get('x')}:{f.get('y')}:{f.get('name')}"

def _facility_alerts(facs, seen, kid=DEFAULT_KID, now_ts=None):
    """(líneas, nuevo_seen): vulnerables nuevas o protección que vence <1 h.
    `seen` es {fkey: (state, end_time)} de la revisión anterior."""
    now_ts = now_ts or int(time.time())
    lines, new_seen = [], {}
    for f in facs or []:
        if not isinstance(f, dict):
            continue
        key = _facility_key(kid, f)
        state = f.get("state") or ("vulnerable" if f.get("is_vulnerable") else "?")
        end = _int0(f.get("end_time")) or None
        new_seen[key] = (state, end)
        prev = seen.get(key)
        vulnerable = state == "vulnerable" or bool(f.get("is_vulnerable"))
        if vulnerable and (prev is None or prev[0] != "vulnerable"):
            if prev is not None:  # la primera revisión solo siembra, no spamea
                lines.append(f"⚔️ Entró vulnerable: {_facility_line(f)}")
        elif state == "protected" and end and 0 < end - now_ts <= 3600:
            if prev is None or not (prev[1] and 0 < prev[1] - now_ts <= 3600):
                if prev is not None:
                    lines.append(f"⏳ Sale de protección en <1 h: {_facility_line(f)}")
    return lines, new_seen

def _api_alert_needed(data, threshold_pct=20):
    daily = (data or {}).get("daily") or {}
    limit, remaining = _int0(daily.get("limit")), daily.get("remaining")
    if not limit or remaining is None:
        return False
    return _int0(remaining) * 100 <= limit * threshold_pct

def _compare_breakdown_embed(name1, data1, name2, data2):
    embed = _card(f"⚖️ Desglose comparado — {name1} vs {name2}")
    s1 = (data1 or {}).get("stats") or {}
    s2 = (data2 or {}).get("stats") or {}
    lines, wins1, wins2 = [], 0, 0
    for key, label in _POWER_STATS:
        v1 = (s1.get(key) or {}).get("value") if isinstance(s1.get(key), dict) else None
        v2 = (s2.get(key) or {}).get("value") if isinstance(s2.get(key), dict) else None
        if v1 is None and v2 is None:
            continue
        mark = "🤝"
        if _int0(v1) > _int0(v2):
            mark, wins1 = f"⬅️ {name1}", wins1 + 1
        elif _int0(v2) > _int0(v1):
            mark, wins2 = f"➡️ {name2}", wins2 + 1
        lines.append(f"{label}: **{_power(v1)}** vs **{_power(v2)}** · {mark}")
    embed.description = "\n".join(lines) if lines else "Whiteout Stats aún no recogió el desglose de alguno de los dos; inténtalo en unos minutos."
    if lines:
        embed.add_field(name="🏆 Apartados ganados",
                        value=f"{name1}: **{wins1}** · {name2}: **{wins2}**", inline=False)
    return embed

def _member_field(member, *keys):
    """Campo de un miembro members_base/roster en formas plausibles."""
    if not isinstance(member, dict):
        return None
    sources = [member]
    for nest in ("player", "base", "chief"):
        if isinstance(member.get(nest), dict):
            sources.append(member[nest])
    for src in sources:
        for key in keys:
            value = src.get(key)
            if value is None or value == "":
                continue
            # En campos de poder un 0 no gana sobre el dato real que
            # venga en otro campo/dict anidado (caso TheCat).
            if key in _RANK_POWER_KEYS and not _positive_number(value):
                continue
            return value
    return None


def _member_stats(member):
    if not isinstance(member, dict):
        return {}
    for src in (member, member.get("player") or {}, member.get("base") or {}):
        if isinstance(src, dict) and isinstance(src.get("stats"), dict):
            return src["stats"]
    return {}


def _alliance_deep_embed(tag, kid, members):
    """Alianza profunda desde members_base (API gratuita, costo por miembro)."""
    members = [m for m in (members or []) if isinstance(m, dict)]
    embed = _card(f"🔬 Alianza profunda [{tag}] — Estado {kid}")
    if not members:
        embed.description = "Sin miembros en la respuesta de Whiteout Stats."
        return embed
    powers = sorted((_int0(_member_field(m, "power", "total_power"))
                     for m in members), reverse=True)
    total = sum(powers)
    median = powers[len(powers) // 2] if len(powers) % 2 else \
        (powers[len(powers) // 2 - 1] + powers[len(powers) // 2]) // 2
    _field(embed, "Miembros", len(members))
    _field(embed, "Poder total", _power(total))
    _field(embed, "Medio / mediana",
           f"{_power(total // len(members))} / {_power(median)}")
    if total:
        _field(embed, "Concentración",
               " · ".join(f"top {n}: {_pct(sum(powers[:n]), total)}"
                          for n in (5, 10) if len(powers) >= n))
    furnaces, ranks, shields_on, shields_known = {}, {}, 0, 0
    kills = 0
    for m in members:
        f = _furnace(_member_field(m, "furnace_level", "furnace"))
        furnaces[f] = furnaces.get(f, 0) + 1
        r = _member_field(m, "alliance_rank", "rank", "role", "office")
        if r is not None:
            label = f"R{r}" if str(r).isdigit() else str(r)
            ranks[label] = ranks.get(label, 0) + 1
        kills += _int0(_member_field(m, "kills"))
        player = m.get("player") if isinstance(m.get("player"), dict) else m
        state, _end = _shield_state(player)
        if state != "unknown":
            shields_known += 1
            shields_on += state == "on"
    embed.add_field(name="🔥 Hornos", value=" · ".join(
        f"{k}: {v}" for k, v in sorted(furnaces.items(),
                                       key=lambda kv: -kv[1])[:8]), inline=False)
    if ranks:
        embed.add_field(name="🎖️ Rangos", value=" · ".join(
            f"{k}: {v}" for k, v in sorted(ranks.items())), inline=False)
    if kills:
        _field(embed, "Kills totales", _power(kills))
        if total:
            _field(embed, "Kills / poder", f"{kills / total:.3f}")
    if shields_known:
        _field(embed, "🛡️ Escudos activos",
               f"{shields_on}/{shields_known} con dato "
               f"({_pct(shields_on, shields_known)})")
    agg = {}
    for m in members:
        for key, _label in _POWER_STATS:
            item = _member_stats(m).get(key)
            if isinstance(item, dict) and item.get("value") is not None:
                agg[key] = agg.get(key, 0) + _int0(item.get("value"))
    if agg:
        embed.add_field(name="⚔️ Desglose agregado", value=" · ".join(
            f"{label}: {_power(agg[key])}" for key, label in _POWER_STATS
            if key in agg), inline=False)
    ordered = sorted(members, key=lambda m: _int0(
        _member_field(m, "power", "total_power")), reverse=True)
    embed.add_field(name="🔝 Más fuertes", value="\n".join(
        f"**{_member_field(m, 'nick_name', 'name') or '?'}** — "
        f"{_power(_member_field(m, 'power', 'total_power'))}" for m in ordered[:5]),
        inline=False)
    embed.add_field(name="🔻 Más débiles", value="\n".join(
        f"**{_member_field(m, 'nick_name', 'name') or '?'}** — "
        f"{_power(_member_field(m, 'power', 'total_power'))}"
        for m in reversed(ordered[-5:])), inline=False)
    embed.add_field(name="ℹ️", value="Datos de Whiteout Stats (API gratuita); "
                    "la consulta costó ~1 diaria por miembro.", inline=False)
    return embed


def _ranking_search(rows, query):
    """(posición 1-based, nombre, score, brecha_al_de_arriba) o None."""
    q = (query or "").strip().lower()
    if not q or q == "-":
        return None
    parsed = []
    for row in rows or []:
        item = _rank_row(row)
        if item:
            parsed.append((item[0], _int0(item[1]), row))
    for i, (name, score, row) in enumerate(parsed):
        ids = {str(row.get(k)) for k in ("uid", "chief_id", "aid", "fid")
               if isinstance(row, dict) and row.get(k) is not None}
        if q == name.lower() or q in name.lower() or q in ids:
            gap = parsed[i - 1][1] - score if i else 0
            return (i + 1, name, score, gap)
    return None


def _facility_timeline_embed(kid, facs, now_ts=None):
    """Instalaciones por vencimiento, control y buffs por alianza."""
    facs = [f for f in (facs or []) if isinstance(f, dict)]
    embed = _card(f"⏳ Instalaciones por vencimiento — Estado {kid}")
    if not facs:
        embed.description = "Sin instalaciones en la respuesta."
        return embed
    owners, buffs, level34 = {}, {}, {}
    for f in facs:
        abbr = ((f.get("owner") or {}).get("abbr") or "sin dueño")
        owners[abbr] = owners.get(abbr, 0) + 1
        if _int0(f.get("level")) >= 3:
            level34[abbr] = level34.get(abbr, 0) + 1
        buff = f.get("buff") or {}
        if buff.get("name"):
            buffs.setdefault(abbr, set()).add(
                str(buff["name"]) + (f" +{buff['pct']}%" if buff.get("pct") is not None else ""))
    embed.add_field(name="🏰 Control", value=" · ".join(
        f"[{k}] {v} ({_pct(v, len(facs))})" for k, v in
        sorted(owners.items(), key=lambda kv: -kv[1])[:8]), inline=False)
    if level34:
        embed.add_field(name="⭐ Nivel 3-4 por dueño", value=" · ".join(
            f"[{k}] {v}" for k, v in sorted(level34.items(),
                                            key=lambda kv: -kv[1])[:8]), inline=False)
    if buffs:
        embed.add_field(name="✨ Buffs por alianza (nombres, no suma garantizada)",
                        value="\n".join(f"[{k}]: {', '.join(sorted(v)[:6])}"
                                        for k, v in list(buffs.items())[:6]),
                        inline=False)
    upcoming = sorted((f for f in facs if _int0(f.get("end_time"))),
                      key=lambda f: _int0(f.get("end_time")))[:15]
    embed.add_field(name="⏳ Próximas en vencer protección",
                    value="\n".join(_facility_line(f) for f in upcoming)
                    or "Sin vencimientos con fecha.", inline=False)
    vulnerable = [f for f in facs if f.get("is_vulnerable")
                  or f.get("state") == "vulnerable"]
    _field(embed, "⚔️ Vulnerables ahora", len(vulnerable))
    return embed


def _player_percentile_embed(name, player, stats_data, state):
    """Composición de poder y posición; sin inventar mediana ajena."""
    embed = _card(f"📐 Percentiles — {name}")
    stats = (stats_data or {}).get("stats") or {}
    components = [("troop_power", "🪖 Tropas"), ("building_power", "🏠 Edificios"),
                  ("research_power", "🔬 Investigación"),
                  ("hero_total_power", "🦸 Héroes total"),
                  ("chief_gear_power", "🛡️ Equipo del jefe"),
                  ("chief_charm_power", "🔮 Amuletos"),
                  ("pet_power", "🐾 Mascotas"), ("expert_power", "🎓 Expertos")]
    values = [(label, _int0((stats.get(k) or {}).get("value")),
               (stats.get(k) or {}).get("rank"))
              for k, label in components
              if isinstance(stats.get(k), dict)
              and (stats.get(k) or {}).get("value") is not None]
    total = sum(v for _l, v, _r in values)
    if values and total:
        embed.add_field(name="🧩 Composición del desglose", value="\n".join(
            f"{label}: **{_power(v)}** ({_pct(v, total)})"
            + (f" · #{_num(rank)} estado" if rank else "")
            for label, v, rank in sorted(values, key=lambda x: -x[1])),
            inline=False)
        weakest = min(values, key=lambda x: x[1])
        _field(embed, "Apartado más bajo", f"{weakest[0]} · {_pct(weakest[1], total)}")
    else:
        embed.description = "Whiteout Stats aún no recogió el desglose de este jugador."
    power, kills = _int0(player.get("power")), _int0(player.get("kills"))
    if power:
        _field(embed, "⚡ Poder", _power(power))
    if kills and power:
        _field(embed, "⚔️ Kills / poder", f"{kills / power:.3f}")
    registered = _int0((state or {}).get("player_count"))
    ranks = player.get("ranks") if isinstance(player.get("ranks"), dict) else {}
    lines = []
    for key, label in (("power_rank", "poder"), ("kills_rank", "kills"),
                       ("furnace_rank", "horno")):
        rank = _int0(ranks.get(key))
        if rank:
            top = f" · top {_pct(rank, registered)} del estado" if registered else ""
            lines.append(f"{label}: #{rank:,}{top}")
    if lines:
        embed.add_field(name="🏆 Posición en el estado",
                        value=" · ".join(lines), inline=False)
    return embed


def _svs_analytics_embed(kid, data):
    rows = [r for r in ((data or {}).get("svs") or []) if isinstance(r, dict)]
    embed = _card(f"⚔️ Analítica SvS — Estado {kid}")
    if not rows:
        embed.description = "Sin historial SvS registrado."
        return embed
    for key, label in (("prep", "📊 Preparación"), ("castle", "🏰 Castillo")):
        won = sum(r.get(key) == "won" for r in rows)
        lost = sum(r.get(key) == "lost" for r in rows)
        held = sum(r.get(key) == "held" for r in rows)
        decided = won + lost + held
        if decided:
            _field(embed, label, f"{won}G · {lost}P"
                   + (f" · {held} retenidos" if held else "")
                   + f" · {_pct(won + held, decided)} favorable")
        streak, kind = 0, None
        for r in rows:  # la API los manda del más reciente al más viejo
            result = r.get(key)
            if result not in ("won", "lost", "held"):
                break
            fav = result in ("won", "held")
            if kind is None:
                kind, streak = fav, 1
            elif fav == kind:
                streak += 1
            else:
                break
        if streak:
            _field(embed, f"Racha {label.split()[-1].lower()}",
                   f"{streak} {'favorables' if kind else 'perdidos'} seguidos")
    rivals = {}
    for r in rows:
        if r.get("opponent"):
            rivals[str(r["opponent"])] = rivals.get(str(r["opponent"]), 0) + 1
    repeated = [(k, v) for k, v in sorted(rivals.items(), key=lambda kv: -kv[1]) if v > 1]
    if repeated:
        embed.add_field(name="🔁 Rivales repetidos", value=" · ".join(
            f"#{k} ×{v}" for k, v in repeated[:8]), inline=False)
    kings = []
    for r in rows:
        king = r.get("king") or {}
        if king.get("name") and king["name"] not in kings:
            kings.append(king["name"])
    if kings:
        embed.add_field(name="👑 Reyes/presidentes registrados",
                        value=" · ".join(kings[:10]), inline=False)
    scores = [_int0(r.get("prep_score")) for r in rows
              if r.get("prep_score") is not None]
    if len(scores) >= 2:
        recent = scores[:max(1, len(scores) // 2)]
        older = scores[len(recent):]
        if older:
            _field(embed, "📈 Puntos prep registrados (media)",
                   f"recientes {_power(sum(recent) // len(recent))} · "
                   f"anteriores {_power(sum(older) // len(older))}")
    embed.add_field(name="ℹ️", value="Historial gratuito de Whiteout Stats; "
                    "SvS en vivo/puntos/rankings es Frosty.", inline=False)
    return embed


def _local_alliance_health():
    """[(tag, miembros, poder_total, poder_medio, horno_máx)] de la base local."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            rows = conn.execute(
                "SELECT alliance, COUNT(*), COALESCE(SUM(power),0), "
                "COALESCE(AVG(power),0), COALESCE(MAX(furnace_lv),0) "
                "FROM users GROUP BY alliance ORDER BY SUM(power) DESC").fetchall()
    except sqlite3.Error:
        return []
    mapping = _alliance_map()
    return [(_alliance_tag(a, mapping), int(n), int(total), int(avg), int(furn))
            for a, n, total, avg, furn in rows]


def _alliance_trend(rows, prev, now_ts):
    """(líneas, guardar_foto) comparando con la foto local de hace ~7 días.

    La base local solo trae la foto actual, así que la tendencia se
    construye guardando una foto en Settings Secrets: la primera vez se
    guarda y se avisa; con foto de 6+ días se muestra el cambio y se
    renueva la foto para el siguiente ciclo. Sin foto vieja no se
    inventa crecimiento.
    """
    current = {tag: [int(n), int(total)] for tag, n, total, _a, _f in rows}
    if not isinstance(prev, dict) or not prev.get("rows"):
        return (["📸 Foto guardada hoy; la tendencia saldrá al comparar "
                 "dentro de ~7 días."], True)
    age_days = (now_ts - float(prev.get("ts") or now_ts)) / 86400
    if age_days < 6:
        return ([f"📸 Foto de hace {age_days:.1f} días; tendencia completa "
                 f"a los ~7 días."], False)
    lines = []
    for tag, (n, total) in current.items():
        old = (prev.get("rows") or {}).get(tag)
        if not old:
            lines.append(f"**[{tag}]** nueva en la foto · {n} miembros · "
                         f"{_power(total)}")
            continue
        old_n, old_total = int(old[0]), int(old[1])
        pct = f" ({(total - old_total) / old_total * 100:+.2f}%)" if old_total else ""
        lines.append(f"**[{tag}]** miembros {old_n}→{n} ({n - old_n:+d}) · "
                     f"poder {_power(old_total)}→{_power(total)}{pct}")
    return (lines, True)

def _weekly_local_counts(days=7):
    """Conteos locales medibles de la semana; {} si la DB no está."""
    out = {}
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            out["members"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            out["power"] = conn.execute(
                "SELECT COALESCE(SUM(power),0) FROM users").fetchone()[0]
    except sqlite3.Error:
        pass
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        with closing(sqlite3.connect("db/changes.sqlite", timeout=30.0)) as conn:
            out["name_changes"] = conn.execute(
                "SELECT COUNT(*) FROM nickname_changes WHERE change_date >= ?",
                (since,)).fetchone()[0]
    except sqlite3.Error:
        pass
    return out

def _local_member_rows():
    """{fid: (nickname, furnace_lv, power, alliance)} de la base local."""
    try:
        with closing(sqlite3.connect("db/users.sqlite", timeout=30.0)) as conn:
            rows = conn.execute(
                "SELECT fid, nickname, furnace_lv, power, alliance FROM users").fetchall()
        return {int(fid): (str(name or fid), int(furn or 0), int(power or 0),
                           str(alliance or "")) for fid, name, furn, power, alliance in rows}
    except (sqlite3.Error, TypeError, ValueError):
        return {}

def _member_change_lines(old, new):
    """Cambios de nombre/horno entre fotos locales; [] si old es siembra."""
    if not old:
        return []
    lines = []
    for fid in sorted(set(old) & set(new)):
        o_name, o_furn, _o_power, _o_all = old[fid]
        n_name, n_furn, _n_power, _n_all = new[fid]
        if o_name != n_name:
            lines.append(f"✏️ **{o_name}** ahora es **{n_name}** (`{fid}`)")
        if n_furn > o_furn:
            lines.append(f"🔥 **{n_name}** subió horno {_furnace(o_furn)} → {_furnace(n_furn)} (`{fid}`)")
    return lines

def _member_snapshot_load():
    try:
        with closing(_secrets_db()) as conn:
            rows = conn.execute(
                "SELECT fid, nickname, furnace_lv, power, alliance "
                "FROM tka_member_snapshot").fetchall()
            conn.commit()
        return {int(fid): (str(name or fid), int(furn or 0), int(power or 0),
                           str(alliance or "")) for fid, name, furn, power, alliance in rows}
    except (sqlite3.Error, TypeError, ValueError):
        return {}

def _member_snapshot_save(rows):
    try:
        with closing(_secrets_db()) as conn:
            conn.execute("DELETE FROM tka_member_snapshot")
            conn.executemany(
                "INSERT INTO tka_member_snapshot VALUES (?,?,?,?,?,?)",
                [(fid, name, furn, power, alliance, time.time())
                 for fid, (name, furn, power, alliance) in rows.items()])
            conn.commit()
    except sqlite3.Error:
        pass

def _weekly_snapshot_maybe_save(rows, now_ts=None):
    """Guarda foto semanal si la última tiene 6+ días. Devuelve ts o None."""
    now_ts = now_ts or time.time()
    if not rows:
        return None
    try:
        with closing(_secrets_db()) as conn:
            last = conn.execute(
                "SELECT MAX(ts) FROM tka_weekly_snapshot").fetchone()[0]
            if last and now_ts - float(last) < 6 * 86400:
                conn.commit()
                return None
            conn.executemany(
                "INSERT OR REPLACE INTO tka_weekly_snapshot VALUES (?,?,?,?,?,?)",
                [(now_ts, fid, name, furn, power, alliance)
                 for fid, (name, furn, power, alliance) in rows.items()])
            conn.execute("DELETE FROM tka_weekly_snapshot WHERE ts < ?",
                         (now_ts - 35 * 86400,))
            conn.commit()
        return now_ts
    except sqlite3.Error:
        return None

def _weekly_previous_snapshot(now_ts=None):
    """Foto semanal de hace 6+ días más reciente: (ts, {fid: fila}) o (None, {})."""
    now_ts = now_ts or time.time()
    try:
        with closing(_secrets_db()) as conn:
            row = conn.execute(
                "SELECT MAX(ts) FROM tka_weekly_snapshot WHERE ts <= ?",
                (now_ts - 6 * 86400,)).fetchone()
            ts = row[0] if row else None
            if not ts:
                conn.commit()
                return None, {}
            rows = conn.execute(
                "SELECT fid, nickname, furnace_lv, power, alliance "
                "FROM tka_weekly_snapshot WHERE ts=?", (ts,)).fetchall()
            conn.commit()
        return float(ts), {int(fid): (str(name or fid), int(furn or 0),
                                      int(power or 0), str(alliance or ""))
                           for fid, name, furn, power, alliance in rows}
    except (sqlite3.Error, TypeError, ValueError):
        return None, {}

def _weekly_diff_lines(old, new):
    """Altas/bajas, quién subió más y quién no creció, entre dos fotos."""
    if not old or not new:
        return []
    altas = sorted(set(new) - set(old))
    bajas = sorted(set(old) - set(new))
    lines = [f"🟢 Altas: **{len(altas)}**" + (
        " · " + ", ".join(new[f][0] for f in altas[:8]) if altas else ""),
             f"🔴 Bajas: **{len(bajas)}**" + (
        " · " + ", ".join(old[f][0] for f in bajas[:8]) if bajas else "")]
    gains = sorted(((new[f][2] - old[f][2], f) for f in set(old) & set(new)),
                   reverse=True)
    top = [f"**{new[f][0]}** +{_power(gain)}" for gain, f in gains[:5] if gain > 0]
    if top:
        lines.append("📈 Subieron más: " + " · ".join(top))
    stuck = [new[f][0] for gain, f in gains if gain <= 0][:8]
    if stuck:
        lines.append(f"⏸️ Sin crecer ({len([g for g, _ in gains if g <= 0])}): "
                     + ", ".join(stuck))
    return lines

def _weekly_gift_counts(days=7):
    """Códigos/canales de la semana desde giftcode.sqlite; {} si no está.

    Solo lee: no toca la fuente de códigos ni el Concierge."""
    out = {}
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        with closing(sqlite3.connect("db/giftcode.sqlite", timeout=30.0)) as conn:
            out["codes"] = conn.execute(
                "SELECT COUNT(*) FROM gift_codes WHERE date >= ?", (since,)).fetchone()[0]
            rows = conn.execute(
                "SELECT status, COUNT(*) FROM user_giftcodes "
                "WHERE last_attempt_at >= ? GROUP BY status", (since,)).fetchall()
        ok = {"SUCCESS", "RECEIVED", "SAME TYPE EXCHANGE"}
        out["redeemed"] = sum(n for status, n in rows if status in ok)
        out["failed"] = sum(n for status, n in rows if status not in ok)
        out["fail_statuses"] = {str(s): int(n) for s, n in rows if s not in ok}
    except sqlite3.Error:
        pass
    return out

def _process_memory_mb():
    try:
        for line in open("/proc/self/status", encoding="utf-8"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None

def _recent_error_count(hours=24):
    """Errores recientes en log/*.log por marcas de tiempo; None si no hay log."""
    import glob as _glob
    cutoff = datetime.now() - timedelta(hours=hours)
    total, seen = 0, False
    for path in _glob.glob("log/*.log"):
        try:
            if datetime.fromtimestamp(os.path.getmtime(path)) < cutoff:
                continue
            seen = True
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*"
                                 r"\b(ERROR|CRITICAL)\b", line)
                    if m and datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") >= cutoff:
                        total += 1
        except OSError:
            continue
    return total if seen else None


class _SecretsModal(discord.ui.Modal):
    """Modal genérico del menú: campos de texto y handler del cog."""
    def __init__(self, cog, owner_id, title, fields, handler):
        super().__init__(title=title[:45], timeout=menu_timeout())
        self.cog, self.owner_id, self.handler = cog, owner_id, handler
        self.inputs = {}
        for field in fields:
            key, label, placeholder = field[:3]
            item = discord.ui.TextInput(label=label[:45], placeholder=placeholder[:100],
                                        required=len(field) < 4 or field[3],
                                        max_length=100)
            self.inputs[key] = item
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        values = {k: str(v.value).strip() for k, v in self.inputs.items()}
        await getattr(self.cog, self.handler)(interaction, values)

class SettingsSecretsView(discord.ui.View):
    """Menú grande Settings Secrets: desplegable + botones por sección."""
    def __init__(self, cog, owner_id, page="inicio"):
        super().__init__(timeout=menu_timeout())
        self.cog, self.owner_id, self.page = cog, owner_id, page
        select = discord.ui.Select(
            placeholder="Elige una sección de Settings Secrets…",
            options=[discord.SelectOption(label=label, value=value,
                                          description=desc,
                                          default=(value == page))
                     for value, label, desc in _SECRETS_PAGES],
            row=0)
        select.callback = self._on_select
        self.add_item(select)
        for label, action, style in self._buttons_for(page):
            btn = discord.ui.Button(label=label, style=style, row=1)
            btn.callback = self._make_callback(action)
            self.add_item(btn)

    @staticmethod
    def _buttons_for(page):
        primary, secondary, danger = (discord.ButtonStyle.primary,
                                      discord.ButtonStyle.secondary,
                                      discord.ButtonStyle.danger)
        back = ("Back", "inicio", secondary)
        return {
            "inicio": [("📖 Guía", "guia", primary), ("👀 Watchlist", "watchlist", primary),
                       ("🗓️ Resumen", "resumen", secondary)],
            "guia": [("👀 Watchlist/Escudo", "guia_watchlist", primary),
                     ("📊 Cuota", "guia_cuota", secondary), back],
            "instalaciones": [("⚔️ Vulnerables ahora", "fac_now", primary), ("⏳ Por vencimiento", "fac_timeline", primary),
                              ("🔔 Avisos aquí", "fac_toggle", secondary), back],
            "comparar": [("⚖️ Comparar dos", "cmp_modal", primary), back],
            "foto": [("📸 Pedir foto", "foto_modal", primary), back],
            "salud": [("🔄 Actualizar", "salud", primary), back],
            "cuota": [("📊 Ver uso", "cuota_now", primary),
                      ("🔔 Alerta aquí", "cuota_toggle", secondary), back],
            "historial": [("📈 Ver historial", "hist_modal", primary), back],
            "watchlist": [("➕ Agregar", "watch_add", primary),
                          ("➖ Quitar", "watch_remove", secondary),
                          ("🔄 Revisar ahora", "watch_check", primary),
                          ("🔔 Avisos aquí", "watch_toggle", secondary), back],
            "resumen": [("🗓️ Generar ahora", "resumen_now", primary),
                        ("🔔 Semanal aquí", "resumen_toggle", secondary), back],
            "profunda": [("🔬 Pedir profunda", "profunda_modal", primary), back],
            "rankings": [("🏆 Ver ranking 100", "rank_modal", primary), back],
            "percentiles": [("📐 Ver percentiles", "pct_modal", primary), back],
            "svs": [("⚔️ Analizar historial", "svs_now", primary), back],
            "vecinos": [("🗺️ Ver vecinos", "vecinos_modal", primary), back],
            "avisos": [("🔔 Avisos DM/canal", "member_toggle", primary),
                       ("🔄 Revisar ahora", "member_check", secondary), back],
            "saludbot": [("🩺 Ver salud", "saludbot_now", primary), back],
        }.get(page, [back])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Este menú es de quien lo abrió; abre el tuyo con /settings-secrets.",
                ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction):
        values = (interaction.data or {}).get("values") or []
        if values:
            await self.cog._secrets_show(interaction, values[0])

    def _make_callback(self, action):
        async def callback(interaction: discord.Interaction):
            await self.cog._secrets_action(interaction, action)
        return callback


class _FotoConfirmView(discord.ui.View):
    """Confirmación de costo antes de la foto completa de alianza."""
    def __init__(self, cog, owner_id, kid, tag, n, mode="foto"):
        super().__init__(timeout=confirm_timeout())
        self.cog, self.owner_id, self.kid, self.tag, self.mode = cog, owner_id, kid, tag, mode
        confirm = discord.ui.Button(
            label=f"Sí, gastar ~{n} consultas", style=discord.ButtonStyle.danger, row=0)
        confirm.callback = self._confirm
        self.add_item(confirm)
        back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, row=0)
        back.callback = self._back
        self.add_item(back)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    async def _confirm(self, interaction: discord.Interaction):
        await (self.cog._secrets_profunda_run if self.mode == "profunda" else self.cog._secrets_foto_run)(interaction, self.kid, self.tag)

    async def _back(self, interaction: discord.Interaction):
        await self.cog._secrets_show(interaction, self.mode)

# --- /actualizar-bot: ruta rápida de despliegue en Oracle mini-2 ----------
# El comando NO ejecuta shell ni acepta argumentos libres: solo deja un
# archivo trigger en la raíz del bot. Una unidad systemd path
# (tka-actualizar.path, instalada una vez en mini-2) detecta el archivo
# y corre /usr/local/sbin/actualizar-tka.sh FUERA del proceso del bot,
# así el reinicio de tka-bot no mata la actualización a mitad de camino.
# El script baja GitHub main, respalda, verifica sintaxis, reinicia solo
# tka-bot, revisa logs y revierte si algo falla; deja el resultado en
# .actualizar-resultado.txt para /actualizar-bot estado.
_BOT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_UPDATE_TRIGGER = os.path.join(_BOT_ROOT, ".actualizar-trigger")
_UPDATE_RESULT = os.path.join(_BOT_ROOT, ".actualizar-resultado.txt")


def _update_request_write(user_id: int) -> str:
    """Deja el trigger de actualización (atómico). FileExistsError si
    ya hay una actualización pedida/en curso."""
    if os.path.exists(_UPDATE_TRIGGER):
        raise FileExistsError(_UPDATE_TRIGGER)
    tmp = _UPDATE_TRIGGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(f"requested_by={int(user_id)}\n"
                 f"requested_at={int(time.time())}\n")
    os.replace(tmp, _UPDATE_TRIGGER)
    return _UPDATE_TRIGGER


def _update_result_read() -> str | None:
    try:
        with open(_UPDATE_RESULT, encoding="utf-8") as fh:
            text = fh.read().strip()
        return text or None
    except OSError:
        return None


class _ActualizarConfirmView(discord.ui.View):
    """Confirmación de /actualizar-bot: solo el dueño del bot."""
    def __init__(self, cog, owner_id):
        super().__init__(timeout=confirm_timeout())
        self.cog, self.owner_id = cog, owner_id
        confirm = discord.ui.Button(
            label="Sí, actualizar y reiniciar", style=discord.ButtonStyle.danger, row=0)
        confirm.callback = self._confirm
        self.add_item(confirm)
        cancel = discord.ui.Button(
            label="Cancelar", style=discord.ButtonStyle.secondary, row=0)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    async def _confirm(self, interaction: discord.Interaction):
        await self.cog._actualizar_confirm(interaction)

    async def _cancel(self, interaction: discord.Interaction):
        await interaction.response.edit_message(
            embed=_card("Actualización cancelada",
                        "No se tocó nada; el bot sigue como estaba."),
            view=None)


class _RefreshView(discord.ui.View):
    """Botón Refrescar estilo Oracle en arena/jugador/find/equipo.

    Solo quien pidió la tarjeta puede pulsarlo (cuida la cuota gratis).
    Al pulsar, el cog repite el comando con wait=60 y sin caché local:
    espera la búsqueda en vivo de Whiteout Stats y manda tarjeta nueva
    con su fecha/confianza. La tarjeta vieja queda con el botón
    deshabilitado para no gastar consultas repetidas."""
    def __init__(self, cog, command, jugador, owner_id, lang="es"):
        super().__init__(timeout=900)
        self.cog, self.command = cog, command
        self.jugador, self.owner_id, self.lang = jugador, owner_id, lang
        btn = discord.ui.Button(
            label="🔄 Refrescar", style=discord.ButtonStyle.primary, row=0)
        btn.callback = self._click
        self.add_item(btn)

    async def _click(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Solo quien pidió esta tarjeta puede refrescarla "
                "(cuida la cuota gratuita). Pide tu propia tarjeta y "
                "ahí sí podrás refrescar.", ephemeral=True)
            return
        await self.cog._do_refresh(interaction, self)



class _PlayerMenuView(discord.ui.View):
    """Menú desplegable estilo Oracle para /perfil.

    Cambiar de página edita la misma tarjeta con datos ya pedidos
    (no gasta cuota); solo Refrescar vuelve a consultar, y solo quien
    pidió la tarjeta puede refrescarla."""
    def __init__(self, cog, ctx, page="overview"):
        super().__init__(timeout=900)
        self.cog, self.ctx, self.page = cog, ctx, page
        select = discord.ui.Select(
            placeholder="Overview",
            options=[
                discord.SelectOption(label=label, value=value,
                                     description=desc,
                                     default=(value == page))
                for value, label, desc in PLAYER_MENU_PAGES
            ], row=0)
        select.callback = self._on_select
        self.add_item(select)
        # Botones estilo Oracle bajo la tarjeta: estado, alianza,
        # mapa e isla. Sin pago; mapa/isla usan datos ya pedidos.
        p = ctx.get("player") or {}
        alliance = _alliance_dict(p)
        buttons = [
            (f"S{p.get('kid', '—')}", "state"),
            (f"[{(alliance.get('abbr')
                   or (ctx.get('back_alliance') or {}).get('tag')
                   or '—')}] Alliance", "alliance"),
            ("Locate on map", "map"),
            ("Island", "island"),
        ]
        for label, action in buttons:
            b = discord.ui.Button(
                label=label[:80], style=discord.ButtonStyle.secondary, row=1)
            b.callback = self._make_button(action)
            self.add_item(b)
        btn = discord.ui.Button(
            label="🔄 Refrescar", style=discord.ButtonStyle.primary, row=2)
        btn.callback = self._on_refresh
        self.add_item(btn)
        self.add_item(discord.ui.Button(
            label="Whiteout Stats web", style=discord.ButtonStyle.link,
            url=WHITEOUT_WEB, row=2))
        self.add_item(discord.ui.Button(
            label="Compare web", style=discord.ButtonStyle.link,
            url=WHITEOUT_COMPARE_WEB, row=2))
        if ctx.get("back_alliance"):
            back = discord.ui.Button(
                label="← Alianza", style=discord.ButtonStyle.secondary,
                row=2)
            back.callback = self._on_back
            self.add_item(back)

    def _make_button(self, action):
        async def _cb(interaction: discord.Interaction):
            await self.cog._perfil_button(interaction, self, action)
        return _cb

    async def _on_select(self, interaction: discord.Interaction):
        page = interaction.data["values"][0]
        await self.cog._perfil_show(interaction, self, page)

    async def _on_back(self, interaction: discord.Interaction):
        await self.cog._player_back(interaction, self)

    async def _on_refresh(self, interaction: discord.Interaction):
        if interaction.user.id != self.ctx.get("owner_id"):
            await interaction.response.send_message(
                "Solo quien pidió esta tarjeta puede refrescarla "
                "(cuida la cuota gratuita).", ephemeral=True)
            return
        await self.cog._perfil_refresh(interaction, self)

class _StateMenuView(discord.ui.View):
    """Menú desplegable estilo Oracle + Info/Mapa para /estado.

    Overview/State vs State/Boards/Alliances/Furnace/Furnace
    history/Activity con datos gratis; sin Events/Prep/World chat
    de pago. Boards trae selector de tablero; Alliances lista
    paginada + "Open an alliance".
    """
    def __init__(self, cog, ctx, page="overview", alliance_page=0,
                 board_key=None):
        super().__init__(timeout=900)
        self.cog, self.ctx, self.page = cog, ctx, page
        self.alliance_page = alliance_page
        self.board_key = board_key or ctx.get("board_key") or "personal_power"
        select = discord.ui.Select(
            placeholder=dict((v, label) for v, label, _d
                             in STATE_MENU_PAGES).get(page, "Overview"),
            options=[discord.SelectOption(label=label, value=value,
                                          description=desc,
                                          default=(value == page))
                     for value, label, desc in STATE_MENU_PAGES], row=0)
        select.callback = self._on_select
        self.add_item(select)
        for label, value in (("State info", "overview"), ("State map", "map")):
            b = discord.ui.Button(
                label=label,
                style=(discord.ButtonStyle.primary if value == page
                       else discord.ButtonStyle.secondary), row=1)
            b.callback = self._make(value)
            self.add_item(b)
        self.add_item(discord.ui.Button(
            label="Top 100 web", style=discord.ButtonStyle.link,
            url=WHITEOUT_WEB, row=1))
        self.add_item(discord.ui.Button(
            label="Compare web", style=discord.ButtonStyle.link,
            url=WHITEOUT_COMPARE_WEB, row=1))
        if page == "boards":
            keys = [k for k in _BOARD_LABELS if k in _PLAYER_BOARDS]
            sel = discord.ui.Select(
                placeholder="Open a board", row=2,
                options=[discord.SelectOption(
                    label=_BOARD_LABELS[k][:100], value=k,
                    default=(k == self.board_key)) for k in keys[:25]])
            sel.callback = self._on_board
            self.add_item(sel)
        if page == "alliances":
            rows = ctx.get("alliance_full") or []
            total = max(1, (len(rows) + ALLIANCES_PAGE_SIZE - 1)
                        // ALLIANCES_PAGE_SIZE)
            page_i = min(max(0, alliance_page), total - 1)
            self.alliance_page = page_i
            for label, target in (("«", 0), ("‹", page_i - 1),
                                  (f"{page_i + 1} / {total}", None),
                                  ("›", page_i + 1), ("»", total - 1)):
                b = discord.ui.Button(
                    label=label, style=discord.ButtonStyle.secondary,
                    row=2, disabled=(target is None or target == page_i
                                     or target < 0 or target >= total))
                if target is not None:
                    b.callback = self._make_page(target)
                self.add_item(b)
            chunk = rows[page_i * ALLIANCES_PAGE_SIZE:
                         (page_i + 1) * ALLIANCES_PAGE_SIZE]
            if chunk:
                sel = discord.ui.Select(
                    placeholder="Open an alliance", row=3,
                    options=[discord.SelectOption(
                        label=f"[{r['abbr']}] {r['name']}"[:100],
                        value=str(r["abbr"])[:100],
                        description=(
                            f"{_power(r.get('power'))}"
                            + (f" · {_num(r['members'])} members"
                               if r.get("members") is not None else "")
                            + (f" · {_power(r['kills'])} kills"
                               if r.get("kills") is not None else "")
                        )[:100]) for r in chunk])
                sel.callback = self._on_open_alliance
                self.add_item(sel)

        if page == "svs":
            battles = _svs_castle_battles(ctx["kid"], ctx.get("history"))
            if battles:
                current = ctx.get("svs_battle_id") or battles[0]["id"]
                opts = [discord.SelectOption(
                    label=f"{b['date']} · vs S{b['opponent']} · {b['result']}"[:100],
                    value=b["id"], default=(b["id"] == current)) for b in battles[:25]]
                sel = discord.ui.Select(placeholder="Abrir batalla del castillo", options=opts, row=2)
                sel.callback = self._on_svs_battle; self.add_item(sel)
                battle = next((b for b in battles if b["id"] == current), battles[0])
                perspective = int(ctx.get("svs_perspective") or ctx["kid"])
                other = battle["opponent"] if perspective == ctx["kid"] else ctx["kid"]
                for label, action in (("Última batalla", "latest"),
                                      (f"Ver como S{other}", "perspective"),
                                      (f"Abrir S{ctx['kid']}", "open_home"),
                                      (f"Abrir S{battle['opponent']}", "open_opponent")):
                    b = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=3)
                    b.callback = self._make_svs_action(action); self.add_item(b)
        if page == "prep":
            seasons=_svs_prep_seasons(ctx["kid"])
            if seasons:
                current=int(ctx.get("prep_season") or seasons[0]["season"])
                opts=[discord.SelectOption(label=f"Season {x['season']} · vs S{x['opponent']}",value=str(x["season"]),description=f"{_prep_short(x['left'])} vs {_prep_short(x['right'])}",default=x["season"]==current) for x in seasons[:25]]
                sel=discord.ui.Select(placeholder="Abrir temporada de preparación",options=opts,row=2);sel.callback=self._on_prep_season;self.add_item(sel)
                season=next((x for x in seasons if x["season"]==current),seasons[0])
                for label,action in ((f"Abrir S{ctx['kid']}","open_home"),(f"Abrir S{season['opponent']}","open_opponent")):
                    b=discord.ui.Button(label=label,style=discord.ButtonStyle.secondary,row=3);b.callback=self._make_prep_action(action);self.add_item(b)
        if page == "events" and ctx.get("event_list"):
            opts=[]
            for r in ctx["event_list"][:25]:
                val=f"{r.get('slug')}|{r.get('date_key')}"
                opts.append(discord.SelectOption(label=_event_label(r)[:100],value=val[:100],description=str(r.get('date_key') or '')[:100],default=(val==ctx.get('event_key'))))
            if opts:
                sel=discord.ui.Select(placeholder="Open an event",options=opts,row=2);sel.callback=self._on_event;self.add_item(sel)
            boards=ctx.get("event_boards") or []
            if boards:
                sel=discord.ui.Select(placeholder="Open event board",row=3,options=[discord.SelectOption(label=str(b)[:100],value=str(b)[:100],default=(str(b)==ctx.get('event_board','overall'))) for b in boards[:25]]);sel.callback=self._on_event_board;self.add_item(sel)
        if page == "transfers":
            months=ctx.get("transfer_months") or []
            if months:
                sel=discord.ui.Select(placeholder="Open transfer month",row=2,options=[discord.SelectOption(label=str(r.get('name') or r.get('month'))[:100],value=str(r.get('month'))[:100],default=(str(r.get('month'))==str(ctx.get('transfer_month')))) for r in months[:25] if r.get('month')]);sel.callback=self._on_transfer_month;self.add_item(sel)
            for label,val in (("Entraron","in"),("Salieron","out"),("Grupo","group")):
                b=discord.ui.Button(label=label,style=(discord.ButtonStyle.primary if ctx.get('transfer_dir','in')==val else discord.ButtonStyle.secondary),row=3);b.callback=self._make_transfer_dir(val);self.add_item(b)
        if page == "facilities":
            for label,val in (("Vulnerables","vulnerables"),("Nivel","nivel"),("Dueño","dueno"),("Timers","timers")):
                b=discord.ui.Button(label=label,style=(discord.ButtonStyle.primary if ctx.get('facility_filter','vulnerables')==val else discord.ButtonStyle.secondary),row=2);b.callback=self._make_facility_filter(val);self.add_item(b)
    async def _on_svs_battle(self, interaction):
        self.ctx["svs_battle_id"] = interaction.data["values"][0]
        self.ctx["svs_perspective"] = self.ctx["kid"]
        await self.cog._estado_show(interaction, self, "svs")
    def _make_svs_action(self, action):
        async def _cb(interaction):
            battles = _svs_castle_battles(self.ctx["kid"], self.ctx.get("history"))
            if not battles:
                await interaction.response.send_message("Sin batallas verificadas para este estado.", ephemeral=True); return
            current = next((b for b in battles if b["id"] == self.ctx.get("svs_battle_id")), battles[0])
            if action == "latest":
                self.ctx["svs_battle_id"] = battles[0]["id"]; self.ctx["svs_perspective"] = self.ctx["kid"]
                await self.cog._estado_show(interaction, self, "svs")
            elif action == "perspective":
                self.ctx["svs_perspective"] = current["opponent"] if int(self.ctx.get("svs_perspective") or self.ctx["kid"]) == self.ctx["kid"] else self.ctx["kid"]
                await self.cog._estado_show(interaction, self, "svs")
            else:
                target = self.ctx["kid"] if action == "open_home" else current["opponent"]
                await self.cog._estado_open_state(interaction, self, target)
        return _cb
    async def _on_prep_season(self, interaction):
        self.ctx["prep_season"]=int(interaction.data["values"][0])
        await self.cog._estado_show(interaction,self,"prep")
    def _make_prep_action(self,action):
        async def _cb(interaction):
            seasons=_svs_prep_seasons(self.ctx["kid"])
            if not seasons:
                await interaction.response.send_message(
                    "Sin temporadas de preparación verificadas para este estado.",
                    ephemeral=True)
                return
            season=next((x for x in seasons if x["season"]==int(self.ctx.get("prep_season") or seasons[0]["season"])),seasons[0])
            target=self.ctx["kid"] if action=="open_home" else season["opponent"]
            await self.cog._estado_open_state(interaction,self,target)
        return _cb
    async def _on_event(self, interaction):
        self.ctx['event_key']=interaction.data['values'][0];self.ctx.pop('event_data',None);self.ctx['event_board']='overall';await self.cog._estado_show(interaction,self,'events')
    async def _on_event_board(self, interaction):
        self.ctx['event_board']=interaction.data['values'][0];await self.cog._estado_show(interaction,self,'events')
    async def _on_transfer_month(self, interaction):
        self.ctx['transfer_month']=interaction.data['values'][0];self.ctx.pop('transfer_data',None);self.ctx.pop('transfer_group_data',None);await self.cog._estado_show(interaction,self,'transfers')
    def _make_transfer_dir(self,val):
        async def _cb(interaction): self.ctx['transfer_dir']=val;await self.cog._estado_show(interaction,self,'transfers')
        return _cb
    def _make_facility_filter(self,val):
        async def _cb(interaction): self.ctx['facility_filter']=val;await self.cog._estado_show(interaction,self,'facilities')
        return _cb
    async def _on_select(self, interaction: discord.Interaction):
        await self.cog._estado_show(
            interaction, self, interaction.data["values"][0])

    async def _on_board(self, interaction: discord.Interaction):
        await self.cog._estado_show(
            interaction, self, "boards",
            board_key=interaction.data["values"][0])

    def _make(self, page):
        async def _cb(interaction: discord.Interaction):
            await self.cog._estado_show(interaction, self, page)
        return _cb

    def _make_page(self, target):
        async def _cb(interaction: discord.Interaction):
            await self.cog._estado_show(
                interaction, self, "alliances", alliance_page=target)
        return _cb

    async def _on_open_alliance(self, interaction: discord.Interaction):
        await self.cog._estado_open_alliance(
            interaction, self, interaction.data["values"][0])


class _AllianceMenuView(discord.ui.View):
    """Tarjeta de alianza estilo Oracle, solo gratis.

    Pestañas Overview/Members/Boards/Activity/Joined/Furnace/Hive
    map + Open a player + vuelta a estado/alianzas. Sin Prep
    Rating/Snapshots/Notice de pago (se avisa en la tarjeta).
    """
    def __init__(self, cog, actx, page="overview", member_page=0,
                 hive_mode="map"):
        super().__init__(timeout=900)
        # Compatibilidad: llamadas viejas pasaban sort power/furnace.
        if page == "power":
            page = "overview"
        self.cog, self.actx, self.page = cog, actx, page
        self.sort = "furnace" if page == "furnace" else "power"
        self.member_page = member_page
        self.hive_mode = hive_mode
        roster = actx.get("roster_sorted") or []
        options = []
        for i, m in enumerate(roster[:25]):
            fid = _member_field(m, "fid", "id", "chief_id")
            if fid is None:
                continue
            name = _member_field(m, "nick_name", "name") or "?"
            power = _member_field(m, "power", "total_power", "score")
            furnace = _member_field(m, "furnace_level", "furnace")
            options.append(discord.SelectOption(
                label=f"#{i + 1} {name}"[:100], value=str(fid),
                description=f"{_power(power)} · {_furnace(furnace)}"[:100]))
        if options:
            sel = discord.ui.Select(
                placeholder="Open a player...", options=options, row=0)
            sel.callback = self._on_open_player
            self.add_item(sel)
        tabs = (("Overview", "overview"), ("Members", "members"),
                ("Boards", "boards"), ("Activity", "activity"),
                ("Joined", "joined"))
        for label, action in tabs:
            b = discord.ui.Button(
                label=label,
                style=(discord.ButtonStyle.primary
                       if action == page else discord.ButtonStyle.secondary),
                row=1)
            b.callback = self._make(action)
            self.add_item(b)
        buttons = (("Furnace", "furnace"), ("Hive map", "hive"),
                   (f"S{actx['kid']}", "state"),
                   ("Alliances", "alliances"))
        if actx.get("back_player"):
            buttons += (("← Jugador", "back_player"),)
        for label, action in buttons:
            b = discord.ui.Button(
                label=label,
                style=(discord.ButtonStyle.primary
                       if action == page else discord.ButtonStyle.secondary),
                row=2)
            b.callback = self._make(action)
            self.add_item(b)
        extra_row = 4 if page in ("members", "hive") else 3
        for label, action in (("Eventos", "events"),
                              ("Composición", "composition"),
                              ("Auditoría", "audit"),
                              ("Historial", "history")):
            b = discord.ui.Button(
                label=label,
                style=(discord.ButtonStyle.primary if action == page
                       else discord.ButtonStyle.secondary), row=extra_row)
            b.callback = self._make(action); self.add_item(b)
        if page != "hive":
            self.add_item(discord.ui.Button(
                label="Whiteout Stats web", style=discord.ButtonStyle.link,
                url=WHITEOUT_WEB, row=extra_row))
        if page in ("composition", "audit") and not actx.get(page + "_confirmed"):
            n = int((actx.get("info") or {}).get("count") or len(roster) or 0)
            confirm = discord.ui.Button(
                label=f"Confirmar gasto ~{n}", style=discord.ButtonStyle.danger,
                row=4 if page not in ("members", "hive") else extra_row)
            # En members/hive estas páginas no ocurren; row 4 libre aquí.
            confirm.callback = self._make(page + "_confirm")
            self.add_item(confirm)
        if page in ("members", "hive"):
            total_rows = (len(actx.get("hive_rows") or [])
                          if page == "hive" else len(roster))
            size = HIVE_PAGE_SIZE if page == "hive" else 15
            total = max(1, (total_rows + size - 1) // size)
            page_i = min(max(0, member_page), total - 1)
            self.member_page = page_i
            nav = [("«", 0), ("‹", page_i - 1),
                   (f"{page_i + 1} / {total}", None),
                   ("›", page_i + 1), ("»", total - 1)]
            if page == "hive":
                nav.append(("Hive list" if hive_mode == "map"
                            else "Hive map", "toggle"))
                nav = nav[:5] + [nav[5]] if False else nav
            # Discord: máximo 5 por fila; toggle va en fila 4.
            for label, target in nav[:5]:
                b = discord.ui.Button(
                    label=label, style=discord.ButtonStyle.secondary,
                    row=3, disabled=(target is None or target == page_i
                                     or not isinstance(target, int)
                                     or target < 0 or target >= total))
                if isinstance(target, int):
                    b.callback = self._make_member_page(target)
                self.add_item(b)
            if page == "hive":
                b = discord.ui.Button(
                    label=("Hive list" if hive_mode == "map"
                           else "Hive map"),
                    style=discord.ButtonStyle.secondary, row=4)
                b.callback = self._make("hive_toggle")
                self.add_item(b)

    def _make(self, action):
        async def _cb(interaction: discord.Interaction):
            await self.cog._alliance_button(interaction, self, action)
        return _cb

    def _make_member_page(self, target):
        async def _cb(interaction: discord.Interaction):
            await self.cog._alliance_button(
                interaction, self, f"page:{target}")
        return _cb

    async def _on_open_player(self, interaction: discord.Interaction):
        await self.cog._alliance_open_player(
            interaction, self, interaction.data["values"][0])


class TkaOracle(commands.Cog):
    """Comandos estilo Oracle (jugador, alianza, estado, SvS, mapa)."""

    def __init__(self, bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, int, dict | list | None]] = {}
        self._lock = asyncio.Lock()
        self._last_call = 0.0
        # Idioma por usuario (user_id -> "es"/"en"/"pl"). El dict es solo
        # caché en memoria; la fuente es la tabla tka_user_lang de
        # db/users.sqlite, así el idioma sobrevive a reinicios y a
        # restauraciones de respaldo. Un despliegue nuevo de Render
        # borra la DB entera, así que ahí se pierde igual (como todo).
        self._user_lang: dict[int, str] = {}
        self._langs_loaded = False
        self._started_at = time.time()
        self._pending_member_snapshot = None
        self._refresh_last: dict[tuple, float] = {}
        self._load_user_langs_once()
        try:
            asyncio.get_running_loop()
            self._secrets_fast_loop.start()
            self._secrets_watch_loop.start()
        except RuntimeError:
            pass

    def _load_user_langs_once(self) -> None:
        """Lee tka_user_lang a la caché (una vez por instancia). Si la DB
        no existe todavía (bot recién instalado, DB borrada por un
        despliegue), no pasa nada: se reintenta en la próxima llamada
        a _lang(), por si la DB aparece después."""
        if self._langs_loaded:
            return
        if not os.path.isfile(_USER_LANG_DB):
            return
        try:
            with closing(sqlite3.connect(_USER_LANG_DB, timeout=30.0)) as conn:
                rows = conn.execute(
                    "SELECT user_id, lang FROM tka_user_lang").fetchall()
            for uid, lang in rows:
                if lang in LANGS:
                    self._user_lang[int(uid)] = lang
        except sqlite3.Error:
            # Sin tabla (DB vieja) o DB ilegible: la memoria sigue valiendo.
            pass
        self._langs_loaded = True

    def _save_user_lang(self, uid: int, lang: str) -> None:
        """Guarda el idioma en tka_user_lang (crea la tabla si falta).
        Nunca levanta una excepción: si la DB no se puede escribir, el
        idioma queda solo en la caché de memoria de esta sesión."""
        try:
            os.makedirs(os.path.dirname(_USER_LANG_DB) or ".", exist_ok=True)
            with closing(sqlite3.connect(_USER_LANG_DB, timeout=30.0)) as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS tka_user_lang ("
                    "user_id INTEGER PRIMARY KEY, lang TEXT NOT NULL)")
                conn.execute(
                    "INSERT OR REPLACE INTO tka_user_lang (user_id, lang)"
                    " VALUES (?, ?)", (int(uid), lang))
                conn.commit()
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "TKA Oracle: no se pudo guardar /idioma en la DB: %s", exc)

    def _lang(self, interaction) -> str:
        """Idioma del usuario que pidió el comando; español por defecto.
        Tolerante: en pruebas la interacción falsa no tiene `user`."""
        user = getattr(interaction, "user", None)
        uid = getattr(user, "id", None) if user is not None else None
        if uid is None:
            return "es"
        self._load_user_langs_once()
        return self._user_lang.get(uid, "es")

    def _lang_name(self, interaction) -> str:
        lang = self._lang(interaction)
        return LANG_DISPLAY.get(lang, LANG_DISPLAY["es"]).get(lang, lang)

    # -- sesión y llave --

    def _session_for(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def cog_unload(self):
        self._secrets_fast_loop.cancel()
        self._secrets_watch_loop.cancel()
        if self._session and not self._session.closed:
            await self._session.close()

    @commands.Cog.listener()
    async def on_message(self, message):
        """Respaldo privado si Discord convierte el slash en texto.

        Causa vista el 2026-12-23: en la vista web móvil, /find se
        envió como mensaje plano y TKA bot no respondió (otro bot sí
        reaccionó). Aquí se ejecuta el mismo callback slash y la
        respuesta va por DM; no se publica en canales y no se toca
        ningún registro ni vigilancia de escudo.
        """
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return
        parsed = _parse_plain_slash(getattr(message, "content", ""))
        if not parsed:
            return
        command, argument = parsed
        fake = _PlainSlashInteraction(message)
        try:
            if command in ("find", "jugador") and not argument:
                await fake._dm(content=f"Uso: `/{command} <nombre o FID>` — elige el comando de **TKA bot** en el menú slash o mándamelo así por DM.")
                return
            callback = {
                "find": self.find.callback,
                "jugador": self.jugador.callback,
                "salud-bot": self.salud_bot.callback,
                "settings-secrets": self.settings_secrets.callback,
            }[command]
            if command in ("find", "jugador"):
                await callback(self, fake, jugador=argument)
            else:
                await callback(self, fake)
        except Exception:
            logger.exception("TKA Oracle: respaldo texto /%s falló", command)
            try:
                await fake._dm(content="No pude ejecutar ese comando ahora; inténtalo desde el menú slash eligiendo **TKA bot**.")
            except Exception:
                pass

    def _load_key_sync(self) -> str:
        """Llave de Player Sync (settings DB) o WOS_STATS_KEY. Nunca se registra."""
        try:
            _profile, key = alliance_api_sync.load_connection()
            if key and str(key).strip():
                return str(key).strip()
        except Exception as exc:  # la DB puede no existir en un entorno de pruebas
            logger.warning("TKA Oracle: no se pudo leer la llave de Player Sync: %s", exc)
        return os.environ.get("WOS_STATS_KEY", "").strip()

    async def _key(self) -> str:
        return await asyncio.to_thread(self._load_key_sync)

    # -- HTTP con caché y respeto al límite --

    async def _get(self, path: str, params: dict | None = None, no_cache: bool = False):
        """Devuelve (status, json). status 0 = sin llave; 429/503 ya mapeados."""
        key = await self._key()
        if not key:
            return 0, None
        cache_key = f"{path}?{sorted((params or {}).items())}"
        hit = None if no_cache else self._cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1], hit[2]
        # El lock solo ordena el límite de 1,1 s entre consultas: se reserva
        # el hueco y se suelta ANTES de la llamada HTTP. Antes el lock se
        # mantenía durante toda la petición (hasta 75 s), así que una
        # consulta lenta bloqueaba a todos los demás comandos del módulo.
        async with self._lock:
            now = time.monotonic()
            wait = MIN_INTERVAL - (now - self._last_call)
            self._last_call = now + max(wait, 0.0)
        if wait > 0:
            await asyncio.sleep(wait)
        headers = {"Authorization": f"Bearer {key}"}
        try:
            async with self._session_for().get(
                f"{BASE_URL}{path}", params=params, headers=headers, timeout=HTTP_TIMEOUT
            ) as resp:
                status = resp.status
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = None
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("TKA Oracle: error de red en %s: %s", path, exc)
            return 503, None
        if status == 429:
            return 429, None
        if not no_cache and status in (200, 202, 401, 403, 404):
            self._cache[cache_key] = (time.monotonic(), status, data)
        return status, data

    def _api_error(self, status: int, what: str, lang: str = "es") -> discord.Embed | None:
        if status == 0:
            return _error_embed(_t(lang, "err_no_key_t"), _t(lang, "err_no_key_x"), lang)
        if status == 401:
            return _error_embed(_t(lang, "err_key_t"), _t(lang, "err_key_x"), lang)
        if status == 403:
            return _frosty_embed(what, lang)
        if status == 404:
            return _error_embed(
                _t(lang, "err_not_found_t"),
                _t(lang, "err_404_x", what=what),
                lang,
            )
        if status == 202:
            return _error_embed(_t(lang, "err_202_t"), _t(lang, "err_202_x"), lang)
        if status == 429:
            return _error_embed(_t(lang, "err_rate_t"), _t(lang, "err_rate_x"), lang)
        if status == 503:
            return _error_embed(_t(lang, "err_service_t"), _t(lang, "err_service_x"), lang)
        return _error_embed(
            _t(lang, "err_api_t"),
            _t(lang, "err_api_x", status=status),
            lang,
        )

    async def _send(self, interaction: discord.Interaction, embed: discord.Embed,
                    view=None):
        """Siempre intenta responder; si el follow-up falla, lo registra
        en vez de dejar el comando en silencio."""
        embed = _sanitize_embed(embed)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, view=view)
            else:
                await interaction.response.send_message(embed=embed, view=view)
        except Exception as exc:  # embed inválido/expirada/canal borrado
            logger.warning("TKA Oracle: no se pudo responder la interacción: %s", exc)
            try:
                texto = _embed_plain_text(embed)
                if interaction.response.is_done():
                    await interaction.followup.send(content=texto)
                else:
                    await interaction.response.send_message(content=texto)
            except Exception:
                pass

    async def _send_file(self, interaction: discord.Interaction,
                         png: bytes, filename: str, content: str, view=None):
        """Manda un PNG como archivo adjunto (la tarjeta de imagen del
        equipo). Si falla el envío de la imagen, manda el texto como
        respaldo para no dejar el comando sin respuesta (fix mini-2:
        foto de Boruta que no salía)."""
        try:
            import io
            file = discord.File(io.BytesIO(png), filename=filename)
            if interaction.response.is_done():
                await interaction.followup.send(file=file, content=content, view=view)
            else:
                await interaction.response.send_message(file=file, content=content, view=view)
        except Exception as exc:
            logger.warning("TKA Oracle: no se pudo mandar la imagen: %s", exc)
            try:
                texto = (content or "No se pudo mandar la imagen.")[:1900]
                if interaction.response.is_done():
                    await interaction.followup.send(content=texto, view=view)
                else:
                    await interaction.response.send_message(content=texto, view=view)
            except Exception:
                logger.warning("TKA Oracle: tampoco se pudo mandar el respaldo de texto")

    def _refresh_view(self, interaction, command, jugador, lang="es"):
        uid = getattr(getattr(interaction, "user", None), "id", None)
        return _RefreshView(self, command, str(jugador), uid, lang)

    async def _do_refresh(self, interaction, view: _RefreshView):
        key = (view.command, view.jugador)
        now = time.monotonic()
        last = self._refresh_last.get(key, 0.0)
        if now - last < 90:
            await interaction.response.send_message(
                f"Espera {int(90 - (now - last))} s para refrescar otra vez "
                "(Whiteout Stats gratis: 60/min y 5.000/día).",
                ephemeral=True)
            return
        self._refresh_last[key] = now
        await interaction.response.defer(thinking=True)
        # Deshabilita el botón de la tarjeta vieja.
        try:
            for item in view.children:
                item.disabled = True
            if getattr(interaction, "message", None) is not None:
                await interaction.message.edit(view=view)
        except Exception:
            pass
        impl = {
            "arena": self._arena_impl,
            "jugador": self._jugador_impl,
            "find": self._find_impl,
            "equipo": self._equipo_impl,
        }[view.command]
        try:
            await asyncio.wait_for(
                impl(interaction, view.jugador, refresh=True), timeout=120)
        except Exception:
            logger.exception("TKA Oracle: refrescar /%s falló", view.command)
            await self._send(interaction, _error_embed(
                "No se pudo refrescar",
                "Whiteout Stats no respondió a tiempo. La tarjeta "
                "anterior sigue válida con su fecha; inténtalo en un rato.",
                view.lang))

    async def _resolve_fid(self, texto: str, lang: str = "es"):
        """'123456' -> (FID, None, None); un nombre -> (FID, None, nota).

        Devuelve (fid, error, nota): `nota` solo se llena cuando el
        nombre exacto tiene varios jugadores y se eligió uno por la
        regla de _rank_matches (estado 2087, luego TKA, luego poder).
        Las coincidencias parciales (p. ej. 'Grzenio' también casa con
        'GrzenioFm') siguen pidiendo el FID exacto como antes, porque
        ahí no hay un 'nombre' duplicado sino una búsqueda incompleta."""
        texto = (texto or "").strip()
        if texto.isdigit():
            return int(texto), None, None
        matches = await asyncio.to_thread(_resolve_name, texto)
        if not matches:
            return None, _t(lang, "resolve_not_found", name=texto), None
        exact = [m for m in matches if str(m[1] or "").lower() == texto.lower()]
        if exact:
            if len(exact) == 1:
                return int(exact[0][0]), None, None
            mapping = await asyncio.to_thread(_alliance_map)
            ranked = _rank_matches(exact, mapping)
            chosen, others = ranked[0], ranked[1:]
            return int(chosen[0]), None, _duplicate_note(texto, chosen, others, mapping, lang)
        if len(matches) == 1:
            return int(matches[0][0]), None, None
        lista = "\n".join(f"• {name} — FID `{fid}`" for fid, name, *_ in matches)
        return None, _t(lang, "resolve_several", lista=lista), None

    async def _player_for_gear(self, interaction, jugador: str, lang: str = "es",
                               refresh: bool = False):
        """Resuelve nombre/FID y pide base + chief_gear para /equipo.
        Igual que /arena: si la primera llamada no trae equipo de
        gobernador, un solo reintento con wait=60 (la búsqueda en vivo
        de Whiteout Stats; cabe en el timeout de 75 s). Devuelve
        (player, fid, nota_duplicado, error_embed, datos_crudos): los
        datos crudos de la última respuesta son para el aviso de
        reintento del embed de 'sin datos' (retry_after, edad)."""
        fid, error, note = await self._resolve_fid(jugador, lang)
        if error:
            return None, None, None, _error_embed(
                _t(lang, "err_not_found_t"), error, lang), None
        params = {"include": "base,chief_gear"}
        if refresh:
            params["wait"] = 60
        status, data = await self._get(
            f"/players/{fid}", params, no_cache=refresh)
        if status != 200 or not isinstance(data, dict):
            return None, None, None, self._api_error(
                status, _t(lang, "what_player", fid=fid), lang), None
        p = _player_from(data)
        if not refresh and not _parse_chief_gear(p):
            # Whiteout Stats puede no tener el equipo guardado: la
            # copia que guarda solo trae `base` si el perfil completo
            # de ese jugador nunca se escaneó. `wait` retiene la
            # llamada hasta que termina la búsqueda en vivo (hasta
            # 60 s). Un solo reintento y solo cuando la primera
            # llamada no trajo piezas. Si sigue sin haber nada, se
            # dice que no hay datos: nunca se inventan piezas.
            status2, data2 = await self._get(
                f"/players/{fid}", {"include": "base,chief_gear", "wait": 60}
            )
            if status2 == 200 and isinstance(data2, dict):
                data = data2
                p = _player_from(data)
        return p, fid, note, None, data

    # -- /jugador --

    @app_commands.command(name="jugador", description="Tarjeta estilo Oracle: poder, horno, kills, laberinto, transfer, ranks y alianza.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply(timeout=90)
    async def jugador(self, interaction: discord.Interaction, jugador: str):
        await self._jugador_impl(interaction, jugador)

    async def _jugador_impl(self, interaction, jugador: str,
                            refresh: bool = False):
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        fid, error, note = await self._resolve_fid(jugador, lang)
        if error:
            await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), error, lang))
            return
        params = {"include": "base,ranks,chief_gear,troops"}
        if refresh:
            params["wait"] = 60
        status, data = await self._get(
            f"/players/{fid}", params, no_cache=refresh)
        # El desglose es opcional: nunca debe colgar la tarjeta principal.
        # /stats puede tardar/encolar escaneo; si no llega en 8 s se omite.
        try:
            _st_stats, stats_data = await asyncio.wait_for(
                self._get(f"/players/{fid}/stats", no_cache=refresh),
                timeout=20 if refresh else 8)
        except Exception:
            _st_stats, stats_data = 503, None
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(
                status, _t(lang, "what_player", fid=fid), lang))
            return
        p = _player_from(data)
        local = await asyncio.to_thread(_local_player, fid)
        mapping = await asyncio.to_thread(_alliance_map) if local else {}
        embed = _jugador_embed(
            p, data, fid, lang, note=note,
            stats_data=stats_data if _st_stats == 200 else None,
            local=local,
            alliance_tag=_alliance_tag(local[3], mapping) if local else None)
        await self._send(
            interaction, embed,
            view=self._refresh_view(interaction, "jugador", jugador, lang))
        # La tarjeta de imagen del equipo (misma consulta, sin pedir
        # nada más): Oracle no la tiene, el TKA bot sí. Si no hay equipo
        # escaneado, no se manda imagen (el campo de texto ya lo dijo).
        pieces = _parse_chief_gear(p)
        if pieces:
            try:
                png = await asyncio.to_thread(
                    render_chief_gear_card, pieces,
                    _gear_player_line(p, fid), lang)
            except Exception as exc:
                logger.warning("TKA Oracle: no se pudo dibujar el equipo: %s", exc)
                png = None
            if png:
                await self._send_file(
                    interaction, png, f"equipo-{fid}.png",
                    _t(lang, "equipo_caption", **_gear_caption_args(p, fid)))

    @jugador.autocomplete("jugador")
    async def _jugador_autocomplete(self, interaction: discord.Interaction, current: str):
        try:
            lang = self._lang(interaction)
            matches = await asyncio.to_thread(_resolve_name, current or "", 25)
            mapping = await asyncio.to_thread(_alliance_map)
            return [
                app_commands.Choice(name=_match_label(m, mapping, lang), value=str(m[0]))
                for m in matches
            ]
        except Exception:
            return []

    # -- /equipo (tarjeta con imagen del equipo de gobernador) --
    # Oracle NO tiene esto: solo muestra héroes y su equipo. Aquí el bot
    # dibuja la tarjeta de imagen con las 6 piezas reales de cada jugador
    # (tier, estrellas y nivel T de Whiteout Stats, nunca inventados).

    @app_commands.command(name="equipo", description="Tarjeta con imagen del equipo de gobernador de un jugador (Oracle no la tiene).")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply
    async def equipo(self, interaction: discord.Interaction, jugador: str):
        await self._equipo_impl(interaction, jugador)

    async def _equipo_impl(self, interaction, jugador: str,
                           refresh: bool = False):
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        p, fid, note, err, last_data = await self._player_for_gear(
            interaction, jugador, lang, refresh=refresh)
        if err:
            await self._send(interaction, err)
            return
        pieces = _parse_chief_gear(p)
        if not pieces:
            if _chief_gear_hidden(p):
                text = _t(lang, "equipo_hidden_x",
                          name=p.get("nick_name", "Jugador"),
                          fid=p.get("fid", fid))
            else:
                text = _t(lang, "equipo_no_data_x",
                          name=p.get("nick_name", "Jugador"),
                          fid=p.get("fid", fid))
            try:
                _st, _sd = await asyncio.wait_for(
                    self._get(f"/players/{fid}/stats"), timeout=8)
                _cg = ((_sd or {}).get("stats") or {}).get("chief_gear_power") or {}
                if isinstance(_cg, dict) and _cg.get("value") is not None:
                    text += (f" Poder de equipo del jefe en el desglose: "
                             f"**{_power(_cg['value'])}**"
                             + (f" (#{_cg['rank']} del estado)" if _cg.get("rank") else "")
                             + ".")
            except Exception:
                pass
            reason = ("equipo de gobernador (oculto en el juego)"
                      if _chief_gear_hidden(p)
                      else "equipo de gobernador (no escaneado todavía)")
            await self._send(interaction, _error_embed(
                _t(lang, "equipo_no_data_t"),
                text + _retry_info_text(last_data, lang) + "\n"
                + _source_confidence_text(last_data, p, lang, [reason]),
                lang),
                view=self._refresh_view(interaction, "equipo", jugador, lang))
            return
        try:
            png = await asyncio.to_thread(
                render_chief_gear_card, pieces,
                _gear_player_line(p, fid), lang)
        except Exception as exc:
            logger.warning("TKA Oracle: no se pudo dibujar el equipo: %s", exc)
            png = None
        if not png:
            await self._send(interaction, _error_embed(
                _t(lang, "equipo_no_data_t"),
                _t(lang, "equipo_no_file"), lang))
            return
        caption = _t(lang, "equipo_caption", **_gear_caption_args(p, fid))
        caption = f"{caption}\n{_source_confidence_text(last_data, p, lang)}"
        if note:
            caption = f"{caption}\n{note}"
        await self._send_file(
            interaction, png, f"equipo-{fid}.png", caption,
            view=self._refresh_view(interaction, "equipo", jugador, lang))

    @equipo.autocomplete("jugador")
    async def _equipo_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    # -- /alianza --

    async def _get_alliance(self, estado: int, tag: str):
        """(status, data) de una alianza, con un reintento como /arena.

        Whiteout Stats responde enseguida con la copia guardada: si nunca
        escaneó el roster de esa alianza, la primera llamada trae `info`
        vacía y `roster` vacío (p. ej. [HTR] en 2087: /estado sí la muestra
        en el tablero, pero /alianza salía con todo en "—" y 0 miembros).
        `wait` retiene la llamada hasta que termina la búsqueda en vivo
        (hasta 60 s; 20 s bastan para una alianza y dejan margen en el
        timeout de 75 s del cliente, igual que antes). Un solo reintento
        y solo cuando la primera llamada no trajo nada. Si sigue sin
        haber nada, se muestra lo que hay: nunca se inventa un roster.
        """
        status, data = await self._get(
            f"/alliances/{estado}/{tag}", {"include": "info,roster"}
        )
        if status == 200 and isinstance(data, dict):
            info, roster = _alliance_parts(data)
            if not roster:
                status2, data2 = await self._get(
                    f"/alliances/{estado}/{tag}",
                    {"include": "info,roster", "wait": 20},
                )
                if status2 == 200 and isinstance(data2, dict):
                    status, data = status2, data2
        return status, data

    @app_commands.command(name="alianza", description="Tarjeta de una alianza: poder, miembros, líder y top 10.")
    @app_commands.describe(estado="Número del estado", tag="Tag de la alianza, tal como se escribe en el juego")
    @_always_reply
    async def alianza(self, interaction: discord.Interaction, estado: int, tag: str):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        status, data = await self._get_alliance(estado, tag)
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(
                status, _t(lang, "what_alliance", tag=tag, kid=estado), lang))
            return
        info, roster = _alliance_parts(data)
        if not roster and info.get("power") is None:
            _st, _rd = await self._get(f"/states/{estado}/ranks",
                                       {"board": "alliance_power", "limit": 100})
            if _st == 200:
                for _i, _row in enumerate(_rows_from(_rd)):
                    if isinstance(_row, dict) and str(_row.get("abbr") or "") == tag:
                        info = {**info, "abbr": tag,
                                "name": _row.get("name") or info.get("name", ""),
                                "power": _row.get("score"),
                                "power_rank": _row.get("rank") or _i + 1}
                        break
        info = {**info, "abbr": info.get("abbr") or tag}
        actx = {"state_ctx": {"kid": estado, "lang": lang,
                              "boards_cache": {}},
                "kid": estado, "tag": tag, "info": info,
                "roster": roster, "alliance_page": 0}
        await self._alliance_show(interaction, actx, "overview")

    # -- /estado --

    @app_commands.command(name="estado", description="Resumen de un estado: jugadores, alianzas, poder y tops.")
    @app_commands.describe(kid="Número del estado")
    @_always_reply
    async def estado(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        try:
            # 1) Resumen del estado solo, sin boards: es la llamada rápida
            # y pequeña. Antes se pedía ?include=boards&limit=10 en la
            # misma llamada y la forma de `boards` no está documentada:
            # si venía como lista, `boards.get(key)` rompía con
            # AttributeError DESPUÉS del defer y sin try/except, así que
            # el bot se quedaba en "pensando..." sin responder nunca.
            status, data = await self._get(f"/states/{kid}")
            if status != 200 or not isinstance(data, dict):
                await self._send(interaction, self._api_error(
                    status, _t(lang, "what_state", kid=kid), lang))
                return
            s = data.get("state") if isinstance(data.get("state"), dict) else data
            merged_notice = _merged_notice(data, kid)
            if merged_notice:
                kid = int(s.get("kid") or data.get("kid") or kid)
            await asyncio.to_thread(
                _whiteout_history_record, "state", kid,
                _state_history_payload(s))
            embed = _card(f"{_t(lang, 'state_label')} {kid}", lang=lang)
            _field(embed, _t(lang, "f_players"), _num(s.get("player_count")))
            _field(embed, _t(lang, "f_alliances"), _num(s.get("alliance_count")))
            _field(embed, _t(lang, "f_total_power"), _power(s.get("power")))
            _field(embed, _t(lang, "f_total_kills"), _power(s.get("kills")))
            _field(embed, _t(lang, "f_avg_power"), _power(s.get("avg_power")))
            # 2) Tops por separado, con el endpoint documentado
            # GET /v1/states/{kid}/ranks?board=...&limit=10. Primero se
            # aprovecha `boards` si venía en la respuesta del paso 1;
            # si no, se piden los dos tableros EN PARALELO (asyncio.gather)
            # en vez de uno tras otro: con la API tardando segundos por
            # llamada, eso recorta la espera casi a la mitad. Si un
            # tablero falla, simplemente no se muestra esa lista, pero
            # la tarjeta sí sale.
            wanted = ((_t(lang, "f_top_alliances"), "alliance_power"),
                      (_t(lang, "f_top_players"), "personal_power"))
            missing = []
            rows_by_key = {}
            for titulo, key in wanted:
                filas = _board_rows(data.get("boards"), key)
                if filas:
                    rows_by_key[key] = filas
                else:
                    missing.append(key)
            # Rey/presidente: endpoint gratuito /svs/history, en paralelo
            # con los tops y con caché; si falla, la tarjeta sale igual.
            calls = [self._get(f"/states/{kid}/ranks",
                               {"board": key, "limit": 10}) for key in missing]
            calls.append(self._get(f"/states/{kid}/svs/history"))
            calls.append(self._get(f"/states/{kid}/facilities"))
            results = await asyncio.gather(*calls, return_exceptions=True)
            for key, result in zip(missing, results):
                if isinstance(result, tuple) and len(result) == 2 and result[0] == 200:
                    rows_by_key[key] = _rows_from(result[1])
            king = {}
            hist = results[-2] if len(results) >= 2 else None
            if isinstance(hist, tuple) and len(hist) == 2 and hist[0] == 200:
                king = _latest_king(hist[1])
            facilities = []
            fac = results[-1] if results else None
            if isinstance(fac, tuple) and len(fac) == 2 and fac[0] == 200 \
                    and isinstance(fac[1], dict):
                facilities = fac[1].get("facilities") or []
            _state_health_fields(
                embed, s, alliance_rows=rows_by_key.get("alliance_power"),
                king=king, meta=data)
            for titulo, key in wanted:
                lineas = _rank_lines(rows_by_key.get(key) or [])
                embed.add_field(
                    name=titulo,
                    value="\n".join(lineas) if lineas else _t(lang, "no_data").capitalize(),
                    inline=False,
                )
            # Tarjeta imagen estilo Oracle + botones Info/Mapa.
            # Cualquier estado: /states/{kid} es gratis. Si el PNG
            # falla, sale el embed de siempre (respaldo).
            ctx = {"kid": kid, "state": s, "lang": lang,
                   "merged_notice": merged_notice,
                   "alliance_rows": rows_by_key.get("alliance_power"),
                   "player_rows": rows_by_key.get("personal_power"),
                   "king": king, "facilities": facilities,
                   "history": hist[1] if isinstance(hist, tuple) and len(hist)==2 and hist[0]==200 else None, "boards_cache": {}}
            png = await asyncio.to_thread(
                render_state_card, s, ctx["alliance_rows"],
                ctx["player_rows"], king)
            if png:
                await self._send_file(
                    interaction, png, f"estado-{kid}.png",
                    (f"State **{kid}** • Whiteout Stats gratis"
                     + (f"\n{merged_notice}" if merged_notice else "")),
                    view=_StateMenuView(self, ctx, "overview"))
            else:
                await self._send(interaction, embed)
        except Exception as exc:  # nunca dejar un defer sin respuesta
            logger.exception("TKA Oracle: /estado %s falló: %s", kid, exc)
            await self._send(interaction, _error_embed(
                _t(lang, "estado_fail_t"),
                _t(lang, "estado_fail_x", kid=kid),
                lang,
            ))


    async def _estado_show(self, interaction, view, page,
                           alliance_page=0, board_key=None):
        # _estado_open_state ya difiere para avisar "Abriendo S…";
        # un segundo defer() truena con InteractionResponded y la
        # tarjeta nunca cambia (bug botón Abrir S2151 en prep).
        if not interaction.response.is_done():
            await interaction.response.defer()
        ctx = view.ctx
        kid = ctx["kid"]
        content = f"State **{kid}** • Whiteout Stats gratis"
        if ctx.get("merged_notice"):
            content += f"\n{ctx['merged_notice']}"
        async def board(key, limit=10):
            cache = ctx.setdefault("boards_cache", {})
            ckey = (key, limit)
            if ckey not in cache:
                st, data = await self._get(
                    f"/states/{kid}/ranks", {"board": key, "limit": limit})
                cache[ckey] = _rows_from(data) if st == 200 else []
            return cache[ckey]
        if page == "map":
            png = await asyncio.to_thread(
                render_state_map_card, kid, ctx.get("facilities"))
            name = f"estado-mapa-{kid}.png"
        elif page in ("overview", "info"):
            page = "overview"
            png = await asyncio.to_thread(
                render_state_card, ctx["state"], ctx.get("alliance_rows"),
                ctx.get("player_rows"), ctx.get("king"))
            name = f"estado-{kid}.png"
        else:
            if page == "boards":
                board_key = board_key or ctx.get("board_key") or "personal_power"
                if board_key not in _PLAYER_BOARDS:
                    board_key = "personal_power"
                ctx["board_key"] = board_key
                selected, kills, lab, mig = await asyncio.gather(
                    board(board_key, 15), board("kills"),
                    board("labyrinth"), board("migrant_score"))
                label = _BOARD_LABELS.get(board_key, board_key)
                lines = [f"**State {kid} — Boards · {label}**"]
                for i, r in enumerate(selected[:15]):
                    if isinstance(r, dict):
                        lines.append(
                            f"`#{i + 1:03d}` **{r.get('nick_name') or r.get('name') or '?'}**"
                            f" · {_power(r.get('score', r.get('power')))}")
                if len(lines) == 1:
                    lines.append("Sin filas gratis en este tablero.")
                lines.append("Selector **Open a board**: todos los tableros "
                             "gratis, sin comando separado.")
                content = "\n".join(lines)[:1950]
                sections = [
                    (label, _state_top_lines(selected)),
                    ("Kill Count", _state_top_lines(kills)),
                    ("The Labyrinth", _state_top_lines(lab)),
                    ("Transfer Score", _state_top_lines(mig))]
                title = "Boards"
            elif page == "prep":
                seasons=_svs_prep_seasons(kid)
                if seasons:
                    season=next((x for x in seasons if x["season"]==int(ctx.get("prep_season") or seasons[0]["season"])),seasons[0])
                    ctx["prep_season"]=season["season"]
                    png=await asyncio.to_thread(render_svs_prep_card,season)
                    name=f"estado-prep-{kid}-s{season['season']}.png"
                    content=(f"State **{kid}** • Preparación SvS Season {season['season']}\nFuente: {SVS_PREP_SOURCE}.")
                    import io
                    await interaction.edit_original_response(content=content,attachments=[discord.File(io.BytesIO(png),filename=name)],view=_StateMenuView(self,ctx,page,alliance_page=alliance_page,board_key=ctx.get("board_key")))
                    return
                sections=[("Preparación SvS",["Sin historial verificado","para este estado todavía;","no se inventan puntos."])]
                title="Preparación SvS"
            elif page == "svs":
                battles = _svs_castle_battles(kid, ctx.get("history"))
                if battles:
                    battle = next((b for b in battles if b["id"] == ctx.get("svs_battle_id")), battles[0])
                    ctx["svs_battle_id"] = battle["id"]
                    png = await asyncio.to_thread(render_svs_castle_card, battle, ctx.get("svs_perspective") or kid)
                    name = f"estado-svs-castillo-{kid}-{battle['date']}.png"
                    content = (f"State **{kid}** • Batalla del castillo SvS\n"
                               f"Fuente: {SVS_CASTLE_SOURCE}.")
                    import io
                    file = discord.File(io.BytesIO(png), filename=name)
                    await interaction.edit_original_response(content=content, attachments=[file], view=_StateMenuView(self, ctx, page, alliance_page=alliance_page, board_key=ctx.get("board_key")))
                    return
                rows = ((ctx.get("history") or {}).get("svs") or [])
                lines = []
                for r in rows[:8]:
                    if isinstance(r, dict):
                        king = (r.get("king") or {}).get("name", "—")
                        lines.append(f"SvS {r.get('season', '—')} vs S{r.get('opponent_kid', r.get('opponent', '—'))} • Rey: {king}")
                sections = [("State vs State (historial gratis)", lines),
                            ("Nota", ["Sin tiempos de control verificados", "para este estado todavía;", "no se inventan."])]
                title = "State vs State"
            elif page == "alliances":
                if not ctx.get("alliance_full"):
                    ap, ak = await asyncio.gather(
                        board("alliance_power", 100),
                        board("alliance_kills", 100))
                    ctx["alliance_full"] = _alliance_rows_merged(ap, ak)
                content, alliance_page, _total = _alliances_page_text(
                    kid, ctx["alliance_full"], alliance_page)
                sections = [
                    ("Alliance Power",
                     _state_top_lines(ctx.get("alliance_rows"))),
                    ("Alliance Kills", [
                        (r["rank"], f"[{r['abbr']}] {r['name']}",
                         _power(r.get("kills")))
                        for r in sorted(
                            ctx["alliance_full"],
                            key=lambda x: _int0(x.get("kills")),
                            reverse=True)[:5]])]
                title = "Alliances"
            elif page == "furnace":
                rows = await board("furnace")
                lines = []
                for i, r in enumerate(rows[:5]):
                    if isinstance(r, dict):
                        lines.append((i + 1, r.get("nick_name") or r.get("name") or "?",
                                      _furnace(r.get("score", r.get("furnace_level")))))
                s = ctx.get("state") or {}
                sections = [("Top Furnace", lines),
                            ("State", [f"Jugadores: {_num(s.get('player_count'))}",
                                       f"Activos 30d: {_num(s.get('active_30d'))}",
                                       f"Empujando horno 7d: {_num(s.get('tc_pushers_7d'))}"])]
                title = "Furnace"
            elif page == "furnace_history":
                rows = ((ctx.get("history") or {}).get("svs") or [])
                lines = []
                for r in rows[:5]:
                    if isinstance(r, dict):
                        king = (r.get("king") or {}).get("name", "—")
                        lines.append(f"SvS {r.get('season','—')} vs {r.get('opponent_kid', r.get('opponent','—'))} • Rey: {king}")
                sections = [("SvS / King history (gratis)", lines),
                            ("Nota", ["Historial de horno por jugador:",
                                      "no lo da la API gratis;",
                                      "no se inventa."])]
                title = "Furnace history"
            elif page == "events":
                if "event_list" not in ctx:
                    st,data=await self._get(f"/states/{kid}/event-scores",{"max_age":86400})
                    ctx["event_list"]=_event_rows(data) if st==200 else []
                events=ctx.get("event_list") or []
                if events and not ctx.get("event_key"):
                    r=events[0];ctx["event_key"]=f"{r.get('slug')}|{r.get('date_key')}"
                rows=[];meta={}
                if ctx.get("event_key") and "|" in ctx["event_key"]:
                    slug,date_key=ctx["event_key"].split("|",1)
                    if ctx.get("event_data_key")!=ctx["event_key"]:
                        st,data=await self._get(f"/states/{kid}/event-scores/{slug}/{date_key}",{"max_age":86400})
                        ctx["event_data"]=data if st==200 and isinstance(data,dict) else {};ctx["event_data_key"]=ctx["event_key"]
                    meta=ctx.get("event_data") or {};ctx["event_boards"]=meta.get("available_boards") or [b.get("key") for b in meta.get("boards") or [] if isinstance(b,dict)]
                    rows,boardmeta=_event_board_rows(meta,ctx.get("event_board","overall"))
                snap=meta.get("snapshot") or {}
                if meta:
                    await asyncio.to_thread(
                        _whiteout_history_record, "state-event", kid,
                        {"event": meta.get("title") or _event_label(meta),
                         "slug": meta.get("slug"), "date_key": meta.get("date_key"),
                         "top": len(rows), "snapshot": snap})
                lines=[f"**State {kid} — Eventos gratis**"]
                if meta: lines.append(f"**{meta.get('title') or _event_label(meta)}** · tablero {ctx.get('event_board','overall')}")
                for r in rows[:15]: lines.append(f"`#{r.get('rank','—')}` **{_event_player_line(r)}** · {_num(r.get('score'))}")
                if not rows: lines.append("Sin leaderboard capturado para ese evento.")
                lines.append(f"Snapshot: {snap.get('captured_at','—')} · {snap.get('minutes_before_end','—')} min antes del final · final={snap.get('is_final_result','—')}")
                lines.append("Top 100: si falta alguien, no es cero; puntos tras snapshot no entran.")
                content="\n".join(lines)[:1950]
                sections=[("Event leaderboard",[(r.get('rank'),_event_player_line(r),_num(r.get('score'))) for r in rows[:5]]),("Eventos",[_event_label(r) for r in events[:5]] or ["Sin eventos"]),("Snapshot",[f"Capturado: {snap.get('captured_at','—')}",f"Antes del final: {snap.get('minutes_before_end','—')} min",f"Resultado final: {snap.get('is_final_result','—')}","Top 100, ausencia ≠ cero"])]
                title="Eventos"
            elif page == "government":
                if "appointments" not in ctx:
                    st,data=await self._get(f"/states/{kid}/appointments",{"wait":5})
                    ctx["appointments"]=data if st==200 and isinstance(data,dict) else {}
                data=ctx.get("appointments") or {};seats=_appointment_rows(data)
                lines=[f"**State {kid} — Gobierno real**"]
                for label,seat in seats:
                    pl=seat.get("player") if isinstance(seat.get("player"),dict) else None
                    who=(f"[{pl.get('alliance_abbr')}] {pl.get('nick_name')} · {_power(pl.get('power'))} · {_furnace(pl.get('furnace_level'))}" if pl else "vacío")
                    lines.append(f"**{seat.get('title') or label}:** {who}")
                lines.append(f"Actualizado: {data.get('updated_at','—')} · fresh={data.get('fresh','—')} · copia máx. 30 min si no leyó en vivo.")
                merged = _merged_notice(data, kid)
                if merged: lines.append(merged)
                content="\n".join(lines)[:1950]
                def seat_rows(kind): return [(i+1,str(seat.get('title') or kind),str((seat.get('player') or {}).get('nick_name') or 'vacío')) for i,(lab,seat) in enumerate(seats) if lab==kind][:5]
                sections=[("Presidente",seat_rows("Presidente")),("Ministros",seat_rows("Ministro")),("Castigos",seat_rows("Castigo")),("Frescura",[f"updated_at: {data.get('updated_at','—')}",f"fresh: {data.get('fresh','—')}","No reemplaza apartar ministros"])]
                title="Gobierno"
            elif page == "transfers":
                if "transfer_months" not in ctx:
                    st,data=await self._get(f"/states/{kid}/transfers",{"max_age":86400})
                    ctx["transfer_months"]=_event_rows(data) if st==200 else []
                    # _event_rows no conoce transfers; corregir forma documentada
                    if st==200 and isinstance(data,dict) and isinstance(data.get("transfers"),list): ctx["transfer_months"]=data["transfers"]
                months=ctx.get("transfer_months") or []
                month=ctx.get("transfer_month") or (months[0].get("month") if months else "latest");ctx["transfer_month"]=month
                if ctx.get("transfer_data_month")!=month:
                    st,data=await self._get(f"/states/{kid}/transfers/{month}",{"max_age":3600})
                    ctx["transfer_data"]=data if st==200 and isinstance(data,dict) else {};ctx["transfer_data_month"]=month
                data=ctx.get("transfer_data") or {};direction=ctx.get("transfer_dir","in");rows=[]
                if direction=="group":
                    group=(data.get("group") or {}).get("group")
                    if group and ctx.get("transfer_group_key")!=(month,group):
                        st,gdata=await self._get(f"/transfers/{month}/groups/{group}",{"max_age":3600})
                        ctx["transfer_group_data"]=gdata if st==200 and isinstance(gdata,dict) else {};ctx["transfer_group_key"]=(month,group)
                    gdata=ctx.get("transfer_group_data") or {}
                    rows=_transfer_rows(gdata,"in")+_transfer_rows(gdata,"out") or _event_rows(gdata)
                    rows=sorted(rows,key=lambda r:_int0(r.get("power")),reverse=True)
                else: rows=_transfer_rows(data,direction)
                totals=data.get("totals") or {}
                if data:
                    await asyncio.to_thread(
                        _whiteout_history_record, "state-transfer", kid,
                        {"month": month, "totals": totals,
                         "group": (data.get("group") or {}).get("group")})
                lines=[f"**State {kid} — Transfers {month} · {direction}**",f"Entraron {totals.get('in','—')} ({_power(totals.get('power_in'))}) · Salieron {totals.get('out','—')} ({_power(totals.get('power_out'))}) · Neto {totals.get('net','—')}"]
                for r in rows[:15]: lines.append(f"**{r.get('nick_name') or '?'}** · {_power(r.get('power'))} · {_furnace(r.get('furnace_level'))} · S{r.get('from_state','—')}→S{r.get('to_state','—')}")
                if not rows: lines.append("Sin movimientos registrados en esta vista.")
                lines.append("Durante transferencia solo entra lo ya detectado; no fuerza escaneo completo.")
                content="\n".join(lines)[:1950]
                sections=[("Transfers",[(i+1,str(r.get('nick_name') or '?'),_power(r.get('power'))) for i,r in enumerate(rows[:5])]),("Totales",[f"In: {totals.get('in','—')} · {_power(totals.get('power_in'))}",f"Out: {totals.get('out','—')} · {_power(totals.get('power_out'))}",f"Neto: {totals.get('net','—')}",f"Grupo: {(data.get('group') or {}).get('group','—')}"]),("Meses",[str(r.get('name') or r.get('month')) for r in months[:5]])]
                title="Transfers"
            elif page == "facilities":
                mode=ctx.get("facility_filter","vulnerables");rows=_facility_filter(ctx.get("facilities"),mode)
                if ctx.get("merged_notice"): content += f"\n{ctx['merged_notice']}"
                lines=[f"**State {kid} — Instalaciones · {mode} ({len(rows)})**"]
                for f in rows[:15]:
                    owner=f.get("owner") or {};abbr=owner.get("abbr") if isinstance(owner,dict) else None
                    lines.append(f"**{f.get('name') or f.get('type') or 'Instalación'}** Nv.{f.get('level','—')} · [{abbr or '—'}] · ({f.get('x')},{f.get('y')}) · {f.get('state','—')}")
                content="\n".join(lines)[:1950]
                sections=[("Instalaciones",[(i+1,str(f.get('name') or f.get('type') or 'Instalación'),f"Nv.{f.get('level','—')}") for i,f in enumerate(rows[:5])]),("Filtros",["Vulnerables","Nivel","Dueño","Timers","Datos facilities gratis"])]
                title="Instalaciones"
            elif page == "history":
                await asyncio.to_thread(
                    _whiteout_history_record, "state", kid,
                    _state_history_payload(ctx.get("state") or {}))
                rows = await asyncio.to_thread(
                    _whiteout_history_rows, "state", kid)
                lines = [f"**State {kid} — Historial propio TKA**"]
                for ts, payload in rows[-12:]:
                    lines.append(
                        f"<t:{int(ts)}:d> · Poder {_power(payload.get('power'))} · "
                        f"sin tropas {_power(payload.get('no_troop_power'))} · "
                        f"activos30 {_num(payload.get('active_30d'))} · "
                        f"salud {_num(payload.get('health'))}")
                event_rows = await asyncio.to_thread(
                    _whiteout_history_rows, "state-event", kid, 3)
                transfer_rows = await asyncio.to_thread(
                    _whiteout_history_rows, "state-transfer", kid, 3)
                if event_rows:
                    lines.append(f"Eventos guardados: {len(event_rows)} · último {event_rows[-1][1].get('event', '—')}")
                if transfer_rows:
                    last_totals = transfer_rows[-1][1].get("totals") or {}
                    lines.append(f"Transfers guardados: {len(transfer_rows)} · último neto {last_totals.get('net', '—')}")
                if len(rows) < 2:
                    lines.append("Primera foto propia: el pasado anterior no se inventa; se irá llenando cada 6 h al consultar.")
                content = "\n".join(lines)[:1950]
                sections = [("Historial estado", [
                    f"{datetime.fromtimestamp(ts, timezone.utc):%Y-%m-%d} · {_power(payload.get('power'))}"
                    for ts, payload in rows[-5:]] or ["Sin snapshots"]),
                    ("Nota", ["Snapshots propios TKA", "Máx. 1 cada 6 h",
                              "API no guarda este historial"])]
                title = "Historial"
            else:  # activity
                s = ctx.get("state") or {}
                sections = [
                    ("Activity", [f"Activos 7d: {_num(s.get('active_7d'))}",
                                  f"Activos 14d: {_num(s.get('active_14d'))}",
                                  f"Activos 30d: {_num(s.get('active_30d'))}",
                                  f"En el mapa: {_num(s.get('located'))}",
                                  f"Registrados: {_num(s.get('player_count'))}"]),
                    ("Health / Growth", [f"Salud: {_num(s.get('health'))}",
                                         f"Poder +7d: {_power(s.get('power_gain_7d'))}",
                                         f"Rank actividad: #{_num(s.get('activity_rank'))}",
                                         f"Rank poder: #{_num(s.get('power_rank'))}"])]
                title = "Activity"
            png = await asyncio.to_thread(
                render_state_page_card, kid, title, sections)
            name = f"estado-{page}-{kid}.png"
        if not png:
            await interaction.followup.send(
                "No se pudo dibujar esa tarjeta; la anterior sigue válida.",
                ephemeral=True)
            return
        import io
        file = discord.File(io.BytesIO(png), filename=name)
        await interaction.edit_original_response(
            content=content, attachments=[file],
            view=_StateMenuView(self, ctx, page,
                                alliance_page=alliance_page,
                                board_key=ctx.get("board_key")))

    async def _estado_open_state(self, interaction, view, target_kid):
        """Abre otro estado en el mismo mensaje reutilizando datos gratis."""
        if not interaction.response.is_done():
            await interaction.response.defer()
        # Respuesta visible inmediata: sin esto, mientras la API
        # responde la tarjeta anterior parece que el botón no hizo nada.
        try:
            await interaction.edit_original_response(
                content=f"⏳ Abriendo **S{target_kid}**…")
        except Exception:
            logger.exception("TKA Oracle: aviso Abriendo S%s falló",
                             target_kid)
        if int(target_kid) == int(view.ctx["kid"]) and view.ctx.get("state"):
            await self._estado_show(interaction, view, "overview"); return
        status, data = await self._get(f"/states/{target_kid}")
        if status != 200 or not isinstance(data, dict):
            try:
                await interaction.edit_original_response(
                    content=(f"⚠️ No pude leer el estado **{target_kid}** "
                             "ahora (API gratis). Toca el botón otra vez."))
            except Exception:
                await interaction.followup.send(
                    f"No pude leer el estado {target_kid} ahora (API gratis).",
                    ephemeral=True)
            return
        state = data.get("state") if isinstance(data.get("state"), dict) else data
        (ap_st, ap), (pp_st, pp), (h_st, hist), (f_st, fac) = await asyncio.gather(
            self._get(f"/states/{target_kid}/ranks", {"board": "alliance_power", "limit": 10}),
            self._get(f"/states/{target_kid}/ranks", {"board": "personal_power", "limit": 10}),
            self._get(f"/states/{target_kid}/svs/history"),
            self._get(f"/states/{target_kid}/facilities"))
        ctx = {"kid": int(target_kid), "state": state, "lang": view.ctx.get("lang", "es"),
               "alliance_rows": _rows_from(ap) if ap_st == 200 else [],
               "player_rows": _rows_from(pp) if pp_st == 200 else [],
               "king": _latest_king(hist) if h_st == 200 else {},
               "facilities": ((fac.get("facilities") or []) if f_st == 200 and isinstance(fac, dict) else []),
               "history": hist if h_st == 200 else None, "boards_cache": {}}
        view.ctx = ctx
        await self._estado_show(interaction, view, "overview")

    async def _estado_open_alliance(self, interaction, view, tag):
        """Open an alliance: tarjeta de alianza en el mismo mensaje."""
        await interaction.response.defer()
        ctx, kid = view.ctx, view.ctx["kid"]
        cache = ctx.setdefault("alliance_cache", {})
        if tag not in cache:
            status, data = await self._get_alliance(kid, tag)
            if status != 200 or not isinstance(data, dict):
                await interaction.followup.send(
                    f"No pude leer [{tag}] ahora (API gratis).",
                    ephemeral=True)
                return
            info, roster = _alliance_parts(data)
            row = next((r for r in ctx.get("alliance_full") or []
                        if r["abbr"] == tag), {})
            info = {**row, **{k: v for k, v in info.items()
                              if v not in (None, "")}}
            cache[tag] = {"state_ctx": ctx, "kid": kid, "tag": tag,
                          "info": info, "roster": roster,
                          "alliance_page": view.alliance_page}
        await self._alliance_show(interaction, cache[tag], "overview")

    def _alliance_sorted(self, actx, sort):
        roster = list(actx.get("roster") or [])
        if sort == "furnace":
            roster.sort(key=lambda m: _int0(_member_field(
                m, "furnace_level", "furnace")), reverse=True)
        else:
            roster.sort(key=lambda m: _int0(_member_field(
                m, "power", "total_power", "score")), reverse=True)
        return roster

    async def _ensure_state_ctx(self, actx):
        """Completa state_ctx si se llegó directo por /alianza o perfil."""
        ctx = actx.setdefault("state_ctx", {"kid": actx["kid"],
                                            "boards_cache": {}})
        if ctx.get("state"):
            return ctx
        kid = actx["kid"]
        status, data = await self._get(f"/states/{kid}")
        if status != 200 or not isinstance(data, dict):
            return None
        state = data.get("state") if isinstance(data.get("state"), dict) else data
        (ap_st, ap), (pp_st, pp), (h_st, hist), (f_st, fac) = \
            await asyncio.gather(
                self._get(f"/states/{kid}/ranks",
                          {"board": "alliance_power", "limit": 10}),
                self._get(f"/states/{kid}/ranks",
                          {"board": "personal_power", "limit": 10}),
                self._get(f"/states/{kid}/svs/history"),
                self._get(f"/states/{kid}/facilities"))
        ctx.update({
            "kid": kid, "state": state,
            "lang": ctx.get("lang", "es"),
            "alliance_rows": _rows_from(ap) if ap_st == 200 else [],
            "player_rows": _rows_from(pp) if pp_st == 200 else [],
            "king": _latest_king(hist) if h_st == 200 else {},
            "facilities": ((fac.get("facilities") or [])
                           if f_st == 200 and isinstance(fac, dict) else []),
            "history": hist if h_st == 200 else None,
        })
        ctx.setdefault("boards_cache", {})
        return ctx

    async def _alliance_hive_rows(self, actx):
        """Coords/escudo top 25, cacheado en la tarjeta (cuota gratis)."""
        if actx.get("hive_rows") is not None:
            return actx["hive_rows"]
        roster = self._alliance_sorted(actx, "power")[:HIVE_FETCH_LIMIT]

        async def one(member):
            fid = _member_field(member, "fid", "id", "chief_id")
            player = member.get("player") if isinstance(
                member.get("player"), dict) else member
            row = {
                "fid": fid,
                "name": _member_field(member, "nick_name", "name") or "?",
                "power": _member_field(member, "power", "total_power",
                                       "score"),
                "furnace": _member_field(member, "furnace_level", "furnace"),
                "x": _member_field(member, "x"),
                "y": _member_field(member, "y"),
                "shield": _shield_state(player)[0],
                "labyrinth": _member_field(member, "labyrinth",
                                           "labyrinth_score"),
                "seen_ts": None,
            }
            if fid and (row["x"] is None or row["y"] is None
                        or row["shield"] == "unknown"):
                st, data = await self._get(f"/players/{fid}",
                                           {"include": "base"})
                if st == 200 and isinstance(data, dict):
                    p = _player_from(data)
                    row["x"] = p.get("x", row["x"])
                    row["y"] = p.get("y", row["y"])
                    row["shield"] = _shield_state(p)[0]
                    row["furnace"] = p.get("furnace_level", row["furnace"])
                    row["power"] = p.get("power", row["power"])
                    row["labyrinth"] = _labyrinth_score(p, data)
                    stamp = _data_timestamp(data, p)
                    row["seen_ts"] = (int(stamp.timestamp())
                                      if stamp else None)
            return row

        rows = await asyncio.gather(*(one(m) for m in roster))
        actx["hive_rows"] = list(rows)
        # Estructuras: instalaciones gratis cuyo dueño es esta alianza.
        ctx = await self._ensure_state_ctx(actx)
        facs = []
        if ctx:
            for f in ctx.get("facilities") or []:
                owner = f.get("owner") or {}
                abbr = owner.get("abbr") if isinstance(owner, dict) else None
                if abbr == actx["tag"]:
                    facs.append(f)
        if facs:
            kinds = {}
            for f in facs:
                kind = str(f.get("name") or f.get("type") or "instalación")
                kinds[kind] = kinds.get(kind, 0) + 1
            actx["hive_structures"] = " · ".join(
                f"{count} {kind}" for kind, count in
                sorted(kinds.items(), key=lambda kv: -kv[1])[:6])
        else:
            actx["hive_structures"] = (
                "ninguna instalación del estado figura con esta alianza "
                "como dueña en el dato gratis")
        return actx["hive_rows"]

    async def _alliance_show(self, interaction, actx, page="overview",
                             member_page=0, hive_mode="map"):
        if page == "power":
            page = "overview"
        info, kid, tag = actx["info"], actx["kid"], actx["tag"]
        sort = "furnace" if page == "furnace" else "power"
        roster = self._alliance_sorted(actx, sort)
        actx["roster_sorted"] = roster
        total_power = _int0(info.get("power")) or sum(
            _int0(_member_field(m, "power", "total_power", "score"))
            for m in roster)
        name = info.get("name", "")
        content = (f"**[{tag}] {name}** • State {kid} "
                   "• Whiteout Stats gratis")
        if page == "overview":
            await asyncio.to_thread(
                _whiteout_history_record, "alliance", f"{kid}:{tag}",
                _alliance_history_payload(info, roster))
        png = None
        filename = f"alianza-{page}-{tag}-{kid}.png"

        def top_rows(key, *fields, limit=6, fmt=_power):
            ranked = sorted(
                roster,
                key=lambda m: _int0(_member_field(m, *fields)),
                reverse=True)
            return [(i + 1,
                     str(_member_field(m, "nick_name", "name") or "?"),
                     fmt(_member_field(m, *fields)))
                    for i, m in enumerate(ranked[:limit])
                    if _member_field(m, *fields) is not None]

        if page == "hive":
            rows = await self._alliance_hive_rows(actx)
            content, member_page, _total = _hive_list_text(
                kid, tag, name, rows, member_page,
                actx.get("hive_structures"))
            if hive_mode == "map":
                png = await asyncio.to_thread(
                    render_hive_map_card, kid, tag, name, rows)
                filename = f"hive-map-{tag}-{kid}.png"
            else:
                sections = [
                    ("Hive", [
                        f"Open: {_hive_summary(rows)['open']}",
                        f"Shielded: {_hive_summary(rows)['shielded']}",
                        f"Unknown: {_hive_summary(rows)['unknown']}",
                        f"Con coordenadas: {_hive_summary(rows)['located']}",
                        "Unknown no es sin escudo."]),
                    ("Top members", top_rows(
                        "power", "power", "total_power", "score"))]
                png = await asyncio.to_thread(
                    render_state_page_card, kid,
                    f"[{tag}] {name} hive"[:48], sections)
        elif page == "members":
            total_pages = max(1, (len(roster) + 14) // 15)
            member_page = min(max(0, member_page), total_pages - 1)
            chunk = roster[member_page * 15:(member_page + 1) * 15]
            lines = [f"**[{tag}] {name} — Members** · State {kid}"]
            for i, m in enumerate(chunk, member_page * 15 + 1):
                rank = _member_field(m, "alliance_rank", "rank", "role")
                rank_txt = (f"R{rank} · " if str(rank).isdigit()
                            else f"{rank} · " if rank else "")
                lines.append(
                    f"`#{i:03d}` {rank_txt}**"
                    f"{_member_field(m, 'nick_name', 'name') or '?'}** · "
                    f"{_power(_member_field(m, 'power', 'total_power', 'score'))}"
                    f" · {_furnace(_member_field(m, 'furnace_level', 'furnace'))}")
            if not chunk:
                lines.append("Roster no escaneado todavía en la API gratis.")
            lines.append(f"Página {member_page + 1}/{total_pages} · "
                         "Open a player... para abrir uno")
            content = chr(10).join(lines)[:1950]
            sections = [("Members · Power", top_rows(
                            "power", "power", "total_power", "score")),
                        ("Members · Furnace", top_rows(
                            "furnace", "furnace_level", "furnace",
                            fmt=_furnace))]
            png = await asyncio.to_thread(
                render_state_page_card, kid,
                f"[{tag}] {name} Members"[:48], sections)
        else:
            if page == "events":
                # Event Scores de alianza: miembros actuales en el tablero.
                if "event_list" not in actx:
                    st,data=await self._get(f"/states/{kid}/event-scores",{"max_age":86400})
                    actx["event_list"]=_event_rows(data) if st==200 else []
                events=actx.get("event_list") or [];rows=[];meta={}
                aid=info.get("aid") or info.get("alliance_id")
                if events and aid:
                    ev=events[0];slug=ev.get("slug");date_key=ev.get("date_key")
                    if actx.get("event_data_key")!=(aid,slug,date_key):
                        st,data=await self._get(f"/alliances/{aid}/event-scores/{slug}/{date_key}",{"max_age":86400})
                        actx["event_data"]=data if st==200 and isinstance(data,dict) else {};actx["event_data_key"]=(aid,slug,date_key)
                    meta=actx.get("event_data") or {};rows,_bm=_event_board_rows(meta,"overall")
                lines=[f"**[{tag}] {name} — Eventos gratis**"]
                if meta: lines.append(f"**{meta.get('title') or _event_label(meta)}**")
                for r in rows[:15]: lines.append(f"`#{r.get('rank','—')}` **{_event_player_line(r)}** · {_num(r.get('score'))}")
                if not aid: lines.append("La API no dio aid de esta alianza; no invento el tablero.")
                elif not rows: lines.append("Ningún miembro actual aparece en el top 100 capturado; ausencia ≠ cero.")
                lines.append("Snapshot antes del final; top 100.")
                content="\n".join(lines)[:1950]
                sections=[("Eventos alianza",[(r.get('rank'),_event_player_line(r),_num(r.get('score'))) for r in rows[:5]]),("Eventos",[_event_label(r) for r in events[:5]] or ["Sin eventos"]),("Nota",["Miembros actuales en tablero","Snapshot, no siempre final","Top 100"])]
                title=f"[{tag}] {name} Eventos"
            elif page in ("composition", "audit", "history"):
                n = int(info.get("count") or len(roster) or 0)
                if page == "history":
                    await asyncio.to_thread(
                        _whiteout_history_record, "alliance", f"{kid}:{tag}",
                        _alliance_history_payload(info, roster))
                    rows = await asyncio.to_thread(
                        _whiteout_history_rows, "alliance", f"{kid}:{tag}")
                    lines = [f"**[{tag}] {name} — Historial propio TKA**"]
                    for ts, payload in rows[-12:]:
                        comp = payload.get("composition") or {}
                        lines.append(
                            f"<t:{int(ts)}:d> · Poder {_power(payload.get('power'))} · "
                            f"miembros {_num(payload.get('count'))} · "
                            f"tropas comp. {_power(comp.get('troop_power'))}")
                    if len(rows) < 2:
                        lines.append("Primera foto propia: no se inventa pasado; se llena al consultar, máx. 1 cada 6 h.")
                    content = "\n".join(lines)[:1950]
                    sections = [("Historial alianza", [
                        f"{datetime.fromtimestamp(ts, timezone.utc):%Y-%m-%d} · {_power(payload.get('power'))}"
                        for ts, payload in rows[-5:]] or ["Sin snapshots"]),
                        ("Nota", ["Snapshots propios TKA",
                                  "Composición solo si se pidió",
                                  "API no guarda historial"])]
                    title = f"[{tag}] {name} Historial"
                elif not actx.get(page + "_confirmed"):
                    label = "Composición" if page == "composition" else "Auditoría members_full"
                    lines = [f"**[{tag}] {name} — {label}**",
                             f"Miembros: **{n}**. Costo: **~{n} consultas diarias** "
                             "(1 por miembro) y el resto del minuto de cuota.",
                             "No se pide nada hasta que pulses **Confirmar gasto**.",
                             "Cuota gratis: 60/min y 5,000/día."]
                    content = "\n".join(lines)[:1950]
                    sections = [(label, lines[1:]),
                                ("Confirmación", ["Manual, nunca automático",
                                                  "Solo quien abrió puede confirmar",
                                                  "Sin pago Frosty"])]
                    title = f"[{tag}] {name} {label}"
                elif page == "composition":
                    if "composition_data" not in actx:
                        st, data = await self._get(
                            f"/alliances/{kid}/{tag}/stats",
                            {"wait": 30}, no_cache=True)
                        actx["composition_data"] = data if st == 200 and isinstance(data, dict) else {}
                        actx["composition_status"] = st
                    summary = _alliance_stats_summary(actx.get("composition_data") or {})
                    await asyncio.to_thread(
                        _whiteout_history_record, "alliance", f"{kid}:{tag}",
                        _alliance_history_payload(info, roster, summary))
                    totals, counts, top = summary["totals"], summary["counts"], summary["top"]
                    lines = [f"**[{tag}] {name} — Composición completa** · {len(summary['members'])} miembros con stats"]
                    for key, label in _POWER_STATS:
                        if key in totals:
                            avg = totals[key] // max(1, counts.get(key, 1))
                            who, value = top.get(key, ("?", 0))
                            lines.append(f"{label}: **{_power(totals[key])}** · prom. {_power(avg)} · top {who} {_power(value)}")
                    if not totals:
                        lines.append("La API no devolvió stats de miembros todavía; reintenta en unos minutos. No se inventa composición.")
                    lines.append("Puntos débiles: " + " · ".join(_alliance_weakness_lines(summary)))
                    content = "\n".join(lines)[:1950]
                    sections = [("Composición", [
                        f"{label}: {_power(totals[key])}" for key, label in _POWER_STATS
                        if key in totals][:5] or ["Sin stats"]),
                        ("Top contribuyentes", [
                            f"{label}: {top[key][0]} {_power(top[key][1])}"
                            for key, label in _POWER_STATS if key in top][:5]),
                        ("Debilidades", _alliance_weakness_lines(summary)[:5])]
                    title = f"[{tag}] {name} Composición"
                else:  # audit members_full
                    if "audit_data" not in actx:
                        st, data = await self._get(
                            f"/alliances/{kid}/{tag}",
                            {"include": "info,members_full", "wait": 30},
                            no_cache=True)
                        actx["audit_data"] = data if st == 200 and isinstance(data, dict) else {}
                        actx["audit_status"] = st
                    summary = _members_full_summary(actx.get("audit_data") or {})
                    lines = [f"**[{tag}] {name} — Auditoría members_full** · {len(summary['members'])} miembros"]
                    lines.append("Hornos: " + (" · ".join(
                        f"{k}: {v}" for k, v in sorted(summary["furnaces"].items(), key=lambda kv: -kv[1])[:8]) or "—"))
                    lines.append("Tropas top: " + (" · ".join(
                        f"{k}: {v}" for k, v in sorted(summary["troops"].items(), key=lambda kv: -kv[1])[:8]) or "sin tropas escaneadas"))
                    lines.append(f"Escudos: {summary['shields']['on']} on · {summary['shields']['off']} off · {summary['shields']['unknown']} unknown")
                    lines.append(f"Con coordenadas: {summary['located']} · sin héroes/gear visible: {summary['no_gear']} · sin tropas escaneadas: {summary['no_troops']} (desconocido, no cero)")
                    if not summary["members"]:
                        lines.append("La API no devolvió members_full todavía; no se inventa auditoría.")
                    content = "\n".join(lines)[:1950]
                    sections = [("Auditoría", lines[1:5]),
                                ("Rangos", [" · ".join(
                                    f"{k}: {v}" for k, v in sorted(summary["ranks"].items())) or "—"]),
                                ("Nota", ["Manual con confirmación",
                                          "Unknown ≠ sin escudo",
                                          "Sin gear visible ≠ cero"])]
                    title = f"[{tag}] {name} Auditoría"
            elif page == "boards":
                sections = [
                    ("Power", top_rows("power", "power", "total_power",
                                       "score")),
                    ("Kills", top_rows("kills", "kills", "kill_count")),
                    ("Labyrinth", top_rows(
                        "labyrinth", "labyrinth", "labyrinth_score",
                        fmt=_num)),
                    ("Furnace", top_rows(
                        "furnace", "furnace_level", "furnace",
                        fmt=_furnace))]
                title = f"[{tag}] {name} Boards"
            elif page == "activity":
                furnaces = {}
                ranks = {}
                shields = {"on": 0, "off": 0, "unknown": 0}
                for m in roster:
                    f = _furnace(_member_field(m, "furnace_level",
                                               "furnace"))
                    furnaces[f] = furnaces.get(f, 0) + 1
                    r = _member_field(m, "alliance_rank", "rank", "role")
                    if r is not None:
                        label = f"R{r}" if str(r).isdigit() else str(r)
                        ranks[label] = ranks.get(label, 0) + 1
                    player = (m.get("player") if isinstance(
                        m.get("player"), dict) else m)
                    shields[_shield_state(player)[0]] += 1
                top5 = sum(_int0(_member_field(
                    m, "power", "total_power", "score"))
                    for m in roster[:5])
                sections = [
                    ("Activity (roster gratis)", [
                        f"Roster escaneado: {len(roster)}",
                        f"Miembros: {_num(info.get('count', info.get('members')))}",
                        f"Top 5 concentra: "
                        f"{top5 * 100 / total_power:.1f}% del poder"
                        if total_power else "Top 5 concentra: —",
                        f"Escudos en roster: {shields['on']} on · "
                        f"{shields['off']} off · {shields['unknown']} unknown",
                        "Actividad diaria: no la da la API gratis."]),
                    ("Furnace / Ranks", [
                        "Hornos: " + (" · ".join(
                            f"{k}: {v}" for k, v in sorted(
                                furnaces.items(),
                                key=lambda kv: -kv[1])[:5]) or "—"),
                        "Rangos: " + (" · ".join(
                            f"{k}: {v}" for k, v in sorted(
                                ranks.items())) or "—"),
                        f"Líder: {info.get('leader_name') or '—'}"])]
                title = f"[{tag}] {name} Activity"
            elif page == "joined":
                dated = []
                for m in roster:
                    joined = _member_field(
                        m, "joined_at", "join_date", "joined", "created_at")
                    if joined:
                        dated.append((str(joined), m))
                dated.sort(reverse=True)
                lines = [
                    f"{joined[:10]} · "
                    f"{_member_field(m, 'nick_name', 'name') or '?'}"
                    for joined, m in dated[:8]]
                if not lines:
                    lines = ["La API gratis no publica fecha de ingreso",
                             "del roster de esta alianza.",
                             "No se inventa antigüedad.",
                             f"Roster escaneado: {len(roster)}",
                             f"Líder: {info.get('leader_name') or '—'}"]
                sections = [("Joined", lines),
                            ("Alliance", [
                                f"Miembros: {_num(info.get('count', info.get('members')))}",
                                f"Poder: {_power(info.get('power'))}",
                                f"Kills: {_power(info.get('kills'))}"])]
                title = f"[{tag}] {name} Joined"
            elif page == "furnace":
                furnaces = {}
                for m in roster:
                    f = _furnace(_member_field(m, "furnace_level",
                                               "furnace"))
                    furnaces[f] = furnaces.get(f, 0) + 1
                sections = [
                    ("Top Furnace", top_rows(
                        "furnace", "furnace_level", "furnace",
                        fmt=_furnace)),
                    ("Distribution", [
                        f"{k}: {v}" for k, v in sorted(
                            furnaces.items(),
                            key=lambda kv: -kv[1])[:8]] or ["Sin datos"])]
                title = f"[{tag}] {name} Furnace"
            else:  # overview
                top = []
                for i, m in enumerate(roster[:6]):
                    power = _member_field(m, "power", "total_power",
                                          "score")
                    share = (f" · {_int0(power) * 100 / total_power:.2f}%"
                             if total_power else "")
                    top.append((i + 1,
                                str(_member_field(m, "nick_name", "name")
                                    or "?"),
                                f"{_power(power)}{share}"))
                sections = [
                    ("Top members", top),
                    ("Alliance", [
                        f"Poder: {_power(info.get('power'))}",
                        f"Kills: {_power(info.get('kills'))}",
                        f"Miembros: {_num(info.get('count', info.get('members')))}"
                        f" · Roster escaneado: {len(roster)}",
                        f"Líder: {info.get('leader_name') or '—'}",
                        f"Rank poder: #{_num(info.get('power_rank', info.get('rank')))}",
                        "Prep/Snapshots/Notice: pago, no se inventan."])]
                title = f"[{tag}] {name}"
            png = await asyncio.to_thread(
                render_state_page_card, kid, title[:48], sections)
        if not png:
            await interaction.followup.send(
                "No se pudo dibujar la alianza; la tarjeta anterior "
                "sigue válida.", ephemeral=True)
            return
        import io
        await interaction.edit_original_response(
            content=content,
            attachments=[discord.File(io.BytesIO(png), filename=filename)],
            view=_AllianceMenuView(self, actx, page,
                                   member_page=member_page,
                                   hive_mode=hive_mode))

    async def _alliance_button(self, interaction, view, action):
        actx = view.actx
        if action.startswith("page:"):
            await interaction.response.defer()
            await self._alliance_show(
                interaction, actx, view.page,
                member_page=int(action.split(":", 1)[1]),
                hive_mode=view.hive_mode)
            return
        if action == "hive_toggle":
            await interaction.response.defer()
            await self._alliance_show(
                interaction, actx, "hive",
                member_page=view.member_page,
                hive_mode=("list" if view.hive_mode == "map" else "map"))
            return
        if action in ("composition", "audit"):
            actx[action + "_owner"] = getattr(
                getattr(interaction, "user", None), "id", None)
        if action in ("composition_confirm", "audit_confirm"):
            page = action.removesuffix("_confirm")
            owner = actx.get(page + "_owner")
            if owner and getattr(getattr(interaction, "user", None),
                                 "id", None) != owner:
                await interaction.response.send_message(
                    "Solo quien abrió esta confirmación puede gastar la cuota.",
                    ephemeral=True)
                return
            actx[page + "_confirmed"] = True
            await interaction.response.defer()
            await self._alliance_show(interaction, actx, page)
            return
        if action in ("overview", "members", "boards", "activity",
                      "joined", "furnace", "hive", "events",
                      "composition", "audit", "history"):
            await interaction.response.defer()
            await self._alliance_show(interaction, actx, action)
            return
        if action == "back_player" and actx.get("back_player"):
            await interaction.response.defer()
            ctx = actx["back_player"]
            png = await self._perfil_page_png(ctx, "overview")
            if not png:
                await interaction.followup.send(
                    "No se pudo volver al jugador.", ephemeral=True)
                return
            import io
            await interaction.edit_original_response(
                content=self._perfil_caption(ctx),
                attachments=[discord.File(
                    io.BytesIO(png),
                    filename=f"perfil-overview-{ctx['fid']}.png")],
                view=_PlayerMenuView(self, ctx, "overview"))
            return
        # Volver a la tarjeta de estado (misma página de alianzas).
        ctx = await self._ensure_state_ctx(actx)
        if not ctx:
            await interaction.response.send_message(
                "No pude leer ese estado ahora (API gratis).",
                ephemeral=True)
            return
        state_view = _StateMenuView(
            self, ctx, "alliances",
            alliance_page=actx.get("alliance_page", 0))
        await self._estado_show(
            interaction, state_view,
            "overview" if action == "state" else "alliances",
            alliance_page=actx.get("alliance_page", 0))

    async def _alliance_open_player(self, interaction, view, fid_raw):
        """Open a player: perfil estilo Oracle en el mismo mensaje."""
        await interaction.response.defer()
        actx = view.actx
        try:
            fid = int(fid_raw)
        except (TypeError, ValueError):
            await interaction.followup.send(
                "Ese jugador no trae FID escaneado.", ephemeral=True)
            return
        cache = actx.setdefault("player_cache", {})
        if fid not in cache:
            status, data, stats_data = await self._perfil_fetch(fid)
            if status != 200 or not isinstance(data, dict):
                await interaction.followup.send(
                    "No pude leer ese jugador ahora (API gratis).",
                    ephemeral=True)
                return
            p = _player_from(data)
            await asyncio.to_thread(_record_progression, fid, p, data)
            cache[fid] = {
                "fid": fid, "jugador": str(fid),
                "lang": actx["state_ctx"].get("lang", "es"),
                "note": None, "player": p, "data": data,
                "stats_data": stats_data,
                "avatar_bytes": await self._player_avatar_bytes(p, data, fid),
                "owner_id": getattr(getattr(interaction, "user", None),
                                    "id", None),
                "back_alliance": actx}
        ctx = cache[fid]
        png = await self._perfil_page_png(ctx, "overview")
        if not png:
            await interaction.followup.send(
                "No se pudo dibujar el perfil; la alianza sigue válida.",
                ephemeral=True)
            return
        import io
        await interaction.edit_original_response(
            content=self._perfil_caption(ctx),
            attachments=[discord.File(
                io.BytesIO(png), filename=f"perfil-overview-{fid}.png")],
            view=_PlayerMenuView(self, ctx, "overview"))

    async def _player_back(self, interaction, view):
        await interaction.response.defer()
        await self._alliance_show(
            interaction, view.ctx["back_alliance"], "overview")

    # -- /prep (SvS) --

    @app_commands.command(name="prep", description="Puntos de preparación SvS de un estado (detalle = Frosty $4/mes).")
    @app_commands.describe(kid="Número del estado")
    @_always_reply
    async def prep(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        seasons=_svs_prep_seasons(kid)
        if seasons:
            season=seasons[0]; png=await asyncio.to_thread(render_svs_prep_card,season)
            ctx={"kid":kid,"lang":lang,"prep_season":season["season"],"boards_cache":{}}
            import io
            await interaction.edit_original_response(content=f"State **{kid}** • Preparación SvS Season {season['season']}\nFuente: {SVS_PREP_SOURCE}.",attachments=[discord.File(io.BytesIO(png),filename=f"estado-prep-{kid}-s{season['season']}.png")],view=_StateMenuView(self,ctx,"prep"))
            return
        # Las dos llamadas son independientes, así que van EN PARALELO
        # (asyncio.gather) en vez de una tras otra: eso recorta la espera
        # casi a la mitad cuando la API tarda segundos por llamada.
        (status, data), (scores_status, scores), (_hs, history) = \
            await asyncio.gather(
                self._get(f"/states/{kid}/svs"),
                self._get(f"/states/{kid}/svs/scores"),
                self._get(f"/states/{kid}/svs/history"),
            )
        # Con la llave gratis, /svs da 403 (los puntos son de Frosty):
        # aun así se muestra la cuenta atrás, que no necesita Frosty.
        # Lo mismo con cualquier otro error: la tarjeta sale con la
        # cuenta atrás (fallback guardado, marcado) y una nota del
        # error, en vez de solo el error. Nunca se inventan puntos.
        if status != 200 or not isinstance(data, dict):
            err_emb = self._api_error(status, f"el SvS del estado {kid}", lang)
            if status == 404:
                desc = _t(lang, "prep_no_svs_x")
            else:
                desc = err_emb.description if err_emb else ""
            embed = _card(f"SvS — Estado {kid}", description=desc, lang=lang)
            _prep_countdown_field(embed, lang, history=history)
            if status == 403:
                embed.add_field(
                    name="📊 Puntos por día",
                    value=_t(lang, "prep_frosty_note"),
                    inline=False,
                )
            await self._send(interaction, embed)
            return
        svs = data.get("svs", data)
        embed = _card(f"SvS — Estado {kid}")
        _field(embed, "🆚 Rival", svs.get("opponent_kid", svs.get("opponent", "—")))
        _field(embed, "📅 Temporada", svs.get("season", "—"))
        _field(embed, "📌 Etapa", svs.get("stage", "—"))
        # Cuenta atrás de la próxima batalla: rival y fecha de la API
        # cuando vienen; si no, el fallback guardado (S2162, 5 dic 2026,
        # temporada 47), marcado como tal en la tarjeta.
        _prep_countdown_field(embed, lang, svs, data, history=history)
        if scores_status == 403:
            embed.add_field(
                name="📊 Puntos por día",
                value=_t(lang, "prep_frosty_note"),
                inline=False,
            )
        elif scores_status == 200 and isinstance(scores, dict):
            total = scores.get("totals") or scores
            embed.add_field(
                name="📊 Puntos totales",
                value=f"Estado {kid}: **{_power(total.get('state_score'))}**\n"
                      f"Rival: **{_power(total.get('opponent_score'))}**",
                inline=False,
            )
            days = scores.get("days") or []
            if days:
                lineas = [
                    f"Día {d.get('day', i + 1)}: {kid} {_power(d.get('state_score'))} vs "
                    f"{_power(d.get('opponent_score'))} ({d.get('status', '')})"
                    for i, d in enumerate(days)
                ]
                embed.add_field(name="Por día", value="\n".join(lineas), inline=False)
        await self._send(interaction, embed)

    # -- /find --

    @app_commands.command(name="find", description="Ubicación de un jugador: coordenadas y escudo.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply
    async def find(self, interaction: discord.Interaction, jugador: str):
        await self._find_impl(interaction, jugador)

    async def _find_impl(self, interaction, jugador: str,
                         refresh: bool = False):
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True)
        fid, error, note = await self._resolve_fid(jugador)
        if error:
            await self._send(interaction, _error_embed("No lo encontré", error))
            return
        params = {"include": "base"}
        if refresh:
            params["wait"] = 60
        status, data = await self._get(
            f"/players/{fid}", params, no_cache=refresh)
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el jugador `{fid}`"))
            return
        p = _player_from(data)
        alliance = _alliance_dict(p)
        embed = _card(f"{p.get('nick_name') or 'Jugador'}  •  {_coords(p)}")
        avatar = p.get("avatar_url")
        if isinstance(avatar, str) and avatar.startswith(("http://", "https://")):
            embed.set_thumbnail(url=avatar)
        _field(embed, "📍 Coordenadas", _coords(p))
        _field(embed, "🛡️ Escudo", _shield_text(p))
        _field(embed, "🔥 Horno", _furnace(p.get("furnace_level")))
        _field(embed, "🏰 Alianza", f"[{alliance.get('abbr', '—')}] {alliance.get('name', '')}".strip())
        _field(embed, "🌍 Estado", p.get("kid", "—"))
        missing = []
        if _shield_state(p)[0] == "unknown":
            missing.append("escudo (ciudad no escaneada, no significa sin escudo)")
        if not alliance.get("abbr"):
            missing.append("alianza (no escaneada o sin alianza; no se puede distinguir)")
        if _coords(p) == _t("es", "coords_unavailable"):
            missing.append("coordenadas (no escaneadas)")
        local = await asyncio.to_thread(_local_player, fid)
        mapping = await asyncio.to_thread(_alliance_map) if local else {}
        _add_source_field(
            embed, data, p, "es", missing or None, local,
            _alliance_tag(local[3], mapping) if local else None)
        embed.add_field(
            name="⚠️ Ojo",
            value="Es una foto del último escaneo, no un seguimiento en vivo.",
            inline=False,
        )
        if note:
            embed.add_field(name="⚠️ Nombre duplicado", value=note, inline=False)
        embed.color = 0xF5B301
        await self._send(
            interaction, embed,
            view=self._refresh_view(interaction, "find", jugador))

    @find.autocomplete("jugador")
    async def _find_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    # -- /leaderboard --

    @app_commands.command(name="leaderboard", description="Top 10 de jugadores de un estado: poder, mascotas, expertos, laberinto y más tableros.")
    @app_commands.describe(kid="Número del estado", tablero="Qué tablero mostrar (por defecto poder personal)")
    @app_commands.choices(tablero=[app_commands.Choice(name=_BOARD_LABELS[k], value=k) for k in _PLAYER_BOARDS])
    @_always_reply
    async def leaderboard(self, interaction: discord.Interaction, kid: int = DEFAULT_KID, tablero: str = "personal_power"):
        await interaction.response.defer(thinking=True)
        if tablero not in _PLAYER_BOARDS:
            tablero = "personal_power"
        status, data = await self._get(
            f"/states/{kid}/ranks", {"board": tablero, "limit": 10}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el tablero {_BOARD_LABELS.get(tablero, tablero)} del estado {kid}"))
            return
        rows = _rows_from(data)
        embed = _card(f"Top 10 {_BOARD_LABELS.get(tablero, tablero)} — Estado {kid}")
        lineas = _rank_lines(rows)
        if lineas:
            embed.add_field(
                name="🏆 Jugadores",
                value="\n".join(lineas),
                inline=False,
            )
        else:
            embed.description = "No hay filas en el tablero por ahora."
        await self._send(interaction, embed)

    # -- /top --

    @app_commands.command(name="top", description="Top 10 de alianzas de un estado, por poder o por kills.")
    @app_commands.describe(kid="Número del estado", tablero="Poder o kills de alianza")
    @app_commands.choices(tablero=[
        app_commands.Choice(name="Poder de alianza", value="alliance_power"),
        app_commands.Choice(name="Kills de alianza", value="alliance_kills"),
    ])
    @_always_reply
    async def top(self, interaction: discord.Interaction, kid: int = DEFAULT_KID, tablero: str = "alliance_power"):
        await interaction.response.defer(thinking=True)
        if tablero not in ("alliance_power", "alliance_kills"):
            tablero = "alliance_power"
        status, data = await self._get(
            f"/states/{kid}/ranks", {"board": tablero, "limit": 10}
        )
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el tablero de alianzas del estado {kid}"))
            return
        rows = _rows_from(data)
        embed = _card(f"Top 10 {_BOARD_LABELS.get(tablero, tablero)} — Estado {kid}")
        lineas = _rank_lines(rows)
        if lineas:
            embed.add_field(
                name="🏆 Alianzas",
                value="\n".join(lineas),
                inline=False,
            )
        else:
            embed.description = "No hay filas en el tablero por ahora."
        await self._send(interaction, embed)

    # -- /top-hornos --
    # Top por HORNO (y luego por poder) de la base LOCAL del bot
    # (db/users.sqlite, misma fuente que usa /jugador para resolver
    # nombres): NO toca la API, así que funciona con los 131 miembros
    # recuperados aunque Whiteout Stats no responda. El ranking solo
    # por poder ya existe y es /leaderboard: aquí NO se agrega un
    # /top-poder. Si la base está vacía, se dice claro (falta el
    # import de Player Sync), nunca se inventan jugadores.

    @app_commands.command(name="top-hornos", description="Top jugadores por horno (y luego por poder), de la base local del bot.")
    @app_commands.describe(limite="Cuántos jugadores mostrar (por defecto 10, máximo 25)")
    @_always_reply
    async def top_hornos(self, interaction: discord.Interaction, limite: int = 10):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        n = max(1, min(25, limite or 10))
        rows = await asyncio.to_thread(_top_furnaces, n)
        if not rows:
            await self._send(interaction, _error_embed(
                _t(lang, "tophornos_empty_t"),
                _t(lang, "tophornos_empty_x"),
                lang,
            ))
            return
        mapping = await asyncio.to_thread(_alliance_map)
        lineas = []
        for i, (fid, name, kid, alliance, power, furnace_lv) in enumerate(rows):
            tag = _alliance_tag(alliance, mapping)
            furnace = _furnace(furnace_lv) if _int0(furnace_lv) else "—"
            lineas.append(
                f"{i + 1}. **{name}** — [{tag}] • {furnace} • {_power(power)}"
            )
        embed = _card(_t(lang, "tophornos_title"), lang=lang)
        embed.add_field(
            name=_t(lang, "tophornos_list", n=len(rows)),
            value="\n".join(lineas),
            inline=False,
        )
        embed.add_field(
            name="ℹ️",
            value=_t(lang, "tophornos_note"),
            inline=False,
        )
        embed.set_footer(text=_t(lang, "footer_card"))
        await self._send(interaction, embed)

    # -- /pulse --

    @app_commands.command(name="pulse", description="Resumen de la red que sí podemos medir: estado 2087 y la base del bot.")
    @_always_reply
    async def pulse(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        status, data = await self._get(f"/states/{DEFAULT_KID}")
        total = await asyncio.to_thread(_local_total_members)
        by_state = await asyncio.to_thread(_member_count_by_state)
        embed = _card("Pulso TKA — lo que sí medimos")
        if status == 200 and isinstance(data, dict):
            s = data.get("state", data)
            _field(embed, "👥 Jugadores (estado 2087)", _num(s.get("player_count")))
            _field(embed, "🏰 Alianzas (estado 2087)", _num(s.get("alliance_count")))
            _field(embed, "⚡ Poder total (estado 2087)", _power(s.get("power")))
            _state_health_fields(embed, s, meta=data)
        _field(embed, "🤖 Jugadores rastreados por el bot", total)
        if by_state:
            embed.add_field(
                name="Por estado (base del bot)",
                value="\n".join(f"Estado {kid}: {n} jugadores" for kid, n in by_state),
                inline=False,
            )
        embed.add_field(
            name="⚠️ Ojo",
            value="Oracle muestra totales de toda su red (millones de jugadores, "
                  "miles de estados). Eso es de su propia base de datos, no es un "
                  "dato público de Whiteout Stats, así que no lo invento aquí. "
                  "Este pulso solo usa el estado 2087 y la base de tu bot.",
            inline=False,
        )
        await self._send(interaction, embed)

    # -- /transfers --

    @app_commands.command(name="transfers", description="Ventana de transferencias: lo que sí sabemos (sin inventar calendario).")
    @_always_reply
    async def transfers(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        by_state = await asyncio.to_thread(_member_count_by_state)
        _mst, _mdata = await self._get(
            f"/states/{DEFAULT_KID}/ranks",
            {"board": "migrant_score", "limit": 10})
        embed = _card("Transferencias — lo que sí sabemos")
        embed.description = (
            "Whiteout Stats **no tiene un endpoint público de ventana de "
            "transferencias**, así que no hay un calendario oficial que copiar. "
            "Lo que Oracle muestra como \"próxima ventana\" es su propia estimación, "
            "no un dato del juego. Aquí no invento fechas."
        )
        if by_state:
            embed.add_field(
                name="Jugadores rastreados por estado (ahora mismo)",
                value="\n".join(f"Estado {kid}: {n} jugadores" for kid, n in by_state),
                inline=False,
            )
        if _mst == 200:
            _lines = _rank_lines(_rows_from(_mdata))
            if _lines:
                embed.add_field(
                    name="🧳 Top Transfer/Migrant del estado 2087 (Whiteout Stats, gratis)",
                    value="\n".join(_lines)
                          + "\nEs el puntaje de transferencia de cada jugador, "
                            "no una ventana ni un calendario oficial.",
                    inline=False)
        embed.add_field(
            name="Cómo se detecta un cambio de estado",
            value="El sync diario del bot ya detecta cuando un jugador cambia de "
                  "estado y lo avisa en el Sync Log de #alliance-log. "
                  "Para una ventana futura, lo único fiable es el aviso del juego.",
            inline=False,
        )
        await self._send(interaction, embed)

    # -- /hive --

    @app_commands.command(name="hive", description="Colmena de una alianza: miembros con coordenadas y escudo (texto, no imagen).")
    @app_commands.describe(estado="Número del estado", tag="Tag de la alianza, tal como se escribe")
    @_always_reply
    async def hive(self, interaction: discord.Interaction, estado: int, tag: str):
        await interaction.response.defer(thinking=True)
        status, data = await self._get_alliance(estado, tag)
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"la alianza [{tag}] del estado {estado}"))
            return
        info, roster = _alliance_parts(data)
        embed = _card(f"Colmena [{info.get('abbr', tag)}] {info.get('name', '')}  •  Estado {estado}")
        embed.description = (
            "Mapa en texto: no genero una imagen falsa de la colmena. "
            "Cada miembro sale con sus coordenadas y su escudo, si Whiteout Stats "
            "lo tiene. Si dice \"sin datos\", es que esa ciudad no se ha escaneado, "
            "no que no tenga escudo."
        )
        # El roster básico no trae x/y ni escudo por miembro; se pide por jugador
        # solo para los primeros 10, para no gastar consultas. Las 10
        # consultas van EN PARALELO (asyncio.gather): el limitador de
        # 1,1 s entre consultas sigue vigente, pero las respuestas HTTP se
        # solapan en vez de sumarse una tras otra.
        async def _hive_line(member: dict):
            """(línea, estado_escudo, hora_dato) para la cobertura."""
            fid = member.get("fid") or member.get("chief_id")
            coord, shield = "—", "sin datos"
            state, stamp = "error", None
            if fid:
                st, pdata = await self._get(f"/players/{fid}", {"include": "base"})
                if st == 200 and isinstance(pdata, dict):
                    p = _player_from(pdata)
                    coord = _coords(p)
                    shield = _shield_text(p)
                    state = _shield_state(p)[0]
                    if state == "unknown":
                        state = "unscanned"
                    stamp = _data_timestamp(pdata, p)
            line = (
                f"**{member.get('nick_name', '?')}** — {_power(_member_field(member, 'power', 'total_power', 'score'))} • {coord} • {shield}"
            )
            return line, state, stamp

        top10 = sorted(roster, key=lambda x: _int0(_member_field(x, "power", "total_power", "score")), reverse=True)[:10]
        rows = await asyncio.gather(*(_hive_line(m) for m in top10))
        lineas = [r[0] for r in rows]
        if lineas:
            embed.add_field(name="🔝 Top 10 (coordenadas y escudo)", value="\n".join(lineas)[:1024], inline=False)
            # Cobertura real de escudos (opción 4): confirmados, sin
            # escudo confirmado y no escaneados por separado, con la
            # hora del dato más viejo y más nuevo que la API publicó.
            embed.add_field(
                name="🛡️ Cobertura de escudos",
                value=_hive_shield_coverage([(s, ts) for _l, s, ts in rows]),
                inline=False)
            _add_source_field(embed, data, None, "es")
        if not lineas:
            embed.add_field(
                name="Sin roster todavía",
                value="Whiteout Stats no devolvió miembros de esta alianza "
                      "(revisa que el tag sea exacto, con mayúsculas). "
                      "No invento la colmena; inténtalo en un rato.",
                inline=False)
        embed.add_field(
            name="Miembros en total",
            value=f"{info.get('count') or (len(roster) if roster else '—')} (aquí solo se muestran los 10 con más poder, "
                  "para no gastar las 5.000 consultas diarias)",
            inline=False,
        )
        await self._send(interaction, embed)

    # -- /arena --

    @staticmethod
    def _stored_avatar_url(fid):
        """Foto guardada del registro (db/users.sqlite). La respuesta
        base+heroes de Whiteout Stats a veces no trae avatar_url
        (probado con WahNah/Zakponeck: salía la inicial), pero el
        sync sí guarda la foto real de los miembros registrados."""
        try:
            root = os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))
            db_path = os.path.join(root, "db", "users.sqlite")
            if not os.path.exists(db_path):
                db_path = "db/users.sqlite"
            with closing(sqlite3.connect(db_path, timeout=30.0)) as conn:
                row = conn.execute(
                    "SELECT avatar_url FROM users WHERE fid = ?",
                    (fid,)).fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None

    async def _fetch_avatar_bytes(self, url):
        """Foto del jugador, máximo 25 MB y reducida a 512 px (fotos
        personalizadas pueden pasar de 2/10 MB: se rechazaban y salía
        la inicial, casos LordStachu/WahNah). Reintenta variantes:
        https, sin Accept y con Referer, por si el CDN filtra."""
        if not url or not str(url).startswith(("http://", "https://")):
            return None
        from urllib.parse import urlparse
        host = urlparse(str(url)).hostname or "?"
        ua = ("Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
              "Chrome/120 Mobile Safari/537.36")
        variants = [(str(url), {"User-Agent": ua, "Accept": "image/*"})]
        if str(url).startswith("http://"):
            variants.append(("https://" + str(url)[7:],
                             {"User-Agent": ua, "Accept": "image/*"}))
        variants.append((str(url), {"User-Agent": ua,
                                    "Referer": "https://whiteoutstats.com/"}))
        seen = set()
        for target, headers in variants:
            if (target, tuple(sorted(headers))) in seen:
                continue
            seen.add((target, tuple(sorted(headers))))
            try:
                timeout = aiohttp.ClientTimeout(total=10, connect=4)
                async with self._session_for().get(
                        target, timeout=timeout, headers=headers) as resp:
                    if resp.status != 200:
                        logger.warning("TKA avatar: %s HTTP %s",
                                       host, resp.status)
                        continue
                    # OJO: content.read(n) en aiohttp puede devolver
                    # solo el primer trozo disponible, no el cuerpo
                    # entero: un PNG de 38 KB llegaba truncado, la
                    # normalización fallaba y salía la inicial (WahNah
                    # W aunque la URL daba 200 PNG en mini-2). Se lee
                    # completo por trozos con tope de 25 MB.
                    chunks, total = [], 0
                    async for chunk in resp.content.iter_chunked(65536):
                        total += len(chunk)
                        if total > 25_000_000:
                            break
                        chunks.append(chunk)
                    data = b"".join(chunks) if total <= 25_000_000 else b""
                    avatar = await asyncio.to_thread(
                        _normalize_avatar_bytes, data)
                    if not avatar:
                        logger.warning(
                            "TKA avatar: %s no es imagen válida "
                            "(%s, %s bytes)", host, resp.content_type,
                            len(data))
                        continue
                    return avatar
            except Exception as exc:
                logger.warning("TKA avatar: %s %s", host,
                               type(exc).__name__)
        return None

    async def _player_avatar_bytes(self, player, data, fid):
        """Prueba cada candidata hasta que una descargue; la guardada
        en el registro es el último respaldo, no solo si falta la API."""
        stored = await asyncio.to_thread(self._stored_avatar_url, fid)
        candidates = _avatar_candidates(player, data, stored)
        for url in candidates:
            avatar = await self._fetch_avatar_bytes(url)
            if avatar:
                return avatar
        # Respaldo base fresco: /arena pide base,heroes y esa copia a
        # veces viene sin avatar_url o con una caducada, mientras
        # /jugador (base,ranks,...) sí trae la foto actual. Solo si
        # todo lo anterior falló se gasta esta consulta extra.
        try:
            status, fresh = await self._get(
                f"/players/{fid}", {"include": "base"}, no_cache=True)
            if status == 200 and isinstance(fresh, dict):
                fresh_player = _player_from(fresh)
                for url in _avatar_candidates(fresh_player, fresh, None):
                    if url in candidates:
                        continue
                    candidates.append(url)
                    avatar = await self._fetch_avatar_bytes(url)
                    if avatar:
                        return avatar
        except Exception as exc:
            logger.warning("TKA avatar base: %s", type(exc).__name__)
        # Último respaldo real: el roster de su alianza también trae
        # avatar_url por miembro (docs API). Si la base y el registro
        # vienen sin foto, de ahí sale sin inventar nada.
        alliance = (player or {}).get("alliance") or {}
        kid = (player or {}).get("kid")
        tag = alliance.get("abbr")
        if kid and tag:
            try:
                status, roster = await self._get(
                    f"/alliances/{kid}/{tag}", {"include": "roster"})
                members = []
                if status == 200 and isinstance(roster, dict):
                    members = (roster.get("members")
                               or roster.get("roster") or [])
                for member in members:
                    if str(member.get("fid") or member.get("chief_id")) == str(fid):
                        for url in _avatar_candidates(member, None, None):
                            if url in candidates:
                                continue
                            avatar = await self._fetch_avatar_bytes(url)
                            if avatar:
                                return avatar
                        break
            except Exception as exc:
                logger.warning("TKA avatar roster: %s",
                               type(exc).__name__)
        logger.warning(
            "TKA avatar: sin foto fid=%s candidatas=%s guardada=%s",
            fid, len(candidates), bool(stored))
        return None

    @app_commands.command(name="arena", description="Arena Lineup de un jugador: sus 5 héroes y el equipo de cada uno.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply
    async def arena(self, interaction: discord.Interaction, jugador: str):
        await self._arena_impl(interaction, jugador)

    async def _arena_impl(self, interaction, jugador: str,
                          refresh: bool = False):
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        try:
            fid, error, note = await self._resolve_fid(jugador, lang)
            if error:
                await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), error, lang))
                return
            # Solo base + heroes: los ranks, tropas y chief_gear no hacen
            # falta para la alineación de arena, así que no se piden
            # (una llamada más ligera = respuesta más rápida y menos
            # consultas gastadas). `heroes` ya trae el equipo de cada
            # héroe según la documentación de Whiteout Stats.
            params = {"include": "base,heroes"}
            if refresh:
                params["wait"] = 20
            status, data = await self._get(
                f"/players/{fid}", params, no_cache=refresh
            )
            if status != 200 or not isinstance(data, dict):
                await self._send(interaction, self._api_error(
                    status, _t(lang, "what_player", fid=fid), lang))
                return
            p = _player_from(data)
            heroes = _parse_heroes(p)
            last_data = data
            if not refresh and not heroes:
                # Whiteout Stats puede no tener la alineación guardada:
                # la copia que guarda solo trae `base` si el perfil
                # completo de ese jugador nunca se escaneó (p. ej. FID
                # 337309163: /jugador trae base pero ni ranks, ni tropas,
                # ni chief_gear, ni héroes). Oracle sí la tenía porque
                # guarda sus propios barridos y su "Refresh lineup" la
                # re-escanea en vivo desde el juego. Whiteout Stats
                # ofrece lo mismo con `wait`: retiene la llamada hasta
                # que termina la búsqueda en vivo (wait=20: 60 s se
                # percibía como «no responde», fix mini-2). Un solo reintento y
                # solo cuando la primera llamada no trajo héroes. Si
                # sigue sin haber nada, se dice que no hay datos: nunca
                # se inventa una alineación.
                status2, data2 = await self._get(
                    f"/players/{fid}", {"include": "base,heroes", "wait": 20}
                )
                if status2 == 200 and isinstance(data2, dict):
                    last_data = data2
                    p = _player_from(data2)
                    heroes = _parse_heroes(p)
            if not heroes:
                await self._send(interaction, _error_embed(
                    _t(lang, "arena_no_data_t"),
                    _t(lang, "arena_no_data_x",
                       name=p.get('nick_name', 'este jugador'), fid=fid)
                    + _retry_info_text(last_data, lang) + "\n"
                    + _source_confidence_text(
                        last_data, p, lang,
                        ["alineación de arena (no escaneada u oculta; "
                         "no se puede distinguir)"]),
                    lang,
                ), view=self._refresh_view(
                    interaction, "arena", jugador, lang))
                return
            alliance = p.get("alliance") or {}
            lab = _labyrinth_score(p, data)
            # Tarjeta de imagen (como Oracle); si PIL falla, la tarjeta
            # de texto de antes para no dejar el comando sin respuesta.
            avatar_bytes = await self._player_avatar_bytes(p, last_data, fid)
            try:
                png = await asyncio.to_thread(
                    render_arena_card, heroes,
                    _gear_player_line(p, fid), lab, lang,
                    _arena_source_plain(last_data, p, lang),
                    avatar_bytes, p.get("nick_name"))
            except Exception as exc:
                logger.warning("TKA Oracle: no se pudo dibujar la arena: %s", exc)
                png = None
            if png:
                caption = _t(lang, "arena_caption",
                             name=p.get("nick_name", "Jugador"),
                             kid=p.get("kid", "—"),
                             lab=_num(lab) if lab is not None else "—",
                             fid=p.get("fid", fid))
                caption = (f"{caption}\n"
                           f"{_source_confidence_text(last_data, p, lang)}")
                if note:
                    caption = f"{caption}\n{note}"
                await self._send_file(
                    interaction, png, f"arena-{fid}.png", caption,
                    view=self._refresh_view(
                        interaction, "arena", jugador, lang))
                return
            embed = _card(
                f"Arena Lineup — {p.get('nick_name', 'Jugador')}  •  {_t(lang, 'state_label')} {p.get('kid', '—')}",
                lang=lang,
            )
            if p.get("avatar_url"):
                embed.set_thumbnail(url=p["avatar_url"])
            _field(embed, _t(lang, "f_labyrinth"), _num(lab) if lab is not None else "—")
            _field(embed, _t(lang, "f_alliance"), f"[{alliance.get('abbr', '—')}] {alliance.get('name', '')}".strip())
            _field(embed, _t(lang, "f_furnace"), _furnace(p.get("furnace_level")))
            labels = _GEAR_LABELS_I18N.get(lang) or _GEAR_LABELS_I18N["es"]
            for i, hero in enumerate(heroes[:5]):
                gear = hero["gear"]
                if gear:
                    gear_text = "  •  ".join(
                        f"{labels[slot]} {_t(lang, 'lvl_abbr')} {_gear_level_of(gear[slot])}" for slot in GEAR_SLOTS if slot in gear
                    )
                else:
                    gear_text = _t(lang, "hero_gear_unavailable")
                embed.add_field(
                    name=f"{i + 1}. {hero['name']}",
                    value=f"{_t(lang, 'lvl_abbr')} {hero['level']}  •  {hero['stars']}★  •  {_t(lang, 'skills_label')} {hero['skills']}\n{gear_text}",
                    inline=False,
                )
            embed.add_field(
                name=_t(lang, "f_fid"),
                value=f"`{p.get('fid', fid)}`",
                inline=False,
            )
            if note:
                embed.add_field(name=_t(lang, "f_dup"), value=str(note)[:1024], inline=False)
            _add_source_field(embed, last_data, p, lang)
            embed.set_footer(text=_t(lang, "footer_card"))
            embed.color = 0xF5B301
            await self._send(
                interaction, embed,
                view=self._refresh_view(interaction, "arena", jugador, lang))
        except Exception as exc:  # nunca dejar un defer sin respuesta
            logger.exception("TKA Oracle: /arena %s falló: %s", jugador, exc)
            await self._send(interaction, _error_embed(
                _t(lang, "arena_fail_t"),
                _t(lang, "arena_fail_x"),
                lang,
            ))

    @arena.autocomplete("jugador")
    async def _arena_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @app_commands.command(name="tablas", description="Tablas estilo Oracle en TKA: rankings, progresión, prep rating y coronas de un jugador.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply(timeout=90)
    async def tablas(self, interaction: discord.Interaction, jugador: str):
        await self._tablas_impl(interaction, jugador)

    async def _tablas_impl(self, interaction, jugador: str):
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        fid, error, note = await self._resolve_fid(jugador, lang)
        if error:
            await self._send(interaction, _error_embed(
                _t(lang, "err_not_found_t"), error, lang))
            return
        status, data = await self._get(
            f"/players/{fid}", {"include": "base,ranks"})
        try:
            _st, stats_data = await asyncio.wait_for(
                self._get(f"/players/{fid}/stats"), timeout=8)
        except Exception:
            _st, stats_data = 503, None
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(
                status, _t(lang, "what_player", fid=fid), lang))
            return
        p = _player_from(data)
        stats_data = stats_data if _st == 200 else None
        await asyncio.to_thread(_record_progression, fid, p, data)
        rows = await asyncio.to_thread(_progression_rows, fid)
        avatar_bytes = await self._player_avatar_bytes(p, data, fid)
        name = p.get("nick_name") or "Jugador"
        cards = [
            ("rankings", lambda: render_rankings_card(
                p, data, stats_data, avatar_bytes)),
            ("progresion", lambda: render_progression_card(
                name, rows, avatar_bytes)),
            ("prep-rating", lambda: render_unavailable_card(
                "PREP RATING", name, "SvS prep performance · 0-100",
                "El rating de preparación no está en la API gratis "
                "(puntos prep en vivo = Frosty). Usa /prep para la "
                "cuenta atrás y el último SvS.", avatar_bytes)),
            ("coronas", lambda: render_unavailable_card(
                "CROWNS", name, "Coronas, reinados y conquistas",
                "La API gratis no da coronas por jugador. Usa "
                "/svs-historial para el rey del estado cuando se "
                "conoce.", avatar_bytes)),
        ]
        caption = (f"Tablas de **{name}** • Estado {p.get('kid', '—')} • "
                   f"FID {p.get('fid', fid)}\n"
                   f"{_source_confidence_text(data, p, lang)}")
        if note:
            caption = f"{caption}\n{note}"
        sent = False
        for slug, render in cards:
            try:
                png = await asyncio.to_thread(render)
            except Exception as exc:
                logger.warning("TKA Oracle: tabla %s falló: %s", slug, exc)
                png = None
            if png:
                await self._send_file(
                    interaction, png, f"tablas-{slug}-{fid}.png",
                    caption if not sent else "")
                sent = True
        if not sent:
            await self._send(interaction, _error_embed(
                _t(lang, "err_generic_t"), _t(lang, "err_generic_x"), lang))

    @tablas.autocomplete("jugador")
    async def _tablas_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    # -- /perfil (menú de jugador estilo Oracle, sin pago) --

    @app_commands.command(name="perfil", description="Menú de jugador estilo Oracle: Overview, Heroes, Standings, History y Redemptions.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply(timeout=90)
    async def perfil(self, interaction: discord.Interaction, jugador: str):
        await self._perfil_impl(interaction, jugador)

    async def _perfil_fetch(self, fid, refresh=False):
        params = {"include": "base,ranks,heroes,chief_gear,troops"}
        if refresh:
            params["wait"] = 60
        status, data = await self._get(
            f"/players/{fid}", params, no_cache=refresh)
        try:
            _st, stats_data = await asyncio.wait_for(
                self._get(f"/players/{fid}/stats", no_cache=refresh),
                timeout=20 if refresh else 8)
        except Exception:
            _st, stats_data = 503, None
        return status, data, (stats_data if _st == 200 else None)

    async def _perfil_impl(self, interaction, jugador: str):
        if not interaction.response.is_done():
            await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        fid, error, note = await self._resolve_fid(jugador, lang)
        if error:
            await self._send(interaction, _error_embed(
                _t(lang, "err_not_found_t"), error, lang))
            return
        status, data, stats_data = await self._perfil_fetch(fid)
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(
                status, _t(lang, "what_player", fid=fid), lang))
            return
        p = _player_from(data)
        await asyncio.to_thread(_record_progression, fid, p, data)
        appointments = None
        if p.get("office") not in (None, "", 0, "0") and p.get("kid"):
            _ast, adata = await self._get(
                f"/states/{p['kid']}/appointments", {"wait": 0})
            appointments = adata if _ast == 200 and isinstance(adata, dict) else None
        ctx = {
            "fid": fid, "jugador": jugador, "lang": lang, "note": note,
            "player": p, "data": data, "stats_data": stats_data,
            "avatar_bytes": await self._player_avatar_bytes(p, data, fid),
            "owner_id": getattr(getattr(interaction, "user", None),
                                "id", None),
            "appointments": appointments,
        }
        view = _PlayerMenuView(self, ctx, "overview")
        png = await self._perfil_page_png(ctx, "overview")
        if not png:
            await self._send(interaction, _error_embed(
                _t(lang, "err_generic_t"), _t(lang, "err_generic_x"), lang))
            return
        await self._send_file(
            interaction, png, f"perfil-overview-{fid}.png",
            self._perfil_caption(ctx), view=view)

    def _perfil_caption(self, ctx):
        p, fid, lang = ctx["player"], ctx["fid"], ctx["lang"]
        caption = (f"Perfil de **{p.get('nick_name') or 'Jugador'}** • "
                   f"Estado {p.get('kid', '—')} • FID {p.get('fid', fid)}\n"
                   f"{_source_confidence_text(ctx['data'], p, lang)}")
        fine = _player_fine_lines(p, ctx.get("appointments"))
        if fine:
            caption = caption + "\n" + "\n".join(fine)
        ratios = _exclusive_ratio_lines(p)
        if ratios:
            caption = caption + "\n🗡️ " + " · ".join(ratios[:2])
        if ctx.get("note"):
            caption = f"{caption}\n{ctx['note']}"
        return caption[:1950]

    async def _perfil_page_png(self, ctx, page):
        p, fid = ctx["player"], ctx["fid"]
        name = p.get("nick_name") or "Jugador"
        avatar = ctx.get("avatar_bytes")
        try:
            if page == "heroes":
                heroes = _parse_heroes(p)
                if heroes:
                    return await asyncio.to_thread(
                        render_arena_card, heroes,
                        _gear_player_line(p, fid),
                        _labyrinth_score(p, ctx["data"]), ctx["lang"],
                        _arena_source_plain(ctx["data"], p, ctx["lang"]),
                        avatar, name)
                return await asyncio.to_thread(
                    render_unavailable_card, "HEROES & GEAR", name,
                    "Arena Lineup",
                    "Alineación no escaneada u oculta. Pulsa Refrescar "
                    "para buscarla en vivo.", avatar)
            if page == "standings":
                return await asyncio.to_thread(
                    render_rankings_card, p, ctx["data"],
                    ctx.get("stats_data"), avatar)
            if page == "history":
                rows = await asyncio.to_thread(_progression_rows, fid)
                return await asyncio.to_thread(
                    render_progression_card, name, rows, avatar)
            if page == "redemptions":
                summary = await asyncio.to_thread(
                    _redemption_summary, fid)
                return await asyncio.to_thread(
                    render_redemptions_card, name, summary, avatar)
            if page == "events":
                if "event_scores" not in ctx:
                    st,data=await self._get(f"/players/{fid}/event-scores",{"limit":50,"max_age":86400})
                    ctx["event_scores"]=_event_rows(data) if st==200 else []
                rows=ctx.get("event_scores") or []
                sections=[("Event Scores",[(r.get('rank'),_event_label(r),_num(r.get('score'))) for r in rows[:5]]),("Historial",[f"{_event_label(r)} · #{r.get('rank','—')} · {_num(r.get('score'))}" for r in rows[:5]] or ["Sin eventos en top 100"]),("Nota",["Snapshot antes del final","Top 100; ausencia ≠ cero","Officer/Armament/Brothers/King"])]
                return await asyncio.to_thread(render_state_page_card,p.get("kid") or "—",f"{name} Eventos"[:48],sections)
            if page == "map":
                return await asyncio.to_thread(
                    render_location_card, p, ctx["data"], fid, avatar)
            if page == "island":
                return await asyncio.to_thread(
                    render_island_card, p, ctx["data"], fid, avatar)
            return await asyncio.to_thread(
                render_overview_card, p, ctx["data"], fid, avatar)
        except Exception as exc:
            logger.warning("TKA Oracle: página %s de /perfil falló: %s",
                           page, exc)
            return None

    async def _perfil_show(self, interaction, view, page):
        await interaction.response.defer()
        png = await self._perfil_page_png(view.ctx, page)
        if not png:
            await interaction.followup.send(
                "No se pudo dibujar esa página; la tarjeta anterior "
                "sigue válida.", ephemeral=True)
            return
        view.page = page
        new_view = _PlayerMenuView(self, view.ctx, page)
        import io
        file = discord.File(io.BytesIO(png),
                            filename=f"perfil-{page}-{view.ctx['fid']}.png")
        await interaction.edit_original_response(
            content=self._perfil_caption(view.ctx),
            attachments=[file], view=new_view)

    async def _perfil_button(self, interaction, view, action):
        """Botones Oracle: S<estado> / [TAG] Alliance / mapa / isla.

        Navegan de verdad en el mismo mensaje a la tarjeta completa
        de estado/alianza (no embed efímero pobre), con vuelta.
        """
        ctx = view.ctx
        p = ctx["player"]
        if action in ("map", "island"):
            await self._perfil_show(interaction, view, action)
            return
        if action == "state":
            actx = ctx.get("back_alliance") or {
                "kid": p.get("kid"),
                "state_ctx": {"kid": p.get("kid"),
                              "lang": ctx.get("lang", "es"),
                              "boards_cache": {}}}
            state_ctx = await self._ensure_state_ctx(actx)
            if not state_ctx:
                await interaction.response.send_message(
                    "No pude leer ese estado ahora (API gratis).",
                    ephemeral=True)
                return
            if ctx.get("back_alliance"):
                ctx["back_alliance"]["state_ctx"] = state_ctx
            state_view = _StateMenuView(self, state_ctx, "overview")
            await self._estado_show(interaction, state_view, "overview")
            return
        # alliance
        if ctx.get("back_alliance"):
            await interaction.response.defer()
            await self._alliance_show(
                interaction, ctx["back_alliance"], "overview")
            return
        alliance = _alliance_dict(p)
        tag = alliance.get("abbr")
        if not tag:
            await interaction.response.send_message(
                "Sin alianza escaneada para este jugador.", ephemeral=True)
            return
        await interaction.response.defer()
        status, data = await self._get_alliance(p.get("kid"), tag)
        if status != 200 or not isinstance(data, dict):
            await interaction.followup.send(
                "No pude leer esa alianza ahora (API gratis).",
                ephemeral=True)
            return
        info, roster = _alliance_parts(data)
        actx = {"state_ctx": {"kid": p.get("kid"),
                              "lang": ctx.get("lang", "es"),
                              "boards_cache": {}},
                "kid": p.get("kid"), "tag": tag,
                "info": {**info, "abbr": info.get("abbr") or tag},
                "roster": roster, "alliance_page": 0,
                "back_player": ctx}
        ctx["back_alliance"] = actx
        await self._alliance_show(interaction, actx, "overview")

    async def _perfil_refresh(self, interaction, view):
        ctx = view.ctx
        key = ("perfil", str(ctx["fid"]))
        now = time.monotonic()
        last = self._refresh_last.get(key, 0.0)
        if now - last < 90:
            await interaction.response.send_message(
                f"Espera {int(90 - (now - last))} s para refrescar otra "
                "vez (Whiteout Stats gratis: 60/min y 5.000/día).",
                ephemeral=True)
            return
        self._refresh_last[key] = now
        await interaction.response.defer()
        status, data, stats_data = await self._perfil_fetch(
            ctx["fid"], refresh=True)
        if status == 200 and isinstance(data, dict):
            ctx["data"], ctx["stats_data"] = data, stats_data
            ctx.pop("event_scores", None)
            ctx["player"] = _player_from(data)
            avatar = await self._player_avatar_bytes(
                ctx["player"], data, ctx["fid"])
            if avatar:
                ctx["avatar_bytes"] = avatar
            await asyncio.to_thread(
                _record_progression, ctx["fid"], ctx["player"], data)
        png = await self._perfil_page_png(ctx, view.page)
        if not png:
            await interaction.followup.send(
                "No se pudo refrescar; la tarjeta anterior sigue "
                "válida con su fecha.", ephemeral=True)
            return
        import io
        file = discord.File(
            io.BytesIO(png),
            filename=f"perfil-{view.page}-{ctx['fid']}.png")
        await interaction.edit_original_response(
            content=self._perfil_caption(ctx), attachments=[file],
            view=_PlayerMenuView(self, ctx, view.page))

    @perfil.autocomplete("jugador")
    async def _perfil_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)



    # -- /simular --

    @app_commands.command(name="simular", description="Simulador de batalla (ESTIMACIÓN): compara dos jugadores y estima quién gana.")
    @app_commands.describe(
        jugador1="Nombre (si está en TKA/ZUO/tka) o FID del primer jugador",
        jugador2="Nombre (si está en TKA/ZUO/tka) o FID del segundo jugador",
        modo="jugador: 1 contra 1 • rally: rally contra rally • arena: alineación contra alineación",
        tropas1="Solo para rally: cuántas tropas manda el jugador 1 (ej. 120000)",
        tropas2="Solo para rally: cuántas tropas manda el jugador 2 (ej. 120000)",
    )
    @app_commands.choices(modo=[
        app_commands.Choice(name="jugador — 1 contra 1", value="jugador"),
        app_commands.Choice(name="rally — rally contra rally", value="rally"),
        app_commands.Choice(name="arena — alineación contra alineación", value="arena"),
    ])
    @_always_reply
    async def simular(self, interaction: discord.Interaction, jugador1: str,
                      jugador2: str, modo: str = "jugador",
                      tropas1: str | None = None, tropas2: str | None = None):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        try:
            fid1, err1, note1 = await self._resolve_fid(jugador1, lang)
            if err1:
                await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), err1, lang))
                return
            fid2, err2, note2 = await self._resolve_fid(jugador2, lang)
            if err2:
                await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), err2, lang))
                return
            if fid1 == fid2:
                await self._send(interaction, _error_embed(
                    _t(lang, "sim_same_t"),
                    _t(lang, "sim_same_x"),
                    lang,
                ))
                return
            t1 = _parse_tropas(tropas1)
            t2 = _parse_tropas(tropas2)
            if modo == "rally" and (t1 is None or t2 is None):
                await self._send(interaction, _error_embed(
                    _t(lang, "sim_no_troops_t"),
                    _t(lang, "sim_no_troops_x"),
                    lang,
                ))
                return
            # Las dos consultas en paralelo: el lock solo reserva el hueco
            # de 1,1 s, las llamadas HTTP ya corren a la vez.
            (st1, d1), (st2, d2) = await asyncio.gather(
                self._get(f"/players/{fid1}",
                          {"include": "base,heroes,ranks,chief_gear,troops"}),
                self._get(f"/players/{fid2}",
                          {"include": "base,heroes,ranks,chief_gear,troops"}),
            )
            if st1 != 200 or not isinstance(d1, dict):
                await self._send(interaction, self._api_error(
                    st1, _t(lang, "what_player", fid=fid1), lang))
                return
            if st2 != 200 or not isinstance(d2, dict):
                await self._send(interaction, self._api_error(
                    st2, _t(lang, "what_player", fid=fid2), lang))
                return
            p1 = d1.get("player", d1) if isinstance(d1.get("player"), dict) else d1
            p2 = d2.get("player", d2) if isinstance(d2.get("player"), dict) else d2
            s1 = _score_player(p1, d1, modo, t1, lang)
            s2 = _score_player(p2, d2, modo, t2, lang)
            prob1 = _win_probability(s1["total"], s2["total"])
            conf = _confidence(min(len(s1["factors"]), len(s2["factors"])), lang)
            n1 = p1.get("nick_name", "Jugador 1")
            n2 = p2.get("nick_name", "Jugador 2")
            modo_label = {"jugador": _t(lang, "sim_mode_jugador"),
                          "rally": _t(lang, "sim_mode_rally"),
                          "arena": _t(lang, "sim_mode_arena")}.get(modo, modo)
            ganador = n1 if prob1 >= 0.5 else n2
            prob_g = max(prob1, 1 - prob1)
            embed = _card(f"{_t(lang, 'sim_title_prefix')} — {n1} vs {n2}", lang=lang)
            embed.description = (
                f"**{_t(lang, 'sim_desc_mode', mode=modo_label)}**\n"
                f"**{_t(lang, 'sim_desc_est', winner=ganador, prob=f'{prob_g:.0%}')}**\n"
                f"**{_t(lang, 'sim_desc_conf', conf=conf, n=min(len(s1['factors']), len(s2['factors'])))}**"
            )
            for name, player, score in ((n1, p1, s1), (n2, p2, s2)):
                lineas = []
                for factor, (value, detalle) in score["factors"].items():
                    peso = score["weights"].get(factor, 0) / score["total_w"]
                    lineas.append(
                        f"{_factor_label(factor, lang)}: {value:.2f} "
                        f"({_t(lang, 'sim_weight')} {peso:.0%}) — {detalle}"
                    )
                faltan = [label for key, label in _FACTOR_LABEL_I18N[lang].items()
                          if key in score["all_weights"] and key not in score["factors"]]
                if faltan:
                    lineas.append(_t(lang, "sim_no_data", lista=", ".join(faltan)))
                gear_text = _chief_gear_text(player, lang)
                if gear_text:
                    lineas.append(_t(lang, "sim_gear_line", gear=gear_text))
                embed.add_field(
                    name=f"{name} — {_t(lang, 'sim_score_label')} {score['total']:.2f}",
                    value="\n".join(lineas) if lineas else _t(lang, "no_data"),
                    inline=False,
                )
            # Último escaneo de cada lado (no tiempo real) + razones.
            for name, player, data in ((n1, p1, d1), (n2, p2, d2)):
                embed.add_field(
                    name=f"🕒 {name} — último escaneo",
                    value=_source_confidence_text(data, player, lang),
                    inline=False)
            diffs = []
            for factor in set(s1["factors"]) & set(s2["factors"]):
                dlt = s1["factors"][factor][0] - s2["factors"][factor][0]
                if abs(dlt) > 0.01:
                    diffs.append((abs(dlt), _factor_label(factor, lang),
                                  n1 if dlt > 0 else n2))
            if diffs:
                diffs.sort(reverse=True)
                embed.add_field(
                    name="📌 Razones principales",
                    value="\n".join(
                        f"• {label}: ventaja {who}"
                        for _d, label, who in diffs[:3]),
                    inline=False)
            embed.set_footer(text=_t(lang, "footer_simular"))
            if note1:
                embed.add_field(name=f"{_t(lang, 'f_dup')} {_t(lang, 'dup_p1')}", value=note1, inline=False)
            if note2:
                embed.add_field(name=f"{_t(lang, 'f_dup')} {_t(lang, 'dup_p2')}", value=note2, inline=False)
            await self._send(interaction, embed)
        except Exception as exc:  # nunca dejar un defer sin respuesta
            logger.exception("TKA Oracle: /simular %s vs %s falló: %s", jugador1, jugador2, exc)
            await self._send(interaction, _error_embed(
                _t(lang, "sim_fail_t"),
                _t(lang, "sim_fail_x"),
                lang,
            ))

    @simular.autocomplete("jugador1")
    async def _simular_autocomplete1(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @simular.autocomplete("jugador2")
    async def _simular_autocomplete2(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    # -- /comparar --
    # Comparación lado a lado estilo reporte de batalla (como las
    # capturas de Brandon: Zakponeck vs STEVE, Lord Stachu vs Slayer).
    # La IMAGEN solo muestra datos reales (nombre, alianza, horno,
    # poder, kills, 6 piezas de equipo de gobernador y top 3 héroes
    # de cada lado): nunca dice quién gana. La VENTAJA va solo en el
    # texto, con el MISMO estimador transparente de /simular (sin
    # inventar una fórmula nueva): poder, héroes, horno, equipo de
    # gobernador y tropas si las hay, con la misma logística limitada
    # a 5%-95% y marcada como ESTIMACIÓN. Un lado sin equipo o sin
    # héroes sale como "Sin datos", nunca inventado.

    @app_commands.command(name="comparar", description="Compara 2 a 4 jugadores lado a lado: poder, horno, kills, héroes y ventaja estimada.")
    @app_commands.describe(
        jugador1="Nombre (si está en TKA/ZUO/tka) o FID del primer jugador",
        jugador2="Nombre (si está en TKA/ZUO/tka) o FID del segundo jugador",
        jugador3="Opcional: tercer jugador (nombre o FID)",
        jugador4="Opcional: cuarto jugador (nombre o FID)",
    )
    @_always_reply
    async def comparar(self, interaction: discord.Interaction, jugador1: str, jugador2: str, jugador3: str | None = None, jugador4: str | None = None):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        try:
            fid1, err1, note1 = await self._resolve_fid(jugador1, lang)
            if err1:
                await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), err1, lang))
                return
            fid2, err2, note2 = await self._resolve_fid(jugador2, lang)
            if err2:
                await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), err2, lang))
                return
            if fid1 == fid2:
                await self._send(interaction, _error_embed(
                    _t(lang, "sim_same_t"),
                    _t(lang, "sim_same_x"),
                    lang,
                ))
                return
            extras=[x for x in (jugador3,jugador4) if x]
            if extras:
                fids=[fid1,fid2]
                for raw in extras:
                    fx,errx,_nx=await self._resolve_fid(raw,lang)
                    if errx:
                        await self._send(interaction,_error_embed(_t(lang,"err_not_found_t"),errx,lang));return
                    if fx not in fids: fids.append(fx)
                results=await asyncio.gather(*(self._get(f"/players/{fx}",{"include":"base,heroes,chief_gear,troops,ranks","max_age":3600}) for fx in fids))
                players=[]
                for fx,(st,data) in zip(fids,results):
                    if st!=200 or not isinstance(data,dict):
                        await self._send(interaction,self._api_error(st,_t(lang,"what_player",fid=fx),lang));return
                    players.append((fx,_player_from(data),data))
                # Eventos recientes opcionales, sin bloquear comparación si fallan.
                ev_results=await asyncio.gather(*(self._get(f"/players/{fx}/event-scores",{"limit":3,"max_age":86400}) for fx in fids),return_exceptions=True)
                embed=_card(f"Comparación {len(players)} jugadores",lang=lang)
                for (fx,pl,data),ev in zip(players,ev_results):
                    score=_score_player(pl,data,"jugador",None,lang)
                    evrows=_event_rows(ev[1]) if isinstance(ev,tuple) and ev[0]==200 else []
                    evtxt="; ".join(f"{_event_label(r)} #{r.get('rank','—')}" for r in evrows[:2]) or "sin top100"
                    heroes=_parse_heroes(pl)
                    embed.add_field(name=f"{pl.get('nick_name') or fx} · S{pl.get('kid','—')}",value=f"Poder {_power(pl.get('power'))} · Kills {_power(pl.get('kills'))}\nHorno {_furnace(pl.get('furnace_level'))} · Héroes {len(heroes)}\nScore est. {score['total']:.2f} · Eventos: {evtxt}",inline=False)
                embed.description="Comparación gratis con último escaneo; score es estimación, no resultado del juego."
                await self._send(interaction,embed)
                sections=[(str(pl.get('nick_name') or fx),[f"Poder {_power(pl.get('power'))}",f"Kills {_power(pl.get('kills'))}",f"Horno {_furnace(pl.get('furnace_level'))}",f"Héroes {len(_parse_heroes(pl))}"]) for fx,pl,data in players]
                png=await asyncio.to_thread(render_state_page_card,players[0][1].get('kid') or '—',f"Comparar {len(players)}",sections)
                if png: await self._send_file(interaction,png,"comparar-multi.png",f"Comparación de {len(players)} jugadores • Whiteout Stats gratis")
                return
            # Las dos consultas en paralelo, como /simular.
            (st1, d1), (st2, d2) = await asyncio.gather(
                self._get(f"/players/{fid1}", {"include": "base,heroes,chief_gear"}),
                self._get(f"/players/{fid2}", {"include": "base,heroes,chief_gear"}),
            )
            if st1 != 200 or not isinstance(d1, dict):
                await self._send(interaction, self._api_error(
                    st1, _t(lang, "what_player", fid=fid1), lang))
                return
            if st2 != 200 or not isinstance(d2, dict):
                await self._send(interaction, self._api_error(
                    st2, _t(lang, "what_player", fid=fid2), lang))
                return
            p1 = d1.get("player", d1) if isinstance(d1.get("player"), dict) else d1
            p2 = d2.get("player", d2) if isinstance(d2.get("player"), dict) else d2
            n1 = p1.get("nick_name", "Jugador 1")
            n2 = p2.get("nick_name", "Jugador 2")

            # Ventaja: EL MISMO estimador de /simular, modo jugador
            # (poder, héroes, horno, equipo de gobernador, tropas si
            # las hay). Solo texto: la imagen no lleva ganador.
            s1 = _score_player(p1, d1, "jugador", None, lang)
            s2 = _score_player(p2, d2, "jugador", None, lang)
            prob1 = _win_probability(s1["total"], s2["total"])
            ganador = n1 if prob1 >= 0.5 else n2
            prob_g = max(prob1, 1 - prob1)
            sw, sl = (s1["total"], s2["total"]) if prob1 >= 0.5 else (s2["total"], s1["total"])
            conf = _confidence(min(len(s1["factors"]), len(s2["factors"])), lang)

            embed = _card(f"{_t(lang, 'comparar_title')} — {n1} vs {n2}", lang=lang)
            embed.description = (
                f"**{_t(lang, 'comparar_ventaja', winner=ganador, prob=f'{prob_g:.0%}', sw=sw, sl=sl)}**\n"
                f"**{_t(lang, 'sim_desc_conf', conf=conf, n=min(len(s1['factors']), len(s2['factors'])))}**"
            )

            def _gear_score_text(player):
                score, detail = _chief_gear_score(player, lang)
                if score is None:
                    return _t(lang, "no_data")
                return f"{score:.2f} ({detail})"

            _field(embed, _t(lang, "f_power"),
                   f"{n1}: {_power(p1.get('power'))}\n{n2}: {_power(p2.get('power'))}")
            _field(embed, _t(lang, "f_furnace"),
                   f"{n1}: {_furnace(p1.get('furnace_level'))}\n{n2}: {_furnace(p2.get('furnace_level'))}")
            _field(embed, _t(lang, "f_kills"),
                   f"{n1}: {_num(p1.get('kills'))}\n{n2}: {_num(p2.get('kills'))}")
            embed.add_field(
                name=_t(lang, "comparar_gear_score"),
                value=f"{n1}: {_gear_score_text(p1)}\n{n2}: {_gear_score_text(p2)}",
                inline=False,
            )
            embed.set_footer(text=_t(lang, "footer_card"))
            if note1:
                embed.add_field(name=f"{_t(lang, 'f_dup')} {_t(lang, 'dup_p1')}", value=note1, inline=False)
            if note2:
                embed.add_field(name=f"{_t(lang, 'f_dup')} {_t(lang, 'dup_p2')}", value=note2, inline=False)
            await self._send(interaction, embed)

            # La imagen, con solo datos reales (sin ganador).
            try:
                png = await asyncio.to_thread(render_comparar_card, p1, p2, lang)
            except Exception as exc:
                logger.warning("TKA Oracle: no se pudo dibujar la comparación: %s", exc)
                png = None
            if png:
                await self._send_file(
                    interaction, png, f"comparar-{fid1}-{fid2}.png",
                    _t(lang, "comparar_caption", n1=n1, n2=n2))
        except Exception as exc:  # nunca dejar un defer sin respuesta
            logger.exception("TKA Oracle: /comparar %s vs %s falló: %s", jugador1, jugador2, exc)
            await self._send(interaction, _error_embed(
                _t(lang, "comparar_fail_t"),
                _t(lang, "comparar_fail_x"),
                lang,
            ))

    @comparar.autocomplete("jugador1")
    async def _comparar_autocomplete1(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @comparar.autocomplete("jugador2")
    async def _comparar_autocomplete2(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @comparar.autocomplete("jugador3")
    async def _comparar_autocomplete3(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @comparar.autocomplete("jugador4")
    async def _comparar_autocomplete4(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @app_commands.command(name="estado-comparar", description="Compara 2 a 4 estados: poder, poder sin tropas, activos, alianzas y kills.")
    @app_commands.describe(estado1="Primer estado",estado2="Segundo estado",estado3="Opcional: tercer estado",estado4="Opcional: cuarto estado")
    @_always_reply
    async def estado_comparar(self, interaction: discord.Interaction, estado1: int, estado2: int, estado3: int | None = None, estado4: int | None = None):
        await interaction.response.defer(thinking=True)
        kids=[]
        for k in (estado1,estado2,estado3,estado4):
            if k and k not in kids: kids.append(k)
        results=await asyncio.gather(*(self._get(f"/states/{k}",{"max_age":3600}) for k in kids))
        states=[]
        for k,(st,data) in zip(kids,results):
            if st!=200 or not isinstance(data,dict):
                await self._send(interaction,self._api_error(st,f"el estado {k}"));return
            states.append((k,data.get("state") if isinstance(data.get("state"),dict) else data))
        embed=_card(f"Comparación de estados ({len(states)})")
        embed.description="Poder sin tropas = poder total − troop_power (cálculo TKA desde totales API gratis)."
        for k,stt in sorted(states,key=lambda x:_state_no_troop_power(x[1]) or 0,reverse=True):
            embed.add_field(name=f"State {k}",value=f"Poder {_power(stt.get('power'))} · Sin tropas {_power(_state_no_troop_power(stt))}\nActivos 7/14/30: {_num(stt.get('active_7d'))}/{_num(stt.get('active_14d'))}/{_num(stt.get('active_30d'))}\nAlianzas {_num(stt.get('alliance_count'))} · Kills {_power(stt.get('kills'))} · Salud {stt.get('health','—')}",inline=False)
        await self._send(interaction,embed)
        sections=[(f"State {k}",[f"Poder {_power(stt.get('power'))}",f"Sin tropas {_power(_state_no_troop_power(stt))}",f"Activos30 {_num(stt.get('active_30d'))}",f"Alianzas {_num(stt.get('alliance_count'))}",f"Kills {_power(stt.get('kills'))}"]) for k,stt in states]
        png=await asyncio.to_thread(render_state_page_card,kids[0],"Comparar estados",sections)
        if png: await self._send_file(interaction,png,"comparar-estados.png","Comparación de estados • poder sin tropas calculado gratis")

    # -- /namewatch --

    @app_commands.command(name="namewatch", description="Historial de cambios de nombre de un jugador, según lo registrado por el bot.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply
    async def namewatch(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        try:
            fid, error, note = await self._resolve_fid(jugador, lang)
            if error:
                await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), error, lang))
                return
            # Nombre actual: primero Whiteout Stats, si no, la base local.
            current = None
            status, data = await self._get(f"/players/{fid}", {"include": "base"})
            if status == 200 and isinstance(data, dict):
                p = _player_from(data)
                current = p.get("nick_name")
            if not current:
                current = await asyncio.to_thread(_local_nickname, fid)
            if status != 200 and not current:
                await self._send(interaction, self._api_error(
                    status, _t(lang, "what_player", fid=fid), lang))
                return
            changes = await asyncio.to_thread(_name_history, fid)
            embed = _card(
                f"Namewatch — {current or 'Jugador'}  •  FID {fid}",
                lang=lang,
            )
            _field(embed, _t(lang, "f_current_name"), current or "—")
            _field(embed, _t(lang, "f_fid"), f"`{fid}`")
            if not changes:
                embed.add_field(
                    name=_t(lang, "f_name_changes_list"),
                    value=_t(lang, "f_no_name_changes"),
                    inline=False,
                )
            else:
                lineas = [
                    f"• `{old}` ➜ `{new}` — {fecha}"
                    for old, new, fecha in changes
                ]
                embed.add_field(
                    name=_t(lang, "f_name_changes", n=len(changes)),
                    value="\n".join(lineas),
                    inline=False,
                )
            embed.set_footer(text=_t(lang, "footer_namewatch"))
            if note:
                embed.add_field(name=_t(lang, "f_dup"), value=str(note)[:1024], inline=False)
            await self._send(interaction, embed)
        except Exception as exc:  # nunca dejar un defer sin respuesta
            logger.exception("TKA Oracle: /namewatch %s falló: %s", jugador, exc)
            await self._send(interaction, _error_embed(
                _t(lang, "namewatch_fail_t"),
                _t(lang, "namewatch_fail_x"),
                lang,
            ))

    @namewatch.autocomplete("jugador")
    async def _namewatch_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    # -- /poder, /instalaciones, /svs-historial, /api-uso (gratis) --

    @app_commands.command(name="poder", description="Desglose de poder de un jugador: tropas, edificios, héroes, equipo, mascotas, expertos.")
    @app_commands.describe(jugador="Nombre (si está en TKA/ZUO/tka) o FID del jugador")
    @_always_reply(timeout=60)
    async def poder(self, interaction: discord.Interaction, jugador: str):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        fid, error, note = await self._resolve_fid(jugador, lang)
        if error:
            await self._send(interaction, _error_embed(_t(lang, "err_not_found_t"), error, lang))
            return
        status, data = await self._get(f"/players/{fid}/stats", {"wait": 20})
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el desglose de poder de `{fid}`", lang))
            return
        lines = _power_breakdown_lines(data)
        embed = _card(f"⚡ Desglose de poder — {data.get('nick_name') or fid} • Estado {data.get('kid', '—')}", lang=lang)
        if lines:
            embed.description = "\n".join(lines)
            embed.add_field(name="ℹ️", value="El rango es la posición en su estado en cada apartado. "
                            "Héroes total = héroes + equipo de héroe.", inline=False)
        else:
            embed.description = ("Whiteout Stats todavía no ha recogido el desglose de este jugador; "
                                 "la consulta ya quedó en cola. Inténtalo de nuevo en unos minutos.")
        if note:
            embed.add_field(name=_t(lang, "f_dup"), value=str(note)[:1024], inline=False)
        await self._send(interaction, embed)

    @poder.autocomplete("jugador")
    async def _poder_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._jugador_autocomplete(interaction, current)

    @app_commands.command(name="instalaciones", description="Instalaciones del estado: vulnerables, dueño, buff, coordenadas y tiempo restante.")
    @app_commands.describe(kid="Número del estado", filtro="Qué instalaciones mostrar")
    @app_commands.choices(filtro=[
        app_commands.Choice(name="Vulnerables ahora", value="vulnerables"),
        app_commands.Choice(name="Nivel 3-4", value="nivel34"),
        app_commands.Choice(name="De TKA / ZUO / tka", value="nuestras"),
        app_commands.Choice(name="Todas (resumen)", value="todas"),
    ])
    @_always_reply(timeout=60)
    async def instalaciones(self, interaction: discord.Interaction, kid: int = DEFAULT_KID, filtro: str = "vulnerables"):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        params = {"wait": 5}
        if filtro == "vulnerables":
            params["vulnerable"] = "true"
        elif filtro == "nivel34":
            params["level"] = "3,4"
        status, data = await self._get(f"/states/{kid}/facilities", params)
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"las instalaciones del estado {kid}", lang))
            return
        facs = [f for f in (data.get("facilities") or []) if isinstance(f, dict)]
        if filtro == "nuestras":
            facs = [f for f in facs if ((f.get("owner") or {}).get("abbr") or "") in ("TKA", "ZUO", "tka")]
        # Vulnerables primero, luego por nivel y fin de protección.
        facs.sort(key=lambda f: (0 if f.get("is_vulnerable") or f.get("state") == "vulnerable" else 1,
                                 -_int0(f.get("level")), _int0(f.get("end_time")) or 9999999999))
        embed = _card(f"🏰 Instalaciones — Estado {kid}", lang=lang)
        merged = _merged_notice(data, kid)
        if merged:
            embed.description = merged
        if not facs:
            embed.description = ((merged + "\n") if merged else "") + "Ninguna instalación coincide con ese filtro ahora mismo."
        else:
            # Discord: máx 1024 caracteres por campo; se parte en campos.
            lines = [_facility_line(f) for f in facs[:30]]
            chunk, n = [], 1
            for line in lines:
                if sum(len(x) + 1 for x in chunk) + len(line) > 1000 and chunk:
                    embed.add_field(name=f"Instalaciones ({n})", value="\n".join(chunk), inline=False)
                    chunk, n = [], n + 1
                chunk.append(line[:1000])
            if chunk and len(embed.fields) < 24:
                embed.add_field(name=f"Instalaciones ({n})", value="\n".join(chunk), inline=False)
            if len(facs) > 30:
                embed.add_field(name="ℹ️", value=f"Se muestran 30 de {len(facs)}; usa el filtro vulnerables o nivel 3-4 para acotar.", inline=False)
        await self._send(interaction, embed)

    @app_commands.command(name="svs-historial", description="Historial SvS gratuito: preparación, castillo, rivales, rey/presidente y puntos registrados.")
    @app_commands.describe(kid="Número del estado")
    @_always_reply(timeout=60)
    async def svs_historial(self, interaction: discord.Interaction, kid: int = DEFAULT_KID):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        status, data = await self._get(f"/states/{kid}/svs/history")
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, f"el historial SvS del estado {kid}", lang))
            return
        battles = _svs_castle_battles(kid, data)
        if battles:
            (s_st, s_data), (ap_st, ap), (pp_st, pp), (f_st, fac) = await asyncio.gather(
                self._get(f"/states/{kid}"),
                self._get(f"/states/{kid}/ranks", {"board": "alliance_power", "limit": 10}),
                self._get(f"/states/{kid}/ranks", {"board": "personal_power", "limit": 10}),
                self._get(f"/states/{kid}/facilities"))
            state = {}
            if s_st == 200 and isinstance(s_data, dict):
                state = s_data.get("state") if isinstance(s_data.get("state"), dict) else s_data
            ctx = {"kid": kid, "state": state, "lang": lang,
                   "alliance_rows": _rows_from(ap) if ap_st == 200 else [],
                   "player_rows": _rows_from(pp) if pp_st == 200 else [],
                   "king": _latest_king(data),
                   "facilities": ((fac.get("facilities") or []) if f_st == 200 and isinstance(fac, dict) else []),
                   "history": data, "boards_cache": {},
                   "svs_battle_id": battles[0]["id"], "svs_perspective": kid}
            png = await asyncio.to_thread(render_svs_castle_card, battles[0], kid)
            if png:
                await self._send_file(
                    interaction, png,
                    f"estado-svs-castillo-{kid}-{battles[0]['date']}.png",
                    f"State **{kid}** • Batalla del castillo SvS\nFuente: {SVS_CASTLE_SOURCE}.",
                    view=_StateMenuView(self, ctx, "svs"))
                return
        embed = _card(f"⚔️ Historial SvS — Estado {kid}", lang=lang)
        _field(embed, "📊 Preparación", f"Ganadas {_num(data.get('prep_won'))} · Perdidas {_num(data.get('prep_lost'))}")
        _field(embed, "🏰 Castillo", f"Tomados {_num(data.get('castle_won'))} · Perdidos {_num(data.get('castle_lost'))} · Retenidos {_num(data.get('castle_held'))}")
        lines = []
        for row in (data.get("svs") or [])[:10]:
            if not isinstance(row, dict):
                continue
            fecha = str(row.get("date") or "")[:10] or "—"
            rival = f"vs #{row['opponent']}" if row.get("opponent") else "rival desconocido"
            prep = {"won": "prep ✅", "lost": "prep ❌"}.get(row.get("prep"), "prep —")
            castillo = {"won": "castillo ✅ tomado", "lost": "castillo ❌ perdido",
                        "held": "castillo 🛡️ retenido"}.get(row.get("castle"),
                        "castillo ⏳ pendiente" if row.get("pending") else "castillo —")
            puntos = ""
            if row.get("prep_score") is not None and row.get("opponent_prep_score") is not None:
                puntos = f" · {_power(row['prep_score'])}–{_power(row['opponent_prep_score'])}"
            rey = row.get("king") or {}
            rey_txt = f" · 👑 {rey.get('name')}" + (f" [{rey['alliance']}]" if rey.get("alliance") else "") if rey.get("name") else ""
            temporada = f"T{row['season']} " if row.get("season") else ""
            lines.append(f"**{temporada}{fecha}** {rival} — {prep}, {castillo}{puntos}{rey_txt}")
        embed.add_field(name="Últimos SvS", value="\n".join(lines) if lines else "Sin SvS registrados.", inline=False)
        embed.add_field(name="ℹ️", value="Historial gratuito. El SvS en vivo (emparejamiento, puntos y rankings de preparación) es Frosty.", inline=False)
        await self._send(interaction, embed)

    @app_commands.command(name="api-uso", description="Saldo de consultas Whiteout Stats: restantes por minuto/día y reinicio (no gasta cuota).")
    @_always_reply(timeout=30)
    async def api_uso(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)
        lang = self._lang(interaction)
        status, data = await self._get("/usage", no_cache=True)
        if status != 200 or not isinstance(data, dict):
            await self._send(interaction, self._api_error(status, "el uso de la API", lang))
            return
        embed = _card("📊 Uso de la API Whiteout Stats", lang=lang)
        _field(embed, "Plan", "Frosty" if data.get("frosty") else "Gratis")
        for key, label in (("minute", "Por minuto"), ("daily", "Por día")):
            bucket = data.get(key) or {}
            _field(embed, label, f"Quedan **{_num(bucket.get('remaining'))}** de {_num(bucket.get('limit'))} "
                                 f"(usadas {_num(bucket.get('used'))})\nReinicia: {bucket.get('resets_at') or '—'}")
        embed.add_field(name="ℹ️", value="El límite es por cuenta de Discord y se comparte entre TKA bot y ORA TKA "
                        "si usan la misma cuenta. Consultar el uso no gasta cuota.", inline=False)
        await self._send(interaction, embed)


    # -- /settings-secrets (menú grande de funciones extra) --

    def _secrets_allowed(self, interaction) -> bool:
        try:
            is_admin, _ = PermissionManager.is_admin(interaction.user.id)
            if is_admin:
                return True
        except Exception:
            pass
        perms = getattr(getattr(interaction, "user", None), "guild_permissions", None)
        return bool(perms and perms.administrator)

    async def _secrets_embed(self, page: str) -> discord.Embed:
        cfg = lambda k: _secrets_config_get(k, "0") == "1"  # noqa: E731
        if page == "guia":
            title, body = _SECRETS_GUIDE["inicio"]
            return _card(title, body)
        if page == "instalaciones":
            embed = _card("🏰 Avisos de instalaciones — Estado 2087")
            embed.description = ("Avisa cuando una instalación entre vulnerable o esté a "
                                 "<1 h de salir de protección. Revisión cada 10 min "
                                 "(144 consultas/día) solo si está activado.")
            _field(embed, "Avisos", "✅ activados" if cfg("fac_alerts") else "⏸️ apagados")
            _field(embed, "Canal", f"<#{_secrets_config_get('alert_channel_id')}>" if _secrets_config_get("alert_channel_id") else "—")
            return embed
        if page == "comparar":
            return _card("⚖️ Comparar desglose",
                         "Dos jugadores apartado por apartado: tropas, edificios, "
                         "investigación, héroes, equipo, amuletos, mascotas y expertos, "
                         "con quién gana cada apartado. Por FID o nombre de TKA/ZUO/tka.")
        if page == "foto":
            return _card("📸 Foto de alianza (manual)",
                         "Primero cuento miembros y te muestro el costo; solo si confirmas "
                         "se pide el desglose completo (1 consulta diaria por miembro). "
                         "Nunca automático a diario.")
        if page == "salud":
            embed = _card("❤️ Salud de alianzas")
            rows = await asyncio.to_thread(_local_alliance_health)
            (status, data), (hstatus, history) = await asyncio.gather(
                self._get(f"/states/{DEFAULT_KID}"),
                self._get(f"/states/{DEFAULT_KID}/svs/history"),
                return_exceptions=False)
            s = data.get("state", data) if status == 200 \
                and isinstance(data, dict) else {}
            if rows:
                state_power = _int0(s.get("power"))
                embed.add_field(name="Nuestras alianzas (base local del bot)",
                                value="\n".join(
                                    f"**[{tag}]** {n} miembros · poder {_power(total)}"
                                    + (f" ({_pct(total, state_power)} del estado)"
                                       if state_power else "")
                                    + f" · medio {_power(avg)} · horno máx {_furnace(furn)}"
                                    for tag, n, total, avg, furn in rows), inline=False)
                now_ts = datetime.now(timezone.utc).timestamp()
                try:
                    prev = json.loads(_secrets_config_get(
                        "alliance_health_snapshot", "") or "null")
                except (ValueError, TypeError):
                    prev = None
                trend, save = _alliance_trend(rows, prev, now_ts)
                if save:
                    _secrets_config_set("alliance_health_snapshot", json.dumps({
                        "ts": now_ts,
                        "rows": {tag: [n, total]
                                 for tag, n, total, _a, _f in rows}}))
                if trend:
                    embed.add_field(name="📈 Tendencia ~7d (foto local)",
                                    value="\n".join(trend), inline=False)
            if s:
                _state_health_fields(
                    embed, s, meta=data,
                    king=_latest_king(history) if hstatus == 200 else {})
            else:
                embed.add_field(name="Estado 2087", value="Sin datos de Whiteout Stats ahora.", inline=False)
            return embed
        if page == "cuota":
            embed = _card("📊 Cuota API Whiteout Stats")
            embed.description = "Saldo gratis 60/min · 5,000/día, compartido con ORA TKA si usa la misma cuenta."
            _field(embed, "Alerta poca cuota", "✅ activada" if cfg("api_alerts") else "⏸️ apagada")
            _field(embed, "Umbral", "20% del saldo diario, 1 aviso/día")
            return embed
        if page == "historial":
            return _card("📈 Historial de poder",
                         "Al consultar un jugador se guarda una foto de su desglose y se "
                         "compara con la más cercana a hace 7 días. Sin consultas extra: "
                         "solo se guarda cuando tú lo pides.")
        if page == "watchlist":
            embed = _card("👀 Watchlist — jugadores vigilados")
            rows = await asyncio.to_thread(self._watch_rows)
            if rows:
                lines = []
                for fid, label, last_json, _checked in rows:
                    snap = json.loads(last_json) if last_json else {}
                    shield = {"on": f"🛡️ hasta <t:{snap.get('shield_end')}:R>",
                              "off": "⚠️ sin escudo", "unknown": "🛡️ desconocido"}.get(
                                  snap.get("shield"), "sin revisar")
                    lines.append(f"**{snap.get('name') or label or fid}** `{fid}` · "
                                 f"[{snap.get('alliance') or '—'}] estado {snap.get('kid', '—')} · "
                                 f"{_power(snap.get('power'))} · {shield}")
                embed.add_field(name=f"Vigilados ({len(rows)}/12)",
                                value="\n".join(lines), inline=False)
            else:
                embed.description = "Nadie vigilado todavía. Agrega por FID o nombre (máx. 12)."
            _field(embed, "Avisos cada 30 min", "✅ activados" if cfg("watch_alerts") else "⏸️ apagados")
            embed.add_field(name="⚠️ Escudo", value="Dato del último escaneo, hasta ~1 h de "
                            "retraso. Desconocido ≠ sin escudo.", inline=False)
            return embed
        if page == "profunda":
            return _card("🔬 Alianza profunda (manual)",
                         "Mediana, concentración top 5/10, hornos, rangos, escudos, "
                         "kills/poder y desglose agregado, todo de Whiteout Stats. "
                         "Primero cuento miembros y muestro el costo; solo si confirmas "
                         "se pide `members_base` (1 consulta diaria por miembro).")
        if page == "rankings":
            return _card("🏆 Rankings hasta 100",
                         "Tableros gratuitos de Whiteout Stats con hasta 100 filas y "
                         "búsqueda por nombre/FID: posición y brecha con el de arriba. "
                         "Tablero por slug: personal_power, kills, furnace, pet_power, "
                         "master_power, migrant_score, labyrinth… o alliance_power.")
        if page == "percentiles":
            return _card("📐 Percentiles de jugador",
                         "Composición porcentual de su desglose, apartado más bajo, "
                         "kills/poder y posición/top % en su estado. Datos de "
                         "Whiteout Stats; la foto queda en el historial local.")
        if page == "svs":
            return _card("⚔️ Analítica SvS (historial gratis)",
                         "Victorias, rachas, rivales repetidos, reyes registrados y "
                         "tendencia de puntos de preparación ya registrados. "
                         "El SvS en vivo sigue siendo Frosty.")
        if page == "vecinos":
            return _card("🗺️ Estados vecinos",
                         "Salud, actividad, poder y concentración de los estados "
                         "cercanos al que pidas, para comparar sin revivir faceoff. "
                         "Datos gratuitos de Whiteout Stats.")
        if page == "avisos":
            embed = _card("🔔 Avisos de nombre y horno — TKA")
            embed.description = ("Detecta cambios de nombre y subidas de horno en la "
                                 "base local después del sync diario (sin gastar cuota API). "
                                 "Destino: DM al dueño del bot; si activas aquí en un canal "
                                 "privado, también avisa en ese canal. La primera revisión "
                                 "solo siembra la foto y no avisa.")
            _field(embed, "Avisos", "✅ activados" if cfg("member_alerts") else "⏸️ apagados")
            _field(embed, "Canal extra", f"<#{_secrets_config_get('alert_channel_id')}>" if _secrets_config_get("alert_channel_id") else "solo DM")
            return embed
        if page == "saludbot":
            embed = _card("🩺 Salud del bot")
            embed.description = ("Comando privado **/salud-bot** (admins, efímero): servicio "
                                 "y tiempo activo, memoria, errores recientes, última sync, "
                                 "cuota API y registro de miembros. Pulsa Ver salud para verlo aquí.")
            return embed
        if page == "resumen":
            embed = _card("🗓️ Resumen semanal TKA")
            embed.description = "Tarjeta con lo medible: miembros, poder local, cambios de nombre, salud del estado, instalaciones vulnerables y cuota."
            _field(embed, "Automático semanal", "✅ activado" if cfg("weekly_alerts") else "⏸️ apagado")
            return embed
        embed = _card("🔐 Settings Secrets — TKA BOT")
        embed.description = ("Menú de funciones extra gratuitas, estilo Settings de WOSLand "
                             "para no llenar Discord de comandos. Elige una sección abajo.\n\n"
                             "🏰 Instalaciones · ⚖️ Comparar · 📸 Foto alianza · ❤️ Salud · "
                             "📊 Cuota · 📈 Historial · 👀 Watchlist · 🗓️ Resumen · 🔬 Profunda · "
                             "🏆 Rankings 100 · 📐 Percentiles · ⚔️ SvS · 🗺️ Vecinos")
        _field(embed, "Avisos instalaciones", "✅" if cfg("fac_alerts") else "⏸️")
        _field(embed, "Avisos watchlist", "✅" if cfg("watch_alerts") else "⏸️")
        _field(embed, "Alerta cuota", "✅" if cfg("api_alerts") else "⏸️")
        _field(embed, "Resumen semanal", "✅" if cfg("weekly_alerts") else "⏸️")
        _field(embed, "Nombre y horno", "✅" if cfg("member_alerts") else "⏸️")
        return embed

    async def _secrets_show(self, interaction, page):
        await interaction.response.defer()
        embed = await self._secrets_embed(page)
        await interaction.edit_original_response(
            embed=_sanitize_embed(embed),
            view=SettingsSecretsView(self, interaction.user.id, page))

    async def _secrets_reply(self, interaction, embed, page):
        await interaction.edit_original_response(
            embed=_sanitize_embed(embed),
            view=SettingsSecretsView(self, interaction.user.id, page))

    def _watch_rows(self):
        try:
            with closing(_secrets_db()) as conn:
                rows = conn.execute(
                    "SELECT fid, label, last_json, last_checked FROM tka_watchlist "
                    "ORDER BY added_at").fetchall()
                conn.commit()
            return rows
        except sqlite3.Error:
            return []

    async def _toggle_alert(self, interaction, key, label, page):
        await interaction.response.defer()
        on = _secrets_config_get(key, "0") != "1"
        await asyncio.to_thread(_secrets_config_set, key, "1" if on else "0")
        if on and getattr(interaction, "channel_id", None):
            await asyncio.to_thread(_secrets_config_set, "alert_channel_id",
                                    str(interaction.channel_id))
        embed = await self._secrets_embed(page)
        embed.add_field(name="🔔", value=f"{label}: {'✅ activados en este canal' if on else '⏸️ apagados'}",
                        inline=False)
        await self._secrets_reply(interaction, embed, page)

    async def _secrets_action(self, interaction, action):
        if action in ("inicio", "guia", "salud"):
            await self._secrets_show(interaction, action)
            return
        if action in ("guia_watchlist", "guia_cuota"):
            await interaction.response.defer()
            title, body = _SECRETS_GUIDE[action.removeprefix("guia_")]
            await self._secrets_reply(interaction, _card(title, body), "guia")
            return
        if action == "fac_toggle":
            await self._toggle_alert(interaction, "fac_alerts", "Avisos de instalaciones", "instalaciones")
            return
        if action == "watch_toggle":
            await self._toggle_alert(interaction, "watch_alerts", "Avisos de watchlist", "watchlist")
            return
        if action == "cuota_toggle":
            await self._toggle_alert(interaction, "api_alerts", "Alerta de cuota", "cuota")
            return
        if action == "member_toggle":
            await self._toggle_alert(interaction, "member_alerts", "Avisos de nombre y horno", "avisos")
            return
        if action == "member_check":
            await interaction.response.defer()
            lines = await self._check_member_changes(force=True)
            embed = await self._secrets_embed("avisos")
            embed.add_field(name="🔄 Revisión", value="\n".join(lines)[:1000] if lines else "Sin cambios nuevos (o foto sembrada).", inline=False)
            await self._secrets_reply(interaction, embed, "avisos")
            if lines and self._pending_member_snapshot is not None:
                await asyncio.to_thread(_member_snapshot_save, self._pending_member_snapshot)
                await asyncio.to_thread(_weekly_snapshot_maybe_save, self._pending_member_snapshot)
                self._pending_member_snapshot = None
            return
        if action == "saludbot_now":
            await interaction.response.defer()
            await self._secrets_reply(interaction, await self._bot_health_embed(), "saludbot")
            return
        if action == "resumen_toggle":
            await self._toggle_alert(interaction, "weekly_alerts", "Resumen semanal", "resumen")
            return
        if action == "cmp_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Comparar desglose",
                [("j1", "Jugador 1 (nombre o FID)", "Zakponeck"),
                 ("j2", "Jugador 2 (nombre o FID)", "Boruta4")], "_secrets_compare"))
            return
        if action == "foto_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Foto de alianza",
                [("kid", "Estado", "2087"), ("tag", "Tag de alianza", "TKA")],
                "_secrets_foto_warn"))
            return
        if action == "profunda_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Alianza profunda",
                [("kid", "Estado", "2087"), ("tag", "Tag de alianza", "TKA")],
                "_secrets_profunda_warn"))
            return
        if action == "rank_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Ranking hasta 100",
                [("kid", "Estado", "2087"),
                 ("tablero", "Tablero (slug)", "personal_power"),
                 ("buscar", "Buscar nombre/FID (opcional)", "Boruta4", False)],
                "_secrets_ranking"))
            return
        if action == "pct_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Percentiles de jugador",
                [("jugador", "Jugador (nombre o FID)", "Zakponeck")],
                "_secrets_percentiles"))
            return
        if action == "vecinos_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Estados vecinos",
                [("kid", "Estado central", "2087")], "_secrets_vecinos"))
            return
        if action == "hist_modal":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Historial de poder",
                [("jugador", "Jugador (nombre o FID)", "Zakponeck")], "_secrets_history"))
            return
        if action == "watch_add":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Agregar a watchlist",
                [("jugador", "Jugador (nombre o FID)", "FID exacto si es de otro estado")],
                "_secrets_watch_add"))
            return
        if action == "watch_remove":
            await interaction.response.send_modal(_SecretsModal(
                self, interaction.user.id, "Quitar de watchlist",
                [("fid", "FID a quitar", "123456789")], "_secrets_watch_remove"))
            return
        await interaction.response.defer()
        if action == "fac_now":
            status, data = await self._get(f"/states/{DEFAULT_KID}/facilities",
                                           {"wait": 5, "vulnerable": "true"})
            embed = _card("🏰 Instalaciones vulnerables ahora — 2087")
            if status == 200 and isinstance(data, dict):
                facs = [f for f in (data.get("facilities") or []) if isinstance(f, dict)]
                embed.description = "\n".join(_facility_line(f) for f in facs[:15]) or "Ninguna vulnerable ahora."
            else:
                embed = self._api_error(status, "las instalaciones") or embed
            await self._secrets_reply(interaction, embed, "instalaciones")
        elif action == "fac_timeline":
            status, data = await self._get(f"/states/{DEFAULT_KID}/facilities",
                                           {"wait": 5})
            if status == 200 and isinstance(data, dict):
                embed = _facility_timeline_embed(DEFAULT_KID, data.get("facilities") or [])
            else:
                embed = self._api_error(status, "las instalaciones") or _card("Error")
            await self._secrets_reply(interaction, embed, "instalaciones")
        elif action == "svs_now":
            status, data = await self._get(f"/states/{DEFAULT_KID}/svs/history")
            if status == 200 and isinstance(data, dict):
                embed = _svs_analytics_embed(DEFAULT_KID, data)
            else:
                embed = self._api_error(status, "el historial SvS") or _card("Error")
            await self._secrets_reply(interaction, embed, "svs")
        elif action == "cuota_now":
            status, data = await self._get("/usage", no_cache=True)
            embed = _card("📊 Uso de la API Whiteout Stats")
            if status == 200 and isinstance(data, dict):
                _field(embed, "Plan", "Frosty" if data.get("frosty") else "Gratis")
                for key, label in (("minute", "Por minuto"), ("daily", "Por día")):
                    b = data.get(key) or {}
                    _field(embed, label, f"Quedan **{_num(b.get('remaining'))}** de {_num(b.get('limit'))} · reinicia {b.get('resets_at') or '—'}")
            else:
                embed = self._api_error(status, "el uso de la API") or embed
            await self._secrets_reply(interaction, embed, "cuota")
        elif action == "watch_check":
            lines = await self._check_watchlist()
            embed = await self._secrets_embed("watchlist")
            embed.add_field(name="🔄 Revisión ahora",
                            value="\n".join(lines) if lines else "Sin cambios desde la última revisión.",
                            inline=False)
            await self._secrets_reply(interaction, embed, "watchlist")
        elif action == "resumen_now":
            await self._secrets_reply(interaction, await self._weekly_embed(), "resumen")

    async def _secrets_compare(self, interaction, values):
        await interaction.response.defer()
        fid1, err1, _ = await self._resolve_fid(values["j1"])
        fid2, err2, _ = await self._resolve_fid(values["j2"])
        if err1 or err2 or fid1 == fid2:
            await self._secrets_reply(interaction, _error_embed(
                "No pude comparar", err1 or err2 or "Son el mismo jugador."), "comparar")
            return
        (st1, d1), (st2, d2) = await asyncio.gather(
            self._get(f"/players/{fid1}/stats", {"wait": 20}),
            self._get(f"/players/{fid2}/stats", {"wait": 20}))
        if st1 != 200 or st2 != 200:
            await self._secrets_reply(interaction, self._api_error(
                st1 if st1 != 200 else st2, "el desglose") or _card("Error"), "comparar")
            return
        await asyncio.gather(asyncio.to_thread(self._record_snapshot, fid1, d1),
                             asyncio.to_thread(self._record_snapshot, fid2, d2))
        await self._secrets_reply(interaction, _compare_breakdown_embed(
            d1.get("nick_name") or str(fid1), d1,
            d2.get("nick_name") or str(fid2), d2), "comparar")

    async def _secrets_foto_warn(self, interaction, values):
        await interaction.response.defer()
        kid = int(values["kid"]) if values["kid"].isdigit() else DEFAULT_KID
        tag = values["tag"].strip()
        status, data = await self._get_alliance(kid, tag)
        if status != 200 or not isinstance(data, dict):
            await self._secrets_reply(interaction, self._api_error(
                status, f"la alianza [{tag}]") or _card("Error"), "foto")
            return
        info, roster = _alliance_parts(data)
        n = int(info.get("count") or len(roster) or 0)
        embed = _card(f"📸 Foto de [{tag}] — confirma el costo")
        embed.description = (f"Miembros: **{n}**. El desglose completo cuesta "
                             f"**~{n} consultas diarias** (1 por miembro) de las 5,000 gratis, "
                             "compartidas con ORA TKA. ¿Lo pido?")
        view = _FotoConfirmView(self, interaction.user.id, kid, tag, n)
        await interaction.edit_original_response(embed=_sanitize_embed(embed), view=view)

    async def _secrets_foto_run(self, interaction, kid, tag):
        await interaction.response.defer()
        status, data = await self._get(f"/alliances/{kid}/{tag}",
                                       {"include": "info,members_base"}, no_cache=True)
        embed = _card(f"📸 Foto completa [{tag}] — Estado {kid}")
        members = []
        if status == 200 and isinstance(data, dict):
            members = data.get("members_base") or data.get("members") or data.get("roster") or []
        if not members:
            status2, data2 = await self._get_alliance(kid, tag)
            if status2 == 200 and isinstance(data2, dict):
                members = _alliance_parts(data2)[1]
                embed.add_field(name="ℹ️", value="La API no devolvió desglose por miembro; "
                                "esta foto es del roster (sin gasto por miembro).", inline=False)
        members = [m for m in members if isinstance(m, dict)]
        if not members:
            embed.description = "Sin miembros en la respuesta de Whiteout Stats."
        else:
            powers = sorted((_int0(_member_field(m, "power", "total_power", "score")) for m in members), reverse=True)
            _field(embed, "Miembros", len(members))
            _field(embed, "Poder total", _power(sum(powers)))
            _field(embed, "Poder medio", _power(sum(powers) // len(powers)))
            _field(embed, "Mediana", _power(powers[len(powers) // 2]))
            top = sorted(members, key=lambda m: _int0(_member_field(m, "power", "total_power", "score")), reverse=True)[:10]
            embed.add_field(name="🔝 Top 10", value="\n".join(
                f"**{m.get('nick_name', '?')}** — {_power(_member_field(m, 'power', 'total_power', 'score'))} · {_furnace(m.get('furnace_level'))}"
                for m in top), inline=False)
        await self._secrets_reply(interaction, embed, "foto")

    async def _secrets_profunda_warn(self, interaction, values):
        await interaction.response.defer()
        kid = int(values["kid"]) if values["kid"].isdigit() else DEFAULT_KID
        tag = values["tag"].strip()
        status, data = await self._get_alliance(kid, tag)
        if status != 200 or not isinstance(data, dict):
            await self._secrets_reply(interaction, self._api_error(
                status, f"la alianza [{tag}]") or _card("Error"), "profunda")
            return
        info, roster = _alliance_parts(data)
        n = int(info.get("count") or len(roster) or 0)
        embed = _card(f"🔬 Alianza profunda [{tag}] — confirma el costo")
        embed.description = (f"Miembros: **{n}**. El desglose completo cuesta "
                             f"**~{n} consultas diarias** (1 por miembro) de las 5,000 gratis, "
                             "compartidas con ORA TKA. ¿Lo pido?")
        view = _FotoConfirmView(self, interaction.user.id, kid, tag, n, mode="profunda")
        await interaction.edit_original_response(embed=_sanitize_embed(embed), view=view)

    async def _secrets_profunda_run(self, interaction, kid, tag):
        await interaction.response.defer()
        status, data = await self._get(f"/alliances/{kid}/{tag}",
                                       {"include": "info,members_base"}, no_cache=True)
        members = []
        if status == 200 and isinstance(data, dict):
            members = data.get("members_base") or data.get("members") or data.get("roster") or []
        if not members:
            status2, data2 = await self._get_alliance(kid, tag)
            if status2 == 200 and isinstance(data2, dict):
                members = _alliance_parts(data2)[1]
        embed = _alliance_deep_embed(tag, kid, members)
        if members and not any(_member_stats(m) for m in members if isinstance(m, dict)):
            embed.add_field(name="ℹ️", value="La API no devolvió desglose por miembro; "
                            "esta profunda es del roster.", inline=False)
        await self._secrets_reply(interaction, embed, "profunda")

    async def _secrets_ranking(self, interaction, values):
        await interaction.response.defer()
        kid = int(values["kid"]) if values["kid"].isdigit() else DEFAULT_KID
        tablero = values["tablero"].strip() or "personal_power"
        if tablero not in _BOARD_LABELS:
            tablero = "personal_power"
        status, data = await self._get(f"/states/{kid}/ranks",
                                       {"board": tablero, "limit": 100})
        if status != 200 or not isinstance(data, dict):
            await self._secrets_reply(interaction, self._api_error(
                status, "el ranking") or _card("Error"), "rankings")
            return
        rows = _rows_from(data)
        parsed = [x for x in (_rank_row(r) for r in rows) if x and x[1]]
        embed = _card(f"🏆 {_BOARD_LABELS[tablero]} — Estado {kid} (top {len(parsed)})")
        found = _ranking_search(rows, values.get("buscar", ""))
        if found:
            pos, name, score, gap = found
            embed.add_field(name="🔎 Búsqueda", value=(
                f"**{name}** está **#{pos}** con {_power(score)}"
                + (f" · le faltan {_power(gap)} para alcanzar al de arriba" if gap else "")
                + (f" · le faltan {_power(parsed[9][1] - score)} para el top 10"
                   if pos > 10 and len(parsed) >= 10 and parsed[9][1] is not None else "")),
                inline=False)
        elif values.get("buscar"):
            embed.add_field(name="🔎 Búsqueda",
                            value=f"«{values['buscar']}» no está en el top {len(parsed)}.",
                            inline=False)
        for start in range(0, min(len(parsed), 100), 25):
            chunk = parsed[start:start + 25]
            embed.add_field(name=f"#{start + 1}–#{start + len(chunk)}", value="\n".join(
                f"{start + i + 1}. **{name}** — {_power(score)}"
                for i, (name, score) in enumerate(chunk)), inline=False)
        if not parsed:
            embed.description = "Sin filas en este tablero ahora."
        await self._secrets_reply(interaction, embed, "rankings")

    async def _secrets_percentiles(self, interaction, values):
        await interaction.response.defer()
        fid, error, _ = await self._resolve_fid(values["jugador"])
        if error:
            await self._secrets_reply(interaction, _error_embed("No lo encontré", error),
                                      "percentiles")
            return
        (st1, d1), (st2, d2) = await asyncio.gather(
            self._get(f"/players/{fid}", {"include": "base"}),
            self._get(f"/players/{fid}/stats", {"wait": 20}))
        if st1 != 200 or not isinstance(d1, dict):
            await self._secrets_reply(interaction, self._api_error(
                st1, f"el jugador `{fid}`") or _card("Error"), "percentiles")
            return
        player = d1.get("player", d1)
        stats_data = d2 if st2 == 200 and isinstance(d2, dict) else {}
        if stats_data:
            await asyncio.to_thread(self._record_snapshot, fid, stats_data)
        state = {}
        if player.get("kid"):
            st3, d3 = await self._get(f"/states/{player['kid']}")
            if st3 == 200 and isinstance(d3, dict):
                state = d3.get("state", d3)
        embed = _player_percentile_embed(
            player.get("nick_name") or stats_data.get("nick_name") or str(fid),
            player, stats_data, state)
        rows = await asyncio.to_thread(self._snapshot_rows, fid)
        if rows:
            embed.add_field(name="📈 Historial local", value="\n".join(
                f"<t:{int(ts)}:d> — {_power(total)}" for ts, total in rows[:5]),
                inline=False)
        await self._secrets_reply(interaction, embed, "percentiles")

    async def _secrets_vecinos(self, interaction, values):
        await interaction.response.defer()
        kid = int(values["kid"]) if values["kid"].isdigit() else DEFAULT_KID
        kids = [k for k in range(kid - 2, kid + 3) if k > 0]
        results = await asyncio.gather(*(self._get(f"/states/{k}") for k in kids))
        embed = _card(f"🗺️ Estados vecinos de #{kid}")
        lines = []
        for k, (status, data) in zip(kids, results):
            if status != 200 or not isinstance(data, dict):
                lines.append(f"**#{k}** — sin datos ahora")
                continue
            s = data.get("state", data)
            located, active = _int0(s.get("located")), _int0(s.get("active_7d"))
            lines.append(
                f"**#{k}**{' ⭐' if k == kid else ''} — poder {_power(s.get('power'))} · "
                f"salud {_num(s.get('health'))} · activos 7d {_num(s.get('active_7d'))}"
                + (f" ({_pct(active, located)} en mapa)" if located else "")
                + f" · alianzas {_num(s.get('alliance_count'))} · "
                f"rank poder #{_num(s.get('power_rank'))}")
        embed.description = "\n".join(lines)
        embed.add_field(name="ℹ️", value="Comparación informativa de estados cercanos; "
                        "no es calendario de transfers (la API no lo publica).",
                        inline=False)
        await self._secrets_reply(interaction, embed, "vecinos")

    def _record_snapshot(self, fid, data):
        stats = (data or {}).get("stats") or {}
        total = sum(_int0((stats.get(k) or {}).get("value"))
                    for k in ("troop_power", "building_power", "research_power",
                              "hero_total_power", "chief_gear_power",
                              "chief_charm_power", "pet_power", "expert_power")
                    if isinstance(stats.get(k), dict))
        if not total:
            return
        try:
            with closing(_secrets_db()) as conn:
                conn.execute("INSERT OR REPLACE INTO tka_power_snapshots VALUES (?,?,?,?)",
                             (int(fid), time.time(), total, json.dumps(stats)))
                conn.commit()
        except sqlite3.Error:
            pass

    async def _secrets_history(self, interaction, values):
        await interaction.response.defer()
        fid, error, _ = await self._resolve_fid(values["jugador"])
        if error:
            await self._secrets_reply(interaction, _error_embed("No lo encontré", error), "historial")
            return
        status, data = await self._get(f"/players/{fid}/stats", {"wait": 20})
        if status != 200 or not isinstance(data, dict):
            await self._secrets_reply(interaction, self._api_error(
                status, "el desglose") or _card("Error"), "historial")
            return
        await asyncio.to_thread(self._record_snapshot, fid, data)
        rows = await asyncio.to_thread(self._snapshot_rows, fid)
        embed = _card(f"📈 Historial de poder — {data.get('nick_name') or fid}")
        lines = _power_breakdown_lines(data)
        embed.description = "\n".join(lines) or "Aún sin desglose recogido; foto guardada cuando haya datos."
        if rows:
            now_ts, now_total = rows[0]
            week = min(rows, key=lambda r: abs((now_ts - r[0]) - 7 * 86400))
            if week[0] < now_ts - 86400:
                delta = now_total - week[1]
                _field(embed, "Cambio vs foto anterior", f"{'+' if delta >= 0 else ''}{_power(delta)} "
                       f"(<t:{int(week[0])}:R> → ahora, total desglose {_power(now_total)})")
            embed.add_field(name="Fotos guardadas", value="\n".join(
                f"<t:{int(ts)}:d> — {_power(total)}" for ts, total in rows[:8]), inline=False)
        await self._secrets_reply(interaction, embed, "historial")

    def _snapshot_rows(self, fid):
        try:
            with closing(_secrets_db()) as conn:
                rows = conn.execute(
                    "SELECT ts, total FROM tka_power_snapshots WHERE fid=? "
                    "ORDER BY ts DESC LIMIT 30", (int(fid),)).fetchall()
                conn.commit()
            return [(float(ts), int(total)) for ts, total in rows]
        except sqlite3.Error:
            return []

    async def _secrets_watch_add(self, interaction, values):
        await interaction.response.defer()
        rows = await asyncio.to_thread(self._watch_rows)
        fid, error, _ = await self._resolve_fid(values["jugador"])
        if error:
            await self._secrets_reply(interaction, _error_embed("No lo encontré", error), "watchlist")
            return
        if len(rows) >= 12 and fid not in [r[0] for r in rows]:
            await self._secrets_reply(interaction, _error_embed(
                "Watchlist llena", "Máximo 12 para cuidar la cuota gratis. Quita uno primero."),
                "watchlist")
            return
        status, data = await self._get(f"/players/{fid}", {"include": "base"})
        if status != 200 or not isinstance(data, dict):
            await self._secrets_reply(interaction, self._api_error(
                status, f"el jugador `{fid}`") or _card("Error"), "watchlist")
            return
        snap = _watch_snapshot(_player_from(data), fid)
        await asyncio.to_thread(self._watch_save, snap, interaction.user.id)
        embed = await self._secrets_embed("watchlist")
        embed.add_field(name="➕", value=f"**{snap['name']}** `{fid}` agregado. "
                        f"Escudo: {snap['shield']}.", inline=False)
        await self._secrets_reply(interaction, embed, "watchlist")

    def _watch_save(self, snap, added_by=0):
        try:
            with closing(_secrets_db()) as conn:
                conn.execute(
                    "INSERT INTO tka_watchlist VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(fid) DO UPDATE SET label=excluded.label, "
                    "last_json=excluded.last_json, last_checked=excluded.last_checked",
                    (snap["fid"], snap["name"], int(added_by or 0), time.time(),
                     json.dumps(snap), time.time()))
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Watchlist: no se pudo guardar %s: %s", snap.get("fid"), exc)

    async def _secrets_watch_remove(self, interaction, values):
        await interaction.response.defer()
        fid = int(values["fid"]) if values["fid"].isdigit() else 0
        def _delete():
            with closing(_secrets_db()) as conn:
                cur = conn.execute("DELETE FROM tka_watchlist WHERE fid=?", (fid,))
                conn.commit()
                return cur.rowcount
        removed = await asyncio.to_thread(_delete)
        embed = await self._secrets_embed("watchlist")
        embed.add_field(name="➖", value=f"`{fid}` {'quitado' if removed else 'no estaba en la lista'}.",
                        inline=False)
        await self._secrets_reply(interaction, embed, "watchlist")

    async def _check_watchlist(self):
        """Revisa vigilados y devuelve líneas de cambio (actualiza snapshots)."""
        rows = await asyncio.to_thread(self._watch_rows)
        lines = []
        for fid, _label, last_json, _checked in rows:
            status, data = await self._get(f"/players/{fid}", {"include": "base"},
                                           no_cache=True)
            if status != 200 or not isinstance(data, dict):
                continue
            snap = _watch_snapshot(_player_from(data), fid)
            old = json.loads(last_json) if last_json else None
            lines.extend(_watch_diff(old, snap))
            await asyncio.to_thread(self._watch_save, snap)
        return lines

    async def _weekly_embed(self):
        counts = await asyncio.to_thread(_weekly_local_counts)
        embed = _card("🗓️ Resumen semanal TKA")
        _field(embed, "Miembros rastreados", _num(counts.get("members")))
        _field(embed, "Poder local total", _power(counts.get("power")))
        if counts.get("name_changes") is not None:
            _field(embed, "Cambios de nombre 7d", _num(counts.get("name_changes")))
        rows = await asyncio.to_thread(_local_alliance_health)
        if rows:
            embed.add_field(name="Alianzas", value="\n".join(
                f"**[{tag}]** {n} · {_power(total)}" for tag, n, total, _a, _f in rows),
                inline=False)
        current = await asyncio.to_thread(_local_member_rows)
        _prev_ts, previous = await asyncio.to_thread(_weekly_previous_snapshot)
        diff = _weekly_diff_lines(previous, current)
        if diff:
            embed.add_field(name="👥 Semana vs foto anterior", value="\n".join(diff)[:1000], inline=False)
        else:
            embed.add_field(name="👥 Semana vs foto anterior",
                            value="📸 Foto guardada; altas/bajas y crecimiento saldrán al comparar en ~7 días.",
                            inline=False)
        await asyncio.to_thread(_weekly_snapshot_maybe_save, current)
        gifts = await asyncio.to_thread(_weekly_gift_counts)
        if gifts:
            fail_txt = ""
            if gifts.get("fail_statuses"):
                fail_txt = " (" + ", ".join(
                    f"{k}: {v}" for k, v in sorted(gifts["fail_statuses"].items())) + ")"
            embed.add_field(
                name="🎁 Códigos 7d",
                value=(f"Códigos nuevos: **{_num(gifts.get('codes'))}** · "
                       f"canjes OK: **{_num(gifts.get('redeemed'))}** · "
                       f"fallos: **{_num(gifts.get('failed'))}**{fail_txt}"),
                inline=False)
        status, data = await self._get(f"/states/{DEFAULT_KID}")
        if status == 200 and isinstance(data, dict):
            _state_health_fields(embed, data.get("state", data), meta=data)
        status, data = await self._get(f"/states/{DEFAULT_KID}/facilities",
                                       {"vulnerable": "true"})
        if status == 200 and isinstance(data, dict):
            facs = data.get("facilities") or []
            _field(embed, "Instalaciones vulnerables", len(facs))
        status, data = await self._get("/usage", no_cache=True)
        if status == 200 and isinstance(data, dict):
            daily = data.get("daily") or {}
            _field(embed, "Cuota diaria restante",
                   f"{_num(daily.get('remaining'))} de {_num(daily.get('limit'))}")
        embed.add_field(name="ℹ️", value="Solo lo medible gratis; puntos de eventos "
                        "SvS/Officer/King/Armament/Brothers no están en la API gratuita.",
                        inline=False)
        return embed


    async def _check_member_changes(self, force=False):
        """Nombre/horno desde la base local tras el sync. Sin cuota API.

        Primera revisión siembra la foto y no avisa. Brandon ordenó estos
        avisos por DM al dueño; el canal extra solo si activa member_alerts
        en Settings Secrets en un canal privado."""
        current = await asyncio.to_thread(_local_member_rows)
        if not current:
            return []
        old = await asyncio.to_thread(_member_snapshot_load)
        lines = _member_change_lines(old, current)
        if not lines:
            await asyncio.to_thread(_member_snapshot_save, current)
            await asyncio.to_thread(_weekly_snapshot_maybe_save, current)
        else:
            # No guardar la foto hasta entregar el aviso: si el DM falla,
            # el siguiente ciclo reintenta en vez de perder el cambio.
            self._pending_member_snapshot = current
        return lines

    async def _send_owner_dm(self, title, lines):
        if not lines:
            return False
        owner_id = getattr(self.bot, "owner_id", None)
        if not owner_id:
            try:
                owner_id = (await self.bot.application_info()).owner.id
            except Exception:
                owner_id = None
        if not owner_id:
            return False
        embed = _card(title)
        embed.description = "\n".join(lines)[:4000]
        return await self._send_owner_dm_embed(embed)

    async def _send_owner_dm_embed(self, embed):
        owner_id = getattr(self.bot, "owner_id", None)
        if not owner_id:
            try:
                owner_id = (await self.bot.application_info()).owner.id
            except Exception:
                owner_id = None
        if not owner_id:
            return False
        try:
            user = self.bot.get_user(int(owner_id)) or await self.bot.fetch_user(int(owner_id))
            await user.send(embed=_sanitize_embed(embed))
            return True
        except Exception as exc:
            logger.warning("DM al dueño: no se pudo enviar: %s", exc)
            return False

    async def _bot_health_embed(self):
        embed = _card("🩺 Salud de TKA bot")
        uptime_s = max(0, int(time.time() - getattr(self, "_started_at", time.time())))
        days, rem = divmod(uptime_s, 86400)
        hours, mins = divmod(rem, 3600)[0], divmod(rem, 3600)[1] // 60
        _field(embed, "Servicio", "✅ activo (este proceso)")
        _field(embed, "Tiempo activo", f"{days}d {hours}h {mins}m" if days else f"{hours}h {mins}m")
        mem = await asyncio.to_thread(_process_memory_mb)
        _field(embed, "Memoria", f"{mem} MB" if mem is not None else "—")
        errors = await asyncio.to_thread(_recent_error_count, 24)
        _field(embed, "Errores 24 h", errors if errors is not None else "sin log local")
        try:
            sync = await asyncio.to_thread(
                alliance_api_sync.load_settings, "enabled", "last_run", "interval")
            last = sync.get("last_run") or {}
            last_txt = str(last.get("finished_at") or last.get("started_at") or last)[:80] if last else "—"
            _field(embed, "Sync diario", f"{'✅' if sync.get('enabled') else '⏸️'} cada {sync.get('interval')} h · último: {last_txt}")
        except Exception:
            _field(embed, "Sync diario", "—")
        members = await asyncio.to_thread(_local_member_rows)
        _field(embed, "Registro miembros", f"{len(members)} (esperado 127)")
        status, data = await self._get("/usage", no_cache=True)
        if status == 200 and isinstance(data, dict):
            daily = data.get("daily") or {}
            minute = data.get("minute") or {}
            _field(embed, "Cuota API hoy", f"{_num(daily.get('remaining'))} de {_num(daily.get('limit'))} restantes")
            if minute:
                _field(embed, "Cuota por minuto", f"{_num(minute.get('remaining'))} de {_num(minute.get('limit'))}")
        else:
            _field(embed, "Cuota API hoy", "no disponible (sin llave o API caída)")
        embed.add_field(name="ℹ️", value="Privado/efímero. Consultar cuota no gasta cuota. "
                        "Errores = líneas ERROR/CRITICAL en log local de 24 h.", inline=False)
        return embed

    async def _alert_channel(self):
        cid = _secrets_config_get("alert_channel_id", "")
        if not cid.isdigit():
            return None
        channel = self.bot.get_channel(int(cid))
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(int(cid))
            except Exception:
                channel = None
        return channel

    async def _send_alert(self, title, lines):
        channel = await self._alert_channel()
        if channel is None or not lines:
            return
        embed = _card(title)
        embed.description = "\n".join(lines)[:4000]
        try:
            await channel.send(embed=_sanitize_embed(embed))
        except Exception as exc:
            logger.warning("Settings Secrets: no se pudo avisar: %s", exc)

    @tasks.loop(minutes=10)
    async def _secrets_fast_loop(self):
        try:
            if _secrets_config_get("fac_alerts", "0") == "1":
                status, data = await self._get(f"/states/{DEFAULT_KID}/facilities",
                                               {"wait": 5}, no_cache=True)
                if status == 200 and isinstance(data, dict):
                    seen = await asyncio.to_thread(self._facility_seen_load)
                    lines, new_seen = _facility_alerts(data.get("facilities") or [], seen)
                    await asyncio.to_thread(self._facility_seen_save, new_seen)
                    await self._send_alert("🏰 Instalaciones — aviso", lines)
            if _secrets_config_get("api_alerts", "0") == "1":
                status, data = await self._get("/usage", no_cache=True)
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if (status == 200 and _api_alert_needed(data)
                        and _secrets_config_get("last_api_alert_day") != today):
                    await asyncio.to_thread(_secrets_config_set, "last_api_alert_day", today)
                    daily = data.get("daily") or {}
                    await self._send_alert("📊 Cuota API baja", [
                        f"Quedan **{_num(daily.get('remaining'))}** de {_num(daily.get('limit'))} "
                        "consultas hoy. ORA TKA comparte el saldo si usa la misma cuenta."])
            now = datetime.now(timezone.utc)
            week = now.strftime("%G-W%V")
            if now.weekday() == 0 and now.hour >= 14:
                # Lunes ~08:00 CST: DM al dueño (orden de Brandon) y, solo si
                # activó weekly_alerts en un canal, también en ese canal.
                if _secrets_config_get("last_weekly_dm_week") != week:
                    # Marcar la semana solo tras entregar: si falla, reintenta.
                    if await self._send_owner_dm_embed(await self._weekly_embed()):
                        await asyncio.to_thread(_secrets_config_set, "last_weekly_dm_week", week)
                if (_secrets_config_get("weekly_alerts", "0") == "1"
                        and _secrets_config_get("last_weekly_week") != week):
                    channel = await self._alert_channel()
                    if channel is not None:
                        await channel.send(embed=_sanitize_embed(await self._weekly_embed()))
                        await asyncio.to_thread(_secrets_config_set, "last_weekly_week", week)
        except Exception:
            logger.exception("Settings Secrets: loop rápido falló")

    @tasks.loop(minutes=30)
    async def _secrets_watch_loop(self):
        try:
            if _secrets_config_get("watch_alerts", "0") == "1":
                lines = await self._check_watchlist()
                await self._send_alert("👀 Watchlist — cambios", lines)
            member_lines = await self._check_member_changes()
            if member_lines:
                delivered = await self._send_owner_dm("🔔 TKA — nombre y horno", member_lines)
                if _secrets_config_get("member_alerts", "0") == "1":
                    await self._send_alert("🔔 TKA — nombre y horno", member_lines)
                if delivered and self._pending_member_snapshot is not None:
                    await asyncio.to_thread(_member_snapshot_save, self._pending_member_snapshot)
                    await asyncio.to_thread(_weekly_snapshot_maybe_save, self._pending_member_snapshot)
                    self._pending_member_snapshot = None
        except Exception:
            logger.exception("Settings Secrets: loop watchlist falló")

    def _facility_seen_load(self):
        try:
            with closing(_secrets_db()) as conn:
                rows = conn.execute(
                    "SELECT fkey, state, end_time FROM tka_facility_seen").fetchall()
                conn.commit()
            return {k: (s, e) for k, s, e in rows}
        except sqlite3.Error:
            return {}

    def _facility_seen_save(self, seen):
        try:
            with closing(_secrets_db()) as conn:
                conn.execute("DELETE FROM tka_facility_seen")
                conn.executemany(
                    "INSERT INTO tka_facility_seen VALUES (?,?,?,?)",
                    [(k, s, e, time.time()) for k, (s, e) in seen.items()])
                conn.commit()
        except sqlite3.Error:
            pass

    @app_commands.command(name="settings-secrets",
                          description="Menú grande: instalaciones, watchlist, cuota, historial, resumen y guía.")
    @_always_reply(timeout=60)
    async def settings_secrets(self, interaction: discord.Interaction):
        if not self._secrets_allowed(interaction):
            await interaction.response.send_message(embed=_error_embed(
                "Solo administradores",
                "Settings Secrets es solo para administradores del bot/servidor."),
                ephemeral=True)
            return
        embed = await self._secrets_embed("inicio")
        await interaction.response.send_message(
            embed=_sanitize_embed(embed),
            view=SettingsSecretsView(self, interaction.user.id, "inicio"),
            ephemeral=True)


    # -- /tka-oracle (ayuda) --

    @app_commands.command(name="salud-bot",
                          description="Privado (admins): servicio, memoria, errores, sync, cuota y registro.")
    @_always_reply(timeout=60)
    async def salud_bot(self, interaction: discord.Interaction):
        if not self._secrets_allowed(interaction):
            await interaction.response.send_message(embed=_error_embed(
                "Solo administradores", "/admin salud es solo para administradores."),
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(
            embed=_sanitize_embed(await self._bot_health_embed()), ephemeral=True)

    @app_commands.command(name="tka-oracle", description="Ayuda: qué hace el módulo TKA Oracle y sus comandos.")
    @_always_reply
    async def tka_oracle(self, interaction: discord.Interaction):
        lang = self._lang(interaction)
        embed = _card("TKA Oracle — ayuda", lang=lang)
        embed.description = (
            (HELP_BODY.get(lang) or HELP_BODY["es"])
            + "\n\n" + _t(lang, "help_lang_line")
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # -- /idioma (por usuario, como /mi-idioma de VoxBot) --

    @app_commands.command(name="idioma", description="Tu idioma para las tarjetas de TKA Oracle: español, inglés o polaco.")
    @app_commands.describe(idioma="El idioma en el que quieres ver tus tarjetas")
    @app_commands.choices(idioma=[
        app_commands.Choice(name="español", value="es"),
        app_commands.Choice(name="English", value="en"),
        app_commands.Choice(name="polski", value="pl"),
    ])
    @_always_reply
    async def idioma(self, interaction: discord.Interaction, idioma: str):
        # Sin defer: la respuesta es efímera y solo para quien la pide.
        if idioma not in LANGS:
            await interaction.response.send_message(embed=_error_embed(
                _t("es", "idioma_bad_t"), _t("es", "idioma_bad_x"), "es",
            ), ephemeral=True)
            return
        user = getattr(interaction, "user", None)
        uid = getattr(user, "id", None) if user is not None else None
        if uid is not None:
            # Caché en memoria + persistente en db/users.sqlite
            # (tabla tka_user_lang): sobrevive a reinicios y a
            # restauraciones de respaldo; un despliegue nuevo de Render
            # borra la DB entera, así que ahí se pierde igual.
            self._user_lang[uid] = idioma
            self._save_user_lang(uid, idioma)
        lang_name = LANG_DISPLAY.get(idioma, LANG_DISPLAY["es"]).get(idioma, idioma)
        embed = _card(_t(idioma, "idioma_ok_t"), lang=idioma)
        embed.description = _t(idioma, "idioma_ok_x", lang_name=lang_name)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # -- /actualizar-bot (solo dueño: despliegue rápido en mini-2) --

    async def _is_bot_owner(self, interaction: discord.Interaction) -> bool:
        try:
            return bool(await self.bot.is_owner(interaction.user))
        except Exception:
            return False

    async def _actualizar_confirm(self, interaction: discord.Interaction):
        # Doble chequeo: el botón solo lo ve el dueño, pero se vuelve
        # a verificar owner antes de dejar el trigger.
        if not await self._is_bot_owner(interaction):
            await interaction.response.edit_message(
                embed=_error_embed("Solo el dueño del bot",
                                   "Este comando es solo para Brandon.", "es"),
                view=None)
            return
        try:
            await asyncio.to_thread(_update_request_write, interaction.user.id)
        except FileExistsError:
            await interaction.response.edit_message(
                embed=_card("Ya hay una actualización en curso",
                            "Espera a que termine y revisa con "
                            "`/admin actualizar` (acción estado)."),
                view=None)
            return
        except OSError as exc:
            logger.warning("TKA Oracle: no se pudo dejar el trigger de actualización: %s", exc)
            await interaction.response.edit_message(
                embed=_error_embed(
                    "No se pudo lanzar la actualización",
                    "No pude escribir el archivo de disparo en mini-2. "
                    "El bot sigue como estaba.", "es"),
                view=None)
            return
        await interaction.response.edit_message(
            embed=_card(
                "Actualización lanzada 🚀",
                "Mini-2 baja GitHub `main`, respalda el código actual, "
                "verifica sintaxis, reinicia solo TKA bot y revisa logs "
                "(módulos, comandos sincronizados, registro). Si algo "
                "falla, revierte solo a la versión anterior.\n\n"
                "El bot se va a desconectar unos segundos. Cuando vuelva, "
                "revisa el resultado con `/admin actualizar` (acción estado)."),
            view=None)

    @app_commands.command(name="actualizar-bot", description="Solo dueño: actualiza TKA bot desde GitHub main y lo reinicia (Oracle mini-2).")
    @app_commands.describe(accion="actualizar = desplegar main; estado = ver el resultado de la última actualización")
    @app_commands.choices(accion=[
        app_commands.Choice(name="actualizar", value="actualizar"),
        app_commands.Choice(name="estado", value="estado"),
    ])
    @app_commands.default_permissions(administrator=True)
    @_always_reply
    async def actualizar_bot(self, interaction: discord.Interaction,
                             accion: str = "actualizar"):
        if not await self._is_bot_owner(interaction):
            await interaction.response.send_message(
                embed=_error_embed("Solo el dueño del bot",
                                   "Este comando es solo para Brandon.", "es"),
                ephemeral=True)
            return
        if accion == "estado":
            result = await asyncio.to_thread(_update_result_read)
            if os.path.exists(_UPDATE_TRIGGER):
                text = ("Hay una actualización pedida/en curso ahora mismo."
                        + (f"\n\nÚltimo resultado anterior:\n{result}" if result else ""))
            elif result:
                text = result
            else:
                text = ("Todavía no hay resultado guardado. Si acabas de "
                        "actualizar, espera a que el bot vuelva y prueba "
                        "de nuevo.")
            await interaction.response.send_message(
                embed=_card("Estado de actualización", text[:3500]),
                ephemeral=True)
            return
        await interaction.response.send_message(
            embed=_card(
                "¿Actualizo TKA bot desde GitHub main?",
                "Mini-2 respalda el código actual, baja `main`, verifica "
                "sintaxis, reinicia solo este bot y revisa logs. No toca "
                "la base de datos, el registro de 127 ni la llave. Si el "
                "arranque falla, revierte solo."),
            view=_ActualizarConfirmView(self, interaction.user.id),
            ephemeral=True)

    # -- /restaurar (respaldo del bot: alianzas, miembros, llave, ajustes) --

    @app_commands.command(name="restaurar", description="Restaura un respaldo del bot (alianzas, miembros, llave y ajustes) desde un archivo .zip.")
    @app_commands.describe(archivo="El archivo .zip del respaldo (el que el bot manda al crear un respaldo)", confirmar="Restaurar aunque la base actual ya tenga datos")
    @_always_reply
    async def restaurar(self, interaction: discord.Interaction, archivo: discord.Attachment, confirmar: bool = False):
        await interaction.response.defer(thinking=True)
        lang = self._lang(interaction)
        # Solo Global Admin o dueño del bot, y solo en DM (el ZIP trae la
        # llave de la API). El dueño importa: tras un despliegue la base
        # está vacía y la tabla de admins también, así que is_admin diría
        # que no a todo el mundo justo cuando más falta restaurar.
        allowed = False
        try:
            _, is_global = PermissionManager.is_admin(interaction.user.id)
            allowed = bool(is_global)
        except Exception:
            allowed = False
        if not allowed:
            try:
                allowed = await self.bot.is_owner(interaction.user)
            except Exception:
                allowed = False
        if not allowed:
            await self._send(interaction, _error_embed(
                _t(lang, "restore_no_admin_t"), _t(lang, "restore_no_admin_x"), lang))
            return
        if getattr(interaction, "guild", None) is not None:
            await self._send(interaction, _error_embed(
                _t(lang, "restore_not_dm_t"), _t(lang, "restore_not_dm_x"), lang))
            return
        status = await interaction.followup.send(embed=_card(
            _t(lang, "restore_reading_t"), lang=lang))
        try:
            data = await archivo.read()
        except Exception as exc:
            logger.warning("TKA Oracle: no se pudo bajar el respaldo: %s", exc)
            await status.edit(embed=_error_embed(
                _t(lang, "restore_bad_t"), _t(lang, "restore_err_not_zip"), lang))
            return
        info, err = await asyncio.to_thread(_restore_inspect, data)
        if err is not None:
            await status.edit(embed=_error_embed(
                _t(lang, "restore_bad_t"),
                _t(lang, f"restore_err_{err}"), lang))
            return
        tmpdir = info["tmpdir"]
        summary = info["summary"]
        created = info["created"] or "?"
        names = ", ".join(summary["alliance_names"]) or "—"
        key = _t(lang, "restore_key_yes") if summary["has_api_key"] else _t(lang, "restore_key_no")
        summary_text = _t(lang, "restore_summary", created=created,
                          alliances=summary["alliances"], names=names,
                          members=summary["members"], api_key=key)
        try:
            live = await asyncio.to_thread(_restore_live_counts)
            if (live["alliances"] > 0 or live["members"] > 0) and not confirmar:
                await status.edit(embed=_error_embed(
                    _t(lang, "restore_refuse_t"),
                    _t(lang, "restore_refuse_x", b_members=summary["members"],
                       members=live["members"], alliances=live["alliances"]), lang))
                return
            await asyncio.to_thread(_restore_apply, tmpdir)
        except Exception as exc:
            logger.exception("TKA Oracle: /restaurar falló al aplicar: %s", exc)
            await status.edit(embed=_error_embed(
                _t(lang, "restore_fail_t"), _t(lang, "restore_fail_x"), lang))
            return
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        # El bot confirma solo al volver: se deja el restart_marker en
        # la settings.sqlite ya restaurada y se reinicia el proceso.
        _restore_write_marker(
            getattr(interaction, "channel_id", None),
            getattr(status, "id", None),
        )
        await status.edit(embed=_card(
            _t(lang, "restore_done_t"),
            _t(lang, "restore_done_x", summary=summary_text), lang=lang))
        await asyncio.sleep(1)
        restart_process()


async def setup(bot):
    await bot.add_cog(TkaOracle(bot))
