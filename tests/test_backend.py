"""
test_backend.py
Unit tests for backend configuration, dispatch, retry, and health-check logic in
generate_quiz_from_prompt.py. All network access is mocked.
"""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import generate_quiz_from_prompt as core


def _resp(ok=True, status=200, payload=None, text=""):
    r = MagicMock()
    r.ok = ok
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    r.text = text
    return r


class TestGetBackendConfig:
    def test_ollama_default(self, monkeypatch):
        for k in ("LLM_BACKEND", "OLLAMA_HOST", "OLLAMA_MODEL"):
            monkeypatch.delenv(k, raising=False)
        monkeypatch.setenv("OLLAMA_HOST", "http://localhost:11434")
        monkeypatch.setenv("OLLAMA_MODEL", "qwen3:4b")
        cfg = core.get_backend_config()
        assert cfg["type"] == "ollama"
        assert cfg["host"] == "http://localhost:11434"

    def test_openai_backend(self, monkeypatch):
        monkeypatch.setenv("LLM_BACKEND", "openai")
        monkeypatch.setenv("OPENAI_API_BASE", "https://api.groq.com/openai/v1")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        monkeypatch.setenv("OPENAI_MODEL", "llama-3.1-8b")
        cfg = core.get_backend_config()
        assert cfg["type"] == "openai"
        assert cfg["base_url"].endswith("/v1")
        assert cfg["model"] == "llama-3.1-8b"

    def test_anthropic_backend(self, monkeypatch):
        monkeypatch.setenv("LLM_BACKEND", "anthropic")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        cfg = core.get_backend_config()
        assert cfg["type"] == "anthropic"
        assert cfg["api_key"] == "sk-ant-test"

    def test_openai_blocks_metadata_host(self, monkeypatch):
        monkeypatch.setenv("LLM_BACKEND", "openai")
        monkeypatch.setenv("OPENAI_API_BASE", "http://169.254.169.254/v1")
        with pytest.raises(ValueError):
            core.get_backend_config()


class TestDispatch:
    def test_dispatch_ollama(self):
        cfg = {"type": "ollama", "model": "m", "host": "http://h"}
        with patch.object(core, "call_ollama", return_value="RAW") as m:
            assert core._dispatch_llm_call(cfg, "p", 0.5) == "RAW"
            m.assert_called_once()

    def test_dispatch_openai(self):
        cfg = {"type": "openai", "base_url": "http://h/v1", "api_key": "k", "model": "m"}
        with patch.object(core, "call_openai_compatible", return_value="OAI"):
            assert core._dispatch_llm_call(cfg, "p", 0.5) == "OAI"

    def test_dispatch_anthropic(self):
        cfg = {"type": "anthropic", "api_key": "k", "model": "m"}
        with patch.object(core, "call_anthropic", return_value="ANT"):
            assert core._dispatch_llm_call(cfg, "p", 0.5) == "ANT"


class TestRetry:
    def test_success_first_try(self):
        cfg = {"type": "ollama", "model": "m", "host": "http://h"}
        with patch.object(core, "_dispatch_llm_call", return_value="OK"):
            out = core._call_llm_with_retries(cfg, "p", 0.5, max_retries=2)
        assert out == {"raw": "OK"}

    def test_connection_error_exhausts_retries(self):
        import requests
        cfg = {"type": "ollama", "model": "m", "host": "http://h"}
        with patch.object(core, "_dispatch_llm_call",
                          side_effect=requests.exceptions.ConnectionError("down")), \
             patch("time.sleep"):
            out = core._call_llm_with_retries(cfg, "p", 0.5, max_retries=2)
        assert "error" in out and "Cannot connect" in out["error"]

    def test_unexpected_error_returns_message(self):
        cfg = {"type": "ollama", "model": "m", "host": "http://h"}
        with patch.object(core, "_dispatch_llm_call", side_effect=RuntimeError("boom")):
            out = core._call_llm_with_retries(cfg, "p", 0.5, max_retries=2)
        assert "error" in out and "boom" in out["error"]


class TestCallOllama:
    def test_success(self):
        with patch("requests.post", return_value=_resp(payload={"response": "HELLO"})):
            assert core.call_ollama("p", "m", "http://h", 0.5) == "HELLO"

    def test_http_error_raises(self):
        import requests
        with patch("requests.post", return_value=_resp(ok=False, status=500, text="bad")):
            with pytest.raises(requests.exceptions.HTTPError):
                core.call_ollama("p", "m", "http://h", 0.5)


class TestCallOpenAI:
    def test_success(self):
        payload = {"choices": [{"message": {"content": "OAICONTENT"}}]}
        with patch("requests.post", return_value=_resp(payload=payload)):
            out = core.call_openai_compatible("p", "http://h/v1", "k", "m", 0.5)
        assert out == "OAICONTENT"

    def test_http_error_raises(self):
        import requests
        with patch("requests.post", return_value=_resp(ok=False, status=401, text="nope")):
            with pytest.raises(requests.exceptions.HTTPError):
                core.call_openai_compatible("p", "http://h/v1", "k", "m", 0.5)


class TestHealth:
    def test_anthropic_missing_key(self):
        out = core.check_llm_health({"type": "anthropic", "api_key": "", "model": "m"})
        assert out["status"] == "error"

    def test_anthropic_ok(self):
        out = core.check_llm_health({"type": "anthropic", "api_key": "k", "model": "m"})
        assert out["status"] == "ok"

    def test_ollama_model_available(self):
        cfg = {"type": "ollama", "host": "http://h", "model": "qwen3"}
        with patch("requests.get", return_value=_resp(payload={"models": [{"name": "qwen3:4b"}]})):
            out = core.check_llm_health(cfg)
        assert out["status"] == "ok" and out["model_available"] is True

    def test_ollama_model_missing(self):
        cfg = {"type": "ollama", "host": "http://h", "model": "absent"}
        with patch("requests.get", return_value=_resp(payload={"models": [{"name": "other"}]})):
            out = core.check_llm_health(cfg)
        assert out["status"] == "degraded" and out["model_available"] is False

    def test_openai_ok(self):
        cfg = {"type": "openai", "base_url": "http://h/v1", "api_key": "k", "model": "m"}
        with patch("requests.get", return_value=_resp(payload={"data": []})):
            out = core.check_llm_health(cfg)
        assert out["status"] == "ok"

    def test_connection_error(self):
        import requests
        cfg = {"type": "ollama", "host": "http://h", "model": "m"}
        with patch("requests.get", side_effect=requests.exceptions.ConnectionError()):
            out = core.check_llm_health(cfg)
        assert out["status"] == "error"


class TestGenerateQuizFlow:
    def test_empty_prompt_returns_error(self):
        out = core.generate_quiz(3, "Medium", "   ", ["Multiple Choice"])
        assert out["quiz"] == [] and "error" in out

    def test_happy_path_with_mocked_llm(self):
        raw = '{"quiz": [{"question": "Q1", "type": "Multiple Choice", ' \
              '"options": ["a", "b", "c", "d"], "answer": "a"}]}'
        with patch.object(core, "_dispatch_llm_call", return_value=raw):
            out = core.generate_quiz(1, "Medium", "Photosynthesis basics", ["Multiple Choice"])
        assert len(out["quiz"]) == 1
        assert out["quiz"][0]["type"] == "Multiple Choice"

    def test_unparseable_output_returns_error(self):
        with patch.object(core, "_dispatch_llm_call", return_value="not json at all"):
            out = core.generate_quiz(1, "Medium", "Some topic here", ["Multiple Choice"])
        assert out["quiz"] == [] and "error" in out
