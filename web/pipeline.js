async function pipelinePage() {
  const p=await api('/api/production');
  return `<h1>题集生产流程</h1><p class="sub">材料 → 状态机 → 蓝图 → 题目生产 → 运行与评测。逐步查看输入、产物与复核证据。</p>`
    +card('生产批次 · 实际执行记录',arr(p.direct_runs).length?p.direct_runs.map(r=>`<p><strong>${link('production-direct/'+r.id,r.id)}</strong> · ${r.complete?'执行完成':r.report_state==='settled'?'本轮已结束 · 有未验证项':'推进中'}<br><span class="small muted">${r.execution_mode==='pi_agents'?'独立 Pi Agent 分阶段执行，并发生产题目；可查看实际 Prompt、输入、事件与产物。':'本批由 Codex 直接执行；可查看阶段方法、输入输出、偏好对照与问题回流。'}</span></p>`).join(''):empty('尚未登记直接执行记录'))
    +card('已固定的输入',p.sources.map(s=>`<details><summary><strong>${esc(s.title)}</strong> · ${s.documents.length} 个原件</summary><p>${esc(s.revision)} · <code>${esc(s.content_hash.slice(0,20))}</code></p>${pSourceList(s)}</details>`).join(''));
}
function pSourceList(source) {
  return table(['材料','可见性 / 处理'],source.documents.map(d=>[
    link(`production-source/${source.id}/${d.id}`,d.name),
    `${esc(d.visibility)}<div class="small muted">${esc(d.parse_status)} · ${d.model_input?'参与模型分析':'仅保留原件'}</div>`]));
}
async function pipelineSourcePage(source,id) {
  const d=await api(`/api/source-document?source=${encodeURIComponent(source)}&document=${encodeURIComponent(id)}`);
  const url=`/api/source-original?source=${encodeURIComponent(source)}&document=${encodeURIComponent(id)}`;
  return `<h1>${esc(d.name.split('/').at(-1))}</h1><p class="sub">${esc(d.visibility)} · ${esc(d.parse_status)}</p><div class="toolbar">${link('generate','返回生产记录')}<a href="${url}" target="_blank" rel="noopener">打开原件 ↗</a>${raw(d.content,'原始提取文本')}${raw(d,'位置与来源元数据')}</div>`
    + (d.error?`<div class="err-strip">${esc(d.error)}</div>`:'')
    +card(d.format==='.md'?'Markdown 内容':'提取内容 · 原件请从上方打开',`<div class="markdown-body">${d.html}</div>`)
    +card('出处定位',`<details><summary>逐条查看页、行或表格位置</summary>${d.blocks.filter(b=>b.text.trim()).map(b=>`<div class="pipeline-evidence"><code>${esc(b.location)}</code><p>${esc(b.text)}</p></div>`).join('')}</details>`);
}

let currentDirectProduction = null;
function directFileButton(id, file) {
  return `<button class="ghost" data-direct-run="${esc(id)}" data-direct-file="${esc(file.key)}">${esc(file.name)}</button>`;
}

function worldGraphPanel(world,binding=null,annotations=null) {
  if(!world)return '';
  const chosen=new Set(binding?.transition_ids||[]);
  const label=s=>String(s).replace(/["<>\n]/g,' ');
  return card('场景客观状态机',`<p>${world.regions.length} 个可组合业务区域 · ${world.transitions.length} 条转移 · ${world.constraints.length} 项约束。图描述业务条件与职责，不含出题权重或发生概率。${binding?'绿色边为本题的一条可行见证；其他合法分支仍保留。':''}</p>`+
    (world.relations?.length?`<details class="block"><summary>跨流程关系 · ${world.relations.length} 项</summary>${world.relations.map(r=>`<div class="trace-source"><strong>${esc(r.title)}</strong><p>条件：${esc(r.condition)}</p><p>影响：${esc(r.effect)}</p><p class="small muted">范围：${esc(r.scope)} · ${esc(r.timing)}</p>${raw(r.evidence,'原文依据')}${annotations?.object('relation',r.id)||''}</div>`).join('')}</details>`:'')+
    world.regions.map(r=>{
      const edges=world.transitions.filter(e=>e.region===r.id), ids=Object.fromEntries(Object.keys(r.states).map((s,i)=>[s,'n'+i]));
      const lines=['flowchart TD',...Object.entries(r.states).map(([s,t])=>`${ids[s]}["${label(t)}"]`),...edges.map(e=>`${ids[e.source]} -->|"${label(e.id+' · '+e.condition.slice(0,36))}"| ${ids[e.target]}`)];
      const indexes=edges.map((e,i)=>chosen.has(e.id)?i:null).filter(i=>i!==null);
      if(indexes.length)lines.push(`linkStyle ${indexes.join(',')} stroke:#08775e,stroke-width:4px`);
      return `<details class="block" ${binding&&indexes.length?'open':''}><summary><strong>${esc(r.title)}</strong> · ${edges.length} 条转移${indexes.length?' · 本题 '+indexes.length+' 条':''}</summary><p class="small muted">${esc(r.multiplicity)}${r.instance_key?' · '+esc(r.instance_key):''}</p><pre><code class="language-mermaid">${esc(lines.join('\n'))}</code></pre>${annotations?annotations.region(r,edges):`<details><summary>完整条件、职责与来源</summary>${edges.map(e=>`<div class="trace-source"><strong>${esc(e.id)}</strong> · ${esc(e.availability)}<p>条件：${esc(e.condition)}</p><p>职责：${esc(e.effect)}</p>${raw({constraints:e.constraint_ids,evidence:e.evidence},'约束与原文')}</div>`).join('')}</details>`}</details>`;
    }).join('')+(annotations?annotations.constraints():raw(world.constraints,'全局与跨流程约束'))+raw(world.boundaries,'适用范围与尚未验证部分')+raw(world,'原始状态机 JSON'));
}

document.addEventListener('click',async event=>{
  const button=event.target.closest('[data-direct-file]');if(!button)return;
  event.preventDefault();
  try {
    const id=button.dataset.directRun,key=button.dataset.directFile;
    const p=await api('/api/production-direct?run='+encodeURIComponent(id)+'&file='+encodeURIComponent(key));
    let body=p.html?`<div class="markdown-body">${p.html}</div>`:jsonBlock(JSON.parse(p.content));
    if(p.html&&currentDirectProduction){
      const parsed=new DOMParser().parseFromString(body,'text/html');
      const allowed=new Set(currentDirectProduction.files.map(f=>f.key));
      for(const a of parsed.querySelectorAll('a[href]')){
        const href=a.getAttribute('href');
        if(!/^(?:https?:|mailto:|#)/.test(href)){
          const target=decodeURIComponent(new URL(href,'https://artifact.local/'+key).pathname.slice(1));
          if(allowed.has(target)){a.setAttribute('href','#');a.dataset.directRun=id;a.dataset.directFile=target;}
          else {a.removeAttribute('href');a.title='此文件尚未登记到当前阅读入口';}
        }
      }
      body=parsed.body.innerHTML;
    }
    modal(p.name,`<p class="small muted">${esc(p.key)} · ${esc(p.sha256.slice(0,16))}</p>`+body+raw(p.content,'原始文件'));
  }catch(error){modal('文件读取失败',`<p>${esc(error.message)}</p>`);}
});


async function directProductionPage(id) {
  currentDirectProduction = await api('/api/production-direct?run='+encodeURIComponent(id));
  return measurementProductionPage(currentDirectProduction);
}
async function productionTracePage(id,caseId,view,runId) {
  const p = await api('/api/production-direct?run='+encodeURIComponent(id));
  currentDirectProduction = p;
  return measurementTracePage(p,caseId,view,runId);
}
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-pipeline-tab]');if(!button)return;
  const root=button.closest('.pipeline-workspace');if(!root)return;
  const key=button.dataset.pipelineTab;
  root.querySelectorAll('[data-pipeline-panel]').forEach(panel=>panel.hidden=panel.dataset.pipelinePanel!==key);
  root.querySelectorAll('[role="tab"]').forEach(tab=>{const active=tab.dataset.pipelineTab===key;tab.setAttribute('aria-selected',String(active));tab.classList.toggle('active',active);});
  if(currentDirectProduction)history.replaceState(null,'','#production-direct/'+currentDirectProduction.manifest.id+'/'+key);
  root.querySelector('[role="tablist"]').scrollIntoView({block:'start'});
});
