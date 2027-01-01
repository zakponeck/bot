"""Orden de comandos slash de TKA bot: grupos claros en español.

Brandon (29 dic 2026): «los comandos están súper revueltos». Había ~62
comandos sueltos mezclando español e inglés (/find, /leaderboard, /top,
/hive, /pulse, /transfers y /transferencias a la vez, /kvk y
/svs-historial duplicados, /w, /channel, bear_*, minister_*).

Este cog se carga AL FINAL y solo reordena el árbol slash antes del
sync: mueve cada comando existente a un grupo claro y le pone nombre y
descripción en español. No toca callbacks, parámetros, autocompletado
ni permisos: es el mismo objeto comando, solo cambia dónde vive y cómo
se llama. Ejemplo: /find -> /jugador ubicar, /leaderboard ->
/estado top-jugadores, /w -> /jugador registro.

Quedan 10 entradas arriba: /jugador /estado /alianza /transferencias
/codigos /oso /ministro /bot /admin /tema.

Único descarte: /kvk, duplicado pobre de /estado svs (mismo historial,
la tarjeta SvS trae más datos). Nada de pago se agrega.

Si este cog se descarga, restaura los nombres originales arriba, para
que un reload no deje el árbol a medias. Organizar es idempotente:
correrlo dos veces (o tras recargar otro cog, que devuelve sus comandos
arriba) reemplaza la copia vieja del grupo por la nueva.
"""
import logging

from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("bot.tka_comandos")

GRUPOS = {
    "jugador": "Jugador: perfil con menús Oracle, tarjeta, equipo, poder, tablas y simular.",
    "estado": "Estado: tarjeta Oracle, tops, instalaciones, prep y SvS.",
    "alianza": "Alianza: tarjeta Oracle con hive map, colmena, registro y ajustes.",
    "transferencias": "Transferencias: ventana, guía y reclutamiento.",
    "oso": "Oso (bear trap): daño agregado, ver e historial.",
    "ministro": "Ministro: apartar, lista y archivos de citas.",
    "bot": "TKA bot: ayuda, idioma, ideas y cuota de consultas.",
    "admin": "Solo admins: menú, salud, vigilancia y respaldos.",
}

# nombre viejo -> (grupo, nombre nuevo, descripción clara o None)
MAPA = {
    # --- /jugador ---
    "perfil": ("jugador", "perfil",
               "Perfil completo: Overview, héroes, rankings, historia y códigos."),
    "jugador": ("jugador", "tarjeta",
                "Tarjeta rápida: poder, horno, kills, alianza y foto."),
    "w": ("jugador", "registro",
          "Perfil guardado en el bot por ID (antes /w)."),
    "equipo": ("jugador", "equipo",
               "Imagen del equipo de gobernador del jugador."),
    "poder": ("jugador", "poder",
              "Desglose de poder: tropas, edificios, héroes, equipo y más."),
    "tablas": ("jugador", "tablas",
               "Tablas: rankings, progresión, prep y coronas."),
    "isla": ("jugador", "isla",
             "Isla: prosperidad y rango del jugador (sin imagen)."),
    "reporte": ("jugador", "reporte",
                "Reporte corto: poder, rankings y pieza más débil."),
    "optimizar": ("jugador", "mejorar",
                  "Qué mejorar primero: piezas de héroe más débiles."),
    "find": ("jugador", "ubicar",
             "Ubicación: coordenadas y escudo del jugador."),
    "namewatch": ("jugador", "nombres",
                  "Historial de cambios de nombre del jugador."),
    "comparar": ("jugador", "comparar",
                 "Compara 2 a 4 jugadores lado a lado, con ventaja estimada."),
    "simular": ("jugador", "simular",
                "Simulador de batalla con el último escaneo de Whiteout Stats (estimación)."),
    # --- /estado ---
    "estado": ("estado", "info",
               "Tarjeta Oracle: SvS, boards, alianzas, eventos, gobierno, transfers e historial."),
    "buscar-estados": ("estado", "buscar",
                       "Busca estados por rango de poder o actividad."),
    "top-estados": ("estado", "ranking",
                    "Ranking de estados por poder, actividad o jugadores."),
    "leaderboard": ("estado", "top-jugadores",
                    "Top 10 jugadores del estado por tablero."),
    "top": ("estado", "top-alianzas",
            "Top 10 alianzas del estado por poder o kills."),
    "top-hornos": ("estado", "top-hornos",
                   "Top jugadores por horno, de la base local del bot."),
    "top-islas": ("estado", "top-islas",
                  "Top isla/prosperidad del estado."),
    "instalaciones": ("estado", "instalaciones",
                      "Instalaciones: vulnerables, dueño, buff y coords."),
    "casilla": ("estado", "casilla",
                "Qué hay cerca de una coordenada del estado."),
    "pulse": ("estado", "resumen",
              "Resumen del estado 2087 y de la base del bot."),
    "prep": ("estado", "prep",
             "Prep SvS: puntos de preparación del estado."),
    "estado-comparar": ("estado", "comparar",
                      "Compara 2 a 4 estados, con poder sin tropas."),
    "oracle-tablas": ("estado", "tablas-oracle",
                    "Tablas Oracle: matchups, rankings, faceoff y prep rating."),
    "svs-historial": ("estado", "svs",
                      "Historial SvS gratis: prep, castillo, rivales y rey."),
    # --- /alianza ---
    "alianza": ("alianza", "info",
                "Tarjeta Oracle: miembros, hive, eventos, composición, auditoría e historial."),
    "hive": ("alianza", "colmena",
             "Colmena: miembros con coordenadas y escudo."),
    "register": ("alianza", "registrar",
                 "Regístrate en una alianza del bot."),
    "unregister": ("alianza", "salir",
                   "Sal de tu alianza registrada en el bot."),
    "settings": ("alianza", "ajustes",
                 "Ajustes del bot: alianzas, canales, llave y admins."),
    "alianza-comparar": ("alianza", "comparar",
                         "Compara composición de 2 alianzas, con confirmación de costo."),
    # --- /transferencias ---
    "transfers": ("transferencias", "ventana",
                  "Ventana de transferencias: lo que sí sabemos, sin inventar."),
    "transferencias": ("transferencias", "guia",
                       "Guía, top migrant, reclutamiento y pases."),
    "reclutar": ("transferencias", "reclutar",
                 "Publica un anuncio de reclutamiento de transferencia."),
    # --- /oso ---
    "bear_damage_add": ("oso", "agregar",
                        "Agrega daño de oso de un jugador."),
    "bear_damage_view": ("oso", "ver",
                         "Ver daño de oso de una alianza."),
    "bear_player_history": ("oso", "historial",
                            "Historial de daño de oso de un jugador."),
    # --- /ministro ---
    "minister_add": ("ministro", "apartar",
                     "Aparta un horario de ministro para un jugador."),
    "minister_remove": ("ministro", "cancelar",
                        "Cancela un horario de ministro."),
    "minister_clear_all": ("ministro", "limpiar",
                           "Cancela todos los horarios de un tipo de cita."),
    "minister_list": ("ministro", "lista",
                      "Ver la lista de horarios de ministro."),
    "minister_archive_save": ("ministro", "guardar",
                              "Guarda la lista actual en el archivo (admin)."),
    "minister_archive_list": ("ministro", "archivos",
                              "Ver listas de ministro archivadas (admin)."),
    "minister_archive_history": ("ministro", "historial",
                                 "Historial de cambios de ministro (admin)."),
    # --- /bot ---
    "tka-oracle": ("bot", "ayuda",
                   "Ayuda: todos los comandos de TKA bot, por grupo."),
    "idioma": ("bot", "idioma",
               "Tu idioma para las tarjetas: español, inglés o polaco."),
    "feedback": ("bot", "idea",
                 "Manda una idea o un fallo para TKA bot."),
    "channel": ("bot", "canal",
                "Ver el ID de un canal."),
    "api-uso": ("bot", "cuota",
                "Cuota de consultas Whiteout Stats (no gasta cuota)."),
    # --- /admin ---
    "settings-secrets": ("admin", "menu",
                         "Menú grande de admins: avisos, salud, cuota y más."),
    "salud-bot": ("admin", "salud",
                  "Salud del bot: servicio, memoria, errores y registro."),
    "actualizar-bot": ("admin", "actualizar",
                       "Solo dueño: actualiza TKA bot desde GitHub main."),
    "restaurar": ("admin", "restaurar",
                  "Restaura un respaldo del bot desde un .zip (DM)."),
    "tracker": ("admin", "vigilancia",
                "Vigilancia local: ver, agregar o quitar vigilados."),
    "namewatch-recientes": ("admin", "nombres-recientes",
                            "Cambios de nombre recientes registrados."),
    "respaldo-dm": ("admin", "respaldo",
                    "Respaldo del bot por DM: ver o cambiar destino."),
    "respaldo-dm-intervalo": ("admin", "respaldo-intervalo",
                              "Cada cuánto se manda el respaldo por DM."),
    "respaldo-dm-ahora": ("admin", "respaldo-ahora",
                          "Manda el respaldo por DM ahora mismo."),
    "alertas-whiteout": ("admin", "alertas-whiteout",
                         "Alertas Whiteout opt-in: configurar sin activar."),
}

# Duplicados que salen del menú (la función sigue en su gemelo mejor).
DESCARTADOS = {
    "kvk": "duplicado de /estado svs (mismo historial, tarjeta más pobre)",
    "arena": "duplicado de /jugador perfil > Heroes & Gear (Brandon 30 dic: sin arena separada)",
}

# Grupo /pimp (temas) -> /tema, subcomandos en español.
TEMA_SUB = {
    "menu": "menu", "view": "ver", "create": "crear", "edit": "editar",
    "set": "usar", "global": "global", "export": "exportar",
    "import": "importar", "delete": "borrar", "clear": "limpiar",
    "share": "compartir",
}


def _grupo(tree, nombre):
    grupo = tree.get_command(nombre)
    if isinstance(grupo, app_commands.Group):
        return grupo
    if grupo is not None:  # un comando suelto con ese nombre: no pisarlo
        return None
    grupo = app_commands.Group(name=nombre, description=GRUPOS[nombre][:100])
    tree.add_command(grupo)
    return grupo


def organizar_arbol(tree):
    """Mueve los comandos sueltos a sus grupos. Devuelve (movidos, descartados)."""
    # Primero se sacan TODOS de arriba: los grupos se llaman igual que
    # comandos viejos (/jugador, /estado, /alianza) y si no, el grupo
    # choca con el comando suelto que todavía no se mueve.
    sueltos = {}
    for viejo in MAPA:
        cmd = tree.get_command(viejo)
        if cmd is not None and not isinstance(cmd, app_commands.Group):
            sueltos[viejo] = tree.remove_command(viejo)
    movidos = 0
    for viejo, (grupo_nombre, nuevo, descripcion) in MAPA.items():
        if viejo in DESCARTADOS:
            continue  # duplicado: sale del menú, no va a grupo
        cmd = sueltos.get(viejo)
        if cmd is None:
            continue  # ya agrupado o ese cog no cargó
        grupo = _grupo(tree, grupo_nombre)
        if grupo is None:
            tree.add_command(cmd)  # no pisar: queda como estaba
            continue
        # Tras recargar un cog, el grupo puede traer la copia vieja.
        if grupo.get_command(nuevo) is not None:
            grupo.remove_command(nuevo)
        cmd.name = nuevo
        if descripcion:
            cmd.description = descripcion[:100]
        grupo.add_command(cmd)
        movidos += 1
    descartados = 0
    for viejo in DESCARTADOS:
        if viejo in sueltos:
            descartados += 1  # sacado arriba y no movido a grupo
            continue
        cmd = tree.get_command(viejo)
        if cmd is not None and not isinstance(cmd, app_commands.Group):
            tree.remove_command(viejo)
            descartados += 1
        for grupo in list(tree.get_commands()):
            if isinstance(grupo, app_commands.Group) \
                    and grupo.get_command(viejo) is not None:
                grupo.remove_command(viejo)
                descartados += 1
    # /pimp -> /tema con subcomandos en español.
    tema = tree.get_command("pimp")
    if isinstance(tema, app_commands.Group):
        tree.remove_command("pimp")
        tema.name = "tema"
        tema.description = "Tema visual del bot: ver, crear y usar temas."
        for sub in list(tema.commands):
            nuevo = TEMA_SUB.get(sub.name)
            if nuevo and nuevo != sub.name:
                tema.remove_command(sub.name)
                sub.name = nuevo
                tema.add_command(sub)
        tree.add_command(tema)
    return movidos, descartados


def restaurar_arbol(tree):
    """Deshace el agrupado (al descargar este cog): nombres viejos arriba."""
    # Igual que al organizar: primero fuera de los grupos y grupos
    # vacíos fuera, porque /jugador grupo choca con /jugador comando.
    sacados = []
    for viejo, (grupo_nombre, nuevo, _desc) in MAPA.items():
        grupo = tree.get_command(grupo_nombre)
        if not isinstance(grupo, app_commands.Group):
            continue
        cmd = grupo.get_command(nuevo)
        if cmd is None:
            continue
        grupo.remove_command(nuevo)
        cmd.parent = None  # remove_command no lo limpia; sin esto, add choca
        cmd.name = viejo
        sacados.append(cmd)
    for nombre in GRUPOS:
        grupo = tree.get_command(nombre)
        if isinstance(grupo, app_commands.Group) and not grupo.commands:
            tree.remove_command(nombre)
    for cmd in sacados:
        if tree.get_command(cmd.name) is None:
            tree.add_command(cmd)


class TkaComandos(commands.Cog):
    """Solo ordena el menú slash; no agrega comandos propios."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        movidos, descartados = organizar_arbol(self.bot.tree)
        arriba = sorted(c.name for c in self.bot.tree.get_commands())
        logger.info("TKA comandos: %d agrupados, %d duplicados fuera; "
                    "arriba quedan %d: %s",
                    movidos, descartados, len(arriba), ", ".join(arriba))

    async def cog_unload(self):
        restaurar_arbol(self.bot.tree)


async def setup(bot):
    await bot.add_cog(TkaComandos(bot))
