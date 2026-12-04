// ===== Модуль договоров: интерфейс сотрудников (сейлз, юрист, администратор) =====
// Использует общие помощники из app.js: $, $$, esc, money, dateRu, api, toast, guard, modal, closeModal, go.
let CT = null;            // справочная информация модуля (/api/ct/meta)
let CT_FILTER = null;     // фильтр списка договоров
let CT_TAB = 'changes';   // вкладка правой панели в карточке
let DIR_TAB = 'companies';

const ctBadge = (st) => `<span class="badge st-${st}">${esc(CT.statuses[st] || CT.change_statuses[st] || st)}</span>`;
const isLawyer = () => ['lawyer', 'admin'].includes(ME.role);
const isSales = () => ['sales', 'admin'].includes(ME.role);
const segHtml = (diff) => diff.map((s) => (s.t === 'eq' ? esc(s.s) : `<${s.t}>${esc(s.s)}</${s.t}>`)).join('');
const tableHtml = (rows) => `<table class="ctt">${(rows || []).map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`).join('')}</table>`;
const SOURCES = { portal: 'портал', word: 'Word', lawyer: 'юрист' };
const KINDS_CH = { edit: 'Изменение', insert: 'Новый абзац', delete: 'Удаление' };

const shortLabel = (l = '') => (l.match(/^п\. (.+)$/) || l.match(/^раздел (\d+)$/) || [])[1] || '';

async function ctMeta() { if (!CT) CT = await api('/api/ct/meta'); return CT; }

function download(url) { const a = document.createElement('a'); a.href = url; a.target = '_blank'; document.body.appendChild(a); a.click(); a.remove(); }

// ---------- список договоров ----------
async function ctList() {
  await ctMeta();
  if (CT_FILTER === null) CT_FILTER = ME.role === 'lawyer' ? 'review' : '';
  const chips = [['', 'Все'], ['draft', 'Черновики'], ['client,client_word', 'У клиента'], ['review', 'На проверке'],
    ['agreed,signing', 'Согласованы'], ['signed', 'Подписаны'], ['cancelled', 'Отменены']];
  $('#main').innerHTML = `
    <div class="top"><h1>Договоры</h1><div class="grow"></div>
      <input class="in" id="q" placeholder="Поиск: номер, клиент, БИН" style="max-width:260px">
      ${isSales() ? '<button class="btn primary" id="newCt">＋ Новый договор</button>' : ''}</div>
    <div class="chips" style="margin-bottom:12px">${chips.map(([v, l]) => `<button class="chip ${v === CT_FILTER ? 'on' : ''}" data-f="${v}">${l}</button>`).join('')}</div>
    <div id="list"></div>`;
  $$('.chip[data-f]').forEach((b) => (b.onclick = () => { CT_FILTER = b.dataset.f; ctList(); }));
  if ($('#newCt')) $('#newCt').onclick = () => go('ct-new');
  let t; $('#q').oninput = () => { clearTimeout(t); t = setTimeout(load, 250); };
  async function load() {
    const rows = await api(`/api/ct/contracts?status=${CT_FILTER}&q=${encodeURIComponent($('#q').value)}`);
    ctCounts();
    $('#list').innerHTML = rows.length ? `<table class="list"><thead><tr><th>№</th><th>Статус</th><th>Клиент</th><th>Поставщик</th>
      <th class="num">Сумма</th><th>Версия</th><th>Правки</th><th>Сейлз</th><th>Обновлён</th></tr></thead><tbody>
      ${rows.map((c) => `<tr data-id="${c.id}"><td><b>${esc(c.number || '—')}</b><div class="small muted">${dateRu(c.date)}</div></td>
        <td>${ctBadge(c.status)}</td><td>${esc(c.party)}<div class="small muted">${esc(c.party_bin)}</div></td>
        <td class="small">${esc(c.company)}</td><td class="num">${money(c.total)}</td><td>v${c.version}</td>
        <td>${c.pending ? `<span class="badge st-pending">ждут: ${c.pending}</span>` : ''}</td>
        <td class="small">${esc(c.created_by)}</td><td class="small muted">${esc(c.updated_at.slice(5, 16))}</td></tr>`).join('')}</tbody></table>`
      : `<div class="empty">Договоров нет${isSales() ? '. Начните с кнопки «＋ Новый договор»' : ''}</div>`;
    $$('#list tr[data-id]').forEach((tr) => (tr.onclick = () => go('ct-card', +tr.dataset.id)));
  }
  await guard(load)();
}

async function ctCounts() {
  try {
    const st = ME.role === 'lawyer' || ME.role === 'admin' ? 'review' : 'client,client_word,review';
    const n = (await api('/api/ct/contracts?status=' + st)).length;
    $('#c-ct').textContent = n || '';
  } catch (e) { /* нет доступа */ }
}

// ---------- создание / черновик ----------
async function ctForm(id) {
  await ctMeta();
  const [companies, templates, services, clauses] = await Promise.all([api('/api/ct/companies'), api('/api/ct/templates'),
    api('/api/ct/services'), api('/api/ct/clauses')]);
  const c = id ? await api('/api/ct/contracts/' + id) : { fields: {}, items: [], clauses: {}, date: new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10) };
  if (!companies.length) {
    $('#main').innerHTML = `<div class="top"><h1>Новый договор</h1></div><div class="banner">Сначала администратор заводит компании группы (поставщиков) в разделе <a href="#" id="toDirs">Справочники</a>.</div>`;
    $('#toDirs').onclick = (e) => { e.preventDefault(); go('ct-dirs'); };
    return;
  }
  let party = c.party || null;
  $('#main').innerHTML = `
    <div class="top"><button class="btn" id="back">← Назад</button><h1>${id ? 'Черновик договора № ' + esc(c.number) : 'Новый договор'}</h1></div>
    <div class="steps"><span class="on">1. Стороны и услуги</span><span>2. Проверка текста</span><span>3. Отправка клиенту</span></div>
    <div class="card"><h2>Стороны</h2><div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(240px,1fr))">
      <label class="f">Поставщик (компания группы)<select class="in" id="fCompany">${companies.map((x) => `<option value="${x.id}" ${x.id === c.company_id ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select></label>
      <label class="f">Покупатель (клиент)<input class="in" id="fParty" list="partyDl" placeholder="Начните вводить название или БИН" value="${esc(party ? party.name + ' · ' + party.bin : '')}"></label>
      <label class="f">&nbsp;<button class="btn" id="addParty" type="button">＋ Новый клиент</button></label>
    </div><datalist id="partyDl"></datalist><div id="partyInfo" class="small muted" style="margin-top:6px"></div></div>
    <div class="card"><h2>Договор</h2><div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(200px,1fr))">
      <label class="f w2">Шаблон<select class="in" id="fTpl"></select></label>
      <label class="f">Дата договора<input class="in" type="date" id="fDate" value="${esc(c.date)}"></label>
      <label class="f">Действует до<input class="in" type="date" id="fUntil" value="${esc(c.fields.valid_until || '')}"></label>
      <label class="f">Город<input class="in" id="fCity" value="${esc(c.fields.city || '')}" placeholder="из карточки компании"></label>
      <label class="f full">Предмет договора (формулировка)<input class="in" id="fSubject" value="${esc(c.fields.subject || '')}" placeholder="например: бухгалтерское сопровождение деятельности Заказчика"></label>
    </div></div>
    <div class="card"><h2>Услуги и товары</h2>
      <table class="lines"><thead><tr><th style="width:40%">Наименование</th><th>Кол-во</th><th>Ед.</th><th>Цена, тенге</th><th>НДС</th><th>Сумма</th><th></th></tr></thead><tbody id="items"></tbody></table>
      <div class="actions" style="position:static"><select class="in" id="svcPick" style="max-width:340px"><option value="">＋ Добавить услугу из каталога…</option>
        ${services.map((s) => `<option value="${s.id}">${esc(s.name)} — ${money(s.price)}</option>`).join('')}</select>
        <button class="btn sm" id="addItem" type="button">＋ строка вручную</button><div class="grow"></div><b id="itemsTotal"></b></div></div>
    <div class="card" id="clauseCard"><h2>Формулировки спорных пунктов</h2><div id="clauseSel" class="grid" style="grid-template-columns:repeat(auto-fill,minmax(260px,1fr))"></div>
      <p class="hint">Варианты согласованы юристом (Справочники → Библиотека пунктов). Изменить вариант можно и позже, на проверке у юриста.</p></div>
    <div class="actions"><button class="btn primary" id="saveCt">${id ? 'Сохранить и пересобрать текст' : 'Собрать договор'}</button></div>`;
  $('#back').onclick = () => (id ? go('ct-card', id) : go('ct-list'));

  // клиенты
  let found = [];
  const showParty = () => {
    $('#partyInfo').innerHTML = party ? `БИН ${esc(party.bin)} · ${esc(party.address || 'адрес не указан')} · ИИК ${esc(party.iik || '—')} · подписант: ${esc(party.signer || '<не указан>')}
      ${!party.signer || !party.iik || !party.bik ? ' · <a href="#" id="fixParty" style="color:var(--red)">дополнить реквизиты</a>' : ' · <a href="#" id="fixParty">изменить</a>'}` : '';
    if ($('#fixParty')) $('#fixParty').onclick = (e) => { e.preventDefault(); partyModal(party, (p) => { party = p; $('#fParty').value = p.name + ' · ' + p.bin; showParty(); }); };
  };
  showParty();
  let pt; $('#fParty').oninput = () => { clearTimeout(pt); pt = setTimeout(guard(async () => {
    const v = $('#fParty').value;
    const hit = found.find((p) => v === p.name + ' · ' + p.bin);
    if (hit) { party = hit; showParty(); return; }
    found = await api('/api/ct/parties?q=' + encodeURIComponent(v.split(' · ')[0]));
    $('#partyDl').innerHTML = found.map((p) => `<option value="${esc(p.name + ' · ' + p.bin)}">`).join('');
  }), 200); };
  $('#fParty').onchange = () => { const hit = found.find((p) => $('#fParty').value === p.name + ' · ' + p.bin); if (hit) { party = hit; showParty(); } };
  $('#addParty').onclick = () => partyModal(null, (p) => { party = p; $('#fParty').value = p.name + ' · ' + p.bin; showParty(); });

  // шаблоны и пункты
  const fillTpl = () => {
    const comp = +$('#fCompany').value;
    const list = templates.filter((t) => !t.company_id || t.company_id === comp);
    $('#fTpl').innerHTML = list.map((t) => `<option value="${t.id}" ${t.id === c.template_id ? 'selected' : ''}>${esc(t.name)} (версия ${t.version})</option>`).join('') || '<option value="">Нет шаблонов для этой компании</option>';
    fillClauses();
  };
  const fillClauses = () => {
    const t = templates.find((x) => x.id === +$('#fTpl').value);
    const codes = (t?.placeholders || []).filter((p) => p.startsWith('пункт.')).map((p) => p.slice(6));
    const used = clauses.filter((cl) => codes.includes(cl.code));
    $('#clauseCard').style.display = used.length ? '' : 'none';
    $('#clauseSel').innerHTML = used.map((cl) => `<label class="f">${esc(cl.title)}<select class="in" data-cl="${esc(cl.code)}">
      ${cl.variants.map((v, i) => `<option value="${i}" ${String(c.clauses[cl.code] ?? 0) === String(i) ? 'selected' : ''}>${esc(v.name)}</option>`).join('')}</select></label>`).join('');
  };
  $('#fCompany').onchange = fillTpl; $('#fTpl').onchange = fillClauses;
  fillTpl();

  // услуги
  const itemRow = (it = {}) => {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><input data-i="name" value="${esc(it.name || '')}"></td><td><input data-i="qty" value="${esc(it.qty ?? 1)}"></td>
      <td><input data-i="unit" value="${esc(it.unit || 'усл.')}"></td><td><input data-i="price" value="${esc(it.price ?? '')}"></td>
      <td><select data-i="vat_rate" class="in" style="padding:4px">${[['', 'без НДС'], [16, '16%'], [12, '12%'], [0, '0%']].map(([v, l]) => `<option value="${v}" ${String(it.vat_rate ?? '') === String(v) ? 'selected' : ''}>${l}</option>`).join('')}</select></td>
      <td class="num" data-sum></td><td><button class="x" type="button">✕</button></td>`;
    tr.dataset.sid = it.service_id || '';
    tr.querySelector('.x').onclick = () => { tr.remove(); recalc(); };
    $$('input', tr).forEach((i) => (i.oninput = recalc));
    $('#items').appendChild(tr); recalc();
  };
  const num = (v) => parseFloat(String(v || 0).replace(',', '.').replace(/\s/g, '')) || 0;
  function recalc() {
    let total = 0;
    $$('#items tr').forEach((tr) => { const s = num($('[data-i=qty]', tr).value) * num($('[data-i=price]', tr).value); total += s; $('[data-sum]', tr).textContent = money(s); });
    $('#itemsTotal').textContent = 'Итого: ' + money(total) + ' тенге';
  }
  (c.items || []).forEach(itemRow);
  $('#svcPick').onchange = () => { const s = services.find((x) => x.id === +$('#svcPick').value); if (s) itemRow({ service_id: s.id, name: s.name, unit: s.unit, price: s.price, vat_rate: s.vat_rate, qty: 1 }); $('#svcPick').value = ''; };
  $('#addItem').onclick = () => itemRow();

  $('#saveCt').onclick = guard(async () => {
    if (!party) throw new Error('Выберите клиента из списка или добавьте нового');
    const body = {
      company_id: +$('#fCompany').value, party_id: party.id, template_id: +$('#fTpl').value || null, date: $('#fDate').value,
      fields: { subject: $('#fSubject').value.trim(), valid_until: $('#fUntil').value, city: $('#fCity').value.trim() },
      items: $$('#items tr').map((tr) => ({ service_id: +tr.dataset.sid || null, ...Object.fromEntries($$('[data-i]', tr).map((i) => [i.dataset.i, i.value])) })),
      clauses: Object.fromEntries($$('[data-cl]').map((s) => [s.dataset.cl, +s.value])),
    };
    const r = await api(id ? '/api/ct/contracts/' + id : '/api/ct/contracts', { method: id ? 'PUT' : 'POST', body });
    toast('Договор собран — проверьте текст'); CT_TAB = 'client'; go('ct-card', r.id);
  });
}

function partyModal(p, onSave) {
  const v = p || {};
  modal(`<h2>${p ? 'Реквизиты клиента' : 'Новый клиент'}</h2><div class="grid" style="grid-template-columns:1fr 1fr">
    ${Object.entries(CT.party_fields).map(([k, l]) => `<label class="f ${['name', 'address', 'signer'].includes(k) ? 'full' : ''}">${l}<input class="in" data-p="${k}" value="${esc(v[k] || '')}"></label>`).join('')}</div>
    <p class="hint">Подписант — в родительном падеже, как в преамбуле: «директора Серикова А.Б.». Основание: «Устава», «доверенности № 5 от 01.01.2027».</p>
    <div class="actions"><button class="btn" id="pc">Отмена</button><button class="btn primary" id="ps">Сохранить</button></div>`);
  $('#pc').onclick = closeModal;
  $('#ps').onclick = guard(async () => {
    const body = Object.fromEntries($$('[data-p]').map((i) => [i.dataset.p, i.value]));
    const r = await api(p ? '/api/ct/parties/' + p.id : '/api/ct/parties', { method: p ? 'PUT' : 'POST', body });
    closeModal(); toast('Клиент сохранён'); onSave(r);
  });
}

// ---------- карточка договора ----------
async function ctCard(id) {
  await ctMeta();
  const c = await api('/api/ct/contracts/' + id).catch((e) => { toast(e.message, true); go('ct-list'); });
  if (!c) return;
  const pendingBy = {};
  c.changes.filter((ch) => ch.status === 'pending').forEach((ch) => { const k = ch.block_id || ch.after_block; (pendingBy[k] = pendingBy[k] || []).push(ch); });
  const commentsBy = {};
  c.comments.forEach((cm) => { if (cm.block_id) (commentsBy[cm.block_id] = commentsBy[cm.block_id] || []).push(cm); });
  const canEditText = isLawyer() && ['review', 'draft'].includes(c.status);
  const clauseOf = Object.fromEntries((await api('/api/ct/clauses')).map((cl) => [cl.code, cl]));

  const blk = (b) => {
    const pend = pendingBy[b.id] || [], cms = commentsBy[b.id] || [];
    return `<div class="blk ${b.kind === 'h' ? 'h' : ''} ${pend.length ? 'chg' : ''} ${(b.unfilled || []).length ? 'unf' : ''}" data-b="${esc(b.id)}">
      <span class="lbl">${esc(shortLabel(c.labels[b.id]))}</span>
      ${b.kind === 'table' ? tableHtml(b.rows) : `<span class="tx">${esc(b.text)}</span>`}
      <span class="tools">${canEditText ? `<button data-edit="${esc(b.id)}">✎ править</button>` : ''}
        ${canEditText && b.clause && clauseOf[b.clause] ? `<button data-var="${esc(b.id)}" data-code="${esc(b.clause)}">⇄ вариант</button>` : ''}
        <button data-cm="${esc(b.id)}">💬</button></span>
      ${pend.length || cms.length ? `<div class="marks">${pend.length ? `⚑ правок: ${pend.length}` : ''} ${cms.length ? `💬 ${cms.length}` : ''}</div>` : ''}
    </div>`;
  };
  const p = c.party || {}, co = c.company || {};
  const total = (c.items || []).reduce((s, i) => s + i.amount, 0);
  const steps = ['draft', 'client', 'review', 'agreed', 'signing', 'signed'];
  const cur = c.status === 'client_word' ? 'client' : c.status;
  $('#main').innerHTML = `
    <div class="top"><button class="btn" id="back">← Договоры</button><h1>Договор № ${esc(c.number || '—')}</h1>${ctBadge(c.status)}
      <span class="muted">версия ${c.version}</span><div class="grow"></div>
      <a class="btn" href="/api/ct/contracts/${id}/word">⬇ Word</a><a class="btn" target="_blank" href="/api/ct/contracts/${id}/pdf">PDF</a></div>
    ${c.status !== 'cancelled' ? `<div class="steps">${steps.map((s, i) => `<span class="${s === cur ? 'on' : steps.indexOf(cur) > i ? 'done' : ''}">${esc(CT.statuses[s])}</span>`).join('')}</div>` : ''}
    ${c.missing.length && c.status === 'draft' ? `<div class="banner">Не хватает данных: ${esc(c.missing.join(', '))}</div>` : ''}
    ${c.unfilled.length ? `<div class="banner">В тексте остались незаполненные метки (подсвечены красным): ${esc(c.unfilled.join(', '))}. Проверьте шаблон или поля договора.</div>` : ''}
    ${c.status === 'client_word' ? `<div class="banner">Клиент работает с Word-версией v${c.word_version}. Правки в портале закрыты. Когда клиент пришлёт файл — загрузите его: система сама найдёт отличия.</div>` : ''}
    <div class="ct">
      <div class="paper with-lbl" id="paper">${c.blocks.map(blk).join('') || '<div class="muted">Текст ещё не собран — выберите шаблон</div>'}</div>
      <div class="ct-side">
        <div class="card"><div class="kv">
          <div>Поставщик</div><div>${esc(co.name || '—')}</div><div>Клиент</div><div>${esc(p.name || '—')}<br><span class="small muted">БИН ${esc(p.bin || '')}</span></div>
          <div>Дата</div><div>${dateRu(c.date)}${c.fields.valid_until ? ' · до ' + dateRu(c.fields.valid_until) : ''}</div>
          <div>Сумма</div><div>${money(total)} тенге</div><div>Шаблон</div><div>${esc(c.template?.name || '—')} (v${c.template_version || '—'})</div>
          <div>Сейлз</div><div>${esc(c.created_by)}</div></div>
          <div class="actions" id="acts" style="position:static;padding-bottom:0"></div></div>
        <div class="tabs" id="ctTabs"></div><div id="ctTab"></div>
      </div>
    </div>`;
  $('#back').onclick = () => go('ct-list');

  // действия по статусу
  const A = [];
  const s = c.status;
  if (s === 'draft' && isSales()) A.push(['edit', 'Изменить стороны и услуги'], ['send', '→ Отправить клиенту', 'primary'], ['wordClient', 'Word для клиента']);
  if (['client', 'client_word'].includes(s)) A.push(['upload', '⬆ Загрузить Word от клиента', s === 'client_word' ? 'primary' : ''], ['toReview', 'Передать юристу']);
  if (s === 'client' && isSales()) A.push(['wordClient', 'Word для клиента']);
  if (s === 'review' && isLawyer()) {
    if (c.pending) A.push(['acceptAll', 'Принять все без конфликтов']);
    A.push(['approve', '✔ Согласовать', 'green'], ['returnClient', '↩ Вернуть клиенту']);
  }
  if (s === 'review') A.push(['upload', '⬆ Загрузить Word от клиента']);
  if (s === 'agreed') { A.push(['signing', '→ На подписание', 'primary']); if (isLawyer()) A.push(['reopen', 'Вернуть на проверку']); }
  if (s === 'signing') A.push(['signed', '✔ Подписан (загрузить файл)', 'green']);
  if (s === 'signed' && c.signed_path) A.push(['signedFile', '📄 Подписанный файл']);
  if (!['signed', 'cancelled'].includes(s)) A.push(['cancel', 'Отменить', 'red']);
  $('#acts').innerHTML = A.map(([k, l, cls]) => `<button class="btn sm ${cls || ''}" data-a="${k}">${l}</button>`).join('');
  const status = (action, comment = '') => api(`/api/ct/contracts/${id}/status`, { method: 'POST', body: { action, comment } });
  const handlers = {
    edit: () => go('ct-edit', id),
    send: () => sendModal(c),
    wordClient: () => { if (confirm('Скачать Word для отправки клиенту? Правки в портале закроются, пока вы не загрузите файл клиента обратно.')) { download(`/api/ct/contracts/${id}/word?for_client=1`); setTimeout(() => ctCard(id), 800); } },
    upload: () => uploadModal(c),
    toReview: async () => { await status('to_review'); toast('Передано юристу'); ctCard(id); },
    acceptAll: async () => { const r = await api(`/api/ct/contracts/${id}/accept-all`, { method: 'POST' }); toast(`Принято правок: ${r.accepted}`); ctCard(id); },
    approve: async () => { await status('approve'); toast('Договор согласован'); ctCard(id); },
    returnClient: () => textModal('Вернуть клиенту', 'Сообщение клиенту (увидит в портале)', '', async (t) => { await status('return_client', t); toast('Договор снова у клиента'); ctCard(id); }),
    reopen: async () => { await status('reopen'); ctCard(id); },
    signing: async () => { await status('signing'); toast('Скачайте PDF и загрузите его в ЭДО MyBPO на подписание'); download(`/api/ct/contracts/${id}/pdf`); ctCard(id); },
    signed: () => signedModal(id),
    signedFile: () => download(`/api/ct/contracts/${id}/signed-file`),
    cancel: async () => { const r = prompt('Причина отмены:', ''); if (r === null) return; await status('cancel', r); ctCard(id); },
  };
  $$('#acts [data-a]').forEach((b) => (b.onclick = guard(handlers[b.dataset.a])));

  // инструменты абзацев
  $$('[data-edit]').forEach((b) => (b.onclick = () => {
    const bl = c.blocks.find((x) => x.id === b.dataset.edit);
    textModal('Править ' + (c.labels[bl.id] || ''), bl.kind === 'table' ? 'Строки таблицы, ячейки через «|»' : 'Текст абзаца', bl.text, async (t) => {
      await api(`/api/ct/contracts/${id}/blocks/${bl.id}`, { method: 'POST', body: { text: t } }); toast('Сохранено — новая версия'); ctCard(id);
    }, true);
  }));
  $$('[data-var]').forEach((b) => (b.onclick = () => {
    const cl = clauseOf[b.dataset.code];
    modal(`<h2>${esc(cl.title)}: вариант из библиотеки</h2>${cl.variants.map((v, i) => `<div class="chg-card"><div class="hd"><b>${esc(v.name)}</b><div class="grow"></div><button class="btn sm primary" data-i="${i}">Подставить</button></div><div class="small">${esc(v.text)}</div></div>`).join('')}
      <div class="actions"><button class="btn" id="vc">Закрыть</button></div>`);
    $('#vc').onclick = closeModal;
    $$('#modal [data-i]').forEach((x) => (x.onclick = guard(async () => {
      await api(`/api/ct/contracts/${id}/blocks/${b.dataset.var}`, { method: 'POST', body: { code: cl.code, index: +x.dataset.i } }); closeModal(); toast('Вариант подставлен'); ctCard(id);
    })));
  }));
  $$('[data-cm]').forEach((b) => (b.onclick = () => { CT_TAB = 'comments'; renderTab(b.dataset.cm); }));

  // правая панель
  const tabs = { changes: `Правки${c.pending ? ' (' + c.pending + ')' : ''}`, comments: `Комментарии${c.comments.length ? ' (' + c.comments.length + ')' : ''}`, client: 'Клиент', versions: 'Версии', log: 'История' };
  function renderTab(focusBlock) {
    $('#ctTabs').innerHTML = Object.entries(tabs).map(([k, v]) => `<button data-t="${k}" class="${k === CT_TAB ? 'active' : ''}">${v}</button>`).join('');
    $$('#ctTabs button').forEach((b) => (b.onclick = () => { CT_TAB = b.dataset.t; renderTab(); }));
    $$('.blk.sel').forEach((x) => x.classList.remove('sel'));
    ({ changes: tabChanges, comments: tabComments, client: tabClient, versions: tabVersions, log: tabLog })[CT_TAB](focusBlock);
  }
  const jump = (bid) => { const el = $(`.blk[data-b="${CSS.escape(bid || '')}"]`); if (el) { $$('.blk.sel').forEach((x) => x.classList.remove('sel')); el.classList.add('sel'); el.scrollIntoView({ behavior: 'smooth', block: 'center' }); } };

  function changeCard(ch) {
    const can = isLawyer() && c.status === 'review' && ch.status === 'pending';
    return `<div class="chg-card ${ch.status}" data-ch="${ch.id}">
      <div class="hd"><b>${esc(KINDS_CH[ch.kind])}</b> <a href="#" data-jump="${esc(ch.block_id || ch.after_block || '')}">${esc(ch.label)}</a>
        ${ctBadge(ch.status)}<div class="grow"></div><span class="small muted">${esc(SOURCES[ch.source] || ch.source)} · ${esc(ch.author)} · ${esc(ch.ts.slice(5, 16))}</span></div>
      ${ch.conflict ? '<div class="tag conf">⚠ Конфликт: абзац изменился после версии, с которой работал автор</div> ' : ''}
      ${(ch.risks || []).map((r) => `<span class="tag risk">${esc(r)}</span>`).join(' ')} ${(ch.fields || []).map((f) => `<span class="tag field">${esc(f)}</span>`).join(' ')}
      <div class="diff" style="margin-top:6px">${ch.kind === 'delete' ? `<del>${esc(ch.old_text)}</del>` : segHtml(ch.diff)}</div>
      ${ch.decision ? `<div class="small" style="margin-top:5px"><b>${esc(ch.decided_by)}:</b> ${esc(ch.decision)}</div>` : ''}
      ${can ? `<div class="actions" style="position:static;padding:8px 0 0"><button class="btn sm green" data-acc="${ch.id}">Принять</button>
        <button class="btn sm" data-cnt="${ch.id}">Своя формулировка</button><button class="btn sm red" data-rej="${ch.id}">Отклонить</button></div>` : ''}
    </div>`;
  }
  function tabChanges() {
    const pend = c.changes.filter((ch) => ch.status === 'pending'), done = c.changes.filter((ch) => !['pending', 'superseded'].includes(ch.status));
    const risky = pend.filter((ch) => (ch.risks || []).length).length;
    $('#ctTab').innerHTML = `${pend.length ? `<p class="hint">Ждут решения: ${pend.length}${risky ? ` · в важных пунктах: <b style="color:var(--red)">${risky}</b>` : ''}. Красные метки — пункты об ответственности, оплате, сроках, расторжении и спорах: проверьте их внимательно.</p>` : '<p class="hint">Новых правок нет.</p>'}
      ${pend.map(changeCard).join('')}${done.length ? `<h3 style="margin-top:14px">Рассмотренные</h3>${done.map(changeCard).join('')}` : ''}`;
    $$('#ctTab [data-jump]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); jump(a.dataset.jump); }));
    $$('#ctTab [data-acc]').forEach((b) => (b.onclick = guard(async () => { await api(`/api/ct/contracts/${id}/changes/${b.dataset.acc}`, { method: 'POST', body: { action: 'accept' } }); toast('Принято'); ctCard(id); })));
    $$('#ctTab [data-rej]').forEach((b) => (b.onclick = () => textModal('Отклонить правку', 'Причина (клиент увидит её в портале)', '', async (t) => {
      await api(`/api/ct/contracts/${id}/changes/${b.dataset.rej}`, { method: 'POST', body: { action: 'reject', comment: t } }); toast('Отклонено'); ctCard(id); })));
    $$('#ctTab [data-cnt]').forEach((b) => (b.onclick = () => {
      const ch = c.changes.find((x) => x.id === +b.dataset.cnt);
      modal(`<h2>Своя формулировка: ${esc(ch.label)}</h2><div class="diff">${segHtml(ch.diff)}</div><br>
        <label class="f">Редакция юриста<textarea class="in" id="ct1" rows="6">${esc(ch.new_text || ch.old_text)}</textarea></label><br>
        <label class="f">Комментарий для клиента<input class="in" id="ct2" placeholder="почему так"></label>
        <div class="actions"><button class="btn" id="cc">Отмена</button><button class="btn primary" id="cs">Сохранить</button></div>`);
      $('#cc').onclick = closeModal;
      $('#cs').onclick = guard(async () => { await api(`/api/ct/contracts/${id}/changes/${ch.id}`, { method: 'POST', body: { action: 'counter', text: $('#ct1').value, comment: $('#ct2').value } }); closeModal(); toast('Сохранено — новая версия'); ctCard(id); });
    }));
  }
  function tabComments(focusBlock) {
    const list = focusBlock ? c.comments.filter((cm) => cm.block_id === focusBlock) : c.comments;
    if (focusBlock) jump(focusBlock);
    $('#ctTab').innerHTML = `${focusBlock ? `<p class="hint">К абзацу «${esc(c.labels[focusBlock] || '')}» · <a href="#" id="allCm">все комментарии</a></p>` : ''}
      ${list.map((cm) => `<div class="cmt ${cm.role} ${cm.internal ? 'internal' : ''}"><div class="who">${esc(cm.author)} · ${esc(CT.roles[cm.role] || (cm.role === 'client' ? 'клиент' : cm.role))} · ${esc(cm.ts.slice(5, 16))}${cm.internal ? ' · внутренний' : ''}
        ${cm.block_id ? ` · <a href="#" data-jump="${esc(cm.block_id)}">${esc(c.labels[cm.block_id] || 'абзац')}</a>` : ''}</div>${esc(cm.text)}</div>`).join('') || '<p class="muted">Комментариев нет</p>'}
      <div class="card" style="margin-top:10px"><textarea class="in" id="cmText" rows="3" placeholder="Комментарий${focusBlock ? ' к абзацу' : ' к договору'}"></textarea>
      <label class="check"><input type="checkbox" id="cmInt"> внутренний (клиент не увидит)</label><button class="btn sm primary" id="cmSend">Отправить</button></div>`;
    if ($('#allCm')) $('#allCm').onclick = (e) => { e.preventDefault(); tabComments(); };
    $$('#ctTab [data-jump]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); jump(a.dataset.jump); }));
    $('#cmSend').onclick = guard(async () => { await api(`/api/ct/contracts/${id}/comments`, { method: 'POST', body: { block_id: focusBlock || null, text: $('#cmText').value, internal: $('#cmInt').checked } }); CT_TAB = 'comments'; ctCard(id); });
  }
  async function tabClient() {
    const links = await api(`/api/ct/contracts/${id}/links`);
    $('#ctTab').innerHTML = `<div class="card"><h3>Доступ клиента к порталу</h3>
      ${links.map((l) => `<div style="margin-bottom:10px"><div class="small">${esc(l.client_name || 'Клиент')} · до ${esc(l.expires_at.slice(0, 10))}
        ${l.revoked ? ' · <b>отозвана</b>' : l.expires_at < new Date().toISOString().replace('T', ' ') ? ' · <b>истекла</b>' : ''}${l.last_seen ? ' · заходил ' + esc(l.last_seen.slice(5, 16)) : ' · ещё не открывал'}</div>
        ${l.revoked ? '' : `<div class="linkbox"><input class="in" readonly value="${esc(l.url)}"><button class="btn sm" data-copy="${esc(l.url)}">Копировать</button>${isSales() ? `<button class="btn sm red" data-rev="${esc(l.token)}">Отозвать</button>` : ''}</div>`}</div>`).join('') || '<p class="muted">Ссылок ещё нет. Ссылка создаётся при отправке клиенту.</p>'}
      ${isSales() && c.status !== 'draft' ? '<button class="btn sm" id="newLink">＋ Новая ссылка</button>' : ''}</div>
      <div class="card"><h3>Клиент</h3><div class="kv">${Object.entries(CT.party_fields).map(([k, l]) => `<div>${esc(l)}</div><div>${esc(p[k] || '—')}</div>`).join('')}</div></div>
      ${(c.meta.uploads || []).length ? `<div class="card"><h3>Загруженные Word-файлы</h3>${c.meta.uploads.map((u) => `<div class="small">${esc(u.ts.slice(5, 16))} · ${esc(u.who)} · сравнение с v${u.base_version} · правок: ${u.changes.length}${u.tracked ? ' · режим рецензирования' : ''}</div>`).join('')}</div>` : ''}`;
    $$('[data-copy]').forEach((b) => (b.onclick = () => { navigator.clipboard?.writeText(b.dataset.copy); toast('Ссылка скопирована'); }));
    $$('[data-rev]').forEach((b) => (b.onclick = guard(async () => { if (!confirm('Клиент потеряет доступ по этой ссылке. Отозвать?')) return; await api(`/api/ct/contracts/${id}/links/${b.dataset.rev}`, { method: 'DELETE' }); tabClient(); })));
    if ($('#newLink')) $('#newLink').onclick = () => linkModal(c, false);
  }
  function tabVersions() {
    $('#ctTab').innerHTML = `<div class="card"><div class="grid" style="grid-template-columns:1fr 1fr auto;align-items:end">
      <label class="f">Было<select class="in" id="va">${c.versions.map((v) => `<option value="${v.n}" ${v.n === Math.max(1, c.version - 1) ? 'selected' : ''}>v${v.n}</option>`).join('')}</select></label>
      <label class="f">Стало<select class="in" id="vb">${c.versions.map((v) => `<option value="${v.n}" ${v.n === c.version ? 'selected' : ''}>v${v.n}</option>`).join('')}</select></label>
      <button class="btn sm primary" id="vcmp">Сравнить</button></div><div id="vres" style="margin-top:10px"></div></div>
      <div class="hist card">${c.versions.map((v) => `<div><span class="t">v${v.n} · ${esc(v.ts.slice(5, 16))}</span><span>${esc(v.note)} <span class="muted">${esc(v.who)}</span></span></div>`).join('')}</div>`;
    $('#vcmp').onclick = guard(async () => {
      const d = await api(`/api/ct/contracts/${id}/compare?a=${$('#va').value}&b=${$('#vb').value}`);
      $('#vres').innerHTML = d.map((x) => `<div style="margin-bottom:8px"><div class="small"><b>${esc(KINDS_CH[x.kind])}</b> · ${esc(x.label)}</div><div class="diff">${segHtml(x.diff)}</div></div>`).join('') || '<p class="muted">Отличий нет</p>';
    });
  }
  function tabLog() {
    $('#ctTab').innerHTML = `<div class="card hist">${c.events.map((e) => `<div><span class="t">${esc(e.ts.slice(5, 16))}</span><span><b>${esc(e.action)}</b> <span class="muted">${esc(e.who)}</span>${e.details ? '<br><span class="small muted">' + esc(e.details) + '</span>' : ''}</span></div>`).join('')}</div>`;
  }
  renderTab();
  $$('#ctTab [data-jump]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); jump(a.dataset.jump); }));
}

function textModal(title, label, value, onSave, big = false) {
  modal(`<h2>${esc(title)}</h2><label class="f">${esc(label)}<textarea class="in" id="tmT" rows="${big ? 8 : 4}">${esc(value)}</textarea></label>
    <div class="actions"><button class="btn" id="tmC">Отмена</button><button class="btn primary" id="tmS">Сохранить</button></div>`);
  $('#tmC').onclick = closeModal;
  $('#tmS').onclick = guard(async () => { await onSave($('#tmT').value); closeModal(); });
}

function linkModal(c, isSend) {
  const p = c.party || {};
  modal(`<h2>${isSend ? 'Отправить клиенту' : 'Новая ссылка для клиента'}</h2>
    <p class="hint">Клиент откроет договор по ссылке, сможет комментировать, править текст (правки уйдут юристу) или скачать Word.</p>
    <div class="grid" style="grid-template-columns:1fr 1fr"><label class="f">Кто будет смотреть<input class="in" id="lN" value="${esc(p.contact || '')}"></label>
    <label class="f">E-mail (для справки)<input class="in" id="lE" value="${esc(p.email || '')}"></label>
    <label class="f">Ссылка действует, дней<input class="in" id="lD" type="number" value="14" min="1" max="90"></label></div>
    <div id="lRes"></div><div class="actions"><button class="btn" id="lC">Закрыть</button><button class="btn primary" id="lS">${isSend ? 'Отправить и получить ссылку' : 'Создать ссылку'}</button></div>`);
  $('#lC').onclick = () => { closeModal(); ctCard(c.id); };
  $('#lS').onclick = guard(async () => {
    const body = { client_name: $('#lN').value, email: $('#lE').value, days: +$('#lD').value || 14 };
    const r = await api(`/api/ct/contracts/${c.id}/${isSend ? 'send' : 'links'}`, { method: 'POST', body });
    $('#lRes').innerHTML = `<div class="result ok">Ссылка для клиента — отправьте её в мессенджер или на почту:</div><div class="linkbox" style="margin-top:6px"><input class="in" readonly value="${esc(r.url)}"><button class="btn sm" id="lCopy">Копировать</button></div>`;
    $('#lCopy').onclick = () => { navigator.clipboard?.writeText(r.url); toast('Скопировано'); };
    $('#lS').style.display = 'none';
  });
}
const sendModal = (c) => linkModal(c, true);

function uploadModal(c) {
  modal(`<h2>Word от клиента</h2>
    <p class="hint">Загрузите файл, который прислал клиент. Система определит, с какой версии он правил (метка в файле), найдёт изменённые, добавленные и удалённые абзацы и передаст их юристу. Режим рецензирования Word тоже понимается — с авторами правок.</p>
    <label class="drop" id="upDrop"><input type="file" id="upFile" hidden accept=".docx">📎 Выберите .docx</label>
    <label class="f">Если в файле нет метки — сравнить с версией<select class="in" id="upVer">${c.versions.map((v) => `<option value="${v.n}" ${v.n === (c.word_version || c.version) ? 'selected' : ''}>v${v.n} · ${esc(v.note)}</option>`).join('')}</select></label>
    <div class="actions"><button class="btn" id="upC">Отмена</button></div>`);
  $('#upC').onclick = closeModal;
  $('#upFile').onchange = guard(async () => {
    const fd = new FormData(); fd.append('file', $('#upFile').files[0]); fd.append('version', $('#upVer').value);
    $('#upDrop').textContent = 'Сравниваю…';
    const r = await api(`/api/ct/contracts/${c.id}/upload-word`, { method: 'POST', body: fd });
    closeModal(); toast(`Сравнение с v${r.base_version}: найдено правок ${r.changes}${r.identified ? '' : ' (метки версии в файле не было)'}`);
    CT_TAB = 'changes'; ctCard(c.id);
  });
}

function signedModal(id) {
  modal(`<h2>Договор подписан</h2><p class="hint">Приложите подписанный экземпляр из ЭДО MyBPO (PDF или архив) — он сохранится в карточке. Можно без файла.</p>
    <input type="file" id="sgF" class="in"><div class="actions"><button class="btn" id="sgC">Отмена</button><button class="btn green" id="sgS">Отметить подписанным</button></div>`);
  $('#sgC').onclick = closeModal;
  $('#sgS').onclick = guard(async () => {
    const fd = new FormData(); if ($('#sgF').files[0]) fd.append('file', $('#sgF').files[0]);
    await api(`/api/ct/contracts/${id}/signed`, { method: 'POST', body: fd }); closeModal(); toast('Договор подписан'); ctCard(id);
  });
}

// ---------- клиенты и импорт ----------
async function ctClients() {
  await ctMeta();
  $('#main').innerHTML = `<div class="top"><h1>Клиенты</h1><div class="grow"></div><input class="in" id="q" placeholder="Название или БИН" style="max-width:240px">
    ${isSales() ? '<button class="btn primary" id="imp">⬆ Импорт из Битрикс24</button><button class="btn" id="add">＋ Клиент</button>' : ''}</div>
    <div id="impHist" class="small muted" style="margin-bottom:10px"></div><div id="list"></div>`;
  const hist = await api('/api/ct/imports');
  if (hist.length) $('#impHist').textContent = `Последний импорт: ${hist[0].ts.slice(0, 16)}, ${hist[0].who}, «${hist[0].file_name}» — новых ${hist[0].added}, обновлено ${hist[0].updated}, с ошибками ${hist[0].errors}`;
  if ($('#imp')) { $('#imp').onclick = importModal; $('#add').onclick = () => partyModal(null, () => load()); }
  let t; $('#q').oninput = () => { clearTimeout(t); t = setTimeout(load, 250); };
  async function load() {
    const rows = await api('/api/ct/parties?q=' + encodeURIComponent($('#q').value));
    $('#list').innerHTML = rows.length ? `<table class="list"><thead><tr><th>Клиент</th><th>БИН/ИИН</th><th>Банк</th><th>Подписант</th><th>Контакт</th><th>Источник</th></tr></thead><tbody>
      ${rows.map((p) => `<tr data-id="${p.id}"><td>${esc(p.name)}<div class="small muted">${esc(p.address)}</div></td><td>${esc(p.bin)}</td>
        <td class="small">${esc(p.bank)}<div class="muted">${esc(p.iik)}</div></td><td class="small">${p.signer ? esc(p.signer) : '<span style="color:var(--red)">не указан</span>'}</td>
        <td class="small">${esc(p.contact)}<div class="muted">${esc(p.phone)} ${esc(p.email)}</div></td><td class="small muted">${p.source === 'bitrix24' ? 'Битрикс24' : 'вручную'}</td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">Клиентов пока нет. Выгрузите компании из Битрикс24 (CRM → Компании → ⚙ → Экспорт в Excel/CSV) и загрузите сюда.</div>';
    $$('#list tr[data-id]').forEach((tr) => (tr.onclick = () => { if (!isSales()) return; const pp = rows.find((x) => x.id === +tr.dataset.id); partyModal(pp, () => load()); }));
  }
  await guard(load)();
}

function importModal() {
  modal(`<h2>Импорт клиентов из Битрикс24</h2>
    <p class="hint">В Битрикс24: CRM → Компании → ⚙ (настройки списка) → Экспорт в Excel или CSV. Загрузите файл — сначала покажем, что будет добавлено и обновлено. Совпадение ищется по БИН/ИИН: существующие клиенты обновляются, дубли не создаются.</p>
    <label class="drop" id="imDrop"><input type="file" id="imFile" hidden accept=".xlsx,.csv,.txt">📎 Выберите файл .xlsx или .csv</label><div id="imRes"></div>`);
  $('#modal').classList.add('wide');
  let prev = null;
  const show = (r) => {
    prev = r;
    $('#imRes').innerHTML = `<h3>Столбцы файла «${esc(r.file_name)}»</h3><table class="map">${Object.entries(r.fields).map(([k, l]) => `<tr><td>${esc(l)}${['bin', 'name'].includes(k) ? ' *' : ''}</td><td><select class="in" data-m="${k}"><option value="">— не загружать —</option>
      ${r.columns.map((col) => `<option ${r.mapping[k] === col ? 'selected' : ''}>${esc(col)}</option>`).join('')}</select></td></tr>`).join('')}</table>
      <p><b>Новых: ${r.new.length}</b> · обновится: ${r.updated.length} · <span style="color:${r.errors.length ? 'var(--red)' : 'inherit'}">с ошибками: ${r.errors.length}</span> (не загрузятся)</p>
      ${r.errors.length ? `<table class="list small"><thead><tr><th>Строка</th><th>Клиент</th><th>Что не так</th></tr></thead><tbody>${r.errors.slice(0, 50).map((e) => `<tr><td>${e.row}</td><td>${esc(e.name)} ${esc(e.bin)}</td><td style="color:var(--red)">${esc(e.errors.join('; '))}</td></tr>`).join('')}</tbody></table>` : ''}
      <div class="actions"><button class="btn" id="imC">Отмена</button><button class="btn" id="imRe">Пересчитать</button><button class="btn primary" id="imGo" ${r.new.length + r.updated.length ? '' : 'disabled'}>Загрузить ${r.new.length + r.updated.length}</button></div>`;
    $('#imC').onclick = closeModal;
    const mapping = () => Object.fromEntries($$('[data-m]').filter((s) => s.value).map((s) => [s.dataset.m, s.value]));
    $('#imRe').onclick = guard(async () => { const fd = new FormData(); fd.append('token', prev.token); fd.append('mapping', JSON.stringify(mapping())); show(await api('/api/ct/import/preview', { method: 'POST', body: fd })); });
    $$('[data-m]').forEach((s) => (s.onchange = () => $('#imRe').click()));
    $('#imGo').onclick = guard(async () => { const x = await api('/api/ct/import/commit', { method: 'POST', body: { token: prev.token, mapping: mapping() } }); closeModal(); toast(`Добавлено: ${x.added}, обновлено: ${x.updated}`); ctClients(); });
  };
  $('#imFile').onchange = guard(async () => { const fd = new FormData(); fd.append('file', $('#imFile').files[0]); $('#imDrop').textContent = 'Читаю файл…'; show(await api('/api/ct/import/preview', { method: 'POST', body: fd })); $('#imDrop').textContent = '📎 Выбрать другой файл'; });
}

// ---------- справочники ----------
async function ctDirs() {
  await ctMeta();
  const tabs = { companies: 'Компании группы', services: 'Услуги', templates: 'Шаблоны', clauses: 'Библиотека пунктов' };
  $('#main').innerHTML = `<div class="top"><h1>Справочники договоров</h1></div><div class="tabs">${Object.entries(tabs).map(([k, v]) => `<button data-t="${k}" class="${k === DIR_TAB ? 'active' : ''}">${v}</button>`).join('')}</div><div id="tab"></div>`;
  $$('.tabs button').forEach((b) => (b.onclick = () => { DIR_TAB = b.dataset.t; ctDirs(); }));
  await guard({ companies: dirCompanies, services: dirServices, templates: dirTemplates, clauses: dirClauses }[DIR_TAB])();
}
const ro = () => (ME.role === 'admin' ? '' : '<p class="hint">Изменяет администратор.</p>');

async function dirCompanies() {
  const rows = await api('/api/ct/companies');
  const F = [['name', 'Наименование'], ['bin', 'БИН'], ['address', 'Юридический адрес'], ['city', 'Город для договора'], ['bank', 'Банк'], ['bik', 'БИК'], ['iik', 'ИИК'],
    ['signer', 'Подписант (род. падеж: «директора Абенова Д.К.»)'], ['basis', 'Основание («Устава»)'], ['phone', 'Телефон'], ['email', 'E-mail'],
    ['number_prefix', 'Префикс номера ({ГГ} — год)'], ['number_next', 'Следующий номер']];
  $('#tab').innerHTML = `${ro()}<table class="list"><thead><tr><th>Компания</th><th>БИН</th><th>Подписант</th><th>Нумерация</th></tr></thead><tbody>
    ${rows.map((c) => `<tr data-id="${c.id}"><td>${esc(c.name)}</td><td>${esc(c.bin)}</td><td class="small">${esc(c.signer)}</td><td class="small">${esc(c.number_prefix)}${c.number_next}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">Пусто</td></tr>'}</tbody></table>
    ${ME.role === 'admin' ? '<div class="actions"><button class="btn primary" id="addC">＋ Компания</button></div>' : ''}`;
  const edit = (c) => {
    const v = c || { basis: 'Устава', city: 'г. Алматы', number_next: 1 };
    modal(`<h2>${c ? 'Компания группы' : 'Новая компания группы'}</h2><div class="grid" style="grid-template-columns:1fr 1fr">${F.map(([k, l]) => `<label class="f ${['name', 'address', 'signer'].includes(k) ? 'full' : ''}">${l}<input class="in" data-c="${k}" value="${esc(v[k] ?? '')}"></label>`).join('')}</div>
      <div class="actions"><button class="btn" id="x1">Отмена</button><button class="btn primary" id="x2">Сохранить</button></div>`);
    $('#x1').onclick = closeModal;
    $('#x2').onclick = guard(async () => { const body = Object.fromEntries($$('[data-c]').map((i) => [i.dataset.c, i.value])); await api(c ? '/api/ct/companies/' + c.id : '/api/ct/companies', { method: c ? 'PUT' : 'POST', body }); closeModal(); dirCompanies(); });
  };
  if (ME.role === 'admin') { $('#addC').onclick = () => edit(); $$('#tab tr[data-id]').forEach((tr) => (tr.onclick = () => edit(rows.find((x) => x.id === +tr.dataset.id)))); }
}

async function dirServices() {
  const [rows, comps] = await Promise.all([api('/api/ct/services'), api('/api/ct/companies')]);
  $('#tab').innerHTML = `${ro()}<table class="list"><thead><tr><th>Услуга</th><th>Ед.</th><th class="num">Цена</th><th>НДС</th><th>Компании</th></tr></thead><tbody>
    ${rows.map((s) => `<tr data-id="${s.id}"><td>${esc(s.name)}<div class="small muted">${esc(s.description)}</div></td><td>${esc(s.unit)}</td><td class="num">${money(s.price)}</td><td>${s.vat_rate ?? 'без НДС'}${s.vat_rate != null ? '%' : ''}</td>
      <td class="small">${(s.company_ids || []).map((i) => esc(comps.find((c) => c.id === i)?.name || '')).join(', ') || 'все'}</td></tr>`).join('') || '<tr><td colspan="5" class="muted">Пусто</td></tr>'}</tbody></table>
    ${ME.role === 'admin' ? '<div class="actions"><button class="btn primary" id="addS">＋ Услуга</button></div>' : ''}`;
  const edit = (s) => {
    const v = s || { unit: 'усл.', vat_rate: 16, company_ids: [] };
    modal(`<h2>${s ? 'Услуга' : 'Новая услуга'}</h2><div class="grid" style="grid-template-columns:1fr 1fr">
      <label class="f full">Наименование<input class="in" id="s1" value="${esc(v.name || '')}"></label><label class="f full">Описание<input class="in" id="s2" value="${esc(v.description || '')}"></label>
      <label class="f">Ед. изм.<input class="in" id="s3" value="${esc(v.unit)}"></label><label class="f">Цена, тенге<input class="in" id="s4" value="${esc(v.price ?? '')}"></label>
      <label class="f">НДС<select class="in" id="s5">${[['', 'без НДС'], [16, '16%'], [12, '12%'], [0, '0%']].map(([x, l]) => `<option value="${x}" ${String(v.vat_rate ?? '') === String(x) ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
      <div class="f full">Оказывают компании (пусто — все):<br>${comps.map((c) => `<label class="check"><input type="checkbox" data-co="${c.id}" ${(v.company_ids || []).includes(c.id) ? 'checked' : ''}> ${esc(c.name)}</label>`).join('')}</div></div>
      <div class="actions"><button class="btn" id="x1">Отмена</button>${s ? '<button class="btn red" id="x3">Удалить</button>' : ''}<button class="btn primary" id="x2">Сохранить</button></div>`);
    $('#x1').onclick = closeModal;
    if ($('#x3')) $('#x3').onclick = guard(async () => { if (confirm('Удалить услугу?')) { await api('/api/ct/services/' + s.id, { method: 'DELETE' }); closeModal(); dirServices(); } });
    $('#x2').onclick = guard(async () => {
      const body = { name: $('#s1').value, description: $('#s2').value, unit: $('#s3').value, price: $('#s4').value, vat_rate: $('#s5').value, company_ids: $$('[data-co]').filter((x) => x.checked).map((x) => +x.dataset.co) };
      await api(s ? '/api/ct/services/' + s.id : '/api/ct/services', { method: s ? 'PUT' : 'POST', body }); closeModal(); dirServices();
    });
  };
  if (ME.role === 'admin') { $('#addS').onclick = () => edit(); $$('#tab tr[data-id]').forEach((tr) => (tr.onclick = () => edit(rows.find((x) => x.id === +tr.dataset.id)))); }
}

async function dirTemplates() {
  const [rows, comps] = await Promise.all([api('/api/ct/templates?all=1'), api('/api/ct/companies')]);
  $('#tab').innerHTML = `${ro()}<div class="card"><p class="hint">Шаблон — обычный документ Word (.docx). В местах, которые заполняются, ставятся метки в двойных фигурных скобках.
    Таблица услуг — меткой <code>{{услуги.таблица}}</code> в отдельном абзаце. Пункт из библиотеки — <code>{{пункт.код}}</code> отдельным абзацем.
    <a href="/api/ct/template-sample">Скачать образец шаблона</a> · <a href="#" id="phList">все метки</a></p></div>
    <table class="list"><thead><tr><th>Шаблон</th><th>Версия</th><th>Компания</th><th>Метки</th><th></th></tr></thead><tbody>
    ${rows.map((t) => `<tr style="${t.active ? '' : 'opacity:.5'}"><td>${esc(t.name)}${t.active ? '' : ' <span class="small">(старая версия)</span>'}</td><td>v${t.version}</td>
      <td class="small">${esc(comps.find((c) => c.id === t.company_id)?.name || 'все')}</td><td class="small muted">${t.placeholders.length}</td>
      <td><a class="btn sm" href="/api/ct/templates/${t.id}/file">⬇</a>${ME.role === 'admin' && t.active ? ` <button class="btn sm" data-nv="${t.id}">Новая версия</button>` : ''}</td></tr>`).join('')}</tbody></table>
    ${ME.role === 'admin' ? `<div class="card" style="margin-top:14px"><h3 id="tplH">Загрузить шаблон</h3><div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(220px,1fr))">
      <label class="f">Название<input class="in" id="tN"></label><label class="f">Компания<select class="in" id="tC"><option value="">все компании</option>${comps.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}</select></label>
      <label class="f">Файл .docx<input class="in" type="file" id="tF" accept=".docx"></label></div><input type="hidden" id="tId">
      <div class="actions"><button class="btn primary" id="tUp">Загрузить</button></div><div id="tRes"></div></div>` : ''}`;
  $('#phList').onclick = (e) => { e.preventDefault(); modal(`<h2>Метки шаблона</h2><table class="list small">${Object.entries(CT.placeholders).map(([k, v]) => `<tr><td><code>{{${esc(k)}}}</code></td><td>${esc(v)}</td></tr>`).join('')}
    <tr><td><code>{{пункт.код}}</code></td><td>Вариант пункта из библиотеки</td></tr></table><div class="actions"><button class="btn" onclick="closeModal()">Закрыть</button></div>`); };
  $$('[data-nv]').forEach((b) => (b.onclick = () => { const t = rows.find((x) => x.id === +b.dataset.nv); $('#tId').value = t.id; $('#tN').value = t.name; $('#tplH').textContent = 'Новая версия: ' + t.name + ' (договоры по старой версии не изменятся)'; $('#tF').focus(); }));
  if ($('#tUp')) $('#tUp').onclick = guard(async () => {
    if (!$('#tF').files[0]) throw new Error('Выберите файл .docx');
    const fd = new FormData(); fd.append('file', $('#tF').files[0]); fd.append('name', $('#tN').value); fd.append('company_id', $('#tC').value); fd.append('template_id', $('#tId').value);
    const r = await api('/api/ct/templates', { method: 'POST', body: fd });
    toast(`Шаблон загружен (версия ${r.version}), меток: ${r.placeholders.length}`);
    await dirTemplates();
    if (r.unknown.length || r.missing_clauses.length) $('#tRes').innerHTML = `<div class="result bad">${r.unknown.length ? 'Неизвестные метки (останутся незаполненными): ' + esc(r.unknown.join(', ')) + '\n' : ''}${r.missing_clauses.length ? 'Нет в библиотеке пунктов: ' + esc(r.missing_clauses.join(', ')) : ''}</div>`;
  });
}

async function dirClauses() {
  const rows = await api('/api/ct/clauses');
  const can = isLawyer();
  $('#tab').innerHTML = `<p class="hint">Согласованные юристом формулировки спорных пунктов. В шаблоне пункт ставится меткой <code>{{пункт.код}}</code>; сейлз выбирает вариант при сборке, юрист может заменить его на проверке.${can ? '' : ' Изменяет юрист.'}</p>
    ${rows.map((c) => `<div class="card"><div class="hd" style="display:flex;gap:8px;align-items:center"><h3 style="margin:0">${esc(c.title)}</h3><code class="small">{{пункт.${esc(c.code)}}}</code>
      ${c.category ? `<span class="tag risk">${esc(c.category)}</span>` : ''}<div class="grow" style="flex:1"></div>${can ? `<button class="btn sm" data-e="${c.id}">Изменить</button>` : ''}</div>
      ${c.variants.map((v, i) => `<div class="small" style="margin-top:6px"><b>${i + 1}. ${esc(v.name)}</b><br>${esc(v.text)}</div>`).join('')}</div>`).join('')}
    ${can ? '<div class="actions"><button class="btn primary" id="addCl">＋ Пункт</button></div>' : ''}`;
  const edit = (c) => {
    const v = c || { variants: [{ name: '', text: '' }] };
    const varRow = (x = {}) => `<div class="card" style="padding:8px" data-v><input class="in" data-vn placeholder="Название варианта" value="${esc(x.name || '')}" style="margin-bottom:4px"><textarea class="in" data-vt rows="3" placeholder="Текст пункта">${esc(x.text || '')}</textarea></div>`;
    modal(`<h2>${c ? 'Пункт библиотеки' : 'Новый пункт'}</h2><div class="grid" style="grid-template-columns:1fr 1fr 1fr">
      <label class="f">Код (для метки)<input class="in" id="k1" value="${esc(v.code || '')}" ${c ? 'readonly' : ''}></label><label class="f">Название<input class="in" id="k2" value="${esc(v.title || '')}"></label>
      <label class="f">Категория риска<select class="in" id="k3"><option value="">—</option>${CT.risks.map((r) => `<option ${v.category === r ? 'selected' : ''}>${r}</option>`).join('')}</select></label></div>
      <div id="vars" style="margin-top:10px">${v.variants.map(varRow).join('')}</div><button class="btn sm" id="k4">＋ вариант</button>
      <div class="actions"><button class="btn" id="x1">Отмена</button>${c ? '<button class="btn red" id="x3">Удалить</button>' : ''}<button class="btn primary" id="x2">Сохранить</button></div>`);
    $('#modal').classList.add('wide');
    $('#k4').onclick = () => $('#vars').insertAdjacentHTML('beforeend', varRow());
    $('#x1').onclick = closeModal;
    if ($('#x3')) $('#x3').onclick = guard(async () => { if (confirm('Удалить пункт? В шаблонах метка останется незаполненной.')) { await api('/api/ct/clauses/' + c.id, { method: 'DELETE' }); closeModal(); dirClauses(); } });
    $('#x2').onclick = guard(async () => {
      const body = { code: $('#k1').value, title: $('#k2').value, category: $('#k3').value, variants: $$('[data-v]').map((d) => ({ name: $('[data-vn]', d).value, text: $('[data-vt]', d).value })) };
      await api(c ? '/api/ct/clauses/' + c.id : '/api/ct/clauses', { method: c ? 'PUT' : 'POST', body }); closeModal(); dirClauses();
    });
  };
  if (can) { $('#addCl').onclick = () => edit(); $$('[data-e]').forEach((b) => (b.onclick = () => edit(rows.find((x) => x.id === +b.dataset.e)))); }
}

window.CT_VIEWS = {
  'ct-list': ctList, 'ct-new': () => ctForm(null), 'ct-edit': (id) => ctForm(id), 'ct-card': ctCard,
  'ct-clients': ctClients, 'ct-dirs': ctDirs,
};
