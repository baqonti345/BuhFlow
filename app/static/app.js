// ===== ИИ-бухгалтер: интерфейс =====
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = (x) => (Number(x) || 0).toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const dateRu = (s) => (s && /^\d{4}-\d{2}-\d{2}/.test(s) ? s.slice(0, 10).split('-').reverse().join('.') : s || '');

let ME = null, VIEW = 'queue', REFRESH = null;

async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (o.body && !(o.body instanceof FormData) && typeof o.body !== 'string') {
    o.headers['Content-Type'] = 'application/json';
    o.body = JSON.stringify(o.body);
  }
  const r = await fetch(path, o);
  if (r.status === 401) { location.href = '/login'; throw new Error('Нужно войти'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(Array.isArray(data.detail) ? 'Проверьте заполнение полей' : data.detail || 'Ошибка ' + r.status);
  return data;
}
function toast(msg, err = false) {
  const t = $('#toast');
  t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
  clearTimeout(t._h); t._h = setTimeout(() => (t.className = ''), err ? 5000 : 2500);
}
const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };
const badge = (st) => `<span class="badge st-${st}">${esc(ME.statuses[st] || st)}</span>`;

function modal(html) { $('#modal').innerHTML = html; $('#modalBg').classList.add('open'); }
function closeModal() { $('#modalBg').classList.remove('open'); }
$('#modalBg').onclick = (e) => { if (e.target.id === 'modalBg') closeModal(); };

// ---------- навигация ----------
function go(view, arg) {
  VIEW = view;
  clearInterval(REFRESH);
  $$('#nav button').forEach((b) => b.classList.toggle('active', b.dataset.v === view));
  const views = { queue: () => listView('review,approved', 'На проверку', true), all: () => listView('', 'Все документы', true),
    clarify: () => listView('clarify', 'Ждут уточнения'), errors: () => listView('error', 'Ошибки'),
    doc: () => docView(arg), todo: todoView, chat: chatView, hr: () => hrView(arg), invoice: newInvoice, manual: newManual, log: logView, settings: settingsView };
  (views[view] || views.queue)();
  window.scrollTo(0, 0);
}
$$('#nav button').forEach((b) => (b.onclick = () => go(b.dataset.v)));

async function refreshCounts() {
  try {
    const c = await api('/api/counts');
    for (const k of ['review', 'clarify', 'error', 'todo']) $('#c-' + k).textContent = c[k] || '';
    return c;
  } catch (e) { return {}; }
}

// ---------- список ----------
async function listView(status, title, withUpload = false) {
  const main = $('#main');
  main.innerHTML = `
    <div class="top"><h1>${title}</h1><div class="grow"></div>
      <input class="in" id="q" placeholder="Поиск: номер, БИН, контрагент" style="max-width:280px">
      <a class="btn" href="/api/export.xlsx" title="Одобренные и отправленные документы для загрузки в 1С вручную">⬇ Excel для 1С</a>
      <button class="btn" id="pollBtn">✉ Проверить почту</button>
    </div>
    ${!ME.company_set ? '<div class="banner">Укажите реквизиты вашей компании в <a href="#" id="toSettings">Настройках</a> — по БИН система понимает, где вы продавец, а где покупатель.</div>' : ''}
    ${withUpload ? `<label class="drop" id="drop"><input type="file" id="files" multiple hidden accept=".pdf,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp,.xlsx,.docx,.txt">
      📎 Перетащите сюда счета, счёт-фактуры или сканы (PDF, фото, Excel, Word) — или нажмите, чтобы выбрать</label>` : ''}
    <div id="list"></div>`;
  if ($('#toSettings')) $('#toSettings').onclick = (e) => { e.preventDefault(); go('settings'); };
  $('#pollBtn').onclick = guard(async () => { const r = await api('/api/mail/poll', { method: 'POST' }); toast(`Писем обработано: ${r.messages}`); load(); });
  if (withUpload) bindUpload(load);
  let t; $('#q').oninput = () => { clearTimeout(t); t = setTimeout(load, 250); };
  async function load() {
    const docs = await api(`/api/documents?status=${status}&q=${encodeURIComponent($('#q')?.value || '')}`);
    refreshCounts();
    $('#list').innerHTML = docs.length ? `<table class="list"><thead><tr>
      <th>#</th><th>Статус</th><th>Вид</th><th>Документ</th><th>Контрагент</th><th class="num">Сумма</th><th>Источник</th><th>Обновлён</th></tr></thead><tbody>
      ${docs.map(row).join('')}</tbody></table>` : '<div class="empty">Документов нет</div>';
    $$('#list tr[data-id]').forEach((tr) => (tr.onclick = () => go('doc', +tr.dataset.id)));
  }
  await guard(load)();
  REFRESH = setInterval(() => { if (VIEW !== 'doc' && document.visibilityState === 'visible') guard(load)(); }, 5000);
}

function row(d) {
  const data = d.data || {};
  const party = (ME.incoming || []).includes(d.kind) ? data.seller : data.buyer;
  const errs = (d.issues || []).filter((i) => i.level === 'error').length;
  return `<tr data-id="${d.id}"><td class="muted">${d.id}</td>
    <td>${badge(d.status)}${errs && ['review', 'error'].includes(d.status) ? `<div class="small" style="color:var(--red)">ошибок: ${errs}</div>` : ''}</td>
    <td>${esc(ME.kinds[d.kind] || '')}</td>
    <td>${data.number ? '№ ' + esc(data.number) : '<span class="muted">—</span>'} ${data.date ? '<span class="muted">от ' + dateRu(data.date) + '</span>' : ''}
      <div class="small muted">${esc(d.file_name || d.subject || '')}</div></td>
    <td>${esc(party?.name || '')}<div class="small muted">${esc(party?.bin || '')}</div></td>
    <td class="num">${data.total ? money(data.total) : ''}</td>
    <td class="small">${{ upload: 'Загрузка', email: '✉ ' + esc(d.sender), api: 'API', manual: 'Вручную', chat: '💬 Чат' }[d.source] || d.source}</td>
    <td class="small muted">${esc(d.updated_at.slice(5, 16))}</td></tr>`;
}

function bindUpload(after) {
  const drop = $('#drop'), input = $('#files');
  const send = guard(async (files) => {
    if (!files.length) return;
    const fd = new FormData();
    [...files].forEach((f) => fd.append('files', f));
    drop.textContent = 'Загружаю…';
    const r = await api('/api/documents/upload', { method: 'POST', body: fd });
    toast(`Загружено: ${r.ids.length}. ИИ распознаёт — документы появятся в очереди «На проверку»`);
    go(VIEW);
  });
  input.onchange = () => send(input.files);
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove('over'); send(e.dataTransfer.files); };
}

// ---------- карточка документа ----------
const PARTY_FIELDS = [['name', 'Наименование', 'w2'], ['bin', 'БИН / ИИН'], ['kbe', 'КБе'], ['iik', 'ИИК (счёт)', 'w2'], ['bik', 'БИК'], ['bank', 'Банк'], ['address', 'Адрес', 'full']];

async function docView(id) {
  const d = await api('/api/documents/' + id).catch((e) => { toast(e.message, true); go('queue'); });
  if (!d) return;
  const data = d.data && Object.keys(d.data).length ? d.data : null;
  const locked = ['sent', 'posted'].includes(d.status);
  const issueByField = {};
  (d.issues || []).forEach((i) => { if (!issueByField[i.field] || i.level === 'error') issueByField[i.field] = i.level; });
  const cls = (f) => (issueByField[f] === 'error' ? 'err' : issueByField[f] === 'warning' ? 'warn' : '');
  const fld = (path, label, value, extra = '', w = '') => `<label class="f ${cls(path)} ${w}">${label}<input class="in" data-f="${path}" value="${esc(value ?? '')}" ${extra} ${locked ? 'disabled' : ''}></label>`;

  const preview = d.has_file
    ? (/\.(png|jpe?g|webp|bmp|gif)$/i.test(d.file_name) ? `<img src="/api/documents/${id}/file">`
      : /\.pdf$/i.test(d.file_name) ? `<iframe src="/api/documents/${id}/file"></iframe>`
      : `<pre>Файл: ${esc(d.file_name)}\n\n${esc(d.text || '')}</pre>`)
    : d.kind === 'invoice_out' && data ? `<iframe src="/api/documents/${id}/invoice.pdf?t=${Date.now()}"></iframe>`
    : `<pre>${esc(d.text || d.extra_text || 'Нет файла')}</pre>`;

  const kindSel = `<select class="in" id="kind" ${locked ? 'disabled' : ''}>${Object.entries(ME.kinds).map(([k, v]) => `<option value="${k}" ${k === d.kind ? 'selected' : ''}>${v}</option>`).join('')}</select>`;
  const isSf = (ME.with_turnover || []).includes(d.kind), isInv = (ME.with_due || []).includes(d.kind);
  // сторона контрагента: поставщик во входящих, покупатель в исходящих — для подсказок из справочника 1С
  const CP = d.kind === 'unknown' ? null : (ME.incoming || []).includes(d.kind) ? 'seller' : 'buyer';

  $('#main').innerHTML = `
  <div class="top"><button class="btn" id="back">← Назад</button><h1>Документ #${d.id}</h1>${badge(d.status)}<div class="grow"></div>
    <span class="small muted">${esc(d.sender ? '✉ ' + d.sender : '')} ${esc(d.file_name || '')}</span></div>
  <div class="doc">
    <div class="preview">${preview}</div>
    <div>
      ${d.status === 'processing' || d.status === 'new' ? '<div class="banner">⏳ ИИ распознаёт документ… Страница обновится сама.</div>' : ''}
      ${d.error ? `<div class="issue error"><b>Ошибка:</b> ${esc(d.error)}</div>` : ''}
      <div class="issues">${(d.issues || []).map((i) => `<div class="issue ${i.level}">${i.level === 'error' ? '⛔' : '⚠️'} ${esc(i.text)}</div>`).join('')}
        ${data && !(d.issues || []).length ? '<div class="issue ok">✅ Проверки пройдены</div>' : ''}</div>
      ${(d.onec || []).map((o) => `<div class="onec-obj">1С: <b>${esc(o.title)}</b> ${o.skipped ? '— пропущен' : `№ ${esc(o.number || '—')} · ${o.posted ? '✅ проведён' : 'не проведён'}`}</div>`).join('')}
      <div class="card">
        <div class="grid">
          <label class="f w2 ${cls('kind')}">Вид документа${kindSel}</label>
          ${fld('number', 'Номер', data?.number)}
          ${fld('date', 'Дата', data?.date, 'type="date"')}
          ${isSf ? fld('turnover_date', 'Дата оборота', data?.turnover_date, 'type="date"') : ''}
          ${isSf ? fld('esf_number', '№ ЭСФ', data?.esf_number) : ''}
          ${isInv ? fld('due_date', 'Оплатить до', data?.due_date, 'type="date"') : ''}
          ${fld('contract', 'Договор', data?.contract, '', 'w2')}
        </div>
      </div>
      <div class="parties">
        ${['seller', 'buyer'].map((side) => `<div class="party card" style="margin:0">
          <h3>${side === 'seller' ? 'Продавец / поставщик' : 'Покупатель'}</h3>
          <div class="grid">${PARTY_FIELDS.map(([k, l, w]) => fld(`${side}.${k}`, l, data?.[side]?.[k], k === 'name' && side === CP ? 'list="partyList" autocomplete="off"' : '', w || '')).join('')}</div>
        </div>`).join('')}
      </div><datalist id="partyList"></datalist><datalist id="itemList"></datalist>
      <div class="card" style="margin-top:14px">
        <h3>Товары и услуги</h3>
        <table class="lines"><thead><tr><th style="width:44%">Наименование</th><th>Кол-во</th><th>Ед.</th><th>Цена</th><th>Сумма</th><th></th></tr></thead>
        <tbody id="lines"></tbody></table>
        ${locked ? '' : '<button class="btn sm" id="addLine" style="margin-top:6px">＋ строка</button>'}
        <div class="grid" style="margin-top:12px">
          <label class="f">Ставка НДС<select class="in" data-f="vat_rate" ${locked ? 'disabled' : ''}>
            ${[['', 'Без НДС'], [16, '16%'], [12, '12% (до 2026)'], [10, '10%'], [5, '5%'], [0, '0%']].map(([v, l]) => `<option value="${v}" ${String(data?.vat_rate ?? '') === String(v) ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label class="f">&nbsp;<span class="check"><input type="checkbox" data-f="prices_include_vat" ${data?.prices_include_vat !== false ? 'checked' : ''} ${locked ? 'disabled' : ''}> цены с НДС</span></label>
          ${fld('vat_amount', 'Сумма НДС', data?.vat_amount)}
          ${fld('total', 'Итого к оплате', data?.total)}
          ${fld('currency', 'Валюта', data?.currency || 'KZT')}
          ${fld('knp', 'КНП', data?.knp)}
          ${fld('purpose', 'Назначение платежа', data?.purpose, '', 'full')}
          ${fld('notes', 'Примечание', data?.notes, '', 'full')}
        </div>
      </div>
      <div class="actions" id="actions"></div>
      <div class="card"><h3>История</h3><div class="hist">${d.events.map((e) => `<div><span class="t">${esc(e.ts.slice(5, 16))}</span><span><b>${esc(e.action)}</b> <span class="muted">${esc(e.who)}</span>${e.details ? '<br><span class="small muted" style="white-space:pre-wrap">' + esc(e.details) + '</span>' : ''}</span></div>`).join('')}</div></div>
    </div>
  </div>`;
  $('#back').onclick = () => history.length > 1 ? go(VIEW_BEFORE || 'queue') : go('queue');

  // строки
  const lines = data?.lines?.length ? data.lines : [];
  const tbody = $('#lines');
  const lineRow = (l = {}) => {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><input data-l="name" list="itemList" autocomplete="off" value="${esc(l.name)}" ${locked ? 'disabled' : ''}></td>
      <td><input data-l="qty" value="${esc(l.qty ?? 1)}" ${locked ? 'disabled' : ''}></td>
      <td><input data-l="unit" value="${esc(l.unit || 'шт')}" ${locked ? 'disabled' : ''}></td>
      <td><input data-l="price" value="${esc(l.price ?? '')}" ${locked ? 'disabled' : ''}></td>
      <td><input data-l="amount" value="${esc(l.amount ?? '')}" ${locked ? 'disabled' : ''}></td>
      <td>${locked ? '' : '<button class="x" title="Удалить">✕</button>'}</td>`;
    if (!locked) {
      tr.querySelector('.x').onclick = () => tr.remove();
      const q = tr.querySelector('[data-l=qty]'), p = tr.querySelector('[data-l=price]'), a = tr.querySelector('[data-l=amount]');
      const calc = () => { const v = parseFloat(String(q.value).replace(',', '.')) * parseFloat(String(p.value).replace(',', '.')); if (!isNaN(v)) a.value = Math.round(v * 100) / 100; };
      q.oninput = p.oninput = calc;
    }
    tbody.appendChild(tr);
  };
  lines.forEach(lineRow);
  if (!lines.length && !locked) lineRow();
  if ($('#addLine')) $('#addLine').onclick = () => lineRow();

  // подсказки: контрагенты (справочник 1С + прошлые документы) и номенклатура 1С
  const later = (fn) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), 250); }; };
  if (CP && !locked) {
    let parties = [];
    const nameEl = $(`[data-f="${CP}.name"]`);
    const loadParties = async (q = '') => {
      parties = await api('/api/parties?q=' + encodeURIComponent(q)).catch(() => []);
      $('#partyList').innerHTML = parties.map((p) => `<option value="${esc(p.name)}">${esc(p.bin)}${p.source === '1С' ? ' · из 1С' : ''}</option>`).join('');
    };
    await loadParties();
    nameEl.addEventListener('input', later(() => loadParties(nameEl.value)));
    nameEl.onchange = (e) => {
      const p = parties.find((x) => x.name === e.target.value);
      if (p) Object.entries(p).forEach(([k, v]) => { const el = $(`[data-f="${CP}.${k}"]`); if (el && v) el.value = v; });
    };
  }
  if (!locked) {
    const loadItems = async (q = '') => {
      const items = await api('/api/items?q=' + encodeURIComponent(q)).catch(() => []);
      $('#itemList').innerHTML = items.map((i) => `<option value="${esc(i.name)}">${i.service === true ? 'услуга' : i.service === false ? 'товар' : ''}</option>`).join('');
    };
    loadItems();
    const onItem = later((v) => loadItems(v));
    tbody.addEventListener('input', (e) => { if (e.target.dataset.l === 'name') onItem(e.target.value); });
  }

  // кнопки
  const acts = [];
  if (!locked) acts.push('<button class="btn" id="saveBtn">💾 Сохранить</button>');
  if (['review', 'error', 'clarify', 'rejected'].includes(d.status) && data) acts.push(`<button class="btn green" id="approveBtn">✔ Одобрить${ME.onec_enabled ? ' и создать в 1С' : ''}</button>`);
  if (d.status === 'approved' && ME.onec_enabled) acts.push('<button class="btn primary" id="send1cBtn">→ Создать в 1С</button>');
  if (d.status === 'error' && (d.onec || []).length) acts.push('<button class="btn primary" id="send1cBtn">↻ Повторить отправку в 1С</button>');
  if (d.status === 'sent') acts.push('<button class="btn" id="syncBtn">↻ Проверить проведение в 1С</button>');
  if (d.kind === 'invoice_out' && data) acts.push(`<a class="btn" target="_blank" href="/api/documents/${id}/invoice.pdf">📄 PDF счёта</a>`, '<button class="btn" id="mailInvBtn">✉ Отправить клиенту</button>');
  if (d.sender && !locked) acts.push('<button class="btn" id="clarifyBtn">✉ Запросить уточнение</button>');
  if ((d.has_file || d.text) && !locked) acts.push('<button class="btn" id="reBtn">↻ Распознать заново</button>');
  if (!locked && d.status !== 'rejected') acts.push('<button class="btn red" id="rejectBtn">Отклонить</button>');
  $('#actions').innerHTML = acts.join('');

  const collect = () => {
    const out = { seller: {}, buyer: {}, lines: [] };
    $$('[data-f]').forEach((el) => {
      const path = el.dataset.f.split('.');
      const v = el.type === 'checkbox' ? el.checked : el.value;
      if (path.length === 2) out[path[0]][path[1]] = v; else out[path[0]] = v;
    });
    out.vat_rate = out.vat_rate === '' ? null : Number(out.vat_rate);
    $$('#lines tr').forEach((tr) => {
      const l = {}; $$('[data-l]', tr).forEach((i) => (l[i.dataset.l] = i.value));
      if (l.name || l.amount) out.lines.push(l);
    });
    return { kind: $('#kind').value, data: out };
  };
  const save = async () => api('/api/documents/' + id, { method: 'PUT', body: collect() });
  const on = (sel, fn) => { if ($(sel)) $(sel).onclick = guard(fn); };
  on('#saveBtn', async () => { await save(); toast('Сохранено и проверено'); docView(id); });
  on('#approveBtn', async () => { if (!locked) await save(); const r = await api(`/api/documents/${id}/approve`, { method: 'POST' });
    toast(r.status === 'sent' ? 'Документ создан в 1С (не проведён) — проведите его в 1С' : r.status === 'error' ? 'Ошибка отправки в 1С — см. описание' : 'Одобрено'); docView(id); });
  on('#send1cBtn', async () => { await api(`/api/documents/${id}/send1c`, { method: 'POST' }); docView(id); });
  on('#syncBtn', async () => { const r = await api(`/api/documents/${id}/sync`, { method: 'POST' }); toast(r.status === 'posted' ? 'Проведён в 1С' : 'Пока не проведён'); docView(id); });
  on('#reBtn', async () => { await api(`/api/documents/${id}/reprocess`, { method: 'POST' }); toast('Отправлено на распознавание'); docView(id); });
  on('#rejectBtn', async () => {
    const reason = prompt('Причина отклонения (необязательно):', '');
    if (reason === null) return;
    await api(`/api/documents/${id}/reject`, { method: 'POST', body: { reason } }); docView(id);
  });
  on('#clarifyBtn', async () => {
    if (!locked) await save();
    const dr = await api(`/api/documents/${id}/clarify`);
    mailModal('Запрос уточнения', dr, async (m) => { await api(`/api/documents/${id}/clarify`, { method: 'POST', body: m }); toast('Письмо отправлено'); docView(id); });
  });
  on('#mailInvBtn', async () => {
    if (!locked) await save();
    const full = await api('/api/documents/' + id);
    const dd = full.data;
    mailModal('Отправить счёт клиенту', { to: '', subject: `Счёт на оплату № ${dd.number} от ${dateRu(dd.date)}`,
      body: `Здравствуйте!\n\nНаправляем счёт на оплату № ${dd.number} от ${dateRu(dd.date)} на сумму ${money(dd.total)} ${dd.currency}.\nСчёт во вложении.\n\nС уважением,\n${dd.seller.name}` },
      async (m) => { await api(`/api/documents/${id}/email-invoice`, { method: 'POST', body: m }); toast('Счёт отправлен'); docView(id); });
  });
  if (['new', 'processing'].includes(d.status)) REFRESH = setInterval(async () => {
    const x = await api('/api/documents/' + id).catch(() => null);
    if (x && !['new', 'processing'].includes(x.status)) { clearInterval(REFRESH); docView(id); }
  }, 3000);
}
let VIEW_BEFORE = 'queue';
const _go = go;
go = (view, arg) => { if (view === 'doc' && VIEW !== 'doc') VIEW_BEFORE = VIEW; _go(view, arg); };

function mailModal(title, m, onSend) {
  modal(`<h2>${title}</h2>
    <label class="f">Кому<input class="in" id="mTo" value="${esc(m.to)}" placeholder="email@company.kz"></label><br>
    <label class="f">Тема<input class="in" id="mSubj" value="${esc(m.subject)}"></label><br>
    <label class="f">Текст<textarea class="in" id="mBody" rows="10">${esc(m.body)}</textarea></label>
    <div class="actions"><button class="btn" id="mCancel">Отмена</button><button class="btn primary" id="mSend">Отправить</button></div>`);
  $('#mCancel').onclick = closeModal;
  $('#mSend').onclick = guard(async () => {
    await onSend({ to: $('#mTo').value.trim(), subject: $('#mSubj').value, body: $('#mBody').value });
    closeModal();
  });
}

// ---------- новые документы ----------
const newInvoice = guard(async () => {
  const d = await api('/api/documents/manual', { method: 'POST', body: { kind: 'invoice_out', data: { lines: [] } } });
  go('doc', d.id);
});
function newManual() {
  modal(`<h2>Документ вручную</h2><label class="f">Вид документа<select class="in" id="mk">
    ${Object.entries(ME.kinds).filter(([k]) => k !== 'unknown').map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select></label>
    <div class="actions"><button class="btn" id="mc">Отмена</button><button class="btn primary" id="mo">Создать</button></div>`);
  $('#mc').onclick = closeModal;
  $('#mo').onclick = guard(async () => {
    const d = await api('/api/documents/manual', { method: 'POST', body: { kind: $('#mk').value, data: { lines: [] } } });
    closeModal(); go('doc', d.id);
  });
}

// ---------- журнал ----------
async function logView() {
  const ev = await api('/api/events');
  $('#main').innerHTML = `<div class="top"><h1>Журнал действий</h1></div>
    <div class="card hist">${ev.map((e) => `<div><span class="t">${esc(e.ts.slice(0, 16))}</span><span>${e.doc_id ? `<a href="#" data-id="${e.doc_id}">#${e.doc_id}</a> ` : ''}<b>${esc(e.action)}</b> <span class="muted">${esc(e.who)}</span>
      ${e.details ? '<br><span class="small muted" style="white-space:pre-wrap">' + esc(e.details.slice(0, 400)) + '</span>' : ''}</span></div>`).join('') || 'Пусто'}</div>`;
  $$('#main a[data-id]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); go('doc', +a.dataset.id); }));
}

// ---------- мои дела ----------
async function todoView() {
  const main = $('#main');
  main.innerHTML = `<div class="top"><h1>Мои дела</h1><div class="grow"></div>
    <span class="muted small">То, что сделал ИИ и что должен проверить или провести человек</span></div><div id="todo"></div>`;
  async function load() {
    const items = await api('/api/todo');
    refreshCounts();
    const block = (title, list) => list.length ? `<div class="card todo"><h2>${title} <span class="muted">${list.length}</span></h2>
      ${list.map((i) => `<div class="todo-row" data-id="${i.doc_id || ''}" data-hr="${i.hr_id || ''}">
        <div><b>${esc(i.action)}</b> <span class="muted">${i.doc_id ? '· №' + i.doc_id : '· кадры'}</span>
          <div>${esc(i.what)}</div><div class="small muted">${esc(i.done_by_ai)}</div></div>
        <div class="small muted">${esc((i.updated_at || '').slice(5, 16))}</div></div>`).join('')}</div>` : '';
    const doNow = items.filter((i) => i.group === 'do'), wait = items.filter((i) => i.group === 'wait');
    $('#todo').innerHTML = (block('Сделать', doNow) + block('Ждём других', wait)) || '<div class="empty">Дел нет: всё проверено и проведено 🎉</div>';
    $$('#todo .todo-row').forEach((r) => (r.onclick = () => (r.dataset.hr ? go('hr', 'journal') : go('doc', +r.dataset.id))));
  }
  await guard(load)();
  REFRESH = setInterval(() => { if (VIEW === 'todo' && document.visibilityState === 'visible') guard(load)(); }, 10000);
}

// ---------- чат с ИИ ----------
async function chatView() {
  const main = $('#main');
  main.innerHTML = `<div class="top"><h1>Чат с ИИ</h1><div class="grow"></div><button class="btn" id="chatClear">Очистить</button></div>
    <div class="card chat"><div id="chatLog" class="chat-log"></div>
      <div class="chips" id="chatHints">
        <button class="chip" data-t="Что у меня по делам?">Что у меня по делам?</button>
        <button class="chip" data-t="Выставь счёт ТОО ..., БИН ..., услуги ... тг">Выставить счёт клиенту</button>
        <button class="chip" data-t="Сделай приказ о приёме на работу ...">Приказ о приёме</button>
        <button class="chip" data-t="Что ты умеешь?">Что ты умеешь?</button></div>
      <form id="chatForm" class="chat-form"><textarea class="in" id="chatIn" rows="2" placeholder="Например: выставь счёт ТОО Альфа, БИН 123456789012, консультация 50 000 тг"></textarea>
        <button class="btn primary" id="chatSend">Отправить</button></form></div>`;
  const log = $('#chatLog');
  const msg = (m) => `<div class="msg ${m.role === 'user' ? 'me' : 'ai'}"><div class="bubble">${esc(m.text).replace(/\n/g, '<br>')}
    ${m.doc_id ? `<div><a href="#" data-id="${m.doc_id}">Открыть документ №${m.doc_id}</a></div>` : ''}</div></div>`;
  const render = (list) => {
    log.innerHTML = list.length ? list.map(msg).join('') : '<div class="empty">Напишите, что сделать. Например, выставить счёт клиенту или показать дела.</div>';
    $$('a[data-id]', log).forEach((a) => (a.onclick = (e) => { e.preventDefault(); go('doc', +a.dataset.id); }));
    log.scrollTop = log.scrollHeight;
  };
  let hist = await api('/api/chat').catch(() => []);
  render(hist);
  const send = guard(async (text) => {
    text = (text || '').trim(); if (!text) return;
    hist = [...hist, { role: 'user', text }, { role: 'ai', text: '…' }]; render(hist);
    $('#chatIn').value = ''; $('#chatSend').disabled = true;
    try {
      const r = await api('/api/chat', { method: 'POST', body: { text } });
      hist[hist.length - 1] = { role: 'ai', text: r.text, doc_id: r.doc_id };
    } catch (e) { hist = hist.slice(0, -1); throw e; } finally { $('#chatSend').disabled = false; render(hist); refreshCounts(); }
  });
  $('#chatForm').onsubmit = (e) => { e.preventDefault(); send($('#chatIn').value); };
  $('#chatIn').onkeydown = (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send($('#chatIn').value); } };
  $$('#chatHints .chip').forEach((c) => (c.onclick = () => { const t = c.dataset.t; if (t.includes('...')) { $('#chatIn').value = t; $('#chatIn').focus(); } else send(t); }));
  $('#chatClear').onclick = guard(async () => { await api('/api/chat', { method: 'DELETE' }); hist = []; render(hist); });
}

// ---------- кадры ----------
let HR_TAB = 'ai', HR_META = null, HR_AI = null;
const hrKey = (s) => String(s || '').trim().toLowerCase().replace(/ё/g, 'е').replace(/[\s_\-]+/g, '_');
async function hrView(tab) {
  if (tab) HR_TAB = tab;
  HR_META = HR_META || await api('/api/hr/kinds');
  const tabs = { ai: 'Документ по запросу', make: 'Выпустить по шаблону', staff: 'Сотрудники', tpl: 'Шаблоны', edit: 'Замены по списку', journal: 'Журнал' };
  $('#main').innerHTML = `<div class="top"><h1>Кадры</h1><div class="grow"></div>
      <span class="muted small">Трудовые договоры и приказы по вашим шаблонам Word</span></div>
    <div class="tabs">${Object.entries(tabs).map(([k, v]) => `<button data-t="${k}" class="${k === HR_TAB ? 'active' : ''}">${v}</button>`).join('')}</div>
    <div id="tab"></div>`;
  $$('.tabs button').forEach((b) => (b.onclick = () => hrView(b.dataset.t)));
  await guard(({ ai: hrAi, make: hrMake, staff: hrStaff, tpl: hrTpl, edit: hrEdit, journal: hrJournal })[HR_TAB])();
}

function hrDownload(url) { const a = document.createElement('a'); a.href = url; a.download = ''; document.body.appendChild(a); a.click(); a.remove(); }

const HR_AI_EXAMPLES = [
  'Поменяй сотрудника на Петрова Петра Петровича, ИИН 900101300123, должность ведущий бухгалтер',
  'Оклад 450 000 тенге, дата начала работы 05.01.2027',
  'Добавь пункт: испытательный срок 3 месяца',
  'Замени данные человека на поля {ФИО}, {ИИН}, {Должность}, чтобы получился шаблон',
];

async function hrAi() {
  const kinds = HR_META.kinds;
  $('#tab').innerHTML = `<div class="grid2" style="align-items:start">
    <div class="card"><h2>1. Документ</h2>
      <p class="small">Договор, приказ или любой шаблон в Word (.docx). Оформление сохранится.</p>
      <input type="file" id="aiFile" accept=".docx">
      <pre id="aiText" class="small" style="white-space:pre-wrap;max-height:420px;overflow:auto;margin-top:10px;background:#fafafa;padding:10px;border-radius:8px;display:none"></pre>
    </div>
    <div class="card"><h2>2. Что поменять</h2>
      <p class="small">Напишите обычными словами. Можно по строкам и со стрелкой: «Иванов И.И. → Петров П.П.».</p>
      <textarea class="in" id="aiReq" rows="8" placeholder="Например: поменяй сотрудника на Петрова Петра Петровича, оклад 450 000, дата приёма 05.01.2027"></textarea>
      <div class="row" style="gap:6px;flex-wrap:wrap;margin-top:6px">${HR_AI_EXAMPLES.map((t, i) => `<button class="chip" data-ex="${i}">${esc(t.length > 42 ? t.slice(0, 40) + '…' : t)}</button>`).join('')}</div>
      <div class="row" style="gap:8px;margin-top:10px"><button class="btn primary" id="aiGo">Сделать документ</button><span class="muted small" id="aiWait"></span></div>
      <div id="aiRes"></div>
    </div></div>`;
  $$('button[data-ex]').forEach((b) => (b.onclick = () => { const t = $('#aiReq'); t.value = (t.value ? t.value + '\n' : '') + HR_AI_EXAMPLES[+b.dataset.ex]; t.focus(); }));
  $('#aiFile').onchange = guard(async () => {
    const f = $('#aiFile').files[0]; if (!f) return;
    const fd = new FormData(); fd.append('file', f);
    const r = await fetch('/api/hr/doc-text', { method: 'POST', body: fd });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || 'Ошибка ' + r.status);
    $('#aiText').style.display = ''; $('#aiText').textContent = d.text || '(в документе нет текста)';
  });
  $('#aiGo').onclick = guard(async () => {
    const f = $('#aiFile').files[0];
    if (!f) throw new Error('Выберите документ Word слева');
    if (!$('#aiReq').value.trim()) throw new Error('Напишите, что поменять');
    const fd = new FormData(); fd.append('file', f); fd.append('request', $('#aiReq').value);
    $('#aiGo').disabled = true; $('#aiWait').textContent = 'ИИ вносит правки, это может занять до минуты…';
    try {
      const r = await fetch('/api/hr/ai-edit', { method: 'POST', body: fd });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || 'Ошибка ' + r.status);
      HR_AI = d;
    } finally { $('#aiGo').disabled = false; $('#aiWait').textContent = ''; }
    const d = HR_AI;
    const line = (x) => x.insert !== undefined ? `<li>Добавлен абзац: «${esc(x.insert)}»</li>`
      : `<li>«${esc(x.find)}» → ${x.replace ? '«' + esc(x.replace) + '»' : '<i>удалено</i>'}${x.count > 1 ? ` (${x.count} раза)` : ''}</li>`;
    $('#aiRes').innerHTML = `<div style="margin-top:14px"><h3>Готово: ${esc(d.name)}</h3>
      <div class="row" style="gap:8px;flex-wrap:wrap"><button class="btn primary" id="aiDl">Скачать Word</button>
        <button class="btn" id="aiAgain">Поправить ещё</button></div>
      <p class="small" style="margin-top:10px">Что изменено:</p><ul class="small">${d.done.map(line).join('') || '<li>ничего</li>'}</ul>
      ${d.missing.length ? `<p class="warn small">Не нашёл в тексте: ${d.missing.map((m) => '«' + esc(m) + '»').join(', ')}. Эти правки не внесены.</p>` : ''}
      ${d.note ? `<p class="warn small">${esc(d.note)}</p>` : ''}
      <p class="small muted">Проверьте документ перед подписью: ИИ может ошибиться в падежах и суммах прописью.</p>
      <details><summary>Сохранить результат как шаблон</summary>
        <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:6px"><input class="in" id="aiTplName" placeholder="Название шаблона" style="max-width:240px">
          <select class="in" id="aiTplKind" style="max-width:220px">${Object.entries(kinds).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('')}</select>
          <button class="btn" id="aiTpl">Сохранить</button></div></details></div>`;
    $('#aiText').style.display = ''; $('#aiText').textContent = d.text;
    $('#aiDl').onclick = () => hrDownload(d.download);
    $('#aiAgain').onclick = guard(async () => {
      // следующий запрос — уже к исправленному документу
      const blob = await (await fetch(d.download)).blob();
      const dt = new DataTransfer(); dt.items.add(new File([blob], d.name, { type: blob.type }));
      $('#aiFile').files = dt.files; $('#aiReq').value = ''; $('#aiReq').focus();
      toast('Исправленный документ загружен, напишите следующую правку');
    });
    $('#aiTpl').onclick = guard(async () => {
      const t = await api('/api/hr/edits/template', { method: 'POST', body: { file: d.file, name: $('#aiTplName').value, kind: $('#aiTplKind').value } });
      toast(`Шаблон «${t.name}» сохранён, полей: ${t.fields.length}`); hrView('tpl');
    });
  });
}

async function hrMake() {
  const [tpls, staff] = await Promise.all([api('/api/hr/templates'), api('/api/hr/employees')]);
  const tab = $('#tab');
  if (!tpls.length || !staff.length) {
    tab.innerHTML = `<div class="card"><h2>С чего начать</h2><ol>
      <li>${tpls.length ? '✓' : ''} Загрузите шаблоны на вкладке «Шаблоны» — свои или готовые образцы.</li>
      <li>${staff.length ? '✓' : ''} Добавьте сотрудников на вкладке «Сотрудники» — по одному или списком из Excel.</li>
      <li>Вернитесь сюда: выберите шаблон и людей — BuhFlow сделает документы.</li></ol></div>`;
    return;
  }
  const deps = [...new Set(staff.map((e) => e.department).filter(Boolean))];
  tab.innerHTML = `<div class="card"><h2>1. Какой документ</h2>
      <select class="in" id="hrTpl">${tpls.map((t) => `<option value="${t.id}">${esc(t.kind_name)} — ${esc(t.name)}</option>`).join('')}</select>
      <div id="hrExtra"></div></div>
    <div class="card"><h2>2. Для кого <span class="muted" id="hrSel"></span></h2>
      <div class="row" style="gap:8px;margin-bottom:8px"><input class="in" id="hrQ" placeholder="Поиск по ФИО, ИИН, должности" style="max-width:280px">
        ${deps.length ? `<select class="in" id="hrDep" style="max-width:220px"><option value="">Все отделы</option>${deps.map((d) => `<option>${esc(d)}</option>`).join('')}</select>` : ''}
        <button class="btn" id="hrAll">Выбрать всех видимых</button><button class="btn" id="hrNone">Снять</button></div>
      <table class="list"><thead><tr><th></th><th>ФИО</th><th>Должность</th><th>Отдел</th><th>ИИН</th></tr></thead><tbody id="hrRows"></tbody></table></div>
    <div class="card"><button class="btn primary" id="hrGo">Сделать документы</button> <span class="muted small">Один сотрудник — файл Word, несколько — архив .zip</span>
      <div id="hrRes"></div></div>`;
  const chosen = new Set();
  const visible = () => {
    const q = $('#hrQ').value.toLowerCase(), dep = $('#hrDep')?.value || '';
    return staff.filter((e) => (!dep || e.department === dep) && (!q || [e.fio, e.iin, e.position, e.department].join(' ').toLowerCase().includes(q)));
  };
  const rows = () => {
    $('#hrRows').innerHTML = visible().map((e) => `<tr><td><input type="checkbox" data-id="${e.id}" ${chosen.has(e.id) ? 'checked' : ''}></td>
      <td>${esc(e.fio)}</td><td>${esc(e.position)}</td><td>${esc(e.department)}</td><td>${esc(e.iin)}</td></tr>`).join('');
    $$('#hrRows input').forEach((c) => (c.onchange = () => { c.checked ? chosen.add(+c.dataset.id) : chosen.delete(+c.dataset.id); $('#hrSel').textContent = chosen.size ? `выбрано: ${chosen.size}` : ''; }));
    $('#hrSel').textContent = chosen.size ? `выбрано: ${chosen.size}` : '';
  };
  const extra = () => {
    const t = tpls.find((x) => x.id === +$('#hrTpl').value);
    const own = (t?.fields || []).filter((f) => !HR_META.auto.includes(hrKey(f)));
    $('#hrExtra').innerHTML = own.length ? `<p class="muted small">Эти поля не из карточки сотрудника — заполните для всех выбранных (пустые останутся как есть; своё значение у человека можно задать в его карточке):</p>
      <div class="grid2">${own.map((f) => `<label>${esc(f.replace(/_/g, ' '))}<input class="in" data-f="${esc(f)}"></label>`).join('')}</div>`
      : `<p class="muted small">Все поля шаблона заполнятся из карточек сотрудников и настроек компании.</p>`;
  };
  $('#hrTpl').onchange = extra; $('#hrQ').oninput = rows; if ($('#hrDep')) $('#hrDep').onchange = rows;
  $('#hrAll').onclick = () => { visible().forEach((e) => chosen.add(e.id)); rows(); };
  $('#hrNone').onclick = () => { chosen.clear(); rows(); };
  $('#hrGo').onclick = guard(async () => {
    if (!chosen.size) throw new Error('Отметьте сотрудников');
    const ex = {}; $$('#hrExtra input').forEach((i) => { if (i.value.trim()) ex[i.dataset.f] = i.value.trim(); });
    const r = await api('/api/hr/generate', { method: 'POST', body: { template_id: +$('#hrTpl').value, employee_ids: [...chosen], extra: ex } });
    const miss = Object.entries(r.missing || {});
    $('#hrRes').innerHTML = `<p>Готово: ${r.docs.length} шт. <a href="${r.download}">Скачать «${esc(r.file_name)}»</a></p>
      ${miss.length ? `<p class="warn small">Не заполнены поля: ${miss.map(([fio, f]) => `${esc(fio)} — ${esc(f.join(', '))}`).join('; ')}. В файле они остались в скобках.</p>` : ''}`;
    hrDownload(r.download); refreshCounts(); toast('Документы готовы');
  });
  extra(); rows();
}

function empForm(e = {}) {
  const f = (k, label, ph = '', type = 'text') => `<label>${label}<input class="in" name="${k}" type="${type}" value="${esc(e[k] ?? '')}" placeholder="${ph}"></label>`;
  const extra = Object.entries(e.extra || {}).map(([k, v]) => `${k} = ${v}`).join('\n');
  modal(`<h2>${e.id ? 'Сотрудник' : 'Новый сотрудник'}</h2><form id="empF" class="grid2">
    ${f('fio', 'ФИО', 'Иванов Иван Иванович')}${f('iin', 'ИИН', '12 цифр')}
    ${f('fio_rp', 'ФИО — кого? (принять …)', 'Иванова Ивана Ивановича')}${f('fio_dp', 'ФИО — кому? (предоставить …)', 'Иванову Ивану Ивановичу')}
    ${f('position', 'Должность')}${f('department', 'Отдел')}${f('salary', 'Оклад, ₸')}${f('hire_date', 'Дата приёма', '', 'date')}
    ${f('fire_date', 'Дата увольнения', '', 'date')}${f('phone', 'Телефон')}${f('address', 'Адрес')}
    <label style="grid-column:1/-1">Свои поля для шаблонов — по строке «Поле = значение»<textarea class="in" name="extra" rows="3" placeholder="Испытательный_срок = 3 месяца">${esc(extra)}</textarea></label>
    </form><div class="row" style="gap:8px;margin-top:12px"><button class="btn primary" id="empSave">Сохранить</button>
    ${e.id ? '<button class="btn red" id="empDel">Удалить</button>' : ''}<button class="btn" onclick="closeModal()">Отмена</button></div>`);
  $('#empSave').onclick = guard(async () => {
    const body = Object.fromEntries(new FormData($('#empF')));
    body.extra = Object.fromEntries(String(body.extra || '').split('\n').map((l) => l.split('=')).filter((p) => p.length > 1 && p[0].trim())
      .map(([k, ...v]) => [k.trim().replace(/\s+/g, '_'), v.join('=').trim()]));
    await api(e.id ? `/api/hr/employees/${e.id}` : '/api/hr/employees', { method: e.id ? 'PUT' : 'POST', body });
    closeModal(); toast('Сохранено'); hrView('staff');
  });
  if (e.id) $('#empDel').onclick = guard(async () => {
    if (!confirm(`Удалить ${e.fio} из справочника? Выпущенные документы останутся в журнале.`)) return;
    await api(`/api/hr/employees/${e.id}`, { method: 'DELETE' }); closeModal(); hrView('staff');
  });
}

async function hrStaff() {
  const staff = await api('/api/hr/employees?all=true');
  $('#tab').innerHTML = `<div class="card"><div class="row" style="gap:8px"><button class="btn primary" id="empAdd">＋ Сотрудник</button>
      <label class="btn">Загрузить список из Excel<input type="file" id="empImp" accept=".xlsx,.csv" hidden></label>
      <span class="muted small">Первая строка — заголовки: ФИО, ИИН, Должность, Отдел, Оклад, Дата приёма… Другие колонки станут своими полями.</span></div></div>
    <div class="card">${staff.length ? `<table class="list"><thead><tr><th>ФИО</th><th>Должность</th><th>Отдел</th><th>Оклад</th><th>Принят</th><th>ИИН</th></tr></thead><tbody>
      ${staff.map((e) => `<tr class="click" data-id="${e.id}" style="${e.active ? '' : 'opacity:.5'}"><td>${esc(e.fio)}</td><td>${esc(e.position)}</td><td>${esc(e.department)}</td>
        <td>${e.salary ? money(e.salary) : ''}</td><td>${dateRu(e.hire_date)}</td><td>${esc(e.iin)}</td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">Сотрудников пока нет</div>'}</div>`;
  $('#empAdd').onclick = () => empForm();
  $$('#tab tr.click').forEach((r) => (r.onclick = () => empForm(staff.find((e) => e.id === +r.dataset.id))));
  $('#empImp').onchange = guard(async (ev) => {
    const fd = new FormData(); fd.append('file', ev.target.files[0]);
    const r = await api('/api/hr/employees/import', { method: 'POST', body: fd });
    toast(`Новых: ${r.added}, обновлено: ${r.updated}` + (r.errors.length ? `, ошибок: ${r.errors.length}` : ''), !!r.errors.length);
    if (r.errors.length) alert(r.errors.join('\n'));
    hrView('staff');
  });
}

async function hrTpl() {
  const tpls = await api('/api/hr/templates');
  const kinds = HR_META.kinds;
  $('#tab').innerHTML = `<div class="card"><h2>Как сделать шаблон</h2>
      <p class="small">Откройте свой документ в Word и вместо данных человека напишите поля в фигурных скобках, например
      <b>{ФИО}</b>, <b>{ИИН}</b>, <b>{Должность}</b>, <b>{Оклад}</b>, <b>{Дата_приема}</b>. Можно придумать свои: {Испытательный_срок}, {Дата_с}.
      Нет времени переделывать? Вкладка «Правка документа» сделает шаблон из готового приказа.</p>
      <p class="small muted">Заполняются сами: ${HR_META.auto_names.map((n) => '{' + esc(n) + '}').join(' ')}. ФИО_РП — «кого?», ФИО_ДП — «кому?».</p>
      <form id="tplF" class="row" style="gap:8px;flex-wrap:wrap"><select class="in" name="kind" style="max-width:240px">${Object.entries(kinds).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('')}</select>
        <input class="in" name="name" placeholder="Название (необязательно)" style="max-width:240px"><input type="file" name="file" accept=".docx">
        <button class="btn primary">Загрузить шаблон</button></form>
      <p><button class="btn" id="tplSamples">Добавить готовые образцы: договор и 3 приказа</button></p></div>
    <div class="card">${tpls.length ? `<table class="list"><thead><tr><th>Вид</th><th>Название</th><th>Поля</th><th></th></tr></thead><tbody>
      ${tpls.map((t) => `<tr><td>${esc(t.kind_name)}</td><td>${esc(t.name)}</td>
        <td class="small">${t.fields.map((f) => `<span class="chip ${HR_META.auto.includes(hrKey(f)) ? '' : 'own'}">${esc(f)}</span>`).join(' ') || '<span class="warn">полей нет</span>'}</td>
        <td class="nowrap"><a href="/api/hr/templates/${t.id}/file">Скачать</a> · <a href="#" data-del="${t.id}">Удалить</a></td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">Шаблонов пока нет</div>'}</div>`;
  $('#tplF').onsubmit = guard(async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    if (!fd.get('file')?.name) throw new Error('Выберите файл .docx');
    const t = await api('/api/hr/templates', { method: 'POST', body: fd });
    toast(t.fields.length ? `Шаблон загружен, полей: ${t.fields.length}` : 'Шаблон загружен, но полей {…} в нём нет', !t.fields.length);
    hrView('tpl');
  });
  $('#tplSamples').onclick = guard(async () => { const r = await api('/api/hr/templates/samples', { method: 'POST' }); toast(r.added ? `Добавлено образцов: ${r.added}` : 'Шаблоны этих видов уже есть'); hrView('tpl'); });
  $$('a[data-del]').forEach((a) => (a.onclick = guard(async (e) => { e.preventDefault(); if (!confirm('Удалить шаблон?')) return; await api(`/api/hr/templates/${a.dataset.del}`, { method: 'DELETE' }); hrView('tpl'); })));
}

async function hrEdit() {
  const kinds = HR_META.kinds;
  $('#tab').innerHTML = `<div class="card"><h2>Поменять данные в готовых документах</h2>
    <p class="small">Загрузите один или несколько файлов Word и напишите замены по строкам. Оформление сохранится.</p>
    <form id="edF"><input type="file" name="files" accept=".docx" multiple>
      <textarea class="in" name="pairs" rows="5" style="margin-top:8px" placeholder="Иванов Иван Иванович → Петров Пётр Петрович&#10;01.12.2026 → 15.12.2026&#10;менеджер → старший менеджер"></textarea>
      <div class="row" style="gap:8px;margin-top:8px;flex-wrap:wrap"><button class="btn primary">Заменить и скачать</button></div>
      <details style="margin-top:12px"><summary>Сделать из документа шаблон</summary>
        <p class="small">Замените данные человека на поля, например «Иванов Иван Иванович → {ФИО}», «Иванова Ивана Ивановича → {ФИО_РП}», «900101300123 → {ИИН}».</p>
        <div class="row" style="gap:8px;flex-wrap:wrap"><input class="in" name="save_as" placeholder="Название шаблона" style="max-width:260px">
          <select class="in" name="kind" style="max-width:240px">${Object.entries(kinds).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('')}</select>
          <button class="btn" id="edTpl">Сохранить как шаблон</button></div></details></form><div id="edRes"></div></div>`;
  const run = guard(async (asTpl) => {
    const fd = new FormData($('#edF'));
    if (!fd.getAll('files').filter((f) => f.name).length) throw new Error('Выберите файл .docx');
    if (!asTpl) fd.set('save_as', '');
    else if (!String(fd.get('save_as')).trim()) throw new Error('Напишите название шаблона');
    const r = await fetch('/api/hr/replace', { method: 'POST', body: fd });
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || 'Ошибка ' + r.status); }
    if ((r.headers.get('content-type') || '').includes('json')) {
      const d = await r.json(); toast(`Шаблон «${d.template.name}» сохранён, полей: ${d.template.fields.length}`); return hrView('tpl');
    }
    const counts = JSON.parse(r.headers.get('X-Replaced') || '{}');
    const name = decodeURIComponent((r.headers.get('content-disposition') || '').split("''")[1] || 'документ.docx');
    const url = URL.createObjectURL(await r.blob()); const a = document.createElement('a'); a.href = url; a.download = name; a.click();
    const zero = Object.entries(counts).filter(([, n]) => !n).map(([k]) => k);
    $('#edRes').innerHTML = `<p>Готово: ${Object.entries(counts).map(([k, n]) => `«${esc(k)}» — ${n}`).join(', ')}.</p>
      ${zero.length ? `<p class="warn small">Не нашёл в тексте: ${zero.map(esc).join(', ')}. Проверьте написание (регистр букв, пробелы).</p>` : ''}`;
  });
  $('#edF').onsubmit = (e) => { e.preventDefault(); run(false); };
  $('#edTpl').onclick = (e) => { e.preventDefault(); run(true); };
}

async function hrJournal() {
  const list = await api('/api/hr/journal');
  $('#tab').innerHTML = `<div class="card">${list.length ? `<table class="list"><thead><tr><th>№</th><th>Документ</th><th>Сотрудник</th><th>Создан</th><th>ЕСУТД</th><th></th></tr></thead><tbody>
    ${list.map((d) => `<tr><td>${esc(d.number)}</td><td>${esc(d.kind_name)}</td><td>${esc(d.fio)}</td><td class="small">${esc(d.created_at.slice(0, 16))}<br>${esc(d.created_by)}</td>
      <td class="small">${!d.esutd_due ? '—' : d.esutd_done ? '✓ внесено' : `до ${dateRu(d.esutd_due)} <button class="btn sm" data-es="${d.id}">Внесено</button>`}</td>
      <td><a href="/api/hr/docs/${d.id}/file">Скачать</a></td></tr>`).join('')}</tbody></table>
    <p class="small muted">ЕСУТД — единая система учёта трудовых договоров (enbek.kz). Договор вносят в течение 5 рабочих дней после подписания, прекращение — в течение 3. Праздники в сроке не учтены.</p>`
    : '<div class="empty">Документов пока нет</div>'}</div>`;
  $$('button[data-es]').forEach((b) => (b.onclick = guard(async () => { await api(`/api/hr/docs/${b.dataset.es}/esutd`, { method: 'POST' }); refreshCounts(); hrView('journal'); })));
}

// ---------- настройки ----------
let S = null, TAB = 'company';
async function settingsView() {
  if (ME.role !== 'admin') {
    $('#main').innerHTML = `<div class="top"><h1>Настройки</h1></div>${passwordCard()}`;
    bindPassword(); return;
  }
  S = await api('/api/settings');
  const tabs = { company: 'Компания', ai: 'ИИ-модель', mail: 'Почта', onec: '1С', rules: 'Правила', users: 'Пользователи', api: 'API' };
  $('#main').innerHTML = `<div class="top"><h1>Настройки</h1></div>
    <div class="tabs">${Object.entries(tabs).map(([k, v]) => `<button data-t="${k}" class="${k === TAB ? 'active' : ''}">${v}</button>`).join('')}</div>
    <div id="tab"></div>`;
  $$('.tabs button').forEach((b) => (b.onclick = () => { TAB = b.dataset.t; settingsView(); }));
  ({ company: tabCompany, ai: tabAI, mail: tabMail, onec: tabOneC, rules: tabRules, users: tabUsers, api: tabApi })[TAB]();
}

function form(section, fields) {
  const v = S[section];
  return `<div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(220px,1fr))">${fields.map(([k, label, type = 'text', opts]) => {
    if (type === 'check') return `<label class="f">&nbsp;<span class="check"><input type="checkbox" data-s="${k}" ${v[k] ? 'checked' : ''}> ${label}</span></label>`;
    if (type === 'select') return `<label class="f">${label}<select class="in" data-s="${k}">${opts.map(([ov, ol]) => `<option value="${ov}" ${String(v[k]) === String(ov) ? 'selected' : ''}>${ol}</option>`).join('')}</select></label>`;
    return `<label class="f">${label}<input class="in" data-s="${k}" type="${type}" value="${esc(v[k] ?? '')}"></label>`;
  }).join('')}</div>`;
}
async function saveSection(section) {
  const val = {};
  $$('#tab [data-s]').forEach((el) => {
    val[el.dataset.s] = el.type === 'checkbox' ? el.checked : el.type === 'number' ? Number(el.value) : el.value;
  });
  await api('/api/settings/' + section, { method: 'PUT', body: val });
  toast('Сохранено');
  ME = await api('/api/me');
}
const saveBtn = (section, extra = '') => `<div class="actions"><button class="btn primary" id="save">Сохранить</button>${extra}</div><div id="res"></div>`;
const showResult = (r) => { $('#res').innerHTML = `<div class="result ${r.ok ? 'ok' : 'bad'}">${esc(r.message)}</div>`; };

function tabCompany() {
  $('#tab').innerHTML = `<div class="card"><h2>Наша компания</h2><p class="hint">По БИН система понимает направление документа: где мы покупатель (входящие), а где продавец (исходящие). Реквизиты подставляются в счета клиентам.</p>
    ${form('company', [['name', 'Наименование (ТОО «...»)'], ['bin', 'БИН'], ['iik', 'ИИК'], ['bik', 'БИК'], ['bank', 'Банк'], ['kbe', 'КБе'],
      ['address', 'Адрес'], ['phone', 'Телефон'], ['director', 'Руководитель (для подписи)'], ['accountant', 'Главный бухгалтер'], ['vat_payer', 'Плательщик НДС', 'check']])}
    ${saveBtn('company')}</div>`;
  $('#save').onclick = guard(() => saveSection('company'));
}

function tabAI() {
  $('#tab').innerHTML = `<div class="card"><h2>ИИ-модель</h2>
    <p class="hint">По умолчанию — локальная модель через <b>Ollama</b>: документы не покидают компьютер. Установите Ollama с ollama.com и скачайте модели командами<br>
    <code>ollama pull qwen2.5:7b</code> (для текстовых PDF, Excel, писем) и <code>ollama pull qwen2.5vl:7b</code> (для сканов и фото).<br>
    Для слабого компьютера можно указать облачный сервис с OpenAI-совместимым API.</p>
    ${form('ai', [['provider', 'Сервис', 'select', [['ollama', 'Ollama (локально)'], ['openai', 'OpenAI-совместимый API']]], ['url', 'Адрес сервиса'],
      ['model', 'Модель для текста'], ['vision_model', 'Модель для сканов'], ['api_key', 'API-ключ (если нужен)', 'password'], ['timeout', 'Таймаут, сек', 'number']])}
    ${saveBtn('ai', '<button class="btn" id="test">Проверить связь</button>')}</div>`;
  $('#save').onclick = guard(() => saveSection('ai'));
  $('#test').onclick = guard(async () => { await saveSection('ai'); showResult(await api('/api/test/ai', { method: 'POST' })); });
}

function tabMail() {
  $('#tab').innerHTML = `<div class="card"><h2>Почта</h2>
    <p class="hint">Заведите отдельный ящик (например buh-docs@компания.kz). Каждое вложение письма станет документом в очереди. Для Gmail и Mail.ru нужен «пароль приложения».</p>
    ${form('mail', [['enabled', 'Принимать письма', 'check'], ['poll_minutes', 'Проверять каждые, мин', 'number'],
      ['imap_host', 'IMAP-сервер (imap.mail.ru)'], ['imap_port', 'IMAP-порт', 'number'], ['imap_user', 'Логин (email)'], ['imap_password', 'Пароль', 'password'], ['imap_folder', 'Папка'],
      ['smtp_host', 'SMTP-сервер (smtp.mail.ru)'], ['smtp_port', 'SMTP-порт (465 или 587)', 'number'], ['smtp_user', 'SMTP-логин (если другой)'], ['smtp_password', 'SMTP-пароль (если другой)', 'password'],
      ['from_name', 'Имя отправителя'], ['allowed_senders', 'Принимать только от (email или домены через запятую)'], ['auto_clarify', 'Сразу запрашивать недостающие данные письмом', 'check']])}
    ${saveBtn('mail', '<button class="btn" id="test">Проверить связь</button>')}</div>`;
  $('#save').onclick = guard(() => saveSection('mail'));
  $('#test').onclick = guard(async () => { await saveSection('mail'); showResult(await api('/api/test/mail', { method: 'POST' })); });
}

async function tabOneC() {
  const mapping = await api('/api/mapping');
  const br = await api('/api/bridge/status').catch(() => ({}));
  $('#tab').innerHTML = `<div class="card"><h2>Подключение к 1С</h2>
    <p class="hint"><b>Способ «Через обработку в 1С»</b> — без веб-сервера и прав администратора: откройте в 1С (Файл → Открыть) обработку <code>ПодключениеBuhFlow.epf</code> и не закрывайте её, пока работаете. Адрес, пользователь и пароль для этого способа не нужны.
      Сейчас: ${br.online ? `<b style="color:#15803d">● 1С подключена</b>${br.info?.base ? ' — ' + esc(br.info.base) : ''}` : '<b style="color:#b91c1c">○ обработка в 1С не запущена</b>'}</p>
    <p class="hint"><b>Способ «OData»</b> — в 1С: опубликуйте базу на веб-сервере с галочкой «Публиковать стандартный интерфейс OData», затем в обработке «Настройка стандартного интерфейса OData» включите нужные справочники и документы (Контрагенты, Номенклатура, Организации, Договоры, Банковские счета и документы из сопоставления ниже). Создайте в 1С отдельного пользователя для интеграции.<br>
    Документы создаются <b>непроведёнными</b> — проводит бухгалтер в 1С, после этого статус здесь сменится на «Проведён».</p>
    ${form('onec', [['mode', 'Способ подключения', 'select', [['bridge', 'Через обработку в 1С (без веб-сервера)'], ['odata', 'OData (опубликованная база)']]], ['enabled', 'Отправлять одобренные документы в 1С', 'check'], ['url', 'Адрес публикации (http://сервер/база)'], ['user', 'Пользователь 1С'], ['password', 'Пароль', 'password'], ['sync_minutes', 'Проверять проведение каждые, мин', 'number']])}
    <label class="f" style="max-width:440px;margin-top:8px">Организация в 1С<select class="in" data-s="organization_key" id="org">
      <option value="${esc(S.onec.organization_key || '')}">${esc(S.onec.organization_name || (S.onec.organization_key ? 'выбрана' : '— нажмите «Проверить связь» —'))}</option></select></label>
    <input type="hidden" data-s="organization_name" id="orgName" value="${esc(S.onec.organization_name || '')}">
    ${saveBtn('onec', '<button class="btn" id="test">Проверить связь</button>')}</div>
    <div class="card"><h2>Справочники из 1С</h2>
      <p class="hint">BuhFlow загружает из 1С контрагентов с их банковскими счетами и номенклатуру. Это нужно для подсказок при вводе, для дозаполнения реквизитов по БИН и для проверки: если поставщик прислал счёт с ИИК, которого нет в 1С, документ получит предупреждение. В 1С при этом ничего не меняется. Загружайте заново, когда в 1С появились новые контрагенты.</p>
      <div id="catInfo" class="hint"></div>
      <div class="actions"><button class="btn primary" id="catSync">Загрузить из 1С</button></div><div id="catRes"></div></div>
    <div class="card"><h2>Сопоставление полей с 1С</h2>
      <p class="hint">Какие документы создавать в 1С и как заполнять реквизиты. Шаблон рассчитан на «1С:Бухгалтерию для Казахстана 3.0»; для доработанной конфигурации поправьте имена и нажмите «Проверить по метаданным» — система покажет, каких объектов и реквизитов нет. Реквизиты, которых нет в 1С, при отправке пропускаются.</p>
      <textarea class="in code" id="map">${esc(JSON.stringify(mapping, null, 2))}</textarea>
      <div class="actions"><button class="btn primary" id="saveMap">Сохранить сопоставление</button><button class="btn" id="checkMap">Проверить по метаданным 1С</button><button class="btn red" id="resetMap">Вернуть шаблон</button></div>
      <div id="mapRes"></div></div>`;
  $('#org').onchange = () => { $('#orgName').value = $('#org').selectedOptions[0].textContent; };
  $('#save').onclick = guard(() => saveSection('onec'));
  $('#test').onclick = guard(async () => {
    await saveSection('onec');
    const r = await api('/api/test/onec', { method: 'POST' });
    showResult(r);
    if (r.ok && r.organizations?.length) {
      const cur = S.onec.organization_key;
      $('#org').innerHTML = '<option value="">— выберите —</option>' + r.organizations.map((o) => `<option value="${o.key}" ${o.key === cur ? 'selected' : ''}>${esc(o.name)}</option>`).join('');
      $('#res').innerHTML += '<div class="hint">Выберите организацию и нажмите «Сохранить».</div>';
    }
  });
  const catInfo = async () => {
    const c = await api('/api/catalogs').catch(() => ({}));
    $('#catInfo').innerHTML = c.ts ? `Загружено ${esc(c.ts)}: контрагентов ${c.parties_now}, номенклатуры ${c.items_now}` : 'Ещё не загружались';
  };
  catInfo();
  $('#catSync').onclick = guard(async () => {
    $('#catRes').innerHTML = '<div class="hint">Загружаю… через обработку в 1С это может занять минуту</div>';
    const r = await api('/api/catalogs/sync', { method: 'POST' });
    $('#catRes').innerHTML = `<div class="result ${r.ok ? 'ok' : 'bad'}">${esc(r.message)}</div>`;
    catInfo();
  });
  $('#saveMap').onclick = guard(async () => { await api('/api/mapping', { method: 'PUT', body: $('#map').value }); toast('Сопоставление сохранено'); });
  $('#checkMap').onclick = guard(async () => {
    await api('/api/mapping', { method: 'PUT', body: $('#map').value });
    const r = await api('/api/test/mapping', { method: 'POST' });
    $('#mapRes').innerHTML = r.notes.map((n) => `<div class="issue ${n.level === 'ok' ? 'ok' : n.level}">${esc(n.text)}</div>`).join('');
  });
  $('#resetMap').onclick = guard(async () => { if (!confirm('Вернуть шаблон? Ваши правки сопоставления пропадут.')) return; const m = await api('/api/mapping/reset', { method: 'POST' }); $('#map').value = JSON.stringify(m, null, 2); toast('Шаблон восстановлен'); });
}

function tabRules() {
  $('#tab').innerHTML = `<div class="card"><h2>Правила</h2>
    ${form('rules', [['default_vat', 'Ставка НДС по умолчанию, %', 'number'], ['knp_default', 'КНП по умолчанию'], ['invoice_due_days', 'Срок оплаты счёта, дней', 'number'],
      ['invoice_prefix', 'Префикс номера счёта'], ['invoice_next', 'Следующий номер счёта', 'number'],
      ['auto_approve', 'Одобрять без проверки, если нет ошибок (не рекомендуется)', 'check']])}
    ${saveBtn('rules')}</div>`;
  $('#save').onclick = guard(() => saveSection('rules'));
}

async function tabUsers() {
  const users = await api('/api/users');
  $('#tab').innerHTML = `<div class="card"><h2>Пользователи</h2>
    <table class="list"><thead><tr><th>Логин</th><th>Имя</th><th>Роль</th><th></th></tr></thead><tbody>
    ${users.map((u) => `<tr><td>${esc(u.username)}</td><td>${esc(u.name)}</td><td>${u.role === 'admin' ? 'Администратор' : 'Бухгалтер'}</td>
      <td>${u.username !== ME.username ? `<button class="btn sm red" data-del="${esc(u.username)}">Удалить</button>` : ''}</td></tr>`).join('')}</tbody></table>
    <h3 style="margin-top:16px">Добавить / изменить пароль</h3>
    <div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(180px,1fr))">
      <label class="f">Логин<input class="in" id="uName"></label><label class="f">Имя<input class="in" id="uFull"></label>
      <label class="f">Пароль<input class="in" id="uPass" type="password"></label>
      <label class="f">Роль<select class="in" id="uRole"><option value="operator">Бухгалтер</option><option value="admin">Администратор</option></select></label></div>
    <div class="actions"><button class="btn primary" id="uAdd">Сохранить</button></div></div>${passwordCard()}`;
  $$('[data-del]').forEach((b) => (b.onclick = guard(async () => { if (confirm('Удалить ' + b.dataset.del + '?')) { await api('/api/users/' + b.dataset.del, { method: 'DELETE' }); tabUsers(); } })));
  $('#uAdd').onclick = guard(async () => {
    await api('/api/users', { method: 'POST', body: { username: $('#uName').value, name: $('#uFull').value, password: $('#uPass').value, role: $('#uRole').value } });
    toast('Пользователь сохранён'); tabUsers();
  });
  bindPassword();
}
const passwordCard = () => `<div class="card"><h2>Мой пароль</h2><div class="grid"><label class="f">Старый<input class="in" id="pOld" type="password"></label>
  <label class="f">Новый (от 6 символов)<input class="in" id="pNew" type="password"></label></div><div class="actions"><button class="btn primary" id="pSave">Сменить</button></div></div>`;
function bindPassword() {
  $('#pSave').onclick = guard(async () => { await api('/api/password', { method: 'POST', body: { old: $('#pOld').value, new: $('#pNew').value } }); toast('Пароль изменён'); $('#pOld').value = $('#pNew').value = ''; });
}

function tabApi() {
  $('#tab').innerHTML = `<div class="card"><h2>API для других систем</h2>
    <p class="hint">Другие программы (CRM, сайт, телеграм-бот) могут передавать документы в очередь. Токен ${S.api_token_set ? '<b>создан</b>' : 'ещё не создан'}.</p>
    <pre class="card" style="background:#f7f8fa;white-space:pre-wrap;font-size:12px">Отправить файл:
curl -H "Authorization: Bearer ТОКЕН" -F "file=@schet.pdf" ${location.origin}/api/v1/documents

Отправить готовые данные (счёт клиенту):
curl -H "Authorization: Bearer ТОКЕН" -F "kind=invoice_out" \\
  -F 'data={"buyer":{"name":"ТОО Пример","bin":"..."},"lines":[{"name":"Услуга","qty":1,"price":100000}]}' \\
  ${location.origin}/api/v1/documents

Статус документа:
curl -H "Authorization: Bearer ТОКЕН" ${location.origin}/api/v1/documents/ID</pre>
    <div class="actions"><button class="btn primary" id="tok">${S.api_token_set ? 'Выпустить новый токен' : 'Создать токен'}</button></div><div id="res"></div></div>`;
  $('#tok').onclick = guard(async () => {
    if (S.api_token_set && !confirm('Старый токен перестанет работать. Продолжить?')) return;
    const r = await api('/api/settings/api-token', { method: 'POST' });
    $('#res').innerHTML = `<div class="result ok">Токен (сохраните, больше он показан не будет):\n${esc(r.token)}</div>`;
    S.api_token_set = true;
  });
}

// ---------- старт ----------
(async () => {
  ME = await api('/api/me');
  $('#who').innerHTML = `${esc(ME.name || ME.username)} · <a href="#" id="logout" style="color:#9fb3d6">выйти</a>`;
  $('#logout').onclick = guard(async (e) => { e.preventDefault(); await api('/api/logout', { method: 'POST' }); location.href = '/login'; });
  if (ME.role !== 'admin') $('#navSettings').textContent = 'Мой пароль';
  setInterval(refreshCounts, 15000);
  go(ME.company_set ? 'queue' : 'settings');
})();
