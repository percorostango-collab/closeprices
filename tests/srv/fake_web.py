"""Un finto OmniRoute (ricerca, lettura pagine, chat) e un finto insieme di negozi, per provare la scoperta aperta."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

KEY = "OMNI-CHIAVE-SEGRETA-777"


def _server(handler_factory):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_factory)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class FakeWeb:
    """pages: {'/percorso': (status, html)}; fetch: {url_completo: testo}; llm: {percorso: risposta (dict) | stringa}."""

    def __init__(self, pages=None, fetch=None, llm=None, search_extra=None, search_status=200, search_body=None,
                 model="auto", delay=0.0):
        self.pages, self.fetch_map, self.llm = pages or {}, fetch or {}, llm or {}
        self.search_extra, self.search_status, self.search_body, self.delay = search_extra or [], search_status, search_body, delay
        self.calls = {"search": [], "fetch": [], "chat": [], "pages": []}
        self.model = model
        outer = self

        class Retailer(BaseHTTPRequestHandler):
            def do_GET(self):
                u = urlparse(self.path)
                outer.calls["pages"].append(self.path)
                status, body = outer.pages.get(u.path, (404, "no"))
                if u.path == "/robots.txt" and u.path not in outer.pages:
                    status, body = 404, "no"
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        class Omni(BaseHTTPRequestHandler):
            def do_POST(self):
                import time
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.headers.get("Authorization") != f"Bearer {KEY}":
                    return self._send(401, {"error": {"message": "invalid api key"}})
                if outer.delay:
                    time.sleep(outer.delay)
                if self.path == "/v1/search":
                    outer.calls["search"].append(body.get("query"))
                    if outer.search_status != 200:
                        return self._send(outer.search_status, {"error": "boom"})
                    if outer.search_body is not None:
                        return self._send(200, outer.search_body)
                    res = [{"url": outer.base + p, "title": t, "content": "..."} for p, t in outer.listing] + outer.search_extra
                    return self._send(200, {"results": res})
                if self.path == "/v1/web/fetch":
                    outer.calls["fetch"].append(body.get("url"))
                    txt = outer.fetch_map.get(body.get("url"))
                    return self._send(200, {"data": {"content": txt}} if txt else {"data": {}})
                if self.path == "/v1/chat/completions":
                    prompt = body["messages"][-1]["content"]
                    outer.calls["chat"].append(prompt)
                    m = re.search(r"Pagina: (\S+)", prompt)
                    path = urlparse(m.group(1)).path if m else ""
                    ans = outer.llm.get(path)
                    if ans is None:
                        return self._send(200, {"choices": [{"message": {"content": "non so"}}]})
                    content = ans if isinstance(ans, str) else "Ecco:\n```json\n" + json.dumps(ans) + "\n```"
                    return self._send(200, {"choices": [{"message": {"content": content}}]})
                self._send(404, {"error": "no"})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.r_srv, self.base = _server(Retailer)
        self.o_srv, self.omni_base = _server(Omni)
        self.listing = []           # [(percorso, titolo)] restituiti dalla ricerca

    def settings_kwargs(self):
        return {"omni_url": self.omni_base, "omni_key": KEY, "llm_model": self.model, "allow_private_urls": True}

    def close(self):
        self.r_srv.shutdown()
        self.o_srv.shutdown()
