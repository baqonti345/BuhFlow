// ===== Пачки сканов, светофор, госреестры, модули (загружается перед app.js) =====
const LIGHTS = { green: ['🟢', 'Готово'], yellow: ['🟡', 'Посмотреть'], red: ['🔴', 'Ошибка'] };
const lightDot = (d) => (LIGHTS[d.light] ? `<span title="${LIGHTS[d.light][1]}">${LIGHTS[d.light][0]}</span> ` : '');
const FIELD_RU = { number: 'Номер', date: 'Дата', total: 'Сумма', 'seller.bin': 'БИН поставщика', 'buyer.bin': 'БИН покупателя', 'seller.iik': 'ИИК', 'seller.bik': 'БИК' };
const plural = (n, a, b, c) => { const x = n % 100, y = n % 10; return `${n} ${x > 10 && x < 20 ? c : y === 1 ? a : y > 1 && y < 5 ? b : c}`; };
let SCAN = { batch: 0, light: '' };

async function scansView() {
  $('#main').innerHTML = `
    <div class="top"><h1>Сканы</h1><div class="grow"></div>
      <button class="btn" id="pickDir">Выбрать папку</button><button class="btn primary" id="pickFiles">Выбрать файлы</button></div>
    <label class="drop" id="scanDrop"><input type="file" id="scanFiles" multiple hidden accept=".pdf,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp,.xlsx,.docx,.txt">
      Перетащите сюда сканы. Один большой PDF программа сама разделит на документы.</label>
    <input type="file" id="scanDir" webkitdirectory multiple hidden>
    <div id="scanWait"></div><div id="batches"></div><div id="scanDocs"></div>`;
  const send = guard(async (files, name = '') => {
    files = [...files];
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f, f.name));
    if (name) fd.append('name', name);
    $('#scanDrop').textContent = 'Загружаю…';
    try {
      const r = await api('/api/batches', { method: 'POST', body: fd });
      SCAN = { batch: r.id, light: '' };
      toast(`Принято файлов: ${r.files}` + (r.skipped.length ? `, пропущено: ${r.skipped.length} (формат не подходит)` : ''));
    } finally { go('scans'); }
  });
  $('#pickFiles').onclick = () => $('#scanFiles').click();
  $('#pickDir').onclick = () => $('#scanDir').click();
  $('#scanFiles').onchange = (e) => send(e.target.files);
  $('#scanDir').onchange = (e) => send(e.target.files, (e.target.files[0]?.webkitRelativePath || '').split('/')[0]);
  const drop = $('#scanDrop');
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add('over'); };
  drop.ondragleave = () => drop.classList.remove('over');
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove('over'); send(e.dataTransfer.files); };

  async function load() {
    const { items, ai_wait } = await api('/api/batches');
    if (VIEW !== 'scans') return;
    if (!items.some((b) => b.id === SCAN.batch)) SCAN.batch = items[0]?.id || 0;
    $('#scanWait').innerHTML = ai_wait ? `<div class="banner">${esc(ME.ai_name)} не отвечает, распознавание продолжится само, когда он заработает. ${esc(typeof ai_wait === 'string' ? ai_wait : '')}</div>` : '';
    const state = (b) => b.status === 'error' ? `<span style="color:var(--red)">Не удалось разобрать: ${esc(b.error)}</span>`
      : b.status !== 'done' ? `Делю на документы: ${b.pages_done} из ${b.pages_total} стр.`
      : b.waiting ? `Распознаю: осталось ${b.waiting} из ${b.docs}` : 'Готово';
    const part = (b) => b.status !== 'done' ? b.pages_done / (b.pages_total || 1) : (b.docs - b.waiting) / (b.docs || 1);
    $('#batches').innerHTML = items.map((b) => `<div class="card batch ${b.id === SCAN.batch ? 'on' : ''}" data-b="${b.id}">
      <div class="batch-h"><b>${esc(b.name)}</b><span class="muted small">${esc(b.created_at?.slice(0, 16) || '')}</span><span class="grow"></span>
        <span>🟢 ${b.lights.green}</span><span>🟡 ${b.lights.yellow}</span><span>🔴 ${b.lights.red}</span></div>
      <div class="small muted">${state(b)}${b.docs ? ` · ${plural(b.docs, 'документ', 'документа', 'документов')}` : ''}${b.in_1c ? ` · в 1С ${b.in_1c}` : ''}</div>
      ${part(b) < 1 && b.status !== 'error' ? `<div class="bar"><i style="width:${Math.round(100 * part(b))}%"></i></div>` : ''}</div>`).join('')
      || '<div class="empty">Пачек ещё не было</div>';
    $$('#batches [data-b]').forEach((el) => (el.onclick = () => { SCAN = { batch: +el.dataset.b, light: '' }; guard(load)(); }));
    if (!SCAN.batch) { $('#scanDocs').innerHTML = ''; return; }
    const cur = items.find((b) => b.id === SCAN.batch);
    const docs = await api(`/api/documents?batch=${SCAN.batch}&light=${SCAN.light}`);
    if (VIEW !== 'scans') return;
    $('#scanDocs').innerHTML = `<div class="chips" style="margin-bottom:10px">${[['', 'Все', cur.docs], ...Object.entries(LIGHTS).map(([k, v]) => [k, `${v[0]} ${v[1]}`, cur.lights[k]])]
      .map(([k, l, n]) => `<button class="chip ${k === SCAN.light ? 'on' : ''}" data-l="${k}">${l} ${n}</button>`).join('')}</div>
      ${docs.length ? `<table class="list"><thead><tr><th>Документ</th><th>Контрагент</th><th class="num">Сумма</th><th>На что посмотреть</th><th>Статус</th></tr></thead><tbody>${docs.map(scanRow).join('')}</tbody></table>` : '<div class="empty">Документов нет</div>'}`;
    $$('#scanDocs [data-l]').forEach((el) => (el.onclick = () => { SCAN.light = el.dataset.l; guard(load)(); }));
    $$('#scanDocs tr[data-id]').forEach((el) => (el.onclick = () => go('doc', +el.dataset.id)));
  }
  await guard(load)();
  REFRESH = setInterval(() => { if (VIEW === 'scans' && document.visibilityState === 'visible') guard(load)(); }, 4000);
}

function scanRow(d) {
  const data = d.data || {}, party = ((ME.incoming || []).includes(d.kind) ? data.seller : data.buyer) || {};
  const why = d.error ? [d.error] : d.checks?.reasons || [];
  return `<tr data-id="${d.id}"><td>${lightDot(d)}<b>${esc(ME.kinds[d.kind] || '')}</b> ${data.number ? '№ ' + esc(data.number) : ''} ${data.date ? 'от ' + dateRu(data.date) : ''}
      <div class="small muted">${esc(d.file_name)}</div></td>
    <td>${esc(party.name || '')}<div class="small muted">${esc(party.bin || '')}</div></td>
    <td class="num">${data.total ? money(data.total) : ''}</td>
    <td class="small">${why.slice(0, 3).map(esc).join('<br>')}${why.length > 3 ? `<br><span class="muted">и ещё ${why.length - 3}</span>` : ''}</td>
    <td>${badge(d.status)}</td></tr>`;
}

// блок светофора в карточке документа
function lightCard(d) {
  if (!d.light) return '';
  const ch = d.checks || {}, fields = Object.entries(ch.fields || {}).filter(([k]) => FIELD_RU[k]);
  const show = (v) => (v === null || v === undefined || v === '' ? '—' : esc(v));
  const said = { ok: '✅ подтверждено', doubt: '❔ нет подтверждения', conflict: '⚠️ расходится' };
  const r = d.registry, shown = new Set((d.issues || []).map((i) => i.text));   // ошибки и предупреждения показаны ниже
  return `<div class="card light-${d.light}"><h3>${LIGHTS[d.light][0]} ${LIGHTS[d.light][1]}</h3>
    ${(ch.reasons || []).filter((x) => !shown.has(x)).map((x) => `<div class="small">• ${esc(x)}</div>`).join('')}
    ${d.light === 'green' ? '<div class="small">Все главные поля подтверждены дважды.</div>' : ''}
    ${fields.length ? `<details><summary class="small">Как проверены поля</summary><table class="checks">
      <tr><th>Поле</th><th>Прочитано</th><th>Алгоритм видит</th><th>Итог</th></tr>
      ${fields.map(([k, c]) => `<tr><td>${FIELD_RU[k]}</td><td>${show(c.value)}</td><td>${c.status === 'ok' ? 'то же' : show(c.alt)}</td><td>${said[c.status] || ''}${c.by?.length && c.status === 'ok' ? `<div class="muted">${esc(c.by.join(', '))}</div>` : ''}</td></tr>`).join('')}</table></details>` : ''}
    ${r ? `<div class="small" style="margin-top:6px">Госреестр: ${esc([r.name, r.status].filter(Boolean).join(' · ') || r.error || 'не найден')}</div>` : ''}
    ${ME.registry_on && !['sent', 'posted'].includes(d.status) ? '<button class="btn sm" id="regBtn" style="margin-top:8px">Проверить в госреестре</button>' : ''}</div>`;
}
function bindLight(d) {
  if ($('#regBtn')) $('#regBtn').onclick = guard(async () => { await api(`/api/documents/${d.id}/registry`, { method: 'POST' }); docView(d.id); });
}

// ---------- настройки ----------
async function tabScan() {
  $('#tab').innerHTML = `<div class="card"><h2>Чтение сканов</h2><div id="ocrState" class="hint">Проверяю…</div>
      <p class="hint">Текст со скана читает Tesseract, поля заполняет ${esc(ME.ai_name)}, затем программа сверяет оба ответа и контрольные цифры БИН, ИИН и ИИК.</p>
      <h3>Светофор</h3>${form('rules', [['auto_green', 'Зелёные документы сразу отправлять в 1С (непроведёнными)', 'check']])}${saveBtn('rules')}</div>
    <div class="card"><h2>Обучение на правках</h2><div id="learn" class="hint">Загружаю…</div></div>`;
  $('#save').onclick = guard(() => saveSection('rules'));
  api('/api/test/ocr', { method: 'POST' }).then((r) => { if ($('#ocrState')) $('#ocrState').innerHTML = `<div class="result ${r.ok ? 'ok' : 'bad'}">${esc(r.message)}</div>`; });
  const s = await api('/api/learning');
  if (!$('#learn')) return;
  $('#learn').innerHTML = !s.docs ? `Пока нечему учиться. Когда вы одобряете документ, ${esc(ME.ai_name)} запоминает ваши исправления и реквизиты контрагента и учитывает их в его следующих документах.`
    : `<p>Проверено человеком: <b>${s.docs}</b>, из них без единой правки: <b>${s.clean}</b>.${s.clean_new !== null ? ` Без правок в старой половине ${s.clean_old}%, в новой ${s.clean_new}%.` : ''}</p>
      ${s.fields.length ? `<table class="checks"><tr><th>Поле</th><th>Исправлено раз</th><th>Верно сразу</th></tr>${s.fields.map((f) => `<tr><td>${esc(f.field)}</td><td>${f.fixed}</td><td>${f.accuracy}%</td></tr>`).join('')}</table>` : ''}`;
}
function tabRegistry() {
  $('#tab').innerHTML = `<div class="card"><h2>Госреестры</h2>
    <p class="hint">По БИН/ИИН контрагента программа сверяет название и статус. Наружу уходит только БИН/ИИН. Ключ eGov бесплатно выдают в личном кабинете <a href="https://data.egov.kz" target="_blank" rel="noopener">data.egov.kz</a>, там есть юрлица, но нет ИП. Токен КГД выдаёт Комитет государственных доходов. Чей это ИИК, открытые сервисы не сообщают: счёт проверяется контрольными цифрами, кодом банка и счетами контрагента в 1С.</p>
    ${form('registry', [['egov_enabled', 'Проверять в eGov', 'check'], ['egov_key', 'Ключ data.egov.kz', 'password'],
      ['kgd_enabled', 'Проверять в КГД', 'check'], ['kgd_token', 'Токен КГД (X-Portal-Token)', 'password'], ['kgd_url', 'Адрес портала КГД'], ['cache_days', 'Помнить ответ, дней', 'number']])}
    ${saveBtn('registry', '<button class="btn" id="test">Проверить связь</button>')}</div>`;
  $('#save').onclick = guard(() => saveSection('registry'));
  $('#test').onclick = guard(async () => { await saveSection('registry'); showResult(await api('/api/test/registry', { method: 'POST' })); });
}
function tabModules() {
  $('#tab').innerHTML = `<div class="card"><h2>Модули</h2><p class="hint">Выключенные разделы скрыты, их данные сохраняются.</p>
    ${form('modules', [['contracts', 'Договоры', 'check'], ['chat', 'Чат с ' + ME.ai_name, 'check'], ['mail', 'Документы из почты', 'check'], ['invoice_out', 'Счета клиентам', 'check']])}
    ${saveBtn('modules')}</div>`;
  $('#save').onclick = guard(async () => { await saveSection('modules'); location.reload(); });
}

// прячет выключенные разделы
function applyModules() {
  $$('[data-mod]').forEach((el) => { if (!ME.modules[el.dataset.mod]) el.remove(); });
  $$('.ai-name').forEach((el) => (el.textContent = ME.ai_name));
}
