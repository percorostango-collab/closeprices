"""Finti servizi LLM: API nativa di Gemini e API compatibile con OpenAI, con risposte programmabili."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeLLM:
    def __init__(self):
        self.script = {}           # 'gemini' | 'openai:<nome>' -> lista di (status, testo, ritardo) consumata in ordine; l'ultima si ripete
        self.calls = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                path = self.path
                if "/models/" in path and path.endswith(":generateContent"):
                    key, model = "gemini", path.split("/models/")[1].split(":")[0]
                else:
                    key, model = "openai:" + path.strip("/").split("/")[0], body.get("model")
                outer.calls.append({"key": key, "path": path, "model": model, "body": body,
                                    "auth": self.headers.get("Authorization"), "goog": self.headers.get("x-goog-api-key")})
                steps = outer.script.get(key) or [(200, '{"ok": true}', 0)]
                status, content, delay = steps.pop(0) if len(steps) > 1 else steps[0]
                if delay:
                    time.sleep(delay)
                if status != 200:
                    return self._send(status, {"error": {"message": f"errore {status} con chiave {self.headers.get('Authorization') or self.headers.get('x-goog-api-key')}"}})
                if key == "gemini":
                    return self._send(200, {"candidates": [{"content": {"parts": [{"text": content}]}}]})
                return self._send(200, {"choices": [{"message": {"content": content}}]})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
