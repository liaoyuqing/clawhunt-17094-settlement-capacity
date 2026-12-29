# 变异测试报告（AC3）

判分套件共 11 项黑盒检查（10 项功能/语义 + 1 项 10 万交易容量）。为证明测试能抓错，
`scripts/run_mutations.py` 对参考解做了 **19 个单点非等价变异**（M01–M19），逐个在隔离副本中
覆盖到新容器，先跑 10 项快检，全部通过才跑容量检查；任一检查失败即记为 killed。
真实运行日志：`docs/evidence/ac3-mutation-run.log`；逐项机器可读结果：`docs/ac3-mutation.jsonl`。

结果：**19/19 killed**（`MUTATION_SCORE 19/19 killed in 682.2s`，运行时间 2026-12-29）。
其中 M13（seed 改逐行 autocommit）与 M19（回执改逐行 autocommit）在快检阶段全部通过，
只被 `test_11_capacity_100k` 击杀，证明容量门槛（seed 时间 / xact_commit 预算）独立有效。

| ID | 文件 | 变异（单点） | 为何非等价 | 击杀阶段 | 失败检查 | 结果 |
| --- | --- | --- | --- | --- | --- | --- |
| M01 | `internal/settle/engine.go` | fees are debited from the sender but never credited to treasury | per-asset supply is no longer conserved after any tx with fee > 0 | fast | test_02_netting_fee_conservation, test_04_nonce_sequencing, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered | killed |
| M02 | `internal/settle/engine.go` | fee is not debited from the sender | sender pays only the amount, so fee < 0 in accounting terms and treasury is over-credited | fast | test_02_netting_fee_conservation, test_04_nonce_sequencing, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered | killed |
| M03 | `internal/settle/engine.go` | int64 overflow guard on amount+fee removed | amount=MaxInt64 with fee=1 is classified by arithmetic instead of INVALID_TX | fast | test_01_build, test_02_netting_fee_conservation, test_03_integer_boundaries, test_04_nonce_sequencing, test_05_assets_and_invalid, test_06_freeze_sources, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M04 | `internal/settle/engine.go` | nonce replay (nonce < expected) is accepted | a replayed sender nonce is applied and rewrites the nonce cursor backwards | fast | test_04_nonce_sequencing, test_05_assets_and_invalid, test_08_merkle_anchor, test_09_receipts_complete_ordered | killed |
| M05 | `internal/settle/engine.go` | nonce gap (nonce > expected) is accepted | sender nonces may skip values and still settle | fast | test_04_nonce_sequencing, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M06 | `internal/settle/engine.go` | sender nonce cursors are not persisted | a second batch accepts nonce 0 again instead of requiring continuity | fast | test_02_netting_fee_conservation, test_03_integer_boundaries, test_04_nonce_sequencing, test_05_assets_and_invalid, test_06_freeze_sources, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M07 | `internal/settle/engine.go` | duplicate tx ids are accepted | a reused tx id (already applied or earlier in the batch) is settled twice | fast | test_07_batch_idempotency, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M08 | `internal/settle/engine.go` | duplicate batch ids are re-executed instead of rejected as DUPLICATE_BATCH | replaying a committed batch id no longer yields all DUPLICATE_BATCH receipts and re-enters the write path | fast | test_07_batch_idempotency, test_09_receipts_complete_ordered | killed |
| M09 | `internal/settle/engine.go` | frozen sender check removed | a frozen sender can still submit and settle transactions | fast | test_06_freeze_sources, test_08_merkle_anchor, test_10_status_priority | killed |
| M10 | `internal/settle/engine.go` | frozen accounts persisted in the database are ignored (header list still honoured) | an account frozen in a previous call can transact in a later batch | fast | test_06_freeze_sources | killed |
| M11 | `internal/model/model.go` | Merkle leaf drops the fee field | anchored root no longer commits to the fee of receipts (two different batches can share a root) | fast | test_02_netting_fee_conservation, test_03_integer_boundaries, test_04_nonce_sequencing, test_05_assets_and_invalid, test_06_freeze_sources, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M12 | `internal/store/pg.go` | anchor row is not inserted for a settled batch | balances and receipts change but no Merkle anchor is recorded | fast | test_02_netting_fee_conservation, test_03_integer_boundaries, test_04_nonce_sequencing, test_05_assets_and_invalid, test_06_freeze_sources, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M13 | `cmd/settle/main.go` | seed falls back to per-row autocommit inserts (capacity regression only) | identical final rows, but 400k+ single-row commits exceed the seed time budget | capacity | test_11_capacity_100k | killed |
| M14 | `internal/settle/engine.go` | amount+fee is computed through float64 | amounts above 2^53 lose integer precision, breaking conservation and boundaries | fast | test_03_integer_boundaries | killed |
| M15 | `internal/settle/engine.go` | self-transfer (from == to) is allowed | a self-transfer tx becomes APPLIED instead of INVALID_TX | fast | test_05_assets_and_invalid, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M16 | `internal/settle/engine.go` | treasury is allowed as sender | treasury-originated tx is classified INSUFFICIENT_FUNDS/APPLIED instead of INVALID_TX | fast | test_05_assets_and_invalid | killed |
| M17 | `internal/settle/engine.go` | insufficient-funds boundary accepts spending the entire balance plus one | exact-balance spend is rejected (cur <= cost), a boundary bug | fast | test_03_integer_boundaries | killed |
| M18 | `cmd/settle/main.go` | receipts are written in reverse seq order | output file order no longer matches input position | fast | test_02_netting_fee_conservation, test_03_integer_boundaries, test_04_nonce_sequencing, test_05_assets_and_invalid, test_06_freeze_sources, test_07_batch_idempotency, test_08_merkle_anchor, test_09_receipts_complete_ordered, test_10_status_priority | killed |
| M19 | `internal/store/pg.go` | receipts written one autocommit INSERT per row instead of one batched COPY tx (capacity regression only) | identical rows, but 100k commits blow the 300-commit budget and slow settle | capacity | test_11_capacity_100k | killed |

## 复现
```
python scripts/run_mutations.py --check    # 每个编辑锚点在参考源码中恰好命中一次
python scripts/run_mutations.py --log docs/evidence/ac3-mutation-run.log
```

`--check` 输出：`all 19 mutant anchors match exactly once`（EXIT 0）。
每个变异的完整容器输出保留在 `docs/evidence/ac3-mutation-run.log`；临时变异树写入 `docs/mutants/`，
该目录被 `.gitignore` 排除，不进入公开仓库。

## 覆盖说明
- 语义类：费用守恒（M01/M02）、int64 边界与溢出（M03/M14/M17）、nonce 重放/缺口/游标（M04/M05/M06）、
  重复 tx 与批次幂等（M07/M08）、冻结两来源（M09/M10）、Merkle 叶与锚定（M11/M12）、
  自转/treasury/非法输入（M15/M16）、回执顺序（M18）。
- 容量类：M13 把 seed 换回逐行 autocommit 插入；M19 把回执 COPY 换成逐行 autocommit INSERT。
  两者业务结果完全正确，只有容量检查能击杀，说明「参考解通过」不是仅靠功能正确性。
- 每个变异只改一处行为，互不等价；未采用编译失败或删除测试的伪变异（变异后仍能构建，判分仅因行为差异失败）。
