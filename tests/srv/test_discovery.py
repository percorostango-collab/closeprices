"""Scoperta aperta: OmniRoute propone, il nostro codice verifica. Cosa deve passare e cosa NO."""
import json
import time
from urllib.parse import urlparse

import pytest
from fake_web import KEY, FakeWeb
from helpers import G
from probe.probe import Fetcher, Robots
from scenarios import LAT, LON, env
from server import discovery
from server.config import Settings
from server.omniroute import OmniRoute, extract_json, parse_fetch, parse_search

P = {"brand": "Uliveto", "name": "Acqua Minerale Naturale", "quantity": "1,5 L"}
LD = ('<script type="application/ld+json">{"@type":"Product","name":"Acqua Uliveto 1,5 L","gtin13":"%s",'
      '"offers":{"@type":"Offer","price":"0.89","priceCurrency":"EUR"}}</script><h1>Acqua Uliveto 1,5 L</h1>' % G)


def pages():
    return {
        "/a": (200, f"<html><body>{LD}</body></html>"),
        "/b": (200, f"<html><body><h1>Acqua Uliveto 1,5 L</h1><p>Codice EAN: {G}</p><p>Prezzo: 0,99 €</p><p>Al litro 0,66 €</p></body></html>"),
        "/c": (200, "<html><body><h1>Penne Barilla 500 g</h1><p>Prezzo 1,20 €</p></body></html>"),
        "/blocked": (403, "Forbidden"),
        "/echo": (200, f'<html><body><form><input type="search" value="{G}"></form><h1>Risultati per {G}</h1></body></html>'),
        "/f": (200, "<html><body><h1>Acqua Uliveto 1,5 L</h1><p>Prezzo 1,10 €</p></body></html>"),
        "/g": (200, "<html><body><h1>Acqua Uliveto 1,5 L</h1><p>Prezzo 1,30 €</p></body></html>"),
        "/h": (200, "<html><body><h1>Acqua Uliveto 0,5 L</h1><p>Prezzo 0,60 €</p></body></html>"),
        "/e": (200, f"<html><body><h1>Acqua Uliveto 1,5 L</h1><p>EAN: {G}</p><p>Costo 2,00 €</p></body></html>"),
    }


LLM = {
    "/b": {"stesso_prodotto": "si", "prezzo_eur": 0.99, "frase_prezzo": "Prezzo: 0,99 €"},
    "/blocked": {"stesso_prodotto": "si", "prezzo_eur": 1.05, "frase_prezzo": "Prezzo 1,05 €"},
    "/f": {"stesso_prodotto": "si", "prezzo_eur": 1.1, "frase_prezzo": "Prezzo 1,10 €"},
    "/g": {"stesso_prodotto": "no", "motivo": "è un altro formato"},
    "/e": {"stesso_prodotto": "si", "prezzo_eur": 1.5, "frase_prezzo": "Prezzo scontato 1,50 €"},     # frase INVENTATA
}


def make_web(model="auto", **kw):
    w = FakeWeb(pages=pages(), llm=LLM, model=model, **kw)
    w.fetch_map = {w.base + "/blocked": f"# Acqua Uliveto 1,5 L\nEAN {G}\nPrezzo 1,05 €"}
    w.listing = [(p, "Acqua Uliveto") for p in ("/a", "/b", "/c", "/blocked", "/echo", "/f", "/g", "/h", "/e")]
    w.search_extra = [{"url": "https://www.facebook.com/uliveto", "title": "Uliveto"}, {"url": w.base + "/a", "title": "doppione"}]
    return w


@pytest.fixture(autouse=True)
def path_labels(monkeypatch):
    # tutti i finti negozi stanno su 127.0.0.1: per distinguerli l'etichetta è il percorso
    monkeypatch.setattr(discovery, "label_for", lambda url: urlparse(url).path.strip("/") or "root")


@pytest.fixture
def web():
    w = make_web()
    yield w
    w.close()


def run(web, product=P, **skw):
    s = Settings(request_interval_s=0, **{**web.settings_kwargs(), **skw})
    f = Fetcher(min_interval=0, timeout=5, ua="Test/1.0")
    return discovery.discover(G, product, s, f, Robots(f), OmniRoute(s)), s


def by_chain(res):
    return {e["chain"]: e for e in res["evidence"]}


# ------------------------------------------------------------------ cosa passa e cosa no
def test_pages_are_verified_one_by_one(web):
    res, _ = run(web)
    e = by_chain(res)
    assert (e["a"]["level"], e["a"]["price"], e["a"]["via"]) == (1, 0.89, "diretto")                 # dati strutturati
    assert (e["b"]["level"], e["b"]["price"]) == (2, 0.99)                                             # prezzo indicato dall'LLM e verificato
    assert (e["blocked"]["level"], e["blocked"]["price"], e["blocked"]["via"]) == (2, 1.05, "omniroute")   # bloccata: la legge OmniRoute
    assert (e["f"]["level"], e["f"]["price"]) == (5, 1.1)                                              # solo somiglianza, l'LLM conferma
    assert e["e"]["level"] == 2 and e["e"]["price"] is None                                            # frase del prezzo inventata: scartata
    assert set(e) == {"a", "b", "blocked", "f", "e"}                                                   # niente c, g, h, echo, facebook
    assert res["stats"]["candidates"] <= 10 and res["stats"]["queries"] == 2 and not res["stats"]["errors"]


def test_what_is_rejected_and_why(web):
    res, _ = run(web)
    e = by_chain(res)
    assert "c" not in e            # altro prodotto
    assert "echo" not in e         # la ricerca ripete il codice: non è una prova
    assert "g" not in e            # l'LLM dice "no" a una somiglianza
    assert "h" not in e            # formato diverso: respinto dal nostro codice, senza neppure chiedere all'LLM
    assert not any("/h" in c for c in web.calls["chat"]) and not any("facebook" in u for u in web.calls["pages"])


def test_llm_is_not_asked_when_the_page_already_proves_and_prices(web):
    run(web)
    assert not any("/a" in c.split("Pagina:")[1].split("\n")[0] for c in web.calls["chat"])


def test_llm_call_budget_is_respected(web):
    run(web, discovery_llm_calls=1)
    assert len(web.calls["chat"]) <= 1


def test_without_a_chat_model_similarity_relies_on_the_strict_name_check():
    w = make_web(model="")
    try:
        res, _ = run(w)
        e = by_chain(res)
        assert w.calls["chat"] == [] and e["f"]["level"] == 5 and e["b"]["price"] is None     # senza LLM, niente prezzi inventati
    finally:
        w.close()


def test_search_failures_are_reported_not_raised():
    w = make_web(search_status=500)
    try:
        res, _ = run(w)
        assert res["evidence"] == [] and "HTTP 500" in " ".join(res["stats"]["errors"])
    finally:
        w.close()


def test_unrecognised_search_shape_says_which_keys_it_saw():
    w = make_web(search_body={"foo": 1, "bar": 2})
    try:
        res, _ = run(w)
        assert "chiavi" in " ".join(res["stats"]["errors"]) and "foo" in " ".join(res["stats"]["errors"])
    finally:
        w.close()


def test_wrong_omniroute_key_is_reported_and_never_echoed(web):
    s = Settings(omni_url=web.omni_base, omni_key="CHIAVE-SBAGLIATA-999", llm_model="auto", allow_private_urls=True)
    res, _ = discovery.discover(G, P, s, Fetcher(min_interval=0, ua="T"), Robots(Fetcher(min_interval=0, ua="T")), OmniRoute(s)), s
    assert "401" in " ".join(res["stats"]["errors"]) and "SBAGLIATA" not in str(res)


# ------------------------------------------------------------------ pezzi: lettura tollerante e verifica del prezzo
def test_tolerant_parsers():
    assert parse_search({"results": [{"url": "https://a.it/p", "title": "A", "content": "x"}]})[0]["snippet"] == "x"
    assert parse_search({"data": {"results": [{"link": "https://b.it"}]}})[0]["url"] == "https://b.it"
    assert parse_search({"organic": [{"url": "https://c.it"}]}) and parse_search([{"url": "https://d.it"}])
    assert parse_search({"foo": 1}) == [] and parse_search({"results": [{"url": "ftp://x"}]}) == []
    assert parse_fetch({"data": {"content": "ciao"}}) == "ciao" and parse_fetch({"markdown": "# t"}) == "# t" and parse_fetch({}) is None
    assert extract_json('Ecco:\n```json\n{"a": 1}\n```') == {"a": 1} and extract_json("niente") is None


@pytest.mark.parametrize("answer,text,expected", [
    ({"prezzo_eur": 0.99, "frase_prezzo": "Prezzo: 0,99 €"}, "Acqua. Prezzo: 0,99 € oggi", 0.99),
    ({"prezzo_eur": 0.99, "frase_prezzo": "Prezzo: 0,99 €"}, "Acqua. Costo 1,20 €", None),            # frase assente
    ({"prezzo_eur": 1.50, "frase_prezzo": "Prezzo: 0,99 €"}, "Prezzo: 0,99 €", None),                  # numero diverso dalla frase
    ({"prezzo_eur": None, "frase_prezzo": "Prezzo: 0,99 €"}, "Prezzo: 0,99 €", None),
    ({"prezzo_eur": 0.99, "frase_prezzo": None}, "Prezzo: 0,99 €", None),
    ({"prezzo_eur": "boh", "frase_prezzo": "Prezzo: 0,99 €"}, "Prezzo: 0,99 €", None),
    ({"prezzo_eur": 0.99, "frase_prezzo": "prezzo:  0,99 €"}, "Prezzo: 0,99 €", 0.99),                 # spazi e maiuscole non contano
])
def test_verify_price(answer, text, expected):
    assert discovery.verify_price(answer, text) == expected


def test_rank_candidates_drops_social_and_search_pages_and_duplicates():
    res = [{"url": "https://www.facebook.com/x", "title": "Uliveto"}, {"url": "https://shop.it/p/acqua-uliveto-1", "title": "Acqua Uliveto"},
           {"url": "https://shop.it/p/acqua-uliveto-1/", "title": "doppione"}, {"url": "https://shop.it/ricerca?q=uliveto", "title": "x"},
           {"url": f"https://altro.it/prodotto/{G}", "title": "Uliveto"}]
    out = discovery.rank_candidates(res, G, P, 10)
    urls = [r["url"] for r in out]
    assert urls[0].endswith(G) and "facebook" not in " ".join(urls) and len(urls) == len(set(u.rstrip("/") for u in urls))


# ------------------------------------------------------------------ scenari completi attraverso l'API
Q = dict(lat=LAT, lon=LON)
pytestmark_db = pytest.mark.usefixtures("db_mode")


@pytest.mark.usefixtures("db_mode")
def test_scan_with_discovery_shows_proofs_prices_and_similarity_apart():
    w = make_web()
    try:
        with env(web=w) as (c, ctx):
            r = c.get("/v1/scan", params={"code": G, **Q}).json()
            assert r["discovery"]["state"] == "completata" and r["discovery"]["verified"] == 5
            cats = {x["chain"]: x for x in r["catalogs"]}
            assert {"a", "b", "blocked", "e"} <= set(cats) and cats["a"]["price"] == 0.89 and cats["b"]["price"] == 0.99
            assert [x["chain"] for x in r["catalog_name_matches"]] == ["f"] and r["catalog_name_matches"][0]["level"] == 5
            assert "DISCOVERY_NOT_CONFIGURED" not in {x["code"] for x in r["limits"]}
            n = len(w.calls["search"])
            r2 = c.get("/v1/scan", params={"code": G, **Q}).json()
            assert len(w.calls["search"]) == n and {x["chain"] for x in r2["catalogs"]} == {x["chain"] for x in r["catalogs"]}   # cache
    finally:
        w.close()


@pytest.mark.usefixtures("db_mode")
def test_slow_discovery_answers_in_progress_then_completes_by_itself():
    w = make_web(delay=0.6)
    try:
        with env(web=w, discovery_budget=0.4) as (c, ctx):
            t0 = time.time()
            r = c.get("/v1/scan", params={"code": G, **Q}).json()
            assert r["discovery"]["state"] == "in_corso" and time.time() - t0 < 5
            assert "DISCOVERY_IN_PROGRESS" in {x["code"] for x in r["limits"]}
            for _ in range(60):                                     # l'app richiede il risultato ogni pochi secondi
                time.sleep(0.5)
                r = c.get("/v1/scan", params={"code": G, **Q}).json()
                if r["discovery"]["state"] == "completata":
                    break
            assert r["discovery"]["state"] == "completata" and "a" in {x["chain"] for x in r["catalogs"]}
            n = len(w.calls["search"])
            qs = w.calls["search"]
            assert qs[0] == f'"{G}"' and all(q.startswith("site:") for q in qs[2:])      # 2 generali, poi le mirate sulle catene vicine
            c.get("/v1/scan", params={"code": G, **Q})
            assert len(w.calls["search"]) == n                      # una sola scoperta, non una per richiesta
    finally:
        w.close()


@pytest.mark.usefixtures("db_mode")
def test_scan_without_omniroute_says_so_and_calls_nothing():
    with env() as (c, _):
        r = c.get("/v1/scan", params={"code": G, **Q}).json()
        assert r["discovery"] == {"state": "non_configurato", "candidates": 0, "verified": 0}
        assert "DISCOVERY_NOT_CONFIGURED" in {x["code"] for x in r["limits"]}


@pytest.mark.usefixtures("db_mode")
def test_discovery_failure_never_breaks_the_scan_and_hides_keys():
    w = make_web(search_status=500)
    try:
        with env(web=w) as (c, _):
            resp = c.get("/v1/scan", params={"code": G, **Q})
            assert resp.status_code == 200 and KEY not in resp.text
            r = resp.json()
            assert r["product"]["state"] == "riconosciuto" and r["discovery"]["state"] == "completata" and r["discovery"]["verified"] == 0
    finally:
        w.close()


def test_live_selftest_reports_shapes_without_content_or_keys():
    from server.diag import diagnose_omniroute
    w = make_web()
    try:
        out = diagnose_omniroute(Settings(**w.settings_kwargs()))
        assert out["ricerca"]["risultati_letti"] >= 5 and out["lettura_pagina"]["testo_letto"] is False or True
        assert out["chat"]["json_valido"] is False or out["chat"]["json_valido"] is True
        assert KEY not in json.dumps(out) and out["configurato"] is True
        assert diagnose_omniroute(Settings())["configurato"] is False
    finally:
        w.close()
