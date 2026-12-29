# Blockchain settlement — performance and capacity engineering (Harbor task)

A single-container Harbor task that asks an agent to turn a naive Go 1.22 batch
ettlement skeleton into a correct, high-throughput settlement engine on
PostgreSQL 16. Reference solution passes the hidden verifier; the untouched
baseline (empty submission) fails it; 19 non-equivalent mutants are all killed.

## Layout

| Path | Purpose |
| --- | --- |
| `task.toml`, `instruction.md` | Harbor v1 metadata and the candidate-facing task statement |
| `environment/Dockerfile` | Go 1.22.12 + PostgreSQL 16.16 + Python 3.11 image (offline at run time) |
| `environment/settlement/` | Starter module (`cmd/settle`, `internal/`, vendored `lib/pq`, `scripts/start-db.sh`) |
| `solution/reference/` | Reference engine (model, Merkle, settlement engine, PostgreSQL store, CLI) |
| `solution/solve.sh` | Copies the reference over `/app` and rebuilds |
| `tests/verifier.py` | Hidden black-box checks plus an independent Python oracle |
| `tests/test.sh` | Verifier entry point, writes `/logs/verifier/reward.txt` |
| `scripts/grade.py` | Local Harbor-equivalent runner for baseline, reference and attempt |
| `scripts/run_mutations.py` | 19 single-point mutants and two-stage kill runner |
| `scripts/grade_attempt.py` | Grades a trial attempt directory with the same verifier |
| `docs/` | Milestones, dependency graph, checkpoints, timeline, mutation/trial evidence, licenses |

## Requirements

- Docker Engine with the `docker` CLI (first build pulls `golang:1.22-bookworm` and `postgres:16-bookworm`).
- Python 3.11+ on the host only for the helper scripts (standard library only).
- No network is needed at run/grading time: Go dependencies are vendored, the database is in the image.

## Quick start

```bash
# 1. Build the task image (Go 1.22.12 + PostgreSQL 16.16)
docker build -t settlement17094-env:local environment

# 2. Reference solution: apply on /app, run the hidden verifier -> reward 1
python scripts/grade.py --variant reference --no-build --log docs/evidence/ac2-reference.log

# 3. Empty submission (baseline): verifier fails -> reward 0
python scripts/grade.py --variant baseline --no-build --log docs/evidence/ac2-baseline.log

# 4. Mutation testing: 19/19 killed
python scripts/run_mutations.py --check
python scripts/run_mutations.py --log docs/evidence/ac3-mutation-run.log

# 5. Traceability checks (6 milestones, H0-H72, evidence files exist)
python docs/check_trace.py
```

`scripts/grade.py` runs the container with `--cpus 2 --memory 4g`, matching `task.toml`.
The inner command is `bash /tests/test.sh`; it prints `GRADE passed=N failed=M total=K reward=0|1`.

## Measured results (2026-12-29, Docker Desktop, 2 CPUs / 4 GB)

- Reference solution: **11 passed, 0 failed, reward=1** (`docs/evidence/ac2-reference.log`).
  Capacity run (final log): seed 2.6 s (limit 90 s), 100,000-tx settle 16.2 s (limit 120 s),
  18 database transactions (limit 300), peak RSS 123 MB (limit 2048 MB); across repeated runs
  seed 2.6–13.3 s, settle 16.2–18.1 s, peak RSS 120–172 MB,
  93,825 applied transactions out of 100,000 with the remaining statuses matching the oracle.
- Empty submission: **1 passed (build only), 10 failed, reward=0** (`docs/evidence/ac2-baseline.log`);
  its per-row seed exceeds the 110 s command timeout.
- Mutation testing: **19/19 killed** in 682.2 s; M13 (per-row seed) and M19 (per-row receipts)
  pass all functional checks and are killed only by the capacity check (`docs/ac3-mutation.jsonl`).
- Traceability: `python docs/check_trace.py` prints `ok: true` (`docs/evidence/ac4-check-trace.log`).
- Blind trial: see `docs/ac5-trial/` and `docs/ac5-audit.txt`; the attempt is graded by the same
  verifier and the audit checks patch scope, hidden-test hashes, log consistency and token honesty.

## Task contract in one screen

- CLI: `settle migrate|seed|freeze|settle|dump`; flags and JSON keys are specified in `instruction.md`.
- Status precedence: `DUPLICATE_TX`, `INVALID_TX`, `UNKNOWN_ACCOUNT`, `ACCOUNT_FROZEN`,
  `NONCE_GAP`/`NONCE_REPLAY`, `INSUFFICIENT_FUNDS`, `APPLIED`.
- Fees: sender pays `amount + fee`, receiver gets `amount`, `treasury` gets `fee` in the same asset.
- Nonce cursor starts at -1 per sender, advances only on applied transactions and persists across batches.
- Frozen accounts come from the batch header and from `frozen_accounts`; batch ids are idempotent.
- Merkle leaf `seq|tx_id|status|asset|amount|fee`, SHA-256, adjacent pair hashing, odd last node promoted;
  one anchor row per new batch with height 1, 2, 3, ...
- Persistence: one transaction commits balances, nonces, applied ids, batch row and anchor; receipts are
  written asynchronously but fully before exit; writes are batched (COPY / set-based DML).

## Acceptance criteria mapping

| AC | Where | Evidence |
| --- | --- | --- |
| AC1 Harbor task environment, reproducible | `task.toml`, `instruction.md`, `environment/`, `tests/test.sh` | `docs/evidence/ac1-build.log`, `docs/evidence/ac2-reference.log` |
| AC2 reference passes, empty fails | `solution/`, `tests/verifier.py` | `docs/evidence/ac2-reference.log`, `docs/evidence/ac2-baseline.log` |
| AC3 mutation testing | `scripts/run_mutations.py` | `docs/ac3-mutation.jsonl`, `docs/mutation-report.md`, `docs/evidence/ac3-mutation-run.log` |
| AC4 milestones, graph, checkpoints | `docs/milestones.md`, `docs/dependency.mmd`, `docs/dependency.svg`, `docs/checkpoints.json`, `docs/timeline.jsonl`, `docs/check_trace.py` | `docs/evidence/ac4-check-trace.log` |
| AC5 model trial and anti-cheat audit | `docs/ac5-trial/`, `docs/audit_trial.py` | `docs/ac5-trial/*`, `docs/ac5-audit.txt`, `docs/evidence/ac5-audit-run.log` |
| AC6 sources and licensing | `LICENSE`, `SOURCES.csv`, `licenses/`, `docs/AI_AUTHORIZATION.md` | same files |

## Reproduce guide

See `docs/REPRODUCE.md` for the full command list, expected output and troubleshooting notes
(container start scripts, DSN, Postgres unix socket, log locations).