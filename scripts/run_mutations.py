#!/usr/bin/env python3
"""Mutation testing of the hidden grading suite (AC3).

Each mutation is a single non-equivalent behavioral change applied to the
reference solution in an isolated copy. The mutated tree is overlaid on /app
in a fresh container and the verifier is run: first the ten fast checks, and
only if all of them pass the capacity check. A mutant is killed when at least
one check fails. `--check` only verifies that every edit anchor matches the
reference source exactly once.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REF = REPO / "solution" / "reference"
TESTS = REPO / "tests"
IMAGE = "settlement17094-env:local"
WORK = REPO / "docs" / "mutants"


def posix(path):
    return str(Path(path).resolve()).replace("\\", "/")


NAIVE_SEED = '''package store

import (
\t"context"
\t"database/sql"

\t"example.com/settlement/internal/model"
)

func SeedNaive(ctx context.Context, db *sql.DB, accounts int, balance int64) error {
\tif _, err := db.ExecContext(ctx, "TRUNCATE receipts, applied_txs, anchors, batches, frozen_accounts, balances, accounts"); err != nil {
\t\treturn err
\t}
\tfor i := 1; i <= accounts; i++ {
\t\tid := AccountID(i)
\t\tif _, err := db.ExecContext(ctx, "INSERT INTO accounts(account_id, last_nonce) VALUES ($1, -1)", id); err != nil {
\t\t\treturn err
\t\t}
\t\tfor a := 0; a < model.NumAssets; a++ {
\t\t\tif _, err := db.ExecContext(ctx, "INSERT INTO balances(account_id, asset, amount) VALUES ($1, $2, $3)", id, a, balance); err != nil {
\t\t\t\treturn err
\t\t\t}
\t\t}
\t}
\tif _, err := db.ExecContext(ctx, "INSERT INTO accounts(account_id, last_nonce) VALUES ($1, -1)", model.Treasury); err != nil {
\t\treturn err
\t}
\tfor a := 0; a < model.NumAssets; a++ {
\t\tif _, err := db.ExecContext(ctx, "INSERT INTO balances(account_id, asset, amount) VALUES ($1, $2, 0)", model.Treasury, a); err != nil {
\t\t\treturn err
\t\t}
\t}
\treturn nil
}
'''

ROW_RECEIPTS = '''func WriteReceipts(ctx context.Context, db *sql.DB, receipts []model.Receipt) error {
\tfor _, r := range receipts {
\t\tif _, err := db.ExecContext(ctx, "INSERT INTO receipts (batch_id, seq, tx_id, status, asset, amount, fee, from_account, to_account, nonce) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
\t\t\tr.BatchID, r.Seq, r.TxID, r.Status, r.Asset, r.Amount, r.Fee, r.From, r.To, r.Nonce); err != nil {
\t\t\treturn err
\t\t}
\t}
\treturn nil
}

'''

MUTATIONS = [
    {"id": "M01", "file": "internal/settle/engine.go", "description": "fees are debited from the sender but never credited to treasury",
     "non_equivalent": "per-asset supply is no longer conserved after any tx with fee > 0",
     "edits": [("delta[model.BalanceKey{Account: model.Treasury, Asset: tx.Asset}] += tx.Fee", "delta[model.BalanceKey{Account: model.Treasury, Asset: tx.Asset}] += 0")]},
    {"id": "M02", "file": "internal/settle/engine.go", "description": "fee is not debited from the sender",
     "non_equivalent": "sender pays only the amount, so fee < 0 in accounting terms and treasury is over-credited",
     "edits": [("cost := tx.Amount + tx.Fee", "cost := tx.Amount")]},
    {"id": "M03", "file": "internal/settle/engine.go", "description": "int64 overflow guard on amount+fee removed",
     "non_equivalent": "amount=MaxInt64 with fee=1 is classified by arithmetic instead of INVALID_TX",
     "edits": [(" || tx.Amount > math.MaxInt64-tx.Fee {", " {")]},
    {"id": "M04", "file": "internal/settle/engine.go", "description": "nonce replay (nonce < expected) is accepted",
     "non_equivalent": "a replayed sender nonce is applied and rewrites the nonce cursor backwards",
     "edits": [("if tx.Nonce < expected {", "if tx.Nonce < expected && false {")]},
    {"id": "M05", "file": "internal/settle/engine.go", "description": "nonce gap (nonce > expected) is accepted",
     "non_equivalent": "sender nonces may skip values and still settle",
     "edits": [("if tx.Nonce > expected {", "if tx.Nonce > expected && false {")]},
    {"id": "M06", "file": "internal/settle/engine.go", "description": "sender nonce cursors are not persisted",
     "non_equivalent": "a second batch accepts nonce 0 again instead of requiring continuity",
     "edits": [("NewNonce:        lastNonce,", "NewNonce:        map[string]int64{},")]},
    {"id": "M07", "file": "internal/settle/engine.go", "description": "duplicate tx ids are accepted",
     "non_equivalent": "a reused tx id (already applied or earlier in the batch) is settled twice",
     "edits": [("if _, dup := seen[tx.TxID]; dup {", "if _, dup := seen[tx.TxID]; dup && false {")]},
    {"id": "M08", "file": "internal/settle/engine.go", "description": "duplicate batch ids are re-executed instead of rejected as DUPLICATE_BATCH",
     "non_equivalent": "replaying a committed batch id no longer yields all DUPLICATE_BATCH receipts and re-enters the write path",
     "edits": [
         ("internal/settle/engine.go", "if exists {\n\t\tfor i := range receipts {", "if exists && false {\n\t\tfor i := range receipts {"),
         ("internal/store/pg.go", "if exists > 0 {\n\t\treturn ErrDuplicateBatch\n\t}", "if exists > 0 {\n\t\t_, _ = tx.ExecContext(ctx, \"DELETE FROM batches WHERE batch_id = $1\", w.BatchID)\n\t}"),
         ("internal/store/pg.go", "INSERT INTO applied_txs (tx_id, batch_id, seq) SELECT tx_id, batch_id, seq FROM tmp_applied", "INSERT INTO applied_txs (tx_id, batch_id, seq) SELECT tx_id, batch_id, seq FROM tmp_applied ON CONFLICT (tx_id) DO NOTHING"),
     ]},
    {"id": "M09", "file": "internal/settle/engine.go", "description": "frozen sender check removed",
     "non_equivalent": "a frozen sender can still submit and settle transactions",
     "edits": [("if _, ok := frozen[tx.From]; ok {", "if _, ok := frozen[tx.From]; ok && false {")]},
    {"id": "M10", "file": "internal/settle/engine.go", "description": "frozen accounts persisted in the database are ignored (header list still honoured)",
     "non_equivalent": "an account frozen in a previous call can transact in a later batch",
     "edits": [("for k := range state.Frozen {\n\t\tfrozen[k] = struct{}{}\n\t}", "for k := range map[string]struct{}{} {\n\t\tfrozen[k] = struct{}{}\n\t}")]},
    {"id": "M11", "file": "internal/model/model.go", "description": "Merkle leaf drops the fee field",
     "non_equivalent": "anchored root no longer commits to the fee of receipts (two different batches can share a root)",
     "edits": [("return fmt.Sprintf(\"%d|%s|%s|%d|%d|%d\", r.Seq, r.TxID, r.Status, r.Asset, r.Amount, r.Fee)", "return fmt.Sprintf(\"%d|%s|%s|%d|%d\", r.Seq, r.TxID, r.Status, r.Asset, r.Amount)")]},
    {"id": "M12", "file": "internal/store/pg.go", "description": "anchor row is not inserted for a settled batch",
     "non_equivalent": "balances and receipts change but no Merkle anchor is recorded",
     "edits": [("\tif _, err := tx.ExecContext(ctx, \"INSERT INTO anchors (height, batch_id, merkle_root) SELECT COALESCE(MAX(height), 0) + 1, $1, $2 FROM anchors\", w.BatchID, w.MerkleRoot); err != nil {\n\t\treturn err\n\t}\n", "")]},
    {"id": "M13", "file": "cmd/settle/main.go", "description": "seed falls back to per-row autocommit inserts (capacity regression only)",
     "non_equivalent": "identical final rows, but 400k+ single-row commits exceed the seed time budget",
     "edits": [("store.Seed(ctx, db, *accounts, *balance)", "store.SeedNaive(ctx, db, *accounts, *balance)")],
     "add_files": {"internal/store/naive_seed.go": NAIVE_SEED}},
    {"id": "M14", "file": "internal/settle/engine.go", "description": "amount+fee is computed through float64",
     "non_equivalent": "amounts above 2^53 lose integer precision, breaking conservation and boundaries",
     "edits": [("cost := tx.Amount + tx.Fee", "cost := int64(float64(tx.Amount) + float64(tx.Fee))")]},
    {"id": "M15", "file": "internal/settle/engine.go", "description": "self-transfer (from == to) is allowed",
     "non_equivalent": "a self-transfer tx becomes APPLIED instead of INVALID_TX",
     "edits": [("tx.From == tx.To ||\n\t\t\t", "")]},
    {"id": "M16", "file": "internal/settle/engine.go", "description": "treasury is allowed as sender",
     "non_equivalent": "treasury-originated tx is classified INSUFFICIENT_FUNDS/APPLIED instead of INVALID_TX",
     "edits": [("tx.From == model.Treasury || ", "")]},
    {"id": "M17", "file": "internal/settle/engine.go", "description": "insufficient-funds boundary accepts spending the entire balance plus one",
     "non_equivalent": "exact-balance spend is rejected (cur <= cost), a boundary bug",
     "edits": [("if cur < cost {", "if cur <= cost {")]},
    {"id": "M18", "file": "cmd/settle/main.go", "description": "receipts are written in reverse seq order",
     "non_equivalent": "output file order no longer matches input position",
     "edits": [("\t\tfor _, r := range res.Receipts {", "\t\tfor ri := len(res.Receipts) - 1; ri >= 0; ri-- {\n\t\t\tr := res.Receipts[ri]")]},
    {"id": "M19", "file": "internal/store/pg.go", "description": "receipts written one autocommit INSERT per row instead of one batched COPY tx (capacity regression only)",
     "non_equivalent": "identical rows, but 100k commits blow the 300-commit budget and slow settle",
     "between": ("internal/store/pg.go", "func WriteReceipts(", "type BatchRow struct", ROW_RECEIPTS)},
]


def apply_mutation(mut, target):
    """Copy REF to target and apply one mutation; raise on anchor mismatches."""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(REF, target)
    report = []
    if "between" in mut:
        rel, start, end, replacement = mut["between"]
        path = target / rel
        text = path.read_text(encoding="utf-8")
        a = text.index(start)
        b = text.index(end)
        if a >= b:
            raise RuntimeError("bad region anchors")
        path.write_text(text[:a] + replacement + text[b:], encoding="utf-8")
        report.append({"file": rel, "region": [start, end]})
    for edit in mut.get("edits", []):
        if len(edit) == 3:
            rel, old, new = edit
        else:
            rel = mut["file"]
            old, new = edit
        path = target / rel
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count != 1:
            raise RuntimeError("edit anchor matched %d times in %s: %r" % (count, rel, old[:80]))
        path.write_text(text.replace(old, new), encoding="utf-8")
        report.append({"file": rel, "old": old[:100], "new": new[:100]})
    for rel, content in mut.get("add_files", {}).items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        report.append({"file": rel, "added": True})
    return report


def run_stage(mut_dir, selection, timeout):
    inner = ("cp -R /mut/. /app/ && bash /app/scripts/start-db.sh >/dev/null 2>&1 && "
             "SETTLEMENT_CHECKS=" + selection + " python3 /tests/verifier.py")
    cmd = ["docker", "run", "--rm", "--cpus", "2", "--memory", "4g",
           "-v", posix(TESTS) + ":/tests:ro", "-v", posix(mut_dir) + ":/mut:ro",
           IMAGE, "bash", "-c", inner]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    output = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
    passed, failed = [], []
    for line in output.splitlines():
        if line.startswith("PASS test_"):
            passed.append(line.split()[1])
        elif line.startswith("FAIL test_"):
            failed.append(line.split()[1].rstrip(":"))
    return proc.returncode, passed, failed, output


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--log", default="")
    args = parser.parse_args(argv)
    if args.check:
        for mut in MUTATIONS:
            apply_mutation(mut, WORK / mut["id"])
        print("all %d mutant anchors match exactly once" % len(MUTATIONS))
        return 0
    results = []
    transcript = []
    started = time.time()
    for mut in MUTATIONS:
        if args.only and mut["id"] not in args.only.split(","):
            continue
        target = WORK / mut["id"]
        apply_mutation(mut, target)
        rc, passed, failed, output = run_stage(target, "fast", timeout=600)
        stage = "fast"
        if not failed:
            rc2, passed2, failed2, output2 = run_stage(target, "capacity", timeout=900)
            stage = "capacity"
            passed, failed = passed2, failed2
            output = output + "\n--- capacity stage ---\n" + output2
        killed = bool(failed)
        row = {"id": mut["id"], "file": mut.get("file", mut.get("between", ["", ""])[0]),
               "description": mut["description"], "non_equivalent_reason": mut["non_equivalent"],
               "stage": stage, "ran_checks": passed, "failed_checks": failed, "killed": killed,
               "verifier_exit": rc, "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        results.append(row)
        transcript.append("### %s %s\nfile=%s\nstage=%s\nkilled=%s\nfailed=%s\n" % (
            mut["id"], "KILLED" if killed else "SURVIVED", row["file"], stage, killed, failed))
        transcript.append(output[-6000:])
        print("%s killed=%s stage=%s failed=%s" % (mut["id"], killed, stage, failed), flush=True)
    killed_count = sum(1 for r in results if r["killed"])
    out_jsonl = REPO / "docs" / "ac3-mutation.jsonl"
    out_jsonl.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in results), encoding="utf-8")
    summary = "MUTATION_SCORE %d/%d killed in %.1fs\n" % (killed_count, len(results), time.time() - started)
    print(summary, flush=True)
    transcript.append(summary)
    if args.log:
        log_path = Path(args.log)
        if not log_path.is_absolute():
            log_path = REPO / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("\n".join(transcript), encoding="utf-8")
    return 0 if killed_count == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())