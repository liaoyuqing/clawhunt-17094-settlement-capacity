package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"sort"
	"strings"

	"example.com/settlement/internal/model"
	"example.com/settlement/internal/settle"
	"example.com/settlement/internal/store"
)

func dsnFlag(fs *flag.FlagSet) *string {
	return fs.String("dsn", os.Getenv("SETTLEMENT_DSN"), "PostgreSQL DSN (default: $SETTLEMENT_DSN)")
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: settle <migrate|seed|freeze|settle|dump> [flags]")
		os.Exit(2)
	}
	ctx := context.Background()
	cmd := os.Args[1]
	args := os.Args[2:]
	var err error
	switch cmd {
	case "migrate":
		err = cmdMigrate(ctx, args)
	case "seed":
		err = cmdSeed(ctx, args)
	case "freeze":
		err = cmdFreeze(ctx, args)
	case "settle":
		err = cmdSettle(ctx, args)
	case "dump":
		err = cmdDump(ctx, args)
	default:
		fmt.Fprintf(os.Stderr, "unknown command %q\n", cmd)
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}

func cmdMigrate(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("migrate", flag.ContinueOnError)
	dsn := dsnFlag(fs)
	if err := fs.Parse(args); err != nil {
		return err
	}
	db, err := store.Open(*dsn)
	if err != nil {
		return err
	}
	defer db.Close()
	if err := store.Migrate(ctx, db); err != nil {
		return err
	}
	fmt.Println(`{"migrated":true}`)
	return nil
}

func cmdSeed(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("seed", flag.ContinueOnError)
	dsn := dsnFlag(fs)
	accounts := fs.Int("accounts", 50000, "number of settlement accounts")
	balance := fs.Int64("balance", 1000000, "initial balance of every asset for every account")
	if err := fs.Parse(args); err != nil {
		return err
	}
	db, err := store.Open(*dsn)
	if err != nil {
		return err
	}
	defer db.Close()
	if err := store.Migrate(ctx, db); err != nil {
		return err
	}
	if err := store.Seed(ctx, db, *accounts, *balance); err != nil {
		return err
	}
	out, _ := json.Marshal(map[string]any{
		"accounts": *accounts, "assets": model.NumAssets,
		"balance_rows": *accounts*model.NumAssets + model.NumAssets, "balance": *balance,
	})
	fmt.Println(string(out))
	return nil
}

func cmdFreeze(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("freeze", flag.ContinueOnError)
	dsn := dsnFlag(fs)
	account := fs.String("account", "", "account id to freeze")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *account == "" {
		return errors.New("account flag is required")
	}
	db, err := store.Open(*dsn)
	if err != nil {
		return err
	}
	defer db.Close()
	return store.Freeze(ctx, db, *account)
}

type inputLine struct {
	Batch  string   `json:"batch"`
	Frozen []string `json:"frozen"`
	TxID   string   `json:"tx_id"`
	From   string   `json:"from"`
	To     string   `json:"to"`
	Asset  int      `json:"asset"`
	Amount int64    `json:"amount"`
	Fee    int64    `json:"fee"`
	Nonce  int64    `json:"nonce"`
}

// parseInput reads a JSONL workload: a header line {"batch":id,"frozen":[...]}
// starts a batch and every following transaction line belongs to it until the
// next header. A transaction line is {"tx_id","from","to","asset","amount","fee","nonce"}.
func parseInput(path string) ([]model.Batch, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64*1024), 8*1024*1024)
	var batches []model.Batch
	for sc.Scan() {
		text := strings.TrimSpace(sc.Text())
		if text == "" {
			continue
		}
		var raw map[string]json.RawMessage
		if err := json.Unmarshal([]byte(text), &raw); err != nil {
			return nil, fmt.Errorf("invalid json line: %w", err)
		}
		var ln inputLine
		if err := json.Unmarshal([]byte(text), &ln); err != nil {
			return nil, fmt.Errorf("invalid line: %w", err)
		}
		if _, hasBatch := raw["batch"]; hasBatch {
			batches = append(batches, model.Batch{ID: ln.Batch, Frozen: ln.Frozen})
			continue
		}
		if len(batches) == 0 {
			return nil, errors.New("transaction line before batch header")
		}
		last := &batches[len(batches)-1]
		last.Txs = append(last.Txs, model.Tx{
			TxID: ln.TxID, From: ln.From, To: ln.To, Asset: ln.Asset,
			Amount: ln.Amount, Fee: ln.Fee, Nonce: ln.Nonce,
		})
	}
	if err := sc.Err(); err != nil {
		return nil, err
	}
	return batches, nil
}

func cmdSettle(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("settle", flag.ContinueOnError)
	dsn := dsnFlag(fs)
	input := fs.String("input", "", "JSONL batch workload")
	outPath := fs.String("out", "", "JSONL receipts output")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *input == "" || *outPath == "" {
		return errors.New("input and out flags are required")
	}
	batches, err := parseInput(*input)
	if err != nil {
		return err
	}
	db, err := store.Open(*dsn)
	if err != nil {
		return err
	}
	defer db.Close()
	out, err := os.Create(*outPath)
	if err != nil {
		return err
	}
	defer out.Close()
	w := bufio.NewWriterSize(out, 1<<20)
	engine := &settle.Engine{DB: db}
	for _, b := range batches {
		res, err := engine.ProcessBatch(ctx, b)
		if err != nil {
			return fmt.Errorf("batch %s: %w", b.ID, err)
		}
		for _, r := range res.Receipts {
			line, err := json.Marshal(r)
			if err != nil {
				return err
			}
			if _, err := w.Write(append(line, '\n')); err != nil {
				return err
			}
		}
		s, _ := json.Marshal(res.Summary)
		fmt.Println(string(s))
	}
	return w.Flush()
}

func cmdDump(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("dump", flag.ContinueOnError)
	dsn := dsnFlag(fs)
	outPath := fs.String("out", "", "state output JSON")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if *outPath == "" {
		return errors.New("out flag is required")
	}
	db, err := store.Open(*dsn)
	if err != nil {
		return err
	}
	defer db.Close()
	state, err := store.Load(ctx, db)
	if err != nil {
		return err
	}
	type bal struct {
		Account string `json:"account"`
		Asset   int    `json:"asset"`
		Amount  int64  `json:"amount"`
	}
	balances := make([]bal, 0, len(state.Balances))
	for k, v := range state.Balances {
		balances = append(balances, bal{Account: k.Account, Asset: k.Asset, Amount: v})
	}
	sort.Slice(balances, func(i, j int) bool {
		if balances[i].Account != balances[j].Account {
			return balances[i].Account < balances[j].Account
		}
		return balances[i].Asset < balances[j].Asset
	})
	frozen := make([]string, 0, len(state.Frozen))
	for k := range state.Frozen {
		frozen = append(frozen, k)
	}
	sort.Strings(frozen)
	batches, err := store.ListBatches(ctx, db)
	if err != nil {
		return err
	}
	doc := map[string]any{
		"accounts": state.LastNonce,
		"balances": balances,
		"frozen":   frozen,
		"applied":  len(state.Applied),
		"batches":  batches,
	}
	enc, err := json.MarshalIndent(doc, "", " ")
	if err != nil {
		return err
	}
	return os.WriteFile(*outPath, enc, 0o644)
}
