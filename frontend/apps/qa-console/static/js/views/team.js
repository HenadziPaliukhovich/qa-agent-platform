import { api, session } from '../api.js';
import { reload } from '../main.js';
import { confirmDialog, copyText, formatDate, html, icon, onAction, onSubmit, openDialog, show, toast } from '../ui.js';

const ROLE_HELP = 'A lead also approves results, archives domains, deletes tasks and manages the team.';

export async function teamView(root) {
  const { users } = await api('/api/users');
  const byId = id => users.find(user => user.user_id === id);
  show(root, html`
    <header class="page-header">
      <div><h1>Team</h1><p class="muted">Everyone sees all domains, documents and tasks. ${ROLE_HELP}</p></div>
      <button type="button" class="button primary" data-action="add">${icon('plus')}Add user</button>
    </header>
    <div class="table-card">
      <table class="table stacked" id="users">
        <thead><tr><th>Name</th><th>Role</th><th>Last login</th><th><span class="visually-hidden">Actions</span></th></tr></thead>
        <tbody>
          ${users.map(user => html`
            <tr class="${user.active ? '' : 'inactive'}">
              <td><strong>${user.display_name}</strong><div class="muted">${user.username}${user.active ? '' : ' · no access'}</div></td>
              <td data-label="Role">
                <select data-user="${user.user_id}" aria-label="Role of ${user.display_name}" ${user.user_id === session.user.user_id || !user.active ? 'disabled' : ''}>
                  <option value="member" ${user.role === 'member' ? 'selected' : ''}>Member</option>
                  <option value="lead" ${user.role === 'lead' ? 'selected' : ''}>Lead</option>
                </select>
              </td>
              <td data-label="Last login">${user.last_login_at ? formatDate(user.last_login_at) : 'Never'}</td>
              <td class="row-actions">
                ${user.active ? html`<button type="button" class="button small" data-action="reset" data-id="${user.user_id}">Reset password</button>` : ''}
                ${user.user_id === session.user.user_id ? '' : html`
                  <button type="button" class="button small" data-action="access" data-id="${user.user_id}">${user.active ? 'Remove access' : 'Give access back'}</button>
                `}
              </td>
            </tr>
          `)}
        </tbody>
      </table>
    </div>
  `);

  root.querySelector('#users').addEventListener('change', async event => {
    const user = byId(event.target.dataset.user);
    try {
      await api(`/api/users/${user.user_id}`, 'PATCH', { role: event.target.value });
      toast(`${user.display_name} is now a ${event.target.value}.`, 'success');
    } catch (error) {
      event.target.value = user.role;
      toast(error.message, 'error');
    }
  });

  onAction(root, {
    add: async () => {
      const created = await openDialog('Add user', html`
        <form id="user-form">
          <label>Name <input name="display_name" maxlength="255" placeholder="Anna Smith" required autofocus /></label>
          <label>User name <span class="hint">For the login: letters, digits, dots</span>
            <input name="username" maxlength="64" pattern="[\\w.@+\\-]{2,64}" autocapitalize="none" autocomplete="off" required /></label>
          <label>Role <select name="role"><option value="member">Member</option><option value="lead">Lead</option></select></label>
          <p class="muted">${ROLE_HELP}</p>
          <div class="actions end"><button type="button" class="button" data-close>Cancel</button><button type="submit" class="button primary">Add</button></div>
        </form>
      `, (dialog, close) => onSubmit(dialog.querySelector('form'), async data => close(await api('/api/users', 'POST', Object.fromEntries(data)))));
      if (!created) return;
      await showTemporaryPassword(created);
      await reload();
    },
    reset: async button => {
      const user = byId(button.dataset.id);
      if (!await confirmDialog('Reset the password?', `${user.display_name} will be logged out everywhere and gets a new temporary password.`, 'Reset password', false)) return;
      await showTemporaryPassword(await api(`/api/users/${user.user_id}/reset-password`, 'POST'));
    },
    access: async button => {
      const user = byId(button.dataset.id);
      if (user.active && !await confirmDialog('Remove access?', `${user.display_name} will be logged out and cannot log in. Tasks and documents stay.`, 'Remove access')) return;
      await api(`/api/users/${user.user_id}`, 'PATCH', { active: !user.active });
      await reload();
    },
  });
}

function showTemporaryPassword({ user, temporary_password: password }) {
  return openDialog('Temporary password', html`
    <p>Give this password to ${user.display_name} (user name <strong>${user.username}</strong>). It is shown only now. At the first login a new one must be chosen.</p>
    <p class="secret" id="temporary-password">${password}</p>
    <div class="actions end"><button type="button" class="button" data-copy>${icon('copy')}Copy</button><button type="button" class="button primary" data-close>Done</button></div>
  `, dialog => dialog.querySelector('[data-copy]').addEventListener('click', () => copyText(password, 'Password copied.')));
}
