"""LLM gratuiti in catena: un modello principale e, se fallisce, i ripieghi. Stesso schema di variabili d'ambiente di Render:

  LLM_PROVIDER=gemini  LLM_MODEL=...  LLM_API_KEY=...  LLM_BASE_URL=...  LLM_TIMEOUT_SECONDS=120
  LLM_FALLBACK_1_PROVIDER=openrouter  LLM_FALLBACK_1_MODEL=...:free  LLM_FALLBACK_1_API_KEY=...  LLM_FALLBACK_1_BASE_URL=...
  LLM_FALLBACK_2_PROVIDER=groq  ...   (fino a 5 ripieghi)

'gemini' usa l'API nativa di Google (generateContent); ogni altro provider (openrouter, groq, openai, mistral, ...) l'API
compatibile con OpenAI (/chat/completions). Chiavi solo nelle variabili d'ambiente di Render: mai nel codice, mai nei log.
L'LLM non è mai l'ultima parola: ciò che dice viene verificato sulla pagina dal nostro codice."""
import os
import re
import time
from dataclasses import dataclass

import requests

from .omniroute import extract_json

DEFAULT_BASES = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openai": "https://api.openai.com/v1",
    "mistral": "https://api.mistral.ai/v1",
}
COOLDOWN_S = 90          # dopo un errore di quota/tempo scaduto un modello non viene riprovato subito


@dataclass(frozen=True)
class LLMSpec:
    provider: str
    model: str
    key: str
    base_url: str
    timeout: float = 120.0

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def native_gemini(self) -> bool:
        return self.provider == "gemini" and not self.base_url.rstrip("/").endswith("/openai")


def specs_from_env(env=None) -> list:
    """Legge LLM_* e LLM_FALLBACK_n_* (e, per compatibilità, PV_LLM_URL/KEY/MODEL). Un modello senza chiave o senza nome si ignora."""
    env = os.environ if env is None else env
    timeout = float(env.get("LLM_TIMEOUT_SECONDS") or 120)
    out = []

    def add(prefix):
        prov = (env.get(f"{prefix}PROVIDER") or "").strip().lower()
        model, key = (env.get(f"{prefix}MODEL") or "").strip(), (env.get(f"{prefix}API_KEY") or "").strip()
        base = (env.get(f"{prefix}BASE_URL") or DEFAULT_BASES.get(prov, "")).strip()
        if prov and model and key and base:
            out.append(LLMSpec(prov, model, key, base, timeout))
    add("LLM_")
    for n in range(1, 6):
        add(f"LLM_FALLBACK_{n}_")
    if not out and env.get("PV_LLM_URL") and env.get("PV_LLM_KEY") and env.get("PV_LLM_MODEL"):
        out.append(LLMSpec("openai-compatible", env["PV_LLM_MODEL"].strip(), env["PV_LLM_KEY"].strip(), env["PV_LLM_URL"].strip(), timeout))
    return out


class LLMChain:
    def __init__(self, specs, session=None, clock=time.time):
        self.specs, self.http, self.clock = list(specs), session or requests.Session(), clock
        self._cool = {}                       # etichetta -> istante fino a cui non si riprova
        self.last_used = None                 # etichetta del modello che ha risposto per ultimo
        self.errors = []

    def _clean(self, text):
        for k in {s.key for s in self.specs}:
            text = str(text).replace(k, "***")
        return re.sub(r"(?i)(key=|bearer\s+)[A-Za-z0-9._\-]+", r"\1***", text)[:200]

    def _call(self, spec, system, user, max_tokens, deadline):
        timeout = max(2.0, min(spec.timeout, deadline - self.clock())) if deadline else spec.timeout
        base = spec.base_url.rstrip("/")
        if spec.native_gemini:
            r = self.http.post(f"{base}/models/{spec.model}:generateContent", timeout=timeout,
                               headers={"x-goog-api-key": spec.key, "Content-Type": "application/json"},
                               json={"systemInstruction": {"parts": [{"text": system}]},
                                     "contents": [{"role": "user", "parts": [{"text": user}]}],
                                     "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokens,
                                                          "responseMimeType": "application/json"}})
        else:
            headers = {"Authorization": f"Bearer {spec.key}"}
            if spec.provider == "openrouter":
                headers["X-Title"] = "Prezzi Vicini"
            r = self.http.post(f"{base}/chat/completions", timeout=timeout, headers=headers,
                               json={"model": spec.model, "temperature": 0, "max_tokens": max_tokens,
                                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        j = r.json()
        if spec.native_gemini:
            parts = (j.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
        else:
            text = j["choices"][0]["message"]["content"]
        obj = extract_json(text if isinstance(text, str) else str(text))
        if obj is None:
            raise RuntimeError("la risposta non contiene JSON")
        return obj

    def chat_json(self, system, user, max_tokens=500, deadline=None):
        """-> (dizionario JSON, errore). Prova i modelli in ordine; salta quelli in pausa; ricorda chi ha risposto."""
        self.errors = []
        for spec in self.specs:
            if self._cool.get(spec.label, 0) > self.clock():
                self.errors.append(f"{spec.label}: in pausa")
                continue
            if deadline and deadline - self.clock() < 2:
                self.errors.append("tempo esaurito")
                break
            try:
                obj = self._call(spec, system, user, max_tokens, deadline)
                self.last_used = spec.label
                return obj, None
            except requests.Timeout:
                self._cool[spec.label] = self.clock() + COOLDOWN_S
                self.errors.append(f"{spec.label}: tempo scaduto")
            except Exception as e:
                msg = self._clean(f"{type(e).__name__}: {e}")
                if "429" in msg or "HTTP 5" in msg:
                    self._cool[spec.label] = self.clock() + COOLDOWN_S
                self.errors.append(f"{spec.label}: {msg}")
        return None, "; ".join(self.errors) or "nessun LLM configurato"

    @property
    def enabled(self) -> bool:
        return bool(self.specs)
