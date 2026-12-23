'use strict';

/* ---------- Secciones ---------- */
const sections = ['indicadores', 'usuarios', 'historial'];
let section = null;

function show(name) {
  if (name === section) return;
  section = name;
  $('tip').hidden = true;
  for (const id of sections) $(id).hidden = id !== name;
  for (const button of document.querySelectorAll('[data-section]')) {
    if (button.dataset.section === name) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  moveDoor();
  document.querySelector('.office').scrollTop = 0;
  history.replaceState(null, '', '#' + name);
  if (name === 'indicadores') loadBoard();
  else if (name === 'usuarios') loadUsers();
  else loadHistory();
}

/* ---------- Indicadores ---------- */
let period = document.querySelector('[data-period]').dataset.period;
let board = null;       // lo último que se dibujó
let boardRequest = 0;

function short(value, currency) {
  const units = [[1e9, ' mil M'], [1e6, ' M'], [1e3, ' mil']];
  const [size, name] = units.find(([n]) => value >= n) || [1, ''];
  const text = new Intl.NumberFormat('es-CO', { maximumFractionDigits: 1 }).format(value / size) + name;
  return currency === 'COP' ? `$ ${text}` : `${currency} ${text}`;
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const invoicesText = (n) => plural(n, 'factura', 'facturas');
const whole = (value, currency) => (value === null ? 'Sin dato' : money(Math.round(value), currency));

function facts(target, list) {
  target.replaceChildren(...list.map(([label, value]) => el('div', {}, el('dt', { textContent: label }), el('dd', { textContent: value }))));
}

function deltaText(data) {
  const old = data.previous;
  if (!old) return 'Suma de todas las facturas del panel.';
  if (!old.count) return `No hay facturas del ${old.label} para comparar.`;
  const change = Math.round(((data.total - old.amount) / old.amount) * 100);
  const amount = whole(old.amount, data.currency).replace(' ', '\u00a0');
  if (!Number.isFinite(change) || !change) return `Casi igual que del ${old.label} (${amount}).`;
  return `${Math.abs(change)} % ${change > 0 ? 'más' : 'menos'} que del ${old.label} (${amount}).`;
}

function niceSteps(max) {
  if (!max) return [];
  const raw = max / 3;
  const base = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * base).find((n) => n >= raw);
  return Array.from({ length: Math.ceil(max / step) }, (_, i) => (i + 1) * step);
}

function drawTime(data, animate) {
  const names = { día: 'por día', semana: 'por semana', mes: 'por mes', año: 'por año' };
  $('time-title').textContent = `Gasto ${names[data.unit]}`;
  const max = Math.max(0, ...data.series.map((s) => s.amount));
  $('time-table').replaceChildren(table(['Fecha', 'Facturas', 'Total'],
    data.series.filter((s) => s.count).map((s) => [s.full, String(s.count), money(s.amount, data.currency)]), [false, true, true]));
  document.querySelector('.as-table').hidden = !max;
  if (!max) {
    $('time').replaceChildren(el('p', { className: 'quiet', textContent: 'No hay facturas con fecha en este periodo.' }));
    return;
  }
  const steps = niceSteps(max);
  const top = steps.at(-1);
  const plot = el('div', { className: `plot${animate ? ' grow' : ''}`, tabIndex: 0 });
  plot.setAttribute('role', 'group');
  plot.setAttribute('aria-label', `Gasto ${names[data.unit]}. Usa las flechas para recorrerlo.`);
  for (const step of steps) {
    const tick = el('div', { className: 'tick' }, el('span', { textContent: short(step, data.currency) }));
    tick.style.bottom = `${(step / top) * 100}%`;
    plot.append(tick);
  }
  const slots = data.series.map((s, i) => {
    const slot = el('div', { className: 'slot' });
    if (s.amount > 0) {
      const bar = el('i');
      bar.style.height = `max(3px, ${(s.amount / top) * 100}%)`;
      bar.style.animationDelay = `${Math.min(i * 18, 450)}ms`;
      slot.append(bar);
    }
    return slot;
  });
  const area = el('div', { className: 'columns-area' }, ...slots);
  plot.append(area);

  let active = -1;
  const point = (i) => {
    slots[active]?.classList.remove('on');
    active = i;
    if (i < 0) { $('tip').hidden = true; return; }
    slots[i].classList.add('on');
    const s = data.series[i];
    $('tip').replaceChildren(el('b', { textContent: s.count ? money(s.amount, data.currency) : 'Sin gasto' }),
      s.count ? `${s.full}, ${invoicesText(s.count)}` : s.full);
    $('tip').hidden = false;
    const box = slots[i].getBoundingClientRect();
    const tip = $('tip').getBoundingClientRect();
    const barTop = (slots[i].firstChild || slots[i]).getBoundingClientRect().top;
    const y = s.count ? barTop : box.bottom - 24;
    const x = Math.min(Math.max(8, box.left + box.width / 2 - tip.width / 2), innerWidth - tip.width - 8);
    $('tip').style.transform = `translate(${x}px, ${Math.max(8, y - tip.height - 8)}px)`;
  };
  area.onpointermove = (event) => {
    const box = area.getBoundingClientRect();
    const i = Math.min(slots.length - 1, Math.max(0, Math.floor(((event.clientX - box.left) / box.width) * slots.length)));
    if (i !== active) point(i);
  };
  area.onpointerdown = area.onpointermove;
  area.onpointerleave = () => point(-1);
  plot.onblur = () => point(-1);
  plot.onkeydown = (event) => {
    const move = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (event.key === 'Escape') point(-1);
    if (!move) return;
    event.preventDefault();
    point(Math.min(slots.length - 1, Math.max(0, active + move)));
  };

  // Solo las etiquetas que caben: una de cada tantas.
  const room = Math.max(4, Math.floor(($('time').clientWidth - 64) / (data.unit === 'semana' ? 58 : 34)));
  const every = Math.ceil(data.series.length / room);
  const axis = el('div', { className: 'axis' }, ...data.series.map((s, i) => el('span', { textContent: i % every ? '' : s.label })));
  axis.setAttribute('aria-hidden', 'true');
  $('time').replaceChildren(plot, axis);
}

function drawBars(target, rows, data, animate, href) {
  if (!rows.length) {
    target.replaceChildren(el('li', { className: 'quiet', textContent: 'No hay facturas en este periodo.' }));
    return;
  }
  const max = Math.max(...rows.map((r) => r.amount), 1);
  target.classList.toggle('grow', animate);
  target.replaceChildren(...rows.map((r, i) => {
    const fill = el('i');
    fill.style.width = `${Math.max(0, r.amount / max) * 100}%`;
    fill.style.animationDelay = `${150 + i * 50}ms`;
    const percent = Math.round((r.amount / data.total) * 100);
    const share = data.total > 0 && r.amount > 0 ? (percent ? `${percent} %` : 'menos del 1 %') : '';
    const row = el(href ? 'a' : 'div', { className: 'bar' },
      el('span', {}, r.name, ' ', el('small', { textContent: [invoicesText(r.count), share].filter(Boolean).join(', ') })),
      el('span', { className: 'value', textContent: money(r.amount, data.currency) }),
      el('span', { className: 'track' }, fill));
    if (href) row.href = href(r);
    return el('li', {}, row);
  }));
}

function whenText(days) {
  if (days === 0) return 'vence hoy';
  return days === 1 ? 'vence mañana' : `vence en ${days} días`;
}

function drawBoard(data, animate) {
  $('tip').hidden = true;
  rollNumber($('kpi-total'), whole(data.total, data.currency));
  $('kpi-delta').textContent = deltaText(data);
  facts($('kpi-side'), [
    ['Facturas', String(data.count)],
    ['Ya pagado', whole(data.paid, data.currency)],
    ['Por pagar', whole(data.total - data.paid, data.currency)],
    ['Promedio por factura', whole(data.average, data.currency)],
    ['Impuestos', whole(data.tax, data.currency)],
    ['Factura más alta', whole(data.highest, data.currency)],
  ]);
  const notes = data.other_currencies.map((o) => `Aparte hay ${money(o.amount, o.currency)} en ${invoicesText(o.count)}.`);
  if (data.without_total) notes.push(`${invoicesText(data.without_total)} sin total legible, fuera de la suma.`);
  if (data.undated) notes.push(`${invoicesText(data.undated)} sin fecha: solo ${data.undated === 1 ? 'aparece' : 'aparecen'} en «Todo».`);
  $('kpi-notes').textContent = notes.join(' ');
  $('kpi-notes').hidden = !notes.length;

  drawTime(data, animate);
  drawBars($('by-service'), data.services, data, animate, (r) => '/#' + encodeURIComponent(r.name));
  drawBars($('by-provider'), data.providers, data, animate);
  const rest = data.providers_total - data.providers.length;
  $('providers-rest').hidden = !rest;
  $('providers-rest').textContent = rest ? `Y ${plural(rest, 'proveedor más', 'proveedores más')}, con ${money(data.providers_rest, data.currency)}.` : '';

  const now = data.today;
  const line = (label, count, detail, hot) => el('div', { className: hot && count ? 'hot' : '' },
    el('dt', { textContent: label }),
    el('dd', {}, el('span', { textContent: count }), detail && count ? el('small', { textContent: detail }) : null));
  $('now').replaceChildren(
    line('Por revisar', now.review, null, true),
    line('Por pagar', now.pending.count, money(now.pending.amount, data.currency)),
    line('Vencen en 7 días', now.week.count, money(now.week.amount, data.currency)),
    line('Vencen en 30 días', now.month.count, money(now.month.amount, data.currency)),
    line('Vencidas sin pagar', now.past.count, money(now.past.amount, data.currency)));
  $('next').replaceChildren(...(now.next.length ? now.next.map((n) => el('li', {},
    el('a', { href: `/facturas/${n.id}/resumen`, target: '_blank', rel: 'noopener' },
      el('span', { textContent: n.provider }), el('b', { textContent: money(n.amount, n.currency) }),
      el('small', { textContent: `${day(n.due)}, ${whenText(n.days)}` }))))
    : [el('li', { className: 'quiet', textContent: 'Ninguna factura pendiente vence próximamente.' })]));

  const system = data.system;
  facts($('system'), [
    ['Correos revisados', String(system.mails)],
    ['Facturas en el panel', String(system.invoices)],
    ['Leídas sin ayuda', system.alone === null ? 'Sin dato' : `${system.alone} %`],
    ['No eran facturas', String(system.ignored)],
    ['Duplicadas omitidas', String(system.duplicates)],
    ['Borradas', String(system.deleted)],
  ]);
}

async function loadBoard({ quiet = false } = {}) {
  const ticket = ++boardRequest;
  if (!quiet) $('board').classList.add('loading');
  try {
    const data = await request('/admin/datos?periodo=' + period);
    if (ticket !== boardRequest) return;
    $('kpi-error').hidden = true;
    $('board').classList.remove('waiting-first');
    if (JSON.stringify(data) !== JSON.stringify(board)) {
      const animate = !quiet;
      board = data;
      drawBoard(data, animate);
    }
  } catch (error) {
    if (ticket !== boardRequest || quiet) return;
    $('kpi-error').textContent = error.message;
    $('kpi-error').hidden = false;
  }
  $('board').classList.remove('loading');
}

for (const button of document.querySelectorAll('[data-period]')) {
  button.onclick = () => {
    if (button.dataset.period === period) return;
    period = button.dataset.period;
    for (const b of document.querySelectorAll('[data-period]')) b.setAttribute('aria-pressed', String(b === button));
    loadBoard();
  };
}

/* ---------- Usuarios ---------- */
let editingUser = null;   // null mientras se crea uno

function post(path, data = {}) {
  return request('/admin/usuarios' + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  });
}

function userRow(user, me, i) {
  const last = user.last ? `Entró el ${day(user.last)}, ${user.last.slice(11, 16)}` : 'Todavía no ha entrado';
  const names = user.admin ? ['Ve todo y administra'] : user.categories || ['Todos los servicios'];
  const content = [
    el('span', { className: 'initial', textContent: user.name[0], ariaHidden: 'true' }),
    el('span', { className: 'who' }, el('b', { textContent: user.name === me ? `${user.name} (tú)` : user.name }),
      el('small', { textContent: user.must_change ? 'Falta que cree su contraseña' : last })),
    el('span', { className: 'can' },
      el('span', { className: 'chips' }, ...names.map((name) => el('span', { className: 'chip', textContent: name }))),
      user.admin ? null : el('small', { textContent: user.can_change ? 'Puede corregir, borrar y marcar pagos' : 'Solo ve y pregunta' })),
  ];
  let card;
  if (user.name === me) card = el('div', { className: 'user' }, ...content);
  else {
    card = el('button', { type: 'button', className: 'user', onclick: () => openUser(user) }, ...content, icon('next'));
    card.dataset.user = user.name;
  }
  const row = el('li', { className: user.admin ? 'is-admin' : '' }, card);
  row.style.animationDelay = `${i * 40}ms`;
  return row;
}

async function loadUsers() {
  try {
    const { me, users } = await request('/admin/usuarios');
    $('users').replaceChildren(...users.map((user, i) => userRow(user, me, i)));
  } catch (error) {
    const retry = el('button', { type: 'button', className: 'secondary', textContent: 'Volver a cargar', onclick: loadUsers });
    $('users').replaceChildren(el('li', { className: 'empty' }, error.message, retry));
  }
}

const form = $('user-form');
const services = [...form.querySelectorAll('[name="service"]')];

function syncForm() {
  $('limits').classList.toggle('closed', form.kind.value === 'admin');
  $('all-services').checked = services.every((s) => s.checked);
  $('all-services').indeterminate = !$('all-services').checked && services.some((s) => s.checked);
}

function openUser(user = null) {
  editingUser = user;
  $('user-title').textContent = user ? `Permisos de ${user.name}` : 'Crear usuario';
  $('user-save').textContent = user ? 'Guardar permisos' : 'Crear usuario';
  $('name-row').hidden = Boolean(user);
  $('user-more').hidden = !user;
  form.querySelector('[name="name"]').value = '';
  form.kind.value = user?.admin ? 'admin' : 'user';
  for (const s of services) s.checked = Boolean(user) && (!user.categories || user.categories.includes(s.value));
  form.can_change.checked = Boolean(user?.can_change);
  $('user-error').hidden = true;
  syncForm();
  $('user-dialog').showModal();
}

form.onchange = (event) => {
  if (event.target === $('all-services')) for (const s of services) s.checked = event.target.checked;
  syncForm();
};

form.onsubmit = async (event) => {
  event.preventDefault();
  const save = $('user-save');
  if (save.disabled) return;
  const chosen = services.filter((s) => s.checked).map((s) => s.value);
  const data = {
    admin: form.kind.value === 'admin',
    categories: chosen.length === services.length ? null : chosen,
    can_change: form.can_change.checked,
  };
  if (!editingUser) data.name = form.querySelector('[name="name"]').value;
  save.disabled = true;
  $('user-error').hidden = true;
  try {
    const result = await post(editingUser ? `/${encodeURIComponent(editingUser.name)}/permisos` : '', data);
    $('user-dialog').close();
    if (result.password) showSecret(result, 'Usuario creado:');
    else toast(`Permisos de ${result.name} guardados`);
    loadUsers();
  } catch (error) {
    $('user-error').textContent = error.message;
    $('user-error').hidden = false;
  }
  save.disabled = false;
};

$('user-key').onclick = () => {
  const { name } = editingUser;
  $('user-dialog').close();
  askSure(`¿Dar una clave nueva a ${name}?`,
    'Se cerrarán sus sesiones y tendrá que entrar con la clave temporal que te mostraremos.', 'Dar clave nueva', async () => {
      showSecret(await post(`/${encodeURIComponent(name)}/clave`), 'Clave nueva de');
    });
};
$('user-remove').onclick = () => {
  const { name } = editingUser;
  $('user-dialog').close();
  askSure(`¿Quitar a ${name}?`,
    'Ya no podrá entrar y se cerrarán sus sesiones. Lo que hizo sigue en el historial.', 'Quitar usuario', async () => {
      await post(`/${encodeURIComponent(name)}/quitar`);
      toast(`${name} ya no puede entrar`);
    });
};

function askSure(title, text, yes, action) {
  $('sure-title').textContent = title;
  $('sure-text').textContent = text;
  $('sure-yes').textContent = yes;
  $('sure-yes').disabled = false;
  $('sure-error').hidden = true;
  $('sure-yes').onclick = async () => {
    $('sure-yes').disabled = true;
    try {
      await action();
      $('sure').close();
      loadUsers();
    } catch (error) {
      $('sure-error').textContent = error.message;
      $('sure-error').hidden = false;
      $('sure-yes').disabled = false;
    }
  };
  $('sure').showModal();
}

function showSecret(result, title) {
  $('secret-title').textContent = `${title} ${result.name}`;
  $('secret-value').textContent = result.password;
  $('secret-copy').textContent = 'Copiar clave';
  $('secret').showModal();
}

$('secret-copy').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('secret-value').textContent);
    $('secret-copy').textContent = 'Copiada';
  } catch { getSelection().selectAllChildren($('secret-value')); }
};
$('secret').onclose = () => { $('secret-value').textContent = ''; };
$('new-user').onclick = () => openUser();
for (const button of document.querySelectorAll('[data-close]')) button.onclick = () => button.closest('dialog').close();

/* ---------- Historial ---------- */
const EVENTS = {
  'Recibió una factura': ['facturas', 'inbox'], 'Omitió una duplicada': ['facturas', 'copy'],
  'Corrigió una factura': ['facturas', 'pencil'], 'Borró una factura': ['facturas', 'trash'],
  'Recuperó una factura': ['facturas', 'undo'], 'Marcó una factura como pagada': ['facturas', 'check'],
  'Devolvió una factura a pendientes': ['facturas', 'undo'], 'Creó un usuario': ['usuarios', 'user-plus'],
  'Cambió permisos': ['usuarios', 'sliders'], 'Dio una clave temporal': ['usuarios', 'key'],
  'Quitó un usuario': ['usuarios', 'user-minus'], 'Cambió su contraseña': ['usuarios', 'key'],
  'Entró al panel': ['entradas', 'enter'],
};
const PAGE = 40;
let events = [];
let kind = '';
let shown = PAGE;

function dayTitle(date) {
  const local = (d) => [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
  const now = new Date();
  if (date === local(now)) return 'Hoy';
  now.setDate(now.getDate() - 1);
  return date === local(now) ? 'Ayer' : day(date);
}

function drawHistory() {
  const who = $('history-who').value;
  const rows = events.filter((e) => (!kind || EVENTS[e.action]?.[0] === kind) && (!who || e.user === who));
  const groups = [];
  let last = '';
  for (const e of rows.slice(0, shown)) {
    const date = e.at.slice(0, 10);
    if (date !== last) groups.push(el('section', {}, el('h2', { textContent: dayTitle(date) }), el('ol')));
    last = date;
    const removed = /^(Borró|Quitó)/.test(e.action);
    groups.at(-1).lastChild.append(el('li', {},
      el('span', { className: `disc${removed ? ' is-danger' : ''}` }, icon(EVENTS[e.action]?.[1] || 'clock')),
      el('div', {}, el('p', {}, el('b', { textContent: e.user }), ` ${e.action[0].toLowerCase()}${e.action.slice(1)}`),
        e.detail ? el('small', { textContent: e.detail }) : null),
      el('time', { dateTime: e.at, textContent: e.at.slice(11, 16) })));
  }
  $('history').replaceChildren(...(groups.length ? groups
    : [el('p', { className: 'quiet', textContent: 'No hay movimientos de este tipo.' })]));
  $('history-more').hidden = rows.length <= shown;
  $('history-note').hidden = events.length < 300 || rows.length > shown;
  $('history-note').textContent = 'Aquí están los últimos 300 movimientos.';
}

async function loadHistory() {
  try {
    ({ events } = await request('/admin/historial'));
    const who = $('history-who').value;
    const names = [...new Set(events.map((e) => e.user))].sort((a, b) => a.localeCompare(b));
    $('history-who').replaceChildren(el('option', { value: '', textContent: 'Todas las personas' }),
      ...names.map((name) => el('option', { value: name, textContent: name })));
    $('history-who').value = names.includes(who) ? who : '';
    shown = PAGE;
    drawHistory();
  } catch (error) {
    const retry = el('button', { type: 'button', className: 'secondary', textContent: 'Volver a cargar', onclick: loadHistory });
    $('history').replaceChildren(el('div', { className: 'empty' }, error.message, retry));
  }
}

for (const button of document.querySelectorAll('[data-kind]')) {
  button.onclick = () => {
    kind = button.dataset.kind;
    shown = PAGE;
    for (const b of document.querySelectorAll('[data-kind]')) b.setAttribute('aria-pressed', String(b === button));
    drawHistory();
  };
}
$('history-who').onchange = () => { shown = PAGE; drawHistory(); };
$('history-more').onclick = () => { shown += PAGE; drawHistory(); };

/* ---------- Arranque ---------- */
for (const button of document.querySelectorAll('[data-section]')) button.onclick = () => show(button.dataset.section);
new ResizeObserver(moveDoor).observe(document.querySelector('.services ul'));
let width = innerWidth;
addEventListener('resize', () => {
  if (board && section === 'indicadores' && innerWidth !== width) drawTime(board, false);
  width = innerWidth;
});
document.querySelector('.office').addEventListener('scroll', () => { $('tip').hidden = true; });
setInterval(() => { if (!document.hidden && section === 'indicadores') loadBoard({ quiet: true }); }, 30000);
const wantedSection = location.hash.slice(1);
show(sections.includes(wantedSection) ? wantedSection : 'indicadores');
