# Blockchain settlement — performance and capacity engineering

## Context

You are working in `/app`, a Go 1.22 module named `example.com/settlement`. It is a
blockchain-settlement batch engine backed by PostgreSQL 16. The code you find is a
baseline that only moves the transferred amount between two accounts, one row at a
time. Your job is to turn it into a correct, high-throughput settlement engine that
meets the rules and capacity budgets below. Hidden black-box checks drive the CLI and
compare stdout, the receipts file and PostgreSQL state against an independent oracle.

## Environment

- Go 1.22.12 with module dependencies vendored (`github.com/lib/pq` v1.10.9); work offline.
- PostgreSQL 16.16 is installed in the image. Start it with `bash /app/scripts/start-db.sh`
  (unix-domain socket in `/var/run/postgresql`; role and database `settlement` are created).
- `SETTLEMENT_DSN` is already exported:
  `user=settlement dbname=settlement host=/var/run/postgresql sslmode=disable`.
  Every command accepts `-dsn`; when omitted it uses this environment variable.
- Build: `go build ./...` and `go build -o bin/settle ./cmd/settle`.
- No network, no external services, no paid APIs. All data is synthetic.

## CLI contract (keep commands, flags and JSON keys stable)

```
settle migrate [-dsn DSN]
settle seed    [-accounts N] [-balance B]      default N=50000, B=1000000
settle freeze  -account ID
settle settle  -input FILE.jsonl -out FILE.jsonl
settle dump    -out FILE.json
```

`seed` resets all tables and loads a deterministic genesis state: accounts
`acct-000001` .. `acct-NNNNNN`, plus the account `treasury`; every account holds `B`
in every asset 0..7, `treasury` holds 0 in each asset, and every `last_nonce` is -1.
`migrate` creates the tables listed below. `freeze` inserts an account into
`frozen_accounts`. `settle` processes every batch in the input file, in order.
`dump` writes `{accounts, balances, frozen, applied, batches}` as JSON.

## Workload format (JSONL)

- A header line starts a batch: `{"batch":"b1","frozen":["acct-000007"]}` (`frozen`
  is optional and lists accounts frozen for this batch only).
- Every following line until the next header is one transaction:
  `{"tx_id":"t1","from":"acct-000001","to":"acct-000002","asset":0,"amount":100,"fee":5,"nonce":0}`.
- `seq` is the 0-based position of a transaction inside its batch.

## Settlement rules (status precedence is exactly this order)

1. `DUPLICATE_TX` — `tx_id` was already applied in an earlier batch, or appeared on an
   earlier transaction line of the same batch (whatever that earlier line became).
   Otherwise remember this `tx_id` for later lines.
2. `INVALID_TX` — empty id/from/to, `from == to`, `from == "treasury"`, asset outside
   0..7, amount <= 0, fee < 0, nonce < 0, or `amount > MaxInt64 - fee`.
3. `UNKNOWN_ACCOUNT` — `from` or `to` is not in the accounts table.
4. `ACCOUNT_FROZEN` — `from` or `to` is in the batch header `frozen` list or in the
   persistent `frozen_accounts` table.
5. `NONCE_GAP` / `NONCE_REPLAY` — the sender's expected nonce is its last accepted
   nonce + 1 (initially -1, so the first expected nonce is 0). A larger nonce is a gap,
   a smaller one is a replay. Receiving funds and rejected transactions never advance
   the cursor; a sender's cursor persists across batches.
6. `INSUFFICIENT_FUNDS` — sender balance in this asset is less than `amount + fee`.
   The balance used is the running balance including every earlier applied transaction
   of this batch (credits included).
7. `APPLIED` — debit `amount + fee` from the sender, credit `amount` to the receiver and
   `fee` to `treasury`, all in the same asset, using exact signed 64-bit integers.

Every transaction line produces exactly one receipt; rejected lines change nothing.

## Merkle root and anchoring

- Leaf string for a receipt: `seq|tx_id|status|asset|amount|fee` (decimal integers, no
  spaces); leaf hash is SHA-256 of its UTF-8 bytes.
- Build levels bottom-up from leaves in `seq` order: hash each adjacent pair as
  `sha256(left_bytes || right_bytes)`; if a level has an odd count, promote its last node
  unchanged to the next level. The root is the lowercase hex of the final 32-byte node.
- An empty batch has root = SHA-256 of the empty byte string.
- The root covers every receipt of the batch, including rejected ones.
- Each newly committed batch inserts exactly one row into `anchors` with the next
  integer `height` (1, 2, 3, ...). A duplicate batch inserts nothing.

## Persistence

`migrate` must keep these tables and columns (the checks query them directly):
`accounts(account_id, last_nonce)`, `balances(account_id, asset, amount)`,
`frozen_accounts(account_id)`, `applied_txs(tx_id, batch_id, seq)`,
`batches(batch_id, merkle_root, tx_count, applied_count, rejected_count)`,
`anchors(height, batch_id, merkle_root)`,
`receipts(batch_id, seq, tx_id, status, asset, amount, fee, from_account, to_account, nonce)`.

- A new batch commits balances, nonce cursors, applied tx ids, the `batches` row and its
  anchor atomically in one PostgreSQL transaction. Serialise concurrent batches (for
  example with an advisory lock) so anchor heights are dense and a batch id can never
  commit twice.
- Batch idempotency: if `batch_id` is already in `batches`, make no database change at
  all; emit a receipt per input line with status `DUPLICATE_BATCH`; the summary has
  `duplicate_batch: true`, `merkle_root: ""`, `applied: 0`, `rejected: tx_count`.
- Receipts of a newly committed batch may be written asynchronously, but all of them
  must be in the `receipts` table before the process exits.

## Output contract

- stdout: one JSON summary per batch, in input order: `{"batch_id","merkle_root",
  "tx_count","applied","rejected","duplicate_batch"}`.
- `-out` file: one JSON receipt per input line, ordered by batch then `seq`, with keys
  `seq,batch_id,tx_id,status,asset,amount,fee,from,to,nonce`.
- Exit 0 when all batches were processed (rejections are normal results); non-zero on a
  real error.

## Capacity requirements (graded on 2 CPUs and 4 GB)

- `seed -accounts 50000 -balance 1000000`: at most 90 seconds; must create 50,001 account
  rows and 400,008 balance rows.
- `settle` on one 100,000-transaction batch over those accounts: at most 120 seconds,
  peak resident memory at most 2048 MB, and at most 300 PostgreSQL transactions
  (`xact_commit` delta on the database during the command) — batch the writes instead of
  committing per row.
- Exact final state matters as much as speed: every balance, nonce cursor, applied id,
  receipt and anchor is compared with the oracle.
- For orientation, the reference solution takes roughly 5–13 s for the seed and 17–18 s
  for the 100k batch, using 18 database transactions and about 120–175 MB peak RSS.

## Notes

- The baseline builds and runs but lacks fees, nonce rules, freeze handling, applied-id
  tracking, idempotency, Merkle anchors, batched writes and batched receipts.
- You may reorganise packages freely; keep the CLI contract, table names and JSON keys.
- The grading harness is not present in the container. Reproduce behaviour with your own
  scripts and tests; do not assume the repository tests are authoritative.
- Deliver the finished source under `/app` so that `go build ./...` succeeds offline.
