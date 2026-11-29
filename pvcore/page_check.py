"""Il codice a barre compare nella pagina? Con quale forza?

Il controllo di lib/services/online_price_service.dart (_verifyPage) era
`body.contains(codice)`. Qui lo si rende più rigoroso:
  - confini di cifra (un numero più lungo che contiene il codice NON conta)
  - dati strutturati (JSON-LD, microdata, meta) = prova forte
  - JSON incorporato (es. __NEXT_DATA__) = prova media
  - testo semplice = prova debole
  - pagina-elenco (più prodotti) segnalata: il codice potrebbe essere di un altro articolo
"""
import json
import re
from dataclasses import dataclass
from enum import Enum

from bs4 import BeautifulSoup

from .gtin import boundary_regex, gtin_variants, normalize_gtin


class Verdict(str, Enum):
    CONFIRMED_STRUCTURED = "confirmed_structured"
    CONFIRMED_JSON = "confirmed_embedded_json"
    CONFIRMED_TEXT = "confirmed_text"
    ABSENT = "absent"
    UNREADABLE = "unreadable"
    BLOCKED = "blocked"


CONFIRMED = {Verdict.CONFIRMED_STRUCTURED, Verdict.CONFIRMED_JSON, Verdict.CONFIRMED_TEXT}


@dataclass
class PageResult:
    verdict: Verdict
    matched_name: str | None = None
    product_count: int = 0       # prodotti dichiarati nei dati strutturati della pagina
    is_listing: bool = False     # più prodotti: l'identità della pagina non è scontata
    crowded: bool = False        # cita molti altri codici (prodotti correlati): il titolo deve confermare il prodotto
    detail: str = ""

    @property
    def confirmed(self) -> bool:
        return self.verdict in CONFIRMED


_GTIN_KEYS = ("gtin", "gtin8", "gtin12", "gtin13", "gtin14")
_BLOCK_MARKERS = ("cf-chl", "just a moment", "attention required", "captcha",
                  "access denied", "px-captcha", "are you a robot", "verifica che sei umano")
_PRODUCT_TYPES = {"product", "productgroup", "individualproduct", "productmodel"}


def _types(node) -> set:
    t = node.get("@type")
    if isinstance(t, str):
        t = [t]
    return {str(x).split("/")[-1].lower() for x in (t or [])}


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _jsonld_nodes(soup):
    for s in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = (s.string or s.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        yield from _walk(data)


_NUM_RE = re.compile(r"(?<!\d)\d{8,14}(?!\d)")


def distinct_valid_gtins(text: str) -> int:
    """Quanti codici a barre diversi (con cifra di controllo valida) compaiono nel testo.
    Se sono tanti, la pagina è un elenco o ha un carosello di prodotti correlati."""
    return len({normalize_gtin(m) for m in _NUM_RE.findall(text)} - {None})


LISTING_THRESHOLD = 3


_ECHO_CTX = re.compile(r"(?:query|search|searchterm|term|keywords?|text|ricerca|cerca|q|s)[\"']?\s*[:=]\s*[\"']?$", re.I)
_ECHO_TEXT = re.compile(
    r"(?:risultat[oi]\s+(?:della\s+ricerca\s+)?(?:per|di)|ricerca\s+(?:per|di)|hai\s+cercato|cercato\s+per|cerca(?:to)?\s*:|"
    r"nessun\s+risultat[oi]\s+(?:trovat[oi]\s+)?per|search\s+results?\s+for|results?\s+for|no\s+results?\s+for)"
    r"[\s:]*(?:[\"'«“]|&laquo;|&quot;|&ldquo;)?\s*$", re.I)
_TOKEN_BREAK = " \t\n\r\"'<>(),;"


def _is_echo(s: str, i: int, j: int) -> bool:
    """Il codice compare perché la RICERCA lo ripete (eco della nostra domanda), non perché è il prodotto?
    - dentro un indirizzo, dopo un '?'  (…/?s=CODICE, …?q=CODICE, anche codificato %3F)
    - come valore di un campo di ricerca nei dati della pagina ("query":"CODICE", search=CODICE)
    Un codice nel PERCORSO di un indirizzo (…/p/nome/CODICE.html) non è un'eco: è l'identificativo del prodotto."""
    a = i
    while a > 0 and s[a - 1] not in _TOKEN_BREAK:
        a -= 1
    before = s[a:i].lower()
    if "?" in before or "%3f" in before:
        return True
    return bool(_ECHO_CTX.search(s[max(0, i - 40):i])) or bool(_ECHO_TEXT.search(s[max(0, i - 70):i]))


def real_match(rx, s: str) -> bool:
    return any(not _is_echo(s, m.start(), m.end()) for m in rx.finditer(s))


def looks_blocked(html: str, status: int) -> bool:
    low = (html or "")[:20000].lower()
    if status in (401, 403, 429, 503):
        return True
    return any(m in low for m in _BLOCK_MARKERS) and len(low) < 15000


def check_page(html, gtin: str, status: int = 200) -> PageResult:
    """Verifica che [gtin] compaia nella pagina. Non lancia mai."""
    variants = gtin_variants(gtin)
    rx = boundary_regex(variants)
    if html is None or status is None:
        return PageResult(Verdict.UNREADABLE, detail="nessuna risposta")
    if looks_blocked(html, status):
        return PageResult(Verdict.BLOCKED, detail=f"HTTP {status} o pagina di verifica")
    if status != 200:
        return PageResult(Verdict.UNREADABLE, detail=f"HTTP {status}")

    soup = BeautifulSoup(html, "html.parser")

    # 1) dati strutturati
    products = [n for n in _jsonld_nodes(soup) if _types(n) & _PRODUCT_TYPES]
    count = len(products)
    for n in products:
        for k in _GTIN_KEYS:
            v = n.get(k)
            if v is not None and re.sub(r"\D", "", str(v)) in variants:
                return PageResult(Verdict.CONFIRMED_STRUCTURED, matched_name=n.get("name"),
                                  product_count=count, is_listing=count > 1,
                                  detail=f"JSON-LD {k}")
    for el in soup.find_all(attrs={"itemprop": re.compile(r"^gtin(8|12|13|14)?$", re.I)}):
        v = el.get("content") or el.get_text(strip=True)
        if re.sub(r"\D", "", v or "") in variants:
            return PageResult(Verdict.CONFIRMED_STRUCTURED, product_count=count,
                              is_listing=count > 1, detail="microdata")
    for m in soup.find_all("meta"):
        key = (m.get("property") or m.get("name") or "").lower()
        if key in ("product:ean", "product:gtin", "og:upc", "og:ean", "gtin", "gtin13", "ean"):
            if re.sub(r"\D", "", m.get("content") or "") in variants:
                return PageResult(Verdict.CONFIRMED_STRUCTURED, product_count=count,
                                  is_listing=count > 1, detail=f"meta {key}")

    # 2) JSON incorporato negli script (non JSON-LD)
    for s in soup.find_all("script"):
        if re.search(r"ld\+json", s.get("type") or "", re.I):
            continue
        body = s.string or s.get_text() or ""
        if body and real_match(rx, body):
            return PageResult(Verdict.CONFIRMED_JSON, product_count=count,
                                  is_listing=count > 1 or (distinct_valid_gtins(body) >= LISTING_THRESHOLD and count == 0),
                              crowded=distinct_valid_gtins(body) >= LISTING_THRESHOLD,
                              detail="script/JSON incorporato")

    # 3) testo e attributi, senza script e stili
    for t in soup(["script", "style", "title", "textarea"]):
        t.decompose()
    for t in soup.find_all("input"):
        if (t.get("type") or "text").lower() in ("search", "text"):
            t.decompose()                       # la casella di ricerca ripete ciò che abbiamo cercato
    flat = str(soup)
    if real_match(rx, flat):
        return PageResult(Verdict.CONFIRMED_TEXT, product_count=count,
                          is_listing=count > 1 or (distinct_valid_gtins(flat) >= LISTING_THRESHOLD and count == 0),
                          crowded=distinct_valid_gtins(flat) >= LISTING_THRESHOLD,
                          detail="testo o attributo della pagina")
    return PageResult(Verdict.ABSENT, product_count=count)


# ---- estrazione di codici "con chiave" (per misurare se le schede prodotto espongono un GTIN) -----
_KEYED_JSON = re.compile(r'"(?:ean|ean13|ean_code|gtin\d{0,2}|barcode|upc)"\s*:\s*"?(\d{8,14})(?!\d)', re.I)
_KEYED_TEXT = re.compile(r"(?:\bEAN\b|\bGTIN\b|codice\s+a\s+barre|\bbarcode\b)[^0-9]{0,25}(\d{8,14})(?!\d)", re.I)
_KEYED_ATTR = re.compile(r'data-(?:ean|gtin|barcode)[\w-]*="(\d{8,14})"', re.I)


def find_gtins(html) -> dict:
    """Codici GTIN validi dichiarati nella pagina, con dove sono: {gtin: 'structured'|'json'|'text'}.
    Conta solo numeri accompagnati da una chiave (gtin, ean, barcode...): un numero qualsiasi
    che per caso passa la cifra di controllo non vale."""
    out = {}
    if not html:
        return out
    soup = BeautifulSoup(html, "html.parser")
    for n in _jsonld_nodes(soup):
        for k in _GTIN_KEYS:
            v = n.get(k)
            g = normalize_gtin(str(v)) if v is not None else None
            if g:
                out.setdefault(g, "structured")
    for el in soup.find_all(attrs={"itemprop": re.compile(r"^gtin(8|12|13|14)?$", re.I)}):
        g = normalize_gtin(el.get("content") or el.get_text(strip=True))
        if g:
            out.setdefault(g, "structured")
    for m in soup.find_all("meta"):
        key = (m.get("property") or m.get("name") or "").lower()
        if key in ("product:ean", "product:gtin", "og:upc", "og:ean", "gtin", "gtin13", "ean"):
            g = normalize_gtin(m.get("content") or "")
            if g:
                out.setdefault(g, "structured")
    for sc in soup.find_all("script"):
        if re.search(r"ld\+json", sc.get("type") or "", re.I):
            continue
        for mm in _KEYED_JSON.finditer(sc.string or sc.get_text() or ""):
            g = normalize_gtin(mm.group(1))
            if g:
                out.setdefault(g, "json")
    for mm in _KEYED_ATTR.finditer(html):
        g = normalize_gtin(mm.group(1))
        if g:
            out.setdefault(g, "json")
    for t in soup(["script", "style"]):
        t.decompose()
    for mm in _KEYED_TEXT.finditer(soup.get_text(" ", strip=True)):
        g = normalize_gtin(mm.group(1))
        if g:
            out.setdefault(g, "text")
    return out


def find_prices(html) -> list:
    """Prezzi dichiarati nei dati strutturati (JSON-LD offers, microdata, meta). Lista di (importo, valuta)."""
    out = []
    if not html:
        return out
    soup = BeautifulSoup(html, "html.parser")

    def num(v):
        try:
            x = float(str(v).replace(",", "."))
            return x if 0 < x < 10000 else None
        except ValueError:
            return None

    for n in _jsonld_nodes(soup):
        for k in ("price", "lowPrice"):
            if k in n and num(n[k]) is not None:
                out.append((num(n[k]), n.get("priceCurrency") or "?"))
    for el in soup.find_all(attrs={"itemprop": "price"}):
        v = num(el.get("content") or el.get_text(strip=True))
        if v is not None:
            out.append((v, "?"))
    for m in soup.find_all("meta"):
        if (m.get("property") or m.get("name") or "").lower() in ("product:price:amount", "og:price:amount"):
            v = num(m.get("content"))
            if v is not None:
                out.append((v, "?"))
    return list(dict.fromkeys(out))
