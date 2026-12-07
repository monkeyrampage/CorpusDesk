"use strict";

// Account and security panel: session countdown, password change, sign-out
// everywhere, and account deletion. Uses api(), state, and closeSession() from app.js.
const accountDesk = (() => {
  const panel = byId("account-panel");
  const toggle = byId("account-toggle");
  const clock = byId("session-clock");
  const forms = [byId("password-form"), byId("delete-form")];
  const feedback = ["password-feedback", "sessions-feedback", "delete-feedback"].map(byId);
  let ticker = null;

  function tick() {
    const session = state.session;
    if (!session) return;
    const minutes = Math.max(0, Math.ceil((session.expiresAt - Date.now()) / 60000));
    clock.textContent = minutes <= 1 ? "Session ends in under a minute" : `Session: ${minutes} min left`;
    clock.dataset.tone = minutes <= 5 ? "warning" : "";
    const ends = new Date(session.expiresAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    byId("session-summary").textContent =
      `Signed in as ${session.username}. This session ends at ${ends}, in ${minutes} min.`;
  }

  function show(open) {
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (open) {
      tick();
      panel.focus();
    }
  }

  toggle.addEventListener("click", () => show(panel.hidden));
  byId("account-close").addEventListener("click", () => {
    show(false);
    toggle.focus();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) {
      show(false);
      toggle.focus();
    }
  });

  async function run(control, output, pending, action) {
    const session = state.session;
    if (!session) return;
    const controls = [...panel.querySelectorAll("button, input")];
    controls.forEach((item) => { item.disabled = true; });
    message(output, pending);
    try {
      await action(session);
    } catch (error) {
      if (isCurrent(session)) message(output, error.message, "error");
    } finally {
      if (isCurrent(session)) {
        controls.forEach((item) => { item.disabled = false; });
        if (document.activeElement === document.body) control.focus();
      }
    }
  }

  byId("new-password").addEventListener("input", (event) => {
    renderStrength(byId("new-strength"), event.target.value, state.session?.username);
  });

  byId("password-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const output = byId("password-feedback");
    const current = byId("current-password");
    const replacement = byId("new-password").value;
    if (replacement !== byId("confirm-password").value) {
      message(output, "The new passwords do not match.", "error");
      byId("confirm-password").focus();
      return;
    }
    const strength = passwordStrength(replacement, state.session?.username);
    if (!strength || strength.score === 0) {
      message(output, `The new password is ${strength?.label ?? "missing"}.`, "error");
      byId("new-password").focus();
      return;
    }
    const body = { current_password: current.value, new_password: replacement };
    void run(current, output, "Changing password…", async (session) => {
      try {
        await api("POST", "/api/auth/password", { body, session });
      } catch (error) {
        if (error.status === 403) {
          current.value = "";
          current.focus();
        }
        throw error;
      }
      if (isCurrent(session)) {
        closeSession("Password changed. Every session was signed out, so log in with your new password.", "success");
      }
    });
  });

  byId("logout-all").addEventListener("click", () => {
    void run(byId("logout-all"), byId("sessions-feedback"), "Signing out every session…", async (session) => {
      await api("POST", "/api/auth/logout-all", { session });
      if (isCurrent(session)) closeSession("Signed out of every session.", "success");
    });
  });

  byId("delete-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const password = byId("delete-password");
    const output = byId("delete-feedback");
    if (!byId("delete-confirm").checked) {
      message(output, "Confirm that you understand the account cannot be restored.", "error");
      return;
    }
    const body = { password: password.value };
    void run(password, output, "Deleting account…", async (session) => {
      try {
        await api("DELETE", "/api/auth/account", { body, session });
      } catch (error) {
        if (error.status === 403) password.value = "";
        throw error;
      }
      if (isCurrent(session)) closeSession("Your account, saved papers, and sessions were deleted.", "success");
    });
  });

  function reset() {
    window.clearInterval(ticker);
    ticker = null;
    show(false);
    forms.forEach((form) => form.reset());
    feedback.forEach((node) => message(node));
    byId("new-strength").hidden = true;
    panel.querySelectorAll("button, input").forEach((item) => { item.disabled = false; });
    clock.textContent = "";
    clock.dataset.tone = "";
  }

  function start() {
    reset();
    tick();
    ticker = window.setInterval(tick, 30000);
  }

  return { start, reset };
})();
