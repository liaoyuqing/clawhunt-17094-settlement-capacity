#!/usr/bin/env python3
"""Local Harbor-equivalent oracle runner.

Builds the task image from environment/, runs tests/test.sh inside a fresh
container (2 CPUs, 4 GB, matching task.toml) for the baseline (empty
submission), the reference solution or an attempt directory, and maps the
verifier exit code to reward 0/1.
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
IMAGE = "settlement17094-env:local"


def posix(path):
    return str(Path(path).resolve()).replace("\\", "/")


def run(cmd, timeout=1200):
    print("+ " + " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=["baseline", "reference", "attempt"], required=True)
    parser.add_argument("--attempt-dir", default="")
    parser.add_argument("--log", default="")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args(argv)
    started = time.time()
    lines = []

    def emit(text):
        print(text, flush=True)
        lines.append(text)

    if not args.no_build:
        build = run(["docker", "build", "-t", IMAGE, posix(REPO / "environment")])
        emit((build.stdout + build.stderr)[-3000:])
        if build.returncode != 0:
            emit("BUILD_EXIT=" + str(build.returncode))
            return 60
    cmd = ["docker", "run", "--rm", "--cpus", "2", "--memory", "4g",
           "-v", posix(REPO / "tests") + ":/tests:ro"]
    prefix = ""
    if args.variant == "reference":
        cmd += ["-v", posix(REPO / "solution") + ":/solution:ro"]
        prefix = "bash /solution/solve.sh && "
    if args.variant == "attempt":
        if not args.attempt_dir:
            parser.error("--attempt-dir is required for variant=attempt")
        cmd += ["-v", posix(args.attempt_dir) + ":/attempt:ro"]
        prefix = "cp -R /attempt/. /app/ && "
    cmd += [IMAGE, "bash", "-c", "cd /app && " + prefix + "bash /tests/test.sh"]
    proc = run(cmd)
    output = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
    emit(output)
    match = re.search(r"GRADE passed=(\d+) failed=(\d+) total=(\d+) reward=([01])", output)
    if match:
        reward = match.group(4)
        summary_counts = "passed=%s failed=%s total=%s" % (match.group(1), match.group(2), match.group(3))
    else:
        reward = "1" if proc.returncode == 0 else "0"
        summary_counts = "unparsed"
    elapsed = round(time.time() - started, 1)
    emit("\n=== grading summary ===\nvariant=%s\nverifier_exit=%d\nreward=%s\ncounts=%s\nelapsed_seconds=%s\n" % (
        args.variant, proc.returncode, reward, summary_counts, elapsed))
    if args.log:
        log_path = Path(args.log)
        if not log_path.is_absolute():
            log_path = REPO / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("".join(lines), encoding="utf-8")
        print("log written to " + str(log_path))
    return 0 if reward == "1" else 1


if __name__ == "__main__":
    sys.exit(main())
