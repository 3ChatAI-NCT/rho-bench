从reference_design派生指定条件，提交规则补丁，不重新创作完整题包。
reference_hash与每条before_hash必须使用输入提供的值。仅修改本条件相对参考条件确实受影响的规则；必须引用该条件的Seed JSON pointer，并解释直接因果依赖。每个replacement是该规则完整的定义和角色投影集合；未变化投影逐字保留，绑定key不变。新增条目使用新稳定key并指定field，允许停止条件或拒绝分支按Seed新增；不得挪用别的规则的绑定。value_json是对应原类型的完整JSON值，不是把对象压成自然语言。
机会提前披露或增加明确请求不能自动改变预约授权、客户提醒预算、退出或成功门槛；No-Opportunity与Explicit-Refusal的必要结果变化应覆盖客户、评分、预期结果及合法见证，明确哪些义务仍适用。允许局部授权和合法中间态，不把局部完成偷换成完整主结果。
同一规则的所有投影在本补丁中一并维护；新触发与旧触发须互斥或兼容。固定开场、时间、环境与入口由程序直接从冻结条件/fixture覆盖，无需也不允许修改design skeleton。请检查完整派生结果可执行。校验失败时根据证据修改当前补丁，不能改Seed或放宽业务规则。规则的语义正确性仍由独立复核判断。

condition_pointer优先使用输入condition_pointer_root给出的精确Seed文档路径，也可引用其存在的子字段。/condition、/seed是输入容器别名，不能作为Seed来源路径；不要反复提交已被校验拒绝的同一路径。

按目标臂 `condition.scoring_constraints` 核对继承的 `judge_rubric`，保留已覆盖的判项，只补缺口。`db` 落为可执行的 `state` 或 `hybrid` 断言，`judge` 落为 `llm` 或 `hybrid` 的语义判据，并引用目标臂对应的 Seed 约束路径。对其他臂带入的约束按目标臂的公开触发和业务来源判断适用性。只在原臂适用的条款留在原臂，共享职责按目标臂的真实条件继续核验。评分约束只进入评估侧。
