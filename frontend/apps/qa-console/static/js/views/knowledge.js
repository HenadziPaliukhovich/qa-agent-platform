import { api, uploadFile } from '../api.js';
import { reload } from '../main.js';
import { confirmDialog, formatDate, html, icon, onAction, onSubmit, openDialog, plural, reportError, show, splitBy, toast } from '../ui.js';
import { createDomain } from './domains.js';

const SHARED = 'shared';
const ACCEPTED = '.pdf,.docx,.xlsx,.xlsm,.csv,.tsv,.md,.markdown,.txt,.json,.yaml,.yml,.feature,.html,.xml';
const MAX_FILE_MB = 25;

const plainText = value => value.replace(/\s+/g, ' ').trim();

export async function knowledgeView(root, page) {
  const { domains } = await api('/api/domains?status=active');
  const asked = page.query.get('domain') || localStorage.getItem('domain');
  let scope = asked === SHARED || domains.some(domain => domain.domain_id === asked) ? asked : domains[0]?.domain_id || SHARED;
  let documents = [];
  let filter = '';

  const isShared = () => scope === SHARED;
  const documentsPath = () => (isShared() ? '/api/knowledge/documents' : `/api/domains/${scope}/context-files`);

  show(root, html`
    <header class="page-header">
      <div><h1>Knowledge</h1><p class="muted">Rules, limits and specifications. For every task the model reads the fragments that match it best.</p></div>
      <div class="actions">
        <button type="button" class="button" data-action="write">${icon('edit')}Write text</button>
        <button type="button" class="button primary" data-action="choose">${icon('upload')}Upload files</button>
      </div>
    </header>
    <div class="toolbar">
      <label class="inline">Documents of
        <select id="scope">
          ${domains.map(domain => html`<option value="${domain.domain_id}" ${domain.domain_id === scope ? 'selected' : ''}>${domain.name}</option>`)}
          <option value="${SHARED}" ${isShared() ? 'selected' : ''}>All domains (shared)</option>
        </select>
      </label>
      <label class="search">${icon('search')}<span class="visually-hidden">Find a document by its name or tag</span>
        <input id="document-filter" type="search" placeholder="Name or tag" /></label>
      <button type="button" class="button" data-action="try">Test the search</button>
    </div>
    <input type="file" id="files" multiple hidden accept="${ACCEPTED}" />
    <div class="dropzone" id="dropzone">
      <div id="uploads" class="uploads"></div>
      <div id="context-list"></div>
    </div>
  `);
  const list = root.querySelector('#context-list');
  const uploads = root.querySelector('#uploads');

  function drawDocuments() {
    const words = filter.toLowerCase();
    const found = documents.filter(file => `${file.title} ${file.file_name || ''} ${file.tags.join(' ')}`.toLowerCase().includes(words));
    if (!documents.length) {
      show(list, html`
        <div class="empty">
          <h2>No documents here yet</h2>
          <p>Drop files here, or upload them: PDF, Word, Excel, CSV, Markdown or text, up to ${MAX_FILE_MB} MB each. Without documents the model knows only the text of the task.</p>
          ${domains.length ? '' : html`<div class="actions center"><button type="button" class="button" data-action="domain">Create a domain</button></div>`}
        </div>`);
      return;
    }
    show(list, html`
      <div class="table-card">
        <table class="table stacked">
          <thead><tr><th>${plural(found.length, 'document')}${found.length === documents.length ? '' : ` of ${documents.length}`}</th><th>Size</th><th>Changed</th><th><span class="visually-hidden">Actions</span></th></tr></thead>
          <tbody>
            ${found.map(file => html`
              <tr>
                <td>
                  <button type="button" class="link strong" data-action="edit" data-id="${file.id}">${file.title}</button>
                  <div class="muted">${[file.file_name && file.file_name !== file.title ? file.file_name : '', file.tags.join(', ')].filter(Boolean).join(' · ')}</div>
                </td>
                <td data-label="Size">${file.length > 1000 ? `${Math.round(file.length / 1000)}k` : file.length} characters</td>
                <td data-label="Changed">${formatDate(file.updated_at)}<div class="muted">version ${file.version}${file.updated_by ? `, ${file.updated_by}` : ''}</div></td>
                <td class="row-actions"><button type="button" class="icon-button" data-action="delete" data-id="${file.id}" aria-label="Delete ${file.title}" title="Delete">${icon('trash')}</button></td>
              </tr>
            `)}
          </tbody>
        </table>
        ${found.length ? '' : html`<p class="empty-row">Nothing matches “${filter}”.</p>`}
      </div>
    `);
  }

  async function loadDocuments() {
    const asked = scope;
    const data = await api(isShared() ? documentsPath() : `${documentsPath()}?status=active`);
    if (asked !== scope) return;
    documents = (data.documents || data.context_files).map(file => ({ ...file, id: file.document_id || file.context_file_id }));
    drawDocuments();
  }

  async function editDocument(id) {
    let file = null;
    if (id) {
      const data = await api(`${documentsPath()}/${id}`);
      file = data.document ? { ...data.document, raw_content: data.document.content } : data;
    }
    const saved = await openDialog(file ? 'Edit document' : 'New document', html`
      <form id="context-form" class="wide-form">
        <label>Title <input name="title" maxlength="500" value="${file?.title || ''}" placeholder="Payment limits" required /></label>
        <label>Tags <span class="hint">Separated by commas</span><input name="tags" value="${(file?.tags || []).join(', ')}" placeholder="limits, card" /></label>
        <label>Text <textarea name="raw_content" class="tall" placeholder="The daily purchase limit is 500 EUR per player…" required>\n${file?.raw_content || ''}</textarea></label>
        <div class="actions end"><button type="button" class="button" data-close>Cancel</button><button type="submit" class="button primary">Save document</button></div>
      </form>
    `, (dialog, close) => {
      dialog.classList.add('wide');
      const form = dialog.querySelector('form');
      let dirty = false;
      form.addEventListener('input', () => { dirty = true; });
      // Escape must not throw away a long text without a question.
      const keep = event => {
        if (dirty && !window.confirm('Close without saving the changes?')) event.preventDefault();
        return event.defaultPrevented;
      };
      dialog.addEventListener('cancel', keep);
      // Before the dialog closes itself.
      dialog.addEventListener('click', event => {
        if (event.target.closest('[data-close]') && keep(event)) event.stopImmediatePropagation();
      }, true);
      onSubmit(form, async data => {
        const text = data.get('raw_content');
        const common = { title: data.get('title').trim(), tags: splitBy(data.get('tags'), ','), file_name: file?.file_name || null, ...(file && { base_version: file.version }) };
        await api(id ? `${documentsPath()}/${id}` : documentsPath(), id ? 'PUT' : 'POST', isShared()
          ? { ...common, content: text }
          : { ...common, raw_content: text, content_type: file?.content_type || 'text/plain' });
        close(common.title);
      });
    });
    if (saved) {
      toast(`Saved ${saved}.`, 'success');
      await loadDocuments();
    }
  }

  async function uploadFiles(files) {
    if (!files.length) return;
    const path = documentsPath();
    // Without "deleted" ones: the list holds only what the model can read.
    const known = new Map(documents.filter(file => file.file_name).map(file => [file.file_name, file.id]));
    const repeated = files.filter(file => known.has(file.name));
    const replace = repeated.length > 0 && await openDialog('Files with these names exist', html`
      <p>${repeated.slice(0, 10).map(file => file.name).join(', ')}${repeated.length > 10 ? ` and ${repeated.length - 10} more` : ''}.</p>
      <p>Replace their text with the new files, or keep both?</p>
      <div class="actions end">
        <button type="button" class="button" data-close>Cancel</button>
        <button type="button" class="button" data-choice="both">Keep both</button>
        <button type="button" class="button primary" data-choice="replace">Replace</button>
      </div>
    `, (dialog, close) => dialog.addEventListener('click', event => event.target.dataset.choice && close(event.target.dataset.choice)));
    if (repeated.length && !replace) return;

    const rows = files.map(file => {
      const row = document.createElement('div');
      row.className = 'upload';
      uploads.append(row);
      return row;
    });
    const draw = (index, text, kind = '') => show(rows[index], html`<span class="upload-name">${files[index].name}</span><span class="${kind}">${text}</span>`);
    files.forEach((_, index) => draw(index, 'Waiting…', 'muted'));
    let failed = 0;
    for (const [index, file] of files.entries()) {
      draw(index, 'Reading…', 'muted');
      try {
        if (file.size > MAX_FILE_MB * 1024 * 1024) throw new Error(`Larger than ${MAX_FILE_MB} MB`);
        const id = replace === 'replace' && known.get(file.name);
        await uploadFile(`${path}/upload${id ? `?replace_id=${id}` : ''}`, file);
        rows[index].remove();
      } catch (error) {
        failed += 1;
        draw(index, error.message, 'error-text');
      }
    }
    if (failed) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'button small';
      button.textContent = 'Hide';
      button.addEventListener('click', () => uploads.replaceChildren());
      uploads.append(button);
    }
    // The new list first: the next upload looks there for files with the same name.
    if (page.isOpen()) await loadDocuments();
    if (files.length > failed) toast(`${plural(files.length - failed, 'file')} added.`, 'success');
  }

  function trySearch() {
    return openDialog('Test the search', html`
      <form id="search-form">
        <p class="muted">Enter a requirement or a question to see what the model would read for it.</p>
        <label>Text <textarea name="q" rows="3" maxlength="2000" required autofocus placeholder="A purchase above the daily limit is blocked"></textarea></label>
        <div class="actions end"><button type="submit" class="button primary">Search</button></div>
        <div id="found" class="stack"></div>
      </form>
    `, dialog => {
      dialog.classList.add('wide');
      onSubmit(dialog.querySelector('form'), async data => {
        const { items } = await api(`/api/domains/${scope}/search?q=${encodeURIComponent(data.get('q'))}`);
        show(dialog.querySelector('#found'), items.length ? items.map(item => html`
          <details class="card compact"><summary><strong>${item.title}</strong>${item.shared ? ' (shared)' : ''} <span class="muted">${plainText(item.content).slice(0, 110)}…</span></summary><div class="document-text">${item.content}</div></details>
        `) : html`<p class="muted">No document has any of these words.</p>`);
      });
    });
  }

  const zone = root.querySelector('#dropzone');
  const fileInput = root.querySelector('#files');
  fileInput.addEventListener('change', () => {
    const files = [...fileInput.files];
    fileInput.value = '';
    uploadFiles(files).catch(reportError);
  });
  ['dragenter', 'dragover'].forEach(name => zone.addEventListener(name, event => { event.preventDefault(); zone.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(name => zone.addEventListener(name, event => { event.preventDefault(); zone.classList.remove('over'); }));
  zone.addEventListener('drop', event => uploadFiles([...event.dataTransfer.files]).catch(reportError));

  root.querySelector('#document-filter').addEventListener('input', event => { filter = event.target.value.trim(); drawDocuments(); });
  const tryButton = root.querySelector('[data-action="try"]');
  tryButton.hidden = isShared();
  root.querySelector('#scope').addEventListener('change', event => {
    scope = event.target.value;
    tryButton.hidden = isShared();
    if (!isShared()) localStorage.setItem('domain', scope);
    page.setQuery(new URLSearchParams({ domain: scope }));
    loadDocuments().catch(reportError);
  });

  onAction(root, {
    choose: () => fileInput.click(),
    write: () => editDocument(null),
    edit: button => editDocument(button.dataset.id),
    try: trySearch,
    domain: async () => { if (await createDomain(domains)) await reload(); },
    delete: async button => {
      const file = documents.find(item => item.id === button.dataset.id);
      if (!await confirmDialog('Delete this document?', `The model will no longer read “${file.title}”${isShared() ? ' in any domain' : ''}. Finished tasks do not change.`, 'Delete')) return;
      await api(`${documentsPath()}/${file.id}`, 'DELETE');
      toast(`Deleted ${file.title}.`, 'success');
      await loadDocuments();
    },
  });
  await loadDocuments();
}
