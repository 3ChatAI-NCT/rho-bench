/* Offline snapshot adapter: all report reads resolve from embedded evidence. */
const OFFLINE_BATCH = __BATCH_JSON__;
window.__offlineMisses = [];
window.__offlineReady = (async () => {
  const bytes = Uint8Array.from(atob('__PAYLOAD__'), c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  const data = JSON.parse(await new Response(stream).text());
  window.__offlineData = data;
  return data;
})();
function offlineKey(path) {
  const u = new URL(path, 'https://offline.invalid');
  u.searchParams.sort();
  return u.pathname + (u.search ? '?' + u.searchParams.toString() : '');
}
window.fetch = async function(path, options = {}) {
  const data = await window.__offlineReady;
  const k = offlineKey(typeof path === 'string' ? path : path.url);
  if ((options.method || 'GET').toUpperCase() !== 'GET')
    return new Response(JSON.stringify({error:'离线报告仅供浏览，不能写入或发起运行。'}),{status:403});
  if (!(k in data.api)) {
    window.__offlineMisses.push(k);
    return new Response(JSON.stringify({error:'此内容未包含在本批离线报告中。'}),{status:404});
  }
  return new Response(JSON.stringify(data.api[k]), {status:200, headers:{'Content-Type':'application/json'}});
};
if (!location.hash) location.hash = '#production-direct/' + OFFLINE_BATCH;
function offlineNotice(message) {
  if (typeof modal === 'function') modal('离线报告', '<p>' + message + '</p>');
  else alert(message);
}
document.addEventListener('submit', e => {e.preventDefault();e.stopImmediatePropagation();offlineNotice('本文件仅供浏览。修改和生产操作请在原工作台进行。');}, true);
document.addEventListener('click', async e => {
  const mutation = e.target.closest('[data-save-selection], [data-edit-material]');
  if (mutation) {e.preventDefault();e.stopImmediatePropagation();offlineNotice('偏好可在本页阅读；离线报告不写回数据或发起生产。');return;}
  const a = e.target.closest('a[href]');
  if (!a) return;
  const href = a.getAttribute('href');
  if (href.startsWith('/api/source-original?')) {
    e.preventDefault();e.stopImmediatePropagation();
    const data = await window.__offlineReady;
    const item = data.binary[offlineKey(href)];
    if (!item) {offlineNotice('该原件未包含在本报告中。');return;}
    const blob = new Blob([Uint8Array.from(atob(item.base64),c=>c.charCodeAt(0))],{type:item.mime});
    const url = URL.createObjectURL(blob), link = document.createElement('a');
    link.href=url;link.download=item.name;link.click();setTimeout(()=>URL.revokeObjectURL(url),60000);return;
  }
  if (/^https?:\/\/(127\.0\.0\.1|localhost)/.test(href)) {
    e.preventDefault();e.stopImmediatePropagation();
    const hash = new URL(href).hash;
    if (hash) location.hash=hash;else offlineNotice('此链接指向原工作台，离线报告不连接本地服务。');
    return;
  }
  if (href.startsWith('#')) {
    const kind=href.slice(1).split('/')[0];
    if (!['production-direct','production-trace','production-run','production-source','scene','material','materials','generate','personas'].includes(kind)) {
      e.preventDefault();e.stopImmediatePropagation();offlineNotice('此操作属于原工作台，不在离线报告中。请使用左侧七个阶段查看本批证据。');
    }
  }
},true);
