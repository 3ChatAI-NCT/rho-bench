const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const arr = v => Array.isArray(v) ? v : (v == null ? [] : [v]);

let objects = new Map(), objSeq = 0, routeVersion = 0;

const L = {
  pass:'通过', fail:'失败', unknown:'不确定', valid:'有效', invalid:'无效',
  audit_not_passed:'未通过审计', completed:'已完成', running:'运行中', queued:'排队中',
  frozen:'已冻结', rejected:'未通过复核', partial:'部分完成', superseded:'已被替代',
  interrupted:'已中断', not_applicable:'不适用', not_observable:'不可观察', error:'错误',
  failed:'作业失败', needs_attention:'待处理', no_compatible_instances:'无兼容实例', runtime_error:'运行异常',
  assessment_error:'评测异常', completed_with_skips:'完成（有跳过）', accepted:'已接受',
  critical:'关键', semantic:'语义判定', state:'状态断言', hybrid:'混合判定',
  covered:'已覆盖', uncovered:'未覆盖', not_assessed:'未判定', established:'已建立', not_established:'未建立'
};
const tag = s => `<span class="tag ${esc(s)}">${esc(L[s] || s || '待定')}</span>`;
const link = (route, text) => `<a href="#${esc(route)}">${esc(text)}</a>`;
const crumb = parts => parts.filter(Boolean).map(esc).join('<span class="crumb-sep">/</span>');
function raw(value, title='原始数据') { const id = ++objSeq; objects.set(String(id), value); return `<button class="ghost" data-raw="${id}" data-title="${esc(title)}">${esc(title)}</button>`; }
function modal(title, body) { $('#detail-title').textContent = title; $('#detail-body').innerHTML = body; if (!$('#detail').open) $('#detail').showModal(); }
function card(title, body, hint='') { return `<section class="card">${title?`<div class="card-head"><h2>${title}</h2>${hint?`<span class="hint">${hint}</span>`:''}</div>`:''}${body}</section>`; }
function empty(text, action='') { return `<div class="empty">${esc(text)}${action?` ${action}`:''}</div>`; }
function metric(n, label, cls='') { return `<div class="metric ${cls}"><strong>${esc(n)}</strong><span>${esc(label)}</span></div>`; }
function table(headers, rows, cls='') {
  if (!rows.length) return empty('暂无记录');
  return `<div class="tbl-wrap"><table class="${cls}"><thead><tr>${headers.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
function kv(obj, cls='') {
  const rows = Object.entries(obj).filter(([, v]) => v !== undefined);
  if (!rows.length) return empty('无');
  return `<dl class="kv ${cls}">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${fmt(v)}</dd>`).join('')}</dl>`;
}
function fmt(v) {
  if (v === null) return '<span class="muted">空</span>';
  if (v === undefined) return '<span class="muted">—</span>';
  if (v === true) return '是'; if (v === false) return '否';
  if (Array.isArray(v)) return v.length ? v.map(x => `<div>${fmt(x)}</div>`).join('') : '<span class="muted">空列表</span>';
  if (typeof v === 'object') return kv(v);
  return esc(v);
}
const pct = (a, b) => b ? Math.round(a / b * 100) + '%' : '—';

async function api(path, payload) {
  const opt = payload ? { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload) } : {};
  const res = await fetch(path, opt);
  const data = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok) throw Error(data.error || res.statusText);
  return data;
}


function jsonBlock(value) { return '<pre class="json-block">'+esc(JSON.stringify(value,null,2))+'</pre>'; }
async function enhanceMarkdown() {
  if(!globalThis.mermaid)return;
  mermaid.initialize({startOnLoad:false,securityLevel:'strict',theme:'neutral'});
  for(const code of document.querySelectorAll('code.language-mermaid')) {
    const host=document.createElement('div'); host.className='mermaid'; host.textContent=code.textContent;
    code.closest('pre').replaceWith(host);
  }
  await mermaid.run({querySelector:'.mermaid'});
}
async function route() {
  const version=++routeVersion;
  const [kind='generate',id,tab,caseView,caseRun]=location.hash.replace(/^#/,'').split('/');
  objects.clear();
  try {
    let html;
    if(kind==='production-direct')html=await directProductionPage(id);
    else if(kind==='production-trace')html=await productionTracePage(id,tab,caseView,caseRun?decodeURIComponent(caseRun):'');
    else if(kind==='production-source')html=await pipelineSourcePage(id,tab);
    else if(kind==='personas'){
      const target=id||(await api('/api/production')).direct_runs[0]?.id;
      html=target?await measurementPersonaLibrary(target):empty('尚无客户类型');
    } else html=await pipelinePage();
    if(version!==routeVersion)return;
    $('#app').innerHTML=html;
    $('#crumb').textContent=kind==='production-trace'?'题目与评测证据':'ρ-bench · 生产与评测';
    $('#conn').textContent='本地实时数据';
    await enhanceMarkdown();
    if(kind==='production-direct'&&tab)document.querySelector('[data-pipeline-tab="'+CSS.escape(tab)+'"]')?.click();
    window.scrollTo({top:0});
  } catch(error){if(version===routeVersion)$('#app').innerHTML='<div class="err-strip">读取失败：'+esc(error.message)+'</div>';}
}
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-raw]');
  if(button)modal(button.dataset.title||'原始数据',jsonBlock(objects.get(button.dataset.raw)));
});
$('#close-dialog').addEventListener('click',()=>$('#detail').close());
$('#refresh').addEventListener('click',route);
window.addEventListener('hashchange',route);
route();
