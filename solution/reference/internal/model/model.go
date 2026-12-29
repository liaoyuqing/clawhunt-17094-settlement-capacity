package model

import "fmt"

const Treasury = "treasury"
const NumAssets = 8

// Receipt status values. A receipt exists for every transaction line of a batch.
const (
	StatusApplied       = "APPLIED"
	StatusDuplicateBatch = "DUPLICATE_BATCH"
	StatusDuplicateTx   = "DUPLICATE_TX"
	StatusFrozen        = "ACCOUNT_FROZEN"
	StatusNonceReplay   = "NONCE_REPLAY"
	StatusNonceGap      = "NONCE_GAP"
	StatusInsufficient  = "INSUFFICIENT_FUNDS"
	StatusUnknown       = "UNKNOWN_ACCOUNT"
	StatusInvalid       = "INVALID_TX"
)

type Tx struct {
	TxID   string `json:"tx_id"`
	From   string `json:"from"`
	To     string `json:"to"`
	Asset  int    `json:"asset"`
	Amount int64  `json:"amount"`
	Fee    int64  `json:"fee"`
	Nonce  int64  `json:"nonce"`
}

type Receipt struct {
	Seq     int    `json:"seq"`
	BatchID string `json:"batch_id"`
	TxID    string `json:"tx_id"`
	Status  string `json:"status"`
	Asset   int    `json:"asset"`
	Amount  int64  `json:"amount"`
	Fee     int64  `json:"fee"`
	From    string `json:"from"`
	To      string `json:"to"`
	Nonce   int64  `json:"nonce"`
}

// Canonical is the exact string hashed as a Merkle leaf.
func (r Receipt) Canonical() string {
	return fmt.Sprintf("%d|%s|%s|%d|%d|%d", r.Seq, r.TxID, r.Status, r.Asset, r.Amount, r.Fee)
}

type Batch struct {
	ID     string
	Frozen []string
	Txs    []Tx
}

type BalanceKey struct {
	Account string
	Asset   int
}

type Summary struct {
	BatchID        string `json:"batch_id"`
	MerkleRoot     string `json:"merkle_root"`
	TxCount        int    `json:"tx_count"`
	Applied        int    `json:"applied"`
	Rejected       int    `json:"rejected"`
	DuplicateBatch bool   `json:"duplicate_batch"`
}

type Anchor struct {
	Height     int    `json:"height"`
	BatchID    string `json:"batch_id"`
	MerkleRoot string `json:"merkle_root"`
}
