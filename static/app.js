// 文件代理前端：選類型 → 規劃表單 → 組成需求 → 開始；之後看進度、看縮圖、用講的修改。
const $ = s => document.querySelector(s);
const esc = s => { const d = document.createElement('div'); d.textContent = s == null ? '' : String(s); return d.innerHTML; };

// ── 規劃選項（text 是寫進需求的那句話）──
const OPTS = {
  audience: [['exec', '主管決策', '對象是主管，要能據以做決策：結論先講，每頁一個判斷依據'],
             ['client', '客戶提案', '對象是客戶，用於提案：強調價值與效益，用語正式'],
             ['team', '內部分享', '對象是內部同仁，用於分享：保留足夠的技術細節'],
             ['train', '教育訓練', '用於教育訓練：循序漸進，每個概念配一個例子']],
  kind: [['pptx', 'PowerPoint 簡報', ''], ['docx', 'Word 文件', ''], ['xlsx', 'Excel 試算表', '']],
  length: [],   // 依類型而定，見 LENGTHS
  mode: [['local', '地端模型', ''], ['cloud', '雲端模型', '']],
  focus: [['decision', '決議', '決議事項'], ['risk', '風險', '風險與待確認事項'], ['action', '行動項目', '行動項目（負責人、期限）'],
          ['data', '數據比較', '數據比較（用圖表呈現）'], ['flow', '流程', '流程與步驟（用流程圖呈現）']],
  lang: [['same', '與來源相同', '輸出語言與來源相同'], ['zh', '繁體中文', '輸出語言：繁體中文'], ['en', 'English', '輸出語言：English'], ['ja', '日本語', '輸出語言：日本語']],
  gate: [['ask', '先看大綱再製作', '先看大綱再製作：寫好故事線後停下來讓我確認'], ['auto', '一次做到完成', '一次做到完成：中間不要停下來問']],
};
const LENGTHS = {
  pptx: [['s', '精簡（約 5 頁）', '篇幅精簡，約 5 頁'], ['m', '標準（約 10 頁）', '篇幅標準，約 10 頁'], ['l', '完整（依內容）', '篇幅完整，依內容多寡決定頁數，不要漏掉主題']],
  docx: [['s', '精簡（1–2 頁）', '篇幅精簡，1–2 頁，不要封面與目錄'], ['m', '標準（3–6 頁）', '篇幅標準，約 3–6 頁'], ['l', '完整報告', '完整的正式報告：封面、摘要、目錄、各章、結論，依內容決定頁數，不要漏掉主題']],
  xlsx: [['s', '單一工作表', '一張整理好的工作表即可（含合計與格式）'], ['m', '標準（摘要＋明細）', '摘要工作表（關鍵數字與圖表）加明細工作表'], ['l', '完整模型', '完整的活頁簿：摘要、明細、假設／參數、說明，數字全部用公式串起來']],
};
const KIND = { pptx: { noun: '簡報', ico: 'P', desc: '會議報告、提案、教育訓練', src: '貼上會議紀錄、逐字稿、報告內容…' },
               docx: { noun: 'Word 文件', ico: 'W', desc: '評估報告、企劃書、會議紀錄', src: '貼上要整理成文件的內容：會議紀錄、筆記、草稿、資料…' },
               xlsx: { noun: 'Excel 試算表', ico: 'X', desc: '彙總分析、預算、試算模型', src: '貼上要整理成試算表的資料或需求：清單、數字、表格、計算規則…' } };
const DEFAULTS = { kind: 'pptx', audience: 'exec', length: 'm', focus: ['decision', 'action'], lang: 'same', gate: 'ask', mode: '' };
let sel = Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem('deck_plan') || '{}'));   // 記住上次的選擇
// 可以一次選多種：各做一份。sel.kinds＝選了哪些；sel.kind＝第一種（篇幅選項與右邊的需求以它為準）
const ORDER = Object.keys(KIND);
function fixKinds() {
  sel.kinds = ORDER.filter(k => (Array.isArray(sel.kinds) ? sel.kinds : [sel.kind]).includes(k));
  if (!sel.kinds.length) sel.kinds = ['pptx'];
  sel.kind = sel.kinds[0];
  if (!sel.samples || typeof sel.samples !== 'object') sel.samples = {};
}
fixKinds();
const callerTags = () => sessionStorage.getItem('deck_tags') || '';   // 入口系統帶進來的 LiteLLM 標籤
let ticket = sessionStorage.getItem('deck_ticket') || '';   // 身分票：被跨網域 iframe 嵌入時 cookie 送不出去，改由這張票帶身分
const withTicket = url => ticket ? url + (url.includes('?') ? '&' : '?') + 'ticket=' + encodeURIComponent(ticket) : url;
let briefDirty = false, lastBrief = '';

// ── 樣本庫：管理員上傳的範本，挑一個當版面樣式（再點一次取消）──
let SAMPLES = [];
function renderSamples() {
  const list = SAMPLES.filter(x => sel.kinds.includes(x.kind)).sort((a, b) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind)), box = $('#samples');
  for (const k of Object.keys(sel.samples)) if (!SAMPLES.some(x => x.id === sel.samples[k] && x.kind === k)) delete sel.samples[k];
  $('#sampleField').hidden = !list.length;
  const many = sel.kinds.length > 1;                    // 選了多種：每種各挑一個，卡片上標明是哪一種的樣本
  box.innerHTML = list.map(x => `<button type="button" class="sample" role="option" data-sid="${x.id}" aria-selected="${sel.samples[x.kind] === x.id}" title="${esc(x.name)}${x.note ? '：' + esc(x.note) : ''}">`
    + (x.thumb ? `<img loading="lazy" src="${withTicket('/api/samples/' + x.id + '/thumb')}" alt="">` : `<span class="noimg">${esc(x.kind.toUpperCase())}</span>`)
    + `<b>${many ? `<span class="ico ${x.kind}">${KIND[x.kind].ico}</span>` : ''}${esc(x.name)}</b></button>`).join('');
}
async function loadSamples() {
  try { SAMPLES = (await api('GET', '/api/samples')).items; } catch (e) { SAMPLES = []; }
  renderSamples(); changed(); drawMsgSamples();
}
$('#samples').addEventListener('click', e => {
  const b = e.target.closest('.sample'); if (!b) return;
  const x = SAMPLES.find(s => s.id === b.dataset.sid); if (!x) return;
  if (sel.samples[x.kind] === x.id) delete sel.samples[x.kind]; else sel.samples[x.kind] = x.id;
  renderSamples(); changed();
});
function renderChips() {
  renderSamples();
  OPTS.length = LENGTHS[sel.kind];
  $('#source').placeholder = KIND[sel.kind].src;
  document.querySelectorAll('.chips').forEach(box => {
    const g = box.dataset.group, multi = box.dataset.type === 'check';
    box.innerHTML = OPTS[g].map(([id, label]) => {
      const on = g === 'kind' ? sel.kinds.includes(id) : multi ? (sel[g] || []).includes(id) : sel[g] === id;
      let inner = esc(label);
      if (g === 'kind') inner = `<span class="ico ${id}">${KIND[id].ico}</span><span class="tx"><b>${esc(label)}</b><small>${KIND[id].desc}</small></span>`;
      else if (g === 'mode' && id.includes(':')) { const [grp, ...r] = id.split(':'); inner = `<span class="tag ${grp}">${grp === 'cloud' ? '雲端' : '地端'}</span>${esc(r.join(':'))}`; }
      return `<button type="button" class="chip" data-id="${id}" aria-pressed="${on}"${g === 'kind' ? ` title="${KIND[id].desc}"` : ''}>${inner}</button>`;
    }).join('');
  });
}
function briefFor(kind) {
  const pick = (g, id) => (g === 'length' ? LENGTHS[kind] : OPTS[g]).find(o => o[0] === id)?.[2];
  const lines = [pick('audience', sel.audience), pick('length', sel.length)];
  const focus = (sel.focus || []).map(id => pick('focus', id)).filter(Boolean);
  if (focus.length) lines.push('要強調：' + focus.join('、'));
  lines.push(pick('lang', sel.lang), pick('gate', sel.gate));
  const style = [...$('#style').files].map(f => f.name);
  const sp = SAMPLES.find(x => x.id === sel.samples[kind] && x.kind === kind);
  if (sp) style.unshift(sp.file);                       // 從樣本庫挑的：伺服器會把它放進 input/style/
  if (style.length) lines.push(`版面樣式請比照 input/style/ 裡的檔案（${style.join('、')}）：配色、字型、版面配置照它做，內容不要照抄`);
  $('#more').value.split('\n').map(x => x.trim().replace(/^[-・•]\s*/, '')).filter(Boolean).forEach(x => lines.push(x));
  return `請製作一份高品質的${KIND[kind].noun}。\n需求：\n` + lines.filter(Boolean).map(x => '- ' + x).join('\n');
}
// 選了多種時，每一種實際送出的需求：沒改過＝各自照選項組；手動改過＝用改過的文字，只把文件名稱換成那一種
const briefOf = kind => kind === sel.kind ? $('#brief').value : briefDirty ? $('#brief').value.split(KIND[sel.kind].noun).join(KIND[kind].noun) : briefFor(kind);
function multiNote() {
  const n = sel.kinds.length, names = sel.kinds.map(k => KIND[k].noun);
  $('#multiHint').hidden = n < 2;
  $('#multiHint').textContent = n < 2 ? '' : `會各做一份：${names.join('、')}（共 ${n} 份，各自獨立製作與修改）。上面是${names[0]}的需求；其他幾份${briefDirty ? '用同一段文字，只換文件名稱' : '會換成各自的篇幅與樣本'}。`;
  $('#startBtn').textContent = n < 2 ? '開始製作' : `開始製作（${n} 份）`;
}
function compose() {
  $('#brief').value = lastBrief = briefFor(sel.kind);
  grow($('#brief'));
  setDirty(false);
  localStorage.setItem('deck_plan', JSON.stringify(sel));
}
function setDirty(on) { briefDirty = on; $('#dirty').hidden = !on; multiNote(); }
const changed = () => { if (!briefDirty) compose(); else { localStorage.setItem('deck_plan', JSON.stringify(sel)); multiNote(); } };

$('#plan').addEventListener('click', e => {
  const chip = e.target.closest('.chip'); if (!chip) return;
  const box = chip.parentElement, g = box.dataset.group, id = chip.dataset.id;
  if (g === 'kind') {                                   // 類型可以複選（至少留一種）；換了第一種，篇幅選項跟著換
    const s = new Set(sel.kinds); s.has(id) ? s.delete(id) : s.add(id);
    if (!s.size) return;
    sel.kinds = [...s]; fixKinds();
  }
  else if (box.dataset.type === 'check') { const s = new Set(sel[g] || []); s.has(id) ? s.delete(id) : s.add(id); sel[g] = [...s]; }
  else sel[g] = id;
  renderChips(); changed();
});
// 輸入欄跟著內容長高（到上限就自己出捲軸）：空的時候不佔位置，貼了長文也看得到
function toast(text) {
  const t = Object.assign(document.createElement('div'), { className: 'toast', textContent: text });
  document.body.appendChild(t); setTimeout(() => t.remove(), 9000); t.addEventListener('click', () => t.remove());
}
const grow = t => { t.style.height = 'auto'; t.style.height = (t.scrollHeight + 2) + 'px'; };
['#source', '#more', '#brief'].forEach(q => $(q).addEventListener('input', e => grow(e.target)));
$('#more').addEventListener('input', changed);
$('#brief').addEventListener('input', () => setDirty($('#brief').value !== lastBrief));   // 手動改過：之後點選不再蓋掉
$('#regen').addEventListener('click', compose);
$('#files').addEventListener('change', () => { const n = [...$('#files').files].map(f => f.name); $('#filesHint').textContent = n.length ? n.join('、') : '可多選：Word、PDF、PowerPoint、Excel、文字、圖片、會議錄音（自動轉逐字稿）'; });
$('#style').addEventListener('change', () => { const n = [...$('#style').files].map(f => f.name); if (n.length) $('#styleHint').textContent = n.join('、'); changed(); });

// ── API ──
async function api(method, path, body) {
  const headers = body && !(body instanceof FormData) ? { 'Content-Type': 'application/json' } : {};
  if (ticket) headers['X-Auth-Ticket'] = ticket;
  const r = await fetch(path, { method, body: body instanceof FormData ? body : body ? JSON.stringify(body) : undefined, headers });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || j.detail || ('HTTP ' + r.status));
  return j;
}

$('#startBtn').addEventListener('click', async () => {
  const form = kind => {
    const fd = new FormData();
    fd.append('brief', briefOf(kind)); fd.append('source', $('#source').value);
    fd.append('tags', callerTags()); fd.append('kind', kind); fd.append('mode', (sel.mode || '').split(':')[0]); fd.append('model', (sel.mode || '').split(':').slice(1).join(':'));
    [...$('#files').files].forEach(f => fd.append('files', f));
    [...$('#style').files].forEach(f => fd.append('style', f));
    if (sel.samples[kind] && SAMPLES.some(x => x.id === sel.samples[kind] && x.kind === kind)) fd.append('sample', sel.samples[kind]);
    return fd;
  };
  const kinds = [...sel.kinds], made = [];
  $('#startBtn').disabled = true;
  try {
    for (const k of kinds) { if (kinds.length > 1) $('#startBtn').textContent = `建立中（${made.length + 1}／${kinds.length}）…`; made.push((await api('POST', '/api/jobs', form(k))).id); }
  } catch (e) { alert(made.length ? `已開始 ${made.length} 份，${KIND[kinds[made.length]].noun}沒有建立成功：${e.message}` : e.message); }
  $('#startBtn').disabled = false; multiNote();
  if (made.length) {
    openJob(made[0]);
    if (made.length > 1) toast(`已同時開始 ${made.length} 份：${kinds.slice(0, made.length).map(k => KIND[k].noun).join('、')}。現在看的是${KIND[kinds[0]].noun}，其他幾份在「我的文件」。`);
  }
});

// ── 製作畫面 ──
let cur = null, es = null, seen = 0;
// 分頁標題（比照 smartclass）：「文件名稱 — DAi DeckAgent」；人不在這個分頁時做完一輪，前面加 ● 提醒
const APP_TITLE = 'DAi DeckAgent', NOTE_MARK = '● ';
let acctMark = '';
const setTitle = t => { document.title = (document.title.startsWith(NOTE_MARK) ? NOTE_MARK : '') + acctMark + (t ? t + ' — ' : '') + APP_TITLE; };
document.addEventListener('visibilitychange', () => { if (!document.hidden && document.title.startsWith(NOTE_MARK)) document.title = document.title.slice(NOTE_MARK.length); });
function showPlan() { cur = null; setTitle(''); if (es) es.close(); $('#work').hidden = true; $('#plan').hidden = false; history.replaceState(null, '', location.pathname); }
$('#newBtn').addEventListener('click', showPlan);

// 代理回覆裡的 Markdown → HTML。先整段跳脫再轉，所以輸出裡只會有這裡產生的標籤。
function md(src) {
  const inline = t => t.replace(/`([^`\n]+)`/g, '<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[\s（(])\*([^*\n]+)\*(?=[\s）).,，。]|$)/g, '$1<em>$2</em>')
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
  const L = esc(src).split('\n'), out = [];
  let i = 0, para = [];
  const flush = () => { if (para.length) { out.push('<p>' + para.map(inline).join('<br>') + '</p>'); para = []; } };
  while (i < L.length) {
    const l = L[i];
    if (/^\s*```/.test(l)) {                                        // 程式碼區塊
      flush(); const buf = []; i++;
      while (i < L.length && !/^\s*```/.test(L[i])) buf.push(L[i++]);
      i++; out.push('<pre><code>' + buf.join('\n') + '</code></pre>'); continue;
    }
    const h = l.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (h) { flush(); const n = Math.min(5, Math.max(3, h[1].length + 1)); out.push(`<h${n}>${inline(h[2])}</h${n}>`); i++; continue; }
    if (/^\s*([-*_])\s*(\1\s*){2,}$/.test(l)) { flush(); out.push('<hr>'); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < L.length && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(L[i + 1])) {   // 表格
      flush(); const head = cells(l); i += 2; const rows = [];
      while (i < L.length && /^\s*\|.*\|\s*$/.test(L[i])) rows.push(cells(L[i++]));
      out.push('<div class="tbl"><table><thead><tr>' + head.map(c => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>'
        + rows.map(r => '<tr>' + head.map((_, k) => `<td>${inline(r[k] || '')}</td>`).join('') + '</tr>').join('') + '</tbody></table></div>'); continue;
    }
    const li = l.match(/^(\s*)([-*•]|\d+[.)])\s+(.*)$/);
    if (li) {                                                       // 清單（一層；縮排的續行併進同一項）
      flush(); const ol = /\d/.test(li[2]), items = [];
      while (i < L.length) {
        const m = L[i].match(/^(\s*)([-*•]|\d+[.)])\s+(.*)$/);
        if (m && /\d/.test(m[2]) !== ol) break;                   // 項目清單與編號清單各自成一個
        if (m) items.push(m[3]);
        else if (/^\s{2,}\S/.test(L[i]) && items.length) items[items.length - 1] += '<br>' + L[i].trim();
        else break;
        i++;
      }
      out.push(`<${ol ? 'ol' : 'ul'}>` + items.map(x => `<li>${inline(x)}</li>`).join('') + `</${ol ? 'ol' : 'ul'}>`); continue;
    }
    if (/^\s*&gt;\s?/.test(l)) { flush(); const buf = []; while (i < L.length && /^\s*&gt;\s?/.test(L[i])) buf.push(L[i++].replace(/^\s*&gt;\s?/, '')); out.push('<blockquote>' + buf.map(inline).join('<br>') + '</blockquote>'); continue; }
    if (!l.trim()) { flush(); i++; continue; }
    para.push(l); i++;
  }
  flush();
  return out.join('');
}
// 「新文件需求」展開時才去拿：當初貼的來源文字、上傳的來源檔與樣式參考（每次展開都重拿，對話中補傳的附件才看得到）
const kb = n => n < 1024 ? n + ' B' : n < 1048576 ? Math.round(n / 1024) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
async function drawInput(box) {
  let i; try { i = await api('GET', `/api/jobs/${cur}/input`); } catch (e) { box.innerHTML = `<p class="hint">來源讀取失敗：${esc(e.message)}</p>`; return; }
  const chips = a => `<div class="brief-files">${a.map(f => `<span class="att-chip">${esc(f.name)}<small>${kb(f.bytes)}</small></span>`).join('')}</div>`;
  let h = '';
  if (i.source) h += `<h5>貼上的來源文字<span class="hint">${i.source_chars.toLocaleString()} 字${i.source_chars > i.source.length ? '，只顯示前 ' + i.source.length.toLocaleString() + ' 字' : ''}</span></h5><pre class="brief-text"></pre>`;
  if (i.files.length) h += `<h5>來源檔案<span class="hint">${i.files.length} 個，含對話中補傳的附件</span></h5>` + chips(i.files);
  if (i.style.length) h += `<h5>樣式參考<span class="hint">${i.style.length} 個</span></h5>` + chips(i.style);
  box.innerHTML = h || '<p class="hint">這份文件沒有留下來源內容。</p>';
  if (i.source) box.querySelector('.brief-text').textContent = i.source;
}
function addEvent(ev) {
  const log = $('#log'), near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  log.querySelector('.chat-empty')?.remove();
  const p = document.createElement('div');
  if (ev.kind === 'user') {
    p.className = 'msg msg-user';
    const m = ev.text.match(/\n\n附件：(.+)$/);                     // 伺服器加在最後的那一行 → 顯示成附件標籤
    const body = m ? ev.text.slice(0, m.index) : ev.text;
    const nb = body.match(/^請依工作守則製作這份(.+?)。需求在 brief\.md，來源在 input\/。\n\n([\s\S]*)$/);
    if (nb) {                                                    // 新文件送出的那份需求：收成一行，點開可以重看
      p.classList.add('msg-brief');
      p.innerHTML = `<details><summary><b>新文件需求</b><span class="brief-kind">${esc(nb[1])}</span><span class="brief-1">${esc(nb[2].replace(/\s+/g, ' ').trim().slice(0, 120))}</span></summary><div class="brief-body"></div><div class="brief-src"><p class="hint">正在讀取來源…</p></div></details>`;
      p.querySelector('.brief-body').textContent = nb[2].trim();
      $('#briefBtn').hidden = false;
      p.querySelector('details').addEventListener('toggle', e => { if (e.target.open) drawInput(p.querySelector('.brief-src')); });
    }
    else p.textContent = body;
    if (m) { const box = document.createElement('span'); box.className = 'att-sent';
      box.innerHTML = m[1].split('、').map(n => `<span class="att-chip"><svg viewBox="0 0 24 24" width="12" height="12" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" d="m21 11-8.6 8.6a5.5 5.5 0 0 1-7.8-7.8l8.6-8.6a3.7 3.7 0 0 1 5.2 5.2l-8.5 8.6a1.8 1.8 0 0 1-2.6-2.6l7.9-7.9"/></svg>${esc(n.replace(/^input\//, ''))}</span>`).join(''); p.appendChild(box); }
  }
  else if (ev.kind === 'text') {
    p.className = 'msg msg-text'; p.innerHTML = md(ev.text);
    const tools = document.createElement('span'); tools.className = 'msg-tools';
    tools.innerHTML = (ev.t ? `<span>${new Date(ev.t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>` : '') + '<button type="button">複製</button>';
    tools.querySelector('button').addEventListener('click', e => { navigator.clipboard.writeText(ev.text); e.target.textContent = '已複製'; setTimeout(() => { e.target.textContent = '複製'; }, 1200); });
    p.appendChild(tools);
  }
  else if (ev.kind === 'done') { p.className = 'msg msg-status msg-result'; p.textContent = `回合結束・${ev.seconds || 0} 秒${ev.tokens ? '・' + ev.tokens.toLocaleString() + ' tokens' : ''}${ev.cost ? '・約 US$' + ev.cost.toFixed(2) : ''}`; }
  else if (ev.kind === 'error') { p.className = 'msg msg-error'; p.textContent = ev.text; }
  else if (ev.kind === 'info') { p.className = 'msg msg-status msg-gate'; p.textContent = ev.text; }
  else if (ev.kind === 'version') { p.className = 'msg msg-status msg-ver'; p.textContent = ev.text; $('#verBtn').hidden = false; }
  else if (ev.kind === 'review') {                       // 成品驗收的結果：合格一行綠字；不合格列出每一項
    p.className = 'msg msg-review ' + (ev.ok ? 'ok' : ev.final ? 'bad' : 'fix');
    const items = (ev.issues || []).map(x => `<li class="${x.level}"><b>${esc(x.where || '第 ' + x.page + ' 頁')}</b>${x.kind === 'content' ? '<em>內容</em>' : ''}${esc(x.problem)}${x.fix ? `<span class="hint">建議：${esc(x.fix)}</span>` : ''}<i>${x.level === 'must' ? '必修' : '建議'}</i></li>`).join('');
    p.innerHTML = `<div class="h">${esc(ev.text)}</div>` + (items ? `<details${ev.ok ? '' : ' open'}><summary>${ev.issues.length} 個項目</summary><ul>${items}</ul></details>` : '');
  }
  else {                                                 // 過程步驟：連續的收成一組，只露出「N 個步驟＋最新一步」，點開看全部
    const w = log.querySelector('.msg-wait'), prev = w ? w.previousElementSibling : log.lastElementChild;
    let g = prev && prev.classList.contains('msg-steps') ? prev : null;
    if (!g) { g = document.createElement('details'); g.className = 'msg msg-steps'; g.innerHTML = '<summary><b></b><span></span></summary><div class="steps"></div>'; log.insertBefore(g, w); }
    const line = document.createElement('div'); line.textContent = ev.text; g.querySelector('.steps').appendChild(line);
    const n = g.querySelector('.steps').children.length;
    g.querySelector('summary b').textContent = n + ' 個步驟'; g.querySelector('summary span').textContent = ev.text;
    if (near) log.scrollTop = log.scrollHeight;
    if (!$('#chatToc').hidden) drawToc();
    return;
  }
  log.insertBefore(p, log.querySelector('.msg-wait'));   // 「工作中」的點點永遠在最後
  if (ev.kind === 'user') optSent(ev.text);            // 這句話回答了上一份選項：把當時勾的留著
  if (ev.kind === 'text') markOptions(p);
  if (near) log.scrollTop = log.scrollHeight;          // 使用者往上捲去看舊訊息時不要搶走
  else if (ev.kind !== 'tool') $('#btnEnd').classList.add('news');   // 人在上面看舊訊息：最下面那顆亮起來
  if (!$('#chatToc').hidden) drawToc();
}

// ── 選項卡片（比照 smartclass）：代理在問、而且列了選項 → 每項變成可點的卡片；可複選，點了填進輸入框，不會直接送出 ──
const optText = li => li.textContent.trim().replace(/[。．.]$/, '');
function markOptions(el) {
  const kids = [...el.children].filter(x => !x.classList.contains('msg-tools'));
  const isList = x => /^(UL|OL)$/.test(x.tagName), leadOf = x => x.previousElementSibling?.textContent.trim() || '';
  const marked = kids.findLastIndex(x => isList(x) && /^請選擇\s*[：:]?/.test(leadOf(x)));      // 守則要代理明講「請選擇：」；有標記就照它
  const at = marked >= 0 ? marked : kids.findLastIndex(isList), list = kids[at], tail = kids.slice(at + 1);
  if (!list || (marked < 0 && (tail.length > 1 || tail.some(x => x.tagName !== 'P' || x.textContent.trim().length > 80)))) return;
  const lead = leadOf(list), end = tail[0]?.textContent.trim() || '';
  // 沒寫標記才用猜的：前一句是問句或明講要對方決定；「已完成：」「接下來：」這種是在報告，不算
  const asking = /[？?]$/.test(lead) || /[？?]$/.test(end) || /決定|選擇|挑選|請選|可以選|要不要|是否要|哪一|哪些|哪個|哪幾|要我/.test(lead.slice(-60));
  const report = /^(已完成|已經完成|完成了|進行中|正在|接下來|下一步|之後|後續|待辦|結果|摘要|重點|說明|注意|留意|這次|本次|做了)/.test(lead) && !/[？?]/.test(lead);
  if (marked < 0 && (!asking || (report && !/[？?]$/.test(end)))) return;
  const items = [...list.children].filter(li => li.tagName === 'LI');
  if (items.length < 2 || items.length > 8 || items.some(li => li.textContent.trim().length > 120)) return;
  list.classList.add('opt-list');
  list.previousElementSibling?.classList.add('opt-lead');
  items.forEach(li => { li.classList.add('opt'); li.setAttribute('role', 'checkbox'); li.setAttribute('aria-checked', 'false'); li.tabIndex = 0; li.title = '勾選（可以複選）：會填進輸入框，不會直接送出'; });
  list.insertAdjacentHTML('afterend', '<div class="opt-hint">可以複選：勾選的項目會填進下面的輸入框，改好再按送出</div>');
}
function pickOption(op) {
  if (op.parentElement.dataset.sent) return;            // 已經回答過的那一份：留著當紀錄，不能再改
  const inp = $('#msg'), on = op.classList.toggle('on'), t = optText(op);
  op.setAttribute('aria-checked', on ? 'true' : 'false');
  if (!inp.value.trim() || inp.value === inp.dataset.optFill) {
    const picks = [...op.parentElement.querySelectorAll('li.opt.on')].map(optText);     // 選了不只一項：一項一行
    inp.value = picks.length > 1 ? picks.map(x => '- ' + x).join('\n') : picks[0] || ''; inp.dataset.optFill = inp.value;
  } else if (on) inp.value = inp.value.replace(/\s+$/, '') + '\n- ' + t;                 // 使用者自己打過字：只把這一項加在後面
  else inp.value = inp.value.split('\n').filter(l => l.replace(/^- /, '').trim() !== t).join('\n').split(t).join('');
  fitMsg(); inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length);
}
function optSent(text) {                                // 以送出的文字為準：文字裡有這一項的就是當時勾的（重新整理後也這樣還原）
  const list = [...document.querySelectorAll('#log .opt-list')].pop();
  if (!list || list.dataset.sent) return;
  const key = li => optText(li).replace(/[？?！!，,、；;：:\s]+$/, ''), said = String(text || '');
  const all = [...list.querySelectorAll('li.opt')], hit = all.filter(li => key(li) && said.includes(key(li)));
  if (!hit.length) { all.forEach(x => { x.classList.remove('on'); x.setAttribute('aria-checked', 'false'); }); return; }   // 這句話不是在回答這一份：不鎖
  list.dataset.sent = '1';
  all.forEach(li => { const on = hit.includes(li); li.classList.toggle('on', on); li.setAttribute('aria-checked', on ? 'true' : 'false'); li.tabIndex = -1; li.title = on ? '當時選了這一項' : '當時沒有選'; });
}
$('#log').addEventListener('click', e => { const op = e.target.closest('li.opt'); if (op && !getSelection().toString()) pickOption(op); });
$('#log').addEventListener('keydown', e => { if ((e.key === ' ' || e.key === 'Enter') && e.target.matches('li.opt')) { e.preventDefault(); pickOption(e.target); } });

// ── 對話目錄與跳轉（比照 smartclass）──
// 捲軸佔掉的寬度從右邊的留白扣回來，訊息欄的右緣才會跟輸入框對齊（捲軸出現、消失、視窗縮放時重算）
new ResizeObserver(() => { const l = $('#log'); l.style.setProperty('--sb', (l.offsetWidth - l.clientWidth) + 'px'); }).observe($('#log'));
// 標題列的「原始需求」：跳到對話最上面那則需求並展開（再按一次收起來）
async function drawVersions() {
  const box = $('#verList'); box.innerHTML = '<p class="hint">讀取中…</p>';
  try {
    const vs = (await api('GET', `/api/jobs/${cur}/versions`)).versions;
    if (!vs.length) { box.innerHTML = '<p class="hint">還沒有版本。代理每完成一輪修改就會存一版。</p>'; return; }
    box.innerHTML = vs.map((v, i) => `<div class="ver"><div><b>第 ${v.n} 版</b>${i === 0 ? '<span class="tag">最新</span>' : ''}<span class="hint">${new Date(v.t * 1000).toLocaleString()}・${v.pages || 0} 頁</span></div>
      <div class="ask">${esc(v.ask || '')}</div>
      <div class="hint">${v.changed == null ? '第一版' : v.changed.length ? '內容有變動：' + esc(v.changed.slice(0, 12).join('、')) + (v.changed.length > 12 ? '…' : '') : '文字內容和上一版相同'}</div>
      ${i === 0 ? '' : `<button type="button" data-n="${v.n}">還原到這一版</button>`}</div>`).join('');
    box.querySelectorAll('button[data-n]').forEach(b => b.addEventListener('click', async () => {
      if (!confirm(`把成品還原到第 ${b.dataset.n} 版？目前的內容仍會留在版本清單裡。`)) return;
      b.disabled = true;
      try { await api('POST', `/api/jobs/${cur}/versions/${b.dataset.n}/restore`); document.getElementById('verDlg').close(); refresh(); }
      catch (e) { alert(e.message || '還原失敗'); b.disabled = false; }
    }));
  } catch (e) { box.innerHTML = `<p class="hint">${esc(e.message || '讀取失敗')}</p>`; }
}
$('#verBtn').addEventListener('click', () => { document.getElementById('verDlg').showModal(); drawVersions(); });
$('#briefBtn').addEventListener('click', () => {
  const el = $('#log .msg-brief'); if (!el) return;
  const d = el.querySelector('details'), top = $('#log').scrollTop < 40;
  d.open = !(d.open && top);
  $('#log').scrollTop = 0; el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
});
const atEnd = () => { const l = $('#log'); return l.scrollHeight - l.scrollTop - l.clientHeight < 80; };
$('#log').addEventListener('scroll', () => { if (atEnd()) $('#btnEnd').classList.remove('news'); });
$('#btnTop').addEventListener('click', () => { $('#log').scrollTop = 0; });
$('#btnEnd').addEventListener('click', () => { const l = $('#log'); l.scrollTop = l.scrollHeight; $('#btnEnd').classList.remove('news'); });
function drawToc() {
  const q = $('#tocQ').value.trim().toLowerCase(), rows = [];
  const mark = t => { const s = esc(t); if (!q) return s; const i = t.toLowerCase().indexOf(q); return i < 0 ? s : esc(t.slice(0, i)) + '<mark>' + esc(t.slice(i, i + q.length)) + '</mark>' + esc(t.slice(i + q.length)); };
  [...$('#log').children].forEach((el, i) => {
    if (!el.classList.contains('msg') || el.classList.contains('msg-wait')) return;
    const txt = (el.classList.contains('msg-text') ? [...el.childNodes].filter(n => !(n.classList && n.classList.contains('msg-tools'))).map(n => n.textContent).join(' ') : el.textContent).replace(/\s+/g, ' ').trim();
    let k = '';
    if (el.classList.contains('msg-user')) k = ['u', '你'];
    else if (el.querySelector('.opt-list')) k = ['q', '提問'];
    else if (el.classList.contains('msg-result')) k = ['r', '完成'];
    else if (el.classList.contains('msg-error')) k = ['q', '錯誤'];
    else if (q && el.classList.contains('msg-text')) k = ['', '回覆'];
    else if (q) k = ['', '過程'];
    if (!k) return;                                      // 沒在搜尋：只列你說的話、提問、每一輪的結果
    if (q) { const at = txt.toLowerCase().indexOf(q); if (at < 0) return; rows.push([i, k, (at > 18 ? '…' : '') + txt.slice(Math.max(0, at - 18), at + 60)]); }
    else rows.push([i, k, txt.slice(0, 70)]);
  });
  $('#tocN').textContent = rows.length ? `${rows.length} 則` : '';
  $('#tocBody').innerHTML = rows.map(([i, k, t]) => `<button type="button" data-i="${i}" role="option"><span class="k ${k[0]}">${k[1]}</span><span class="t">${mark(t)}</span></button>`).join('')
    || `<p class="none">${q ? '找不到符合的訊息。' : '還沒有對話。'}</p>`;
}
function toggleToc(on) { const t = $('#chatToc'); t.hidden = !on; $('#btnToc').classList.toggle('active', on); $('#btnToc').setAttribute('aria-expanded', on); if (on) { drawToc(); $('#tocQ').focus(); } }
$('#btnToc').addEventListener('click', () => toggleToc($('#chatToc').hidden));
$('#tocClose').addEventListener('click', () => toggleToc(false));
$('#tocQ').addEventListener('input', drawToc);
$('#tocBody').addEventListener('click', e => {
  const b = e.target.closest('button[data-i]'); if (!b) return;
  const el = $('#log').children[+b.dataset.i]; if (!el) return;
  $('#log').scrollTop = el.offsetTop - $('#log').offsetTop - 12;
  el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
});
function setBusy(on) {
  const log = $('#log'); let w = log.querySelector('.msg-wait');
  if (on && !w) { w = document.createElement('div'); w.className = 'msg msg-wait'; w.innerHTML = '<i></i><i></i><i></i>'; log.appendChild(w); log.scrollTop = log.scrollHeight; }
  if (!on && w) w.remove();
  // 工作中：送出鈕變成停止鈕（紅色方塊）
  const b = $('#sendBtn'); b.classList.toggle('stop', on); b.title = on ? '停止' : '送出（Enter）'; b.setAttribute('aria-label', on ? '停止' : '送出');
  b.innerHTML = on ? '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/></svg>'
                   : '<svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true"><path fill="currentColor" d="M3.4 20.4 21 12 3.4 3.6l-.01 6.53L15 12 3.39 13.87z"/></svg>';
  $('#msg').placeholder = on ? '代理工作中…可以先打好下一句，等它停下來再送出' : '用一句話要求修改，例如：第 3 頁改成表格；整份縮到 6 頁';
}
let busy = false;
// 成品區：有頁面才出現；沒有時收起來，對話區放寬置中。切換版面時對話維持在原本的最底端
function showSlides(n) {
  const on = n > 0, log = $('#log'), end = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  $('#pageN').textContent = on ? `共 ${n} 頁・點縮圖放大` : '';
  if ($('#slides').hidden === !on) return;
  $('#slides').hidden = !on; $('.cols').classList.toggle('solo', !on);
  if (end) log.scrollTop = log.scrollHeight;
}
async function refresh() {
  if (!cur) return;
  const s = await api('GET', '/api/jobs/' + cur);
  $('#jobTitle').textContent = s.title; $('#jobTitle').title = s.title; setTitle(s.title);
  $('#jobKind').textContent = s.kind_label + (s.model ? '・' + s.model : '');
  const st = $('#status'); st.className = 'status ' + s.status;
  st.textContent = { running: '代理工作中…', idle: s.file ? '已完成，可以繼續要求修改' : '等待你的回覆', error: '發生錯誤' }[s.status];
  busy = s.status === 'running'; setBusy(busy);
  const dl = $('#dlBtn'); dl.hidden = !s.file;
  if (s.file) { dl.href = withTicket(`/api/jobs/${cur}/file?v=${s.file.v}`); dl.textContent = '下載 ' + s.ext.toUpperCase(); }
  const pdf = $('#pdfBtn'); pdf.hidden = !s.pdf; if (s.pdf) pdf.href = withTicket(`/api/jobs/${cur}/file?fmt=pdf&v=${s.file.v}`);
  const ex = s.extras || [], em = $('#extrasMenu'); $('#extras').hidden = !ex.length; $('#extrasN').textContent = ex.length || '';
  em.textContent = '';
  for (const f of ex) {
    const a = document.createElement('a'); a.href = withTicket(`/api/jobs/${cur}/extra/${encodeURIComponent(f.name)}?v=${f.v}`);
    a.textContent = f.name; const sz = document.createElement('span'); sz.textContent = f.bytes >= 1048576 ? (f.bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(f.bytes / 1024)) + ' KB';
    a.appendChild(sz); a.addEventListener('click', () => { $('#extras').open = false; }); em.appendChild(a);
  }
  $('#stale').hidden = !s.stale;
  $('#piiBadge').hidden = !(s.personal > 0 && s.file); $('#piiBadge').textContent = `含個資 ${s.personal || 0} 處`;
  const rv = s.review, rb = $('#reviewBadge'), must = rv ? (rv.issues || []).filter(x => x.level === 'must').length : 0;
  rb.hidden = !rv || !s.file; rb.className = 'review-badge ' + (rv && rv.ok ? 'ok' : 'bad');
  if (rv) { rb.textContent = rv.ok ? '驗收合格' : `驗收：${must} 項未解決`; rb.title = rv.ok ? `版面與內容已檢查 ${rv.pages} 頁，沒有必修問題` : (rv.issues || []).filter(x => x.level === 'must').map(x => `${x.where || '第 ' + x.page + ' 頁'}：${x.problem}`).join('\n'); }
  showSlides(s.pages.length);
  if (curKind !== s.kind) { curKind = s.kind; drawMsgSamples(); }
  $('#thumbs').classList.toggle('portrait', s.kind === 'docx');
  if (s.pages.length) $('#thumbs').innerHTML = s.pages.map((x, i) => {
    const src = withTicket(`/api/jobs/${cur}/page/${x.name}?v=${x.v}`);
    return `<button type="button" class="thumb" data-src="${src}"><img loading="lazy" src="${src}" alt="第 ${i + 1} 頁"><span>${i + 1}</span></button>`; }).join('');
  return s;
}
function listen() {
  if (es) es.close();
  es = new EventSource(withTicket(`/api/jobs/${cur}/events?start=${seen}`));
  es.onmessage = e => { seen++; const ev = JSON.parse(e.data); addEvent(ev); if (ev.kind === 'done' && document.hidden && !document.title.startsWith(NOTE_MARK)) document.title = NOTE_MARK + document.title; if (ev.kind === 'done' || (ev.kind === 'tool' && ev.text.includes('圖片'))) refresh(); };
  es.addEventListener('idle', () => { es.close(); es = null; refresh(); });
  es.onerror = () => { if (es) { es.close(); es = null; } setTimeout(async () => { if (cur && (await refresh())?.status === 'running') listen(); }, 2000); };
}
async function openJob(id) {
  cur = id; seen = 0; msgSample = null; curKind = '';
  $('#plan').hidden = true; $('#work').hidden = false; $('#jobList').hidden = true;
  $('#log').innerHTML = '<p class="chat-empty">正在讀取對話…</p>'; $('#briefBtn').hidden = true; $('#verBtn').hidden = true; busy = false; pending = []; drawAtt(); toggleToc(false); $('#btnEnd').classList.remove('news'); delete $('#msg').dataset.optFill; $('#thumbs').innerHTML = ''; showSlides(0);
  history.replaceState(null, '', '?job=' + id);
  try { await refresh(); } catch (e) { alert(e.message); showPlan(); return; }
  listen();
}
const fitMsg = () => { const t = $('#msg'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, innerHeight * .4) + 'px'; };   // 輸入欄隨內容長高
$('#sendForm').addEventListener('submit', async e => {
  e.preventDefault();
  if (!cur) return;
  if (busy) { api('POST', `/api/jobs/${cur}/stop`).catch(err => alert(err.message)); return; }     // 工作中：這顆鈕是「停止」
  const text = $('#msg').value.trim(); if (!text && !pending.length && !msgSample) return;
  let body = { text, tags: callerTags(), sample: msgSample ? msgSample.id : '' };
  if (pending.length) { body = new FormData(); body.append('text', text); body.append('tags', callerTags()); pending.forEach(f => body.append('files', f, f.name)); if (msgSample) body.append('sample', msgSample.id); }
  $('#sendBtn').disabled = true;
  try { await api('POST', `/api/jobs/${cur}/message`, body); $('#msg').value = ''; pending = []; msgSample = null; drawAtt(); fitMsg(); await refresh(); listen(); }
  catch (err) { alert(err.message); }
  $('#sendBtn').disabled = false;
});
// ── 對話中改用樣本：按「樣本」挑一個，它會像附件一樣掛在輸入框上，送出時一起帶給代理 ──
let msgSample = null, curKind = '';
function drawMsgSamples() {
  const list = SAMPLES.filter(x => x.kind === curKind);
  $('#msgSampleWrap').hidden = !list.length;
  if (msgSample && !list.some(x => x.id === msgSample.id)) msgSample = null;
  $('#msgSamples').innerHTML = '<p class="hint">挑一個樣本，送出後代理會把版面改成照它做（內容不變）</p><div class="samples">' + list.map(x =>
    `<button type="button" class="sample" data-sid="${x.id}" aria-selected="${!!msgSample && msgSample.id === x.id}" title="${esc(x.name)}${x.note ? '：' + esc(x.note) : ''}">`
    + (x.thumb ? `<img loading="lazy" src="${withTicket('/api/samples/' + x.id + '/thumb')}" alt="">` : `<span class="noimg">${esc(x.kind.toUpperCase())}</span>`) + `<b>${esc(x.name)}</b></button>`).join('') + '</div>';
}
$('#msgSampleBtn').addEventListener('click', e => { e.stopPropagation(); drawMsgSamples(); $('#msgSamples').hidden = !$('#msgSamples').hidden; });
$('#msgSamples').addEventListener('click', e => {
  e.stopPropagation();
  const b = e.target.closest('.sample'); if (!b) return;
  msgSample = msgSample && msgSample.id === b.dataset.sid ? null : SAMPLES.find(x => x.id === b.dataset.sid) || null;
  $('#msgSamples').hidden = true; drawAtt(); $('#msg').focus();
});
document.addEventListener('click', () => { $('#msgSamples').hidden = true; });
// ── 附件：按「附加」選檔、直接貼上（截圖、複製的圖片或檔案）、或把檔案拖進對話區 ──
const ATT_EXT = ['txt', 'md', 'docx', 'pdf', 'pptx', 'xlsx', 'csv', 'json', 'png', 'jpg', 'jpeg', 'm4a', 'mp3', 'wav', 'aac', 'ogg', 'flac', 'wma', 'amr', 'mp4', 'mov', 'webm', 'mkv'];
let pending = [];
function drawAtt() {
  const box = $('#attList'); box.hidden = !pending.length && !msgSample;
  box.querySelectorAll('img').forEach(i => URL.revokeObjectURL(i.src));
  box.innerHTML = pending.map((f, i) => `<span class="att" title="${esc(f.name)}">${f.type.startsWith('image/') ? `<img src="${URL.createObjectURL(f)}" alt="">` : `<i class="fi">${esc(f.name.split('.').pop().toUpperCase().slice(0, 4))}</i>`}<span>${esc(f.name)}</span><button type="button" data-i="${i}" aria-label="移除 ${esc(f.name)}">×</button></span>`).join('')
    + (msgSample ? `<span class="att" title="送出後，版面會改成照這個樣本做">${msgSample.thumb ? `<img src="${withTicket('/api/samples/' + msgSample.id + '/thumb')}" alt="">` : '<i class="fi">樣本</i>'}<span>樣本：${esc(msgSample.name)}</span><button type="button" data-i="sample" aria-label="不用這個樣本">×</button></span>` : '');
}
function addFiles(list, pasted) {
  const bad = [];
  [...list].forEach(f => {
    let name = f.name || '';
    // 貼上的截圖通常叫 image.png：改成「貼圖-時分秒」，才分得出是哪一張
    if (pasted && f.type.startsWith('image/') && /^image\.\w+$/i.test(name || 'image.png')) name = `貼圖-${new Date().toTimeString().slice(0, 8).replace(/:/g, '')}${pending.length ? '-' + (pending.length + 1) : ''}.${(f.type.split('/')[1] || 'png').replace('jpeg', 'jpg')}`;
    const ext = name.split('.').pop().toLowerCase();
    if (!ATT_EXT.includes(ext)) { bad.push(name || '（未命名）'); return; }
    if (pending.length >= 10) { bad.push(name + '（一次最多 10 個）'); return; }
    pending.push(name === f.name ? f : new File([f], name, { type: f.type }));
  });
  drawAtt();
  if (bad.length) alert('這些檔案不能附加：\n' + bad.join('\n') + '\n\n可以附加：' + ATT_EXT.join('、'));
}
$('#msgFiles').addEventListener('change', e => { addFiles(e.target.files); e.target.value = ''; });
$('#attList').addEventListener('click', e => { const i = e.target.dataset.i; if (i === 'sample') { msgSample = null; drawAtt(); } else if (i !== undefined) { pending.splice(+i, 1); drawAtt(); } });
$('#msg').addEventListener('paste', e => { const f = e.clipboardData && e.clipboardData.files; if (f && f.length) { e.preventDefault(); addFiles(f, true); } });   // 貼的是文字就照常貼
const chatBox = document.querySelector('.chat');
['dragenter', 'dragover'].forEach(t => chatBox.addEventListener(t, e => { if ([...(e.dataTransfer?.types || [])].includes('Files')) { e.preventDefault(); $('#sendForm').classList.add('drag'); } }));
['dragleave', 'drop'].forEach(t => chatBox.addEventListener(t, e => { if (t === 'drop' || !chatBox.contains(e.relatedTarget)) $('#sendForm').classList.remove('drag'); }));
chatBox.addEventListener('drop', e => { if (e.dataTransfer?.files?.length) { e.preventDefault(); addFiles(e.dataTransfer.files); $('#msg').focus(); } });
$('#msg').addEventListener('input', fitMsg);
// Enter 送出、Shift+Enter 換行；選字中（注音／倉頡的 Enter）不送出；代理工作中按 Enter 不會誤觸停止
$('#msg').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); if (!busy) $('#sendForm').requestSubmit(); } });
$('#thumbs').addEventListener('click', e => { const b = e.target.closest('.thumb'); if (b) { $('#viewer img').src = b.dataset.src; $('#viewer').hidden = false; } });
$('#viewer').addEventListener('click', () => { $('#viewer').hidden = true; });
document.addEventListener('keydown', e => { if (e.key === 'Escape') { $('#viewer').hidden = true; $('#jobList').hidden = true; if (!$('#chatToc').hidden) toggleToc(false); } });

// ── 我的簡報 ──
$('#listBtn').addEventListener('click', async () => {
  const box = $('#jobList');
  if (!box.hidden) { box.hidden = true; return; }
  const { items } = await api('GET', '/api/jobs');
  box.innerHTML = items.length ? items.map(j => `<div class="job" data-id="${j.id}"><button type="button" class="open"><span class="t">${esc(j.title)}</span><span class="k">${esc((j.kind || 'pptx').toUpperCase())}</span><span class="m">${new Date(j.updated * 1000).toLocaleString()}${j.status === 'running' ? '・製作中' : ''}</span></button><button type="button" class="del">刪除</button></div>`).join('')
    : '<p class="hint" style="padding:10px">還沒有文件。</p>';
  box.hidden = false;
});
$('#jobList').addEventListener('click', async e => {
  const row = e.target.closest('.job'); if (!row) return;
  if (e.target.closest('.del')) {
    if (!confirm('確定刪除這份文件與它的所有檔案？')) return;
    try { await api('DELETE', '/api/jobs/' + row.dataset.id); row.remove(); if (cur === row.dataset.id) showPlan(); } catch (err) { alert(err.message); }
  } else openJob(row.dataset.id);
});

// ── 身分（TOKEN_AUTH.md）：把網址上的 token / user / src 交給後端換身分，之後靠 cookie ──
async function initAuth() {
  const qs = new URLSearchParams(location.search), pass = new URLSearchParams();
  ['token', 'user', 'src'].forEach(k => { if (qs.get(k)) pass.set(k, qs.get(k)); });
  // LiteLLM 標籤（LITELLM_TAGS.md 的「前綴:值」，逗號分隔）：入口系統開頁面時帶 ?tags=flow:xxx,env:prod，之後每次送出都帶上
  if (qs.get('tags')) sessionStorage.setItem('deck_tags', qs.get('tags'));
  let me = null;
  try { me = await api('GET', '/api/me' + (pass.size ? '?' + pass : '')); } catch (e) { console.warn('身分查詢失敗', e); }
  if (me && me.ticket) { ticket = me.ticket; sessionStorage.setItem('deck_ticket', ticket); }
  else if (me && !me.current_user) { ticket = ''; sessionStorage.removeItem('deck_ticket'); }
  if (qs.get('token')) {
    const ok = me && me.verified;
    console.groupCollapsed('%c🔑 Token 驗證' + (ok ? '成功' : '失敗'), `color:#fff;padding:2px 6px;border-radius:3px;background:${ok ? '#1a7f37' : '#cf222e'}`);
    if (ok) { console.log('account: ', me.current_user); console.log('完整資料:', me.data); window.TOKEN_INFO = { data: me.data }; }
    else console.log('current_user:', me ? me.current_user : '-');
    console.groupEnd();
    qs.delete('token'); history.replaceState(null, '', location.pathname + (qs.size ? '?' + qs : ''));   // token 不留在網址列
  }
  if (me && me.current_user && me.current_user !== '-') $('#who').textContent = (me.username || me.current_user) + (me.verified ? '' : '（未驗證）');
  window.ME = me; adminInit(me);
  if (me && me.verified && me.current_user) { acctMark = `[${me.current_user}] `; setTitle(''); }      // 分頁上看得出是哪個帳號
  document.querySelectorAll('.adminLogin').forEach(b => { b.hidden = !(me && me.admin_login); });
  if (!me || !me.ok) {
    if (me && me.disabled) { $('#pendingNote').hidden = false; $('#pendingAcct').textContent = me.account; }
    else $('#authNote').hidden = false;
    $('#startBtn').disabled = true; $('#listBtn').disabled = true;
    return false;
  }
  return true;
}
api('GET', '/api/meta').then(m => {
  if (m.build && m.build.tag) { $('#ver').textContent = m.build.tag; $('#ver').title = `${m.build.sha || ''} ${m.build.time || ''}`.trim(); }
  const md = m.llm.modes;
  if (!m.llm.configured) { $('#cfgNote').hidden = false; return; }
  // 每個模型一顆按鈕；id 是「組別:模型名」
  OPTS.mode = [...md.local.map(x => ['local:' + x, '地端 ' + x, '']), ...md.cloud.map(x => ['cloud:' + x, '雲端 ' + x, ''])];
  if (!md.switch || !OPTS.mode.some(o => o[0] === sel.mode)) sel.mode = md.default + ':' + md.default_model;
  $('#modeField').hidden = !md.switch;
  const note = () => { const [g, ...rest] = sel.mode.split(':'), name = rest.join(':'); $('#modelNote').textContent = g === 'cloud'
    ? `內容會經公司 LiteLLM 閘道送到雲端模型（${name}）處理，資料會離開內網。`
    : `內容由地端模型（${name}）處理，不離開內網。`; };
  note(); renderChips(); document.addEventListener('click', e => { if (e.target.closest('[data-group="mode"]')) note(); });
}).catch(() => {});

renderChips(); compose();
initAuth().then(ok => { const q = new URLSearchParams(location.search).get('job'); if (ok) loadSamples(); if (ok && q) openJob(q); });
