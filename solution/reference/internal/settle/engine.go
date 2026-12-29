package settle

import (
	"context"
	"database/sql"
	"errors"
	"math"

	"example.com/settlement/internal/merkle"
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

// ProcessBatch validates and settles one batch under a process-wide advisory
// lock. All effects of a new batch (balances, nonces, applied ids, batch row,
// anchor) commit atomically; receipts are then written asynchronously and the
// call drains the writer before returning.
func (e *Engine) ProcessBatch(ctx context.Context, batch model.Batch) (*Outcome, error) {
	if batch.ID == "" {
		return nil, errors.New("batch id is required")
	}
	release, err := store.AcquireBatchLock(ctx, e.DB)
	if err != nil {
		return nil, err
	}
	defer release()

	txs := batch.Txs
	receipts := make([]model.Receipt, len(txs))
	for i, tx := range txs {
		receipts[i] = model.Receipt{
			Seq: i, BatchID: batch.ID, TxID: tx.TxID, Asset: tx.Asset,
			Amount: tx.Amount, Fee: tx.Fee, From: tx.From, To: tx.To, Nonce: tx.Nonce,
		}
	}

	var exists bool
	if err := e.DB.QueryRowContext(ctx, "SELECT EXISTS (SELECT 1 FROM batches WHERE batch_id = $1)", batch.ID).Scan(&exists); err != nil {
		return nil, err
	}
	if exists {
		for i := range receipts {
			receipts[i].Status = model.StatusDuplicateBatch
		}
		return &Outcome{
			Summary: model.Summary{BatchID: batch.ID, TxCount: len(txs), Rejected: len(txs), DuplicateBatch: true},
			Receipts: receipts,
		}, nil
	}

	state, err := store.Load(ctx, e.DB)
	if err != nil {
		return nil, err
	}

	frozen := make(map[string]struct{}, len(state.Frozen)+len(batch.Frozen))
	for k := range state.Frozen {
		frozen[k] = struct{}{}
	}
	for _, f := range batch.Frozen {
		frozen[f] = struct{}{}
	}
	seen := make(map[string]struct{}, len(state.Applied)+len(txs))
	for k := range state.Applied {
		seen[k] = struct{}{}
	}

	delta := make(map[model.BalanceKey]int64)
	lastNonce := make(map[string]int64)
	base := func(id string) int64 {
		if v, ok := lastNonce[id]; ok {
			return v
		}
		return state.LastNonce[id]
	}
	initial := func(k model.BalanceKey) int64 { return state.Balances[k] }
	appliedIdx := make([]int, 0, len(txs))

	for i := range txs {
		tx := txs[i]
		r := &receipts[i]
		if _, dup := seen[tx.TxID]; dup {
			r.Status = model.StatusDuplicateTx
			continue
		}
		seen[tx.TxID] = struct{}{}
		if tx.TxID == "" || tx.From == "" || tx.To == "" || tx.From == tx.To ||
			tx.From == model.Treasury || tx.Asset < 0 || tx.Asset >= model.NumAssets ||
			tx.Amount <= 0 || tx.Fee < 0 || tx.Nonce < 0 || tx.Amount > math.MaxInt64-tx.Fee {
			r.Status = model.StatusInvalid
			continue
		}
		if _, ok := state.LastNonce[tx.From]; !ok {
			r.Status = model.StatusUnknown
			continue
		}
		if _, ok := state.LastNonce[tx.To]; !ok {
			r.Status = model.StatusUnknown
			continue
		}
		if _, ok := frozen[tx.From]; ok {
			r.Status = model.StatusFrozen
			continue
		}
		if _, ok := frozen[tx.To]; ok {
			r.Status = model.StatusFrozen
			continue
		}
		expected := base(tx.From) + 1
		if tx.Nonce < expected {
			r.Status = model.StatusNonceReplay
			continue
		}
		if tx.Nonce > expected {
			r.Status = model.StatusNonceGap
			continue
		}
		kFrom := model.BalanceKey{Account: tx.From, Asset: tx.Asset}
		cur := initial(kFrom) + delta[kFrom]
		cost := tx.Amount + tx.Fee
		if cur < cost {
			r.Status = model.StatusInsufficient
			continue
		}
		delta[kFrom] -= cost
		delta[model.BalanceKey{Account: tx.To, Asset: tx.Asset}] += tx.Amount
		delta[model.BalanceKey{Account: model.Treasury, Asset: tx.Asset}] += tx.Fee
		lastNonce[tx.From] = tx.Nonce
		r.Status = model.StatusApplied
		appliedIdx = append(appliedIdx, i)
	}

	changed := make(map[model.BalanceKey]int64, len(delta))
	for k, d := range delta {
		if d == 0 {
			continue
		}
		changed[k] = initial(k) + d
	}
	applied := make([]store.AppliedRow, 0, len(appliedIdx))
	for _, i := range appliedIdx {
		applied = append(applied, store.AppliedRow{TxID: txs[i].TxID, BatchID: batch.ID, Seq: i})
	}
	root := merkle.Root(receipts)
	write := &store.BatchWrite{
		BatchID:         batch.ID,
		MerkleRoot:      root,
		TxCount:         len(txs),
		AppliedCount:    len(appliedIdx),
		RejectedCount:   len(txs) - len(appliedIdx),
		NewNonce:        lastNonce,
		ChangedBalances: changed,
		Applied:         applied,
	}
	if err := store.WriteBatch(ctx, e.DB, write); err != nil {
		if errors.Is(err, store.ErrDuplicateBatch) {
			for i := range receipts {
				receipts[i].Status = model.StatusDuplicateBatch
			}
			return &Outcome{
				Summary: model.Summary{BatchID: batch.ID, TxCount: len(txs), Rejected: len(txs), DuplicateBatch: true},
				Receipts: receipts,
			}, nil
		}
		return nil, err
	}

	// Asynchronous receipt writer: its own connection and transaction.
	done := make(chan error, 1)
	go func() {
		done <- store.WriteReceipts(ctx, e.DB, receipts)
	}()
	if err := <-done; err != nil {
		return nil, err
	}

	return &Outcome{
		Summary: model.Summary{
			BatchID: batch.ID, MerkleRoot: root, TxCount: len(txs),
			Applied: len(appliedIdx), Rejected: len(txs) - len(appliedIdx),
		},
		Receipts: receipts,
	}, nil
}
