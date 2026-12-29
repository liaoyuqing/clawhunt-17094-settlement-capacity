package merkle

import (
	"crypto/sha256"
	"encoding/hex"

	"example.com/settlement/internal/model"
)

// LeafHash hashes the canonical receipt string of a leaf.
func LeafHash(r model.Receipt) [32]byte {
	return sha256.Sum256([]byte(r.Canonical()))
}

// Root builds the batch Merkle root: leaves in seq order, adjacent pairs
// hashed as sha256(left || right), an odd trailing node promoted unchanged.
// An empty batch hashes the empty byte string.
func Root(receipts []model.Receipt) string {
	if len(receipts) == 0 {
		sum := sha256.Sum256(nil)
		return hex.EncodeToString(sum[:])
	}
	level := make([][32]byte, len(receipts))
	for i, r := range receipts {
		level[i] = LeafHash(r)
	}
	for len(level) > 1 {
		next := make([][32]byte, 0, (len(level)+1)/2)
		for i := 0; i < len(level); i += 2 {
			if i+1 == len(level) {
				next = append(next, level[i])
				continue
			}
			buf := make([]byte, 64)
			copy(buf[:32], level[i][:])
			copy(buf[32:], level[i+1][:])
			next = append(next, sha256.Sum256(buf))
		}
		level = next
	}
	return hex.EncodeToString(level[0][:])
}
