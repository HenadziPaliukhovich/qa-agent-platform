// Shell of the console: session, navigation and the state of the model.
import { api, session, setSession, whenSessionIsLost } from './api.js';
import { html, icon, onAction, openDialog, reportError, show } from './ui.js';
import { showLogin, showPasswordChange } from './views/login.js';
import { accountView } from './views/account.js';
import { domainView, domainsView } from './views/domains.js';
import { knowledgeView } from './views/knowledge.js';
import { newTaskView } from './views/new-task.js';
import { taskView } from './views/task.js';
import { teamView } from './views/team.js';
import { workView } from './views/work.js';

const app = document.getElementById('app');
const MODEL_CHECK_MS = 10000;
const MODEL_RECHECK_MS = 60000;

const ROUTES = [
  [/^work$/, workView, 'work'],
  [/^task\/([\w-]+)$/, taskView, 'work'],
  [/^new$/, newTaskView, 'new'],
  [/^knowledge$/, knowledgeView, 'knowledge'],
  [/^domains$/, domainsView, 'domains'],
  [/^domains\/([\w-]+)$/, domainView, 'domains'],
  [/^team$/, teamView, 'team'],
  [/^account$/, accountView, 'account'],
];

const NAVIGATION = [
  { id: 'work', label: 'Work', icon: 'work' },
  { id: 'new', label: 'New task', icon: 'plus' },
  { id: 'knowledge', label: 'Knowledge', icon: 'book' },
  { id: 'domains', label: 'Domains', icon: 'grid' },
  { id: 'team', label: 'Team', icon: 'people', lead: true },
  { id: 'account', label: 'Account', icon: 'user' },
];

/** What the views share. `leave` asks a view with unsaved input before another one is opened. */
export const shell = { models: null, onModels: null };

let current = { cleanup: null, leave: null, hash: '' };
let modelTimer = null;

function drawShell() {
  const items = NAVIGATION.filter(item => !item.lead || session.user.role === 'lead');
  show(app, html`
    <div class="shell">
      <aside class="sidebar">
        <a class="brand" href="#/work"><img src="/static/icon.svg" alt="" width="28" height="28" />QA Agent</a>
        <nav aria-label="Main">
          ${items.map(item => html`<a href="#/${item.id}" data-nav="${item.id}">${icon(item.icon)}<span>${item.label}</span></a>`)}
        </nav>
        <div class="sidebar-foot">
          <button type="button" class="model-status" id="model-status" data-action="model"><i class="dot"></i><span>Checking the model…</span></button>
        </div>
      </aside>
      <div class="column">
        <div id="banner"></div>
        <main id="main" tabindex="-1"></main>
      </div>
    </div>
  `);
  onAction(app.querySelector('.sidebar-foot'), { model: showModelDetails });
}

async function openRoute() {
  if (!session.user || session.user.must_change_password) return;
  const hash = location.hash.slice(2) || 'work';
  if (hash === current.hash) return;
  if (current.leave && !(await current.leave())) {
    history.replaceState(null, '', `#/${current.hash}`);
    return;
  }
  current.cleanup?.();
  document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
  const [path, query = ''] = hash.split('?');
  const route = ROUTES.find(([pattern]) => pattern.test(path));
  if (!route) {
    location.hash = '#/work';
    return;
  }
  const [pattern, view, nav] = route;
  const view_state = { cleanup: null, leave: null, hash };
  current = view_state;
  document.querySelectorAll('[data-nav]').forEach(link => {
    if (link.dataset.nav === nav) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  // A new element for every view: what an old one still loads cannot appear in it.
  const main = document.createElement('main');
  main.id = 'main';
  main.tabIndex = -1;
  document.getElementById('main').replaceWith(main);
  show(main, html`<p class="loading">Loading…</p>`);
  try {
    await view(main, {
      id: path.match(pattern)[1],
      query: new URLSearchParams(query),
      onLeave: callback => { view_state.leave = callback; },
      onCleanup: callback => { view_state.cleanup = callback; },
      isOpen: () => current === view_state,
      // Keeps the address in step with filters without opening the view again.
      setQuery: params => {
        // A slow view may ask for this after another one was opened.
        if (current !== view_state) return;
        const text = params.toString();
        view_state.hash = path + (text ? `?${text}` : '');
        history.replaceState(null, '', `#/${view_state.hash}`);
      },
    });
    if (current !== view_state) return;
    document.title = `${main.querySelector('h1')?.textContent || 'Work'} · QA Agent Console`;
  } catch (error) {
    if (current !== view_state) return;
    show(main, html`
      <div class="empty">
        <h1>This page did not open</h1>
        <p>${error.message}</p>
        <div class="actions center"><button type="button" class="button" data-action="again">Try again</button><a class="button" href="#/work">Go to Work</a></div>
      </div>
    `);
    onAction(main, { again: reload });
  }
  window.scrollTo(0, 0);
}

export function reload() {
  current.hash = '';
  current.leave = null;
  return openRoute();
}

export function go(hash) {
  current.leave = null;
  location.hash = hash;
}

// --- Model ---------------------------------------------------------------

async function checkModel() {
  clearTimeout(modelTimer);
  if (!session.user || session.user.must_change_password) return;
  let status = null;
  try {
    status = await api('/api/models');
  } catch (error) {
    console.warn(error);
  }
  shell.models = status;
  drawModel(status);
  shell.onModels?.(status);
  modelTimer = setTimeout(checkModel, status?.models.length ? MODEL_RECHECK_MS : MODEL_CHECK_MS);
}

function describeModel(status) {
  if (!status) return { kind: 'danger', text: 'Model status unknown', help: 'The model service does not answer. Look at the logs of qa_llm_gateway.' };
  const { models, default_model: name } = status;
  if (!status.reachable) {
    return {
      kind: 'danger', text: 'Model is not running',
      help: `Ollama does not answer at ${status.ollama_url}. Start Ollama on this computer, or start the stack together with Ollama:`,
      command: './scripts/start-all.sh',
    };
  }
  if (!models.length) {
    return {
      kind: 'warning', text: 'Model is being downloaded',
      help: `${name} is not installed yet. The first start downloads about 2 GB, and this message disappears when it is ready. `
        + 'If Ollama runs on your computer and not in a container, install the model yourself:',
      command: `ollama pull ${name}`,
    };
  }
  return {
    kind: 'success', text: `Model ready: ${status.default_model_installed ? name : models[0]}`,
    help: status.default_model_installed ? '' : `The default model ${name} is not installed, so ${models[0]} is used.`,
  };
}

function drawModel(status) {
  const { kind, text, help, command } = describeModel(status);
  const element = document.getElementById('model-status');
  if (!element) return;
  show(element, html`<i class="dot ${kind}"></i><span>${text}</span>`);
  show(document.getElementById('banner'), kind === 'success' ? '' : html`
    <div class="notice ${kind}">${icon('warning')}<div><strong>${text}.</strong> ${help}${command ? html` <code>${command}</code>` : ''}</div></div>
  `);
}

function showModelDetails() {
  const status = shell.models;
  const { text, help, command } = describeModel(status);
  return openDialog('Models', html`
    <p>${text}. ${help}</p>
    ${command ? html`<p><code>${command}</code></p>` : ''}
    ${status?.models.length ? html`
      <h3>On your own computer or server</h3>
      <ul>${status.models.map(name => html`<li>${name}${name === status.default_model.replace(/:latest$/, '') ? ' (default)' : ''}</li>`)}</ul>
      <p class="muted">Texts and documents stay on it. To add a model run <code>ollama pull NAME</code>, it then appears here.</p>
    ` : ''}
    ${status?.external ? html`
      <h3>External service: ${status.external.host}</h3>
      <ul>${status.external.models.map(name => html`<li>${name}</li>`)}</ul>
      <p class="muted">When you choose one of these for a task, its text and the matching documents are sent to ${status.external.host}.</p>
    ` : html`<p class="muted">No external service is configured: nothing is sent out.</p>`}
  `);
}

// --- Start ---------------------------------------------------------------

async function start() {
  if (!session.user) {
    current.cleanup?.();
    current = { cleanup: null, leave: null, hash: '' };
    clearTimeout(modelTimer);
    await showLogin(app);
    return start();
  }
  if (session.user.must_change_password) {
    await showPasswordChange(app);
    return start();
  }
  drawShell();
  current.hash = '';
  checkModel();
  return openRoute();
}

export async function restart() {
  setSession(await api('/api/auth/me'));
  return start();
}

let restarting = false;
whenSessionIsLost(async () => {
  // Several requests can fail at once.
  if (restarting || !session.user) return;
  restarting = true;
  try {
    setSession(await api('/api/auth/me'));
  } finally {
    restarting = false;
  }
  start();
});
window.addEventListener('hashchange', openRoute);
// An open menu closes with a click elsewhere or Escape.
document.addEventListener('click', event => document.querySelectorAll('details.menu[open]').forEach(menu => {
  if (!menu.contains(event.target) || event.target.closest('a')) menu.open = false;
}));
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') document.querySelectorAll('details.menu[open]').forEach(menu => { menu.open = false; });
});
window.addEventListener('beforeunload', event => {
  if (current.leave && current.leave.isDirty?.()) event.preventDefault();
});

restart().catch(error => {
  show(app, html`<div class="empty"><h1>The console did not start</h1><p>${error.message}</p></div>`);
  reportError(error);
});
