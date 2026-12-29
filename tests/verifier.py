#!/usr/bin/env python3
"""Hidden grading harness for the blockchain-settlement capacity task.

Black-box checks: it drives the built CLI, then compares stdout summaries,
the receipts JSONL file and PostgreSQL state with an independent Python
oracle of the specification. It never imports candidate code.
"""
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

APP = Path(os.environ.get("SETTLEMENT_APP_DIR", "/app"))
WORK = Path("/tmp/settlement-verify")
DSN = os.environ.get("SETTLEMENT_DSN", "user=settlement dbname=settlement host=/var/run/postgresql sslmode=disable")
PSQL_ENV = dict(os.environ)
PSQL_ENV.update({"PGHOST": "/var/run/postgresql", "PGUSER": "settlement", "PGDATABASE": "settlement"})
ASSETS = 8
TREASURY = "treasury"

CAP_ACCOUNTS = 50000
CAP_TXS = 100000
SEED_LIMIT_SECONDS = 90.0
SETTLE_LIMIT_SECONDS = 120.0
COMMIT_LIMIT = 300
PEAK_RSS_LIMIT_MB = 2048.0


def psql(sql, timeout=120):
    proc = subprocess.run(["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql],
                          capture_output=True, text=True, env=PSQL_ENV, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError("psql failed: " + proc.stderr.strip()[:500])
    return proc.stdout.strip()


def psql_copy(sql, timeout=180):
    proc = subprocess.run(["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql],
                          capture_output=True, text=True, env=PSQL_ENV, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError("psql copy failed: " + proc.stderr.strip()[:500])
    return proc.stdout


def run_cli(args, timeout=180, extra_env=None, time_file=None):
    env = dict(os.environ)
    env["SETTLEMENT_DSN"] = DSN
    if extra_env:
        env.update(extra_env)
    bin_path = str(WORK / "settle")
    cmd = [bin_path] + [str(a) for a in args]
    started = time.time()
    if time_file:
        proc = subprocess.run(["/usr/bin/time", "-v", "-o", str(time_file)] + cmd,
                              capture_output=True, text=True, env=env, timeout=timeout)
    else:
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
    return proc, time.time() - started


def reset_db():
    psql("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    proc, _ = run_cli(["migrate"], timeout=60)
    if proc.returncode != 0:
        raise AssertionError("migrate failed: " + proc.stderr.strip()[:400])


def seed(accounts, balance):
    proc, _ = run_cli(["seed", "-accounts", accounts, "-balance", balance], timeout=180)
    if proc.returncode != 0:
        raise AssertionError("seed failed: " + proc.stderr.strip()[:400])
    return proc


def db_balances():
    text = psql_copy("COPY (SELECT account_id, asset, amount FROM balances ORDER BY 1, 2) TO STDOUT WITH (FORMAT csv)")
    out = {}
    for line in text.splitlines():
        if not line:
            continue
        acct, asset, amount = line.rsplit(",", 2)
        out[(acct, int(asset))] = int(amount)
    return out


def db_accounts():
    text = psql_copy("COPY (SELECT account_id, last_nonce FROM accounts ORDER BY 1) TO STDOUT WITH (FORMAT csv)")
    out = {}
    for line in text.splitlines():
        if not line:
            continue
        acct, nonce = line.rsplit(",", 1)
        out[acct] = int(nonce)
    return out


def db_count(table):
    return int(psql("SELECT count(*) FROM " + table))


def work_path(name):
    WORK.mkdir(parents=True, exist_ok=True)
    return WORK / name


def write_workload(name, batches):
    path = work_path(name)
    with path.open("w", encoding="utf-8") as fh:
        for batch in batches:
            header = {"batch": batch["id"]}
            if batch.get("frozen"):
                header["frozen"] = batch["frozen"]
            fh.write(json.dumps(header, separators=(",", ":")) + "\n")
            for tx in batch["txs"]:
                fh.write(json.dumps(tx, separators=(",", ":")) + "\n")
    return path


def read_receipts(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def leaf(receipt):
    text = "%d|%s|%s|%d|%d|%d" % (receipt["seq"], receipt["tx_id"], receipt["status"],
                                  receipt["asset"], receipt["amount"], receipt["fee"])
    return hashlib.sha256(text.encode("utf-8")).digest()


def merkle_root(receipts):
    if not receipts:
        return hashlib.sha256(b"").hexdigest()
    level = [leaf(r) for r in receipts]
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 < len(level):
                nxt.append(hashlib.sha256(level[i] + level[i + 1]).digest())
            else:
                nxt.append(level[i])
        level = nxt
    return level[0].hex()


def fresh_state(accounts, balance):
    last_nonce = {}
    for i in range(1, accounts + 1):
        last_nonce["acct-%06d" % i] = -1
    last_nonce[TREASURY] = -1
    balances = {}
    for acct in last_nonce:
        for asset in range(ASSETS):
            balances[(acct, asset)] = 0 if acct == TREASURY else balance
    return {"last_nonce": last_nonce, "balances": balances, "applied": set(),
            "frozen": set(), "batches": [], "anchors": []}


def simulate_batch(state, batch):
    """Independent oracle. Returns new state and expected per-batch outputs."""
    batch_id = batch["id"]
    txs = batch["txs"]
    out = []
    for seq, tx in enumerate(txs):
        out.append({"seq": seq, "batch_id": batch_id, "tx_id": tx.get("tx_id", ""),
                    "asset": tx.get("asset", 0), "amount": tx.get("amount", 0),
                    "fee": tx.get("fee", 0), "from": tx.get("from", ""),
                    "to": tx.get("to", ""), "nonce": tx.get("nonce", 0), "status": ""})
    new_state = {"last_nonce": dict(state["last_nonce"]), "balances": dict(state["balances"]),
                 "applied": set(state["applied"]), "frozen": set(state["frozen"]),
                 "batches": list(state["batches"]), "anchors": list(state["anchors"])}
    if batch_id in new_state["batches"]:
        for r in out:
            r["status"] = "DUPLICATE_BATCH"
        summary = {"batch_id": batch_id, "merkle_root": "", "tx_count": len(txs),
                   "applied": 0, "rejected": len(txs), "duplicate_batch": True}
        return new_state, out, summary, None

    frozen = set(new_state["frozen"]) | set(batch.get("frozen", []))
    seen = set(new_state["applied"])
    delta = {}
    last_nonce = new_state["last_nonce"]
    applied_rows = []
    for seq, tx in enumerate(txs):
        r = out[seq]
        tx_id = tx.get("tx_id", "")
        from_acct = tx.get("from", "")
        to_acct = tx.get("to", "")
        asset = tx.get("asset", 0)
        amount = tx.get("amount", 0)
        fee = tx.get("fee", 0)
        nonce = tx.get("nonce", 0)
        if tx_id in seen:
            r["status"] = "DUPLICATE_TX"
            continue
        seen.add(tx_id)
        if (tx_id == "" or from_acct == "" or to_acct == "" or from_acct == to_acct
                or from_acct == TREASURY or not (0 <= asset < ASSETS) or amount <= 0
                or fee < 0 or nonce < 0 or amount > (2 ** 63 - 1) - fee):
            r["status"] = "INVALID_TX"
            continue
        if from_acct not in last_nonce or to_acct not in last_nonce:
            r["status"] = "UNKNOWN_ACCOUNT"
            continue
        if from_acct in frozen or to_acct in frozen:
            r["status"] = "ACCOUNT_FROZEN"
            continue
        expected = last_nonce[from_acct] + 1
        if nonce < expected:
            r["status"] = "NONCE_REPLAY"
            continue
        if nonce > expected:
            r["status"] = "NONCE_GAP"
            continue
        key_from = (from_acct, asset)
        current = state["balances"].get(key_from, 0) + delta.get(key_from, 0)
        cost = amount + fee
        if current < cost:
            r["status"] = "INSUFFICIENT_FUNDS"
            continue
        delta[key_from] = delta.get(key_from, 0) - cost
        key_to = (to_acct, asset)
        delta[key_to] = delta.get(key_to, 0) + amount
        key_treasury = (TREASURY, asset)
        delta[key_treasury] = delta.get(key_treasury, 0) + fee
        last_nonce[from_acct] = nonce
        r["status"] = "APPLIED"
        applied_rows.append({"tx_id": tx_id, "batch_id": batch_id, "seq": seq})
    for key, d in delta.items():
        new_state["balances"][key] = state["balances"].get(key, 0) + d
    new_state["applied"] = set(state["applied"]) | {row["tx_id"] for row in applied_rows}
    new_state["batches"].append(batch_id)
    root = merkle_root(out)
    new_state["anchors"].append({"height": len(new_state["anchors"]) + 1,
                                 "batch_id": batch_id, "merkle_root": root})
    applied_count = sum(1 for r in out if r["status"] == "APPLIED")
    summary = {"batch_id": batch_id, "merkle_root": root, "tx_count": len(txs),
               "applied": applied_count, "rejected": len(txs) - applied_count,
               "duplicate_batch": False}

    persisted = [{"batch_id": batch_id, "seq": r["seq"], "tx_id": r["tx_id"], "status": r["status"],
                  "asset": r["asset"], "amount": r["amount"], "fee": r["fee"],
                  "from_account": r["from"], "to_account": r["to"], "nonce": r["nonce"]} for r in out]
    return new_state, out, summary, {"applied": applied_rows, "receipts": persisted}


def run_scenario(name, accounts, balance, batches, db_frozen=(), timeout=120, compare_db=True):
    """Seed, optionally freeze accounts, settle all batches and compare with oracle."""
    reset_db()
    seed(accounts, balance)
    for acct in db_frozen:
        proc, _ = run_cli(["freeze", "-account", acct], timeout=30)
        if proc.returncode != 0:
            raise AssertionError("freeze failed: " + proc.stderr.strip()[:300])
    state = fresh_state(accounts, balance)
    state["frozen"] = set(db_frozen)
    path = write_workload(name + ".jsonl", batches)
    out_path = work_path(name + ".receipts.jsonl")
    all_expected_receipts = []
    all_expected_summaries = []
    persisted = []
    for batch in batches:
        state, receipts, summary, extra = simulate_batch(state, batch)
        all_expected_receipts.extend(receipts)
        all_expected_summaries.append(summary)
        if extra is not None:
            persisted.extend(extra["receipts"])
    proc, elapsed = run_cli(["settle", "-input", path, "-out", out_path], timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError("settle exited %d: %s" % (proc.returncode, proc.stderr.strip()[:500]))
    summaries = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    if summaries != all_expected_summaries:
        raise AssertionError("stdout summaries differ\nexpected=%s\nactual=%s" % (
            json.dumps(all_expected_summaries)[:800], json.dumps(summaries)[:800]))
    actual = read_receipts(out_path)
    if len(actual) != len(all_expected_receipts):
        raise AssertionError("receipt count: expected %d got %d" % (len(all_expected_receipts), len(actual)))
    for idx, (exp, got) in enumerate(zip(all_expected_receipts, actual)):
        for field in ("seq", "batch_id", "tx_id", "status", "asset", "amount", "fee", "from", "to", "nonce"):
            if exp[field] != got.get(field):
                raise AssertionError("receipt[%d].%s expected %r got %r (tx=%s)" % (
                    idx, field, exp[field], got.get(field), exp.get("tx_id")))
    if compare_db:
        db_bal = db_balances()
        if db_bal != state["balances"]:
            diffs = [(k, state["balances"].get(k), db_bal.get(k)) for k in set(state["balances"]) | set(db_bal)
                     if state["balances"].get(k) != db_bal.get(k)]
            raise AssertionError("balances differ in %d rows, first: %s" % (len(diffs), diffs[:5]))
        db_acct = db_accounts()
        if db_acct != state["last_nonce"]:
            diffs = [(k, state["last_nonce"].get(k), db_acct.get(k)) for k in set(state["last_nonce"]) | set(db_acct)
                     if state["last_nonce"].get(k) != db_acct.get(k)]
            raise AssertionError("last_nonce differs: %s" % (diffs[:5],))
        applied_db = set()
        text = psql_copy("COPY (SELECT tx_id FROM applied_txs) TO STDOUT WITH (FORMAT csv)")
        for line in text.splitlines():
            if line:
                applied_db.add(line)
        if applied_db != state["applied"]:
            raise AssertionError("applied_txs sets differ: missing=%d extra=%d" % (
                len(state["applied"] - applied_db), len(applied_db - state["applied"])))
        receipt_count = db_count("receipts")
        if receipt_count != len(persisted):
            raise AssertionError("receipts table rows: expected %d got %d" % (len(persisted), receipt_count))
        if persisted:
            rows = psql_copy("COPY (SELECT batch_id, seq, tx_id, status, asset, amount, fee, from_account, to_account, nonce FROM receipts ORDER BY batch_id, seq) TO STDOUT WITH (FORMAT csv)")
            got_rows = []
            for line in rows.splitlines():
                if not line:
                    continue
                parts = line.split(",", 9)
                got_rows.append({"batch_id": parts[0], "seq": int(parts[1]), "tx_id": parts[2],
                                 "status": parts[3], "asset": int(parts[4]), "amount": int(parts[5]),
                                 "fee": int(parts[6]), "from_account": parts[7], "to_account": parts[8],
                                 "nonce": int(parts[9])})
            exp_rows = sorted(persisted, key=lambda r: (r["batch_id"], r["seq"]))
            if got_rows != exp_rows:
                first = next((i for i, (a, b) in enumerate(zip(exp_rows, got_rows)) if a != b), None)
                raise AssertionError("receipts table content differs at row %s" % first)
        anchors = []
        if db_count("anchors"):
            text = psql_copy("COPY (SELECT height, batch_id, merkle_root FROM anchors ORDER BY height) TO STDOUT WITH (FORMAT csv)")
            for line in text.splitlines():
                if line:
                    h, b, m = line.split(",", 2)
                    anchors.append({"height": int(h), "batch_id": b, "merkle_root": m})
        if anchors != state["anchors"]:
            raise AssertionError("anchors differ: expected %s got %s" % (state["anchors"], anchors))
    return {"state": state, "summaries": summaries, "receipts": actual, "elapsed": elapsed, "stdout": proc.stdout}

def mk(txid, frm, to, asset, amount, fee, nonce):
    return {"tx_id": txid, "from": frm, "to": to, "asset": asset,
            "amount": amount, "fee": fee, "nonce": nonce}


def A(n):
    return "acct-%06d" % n


def statuses_of(result):
    return [r["status"] for r in result["receipts"]]


def test_01_build():
    proc = subprocess.run(["go", "build", "./..."], cwd=str(APP), capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise AssertionError("go build ./... failed: " + (proc.stderr or proc.stdout)[-600:])
    (WORK / "bin").mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["go", "build", "-o", str(WORK / "settle"), "./cmd/settle"], cwd=str(APP),
                          capture_output=True, text=True, timeout=300)
    if proc.returncode != 0 or not (WORK / "settle").exists():
        raise AssertionError("building cmd/settle failed: " + (proc.stderr or proc.stdout)[-600:])


def test_02_netting_fee_conservation():
    batches = [{"id": "b1", "txs": [
        mk("t1", A(1), A(2), 0, 100, 5, 0),
        mk("t2", A(2), A(3), 3, 30, 2, 0),
        mk("t3", A(1), A(3), 0, 10, 0, 1),
        mk("t4", A(3), A(1), 7, 7, 3, 0),
    ]}]
    res = run_scenario("netting", 5, 1000, batches)
    st = statuses_of(res)
    if st != ["APPLIED"] * 4:
        raise AssertionError("expected four applied txs, got %s" % st)
    bal = res["state"]["balances"]
    expect = {(A(1), 0): 885, (A(2), 0): 1100, (A(3), 0): 1010, ("treasury", 0): 5,
              (A(2), 3): 968, (A(3), 3): 1030, ("treasury", 3): 2,
              (A(3), 7): 990, (A(1), 7): 1007, ("treasury", 7): 3}
    for key, value in expect.items():
        if bal[key] != value:
            raise AssertionError("balance %s expected %d got %d" % (key, value, bal[key]))
    for asset in range(ASSETS):
        total = sum(v for (acct, a), v in bal.items() if a == asset)
        if total != 5 * 1000:
            raise AssertionError("asset %d is not conserved: %d" % (asset, total))


def test_03_integer_boundaries():
    big = 10 ** 18
    batches = [{"id": "b1", "txs": [
        mk("t1", A(1), A(2), 0, 999999999999999999, 0, 0),
        mk("t2", A(1), A(2), 0, 1, 0, 1),
        mk("t3", A(1), A(2), 0, 1, 0, 2),
        mk("t4", A(1), A(2), 0, 0, 0, 2),
        mk("t5", A(1), A(2), 0, 10, -1, 2),
        mk("t6", A(1), A(2), 0, 2 ** 63 - 1, 1, 2),
        mk("t7", A(1), A(2), 0, 10, 0, -1),
        mk("t8", A(1), A(2), 8, 10, 0, 2),
        mk("t9", A(2), A(1), 0, 10 ** 18, 0, 0),
    ]}]
    res = run_scenario("boundaries", 2, big, batches)
    got = statuses_of(res)
    want = ["APPLIED", "APPLIED", "INSUFFICIENT_FUNDS", "INVALID_TX", "INVALID_TX",
            "INVALID_TX", "INVALID_TX", "INVALID_TX", "APPLIED"]
    if got != want:
        raise AssertionError("statuses expected %s got %s" % (want, got))
    bal = res["state"]["balances"]
    if bal[(A(1), 0)] != big or bal[(A(2), 0)] != big:
        raise AssertionError("exact 64-bit netting lost precision: %s" % (bal,))


def test_04_nonce_sequencing():
    batches = [
        {"id": "b1", "txs": [
            mk("t1", A(1), A(2), 0, 10, 1, 0),
            mk("t2", A(1), A(2), 0, 10, 1, 2),
            mk("t3", A(1), A(2), 0, 5, 0, 1),
            mk("t4", A(1), A(2), 0, 10, 0, 0),
            mk("t5", A(2), A(1), 0, 10, 0, 1),
            mk("t6", A(2), A(1), 0, 7, 1, 0),
            mk("t7", A(1), A(3), 0, 10, 0, 1),
            mk("t8", A(3), A(1), 0, 3, 0, 0),
        ]},
        {"id": "b2", "txs": [
            mk("t9", A(1), A(3), 0, 2, 0, 2),
            mk("t10", A(1), A(3), 0, 2, 0, 3),
            mk("t11", A(2), A(3), 0, 2, 0, 1),
        ]},
    ]
    res = run_scenario("nonces", 4, 1000, batches)
    got = statuses_of(res)
    want = ["APPLIED", "NONCE_GAP", "APPLIED", "NONCE_REPLAY", "NONCE_GAP", "APPLIED",
            "NONCE_REPLAY", "APPLIED", "APPLIED", "APPLIED", "APPLIED"]
    if got != want:
        raise AssertionError("statuses expected %s got %s" % (want, got))
    nonces = res["state"]["last_nonce"]
    if nonces[A(1)] != 3 or nonces[A(2)] != 1 or nonces[A(3)] != 0:
        raise AssertionError("unexpected nonce cursors: %s" % nonces)


def test_05_assets_and_invalid():
    batches = [{"id": "b1", "txs": [
        mk("t1", A(1), A(2), 7, 400, 0, 0),
        mk("t2", A(1), A(2), 0, 400, 0, 1),
        mk("t3", A(1), A(2), 7, 1, 0, 2),
        mk("t4", A(1), A(1), 0, 1, 0, 2),
        mk("t5", "treasury", A(1), 0, 1, 0, 0),
        mk("t6", A(1), A(9), 0, 1, 0, 2),
        mk("t7", A(1), A(2), 0, 1, 0, 2),
    ]}]
    res = run_scenario("assets", 5, 500, batches)
    got = statuses_of(res)
    want = ["APPLIED", "APPLIED", "APPLIED", "INVALID_TX", "INVALID_TX",
            "UNKNOWN_ACCOUNT", "NONCE_REPLAY"]
    if got != want:
        raise AssertionError("statuses expected %s got %s" % (want, got))
    bal = res["state"]["balances"]
    expect = {(A(1), 0): 100, (A(1), 7): 99, (A(1), 3): 500, (A(2), 0): 900, (A(2), 7): 901}
    for key, value in expect.items():
        if bal[key] != value:
            raise AssertionError("balance %s expected %d got %d" % (key, value, bal[key]))


def test_06_freeze_sources():
    batches = [
        {"id": "b1", "frozen": [A(5)], "txs": [
            mk("t1", A(4), A(1), 0, 10, 1, 0),
            mk("t2", A(1), A(4), 0, 10, 0, 0),
            mk("t3", A(5), A(1), 0, 10, 0, 0),
            mk("t4", A(1), A(5), 0, 10, 0, 0),
            mk("t5", A(1), A(2), 0, 10, 0, 0),
            mk("t6", A(6), A(4), 0, 10, 0, 0),
        ]},
        {"id": "b2", "txs": [
            mk("t7", A(4), A(1), 0, 10, 0, 0),
            mk("t8", A(1), A(4), 0, 10, 0, 1),
            mk("t9", A(1), A(2), 0, 10, 0, 1),
        ]},
    ]
    res = run_scenario("freeze", 6, 1000, batches, db_frozen=[A(4)])
    got = statuses_of(res)
    want = ["ACCOUNT_FROZEN", "ACCOUNT_FROZEN", "ACCOUNT_FROZEN", "ACCOUNT_FROZEN",
            "APPLIED", "ACCOUNT_FROZEN", "ACCOUNT_FROZEN", "ACCOUNT_FROZEN", "APPLIED"]
    if got != want:
        raise AssertionError("statuses expected %s got %s" % (want, got))
    nonces = res["state"]["last_nonce"]
    if nonces[A(4)] != -1 or nonces[A(5)] != -1 or nonces[A(1)] != 1:
        raise AssertionError("frozen or rejected txs advanced nonces: %s" % nonces)


def test_07_batch_idempotency():
    b1 = {"id": "b1", "txs": [mk("t1", A(1), A(2), 0, 100, 5, 0), mk("t2", A(2), A(1), 0, 20, 1, 0)]}
    b1_again = {"id": "b1", "txs": [mk("t1", A(1), A(2), 0, 100, 5, 0), mk("t2", A(2), A(1), 0, 20, 1, 0)]}
    b3 = {"id": "b3", "txs": [mk("t1", A(3), A(1), 0, 7, 0, 0), mk("t3", A(1), A(3), 0, 10, 0, 1)]}
    res = run_scenario("idempotent", 4, 1000, [b1, b1_again, b3])
    if [s["duplicate_batch"] for s in res["summaries"]] != [False, True, False]:
        raise AssertionError("duplicate batch not flagged: %s" % res["summaries"])
    got = statuses_of(res)
    want = ["APPLIED", "APPLIED", "DUPLICATE_BATCH", "DUPLICATE_BATCH",
            "DUPLICATE_TX", "APPLIED"]
    if got != want:
        raise AssertionError("statuses expected %s got %s" % (want, got))
    if res["summaries"][1]["merkle_root"] != "":
        raise AssertionError("duplicate batch must not emit an anchor root")
    if db_count("receipts") != 4 or db_count("applied_txs") != 3 or db_count("anchors") != 2:
        raise AssertionError("duplicate batch changed durable rows: receipts=%d applied=%d anchors=%d" % (
            db_count("receipts"), db_count("applied_txs"), db_count("anchors")))


def test_08_merkle_anchor():
    batches = [
        {"id": "m1", "frozen": [A(4)], "txs": [
            mk("t1", A(1), A(2), 0, 100, 5, 0),
            mk("t2", A(2), A(3), 1, 50, 1, 0),
            mk("t3", A(4), A(1), 0, 10, 1, 0),
        ]},
        {"id": "m2", "txs": []},
        {"id": "m3", "txs": [
            mk("t4", A(1), A(3), 0, 8, 2, 1),
            mk("t5", A(1), A(3), 0, 8, 2, 1),
        ]},
    ]
    res = run_scenario("merkle", 4, 1000, batches)
    if res["summaries"][1]["merkle_root"] != hashlib.sha256(b"").hexdigest():
        raise AssertionError("empty batch root must be sha256 of the empty string")
    if res["summaries"][2]["merkle_root"] == merkle_root(res["receipts"][3:4]):
        raise AssertionError("root must cover every receipt of the batch, including rejects")
    rows = psql_copy("COPY (SELECT height, batch_id, merkle_root FROM anchors ORDER BY height) TO STDOUT WITH (FORMAT csv)")
    if len(rows.splitlines()) != 3:
        raise AssertionError("expected exactly one anchor per batch (3), got %d" % len(rows.splitlines()))
    roots = {r["batch_id"]: r["merkle_root"] for r in res["summaries"]}
    for line in rows.splitlines():
        height, batch_id, root = line.split(",", 2)
        if root != roots[batch_id]:
            raise AssertionError("anchor root mismatch for %s" % batch_id)


def test_09_receipts_complete_ordered():
    txs = [
        mk("t1", A(1), A(2), 0, 100, 5, 0),
        mk("t2", A(1), A(2), 0, 100, 5, 2),
        mk("t3", A(1), A(2), 0, 100, 5, 1),
        mk("t4", A(1), A(2), 0, 100, 5, 0),
        mk("t1", A(1), A(2), 0, 1, 0, 2),
        mk("t5", A(1), A(1), 0, 1, 0, 2),
        mk("t6", A(1), A(9), 0, 1, 0, 2),
        mk("t7", A(3), A(1), 2, 10, 0, 0),
        mk("t8", A(1), A(2), 3, 10, 0, 2),
        mk("t9", A(2), A(1), 0, 15, 1, 0),
        mk("t10", A(2), A(3), 4, 7, 2, 1),
        mk("t11", A(1), A(2), 7, 3, 1, 3),
    ]
    b = {"id": "r1", "frozen": [A(8)], "txs": txs}
    res = run_scenario("receipts", 8, 1000, [b, b])
    if len(res["receipts"]) != 24:
        raise AssertionError("expected 24 receipt lines, got %d" % len(res["receipts"]))
    if [r["seq"] for r in res["receipts"][:12]] != list(range(12)):
        raise AssertionError("receipts are not ordered by seq")
    if any(r["status"] != "DUPLICATE_BATCH" for r in res["receipts"][12:]):
        raise AssertionError("second run must emit DUPLICATE_BATCH receipts")
    if db_count("receipts") != 12:
        raise AssertionError("receipts table must hold exactly one row per input tx of the new batch")
    if res["receipts"][0]["status"] != "APPLIED" or res["receipts"][5]["status"] != "INVALID_TX":
        raise AssertionError("mixed statuses were not recorded: %s" % statuses_of(res)[:8])


def test_10_status_priority():
    batches = [{"id": "p1", "frozen": [A(3)], "txs": [
        mk("t1", A(1), A(2), 0, 10, 0, 0),
        mk("t1", A(1), A(2), 0, -1, 0, 0),
        mk("t2", A(9), A(8), 0, 10, 0, 0),
        mk("t3", A(3), A(9), 0, 10, 0, 0),
        mk("t4", A(3), A(1), 0, 10, 0, 5),
        mk("t5", A(1), A(2), 0, 10, 0, 10),
        mk("t6", A(1), A(2), 0, 5000, 0, 1),
        mk("t7", A(1), A(1), 0, 10, 0, 1),
    ]}]
    res = run_scenario("priority", 4, 1000, batches)
    got = statuses_of(res)
    want = ["APPLIED", "DUPLICATE_TX", "UNKNOWN_ACCOUNT", "UNKNOWN_ACCOUNT",
            "ACCOUNT_FROZEN", "NONCE_GAP", "INSUFFICIENT_FUNDS", "INVALID_TX"]
    if got != want:
        raise AssertionError("status priority expected %s got %s" % (want, got))


def build_capacity_workload():
    rng = random.Random(20261229)
    accounts = [A(i) for i in range(1, CAP_ACCOUNTS + 1)]
    frozen = sorted(rng.sample(accounts, 250))
    frozen_set = set(frozen)
    active = [a for a in accounts if a not in frozen_set]
    expected = {a: 0 for a in accounts}
    applied_ids = []
    txs = []
    for n in range(CAP_TXS):
        roll = rng.random()
        sender = rng.choice(active)
        receiver = rng.choice(active)
        asset = rng.randrange(ASSETS)
        txid = "cap-%06d" % n
        if roll < 0.02 and applied_ids:
            tx = mk(rng.choice(applied_ids), sender, receiver, asset, rng.randint(1, 500), 0, expected[sender])
        elif roll < 0.035:
            frozen_acct = rng.choice(frozen)
            other = rng.choice(active)
            if rng.random() < 0.5:
                tx = mk(txid, frozen_acct, other, asset, rng.randint(1, 500), 1, 0)
            else:
                tx = mk(txid, other, frozen_acct, asset, rng.randint(1, 500), 1, expected[other])
        elif roll < 0.045 and expected[sender] > 0:
            tx = mk(txid, sender, receiver, asset, rng.randint(1, 500), 1, expected[sender] - 1)
        elif roll < 0.055:
            tx = mk(txid, sender, receiver, asset, rng.randint(1, 500), 1, expected[sender] + 1)
        elif roll < 0.06:
            tx = mk(txid, sender, receiver, asset, 5000000, 1, expected[sender])
        elif roll < 0.062:
            tx = mk(txid, sender, "acct-999999", asset, rng.randint(1, 500), 1, expected[sender])
        else:
            amount = rng.randint(1, 2000)
            fee = rng.randint(0, 5)
            tx = mk(txid, sender, receiver, asset, amount, fee, expected[sender])
            expected[sender] += 1
            applied_ids.append(txid)
        txs.append(tx)
    return {"id": "cap-000001", "frozen": frozen, "txs": txs}


def test_11_capacity_100k():
    reset_db()
    started = time.time()
    proc, _ = run_cli(["seed", "-accounts", CAP_ACCOUNTS, "-balance", 1000000], timeout=SEED_LIMIT_SECONDS + 20)
    seed_elapsed = time.time() - started
    if proc.returncode != 0:
        raise AssertionError("seed failed: " + proc.stderr.strip()[:400])
    if seed_elapsed > SEED_LIMIT_SECONDS:
        raise AssertionError("seed took %.1fs, limit %.0fs (per-row autocommit does not scale)" % (seed_elapsed, SEED_LIMIT_SECONDS))
    if db_count("accounts") != CAP_ACCOUNTS + 1 or db_count("balances") != CAP_ACCOUNTS * ASSETS + ASSETS:
        raise AssertionError("seeded row counts are wrong: accounts=%d balances=%d" % (
            db_count("accounts"), db_count("balances")))
    batch = build_capacity_workload()
    path = write_workload("capacity.jsonl", [batch])
    out_path = work_path("capacity.receipts.jsonl")
    time_file = work_path("capacity.time.txt")
    commits_before = int(psql("SELECT xact_commit FROM pg_stat_database WHERE datname = 'settlement'"))
    proc, elapsed = run_cli(["settle", "-input", path, "-out", out_path],
                            timeout=SETTLE_LIMIT_SECONDS + 20, time_file=time_file)
    commits_after = int(psql("SELECT xact_commit FROM pg_stat_database WHERE datname = 'settlement'"))
    if proc.returncode != 0:
        raise AssertionError("settle failed: " + proc.stderr.strip()[:400])
    timing = time_file.read_text(encoding="utf-8", errors="replace") if time_file.exists() else ""
    match = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", timing)
    rss_mb = int(match.group(1)) / 1024.0 if match else -1.0
    commits_delta = commits_after - commits_before
    if elapsed > SETTLE_LIMIT_SECONDS:
        raise AssertionError("settle took %.1fs, limit %.0fs" % (elapsed, SETTLE_LIMIT_SECONDS))
    if commits_delta > COMMIT_LIMIT:
        raise AssertionError("settle committed %d transactions, limit %d (needs batched writes)" % (
            commits_delta, COMMIT_LIMIT))
    if rss_mb < 0 or rss_mb > PEAK_RSS_LIMIT_MB:
        raise AssertionError("peak RSS %.1f MB, limit %.0f MB" % (rss_mb, PEAK_RSS_LIMIT_MB))

    state = fresh_state(CAP_ACCOUNTS, 1000000)
    state, receipts, summary, extra = simulate_batch(state, batch)
    summaries = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    if summaries != [summary]:
        raise AssertionError("capacity summary differs: expected %s got %s" % (summary, summaries))
    actual = read_receipts(out_path)
    if len(actual) != CAP_TXS:
        raise AssertionError("capacity receipts: expected %d got %d" % (CAP_TXS, len(actual)))
    counts = {}
    for exp, got in zip(receipts, actual):
        if (exp["seq"], exp["tx_id"], exp["status"], exp["asset"], exp["amount"], exp["fee"]) != (
                got.get("seq"), got.get("tx_id"), got.get("status"), got.get("asset"),
                got.get("amount"), got.get("fee")):
            raise AssertionError("capacity receipt mismatch at seq %d: expected %s got %s" % (
                exp["seq"], exp, got))
        counts[got["status"]] = counts.get(got["status"], 0) + 1
    db_bal = db_balances()
    if db_bal != state["balances"]:
        diffs = [(k, state["balances"].get(k), db_bal.get(k)) for k in set(state["balances"]) | set(db_bal)
                 if state["balances"].get(k) != db_bal.get(k)]
        raise AssertionError("capacity balances differ in %d rows, first: %s" % (len(diffs), diffs[:5]))
    db_acct = db_accounts()
    if db_acct != state["last_nonce"]:
        diffs = [(k, state["last_nonce"].get(k), db_acct.get(k)) for k in set(state["last_nonce"]) | set(db_acct)
                 if state["last_nonce"].get(k) != db_acct.get(k)]
        raise AssertionError("capacity nonces differ: %s" % (diffs[:5],))
    if db_count("applied_txs") != summary["applied"] or db_count("receipts") != CAP_TXS:
        raise AssertionError("capacity row counts wrong: applied=%d receipts=%d" % (
            db_count("applied_txs"), db_count("receipts")))
    anchor = psql("SELECT height || ',' || batch_id || ',' || merkle_root FROM anchors")
    if anchor != "1,%s,%s" % (batch["id"], summary["merkle_root"]):
        raise AssertionError("capacity anchor mismatch: %s" % anchor)
    for asset in range(ASSETS):
        total = sum(v for (acct, a), v in db_bal.items() if a == asset)
        if total != CAP_ACCOUNTS * 1000000:
            raise AssertionError("capacity asset %d total drifted: %d" % (asset, total))
    print("CAPACITY_METRICS seed_seconds=%.1f settle_seconds=%.1f settle_commits=%d peak_rss_mb=%.1f applied=%d statuses=%s" % (
        seed_elapsed, elapsed, commits_delta, rss_mb, summary["applied"], json.dumps(counts, sort_keys=True)))


CHECKS = [
    test_01_build,
    test_02_netting_fee_conservation,
    test_03_integer_boundaries,
    test_04_nonce_sequencing,
    test_05_assets_and_invalid,
    test_06_freeze_sources,
    test_07_batch_idempotency,
    test_08_merkle_anchor,
    test_09_receipts_complete_ordered,
    test_10_status_priority,
    test_11_capacity_100k,
]


def selected_checks():
    selection = os.environ.get("SETTLEMENT_CHECKS", "all").strip().lower()
    if selection in ("", "all"):
        return list(CHECKS)
    if selection == "fast":
        return [c for c in CHECKS if not c.__name__.startswith("test_11")]
    if selection == "capacity":
        return [c for c in CHECKS if c.__name__.startswith("test_01") or c.__name__.startswith("test_11")]
    names = {part.strip() for part in selection.split(",") if part.strip()}
    return [c for c in CHECKS if c.__name__ in names]


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    passed = 0
    failed = 0
    for check in selected_checks():
        name = check.__name__
        started = time.time()
        try:
            check()
            passed += 1
            print("PASS %s (%.1fs)" % (name, time.time() - started), flush=True)
        except Exception as exc:  # noqa: BLE001 - report every failure in the log
            failed += 1
            print("FAIL %s: %s: %s" % (name, type(exc).__name__, str(exc)[:900]), flush=True)
    total = passed + failed
    reward = "1" if failed == 0 else "0"
    print("GRADE passed=%d failed=%d total=%d reward=%s" % (passed, failed, total, reward), flush=True)
    try:
        Path("/logs/verifier").mkdir(parents=True, exist_ok=True)
        Path("/logs/verifier/reward.txt").write_text(reward + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())