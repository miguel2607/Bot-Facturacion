'use strict';
/* Lo que comparten el panel de facturas y el de administración. */

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

/* ---------- Formatos ---------- */
function money(value, currency) {
  if (value === null || value === undefined) return 'Sin total';
  const digits = Number.isInteger(value) ? 0 : 2;
  const number = new Intl.NumberFormat('es-CO', {
    minimumFractionDigits: digits, maximumFractionDigits: 2,
  }).format(value);
  if (!currency) return number;
  return currency === 'COP' ? `$ ${number}` : `${currency} ${number}`;
}

function day(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value || '');
  if (!m) return value || 'Sin fecha';
  const date = new Date(+m[1], +m[2] - 1, +m[3]);
  return `${date.getDate()} ${date.toLocaleDateString('es-CO', { month: 'short' }).replace('.', '')} ${m[1]}`;
}

/* ---------- Peticiones ---------- */
async function request(url, options = {}) {
  let response;
  try {
    response = await fetch(url, { ...options, signal: AbortSignal.timeout(120000) });
  } catch (error) {
    throw new Error(error.name === 'TimeoutError'
      ? 'La respuesta tardó demasiado. Vuelve a intentarlo.'
      : 'No hay conexión con el panel. Comprueba que siga encendido.');
  }
  const data = await response.json().catch(() => null);
  if (response.status === 401) {
    location.assign('/entrar');
    throw new Error('La sesión caducó. Vuelve a entrar.');
  }
  if (!response.ok || !data) throw new Error(data?.error || 'El panel falló al responder. Vuelve a intentarlo.');
  return data;
}

/* ---------- Efectos ---------- */
// Total de caja registradora: cada cifra es una rueda 0-9 que gira hasta su valor.
function rollNumber(node, text) {
  if (node.dataset.value === text) return;
  node.dataset.value = text;
  const reel = node.querySelector('.reel') || node.appendChild(el('span', { className: 'reel' }));
  reel.setAttribute('aria-hidden', 'true');
  (node.querySelector('.sr') || node.appendChild(el('span', { className: 'sr' }))).textContent = text;
  const old = [...reel.children];
  const chars = [...text];
  // Se alinea por la derecha para que unidades, decenas y miles conserven su rueda.
  const next = chars.map((char, i) => {
    const previous = old[old.length - chars.length + i];
    if (!/\d/.test(char)) return el('span', { className: 'fixed', textContent: char });
    const wheel = previous?.classList.contains('wheel') ? previous
      : el('span', { className: 'wheel' }, el('span', { textContent: '0\n1\n2\n3\n4\n5\n6\n7\n8\n9' }));
    wheel.firstChild.style.transitionDelay = `${(chars.length - i) * 35}ms`;
    return wheel;
  });
  reel.replaceChildren(...next);
  reel.getBoundingClientRect();  // fija la posición inicial antes de girar
  chars.forEach((char, i) => {
    if (/\d/.test(char)) next[i].firstChild.style.transform = `translateY(${-char * 10}%)`;
  });
}

// La puerta pintada se desliza hasta el servicio elegido.
function moveDoor() {
  const button = document.querySelector('[aria-current]');
  const door = document.querySelector('.door');
  if (!button) return;
  const li = button.parentElement;
  Object.assign(door.style, {
    width: `${li.offsetWidth}px`, height: `${li.offsetHeight}px`,
    transform: `translate(${li.offsetLeft}px, ${li.offsetTop}px)`,
  });
}

/* ---------- Menú de la cuenta (tableta y teléfono) ---------- */
function openAccount(open) {
  $('account-menu').classList.toggle('open', open);
  $('account').setAttribute('aria-expanded', String(open));
}
$('account').onclick = () => openAccount($('account').getAttribute('aria-expanded') !== 'true');
document.addEventListener('pointerdown', (event) => {
  if (!event.target.closest('#account, #account-menu')) openAccount(false);
});
document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || $('account').getAttribute('aria-expanded') !== 'true') return;
  openAccount(false);
  $('account').focus();
});

/* ---------- Iconos ---------- */
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', `#i-${name}`);
  svg.append(use);
  return svg;
}

/* ---------- Avisos y tablas ---------- */
let toastTimer;

function toast(message, undo) {
  const box = $('toast');
  const button = undo && el('button', { type: 'button', textContent: 'Deshacer' });
  if (button) button.onclick = () => { button.disabled = true; undo(); };
  box.replaceChildren(el('span', { textContent: message }), ...(button ? [button] : []));
  box.hidden = false;
  clearTimeout(toastTimer);
  const hide = () => {
    // No desaparece mientras se usa con el ratón o el teclado.
    if (box.matches(':hover, :focus-within')) toastTimer = setTimeout(hide, 2000);
    else box.hidden = true;
  };
  toastTimer = setTimeout(hide, undo ? 15000 : 5000);
}

function table(head, rows, numeric = []) {
  const cell = (tag, content, i) => {
    const node = el(tag, { className: numeric[i] ? 'num' : '' });
    node.append(...(Array.isArray(content) ? content : [content]));
    return node;
  };
  return el('div', { className: 'scroll' }, el('table', {},
    el('thead', {}, el('tr', {}, ...head.map((c, i) => cell('th', c, i)))),
    el('tbody', {}, ...rows.map((row) => el('tr', {}, ...row.map((c, i) => cell('td', c, i)))))));
}

/* ---------- Cifras y gráficas ---------- */
function facts(target, list) {
  target.replaceChildren(...list.map(([label, value]) => el('div', {}, el('dt', { textContent: label }), el('dd', { textContent: value }))));
}

function niceSteps(max) {
  if (!max) return [];
  const raw = max / 3;
  const base = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * base).find((n) => n >= raw);
  return Array.from({ length: Math.ceil(max / step) }, (_, i) => (i + 1) * step);
}
