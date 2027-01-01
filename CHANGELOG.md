# Changelog

## [Unreleased]
### Changed
- Refreshed Ollama model lineup to current library: added `gemma3:27b` and `gpt-oss:20b`
  to the comparison table, corrected RAM/size estimates, and aligned all fallback defaults
  to the recommended `qwen3:4b`.

### Fixed
- Docker Compose: the page failed with `Read-only file system: '/app/src/../logs'` because the
  read-only container had no writable log folder. `/app/logs` is now a small tmpfs, and `HOME`
  points to the folder Streamlit writes to.

## [1.0.0] - 2026-04-04
### Added
- Initial public release
- AI quiz generation via local Ollama model (gemma3:4b recommended)
- Multiple Choice, True/False, and Fill in the Blanks question types
- Easy / Medium / Hard difficulty with tuned temperature profiles
- Interactive in-browser quiz mode with scoring
- PDF and TXT download
- Hosted mode with rate limiting (5 quizzes/hour, 15s cooldown)
- Prompt injection protection (20+ abuse patterns)
- Docker Compose setup with self-hosted and hosted profiles
- Cloudflare Tunnel deployment (no open ports)
- 32-test offline unit test suite

### Security
- Gitignored personal deployment configs — added `.example` templates
- Logs directory excluded from version control
