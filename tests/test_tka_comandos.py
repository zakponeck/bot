"""Comandos agrupados claros (29 dic 2026): /jugador perfil, /estado info...

El organizador mueve los comandos existentes a grupos sin tocar sus
callbacks. Este test arma un árbol con todos los nombres viejos, lo
organiza y verifica: arriba solo quedan los grupos + /codigos, cada
comando conserva su callback, no hay duplicados y restaurar devuelve
los nombres originales.
"""
import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from cogs.tka_comandos import (DESCARTADOS, GRUPOS, MAPA, TEMA_SUB,
                               organizar_arbol, restaurar_arbol)


def _arbol_con_todo():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    callbacks = {}

    def make(nombre):
        async def cb(interaction: discord.Interaction):
            return nombre
        cb.__name__ = "cb_" + nombre.replace("-", "_")
        callbacks[nombre] = cb
        return app_commands.Command(name=nombre, description="viejo",
                                    callback=cb)

    for viejo in list(MAPA) + list(DESCARTADOS) + ["codigos"]:
        bot.tree.add_command(make(viejo))
    pimp = app_commands.Group(name="pimp", description="themes")
    for sub in TEMA_SUB:
        pimp.add_command(make("pimp_" + sub).__class__(
            name=sub, description="viejo", callback=callbacks["pimp_" + sub]))
    bot.tree.add_command(pimp)
    return bot, callbacks


def test_organizar_agrupa_y_conserva_callbacks():
    bot, callbacks = _arbol_con_todo()
    movidos, descartados = organizar_arbol(bot.tree)
    assert movidos == len(MAPA)
    assert descartados == len(DESCARTADOS)

    arriba = {c.name for c in bot.tree.get_commands()}
    assert arriba == set(GRUPOS) | {"codigos", "tema"}, arriba

    for viejo, (grupo, nuevo, _d) in MAPA.items():
        cmd = bot.tree.get_command(grupo).get_command(nuevo)
        assert cmd is not None, (viejo, grupo, nuevo)
        assert cmd.callback is callbacks[viejo], viejo
        assert cmd.qualified_name == f"{grupo} {nuevo}"
        assert 0 < len(cmd.description) <= 100
    # Duplicado fuera, su gemelo sigue.
    assert bot.tree.get_command("kvk") is None
    # Arena separada fuera: vive en /jugador perfil > Heroes & Gear.
    assert bot.tree.get_command("arena") is None
    assert bot.tree.get_command("jugador").get_command("arena") is None
    assert bot.tree.get_command("jugador").get_command("perfil") is not None
    assert bot.tree.get_command("jugador").get_command("simular") is not None
    assert bot.tree.get_command("estado").get_command("svs") is not None
    # /tema en español.
    tema = bot.tree.get_command("tema")
    assert {c.name for c in tema.commands} == set(TEMA_SUB.values())
    # Idempotente: segunda corrida no mueve ni rompe nada.
    assert organizar_arbol(bot.tree) == (0, 0)
    arriba2 = {c.name for c in bot.tree.get_commands()}
    assert arriba2 == arriba
    asyncio.run(bot.close())


def test_restaurar_devuelve_nombres_viejos():
    bot, _callbacks = _arbol_con_todo()
    organizar_arbol(bot.tree)
    restaurar_arbol(bot.tree)
    arriba = {c.name for c in bot.tree.get_commands()}
    assert set(MAPA) <= arriba
    # Ningún grupo nuestro queda arriba (jugador/estado/alianza/
    # transferencias vuelven como comandos sueltos, no como grupo).
    grupos_arriba = {c.name for c in bot.tree.get_commands()
                     if isinstance(c, app_commands.Group)}
    assert grupos_arriba == {"tema"}, grupos_arriba
    asyncio.run(bot.close())


def test_sin_nombres_en_ingles_ni_duplicados():
    nuevos = [(g, n) for g, n, _d in MAPA.values()]
    assert len(nuevos) == len(set(nuevos))
    for grupo, nuevo in nuevos:
        assert grupo in GRUPOS
        assert nuevo == nuevo.lower() and " " not in nuevo
        assert len(nuevo) <= 32
