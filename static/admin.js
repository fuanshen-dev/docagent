// 系統管理：權限設定、系統設定、紀錄查詢、管理金鑰登入。沿用 app.js 的 $、esc、api。
const dlg = id => document.getElementById(id);
const fmtTime = t => t ? new Date(t * 1000).toLocaleString() : '—';
document.querySelectorAll('dialog [data-close]').forEach(b => b.addEventListener('click', () => b.closest('dialog').close()));

function adminInit(me) {
  $('#adminMenu').hidden = !(me && (me.admin || me.all_logs));
  $('#miPerms').hidden = $('#miSettings').hidden = $('#miKeys').hidden = $('#miSamples').hidden = !(me && me.admin);
  $('#miLogs').hidden = !(me && me.all_logs);
  $('#miDiag').hidden = !(me && me.admin);
  $('#logoutBtn').hidden = !(me && me.verified);
}
$('#adminBtn').addEventListener('click', e => { e.stopPropagation(); $('#adminList').hidden = !$('#adminList').hidden; });
document.addEventListener('click', () => { $('#adminList').hidden = true; });
$('#logoutBtn').addEventListener('click', async () => { await api('POST', '/api/logout'); sessionStorage.removeItem('deck_ticket'); location.href = location.pathname; });

// ── 管理金鑰登入 ──
document.querySelectorAll('.adminLogin').forEach(b => b.addEventListener('click', () => { $('#loginErr').textContent = ''; dlg('loginDlg').showModal(); $('#loginToken').focus(); }));
$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const r = await api('POST', '/api/login', { token: $('#loginToken').value });
    sessionStorage.setItem('deck_ticket', r.ticket); location.href = location.pathname;
  } catch (err) { $('#loginErr').textContent = err.message; }
});

// ── 權限設定 ──
let aclRows = [];
async function loadAcl() {
  const r = await api('GET', '/api/permissions');
  aclRows = r.accounts; $('#aclNewDisabled').checked = r.new_disabled; drawAcl();
}
function drawAcl() {
  const q = $('#aclSearch').value.trim().toLowerCase();
  const rows = aclRows.filter(a => !q || [a.account, a.username, a.dept].join(' ').toLowerCase().includes(q));
  const sw = (a, key, on, locked) => `<label class="sw"><input type="checkbox" data-acct="${esc(a.account)}" data-key="${key}" ${on ? 'checked' : ''} ${locked ? 'disabled' : ''}><span></span></label>`;
  $('#aclBody').innerHTML = rows.map(a => `<tr class="${a.disabled ? 'off' : ''}">
    <td><b>${esc(a.account)}</b>${a.env_admin ? ' <span class="badge">固定管理者</span>' : ''}${a.disabled && !a.last_login ? '' : ''}${a.disabled ? ' <span class="badge warn">停用</span>' : ''}</td>
    <td>${esc(a.username)}</td><td>${esc(a.dept)}</td>
    <td title="${esc(a.last_ip || '')}">${fmtTime(a.last_login)}</td><td class="num">${a.jobs || 0}</td>
    <td>${sw(a, 'sysadmin', a.sysadmin, a.env_admin)}</td><td>${sw(a, 'logs', a.logs || a.sysadmin, a.env_admin || a.sysadmin)}</td>
    <td>${sw(a, 'disabled', a.disabled, a.env_admin)}</td>
    <td>${a.env_admin ? '' : `<button type="button" class="del" data-del="${esc(a.account)}">刪除</button>`}</td>
    <td class="hint">${a.updated_by ? esc(a.updated_by) + '・' + fmtTime(a.updated) : ''}</td></tr>`).join('')
    || '<tr><td colspan="10" class="hint">沒有符合的帳號。帳號會在使用者第一次由入口系統登入時自動出現。</td></tr>';
}
$('#miPerms').addEventListener('click', async () => { try { await loadAcl(); dlg('aclDlg').showModal(); } catch (e) { alert(e.message); } });
$('#aclSearch').addEventListener('input', drawAcl);
$('#aclNewDisabled').addEventListener('change', async e => {
  try { await api('PUT', '/api/settings/new-accounts', { disabled: e.target.checked }); } catch (err) { alert(err.message); e.target.checked = !e.target.checked; }
});
$('#aclBody').addEventListener('change', async e => {
  const el = e.target, acct = el.dataset.acct, key = el.dataset.key; if (!acct) return;
  const on = el.checked;
  const ask = { sysadmin: on ? `把 ${acct} 設為系統管理員？對方將可以管理帳號、修改系統設定、查看所有人的文件。` : `移除 ${acct} 的系統管理權限？`,
                disabled: on ? `停用 ${acct}？對方將立即無法使用。` : '' }[key];
  if (ask && !confirm(ask)) { el.checked = !on; return; }
  try {
    if (key === 'sysadmin') await api('PUT', `/api/permissions/${encodeURIComponent(acct)}/sysadmin`, { on });
    else if (key === 'logs') await api('PUT', `/api/permissions/${encodeURIComponent(acct)}`, { logs: on });
    else await api('PUT', `/api/accounts/${encodeURIComponent(acct)}/disabled`, { disabled: on });
  } catch (err) { alert(err.message); }
  loadAcl();
});
$('#aclBody').addEventListener('click', async e => {
  const acct = e.target.dataset.del; if (!acct) return;
  try {
    const p = await api('GET', `/api/accounts/${encodeURIComponent(acct)}/delete-plan`);
    const typed = prompt(`刪除帳號 ${acct} 會一併刪除它的 ${p.jobs} 份文件（約 ${(p.bytes / 1048576).toFixed(1)} MB），無法復原；操作紀錄會保留。\n\n請輸入帳號名稱確認：`);
    if (typed === null) return;
    await api('DELETE', `/api/accounts/${encodeURIComponent(acct)}?confirm=${encodeURIComponent(typed.trim())}`);
    loadAcl();
  } catch (err) { alert(err.message); }
});

// ── 系統設定 ──
let cfgItems = [];
function drawCfg(r) {
  cfgItems = r.items;
  const groups = [...new Set(cfgItems.map(i => i.group))];
  const src = { ui: '畫面設定', env: '.env', default: '預設' };
  const field = i => {
    const id = 'cfg_' + i.key, common = `id="${id}" data-key="${i.key}"`;
    if (i.type === 'bool') return `<label class="sw"><input type="checkbox" ${common} ${/^(true|1|on|yes)$/i.test(i.value) ? 'checked' : ''}><span></span></label>`;
    if (i.type === 'select') return `<select ${common}>${i.options.map(o => `<option ${o === i.value ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
    if (i.type === 'secret') return `<input type="password" ${common} autocomplete="new-password" placeholder="${i.is_set ? esc(i.value) + '（不變更請留空）' : '尚未設定'}">`;
    if (i.type === 'json') return `<textarea rows="2" ${common}>${esc(i.value)}</textarea>`;
    return `<input type="${i.type === 'int' || i.type === 'float' ? 'number' : 'text'}" ${i.type === 'float' ? 'step="any"' : ''} ${common} value="${esc(i.value)}" placeholder="${esc(i.default)}">`;
  };
  $('#cfgBody').innerHTML = groups.map(g => `<fieldset><legend>${esc(g)}</legend>` + cfgItems.filter(i => i.group === g).map(i => `
    <div class="cfg"><label for="cfg_${i.key}">${esc(i.label)}<small>${esc(i.key)}</small></label>
      <div class="v">${field(i)}<p class="hint">${esc(i.help)}</p></div>
      <div class="s"><span class="badge ${i.source === 'ui' ? 'on' : ''}">${src[i.source]}</span>${i.source === 'ui' ? `<button type="button" class="link" data-reset="${i.key}">還原</button>` : ''}</div>
    </div>`).join('') + '</fieldset>').join('')
    + '<fieldset><legend>啟動參數（僅供查看：行程啟動時就定案，要在 .env／部署設定改並重啟）</legend>' + r.startup.map(s => `<div class="cfg"><label>${esc(s.key)}</label><div class="v"><code>${esc(s.value)}</code></div><div class="s"></div></div>`).join('') + '</fieldset>';
}
$('#miSettings').addEventListener('click', async () => { try { drawCfg(await api('GET', '/api/settings')); $('#cfgMsg').textContent = ''; $('#cfgTest').innerHTML = ''; dlg('cfgDlg').showModal(); } catch (e) { alert(e.message); } });
const cfgRead = i => { const el = dlg('cfg_' + i.key); return i.type === 'bool' ? (el.checked ? 'true' : 'false') : el.value.trim(); };
$('#cfgSave').addEventListener('click', async () => {
  const values = {};
  cfgItems.forEach(i => {
    const v = cfgRead(i), cur = i.type === 'bool' ? (/^(true|1|on|yes)$/i.test(i.value) ? 'true' : 'false') : i.value;
    if (i.type === 'secret') { if (v) values[i.key] = v; }      // 留空＝不變更
    else if (v !== cur) values[i.key] = v;
  });
  if (!Object.keys(values).length) { $('#cfgMsg').textContent = '沒有變更。'; return; }
  try { const r = await api('PUT', '/api/settings', { values }); if (r.ticket) { ticket = r.ticket; sessionStorage.setItem('deck_ticket', ticket); } drawCfg(Object.assign({ startup: [] }, await api('GET', '/api/settings'))); $('#cfgMsg').textContent = `已儲存 ${r.changed.length} 項，立即生效。`; }
  catch (e) { $('#cfgMsg').textContent = e.message; }
});
$('#cfgBody').addEventListener('click', async e => {
  const key = e.target.dataset.reset; if (!key) return;
  try { await api('PUT', '/api/settings', { values: { [key]: null } }); drawCfg(await api('GET', '/api/settings')); $('#cfgMsg').textContent = '已還原成 .env／預設值。'; }
  catch (err) { $('#cfgMsg').textContent = err.message; }
});
$('#cfgTestBtn').addEventListener('click', async () => {
  $('#cfgTest').textContent = '測試中…（用已儲存的設定；有改動請先儲存）';
  try {
    const r = await api('POST', '/api/settings/test');
    $('#cfgTest').innerHTML = r.results.map(x => `<p class="${x.ok && x.tools ? 'good' : 'bad'}">${x.mode === 'cloud' ? '雲端' : '地端'} ${esc(x.model)}：`
      + (x.ok ? `連線正常（${x.seconds} 秒），工具呼叫${x.tools ? '可用' : '<b>沒有回應——這個模型可能不支援工具呼叫，代理無法使用它</b>'}，thinking：${esc(x.thinking)}` : '失敗——' + esc(x.error)) + '</p>').join('');
  } catch (e) { $('#cfgTest').textContent = e.message; }
});

// ── 樣本管理 ──
async function loadSampleAdmin() {
  const r = await api('GET', '/api/samples?all=1'), K = { pptx: '簡報', docx: 'Word', xlsx: 'Excel' };
  $('#sampleBody').innerHTML = r.items.map(x => `<tr class="${x.disabled ? 'off' : ''}">
    <td>${x.thumb ? `<img class="sample-thumb" src="${withTicket('/api/samples/' + x.id + '/thumb')}" alt="">` : '<span class="hint">無</span>'}</td>
    <td><b>${esc(x.name)}</b>${x.note ? `<br><span class="hint">${esc(x.note)}</span>` : ''}</td><td>${K[x.kind] || esc(x.kind)}${x.pages ? `<br><span class="hint">${x.pages} 頁</span>` : ''}</td>
    <td>${esc(x.file)}<br><span class="hint">${x.bytes >= 1048576 ? (x.bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(x.bytes / 1024)) + ' KB'}</span></td>
    <td>${fmtTime(x.created)}<br><span class="hint">${esc(x.created_by || '')}</span></td>
    <td><label class="sw"><input type="checkbox" data-sid="${x.id}" ${x.disabled ? 'checked' : ''}><span></span></label></td>
    <td><button type="button" class="del" data-sdel="${x.id}" data-sname="${esc(x.name)}">刪除</button></td></tr>`).join('')
    || '<tr><td colspan="7" class="hint">還沒有樣本。</td></tr>';
}
$('#miSamples').addEventListener('click', async () => { try { await loadSampleAdmin(); dlg('sampleDlg').showModal(); } catch (e) { alert(e.message); } });
$('#sampleFile').addEventListener('change', () => { const f = $('#sampleFile').files[0]; $('#sampleFileHint').textContent = f ? f.name : '.pptx、.potx、.docx、.xlsx';
  if (f && !$('#sampleName').value.trim()) $('#sampleName').value = f.name.replace(/\.[^.]+$/, '').slice(0, 40); });
$('#sampleForm').addEventListener('submit', async e => {
  e.preventDefault();
  const fd = new FormData(); fd.append('name', $('#sampleName').value.trim()); fd.append('note', $('#sampleNote').value.trim()); fd.append('file', $('#sampleFile').files[0]);
  const b = $('#sampleAdd'); b.disabled = true; b.textContent = '上傳中，正在產生縮圖…';
  try { await api('POST', '/api/samples', fd); $('#sampleForm').reset(); $('#sampleFileHint').textContent = '.pptx、.potx、.docx、.xlsx'; await loadSampleAdmin(); loadSamples(); }
  catch (err) { alert(err.message); }
  b.disabled = false; b.textContent = '上傳樣本';
});
$('#sampleBody').addEventListener('change', async e => {
  const id = e.target.dataset.sid; if (!id) return;
  try { await api('PUT', '/api/samples/' + id, { disabled: e.target.checked }); } catch (err) { alert(err.message); }
  await loadSampleAdmin(); loadSamples();
});
$('#sampleBody').addEventListener('click', async e => {
  const id = e.target.dataset.sdel; if (!id) return;
  if (!confirm(`刪除樣本「${e.target.dataset.sname}」？使用者之後就挑不到了；已經用它做的文件不受影響。`)) return;
  try { await api('DELETE', '/api/samples/' + id); } catch (err) { alert(err.message); }
  await loadSampleAdmin(); loadSamples();
});

// ── API 金鑰 ──
async function loadKeys() {
  const r = await api('GET', '/api/apikeys');
  $('#keyBody').innerHTML = r.items.map(k => `<tr class="${k.disabled ? 'off' : ''}"><td><b>${esc(k.name)}</b></td><td><code>dk_…${esc(k.tail)}</code></td>
    <td>${k.trust_user ? '是（user:）' : '否（acct:）'}</td><td>${fmtTime(k.created)}<br><span class="hint">${esc(k.created_by || '')}</span></td>
    <td>${fmtTime(k.last_used)}</td><td>${esc(k.last_ip || '')}</td>
    <td><label class="sw"><input type="checkbox" data-kid="${k.id}" ${k.disabled ? 'checked' : ''}><span></span></label></td>
    <td><button type="button" class="del" data-kdel="${k.id}" data-kname="${esc(k.name)}">刪除</button></td></tr>`).join('')
    || '<tr><td colspan="8" class="hint">還沒有金鑰。</td></tr>';
}
$('#miKeys').addEventListener('click', async () => { try { $('#keyNew').hidden = true; await loadKeys(); dlg('keyDlg').showModal(); } catch (e) { alert(e.message); } });
$('#keyForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const r = await api('POST', '/api/apikeys', { name: $('#keyName').value.trim(), trust_user: $('#keyTrust').checked });
    $('#keyValue').textContent = r.key; $('#keyNew').hidden = false; $('#keyName').value = ''; loadKeys();
  } catch (err) { alert(err.message); }
});
$('#keyCopy').addEventListener('click', () => navigator.clipboard.writeText($('#keyValue').textContent));
$('#keyBody').addEventListener('change', async e => {
  const id = e.target.dataset.kid; if (!id) return;
  try { await api('PUT', '/api/apikeys/' + id, { disabled: e.target.checked }); } catch (err) { alert(err.message); }
  loadKeys();
});
$('#keyBody').addEventListener('click', async e => {
  const id = e.target.dataset.kdel; if (!id) return;
  if (!confirm(`刪除金鑰「${e.target.dataset.kname}」？使用它的系統會立刻無法呼叫。`)) return;
  try { await api('DELETE', '/api/apikeys/' + id); loadKeys(); } catch (err) { alert(err.message); }
});

// ── 自我檢測 ──
async function loadDiag() {
  const r = await api('GET', '/api/diagnostics?limit=30'), s = r.summary, num = n => (n || 0).toLocaleString();
  $('#diagNote').textContent = r.auto_on ? `同一種問題出現在 ${r.auto_after} 份以上的文件，就自動採用它的經驗` : '自動採用已關閉（系統設定 → 代理）';
  $('#diagKpi').innerHTML = [[s.count, '份文件'], [s.clean, '份完全順利'], [num(s.avg_tokens), '平均 tokens／份'], [s.avg_seconds + ' 秒', '平均製作時間'], [s.avg_steps, '平均步驟數']]
    .map(([v, l]) => `<div><b>${v}</b><span>${l}</span></div>`).join('');
  const names = Object.fromEntries(r.signals.map(x => [x.code, x.name]));
  $('#diagSig').innerHTML = r.signals.map(x => `<div class="diag-sig${x.adopted ? ' done' : ''}">
      <div class="h"><b>${esc(x.name)}</b><span class="n">${x.jobs} 份</span><span class="grow"></span>${!x.lesson ? '' : x.adopted ? '<span class="tag ok">已採用經驗</span>' : `<button type="button" data-adopt="${x.code}">採用經驗</button>`}</div>
      <p>${esc(x.why)}</p>${x.eg ? `<p class="hint">例：${esc(x.eg)}</p>` : ''}${x.lesson ? `<p class="lesson">經驗：${esc(x.lesson)}</p>` : ''}</div>`).join('')
    || '<p class="hint">最近的文件沒有發現已知的問題。</p>';
  drawLessons(r.lessons);
  if (r.auto_adopted.length) $('#diagNote').textContent += `；這次自動採用了：${r.auto_adopted.join('、')}`;
  $('#diagJobs').innerHTML = r.jobs.map(j => `<tr><td>${esc(j.title.slice(0, 34))}</td><td>${esc(j.owner)}</td><td>${esc(j.model)}</td><td>${j.rounds}</td><td>${j.steps}</td><td>${j.seconds}</td><td>${num(j.tokens)}</td>
    <td>${Object.keys(j.signals).map(c => `<span class="tag warn" title="${esc(j.signals[c].eg)}">${esc(names[c] || c)}</span>`).join(' ') || '<span class="hint">—</span>'}</td></tr>`).join('') || '<tr><td colspan="8" class="hint">還沒有文件。</td></tr>';
}
function drawLessons(items) {
  const src = { auto: '系統自動', admin: '管理員', model: '模型提議' };
  $('#diagLessons').innerHTML = items.map(x => `<div class="diag-lesson"><span>${esc(x.text)}</span><span class="hint">${src[x.source] || x.source}・${fmtTime(x.ts)}</span><button type="button" class="del" data-del="${x.id}">刪除</button></div>`).join('')
    || '<p class="hint">還沒有。上面的問題按「採用經驗」，或自己加一條。</p>';
}
$('#miDiag').addEventListener('click', async () => { try { $('#diagProposed').innerHTML = ''; await loadDiag(); dlg('diagDlg').showModal(); } catch (e) { alert(e.message); } });
$('#diagReload').addEventListener('click', () => loadDiag().catch(e => alert(e.message)));
$('#diagDlg').addEventListener('click', async e => {
  const b = e.target.closest('button'); if (!b) return;
  try {
    if (b.dataset.adopt) { await api('POST', '/api/lessons', { code: b.dataset.adopt }); await loadDiag(); }
    else if (b.dataset.del) { drawLessons((await api('DELETE', '/api/lessons/' + b.dataset.del)).items); await loadDiag(); }
    else if (b.dataset.take) { await api('POST', '/api/lessons', { text: b.dataset.take, proposed: true }); b.closest('.diag-lesson').remove(); await loadDiag(); }
  } catch (err) { alert(err.message); }
});
$('#lessonAdd').addEventListener('click', async () => {
  const t = $('#lessonNew').value.trim(); if (!t) return;
  try { await api('POST', '/api/lessons', { text: t }); $('#lessonNew').value = ''; await loadDiag(); } catch (e) { alert(e.message); }
});
$('#diagPropose').addEventListener('click', async () => {
  const b = $('#diagPropose'); b.disabled = true; $('#diagProposed').innerHTML = '<p class="hint">模型正在讀最近的製作紀錄…</p>';
  try {
    const r = await api('POST', '/api/diagnostics/propose');
    $('#diagProposed').innerHTML = r.items.map(t => `<div class="diag-lesson"><span>${esc(t)}</span><span class="hint">模型提議</span><button type="button" data-take="${esc(t)}">採用</button></div>`).join('')
      || '<p class="hint">模型沒有提出新的經驗。</p>';
  } catch (e) { $('#diagProposed').innerHTML = `<p class="hint">提議失敗：${esc(e.message)}</p>`; }
  b.disabled = false;
});

// ── 紀錄查詢 ──
async function loadLogs() {
  const p = new URLSearchParams({ limit: 500, q: $('#logQ').value, kind: $('#logKind').value, account: $('#logAcct').value });
  const r = await api('GET', '/api/logs/access?' + p);
  const kinds = { auth: '登入', op: '操作', admin: '管理' };
  $('#logBody').innerHTML = r.items.map(x => `<tr><td>${fmtTime(x.ts)}</td><td>${esc(kinds[x.kind] || x.kind)}</td><td>${esc(x.account)}</td><td>${esc(x.ip)}</td>
    <td>${esc(x.event)}</td><td class="hint">${esc(Object.keys(x.data || {}).length ? JSON.stringify(x.data) : '')}</td></tr>`).join('') || '<tr><td colspan="6" class="hint">沒有紀錄。</td></tr>';
}
$('#miLogs').addEventListener('click', async () => { try { await loadLogs(); dlg('logDlg').showModal(); } catch (e) { alert(e.message); } });
['#logQ', '#logAcct'].forEach(s => $(s).addEventListener('change', loadLogs));
$('#logKind').addEventListener('change', loadLogs);
