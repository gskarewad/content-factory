#!/usr/bin/env python3
"""Command-line entry point for the AI drama pipeline."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pipeline.preview import run_mock_preview
from pipeline.production import run_production


def main() -> None:
    parser = argparse.ArgumentParser(description="AI drama pipeline")
    subcommands = parser.add_subparsers(dest="command", required=True)
    preview = subcommands.add_parser("preview", help="Create a GPU-free smoke video")
    preview.add_argument("premise")
    preview.add_argument("--seconds", type=int, default=30)
    preview.add_argument("--config", type=Path, default=Path("configs/config.yaml"))
    preview.add_argument("--output-root", type=Path)
    production = subcommands.add_parser("production", help="Create a real Gemini/TTS/GPU video")
    production.add_argument("premise")
    production.add_argument("--seconds", type=int, default=30)
    production.add_argument("--config", type=Path, default=Path("configs/config.yaml"))
    production.add_argument("--output-root", type=Path)
    production.add_argument(
        "--script",
        type=Path,
        help="Use an existing DramaPlan JSON instead of generating one with Gemini",
    )
    args = parser.parse_args()

    runner = run_mock_preview if args.command == "preview" else run_production
    if args.command == "production":
        manifest = runner(
            args.premise,
            args.seconds,
            args.config,
            args.output_root,
            args.script,
        )
    else:
        manifest = runner(args.premise, args.seconds, args.config, args.output_root)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

