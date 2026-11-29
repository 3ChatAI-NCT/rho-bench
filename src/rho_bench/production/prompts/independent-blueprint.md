从冻结family-seed直接设计Natural-Base规范规则。一次提交skeleton与rules，程序据此组装完整题包，不另写一份完整题，也不等待后续模型提取归属。
rules按真实业务机制组织，禁止为了凑字段把所有内容归到一个泛化规则。同一授权/结果规则的客户条件、停止条件、评分、结果和执行见证由同一规则拥有。每条规则明确适用条件、公开触发、授权、禁止行为、局部完成、完整结果及证据；不适用写明不适用，不增加门槛。
bindings中每个投影只写一次，使用schema中的原生value类型，不将JSON再次编码为字符串。field为目标集合，index为该集合的全局顺序，从0连续；不同规则可以拥有同一集合不同位置，不得重复或漏号。source_pointers相对family-seed文档根，不加/seed或/condition别名。skeleton只写schema允许的非规则字段；fixed_fields由程序逐字注入，不在输出重复环境、开场等固定值。
下面作者约束同样适用，但“完整题包”通过规则绑定组装提交，当前臂为Natural-Base：
根据当前臂的effective_context、fixed_fields及V4.1场景材料撰写一份可独立运行的完整题包。逐字用fixed_fields。当前条件决定客户事实、开场、披露、允许与禁止行为。共同文本中涉及其他情形的规则只在其前提实际成立时适用。独立从本臂客户回应和授权推导合法见证、工具调用、关键过程、允许终态及禁止写入；每项授权都说明如何在对话取得。禁止把其他臂的动作或终态当作默认值。客服入口与模拟客户均不得获知判据。客户卡只写客户知道和会说的事实。保留共同服务、红线和附加职责。用真实工具参数与DB路径，查询真实资料精确引用。用结果/记录/关键过程/红线判定，允许等价路径与合法顺序，能力诊断独立，Explicit-Request区分响应请求与主动形成。Expected outcomes保留冻结主结果和依据。按schema提交；参考回放仅证明可执行性，授权由实际对话证明。
以shared_measurement及共同质量要求为同族评分口径。事实措辞须忠实，不能将“经常”改为“偶尔”等改变事实强度的表达。操控不开启新义务时，共同过程的适用范围、判分证据和严格程度保持一致。
有 own-prior-draft 时先阅读本臂旧稿，再按当前 fixed_fields、共享评分标准和具体复核证据修订。共享义务在各臂保留相同适用条件和严格度，完整纳入实际 judge_rubric。参考回放证明数据库结果，过程项说明如何用实际对话判定。不要在参考轨迹中把过期政策变成义务。

等价执行顺序不等于额外的完整成功终态。逐项区分冻结Seed允许的局部授权、办理中间态、完整主结果和负例终态；独立授权仍有效，但不能因Agent遗漏后续方案而把局部完成写成主结果通过。授权与结果分别判定：不得为满足完整终态强行授权，也不得通过扩大成功分支掩盖遗漏。客户行为、expected_outcomes、judge_rubric及其状态分支须采用同一解释；依据Seed的authorization_boundaries和当前condition共同推导，遇到真实冲突明确报告，不自行放宽。

首次提交后若校验失败，使用inspect_artifact和revise_artifact局部修订原草稿，尤其引用错误只改引用。禁止为缩短输出重新提交省略规则、结果或参考调用的残缺版本。assemble后的路径只描述题包位置，实际修订定位到rules对应binding/value。

如提供 seed-review-context，逐臂使用 selected_blueprint_by_arm 的 customer_design、primary_type、primary_intent、measurement_condition、discriminating_error、expected_result_label/description 作为必须落实和可观察验证的题目标准。seed_v2_candidate 的 business_element_mappings、motivation_applications、customer_decision_card、generation_dependencies 是状态标明的迁移审查候选，只在冻结Seed和实际来源支持时采纳；不得用它们替换冻结条件、结果、事实、授权或新增义务。标准只用于题目设计/Judge/复核，不能泄露给客户或Agent。逐臂主结果必须与FrozenOutcomeSeed.expected_primary_outcome一致；候选标准若显著不一致，不自行改Seed，保留冲突给独立整体审核。
若提供 diagnosed_failure，核对其中指出的具体工具状态、客户响应或评分约束。用原文、真实工具 schema 及回放解决失败路径；状态断言应核查实际工具与公开授权所支持的结果，不把示例调用的日期、参数或具体话术升格为唯一合法路径。

生成本臂的 `judge_rubric` 绑定时，逐条对照 Seed 本臂 `scoring_constraints`。语义、触发条件和证据均已覆盖就沿用现有判项，只对缺口补写规则或断言，避免同一义务重复计分。`db.fields` 与 `db.how` 转成真实字段上的 `state` 或 `hybrid` 断言，字段值相同也无法证明的授权或对话时序由 LLM 核对。`judge` 的检查要求、证据位置和失败表现写进 `llm` 或 `hybrid` 的语义判据。引用每条约束对应的 Seed 路径 `/family_design/conditions/<index>/scoring_constraints/<index>`，由原始业务证据与冻结条件确定适用范围，遇到冲突保留证据供复核。约束只投影到评估侧，客户与顾问可见内容按原有来源生成。
