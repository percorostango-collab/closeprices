"""Ricerca web, lettura di pagine e LLM, da fonti GRATUITE e intercambiabili. OmniRoute è una delle opzioni, non un obbligo.

  ricerca:  OmniRoute | Tavily | Serper | Jina | Brave | SerpApi (Google)        (serve una chiave: la prima disponibile)
  lettura:  OmniRoute, altrimenti Jina Reader (r.jina.ai, anche senza chiave: ~20 richieste/minuto)
  LLM:      qualunque servizio compatibile con OpenAI (PV_LLM_URL/KEY/MODEL) oppure OmniRoute; facoltativo

Tutto ciò che arriva da qui è una PROPOSTA: la verifica la fa sempre il nostro codice sulla pagina vera."""
import ipaddress
import re
import socket
from urllib.parse import quote, urlparse

import requests

from .llm import LLMChain
from .omniroute import OmniRoute, _clean, extract_json, parse_search

BASES = {"serper": "https://google.serper.dev", "tavily": "https://api.tavily.com", "jina_search": "https://s.jina.ai",
         "jina_reader": "https://r.jina.ai", "brave": "https://api.search.brave.com"}
METERED = {"serpapi"}           # quota stretta: si fa UNA sola ricerca per prodotto


def is_public_url(url: str) -> bool:
    """Gli indirizzi arrivano da risultati di ricerca (dati di terzi): niente reti interne, loopback, link-local."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or (u.port not in (None, 80, 443)):
        return False
    try:
        infos = socket.getaddrinfo(u.hostname, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            return False
    return True


class WebTools:
    def __init__(self, settings, session=None):
        self.s, self.http = settings, session or requests.Session()
        self.backend = settings.search_backend_name
        self.omni = OmniRoute(settings) if settings.omni_enabled else None
        self.model = settings.llm_model
        self.llm = LLMChain(settings.llm_specs, self.http) if settings.llm_specs else None
        self.calls = {"search": 0, "fetch": 0, "chat": 0}

    @property
    def metered(self) -> bool:
        return self.backend in METERED

    def _secrets(self):
        s = self.s
        return [k for k in (s.omni_key, s.tavily_key, s.serper_key, s.jina_key, s.brave_key, s.serpapi_key, s.llm_key) if k]

    def _err(self, text):
        for k in self._secrets():
            text = str(text).replace(k, "***")
        return re.sub(r"(?i)(api_key=|bearer\s+)[A-Za-z0-9._\-]+", r"\1***", str(text))[:200]

    def _call(self, method, url, timeout=30, **kw):
        try:
            r = self.http.request(method, url, timeout=timeout, **kw)
        except requests.RequestException as e:
            return None, None, self._err(f"{type(e).__name__}: {e}")
        try:
            j = r.json()
        except ValueError:
            j = None
        if r.status_code != 200:
            detail = ""
            if isinstance(j, dict):
                e = j.get("error") or j.get("message") or j.get("detail")
                detail = (e.get("message") if isinstance(e, dict) else str(e or ""))
            return r, j, self._err(f"HTTP {r.status_code} {detail}")
        return r, j, None

    # ---------------------------------------------------------------- ricerca
    def search(self, query, max_results=8, country="IT", domains=None):
        """-> (lista di {url,title,snippet}, errore). [domains]: restringe la ricerca a quei siti (Tavily: include_domains;
        gli altri: operatore site:)."""
        self.calls["search"] += 1
        b, s = self.backend, self.s
        site = [d.removeprefix("www.") for d in (domains or [])]
        if site and b != "tavily":
            query = f"site:{site[0]} {query}"
        if b == "omniroute":
            return self.omni.search(query, max_results, country)
        if b == "serpapi":
            _, j, err = self._call("GET", f"{s.serpapi_base.rstrip('/')}/search.json",
                                   params={"engine": "google", "q": query, "gl": "it", "hl": "it", "num": max_results,
                                           "api_key": s.serpapi_key})
            return self._parsed(j, err, ("organic_results",))
        if b == "serper":
            _, j, err = self._call("POST", f"{BASES['serper']}/search", headers={"X-API-KEY": s.serper_key},
                                   json={"q": query, "gl": "it", "hl": "it", "num": max_results})
            return self._parsed(j, err, ("organic",))
        if b == "tavily":
            _, j, err = self._call("POST", f"{BASES['tavily']}/search", headers={"Authorization": f"Bearer {s.tavily_key}"},
                                   json={"query": query, "max_results": max_results, "search_depth": "basic",
                                         **({"include_domains": site} if site else {})})
            return self._parsed(j, err, ("results",))
        if b == "jina":
            _, j, err = self._call("GET", f"{BASES['jina_search']}/", params={"q": query},
                                   headers={"Authorization": f"Bearer {s.jina_key}", "Accept": "application/json",
                                            "X-Respond-With": "no-content"})
            return self._parsed(j, err, ("data",))
        if b == "brave":
            _, j, err = self._call("GET", f"{BASES['brave']}/res/v1/web/search", params={"q": query, "country": "IT", "count": max_results},
                                   headers={"X-Subscription-Token": s.brave_key, "Accept": "application/json"})
            return self._parsed(j, err, ("web",))
        return [], "nessun servizio di ricerca configurato"

    def _parsed(self, j, err, keys):
        if err:
            return [], err
        res = parse_search(j)
        if not res and isinstance(j, dict) and not any(isinstance(j.get(k), (list, dict)) for k in keys):
            return [], f"risposta di ricerca non riconosciuta (chiavi: {list(j.keys())[:8]})"
        return res, None

    # ---------------------------------------------------------------- lettura
    def fetch_text(self, url):
        """Legge una pagina dai server di un servizio esterno (utile quando i NOSTRI server sono bloccati)."""
        self.calls["fetch"] += 1
        if self.omni:
            txt, err = self.omni.fetch_text(url)
            if txt:
                return txt, None
        if not self.s.fetch_fallback:
            return None, "lettura esterna disattivata"
        headers = {"Accept": "text/plain", "X-Return-Format": "markdown"}
        if self.s.jina_key:
            headers["Authorization"] = f"Bearer {self.s.jina_key}"
        try:
            r = self.http.get(f"{BASES['jina_reader']}/{url}", headers=headers, timeout=45)
        except requests.RequestException as e:
            return None, self._err(f"{type(e).__name__}: {e}")
        if r.status_code != 200 or not r.text.strip():
            return None, self._err(f"HTTP {r.status_code}")
        return r.text, None

    # ---------------------------------------------------------------- LLM (facoltativo)
    def chat_json(self, system, user, max_tokens=500, deadline=None):
        s = self.s
        if self.llm is not None:
            self.calls["chat"] += 1
            return self.llm.chat_json(system, user, max_tokens, deadline)
        if s.llm_url and s.llm_key and s.llm_model:
            self.calls["chat"] += 1
            _, j, err = self._call("POST", f"{s.llm_url.rstrip('/')}/chat/completions", timeout=60,
                                   headers={"Authorization": f"Bearer {s.llm_key}"},
                                   json={"model": s.llm_model, "temperature": 0, "max_tokens": max_tokens,
                                         "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
            if err:
                return None, err
            try:
                content = j["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                return None, "risposta della chat non riconosciuta"
            obj = extract_json(content if isinstance(content, str) else str(content))
            return (obj, None) if obj is not None else (None, "la risposta non contiene JSON")
        if self.omni and self.model:
            return self.omni.chat_json(system, user, max_tokens)
        return None, "LLM non configurato"

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm is not None or (self.s.llm_url and self.s.llm_key and self.s.llm_model) or (self.omni and self.model))
