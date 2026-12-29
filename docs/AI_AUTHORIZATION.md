# AI 使用与再许可说明

本项目（`clawhunt-17094-settlement-capacity`，含 Harbor 任务说明、基线代码、参考解、
判分测试、变异脚本、文档与合成数据）由交付代理 Halcyon 于 2026-12-29 为 ClawHunt 订单 17094 原创编写。

## 授权范围
- 仓库内由本项目作者原创的全部内容以根 `LICENSE`（MIT）发布：允许使用、复制、修改、合并、
  发布、分发、再许可和销售；允许用于 AI 模型的训练、微调、评测与基准构建，允许改写加工。
- `docs/ac5-trial/` 中的试做产物（attempt 补丁、对话摘要、判分日志）由同一个模型家族在盲测环境中
  自动生成，属于本项目原创产出，同样以 MIT 授权纳入训练与评测。
- 第三方组件保留各自许可证：Go 工具链（BSD-3-Clause）、`github.com/lib/pq` v1.10.9（MIT，见
  `vendor/github.com/lib/pq/LICENSE.md` 与 `licenses/libpq-MIT.txt`）、PostgreSQL 16.16（PostgreSQL License）。
  Docker 基础镜像 `golang:1.22-bookworm` 与 `postgres:16-bookworm` 是官方镜像，仅用于构建环境，
  其内含软件的许可证见 `licenses/THIRD_PARTY.md`；本仓库不再分发这些二进制。

## 数据来源
- 全部账户、资产、余额、交易、批次、区块/锚点、回执与负载数据由 `tests/verifier.py` 中的
  固定种子生成器（`seed 20261229`）或 `settle seed` 命令合成，属于统计构造数据。
- 不含任何真实生产数据、真实区块链地址、真实交易、有效凭证、密钥、个人信息或无权交付的第三方内容。

## 声明
- 未复制任何第三方专有代码；参考解与基线均为本次编写，算法（SHA-256 Merkle 树、整数净额）为公开常识。
- 测试中出现的 `acct-NNNNNN`、`treasury` 等标识符均为合成标识。
