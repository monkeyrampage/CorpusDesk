"use strict";

// Administrator panel: overview, accounts, lockouts, and the audit log. The button appears only
// for admin sessions, and every route checks the role again on the server.
const adminDesk = (() => {
  const panel = byId("admin-panel");
  const toggle = byId("admin-toggle");
  let loading = 0;

  const overviewLabels = [
    ["accounts", "Accounts"], ["active_sessions", "Active sessions"], ["papers", "Saved papers"],
    ["signups_7d", "New this week"], ["locked_usernames", "Locked usernames"],
    ["disabled", "Disabled"], ["summaries_today", "AI summaries today"], ["saved_searches", "Saved searches"],
  ];

  function when(value) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  function renderOverview(data) {
    byId("admin-overview").replaceChildren(...overviewLabels.map(([key, label]) => {
      const item = element("div", "admin-stat");
      item.append(element("dt", "", label), element("dd", "", String(data[key] ?? "—")));
      return item;
    }));
  }

  function action(text, className, title, handler) {
    const control = button(text, `button button-small ${className}`);
    control.title = title;
    control.addEventListener("click", handler);
    return control;
  }

  function renderUsers(items) {
    byId("admin-users").tBodies[0].replaceChildren(...items.map((user) => {
      const row = element("tr");
      const name = element("th", "", user.username);
      name.scope = "row";
      const status = element("td");
      status.append(element("span", `pill ${user.disabled ? "pill-off" : "pill-on"}`, user.disabled ? "Disabled" : "Active"));
      const actions = element("td", "admin-actions");
      if (user.role === "admin" || user.username === state.session?.username) {
        actions.append(element("span", "field-hint", user.username === state.session?.username ? "You" : "Administrator"));
      } else {
        actions.append(
          action("Sign out", "", "End every session of this account", () => run(`Signing out ${user.username}…`,
            (session) => api("POST", `/api/admin/users/${user.username}/logout`, { session }), `${user.username} was signed out everywhere.`)),
          action(user.disabled ? "Enable" : "Disable", user.disabled ? "" : "button-danger",
            user.disabled ? "Allow this account to sign in again" : "Block sign-in and end every session",
            () => run(`${user.disabled ? "Enabling" : "Disabling"} ${user.username}…`,
              (session) => api("PATCH", `/api/admin/users/${user.username}`, { body: { disabled: !user.disabled }, session }),
              `${user.username} is now ${user.disabled ? "enabled" : "disabled"}.`)),
          action("Delete…", "button-danger", "Delete the account and all of its papers", () => confirmDelete(row, user.username)),
        );
      }
      row.append(name, element("td", "", user.role === "admin" ? "Admin" : "Reader"), status,
        element("td", "num", String(user.papers)), element("td", "num", String(user.active_sessions)),
        element("td", "", when(user.last_login_at)), element("td", "", when(user.created_at)), actions);
      return row;
    }));
  }

  function confirmDelete(row, username) {
    row.nextElementSibling?.classList.contains("admin-confirm") && row.nextElementSibling.remove();
    const confirmRow = element("tr", "admin-confirm");
    const cell = element("td");
    cell.colSpan = 8;
    const form = element("form", "admin-confirm-form");
    const label = element("label", "", `Delete ${username} and every paper they saved? Enter your own password to confirm.`);
    const password = element("input");
    password.type = "password";
    password.required = true;
    password.maxLength = 128;
    password.autocomplete = "current-password";
    label.append(password);
    const submit = button("Delete account", "button button-small button-danger-solid");
    submit.type = "submit";
    const cancel = button("Cancel", "text-button");
    cancel.addEventListener("click", () => confirmRow.remove());
    form.append(label, submit, cancel);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const value = password.value;
      password.value = "";
      void run(`Deleting ${username}…`, (session) => api("DELETE", `/api/admin/users/${username}`, { body: { password: value }, session }),
        `${username} and their papers were deleted.`);
    });
    cell.append(form);
    confirmRow.append(cell);
    row.after(confirmRow);
    password.focus();
  }

  function renderLockouts(items) {
    const list = byId("admin-lockouts");
    if (!items.length) {
      list.replaceChildren(element("li", "field-hint", "No username is locked right now."));
      return;
    }
    list.replaceChildren(...items.map((item) => {
      const row = element("li");
      row.append(element("span", "", `${item.username}: ${item.failures} failed sign-ins, locked until ${when(item.until)}`),
        action("Unlock", "", "Clear the failed sign-in counter", () => run(`Unlocking ${item.username}…`,
          (session) => api("DELETE", `/api/admin/lockouts/${item.username}`, { session }), `${item.username} can sign in again.`)));
      return row;
    }));
  }

  const actionLabels = {
    denied: "was refused admin access to", disable: "disabled", enable: "enabled",
    "sign-out": "signed out", delete: "deleted", unlock: "unlocked", "scheduled-run": "ran",
  };

  function renderAudit(items) {
    const list = byId("admin-audit");
    if (!items.length) {
      list.replaceChildren(element("li", "field-hint", "No administrator actions yet."));
      return;
    }
    list.replaceChildren(...items.map((item) => {
      const row = element("li", item.action === "denied" ? "audit-denied" : "");
      row.append(element("time", "", when(item.at)),
        element("span", "", ` ${item.actor} ${actionLabels[item.action] || item.action} ${item.target}`));
      return row;
    }));
  }

  async function load() {
    const session = state.session;
    if (!session || session.role !== "admin") return;
    const number = ++loading;
    message(byId("admin-feedback"), "Loading…");
    try {
      const [overview, users, lockouts, audit] = await Promise.all([
        api("GET", "/api/admin/overview", { session }), api("GET", "/api/admin/users", { session }),
        api("GET", "/api/admin/lockouts", { session }), api("GET", "/api/admin/audit", { session }),
      ]);
      if (!isCurrent(session) || number !== loading) return;
      renderOverview(overview.data);
      renderUsers(users.data.items);
      renderLockouts(lockouts.data.items);
      renderAudit(audit.data.items);
      message(byId("admin-feedback"), `Updated ${new Date().toLocaleTimeString()}.`);
    } catch (error) {
      if (isCurrent(session) && number === loading) message(byId("admin-feedback"), error.message, "error");
    }
  }

  async function run(pending, request, done) {
    const session = state.session;
    if (!session) return;
    message(byId("admin-feedback"), pending);
    try {
      await request(session);
      if (!isCurrent(session)) return;
      await load();
      message(byId("admin-feedback"), done, "success");
    } catch (error) {
      if (isCurrent(session)) message(byId("admin-feedback"), error.message, "error");
    }
  }

  function show(open) {
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (open) {
      panel.focus();
      void load();
    }
  }

  toggle.addEventListener("click", () => show(panel.hidden));
  byId("admin-close").addEventListener("click", () => {
    show(false);
    toggle.focus();
  });
  byId("admin-refresh").addEventListener("click", () => { void load(); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden && !document.querySelector("dialog[open]")) {
      show(false);
      toggle.focus();
    }
  });

  function start(session) {
    const isAdmin = session.role === "admin";
    toggle.hidden = !isAdmin;
    byId("role-badge").hidden = !isAdmin;
  }

  function reset() {
    loading += 1;
    toggle.hidden = true;
    byId("role-badge").hidden = true;
    panel.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    for (const id of ["admin-overview", "admin-lockouts", "admin-audit"]) byId(id).replaceChildren();
    byId("admin-users").tBodies[0].replaceChildren();
    message(byId("admin-feedback"));
  }

  return { start, reset };
})();
