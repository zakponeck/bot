from cogs.tka_oracle import _StateMenuView, _svs_prep_seasons, render_svs_prep_card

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
