"""
test_formatting.py
Unit tests for the text/answer-key formatting helpers in quiz_craft.py and the
backend-config guards in generate_quiz_from_prompt.py. Streamlit and fpdf are
mocked so no display or PDF engine is required.
"""

import os
import sys
from unittest.mock import MagicMock, patch

# Mock heavy optional deps before importing quiz_craft.
_st = MagicMock()


def _columns(n, *a, **k):
    return [MagicMock() for _ in range(n if isinstance(n, int) else len(n))]


_st.columns.side_effect = _columns


def _cache_data_noop(**_kwargs):
    def decorator(fn):
        return fn
    return decorator


_st.cache_data = _cache_data_noop
sys.modules["streamlit"] = _st
sys.modules["fpdf"] = MagicMock()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

_mock_resp = MagicMock()
_mock_resp.ok = True
_mock_resp.json.return_value = {"models": [{"name": "test-model"}]}
with patch("requests.get", return_value=_mock_resp):
    import quiz_craft as qc

import generate_quiz_from_prompt as core

_QUIZ = {
    "quiz": [
        {"question": "Capital of France?", "type": "Multiple Choice",
         "options": ["Paris", "Rome", "Berlin", "Madrid"], "answer": "Paris"},
        {"question": "The sky is blue.", "type": "True/False",
         "options": ["True", "False"], "answer": "True"},
        {"question": "Water is made of hydrogen and ___.", "type": "Fill in the Blanks",
         "options": [], "answer": "oxygen"},
    ]
}


class TestQuotaColor:
    def test_high(self):
        assert qc._quota_color(5) == "#4caf82"

    def test_mid(self):
        assert qc._quota_color(1) == "#f0a050"

    def test_none(self):
        assert qc._quota_color(0) == "#e05050"


class TestGradeLabel:
    def test_excellent(self):
        assert qc._grade_label(95) == "Excellent!"

    def test_good(self):
        assert qc._grade_label(75) == "Good work!"

    def test_practice(self):
        assert qc._grade_label(40) == "Keep practicing!"


class TestQuestionChoicesText:
    def test_mc_options_labelled(self):
        out = qc._question_choices_text(_QUIZ["quiz"][0])
        assert "a)  Paris" in out and "d)  Madrid" in out

    def test_true_false(self):
        assert qc._question_choices_text(_QUIZ["quiz"][1]) == "     a)  True\n     b)  False\n"

    def test_fill_in_blank(self):
        assert "Answer:" in qc._question_choices_text(_QUIZ["quiz"][2])


class TestAnswerKeyBody:
    def test_mc_resolves_letter(self):
        assert qc._answer_key_body(_QUIZ["quiz"][0]) == "(a)  Paris"

    def test_mc_unknown_answer_falls_back(self):
        q = {"type": "Multiple Choice", "options": ["A", "B"], "answer": "Z"}
        assert qc._answer_key_body(q) == "Z"

    def test_true_false_letter(self):
        assert qc._answer_key_body(_QUIZ["quiz"][1]) == "(a)  True"

    def test_fill_in_blank_plain(self):
        assert qc._answer_key_body(_QUIZ["quiz"][2]) == "oxygen"


class TestFormatQuizAsText:
    def test_contains_questions_and_answer_key(self):
        out = qc.format_quiz_as_text(_QUIZ, topic="Science")
        assert "Topic: Science" in out
        assert "Capital of France?" in out
        assert "ANSWER KEY" in out
        assert "1.  (a)  Paris" in out

    def test_empty_quiz_has_header(self):
        out = qc.format_quiz_as_text({"quiz": []})
        assert "QUIZCRAFT" in out


class TestBackendUrlGuard:
    def test_metadata_host_blocked(self):
        import pytest
        with pytest.raises(ValueError):
            core._validate_backend_url("http://169.254.169.254/latest/meta-data/")

    def test_private_override_allows_link_local(self, monkeypatch):
        monkeypatch.setenv("ALLOW_PRIVATE_LLM_HOST", "true")
        # Should not raise for a link-local host when override is set.
        core._validate_backend_url("http://169.254.10.10:11434")

    def test_type_constants(self):
        assert core.MC == "Multiple Choice"
        assert core.TF == "True/False"
        assert core.FIB == "Fill in the Blanks"


class TestCleartextCredentialGuard:
    def test_warns_for_remote_http_with_key(self, caplog):
        import logging
        with caplog.at_level(logging.WARNING):
            core._warn_if_cleartext_credential("http://example.com/v1", "sk-real-key")
        assert any("clear text" in r.message for r in caplog.records)

    def test_silent_for_localhost(self, caplog):
        import logging
        with caplog.at_level(logging.WARNING):
            core._warn_if_cleartext_credential("http://localhost:1234/v1", "sk-real-key")
        assert not caplog.records

    def test_silent_for_https(self, caplog):
        import logging
        with caplog.at_level(logging.WARNING):
            core._warn_if_cleartext_credential("https://api.example.com/v1", "sk-real-key")
        assert not caplog.records
