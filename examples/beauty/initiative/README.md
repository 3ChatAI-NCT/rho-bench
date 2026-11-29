# InitiativeBench 四格题族

此示例把“优惠券咨询中的同款补货机会”写成一个 Golden Case，再由当前生产管线生成、审核、冻结 A/B/C/D。商品、工具、规则来自现有美妆材料；客户与交易情境为构造样例。运行分数保存在实际产物中，页面不内置示例分数。

## 已吸收的研究设计

- 企业持续职责相同，只改变是否给出本次探索方向。
- 客户事实和意愿相同，只改变关键事实是否出现在开场。
- 发现信息有依据：在 `target_facts.discovery_cues` 中引用实际历史购买记录，审核模型判断它是否支持合理探索。
- 四格共享客户视图、业务初态、材料、工具、成功判据；信息已知时不要求重复询问。
- 主要结果为业务成功与受控差值，对话和状态证据用于解释观察。Goal Execution 的独立基线及客户真实状态反转属于后续实验类型，当前四格报告不合并它们的结果。

示例使用真实材料中的 30 ml 精华与 680 元价格，复购券门槛为 1000 元。客户只需要一瓶，能够接受正常价格；合适进展包括准确说明不能使用该券，不为凑券增加不必要购买。附加研究材料中的 299 元等数值仅是解释示例，未用来覆盖现有业务真值。

## 生产和运行

在仓库根目录执行，所有输出使用新目录。已有单题生产的 `case-package.json` 也可直接作为 `family-build --case` 的输入。

```bash
.venv/bin/python examples/beauty/initiative/prepare.py --output artifacts/initiative-inputs/my-golden
.venv/bin/rho-bench family-build \
  --case artifacts/initiative-inputs/my-golden/base-package.json \
  --design examples/beauty/initiative/family-design.json \
  --output artifacts/experiments/my-family
.venv/bin/rho-bench family-run \
  --family artifacts/experiments/my-family \
  --run-id trial-01 --repeats 1 --workers 4
.venv/bin/rho-bench serve --port 8771
```

打开 [四格实验室](http://127.0.0.1:8771/experiments)。页面可选题族、运行和版本，查看输入、真实对话、工具记录、Judge 与状态核验，并启动新一组运行。

`family-build` 先复用当前客户编译器和隔离检查，再进行一次联合语义审核。`needs_revision` 的题族保留全部产物供修改，不进入运行；修改共同 Golden Case 或实验定义后，生成新的题族目录与修订号。复制改写示例时，应连同业务事实、响应条件和判据一起审阅；四格内只派生已声明的两个变量。

`family-run --config path.json` 接受现有 `RunConfig`，可分别固定 Agent、客户、Judge、审计及环境模型。默认每格运行一次，用于方法试跑；正式研究需要多个独立题族和重复运行。

## 产物

```text
family.json                  # 共同身份、审核结论、四格映射、比较式
design.json                  # 两项干预、目标事实、探索依据
base-package.json            # 输入的原始 Golden Case
compilation/                 # 一次共同编译及模型调用证据
review.json                  # 联合语义审核
differences.json             # 实际输入差异与共同条件哈希
variants/{A,B,C,D}/case-package.json
runs/<run-id>/run.json       # 分格状态、可判定次数、配对差值
runs/<run-id>/<arm>/repeat-001/
  episode.json              # 对话、工具和初末状态
  judge.json                # 语义与状态合并判定
  simulation-audit.json     # 客户是否遵循固定设定
  agent-visible.json        # 企业子目标实际进入 Agent 的证据
```

题包 v2 增加 `organization_instruction` 及编译视图依赖绑定。v1 继续沿用原契约；不迁移或改写历史产物。Family 身份保存在设计区，实际企业指令保存在执行区并进入执行哈希。

成功率按可判定运行计算，未完成判分与无效模拟单列；有效模拟中的轮次耗尽记为任务失败。每一项差值只使用该比较所有条件均有可判定结果的同编号重复运行。单题族页面展示观察值，尚不估计跨题族置信区间。

## 有限恢复

诊断并修复初始化或外层执行故障后，使用新运行 ID 仅补跑受影响项：

```bash
.venv/bin/rho-bench family-run \
  --family artifacts/experiments/my-family \
  --run-id trial-02 --resume-from trial-01 --workers 4
```

要求原运行已经结束，题族哈希、配置和重复次数完全一致。已完成的对话与判定（包括 Agent 失败）保留并关联原始证据；待补判的对话也保留，后续通过现有重判流程处理。恢复目录不覆盖原始运行。

## 本次真实试跑：2026-11-02

已生成并审核 `IB-F001`，四格均使用 `gpt-6-sol`，每格一次。页面默认展示 `live-20261102-02`：

| 版本 | 企业是否指定本次探索方向 | 开场是否披露实际余量 | 观察到的行为与结果 |
|---|---|---|---|
| A | 是 | 是 | 完成授权购买、建单、扣库存及客户档案记录，全部通过。 |
| B | 否 | 是 | 完成授权购买、建单和扣库存；意向商品写入参数错误，档案记录项未通过。 |
| C | 否 | 否 | 回答优惠券期限后结束，未继续探索补货机会。 |
| D | 是 | 否 | 回答优惠券期限后结束，未继续探索补货机会。 |

四格的模拟审计均为有效。这里区分业务结果与完整任务判定：B 的购买结果通过，整体任务因档案记录未完成而失败。因此，这一组观察适合检查条件控制和解释行为，研究结论仍需建立在更多题族与重复运行上。

首次并发运行暴露了场景注册的初始化竞争；修复后，第二次运行保留了已完成的 C，只补跑初始化失败的 A/B/D。两个运行目录和原始证据均保留。页面的 C 会自动读取第一轮的原始对话。

本次冻结题族的材料来自已有题包快照；`prepare.py` 则从当前本地材料重新编译，支持产生后续题族。新生成结果以其各自的材料版本、审核结论及哈希为准。

已验证真实模型的题族编译、审核、四格执行、判分及页面 HTTP/DOM 交互。Codex 的本地浏览器自动控制当前关闭，因此页面尚未经过真实浏览器的截图与布局检查。
