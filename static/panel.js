'use strict';

const serviceButtons = [...document.querySelectorAll('[data-service]')];
const SUGGESTIONS = [
  '¿Cuánto suman las facturas de cada mes?',
  '¿Cuánto falta por pagar?',
  '¿Qué facturas pendientes vencen en los próximos 30 días?',
];

const GENERAL_SUGGESTIONS = [
  '¿En qué servicio se gastó más este año?',
  '¿Cuánto falta por pagar en cada servicio?',
  'Compara el gasto de cada mes',
  '¿Qué facturas están vencidas?',
];
const GENERAL = '*';  // clave de su conversación, aparte de las de cada servicio

const canChange = 'canChange' in document.body.dataset;
let current = null;
let invoices = null;      // null mientras carga
let periods = JSON.parse(document.body.dataset.periods);  // servicio -> mes -> [por pagar, total]
let year = '';
let month = '';           // '01' a '12'; '' es todo el año; 'sin', las que no tienen fecha
const chats = new Map();  // servicio -> { turns, draft, pending }

function safeUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null;
  } catch { return null; }
}

/* ---------- Año y mes ---------- */
const NO_DATE = 'sin-fecha';
const monthButtons = [...document.querySelectorAll('[data-month]')];
const thisMonth = () => localToday().slice(0, 7);
const period = () => (month === 'sin' ? NO_DATE : month ? `${year}-${month}` : year);

const isGeneral = () => document.body.dataset.view === 'general';
const talk = () => (isGeneral() ? GENERAL : current);  // conversación a la vista

function periodName(value) {
  if (value === NO_DATE) return 'Sin fecha';
  const [y, m] = value.split('-');
  if (!m) return `Todo ${y}`;
  const name = monthButtons.find((b) => b.dataset.month === m).getAttribute('aria-label');
  return `${name} de ${y}`;
}

// [por pagar, total] de un periodo; sin servicio, suma todos.
function tally(prefix, service) {
  const sum = [0, 0];
  for (const months of service ? [periods[service] || {}] : Object.values(periods)) {
    for (const [key, [pending, total]] of Object.entries(months)) {
      if (key.startsWith(prefix)) { sum[0] += pending; sum[1] += total; }
    }
  }
  return sum;
}

function monthsWithInvoices(service) {
  const found = service ? Object.keys(periods[service] || {}) : Object.values(periods).flatMap(Object.keys);
  return [...new Set(found)].filter((m) => m !== NO_DATE).sort();
}

function yearRange() {
  const years = [...monthsWithInvoices().map((m) => m.slice(0, 4)), thisMonth().slice(0, 4), year].filter(Boolean).sort();
  return [years[0], years.at(-1)];
}

// El mes actual o, si está vacío, el anterior más cercano que tenga facturas.
function latestMonth(service) {
  return monthsWithInvoices(service).filter((m) => m <= thisMonth()).at(-1) || thisMonth();
}

function renderPeriod() {
  const [first, last] = yearRange();
  $('year').textContent = year;
  $('year-back').disabled = year <= first;
  $('year-next').disabled = year >= last;
  const pendingWhere = (test) => monthsWithInvoices().some((m) => test(m.slice(0, 4)) && tally(m)[0]);
  $('year-back').toggleAttribute('data-pending', pendingWhere((y) => y < year));
  $('year-next').toggleAttribute('data-pending', pendingWhere((y) => y > year));
  for (const button of monthButtons) {
    const { month: m } = button.dataset;
    const [pending, total] = tally(m === 'sin' ? NO_DATE : m ? `${year}-${m}` : year);
    button.setAttribute('aria-pressed', String(m === month));
    button.toggleAttribute('data-empty', !total);
    button.toggleAttribute('data-pending', Boolean(m) && pending > 0);
    button.title = total ? `${pending} por pagar de ${total}` : 'Sin facturas';
    if (m === 'sin') button.hidden = !total && month !== 'sin';
  }
  for (const button of serviceButtons) {
    const n = tally(period(), button.dataset.service)[1];  // todas, pagadas o no
    button.querySelector('.count').textContent = n;
    button.toggleAttribute('data-empty', !n);
  }
  $('period-name').textContent = periodName(period());
  $('ask-title').textContent = isGeneral() ? `Pregunta sobre todas las facturas de ${year}` : `Pregunta sobre ${current}`;
}

function selectPeriod(newYear, newMonth) {
  year = newYear;
  month = newMonth;
  renderPeriod();
  showMonth();
  saveHash();
  loadInvoices();
}

function showMonth() {
  monthButtons.find((b) => b.dataset.month === month).scrollIntoView({ block: 'nearest', inline: 'center' });
}

// Al cambiar de año se abre su mes más reciente con facturas.
function changeYear(step) {
  const target = String(+year + step);
  if (!month) return selectPeriod(target, '');
  selectPeriod(target, (monthsWithInvoices().filter((m) => m.startsWith(target)).at(-1) || '').slice(5));
}

function saveHash() {
  history.replaceState(null, '', isGeneral() ? `#general/${year}` : `#${encodeURIComponent(current)}/${period()}`);
}

for (const button of monthButtons) button.onclick = () => selectPeriod(year, button.dataset.month);
$('year-back').onclick = () => changeYear(-1);
$('year-next').onclick = () => changeYear(1);

/* ---------- Lista de facturas ---------- */
let paidTab = false;  // false: pendientes; true: pagadas
const stateButtons = [...document.querySelectorAll('[data-paid]')];

function localToday() {
  const d = new Date();
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
}

function dueNote(inv) {
  if (inv.paid_at) return el('small', { textContent: `Pagada el ${day(inv.paid_at)}` });
  if (!/^\d{4}-\d{2}-\d{2}$/.test(inv.due_date || '')) return null;
  const days = Math.round((Date.parse(inv.due_date) - Date.parse(localToday())) / 864e5);
  if (Number.isNaN(days)) return null;
  const n = Math.abs(days);
  const text = days === 0 ? 'Vence hoy' : days === 1 ? 'Vence mañana'
    : `${days < 0 ? 'Venció hace' : 'Vence en'} ${n} ${n === 1 ? 'día' : 'días'}`;
  return el('small', { className: days < 0 ? 'late' : days <= 7 ? 'soon' : '', textContent: text });
}

// Con varios contratos del mismo proveedor, el contrato es lo que distingue una fila de otra.
function providerName(inv) {
  const contract = inv.other_data.find(([label]) => label === 'Contrato')?.[1];
  const place = inv.other_data.find(([label]) => label === 'Lugar')?.[1];
  return (inv.provider || 'Proveedor sin identificar')
    + (contract ? `, ${place ? place.toLowerCase() : `contrato ${contract}`}` : '');
}

function invoiceRow(inv) {
  const facts = el('dl');
  const fact = (label, value) => {
    if (value !== null && value !== undefined && value !== '') {
      facts.append(el('div', {}, el('dt', { textContent: label }), el('dd', { textContent: value })));
    }
  };
  fact('Número', inv.invoice_number);
  fact('NIT', inv.nit);
  fact('Vence', inv.due_date && day(inv.due_date));
  fact('Subtotal', inv.subtotal !== null ? money(inv.subtotal, inv.currency) : null);
  fact('Impuestos', inv.tax !== null ? money(inv.tax, inv.currency) : null);

  for (const [label, value] of inv.other_data) fact(label, value);

  const detail = el('div', { className: 'detail' });
  if (inv.review_reason) detail.append(el('p', { className: 'review-reason' }, el('strong', { textContent: 'Por revisar: ' }), inv.review_reason));
  if (inv.summary) detail.append(el('p', { textContent: inv.summary }));
  if (inv.category_reason) detail.append(el('p', {}, el('strong', { textContent: 'Clasificada por: ' }), inv.category_reason));
  if (inv.paid_by) detail.append(el('p', {}, el('strong', { textContent: 'Pago marcado por: ' }), inv.paid_by));
  if (inv.corrected_by) detail.append(el('p', {}, el('strong', { textContent: 'Corregida a mano por: ' }), inv.corrected_by));
  if (facts.children.length) detail.append(facts);
  if (inv.items.length) {
    detail.append(table(
      ['Concepto', 'Cantidad', 'Valor'],
      inv.items.map((it) => [it.description ?? '', String(it.quantity ?? ''),
        it.amount === null ? '' : money(it.amount, inv.currency)]),
      [false, true, true],
    ));
  }
  const actions = el('div', { className: 'detail-actions' });
  if (canChange) {
    const pay = el('button', { type: 'button', className: inv.paid_at ? 'secondary' : 'save pay' },
      icon(inv.paid_at ? 'undo' : 'check'), inv.paid_at ? 'Volver a pendiente' : 'Marcar como pagada');
    pay.onclick = () => (inv.paid_at ? undoPay(inv, pay) : openPay(inv));
    actions.append(pay);
  }
  const open = (path, textContent) => actions.append(
    el('a', { className: 'drive', href: `/facturas/${inv.id}/${path}`, target: '_blank', rel: 'noopener', textContent }));
  for (let n = 0; n < inv.files; n += 1) open(`archivo/${n}`, inv.files === 1 ? 'Ver factura' : `Ver archivo ${n + 1}`);
  open('resumen', 'Ver resumen');
  const edit = el('button', { type: 'button', className: 'secondary', textContent: 'Corregir datos' });
  edit.onclick = () => openEdit(inv);
  const remove = el('button', { type: 'button', className: 'secondary remove', textContent: 'Borrar factura' });
  remove.onclick = () => askDelete(inv);
  if (canChange) actions.append(edit, remove);  // el servidor también lo exige
  detail.append(actions);

  const row = el('details', {},
    el('summary', {},
      el('span', { className: 'date', textContent: day(inv.issue_date) }),
      el('span', { className: 'provider' }, providerName(inv), dueNote(inv)),
      el('span', { className: 'amount', textContent: money(inv.total, inv.currency) }),
      el('span', { className: 'chevron' })),
    detail);
  row.dataset.id = inv.id;  // para no cerrarla cuando la lista se refresca
  return row;
}

/* ---------- Borrar y deshacer ---------- */
let toDelete = null;

function changeInvoice(id, action) {
  return request(`/facturas/${id}/${action}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
  });
}

function describe(inv) {
  return [
    providerName(inv),
    inv.invoice_number && `número ${inv.invoice_number}`,
    day(inv.issue_date),
    money(inv.total, inv.currency).replace(' ', '\u00a0'),
  ].filter(Boolean).join(', ');
}

function askDelete(inv) {
  toDelete = inv;
  $('confirm-invoice').textContent = describe(inv);
  $('confirm-error').hidden = true;
  $('confirm-delete').disabled = false;
  $('confirm-delete').textContent = 'Borrar factura';
  $('confirm').showModal();
}

async function confirmDelete() {
  const inv = toDelete;
  let data;
  $('confirm-delete').disabled = true;  // evita el doble clic
  $('confirm-delete').textContent = 'Borrando…';
  $('confirm-error').hidden = true;
  try {
    data = await changeInvoice(inv.id, 'borrar');
  } catch (error) {
    $('confirm-error').textContent = error.message;
    $('confirm-error').hidden = false;
    $('confirm-delete').disabled = false;
    $('confirm-delete').textContent = 'Borrar factura';
    return;
  }
  $('confirm').close();
  toast(data.warning || 'Factura borrada', async () => {
    try {
      const data = await changeInvoice(inv.id, 'restaurar');
      toast(data.warning || 'Factura recuperada');
    } catch (error) {
      toast(error.message);
    }
    loadInvoices({ quiet: true });
  });
  loadInvoices({ quiet: true });
}

/* ---------- Pagos ---------- */
let paying = null;

function sendPay(inv, data) {
  return request(`/facturas/${inv.id}/pago`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  });
}

function openPay(inv) {
  paying = inv;
  $('pay-invoice').textContent = describe(inv);
  $('pay-date').value = localToday();
  $('pay-date').max = localToday();
  $('pay-error').hidden = true;
  $('pay').showModal();
}

// La factura sale hacia un lado antes de pasar a la otra lista.
async function moveOut(inv) {
  const row = $('list').querySelector(`details[data-id="${inv.id}"]`);
  if (row && !document.hidden && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    row.style.overflow = 'hidden';
    await row.animate([{ height: `${row.offsetHeight}px` }, { opacity: 0, transform: 'translateX(48px)', offset: .5 },
      { height: 0, opacity: 0, transform: 'translateX(48px)' }], { duration: 480, easing: 'cubic-bezier(.2,.7,.2,1)', fill: 'forwards' }).finished;
  }
  await loadInvoices({ quiet: true });
}

async function savePay(event) {
  event.preventDefault();
  const inv = paying;
  if ($('pay-save').disabled) return;
  $('pay-save').disabled = true;
  $('pay-error').hidden = true;
  try {
    await sendPay(inv, { paid: true, date: $('pay-date').value });
    $('pay').close();
    toast('Pago guardado', () => undoPay(inv));
    moveOut(inv);
  } catch (error) {
    $('pay-error').textContent = error.message;
    $('pay-error').hidden = false;
  }
  $('pay-save').disabled = false;
}

async function undoPay(inv, button) {
  if (button) button.disabled = true;
  try {
    toast((await sendPay(inv, { paid: false })).message);
    if (button) await moveOut(inv);
    else await loadInvoices({ quiet: true });
  } catch (error) {
    toast(error.message);
    if (button) button.disabled = false;
  }
}

/* ---------- Corregir a mano ---------- */
let editing = null;

function openEdit(inv) {
  editing = inv;
  const plain = (n) => (n === null ? '' : new Intl.NumberFormat('es-CO', { maximumFractionDigits: 2 }).format(n));
  const values = { ...inv, category: current, subtotal: plain(inv.subtotal), tax: plain(inv.tax), total: plain(inv.total) };
  for (const field of $('edit-form').querySelectorAll('[name]')) field.value = values[field.name] ?? '';
  $('edit-error').hidden = true;
  $('edit').showModal();
}

async function saveEdit(event) {
  event.preventDefault();
  if ($('edit-save').disabled) return;
  const data = Object.fromEntries(new FormData($('edit-form')));
  data.currency = data.currency.toUpperCase();
  $('edit-save').disabled = true;
  $('edit-save').textContent = 'Guardando…';
  $('edit-error').hidden = true;
  try {
    const result = await request(`/facturas/${editing.id}/corregir`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    });
    $('edit').close();
    const moved = [result.category !== current && result.category,
      !result.month.startsWith(period()) && periodName(result.month)].filter(Boolean).join(', ');
    toast(moved ? `${result.message}. Ahora está en ${moved}` : result.message);
    loadInvoices({ quiet: true });
  } catch (error) {
    $('edit-error').textContent = error.message;
    $('edit-error').hidden = false;
  }
  $('edit-save').disabled = false;
  $('edit-save').textContent = 'Guardar cambios';
}

function emptyState(title, text, action) {
  return el('div', { className: 'empty' }, el('strong', { textContent: title }), text, action);
}

function wholeYear(textContent) {
  const go = el('button', { type: 'button', className: 'secondary', textContent });
  go.onclick = () => selectPeriod(year, '');
  return el('div', {}, go);
}

function renderList({ enter = false } = {}) {
  const query = $('search').value.trim().toLocaleLowerCase('es');
  const found = (invoices || []).filter((inv) => !query
    || [providerName(inv), inv.nit, inv.invoice_number].some((v) => String(v ?? '').toLocaleLowerCase('es').includes(query)));
  const shown = found.filter((inv) => Boolean(inv.paid_at) === paidTab);
  for (const button of stateButtons) {
    const paid = button.dataset.paid === 'si';
    button.setAttribute('aria-pressed', String(paid === paidTab));
    button.querySelector('.count').textContent = invoices ? found.filter((inv) => Boolean(inv.paid_at) === paid).length : '';
  }
  $('columns').hidden = !shown.length;
  $('total').classList.toggle('loading', !invoices);
  if (invoices && !shown.length) $('total').replaceChildren();

  if (!invoices) return $('list').replaceChildren(el('div', { className: 'empty loading-list' }, el('span', { className: 'flower' }), 'Cargando facturas'));
  if (!invoices.length) {
    const inYear = month && month !== 'sin' && tally(year, current)[1];
    return $('list').replaceChildren(emptyState(`No hay facturas en ${periodName(period()).toLowerCase()}`,
      inYear ? `${current} tiene ${inYear} en otros meses de ${year}.`
        : 'Cuando llegue al correo una factura de este servicio y este periodo, aparecerá aquí.',
      inYear ? wholeYear('Ver todo el año') : null));
  }
  if (!shown.length && (found.length || !query)) {
    const go = el('button', { type: 'button', className: 'secondary', textContent: paidTab ? 'Ver pendientes' : 'Ver pagadas' });
    go.onclick = () => selectPaid(!paidTab);
    const other = `${found.length} ${paidTab ? 'por pagar' : found.length === 1 ? 'pagada' : 'pagadas'}`;
    return $('list').replaceChildren(emptyState(
      query ? `Está en ${paidTab ? 'Pendientes' : 'Pagadas'}` : paidTab ? 'Todavía no hay facturas pagadas' : 'Todo está pagado',
      query ? `Lo que buscas no está en esta lista: hay ${other}.`
        : paidTab ? 'Abre una factura pendiente y elige «Marcar como pagada»: aparecerá aquí.'
          : `Este servicio no tiene facturas pendientes en este periodo. Hay ${other}.`, el('div', {}, go)));
  }
  if (!shown.length) {
    return $('list').replaceChildren(emptyState('Ninguna factura coincide',
      'Prueba con otra parte del nombre, el NIT o el número.',
      month && month !== 'sin' ? wholeYear(`Buscar en todo ${year}`) : null));
  }
  const opened = new Set([...$('list').querySelectorAll('details[open]')].map((d) => d.dataset.id));
  const rows = shown.map(invoiceRow);
  for (const row of rows) row.open = !enter && opened.has(row.dataset.id);
  if (enter) {
    rows.slice(0, 14).forEach((row, i) => {
      row.classList.add('enter');
      row.style.animationDelay = `${i * 35}ms`;
    });
    $('list').scrollTop = 0;
  }
  $('list').replaceChildren(...rows);

  // Cada moneda se suma por separado.
  const sums = new Map();
  let missing = 0;
  for (const inv of shown) {
    if (inv.total === null) missing += 1;
    else sums.set(inv.currency || '', (sums.get(inv.currency || '') || 0) + inv.total);
  }
  const count = `${shown.length} ${shown.length === 1 ? 'factura' : 'facturas'}`;
  const box = $('total');
  const amounts = [...sums].map(([currency, sum]) => {
    const key = currency || 'sin';
    const node = [...box.querySelectorAll('b')].find((b) => b.dataset.currency === key) || el('b');
    node.dataset.currency = key;
    return [node, money(Math.round(sum * 100) / 100, currency)];
  });
  const label = box.querySelector('.count-label') || el('span', { className: 'count-label' });
  label.textContent = sums.size ? `${paidTab ? 'Pagado en' : 'Por pagar en'} ${count}` : count;
  const wanted = [label, ...amounts.map(([node]) => node)];
  if (missing) wanted.push(el('p', { textContent: `${missing} sin total legible, fuera de la suma.` }));
  box.replaceChildren(...wanted);
  for (const [node, text] of amounts) rollNumber(node, text);
}

async function loadInvoices({ quiet = false } = {}) {
  const service = current;
  const wanted = period();
  const changed = () => service !== current || wanted !== period();
  if (!quiet) { invoices = null; renderList(); renderChat(); }
  try {
    const data = await request(`/facturas?category=${encodeURIComponent(service)}&periodo=${wanted}`);
    periods = data.periods;
    renderPeriod();
    if (changed()) return;
    if (JSON.stringify(data.invoices) === JSON.stringify(invoices)) return;
    const enter = invoices === null;
    invoices = data.invoices;
    renderList({ enter });
    renderChat();
  } catch (error) {
    if (changed() || quiet) return;
    $('total').replaceChildren();
    const retry = el('button', { type: 'button', className: 'secondary', textContent: 'Volver a cargar' });
    retry.onclick = () => loadInvoices();
    $('list').replaceChildren(emptyState('No se pudieron cargar las facturas', error.message, el('div', {}, retry)));
  }
}

/* ---------- Respuestas con formato (Markdown básico, sin HTML) ---------- */
function inline(text) {
  const nodes = [];
  const pattern = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>)\]|*]+)/g;
  let last = 0;
  for (const m of text.matchAll(pattern)) {
    nodes.push(text.slice(last, m.index));
    last = m.index + m[0].length;
    if (m[1]) nodes.push(el('strong', {}, ...inline(m[1])));
    else if (m[2]) nodes.push(el('code', { textContent: m[2] }));
    else {
      let url = m[4] || m[5];
      if (m[5]) {
        const clean = url.replace(/[.,;:!?]+$/, '');
        last -= url.length - clean.length;
        url = clean;
      }
      const label = m[3] || (url.startsWith(`${location.origin}/facturas/`) ? 'Abrir resumen' : url);
      const href = safeUrl(url);
      nodes.push(href ? el('a', { href, target: '_blank', rel: 'noopener noreferrer', textContent: label }) : label);
    }
  }
  nodes.push(text.slice(last));
  return nodes.filter((n) => n !== '');
}

function formatted(text) {
  const root = el('div', { className: 'answer' });
  const lines = text.replace(/\r/g, '').split('\n');
  const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
  const isRule = (line) => /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(line || '') && line.includes('|');
  const bullet = /^\s*[-*•]\s+(.*)/;
  const ordered = /^\s*\d+[.)]\s+(.*)/;
  const heading = /^\s*#{1,6}\s+(.*)/;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim() || /^\s*([-*_])\1{2,}\s*$/.test(line)) { i += 1; continue; }
    if (line.includes('|') && isRule(lines[i + 1])) {
      const head = cells(line);
      const rows = [];
      for (i += 2; i < lines.length && lines[i].includes('|'); i += 1) rows.push(cells(lines[i]));
      const numeric = head.map((_, c) => rows.length > 0 && rows.every((r) => /^[\s*$€A-Z]*-?[\d.,]+[\s*%A-Z]*$/.test(r[c] || '')));
      root.append(table(head.map(inline), rows.map((r) => r.map(inline)), numeric));
      continue;
    }
    if (heading.test(line)) {
      root.append(el('h3', {}, ...inline(heading.exec(line)[1])));
      i += 1;
      continue;
    }
    const kind = bullet.test(line) ? bullet : ordered.test(line) ? ordered : null;
    if (kind) {
      const list = el(kind === bullet ? 'ul' : 'ol');
      if (kind === ordered) list.start = parseInt(line, 10);
      for (; i < lines.length && kind.test(lines[i]); i += 1) list.append(el('li', {}, ...inline(kind.exec(lines[i])[1])));
      root.append(list);
      continue;
    }
    const p = el('p');
    do {
      if (p.childNodes.length) p.append(el('br'));
      p.append(...inline(lines[i]));
      i += 1;
    } while (i < lines.length && lines[i].trim() && !bullet.test(lines[i]) && !ordered.test(lines[i])
      && !heading.test(lines[i]) && !(lines[i].includes('|') && isRule(lines[i + 1])));
    root.append(p);
  }
  return root;
}

/* ---------- Chat: una conversación por servicio ---------- */
function chatOf(service) {
  if (!chats.has(service)) chats.set(service, { turns: [], draft: '', pending: false });
  return chats.get(service);
}

function turnNodes(turn) {
  // Solo se anima lo que aparece por primera vez, no toda la conversación.
  const state = turn.a ? 'a' : turn.error ? 'error' : 'wait';
  const isNew = !turn.seen;
  const changed = turn.seen !== state;
  turn.seen = state;
  const nodes = [el('p', { className: isNew ? 'question pop' : 'question' }, el('span', { className: 'sr', textContent: 'Tú: ' }), turn.q)];
  if (turn.a) {
    nodes.push(formatted(turn.a));
    if (changed) nodes.at(-1).classList.add('reveal');
    if (turn.included < turn.available) {
      nodes.push(el('p', { className: 'note', textContent: `La IA vio el detalle de ${turn.included} de las ${turn.available} facturas. Los totales sí incluyen todas.` }));
    }
  } else if (turn.error) {
    const retry = el('button', { type: 'button', className: 'secondary', textContent: 'Preguntar de nuevo' });
    retry.disabled = chatOf(talk()).pending;
    retry.onclick = () => {
      const chat = chatOf(talk());
      if (chat.pending) return;
      chat.turns = chat.turns.filter((t) => t !== turn);
      ask(turn.q);
      $('q').focus();
    };
    nodes.push(el('div', { className: 'failure' }, turn.error, retry));
  } else {
    nodes.push(el('p', { className: 'waiting' }, el('span', { className: 'flower' }), 'Revisando las facturas'));
  }
  return nodes;
}

function renderChat() {
  const chat = chatOf(talk());
  const log = $('log');
  const usable = tally('', isGeneral() ? undefined : current)[1] > 0;
  if (chat.turns.length) {
    log.replaceChildren(...chat.turns.flatMap(turnNodes));
  } else if (usable) {
    const buttons = (isGeneral() ? GENERAL_SUGGESTIONS : SUGGESTIONS).map((text) => {
      const b = el('button', { type: 'button', className: 'secondary', textContent: text });
      b.onclick = () => { ask(text); $('q').focus(); };
      return b;
    });
    log.replaceChildren(el('p', { textContent: isGeneral() ? 'Pregunta por cualquier servicio, mes o proveedor, o empieza con una de estas:'
      : 'Pregunta por cualquier mes, o empieza con una de estas:' }), el('div', { className: 'suggestions' }, ...buttons));
  } else {
    log.replaceChildren(el('p', { textContent: `Podrás preguntar cuando ${isGeneral() ? 'haya' : 'este servicio tenga'} facturas.` }));
  }
  $('q').disabled = !usable;
  $('send').disabled = !usable || chat.pending;
  log.scrollTop = log.scrollHeight;
}

async function ask(question) {
  const service = talk();  // la respuesta vuelve a esta conversación aunque se cambie de servicio
  const chat = chatOf(service);
  if (!question || chat.pending) return;
  const turns = chat.turns.filter((t) => t.a).slice(-3).map(({ q, a }) => ({ q, a }));
  const turn = { q: question };
  chat.turns.push(turn);
  chat.pending = true;
  renderChat();
  try {
    const general = service === GENERAL;
    const data = await request(general ? '/chat/general' : '/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(general ? { year, question, turns } : { category: service, period: period(), question, turns }),
    });
    Object.assign(turn, { a: data.answer, included: data.included, available: data.available });
  } catch (error) {
    turn.error = error.message;
  }
  chat.pending = false;
  if (service === talk()) renderChat();
}

/* ---------- Navegación ---------- */
function selectPaid(paid) {
  if (paid === paidTab) return;
  paidTab = paid;
  renderList({ enter: true });
}
for (const button of stateButtons) button.onclick = () => selectPaid(button.dataset.paid === 'si');

// Cambia entre la lista, el chat del servicio y el chat general.
function setView(view) {
  const before = talk();
  if (before) chatOf(before).draft = $('q').value;
  document.body.dataset.view = view;
  for (const b of document.querySelectorAll('.views button')) b.setAttribute('aria-pressed', String(b.dataset.view === view));
  document.querySelector('.months').inert = isGeneral();
  markService();
  renderPeriod();
  saveHash();
  if (talk() === before) $('log').scrollTop = $('log').scrollHeight;
  else {
    $('q').value = chatOf(talk()).draft;
    renderChat();
  }
}

function markService() {
  for (const button of [...serviceButtons, $('general')]) {
    if (isGeneral() ? button === $('general') : button.dataset.service === current) {
      button.setAttribute('aria-current', 'true');
      button.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    } else button.removeAttribute('aria-current');
  }
  moveDoor();
}

function selectService(service) {
  if (isGeneral()) setView('lista');
  if (service === current) return;
  if (current) chatOf(current).draft = $('q').value;
  current = service;
  markService();
  renderPeriod();
  $('service').textContent = service;
  // El título entra con cada cambio de servicio.
  $('service').getAnimations().forEach((a) => a.cancel());
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    $('service').animate(
      { clipPath: ['inset(0 100% 0 0)', 'inset(0 0% 0 0)'], translate: ['-18px 0', '0 0'] },
      { duration: 550, easing: 'cubic-bezier(.2,.7,.2,1)' });
  }
  $('review-note').hidden = service !== 'Revisar';
  paidTab = false;
  $('search').value = '';
  $('q').value = chatOf(service).draft;
  saveHash();
  loadInvoices();
}

for (const button of serviceButtons) button.onclick = () => selectService(button.dataset.service);
for (const button of document.querySelectorAll('.views button')) {
  button.onclick = () => setView(button.dataset.view);
}
$('general').onclick = () => { setView('general'); $('q').focus(); };
$('confirm-cancel').onclick = () => $('confirm').close();
$('confirm-delete').onclick = confirmDelete;
$('pay-cancel').onclick = () => $('pay').close();
$('pay-form').onsubmit = savePay;
$('edit-cancel').onclick = () => $('edit').close();
$('edit-form').onsubmit = saveEdit;
$('search').oninput = () => renderList();
$('form').onsubmit = (event) => {
  event.preventDefault();
  const question = $('q').value.trim();
  if (!question || chatOf(talk()).pending) return;
  $('q').value = '';
  ask(question);
};
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && current) loadInvoices({ quiet: true });
});

/* ---------- Facturas que llegan con la página abierta ---------- */
let known = null;
async function checkNews() {
  if (document.hidden || !current) return;
  let state;
  try { state = await request('/estado'); } catch { return; }  // se vuelve a probar en unos segundos
  $('mail-error').textContent = state.mail_error || '';
  $('mail-error').hidden = !state.mail_error;
  const before = known;
  known = state;
  if (before && before.newest === state.newest && before.count === state.count && before.paid === state.paid) return;
  loadInvoices({ quiet: true });
  if (!before) return;
  // No tapa el aviso de "Deshacer" si está a la vista.
  if (state.newest > before.newest && state.count > before.count && $('toast').hidden) {
    toast(`Llegó una factura a ${state.category}${state.month.startsWith(period()) ? '' : `, ${periodName(state.month).toLowerCase()}`}`);
  }
}
setInterval(checkNews, 5000);

new ResizeObserver(moveDoor).observe(document.querySelector('.services ul'));

let wanted = '';
try { wanted = decodeURIComponent(location.hash.slice(1)); } catch { /* enlace mal escrito */ }
const [wantedService, wantedPeriod = ''] = wanted.split('/');
const asked = serviceButtons.find((b) => b.dataset.service === wantedService);
const opening = /^20\d\d(-(0[1-9]|1[0-2]))?$/.test(wantedPeriod) ? wantedPeriod : latestMonth(asked?.dataset.service);
[year, month = ''] = opening.split('-');
if (wantedPeriod === NO_DATE) month = 'sin';
if (wantedService === 'general') month = '';
renderPeriod();
showMonth();
const start = asked
  || serviceButtons.find((b) => !b.hasAttribute('data-empty')) || serviceButtons[0];
if (start) selectService(start.dataset.service);
if (wantedService === 'general') setView('general');
checkNews();
