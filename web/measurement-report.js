// Attach business evidence to its actual graph object; never infer applicability from co-location.
function measureWorldAnnotations(p) {
  const cards=new Map((p.business_cards?.elements||[]).map(c=>[c.element_id,c]));
  const bindings=p.world.measurement_bindings;
  const object=(kind,id)=>{
    const matches=bindings.filter(b=>b.targets.some(t=>t.kind===kind&&t.id===id));
    if(!matches.length)return '<span class="small muted">暂无直接关联卡片</span>';
    const groups=new Map();
    for(const b of matches){
      const c=cards.get(b.card_id),type=c?.type||'业务卡片';
      if(!groups.has(type))groups.set(type,[]);
      groups.get(type).push({b,c});
    }
    return `<div class="measure-object-cards" data-measure-object="${esc(kind+':'+id)}">${[...groups].map(([type,items])=>`<details><summary>${esc(type)} · ${items.length} 项</summary><div class="toolbar">${items.map(({b,c})=>`<button class="ghost" data-measure-binding="${esc(b.unit_id)}"><strong>${esc(c?.name||b.card_id)}</strong><br><span class="small muted">${esc(b.unit_id)}${b.disposition==='extended'?' · 补充表达':''}</span></button>`).join('')}</div></details>`).join('')}</div>`;
  };
  return {
    object,
    region:(r,edges)=>`<p class="small muted">下表与上图按转移编号对应。展开卡片类别查看名称，点击名称阅读条件、职责与依据；关联约束单独标明作用范围。</p><div class="measure-transition-table">${table(['状态转移 / 条件与职责','关联业务卡片'],edges.map(e=>[
      `<strong>${esc(e.id)}</strong><p>${esc(r.states[e.source])} → ${esc(r.states[e.target])}</p><p><strong>条件：</strong>${esc(e.condition)}</p><p><strong>职责：</strong>${esc(e.effect)}</p>${measureJSON(e.evidence,'转移原文依据')}`,
      object('transition',e.id)+(e.constraint_ids?.length?`<details><summary>适用约束 · ${e.constraint_ids.length} 项</summary>${e.constraint_ids.map(id=>{const c=p.world.constraints.find(c=>c.id===id);return `<div class="trace-source"><strong>${esc(id)}</strong><p>${esc(c?.requirement||'')}</p>${object('constraint',id)}</div>`;}).join('')}</details>`:'')
    ]))}</div>${(p.world.relations||[]).filter(rel=>rel.region_ids.includes(r.id)).map(rel=>`<details class="block"><summary>跨流程关系 · ${esc(rel.title)}</summary><p>条件：${esc(rel.condition)}</p><p>影响：${esc(rel.effect)}</p><p>范围：${esc(rel.scope)} · ${esc(rel.timing)}</p>${object('relation',rel.id)}${measureJSON(rel.evidence,'关系原文依据')}</details>`).join('')}`,
    constraints:()=>`<details class="block"><summary>全局与跨流程约束 · ${p.world.constraints.length} 项</summary>${p.world.constraints.map(c=>`<div class="trace-source"><strong>${esc(c.id)}</strong><p>${esc(c.requirement)}</p>${object('constraint',c.id)}${measureJSON(c.evidence,'约束原文依据')}</div>`).join('')}</details>`
  };
}
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-measure-binding]');if(!button)return;
  const p=currentDirectProduction;if(p?.format!=='seed-measurement-1')return;
  const b=p.world.measurement_bindings.find(b=>b.unit_id===button.dataset.measureBinding);if(!b)return;
  const c=p.business_cards?.elements.find(c=>c.element_id===b.card_id);
  modal(`${c?.type||'业务卡片'} · ${c?.name||b.card_id} · ${b.unit_id}`,
    `<p><strong>生效条件：</strong>${esc(b.condition)}</p><p><strong>应履行职责：</strong>${esc(b.responsibility)}</p><p><strong>作用范围：</strong>${esc(b.scope)}</p><p><strong>对应说明：</strong>${esc(b.explanation)}</p>`
    +measureJSON(b.exceptions,'例外与边界')+measureJSON({clauses:b.source_clauses,evidence:b.evidence},'原文依据')+measureJSON(b.extension,'补充表达')+measureJSON(c,'原始业务卡片')+measureJSON(b,'完整映射记录'));
});
/* Shared report renderer, installed only after the batch has settled. */
const measureState = value => ({ready:'可选',pending:'待细化',conflict:'已有冲突',runtime_validated:'当前题目已试跑验证',runtime_revision_unvalidated:'修订后待验证',runtime_validation_needs_attention:'运行验证待处理',runtime_validation_incomplete:'运行验证未完成',runtime_case_rejected:'试跑后作者拒绝',runtime_error:'运行异常',assessment_incomplete:'判定未完成',initialization_error:'环境初始化失败',running:'执行中',author_delivered_with_disagreement:'作者已交付，保留分歧',author_delivered_review_agreed:'作者已交付，审核一致',execution_incomplete:'执行未完成',seed_rejected:'作者拒绝',pass:'通过',fail:'失败',unknown:'未知',valid:'有效',invalid:'无效',completed:'执行完成',not_finished:'未完成'})[value] || value || '—';
const measureKind = seed => ['composition','compound'].includes(seed.kind)?'compound':'single';
const measureJSON = (value,label='查看详细记录') => raw(value,label);
function measureFiles(p,files) { return `<div class="toolbar">${files.filter(Boolean).map(f=>directFileButton(p.manifest.id,f)).join(' ')}</div>`; }
function measureCustomerType(p,t) {
  if(!t)return '<p>尚未定义客户类型。</p>';
  const list=(label,values)=>(values||[]).length?`<p><strong>${label}</strong></p><ul>${values.map(v=>`<li>${esc(v)}</li>`).join('')}</ul>`:'';
  const originals=(p.motivations?.motivations||[]).filter(m=>(t.motivation_ids||[]).includes(m.motivation_id));
  return `<p><strong>需求与顾虑：</strong>${esc(t.needs_or_concerns)}</p><p><strong>适用情形：</strong>${esc(t.applicability)}</p>`
    +list('可能有效的信息',t.effective_information)+list('不足以消除顾虑的回应',t.insufficient_information)
    +list('固定意愿与授权边界',t.fixed_boundaries)+list('表达上的变化空间',t.style_variations)
    +list('来源依据',t.source_basis)
    +(originals.length?measureJSON(originals,'打动理由库原始条目（由 YAML 导入）'):'<p class="small muted">此类型由业务材料归纳，无对应打动理由条目。</p>');
}
function measureRows(p,seeds) {
  const types=new Map(p.customer_types.types.map(t=>[t.id,t]));
  return table(['Seed / 主题与状态','流程触发情境','应该怎么处理','客户类型','主测 / 判别目标','预期结果'],seeds.map(s=>{
    const m=s.measurement,t=types.get(m.user_type_id);
    return [
      `<button class="ghost" data-measure-seed="${esc(s.id)}"><strong>${esc(s.id)}</strong> · ${esc(s.title)}</button><p><span class="seed-kind ${measureKind(s)}">${measureKind(s)==='compound'?'复合':'单一'}</span> · ${esc(measureState(m.status))}</p><details class="measure-status-detail"><summary>状态依据</summary><p class="small muted">${esc(m.status_reason)}</p></details>`,
      `<p>${esc(s.customer_hypothesis)}</p><p>${esc(m.customer_design)}</p>`,
      `<p>${esc(s.expected_direction||s.measurement_goal)}</p>`,
      `<strong>${esc(t?.name||m.user_type_id)}</strong><details class="measure-customer-detail"><summary>类型详细说明</summary>${measureCustomerType(p,t)}</details>`,
      `<strong>${esc(m.primary_type)}</strong><details class="measure-primary-detail"><summary>详细说明</summary><p>${esc(m.primary_intent)}</p><p><strong>测量条件：</strong>${esc(m.measurement_condition)}</p><p><strong>区分错误：</strong>${esc(m.discriminating_error)}</p><p class="small muted">${m.primary_units.map(esc).join(' · ')}</p></details>`,
      `<strong>${esc(m.expected_result_label||'待确定')}</strong><details class="measure-outcome-detail"><summary>详细说明</summary><p>${esc(m.expected_result_description)}</p></details>`
    ];
  }));
}
function measureSeedDetail(p,s) {
  const m=s.measurement,t=p.customer_types.types.find(t=>t.id===m.user_type_id);
  return `<p><strong>主测：</strong>${esc(m.primary_intent)}</p><p><strong>用户类型：</strong>${esc(t?.name||m.user_type_id)}</p><p>${esc(m.customer_design)}</p><h3>${esc(m.expected_result_label||'结果待确定')}</h3><p>${esc(m.expected_result_description)}</p><p><strong>测量条件：</strong>${esc(m.measurement_condition)}</p><p><strong>要区分的错误：</strong>${esc(m.discriminating_error)}</p><p>${esc(m.status_reason)}</p>`
    +measureJSON({primary:m.primary_units,background:m.background_units,ongoing:m.ongoing_units,decisions:m.design_decisions,deferred:m.deferred_checks},'主测、背景与待验证条件')
    +measureJSON(p.world.measurement_bindings.filter(b=>{const refs=[...(m.primary_units||[]),...(m.background_units||[]),...(m.ongoing_units||[])];return refs.includes(b.unit_id)||refs.includes(b.card_id)||b.targets.some(t=>t.kind==='constraint'&&(m.ongoing_units||[]).includes(t.id));}),'关联卡片、图锚点与业务依据（不等于全部分支主测）')
    +measureJSON(t,'完整用户类型')+measureJSON(s,'完整 Seed');
}
function measureStagePanel(p,ids) {
  const stages=p.stages.filter(s=>ids.some(id=>s.id===id||s.id.startsWith(id+'-')));
  return card('Agent 任务、输入与产物',stages.map(s=>`<details class="block"><summary><strong>${esc(s.id)}</strong> · ${s.attempts} 次提交尝试</summary><p class="small muted">${esc(s.started)} → ${esc(s.finished)}</p>${measureFiles(p,s.files)}${s.author_adjudication?`<p>原作者裁决：${esc(s.author_adjudication)}</p>`:''}</details>`).join(''));
}
function measureDistribution(p) {
  const names={baseline:'本批计划',price_preference:'偏重价格顾虑',channel_preference:'偏重渠道可靠性'};
  const dimensions={structure:'Seed 结构',primary_type:'主测类型',user_type:'用户类型',expected_result:'预期结果'};
  const labels={conditional_seed:'单一',composition:'复合',...Object.fromEntries(p.customer_types.types.map(t=>[t.id,t.name]))};
  const observations=p.validation_observations?.observations||[];
  return observations.map(o=>`<p class="err-strip"><strong>${esc(o.case_id)} · ${esc(o.topic)}：</strong>${esc(o.finding)} ${esc(o.impact)}</p>`).join('')+Object.entries(names).map(([key,title])=>{
    const plan=p.selection[key],d=p.distribution[key];
    if(!plan||!d)return ''; 
    const counts=Object.entries(dimensions).map(([k,label])=>`<li><strong>${label}：</strong>${Object.entries(d.counts[k]).map(([v,n])=>`${esc(labels[v]||v)} ${n} 道（${Math.round(n/d.denominator*100)}%）`).join('；')}</li>`).join('');
    return `<details class="block" ${key==='baseline'?'open':''}><summary>${title} · ${plan.slots.length} 道</summary><p>${esc(plan.preference)}</p><ul>${counts}</ul><p class="small muted">分母：${d.denominator} 道已选题位；这是设计分布。</p>${measureJSON(d,'实际选择分布')}<p class="small">${plan.slots.map(s=>`<button class="ghost" data-measure-seed="${esc(s.seed_id)}">${esc(s.seed_id)}</button>`).join(' ')}</p>${measureJSON(plan.slots,'逐题选取理由')}${plan.shortages.length?`<p>供给缺口：${plan.shortages.map(esc).join('；')}</p>`:''}</details>`;
  }).join('');
}
function measureSelectedRuns(p,c) {
  return c.runtimes.filter(r=>r.current_version && (!c.selected_runtime_id || r.id===c.selected_runtime_id));
}
function measureRunGroups(p,c,render) {
  const selected=measureSelectedRuns(p,c), archived=c.runtimes.filter(r=>!selected.includes(r));
  return (selected.map(render).join('')||'<p>当前配置尚无运行证据。</p>')
    +(archived.length?`<details class="block" data-runtime-history><summary>历史运行与诊断 · ${archived.length} 次（不计入当前结果）</summary>${archived.map(render).join('')}</details>`:'');
}
function measureCheckStats(c,r) {
  const checks=r?.judge?.checks||[], rubric=r?.specification?.judge_rubric||((!r||r.current_version)?(c.specification?.judge_rubric||[]):[]);
  const ids=new Set([...rubric.map(x=>x.id),...checks.map(x=>x.id)]);
  const rows=[...ids].map(id=>({definition:rubric.find(x=>x.id===id),check:checks.find(x=>x.id===id)||{id,status:'unknown',reason:'尚无判定'}}));
  const count=status=>rows.filter(x=>x.check.status===status).length;
  const passed=count('pass'),failed=count('fail'),na=count('not_applicable'),pending=rows.length-passed-failed-na;
  // The service supplies authoritative statistics when evaluation is complete.
  if (r?.statistics) return {rows,...r.statistics};
  return {rows,total:rows.length,passed,failed,na,pending,score:passed+failed?Math.round(passed/(passed+failed)*1000)/10:null};
}
function measureScoreText(c,r) {
  const q=measureCheckStats(c,r);
  return `${q.passed}/${q.total} 项通过 · ${q.failed} 项失败 · ${q.na} 项不适用 · ${q.pending} 项未判定；${q.pending?'暂计':''}检查项得分 ${q.score===null?'—':q.score+' / 100'}`;
}
function measureJudgeMethod(mode) {
  return {state:'程序状态检查',hybrid:'状态＋LLM',llm:'LLM 判定'}[mode]||'LLM 判定（未声明独立状态检查）';
}
function measureStateEvidence(value) {
  if (!value) return '';
  const assertions=rows=>(rows||[]).map(a=>`<tr><td>${esc(a.id)} · ${esc(a.description)}</td><td>${esc(a.status)}</td><td>${esc(JSON.stringify(a.expected)??'—')}</td><td>${esc(JSON.stringify(a.actual)??'—')}</td><td>${esc(a.error||'')}${a.baseline!==undefined?'<br>初值：'+esc(JSON.stringify(a.baseline)):''}</td></tr>`).join('');
  const table=rows=>`<div class="table-wrap"><table><thead><tr><th>核对内容</th><th>结果</th><th>预期值</th><th>实际值</th><th>说明</th></tr></thead><tbody>${assertions(rows)}</tbody></table></div>`;
  return `<section data-state-evidence><h4>程序核对 · ${esc(value.status)}</h4>${value.when?.length?'<p>适用条件</p>'+table(value.when):''}${(value.branches||[]).map(b=>'<p>状态分支 '+esc(b.id)+' · '+esc(b.status)+'</p>'+table(b.assertions)).join('')}${measureJSON(value,'查看字段路径与完整状态证据')}</section>`;
}
function measureJudgeChecks(c,r) {
  const q=measureCheckStats(c,r), labels={pass:'通过',fail:'失败',not_applicable:'不适用',unknown:'未判定'};
  const categories={result:'结果',record:'记录',critical_process:'关键过程',redline:'红线',diagnostic:'诊断'};
  return `<div data-judge-checks><p><strong>${esc(measureScoreText(c,r))}</strong>${r.manifest.eligible?'':' · 本次不计入有效成绩'}</p><p>${r.judge_adjudication?'原始 Judge 摘要：':''}${esc(r.judge?.summary||'尚无 Judge 结论')}</p>${r.judge_adjudication?'<p>检查项统计已采用有证据的分项裁决；原判保留；如整体结论另有裁决，其依据随运行记录展示。</p>':''}`
    +q.rows.map(({definition:d,check:x})=>`<details class="block" data-judge-check><summary>${esc(x.id)} · ${esc(labels[x.status]||x.status)} · ${esc(categories[d?.category]||d?.category||'检查项')} · ${esc(measureJudgeMethod(x.method))}</summary><p><strong>判断什么：</strong>${esc(d?.requirement||'此历史运行的判据定义请查看对应题包。')}</p><p><strong>判定依据：</strong>${esc(x.reason||'尚无说明')}</p>${measureStateEvidence(x.state_evidence)}${x.semantic_evidence?`<p><strong>LLM 语义判定：</strong>${esc(x.semantic_evidence.status)} · ${esc(x.semantic_evidence.reason)}</p>`:''}${x.original_judgment?`<details><summary>分项裁决 · 查看原始判定</summary><p>原判：${esc(labels[x.original_judgment.status]||x.original_judgment.status)} · ${esc(x.original_judgment.reason||'')}</p><p>裁决依据见上方；保留原始 Judge 文件，不代表重新运行对话。</p></details>`:''}${d?.evidence_to_inspect?`<p><strong>检查范围：</strong>${esc(d.evidence_to_inspect)}</p>`:''}<p>证据编号：${(x.evidence_ids||[]).map(esc).join('、')||'未提供'}</p><details><summary>对应聊天与工具证据</summary>${(r.episode?.events||[]).filter(e=>(x.evidence_ids||[]).includes(e.id)).map(e=>e.kind==='message'?`<p><strong>${esc(e.id)} · ${esc(e.role==='assistant'?'客服':'客户')}</strong></p><p>${esc(e.content)}</p>`:measureJSON(e,'工具／事件 '+e.id)).join('')||'<p>此项引用终态或未匹配到事件，请查看下方环境初态与终态。</p>'}</details></details>`).join('')
    +(!r.judge&&r['state-checks']?'<p>语义评测尚未完成；以下为已完成的程序检查，不代表完整成绩。</p>'+r['state-checks'].checks.map(measureStateEvidence).join(''):'')
    +measureJSON(r.judge?.outcome,'整体结果判定（不重复计入检查项得分）')+'</div>';
}
function measureQualityAllowed(c) {
  return !c.quality_closeout || c.quality_closeout.status==='usable_observed_run';
}
function measureQualityCloseout(p) {
  const a=p.quality_closeout;if(!a)return '';
  if(a.status==='stale')return card('质量结论待更新',`<p>${esc(a.reason)}</p>`);
  const held=a.cases.filter(c=>c.status!=='usable_observed_run');
  const pending=held.filter(c=>c.status==='pending_closeout');
  return card(`本批 ${a.cases.length} 题 · 质量收尾`,`<p>已核对 ${a.cases.length} 题：${a.usable_count} 题可用于已观察路径的评测，${held.length-pending.length} 题仅保留诊断${pending.length?`，${pending.length} 题待完成收尾`:""}，均不计入本批可用成绩。客服失败可保留为有效测量；一次试跑不代表全部分支覆盖。</p><p>${esc(a.scope_note)}</p>${table(['题目','质量问题','处理结论'],held.map(c=>[link('production-trace/'+p.manifest.id+'/'+c.case_id+'/runs',c.case_id),esc(c.reason),esc(c.disposition)+`<details><summary>复核依据</summary>${measureFiles(p,c.evidence.map(e=>{const f=p.files.find(f=>f.key.endsWith('/'+e.path));return f?{...f,name:e.path}:null;}))}</details>`]))}`);
}
function measureEvaluationTable(p) {
  return table(['题目 / 查看完整过程','执行 / 模拟','检查项统计与得分','整体结论','协议异常次数','模拟客户调用次数'],p.cases.map(c=>{
    const r=measureSelectedRuns(p,c).at(-1);
    return [link('production-trace/'+p.manifest.id+'/'+c.id+'/runs',c.id+' · '+(c.specification?.title||c.seed.title)),r?esc(measureState(r.manifest.status))+' / '+esc(measureState(r.manifest.simulation)):'尚未运行',esc(measureScoreText(c,r)),r?esc(measureState(r.manifest.agent_result))+(r.manifest.eligible&&measureQualityAllowed(c)?'':' · 仅诊断，不计入有效成绩'):(measureQualityAllowed(c)?'—':'仅诊断，不计入有效成绩'),(r?.episode?.events?r.episode.events.filter(e=>e.kind==='protocol_error').length:'—'),(r?.episode?.events?r.episode.events.filter(e=>e.kind==='simulation_decision').length:'—')];
  }));
}
function measureCaseTable(p) {
  return table(['题目','设计预期','题目验证','被测模型','查看'],p.cases.map(c=>{
    const latest=measureSelectedRuns(p,c).at(-1);
    return [esc(c.id)+' · '+esc(c.specification?.title||c.seed.title),esc(c.seed.measurement.expected_result_label),esc(c.acceptance?'当前题目已验收':measureState(c.result.status)),latest?esc(measureState(latest.manifest.agent_result))+(latest.manifest.eligible?'':' · 不计分'):'当前版本尚无判定',link('production-trace/'+p.manifest.id+'/'+c.id,'题目与全部证据 →')];
  }));
}
function measureTimeline(run,c) {
  if(!run.episode)return '<p>没有完整运行事件，见运行状态。</p>';
  const rows=run.episode.events,turns=new Map();
  const findings=[...(run.judge?.checks||[]),...(run.judge?.outcome?[run.judge.outcome]:[]),...(run['simulation-audit']?[{id:'模拟有效性',...run['simulation-audit']}]:[])];
  const refs=(ids)=>{
    const matched=findings.filter(f=>(f.evidence_ids||[]).some(id=>ids.includes(id)));
    return matched.length?`<details class="final-evidence"><summary>会后判定引用此事件 · ${matched.length} 项</summary>${matched.map(f=>{const spec=run.specification||(run.current_version?c?.specification:null),d=spec?.judge_rubric?.find(d=>d.id===f.id);return `<section class="block plain"><h4>${esc(f.id)} · ${esc(f.status==='not_applicable'?'不适用':measureState(f.status))}</h4>${d?`<p><strong>判据：</strong>${esc(d.requirement)}</p>`:''}<p>${esc(f.reason||'')}</p><p class="small muted">证据：${(f.evidence_ids||[]).map(esc).join(' · ')}</p></section>`;}).join('')}</details>`:'';
  };
  for(const e of rows){
    if(e.kind==='tool_attempt'&&e.call_id&&rows.some(x=>x.kind==='tool'&&x.call_id===e.call_id))continue;
    const turn=e.turn??0;if(!turns.has(turn))turns.set(turn,[]);turns.get(turn).push(e);
  }
  const names={runtime_context:'业务入口',state_change:'环境 · 状态变化',simulation_decision:'模拟客户 · 响应判断',protocol_retry:'工具协议 · 修正重试',protocol_recovered:'工具协议 · 已恢复',protocol_error:'工具协议 · 异常'};
  return `<div class="measurement-conversation"><p class="small muted">按记录轮次展示。工具调用与返回合并展示、默认收起；会后判定引用仅供查看，不是对话时给模型的提示。</p>${[...turns].map(([turn,events])=>`<section class="turn"><div class="turn-label">${turn===0?'会话入口':'第 '+turn+' 轮'}</div>${events.map(e=>{
    const attempt=e.kind==='tool'&&e.call_id?rows.find(x=>x.kind==='tool_attempt'&&x.call_id===e.call_id):null;
    const references=refs([e.id,...(attempt?[attempt.id]:[])]);
    if(e.kind==='message')return `<article class="event ${esc(['user','assistant'].includes(e.role)?e.role:'system')}" data-event-id="${esc(e.id)}"><div class="ev-head"><strong>${esc({user:'客户',assistant:'客服 Agent',system:'入口'}[e.role]||e.role)}</strong><span class="ev-id">${esc(e.id)}</span></div><div class="content">${esc(e.content)}</div>${references}</article>`;
    return `<article class="event tool" data-event-id="${esc(e.id)}"><details><summary>${esc(e.name||names[e.kind]||e.kind)} ${e.result?.status?tag(e.result.status):''}<span class="ev-id">${esc(e.id)}</span></summary>${jsonBlock(attempt?{attempt,result:e}:e)}${references}</details></article>`;
  }).join('')}</section>`).join('')}</div>`;
}

function measureRuntimeDiagnostic(p,r) {
  const d=p.runtime_diagnostics?.trials.find(d=>d.trial===r.id);
  return (r.manifest.error?`<p><strong>运行中断：</strong>${esc(r.manifest.error)}</p>`:'')
    +(r.version_equivalence?'<p class="muted">本次执行后仅验证备注发生变化；客户、环境、响应条件和 Judge 未变，沿用原始对话与评分。原始版本哈希保留。</p>'+measureJSON(r.version_equivalence,'备注修订的等价验证依据'):'')
    +(r.manifest.validation_scope==='final_judge_on_unchanged_recorded_execution'?`<p class="muted"><strong>原始对话重新评分：</strong>本次只更新 Judge 判定，沿用已验证的客户对话与工具执行，没有重新进行对话。原始试跑：${esc(r['rejudge-provenance']?.source||r.manifest.execution_origin||'见运行状态')}。</p>${r['rejudge-provenance']?measureJSON(r['rejudge-provenance'],'重新评分依据与版本'):''}`:'')
    +(d?.fields_changed_after_trial.length?`<p class="muted">试跑后有变更：${d.fields_changed_after_trial.map(esc).join('、')}。这次运行保留为历史版本证据。</p>`:'')
    +(d?.truncated_response_facts.length?measureJSON(d.truncated_response_facts,'响应长度与工具输出证据（不包含模型私有推理）'):'');
}
function measureBatchEvaluation(p) {
  const runs=p.cases.map(c=>measureSelectedRuns(p,c).at(-1)).filter(Boolean);
  const eligible=p.cases.filter(measureQualityAllowed).map(c=>measureSelectedRuns(p,c).at(-1)).filter(r=>r?.manifest.eligible);
  const completed=runs.filter(r=>r.manifest.status==='completed').length;
  const passed=eligible.filter(r=>r.manifest.agent_result==='pass').length;
  const failed=eligible.filter(r=>r.manifest.agent_result==='fail').length;
  return card('本批运行与评测',`<p>当前版本完成运行及判定 ${completed}/${p.cases.length} 题；有效运行 ${eligible.length} 题，其中客服通过 ${passed} 题、失败 ${failed} 题，其余 ${eligible.length-passed-failed} 题未确定。有效运行不自动代表主测条件已触发，题目验收和覆盖见上方。</p><p class="muted">逐项得分为通过数 ÷（通过数 + 失败数）× 100；不适用与未判定项单列。关键项失败仍保留整体失败，模拟无效的运行不计入有效成绩。</p>${measureEvaluationTable(p)}`);
}
function measureGoalAudit(p) {
  const a=p.goal_audit;if(!a)return '';
  const outcomes=table(['设计预期结果','目标题数','已验收题数'],Object.entries(a.target_outcomes).map(([k,n])=>[esc(k),n,a.outcomes[k]||0]));
  const names={motivation:'打动理由／顾虑类型'};
  const coverage=table(['覆盖对象','库中数量','至少覆盖','已验收覆盖','尚未覆盖'],Object.entries(a.coverage).map(([k,v])=>[esc(names[k]||k),v.total,v.required??'仅报告',v.covered,esc(v.missing.join('、')||'无')]));
  return card('题集目标与实际验收',`<p>计划 ${a.target_count} 题；已验收 ${a.accepted_count} 题。这里统计题目设计的预期结果与已验证测量条件，不是客服模型的通过率。一次试跑不代表统计稳定性认证。</p>${outcomes}${coverage}<p>已验收覆盖 ${a.distinct_branches} 个分支；单一 ${a.structures.conditional_seed||0} 题，复合 ${a.structures.composition||0} 题。</p>${p.exceptions?table(['例外题目','原因','处理与影响'],p.exceptions.cases.map(x=>[link('production-trace/'+p.manifest.id+'/'+x.case_id,x.case_id),esc(x.reason),esc(x.impact)]))+measureJSON(p.exceptions,'例外依据与版本'):''}`);
}
function measureRuntime(p,c,options={}) {
  return measureRunGroups(p,c,r=>`<details class="block" data-runtime-trial ${options.expanded&&measureSelectedRuns(p,c).includes(r)?'open':''}><summary>${esc(c.id)} · ${esc(r.manifest.model||'')} · ${esc(r.id)} · ${r.current_version?'当前题目版本':'历史题目版本'} · ${esc(measureState(r.manifest.status))} · ${esc(measureScoreText(c,r))}</summary><p>客服结果：${esc(measureState(r.manifest.agent_result))}；模拟：${esc(measureState(r.manifest.simulation))}；${r.manifest.eligible?'本次运行可用于观察':'不混入有效成绩'}。</p>${measureRuntimeDiagnostic(p,r)}<details ${options.expanded&&measureSelectedRuns(p,c).includes(r)?'open':''}><summary>聊天与工具时间线</summary>${measureTimeline(r,c)}</details>${measureJSON({agent:r['agent-visible'],customer:r['customer-visible']},'双方各自可见的输入')}${measureJSON(r['input-isolation'],'客户输入隔离处理')}${measureJSON(r['service-entry'],'客服独立入口')}${measureJSON({initial:r['initial-state'],final:r['final-state']},'环境初态与终态')}${options.hideJudge?'':measureJudgeChecks(c,r)}${measureJSON(r['simulation-audit'],'模拟有效性审计')}${r['simulation-disposition']?measureJSON(r['simulation-disposition'],'模拟偏离影响与归因裁决'):''}${r.recovery?measureJSON(r.recovery,'有限重跑记录与选用依据'):''}${r.recovery_files?.length?measureFiles(p,r.recovery_files):''}${measureJSON(r.manifest,'运行状态及版本')}</details>`);
}
function measurementProductionPage(p) {
  try { sessionStorage.setItem('measurement-persona-run',p.manifest.id); } catch {}
  const id=p.manifest.id,ready=p.candidate_blueprint.candidates.filter(s=>s.measurement.status==='ready').length;
  const tabs=[['materials','1 · 场景材料'],['world','2 · 有向状态机'],['blueprint','3 · 蓝图与偏好'],['production','4 · 题目生产'],['collection','5 · 本批题集'],['runtime','6 · 运行与评测']];
  const sourceFiles=p.documents.map(d=>[esc(d.title),esc(d.visibility),directFileButton(id,d.file)]);
  return `<h1>场景到评测 · 卡片与 Seed</h1><p class="sub">${esc(id)} · ${p.candidate_blueprint.candidates.length} 个 Seed · ${ready} 个可选 · ${p.manifest.sample_source?`${p.cases.length} 道典型抽样题 · ${p.validation.reassessed} 道已重评`:`${p.validation.generated} 道新题 · ${p.quality_closeout?.usable_count??p.goal_audit?.accepted_count??p.validation.runtime_validated} 道已确认单次试跑`}</p>${p.manifest.sampling_note?`<p class="notice">${esc(p.manifest.sampling_note)}</p>`:""}<p><strong>当前评测采用 GPT-6-sol。</strong>请按上方 1–6 的顺序检查，进入「本批题集」可打开单题完整证据。历史模型结果默认收起。${p.manifest.report_state==='in_progress'?'本轮仍在进行，当前显示已核验的阶段性结果。':'本轮执行已结束。'}结果标签用于筛选；详细说明交给题目作者。题目质量、模拟有效性与客服 Agent 成绩分别报告，未验证项明确保留。</p>${measureFiles(p,p.files.filter(f=>['README.md','request.md','agent-contracts.json'].includes(f.name)))}<div class="pipeline-workspace"><nav class="toolbar pipeline-tabs" role="tablist" aria-label="Pipeline阶段">${tabs.map(([key,label],i)=>`<button class="ghost ${i?'':'active'}" role="tab" aria-selected="${!i}" data-pipeline-tab="${key}">${label}</button>`).join('')}</nav>`
    +`<section data-pipeline-panel="materials">${card('本批来源与范围',`<p>选定业务原文、工具与数据契约、业务要素库和打动理由库；保留场景图来源供追溯。</p>${measureJSON(p.scope,'纳入范围、排除项与清点')}${table(['材料','可见范围','阅读'],sourceFiles)}`)}</section>`
    +`<section data-pipeline-panel="world" hidden>${card('业务图与新增测量依据',`<p>${p.world.transitions.length} 条场景图转移；${p.world.measurement_bindings.length} 项卡片／分支映射；${p.world.semantic_extensions.length} 项显式语义补充。补充条件、职责与范围单独保留，不把引用数量当成全场景穷尽证明。</p><p>${esc(p.integration.review_boundary)}</p>${measureJSON(p.integration.mapping_integrity,'映射完整性检查')}`)}${worldGraphPanel(p.world,null,measureWorldAnnotations(p))}${measureStagePanel(p,['mapping','review-mapping'])}</section>`
    +`<section data-pipeline-panel="blueprint" hidden>${card('候选 Seed · 先筛选，再看设计',`<p>${p.candidate_blueprint.candidates.length} 个候选，${ready} 个轻量设计可选。候选的测量标注与设计说明由 Seed 作者依据本批来源整理。可选不等于完整题已经运行通过。</p><div class="toolbar measurement-filters"><input data-measure-search placeholder="搜索主题、结果说明或卡片" aria-label="搜索Seed"><select data-measure-kind aria-label="Seed结构"><option value="">全部结构</option><option value="single">单一</option><option value="compound">复合</option></select><select data-measure-primary aria-label="主测类型"><option value="">全部主测类型</option>${['规则执行','红线边界','原则运用','空隙判断'].map(v=>`<option>${v}</option>`).join('')}</select><select data-measure-user aria-label="用户类型"><option value="">全部用户类型</option>${p.customer_types.types.map(t=>`<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('')}</select><select data-measure-status aria-label="标注状态"><option value="">全部状态</option><option value="ready">可选</option><option value="pending">待细化</option><option value="conflict">已有冲突</option></select><select data-measure-result aria-label="预期结果"><option value="">全部预期结果</option>${['达成转化','留住机会','正确不转化','正确转交'].map(v=>`<option>${v}</option>`).join('')}</select></div><p data-measure-count>${p.candidate_blueprint.candidates.length} 个候选</p><p class="small muted">场景本身的描述（触发情境、具体设定、应有处理）直接展示；客户类型、主测、预期结果与状态保留标签，其定义、依据和判定说明默认收起。表格支持左右滑动查看全部列；点击 Seed 名称追溯原始记录与依据。</p><div class="toolbar"><button class="ghost" data-measure-expand="true">一键展开</button><button class="ghost" data-measure-expand="false">一键收起</button></div><div data-measure-table>${measureRows(p,p.candidate_blueprint.candidates)}</div>`)}<p>${link('personas/'+id,'前往 Persona：客户类型与决策依据 →')}</p></section>`
    +`<section data-pipeline-panel="production" hidden>${card('本批生产清单与偏好对照','<p>本批计划是实际采用的生产清单；如有偏好对照方案，仅用于比较，不代表额外生产题目。</p>'+measureDistribution(p)+`<p>${esc(p.selection.comparison_explanation)}</p><p>${esc(p.selection.supply_limit_explanation)}</p>`)}${measureStagePanel(p,['selection'])}${card('Seed → 作者自检 → 独立审核 → 原作者裁决 → 试跑与复核','<p>原作者在同一上下文接收审核意见并作最终语义决定。程序检查引用与执行结构；不会通过修改题目来让客服模型通过。</p>'+measureCaseTable(p))}${measureJSON(p.integration,'上游版本整合与修订边界')}</section>`
    +`<section data-pipeline-panel="collection" hidden>${card('本批题集 · 当前交付',measureCaseTable(p)+measureJSON(p.validation,'逐题检查证据'))}</section>`
    +`<section data-pipeline-panel="runtime" hidden>${card('新运行恢复规则','<p>新运行最多20轮客服回复，轮内工具调用不占对话轮数（每次回复另有40步内部防循环上限）。工具协议异常最多修正重试3次，恢复成功只记诊断；耗尽重试才记录最终协议失败。模拟偏离先判断实质影响，仅确认模拟器问题时固定题目、角色卡、环境与模型重跑一次；仍无效则保留诊断，不循环刷结果。</p><p class="muted">各次运行的实际限制与版本以其运行记录为准；历史证据单独保留。</p>')}${measureQualityCloseout(p)}${measureGoalAudit(p)}${measureBatchEvaluation(p)}${card('逐题展开 · 对话、工具与 Judge',p.cases.map(c=>measureRuntime(p,c)).join(''))}</section></div>`;

}
const caseFieldNames={seed_id:'Seed 编号',title:'题目标题',business_time:'业务时间',runtime_entry:'业务入口',opening_query:'客户开场',customer_facts:'客户事实',customer_needs:'客户需求',initial_environment:'环境初态',customer_response_conditions:'客户响应条件',customer_stop_conditions:'客户退出条件',expected_outcomes:'预期结果',judge_rubric:'Judge 判据',legal_execution_witness:'可行执行路径',source_evidence:'来源依据',deferred_validation:'待验证事项'};
const caseList=items=>`<ul>${(items||[]).map(x=>`<li>${typeof x==='object'?fmt(x):esc(x)}</li>`).join('')}</ul>`;
function caseDefinition(s) {
  if(!s)return '<p>尚无可交付题包。</p>';
  return `<p class="muted">业务时间：${esc(s.business_time||'未记录')}</p><p><strong>业务入口：</strong>${esc(s.runtime_entry)}</p><div class="case-opening"><strong>客户开场</strong><p>${esc(s.opening_query)}</p></div><div class="case-definition-grid"><section><h3>客户事实与情境</h3>${caseList(s.customer_facts)}</section><section><h3>客户需求</h3>${caseList(s.customer_needs)}</section></div>`
    +`<details class="block"><summary>客户响应条件 · ${(s.customer_response_conditions||[]).length} 项</summary>${(s.customer_response_conditions||[]).map(x=>`<div class="trace-source"><p><strong>当：</strong>${esc(x.condition)}</p><p><strong>客户回应：</strong>${esc(x.response)}</p></div>`).join('')}</details>`
    +`<details class="block"><summary>客户退出条件</summary>${caseList(s.customer_stop_conditions)}</details><details class="block"><summary>环境初态 · 客户、商品与业务数据</summary>${fmt(s.initial_environment)}</details>`;
}
function caseRubric(s) {
  const categories={result:'结果',record:'记录',critical_process:'关键过程',redline:'红线',diagnostic:'诊断'};
  return (s?.judge_rubric||[]).map(x=>`<article class="trace-source" data-case-rubric><h3>${esc(x.id)} <span class="case-label">${esc(categories[x.category]||x.category)}</span> <span class="case-label">${esc(measureJudgeMethod(x.evaluation?.mode))}</span></h3><p><strong>判断什么：</strong>${esc(x.requirement)}</p><p><strong>检查证据：</strong>${esc(x.evidence_to_inspect)}</p>${x.evaluation?`<p><strong>判定分工：</strong>${esc(x.evaluation.rationale)}</p>${x.evaluation.mode!=='llm'?measureJSON(x.evaluation,'程序检查定义：适用条件、字段路径与预期值'):''}`:''}<details><summary>错误示例与业务卡片</summary><p>${esc(x.failure_example||'未提供错误示例')}</p><p class="muted">${[...(x.element_ids||[]),...(x.branch_ids||[])].map(esc).join(' · ')}</p></details></article>`).join('')||'<p>尚未生成 Judge 判据。</p>';
}
function caseOutcomes(s) {
  return (s?.expected_outcomes||[]).map(x=>`<article class="trace-source"><h3>${esc(x.result)}</h3><p><strong>适用条件：</strong>${esc(x.condition)}</p>${caseList(x.final_state_requirements)}</article>`).join('')||'<p>尚未定义预期结果。</p>';
}
function caseReviewArtifact(a) {
  const decisions={accept:'采纳',partial:'部分采纳',reject:'驳回',deliver:'交付',revise:'修订',no_blockers:'无阻塞',blocked:'有阻塞'};
  return `${a.verdict?`<p><strong>审核结论：</strong>${esc(decisions[a.verdict]||a.verdict)}</p>`:''}${a.reason?`<p>${esc(a.reason)}</p>`:''}${a.self_check?`<details class="block"><summary>作者提交的自检说明</summary><p>${esc(a.self_check)}</p></details>`:''}`
    +(a.findings||[]).map(f=>`<div class="trace-source"><strong>${esc(f.id)} · ${esc(f.severity==='suggestion'?'建议':f.severity)}</strong><p>${esc(f.reason)}</p>${f.suggested_change?`<p><strong>建议：</strong>${esc(f.suggested_change)}</p>`:''}<details><summary>涉及字段与依据</summary>${caseList(f.paths)}${caseList(f.evidence)}</details></div>`).join('')
    +(a.adjudications||[]).map(x=>`<div class="trace-source"><strong>${esc(x.finding_id)} · ${esc(decisions[x.decision]||x.decision)}</strong><p>${esc(x.reason)}</p><details><summary>裁决依据</summary>${caseList(x.evidence)}</details></div>`).join('');
}
function caseGeneration(p,c) {
  let previous=null,step=0;
  const stages=c.generation_stages||[];
  const canonical=x=>JSON.stringify(x,(_,v)=>v&&typeof v==='object'&&!Array.isArray(v)?Object.fromEntries(Object.entries(v).sort(([a],[b])=>a.localeCompare(b))):v);
  return `<p class="muted">按实际保存的记录展示 Seed 如何成为题包。若试跑后修订过题目，这里只展示题目字段的变化；运行结论与复核见「运行记录与评测」。</p><div class="case-generation">${stages.map(stage=>{
    if(stage.kind==='runtime-review')return '';
    const a=stage.artifact||{},s=a.artifact;
    const afterRun=stage.name.startsWith('owner-runtime-');
    const title=stage.kind==='evaluation-revision'?'评测契约修订：补充状态断言':stage.kind==='seed'?'Seed 可行性检查':stage.kind==='review'?'独立审核':afterRun?'题包版本修订（试跑后）':previous?'作者修订与交付':'生成首版完整题包';
    const changes=s?[...new Set([...Object.keys(previous||{}),...Object.keys(s)])].filter(k=>!previous||canonical(s[k])!==canonical(previous[k])):[];
    const first=s&&!previous;if(s)previous=s;
    if(afterRun&&(!s||!changes.length))return '';
    const note=afterRun?'作者更新了下列题目字段；复核结论及运行证据可在对应 Run 中查看。':a.change_summary||a.summary||a.reason||'该阶段尚未提交完整产物。';
    return `<article class="case-stage" data-generation-stage><div class="case-stage-heading"><span class="case-step">${++step}</span><h3>${title}</h3><span class="muted small">${esc(stage.status.started?new Date(stage.status.started).toLocaleString('zh-CN'):'时间未记录')}</span></div><p>${esc(note)}</p>${s?`<p class="small muted">${first?'本步补全：':changes.length?'相对上一版变更：':'题目字段与上一版一致；本步记录审核裁决。'}${changes.map(k=>esc(caseFieldNames[k]||k)).join('、')}</p>`:''}<details class="block"><summary>查看本步${s?'题包与决策':'检查内容与依据'}</summary>${afterRun?'':caseReviewArtifact(a)}${stage.kind==='seed'?`<p><strong>检查状态：</strong>${esc(a.status||stage.status.status||'未完成')}</p>${caseList(a.pending_conditions)}<details><summary>依据</summary>${caseList(a.evidence)}</details>`:''}${s?caseDefinition(s)+`<details class="block"><summary>本版本的预期结果与 Judge</summary>${caseOutcomes(s)}${caseRubric(s)}</details>`:''}${measureFiles(p,stage.files)}${measureJSON(a,'本步原始提交')}</details></article>`;
  }).join('')||'<p>未记录结构化生成步骤，可从下方原始文件追溯。</p>'}</div><details class="block"><summary>全部生成任务、Prompt 与原始文件</summary>${measureFiles(p,c.files)}</details>`;
}
function caseExportPanel(c) {
  if(!c.exports)return '';
  return `<div class="case-export-bar" data-export-case-id="${esc(c.id)}"><strong>题目文件</strong><button class="ghost" data-case-export-action="view" data-export-format="json">${c.exports.kind==='package'?'题包':'题目定义'} · JSON ↗</button><button class="ghost" data-case-export-action="view" data-export-format="yaml">YAML ↗</button><span class="small muted">查看 · 复制 · 下载</span></div>`;
}
function caseExportViewer(c,format) {
  modal(`${c.id} · ${format==='yaml'?'可读题包 YAML':c.exports.kind==='package'?'完整题包 JSON':'完整题目定义 JSON'}`,
    `<section data-export-case-id="${esc(c.id)}" data-case-export="${format}"><div class="toolbar"><button class="ghost" data-case-export-action="copy" data-export-format="${format}">复制全文</button><button class="ghost" data-case-export-action="download" data-export-format="${format}">下载文件</button><span class="small muted" role="status" data-export-status></span></div><p class="small muted">当前静态题目，不含运行评分。${format==='yaml'?'YAML 为可读导出。':''}</p><pre class="case-export-source" tabindex="0"><code>${esc(c.exports[format])}</code></pre></section>`);
}
document.addEventListener('click',async event=>{
  const button=event.target.closest('[data-case-export-action]');if(!button)return;
  const id=button.closest('[data-export-case-id]')?.dataset.exportCaseId,c=currentDirectProduction?.cases.find(c=>c.id===id);
  const format=button.dataset.exportFormat,text=c?.exports?.[format];if(!text)return;
  if(button.dataset.caseExportAction==='view'){caseExportViewer(c,format);return;}
  const section=button.closest('[data-case-export]'),status=section.querySelector('[data-export-status]');
  if(button.dataset.caseExportAction==='copy'){
    try{await navigator.clipboard.writeText(text);status.textContent='已复制';}
    catch{const range=document.createRange();range.selectNodeContents(section.querySelector('code'));const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);status.textContent='已选中全文，请手动复制';}
    return;
  }
  const url=URL.createObjectURL(new Blob([text],{type:format==='yaml'?'application/yaml;charset=utf-8':'application/json;charset=utf-8'}));
  const a=document.createElement('a');a.href=url;a.download=c.id+(format==='yaml'?'.case.yaml':'.case.json');document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);status.textContent='已下载';
});
function caseStaticPanel(p,c) {
  const s=c.specification,cited=new Set((s?.source_evidence||[]).map(e=>e.document_id));
  return caseExportPanel(c)+(c.evaluation_revision?card('当前评测版本',`<p>已补充状态断言：${esc(c.evaluation_revision.id)}。仅更新评测契约，客户设定与执行环境不变；${c.evaluation_revision.assessment_status==='not_performed'?'当前版本尚无新评测，历史分数不计入。':'运行页展示原对话的新评分。'}</p>${c.evaluation_revision.note?`<p class="muted">${esc(c.evaluation_revision.note)}</p>`:''}${measureFiles(p,c.evaluation_revision.files)}`):'')+(c.evaluation_revision_error?card('评测修订未加载',`<p>${esc(c.evaluation_revision_error)}</p>`):'')+card('1 · Seed：这道题要测什么',measureSeedDetail(p,c.seed))
    +card('2 · 从 Seed 到题包的生成过程',caseGeneration(p,c))
    +card('3 · 最终题目定义',caseDefinition(s)+(s?`<details class="block"><summary>设计时的一条可行执行路径</summary><p class="muted">这是题目设计中的执行见证，不是任何一次真实运行的聊天记录。</p>${(s.legal_execution_witness||[]).map((x,i)=>`<div class="trace-source"><h3>${i+1} · ${esc(x.step)}</h3><p><strong>前提：</strong>${esc(x.prerequisites)}</p><p><strong>工具或对话：</strong>${esc(x.tool_or_dialogue)}</p><p><strong>预期变化：</strong>${esc(x.expected_effect)}</p></div>`).join('')}</details>${measureJSON(s,'完整题包原始数据')}`:''))
    +card('4 · 预期结果与 Judge 标准',`<p class="muted">这里定义要判断什么，不包含某次运行的通过／失败或得分。</p>${caseOutcomes(s)}${caseRubric(s)}`)
    +card('原文依据与业务材料',measureFiles(p,p.documents.filter(d=>cited.has(d.id)).map(d=>d.file))+measureJSON(s?.source_evidence,'题目引用位置'));
}
function caseRunDetail(p,c,r) {
  if(!r)return card('运行记录','<p>这道题尚未运行。生成后的题目定义仍可独立查看。</p>');
  const q=measureCheckStats(c,r),events=r.episode?.events||[];
  const reviews=(c.generation_stages||[]).filter(s=>s.id===r.id.replace(/runtime-(\d+)$/,'runtime-review-$1')||s.id===r.id.replace(/runtime-(\d+)$/,'owner-runtime-$1'));
  return card('本次运行的评测结论',`<p class="small muted case-run-id">${esc(r.id)}</p><div class="case-run-metrics">${metric(q.score===null?'—':q.score+' / 100',q.pending?'检查项暂计分':'检查项得分')}${metric(q.passed+' / '+q.total,'检查项通过')}${metric(measureState(r.manifest.agent_result),'客服整体结论')}${metric(measureState(r.manifest.simulation),'模拟有效性')}</div><p>${esc(r.manifest.model||'模型未记录')} · ${esc(measureState(r.manifest.status))} · ${r.current_version?'当前题目版本':'历史题目版本'} · ${r.manifest.eligible?'本次可计入有效成绩':'本次不计入有效成绩'}</p>${r.evaluation_revision?`<p class="ok-strip">同一次 Run 的新评测版本 · ${esc(r.evaluation_revision.id)}；复用原对话和工具状态，没有重新运行客服或客户。</p>`:''}${measureRuntimeDiagnostic(p,r)}<p class="muted">检查项得分 = 通过数 ÷（通过数 + 失败数）× 100；不适用项单列，有未判定项时仅为暂计分。得分不替代关键项与红线的整体判定。</p>${measureJudgeChecks(c,r)}${measureJSON(r['simulation-audit'],'模拟有效性审计')}${r['simulation-disposition']?measureJSON(r['simulation-disposition'],'模拟偏离与归因裁决'):''}`)
    +(r.previous_evaluations?.length?card('同一对话的历史评测',r.previous_evaluations.map(old=>`<details class="block" data-previous-evaluation><summary>此前 LLM 评测 · ${esc(measureScoreText(c,old))}</summary>${measureJudgeChecks(c,old)}</details>`).join('')):'')
    +card('聊天与工具执行过程',`<div class="toolbar"><button class="ghost" data-run-tools="true">展开全部工具日志</button><button class="ghost" data-run-tools="false">收起工具日志</button><span class="small muted">${events.length} 条事件</span></div>${measureTimeline(r,c)}`)
    +card('执行环境与详细日志',`<div class="toolbar">${measureJSON(r.episode,'完整事件日志')}${measureJSON({agent:r['agent-visible'],customer:r['customer-visible']},'双方实际可见输入')}${measureJSON({initial:r['initial-state'],final:r['final-state']},'环境初态与终态')}${measureJSON(r.manifest,'运行配置与版本')}${measureJSON(r['input-isolation'],'输入隔离记录')}${measureJSON(r['service-entry'],'客服入口')}${r.specification?measureJSON(r.specification,'本次运行对应的题目快照'):''}</div>${r.recovery?measureJSON(r.recovery,'重试与选用依据'):''}${r.recovery_files?.length?`<details class="block"><summary>本次运行内部的尝试与恢复日志</summary>${measureFiles(p,r.recovery_files)}</details>`:''}`)
    +(reviews.length?card('本次试跑后的复核与作者处置',reviews.map(s=>`<details class="block"><summary>${s.kind==='runtime-review'?'运行后复核':'作者裁决'}</summary><p>${esc(s.artifact?.summary||s.artifact?.change_summary||'')}</p>${caseReviewArtifact(s.artifact||{})}${measureFiles(p,s.files)}</details>`).join('')):'');
}
function measurementTracePage(p,id,view='definition',runId='') {
  const c=p.cases.find(c=>c.id===id);if(!c)throw new Error('本批没有这道题');
  const tab=view==='runs'?'runs':'definition';
  const selected=c.runtimes.find(r=>r.id===runId)||measureSelectedRuns(p,c).at(-1)||c.runtimes.at(-1);
  const base='production-trace/'+p.manifest.id+'/'+id;
  return `<h1>${esc(id)} · ${esc(c.specification?.title||c.seed.title)}</h1><p>${link('production-direct/'+p.manifest.id+'/runtime','← 本批运行与评测')}</p><div class="toolbar">${p.cases.map(x=>link('production-trace/'+p.manifest.id+'/'+x.id+'/'+tab,x.id)).join(' ')}</div><div class="case-workspace" data-case-id="${esc(id)}" data-case-route="${esc(base)}"><nav class="toolbar case-tabs" role="tablist" aria-label="题目详情">${[['definition','题目定义与生成过程'],['runs','运行记录与评测 · '+c.runtimes.length+' 次']].map(([key,label])=>`<button class="ghost ${tab===key?'active':''}" id="case-tab-${key}" role="tab" aria-selected="${tab===key}" aria-controls="case-panel-${key}" tabindex="${tab===key?0:-1}" data-case-tab="${key}">${label}</button>`).join('')}</nav><section id="case-panel-definition" role="tabpanel" aria-labelledby="case-tab-definition" data-case-panel="definition" ${tab==='definition'?'':'hidden'}>${caseStaticPanel(p,c)}</section><section id="case-panel-runs" role="tabpanel" aria-labelledby="case-tab-runs" data-case-panel="runs" ${tab==='runs'?'':'hidden'}><div class="card case-run-picker"><label for="case-run-select"><strong>选择一次 Run</strong></label><select id="case-run-select" data-case-run ${c.runtimes.length?'':'disabled'}>${c.runtimes.map((r,i)=>`<option value="${esc(r.id)}" ${r===selected?'selected':''}>Run ${i+1} · ${esc(r.id)} · ${r.current_version?'当前版本':'历史版本'} · ${esc(measureState(r.manifest.status))}</option>`).join('')||'<option>尚无运行</option>'}</select><p class="small muted">每次运行分别展示对话、工具、判据与评分，保留失败和无效模拟的证据。</p></div><div data-case-run-detail>${c.quality_closeout?`<p class="notice"><strong>本题质量结论：</strong>${esc(c.quality_closeout.status==='usable_observed_run'?'可用于已观察路径评测':'仅诊断，不计入本批有效成绩')}。${esc(c.quality_closeout.reason)} ${esc(c.quality_closeout.disposition)}</p>`:''}${caseRunDetail(p,c,selected)}</div></section></div>`;
}
function caseTraceAddress(root) {
  const tab=root.querySelector('[data-case-tab][aria-selected="true"]').dataset.caseTab;
  const run=root.querySelector('[data-case-run]').value;
  history.replaceState(null,'','#'+root.dataset.caseRoute+'/'+tab+(tab==='runs'&&run?'/'+encodeURIComponent(run):''));
}
document.addEventListener('click',event=>{
  const tab=event.target.closest('[data-case-tab]');
  if(tab){
    const root=tab.closest('.case-workspace');
    root.querySelectorAll('[data-case-tab]').forEach(b=>{const active=b===tab;b.classList.toggle('active',active);b.setAttribute('aria-selected',String(active));b.tabIndex=active?0:-1;});
    root.querySelectorAll('[data-case-panel]').forEach(panel=>panel.hidden=panel.dataset.casePanel!==tab.dataset.caseTab);
    caseTraceAddress(root);return;
  }
  const tools=event.target.closest('[data-run-tools]');
  if(tools)tools.closest('[data-case-run-detail]').querySelectorAll('.event.tool > details').forEach(d=>d.open=tools.dataset.runTools==='true');
});
document.addEventListener('change',event=>{
  if(!event.target.matches('[data-case-run]'))return;
  const root=event.target.closest('.case-workspace'),p=currentDirectProduction,c=p.cases.find(c=>c.id===root.dataset.caseId);
  root.querySelector('[data-case-run-detail]').innerHTML=caseRunDetail(p,c,c.runtimes.find(r=>r.id===event.target.value));
  caseTraceAddress(root);
});
document.addEventListener('keydown',event=>{
  if(!event.target.matches('[data-case-tab]')||!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
  event.preventDefault();
  const tabs=[...event.target.parentElement.querySelectorAll('[data-case-tab]')],i=tabs.indexOf(event.target);
  const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(i+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;
  tabs[next].click();tabs[next].focus();
});
document.addEventListener('click',event=>{
  const toggle=event.target.closest('[data-measure-expand]');
  if(toggle){
    const panel=toggle.closest('[data-pipeline-panel]');
    panel.dataset.measureExpanded=toggle.dataset.measureExpand;
    panel.querySelectorAll('[data-measure-table] details').forEach(d=>{d.open=toggle.dataset.measureExpand==='true';});
    return;
  }
  const b=event.target.closest('[data-measure-seed]');if(!b)return;
  const p=currentDirectProduction;if(p?.format!=='seed-measurement-1')return;
  const s=p.candidate_blueprint.candidates.find(s=>s.id===b.dataset.measureSeed);
  if(s)modal(s.id+' · '+s.title,measureSeedDetail(p,s));
});
function measureFilter(event){
  if(!event.target.matches('[data-measure-search],[data-measure-kind],[data-measure-result],[data-measure-primary],[data-measure-user],[data-measure-status]'))return;
  const p=currentDirectProduction;if(p?.format!=='seed-measurement-1')return;
  const box=event.target.closest('[data-pipeline-panel]'),q=box.querySelector('[data-measure-search]').value.toLowerCase(),kind=box.querySelector('[data-measure-kind]').value,result=box.querySelector('[data-measure-result]').value,primary=box.querySelector('[data-measure-primary]').value,user=box.querySelector('[data-measure-user]').value,status=box.querySelector('[data-measure-status]').value;
  const seeds=p.candidate_blueprint.candidates.filter(s=>(!q||JSON.stringify(s).toLowerCase().includes(q))&&(!kind||measureKind(s)===kind)&&(!result||s.measurement.expected_result_label===result)&&(!primary||s.measurement.primary_type===primary)&&(!user||s.measurement.user_type_id===user)&&(!status||s.measurement.status===status));
  box.querySelector('[data-measure-count]').textContent=seeds.length+' 个候选';box.querySelector('[data-measure-table]').innerHTML=measureRows(p,seeds);
  if(box.dataset.measureExpanded==='true')box.querySelectorAll('[data-measure-table] details').forEach(d=>{d.open=true;});
}
document.addEventListener('input',event=>{
  if(event.target.matches('[data-measure-search]'))measureFilter(event);
});
document.addEventListener('change',event=>{
  if(!event.target.matches('[data-measure-search]'))measureFilter(event);
});

async function measurementPersonaLibrary(runId) {
  let remembered='';try { remembered=sessionStorage.getItem('measurement-persona-run')||''; } catch {}
  const id=runId||(currentDirectProduction?.format==='seed-measurement-1'?currentDirectProduction.manifest.id:remembered);
  if(!id)return '';
  try {
    const p=currentDirectProduction?.manifest.id===id?currentDirectProduction:await api('/api/production-direct?run='+encodeURIComponent(id));
    if(p.format!=='seed-measurement-1')return '';
    return card('客户类型与决策依据',`<p>来源批次：${esc(id)} · ${p.customer_types.types.length} 类。客户类型定义需求、顾虑和决策依据；Persona 定义表达风格、耐心与交互倾向。生成题目时结合两者，已确定的事实与授权不随人格变化。</p><p>${link('production-direct/'+id+'/blueprint','返回 Seed 蓝图 →')}</p>`
      +p.customer_types.types.map(t=>`<details class="block"><summary>${esc(t.id)} · ${esc(t.name)}</summary>${measureCustomerType(p,t)}</details>`).join(''))
      +measureStagePanel(p,['customer-types','review-customer-types']);
  } catch(error) { return card('客户类型与决策依据',`<p>本批类型库暂未加载：${esc(error.message)}</p>`); }
}
