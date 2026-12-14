# Security Policy

## Supported versions

QuizCraft is developed on a rolling basis; security fixes land on the `main`
branch and in the latest release. Only the most recent release line is
supported.

| Version | Supported |
|---------|-----------|
| latest `main` / newest release | ✅ |
| older releases | ❌ |

The project targets **Python 3.14** and keeps its dependency tree hash-pinned
(`requirements.lock`) and continuously scanned (`pip-audit`, CodeQL, and
Renovate). See the "Staying up to date & secure" section of the
[README](README.md) for the automated tooling.

## Reporting a vulnerability

**Please do not open a public issue for security problems.**

Report privately through either channel:

1. **GitHub Security Advisories** — on the repository, go to the **Security**
   tab → **Report a vulnerability** (GitHub private vulnerability reporting).
2. **Email** — nimzshafie@gmail.com with the subject line `QuizCraft security`.

Please include:

- a description of the issue and its impact,
- the affected file(s), endpoint, or configuration,
- reproduction steps or a proof of concept, and
- any suggested remediation.

You can expect an acknowledgement within a few days. Once a fix is available,
we will coordinate disclosure and credit reporters who wish to be named.

## Scope and expectations

QuizCraft is designed primarily for **personal, self-hosted use**, and all
network-facing protections are off by default (see the README security
section). When assessing a report, note that:

- A self-hosted instance with no `API_KEY`, `HOSTED_MODE`, or reverse proxy is
  **intentionally** unauthenticated and unthrottled — that is the documented
  default for local use, not a vulnerability.
- The LLM backend URL (`OLLAMA_HOST`, `OPENAI_API_BASE`, …) is
  operator-configured, not user-supplied; the built-in SSRF guard
  (`_validate_backend_url`) covers cloud-metadata and link-local targets.
- Do **not** perform testing against the hosted demo at
  `quizcraft.shafie.org` or any third-party backend. Reproduce locally.

Thank you for helping keep QuizCraft and its users safe.
