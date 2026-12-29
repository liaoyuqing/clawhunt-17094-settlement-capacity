#!/usr/bin/env python3
"""Grade a blind-trial attempt directory with the hidden verifier.

Thin wrapper over scripts/grade.py: the attempt tree is mounted read-only and
copied over the baseline /app inside a fresh container (no image rebuild).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grade  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempt-dir", required=True)
    parser.add_argument("--log", default="")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    argv = ["--variant", "attempt", "--attempt-dir", args.attempt_dir]
    if args.log:
        argv += ["--log", args.log]
    if args.no_build:
        argv.append("--no-build")
    return grade.main(argv)


if __name__ == "__main__":
    sys.exit(main())
