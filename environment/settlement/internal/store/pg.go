package store

import (
	"context"
	"database/sql"
	"fmt"
	"time"

	_ "github.com/lib/pq"

	"example.com/settlement/internal/model"
)

func Open(dsn string) (*sql.DB, error) {
	db, err := sql.Open("postgres", dsn)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := db.PingContext(ctx); err != nil {
		db.Close()
		return nil, err
	}
	return db, nil
}

const schema = `
CREATE TABLE IF NOT EXISTS accounts (
  account_id text PRIMARY KEY,
  last_nonce bigint NOT NULL DEFAULT -1
);
CREATE TABLE IF NOT EXISTS balances (
  account_id text NOT NULL,
  asset smallint NOT NULL,
  amount bigint NOT NULL,
  PRIMARY KEY (account_id, asset)
);
CREATE TABLE IF NOT EXISTS frozen_accounts (
  account_id text PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS applied_txs (
  tx_id text PRIMARY KEY,
  batch_id text NOT NULL,
  seq integer NOT NULL
);
CREATE TABLE IF NOT EXISTS batches (
  batch_id text PRIMARY KEY,
  merkle_root text NOT NULL,
  tx_count integer NOT NULL,
  applied_count integer NOT NULL,
  rejected_count integer NOT NULL,
  committed_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS anchors (
  height integer PRIMARY KEY,
  batch_id text NOT NULL UNIQUE,
  merkle_root text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS receipts (
  batch_id text NOT NULL,
  seq integer NOT NULL,
  tx_id text NOT NULL,
  status text NOT NULL,
  asset smallint NOT NULL,
  amount bigint NOT NULL,
  fee bigint NOT NULL,
  from_account text NOT NULL,
  to_account text NOT NULL,
  nonce bigint NOT NULL,
  PRIMARY KEY (batch_id, seq)
);
`

func Migrate(ctx context.Context, db *sql.DB) error {
	_, err := db.ExecContext(ctx, schema)
	return err
}

func AccountID(i int) string { return fmt.Sprintf("acct-%06d", i) }

// Seed loads accounts and balances one row at a time.
func Seed(ctx context.Context, db *sql.DB, accounts int, balance int64) error {
	if _, err := db.ExecContext(ctx, "TRUNCATE receipts, applied_txs, anchors, batches, frozen_accounts, balances, accounts"); err != nil {
		return err
	}
	for i := 1; i <= accounts; i++ {
		id := AccountID(i)
		if _, err := db.ExecContext(ctx, "INSERT INTO accounts(account_id, last_nonce) VALUES ($1, -1)", id); err != nil {
			return err
		}
		for a := 0; a < model.NumAssets; a++ {
			if _, err := db.ExecContext(ctx, "INSERT INTO balances(account_id, asset, amount) VALUES ($1, $2, $3)", id, a, balance); err != nil {
				return err
			}
		}
	}
	if _, err := db.ExecContext(ctx, "INSERT INTO accounts(account_id, last_nonce) VALUES ($1, -1)", model.Treasury); err != nil {
		return err
	}
	for a := 0; a < model.NumAssets; a++ {
		if _, err := db.ExecContext(ctx, "INSERT INTO balances(account_id, asset, amount) VALUES ($1, $2, 0)", model.Treasury, a); err != nil {
			return err
		}
	}
	return nil
}

func Freeze(ctx context.Context, db *sql.DB, account string) error {
	_, err := db.ExecContext(ctx, "INSERT INTO frozen_accounts(account_id) VALUES ($1) ON CONFLICT DO NOTHING", account)
	return err
}

type State struct {
	LastNonce map[string]int64
	Balances  map[model.BalanceKey]int64
	Applied   map[string]struct{}
	Frozen    map[string]struct{}
}

func Load(ctx context.Context, db *sql.DB) (*State, error) {
	s := &State{
		LastNonce: make(map[string]int64),
		Balances:  make(map[model.BalanceKey]int64),
		Applied:   make(map[string]struct{}),
		Frozen:    make(map[string]struct{}),
	}
	rows, err := db.QueryContext(ctx, "SELECT account_id, last_nonce FROM accounts")
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id string
		var n int64
		if err := rows.Scan(&id, &n); err != nil {
			rows.Close()
			return nil, err
		}
		s.LastNonce[id] = n
	}
	rows.Close()
	rows, err = db.QueryContext(ctx, "SELECT account_id, asset, amount FROM balances")
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id string
		var a int16
		var v int64
		if err := rows.Scan(&id, &a, &v); err != nil {
			rows.Close()
			return nil, err
		}
		s.Balances[model.BalanceKey{Account: id, Asset: int(a)}] = v
	}
	rows.Close()
	rows, err = db.QueryContext(ctx, "SELECT tx_id FROM applied_txs")
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		s.Applied[id] = struct{}{}
	}
	rows.Close()
	rows, err = db.QueryContext(ctx, "SELECT account_id FROM frozen_accounts")
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		s.Frozen[id] = struct{}{}
	}
	rows.Close()
	return s, nil
}

type BatchRow struct {
	BatchID       string
	MerkleRoot    string
	TxCount       int
	AppliedCount  int
	RejectedCount int
	Height        int
}

func ListBatches(ctx context.Context, db *sql.DB) ([]BatchRow, error) {
	rows, err := db.QueryContext(ctx, "SELECT b.batch_id, b.merkle_root, b.tx_count, b.applied_count, b.rejected_count, COALESCE(a.height, 0) FROM batches b LEFT JOIN anchors a ON a.batch_id = b.batch_id ORDER BY b.committed_at")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []BatchRow
	for rows.Next() {
		var r BatchRow
		if err := rows.Scan(&r.BatchID, &r.MerkleRoot, &r.TxCount, &r.AppliedCount, &r.RejectedCount, &r.Height); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
}
