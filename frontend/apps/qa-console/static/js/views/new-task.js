import { api, uploadFile } from '../api.js';
import { go, reload, shell } from '../main.js';
import { TASK_TYPES, asText, fieldTitle } from '../task-types.js';
import { html, onAction, onSubmit, reportError, show, splitBy, toast } from '../ui.js';
import { createDomain } from './domains.js';

const DRAFT = 'task-draft';

/** Opens the form with these values, for a next step or another run. */
export function prepareTask({ type, values, domainId, story, parentId, scope, documentIds }) {
  sessionStorage.setItem(DRAFT, JSON.stringify({ type, values, domainId, story, parentId, scope, documentIds, prepared: true }));
  go('#/new');
}

function readDraft() {
  try {
    return JSON.parse(sessionStorage.getItem(DRAFT)) || {};
  } catch {
    return {};
  }
}

export async function newTaskView(root, page) {
  const [{ domains }, { stories }] = await Promise.all([api('/api/domains?status=active'), api('/api/stories')]);
  const draft = readDraft();
  let type = TASK_TYPES[draft.type] ? draft.type : 'requirements_analysis';
  const remembered = draft.domainId ?? localStorage.getItem('domain');
  const domainId = domains.some(domain => domain.domain_id === remembered) ? remembered : domains[0]?.domain_id || '';
  let documents = null;
  let chosenDocuments = new Set(draft.documentIds || []);

  show(root, html`
    <header class="page-header"><div><h1>New task</h1>${draft.prepared && draft.parentId ? html`<p class="muted">The input is taken from <a href="#/task/${draft.parentId}">the previous task</a>. Check it before you run.</p>` : html`<p class="muted">Describe what you test. The model answers with the knowledge of the domain.</p>`}</div></header>
    <form class="task-form" id="task-form">
      <fieldset class="type-cards">
        <legend>What do you need?</legend>
        ${Object.entries(TASK_TYPES).map(([value, { label, hint }]) => html`
          <label class="type-card"><input type="radio" name="task_type" value="${value}" ${value === type ? 'checked' : ''} /><span><strong>${label}</strong><small>${hint}</small></span></label>
        `)}
      </fieldset>
      <div class="columns">
        <section class="card" aria-label="Input">
          <div class="card-title"><h2>Input</h2><button type="button" class="link" data-action="example">Fill in an example</button></div>
          <div class="stack" id="task-fields"></div>
        </section>
        <section class="card aside" aria-label="Settings">
          <h2>Settings</h2>
          <label>Domain
            <select name="domain_id">
              ${domains.map(domain => html`<option value="${domain.domain_id}" ${domain.domain_id === domainId ? 'selected' : ''}>${domain.name}</option>`)}
              <option value="" ${domainId ? '' : 'selected'}>No domain</option>
            </select>
          </label>
          ${domains.length ? '' : html`<button type="button" class="link" data-action="domain">Create a domain</button>`}
          <label>Story, feature or release <span class="hint">Optional, keeps related tasks together</span>
            <input name="story" list="stories" maxlength="255" placeholder="PAY-120 Buy chips" value="${draft.story || ''}" autocomplete="off" />
            <datalist id="stories">${stories.map(item => html`<option value="${item.story}"></option>`)}</datalist>
          </label>
          <label>Knowledge
            <select name="context_scope">
              <option value="domain_default">Find the best matches</option>
              <option value="manual_selection" ${draft.scope === 'manual_selection' ? 'selected' : ''}>Only the documents I choose</option>
            </select>
          </label>
          <div id="context-choice" class="choice" hidden></div>
          <label>Model <select name="model"></select></label>
          <p class="notice warning compact" id="external-warning" hidden></p>
          <button type="submit" class="button primary wide">Run task</button>
          <p class="muted" id="wait-hint">Without a GPU an answer takes several minutes. You can close the page, the result stays in Work.</p>
        </section>
      </div>
    </form>
  `);
  const form = root.querySelector('#task-form');
  const fields = root.querySelector('#task-fields');

  function drawFields(values) {
    show(fields, TASK_TYPES[type].fields.map(field => {
      const value = values[field.name];
      if (field.kind === 'numbers') {
        return html`<fieldset class="numbers"><legend>${field.label}</legend>${field.parts.map(part => html`
          <label>${fieldTitle(part)} <input name="${field.name}.${part}" type="number" min="0" max="1000000" step="1" inputmode="numeric" value="${value?.[part]}" /></label>
        `)}</fieldset>`;
      }
      const rows = field.tall ? 14 : field.kind === 'lines' ? 4 : 5;
      return html`
        <div class="field">
          <label for="f-${field.name}">${field.label}${field.hint ? html` <span class="hint">${field.hint}</span>` : ''}</label>
          ${field.file ? html`<label class="link file-link" title="PDF, Word, Excel, CSV, Markdown or text">Load from a file<input type="file" class="visually-hidden" data-target="${field.name}" accept=".pdf,.docx,.xlsx,.csv,.md,.txt,.feature,.html" /></label>` : ''}
          ${field.kind
            ? html`<textarea id="f-${field.name}" name="${field.name}" rows="${rows}" placeholder="${field.placeholder}" ${field.required ? 'required' : ''}>\n${asText(value)}</textarea>`
            : html`<input id="f-${field.name}" name="${field.name}" maxlength="${field.maxlength || 1000}" placeholder="${field.placeholder}" value="${asText(value)}" ${field.required ? 'required' : ''} />`}
        </div>`;
    }));
  }

  function readInput() {
    const data = new FormData(form);
    const input = {};
    TASK_TYPES[type].fields.forEach(field => {
      if (field.kind === 'numbers') {
        const entered = field.parts.filter(part => data.get(`${field.name}.${part}`));
        if (entered.length) input[field.name] = Object.fromEntries(entered.map(part => [part, Number(data.get(`${field.name}.${part}`))]));
        return;
      }
      const value = data.get(field.name)?.trim();
      if (value) input[field.name] = field.kind === 'lines' ? splitBy(value, '\n') : value;
    });
    return input;
  }

  // Values of other types are kept too, so a wrong click on a type loses nothing.
  let values = draft.values || {};
  function saveDraft() {
    const own = new Set(TASK_TYPES[type].fields.map(field => field.name));
    values = { ...Object.fromEntries(Object.entries(values).filter(([name]) => !own.has(name))), ...readInput() };
    sessionStorage.setItem(DRAFT, JSON.stringify({
      type, values, domainId: form.domain_id.value, story: form.story.value, scope: form.context_scope.value,
      documentIds: [...chosenDocuments], parentId: draft.parentId,
    }));
  }

  async function drawDocuments() {
    const box = root.querySelector('#context-choice');
    box.hidden = form.context_scope.value !== 'manual_selection';
    if (box.hidden) return;
    const id = form.domain_id.value;
    if (!id) {
      show(box, html`<p class="muted">Choose a domain first.</p>`);
      return;
    }
    if (documents?.domain !== id) {
      show(box, html`<p class="muted">Loading…</p>`);
      const files = (await api(`/api/domains/${id}/context-files?status=active`)).context_files;
      if (form.domain_id.value !== id) return;
      documents = { domain: id, files };
      chosenDocuments = new Set([...chosenDocuments].filter(item => files.some(file => file.context_file_id === item)));
    }
    show(box, documents.files.length ? documents.files.map(file => html`
      <label class="check"><input type="checkbox" value="${file.context_file_id}" ${chosenDocuments.has(file.context_file_id) ? 'checked' : ''} />${file.title}</label>
    `) : html`<p class="muted">This domain has no documents. <a href="#/knowledge?domain=${id}">Add them</a></p>`);
  }

  function drawModels(status) {
    if (!page.isOpen()) return;
    const select = form.model;
    const selected = select.value || localStorage.getItem('model');
    const local = status?.models.length ? status.models : [status?.default_model].filter(Boolean);
    const { external } = status || {};
    show(select, html`
      <optgroup label="On your own computer or server">${local.map(name => html`<option value="ollama ${name}">${name}</option>`)}</optgroup>
      ${external ? html`<optgroup label="External: ${external.host}">${external.models.map(name => html`<option value="openai ${name}">${name}</option>`)}</optgroup>` : ''}
    `);
    const fallback = status?.default_model_installed ? `ollama ${status.default_model.replace(/:latest$/, '')}` : select.options[0]?.value;
    select.value = [...select.options].some(option => option.value === selected) ? selected : fallback;
    drawWarning();
  }

  function drawWarning() {
    const external = form.model.value.startsWith('openai ');
    const warning = root.querySelector('#external-warning');
    warning.hidden = !external;
    root.querySelector('#wait-hint').hidden = external;
    if (external) warning.textContent = `The text of this task and the matching documents will be sent to ${shell.models.external.host}.`;
  }

  drawFields(values);
  drawModels(shell.models);
  shell.onModels = drawModels;
  page.onCleanup(() => { shell.onModels = null; });
  await drawDocuments();

  form.addEventListener('input', saveDraft);
  form.addEventListener('change', event => {
    const { target } = event;
    if (target.name === 'task_type') {
      saveDraft();
      type = target.value;
      drawFields(values);
      saveDraft();
    } else if (target.name === 'domain_id') {
      if (target.value) localStorage.setItem('domain', target.value);
      drawDocuments().catch(reportError);
    } else if (target.name === 'context_scope') {
      drawDocuments().catch(reportError);
    } else if (target.name === 'model') {
      localStorage.setItem('model', target.value);
      drawWarning();
    } else if (target.dataset.target) {
      loadFile(target).catch(reportError);
    } else if (target.closest('#context-choice')) {
      if (target.checked) chosenDocuments.add(target.value); else chosenDocuments.delete(target.value);
      saveDraft();
    }
  });

  async function loadFile(input) {
    const [file] = input.files;
    if (!file) return;
    const { text } = await uploadFile('/api/knowledge/extract', file);
    const field = form.elements[input.dataset.target];
    field.value = field.value.trim() ? `${field.value.trim()}\n\n${text}` : text;
    input.value = '';
    saveDraft();
    toast(`Text of ${file.name} added.`, 'success');
  }

  onAction(root, {
    example: () => { values = { ...TASK_TYPES[type].example }; drawFields(values); saveDraft(); },
    domain: async () => { if (await createDomain(domains)) { saveDraft(); await reload(); } },
  });
  // Ctrl or Cmd with Enter runs the task from any field.
  form.addEventListener('keydown', event => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) form.requestSubmit();
  });
  onSubmit(form, async data => {
    const manual = data.get('context_scope') === 'manual_selection';
    if (manual && !chosenDocuments.size) throw new Error('Choose at least one document, or let the console find the best matches.');
    // The browser accepts a field with only spaces.
    const input = readInput();
    const missing = TASK_TYPES[type].fields.filter(field => field.required && !input[field.name]?.length);
    if (missing.length) throw new Error(`Fill in: ${missing.map(field => field.label).join(', ')}.`);
    const [provider, model] = (data.get('model') || 'ollama ').split(' ');
    const created = await api('/api/tasks', 'POST', {
      domain_id: data.get('domain_id') || null,
      story: data.get('story').trim() || null,
      parent_task_id: draft.parentId || null,
      task_type: type,
      context_scope: data.get('context_scope'),
      selected_context_ids: manual ? [...chosenDocuments] : [],
      input,
      model_provider: provider,
      model_name: model || null,
    });
    sessionStorage.removeItem(DRAFT);
    go(`#/task/${created.task_id}`);
  });
}
