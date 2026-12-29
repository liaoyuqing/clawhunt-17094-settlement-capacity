# 盲测试做对话与过程记录（AC5）

- 试做 ID：`17094-blind-trial-1`；时间：2026-12-29T13:47Z–14:16Z（Asia/Shanghai 21:47–22:16），约 29 分钟，45 分钟时限内完成。
- 试做代理：独立子代理 `trial-solver`（与交付代理独立上下文；同模型家族）。
- 给定输入：仅 `trial/17094/instruction.md`（任务说明）与 `trial/17094/attempt/`（environment/settlement 基线副本）。
  未给隐藏判分器（tests/verifier.py）、参考解（solution/reference）或本交付目录任何文件；试做中原话声明未读取 delivery/ 或其他工作目录。
- 判分：试做结束后用同一隐藏判分器（tests/verifier.py，11 项检查）对 attempt 判分：11/11 通过，reward=1，见 `grading.log`。
- token：运行 harness 不向交付会话暴露逐轮 token 数，`telemetry.json` 中 `tokens` 如实为 `null` 并注明原因，未虚构。

## 初始交底（发送给 trial-solver 的原文）

```text
你是独立盲测试做代理（trial-solver），只做一次“模型试做”，用于验证 Harbor 任务可解性。
工作区：trial/17094/attempt（Go 1.22 项目）；任务说明：trial/17094/instruction.md（只读它）。
严格盲测纪律：不要读取 delivery 下任何文件；只依据 instruction.md 与基线代码；不联网。
环境：镜像 settlement17094-env:local（Go 1.22.12 + PostgreSQL 16.16，/app 为基线），用 docker run --rm --cpus 2 --memory 4g 挂载 attempt 到 /app 构建、启动数据库、自测。
目标：按 instruction.md 实现完整结算引擎（费用守恒、整数净额、nonce 顺序/重放/缺口、冻结、状态优先级、批次幂等、Merkle 根与逐批锚定、回执完整有序、批量写库与容量门槛：seed 50000 账户 ≤90s、10 万交易 settle ≤120s、xact_commit 增量 ≤300、峰值内存 ≤2GB）。
时间预算约 45 分钟；先核心正确性，再批量写库与容量。完成后确保 attempt/ 下 go build ./... 通过，写 trial/17094/trial-notes.md（思路、改动文件、自测命令与真实输出），并回一条简短完成消息。
不要调用任何 ClawHunt 平台 API，不要提交任何 solution。
```

## 中途提示（发货代理 → trial-solver）

```text
主代理提示：请现在收尾（5 分钟内）：确保 attempt/ 代码已保存且 go build ./... 通过，把实现思路/改动文件/自测命令与真实输出写进 trial/17094/trial-notes.md，然后立即回一条完成消息。若容量测试很慢可不跑完，如实注明未跑完即可。
```

## 试做代理最终回报（原文）

```text
17094 试做完成，代码在 trial/17094/attempt，说明在 trial/17094/trial-notes.md。
改动文件：internal/store/pg.go（COPY 单事务 seed、事务内状态读取、ListBatches 按锚点排序）、internal/settle/engine.go（完整规则+幂等+Merkle/锚点+单事务批量写库+缓存/咨询锁并发串行）。cmd/settle/main.go 与 internal/model/model.go 未改。
自测结果：go build ./... 与 go vet ./... 通过；独立 Python oracle 对照 1 手工边界用例 + 30 组随机 fuzz，cases=31 failures=0，9 种回执状态全覆盖（DB 的 balances/accounts/applied_txs/batches/anchors/receipts、stdout、-out 全部逐项一致）；并发 4 进程锚点高度 [1,2,3,4] 稠密、同 batch 竞态恰一胜者、dump 校验均 PASS。
容量：(2 CPU/4GB) seed 5 万账户最慢 8.82s / 9.4MB RSS；10 万交易单批最慢 13.86s / ~150MB RSS；xact_commit 实测增量 6（含测量 psql 与后台统计；引擎每新批次仅 1 次 Commit，理论上单批=1），远低于 300；验证脚本全量核对 100000 回执/applied、50001 nonce、400008 余额行、anchor/batch 行全部一致。
交付目录仅保留源码（bin 构建产物已删），未读取 delivery/ 或任何其他 trial/work 目录。
```

## 试做代理自测说明（trial-notes.md 摘要）

- 改动仅 2 个文件：`internal/settle/engine.go`（381 行 diff）与 `internal/store/pg.go`（124 行 diff）；`cmd/settle/main.go`、`internal/model/model.go` 未改。
- 语义选择与任务说明一致：`DUPLICATE_TX` 先于其他校验；批次重复（`DUPLICATE_BATCH`）不写库、不出锚点、返回 `merkle_root:""`；空批次落 batch 行与 `sha256("")` 锚点；每批单事务 + advisory xact lock，锚点高度稠密。
- 自测：`go build ./...`、`go vet ./...` 通过；独立 Python oracle 31 个用例（含 1 手工边界 + 30 fuzz）全部一致，覆盖 9 种状态；并发 4 进程锚点高度 [1,2,3,4]、同 batch 竞态恰一胜者。
- 容量自测（其容器内）：seed 最慢 8.82 s，100k 交易 settle 最慢 13.86 s，峰值 RSS 约 150 MB，`xact_commit` 增量 6。
- 自测脚本位于 `trial/17094/selftest/`，不在交付仓库内。

## 隐藏判分结果

同一隐藏判分器结果：**11 passed / 0 failed / total 11 / reward=1**，`verifier_exit=0`；
CAPACITY_METRICS：seed 7.4 s、100,000 交易 settle 15.2 s、`xact_commit` 增量 6、峰值 RSS 163.9 MB、applied 93,825。
日志：`docs/ac5-trial/grading.log`；补丁范围/哈希/日志一致性审计：`docs/ac5-audit.txt`。
