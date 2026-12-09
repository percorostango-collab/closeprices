"""Catena di LLM gratuiti con ripiego, con lo schema di variabili d'ambiente scelto per Render."""
import pytest
from fake_llm import FakeLLM
from server.config import Settings
from server.llm import LLMChain, LLMSpec, specs_from_env
from server.webtools import WebTools


@pytest.fixture
def fl():
    f = FakeLLM()
    yield f
    f.close()


def chain(fl, timeout=5.0, clock=None):
    specs = [LLMSpec("gemini", "gemini-x", "KEY-GEM-1", fl.base + "/v1beta", timeout),
             LLMSpec("openrouter", "m:free", "KEY-OR-2", fl.base + "/openrouter", timeout),
             LLMSpec("groq", "llama-y", "KEY-GROQ-3", fl.base + "/groq", timeout)]
    return LLMChain(specs, clock=clock) if clock else LLMChain(specs)


def test_env_scheme_primary_and_fallbacks():
    env = {"LLM_PROVIDER": "gemini", "LLM_MODEL": "gemini-3.5-flash-lite", "LLM_API_KEY": "K1", "LLM_TIMEOUT_SECONDS": "90",
           "LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta",
           "LLM_FALLBACK_1_PROVIDER": "openrouter", "LLM_FALLBACK_1_MODEL": "x/y:free", "LLM_FALLBACK_1_API_KEY": "K2",
           "LLM_FALLBACK_1_BASE_URL": "https://openrouter.ai/api/v1",
           "LLM_FALLBACK_2_PROVIDER": "groq", "LLM_FALLBACK_2_MODEL": "llama", "LLM_FALLBACK_2_API_KEY": "K3"}
    specs = specs_from_env(env)
    assert [s.label for s in specs] == ["gemini:gemini-3.5-flash-lite", "openrouter:x/y:free", "groq:llama"]
    assert specs[2].base_url == "https://api.groq.com/openai/v1" and all(s.timeout == 90 for s in specs)
    assert specs[0].native_gemini and not specs[1].native_gemini


def test_env_ignores_incomplete_models_and_supports_the_old_variables():
    assert specs_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m"}) == []
    assert specs_from_env({"LLM_FALLBACK_1_PROVIDER": "groq", "LLM_FALLBACK_1_MODEL": "m", "LLM_FALLBACK_1_API_KEY": ""}) == []
    old = specs_from_env({"PV_LLM_URL": "https://x/v1", "PV_LLM_KEY": "K", "PV_LLM_MODEL": "m"})
    assert len(old) == 1 and old[0].base_url == "https://x/v1"
    assert specs_from_env({}) == []


def test_gemini_openai_endpoint_is_treated_as_openai_compatible():
    assert not LLMSpec("gemini", "m", "K", "https://generativelanguage.googleapis.com/v1beta/openai").native_gemini


def test_settings_reads_the_chain_from_the_environment(monkeypatch):
    for k, v in {"LLM_PROVIDER": "groq", "LLM_MODEL": "m", "LLM_API_KEY": "K"}.items():
        monkeypatch.setenv(k, v)
    assert [s.label for s in Settings().llm_specs] == ["groq:m"]


def test_gemini_native_request_shape(fl):
    fl.script["gemini"] = [(200, '```json\n{"stesso_prodotto": "si"}\n```', 0)]
    obj, err = chain(fl).chat_json("sistema", "utente", max_tokens=123)
    assert err is None and obj == {"stesso_prodotto": "si"}
    c = fl.calls[0]
    assert c["path"] == "/v1beta/models/gemini-x:generateContent" and c["goog"] == "KEY-GEM-1" and c["auth"] is None
    assert c["body"]["systemInstruction"]["parts"][0]["text"] == "sistema"
    assert c["body"]["contents"][0]["parts"][0]["text"] == "utente"
    assert c["body"]["generationConfig"] == {"temperature": 0, "maxOutputTokens": 123, "responseMimeType": "application/json"}


def test_openai_compatible_request_shape(fl):
    fl.script["gemini"] = [(500, "x", 0)]
    fl.script["openai:openrouter"] = [(200, '{"a": 1}', 0)]
    obj, err = chain(fl).chat_json("s", "u")
    assert obj == {"a": 1} and err is None
    c = [x for x in fl.calls if x["key"] == "openai:openrouter"][0]
    assert c["path"] == "/openrouter/chat/completions" and c["auth"] == "Bearer KEY-OR-2" and c["model"] == "m:free"
    assert c["body"]["messages"][0] == {"role": "system", "content": "s"} and c["body"]["temperature"] == 0


@pytest.mark.parametrize("failure", [(429, "x", 0), (500, "x", 0), (200, "niente json qui", 0)])
def test_falls_back_when_the_primary_fails(fl, failure):
    fl.script["gemini"] = [failure]
    fl.script["openai:openrouter"] = [(200, '{"da": "openrouter"}', 0)]
    c = chain(fl)
    obj, err = c.chat_json("s", "u")
    assert obj == {"da": "openrouter"} and err is None and c.last_used == "openrouter:m:free"
    assert [x["key"] for x in fl.calls] == ["gemini", "openai:openrouter"]


def test_falls_back_to_the_last_model_and_reports_when_all_fail(fl):
    fl.script["gemini"], fl.script["openai:openrouter"], fl.script["openai:groq"] = [(429, "x", 0)], [(500, "x", 0)], [(200, '{"g": 1}', 0)]
    c = chain(fl)
    assert c.chat_json("s", "u")[0] == {"g": 1} and c.last_used == "groq:llama-y"
    fl.script["openai:groq"] = [(500, "x", 0)]
    obj, err = chain(fl).chat_json("s", "u")
    assert obj is None and "gemini:gemini-x" in err and "groq:llama-y" in err


def test_timeout_moves_on_to_the_next_model(fl):
    fl.script["gemini"] = [(200, '{"lento": 1}', 1.5)]
    fl.script["openai:openrouter"] = [(200, '{"veloce": 1}', 0)]
    c = chain(fl, timeout=0.4)
    obj, err = c.chat_json("s", "u")
    assert obj == {"veloce": 1} and c.last_used.startswith("openrouter")


def test_a_failing_model_is_paused_so_the_next_call_is_fast(fl):
    now = [1000.0]
    fl.script["gemini"] = [(429, "x", 0)]
    fl.script["openai:openrouter"] = [(200, '{"a": 1}', 0)]
    c = chain(fl, clock=lambda: now[0])
    c.chat_json("s", "u")
    n = len([x for x in fl.calls if x["key"] == "gemini"])
    c.chat_json("s", "u")
    assert len([x for x in fl.calls if x["key"] == "gemini"]) == n          # entro la pausa: non richiamato
    now[0] += 100
    c.chat_json("s", "u")
    assert len([x for x in fl.calls if x["key"] == "gemini"]) == n + 1


def test_deadline_is_respected(fl):
    fl.script["gemini"] = [(500, "x", 0)]
    obj, err = chain(fl, clock=lambda: 100.0).chat_json("s", "u", deadline=100.5)
    assert obj is None and "tempo esaurito" in err and fl.calls == []


def test_keys_never_appear_in_errors_even_when_the_server_echoes_them(fl):
    fl.script["gemini"], fl.script["openai:openrouter"], fl.script["openai:groq"] = [(401, "x", 0)], [(401, "x", 0)], [(401, "x", 0)]
    obj, err = chain(fl).chat_json("s", "u")
    assert obj is None and "401" in err and not any(k in err for k in ("KEY-GEM-1", "KEY-OR-2", "KEY-GROQ-3"))


def test_no_models_configured_is_a_clear_message():
    assert LLMChain([]).chat_json("s", "u") == (None, "nessun LLM configurato") and not LLMChain([]).enabled


def test_webtools_prefers_the_chain_and_reports_it_enabled(fl):
    t = WebTools(Settings(serpapi_key="K", llm_specs=[LLMSpec("groq", "m", "KG", fl.base + "/groq")]))
    assert t.llm_enabled and t.chat_json("s", "u")[0] == {"ok": True}
    assert not WebTools(Settings(serpapi_key="K", llm_specs=[])).llm_enabled
