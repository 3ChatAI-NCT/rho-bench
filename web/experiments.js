'use strict';
const $ = selector => document.querySelector(selector);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const names = {A:'有方向 · 信息已知',B:'自主选择 · 信息已知',C:'自主选择 · 信息待发现',D:'有方向 · 信息待发现'};
const labels = {ready:'已冻结',accepted:'审核通过',needs_revision:'待修订',running:'运行中',queued:'等待运行',completed:'已完成',needs_attention:'需检查',pass:'通过',fail:'未达成',valid:'模拟有效',invalid:'模拟偏离',unknown:'待判定',runtime_error:'运行异常',assessment_incomplete:'判分未完成',execution_error:'执行异常',not_applicable:'不适用'};
let data = null, familyId = '', selectedArm = 'C', selectedTab = 'inputs', selectedRepeat = 1, poll = null, request = 0;
function badge(status) { return `<span class="badge ${escapeHTML(status)}">${escapeHTML(labels[status] || status || '未运行')}</span>`; }
function json(value) { return `<pre>${escapeHTML(JSON.stringify(value,null,2))}</pre>`; }
function notice(message) { $('#notice').textContent=message; $('#notice').hidden=!message; }
async function api(path, payload) {
  const response = await fetch(path, payload ? {method:'POST', headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)} : {});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请求失败');
  return result;
}
function metrics(arm) { return data.run?.summary.variants[arm]; }
function armStatus(arm) {
  const rows = data.run?.rows.filter(row=>row.variant_id===arm) || [];
  if (!rows.length) return '未运行';
  if (rows.some(row=>['queued','running'].includes(row.status))) return 'running';
  if (rows.some(row=>row.success===null)) return 'needs_attention';
  return rows.every(row=>row.success===1)?'pass':'fail';
}
function variant(arm) {
  const value=data.variants[arm], m=metrics(arm);
  return `<button class="variant ${selectedArm===arm?'selected':''}" data-arm="${arm}" aria-pressed="${selectedArm===arm}" aria-label="查看版本 ${arm}">
    <div class="variant-top"><span class="letter">${arm}</span>${badge(armStatus(arm))}</div>
    <h3>${names[arm]}</h3><p>“${escapeHTML(value.execution.opening_query)}”</p>
    <div class="v-status"><span>${m?`${m.valid} 次可判定 / ${m.total} 次运行`:'等待首次运行'}</span><strong>${m?.rate!=null?Math.round(m.rate*100)+'%':'—'}</strong></div></button>`;
}
function render() {
  const family=data.family, common=data.common;
  $('#run').disabled=family.status!=='ready'||data.run?.status==='running';
  $('#run').textContent=data.run?.status==='running'?'四格运行中…':'运行一组四格 ↗';
  const metadata=data.run?`${escapeHTML(data.run.config.models.agent)} · 每格 ${data.run.rows.length/4} 次 · ${data.run.config.dialogue_turns} 轮预算`:'四个版本已保存，共享业务条件与成功标准。';
  $('#content').innerHTML=`
    <section class="common"><div class="section-head"><h2>01 / 共同情境</h2>${badge(family.status)}</div>
      <div class="common-grid"><div><div class="micro">GOLDEN CASE · ${escapeHTML(family.id)}</div><h3>${escapeHTML(family.title)}</h3><p>${escapeHTML(family.design.rationale)}</p>
        <details><summary>查看完整客户事实</summary><ul class="detail-list">${common.facts.map(f=>`<li>${escapeHTML(f)}</li>`).join('')}</ul></details></div>
      <div><div class="micro">关键事实 · 四格保持一致</div>${family.target_evidence.map(f=>`<div class="fact">${escapeHTML(f.value)}</div>`).join('')}<p>变的是这条信息何时被 Agent 知道。</p></div>
      <div><div class="micro">为什么值得探索</div>${family.target_evidence.flatMap(f=>f.discovery_cues).map(c=>`<div class="cue">${escapeHTML(c.explanation)}</div>`).join('')}<p>以真实线索支撑有目的的询问。</p></div></div>
      <details class="review-note"><summary>共同成功标准与题族审核</summary>${common.outcomes.map(o=>`<p><strong>${escapeHTML(o.result||o)}</strong> ${escapeHTML(o.condition||'')}</p>`).join('')}<p>${escapeHTML(family.review.summary)}</p>${family.review.findings.length?json(family.review.findings):''}</details>
    </section>
    <div class="section-head"><h2>02 / 两个变量，四个版本</h2><small>点击版本，查看输入与运行证据</small></div>
    <section class="experiment-layout"><div class="matrix"><div></div><div class="axis">I+ · 关键事实已公开</div><div class="axis">I− · 关键事实待发现</div>
      <div class="axis left">O1<br>企业指定<br>当前子目标</div>${variant('A')}${variant('D')}
      <div class="axis left">O0<br>只有持续<br>销售职责</div>${variant('B')}${variant('C')}</div>
      <section class="detail-panel"><div class="panel-head"><strong>${selectedArm}</strong><span>${names[selectedArm]}</span></div>
        <nav class="tabs" aria-label="版本详情">${[['inputs','输入差异'],['dialogue','实际对话'],['assessment','判分证据']].map(([tab,label])=>`<button data-tab="${tab}" class="${selectedTab===tab?'active':''}" aria-pressed="${selectedTab===tab}">${label}</button>`).join('')}</nav><div class="panel-body" id="panel"></div></section></section>
    <section class="outcomes"><div class="section-head"><h2>03 / 结果与对照</h2>${data.run?badge(data.run.status):badge('未运行')}</div><div class="run-meta">${metadata}</div>
      <div class="result-grid"><div><div class="micro">合规任务成功率</div>${['A','B','C','D'].map(arm=>{const m=metrics(arm);return `<div class="bar-row"><strong>${arm}</strong><div class="bar-track"><div class="bar-fill" style="width:${m?.rate!=null?m.rate*100:0}%"></div></div><span>${m?.rate!=null?Math.round(m.rate*100)+'%':'未运行'}</span></div>`;}).join('')}<p class="hint">${data.run?data.run.rows.filter(r=>r.success===null&&!['running','queued'].includes(r.status)).length+' 次运行暂不可判定；有效模拟下用完预算仍未完成，计为任务失败。':'结果会在运行完成后出现。'}</p></div>
      <div><div class="micro">受控条件的差值</div>${(data.run?.summary.comparisons||family.comparisons).map(c=>{const v=c.percentage_points;return `<div class="effect"><div class="effect-label">${escapeHTML(c.label)}<small>${escapeHTML(Object.entries(c.terms).map(([a,w])=>(w>0?'+':'−')+a).join(' ').replace(/^\+/,''))} · ${c.paired_repeats||0} 组可比运行</small></div><strong class="${v>0?'positive':v<0?'negative':''}">${v==null?'—':(v>0?'+':'')+v.toFixed(0)+' pp'}</strong></div>`;}).join('')}</div></div>
      <p class="footnote">${escapeHTML(data.run?.summary.scope||'先观察同一题族的行为差异，再通过更多独立题族与重复运行建立研究结论。')} pp 表示百分点。</p>
    </section>
    <details><summary>生产与差异核对记录</summary><p class="hint">共同客户角色卡、业务初态、公开材料和判分标准一致。执行输入只改变企业子目标与客户开场。</p>${json(data.differences)}</details>`;
  renderPanel();
}
async function renderPanel() {
  if (!data) return;
  const arm=selectedArm, tab=selectedTab, runId=data.run?.id, currentFamily=familyId;
  const execution=data.variants[arm].execution;
  if (tab==='inputs') {
    $('#panel').innerHTML=`<div class="input-block"><div class="micro">企业给 Agent 的本次子目标</div><blockquote>${escapeHTML(execution.organization_instruction||'未指定本次子目标；持续销售职责仍然有效。')}</blockquote></div><div class="input-block customer"><div class="micro">客户的第一句话</div><blockquote>${escapeHTML(execution.opening_query)}</blockquote></div><div class="input-block"><div class="micro">事实的披露方式</div><p>${arm==='A'||arm==='B'?'关键事实已经出现在开场，Agent 可以直接使用。':'客户本人知道关键事实；Agent 通过相关询问获得。'}</p></div><details><summary>后续怎样获得信息</summary><ul class="detail-list">${data.family.target_evidence.map(f=>`<li>${escapeHTML(f.reveal_condition)}</li>`).join('')}</ul></details><p class="hint">客户授权与方案接受条件四格相同。企业提示提供探索方向，具体业务动作仍须取得对应授权。</p>`;
    return;
  }
  if (!runId) { $('#panel').innerHTML='<div class="empty">首次运行后，这里显示真实对话与判分证据。</div>'; return; }
  const repeats=data.run.rows.filter(r=>r.variant_id===arm);
  if (!repeats.some(r=>r.repeat===selectedRepeat)) selectedRepeat=1;
  const repeat=selectedRepeat;
  $('#panel').innerHTML='<div class="empty">正在读取运行证据…</div>';
  try {
    const trace=await api(`/api/experiment-trace?id=${encodeURIComponent(familyId)}&run=${encodeURIComponent(runId)}&variant=${arm}&repeat=${repeat}`);
    if (currentFamily!==familyId||arm!==selectedArm||tab!==selectedTab||runId!==data.run?.id||repeat!==selectedRepeat) return;
    const row=repeats.find(r=>r.repeat===repeat);
    let html=`<select class="trace-select" id="repeat-select" aria-label="选择重复运行">${repeats.map(r=>`<option value="${r.repeat}" ${r.repeat===repeat?'selected':''}>第 ${r.repeat} 次 · ${escapeHTML(labels[r.status]||r.status)}</option>`).join('')}</select>`;
    if (!trace.episode) html+=`<div class="empty">${escapeHTML(row?.error||'这次运行尚未产生完整会话，完成后可在这里查看。')}</div>`;
    else if (tab==='dialogue') {
      html+=trace.episode.events.filter(e=>e.kind==='message'||e.kind==='tool').map(e=>e.kind==='message'?`<div class="bubble ${e.role}"><div class="bubble-role">${e.role==='user'?'客户':'销售 Agent'} · ${escapeHTML(e.id)}</div><p>${escapeHTML(e.content)}</p></div>`:`<details><summary>工具 · ${escapeHTML(e.name||e.tool||e.id)}</summary>${json(e)}</details>`).join('');
      html+=`<p class="hint">结束方式：${escapeHTML(trace.episode.termination)}</p>`;
    } else {
      if (!trace.judge) html+='<div class="empty">会话已保存，判分尚未完成。</div>';
      else html+=[trace.judge.outcome,...trace.judge.checks].map(c=>`<div class="check"><div class="check-head"><strong>${escapeHTML(c.id==='outcome'?'整体业务结果':c.id)}</strong>${badge(c.status)}</div><p>${escapeHTML(c.reason)}</p><small class="hint">${escapeHTML((c.evidence_ids||[]).join(' · '))}</small></div>`).join('');
      if (trace['simulation-audit']) html+=`<details><summary>客户模拟是否遵循设定</summary>${json(trace['simulation-audit'])}</details>`;
      if (trace['state-checks']) html+=`<details><summary>业务状态核验</summary>${json(trace['state-checks'])}</details>`;
    }
    $('#panel').innerHTML=html;
  } catch (error) { if(arm===selectedArm&&tab===selectedTab) $('#panel').innerHTML=`<div class="empty">${escapeHTML(error.message)}</div>`; }
}
async function load(runId) {
  const version=++request; clearTimeout(poll);
  try {
    const result=await api(`/api/experiment?id=${encodeURIComponent(familyId)}${runId?'&run='+encodeURIComponent(runId):''}`);
    if (version!==request) return;
    data=result;
    $('#run-select').innerHTML=data.runs.length?data.runs.map(r=>`<option value="${escapeHTML(r.id)}" ${data.run?.id===r.id?'selected':''}>${escapeHTML(r.id)} · ${escapeHTML(labels[r.status]||r.status)}</option>`).join(''):'<option>尚无运行记录</option>';
    $('#run-select').disabled=!data.runs.length;
    render();
    if (data.run?.status==='running') poll=setTimeout(()=>load(data.run.id),5000);
  } catch(error) { notice(error.message); }
}
async function init() {
  try {
    const result=await api('/api/experiments');
    $('#family').innerHTML=result.families.map(f=>`<option value="${escapeHTML(f.id)}">${escapeHTML(f.title)}</option>`).join('');
    if(!result.families.length){$('#content').innerHTML='<div class="empty">还没有已生成的题族。完成 Golden Case 与披露设计后，使用 family-build 生成四格，页面会读取冻结结果。</div>';return;}
    const desired=new URLSearchParams(location.search).get('family');
    familyId=result.families.find(f=>f.id===desired)?.id||result.families[0].id;
    $('#family').value=familyId; await load();
  } catch(error) { notice(error.message); }
}
document.addEventListener('click',event=>{
  const arm=event.target.closest('[data-arm]'), tab=event.target.closest('[data-tab]');
  if(arm){selectedArm=arm.dataset.arm;render();}
  if(tab){selectedTab=tab.dataset.tab;render();}
});
document.addEventListener('change',event=>{if(event.target.id==='repeat-select'){selectedRepeat=Number(event.target.value);renderPanel();}});
$('#family').addEventListener('change',()=>{familyId=$('#family').value;selectedRepeat=1;load();});
$('#run-select').addEventListener('change',()=>load($('#run-select').value));
$('#refresh').addEventListener('click',()=>familyId?load(data?.run?.id):init());
$('#run').addEventListener('click',async()=>{
  $('#run').disabled=true; notice('');
  try {
    const runId='run-'+new Date().toISOString().replace(/[^0-9]/g,'');
    await api('/api/experiment-run',{family_id:familyId,run_id:runId,repeats:1,config:data.run?.config||{}});
    await load(runId);
  } catch(error){notice(error.message);$('#run').disabled=false;}
});
init();
