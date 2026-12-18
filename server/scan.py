import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout

from pvcore.gtin import normalize_gtin

from . import catalogs, discovery, offers, products, stores
from .db import connect, now_iso
from .limits import LEVEL_LABELS, build_limits

SCHEMA = 1
MAX_OTHER_CHAINS = 8


def _catalog_item(e):
    return {"chain": e["chain"], "level": e["level"], "level_label": LEVEL_LABELS.get(e["level"], ""),
            "url": e["url"], "title": e["title"], "price": e["price"], "currency": e["currency"],
            "verified_at": e["verified_at"]}


def _offer_item(o):
    return {"store": o["store"], "title": o["title"], "price": o["price"], "currency": o["currency"], "url": o["url"],
            "match": o["match"], "source": o["source"]}


def _late_saver(settings, gtin):
    """Salva con una connessione PROPRIA l'esito di una catena che finisce dopo che la risposta è già partita."""
    def save(result):
        c = connect(settings.db_path, settings)
        try:
            catalogs.store_result(c, gtin, result)
        finally:
            c.close()
    return save


def run_scan(conn, raw_code, lat, lon, radius_km, settings, fetcher, robots) -> dict:
    gtin = normalize_gtin(raw_code)
    if gtin is None:
        raise ValueError("codice a barre non valido")
    radius_km = max(1.0, min(float(radius_km or settings.default_radius_km), settings.max_radius_km))
    product = products.lookup(conn, gtin, settings, fetcher)

    position_used = lat is not None and lon is not None
    near = stores.nearby(conn, lat, lon, radius_km) if position_used else []

    # Prezzi online: la cache si legge subito; se serve una ricerca parte in parallelo ai cataloghi (solo rete).
    op = offers.plan(conn, gtin, settings)
    pool, fut = None, None
    if op["action"] == "search":
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(offers.search, gtin, {k: product.get(k) for k in ("brand", "name", "quantity")}, settings, fetcher)

    # Scoperta aperta sul web (OmniRoute): in un thread, con la sua connessione; si aspetta solo un po'.
    t0, disc_thread, d_forced = time.time(), None, None
    if settings.discovery_enabled and settings.search_backend_name == "serpapi" \
            and offers.usage(conn) >= settings.shopping_monthly_limit:
        d_forced = "quota_esaurita"                       # stessa quota dei prezzi: non si sfora
    elif settings.discovery_enabled and discovery.should_run(conn, gtin, settings):
        discovery.mark_started(conn, gtin)
        # catene con negozi VICINI e nessuna prova: la ricerca mirata cerca direttamente sul loro sito
        have = {e["chain"] for e in catalogs.fresh_evidence(conn, gtin, settings.catalog_ttl_days) if e["level"] <= 2}
        targets, seen_chains = [], set()
        for st in near:
            c = st["chain"]
            if c and c not in seen_chains and c not in have:
                seen_chains.add(c)
                hosts = catalogs.chain_hosts(c)
                if hosts:
                    targets.append(hosts[0])
        disc_thread = threading.Thread(target=discovery.background, daemon=True, name="scoperta",
                                       args=(settings, gtin, {k: product.get(k) for k in ("brand", "name", "quantity")}, fetcher, robots,
                                             targets))
        disc_thread.start()

    # Verifica sui cataloghi: solo se mai fatta (o scaduta). Il resto è lettura dal database.
    state, summary = "completata", {"provate": 0, "confermate": 0, "somiglianze": 0, "incomplete": 0}
    profiles = catalogs.usable_profiles(conn)
    consultable = len({p["chain"] for p in profiles})
    pending = False
    if not profiles:
        state = "non_disponibile"
    elif catalogs.needs_index(conn, gtin, settings.catalog_ttl_days):
        if settings.index_budget_s <= 0:
            # modalità "solo coda": la scansione non interroga i cataloghi, li verifica la manutenzione
            state, pending = "parziale", True
            conn.execute("INSERT OR IGNORE INTO index_queue VALUES(?,?)", (gtin, now_iso()))
            conn.commit()
        else:
            summary = catalogs.index_gtin(conn, gtin, product, fetcher, robots, settings.index_budget_s,
                                          on_late=_late_saver(settings, gtin))
        if summary["incomplete"]:
            state, pending = "parziale", True
            conn.execute("INSERT OR IGNORE INTO index_queue VALUES(?,?)", (gtin, now_iso()))
            conn.commit()

    # Prezzi online: raccolta dell'esito
    o_state, o_list, o_hint, o_error = op["state"], op["offers"], op.get("name_hint"), None
    if fut is not None:
        try:
            res = fut.result(timeout=settings.offers_timeout_s)
            offers.save(conn, gtin, res)
            if res["state"] == "quota_esaurita":
                offers.mark_exhausted(conn, settings.shopping_monthly_limit)
            o_state, o_list, o_hint, o_error = res["state"], res["offers"], res["name_hint"], res["error"]
        except FutTimeout:
            o_state, o_error = "errore", "tempo scaduto"
        pool.shutdown(wait=False)
    if o_state in ("quota_esaurita", "errore") and not o_list and op["action"] != "search":
        o_list = op["offers"]

    if disc_thread is not None:
        disc_thread.join(timeout=max(0.0, settings.discovery_budget_s - (time.time() - t0)))
    d_state, d_cand, d_ver = "non_configurato", 0, 0
    if settings.discovery_enabled:
        row = discovery.run_state(conn, gtin)
        d_state = d_forced or (row["state"] if row else "non_avviata")
        d_cand, d_ver = (row["n_candidates"] or 0, row["n_verified"] or 0) if row else (0, 0)

    ev = catalogs.fresh_evidence(conn, gtin, settings.catalog_ttl_days)
    # Prezzi dalle PAGINE che il servizio ha letto: la fonte che non dipende da nessun servizio a pagamento.
    page_offers = [{"store": e["chain"], "title": e["title"] or e["chain"], "price": e["price"], "currency": e["currency"] or "EUR",
                    "url": e["url"], "match": "verificato" if e["level"] <= 2 else "nome", "source": "Pagina letta dal servizio"}
                   for e in ev if e["price"]]
    merged = {}
    for o in page_offers + list(o_list):             # a parità di negozio vince la pagina verificata, poi il prezzo più basso
        k = o["store"].lower()
        cur = merged.get(k)
        rank = lambda x: (0 if x["match"] == "verificato" else 1, x["price"])  # noqa: E731
        if cur is None or rank(o) < rank(cur):
            merged[k] = o
    o_list = sorted(merged.values(), key=lambda x: x["price"])
    certain = [e for e in ev if e["level"] <= 2]
    certain_chains = {e["chain"] for e in certain}
    name_matches = [e for e in ev if e["level"] == 5 and e["chain"] not in certain_chains]

    # Negozi: solo catene con una PROVA (livello 1-3). Le somiglianze non sbloccano i negozi.
    basis = {e["chain"]: e for e in certain}
    own = product.get("own_brand_chain")
    if own and own not in basis:
        basis[own] = {"chain": own, "level": 3, "url": None}
    with_info, without = [], []
    if position_used:
        per_chain = {}
        for s in near:
            c = s["chain"]
            if c in basis:
                if per_chain.get(c, 0) < 2:
                    per_chain[c] = per_chain.get(c, 0) + 1
                    b = basis[c]
                    with_info.append({"chain": c, "name": s["name"] or s["brand"], "distance_m": s["distance_m"],
                                      "address": s["address"], "opening_hours": s["opening_hours"],
                                      "lat": s["lat"], "lon": s["lon"],
                                      "basis": {"level": b["level"], "label": LEVEL_LABELS.get(b["level"], ""),
                                                "url": b.get("url"), "price": b.get("price"),
                                                "currency": b.get("currency")}})
        seen = set(basis)
        for s in near:
            c = s["chain"] or (s["name"] or s["brand"])
            if c in seen:
                continue
            seen.add(c)
            if len(without) < MAX_OTHER_CHAINS:
                without.append({"chain": s["chain"], "name": s["name"] or s["brand"], "distance_m": s["distance_m"],
                                "address": s["address"], "lat": s["lat"], "lon": s["lon"]})
    used = offers.usage(conn) if settings.serpapi_key else 0
    limits = build_limits(product_state=product["state"], has_catalogs=bool(certain),
                          indexing={"state": state, "chains_consultable": consultable},
                          stores_total=len(near), position_used=position_used,
                          source_error=product.get("source_error"), pending=pending,
                          chains_total=catalogs.catalog_count(),
                          offers_state=o_state, offers_error=o_error, offers_count=len(o_list), offers_from_pages=len(page_offers),
                          offers_by_name=sum(1 for o in o_list if o["match"] == "nome"),
                          offers_usage=used, offers_limit=settings.shopping_monthly_limit,
                          name_matches=len(name_matches), discovery_state=d_state)
    hint = o_hint if product["state"] != "riconosciuto" else None
    return {
        "schema": SCHEMA, "gtin": gtin, "radius_km": radius_km, "position_used": position_used,
        "product": {"state": product["state"], "name": product["name"], "brand": product["brand"],
                    "quantity": product["quantity"], "image_url": product["image_url"], "source": product["source"],
                    "own_brand_chain": own, "corrected_fields": product["corrected_fields"],
                    "name_hint": hint, "name_hint_source": "Google Shopping (non verificato)" if hint else None},
        "online_offers": [_offer_item(o) for o in o_list],
        "online_offers_state": {"state": o_state, "searches_used_month": used,
                                "monthly_limit": settings.shopping_monthly_limit, "error": o_error},
        "catalogs": [_catalog_item(e) for e in certain],
        "catalog_name_matches": [_catalog_item(e) for e in name_matches],
        "discovery": {"state": d_state, "candidates": d_cand, "verified": d_ver},
        "stores_with_product_in_catalog": with_info,
        "stores_without_information": without,
        "indexing": {"state": state, "chains_consultable": consultable, "chains_tried": summary["provate"],
                     "chains_confirmed": len(certain)},
        "limits": limits,
    }
