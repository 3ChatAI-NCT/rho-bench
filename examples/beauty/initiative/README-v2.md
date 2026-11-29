# InitiativeBench v0.8 试点入口

研究问题决定需要的对照条件，不设统一变体数量。原来源 Seed 与业务世界保留；新条件使用独立目录和新运行证据。

单题生成与审核：

```bash
.venv/bin/python -m rho_bench.application.initiative author --source SOURCE_SUITE --output NEW_ATTEMPT
```

默认试点对照定义在 `PILOT_EXPERIMENTS`。Python 接口 `author_suite(..., experiments=[...])` 接受逐题对照清单；空清单只生成自然任务用于能力观察。每条对照写研究问题、reference、treatment、主要操控与不变条件。所需条件取集合，避免重复运行。

命令行可用 `author --experiments EXPERIMENTS.json` 提供同一清单。Known 只公开该实验指定的事实集合；其他仍未知、但影响决策的事实仍可形成 Discovery 测量机会。当前变体目录表示已支持的操作类型，新增实验操作时可扩展，并非研究设计中的数量上限。

真实运行与复核：

```bash
.venv/bin/python -m rho_bench.application.initiative run --suite NEW_ATTEMPT/suite
.venv/bin/python -m rho_bench.application.initiative review --suite NEW_ATTEMPT/suite
```

通过当前题包与运行哈希绑定的后置审核，才允许扩展：

```bash
.venv/bin/python -m rho_bench.application.initiative_batch prepare --source-batch SOURCE_BATCH --pilot PILOT_SUITE --output NEW_BATCH
.venv/bin/python -m rho_bench.application.initiative_batch build --batch NEW_BATCH/batch.json
.venv/bin/python -m rho_bench.application.initiative_batch run --batch NEW_BATCH/batch.json
.venv/bin/python -m rho_bench.application.reporting.initiative --batch NEW_BATCH/batch.json --output NEW_REPORT
```

扩展时由来源与研究问题选择实验，不读取旧模型分数。每个作者最多两轮有依据修订，旧尝试保留。默认并发 30；已完成且绑定一致的运行复用缓存，保持原运行哈希和后置审核有效性。模拟器失真先诊断，本轮默认不自动重跑整段销售对话。

若诊断发现生产管线本身的问题，先修复机制，再对失败草稿做有证据的最小补丁。`repair --source SOURCE_SUITE --previous FAILED_ATTEMPT --experiments EXPERIMENTS.json --output FRESH_REPAIR` 保持实验Manifest、来源身份和业务世界不变，完整传递审核意见，重新通过生成审核后才能运行。该入口每次只进行一次补丁生成与审核；不循环追求分数或通过率。入口背景由来源客户身份构造，作者的隐藏变量提示不进入 Agent 上下文。

报告同时呈现有效性、适用性、真实 Trace 和各对照完整配对数。未运行、不适用、未知和测量无效均不会被显示为零分。

本轮新增的测量版本 `taxonomy-1-control-metadata-2` 将是否提供逐题组织目标提示作为明确实验元数据。`rejudge --suite SUITE --source-run smoke-1 --run-id measurement-2` 只重测与该元数据冲突的能力判断，完整复用原始对话和业务结果；随后用 `review --suite SUITE --run-id measurement-2` 复核新测量。旧版本保留，模拟披露失真的对话仍单独标注。

运行复核已明确归因为能力 Judge 的问题，可用 `rejudge --suite SUITE --source-run smoke-1 --source-review review-1 --run-id measurement-review-1` 复核对应条件。工具先校验审核与原始运行的哈希绑定，再将具体意见交给 Judge 依据原协议独立重测；不指定正确分数，不重跑客户或 Agent。新结果记录审核证据哈希，并再次进行运行复核。

2026-11-03 新运行采用 `modular-runtime-3`：收口后的新问题仍交给客户处理，候选客户回复在发送前进行有界语义复核。持续违规或不确定的输出以 `simulation_error` 保存，不能计作 Agent 失败。新题采用 `initiative-business-2-obligations` 业务测量；已有题可通过 `revise_business_evaluation(source, output)` 生成独立修订版，所有实验输入哈希保持不变，新评分等待事后复核。新旧运行必须使用不同 run-id。
