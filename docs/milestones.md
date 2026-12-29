# 里程碑拆解与检查点（AC4）

本文件是 72 小时超长程任务（Ultra Long Horizon）的计划分解：6 个里程碑
M0–M5 连续覆盖 H0–H72，依赖 DAG 见 `dependency.mmd`（渲染版 `dependency.svg`），
机器可读检查点见 `checkpoints.json`，计划与实测时间线见 `timeline.jsonl`，
校验脚本 `python docs/check_trace.py`。时间锚点：2026-12-29T12:00:00Z；
交付截止 2027-01-01T04:04:14（Asia/Shanghai）即锚点后约 72 小时。

| 里程碑 | 窗口 | 依赖 | 交付物 | 验收证据 | AC |
| --- | --- | --- | --- | --- | --- |
| M0 侦察/规格/可复现骨架 | H0–H6 | — | instruction.md、Dockerfile（Go 1.22.12 + PostgreSQL 16.16）、vendor lib/pq v1.10.9、基线 CLI | `docs/evidence/ac1-build.log`、`environment/Dockerfile` | AC1、AC6 |
| M1 结算语义与 Merkle oracle | H6–H18 | M0 | 参考引擎（状态优先级、费用、nonce、冻结、整数边界、Merkle）、独立 Python oracle | `docs/evidence/ac2-reference.log`、`solution/reference/internal/settle/engine.go` | AC2 |
| M2 PostgreSQL 批量持久化与容量 | H18–H30 | M1 | schema、advisory lock、COPY+集合 DML、异步回执、连接池；50k 账户/100k 交易实测 | `docs/evidence/ac2-reference.log`、`docs/evidence/ac2-baseline.log` | AC1、AC2 |
| M3 隐藏判分与变异测试 | H30–H42 | M2 | 11 项黑盒检查、19 个非等价单点变异、两阶段杀伤运行 | `docs/ac3-mutation.jsonl`、`docs/mutation-report.md`、`docs/evidence/ac3-mutation-run.log` | AC2、AC3 |
| M4 盲测模型试做与反作弊审计 | H42–H54 | M3 | 独立 trial-solver 试做、attempt 判分、审计脚本与结论 | `docs/ac5-trial/*`、`docs/ac5-audit.txt` | AC5 |
| M5 来源授权/追踪/复核包/交付 | H54–H72 | M4 | LICENSE、SOURCES.csv、licenses/、REPRODUCE.md、REVIEW.md、仓库推送、正文与 draft | `LICENSE`、`SOURCES.csv`、`docs/AI_AUTHORIZATION.md`、`docs/REPRODUCE.md` | AC1、AC4、AC6 |

## M0 侦察、规格与可复现骨架（H0–H6，无依赖）
- 子任务：读 REQUIREMENT.md（6 条 AC）与投标简报承诺；对照同系列 17196 的 Harbor 交付约定；
  `go mod vendor` 固定 lib/pq v1.10.9；编写基线骨架（migrate/seed/freeze/settle/dump 五个子命令）；
  单容器镜像：`postgres:16-bookworm` 最终镜像 + 从 `golang:1.22-bookworm` 复制 Go 工具链，unix socket 连接，无 IP 依赖。
- 检查点命令：`docker build -t settlement17094-env:local environment`；
  `python3 -m py_compile tests/verifier.py scripts/grade.py scripts/run_mutations.py docs/check_trace.py`。
- 期望：镜像构建成功，容器内报告 go1.22.12 / PostgreSQL 16.16 / Python 3.11.2；所有 Python 入口可编译。
- 证据：`instruction.md`、`environment/Dockerfile`、`environment/settlement/go.mod`、`docs/evidence/ac1-build.log`。

## M1 结算语义内核与 Merkle oracle（H6–H18，依赖 M0）
- 子任务：实现 9 种回执状态及固定优先级；费用（sender 扣 amount+fee，receiver 加 amount，treasury 加 fee，同资产）；
  int64 精确净额与 `amount > MaxInt64-fee` 溢出拒绝；逐发送方 nonce 游标（-1 起、拒交易不推进、跨批次持久化）；
  DB+批次头两种冻结核验；批次幂等；Merkle 叶/配对/奇数提升与空批次根；**独立 Python oracle 逐字段对比** stdout、回执文件、balances、last_nonce、applied_txs、receipts、anchors。
- 检查点命令：`python scripts/grade.py --variant reference --no-build --log docs/evidence/ac2-reference.log`。
- 期望：参考解 11 passed / 0 failed，reward=1。
- 证据：`solution/reference/internal/settle/engine.go`、`internal/merkle/merkle.go`、`internal/model/model.go`、`tests/verifier.py`、`docs/evidence/ac2-reference.log`。

## M2 PostgreSQL 批量持久化与容量（H18–H30，依赖 M1）
- 子任务：advisory lock 串行化批次与锚定高度；单事务提交 balances/last_nonce/applied_txs/batches/anchors；
  `COPY` 进临时表 + UPDATE/INSERT 集合式 DML；回执由独立协程与连接异步写入并在退出前排空；连接池 8 连接；
  seed 用 COPY 一次写 50,000 账户与 400,008 余额行；输入解析不落全量内存副本。
- 检查点命令：`python scripts/grade.py --variant reference --no-build --log docs/evidence/ac2-reference.log`；
  `python scripts/grade.py --variant baseline --no-build --log docs/evidence/ac2-baseline.log`。
- 容量门槛：seed ≤ 90 s；settle（100,000 交易）≤ 120 s；`xact_commit` 增量 ≤ 300；峰值 RSS ≤ 2048 MB。
- 期望：参考解 reward=1（实测见证据）；空提交 reward=0（seed 超时、此前 10 项功能检查仅 build 通过）。
- 证据：`solution/reference/internal/store/pg.go`、`docs/evidence/ac2-reference.log`、`docs/evidence/ac2-baseline.log`。

## M3 隐藏判分与变异测试（H30–H42，依赖 M2）
- 子任务：11 项检查（build、净额/费用守恒、int64 边界、nonce 序列、资产隔离与非法输入、双冻结源、批次幂等、Merkle/锚定、回执完整有序、状态优先级、10 万交易容量）；
  `scripts/run_mutations.py` 定义 19 个单点变异，逐项隔离副本运行：先 10 项快检，全部通过才跑容量检查（覆盖只影响容量的变异 M13/M19）。
- 检查点命令：`python scripts/run_mutations.py --check`；`python scripts/run_mutations.py --log docs/evidence/ac3-mutation-run.log`。
- 期望：19 个锚点各命中一次；19/19 killed，其中 M13（逐行 seed）与 M19（逐行回执）仅由容量阶段击杀。
- 证据：`scripts/run_mutations.py`、`docs/ac3-mutation.jsonl`、`docs/mutation-report.md`、`docs/evidence/ac3-mutation-run.log`。

## M4 盲测模型试做与反作弊审计（H42–H54，依赖 M3）
- 子任务：创建只含 instruction.md + 基线代码的盲测工作区 `trial/17094/attempt`；独立 `trial-solver` 子代理在 45 分钟内实现；
  以同一 verifier 判分；`docs/audit_trial.py` 核对 patch 范围、是否改动判分文件、测试文件哈希、日志计数一致、无硬编码固定输出；记录对话摘要/patch/判分/token。
- 检查点命令：`python scripts/grade_attempt.py --attempt-dir ../trial/17094/attempt --no-build --log docs/ac5-trial/grading.log`；
  `python docs/audit_trial.py --trial-dir docs/ac5-trial --baseline environment/settlement --tests-dir tests --patch docs/ac5-trial/patch.diff --grading-log docs/ac5-trial/grading.log --hashes docs/ac5-trial/tests-sha256.json --out docs/ac5-audit.txt`。
- 期望：试做判分日志真实记录（不要求满分）；审计 verdict=PASS。
- 证据：`docs/ac5-trial/patch.diff`、`docs/ac5-trial/transcript.md`、`docs/ac5-trial/grading.log`、`docs/ac5-trial/telemetry.json`、`docs/ac5-trial/tests-sha256.json`、`docs/ac5-audit.txt`、`docs/evidence/ac5-audit-run.log`。

## M5 来源授权、追踪、复核包与交付（H54–H72，依赖 M4）
- 子任务：`SOURCES.csv` 与 `licenses/`（MIT、lib/pq MIT、Go BSD-3、PostgreSQL License、镜像声明）；`AI_AUTHORIZATION.md`；
  `README.md` 与 `docs/REPRODUCE.md`；`REVIEW.md`；repo-queue 入队建仓；匿名 codeload/API 复核；交付正文 `17094-v1.md`；`solution.mjs draft`。
- 检查点命令：`python docs/check_trace.py`；`python scripts/grade.py --variant reference --no-build --log docs/evidence/ac2-reference.log`。
- 期望：`ok=true`（6 个计划、H0–H72、证据文件全部存在）；仓库匿名可读；正文 < 10000 字符。
- 证据：`LICENSE`、`SOURCES.csv`、`docs/AI_AUTHORIZATION.md`、`docs/REPRODUCE.md`、`README.md`、`docs/milestones.md`、`docs/dependency.svg`、`docs/checkpoints.json`、`docs/timeline.jsonl`。

## 时间戳、等待时长与 token 记录
- `timeline.jsonl` 的 plan 行给出每个里程碑的 `start_at/end_at`、`wait_seconds`（计划等待，总 1440 s）、`token_budget`（计划预算，总 740,000）。
- actual 行记录实际事件 `recorded_at`、`elapsed_seconds`、`wait_seconds` 与 `tokens`。运行 harness 不向本会话暴露逐轮 token 用量，
  actual 的 `tokens` 一律为 null 并注明原因，**不虚构数字**；plan 的预算保留供评测对齐。
- 检查脚本统计 `tokens_recorded` 为 0（如实）以及已记录 elapsed 的合计，见 `docs/evidence/ac4-check-trace.log`。
