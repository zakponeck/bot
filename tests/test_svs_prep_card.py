import asyncio

from cogs.tka_oracle import (
    TkaOracle, _StateMenuView, _svs_prep_seasons, render_svs_prep_card)

def test_verified_prep_seed():
    seasons=_svs_prep_seasons(2087)
    assert [x["season"] for x in seasons]==[48,47,46,45]
    s=seasons[0]
    assert (s["left"],s["right"],s["right"]-s["left"])==(2273931940,4405178816,2131246876)
    assert [d["status"] for d in s["days"]]==["S2412 LED","S2412 LED","PARTIAL READ","NOT CAPTURED","LIVE"]

def test_prep_cards_render():
    for season in _svs_prep_seasons(2087):
        png=render_svs_prep_card(season)
        assert png and png.startswith(b"\x89PNG") and len(png)>50_000

def test_prep_view_selector_buttons():
    view=_StateMenuView(object(),{"kid":2087,"boards_cache":{}},"prep")
    labels=[getattr(x,"label",None) for x in view.children]
    placeholders=[getattr(x,"placeholder",None) for x in view.children]
    assert "Abrir temporada de preparación" in placeholders
    assert "Abrir S2087" in labels and "Abrir S2412" in labels


class _FakeResponse:
    def __init__(self):
        self.done = False
        self.defers = 0

    def is_done(self):
        return self.done

    async def defer(self, **_kw):
        # Discord: segundo defer() = InteractionResponded.
        assert not self.done, "doble defer: la tarjeta no cambia"
        self.done = True
        self.defers += 1

    async def send_message(self, *_a, **_kw):
        self.done = True


class _FakeInteraction:
    def __init__(self):
        self.response = _FakeResponse()
        self.edits = []

    async def edit_original_response(self, **kw):
        assert self.response.done
        self.edits.append(kw)


def _prep_cog(monkeypatch_state=True):
    cog = TkaOracle.__new__(TkaOracle)
    calls = []

    async def fake_get(path, params=None):
        calls.append(path)
        if path == "/states/2151":
            return 200, {"state": {"kid": 2151}}
        if path.endswith("/svs/history"):
            return 200, {}
        if path.endswith("/facilities"):
            return 200, {"facilities": []}
        return 200, {"rows": []}

    async def fake_show(interaction, view, page, **_kw):
        # Igual que el real tras la corrección: no re-difiere.
        if not interaction.response.is_done():
            await interaction.response.defer()
        await interaction.edit_original_response(
            content=f"State {view.ctx['kid']} {page}")

    cog._get = fake_get
    cog._estado_show = fake_show
    return cog, calls


def test_abrir_opponent_prep_cambia_tarjeta_sin_doble_defer():
    cog, calls = _prep_cog()
    view = _StateMenuView(cog, {"kid": 2087, "prep_season": 45,
                                "boards_cache": {}}, "prep")
    labels = [getattr(x, "label", None) for x in view.children]
    assert "Abrir S2151" in labels
    button = next(x for x in view.children
                  if getattr(x, "label", None) == "Abrir S2151")
    interaction = _FakeInteraction()
    asyncio.run(button.callback(interaction))
    assert interaction.response.defers == 1
    # Aviso visible inmediato y luego la tarjeta del otro estado.
    assert "Abriendo **S2151**" in interaction.edits[0]["content"]
    assert interaction.edits[-1]["content"] == "State 2151 overview"
    assert view.ctx["kid"] == 2151
    assert "/states/2151" in calls


def test_estado_show_no_redifiere_si_ya_respondio():
    cog = TkaOracle.__new__(TkaOracle)
    view = _StateMenuView(cog, {"kid": 2087, "prep_season": 45,
                                "boards_cache": {}}, "prep")
    interaction = _FakeInteraction()
    interaction.response.done = True  # como tras _estado_open_state
    asyncio.run(cog._estado_show(interaction, view, "prep"))
    assert interaction.response.defers == 0
    assert "Season 45" in interaction.edits[-1]["content"]
    assert interaction.edits[-1]["attachments"]


def test_abrir_home_prep_respuesta_visible():
    cog, _calls = _prep_cog()
    view = _StateMenuView(cog, {"kid": 2087, "prep_season": 48,
                                "state": {"kid": 2087},
                                "boards_cache": {}}, "prep")
    button = next(x for x in view.children
                  if getattr(x, "label", None) == "Abrir S2087")
    interaction = _FakeInteraction()
    asyncio.run(button.callback(interaction))
    assert interaction.response.defers == 1
    assert "Abriendo **S2087**" in interaction.edits[0]["content"]
    assert interaction.edits[-1]["content"] == "State 2087 overview"
