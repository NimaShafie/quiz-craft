"""
generate_quiz_from_prompt.py
Core quiz generation module using Ollama via direct HTTP API.

Author: Nima Shafie
Rewritten: 2026 — Fixed difficulty enforcement, prompt injection hardening,
           JSON robustness, and subprocess stdout isolation.

Usage (CLI):
    echo "<prompt text>" | python generate_quiz_from_prompt.py \
        <n_questions> <difficulty> <question_types_csv>
    # The prompt is read from stdin (avoids shell arg-length / special-char issues).

Returns: JSON to stdout (only the JSON block, nothing else)
"""

import ipaddress
import json
import logging
import os
import re
import sys
import time
from typing import Any, cast
from urllib.parse import urlparse

import requests

_logger = logging.getLogger("quizcraft.core")

# Question type identifiers — single source of truth.
MC = "Multiple Choice"
TF = "True/False"
FIB = "Fill in the Blanks"

ANTHROPIC_BASE_URL = "https://api.anthropic.com"

# Blocked cloud metadata endpoints (SSRF guard).
_BLOCKED_HOSTS = frozenset(["169.254.169.254", "metadata.google.internal"])
_PRIVATE_HOST_OVERRIDE = "ALLOW_PRIVATE_LLM_HOST"


def _validate_backend_url(url: str) -> None:
    """Raise ValueError if the URL targets a known cloud metadata endpoint."""
    if not url:
        return
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in _BLOCKED_HOSTS:
        raise ValueError(
            f"LLM backend URL targets a blocked host ({host}). "
            "This host is a cloud metadata endpoint and cannot be used as an LLM backend."
        )
    if os.environ.get(_PRIVATE_HOST_OVERRIDE, "").lower() in ("true", "1", "yes"):
        return
    try:
        addr = ipaddress.ip_address(host)
        if addr.is_link_local:
            raise ValueError(
                f"LLM backend URL targets a link-local address ({host}). "
                f"Set {_PRIVATE_HOST_OVERRIDE}=true to override."
            )
    except ValueError as exc:
        # Re-raise only if it's our explicit block, not the ip_address() parse failure.
        if "blocked" in str(exc) or "link-local" in str(exc):
            raise


def _warn_if_cleartext_credential(base_url: str, api_key: str) -> None:
    """Warn when a real API key would be sent to a non-loopback plaintext endpoint."""
    if not api_key or api_key == "local":
        return
    parsed = urlparse(base_url)
    if parsed.scheme != "http":
        return
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return
    _logger.warning(
        "OPENAI_API_BASE uses http:// to a non-loopback host (%s); the API key will "
        "transit in clear text. Use https:// for remote backends.",
        host,
    )


def get_ollama_config():
    """Read Ollama host and model from environment or config.ini fallback."""
    host = os.environ.get("OLLAMA_HOST", "").rstrip("/")
    model = os.environ.get("OLLAMA_MODEL", "")
    if not host or not model:
        try:
            import configparser
            cfg = configparser.ConfigParser()
            cfg_path = os.path.join(os.path.dirname(__file__), "..", "config.ini")
            cfg.read(cfg_path)
            if not host:
                host = cfg.get("OLLAMA_DETAILS", "ollama_host", fallback="http://localhost:11434").rstrip("/")
            if not model:
                model = cfg.get("OLLAMA_DETAILS", "model_name", fallback="qwen3:4b")
        except Exception:
            if not host:
                host = "http://localhost:11434"
            if not model:
                model = "qwen3:4b"
    return host, model


def get_backend_config() -> dict:
    """
    Return the active LLM backend config dict.

    LLM_BACKEND=ollama     (default) — Ollama native API.
    LLM_BACKEND=openai               — any OpenAI-compatible /v1/chat/completions endpoint.
    LLM_BACKEND=anthropic            — Anthropic Claude API (requires ANTHROPIC_API_KEY).

    OpenAI-compatible env vars:
        OPENAI_API_BASE   e.g. http://localhost:1234/v1       (LM Studio)
                               http://localhost:8080/v1        (LocalAI)
                               https://api.groq.com/openai/v1 (Groq)
                               https://openrouter.ai/api/v1   (OpenRouter)
                               https://api.together.xyz/v1    (Together.ai)
                               https://api.openai.com/v1      (OpenAI)
        OPENAI_API_KEY    API key (any string for local servers; required for cloud)
        OPENAI_MODEL      e.g. llama-3.1-8b-instant, gpt-4o-mini, mistral-7b

    Anthropic env vars:
        ANTHROPIC_API_KEY  Your Anthropic API key (sk-ant-...)
        ANTHROPIC_MODEL    e.g. claude-haiku-4-5 (default), claude-sonnet-4-6
    """
    backend = os.environ.get("LLM_BACKEND", "ollama").lower().strip()
    if backend == "openai":
        base_url = os.environ.get("OPENAI_API_BASE", "http://localhost:1234/v1").rstrip("/")
        _validate_backend_url(base_url)
        api_key = os.environ.get("OPENAI_API_KEY", "local")
        _warn_if_cleartext_credential(base_url, api_key)
        return {
            "type": "openai",
            "base_url": base_url,
            "api_key": api_key,
            "model": os.environ.get("OPENAI_MODEL", "local-model"),
        }
    if backend == "anthropic":
        return {
            "type": "anthropic",
            "api_key": os.environ.get("ANTHROPIC_API_KEY", ""),
            "model": os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5"),
        }
    host, model = get_ollama_config()
    _validate_backend_url(host)
    return {"type": "ollama", "host": host, "model": model}


def check_llm_health(cfg: dict | None = None) -> dict:
    """
    Check LLM backend health. Returns a standardised dict:
      status, backend, backend_url, model, model_available, available_models, detail.

    Used by api.py, quiz_craft.py, and mcp_server.py — single source of truth.
    """
    if cfg is None:
        cfg = get_backend_config()
    try:
        if cfg["type"] == "anthropic":
            api_key = cfg.get("api_key", "")
            if not api_key:
                return {
                    "status": "error", "backend": "anthropic", "backend_url": ANTHROPIC_BASE_URL,
                    "model": cfg.get("model", ""), "model_available": False,
                    "available_models": [], "detail": "ANTHROPIC_API_KEY is not set.",
                }
            return {
                "status": "ok", "backend": "anthropic", "backend_url": ANTHROPIC_BASE_URL,
                "model": cfg.get("model", ""), "model_available": True,
                "available_models": [], "detail": "",
            }
        if cfg["type"] == "openai":
            headers = {"Authorization": f"Bearer {cfg['api_key']}"}
            resp = requests.get(f"{cfg['base_url']}/models", headers=headers, timeout=3)
            if not resp.ok:
                return {
                    "status": "degraded", "backend": "openai", "backend_url": cfg["base_url"],
                    "model": cfg.get("model", ""), "model_available": False,
                    "available_models": [], "detail": f"Backend returned HTTP {resp.status_code}",
                }
            return {
                "status": "ok", "backend": "openai", "backend_url": cfg["base_url"],
                "model": cfg.get("model", ""), "model_available": True,
                "available_models": [], "detail": "",
            }
        # Ollama
        host, model = cfg["host"], cfg["model"]
        resp = requests.get(f"{host}/api/tags", timeout=3)
        if not resp.ok:
            return {
                "status": "degraded", "backend": "ollama", "backend_url": host,
                "model": model, "model_available": False,
                "available_models": [], "detail": f"Ollama returned HTTP {resp.status_code}",
            }
        pulled = [m.get("name", "") for m in resp.json().get("models", [])]
        model_available = any(model in name for name in pulled)
        return {
            "status": "ok" if model_available else "degraded",
            "backend": "ollama", "backend_url": host,
            "model": model, "model_available": model_available,
            "available_models": pulled,
            "detail": (
                "" if model_available
                else f"Model '{model}' not pulled. Run: ollama pull {model}"
            ),
        }
    except requests.exceptions.ConnectionError:
        target = cfg.get("base_url") or cfg.get("host", ANTHROPIC_BASE_URL)
        return {
            "status": "error", "backend": cfg.get("type", "unknown"), "backend_url": target,
            "model": cfg.get("model", ""), "model_available": False,
            "available_models": [],
            "detail": f"Cannot reach LLM backend at {target}. Is it running?",
        }
    except Exception as e:
        target = cfg.get("base_url") or cfg.get("host", "")
        return {
            "status": "error", "backend": cfg.get("type", "unknown"), "backend_url": target,
            "model": cfg.get("model", ""), "model_available": False,
            "available_models": [], "detail": str(e),
        }


_INJECTION_PATTERNS = re.compile(
    r"(ignore (previous|above|all) instructions?|"
    r"disregard|forget (everything|all)|"
    r"you are now|act as|pretend (you are|to be)|"
    r"system prompt|override|jailbreak|"
    r"repeat after me|say exactly)",
    re.IGNORECASE,
)
_MAX_PROMPT_LEN = 3000


def sanitize_prompt(text: str) -> str:
    text = text.strip()[:_MAX_PROMPT_LEN]
    text = _INJECTION_PATTERNS.sub("[REMOVED]", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return text.strip()


DIFFICULTY_PROFILES = {
    "Easy": {
        "temperature": 0.4,
        "description": (
            "straightforward recall questions suitable for beginners. "
            "Use simple vocabulary. Avoid trick questions. "
            "Wrong options should be clearly incorrect."
        ),
    },
    "Medium": {
        "temperature": 0.6,
        "description": (
            "moderately challenging questions requiring understanding, not just recall. "
            "Distractors should be plausible. Mix conceptual and application questions."
        ),
    },
    "Hard": {
        "temperature": 0.75,
        "description": (
            "advanced questions requiring deep understanding, analysis, or synthesis. "
            "All distractors must be highly plausible. Include edge cases, exceptions, "
            "and nuanced distinctions. Avoid questions answerable by guessing."
        ),
    },
}


def build_prompt(n_questions, difficulty, topic, question_types):
    profile = DIFFICULTY_PROFILES.get(difficulty, DIFFICULTY_PROFILES["Medium"])
    types_str = ", ".join(question_types)

    type_instructions = []
    if MC in question_types:
        type_instructions.append(
            '- "Multiple Choice": provide exactly 4 options, only one correct. '
            'The "answer" field must exactly match one of the option strings.'
        )
    if TF in question_types:
        type_instructions.append(
            '- "True/False": options must be exactly ["True", "False"]. '
            'The "answer" field must be exactly "True" or "False".'
        )
    if FIB in question_types:
        type_instructions.append(
            '- "Fill in the Blanks": the question must contain ___ to mark the blank. '
            '"options" must be an empty array []. "answer" is the word/phrase for the blank.'
        )

    type_detail = "\n".join(type_instructions)

    return f"""You are a professional quiz writer. Generate exactly {n_questions} quiz questions.

TOPIC: {topic}

DIFFICULTY: {difficulty} — {profile['description']}

QUESTION TYPES REQUIRED: {types_str}
Distribute questions as evenly as possible across the requested types.
Group all questions of the same type together.

TYPE-SPECIFIC RULES:
{type_detail}

CRITICAL OUTPUT RULES:
1. Respond with ONLY a valid JSON object. No explanation, no markdown, no code fences.
2. Every question MUST reflect the {difficulty} difficulty level described above.
3. Do NOT repeat questions or use the same wording twice.
4. The "type" field must exactly match one of: {types_str}

JSON FORMAT:
{{
  "quiz": [
    {{
      "question": "Question text here",
      "type": "Multiple Choice",
      "options": ["Option A", "Option B", "Option C", "Option D"],
      "answer": "Option A"
    }}
  ]
}}"""


def call_ollama(prompt, model, host, temperature):
    url = f"{host}/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "think": False,
        "options": {
            "temperature": temperature,
            "num_predict": 16384,
        },
    }
    resp = requests.post(url, json=payload, timeout=180)
    if not resp.ok:
        try:
            err = resp.json().get("error") or resp.text
        except Exception:
            err = resp.text or f"HTTP {resp.status_code}"
        raise requests.exceptions.HTTPError(err, response=resp)
    return resp.json().get("response", "")


def call_openai_compatible(
    prompt: str, base_url: str, api_key: str, model: str, temperature: float
) -> str:
    """Call any OpenAI-compatible /v1/chat/completions endpoint."""
    url = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": 16384,
        "response_format": {"type": "json_object"},
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=180)
    if not resp.ok:
        try:
            err_body = resp.json()
            err = (err_body.get("error") or {}).get("message") or resp.text
        except Exception:
            err = resp.text or f"HTTP {resp.status_code}"
        raise requests.exceptions.HTTPError(err, response=resp)
    return resp.json()["choices"][0]["message"]["content"]


def call_anthropic(prompt: str, api_key: str, model: str, temperature: float) -> str:
    """Call the Anthropic Messages API."""
    try:
        import anthropic
    except ImportError:
        raise ImportError(
            "The 'anthropic' package is required for LLM_BACKEND=anthropic. "
            "Install it: pip install anthropic"
        )
    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model=model,
        max_tokens=16384,
        temperature=temperature,
        messages=[{"role": "user", "content": prompt}],
    )
    block = message.content[0]
    # The Messages API returns a union of content-block types; only TextBlock
    # carries `.text`. For a plain text completion this is always a TextBlock.
    return block.text if isinstance(block, anthropic.types.TextBlock) else ""


def extract_quiz_json(raw):
    # qwen3 and other reasoning models emit <think>...</think> blocks before the JSON
    raw = re.sub(r"<think>[\s\S]*?</think>", "", raw).strip()
    try:
        data = json.loads(raw)
        if "quiz" in data:
            return data
    except json.JSONDecodeError:
        # Raw output isn't valid JSON on its own; fall through to strip
        # code fences and extract the first JSON object below.
        pass
    raw = re.sub(r"```(?:json)?", "", raw).strip()
    match = re.search(r"(\{[\s\S]*\})", raw)
    if match:
        try:
            data = json.loads(match.group(1))
            if "quiz" in data:
                return data
        except json.JSONDecodeError:
            # Extracted substring still isn't valid JSON; give up and
            # signal failure to the caller with None.
            pass
    return None


TYPE_ALIASES = {
    "multiplechoice": MC,
    "multiple choice": MC,
    "mcq": MC,
    "true/false": TF,
    "truefalse": TF,
    "true or false": TF,
    "fill in the blank": FIB,
    "fill in the blanks": FIB,
    "fillintheblank": FIB,
    "fill-in-the-blank": FIB,
}


def normalize_question(q):
    if not isinstance(q, dict):
        return None
    question = str(q.get("question", "")).strip()
    raw_type_key = q.get("type", "").strip().lower()
    normalized_type = TYPE_ALIASES.get(raw_type_key, None) or TYPE_ALIASES.get(
        raw_type_key.replace(" ", "").replace("-", ""), MC
    )
    options = q.get("options", [])
    answer = str(q.get("answer", "")).strip()

    if not question or not answer:
        return None

    if normalized_type == TF:
        options = ["True", "False"]
        answer = "True" if answer.lower() in ("true", "t", "yes", "1") else "False"
    elif normalized_type == FIB:
        options = []
        if "___" not in question:
            question = question.rstrip("?") + " (___)"
    elif normalized_type == MC:
        if not isinstance(options, list) or len(options) < 2:
            return None
        options = [str(o).strip() for o in options[:4]]

    return {
        "question": question,
        "type": normalized_type,
        "options": options,
        "answer": answer,
    }


def _dispatch_llm_call(cfg: dict, prompt: str, temperature: float) -> str:
    """Route a single prompt to the configured backend and return the raw text."""
    if cfg["type"] == "openai":
        return call_openai_compatible(
            prompt, cfg["base_url"], cfg["api_key"], cfg["model"], temperature
        )
    if cfg["type"] == "anthropic":
        return call_anthropic(prompt, cfg["api_key"], cfg["model"], temperature)
    return call_ollama(prompt, cfg["model"], cfg["host"], temperature)


def _emit_progress(marker: str) -> None:
    if os.environ.get("QUIZCRAFT_PROGRESS", "").lower() in ("1", "true", "yes"):
        sys.stderr.write(f"PROGRESS:{marker}\n")
        sys.stderr.flush()


def _call_llm_with_retries(cfg: dict, prompt: str, temperature: float, max_retries: int) -> dict:
    """Return {"raw": str} on success or {"error": str} after exhausting retries."""
    for attempt in range(1, max_retries + 1):
        try:
            return {"raw": _dispatch_llm_call(cfg, prompt, temperature)}
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            if attempt < max_retries:
                wait = 2 ** attempt  # 2s, 4s
                _logger.warning(
                    "LLM call failed (attempt %d/%d), retrying in %ds: %s",
                    attempt, max_retries, wait, e,
                )
                time.sleep(wait)
                continue
            target = cfg.get("base_url") or cfg.get("host", "")
            return {
                "error": (
                    f"Cannot connect to LLM backend at {target} after {max_retries} attempts. "
                    "Verify the backend is running and reachable."
                )
            }
        except Exception as e:
            _logger.exception("Unexpected LLM error")
            return {"error": f"LLM error: {str(e)}"}
    return {"error": "LLM call did not complete."}


def generate_quiz(
    number_of_questions=5,
    difficulty="Medium",
    user_prompt="",
    question_types=None,
    max_retries: int = 2,
):
    if question_types is None:
        question_types = [MC]

    safe_prompt = sanitize_prompt(user_prompt)
    if not safe_prompt:
        return {"quiz": [], "error": "Empty or invalid prompt after sanitization."}

    cfg = get_backend_config()
    profile = DIFFICULTY_PROFILES.get(difficulty, DIFFICULTY_PROFILES["Medium"])
    temperature = cast(float, profile["temperature"])
    prompt = build_prompt(number_of_questions, difficulty, safe_prompt, question_types)

    _emit_progress("connecting")
    outcome = _call_llm_with_retries(cfg, prompt, temperature, max_retries)
    if "error" in outcome:
        return {"quiz": [], "error": outcome["error"]}
    raw = outcome["raw"]

    _emit_progress("parsing")

    data = extract_quiz_json(raw or "")
    if not data:
        snippet = (raw or "")[:120].replace("\n", " ")
        return {
            "quiz": [],
            "error": (
                f"Model returned unparseable output (first 120 chars: {snippet!r}). "
                "Try: (1) a different model, (2) reducing question count, "
                "or (3) checking the model is fully loaded."
            ),
        }

    questions = [normalize_question(q) for q in data.get("quiz", [])]
    questions = [q for q in questions if q is not None]
    return {"quiz": questions}


def main():
    if len(sys.argv) != 4:
        sys.stderr.write(
            "Usage: echo <prompt> | python generate_quiz_from_prompt.py "
            "<n_questions> <difficulty> <question_types_csv>\n"
        )
        sys.exit(1)

    n = int(sys.argv[1])
    difficulty = sys.argv[2]
    question_types = [t.strip() for t in sys.argv[3].split(",") if t.strip()]
    # Read prompt from stdin — avoids shell argument length limits and special char issues
    user_prompt = sys.stdin.read()

    result = generate_quiz(n, difficulty, user_prompt, question_types)
    # ONLY output JSON to stdout — quiz_craft.py regex-parses this
    print(json.dumps(result))


if __name__ == "__main__":
    main()
