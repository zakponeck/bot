"""Descripciones de comandos dentro del límite de Discord (1 dic 2026).

El despliegue del 1 dic 2026 falló el sync de slash commands en Render
con: "In command 'comparar' ... description: Must be 100 or fewer in
length." Discord rechaza TODO el sync si una sola descripción pasa de
100 caracteres, así que los comandos nuevos (/equipo, /comparar,
/top-hornos) no se registraron aunque el código estaba bien.

Checks (sobre los objetos reales del cog, que son los que Discord
recibe en el sync):
1. Hay 19 comandos registrados.
2. Cada nombre de comando tiene <= 32 caracteres (límite de Discord).
3. Cada descripción de comando tiene <= 100 caracteres y no está vacía.
4. Cada descripción de parámetro tiene <= 100 caracteres.
5. Cada nombre de choice tiene <= 100 caracteres.
6. Ancla de regresión: /comparar tiene la descripción corta (69 car.).
"""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
os.chdir(tempfile.mkdtemp())
os.environ.pop("WOS_STATS_KEY", None)
import discord
from discord.ext import commands
from cogs.tka_oracle import TkaOracle

MAX_COMMAND_NAME = 32
MAX_DESCRIPTION = 100


async def main():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    await bot.add_cog(TkaOracle(bot))
    cog = bot.get_cog("TkaOracle")
    cmds = cog.get_app_commands()

    # 1. 19 comandos registrados.
    assert len(cmds) == 19, f"esperaba 19 comandos, hay {len(cmds)}: {[c.name for c in cmds]}"
    print(f"OK 19 comandos registrados")

    over = []
    for cmd in cmds:
        # 2. Nombre <= 32.
        if len(cmd.name) > MAX_COMMAND_NAME:
            over.append(f"/{cmd.name}: nombre {len(cmd.name)} > {MAX_COMMAND_NAME}")
        # 3. Descripción <= 100 y no vacía.
        if not cmd.description:
            over.append(f"/{cmd.name}: descripción vacía")
        elif len(cmd.description) > MAX_DESCRIPTION:
            over.append(f"/{cmd.name}: descripción {len(cmd.description)} > {MAX_DESCRIPTION}: {cmd.description!r}")
        # 4. Descripciones de parámetros <= 100.
        for param in cmd.parameters:
            if param.description and len(param.description) > MAX_DESCRIPTION:
                over.append(
                    f"/{cmd.name} param {param.name}: descripción "
                    f"{len(param.description)} > {MAX_DESCRIPTION}: {param.description!r}")
        # 5. Nombres de choices <= 100.
        for param in cmd.parameters:
            for choice in param.choices:
                if len(choice.name) > MAX_DESCRIPTION:
                    over.append(
                        f"/{cmd.name} param {param.name} choice: nombre "
                        f"{len(choice.name)} > {MAX_DESCRIPTION}: {choice.name!r}")

    assert not over, "descripciones fuera del límite de Discord:\n" + "\n".join(over)
    for cmd in sorted(cmds, key=lambda c: c.name):
        print(f"  /{cmd.name:<12} desc {len(cmd.description):3d}  {cmd.description}")
    print("OK todas las descripciones <= 100 caracteres")

    # 6. Ancla de regresión: /comparar con la descripción corta.
    comparar = next(c for c in cmds if c.name == "comparar")
    expected = "Compara dos jugadores lado a lado: equipo, héroes y ventaja estimada."
    assert comparar.description == expected, comparar.description
    assert len(comparar.description) == 69, len(comparar.description)
    print("OK /comparar descripción corta (69 caracteres)")

    await cog.cog_unload()
    await bot.close()
    print("COMMAND DESCRIPTIONS PASSED")


asyncio.run(main())
