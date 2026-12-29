# Reproducing and reviewing this task

All commands run from the repository root. Host requirements: Docker plus Python 3.11+.

## 1. Build the image

```bash
docker build -t settlement17094-env:local environment
```

First build downloads `golang:1.22-bookworm` (Go toolchain copied into the final image)
and `postgres:16-bookworm`; then installs `git`, `make`, `python3`, `ca-certificates`,
`procps`, `time` and initialises a PostgreSQL cluster at build time. Build output is
recorded in `docs/evidence/ac1-build.log`. The image contains `/app` (starter module),
`/logs/verifier`, and `SETTLEMENT_DSN` pointing at the unix socket in `/var/run/postgresql`.

## 2. Run the hidden verifier (reference / baseline)

```bash
python scripts/grade.py --variant reference --no-build --log docs/evidence/ac2-reference.log
python scripts/grade.py --variant baseline  --no-build --log docs/evidence/ac2-baseline.log
```

`grade.py` starts a disposable container with 2 CPUs and 4 GB, mounts `tests/` at `/tests`
and (for reference) `solution/` at `/solution`, applies `solution/solve.sh`, starts
PostgreSQL with `bash /app/scripts/start-db.sh` inside `tests/test.sh`, then runs
`python3 /tests/verifier.py`. Expected: reference `GRADE passed=11 failed=0 total=11 reward=1`,
baseline `GRADE passed=1 failed=10 total=11 reward=0`.

`tests/test.sh` writes `/logs/verifier/reward.txt` and prints `verifier_exit=<code>`; the
container is removed afterwards, so the host log is the durable copy.

## 3. Run the verifier stages manually

```bash
docker run --rm --cpus 2 --memory 4g -v "$PWD/tests:/tests:ro" settlement17094-env:local \
  bash -c "cd /app && bash /app/scripts/start-db.sh && SETTLEMENT_CHECKS=fast python3 /tests/verifier.py"
```

`SETTLEMENT_CHECKS` accepts `all` (default), `fast` (checks 01–10) or `capacity` (checks 01 and 11).
Inside the container the DSN is already exported; `psql "$SETTLEMENT_DSN"` is not used by the
verifier (it passes connection fields individually) — use `psql -h /var/run/postgresql -U settlement settlement`.

## 4. Mutation testing

```bash
python scripts/run_mutations.py --check
python scripts/run_mutations.py --log docs/evidence/ac3-mutation-run.log
```

Each mutant copies `solution/reference` into `docs/mutants/<ID>`, applies one edit, overlays it
on `/app` in a fresh container, runs the fast checks and only if they all pass the capacity check.
Expected: `all 19 mutant anchors match exactly once` and `MUTATION_SCORE 19/19 killed`.

## 5. Trial attempt and anti-cheat audit

```bash
python scripts/grade_attempt.py --attempt-dir ../trial/17094/attempt --no-build \
  --log docs/ac5-trial/grading.log
python docs/audit_trial.py --trial-dir docs/ac5-trial --baseline environment/settlement \
  --tests-dir tests --patch docs/ac5-trial/patch.diff --grading-log docs/ac5-trial/grading.log \
  --hashes docs/ac5-trial/tests-sha256.json --out docs/ac5-audit.txt
```

The trial workspace is outside the repository; `docs/ac5-trial/patch.diff` contains the
attempt changes relative to the baseline (application code only). The audit expects
`verdict=PASS`. Token usage is not exposed by the running harness and is recorded as `null`.

## 6. Traceability

```bash
python docs/check_trace.py
```

Verifies six milestones (M0–M5) covering H0–H72 contiguously, valid dependency ordering,
non-empty checkpoints and that every referenced evidence file exists. Expected output has
`"ok": true` and `problems: []`; recorded in `docs/evidence/ac4-check-trace.log`.

## 7. Database notes

- Server: PostgreSQL 16.16 from `postgres:16-bookworm`, cluster initialised at image build,
  `listen_addresses = ''`, socket directory `/var/run/postgresql`.
- Role and database: `settlement` (trust auth locally); `start-db.sh` is idempotent.
- Tables are created by `settle migrate`; each verifier check starts from a fresh schema.
- The verifier reads `xact_commit` from `pg_stat_database` for the settlement database to
  measure the transaction budget; it also runs the CLI under `/usr/bin/time -v` for peak RSS.

## 8. Known limits of the local harness

- The Harbor CLI is not installed on the delivery host; `scripts/grade.py` reproduces the
  container lifecycle (image, `/app`, `/tests`, `/solution`, `/logs/verifier/reward.txt`)
  with Docker directly, matching `task.toml` resources.
- `task.toml` follows the Harbor v1 layout used by sibling deliveries; if a newer Harbor
  release requires extra fields, only metadata needs adapting.
- Peak RSS from `/usr/bin/time -v` is a process-level maximum; the limit has a wide margin.
