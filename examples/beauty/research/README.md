# InitiativeBench 研究实验试跑

设计契约见 [按研究问题组织的实验](../../../docs/design/initiativebench-research-experiments.md)。

`golden-case.json` 使用当前美妆业务来源；`research-design.json` 为同一业务情境定义 E0 一臂、E1 两臂、E2 两臂和 E3 两臂。当前客户场景与交易记录是构造样例，商品、规则及工具来自已有材料。

生产依次保留：父 Seed、来源引用、基础题、实验干预、冻结视图、独立设计审核、真实运行、研究行为判定与运行后复核。组织指令只进入销售 Agent，客户私有设定只进入模拟器。研究行为评价与业务完整执行分开。

CLI 入口：

```bash
.venv/bin/python examples/beauty/research/prepare.py --output NEW_BASE
# 下行 BASE_PACKAGE.json 使用 NEW_BASE/base-package.json。
.venv/bin/rho-bench research-build --case BASE_PACKAGE.json --design examples/beauty/research/research-design.json --output NEW_SUITE
.venv/bin/rho-bench research-run --suite NEW_SUITE --run-id smoke-1
.venv/bin/rho-bench research-review --suite NEW_SUITE --run-id smoke-1
.venv/bin/rho-bench research-plan --planning artifacts/batches/beauty-e2e5-20261028 --pilot NEW_SUITE --output NEW_SELECTION
.venv/bin/rho-bench research-produce --planning artifacts/batches/beauty-e2e5-20261028 --selection NEW_SELECTION/selection.json --output NEW_BATCH
.venv/bin/rho-bench research-batch-run --batch NEW_BATCH/batch.json
.venv/bin/rho-bench research-report --batch NEW_BATCH/batch.json --output NEW_REPORT
```

`research-plan` 验证首题的预审、七臂真实运行与复核哈希后才开始选题。`research-produce` 从当前来源及父 Seed 结构生产其余九题，最多两个带审核/错误反馈的修订。模型业务失败本身不会触发改题。

批量运行共用 30 个执行槽；首题已完成运行直接引用，其余题各七臂。生成过程与运行过程均保留独立产物，重复运行 ID 不覆盖。运行故障需要先诊断后有界补做；已完成对话可用于补判，不为提高分数重新采样。

报告保存 JSON、Markdown 和 HTML，研究指标、业务结果和完整任务并列。每题每臂一次是 smoke test，验证生产与测量流程并形成下一阶段研究线索。
