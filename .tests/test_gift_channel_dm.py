"""Canal de regalos desde el DM (2 dic 2026, a petición de Brandon).

Bug: el panel Gift Code Settings vive en el DM con el bot, donde
interaction.guild es None. Al elegir la alianza en Channel Management ->
Configure Channel, el bot hacía `interaction.guild.text_channels` y el
callback reventaba sin responder: Discord mostraba "TKA bot no ha
respondido a tiempo". Diez intentos fallaron siempre en ese paso.

Fix: _resolve_guild resuelve el servidor desde el discord_server_id
guardado de la alianza (db/alliance.sqlite), con fallback al guild de
la interacción y a cualquier guild del bot. Además el callback de
selección de alianza ahora tiene try/except, para que un error futuro
muestre un mensaje en vez de un silencio (timeout).

Checks (mock, sin red, sin llave real):
1. _resolve_guild con interacción de DM (guild=None) y alianza 1
   devuelve el servidor TKA (1325826176991887500) por su
   discord_server_id guardado.
2. Con guild en la interacción, devuelve ese guild.
3. Sin discord_server_id, cae a bot.guilds[0].
4. Flujo completo en DM: Channel Management -> Configure Channel ->
   elegir [TKA] -> el selector de canales aparece e incluye
   #alliance-log -> elegirlo guarda (1, 1334924748819267685) en
   giftcode_channel.
5. El archivo ya no lee `.guild.text_channels` directo en ningún
   callback de este flujo.
"""
import asyncio
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.expanduser("~/workspace/tka-oracle-build"))
TMP = tempfile.mkdtemp()
os.chdir(TMP)
os.makedirs("db", exist_ok=True)

with sqlite3.connect("db/alliance.sqlite") as conn:
    conn.execute(
        "CREATE TABLE alliance_list (alliance_id INTEGER PRIMARY KEY, name TEXT, discord_server_id INTEGER, kid INTEGER)"
    )
    conn.executemany(
        "INSERT INTO alliance_list VALUES (?, ?, ?, ?)",
        [
            (1, "[TKA] TheKingsAssemble", 1325826176991887500, 2087),
            (2, "[ZUO]", 1325826176991887500, 2087),
            (3, "[tka]", 1325826176991887500, 2087),
        ],
    )

with sqlite3.connect("db/giftcode.sqlite") as conn:
    conn.execute(
        "CREATE TABLE giftcode_channel (alliance_id INTEGER, channel_id INTEGER, scan_history INTEGER DEFAULT 0, PRIMARY KEY (alliance_id))"
    )

import discord  # noqa: E402
from cogs import gift_channels  # noqa: E402

TKA_GUILD_ID = 1325826176991887500
ALLIANCE_LOG_ID = 1334924748819267685

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({extra})" if extra and not cond else ""))
    if not cond:
        FAILURES.append(name)


class FakeChannel:
    def __init__(self, id, name):
        self.id = id
        self.name = name


class FakeGuild:
    def __init__(self, id, channels):
        self.id = id
        self.text_channels = channels


class FakeResponse:
    def __init__(self):
        self.sent = []
        self.edited = []
        self._done = False

    def is_done(self):
        return self._done

    async def send_message(self, content=None, embed=None, view=None, ephemeral=False):
        self._done = True
        self.sent.append((content, embed, view))

    async def edit_message(self, embed=None, view=None):
        self._done = True
        self.edited.append((embed, view))


class FakeInteraction:
    def __init__(self, user_id, guild=None):
        self.user = type("U", (), {"id": user_id})()
        self.guild = guild
        self.guild_id = guild.id if guild else None
        self.response = FakeResponse()
        self.data = {}
        self.message = None


class FakeBot:
    def __init__(self, guild):
        self._guild = guild
        self.guilds = [guild]

    def get_guild(self, guild_id):
        return self._guild if guild_id == self._guild.id else None

    def get_channel(self, channel_id):
        for ch in self._guild.text_channels:
            if ch.id == channel_id:
                return ch
        return None


class FakeCog:
    def __init__(self, bot):
        self.bot = bot
        self.conn = sqlite3.connect("db/giftcode.sqlite", timeout=30.0)
        self.cursor = self.conn.cursor()
        import logging

        self.logger = logging.getLogger("gift-test")

    async def get_admin_info(self, user_id):
        return {"id": user_id, "is_global": True}

    async def get_available_alliances(self, interaction):
        return [(1, "[TKA] TheKingsAssemble"), (2, "[ZUO]"), (3, "[tka]")]


def find_button(view, label):
    for child in view.children:
        if isinstance(child, discord.ui.Button) and child.label == label:
            return child
    return None


def find_select(view):
    for child in view.children:
        if isinstance(child, discord.ui.Select):
            return child
    return None


async def main():
    channels = [
        FakeChannel(ALLIANCE_LOG_ID, "alliance-log"),
        FakeChannel(1334629614693257269, "bot-commands"),
        FakeChannel(1334924748819267685 + 1, "general"),
    ]
    guild = FakeGuild(TKA_GUILD_ID, channels)
    bot = FakeBot(guild)
    cog = FakeCog(bot)

    # 1. DM: guild=None, alianza 1 -> servidor TKA por discord_server_id.
    dm = FakeInteraction(829335153574019072, guild=None)
    resolved = gift_channels._resolve_guild(cog, dm, 1)
    check("DM resuelve TKA por discord_server_id", resolved is guild, f"got {resolved}")

    # 2. Con guild en la interacción, devuelve ese guild.
    other = FakeGuild(999, [])
    in_guild = FakeInteraction(829335153574019072, guild=other)
    check("con guild devuelve ese guild", gift_channels._resolve_guild(cog, in_guild, 1) is other)

    # 3. Sin discord_server_id -> bot.guilds[0].
    with sqlite3.connect("db/alliance.sqlite") as conn:
        conn.execute("UPDATE alliance_list SET discord_server_id = NULL WHERE alliance_id = 2")
    check(
        "sin server guardado cae a bot.guilds[0]",
        gift_channels._resolve_guild(cog, dm, 2) is guild,
    )
    with sqlite3.connect("db/alliance.sqlite") as conn:
        conn.execute(
            "UPDATE alliance_list SET discord_server_id = ? WHERE alliance_id = 2",
            (TKA_GUILD_ID,),
        )

    # 4. Flujo completo en DM.
    dm_main = FakeInteraction(829335153574019072, guild=None)
    await gift_channels.manage_channel_settings(cog, dm_main)
    check("Channel Management responde en DM", bool(dm_main.response.sent))
    _, main_embed, main_view = dm_main.response.sent[0]
    check(
        "muestra 'No gift code channels configured yet.'",
        main_embed.fields[0].value == "No gift code channels configured yet.",
        main_embed.fields[0].value if main_embed.fields else "?",
    )
    config_btn = find_button(main_view, "Configure Channel")
    check("botón Configure Channel presente", config_btn is not None)

    dm_cfg = FakeInteraction(829335153574019072, guild=None)
    await config_btn.callback(dm_cfg)
    check("Select Alliance responde en DM", bool(dm_cfg.response.edited))
    _, alliance_view = dm_cfg.response.edited[0]
    alliance_select = find_select(alliance_view)
    check("selector de alianza presente", alliance_select is not None)

    alliance_select._values = ["1"]
    dm_pick = FakeInteraction(829335153574019072, guild=None)
    await alliance_select.callback(dm_pick)
    check("elegir alianza responde en DM (antes: timeout)", bool(dm_pick.response.edited))
    channel_embed, channel_view = dm_pick.response.edited[0]
    check(
        "embed 'Configure Channel for [TKA] TheKingsAssemble'",
        channel_embed.title.endswith("[TKA] TheKingsAssemble"),
        channel_embed.title,
    )
    channel_select = find_select(channel_view)
    labels = [o.label for o in channel_select.options] if channel_select else []
    check("selector de canales incluye #alliance-log", "#alliance-log" in labels, str(labels))

    channel_select._values = [str(ALLIANCE_LOG_ID)]
    dm_chan = FakeInteraction(829335153574019072, guild=None)
    dm_chan.data = {"values": [str(ALLIANCE_LOG_ID)]}
    await channel_select.callback(dm_chan)
    check("elegir canal responde con éxito", bool(dm_chan.response.edited))
    row = cog.conn.execute(
        "SELECT alliance_id, channel_id FROM giftcode_channel WHERE alliance_id = 1"
    ).fetchone()
    check("giftcode_channel guarda (1, #alliance-log)", row == (1, ALLIANCE_LOG_ID), str(row))

    # 5. Sin lecturas directas de .guild.text_channels en este archivo.
    src = open(os.path.expanduser("~/workspace/tka-oracle-build/cogs/gift_channels.py")).read()
    check(
        "sin '.guild.text_channels' directo en gift_channels.py",
        ".guild.text_channels" not in src,
    )

    print()
    if FAILURES:
        print(f"FAILED: {len(FAILURES)} checks: {FAILURES}")
        sys.exit(1)
    print("ALL CHECKS PASSED")


asyncio.run(main())
