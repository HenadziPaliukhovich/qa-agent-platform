// Small helpers for the views: safe templates, icons, messages and dialogs.

class Html {
  constructor(text) { this.text = text; }
  toString() { return this.text; }
}

export const escapeHtml = value => String(value ?? '')
  .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

function render(value) {
  if (value instanceof Html) return value.text;
  if (Array.isArray(value)) return value.map(render).join('');
  return value === false || value === null || value === undefined ? '' : escapeHtml(value);
}

/** Template tag: everything inserted is escaped, except other html`` templates. */
export const html = (parts, ...values) => new Html(parts.reduce((text, part, index) => text + render(values[index - 1]) + part));

export function show(element, content) {
  element.innerHTML = render(content);
  return element;
}

const ICONS = {
  work: 'M4 6h16M4 12h16M4 18h10',
  plus: 'M12 5v14M5 12h14',
  book: 'M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3V4zM5 17a3 3 0 0 1 3-3h11',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  people: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0M16 4.3a3.5 3.5 0 0 1 0 6.4M18 14.2a6.5 6.5 0 0 1 3.5 5.8',
  user: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4.5 20.5a7.5 7.5 0 0 1 15 0',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  edit: 'M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  download: 'M12 4v11M7 11l5 5 5-5M5 20h14',
  repeat: 'M4 12a8 8 0 0 1 14-5.3L20 9M20 4v5h-5M20 12a8 8 0 0 1-14 5.3L4 15M4 20v-5h5',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13',
  upload: 'M12 16V5M7 9l5-5 5 5M5 20h14',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM16.2 16.2L21 21',
  next: 'M5 12h14M13 6l6 6-6 6',
  stop: 'M7 7h10v10H7z',
  warning: 'M12 4l9 16H3L12 4zM12 10v4M12 17v.5',
  close: 'M6 6l12 12M18 6L6 18',
  up: 'M12 19V6M6 12l6-6 6 6',
};

export const icon = name => new Html(
  `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`,
);

export function toast(message, kind = 'info') {
  const element = document.createElement('div');
  element.className = `toast ${kind}`;
  show(element, html`<span>${message}</span><button type="button" class="icon-button" aria-label="Close">${icon('close')}</button>`);
  element.querySelector('button').addEventListener('click', () => element.remove());
  const box = document.getElementById('toasts');
  // Inside an open dialog, because it covers the rest of the page.
  (document.querySelector('dialog[open]') ? moveInto(box) : box).append(element);
  setTimeout(() => element.remove(), kind === 'error' ? 12000 : 5000);
}

function moveInto(box) {
  document.querySelector('dialog[open]').append(box);
  return box;
}

export const reportError = error => {
  console.warn(error);
  toast(error.message, 'error');
};

/** Runs an action of a button or a form: blocks a second click and shows the error. */
export async function busy(button, action) {
  if (button) {
    if (button.disabled) return undefined;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
  }
  try {
    return await action();
  } catch (error) {
    reportError(error);
    return undefined;
  } finally {
    if (button) {
      button.disabled = false;
      button.removeAttribute('aria-busy');
    }
  }
}

export function onSubmit(form, action) {
  form.addEventListener('submit', event => {
    event.preventDefault();
    return busy(event.submitter || form.querySelector('[type="submit"]'), () => action(new FormData(form), event.submitter));
  });
}

/** Calls handlers[name] for a click on an element with data-action="name". */
export function onAction(root, handlers) {
  root.addEventListener('click', event => {
    const target = event.target.closest('[data-action]');
    if (target && root.contains(target) && handlers[target.dataset.action]) {
      event.preventDefault();
      busy(target.tagName === 'BUTTON' ? target : null, () => handlers[target.dataset.action](target));
    }
  });
}

/** Opens a dialog with this content. `setup(dialog, close)` connects it; resolves with the value given to close. */
export function openDialog(title, content, setup = () => {}) {
  return new Promise(resolve => {
    const dialog = document.createElement('dialog');
    show(dialog, html`
      <header class="dialog-header">
        <h2 id="dialog-title">${title}</h2>
        <button type="button" class="icon-button" data-close aria-label="Close">${icon('close')}</button>
      </header>
      ${content}
    `);
    dialog.setAttribute('aria-labelledby', 'dialog-title');
    let result;
    const close = value => { result = value; dialog.close(); };
    dialog.addEventListener('click', event => event.target.closest('[data-close]') && close());
    dialog.addEventListener('close', () => {
      const toasts = dialog.querySelector('#toasts');
      if (toasts) document.body.append(toasts);
      dialog.remove();
      resolve(result);
    });
    document.body.append(dialog);
    setup(dialog, close);
    dialog.showModal();
  });
}

export function confirmDialog(title, message, action, danger = true) {
  return openDialog(title, html`
    <p>${message}</p>
    <div class="actions end">
      <button type="button" class="button" data-close>Cancel</button>
      <button type="button" class="button ${danger ? 'danger' : 'primary'}" data-yes autofocus>${action}</button>
    </div>
  `, (dialog, close) => dialog.querySelector('[data-yes]').addEventListener('click', () => close(true)));
}

export async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // Without HTTPS a browser gives no access to the clipboard.
    const area = document.createElement('textarea');
    area.value = text;
    (document.querySelector('dialog[open]') || document.body).append(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
  toast(message);
}

export const splitBy = (value, separator) => (value || '').split(separator).map(item => item.trim()).filter(Boolean);

export const plural = (count, one, many = `${one}s`) => `${count.toLocaleString('en')} ${count === 1 ? one : many}`;

export function formatDate(value) {
  const date = new Date(value);
  const today = new Date();
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  if (date.toDateString() === today.toDateString()) return `Today, ${time}`;
  const options = { day: 'numeric', month: 'short', ...(date.getFullYear() === today.getFullYear() ? {} : { year: 'numeric' }) };
  return `${date.toLocaleDateString('en-GB', options)}, ${time}`;
}

export function formatDuration(from, to = Date.now()) {
  const seconds = Math.max(0, Math.round((new Date(to) - new Date(from)) / 1000));
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)} h ${Math.floor(seconds % 3600 / 60)} min`;
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, '0')} s`;
}
