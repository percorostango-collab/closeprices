"""Ricerca web / lettura / LLM da fonti gratuite e intercambiabili, e protezioni (indirizzi interni, chiavi)."""
import json

import pytest
from fake_backends import FakeBackends
from fake_web import FakeWeb
from helpers import G
from probe.probe import Fetcher, Robots
from scenarios import LAT, LON, env
from server import discovery, offers, webtools
from server.config import Settings
from server.db import connect
from server.diag import diagnose_web
from server.webtools import WebTools, is_public_url

P = {"brand": "Uliveto", "name": "Acqua Minerale Naturale", "quantity": "1,5 L"}
LD = ('<script type="application/ld+json">{"@type":"Product","name":"Acqua Uliveto 1,5 L","gtin13":"%s",'
      '"offers":{"@type":"Offer","price":"0.89","priceCurrency":"EUR"}}</script><h1>Acqua Uliveto 1,5 L</h1>' % G)


@pytest.fixture
def bk(monkeypatch):
    b = FakeBackends()
    monkeypatch.setitem(webtools.BASES, "serper", b.base + "/serper")
    monkeypatch.setitem(webtools.BASES, "tavily", b.base + "/tavily")
    monkeypatch.setitem(webtools.BASES, "jina_search", b.base + "/jina-search")
    monkeypatch.setitem(webtools.BASES, "jina_reader", b.base + "/reader")
    monkeypatch.setitem(webtools.BASES, "brave", b.base + "/brave")
    b.listing = [("https://shop.example/p/acqua-uliveto", "Acqua Uliveto"), ("https://altro.example/x", "Altro")]
    yield b
    b.close()


def S(bk, **kw):
    kw.setdefault("search_backend", "")                  # automatico, salvo scelta esplicita
    return Settings(serpapi_base=bk.base + "/serpapi", request_interval_s=0, **kw)


# ------------------------------------------------------------------ scelta del servizio
def test_backend_is_chosen_by_available_key_in_a_fixed_order():
    assert Settings().search_backend_name == "" and not Settings().discovery_enabled          # nei test: spenta da PV_SEARCH_BACKEND=off
    assert Settings(search_backend="").search_backend_name == "duckduckgo"                    # senza chiavi: ripiego gratuito
    assert Settings(serpapi_key="a", search_backend="").search_backend_name == "duckduckgo"   # SerpApi MAI in automatico
    assert Settings(serpapi_key="a", brave_key="b", search_backend="").search_backend_name == "brave"
    assert Settings(serpapi_key="a", brave_key="b", jina_key="j", search_backend="").search_backend_name == "jina"
    assert Settings(serpapi_key="a", serper_key="s", jina_key="j", search_backend="").search_backend_name == "serper"
    assert Settings(serpapi_key="a", tavily_key="t", serper_key="s", search_backend="").search_backend_name == "tavily"
    assert Settings(tavily_key="t", omni_url="http://x", omni_key="k", search_backend="").search_backend_name == "omniroute"


def test_explicit_backend_wins_but_needs_its_key():
    assert Settings(serpapi_key="a", tavily_key="t", search_backend="serpapi").search_backend_name == "serpapi"   # solo se lo scegli tu
    assert Settings(serpapi_key="a", search_backend="tavily").search_backend_name == ""                           # scelto ma senza chiave
    assert Settings(tavily_key="t", search_backend="off").search_backend_name == ""                                # spento
    assert Settings(search_backend="duckduckgo").search_backend_name == "duckduckgo"


# ------------------------------------------------------------------ una prova per ogni servizio: forma della richiesta e lettura
@pytest.mark.parametrize("name,kw,check", [
    ("serpapi", dict(serpapi_key="K-SERP"), lambda c: c["kind"] == "serpapi" and c["query"]["engine"] == ["google"] and c["query"]["api_key"] == ["K-SERP"] and c["query"]["gl"] == ["it"]),
    ("serper", dict(serper_key="K-SERPER"), lambda c: c["x_api_key"] == "K-SERPER" and c["body"]["q"] and c["body"]["gl"] == "it"),
    ("tavily", dict(tavily_key="K-TAV"), lambda c: c["auth"] == "Bearer K-TAV" and c["body"]["query"] and c["body"]["max_results"] == 8),
    ("jina", dict(jina_key="K-JINA"), lambda c: c["auth"] == "Bearer K-JINA" and c["accept"] == "application/json" and c["query"]["q"]),
    ("brave", dict(brave_key="K-BRAVE"), lambda c: c["x_token"] == "K-BRAVE" and c["query"]["country"] == ["IT"]),
])
def test_each_search_backend_sends_the_right_request_and_parses_the_answer(bk, name, kw, check):
    t = WebTools(S(bk, search_backend=name, **kw))
    assert t.backend == name
    res, err = t.search("De Cecco mezzi rigatoni", 8)
    assert err is None and [r["url"] for r in res] == ["https://shop.example/p/acqua-uliveto", "https://altro.example/x"]
    assert res[0]["title"] == "Acqua Uliveto" and check(bk.calls[-1])


@pytest.mark.parametrize("name,kw,kind", [("serpapi", dict(serpapi_key="CHIAVE-SEGRETA-1"), "serpapi"),
                                           ("serper", dict(serper_key="CHIAVE-SEGRETA-1"), "serper"),
                                           ("tavily", dict(tavily_key="CHIAVE-SEGRETA-1"), "tavily"),
                                           ("jina", dict(jina_key="CHIAVE-SEGRETA-1"), "jina-search"),
                                           ("brave", dict(brave_key="CHIAVE-SEGRETA-1"), "brave")])
def test_errors_never_contain_the_key_even_if_the_server_echoes_it(bk, name, kw, kind):
    bk.fail[kind] = (401, "Invalid key CHIAVE-SEGRETA-1 for api_key=CHIAVE-SEGRETA-1")
    res, err = WebTools(S(bk, search_backend=name, **kw)).search("x")
    assert res == [] and "401" in err and "CHIAVE-SEGRETA-1" not in err


def test_search_with_no_service_configured_says_so():
    assert WebTools(Settings()).search("x") == ([], "nessun servizio di ricerca configurato")


# ------------------------------------------------------------------ lettura di pagine
def test_reader_fallback_returns_markdown_and_can_be_disabled(bk):
    bk.reader_pages = {"https://shop.example/p/x": "Title: Acqua Uliveto 1,5 L\n\nMarkdown Content:\nEAN 8008490000021\nPrezzo 0,89 €"}
    t = WebTools(S(bk, serpapi_key="K"))
    txt, err = t.fetch_text("https://shop.example/p/x")
    assert err is None and "EAN" in txt
    assert t.fetch_text("https://shop.example/p/y")[0] is None and "HTTP 404" in t.fetch_text("https://shop.example/p/y")[1]
    off = WebTools(S(bk, serpapi_key="K", fetch_fallback=False))
    assert off.fetch_text("https://shop.example/p/x") == (None, "lettura esterna disattivata")


def test_reader_sends_the_key_only_when_there_is_one(bk):
    bk.reader_pages = {"https://a.example/": "ciao"}
    WebTools(S(bk, serpapi_key="K")).fetch_text("https://a.example/")
    assert bk.calls[-1]["auth"] is None
    WebTools(S(bk, serpapi_key="K", jina_key="JK")).fetch_text("https://a.example/")
    assert bk.calls[-1]["auth"] == "Bearer JK"


# ------------------------------------------------------------------ LLM compatibile con OpenAI
def test_openai_compatible_chat_json(bk):
    bk.llm_answer = {"stesso_prodotto": "si", "prezzo_eur": 1.2, "frase_prezzo": "1,20 €"}
    t = WebTools(S(bk, llm_url=bk.base + "/llm", llm_key="LK", llm_model="llama-x"))
    assert t.llm_enabled
    ans, err = t.chat_json("sys", "user")
    assert err is None and ans["prezzo_eur"] == 1.2
    c = bk.calls[-1]
    assert c["path"] == "/llm/chat/completions" and c["auth"] == "Bearer LK" and c["body"]["model"] == "llama-x" and c["body"]["temperature"] == 0


def test_chat_without_configuration_is_off_not_an_error_for_the_rest():
    t = WebTools(Settings(serpapi_key="K"))
    assert not t.llm_enabled and t.chat_json("a", "b") == (None, "LLM non configurato")


# ------------------------------------------------------------------ indirizzi interni: mai
@pytest.mark.parametrize("url,ok", [
    ("http://93.184.216.34/p/1", True), ("https://1.1.1.1/", True),
    ("http://127.0.0.1/", False), ("http://10.0.0.5/admin", False), ("http://192.168.1.1/", False),
    ("http://169.254.169.254/latest/meta-data/", False), ("http://[::1]/", False), ("http://localhost/", False),
    ("ftp://1.1.1.1/", False), ("file:///etc/passwd", False), ("http://1.1.1.1:8080/", False), ("not a url", False)])
def test_only_public_web_addresses_are_ever_fetched(url, ok):
    assert is_public_url(url) is ok


def test_private_candidates_are_skipped_without_any_request():
    w = FakeWeb(pages={"/a": (200, f"<html><body>{LD}</body></html>")})
    w.listing = [("/a", "Acqua Uliveto")]
    try:
        s = Settings(omni_url=w.omni_base, omni_key="OMNI-CHIAVE-SEGRETA-777", llm_model="auto", search_backend="")       # allow_private_urls = False
        f = Fetcher(min_interval=0, ua="T")
        res = discovery.discover(G, P, s, f, Robots(f), WebTools(s))
        assert res["evidence"] == [] and w.calls["pages"] == []
    finally:
        w.close()


# ------------------------------------------------------------------ scoperta completa con un servizio a scelta
def test_discovery_with_serpapi_uses_one_query_and_the_free_reader_for_blocked_pages(bk, monkeypatch):
    from urllib.parse import urlparse
    monkeypatch.setattr(discovery, "label_for", lambda url: urlparse(url).path.strip("/") or "root")     # un'etichetta per pagina
    w = FakeWeb(pages={"/a": (200, f"<html><body>{LD}</body></html>"), "/blocked": (403, "no")})
    try:
        bk.listing = [(w.base + "/a", "Acqua Uliveto"), (w.base + "/blocked", "Acqua Uliveto")]
        bk.reader_pages = {w.base + "/blocked": f"Title: Acqua Uliveto 1,5 L\n\nMarkdown Content:\nEAN {G}\nPrezzo 1,05 €"}
        s = S(bk, serpapi_key="K", search_backend="serpapi", allow_private_urls=True)
        f = Fetcher(min_interval=0, ua="T")
        res = discovery.discover(G, P, s, f, Robots(f), WebTools(s))
        assert [c["kind"] for c in bk.calls if c["kind"] == "serpapi"] == ["serpapi"]                # UNA sola ricerca
        assert res["stats"]["queries"] == 1 and G in bk.calls[0]["query"]["q"][0] and "Uliveto" in bk.calls[0]["query"]["q"][0]
        ev = {e["url"].rsplit("/", 1)[-1]: e for e in res["evidence"]}
        assert ev["a"]["level"] == 1 and ev["a"]["price"] == 0.89 and ev["a"]["via"] == "diretto"
        assert ev["blocked"]["level"] == 2 and ev["blocked"]["via"] == "omniroute"                    # letta dal lettore gratuito
    finally:
        w.close()


def test_discovery_with_a_non_metered_service_makes_two_queries(bk):
    s = S(bk, tavily_key="T")
    f = Fetcher(min_interval=0, ua="T")
    discovery.discover(G, P, s, f, Robots(f), WebTools(s))
    assert [c["kind"] for c in bk.calls if c["kind"] == "tavily"] == ["tavily", "tavily"]


def test_serpapi_discovery_shares_the_monthly_quota_with_prices(tmp_path):
    w = FakeWeb(pages={})
    try:
        s = Settings(db_path=str(tmp_path / "q.db"), serpapi_key="K", allow_private_urls=True, request_interval_s=0)
        conn = connect(s.db_path)
        assert offers.usage(conn) == 0
        # la scoperta registra le sue ricerche nello stesso contatore di Google Shopping
        offers.add_usage(conn, 1)
        conn.commit()
        assert offers.usage(conn) == 1
    finally:
        w.close()


@pytest.mark.usefixtures("db_mode")
def test_scan_stops_the_open_search_when_the_shared_quota_is_gone(bk):
    with env(shopping={}, discovery_via_serpapi=True) as (c, ctx):
        s = ctx["settings"]
        s.serpapi_base, s.shopping_monthly_limit = bk.base + "/serpapi", 1
        conn = connect(s.db_path, s)
        offers.add_usage(conn, 1)
        conn.commit()
        r = c.get("/v1/scan", params={"code": G, "lat": LAT, "lon": LON}).json()
        assert r["discovery"]["state"] == "quota_esaurita" and "DISCOVERY_QUOTA" in {x["code"] for x in r["limits"]}
        assert [x for x in bk.calls if x["kind"] == "serpapi"] == []


# ------------------------------------------------------------------ prova dal vivo
def test_live_selftest_reports_outcomes_without_keys_or_contents(bk):
    bk.reader_pages = {"https://example.com": "Title: Example"}
    bk.llm_answer = {"ok": True}
    s = S(bk, tavily_key="KEY-TAV-1", llm_url=bk.base + "/llm", llm_key="KEY-LLM-1", llm_model="m")
    out = diagnose_web(s)
    assert out["servizio_di_ricerca"] == "tavily" and out["ricerca"]["risultati"] == 2 and out["ricerca"]["domini"] == ["altro.example", "shop.example"]
    assert out["lettura_pagina"]["testo_letto"] is True and out["llm"]["json_valido"] is True
    assert "KEY-TAV-1" not in json.dumps(out) and "KEY-LLM-1" not in json.dumps(out)
    assert diagnose_web(Settings())["servizio_di_ricerca"] is None


@pytest.mark.usefixtures("db_mode")
def test_with_only_the_serpapi_key_the_web_search_starts_by_itself_and_shares_the_quota():
    from helpers import shop_item
    with env(shopping={G: [shop_item("Conad", 0.89)]}, discovery_via_serpapi=True) as (c, ctx):
        r = c.get("/v1/scan", params={"code": G, "lat": LAT, "lon": LON}).json()
        assert r["discovery"]["state"] == "completata"                        # la ricerca web è partita senza altre chiavi
        assert r["online_offers_state"]["searches_used_month"] == 2          # 1 ricerca prezzi + 1 ricerca web: stesso contatore
        assert len(ctx["shopping"]) == 2 and ctx["shopping"][1]["q"].startswith(G)
        n = len(ctx["shopping"])
        c.get("/v1/scan", params={"code": G, "lat": LAT, "lon": LON})
        assert len(ctx["shopping"]) == n                                       # tutto in cache: nessuna ricerca in più


# ------------------------------------------------------------------ ricerca mirata sulle catene vicine
def _discover_with(bk, domains, **kw):
    s = S(bk, **kw)
    f = Fetcher(min_interval=0, ua="T")
    return discovery.discover(G, P, s, f, Robots(f), WebTools(s), target_domains=domains)


def test_targeted_search_with_tavily_uses_include_domains_and_strips_www(bk):
    _discover_with(bk, ["www.spesaonline.conad.it", "todisacasa.it"], tavily_key="T")
    calls = [c for c in bk.calls if c["kind"] == "tavily"]
    assert len(calls) == 4                                                  # 2 generali + 2 mirate
    assert [c["body"].get("include_domains") for c in calls] == [None, None, ["spesaonline.conad.it"], ["todisacasa.it"]]


def test_targeted_search_with_serper_uses_the_site_operator(bk):
    _discover_with(bk, ["spesaonline.conad.it"], serper_key="S")
    qs = [c["body"]["q"] for c in bk.calls if c["kind"] == "serper"]
    assert qs[-1].startswith("site:spesaonline.conad.it ") and G in qs[-1] and not any(q.startswith("site:") for q in qs[:-1])


def test_targeted_search_is_skipped_for_a_metered_backend(bk):
    res = _discover_with(bk, ["spesaonline.conad.it", "todisacasa.it"], serpapi_key="K", search_backend="serpapi")
    assert [c["kind"] for c in bk.calls] == ["serpapi"] and res["stats"]["queries"] == 1


def test_targeted_search_is_capped(bk):
    _discover_with(bk, [f"sito{i}.example" for i in range(10)], tavily_key="T", discovery_targeted_chains=2)
    assert len([c for c in bk.calls if c["kind"] == "tavily"]) == 4         # 2 generali + 2 mirate, non 10


@pytest.mark.usefixtures("db_mode")
def test_scan_targets_the_chains_that_have_stores_nearby_and_no_proof_yet(bk):
    from server.catalogs import chain_hosts
    with env(settings_extra=dict(tavily_key="T"), with_profile=False) as (c, ctx):
        r = c.get("/v1/scan", params={"code": G, "lat": LAT, "lon": LON}).json()
        assert r["discovery"]["state"] == "completata"
        asked = [x["body"].get("include_domains") for x in bk.calls if x["kind"] == "tavily"][2:]
        expected = [[chain_hosts(ch)[0].removeprefix("www.")] for ch in ("Conad", "Lidl", "Eurospin")]
        assert asked == expected and expected[0] == ["spesaonline.conad.it"]


# ------------------------------------------------------------------ ricerca gratuita senza chiave (DuckDuckGo) e SerpApi esaurita
DDG_HTML = ('<html><body><div class="result results_links"><h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.spesasicura.com%2Fproduct%2Fde-cecco-26&amp;rut=abc">'
            'De Cecco Mezzi Rigatoni n.26 500 g</a></h2><a class="result__snippet">Pasta di semola</a></div>'
            '<div class="result"><h2><a class="result__a" href="https://www.carrefour.it/p/de-cecco/8001250120267.html">Carrefour</a></h2></div>'
            '<div class="result"><h2><a class="result__a" href="//duckduckgo.com/y.js?ad=1">Annuncio</a></h2></div></body></html>')


class DdgServer:
    def __init__(self, status=200, body=DDG_HTML):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        outer = self
        self.status, self.body, self.calls = status, body, []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                outer.calls.append({"form": self.rfile.read(n).decode(), "ua": self.headers.get("User-Agent")})
                data = outer.body.encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/html/"

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def ddg(monkeypatch):
    d = DdgServer()
    monkeypatch.setitem(webtools.BASES, "duckduckgo", d.url)
    yield d
    d.close()


def test_duckduckgo_needs_no_key_and_unwraps_redirects_and_skips_ads(ddg):
    t = WebTools(Settings(search_backend="", contact="me@example.org"))
    assert t.backend == "duckduckgo" and t.metered is False
    res, err = t.search("De Cecco mezzi rigatoni", 8)
    assert err is None
    assert [r["url"] for r in res] == ["https://www.spesasicura.com/product/de-cecco-26", "https://www.carrefour.it/p/de-cecco/8001250120267.html"]
    assert res[0]["title"].startswith("De Cecco Mezzi") and res[0]["snippet"] == "Pasta di semola"
    assert "q=De+Cecco" in ddg.calls[0]["form"] and "kl=it-it" in ddg.calls[0]["form"] and "me@example.org" in ddg.calls[0]["ua"]


def test_duckduckgo_site_operator_for_targeted_search(ddg):
    WebTools(Settings(search_backend="")).search("8001250120267", 5, domains=["www.spesaonline.conad.it"])
    assert "site%3Aspesaonline.conad.it" in ddg.calls[0]["form"]


@pytest.mark.parametrize("status,body", [(202, "<html>ok</html>"), (403, "x"), (200, "<html>Unfortunately, bots use DuckDuckGo too: anomaly</html>")])
def test_duckduckgo_blocking_is_reported_with_what_to_do(ddg, status, body):
    ddg.status, ddg.body = status, body
    res, err = WebTools(Settings(search_backend="")).search("x")
    assert res == [] and "bloccato" in err and "Tavily" in err


def test_duckduckgo_unknown_page_and_no_results(ddg):
    ddg.body = "<html><body><p>altro</p></body></html>"
    assert WebTools(Settings(search_backend="")).search("x") == ([], "risposta di DuckDuckGo non riconosciuta")
    ddg.body = '<html><body><div class="no-results">No results.</div></body></html>'
    assert WebTools(Settings(search_backend="")).search("x") == ([], None)


def test_serpapi_exhaustion_is_remembered_and_stops_all_further_calls(tmp_path, bk):
    from server import offers
    bk.fail["serpapi"] = (429, "Your account has run out of searches.")
    s = S(bk, serpapi_key="K", search_backend="serpapi")
    res, err = WebTools(s).search("x")
    assert res == [] and err == "quota SerpApi esaurita"
    conn = connect(str(tmp_path / "e.db"))
    assert offers.usage(conn) == 0 and offers.plan(conn, G, Settings(serpapi_key="K", shopping_monthly_limit=200))["action"] == "search"
    offers.mark_exhausted(conn, 200)                                    # ricordato per tutto il mese
    assert offers.usage(conn) == 200
    assert offers.plan(conn, G, Settings(serpapi_key="K", shopping_monthly_limit=200))["state"] == "quota_esaurita"
    offers.mark_exhausted(conn, 50)                                     # non abbassa mai il contatore
    assert offers.usage(conn) == 200


@pytest.mark.usefixtures("db_mode")
def test_scan_remembers_that_serpapi_is_exhausted_and_does_not_retry(bk):
    from helpers import shop_item
    with env(shopping={G: [shop_item("Conad", 0.89)]}, shopping_status=429, shopping_error="Your account has run out of searches.") as (c, ctx):
        r = c.get("/v1/scan", params={"code": G, "lat": LAT, "lon": LON}).json()
        assert r["online_offers_state"]["state"] == "quota_esaurita"
        n = len(ctx["shopping"])
        r2 = c.get("/v1/scan", params={"code": G, "lat": LAT, "lon": LON}).json()
        assert len(ctx["shopping"]) == n                                # niente nuovi tentativi: lo ricorda
        assert r2["online_offers_state"]["state"] == "quota_esaurita"
