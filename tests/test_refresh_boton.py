"""Botón Refrescar (23 dic 2026): arena/jugador/find/equipo repiten
con wait=60 y sin caché, solo quien pidió, con enfriamiento 90 s."""
import asyncio
import time
from types import SimpleNamespace

from cogs.tka_oracle import TkaOracle, _RefreshView


def _cog():
    cog = TkaOracle.__new__(TkaOracle)
    cog._refresh_last = {}
    cog._user_lang = {}
    cog._langs_loaded = True
    return cog


def test_view_boton_refrescar():
    cog = _cog()
    view = _RefreshView(cog, "arena", "343242492", 111, "es")
    assert view.command == "arena" and view.owner_id == 111
    assert view.children[0].label == "🔄 Refrescar"


def test_refresh_view_usa_dueno():
    cog = _cog()
    inter = SimpleNamespace(user=SimpleNamespace(id=222))
    view = cog._refresh_view(inter, "find", "WahNah")
    assert view.owner_id == 222 and view.command == "find"


def test_do_refresh_enfriamiento_y_wait():
    cog = _cog()
    calls = []

    async def fake_impl(interaction, jugador, refresh=False):
        calls.append((jugador, refresh))

    cog._arena_impl = fake_impl
    sent = []

    class Resp:
        def __init__(self):
            self.done = False

        async def defer(self, **kw):
            self.done = True

        async def send_message(self, content=None, ephemeral=False, **kw):
            sent.append((content, ephemeral))

    inter = SimpleNamespace(user=SimpleNamespace(id=111),
                            response=Resp(), message=None)
    view = _RefreshView(cog, "arena", "343242492", 111, "es")
    asyncio.run(cog._do_refresh(inter, view))
    assert calls == [("343242492", True)]
    assert view.children[0].disabled is True
    # Segundo intento inmediato: enfriamiento, no llama impl.
    inter2 = SimpleNamespace(user=SimpleNamespace(id=111),
                             response=Resp(), message=None)
    view2 = _RefreshView(cog, "arena", "343242492", 111, "es")
    asyncio.run(cog._do_refresh(inter2, view2))
    assert len(calls) == 1
    assert sent and sent[-1][1] is True and "Espera" in sent[-1][0]


def test_solo_dueno_puede_pulsar():
    cog = _cog()
    sent = []

    class Resp:
        async def send_message(self, content=None, ephemeral=False, **kw):
            sent.append((content, ephemeral))

    view = _RefreshView(cog, "jugador", "1", 111, "es")
    inter = SimpleNamespace(user=SimpleNamespace(id=999), response=Resp())
    asyncio.run(view._click(inter))
    assert sent and sent[0][1] is True
