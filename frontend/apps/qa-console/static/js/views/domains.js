import { api, session } from '../api.js';
import { go, reload } from '../main.js';
import { confirmDialog, html, icon, onAction, onSubmit, openDialog, plural, show, splitBy, toast } from '../ui.js';

function makeSlug(name, domains) {
  const slug = name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'domain';
  const taken = new Set(domains.map(domain => domain.slug));
  let result = slug;
  for (let index = 2; taken.has(result); index += 1) result = `${slug}-${index}`;
  return result;
}

/** Asks for a new domain and creates it. Returns the domain or undefined. */
export function createDomain(domains) {
  return openDialog('New domain', html`
    <form id="domain-form">
      <p class="muted">A domain is a product area with its own documents and rules, such as Payments.</p>
      <label>Name <input name="name" maxlength="255" placeholder="Payments" required autofocus /></label>
      <label>What it covers <span class="hint">The model reads this with every task</span>
        <textarea name="description" maxlength="5000" rows="3" placeholder="Chip purchases by card and through the app stores, limits, refunds"></textarea></label>
      <div class="actions end"><button type="button" class="button" data-close>Cancel</button><button type="submit" class="button primary">Create domain</button></div>
    </form>
  `, (dialog, close) => onSubmit(dialog.querySelector('form'), async data => {
    const domain = await api('/api/domains', 'POST', {
      name: data.get('name').trim(), slug: makeSlug(data.get('name'), domains), description: data.get('description').trim() || null, tags: [],
    });
    localStorage.setItem('domain', domain.domain_id);
    toast(`Domain ${domain.name} created.`, 'success');
    close(domain);
  }));
}

export async function domainsView(root) {
  const { domains } = await api('/api/domains');
  const active = domains.filter(domain => domain.status === 'active');
  const archived = domains.filter(domain => domain.status !== 'active');
  const card = domain => html`
    <a class="card card-link" href="#/domains/${domain.domain_id}">
      <strong>${domain.name}</strong>
      <span class="muted clamp">${domain.description || 'No description'}</span>
      <span class="meta">${plural(domain.context_files_count, 'document')}</span>
    </a>`;
  show(root, html`
    <header class="page-header">
      <div><h1>Domains</h1><p class="muted">Product areas with their own documents and instructions for the model.</p></div>
      <button type="button" class="button primary" data-action="create">${icon('plus')}New domain</button>
    </header>
    ${active.length ? html`<div class="cards" id="domains-list">${active.map(card)}</div>` : html`
      <div class="empty"><h2>No domains yet</h2><p>Create the first one, for example for the feature that your team tests now.</p></div>`}
    ${archived.length ? html`<h2 class="section-title">Archived</h2><div class="cards faded">${archived.map(card)}</div>` : ''}
  `);
  onAction(root, {
    create: async () => {
      const domain = await createDomain(domains);
      if (domain) go(`#/domains/${domain.domain_id}`);
    },
  });
}

function withPolicyValue(policy, key, value) {
  const { [key]: _, ...rest } = policy;
  return value ? { ...rest, [key]: value } : rest;
}

export async function domainView(root, page) {
  const path = `/api/domains/${page.id}`;
  const [domain, profile] = await Promise.all([api(path), api(`${path}/profile`)]);
  const archived = domain.status === 'archived';
  show(root, html`
    <nav class="crumbs" aria-label="Path"><a href="#/domains">Domains</a></nav>
    <header class="page-header">
      <div><h1>${domain.name}</h1>${archived ? html`<span class="status muted">Archived: takes no new tasks</span>` : ''}</div>
      <div class="actions">
        <a class="button" href="#/knowledge?domain=${domain.domain_id}">${icon('book')}Documents</a>
        <a class="button" href="#/work?domain_id=${domain.domain_id}">${icon('work')}Tasks</a>
      </div>
    </header>
    <form class="narrow stack" id="domain-edit-form">
      <section class="card">
        <h2>About</h2>
        <label>Name <input name="name" maxlength="255" value="${domain.name}" required /></label>
        <label>What it covers <textarea name="description" maxlength="5000" rows="3">${domain.description || ''}</textarea></label>
        <label>Tags <span class="hint">Separated by commas</span><input name="tags" value="${domain.tags.join(', ')}" /></label>
      </section>
      <section class="card">
        <h2>For the model</h2>
        <p class="muted">Added to every task of this domain.</p>
        <label>Business scope <textarea name="business_scope" maxlength="5000" rows="3" placeholder="Purchases, chip packs, retries, payment confirmation">${profile.business_scope || ''}</textarea></label>
        <label>Instructions <textarea name="instructions" maxlength="5000" rows="4" placeholder="Always check iOS and Android separately. Use our term &quot;chips&quot;, not &quot;coins&quot;.">${profile.prompt_policy.instructions || ''}</textarea></label>
        <label>Document fragments per task <span class="hint">From 1 to 20. More gives more facts, but the answer takes longer</span>
          <input name="max_chunks" type="number" min="1" max="20" placeholder="5" value="${profile.retrieval_policy.max_chunks || ''}" class="short" /></label>
      </section>
      <div class="actions">
        <button type="submit" class="button primary">Save</button>
        ${session.user.role === 'lead' ? html`<button type="button" class="button ${archived ? '' : 'quiet-danger'}" data-action="archive">${archived ? 'Restore domain' : 'Archive domain'}</button>` : ''}
      </div>
    </form>
  `);
  const form = root.querySelector('form');
  let dirty = false;
  form.addEventListener('input', () => { dirty = true; });
  const leave = async () => !dirty || confirmDialog('Leave without saving?', 'Your changes to this domain will be lost.', 'Leave');
  leave.isDirty = () => dirty;
  page.onLeave(leave);
  onSubmit(form, async data => {
    await api(path, 'PUT', {
      name: data.get('name').trim(), slug: domain.slug, description: data.get('description').trim() || null, tags: splitBy(data.get('tags'), ','),
    });
    await api(`${path}/profile`, 'PUT', {
      ...profile,
      business_scope: data.get('business_scope').trim() || null,
      prompt_policy: withPolicyValue(profile.prompt_policy, 'instructions', data.get('instructions').trim()),
      retrieval_policy: withPolicyValue(profile.retrieval_policy, 'max_chunks', Number(data.get('max_chunks'))),
    });
    dirty = false;
    root.querySelector('h1').textContent = data.get('name').trim();
    toast('Domain saved.', 'success');
  });
  onAction(root, {
    archive: async () => {
      if (!archived && !await confirmDialog('Archive this domain?', 'It will take no new tasks. Its documents and tasks stay, and you can restore it at any time.', 'Archive')) return;
      await api(`${path}/${archived ? 'unarchive' : 'archive'}`, 'POST');
      toast(archived ? 'Domain restored.' : 'Domain archived.', 'success');
      await reload();
    },
  });
}
