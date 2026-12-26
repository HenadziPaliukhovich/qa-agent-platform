import { api, session, setSession } from '../api.js';
import { html, onSubmit, show } from '../ui.js';

export function showLogin(root) {
  document.title = 'Log in · QA Agent Console';
  show(root, html`
    <main id="main" class="entry">
      <form class="card entry-card" id="login-form">
        <img src="/static/icon.svg" alt="" width="40" height="40" />
        <h1>QA Agent Console</h1>
        <p class="muted">Log in with the account that your lead created for you.</p>
        <p class="form-error" role="alert" hidden></p>
        <label>User name <input name="username" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="64" required autofocus /></label>
        <label>Password <input name="password" type="password" autocomplete="current-password" maxlength="200" required /></label>
        <button type="submit" class="button primary">Log in</button>
        <details>
          <summary>First start?</summary>
          <p class="muted">The user is <code>admin</code>. Its password is <code>ADMIN_PASSWORD</code> in the file <code>.env</code> next to <code>docker-compose.yml</code>.</p>
        </details>
      </form>
    </main>
  `);
  const form = root.querySelector('#login-form');
  form.username.focus();
  return new Promise(resolve => onSubmit(form, async data => {
    if (await sendForm(form, () => api('/api/auth/login', 'POST', Object.fromEntries(data)))) resolve();
  }));
}

export function passwordFields() {
  return html`
    <label>Current password <input name="current_password" type="password" autocomplete="current-password" maxlength="200" required /></label>
    <label>New password <span class="hint">At least 10 characters</span>
      <input name="new_password" type="password" autocomplete="new-password" minlength="10" maxlength="200" required /></label>
    <label>New password again <input name="repeated" type="password" autocomplete="new-password" maxlength="200" required /></label>
  `;
}

export async function changePassword(form, data) {
  if (data.get('new_password') !== data.get('repeated')) {
    showFormError(form, 'The new passwords are different.');
    return false;
  }
  return sendForm(form, () => api('/api/auth/password', 'POST', {
    current_password: data.get('current_password'), new_password: data.get('new_password'),
  }));
}

export function showPasswordChange(root) {
  document.title = 'Choose a password · QA Agent Console';
  show(root, html`
    <main id="main" class="entry">
      <form class="card entry-card" id="password-form">
        <h1>Choose your password</h1>
        <p class="muted">${session.user.display_name}, the password that you used is temporary. Replace it to continue.</p>
        <p class="form-error" role="alert" hidden></p>
        <input name="username" value="${session.user.username}" autocomplete="username" hidden />
        ${passwordFields()}
        <button type="submit" class="button primary">Save and continue</button>
      </form>
    </main>
  `);
  const form = root.querySelector('#password-form');
  form.current_password.focus();
  return new Promise(resolve => onSubmit(form, async data => {
    if (await changePassword(form, data)) resolve();
  }));
}

function showFormError(form, message) {
  const element = form.querySelector('.form-error');
  element.textContent = message;
  element.hidden = false;
}

async function sendForm(form, request) {
  form.querySelector('.form-error').hidden = true;
  try {
    setSession(await request());
    return true;
  } catch (error) {
    showFormError(form, error.message);
    return false;
  }
}
