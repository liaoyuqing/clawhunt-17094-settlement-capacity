# settlement — starter

Baseline Go 1.22 / PostgreSQL 16 batch settlement engine for the Harbor task.
See the task instruction for the full specification.

Quick start:

```
bash scripts/start-db.sh
go build -o bin/settle ./cmd/settle
bin/settle migrate
bin/settle seed -accounts 5 -balance 1000
bin/settle settle -input batch.jsonl -out receipts.jsonl
```

Known baseline gaps: no fees, no nonce rules, no freeze handling, no applied-id
tracking or batch idempotency, no Merkle anchors, and per-row autocommit writes.
