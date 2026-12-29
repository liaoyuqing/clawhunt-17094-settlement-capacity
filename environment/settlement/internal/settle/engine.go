package settle

import (
	"context"
	"database/sql"

	"example.com/settlement/internal/model"
	"example.com/settlement/internal/store"
)

type Engine struct {
	DB *sql.DB
}

type Outcome struct {
	Summary  model.Summary
	Receipts []model.Receipt
}

// ProcessBatch is the baseline: balances are moved amount-by-amount between
// the two parties without fees, nonce checks, freeze handling, anchoring,
// applied-tx tracking, idempotency or batched writes.
func (e *Engine) ProcessBatch(ctx context.Context, batch model.Batch) (*Outcome, error) {
	txs := batch.Txs
	receipts := make([]model.Receipt, len(txs))
	for i, tx := range txs {
		receipts[i] = model.Receipt{
			Seq: i, BatchID: batch.ID, TxID: tx.TxID, Asset: tx.Asset,
			Amount: tx.Amount, Fee: tx.Fee, From: tx.From, To: tx.To, Nonce: tx.Nonce,
		}
	}
	state, err := store.Load(ctx, e.DB)
	if err != nil {
		return nil, err
	}
	applied := 0
	for i := range txs {
		tx := txs[i]
		r := &receipts[i]
		r.Status = model.StatusInvalid
		if tx.TxID == "" || tx.From == "" || tx.To == "" || tx.Amount <= 0 || tx.Asset < 0 || tx.Asset >= model.NumAssets {
			continue
		}
		k := model.BalanceKey{Account: tx.From, Asset: tx.Asset}
		if state.Balances[k] < tx.Amount {
			continue
		}
		if _, ok := state.Balances[model.BalanceKey{Account: tx.To, Asset: tx.Asset}]; !ok {
			continue
		}
		state.Balances[k] -= tx.Amount
		state.Balances[model.BalanceKey{Account: tx.To, Asset: tx.Asset}] += tx.Amount
		if _, err := e.DB.ExecContext(ctx, "UPDATE balances SET amount = $1 WHERE account_id = $2 AND asset = $3", state.Balances[k], tx.From, tx.Asset); err != nil {
			return nil, err
		}
		if _, err := e.DB.ExecContext(ctx, "UPDATE balances SET amount = $1 WHERE account_id = $2 AND asset = $3", state.Balances[model.BalanceKey{Account: tx.To, Asset: tx.Asset}], tx.To, tx.Asset); err != nil {
			return nil, err
		}
		r.Status = model.StatusApplied
		applied++
		if _, err := e.DB.ExecContext(ctx, "INSERT INTO receipts(batch_id, seq, tx_id, status, asset, amount, fee, from_account, to_account, nonce) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (batch_id, seq) DO UPDATE SET status = EXCLUDED.status",
			r.BatchID, r.Seq, r.TxID, r.Status, r.Asset, r.Amount, r.Fee, r.From, r.To, r.Nonce); err != nil {
			return nil, err
		}
	}
	if _, err := e.DB.ExecContext(ctx, "INSERT INTO batches(batch_id, merkle_root, tx_count, applied_count, rejected_count) VALUES ($1, $2, $3, $4, $5)", batch.ID, "", len(txs), applied, len(txs)-applied); err != nil {
		return nil, err
	}
	return &Outcome{
		Summary:  model.Summary{BatchID: batch.ID, TxCount: len(txs), Applied: applied, Rejected: len(txs) - applied},
		Receipts: receipts,
	}, nil
}
