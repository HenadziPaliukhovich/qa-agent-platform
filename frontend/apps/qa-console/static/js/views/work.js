import { api, session } from '../api.js';
import { TASK_TYPES, isFinal, taskLabel, taskStatus, taskTitle } from '../task-types.js';
import { formatDate, html, icon, onAction, plural, reportError, show } from '../ui.js';

const PAGE_SIZE = 20;
const POLL_MS = 4000;

// One list of statuses for people; the API has a state, a review and a fallback flag.
const STATUSES = {
  active: ['In progress', { state: 'running' }],
  draft: ['Drafts to review', { review: 'draft' }],
  approved: ['Approved', { review: 'approved' }],
  template: ['No answer', { state: 'completed', fallback: 'true' }],
  failed: ['Failed', { state: 'failed' }],
  cancelled: ['Cancelled', { state: 'cancelled' }],
  created: ['In the queue', { state: 'created' }],
};

export async function workView(root, page) {
  const filters = Object.fromEntries(['q', 'task_type', 'status', 'domain_id', 'story', 'mine'].map(name => [name, page.query.get(name) || '']));
  let offset = Number(page.query.get('offset')) || 0;
  let tab = page.query.get('tab') || 'tasks';
  let timer = null;
  page.onCleanup(() => clearTimeout(timer));

  const { domains } = await api('/api/domains');
  const domainName = id => domains.find(domain => domain.domain_id === id)?.name || '—';
  const option = (value, label, selected) => html`<option value="${value}" ${value === selected ? 'selected' : ''}>${label}</option>`;

  show(root, html`
    <header class="page-header">
      <div><h1>Work</h1><p class="muted">Every task of the team with its result.</p></div>
      <a class="button primary" href="#/new">${icon('plus')}New task</a>
    </header>
    <div class="tabs" role="tablist">
      <button type="button" role="tab" data-action="tab" data-tab="tasks" aria-selected="${tab === 'tasks'}">Tasks</button>
      <button type="button" role="tab" data-action="tab" data-tab="stories" aria-selected="${tab === 'stories'}">Stories</button>
    </div>
    <form class="toolbar" id="task-filter-form">
      <label class="search">${icon('search')}<span class="visually-hidden">Search in tasks and results</span>
        <input name="q" type="search" maxlength="200" placeholder="Search in tasks and results" value="${filters.q}" /></label>
      <label><span class="visually-hidden">Status</span><select name="status">${option('', 'Any status', filters.status)}${Object.entries(STATUSES).map(([value, [label]]) => option(value, label, filters.status))}</select></label>
      <label><span class="visually-hidden">Type</span><select name="task_type">${option('', 'Any type', filters.task_type)}${Object.entries(TASK_TYPES).map(([value, { label }]) => option(value, label, filters.task_type))}</select></label>
      <label><span class="visually-hidden">Domain</span><select name="domain_id">${option('', 'Any domain', filters.domain_id)}${domains.map(domain => option(domain.domain_id, domain.name, filters.domain_id))}</select></label>
      <label class="check"><input type="checkbox" name="mine" value="true" ${filters.mine ? 'checked' : ''} />Only mine</label>
    </form>
    <div id="story-filter"></div>
    <div id="task-list" aria-live="off"></div>
  `);
  const form = root.querySelector('form');
  const list = root.querySelector('#task-list');

  function syncAddress() {
    const params = new URLSearchParams(Object.entries({ ...filters, tab: tab === 'tasks' ? '' : tab, offset: offset || '' }).filter(([, value]) => value));
    page.setQuery(params);
    form.hidden = tab === 'stories';
    show(root.querySelector('#story-filter'), filters.story && tab === 'tasks' ? html`
      <p class="chip">Story: <strong>${filters.story}</strong><button type="button" class="icon-button" data-action="all-stories" aria-label="Show all stories">${icon('close')}</button></p>` : '');
  }

  function apiParams() {
    const { status, ...rest } = filters;
    const values = { ...rest, ...(STATUSES[status]?.[1] || {}), limit: PAGE_SIZE, offset };
    return new URLSearchParams(Object.entries(values).filter(([, value]) => value !== ''));
  }

  function drawTasks({ tasks, total }) {
    if (!tasks.length) {
      const filtered = Object.values(filters).some(Boolean);
      show(list, filtered
        ? html`<div class="empty"><h2>Nothing found</h2><p>No task matches these filters.</p><div class="actions center"><button type="button" class="button" data-action="reset">Clear the filters</button></div></div>`
        : firstSteps(domains));
      return;
    }
    const last = offset + tasks.length;
    show(list, html`
      <div class="table-card">
        <table class="table stacked tasks">
          <thead><tr><th>Task</th><th>Status</th><th>Domain</th><th>Author</th><th>Created</th></tr></thead>
          <tbody>
            ${tasks.map(task => {
              const status = taskStatus(task);
              return html`
                <tr data-task="${task.task_id}">
                  <td>
                    <a class="strong" href="#/task/${task.task_id}">${taskTitle(task)}</a>
                    <div class="muted">${taskLabel(task.task_type)}${task.story ? html` · <button type="button" class="link" data-action="story" data-story="${task.story}">${task.story}</button>` : ''}</div>
                  </td>
                  <td data-label="Status"><span class="status ${status.kind}">${status.label}</span></td>
                  <td data-label="Domain">${domainName(task.domain_id)}</td>
                  <td data-label="Author">${task.created_by || '—'}</td>
                  <td data-label="Created">${formatDate(task.created_at)}</td>
                </tr>`;
            })}
          </tbody>
        </table>
      </div>
      <div class="pager">
        <span class="muted">${offset + 1}–${last} of ${total}</span>
        <button type="button" class="button small" data-action="previous" ${offset ? '' : 'disabled'}>Previous</button>
        <button type="button" class="button small" data-action="following" ${last < total ? '' : 'disabled'}>Next</button>
      </div>
    `);
  }

  function drawStories({ stories }) {
    show(list, stories.length ? html`
      <div class="table-card"><table class="table stacked">
        <thead><tr><th>Story</th><th>Tasks</th><th>Last used</th></tr></thead>
        <tbody>${stories.map(item => html`
          <tr><td><button type="button" class="link strong" data-action="story" data-story="${item.story}">${item.story}</button></td>
            <td data-label="Tasks">${plural(item.tasks, 'task')}</td><td data-label="Last used">${formatDate(item.last_used_at)}</td></tr>`)}
        </tbody></table></div>` : html`
      <div class="empty"><h2>No stories yet</h2><p>Enter a story, a feature or a release in a task, for example “PAY-120 Buy chips”. Its analysis, test cases and report then stay together here.</p></div>`);
  }

  async function load() {
    clearTimeout(timer);
    syncAddress();
    const asked = JSON.stringify([tab, filters, offset]);
    const data = await api(tab === 'stories' ? '/api/stories' : `/api/tasks?${apiParams()}`);
    if (!page.isOpen() || asked !== JSON.stringify([tab, filters, offset])) return;
    if (tab === 'stories') {
      drawStories(data);
      return;
    }
    if (!data.tasks.length && offset) {
      offset = 0;
      await load();
      return;
    }
    drawTasks(data);
    if (data.tasks.some(task => !isFinal(task.state))) timer = setTimeout(() => load().catch(reportError), POLL_MS);
  }

  const change = () => { offset = 0; return load(); };
  let typing = null;
  form.addEventListener('submit', event => event.preventDefault());
  form.addEventListener('input', event => {
    filters[event.target.name] = event.target.type === 'checkbox' ? (event.target.checked ? 'true' : '') : event.target.value.trim();
    clearTimeout(typing);
    typing = setTimeout(() => change().catch(reportError), event.target.name === 'q' ? 300 : 0);
  });
  onAction(root, {
    tab: button => {
      tab = button.dataset.tab;
      root.querySelectorAll('[role="tab"]').forEach(item => item.setAttribute('aria-selected', item === button));
      return change();
    },
    story: button => {
      filters.story = button.dataset.story;
      tab = 'tasks';
      root.querySelectorAll('[role="tab"]').forEach(item => item.setAttribute('aria-selected', item.dataset.tab === 'tasks'));
      return change();
    },
    'all-stories': () => { filters.story = ''; return change(); },
    reset: () => {
      Object.keys(filters).forEach(name => { filters[name] = ''; });
      form.querySelectorAll('select, input').forEach(field => { if (field.type === 'checkbox') field.checked = false; else field.value = ''; });
      return change();
    },
    previous: () => { offset = Math.max(0, offset - PAGE_SIZE); return load(); },
    following: () => { offset += PAGE_SIZE; return load(); },
  });
  await load();
}

function firstSteps(domains) {
  const documents = domains.reduce((sum, domain) => sum + domain.context_files_count, 0);
  const steps = [
    ['Create a domain', 'The product area that you test, such as Payments.', '#/domains', domains.length > 0],
    ['Add its documents', 'Rules, limits and specifications, so that the answers use your facts.', '#/knowledge', documents > 0],
    ['Run the first task', 'Try it with an example, or paste a requirement.', '#/new', false],
  ];
  return html`
    <div class="card first-steps">
      <h2>Welcome, ${session.user.display_name}</h2>
      <p class="muted">Three steps to the first result:</p>
      <ol>${steps.map(([title, text, href, done]) => html`
        <li class="${done ? 'done' : ''}"><a href="${href}"><strong>${title}</strong><span class="muted">${text}</span></a>${done ? html`<span class="status success">${icon('check')}Done</span>` : ''}</li>`)}
      </ol>
    </div>`;
}
