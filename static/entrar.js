'use strict';

const form = document.getElementById('entry-form');
const enter = document.getElementById('enter');
const label = enter.textContent;

for (const button of document.querySelectorAll('.reveal')) {
  const input = document.getElementById(button.getAttribute('aria-controls'));
  button.hidden = false;
  button.onclick = () => {
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    button.setAttribute('aria-pressed', String(show));
    button.setAttribute('aria-label', show ? 'Ocultar contraseña' : 'Mostrar contraseña');
    input.focus();
  };
}

// Las mismas reglas que comprueba el servidor, a la vista mientras se escribe.
const rules = document.getElementById('rules');
if (rules) {
  const next = document.getElementById('new');
  const again = document.getElementById('again');
  const minimum = next.minLength;
  form.oninput = () => {
    const text = next.value;
    const passed = {
      long: text.length >= minimum,
      hard: new Set(text).size >= 5 && !text.toLowerCase().includes(form.dataset.name),
      same: text !== '' && text === again.value,
    };
    for (const li of rules.children) li.classList.toggle('ok', passed[li.dataset.rule]);
  };
}

form.onsubmit = () => {
  for (const input of form.querySelectorAll('.password input')) input.type = 'password';
  enter.disabled = true;
  enter.textContent = rules ? 'Guardando…' : 'Entrando…';
};
// Al volver con el botón Atrás, el formulario debe poder usarse otra vez.
window.onpageshow = () => { enter.disabled = false; enter.textContent = label; };
