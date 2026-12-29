"""The phone pages: plain HTML and a little JavaScript over the JSON API (API.md). No build step, no CDN."""

CSS = """
:root { --bg:#f6f6f4; --card:#fff; --fg:#1d1d1b; --muted:#6b6b66; --line:#d6d6cf; --accent:#2f6f4f; --accent-fg:#fff;
        --bad:#a33; --warn:#9a6a00; --warn-bg:#fff4d6; --bad-bg:#fde8e8; --ok-bg:#e6f2ea; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#161615; --card:#1f1f1d; --fg:#ececea; --muted:#9a9a94; --line:#3a3a37; --accent:#6fbf8f; --accent-fg:#0d1f15;
          --bad:#e77; --warn:#e8b84a; --warn-bg:#3a2f12; --bad-bg:#3a1d1d; --ok-bg:#183024; }
}
* { box-sizing: border-box; }
body { background:var(--bg); color:var(--fg); font:16px/1.45 system-ui, sans-serif; margin:0; }
header { position:sticky; top:0; background:var(--bg); border-bottom:1px solid var(--line); padding:10px 16px; z-index:2;
         display:flex; gap:14px; overflow-x:auto; white-space:nowrap; }
header a { color:var(--muted); text-decoration:none; font-weight:600; }
header a.on { color:var(--fg); }
main { max-width:960px; margin:0 auto; padding:16px; }
h1 { font-size:1.35rem; margin:0 0 12px; }
h2 { font-size:1.05rem; margin:22px 0 8px; }
p.muted, .muted { color:var(--muted); }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px; margin-bottom:10px; }
a.card { display:block; color:inherit; text-decoration:none; }
.row { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.grow { flex:1 1 auto; min-width:0; }
button, .btn { font:inherit; font-weight:600; padding:10px 14px; border-radius:8px; border:1px solid var(--line);
               background:var(--card); color:var(--fg); cursor:pointer; text-decoration:none; display:inline-block; }
button.primary, .btn.primary { background:var(--accent); color:var(--accent-fg); border-color:var(--accent); }
button.danger { color:var(--bad); }
button:disabled { opacity:.5; }
input, select, textarea { font:inherit; padding:8px 10px; border:1px solid var(--line); border-radius:8px; background:var(--card);
                          color:var(--fg); width:100%; }
label { display:block; font-size:.85rem; color:var(--muted); margin:8px 0 3px; }
h2.suspect { color:var(--warn); }
.suspect input, input.suspect { border-color:var(--warn); background:var(--warn-bg); }
.tag { display:inline-block; font-size:.78rem; font-weight:600; padding:1px 8px; border-radius:99px; border:1px solid var(--line); }
.tag.review { background:var(--warn-bg); border-color:var(--warn); }
.tag.retake, .tag.failed { background:var(--bad-bg); border-color:var(--bad); }
.tag.auto, .tag.approved { background:var(--ok-bg); border-color:var(--accent); }
.grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(150px, 1fr)); gap:10px; }
.grid img { width:100%; aspect-ratio:1; object-fit:cover; border-radius:8px; background:var(--line); display:block; }
.split { display:grid; grid-template-columns:1fr; gap:16px; }
@media (min-width:760px) { .split { grid-template-columns:minmax(0, 5fr) minmax(0, 6fr); } .photos { position:sticky; top:60px; align-self:start; max-height:calc(100vh - 80px); overflow:auto; } }
.photos img { width:100%; border-radius:8px; margin-bottom:8px; display:block; }
table { width:100%; border-collapse:collapse; }
td, th { padding:4px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }
td.num, th.num { text-align:right; }
.items input { padding:6px; }
.checks li.bad { color:var(--bad); }
.msg { margin:10px 0; min-height:1.4em; }
.msg.bad { color:var(--bad); }
.thumbs { display:flex; gap:8px; overflow-x:auto; margin:12px 0; }
.thumbs img { height:120px; border-radius:6px; }
.big { width:100%; padding:22px; font-size:1.15rem; }
.counts { display:grid; grid-template-columns:repeat(auto-fill, minmax(140px, 1fr)); gap:10px; }
.counts a { display:block; text-decoration:none; color:inherit; }
.counts b { display:block; font-size:1.6rem; }
"""

NAV = [("", "Home"), ("capture", "Capture"), ("review", "Review"), ("items", "Items"), ("products", "Products"),
       ("shopping", "Shopping"), ("reconcile", "Reconcile"), ("picker", "Google Photos"), ("notes", "Notes")]

COMMON_JS = r"""
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money = c => c == null ? '' : (c < 0 ? '-' : '') + '$' + (Math.abs(c) / 100).toFixed(2);
const toCents = s => { s = String(s ?? '').replace(/[$,\s]/g, ''); if (s === '') return null;
  const n = Number(s); return isNaN(n) ? NaN : Math.round(n * 100); };
async function api(path, opts = {}) {
  if (opts.json !== undefined) { opts.body = JSON.stringify(opts.json); opts.headers = {'Content-Type': 'application/json'}; opts.method = opts.method || 'POST'; }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}
// A button that is working: disabled, saying what it does, and the other buttons beside it disabled too, so a
// slow answer never looks like nothing happened. Returns a function that puts them back.
function busy(sel, text) {
  const b = $(sel); if (!b) return () => {};
  const row = [...b.parentElement.querySelectorAll('button')], label = b.textContent;
  row.forEach(x => x.disabled = true); b.textContent = text;
  return () => { row.forEach(x => x.disabled = false); b.textContent = label; };
}
// A stored photo with Turn under it: the turn is saved with the photo (the photo itself never changes), and the
// page and the next reading show it upright. The ?t= in the address makes the browser fetch the turned copy.
function turnablePhoto(img, width) {
  return `<div><a href="${img.url}" target="_blank"><img src="${img.url}?w=${width || 1200}&t=${img.turn || 0}" alt="" decoding="async"></a>
    <div class="row" style="margin:-4px 0 10px"><span class="grow"></span><button class="turn" data-img="${img.id}" data-t="${img.turn || 0}"
    title="Turn so it is upright; Read again to have it read upright">Turn ↻</button></div></div>`;
}
function bindTurns(after) {
  document.querySelectorAll('.turn[data-img]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    try { await api('/api/images/' + b.dataset.img, {json: {turn: (Number(b.dataset.t) + 90) % 360}}); await after();
      say('Turned. Read again to have it read upright.'); }
    catch (e) { b.disabled = false; say(e.message, true); }
  });
}
function say(text, bad) { const m = $('#msg'); if (m) { m.textContent = text; m.className = 'msg' + (bad ? ' bad' : ''); } }
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
// Load times as the phone sees them (network included), sent to the service for its log and /stats.
(() => {
  let sent = 0, pageSent = false;
  function report() {
    if (!navigator.sendBeacon || location.pathname === '/stats') return;
    const all = performance.getEntriesByType('resource'), fresh = all.slice(sent);
    sent = all.length;
    const items = fresh.filter(r => r.name.includes('/api/') && !r.name.includes('/api/timings')).map(r => {
      const u = new URL(r.name);
      return {u: u.pathname + u.search, ms: Math.round(r.duration), kb: Math.round((r.encodedBodySize || r.transferSize || 0) / 1024)};
    });
    const nav = performance.getEntriesByType('navigation')[0];
    const pageMs = !pageSent && nav && nav.loadEventEnd ? Math.round(nav.loadEventEnd) : null;
    if (!items.length && !pageMs) return;
    pageSent = pageSent || !!pageMs;
    navigator.sendBeacon('/api/timings', new Blob([JSON.stringify({page: location.pathname, page_ms: pageMs, items})],
                                                   {type: 'application/json'}));
  }
  addEventListener('load', () => setTimeout(report, 3000));
  addEventListener('pagehide', report);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') report(); });
})();
"""

BODIES = {}

BODIES[""] = ("Photo OCR", """
<h1>Photo OCR</h1>
<div class="counts" id="counts"></div>
<p class="muted">Photos of receipts and products land in Immich; the service reads them with the local models. Readings that need a look are under Review.</p>
<p class="muted"><a href="/stats">Reading errors and load times</a></p>
<script>
api('/api/summary').then(c => {
  const tiles = [['Pending', c.pending, '/review'], ['To review', c.review, '/review'], ['Retake', c.retake, '/review'],
    ['Products to check', c.products_review, '/review?products'], ['Unmatched items', c.unmatched_items, '/items'],
    ['Products', c.products, '/products'], ['Due to buy', c.due, '/shopping'],
    ['Receipts without bank match', c.unreconciled_receipts, '/reconcile'], ['Charges without receipt', c.unreconciled_bank, '/reconcile']];
  $('#counts').innerHTML = tiles.map(([t, n, u]) => `<a class="card" href="${u}"><b>${n}</b>${t}</a>`).join('');
}).catch(e => $('#counts').textContent = e.message);
</script>""")

BODIES["capture"] = ("Capture", """
<h1>Capture</h1>
<div class="row" style="margin-bottom:12px">
  <label style="margin:0"><input type="radio" name="kind" value="receipt" checked style="width:auto"> Receipt</label>
  <label style="margin:0"><input type="radio" name="kind" value="product" style="width:auto"> Product</label>
</div>
<input id="cam" type="file" accept="image/*" capture="environment" hidden>
<input id="pick" type="file" accept="image/*" multiple hidden>
<button class="big primary" id="shoot">Take photo</button>
<div class="thumbs" id="thumbs"></div>
<div class="row">
  <button id="more" disabled>Add another photo</button>
  <button id="choose">Choose from phone</button>
  <span class="grow"></span>
  <button id="done" class="primary" disabled>Done</button>
</div>
<label for="note">Note (optional)</label><input id="note">
<div id="msg" class="msg"></div>
<p class="muted">A long receipt: photograph it top to bottom with some overlap, tapping <b>Add another photo</b> between shots.
All photos until <b>Done</b> are one receipt.</p>
<script>
let shots = [];
const kind = () => document.querySelector('input[name=kind]:checked').value;
function draw() {
  $('#thumbs').innerHTML = shots.map((f, i) => `<img src="${URL.createObjectURL(f)}" alt="photo ${i + 1}">`).join('');
  $('#done').disabled = !shots.length; $('#more').disabled = !shots.length;
  $('#shoot').style.display = shots.length ? 'none' : '';
}
$('#shoot').onclick = $('#more').onclick = () => $('#cam').click();
$('#choose').onclick = () => $('#pick').click();
$('#cam').onchange = $('#pick').onchange = e => { shots.push(...e.target.files); e.target.value = ''; draw(); };
$('#done').onclick = async () => {
  const fd = new FormData(); shots.forEach((f, i) => fd.append('photo', f, f.name || `photo${i + 1}.jpg`));
  if ($('#note').value) fd.append('note', $('#note').value);
  $('#done').disabled = true; say('Uploading ' + shots.length + ' photo(s)…');
  try {
    const r = await api(kind() === 'receipt' ? '/api/receipts' : '/api/products', {method: 'POST', body: fd});
    say(kind() === 'receipt' ? `Receipt ${r.id} saved; it is being read now.` : `Product ${r.id} saved; it is being read now.`);
    shots = []; $('#note').value = ''; draw();
  } catch (e) { say(e.message, true); $('#done').disabled = false; }
};
</script>""")

BODIES["review"] = ("Review", """
<h1>Review</h1>
<div class="row"><select id="filter" style="width:auto">
  <option value="status=parsed">Receipts that need a look</option><option value="products">Products to check</option>
  <option value="status=pending">Receipts pending</option><option value="status=failed">Receipts failed</option>
  <option value="status=approved">Receipts approved</option><option value="">All receipts</option>
  <option value="duplicates">Possible duplicates</option>
</select></div>
<div id="list" style="margin-top:12px"></div>
<script>
if (location.search === '?products') $('#filter').value = 'products';
async function load() {
  if ($('#filter').value === 'products') {
    const r = await api('/api/products?status=review');
    $('#list').innerHTML = r.products.map(p => `<a class="card" href="${p.url}"><div class="row">
      <span class="grow"><b>${esc(p.name || 'Product ' + p.id)}</b> · ${esc([p.brand, p.size].filter(Boolean).join(' · '))}<br>
      <span class="muted">${p.suspect.length ? 'check ' + p.suspect.join(', ') : ''}</span></span>
      <span class="tag ${p.bucket}">${p.bucket === 'retake' ? 'retake photo' : p.bucket}</span></div></a>`).join('')
      || '<p class="muted">No products to check.</p>';
    return;
  }
  if ($('#filter').value === 'duplicates') {
    const d = await api('/api/receipts/duplicates');
    $('#list').innerHTML = d.groups.map(g => `<div class="card"><b>${esc(g[0].merchant || '')} · ${esc(g[0].purchase_date || '')}
      · ${money(g[0].total)}</b>: ${g.length} receipts, the same store, date and total<br>`
      + g.map(x => `<a href="/review/${x.id}">#${x.id}</a> <span class="muted">${esc(x.status)}${x.created_at ? ', added '
        + esc(x.created_at.slice(0, 10)) : ''}</span>`).join(' · ') + '</div>').join('')
      || '<p class="muted">No receipts share a store, date and total.</p>';
    return;
  }
  const r = await api('/api/receipts?limit=100&' + $('#filter').value);
  $('#list').innerHTML = r.receipts.map(x => `<a class="card" href="/review/${x.id}"><div class="row">
    <span class="grow"><b>${esc(x.merchant || 'Receipt ' + x.id)}</b> · ${esc(x.purchase_date || '')}<br>
    <span class="muted">${x.photos} photo(s), ${x.items} items${x.suspect.length ? ' · check ' + x.suspect.join(', ') : ''}</span></span>
    <span>${money(x.total)}</span> <span class="tag ${x.bucket || x.status}">${x.bucket === 'retake' ? 'retake photo' : (x.bucket || x.status)}</span></div></a>`).join('')
    || '<p class="muted">Nothing here.</p>';
}
$('#filter').onchange = load; load().catch(e => $('#list').textContent = e.message);
</script>""")

BODIES["review/"] = ("Receipt", """
<div class="split">
  <div class="photos" id="photos"></div>
  <div>
    <div class="row"><h1 class="grow" id="title">Receipt</h1><span id="bucket"></span></div>
    <div id="msg" class="msg"></div>
    <div id="form"></div>
  </div>
</div>
<script>
const id = Number(location.pathname.split('/').pop());
let r;
const FIELDS = [['merchant', 'Store'], ['purchase_date', 'Date (YYYY-MM-DD)'], ['total', 'Total'], ['tax', 'Tax'], ['location', 'Location']];
async function load() {
  r = await api('/api/receipts/' + id);
  $('#title').textContent = r.merchant || 'Receipt ' + id;
  $('#bucket').innerHTML = `<span class="tag ${r.bucket || r.status}">${r.status === 'approved' ? 'approved' : (r.bucket || r.status)}</span>`;
  $('#photos').innerHTML = r.images.map(i => turnablePhoto(i)).join('');
  bindTurns(load);
  const sus = new Set(r.suspect);
  const val = (f, v) => (f === 'total' || f === 'tax') ? (v == null ? '' : (v / 100).toFixed(2)) : (v ?? '');
  const dis = r.disagreements || {};
  const last = r.runs[0];
  $('#form').innerHTML = (last ? `<p class="muted" id="lastread">Read ${esc(last.created_at.replace('T', ' '))} by ${esc(last.engine)}`
      + ` in ${last.seconds ?? '?'} s · prompt ${esc(last.prompt_version || 'not recorded')}</p>` : '')
    + (r.status === 'pending' ? '<p class="msg">Reading… this page updates when it is done.</p>' : '')
    + (r.error ? `<p class="msg bad">${esc(r.error)}</p>` : '')
    + (r.bucket === 'retake' ? '<p class="msg bad">The total or date couldn\\'t be read: add a new photo below, or type them in.</p>' : '')
    + duplicateAlert() + twiceAlert() + removedNote()
    + FIELDS.map(([f, l]) => `<div class="${sus.has(f) ? 'suspect' : ''}"><label for="f_${f}">${l}${dis[f] ? ' · engines read: '
      + esc(Object.entries(dis[f]).map(([e, v]) => e + ' ' + ((f === 'total' || f === 'tax') ? money(v) : v)).join(', ')) : ''}</label>
      <input id="f_${f}" value="${esc(val(f, r[f]))}" ${f === 'total' || f === 'tax' ? 'inputmode="decimal"' : ''}>${f === 'purchase_date' ? dateChoices() : ''}</div>`).join('')
    + `<h2 class="${sus.has('items') ? 'suspect' : ''}">Items</h2>
      <table class="items"><thead><tr><th>Text</th><th class="num">Qty</th><th class="num">Price</th><th></th></tr></thead>
      <tbody id="items"></tbody></table>
      <div class="row" style="margin-top:6px"><button id="addrow">Add item</button><span class="grow muted" id="sum"></span></div>
      <h2>Checks</h2><ul class="checks">${(r.checks || []).map(c => `<li id="chk_${esc(c.name)}" data-was="${c.ok ? 'ok' : 'bad'}" class="${c.ok ? '' : 'bad'}">${c.ok ? '✓' : '✗'} ${esc(c.name)}: ${esc(c.detail)}</li>`).join('')}</ul>${sumFix()}
      <div class="row" style="margin-top:14px"><button class="primary" id="approve">Approve</button><button id="save">Save</button>
        <button id="reparse">Read again</button></div>
      <h2>More</h2>
      <div class="row"><input type="file" id="more" accept="image/*" capture="environment" hidden><button id="addphoto">Add a photo (retake)</button>
        <input id="into" placeholder="receipt #" inputmode="numeric" style="width:110px"><button id="merge">Merge into</button>
        <button class="danger" id="del">Delete</button></div>
      <h2>Readings</h2>
      <div id="runs"><button id="showruns">Show every reading, with the prompt sent and the model's reply</button></div>
      <h2>Ask the model</h2>
      <p class="muted">Sends this receipt's photos and your question to the vision model and shows its answer. Nothing is saved.</p>
      <textarea id="q" rows="2" placeholder="Ask about the photo"></textarea>
      <div class="row" style="margin-top:6px">
        <button class="qp" data-q="What date is printed on this receipt? Write it exactly as it is printed.">Date as printed</button>
        <button class="qp" data-q="Look at the date printed on this receipt. Which number is the month, which is the day, and which is the year? Explain how you can tell.">Month, day, year</button>
        <button class="primary" id="ask">Ask</button></div>
      <pre id="answer" class="card" style="white-space:pre-wrap;display:none"></pre>`;
  $('#items').innerHTML = r.items.map(rowHtml).join('');
  usedFixes = [];
  document.querySelectorAll('.sumfix').forEach(b => b.onclick = () => {
    const row = [...document.querySelectorAll('#items tr')].reverse().find(tr =>
      tr.querySelector('.t').value === b.dataset.name && toCents(tr.querySelector('.p').value) === Number(b.dataset.price));
    if (!row) return say('That line is no longer in the list.', true);
    row.remove(); sum();
    document.querySelectorAll('.sumfix, .sumadd').forEach(x => x.disabled = true);
    b.textContent = 'Removed: approve to keep it that way';
    usedFixes = [{name: b.dataset.name, price: Number(b.dataset.price)}];  // logged as found by the suggestion
  });
  if ($('#deldup')) $('#deldup').onclick = async () => {
    if (!confirm('Delete this receipt (the other copy stays)?')) return;
    try { await api('/api/receipts/' + id, {method: 'DELETE'}); location.href = '/review'; } catch (e) { say(e.message, true); }
  };
  document.querySelectorAll('.putback').forEach(b => b.onclick = async () => {
    b.disabled = true;
    try { await api(`/api/receipts/${id}/put-back`, {json: {name: b.dataset.name}}); await load();
      say(`Put back “${b.dataset.name}”; it won't be taken out at this store again.`); }
    catch (e) { b.disabled = false; say(e.message, true); }
  });
  document.querySelectorAll('.sumadd').forEach(b => b.onclick = () => {
    $('#items').insertAdjacentHTML('beforeend', rowHtml({raw_text: b.dataset.name, quantity: null, line_total: Number(b.dataset.price)}));
    bind(); sum();
    document.querySelectorAll('.sumfix, .sumadd').forEach(x => x.disabled = true);
    b.textContent = 'Added: approve to keep it that way';
    usedFixes = [{name: b.dataset.name, price: Number(b.dataset.price)}];
  });
  document.querySelectorAll('.datepick').forEach(b => b.onclick = () => { $('#f_purchase_date').value = b.dataset.d; });
  bind(); sum();
}
let usedFixes = [];
function duplicateAlert() {
  // the same store, date and total as another receipt: most likely the same receipt scanned again
  const c = (r.checks || []).find(c => c.name === 'duplicate' && c.duplicates);
  if (!c || r.status === 'approved') return '';
  return '<div class="msg bad" id="duplicate"><b>Possibly the same receipt as '
    + c.duplicates.map(n => `<a href="/review/${n}">#${n}</a>`).join(', ')
    + '</b> (same store, date and total). If it is, delete this one; if it is another purchase, approve it.'
    + '<div class="row" style="margin-top:6px"><button class="danger" id="deldup">Delete this one</button></div></div>';
}
function removedNote() {
  // lines this store prints that aren't items, taken out before the checks (learned when you removed them before)
  const gone = r.auto_removed || [];
  if (!gone.length) return '';
  return `<div class="msg" id="removed"><b>Taken out as not items at ${esc(r.merchant || 'this store')}:</b> `
    + gone.map(x => `<span style="white-space:nowrap">“${esc(x.name)}” ${money(x.price)} <button class="putback" data-name="${esc(x.name)}"
      title="It is an item after all: put it back, and stop taking it out at this store">Put back</button></span>`).join(' ')
    + '</div>';
}
function twiceAlert() {
  // the total is short by exactly the price of a line read: most often the same item bought twice, read once
  const c = (r.checks || []).find(c => c.fix && c.fix.add);
  if (!c || r.status === 'approved') return '';
  return '<div class="msg bad" id="twice"><b>A line may be missing:</b> the total is short by exactly the price of '
    + c.fix.add.map(x => `“${esc(x.name)}” (${money(x.price)})`).join(' or ')
    + '. If the photo shows it printed twice, add it again:<div class="row" style="margin-top:6px">'
    + c.fix.add.map(x => `<button class="sumadd" data-name="${esc(x.name)}" data-price="${x.price}">Add another “${esc(x.name)}”</button>`).join('')
    + '</div></div>';
}
function sumFix() {
  // the sum check found one line whose removal makes items + tax equal the total: offer to remove it
  const c = (r.checks || []).find(c => c.fix);
  if (!c) return '';
  return '<div id="sumfixes">' + (c.fix.remove ? '<p class="muted">Without one of these lines, items + tax = total:</p><div class="row">'
    + c.fix.remove.map(x => `<button class="sumfix" data-name="${esc(x.name)}" data-price="${x.price}">Remove “${esc(x.name)}” (${money(x.price)})</button>`).join('')
    + '</div>' : '')
    + (c.fix.add ? '<p class="muted">Short by the price of a line read once; if it is printed twice:</p><div class="row">'
    + c.fix.add.map(x => `<button class="sumadd" data-name="${esc(x.name)}" data-price="${x.price}">Add another “${esc(x.name)}” (${money(x.price)})</button>`).join('')
    + '</div>' : '') + '</div>';
}
function dateChoices() {
  // a date that reads two ways (11/04/26): one button per reading; approving teaches the store its order
  const c = (r.checks || []).find(c => c.choices);
  if (!c) return '';
  return '<div class="row" style="margin-top:4px">' + c.choices.map(x =>
    `<button class="datepick" data-d="${esc(x.date)}">${esc(x.date)} (${esc(x.label)})</button>`).join('') + '</div>';
}
function rowHtml(i) {
  const m = i.product_name ? `<br><span class="muted">→ ${esc(i.product_name)}</span>` : (i.match === 'skip' ? '<br><span class="muted">not a product</span>' : '');
  return `<tr><td><input class="t" value="${esc(i.raw_text)}">${m}</td><td class="num"><input class="q" value="${i.quantity ?? ''}" inputmode="decimal" style="width:60px"></td>
    <td class="num"><input class="p" value="${i.line_total == null ? '' : (i.line_total / 100).toFixed(2)}" inputmode="decimal" style="width:90px"></td>
    <td><button class="x" title="Remove">✕</button></td></tr>`;
}
function items() {
  return [...document.querySelectorAll('#items tr')].map(tr => ({raw_text: tr.querySelector('.t').value,
    quantity: tr.querySelector('.q').value === '' ? null : Number(tr.querySelector('.q').value), line_total: toCents(tr.querySelector('.p').value)}))
    .filter(i => i.raw_text.trim() || i.line_total != null);
}
function sum() {
  const its = items(), t = toCents($('#f_total').value), x = toCents($('#f_tax').value) || 0;
  const s = its.reduce((a, i) => a + (i.line_total || 0), 0) + x;
  $('#sum').textContent = `items + tax = ${money(s)}` + (t != null && !isNaN(t) ? (Math.abs(s - t) <= 2 ? ' ✓ matches the total' : ` · total ${money(t)}, off by ${money(s - t)}`) : '');
  // the sum check, as the receipt stands now (the list above it is from the reading until Save)
  const chk = $('#chk_sum');
  if (chk && t != null && !isNaN(t) && its.length) {
    const ok = Math.abs(s - t) <= 2;
    chk.className = ok ? '' : 'bad';
    chk.textContent = `${ok ? '✓' : '✗'} sum: items + tax = ${money(s)}, total = ${money(t)}`
      + (ok !== (chk.dataset.was === 'ok') ? ' (not saved yet)' : '');
  }
}
function bind() {
  document.querySelectorAll('#items .x').forEach(b => b.onclick = () => { b.closest('tr').remove(); sum(); });
  document.querySelectorAll('input').forEach(i => i.oninput = sum);
  $('#addrow').onclick = () => { $('#items').insertAdjacentHTML('beforeend', rowHtml({raw_text: '', quantity: null, line_total: null})); bind(); };
  $('#save').onclick = () => send(false);
  $('#approve').onclick = () => send(true);
  $('#reparse').onclick = async () => {
    const before = r.runs.length ? r.runs[0].id : 0;
    await api(`/api/receipts/${id}/reparse`, {json: {}});
    say('Reading again… this page updates when the new reading is in.');
    for (let i = 0; i < 120; i++) {  // up to 6 minutes: the model may have to be loaded first
      await new Promise(ok => setTimeout(ok, 3000));
      const now = await api('/api/receipts/' + id);
      if (now.status !== 'pending' && (now.runs.length && now.runs[0].id !== before || now.error)) {
        await load();
        return say(`Read again: date ${now.purchase_date || 'not read'}, total ${money(now.total)}.`);
      }
    }
    say('Still reading after 6 minutes: reload later.', true);
  };
  $('#showruns').onclick = async () => {
    const runs = (await api(`/api/receipts/${id}/runs`)).runs;
    $('#runs').innerHTML = runs.map(x => `<details class="card"><summary>${esc(x.at.replace('T', ' '))} · ${esc(x.engine)} ·
      ${x.seconds ?? '?'} s · prompt ${esc(x.prompt_version || 'not recorded')} · date printed
      “${esc(x.date_printed ?? '?')}” → ${esc(x.date ?? '?')}${x.error ? ' · ' + esc(x.error) : ''}</summary>
      <h2>Prompt</h2><pre style="white-space:pre-wrap">${esc(x.prompt || 'not recorded (read before prompts were kept)')}</pre>
      <h2>Reply</h2><pre style="white-space:pre-wrap">${esc(x.raw || '')}</pre></details>`).join('') || '<p class="muted">No readings yet.</p>';
  };
  document.querySelectorAll('.qp').forEach(b => b.onclick = () => { $('#q').value = b.dataset.q; });
  $('#ask').onclick = async () => {
    const question = $('#q').value.trim();
    if (!question) return say('Type a question, or tap one of the ready-made ones.', true);
    $('#ask').disabled = true; say('Asking… the model may have to be loaded first.');
    try {
      const a = await api(`/api/receipts/${id}/ask`, {json: {question}});
      $('#answer').style.display = ''; $('#answer').textContent = `${a.answer}\n\n(${a.engine}, ${a.seconds} s)`;
      say('');
    } catch (e) { say(e.message, true); }
    $('#ask').disabled = false;
  };
  $('#addphoto').onclick = () => $('#more').click();
  $('#more').onchange = async e => { const fd = new FormData(); fd.append('photo', e.target.files[0]);
    try { await api(`/api/receipts/${id}/photos`, {method: 'POST', body: fd}); say('Photo added; reading again… reload in a minute.'); } catch (x) { say(x.message, true); } };
  $('#merge').onclick = async () => { const into = Number($('#into').value); if (!into) return say('Type the receipt number to merge into.', true);
    try { await api(`/api/receipts/${id}/merge`, {json: {into}}); location.href = '/review/' + into; } catch (x) { say(x.message, true); } };
  $('#del').onclick = async () => { if (!confirm('Delete this receipt? The photos stay in Immich.')) return;
    await api('/api/receipts/' + id, {method: 'DELETE'}); location.href = '/review'; };
}
async function send(approve) {
  const body = {items: items(), approve, used_fixes: usedFixes};
  for (const [f] of FIELDS) { const v = $('#f_' + f).value.trim(); body[f] = (f === 'total' || f === 'tax') ? toCents(v) : (v || null); }
  if (Number.isNaN(body.total) || Number.isNaN(body.tax) || body.items.some(i => Number.isNaN(i.line_total))) return say('A price isn\\'t a number.', true);
  const done = busy(approve ? '#approve' : '#save', approve ? 'Approving…' : 'Saving…');
  try {
    await api('/api/receipts/' + id, {json: body});
    if (approve) { const next = (await api('/api/receipts?status=parsed&limit=1')).receipts[0];
      if (next) location.href = '/review/' + next.id; else location.href = '/review'; }
    else { await load(); say('Saved.'); }
  } catch (e) { done(); say(e.message, true); }
}
load().catch(e => say(e.message, true));
</script>""")

BODIES["items"] = ("Items", """
<h1>Unmatched items</h1>
<p class="muted">Link receipt lines to catalog products. Once linked, the same text matches by itself next time.</p>
<div id="msg" class="msg"></div>
<div id="list"></div>
<script>
let products = [], lines = [];
async function load() {
  products = (await api('/api/products')).products;
  lines = (await api('/api/budget/lines')).lines;
  const r = await api('/api/items/unmatched?limit=100');
  const opts = '<option value="">Pick a product…</option>' + products.map(p => `<option value="${p.id}">${esc([p.brand, p.name, p.size].filter(Boolean).join(' '))}</option>`).join('');
  $('#list').innerHTML = r.items.map(i => `<div class="card" data-id="${i.id}"><div class="row"><b class="grow">${esc(i.raw_text)}</b><span>${money(i.line_total)}</span></div>
    <div class="muted">${esc(i.merchant || '')} · ${esc(i.purchase_date || '')} · <a href="/review/${i.receipt_id}">receipt ${i.receipt_id}</a></div>
    <div class="row" style="margin-top:8px">
      ${i.suggestion ? `<button class="primary yes" data-p="${i.suggestion.product_id}">${esc(i.suggestion.name)} (${i.suggestion.by})</button>` : ''}
      <select class="pick grow" style="width:auto">${opts}</select>
      <button class="new">New product</button><button class="skip">Not a product</button></div>
    ${lines.length ? `<div class="row" style="margin-top:6px"><label class="muted">Budget line</label><select class="line grow" style="width:auto">
      <option value="">as the product has it</option>${lines.map(l => `<option>${esc(l)}</option>`).join('')}</select></div>` : ''}</div>`).join('')
    || '<p class="muted">Every item is matched.</p>';
  document.querySelectorAll('.card[data-id]').forEach(c => {
    const id = c.dataset.id, go = async body => { const line = c.querySelector('.line')?.value;
      if (line && !body.skip) body.budget_line = line;
      try { const res = await api(`/api/items/${id}/match`, {json: body});
      say(`Matched ${res.matched} item(s).`); load(); } catch (e) { say(e.message, true); } };
    c.querySelector('.yes')?.addEventListener('click', e => go({product_id: Number(e.target.dataset.p)}));
    c.querySelector('.pick').onchange = e => e.target.value && go({product_id: Number(e.target.value)});
    c.querySelector('.skip').onclick = () => go({skip: true});
    c.querySelector('.new').onclick = () => { const name = prompt('Product name', c.querySelector('b').textContent); if (name) go({new_product: {name}}); };
  });
}
load().catch(e => say(e.message, true));
</script>""")

BODIES["products"] = ("Products", """
<div class="row"><h1 class="grow">Products</h1><a class="btn" href="/capture">Add product photo</a></div>
<input id="q" placeholder="Search" style="margin-bottom:12px">
<div class="grid" id="grid"></div>
<script>
let t;
async function load() {
  const r = await api('/api/products?q=' + encodeURIComponent($('#q').value));
  $('#grid').innerHTML = r.products.map(p => `<a href="/products/${p.id}" style="color:inherit;text-decoration:none">
    ${p.image_url ? `<img src="${p.image_url}?w=400&t=${p.image_turn || 0}" alt="" loading="lazy" decoding="async">` : '<img alt="">'}
    <b>${esc(p.name || (p.status === 'pending' ? 'Reading…' : 'Unnamed'))}</b>${p.status === 'review' ? ' <span class="tag review">check</span>' : ''}<br><span class="muted">${esc([p.brand, p.size].filter(Boolean).join(' · '))}
    ${p.purchases ? `<br>${p.purchases}× · ${money(p.last_price)} at ${esc(p.last_store || '?')}` : ''}</span></a>`).join('') || '<p class="muted">No products yet.</p>';
}
$('#q').oninput = () => { clearTimeout(t); t = setTimeout(load, 250); };
load().catch(e => $('#grid').textContent = e.message);
</script>""")

BODIES["products/"] = ("Product", """
<div class="split"><div class="photos" id="photos"></div><div>
<div class="row"><h1 class="grow" id="title">Product</h1><span id="bucket"></span></div><div id="msg" class="msg"></div>
<div id="err"></div>
<div id="f_wrap"></div>
<div class="row" style="margin-top:10px"><button class="primary" id="approve">Approve</button><button id="save">Save</button>
<button id="reparse">Read again</button></div>
<h2>Checks</h2><ul class="checks" id="checks"></ul>
<h2>More</h2>
<div class="row"><input type="file" id="more" accept="image/*" capture="environment" multiple hidden>
<button id="addphoto" title="A photo of its tag, label or back; the product is read again with every photo">Add a photo</button>
<input id="into" placeholder="product #" inputmode="numeric" style="width:110px"><button id="merge">Merge into</button></div>
<h2>Receipt text that means this product</h2><ul id="aliases"></ul>
<h2>Purchases</h2><table><thead><tr><th>Date</th><th>Store</th><th class="num">Price</th></tr></thead><tbody id="hist"></tbody></table>
<p class="muted" id="runs"></p>
</div></div>
<script>
const id = Number(location.pathname.split('/').pop());
const FIELDS = [['name', 'Name'], ['brand', 'Brand'], ['size', 'Size'], ['upc', 'UPC / EAN (barcode number)']];
let lines = [];
const KINDS = [['packaged', 'Packaged (food, drink, household)'], ['clothing', 'Clothing or shoes'], ['other', 'Other']];
async function load() {
  const p = await api('/api/products/' + id);
  lines = (await api('/api/budget/lines')).lines;
  $('#title').textContent = p.name || 'Product ' + id;
  $('#bucket').innerHTML = p.status === 'ready' ? '<span class="tag approved">ready</span>'
    : `<span class="tag ${p.bucket || p.status}">${p.bucket === 'retake' ? 'retake photo' : (p.bucket || p.status)}</span>`;
  $('#err').innerHTML = p.error ? `<p class="msg bad">${esc(p.error)}</p>` : '';
  const sus = new Set(p.suspect), dis = p.disagreements || {};
  $('#f_wrap').innerHTML = FIELDS.map(([f, l]) => `<div class="${sus.has(f) ? 'suspect' : ''}"><label for="f_${f}">${l}${dis[f]
    ? ' · engines read: ' + esc(Object.entries(dis[f]).map(([e, v]) => e + ' ' + (v ?? '?')).join(', ')) : ''}</label>
    <input id="f_${f}" value="${esc(p[f] || '')}" ${f === 'upc' ? 'inputmode="numeric"' : ''}></div>`).join('')
    + `<div><label for="f_kind">Kind</label><select id="f_kind">${KINDS.map(([k, l]) =>
      `<option value="${k}" ${(p.kind || 'packaged') === k ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></div>`
    + (lines.length || p.budget_line ? `<div><label for="f_line">Budget line (its items count toward it when budget splits a charge)</label>
      <select id="f_line"><option value="">none (stays in the charge's category)</option>${[...new Set([...lines, ...(p.budget_line ? [p.budget_line] : [])])].map(l =>
      `<option ${l === p.budget_line ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></div>` : '');
  $('#checks').innerHTML = (p.checks || []).map(c => `<li class="${c.ok ? '' : 'bad'}">${c.ok ? '✓' : '✗'} ${esc(c.name)}: ${esc(c.detail)}</li>`).join('')
    || '<li class="muted">Named by hand, not read from a photo.</li>';
  $('#photos').innerHTML = p.images.map((i, n) => turnablePhoto(i) + (n
    ? `<div class="row" style="margin:-6px 0 12px"><button class="main" data-img="${i.id}" title="Show the product by this photo in the gallery and on the phone">Make main photo</button></div>`
    : (p.images.length > 1 ? '<p class="muted" style="margin:-6px 0 12px">Main photo: shown in the gallery and on the phone</p>' : ''))).join('');
  bindTurns(load);
  document.querySelectorAll('.main[data-img]').forEach(b => b.onclick = async () => {
    try { await api(`/api/products/${id}/main`, {json: {image_id: Number(b.dataset.img)}}); await load(); say('Main photo set.'); }
    catch (e) { say(e.message, true); } });
  $('#aliases').innerHTML = p.aliases.map(a => `<li>${esc(a)}</li>`).join('') || '<li class="muted">none yet</li>';
  $('#hist').innerHTML = p.history.map(h => `<tr><td><a href="/review/${h.receipt_id}">${esc(h.date)}</a></td><td>${esc(h.merchant || '')}${h.location ? ' · ' + esc(h.location) : ''}</td>
    <td class="num">${money(h.line_total)}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">No purchases yet.</td></tr>';
  $('#runs').textContent = (p.runs || []).map(x => x.engine + ' ' + (x.seconds ?? '?') + ' s' + (x.error ? ' (' + x.error + ')' : '')).join(' · ');
}
async function send(approve) {
  const body = {approve, kind: $('#f_kind').value}; FIELDS.forEach(([f]) => body[f] = $('#f_' + f).value);
  if ($('#f_line')) body.budget_line = $('#f_line').value;
  const done = busy(approve ? '#approve' : '#save', approve ? 'Approving…' : 'Saving…');
  try {
    await api('/api/products/' + id, {json: body});
    if (approve) { const next = (await api('/api/products?status=review')).products.find(p => p.id !== id);
      location.href = next ? next.url : '/review?products'; }
    else { await load(); say('Saved.'); }
  } catch (e) { done(); say(e.message, true); }
}
$('#save').onclick = () => send(false);
$('#approve').onclick = () => send(true);
$('#reparse').onclick = async () => { await api(`/api/products/${id}/reparse`, {json: {}}); say('Reading again… reload in a minute.'); };
$('#addphoto').onclick = () => $('#more').click();
$('#more').onchange = async () => {
  const files = [...$('#more').files]; if (!files.length) return;
  const form = new FormData(); files.forEach(f => form.append('photo', f, f.name || 'photo.jpg'));
  const done = busy('#addphoto', 'Adding…');
  try { const r = await api(`/api/products/${id}/photos`, {method: 'POST', body: form});
    say(`Added: ${r.photos} photos. Reading again with all of them… reload in a minute.`); await load(); }
  catch (e) { say(e.message, true); } finally { done(); $('#more').value = ''; }
};
$('#merge').onclick = async () => { const into = Number($('#into').value); if (!into) return;
  try { await api(`/api/products/${id}/merge`, {json: {into}}); location.href = '/products/' + into; } catch (e) { say(e.message, true); } };
load().catch(e => say(e.message, true));
</script>""")

BODIES["shopping"] = ("Shopping", """
<h1>Shopping list</h1>
<p class="muted" id="rule"></p>
<div id="list"></div>
<script>
api('/api/shopping-list').then(r => {
  $('#rule').textContent = 'Rule: ' + r.rule + '.';
  $('#list').innerHTML = r.items.map(i => `<div class="card"><div class="row"><b class="grow"><a href="/products/${i.product_id}">${esc([i.brand, i.name, i.size].filter(Boolean).join(' '))}</a></b>
    <span>${money(i.last_price)}</span></div><div class="muted">every ~${i.every_days} days · last ${esc(i.last_bought)} (${i.overdue_days >= 0 ? i.overdue_days + ' days overdue' : 'due soon'})
    · usually ${esc(i.usual_store || '?')}${i.best_store ? ` · best ${money(i.best_price)} at ${esc(i.best_store)}` : ''}</div></div>`).join('')
    || '<p class="muted">Nothing due. Products need two or more purchases on approved receipts.</p>';
}).catch(e => $('#list').textContent = e.message);
</script>""")

BODIES["reconcile"] = ("Reconcile", """
<h1>Reconcile</h1>
<div id="msg" class="msg"></div>
<p class="muted">Bank charges come from the budget store; import bank exports there.</p>
<div class="row"><button class="primary" id="run">Match</button></div>
<div class="split" style="margin-top:10px"><div><h2>Receipts with no bank charge</h2><div id="receipts"></div>
<details id="cash_wrap" style="margin-top:10px"><summary id="cash_title">Paid cash</summary><div id="cash"></div></details></div>
<div><h2>Charges with no receipt</h2><div id="bank"></div>
<details id="marked_wrap" style="margin-top:10px"><summary id="marked_title">Marked as no receipt</summary><div id="marked"></div></details></div></div>
<script>
let sel = null;
async function load() {
  const r = await api('/api/reconcile');
  $('#receipts').innerHTML = r.receipts_unmatched.map(x => `<div class="card pickable" data-id="${x.id}"><div class="row"><span class="grow">
    <a href="/review/${x.id}">${esc(x.merchant || 'Receipt ' + x.id)}</a> · ${esc(x.purchase_date || '')}${x.source !== 'in-store' ? ' · ' + esc(x.source) : ''}</span><b>${money(x.total)}</b>
    <button class="paidcash" data-r="${x.id}" title="Paid in cash: no bank charge will come; Update budget puts it on the Cash tab">Paid cash</button></div></div>`).join('')
    || '<p class="muted">None.</p>';
  const cash = r.receipts_paid_cash || [];
  $('#cash_wrap').style.display = cash.length ? '' : 'none';
  $('#cash_title').textContent = `Paid cash (${cash.length})`;
  $('#cash').innerHTML = cash.map(x => `<div class="card"><div class="row"><span class="grow"><a href="/review/${x.id}">${esc(x.merchant || 'Receipt ' + x.id)}</a>
    · ${esc(x.purchase_date || '')}</span><b>${money(x.total)}</b><button class="uncash" data-r="${x.id}">Undo</button></div></div>`).join('');
  const cashMark = async (rid, undo) => {
    await api('/api/reconcile/paid-cash', {json: {receipt_id: rid, undo}});
    await load();
    say(undo ? 'Back in the list (a row Update budget already added to the Cash tab stays there).'
      : 'Marked paid cash: Update budget adds it to the Cash tab.');
  };
  document.querySelectorAll('.paidcash').forEach(b => b.onclick = e => { e.stopPropagation(); cashMark(Number(b.dataset.r), false).catch(x => say(x.message, true)); });
  document.querySelectorAll('.uncash').forEach(b => b.onclick = () => cashMark(Number(b.dataset.r), true).catch(x => say(x.message, true)));
  $('#bank').innerHTML = r.bank_unmatched.map(b => `<div class="card"><div class="row"><span class="grow">${esc(b.date)} · ${esc(b.description)}
    <span class="muted">(${esc(b.account || '')})</span></span><b>${money(-b.amount)}</b><button class="link" data-b="${b.id}">Match selected</button>
    <button class="noreceipt" data-b="${b.id}" title="This charge has no receipt (a cash withdrawal, an online order): leave it out">No receipt</button></div></div>`).join('')
    || '<p class="muted">None.</p>';
  const marked = r.bank_marked_no_receipt || [];
  $('#marked_wrap').style.display = marked.length ? '' : 'none';
  $('#marked_title').textContent = `Marked as no receipt (${marked.length})`;
  $('#marked').innerHTML = marked.map(b => `<div class="card"><div class="row"><span class="grow">${esc(b.date)} · ${esc(b.description)}
    <span class="muted">${b.category ? '(' + esc(b.category) + ')' : ''}</span></span><b>${money(-b.amount)}</b>
    <button class="undo" data-b="${b.id}">Undo</button></div></div>`).join('');
  const mark = async (bankId, undo) => {
    const m = await api('/api/reconcile/no-receipt', {json: {bank_id: bankId, undo}});
    await load();
    say(undo ? 'Back in the list.' : (m.marked_before
      ? `Marked. Charges like this were marked ${m.marked_before} time(s) before: a rule in budget would leave them out every month.`
      : 'Marked as no receipt.'));
  };
  document.querySelectorAll('.noreceipt').forEach(b => b.onclick = () => mark(Number(b.dataset.b), false).catch(e => say(e.message, true)));
  document.querySelectorAll('.undo').forEach(b => b.onclick = () => mark(Number(b.dataset.b), true).catch(e => say(e.message, true)));
  document.querySelectorAll('.pickable').forEach(c => c.onclick = e => { if (e.target.tagName === 'A') return;
    document.querySelectorAll('.pickable').forEach(x => x.style.outline = ''); c.style.outline = '2px solid var(--accent)'; sel = Number(c.dataset.id); });
  document.querySelectorAll('.link').forEach(b => b.onclick = async () => { if (!sel) return say('Tap a receipt first.', true);
    const m = await api('/api/reconcile/match', {json: {receipt_id: sel, bank_id: Number(b.dataset.b)}}); sel = null; await load();
    say(m.suggested_store_line ? "Matched. The receipt's store name isn't in budget's store list; this line for "
      + "budget/stores.tsv would match it next time: " + m.suggested_store_line.split(String.fromCharCode(9)).join(" <TAB> ")
      : "Matched."); });
}
$('#run').onclick = async () => { try { const r = await api('/api/reconcile/run', {json: {}});
  say(`${r.bank_new} new bank charges from budget; ${r.matched} matched.`); load(); } catch (x) { say(x.message, true); } };
load().catch(e => say(e.message, true));
</script>""")

BODIES["picker"] = ("Google Photos", """
<h1>Import from Google Photos</h1>
<div id="msg" class="msg"></div>
<div id="body"></div>
<script>
async function load() {
  const s = await api('/api/picker/status');
  if (!s.configured) { $('#body').innerHTML = '<p class="muted">Not set up yet: the service needs a Google Cloud OAuth client (see the photo-ocr README, Google Photos Picker).</p>'; return; }
  if (!s.signed_in) { $('#body').innerHTML = `<a class="btn primary" href="${s.auth_url}">Sign in to Google</a>`; return; }
  $('#body').innerHTML = `<p class="muted">Pick photos in Google Photos; they are copied into Immich. Each receipt photo becomes its own receipt.</p>
    <div class="row"><button class="primary" data-a="receipts">Pick receipts</button><button data-a="products">Pick products</button></div>`;
  document.querySelectorAll('[data-a]').forEach(b => b.onclick = () => start(b.dataset.a));
}
async function start(album) {
  try {
    const s = await api('/api/picker/sessions', {json: {album}});
    // A link, not window.open: phones block pop-ups opened after a network wait.
    $('#body').insertAdjacentHTML('beforeend', `<p><a class="btn primary" target="_blank" href="${esc(s.picker_uri)}/autoclose">Open Google Photos</a></p>`);
    say('Choose photos in Google Photos, then tap Done there. This page shows the import.');
    const t = setInterval(async () => { const st = await api('/api/picker/sessions/' + s.id);
      if (st.state === 'importing') say(`Importing… ${st.imported}`);
      if (st.state === 'done') { clearInterval(t); say(`Imported ${st.imported} photo(s).`); }
      if (st.state === 'error') { clearInterval(t); say(st.error, true); } }, 3000);
  } catch (e) { say(e.message, true); }
}
load().catch(e => say(e.message, true));
</script>""")


BODIES["stats"] = ("Stats", """
<h1>Handwriting</h1>
<p class="muted">How far each reading of a note was from the transcript you approved.</p>
<div id="hand"></div>
<h1>Reading errors</h1>
<p class="muted">What the model got wrong, from its own reading compared with the receipt as you approved it.
Receipts approved automatically aren't counted: nobody checked them.</p>
<div id="errors"></div>
<h1>Load times</h1>
<p class="muted">Since the service started (the last 2000 requests). The phone's times include the network; the
service's are its own share. Reload to update.</p>
<div id="body"></div>
<script>
const ms = x => x == null ? '' : (x >= 1000 ? (x / 1000).toFixed(1) + ' s' : x + ' ms');
const row = (name, s, extra) => s ? `<tr><td>${esc(name)}</td><td class="num">${s.count}</td><td class="num">${ms(s.median_ms)}</td>
  <td class="num">${ms(s.p95_ms)}</td><td class="num">${ms(s.max_ms)}</td>${extra || ''}</tr>` : '';
const head = (first, extra) => `<tr><th>${first}</th><th class="num">n</th><th class="num">median</th><th class="num">95%</th><th class="num">slowest</th>${extra || ''}</tr>`;
function errorTable(title, groups, cats) {
  const used = Object.keys(cats).filter(c => Object.values(groups).some(g => g.categories[c]));
  return `<h2>${title}</h2><div style="overflow-x:auto"><table><tr><th></th><th class="num">readings</th><th class="num">with errors</th>`
    + used.map(c => `<th class="num">${esc(cats[c])}</th>`).join('') + '</tr>'
    + Object.entries(groups).map(([k, g]) => `<tr><td>${esc(k)}</td><td class="num">${g.readings}</td><td class="num">${g.with_errors}</td>`
      + used.map(c => `<td class="num">${g.categories[c] || ''}</td>`).join('') + '</tr>').join('') + '</table></div>';
}
api('/api/notes/accuracy').then(a => {
  const rows = (title, g) => `<h2>${title}</h2><table><tr><th></th><th class="num">readings</th><th class="num">words</th>
    <th class="num">words wrong</th><th class="num">characters wrong</th><th class="num">unsure marks</th><th class="num">right anyway</th></tr>`
    + Object.entries(g).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${v.readings}</td><td class="num">${v.words}</td>
      <td class="num">${Math.round(v.wer * 100)}%</td><td class="num">${Math.round(v.cer * 100)}%</td><td class="num">${v.uncertain}</td>
      <td class="num">${v.uncertain_right}</td></tr>`).join('') + '</table>';
  $('#hand').innerHTML = Object.keys(a.by_prompt).length ? rows('By prompt version', a.by_prompt) + rows('By engine', a.by_engine)
    + '<h2>Hardest notes</h2><ul class="checks">' + a.worst.map(w => `<li><a href="${w.url}">#${w.note_id}</a> ${Math.round(w.wer * 100)}% of words wrong
      <span class="muted">(${esc(w.engine)}, prompt ${esc(w.prompt_version || '?')})</span></li>`).join('') + '</ul>'
    : '<p class="muted">No note approved yet.</p>';
}).catch(err => $('#hand').innerHTML = `<p class="muted">${esc(err.message)}</p>`);
api('/api/errors').then(e => {
  if (!Object.keys(e.by_prompt).length) return $('#errors').innerHTML = '<p class="muted">No receipt approved by hand yet.</p>';
  $('#errors').innerHTML = errorTable('By prompt version', e.by_prompt, e.categories) + errorTable('By engine', e.by_engine, e.categories)
    + errorTable('By store', e.by_store, e.categories)
    + '<h2>Latest</h2><ul class="checks">' + e.recent.map(x => `<li><a href="${x.url}">#${x.receipt_id}</a> ${esc(x.store || '')}
      · ${esc(e.categories[x.category] || x.category)}: ${esc(x.detail)} <span class="muted">(${esc(x.engine)}, prompt ${esc(x.prompt_version || '?')}${x.found_by !== 'review' ? ', ' + esc(x.found_by) : ''})</span></li>`).join('') + '</ul>';
}).catch(err => $('#errors').textContent = err.message);
api('/api/stats').then(s => {
  let h = '<h2>On the phone</h2><table>' + head('Page') +
    Object.entries(s.phone).map(([p, v]) => row(p + ' page', v.page_load) + row(p + ' photos', v.photo) + row(p + ' data', v.api)).join('') + '</table>';
  if (!Object.keys(s.phone).length) h += '<p class="muted">No page has reported yet: open the gallery, then come back.</p>';
  h += '<h2>In the service</h2><table>' + head('Request', '<th class="num">size</th>') +
    Object.entries(s.server).map(([k, v]) => row(k, v, `<td class="num">${v.median_kb} KB</td>`)).join('') + '</table>';
  const pp = Object.entries(s.photo_parts);
  if (pp.length) h += '<p class="muted">Photos: ' + pp.map(([w, n]) => `${esc(w)} ${n}×`).join(' · ') + '</p>';
  h += '<h2>Slowest requests</h2><table><tr><th>Request</th><th class="num">time</th><th>where it went</th></tr>' +
    s.slowest.map(r => `<tr><td>${esc(r.request)}</td><td class="num">${ms(r.ms)}</td><td class="muted">${esc(r.parts)}</td></tr>`).join('') + '</table>';
  $('#body').innerHTML = h;
}).catch(e => $('#body').textContent = e.message);
</script>""")


BODIES["notes"] = ("Notes", """
<h1>Notes</h1>
<p class="muted">Handwritten notes and cork boards, sent from TaskDeck. Check each reading against the photo and approve it.</p>
<div class="row"><select id="filter" style="width:auto">
  <option value="read">To check</option><option value="pending">Being read</option><option value="failed">Failed</option>
  <option value="approved">Approved</option><option value="">All</option>
</select><input id="q" placeholder="Search the text" style="flex:1"></div>
<div id="msg" class="msg"></div>
<div id="list" style="margin-top:12px"></div>
<script>
async function load() {
  const p = new URLSearchParams({limit: 100});
  if ($('#filter').value) p.set('status', $('#filter').value);
  if ($('#q').value.trim()) p.set('q', $('#q').value.trim());
  const r = await api('/api/notes?' + p);
  $('#list').innerHTML = r.notes.map(n => `<a class="card" href="${n.url}"><div class="row">
    <span class="grow"><b>${esc(n.first_line || (n.kind === 'board' ? 'Cork board' : 'Note') + ' ' + n.id)}</b><br>
    <span class="muted">${n.kind === 'board' ? 'board ' + esc(n.board) : 'note'} · ${esc(n.written_on || '')}${n.event ? ' · ' + esc(n.event) : ''}
      · ${n.photos} photo(s)${n.uncertain ? ' · ' + n.uncertain + ' unsure' : ''}</span></span>
    <span class="tag ${n.status === 'approved' ? 'approved' : ''}">${esc(n.status)}</span></div></a>`).join('')
    || '<p class="muted">Nothing here.</p>';
}
$('#filter').onchange = load;
let t; $('#q').oninput = () => { clearTimeout(t); t = setTimeout(load, 300); };
load().catch(e => say(e.message, true));
</script>""")

BODIES["notes/"] = ("Note", r"""
<div class="split">
  <div class="photos" id="photos"></div>
  <div>
    <div class="row"><h1 class="grow" id="title">Note</h1><span id="status"></span></div>
    <div id="msg" class="msg"></div>
    <div id="form"></div>
  </div>
</div>
<script>
const id = Number(location.pathname.split('/').pop());
let n;
const marked = text => esc(text).replace(/\[([^\[\]\n]+?)\?\]/g, '<mark title="the model wasn\'t sure">$1?</mark>');
async function load() {
  n = await api('/api/notes/' + id);
  $('#title').textContent = (n.kind === 'board' ? 'Cork board ' + (n.board || '') : 'Note ' + id);
  $('#status').innerHTML = `<span class="tag ${n.status === 'approved' ? 'approved' : ''}">${esc(n.status)}</span>`;
  $('#photos').innerHTML = n.photos.map(p => `<div><a href="${p.url}" target="_blank"><img src="${p.url}?w=1200&t=${p.turn}" alt="photo ${p.position}" decoding="async"></a>
    <div class="row" style="margin:-4px 0 10px"><span class="muted grow">photo ${p.position} of ${n.photos.length}</span>
    <button class="turn" data-p="${p.position}" data-t="${p.turn}" title="Turn so the writing is upright; the next reading gets it upright">Turn ↻</button></div></div>`).join('');
  const last = n.runs[0];
  $('#form').innerHTML = (last ? `<p class="muted">Read ${esc(last.created_at.replace('T', ' '))} by ${esc(last.engine)} in ${last.seconds ?? '?'} s
      · prompt ${esc(last.prompt_version || '?')}${last.wer != null ? ` · ${Math.round(last.wer * 100)}% of words were wrong` : ''}</p>` : '')
    + (n.status === 'pending' ? '<p class="msg">Reading… this page updates when it is done.</p>' : '')
    + (n.error ? `<p class="msg bad">${esc(n.error)}</p>` : '')
    + `<div class="row"><div class="grow"><label for="f_written">Written on</label><input id="f_written" type="date" value="${esc(n.written_on || '')}"></div>
       <div class="grow"><label for="f_event">${n.kind === 'board' ? 'Board' : 'Event'}</label>
       <input id="f_event" value="${esc(n.kind === 'board' ? n.board : n.event)}" placeholder="${n.kind === 'board' ? 'which board' : 'where, if anywhere'}"></div></div>
      <label for="f_text">Transcript <span class="muted">(Markdown; [word?] is a word the model wasn't sure of: fix it and drop the brackets)</span></label>
      <textarea id="f_text" rows="16" style="font-family:ui-monospace,monospace">${esc(n.transcript || '')}</textarea>
      <p class="muted" id="unsure"></p>
      <div class="card" id="preview" style="white-space:pre-wrap"></div>
      <div class="row" style="margin-top:14px"><button class="primary" id="approve">Approve</button><button id="save">Save</button>
        <button id="reparse">Read again</button><button class="danger" id="del">Delete</button></div>
      <h2>Readings</h2><div id="runs"><button id="showruns">Show every reading, with the prompt and the model's reply</button></div>`;
  const preview = () => { const v = $('#f_text').value, k = (v.match(/\[[^\[\]\n]+?\?\]/g) || []).length;
    $('#preview').innerHTML = marked(v); $('#unsure').textContent = k ? k + ' word(s) the model wasn\'t sure of, highlighted below.' : ''; };
  $('#f_text').oninput = preview; preview();
  document.querySelectorAll('.turn').forEach(b => b.onclick = async () => {
    await api(`/api/notes/${id}/photos/${b.dataset.p}`, {json: {turn: (Number(b.dataset.t) + 90) % 360}});
    await load(); say('Turned. Read again to have the model read it upright.');
  });
  $('#save').onclick = () => send(false);
  $('#approve').onclick = () => send(true);
  $('#reparse').onclick = readAgain;
  $('#del').onclick = async () => { if (!confirm('Delete this note and its photos?')) return;
    await api('/api/notes/' + id, {method: 'DELETE'}); location.href = '/notes'; };
  $('#showruns').onclick = showRuns;
  if (n.status === 'pending') setTimeout(waitForReading, 3000);
}
async function send(approve) {
  const body = {transcript: $('#f_text').value, written_on: $('#f_written').value || null, approve};
  body[n.kind === 'board' ? 'board' : 'event'] = $('#f_event').value;
  const done = busy(approve ? '#approve' : '#save', approve ? 'Approving…' : 'Saving…');
  try {
    await api('/api/notes/' + id, {json: body});
    if (approve) { const next = (await api('/api/notes?status=read&limit=1')).notes[0];
      location.href = next ? next.url : '/notes'; }
    else { await load(); say('Saved.'); }
  } catch (e) { done(); say(e.message, true); }
}
async function readAgain() {
  try { await api(`/api/notes/${id}/reparse`, {method: 'POST'}); say('Reading again…'); setTimeout(waitForReading, 3000); }
  catch (e) { say(e.message, true); }
}
let waited = 0;
async function waitForReading() {
  const now = await api('/api/notes/' + id);
  if (now.status === 'pending' && (waited += 3) < 600) return setTimeout(waitForReading, 3000);
  waited = 0; await load(); say(now.status === 'pending' ? 'Still waiting for the model; check back later.' : 'Read again.');
}
async function showRuns() {
  const runs = (await api(`/api/notes/${id}/runs`)).runs;
  $('#runs').innerHTML = runs.map(r => `<details class="card"><summary>${esc(r.created_at.replace('T', ' '))} · ${esc(r.engine)}
    · prompt ${esc(r.prompt_version || '?')} · ${r.seconds ?? '?'} s${r.wer != null ? ` · words wrong ${Math.round(r.wer * 100)}%, characters ${Math.round(r.cer * 100)}%` : ''}${r.error ? ' · ' + esc(r.error) : ''}</summary>
    <h3>Reply</h3><pre style="white-space:pre-wrap">${esc(r.raw || '')}</pre>
    <h3>Prompt</h3><pre style="white-space:pre-wrap">${esc(r.prompt || '')}</pre></details>`).join('') || '<p class="muted">No readings yet.</p>';
}
load().catch(e => say(e.message, true));
</script>""")


def render(path):
    key = path.split("/")[0] + "/" if "/" in path else path
    title, body = BODIES[key]
    section = path.split("/")[0]
    nav = "".join(f'<a href="/{p}" class="{"on" if p == section else ""}">{label}</a>' for p, label in NAV)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title} · Photo OCR</title><link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/icon.svg">'
            f'<meta name="theme-color" content="#2f6f4f"><style>{CSS}</style></head>'
            f'<body><header>{nav}</header><main><script>{COMMON_JS}</script>{body}</main></body></html>')


MANIFEST = """{"name": "Photo OCR", "short_name": "Photo OCR", "start_url": "/capture", "display": "standalone",
 "background_color": "#f6f6f4", "theme_color": "#2f6f4f",
 "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}]}"""

# Installable as an app; always goes to the network (an upload must reach the workstation).
SERVICE_WORKER = "self.addEventListener('fetch', () => {});"

ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#2f6f4f"/>
<path d="M20 12h24v40l-4-3-4 3-4-3-4 3-4-3-4 3z" fill="#fff"/><path d="M25 22h14M25 29h14M25 36h9" stroke="#2f6f4f" stroke-width="3"/></svg>"""
