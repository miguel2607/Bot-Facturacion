'use strict';

const MONTHS = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];
let year = /^#20\d\d$/.test(location.hash) ? location.hash.slice(1) : '';
let board = null;       // lo último que se dibujó
let ticket = 0;

const monthName = (month) => MONTHS[Number(month.slice(5)) - 1];
const capital = (text) => text[0].toUpperCase() + text.slice(1);
const digits = (value, places = 0) => new Intl.NumberFormat('es-CO', { maximumFractionDigits: places }).format(value);
const kwh = (value, places) => (value === null ? 'Sin dato' : `${digits(value, places)}\u00a0kWh`);
const pesos = (value) => (value === null ? 'Sin dato' : money(Math.round(value), 'COP').replace(' ', '\u00a0'));

function listNames(months) {
  const names = months.map(monthName);
  const numbers = months.map((m) => Number(m.slice(5)));
  if (names.length > 2 && numbers.at(-1) - numbers[0] === names.length - 1) return `${names[0]} a ${names.at(-1)}`;
  return names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} y ${names.at(-1)}`;
}

/* ---------- Gráfica de columnas, con una o dos series ---------- */
function drawColumns(target, rows, label, animate) {
  const max = Math.max(0, ...rows.flatMap((r) => r.values.map((v) => v.value || 0)));
  const steps = niceSteps(max);
  const top = steps.at(-1) || 1;
  const plot = el('div', { className: `plot${animate ? ' grow' : ''}`, tabIndex: 0 });
  plot.setAttribute('role', 'group');
  plot.setAttribute('aria-label', `${label}. Usa las flechas para recorrerla.`);
  for (const step of steps) {
    const tick = el('div', { className: 'tick' }, el('span', { textContent: digits(step) }));
    tick.style.bottom = `${(step / top) * 100}%`;
    plot.append(tick);
  }
  const slots = rows.map((row, i) => el('div', { className: 'slot' }, ...row.values.map((v) => {
    const bar = el('i', { className: v.missing ? 'gap' : v.kind });
    if (!v.missing) bar.style.height = v.value ? `max(3px, ${(v.value / top) * 100}%)` : '0';
    bar.style.animationDelay = `${Math.min(i * 25, 450)}ms`;
    return bar;
  })));
  const area = el('div', { className: 'columns-area' }, ...slots);
  plot.append(area);

  let active = -1;
  const point = (i) => {
    slots[active]?.classList.remove('on');
    active = i;
    $('tip').hidden = i < 0;
    if (i < 0) return;
    slots[i].classList.add('on');
    $('tip').replaceChildren(el('b', { textContent: rows[i].name }), ...rows[i].lines.map((line) => el('div', { textContent: line })));
    const box = slots[i].getBoundingClientRect();
    const tip = $('tip').getBoundingClientRect();
    const highest = Math.min(...[...slots[i].children].map((b) => b.getBoundingClientRect().top), box.bottom - 24);
    const x = Math.min(Math.max(8, box.left + box.width / 2 - tip.width / 2), innerWidth - tip.width - 8);
    $('tip').style.transform = `translate(${x}px, ${Math.max(8, highest - tip.height - 8)}px)`;
  };
  area.onpointermove = area.onpointerdown = (event) => {
    const box = area.getBoundingClientRect();
    const i = Math.min(rows.length - 1, Math.max(0, Math.floor(((event.clientX - box.left) / box.width) * rows.length)));
    if (i !== active) point(i);
  };
  area.onpointerleave = () => point(-1);
  plot.onblur = () => point(-1);
  plot.onkeydown = (event) => {
    if (event.key === 'Escape') point(-1);
    const move = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!move) return;
    event.preventDefault();
    point(Math.min(rows.length - 1, Math.max(0, active + move)));
  };
  const every = Math.ceil(rows.length / Math.max(4, Math.floor((target.clientWidth - 64) / 30)));
  const axis = el('div', { className: 'axis' }, ...rows.map((r, i) => el('span', { textContent: i % every ? '' : r.short })));
  axis.setAttribute('aria-hidden', 'true');
  target.replaceChildren(plot, axis);
}

function madeText(m) {
  if (m.made === null) return m.future ? 'Todavía no llega' : 'Falta el dato';
  return kwh(m.made) + (m.partial ? ' (incompleto)' : m.source === 'mano' ? ' (a mano)' : m.source === 'factura' ? ' (factura)' : '');
}
const someDays = (m) => m.bought !== null && m.covered < m.days;  // los recibos no cubren todo el mes
const boughtText = (m) => (m.bought !== null ? kwh(m.bought) + (!someDays(m) ? '' : m.covered ? ` (${m.covered} de ${m.days} días)` : ' (sin periodo)') : m.bills ? 'Recibo sin kWh legibles' : m.current ? 'Aún sin recibo' : 'Sin recibo');

function drawCharts(data, animate) {
  $('tip').hidden = true;
  drawColumns($('months'), data.months.map((m) => ({
    name: capital(monthName(m.month)), short: capital(monthName(m.month).slice(0, 3)),
    values: [{ value: m.made, kind: 'sun', missing: data.missing.includes(m.month) }, { value: m.bought, kind: someDays(m) ? 'grid some' : 'grid' }],
    lines: [`Generada: ${madeText(m)}`, `Comprada: ${boughtText(m)}`, ...(m.saved ? [`Ahorro: ${pesos(m.saved)}`] : [])],
  })), 'Energía de cada mes', animate);
  $('some-days').hidden = !data.months.some(someDays);
  $('days-block').hidden = data.days.length < 3;  // con uno o dos días todavía no dice nada
  if (data.days.length >= 3) {
    drawColumns($('days'), data.days.map((d) => ({
      name: day(d.day), short: String(Number(d.day.slice(8))), values: [{ value: d.kwh, kind: 'sun' }], lines: [kwh(d.kwh, 1)],
    })), 'Energía generada cada día', animate);
  }
}

// El sol se dibuja donde va a esta hora en el hotel: sale a las 6 y se oculta a las 6.
function moveSun() {
  const now = new Date(Date.now() - 5 * 3600e3);
  const hour = now.getUTCHours() + now.getUTCMinutes() / 60;
  $('sky').classList.toggle('night', hour < 6 || hour >= 18.25);
  $('orbit').style.rotate = `${Math.min(192, Math.max(-12, ((hour - 6) / 12) * 180))}deg`;
}

function mixWait(data) {
  const ready = data.months.filter((m) => m.made === null && m.covered === m.days).map((m) => m.month);
  if (!ready.length) return 'Para comparar bien hace falta un mes terminado, con todos sus días en los recibos de luz y con lo que generaron los paneles.';
  return `Todavía no hay un mes completo para comparar. Los recibos de luz ya cubren ${listNames(ready)}: solo falta escribir cuánto generaron los paneles.`;
}

function drawMix(data) {
  const both = data.months.filter((m) => m.fair);
  const sum = (key) => both.reduce((total, m) => total + m[key], 0);
  const [sun, grid] = [sum('made'), sum('bought')];
  if (!(sun + grid)) {
    $('mix').replaceChildren(el('p', { className: 'quiet', textContent: mixWait(data) }));
    return;
  }
  const share = Math.round((sun / (sun + grid)) * 100);
  const part = (kind, percent, name, amount) => {
    const node = el('div', { className: `part ${kind}` }, el('b', { textContent: `${percent} %` }), el('span', { textContent: `${name}, ${kwh(amount)}` }));
    return node;
  };
  const [left, right] = [el('i', { className: 'sun' }), el('i', { className: 'grid' })];
  left.style.flexGrow = sun;
  right.style.flexGrow = grid;
  $('mix').replaceChildren(
    el('div', { className: 'parts' }, part('sun', share, 'De los paneles', sun), part('grid', 100 - share, 'Comprada', grid)),
    el('div', { className: 'mix-bar', ariaHidden: 'true' }, left, right),
    el('p', { className: 'quiet', textContent: `Solo compara meses completos: ${listNames(both.map((m) => m.month))}.` }));
}

// Cada mes con datos: sus dos barras, con el valor al lado, y lo que se ahorró.
function drawEach(data, animate) {
  const rows = data.months.filter((m) => m.made !== null || m.bills);
  const max = Math.max(1, ...rows.flatMap((m) => [m.made || 0, m.bought || 0]));
  const bar = (kind, name, value, text) => {
    const fill = el('i');
    fill.style.width = value ? `max(4px, ${(value / max) * 100}%)` : '0';
    return el('div', { className: `each-bar ${kind}` }, el('span', { className: 'sr', textContent: `${name}: ` }),
      el('span', { className: 'each-track' }, fill), el('span', { className: value === null ? 'none' : '', textContent: text }));
  };
  $('each-block').hidden = !rows.length;
  $('each').classList.toggle('grow', animate);
  $('each').replaceChildren(...rows.map((m) => el('li', {},
    el('b', { className: 'each-month', textContent: capital(monthName(m.month)) }),
    el('div', { className: 'each-bars' },
      bar('sun', 'Generada', m.made, madeText(m)), bar(someDays(m) ? 'grid some' : 'grid', 'Comprada', m.bought, boughtText(m))),
    m.saved ? el('div', { className: 'each-saved' }, el('small', { textContent: 'Ahorro' }), el('b', { textContent: pesos(m.saved) }))
      : el('div', { className: 'each-saved is-empty' }, el('small', { textContent: 'Sin ahorro calculado' })))));
}

function draw(data, animate) {
  const plant = data.plant;
  const old = plant && Date.now() - new Date(plant.at.replace(' ', 'T') + '-05:00') > 6 * 3600e3;
  const good = Boolean(plant && !old && plant.health === 3);
  $('sky').classList.toggle('working', good && plant.day > 0);
  $('plant').className = `plant${good ? ' is-good' : ' is-bad'}`;
  $('plant').textContent = !plant ? 'Todavía no hay datos de los paneles'
    : `${old ? 'Sin datos nuevos' : plant.state || 'Estado sin confirmar'}, ${day(plant.at)} a las ${plant.at.slice(11)}`;
  moveSun();

  $('years').replaceChildren(...data.years.map((y) => {
    const button = el('button', { type: 'button', textContent: y, onclick: () => { if (y !== year) { year = y; load(); } } });
    button.setAttribute('aria-pressed', String(y === data.year));
    return button;
  }));

  const known = data.months.filter((m) => m.made !== null);
  $('saved-label').textContent = `Energía ahorrada en ${data.year}`;
  rollNumber($('saved'), data.saved_kwh === null ? 'Sin datos' : digits(data.saved_kwh));
  $('saved-unit').hidden = data.saved_kwh === null;
  $('saved-note').replaceChildren(...(data.saved_kwh === null ? ['Todavía no hay datos de generación de este año.']
    : data.saved_money === null ? ['Falta un recibo de luz para saber cuánto dinero es.']
      : [el('b', { textContent: pesos(data.saved_money) }), data.solar_price === null ? ' que no hubo que pagar de luz' : ' menos que comprándola a la red']));
  const live = (label, value, places) => el('div', {}, el('dt', { textContent: label }),
    el('dd', {}, plant ? digits(value, places) : 'Sin dato', plant ? el('small', { textContent: ' kWh' }) : null));
  $('live').replaceChildren(live('Hoy', plant?.day, 1), live('Este mes', plant?.month), live('En total', plant?.total));
  drawMix(data);
  facts($('facts'), [
    [`Consumo comprado en ${data.year}`, data.bought_kwh ? kwh(data.bought_kwh) : 'Sin recibos'],
    [`Recibos con fecha de ${data.year}`, data.bills ? pesos(data.billed) : 'Sin recibos'],
    ['Cada kWh de la red', pesos(data.price)],
    ...(data.solar_price === null ? [] : [['Cada kWh de los paneles', pesos(data.solar_price)]]),
  ]);
  // Las mismas cuentas de la página del hotel.
  $('co2').textContent = plant ? `${digits(plant.total * 0.0004, 1)} toneladas` : 'Sin dato';
  $('trees').textContent = plant ? digits(plant.total * 0.00065) : 'Sin dato';
  $('km').textContent = plant ? `${digits(plant.total * 4)} km` : 'Sin dato';

  const notes = [];
  if (data.missing.length) {
    notes.push(known.length ? `El ahorro solo cuenta ${listNames(known.map((m) => m.month))}: ${data.missing.length === 1 ? 'falta' : 'faltan'} ${listNames(data.missing)}.`
      : `Faltan los datos de ${listNames(data.missing)}.`);
  }
  const partial = data.months.filter((m) => m.partial).map((m) => m.month);
  if (partial.length) notes.push(`Incompleto porque el panel estuvo apagado: ${listNames(partial)}.`);
  const billed = data.months.filter((m) => m.source === 'factura').map((m) => m.month);
  if (billed.length) notes.push(`Según las facturas de paneles: ${listNames(billed)}.`);
  const manual = data.months.filter((m) => m.source === 'mano').map((m) => m.month);
  if (manual.length) notes.push(`Escrito a mano: ${listNames(manual)}.`);
  if (data.unread) notes.push(data.unread === 1 ? 'Un recibo de luz no tiene kWh legibles.' : `${data.unread} recibos de luz no tienen kWh legibles.`);
  if (data.guessed) notes.push(data.guessed === 1 ? 'Un recibo de luz no dice qué días cobra: cuenta en el mes de su fecha.' : `${data.guessed} recibos de luz no dicen qué días cobran: cuentan en el mes de su fecha.`);
  $('missing-text').textContent = notes.join(' ');
  $('missing').hidden = !notes.length;
  if ($('fill')) $('fill').hidden = !editable(data).length;

  $('how-money').textContent = data.solar_price === null ? 'El dinero ahorrado es la energía generada por ese precio.'
    : `La energía de los paneles también se paga, a ${pesos(data.solar_price)} cada kWh según las facturas de ${data.solar_from}. El ahorro es la diferencia con el precio de la red, por la energía generada. No cuenta otros cobros de esas facturas, como el lucro cesante.`;
  $('how-price').textContent = data.price === null ? 'El precio de cada kWh sale de los recibos de luz. Todavía no hay ninguno con ese dato.'
    : `Cada kWh vale ${pesos(data.price)}: es el promedio de la energía comprada en ${data.price_from} según los recibos, sin contar alumbrado ni otros cargos.`;
  drawCharts(data, animate);
  drawEach(data, animate);
}

async function load({ quiet = false } = {}) {
  const mine = ++ticket;
  if (!quiet) $('board').classList.add('loading');
  try {
    const data = await request('/solar/datos' + (year ? `?year=${year}` : ''));
    if (mine !== ticket) return;
    year = data.year;
    history.replaceState(null, '', '#' + year);
    $('solar-error').hidden = true;
    $('board').classList.remove('waiting-first');
    if (JSON.stringify(data) !== JSON.stringify(board)) {
      board = data;
      draw(data, !quiet);
    }
  } catch (error) {
    if (mine !== ticket || quiet) return;
    $('solar-error').textContent = error.message;
    $('solar-error').hidden = false;
  }
  $('board').classList.remove('loading');
}

/* ---------- Meses anteriores, escritos a mano ---------- */
const editable = (data) => data.months.filter((m) => m.source === 'mano' || data.missing.includes(m.month));

if ($('fill')) {
  // También se puede tocar un mes vacío en la gráfica.
  $('months').addEventListener('click', (event) => { if (event.target.closest('.slot')?.querySelector('.gap')) $('fill').click(); });
  $('fill').onclick = () => {
    $('fill-title').textContent = `Energía generada en ${board.year}`;
    $('fill-months').replaceChildren(...editable(board).map((m) => {
      const input = el('input', { name: m.month, inputMode: 'decimal', autocomplete: 'off', maxLength: 14, placeholder: 'kWh', value: m.made === null ? '' : digits(m.made, 2) });
      return el('label', {}, capital(monthName(m.month)), input);
    }));
    $('fill-error').hidden = true;
    $('fill-dialog').showModal();
  };
}
$('fill-cancel').onclick = () => $('fill-dialog').close();
$('fill-form').onsubmit = async (event) => {
  event.preventDefault();
  if ($('fill-save').disabled) return;
  const months = Object.fromEntries([...$('fill-months').querySelectorAll('input')].map((i) => [i.name, i.value]));
  $('fill-save').disabled = true;
  $('fill-error').hidden = true;
  try {
    await request('/solar/meses', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ months }) });
    $('fill-dialog').close();
    toast('Meses guardados');
    load();
  } catch (error) {
    $('fill-error').textContent = error.message;
    $('fill-error').hidden = false;
  }
  $('fill-save').disabled = false;
};

/* ---------- Arranque ---------- */
new ResizeObserver(moveDoor).observe(document.querySelector('.services ul'));
let width = innerWidth;
addEventListener('resize', () => {
  if (board && innerWidth !== width) drawCharts(board, false);
  width = innerWidth;
});
document.querySelector('.office').addEventListener('scroll', () => { $('tip').hidden = true; });
setInterval(() => { moveSun(); if (!document.hidden && !$('fill-dialog').open) load({ quiet: true }); }, 60000);
load();
