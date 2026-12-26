import { api, session } from '../api.js';
import { restart } from '../main.js';
import { html, onAction, onSubmit, show, toast } from '../ui.js';
import { changePassword, passwordFields } from './login.js';

export async function accountView(root) {
  const { user } = session;
  const theme = localStorage.getItem('theme') || '';
  show(root, html`
    <header class="page-header"><div><h1>Account</h1><p class="muted">${user.display_name} · ${user.username} · ${user.role === 'lead' ? 'Lead' : 'Member'}</p></div>
      <button type="button" class="button" data-action="logout">Log out</button></header>
    <div class="narrow stack">
      <form class="card" id="password-form">
        <h2>Password</h2>
        <p class="form-error" role="alert" hidden></p>
        <input name="username" value="${user.username}" autocomplete="username" hidden />
        ${passwordFields()}
        <p class="muted">Your other browsers will be logged out.</p>
        <div class="actions"><button type="submit" class="button primary">Change password</button></div>
      </form>
      <section class="card">
        <h2>Appearance</h2>
        <fieldset class="segmented">
          <legend class="visually-hidden">Theme</legend>
          ${[['', 'As in the system'], ['light', 'Light'], ['dark', 'Dark']].map(([value, label]) => html`
            <label><input type="radio" name="theme" value="${value}" ${value === theme ? 'checked' : ''} /><span>${label}</span></label>
          `)}
        </fieldset>
      </section>
      ${user.role === 'lead' ? html`<a class="card card-link only-mobile" href="#/team"><strong>Team</strong><span class="muted">Users and their access</span></a>` : ''}
    </div>
  `);
  const form = root.querySelector('#password-form');
  onSubmit(form, async data => {
    if (await changePassword(form, data)) {
      form.reset();
      toast('Password changed.', 'success');
    }
  });
  root.querySelector('.segmented').addEventListener('change', event => {
    const { value } = event.target;
    if (value) {
      localStorage.setItem('theme', value);
      document.documentElement.dataset.theme = value;
    } else {
      localStorage.removeItem('theme');
      delete document.documentElement.dataset.theme;
    }
  });
  onAction(root, {
    logout: async () => {
      await api('/api/auth/logout', 'POST');
      location.hash = '#/work';
      await restart();
    },
  });
}
