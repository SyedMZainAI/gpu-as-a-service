const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const KEY = localStorage.getItem('gpuaas-key') || '';
const api = async (path, opts = {}) => {
  const r = await fetch('/api/v1' + path, { ...opts, headers: { 'Content-Type': 'application/json', ...(KEY ? { 'X-API-Key': KEY } : {}), ...(opts.headers || {}) } });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
};
const TENANTS = ['acme-ai', 'globex-research', 'initech-labs'];
let logsFor = null;

TENANTS.forEach((t) => $('#tenant').append(new Option(t, t)));
$('#tenant').value = localStorage.getItem('gpuaas-tenant') || TENANTS[0];
$('#tenant').onchange = () => { localStorage.setItem('gpuaas-tenant', $('#tenant').value); logsFor = null; $('#logs').hidden = true; refresh(); };

function form() {
  const f = new FormData($('#launchForm'));
  const body = Object.fromEntries(f.entries());
  body.gpus = Number(body.gpus);
  body.max_hours = Number(body.max_hours);
  body.tenant = $('#tenant').value;
  if (body.kind === 'notebook') delete body.command;
  return body;
}
function estimate() {
  const b = form();
  const g = window.CATALOG.find((x) => x.key === b.gpu_type);
  $('#cmdWrap').style.display = b.kind === 'notebook' ? 'none' : '';
  if (b.kind === 'notebook' && !$('[name=image]').value.includes('jupyter')) $('[name=image]').value = 'quay.io/jupyter/base-notebook:latest';
  if (b.kind === 'job' && $('[name=image]').value.includes('jupyter')) $('[name=image]').value = 'gpuaas/example-trainer:dev';
  $('[name=gpus]').max = g.gpus_per_node;
  const ph = g.usd_per_gpu_hour * b.gpus;
  $('#est').innerHTML = `${b.gpus}× ${g.gpu} · <b>$${ph.toFixed(2)}/h</b> · at most <b>$${(ph * b.max_hours).toFixed(2)}</b> (auto-stops after ${b.max_hours} h)`;
}
$('#launchForm').addEventListener('input', estimate);
$('#launchForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const msg = $('#msg');
  msg.className = 'msg';
  msg.textContent = 'Launching…';
  try {
    const r = await api('/instances', { method: 'POST', body: JSON.stringify(form()) });
    msg.className = 'msg ok';
    msg.textContent = `✓ ${r.id} created (${r.status})`;
    const n = $('[name=name]');
    n.value = n.value.replace(/-\d+$/, '') + '-' + Math.floor(Math.random() * 90 + 10);
    refresh();
  } catch (err) {
    msg.className = 'msg err';
    msg.textContent = err.message;
  }
});

async function refresh() {
  const tenant = $('#tenant').value;
  const [{ pool }, { instances }, { tenants }] = await Promise.all([api('/pool'), api('/instances?tenant=' + tenant), api('/tenants')]);
  $('#pool').innerHTML = pool.map((p) => `<div class="pool-item"><b>${esc(p.gpu)}</b>
    <small>${p.nodes} node${p.nodes > 1 ? 's' : ''} · ${p.gpus_used}/${p.gpus_total} GPUs in use</small>
    <div class="slots">${Array.from({ length: p.gpus_total }, (_, i) => `<span class="slot ${i < p.gpus_used ? 'used' : ''}"></span>`).join('')}</div></div>`).join('');
  $('#rows').innerHTML = instances.length ? instances.map((i) => `<tr>
      <td><b>${esc(i.name)}</b><div class="detail">${esc(i.kind)} · ${esc(i.image ?? '')}</div></td>
      <td>${i.gpus}× ${esc(i.gpu_type)}</td>
      <td><span class="st ${esc(i.status.split(' ')[0])}">${esc(i.status)}</span>${i.detail ? `<div class="detail" title="${esc(i.detail)}">${esc(i.detail)}</div>` : ''}</td>
      <td class="detail">${esc(i.node ?? '—')}</td>
      <td class="num">${i.gpu_hours.toFixed(3)}</td>
      <td class="num">$${i.cost.toFixed(2)}</td>
      <td><button class="link" data-logs="${esc(i.id)}">logs</button><button class="link danger" data-stop="${esc(i.id)}">${['Completed', 'Failed', 'Expired'].includes(i.status) ? 'remove' : 'stop'}</button></td>
    </tr>`).join('') : '<tr class="empty"><td colspan="7">No instances yet. Launch one on the left.</td></tr>';
  const me = tenants.find((t) => t.tenant === tenant);
  $('#quota').textContent = me ? `quota: ${me.gpus_in_use}/${me.gpu_quota} GPUs in use` : 'new client: default quota applies';
  $('#usage').innerHTML = tenants.length ? tenants.map((t) => `<div class="usage-row">
      <div><b>${esc(t.tenant)}</b> <span class="muted">${esc(t.namespace)}</span>
        <div class="qbar" title="quota"><i style="width:${(100 * t.gpus_in_use) / Math.max(1, t.gpu_quota)}%"></i></div></div>
      <span>${t.usage.gpu_hours.toFixed(2)} GPU-h</span><b>$${t.usage.cost.toFixed(2)}</b></div>`).join('') : '<p class="muted">No usage yet.</p>';
  if (logsFor) showLogs(logsFor, false);
}

async function showLogs(id, open = true) {
  logsFor = id;
  try {
    const d = await api(`/instances/${id}/logs?tail=50`);
    $('#logsTitle').textContent = `logs · ${id}`;
    $('#logText').textContent = d.logs;
    $('#logText').scrollTop = 1e9;
    if (open) $('#logs').hidden = false;
  } catch { logsFor = null; }
}
$('#rows').addEventListener('click', async (e) => {
  if (e.target.dataset.logs) showLogs(e.target.dataset.logs);
  if (e.target.dataset.stop) {
    await api('/instances/' + e.target.dataset.stop, { method: 'DELETE' });
    refresh();
  }
});
$('#closeLogs').onclick = () => { logsFor = null; $('#logs').hidden = true; };

estimate();
refresh();
setInterval(refresh, 2000);
