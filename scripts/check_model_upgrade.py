#!/usr/bin/env python3
"""Check whether a better local Ollama model exists in the same resource range.

The project's default local backend is a small (~2.5 GB, 4B-class) Ollama model.
Newer checkpoints of the same size class ship regularly. This script:

  1. Reads the configured model from config.ini.
  2. Reads candidate models + a resource ceiling from scripts/model_registry.json.
  3. Fetches each candidate's real on-disk size from the Ollama registry
     (registry.ollama.ai, no auth) and drops any candidate that exceeds the
     ceiling — this is the "same resource range" gate, backed by live data.
  4. Picks the highest-`rank` candidate that fits.
  5. Compares it to the configured model. With --apply, rewrites config.ini.

Quality ranking is curated (the registry has no benchmark API); the resource
gate is measured. Stdlib only — no third-party dependencies, so the GitHub
Action needs nothing but Python.

Exit codes: 0 = no change needed, 10 = an upgrade is available (useful for CI
gating without --apply), 1 = error.
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

REGISTRY = "https://registry.ollama.ai/v2/library"
MANIFEST_ACCEPT = "application/vnd.docker.distribution.manifest.v2+json"
GB = 1024 ** 3

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config.ini"
DEFAULT_REGISTRY = Path(__file__).resolve().parent / "model_registry.json"


def read_configured_model(config_path: Path) -> str:
    cfg = configparser.ConfigParser()
    if not cfg.read(config_path):
        raise SystemExit(f"error: cannot read config file: {config_path}")
    return cfg.get("OLLAMA_DETAILS", "model_name", fallback="").strip()


def fetch_manifest_size_bytes(pull_name: str, tag: str) -> int | None:
    """Return the summed layer size for library/<repo>/manifests/<tag>, or None."""
    repo = pull_name.split(":", 1)[0]
    url = f"{REGISTRY}/{repo}/manifests/{tag}"
    req = urllib.request.Request(url, headers={"Accept": MANIFEST_ACCEPT})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (fixed https host)
            manifest = json.load(resp)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
        print(f"  ! {pull_name}: manifest lookup failed ({exc})", file=sys.stderr)
        return None
    layers = manifest.get("layers", [])
    config_layer = manifest.get("config", {})
    total = sum(int(layer.get("size", 0)) for layer in layers)
    total += int(config_layer.get("size", 0))
    return total or None


def evaluate(registry: dict) -> list[dict]:
    """Return candidates annotated with size and whether they fit the ceiling."""
    ceiling_gb = float(registry["resource_ceiling_gb"])
    results = []
    for cand in registry["candidates"]:
        size = fetch_manifest_size_bytes(cand["pull"], cand["tag"])
        size_gb = round(size / GB, 2) if size else None
        fits = size_gb is not None and size_gb <= ceiling_gb
        results.append({**cand, "size_gb": size_gb, "fits": fits})
    return results


def pick_best(candidates: list[dict]) -> dict | None:
    eligible = [c for c in candidates if c["fits"]]
    if not eligible:
        return None
    return max(eligible, key=lambda c: c["rank"])


def apply_to_config(config_path: Path, new_model: str, size_gb: float | None) -> None:
    """Rewrite model_name and the recommendation comment in config.ini in place."""
    text = config_path.read_text(encoding="utf-8")
    size_note = f"~{size_gb} GB" if size_gb else "same resource range"
    text = re.sub(
        r"^# Recommended:.*$",
        f"# Recommended: {new_model} (auto-selected best in-range model, {size_note})",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^# Pull with:.*$",
        f"# Pull with: ollama pull {new_model}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^model_name\s*=.*$",
        f"model_name = {new_model}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    config_path.write_text(text, encoding="utf-8")


def write_github_output(changed: bool, current: str, best: dict | None) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    model = best["pull"] if best else current
    size = best["size_gb"] if best else ""
    with open(out_path, "a", encoding="utf-8") as fh:
        fh.write(f"changed={'true' if changed else 'false'}\n")
        fh.write(f"current_model={current}\n")
        fh.write(f"recommended_model={model}\n")
        fh.write(f"recommended_size_gb={size}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument(
        "--apply", action="store_true",
        help="Rewrite config.ini if a better in-range model is found.",
    )
    args = parser.parse_args()

    registry = json.loads(args.registry.read_text(encoding="utf-8"))
    current = read_configured_model(args.config)
    ceiling = registry["resource_ceiling_gb"]

    print(f"Configured model : {current or '(none)'}")
    print(f"Resource ceiling : {ceiling} GB")
    print("Evaluating candidates (live sizes from registry.ollama.ai):")
    candidates = evaluate(registry)
    for c in sorted(candidates, key=lambda x: -x["rank"]):
        size = f"{c['size_gb']} GB" if c["size_gb"] else "unknown"
        gate = "ok" if c["fits"] else "OVER CEILING / unavailable"
        print(f"  rank {c['rank']:>3}  {c['pull']:<28} {size:>9}  [{gate}]")

    best = pick_best(candidates)
    if best is None:
        print("\nNo candidate fit the resource ceiling (registry unreachable?).")
        write_github_output(False, current, None)
        return 1

    print(f"\nBest in-range model: {best['pull']} ({best['size_gb']} GB)")
    print(f"  {best['notes']}")

    if best["pull"] == current:
        print("\nAlready on the best in-range model. No change needed.")
        write_github_output(False, current, best)
        return 0

    print(f"\nUpgrade available: {current} -> {best['pull']}")
    if args.apply:
        apply_to_config(args.config, best["pull"], best["size_gb"])
        print(f"Applied to {args.config}")
    else:
        print("Run with --apply to update config.ini.")
    write_github_output(True, current, best)
    return 10


if __name__ == "__main__":
    sys.exit(main())
