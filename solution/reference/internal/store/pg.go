package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/lib/pq"

	"example.com/settlement/internal/model"
)

var ErrDuplicateBatch = errors.New("batch already settled")

const batchLockID = 1709401

func Open(dsn string) (*sql.DB, error) {
	db, err := sql.Open("postgres", dsn)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(8)
	db.SetMaxIdleConns(8)
	db.SetConnMaxLifetime(30 * time.Minute)
	db.SetConnMaxIdleTime(5 * time.Minute)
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
  asset smallint NOT NULL CHECK (asset >= 0 AND asset < 8),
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
CREATE INDEX IF NOT EXISTS receipts_tx_id_idx ON receipts (tx_id);
`

func Migrate(ctx context.Context, db *sql.DB) error {
	_, err := db.ExecContext(ctx, schema)
	return err
}

func AccountID(i int) string { return fmt.Sprintf("acct-%06d", i) }

// Seed resets every table and loads a deterministic genesis state:
// N accounts, each holding the same balance in all 8 assets, plus treasury.
func Seed(ctx context.Context, db *sql.DB, accounts int, balance int64) error {
	if accounts <= 0 {
		return fmt.Errorf("accounts must be positive")
	}
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err := tx.ExecContext(ctx, "TRUNCATE receipts, applied_txs, anchors, batches, frozen_accounts, balances, accounts"); err != nil {
		return err
	}
	acctStmt, err := tx.PrepareContext(ctx, pq.CopyIn("accounts", "account_id", "last_nonce"))
	if err != nil {
		return err
	}
	for i := 1; i <= accounts; i++ {
		if _, err := acctStmt.ExecContext(ctx, AccountID(i), int64(-1)); err != nil {
			return err
		}
	}
	if _, err := acctStmt.ExecContext(ctx, model.Treasury, int64(-1)); err != nil {
		return err
	}
	if _, err := acctStmt.ExecContext(ctx); err != nil {
		return err
	}
	if err := acctStmt.Close(); err != nil {
		return err
	}
	balStmt, err := tx.PrepareContext(ctx, pq.CopyIn("balances", "account_id", "asset", "amount"))
	if err != nil {
		return err
	}
	for i := 1; i <= accounts; i++ {
		id := AccountID(i)
		for a := 0; a < model.NumAssets; a++ {
			if _, err := balStmt.ExecContext(ctx, id, int16(a), balance); err != nil {
				return err
			}
		}
	}
	for a := 0; a < model.NumAssets; a++ {
		if _, err := balStmt.ExecContext(ctx, model.Treasury, int16(a), int64(0)); err != nil {
			return err
		}
	}
	if _, err := balStmt.ExecContext(ctx); err != nil {
		return err
	}
	if err := balStmt.Close(); err != nil {
		return err
	}
	return tx.Commit()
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

// Load reads the full durable state. The dataset is sized to fit memory.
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
		var nonce int64
		if err := rows.Scan(&id, &nonce); err != nil {
			rows.Close()
			return nil, err
		}
		s.LastNonce[id] = nonce
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
	}
	rows.Close()

	rows, err = db.QueryContext(ctx, "SELECT account_id, asset, amount FROM balances")
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id string
		var asset int16
		var amount int64
		if err := rows.Scan(&id, &asset, &amount); err != nil {
			rows.Close()
			return nil, err
		}
		s.Balances[model.BalanceKey{Account: id, Asset: int(asset)}] = amount
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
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
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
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
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
	}
	rows.Close()
	return s, nil
}

// AcquireBatchLock serialises batch processing and anchoring across processes.
func AcquireBatchLock(ctx context.Context, db *sql.DB) (func(), error) {
	conn, err := db.Conn(ctx)
	if err != nil {
		return nil, err
	}
	if _, err := conn.ExecContext(ctx, "SELECT pg_advisory_lock($1)", batchLockID); err != nil {
		conn.Close()
		return nil, err
	}
	return func() {
		_, _ = conn.ExecContext(context.Background(), "SELECT pg_advisory_unlock($1)", batchLockID)
		_ = conn.Close()
	}, nil
}

type AppliedRow struct {
	TxID    string
	BatchID string
	Seq     int
}

type BatchWrite struct {
	BatchID         string
	MerkleRoot      string
	TxCount         int
	AppliedCount    int
	RejectedCount   int
	NewNonce        map[string]int64
	ChangedBalances map[model.BalanceKey]int64
	Applied         []AppliedRow
}

// WriteBatch persists the whole batch effect, its anchor and its applied tx ids
// inside one transaction using COPY into temp tables followed by set-based DML.
func WriteBatch(ctx context.Context, db *sql.DB, w *BatchWrite) error {
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()

	var exists int
	if err := tx.QueryRowContext(ctx, "SELECT count(*) FROM batches WHERE batch_id = $1", w.BatchID).Scan(&exists); err != nil {
		return err
	}
	if exists > 0 {
		return ErrDuplicateBatch
	}

	if _, err := tx.ExecContext(ctx, "CREATE TEMP TABLE tmp_balances (account_id text NOT NULL, asset smallint NOT NULL, amount bigint NOT NULL) ON COMMIT DROP"); err != nil {
		return err
	}
	stmt, err := tx.PrepareContext(ctx, pq.CopyIn("tmp_balances", "account_id", "asset", "amount"))
	if err != nil {
		return err
	}
	for k, amount := range w.ChangedBalances {
		if _, err := stmt.ExecContext(ctx, k.Account, int16(k.Asset), amount); err != nil {
			return err
		}
	}
	if _, err := stmt.ExecContext(ctx); err != nil {
		return err
	}
	if err := stmt.Close(); err != nil {
		return err
	}

	if _, err := tx.ExecContext(ctx, "CREATE TEMP TABLE tmp_accounts (account_id text NOT NULL, last_nonce bigint NOT NULL) ON COMMIT DROP"); err != nil {
		return err
	}
	stmt, err = tx.PrepareContext(ctx, pq.CopyIn("tmp_accounts", "account_id", "last_nonce"))
	if err != nil {
		return err
	}
	for id, nonce := range w.NewNonce {
		if _, err := stmt.ExecContext(ctx, id, nonce); err != nil {
			return err
		}
	}
	if _, err := stmt.ExecContext(ctx); err != nil {
		return err
	}
	if err := stmt.Close(); err != nil {
		return err
	}

	if _, err := tx.ExecContext(ctx, "CREATE TEMP TABLE tmp_applied (tx_id text NOT NULL, batch_id text NOT NULL, seq integer NOT NULL) ON COMMIT DROP"); err != nil {
		return err
	}
	stmt, err = tx.PrepareContext(ctx, pq.CopyIn("tmp_applied", "tx_id", "batch_id", "seq"))
	if err != nil {
		return err
	}
	for _, a := range w.Applied {
		if _, err := stmt.ExecContext(ctx, a.TxID, a.BatchID, a.Seq); err != nil {
			return err
		}
	}
	if _, err := stmt.ExecContext(ctx); err != nil {
		return err
	}
	if err := stmt.Close(); err != nil {
		return err
	}

	stmts := []string{
		"UPDATE balances b SET amount = t.amount FROM tmp_balances t WHERE b.account_id = t.account_id AND b.asset = t.asset",
		"INSERT INTO balances (account_id, asset, amount) SELECT t.account_id, t.asset, t.amount FROM tmp_balances t WHERE NOT EXISTS (SELECT 1 FROM balances b WHERE b.account_id = t.account_id AND b.asset = t.asset)",
		"UPDATE accounts a SET last_nonce = t.last_nonce FROM tmp_accounts t WHERE a.account_id = t.account_id",
		"INSERT INTO accounts (account_id, last_nonce) SELECT t.account_id, t.last_nonce FROM tmp_accounts t WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.account_id = t.account_id)",
		"INSERT INTO applied_txs (tx_id, batch_id, seq) SELECT tx_id, batch_id, seq FROM tmp_applied",
	}
	for _, q := range stmts {
		if _, err := tx.ExecContext(ctx, q); err != nil {
			return err
		}
	}
	if _, err := tx.ExecContext(ctx, "INSERT INTO batches (batch_id, merkle_root, tx_count, applied_count, rejected_count) VALUES ($1, $2, $3, $4, $5)",
		w.BatchID, w.MerkleRoot, w.TxCount, w.AppliedCount, w.RejectedCount); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, "INSERT INTO anchors (height, batch_id, merkle_root) SELECT COALESCE(MAX(height), 0) + 1, $1, $2 FROM anchors", w.BatchID, w.MerkleRoot); err != nil {
		return err
	}
	return tx.Commit()
}

// WriteReceipts stores the receipts of one newly settled batch (used asynchronously).
func WriteReceipts(ctx context.Context, db *sql.DB, receipts []model.Receipt) error {
	if len(receipts) == 0 {
		return nil
	}
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	stmt, err := tx.PrepareContext(ctx, pq.CopyIn("receipts", "batch_id", "seq", "tx_id", "status", "asset", "amount", "fee", "from_account", "to_account", "nonce"))
	if err != nil {
		return err
	}
	for _, r := range receipts {
		if _, err := stmt.ExecContext(ctx, r.BatchID, r.Seq, r.TxID, r.Status, int16(r.Asset), r.Amount, r.Fee, r.From, r.To, r.Nonce); err != nil {
			return err
		}
	}
	if _, err := stmt.ExecContext(ctx); err != nil {
		return err
	}
	if err := stmt.Close(); err != nil {
		return err
	}
	return tx.Commit()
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
	rows, err := db.QueryContext(ctx, "SELECT b.batch_id, b.merkle_root, b.tx_count, b.applied_count, b.rejected_count, COALESCE(a.height, 0) FROM batches b LEFT JOIN anchors a ON a.batch_id = b.batch_id ORDER BY COALESCE(a.height, 0), b.batch_id")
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
