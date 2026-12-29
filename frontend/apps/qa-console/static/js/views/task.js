import { api, session } from '../api.js';
import { go, shell } from '../main.js';
import { CHOICES, HIDDEN_RESULT_FIELDS, asText, fieldTitle, isFinal, nextStep, taskLabel, taskStatus, taskTitle } from '../task-types.js';
import {
  confirmDialog, copyText, formatDate, formatDuration, html, icon, onAction, onSubmit, openDialog, plural, show, splitBy, toast,
} from '../ui.js';
import { prepareTask } from './new-task.js';

const POLL_MS = 2000;
const VERDICTS = {
  ready: 'success', approved: 'success', caution: 'warning', needs_improvement: 'warning', needs_review: 'warning', pending: 'muted',
  not_ready: 'danger', major_rework: 'danger', high: 'danger', medium: 'warning', low: 'muted',
};

function explainFallback(reason = '') {
  if (reason.startsWith('empty_')) return 'The answer had no usable content. Try again or choose a stronger model.';
  if (reason.includes('unsupported_provider')) return 'This way to reach a model is not set up. Choose another model.';
  const text = reason.replace(/^llm_gateway_error: (HTTP \d+: )?/, '');
  return text ? `${text.replace(/[.\s]+$/, '')}.` : '';
}

// --- Result ----------------------------------------------------------------

const list = items => html`<ul>${items.map(item => html`<li>${asText(item)}</li>`)}</ul>`;

function resultFields(result) {
  return Object.entries(result).filter(([name, value]) => (
    !HIDDEN_RESULT_FIELDS.has(name) && value !== '' && value !== null
    && (Array.isArray(value) ? value.length : typeof value !== 'object' || Object.keys(value).length)
  ));
}

function drawField([name, value]) {
  if (CHOICES[name]) return html`<section class="result-field"><h3>${fieldTitle(name)}</h3><span class="status ${VERDICTS[value] || 'muted'}">${fieldTitle(value)}</span></section>`;
  if (name === 'readiness_score') return html`<section class="result-field"><h3>Readiness score</h3><p>${value} of 100 <span class="muted">(estimate of the model)</span></p></section>`;
  if (name === 'pass_fail_blocked') {
    return html`<section class="result-field wide-field"><h3>Test results</h3><div class="figures">${['passed', 'failed', 'blocked'].map(part => html`
      <div><strong>${value[part]}</strong><span class="muted">${fieldTitle(part)}: ${value[part]}</span></div>`)}</div></section>`;
  }
  const content = Array.isArray(value) ? list(value) : typeof value === 'object'
    ? list(Object.entries(value).map(([key, item]) => `${fieldTitle(key)}: ${asText(item)}`))
    : html`<p>${value}</p>`;
  return html`<section class="result-field wide-field"><h3>${fieldTitle(name)}</h3>${content}</section>`;
}

function drawTestCase(testCase) {
  return html`
    <article class="test-case">
      <header><h3><span class="muted">${testCase.id}</span> ${testCase.title}</h3>
        <div class="tags"><span class="status ${VERDICTS[testCase.priority]}">${testCase.priority}</span><span class="status muted">${testCase.type}</span></div></header>
      ${testCase.preconditions?.length ? html`<div><h4>Before</h4>${list(testCase.preconditions)}</div>` : ''}
      ${testCase.steps?.length ? html`<div><h4>Steps</h4><ol>${testCase.steps.map(step => html`<li>${step}</li>`)}</ol></div>` : ''}
      <div><h4>Expected</h4><p>${testCase.expected_result || '—'}</p></div>
    </article>`;
}

function drawResult(result) {
  const fields = resultFields(result);
  const isShort = ([name]) => CHOICES[name] || name === 'readiness_score';
  return html`
    <h2 class="visually-hidden">Result</h2>
    <div class="card result">
      ${result.summary ? html`<section class="result-field wide-field"><h3>Summary</h3><p class="lead">${result.summary}</p></section>` : ''}
      ${fields.some(isShort) ? html`<div class="verdicts">${fields.filter(isShort).map(drawField)}</div>` : ''}
      ${fields.filter(field => !isShort(field)).map(drawField)}
    </div>
    ${result.test_cases?.length ? html`<h2 class="section-title">${plural(result.test_cases.length, 'test case')}</h2><div class="stack">${result.test_cases.map(drawTestCase)}</div>` : ''}
  `;
}

/** What the platform could not find in the input or the documents, until an editor removes it. */
function drawUnverified(result) {
  const { unverified = [], used_context, source_context, generated_by, domain_id, ...rest } = result;
  const text = JSON.stringify(rest);
  const left = unverified.filter(item => text.includes(item));
  return left.length ? html`<div class="notice warning" id="unverified">${icon('warning')}<div><strong>Check these:</strong> ${left.join(', ')}. The task and the documents do not contain them, the model may have invented them.</div></div>` : '';
}

function drawKnowledge(result) {
  const used = result?.used_context || [];
  return html`<div class="card" id="used-context">
    <h2>Documents that the model read</h2>
    ${used.length ? used.map(item => html`<details><summary>${item.title || item.context_file_id}</summary><p class="document-text">${item.preview}…</p></details>`)
      : html`<p class="muted">No document matched this task, so the answer rests only on the text of the task.</p>`}
  </div>`;
}

function drawInput(task) {
  const input = task.input.input || {};
  return html`<div class="card" id="task-input">${Object.entries(input).filter(([, value]) => asText(value)).map(([name, value]) => html`
    <section class="result-field wide-field"><h3>${fieldTitle(name)}</h3>${Array.isArray(value) ? list(value)
      : typeof value === 'object' ? html`<p>${Object.entries(value).map(([key, item]) => `${fieldTitle(key)}: ${asText(item)}`).join(', ')}</p>`
        : html`<p class="document-text">${value}</p>`}</section>`)}</div>`;
}

// --- Editor ----------------------------------------------------------------

const select = (name, value, choices) => html`<select name="${name}">${[...new Set([...choices, value])].filter(Boolean).map(item => html`
  <option value="${item}" ${item === value ? 'selected' : ''}>${fieldTitle(item)}</option>`)}</select>`;

function drawCaseEditor(testCase, index) {
  return html`
    <fieldset class="test-case editor" data-case="${index}" data-id="${testCase.id}">
      <legend class="visually-hidden">Test case ${testCase.id}</legend>
      <div class="case-tools"><strong>${testCase.id}</strong>
        <button type="button" class="icon-button" data-action="case-up" aria-label="Move ${testCase.id} up" title="Move up">${icon('up')}</button>
        <button type="button" class="icon-button" data-action="case-copy" aria-label="Copy ${testCase.id}" title="Add a copy">${icon('copy')}</button>
        <button type="button" class="icon-button" data-action="case-delete" aria-label="Delete ${testCase.id}" title="Delete">${icon('trash')}</button></div>
      <label>Title <input name="title" value="${testCase.title}" maxlength="500" required /></label>
      <div class="pair"><label>Priority ${select('priority', testCase.priority, CHOICES.priority)}</label><label>Type ${select('type', testCase.type, CHOICES.type)}</label></div>
      <label>Before <span class="hint">One per line</span><textarea name="preconditions" rows="2">\n${(testCase.preconditions || []).join('\n')}</textarea></label>
      <label>Steps <span class="hint">One per line</span><textarea name="steps" rows="${Math.max(3, testCase.steps.length + 1)}">\n${testCase.steps.join('\n')}</textarea></label>
      <label>Expected result <textarea name="expected_result" rows="2">\n${testCase.expected_result}</textarea></label>
    </fieldset>`;
}

function editableFields(result) {
  return Object.entries(result).filter(([name]) => !HIDDEN_RESULT_FIELDS.has(name));
}

function drawEditor(task) {
  const { result } = task;
  return html`
    <form id="result-form">
      <div class="card">
        <label>Summary <textarea name="summary" rows="4">\n${result.summary}</textarea></label>
        ${editableFields(result).map(([name, value]) => {
          if (CHOICES[name]) return html`<label>${fieldTitle(name)} ${select(name, value, CHOICES[name])}</label>`;
          if (typeof value === 'number') return html`<label>${fieldTitle(name)} <input class="short" type="number" name="${name}" min="0" max="100" value="${value}" required /></label>`;
          if (Array.isArray(value)) return html`<label>${fieldTitle(name)} <span class="hint">One per line</span><textarea name="${name}" rows="${Math.max(2, value.length + 1)}">\n${value.map(asText).join('\n')}</textarea></label>`;
          if (typeof value === 'object') return html`<fieldset class="numbers"><legend>Test results</legend>${Object.entries(value).map(([part, count]) => html`
            <label>${fieldTitle(part)} <input type="number" min="0" name="${name}.${part}" value="${count}" required /></label>`)}</fieldset>`;
          return html`<label>${fieldTitle(name)} <textarea name="${name}" rows="3">\n${value}</textarea></label>`;
        })}
      </div>
      ${result.test_cases ? html`<h2 class="section-title">Test cases</h2><div class="stack" id="case-list">${result.test_cases.map(drawCaseEditor)}</div>
        <p><button type="button" class="button" data-action="case-add">${icon('plus')}Add test case</button></p>` : ''}
      <div class="save-bar">
        <label class="grow"><span class="visually-hidden">What did you change?</span><input name="_note" maxlength="500" placeholder="What did you change? (optional)" /></label>
        <button type="button" class="button" data-action="edit-cancel">Cancel</button>
        <button type="submit" class="button primary">Save version ${task.version + 1}</button>
      </div>
    </form>`;
}

function readCases(form) {
  return [...form.querySelectorAll('[data-case]')].map(element => {
    const value = name => element.querySelector(`[name="${name}"]`).value.trim();
    return {
      id: element.dataset.id, title: value('title'), priority: value('priority'), type: value('type'),
      preconditions: splitBy(value('preconditions'), '\n'), steps: splitBy(value('steps'), '\n'), expected_result: value('expected_result'),
    };
  });
}

function readEditor(form, result) {
  const read = { summary: form.elements.summary.value.trim() };
  editableFields(result).forEach(([name, value]) => {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      read[name] = Object.fromEntries(Object.keys(value).map(part => [part, Number(form.elements[`${name}.${part}`].value)]));
      return;
    }
    const text = form.elements[name].value.trim();
    read[name] = Array.isArray(value) ? splitBy(text, '\n') : typeof value === 'number' ? Number(text) : text;
  });
  if (result.test_cases) {
    const known = new Map(result.test_cases.map(item => [item.id, item]));
    // Fields without an input, such as tags, are kept.
    read.test_cases = readCases(form).map(item => ({ ...known.get(item.id), ...item }));
  }
  return read;
}

function nextCaseId(form) {
  const numbers = [...form.querySelectorAll('[data-case]')].map(element => Number(element.dataset.id.match(/\d+$/)?.[0] || 0));
  return `TC-${String(Math.max(0, ...numbers) + 1).padStart(3, '0')}`;
}

// --- Versions --------------------------------------------------------------

function toLines(result) {
  return [
    ...(result.summary ? [`Summary: ${result.summary}`] : []),
    ...resultFields(result).flatMap(([name, value]) => (Array.isArray(value) ? value : [asText(value)]).map(item => `${fieldTitle(name)}: ${asText(item)}`)),
    ...(result.test_cases || []).flatMap(item => [
      `${item.id}: ${item.title} (${item.priority}, ${item.type})`,
      ...(item.preconditions || []).map(text => `${item.id}, before: ${text}`),
      ...item.steps.map((text, index) => `${item.id}, step ${index + 1}: ${text}`),
      `${item.id}, expected: ${item.expected_result}`,
    ]),
  ];
}

function drawChanges(older, newer) {
  const before = toLines(older);
  const after = toLines(newer);
  const removed = before.filter(line => !after.includes(line));
  const added = after.filter(line => !before.includes(line));
  if (!removed.length && !added.length) return html`<p class="muted">The same text in another order.</p>`;
  return html`<div class="changes">${removed.map(line => html`<del>${line}</del>`)}${added.map(line => html`<ins>${line}</ins>`)}</div>`;
}

function drawVersions(task, { versions, decisions }) {
  return html`
    <div class="stack" id="versions">
      ${versions.map((item, index) => html`
        <article class="card">
          <div class="card-title"><h2>Version ${item.version}${item.current ? ' (current)' : ''}</h2>
            <div class="actions">${item.approved_by && item.current && task.approved_by ? html`<span class="status success">Approved</span>` : ''}
              ${item.current ? '' : html`<button type="button" class="button small" data-action="restore" data-version="${item.version}">Restore</button>`}</div></div>
          <p class="muted">${formatDate(item.created_at)} · ${item.created_by || (index === versions.length - 1 ? 'the model' : 'unknown')}${item.note ? ` · ${item.note}` : ''}</p>
          ${versions[index + 1] ? html`<details><summary>What changed</summary>${drawChanges(versions[index + 1].result, item.result)}</details>` : ''}
          ${item.current ? '' : html`<details><summary>Show this version</summary>${drawResult(item.result)}</details>`}
        </article>`)}
      ${decisions.length ? html`<section class="card"><h2>Decisions</h2><ul class="plain">${decisions.map(item => html`
        <li><strong>${item.decision === 'approved' ? 'Approved' : 'Approval withdrawn'}</strong>, version ${item.version} · ${item.actor} · ${formatDate(item.created_at)}${item.comment ? html`<br />${item.comment}` : ''}</li>`)}</ul></section>` : ''}
    </div>`;
}

// --- Page ------------------------------------------------------------------

export async function taskView(root, page) {
  const path = `/api/tasks/${page.id}`;
  const [firstTask, { domains }] = await Promise.all([api(path), api('/api/domains')]);
  let task = firstTask;
  let tab = 'result';
  let editing = false;
  let dirty = false;
  let timer = null;
  page.onCleanup(() => clearTimeout(timer));
  const leave = async () => !dirty || confirmDialog('Leave without saving?', 'Your changes to the result will be lost.', 'Leave');
  leave.isDirty = () => dirty;
  page.onLeave(leave);

  const isLead = session.user.role === 'lead';
  const canManage = () => isLead || task.created_by_id === session.user.user_id;
  const canRetry = () => ['failed', 'cancelled'].includes(task.state) || task.result?.fallback;
  const isUsable = () => task.state === 'completed' && task.result && !task.result.fallback;

  function drawHeader() {
    const status = taskStatus(task);
    const domain = domains.find(item => item.domain_id === task.domain_id);
    const facts = [
      taskLabel(task.task_type), domain?.name, task.created_by, formatDate(task.created_at),
      isFinal(task.state) && task.result && !task.result.fallback ? task.result.generated_by.model_name : '',
      task.started_at && task.finished_at ? formatDuration(task.started_at, task.finished_at) : '',
    ].filter(Boolean);
    return html`
      <nav class="crumbs" aria-label="Path"><a href="#/work">Work</a>${task.story ? html` <span>/</span> <a href="#/work?story=${encodeURIComponent(task.story)}">${task.story}</a>` : ''}</nav>
      <header class="page-header task-header">
        <div>
          <h1>${taskTitle(task)}</h1>
          <p class="muted">${facts.join(' · ')}</p>
          <p class="status-line"><span class="status ${status.kind}" id="result-state">${status.label}</span>
            ${task.approved_by ? html`<span class="muted">by ${task.approved_by}, ${formatDate(task.approved_at)}</span>` : ''}
            ${task.version > 1 ? html`<span class="muted">version ${task.version}</span>` : ''}
            <button type="button" class="link" data-action="story">${task.story ? 'Change story' : 'Add to a story'}</button></p>
        </div>
      </header>`;
  }

  function drawActions() {
    const next = nextStep(task);
    const cases = task.result?.test_cases?.length;
    return html`<div class="actions task-actions">
      ${canRetry() ? html`<button type="button" class="button primary" data-action="retry">${icon('repeat')}Try again</button>` : ''}
      ${isUsable() ? html`
        ${isLead ? html`<button type="button" class="button ${task.approved_by ? '' : 'primary'}" data-action="approval">${task.approved_by ? 'Withdraw approval' : html`${icon('check')}Approve`}</button>` : ''}
        <button type="button" class="button" data-action="edit">${icon('edit')}Edit</button>
        <button type="button" class="button" data-action="copy">${icon('copy')}<span>Copy<span class="not-mobile"> as Markdown</span></span></button>
        <details class="menu"><summary class="button">${icon('download')}Export</summary><div class="menu-items">
          <a href="${path}/export?format=markdown" download>Markdown</a>
          ${cases ? html`
            <a href="${path}/export?format=csv" download>CSV for a spreadsheet</a><a href="${path}/export?format=jira" download>CSV for Jira</a>
            <a href="${path}/export?format=testrail" download>CSV for TestRail</a><a href="${path}/export?format=xray" download>CSV for Xray</a>` : ''}
        </div></details>` : ''}
      <button type="button" class="button" data-action="reuse">${icon('repeat')}Change input and run again</button>
      ${next ? html`<button type="button" class="button" data-action="next">${next.label}${icon('next')}</button>` : ''}
      ${canManage() ? html`<button type="button" class="icon-button" data-action="delete" aria-label="Delete task" title="Delete task">${icon('trash')}<span class="only-mobile">Delete</span></button>` : ''}
    </div>`;
  }

  function drawProgress() {
    const waiting = task.state === 'created';
    const ahead = task.tasks_ahead;
    return html`
      <div class="card progress" id="progress">
        <div class="spinner" aria-hidden="true"></div>
        <div>
          <h2>${waiting ? 'In the queue' : 'The model is working'} · ${formatDuration(waiting ? task.created_at : task.started_at || task.created_at)}</h2>
          <p class="muted">${waiting ? (ahead ? `${plural(ahead, 'task')} before this one. Tasks run one after another.` : 'It starts in a moment.')
            : task.written_words ? `${plural(task.written_words, 'word')} written so far.` : 'It reads the task and the documents.'}
            You can close the page, the result stays in Work.</p>
        </div>
        ${canManage() ? html`<button type="button" class="button" data-action="cancel">${icon('stop')}Cancel</button>` : ''}
      </div>`;
  }

  function drawProblem() {
    if (task.state === 'failed') return html`<div class="notice danger">${icon('warning')}<div><strong>The task failed.</strong> ${task.error || 'See the logs of qa_orchestrator.'}</div></div>`;
    if (task.state === 'cancelled') return html`<div class="notice"><div>This task was cancelled before it had a result.</div></div>`;
    if (task.result?.fallback) {
      return html`<div class="notice warning">${icon('warning')}<div><strong>The model gave no usable answer.</strong> ${explainFallback(task.result.fallback_reason)} Below is only a general template.</div></div>`;
    }
    return '';
  }

  async function drawBody() {
    const body = root.querySelector('#task-body');
    if (editing) {
      show(body, drawEditor(task));
      connectEditor(body.querySelector('form'));
      return;
    }
    if (tab === 'versions') {
      const versions = await api(`${path}/versions`);
      if (tab === 'versions') show(body, drawVersions(task, versions));
      return;
    }
    if (tab === 'input') show(body, drawInput(task));
    else if (!isFinal(task.state)) show(body, drawProgress());
    else show(body, html`${drawProblem()}<div id="result-view" class="${task.result?.fallback ? 'template' : ''}">${task.result ? html`${drawUnverified(task.result)}${drawResult(task.result)}${drawKnowledge(task.result)}` : ''}</div>`);
  }

  function draw() {
    const tabs = [['result', 'Result'], ['input', 'Input'], ...(isUsable() ? [['versions', `Versions (${task.version})`]] : [])];
    show(root, html`
      ${drawHeader()}
      ${isFinal(task.state) && !editing ? drawActions() : ''}
      ${editing ? html`<h2 class="section-title">Edit the result</h2>` : html`<div class="tabs" role="tablist">${tabs.map(([name, label]) => html`
        <button type="button" role="tab" data-action="tab" data-tab="${name}" aria-selected="${name === tab}">${label}</button>`)}</div>`}
      <div id="task-body"></div>
    `);
    return drawBody();
  }

  function connectEditor(form) {
    form.addEventListener('input', () => { dirty = true; });
    onSubmit(form, async data => {
      const saved = await api(`${path}/result`, 'PUT', {
        base_version: task.version, result: readEditor(form, task.result), note: data.get('_note'),
      });
      dirty = false;
      editing = false;
      toast(`Version ${saved.version} saved.`, 'success');
      await refresh();
    });
  }

  function changeCases(change) {
    const form = root.querySelector('#result-form');
    const cases = readCases(form);
    change(cases, nextCaseId(form));
    show(form.querySelector('#case-list'), cases.map(drawCaseEditor));
    dirty = true;
  }

  async function refresh() {
    task = await api(path);
    if (page.isOpen()) await draw();
  }

  /** Sends a decision about the version on this page. When there is a newer one, shows it together with the message. */
  async function change(address, payload) {
    try {
      return await api(address, 'POST', payload);
    } catch (error) {
      if (error.code === 'version_conflict') await refresh();
      throw error;
    }
  }

  // Follow a running task until it ends. A lost connection does not stop this.
  async function follow() {
    if (!page.isOpen() || isFinal(task.state)) return;
    try {
      const state = task.state;
      task = await api(path);
      if (!page.isOpen()) return;
      if (isFinal(task.state)) {
        await draw();
        toast(isUsable() ? 'The result is ready.' : 'The task ended without a result.', isUsable() ? 'success' : 'error');
        return;
      }
      if (state !== task.state) await draw();
      else if (tab === 'result') await drawBody();
    } catch (error) {
      console.warn(error);
    }
    timer = setTimeout(follow, POLL_MS);
  }

  const caseIndex = button => Number(button.closest('[data-case]').dataset.case);
  onAction(root, {
    tab: button => { tab = button.dataset.tab; return draw(); },
    edit: async () => {
      // Somebody may have saved a version since this page was opened.
      task = await api(path);
      editing = isUsable();
      tab = 'result';
      await draw();
    },
    'edit-cancel': async () => {
      if (!await leave()) return;
      editing = false;
      dirty = false;
      await draw();
      // After a conflict this shows the version of the other person.
      await refresh();
    },
    'case-add': () => changeCases((cases, id) => cases.push({ id, title: '', priority: 'medium', type: 'functional', preconditions: [], steps: [], expected_result: '' })),
    'case-copy': button => changeCases((cases, id) => cases.splice(caseIndex(button) + 1, 0, { ...cases[caseIndex(button)], id })),
    'case-up': button => changeCases(cases => { const index = caseIndex(button); if (index) cases.splice(index - 1, 0, ...cases.splice(index, 1)); }),
    'case-delete': button => changeCases(cases => cases.splice(caseIndex(button), 1)),
    copy: async () => copyText(await api(`${path}/export?format=markdown`), 'Copied as Markdown.'),
    approval: async () => {
      if (task.approved_by) {
        if (!await confirmDialog('Withdraw the approval?', 'The result becomes a draft again.', 'Withdraw', false)) return;
        await change(`${path}/approval`, { version: task.version, decision: 'revoked' });
      } else {
        const comment = await openDialog('Approve this result?', html`
          <form><p>You confirm that version ${task.version} is checked and can be used. A later edit needs a new approval.</p>
            <label>Comment <span class="hint">Optional</span><textarea name="comment" rows="2" maxlength="2000"></textarea></label>
            <div class="actions end"><button type="button" class="button" data-close>Cancel</button><button type="submit" class="button primary">Approve</button></div></form>
        `, (dialog, close) => onSubmit(dialog.querySelector('form'), data => close({ text: data.get('comment') })));
        if (!comment) return;
        await change(`${path}/approval`, { version: task.version, decision: 'approved', comment: comment.text });
        toast('Approved.', 'success');
      }
      await refresh();
    },
    story: async () => {
      const { stories } = await api('/api/stories');
      const answer = await openDialog('Story, feature or release', html`
        <form><label>Name <span class="hint">Empty: the task belongs to none</span><input name="story" list="known-stories" maxlength="255" value="${task.story || ''}" autocomplete="off" autofocus /></label>
          <datalist id="known-stories">${stories.map(item => html`<option value="${item.story}"></option>`)}</datalist>
          <div class="actions end"><button type="button" class="button" data-close>Cancel</button><button type="submit" class="button primary">Save</button></div></form>
      `, (dialog, close) => onSubmit(dialog.querySelector('form'), data => close({ story: data.get('story').trim() || null })));
      if (!answer) return;
      await api(path, 'PATCH', answer);
      await refresh();
    },
    retry: async () => {
      const { models } = shell;
      const names = [
        ...(models?.models || []).map(name => ['ollama', name]),
        ...(models?.external?.models || []).map(name => ['openai', name]),
      ];
      const [provider, name] = names.length > 1 ? await chooseModel(names, models) || [] : names[0] || ['ollama', ''];
      if (!provider) return;
      const created = await api(`${path}/retry?${new URLSearchParams(name ? { model_provider: provider, model_name: name } : {})}`, 'POST');
      go(`#/task/${created.task_id}`);
    },
    reuse: () => prepareTask({
      type: task.task_type, values: task.input.input, domainId: task.domain_id, story: task.story, parentId: task.task_id,
      scope: task.context_scope, documentIds: task.selected_context_ids,
    }),
    next: () => prepareTask({ ...nextStep(task), domainId: task.domain_id, story: task.story, parentId: task.task_id }),
    cancel: async () => {
      if (!await confirmDialog('Cancel this task?', 'What the model has written so far will be lost.', 'Cancel the task')) return;
      await api(`${path}/cancel`, 'POST');
      await refresh();
    },
    delete: async () => {
      if (!await confirmDialog('Delete this task?', 'Its result, all versions and decisions will be deleted for everyone. This cannot be undone.', 'Delete')) return;
      await api(path, 'DELETE');
      toast('Task deleted.', 'success');
      go('#/work');
    },
    restore: async button => {
      const saved = await change(`${path}/versions/${button.dataset.version}/restore?base_version=${task.version}`);
      toast(`Restored as version ${saved.version}.`, 'success');
      tab = 'result';
      await refresh();
    },
  });

  await draw();
  if (!isFinal(task.state)) timer = setTimeout(follow, POLL_MS);
}

function chooseModel(names, status) {
  return openDialog('Try again', html`
    <form><label>Model <select name="model">${names.map(([provider, name], index) => html`
      <option value="${index}" ${name === status.default_model.replace(/:latest$/, '') ? 'selected' : ''}>${name}${provider === 'openai' ? ` (sends the text to ${status.external.host})` : ''}</option>`)}</select></label>
      <div class="actions end"><button type="button" class="button" data-close>Cancel</button><button type="submit" class="button primary">Run</button></div></form>
  `, (dialog, close) => onSubmit(dialog.querySelector('form'), data => close(names[Number(data.get('model'))])));
}
