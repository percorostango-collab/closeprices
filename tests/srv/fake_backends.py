"""Finti servizi di ricerca web / lettura pagine / LLM, ciascuno con la forma di richiesta e di risposta del servizio vero."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


class FakeBackends:
    def __init__(self, listing=None, reader_pages=None, llm_answer=None, fail=None):
        self.listing = listing or []                  # [(url, titolo)]
        self.reader_pages = reader_pages or {}        # url -> testo
        self.llm_answer = llm_answer
        self.fail = fail or {}                        # {'serper': (500, "testo che puo' contenere la chiave")}
        self.calls = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _handle(self, method):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                kind = u.path.strip("/").split("/")[0]
                outer.calls.append({"kind": kind, "method": method, "path": u.path, "query": q, "body": body,
                                    "auth": self.headers.get("Authorization"), "x_api_key": self.headers.get("X-API-KEY"),
                                    "x_token": self.headers.get("X-Subscription-Token"), "accept": self.headers.get("Accept")})
                if kind in outer.fail:
                    code, text = outer.fail[kind]
                    return self._send(code, {"error": text})
                items = outer.listing
                if kind == "serpapi":
                    return self._send(200, {"organic_results": [{"link": a, "title": t, "snippet": "x"} for a, t in items]})
                if kind == "serper":
                    return self._send(200, {"organic": [{"link": a, "title": t, "snippet": "x"} for a, t in items]})
                if kind == "tavily":
                    return self._send(200, {"results": [{"url": a, "title": t, "content": "x"} for a, t in items]})
                if kind == "jina-search":
                    return self._send(200, {"code": 200, "data": [{"url": a, "title": t, "description": "x"} for a, t in items]})
                if kind == "brave":
                    return self._send(200, {"web": {"results": [{"url": a, "title": t, "description": "x"} for a, t in items]}})
                if kind == "reader":
                    target = unquote(u.path[len("/reader/"):])
                    txt = outer.reader_pages.get(target)
                    return self._send_text(200 if txt else 404, txt or "non trovata")
                if kind == "llm":
                    ans = outer.llm_answer
                    content = ans if isinstance(ans, str) else "```json\n" + json.dumps(ans) + "\n```"
                    return self._send(200, {"choices": [{"message": {"content": content}}]})
                self._send(404, {"error": "no"})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _send_text(self, code, text):
                data = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def kinds(self):
        return [c["kind"] for c in self.calls]

    def close(self):
        self.srv.shutdown()
