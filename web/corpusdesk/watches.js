"use strict";

// Saved searches and the new-papers inbox, plus the sample library for a brand-new account.
// Google Cloud Scheduler reruns saved searches daily on the server; this panel shows the results.
// Uses api(), state, element(), button(), message(), paperDetails(), saveDoi(), and refreshStats()
// from app.js. All provider text is rendered with textContent.
const watchDesk = (() => {
  const panel = byId("watches");
  const offer = byId("watch-offer");
  const SAMPLE_DOIS = [
    "10.1145/1721654.1721672", // A view of cloud computing
    "10.1145/1327452.1327492", // MapReduce
    "10.1145/1294261.1294281", // Dynamo
    "10.1145/2890784", // Borg, Omega, and Kubernetes
    "10.18653/v1/N19-1423", // BERT
    "10.1145/3442188.3445922", // On the dangers of stochastic parrots
    "10.1145/2939672.2939785", // XGBoost
    "10.1145/2939672.2939778", // "Why should I trust you?" (LIME)
  ];
  let watches = [];
  let alerts = [];
  let offered = "";
  let loads = 0;
  let papersLoaded = false;
  let starterRunning = false;

  function when(value) {
    if (!value) return "not yet";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "not yet" : date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  function plural(count, word) {
    return `${count} ${word}${count === 1 ? "" : "s"}`;
  }

  function renderWatches() {
    const list = byId("watch-list");
    list.replaceChildren(...watches.map((watch) => {
      const item = element("li", "watch-item");
      const text = element("div", "watch-text");
      text.append(element("strong", "", watch.name));
      if (watch.query !== watch.name) text.append(element("span", "watch-query", ` “${watch.query}”`));
      const status = watch.last_error
        ? `Last check failed: ${watch.last_error}`
        : `Checked ${when(watch.last_run_at)} · ${plural(watch.last_found, "new paper")} last time · ${plural(watch.runs, "run")}`;
      text.append(element("p", watch.last_error ? "field-hint watch-error" : "field-hint", status));

      const run = button("Run now");
      run.title = "Check Crossref for new papers on this topic now";
      run.addEventListener("click", () => runWatch(watch, run));
      const remove = button("Delete", "button button-small button-danger");
      remove.title = "Delete this saved search and the unsaved papers it found";
      remove.addEventListener("click", () => {
        if (remove.dataset.confirm !== "1") {
          remove.dataset.confirm = "1";
          remove.textContent = "Confirm delete";
          window.setTimeout(() => {
            if (remove.isConnected) {
              remove.dataset.confirm = "";
              remove.textContent = "Delete";
            }
          }, 4000);
          return;
        }
        void deleteWatch(watch, remove);
      });
      const actions = element("div", "watch-actions");
      actions.append(run, remove);
      item.append(text, actions);
      return item;
    }));
  }

  function renderInbox() {
    const list = byId("inbox-list");
    byId("inbox-count").textContent = alerts.length ? String(alerts.length) : "";
    byId("inbox-empty").hidden = alerts.length > 0;
    byId("inbox-empty").textContent = watches.length
      ? "No new papers right now. Saved searches run again every morning."
      : "No new papers yet. Save a search above; it checks the last 30 days at once.";
    list.replaceChildren(...alerts.map((alert) => {
      const item = element("li", "search-result inbox-item");
      const details = paperDetails(alert);
      const origin = [alert.journal, `found by “${alert.watch_name}” on ${when(alert.found_at)}`].filter(Boolean).join(" · ");
      details.append(element("p", "field-hint", origin));
      const save = button("+ Save");
      save.setAttribute("aria-label", `Save ${displayTitle(alert)}`);
      save.addEventListener("click", () => saveAlert(alert, save));
      const dismiss = button("Dismiss", "text-button");
      dismiss.setAttribute("aria-label", `Dismiss ${displayTitle(alert)}`);
      dismiss.addEventListener("click", () => dismissAlert(alert, dismiss));
      const actions = element("div", "watch-actions");
      actions.append(save, dismiss);
      item.append(details, actions);
      return item;
    }));
  }

  async function load(session) {
    const request = ++loads;
    try {
      const [watchList, alertList] = await Promise.all([
        api("GET", "/api/watches", { session }), api("GET", "/api/alerts", { session }),
      ]);
      if (!isCurrent(session) || request !== loads) return;
      watches = watchList.data.items;
      alerts = alertList.data.items;
      renderWatches();
      renderInbox();
    } catch (error) {
      if (isCurrent(session) && request === loads) message(byId("watch-feedback"), error.message, "error");
    }
  }

  function reportRun(data, prefix) {
    const found = `${prefix} ${data.new_alerts ? `Found ${plural(data.new_alerts, "new paper")}.` : "No new papers this time."}`;
    if (data.run_error) message(byId("watch-feedback"), `${prefix} The check failed: ${data.run_error} It will retry tomorrow.`, "error");
    else message(byId("watch-feedback"), found, "success");
  }

  async function createWatch(query, name, control) {
    const session = state.session;
    if (!session) return false;
    control.disabled = true;
    message(byId("watch-feedback"), "Saving and checking the last 30 days in Crossref…");
    try {
      const body = name ? { query, name } : { query };
      const { data } = await api("POST", "/api/watches", { body, session });
      if (!isCurrent(session)) return false;
      reportRun(data, `Saved “${data.watch.name}”.`);
      await load(session);
      return true;
    } catch (error) {
      if (isCurrent(session)) message(byId("watch-feedback"), error.message, "error");
      return false;
    } finally {
      if (isCurrent(session)) control.disabled = false;
    }
  }

  async function runWatch(watch, control) {
    const session = state.session;
    if (!session) return;
    control.disabled = true;
    control.textContent = "Checking…";
    try {
      const { data } = await api("POST", `/api/watches/${encodeURIComponent(watch.id)}/run`, { session });
      if (!isCurrent(session)) return;
      reportRun(data, `Checked “${watch.name}”.`);
      await load(session);
    } catch (error) {
      if (isCurrent(session)) {
        message(byId("watch-feedback"), error.message, "error");
        control.disabled = false;
        control.textContent = "Run now";
      }
    }
  }

  async function deleteWatch(watch, control) {
    const session = state.session;
    if (!session) return;
    control.disabled = true;
    try {
      await api("DELETE", `/api/watches/${encodeURIComponent(watch.id)}`, { session });
      if (!isCurrent(session)) return;
      message(byId("watch-feedback"), `Deleted “${watch.name}”.`, "success");
      await load(session);
    } catch (error) {
      if (isCurrent(session)) {
        message(byId("watch-feedback"), error.message, "error");
        control.disabled = false;
      }
    }
  }

  async function saveAlert(alert, control) {
    const session = state.session;
    if (!session) return;
    control.disabled = true;
    control.textContent = "Saving…";
    try {
      await saveDoi(alert.doi, session);
      // The server also drops alerts for saved papers; removing it now keeps the inbox current.
      await api("DELETE", `/api/alerts/${encodeURIComponent(alert.id)}`, { session }).catch(() => {});
      if (!isCurrent(session)) return;
      alerts = alerts.filter((item) => item.id !== alert.id);
      renderInbox();
      message(byId("watch-feedback"), `Saved “${displayTitle(alert)}” to To read.`, "success");
      void refreshStats(session);
    } catch (error) {
      if (isCurrent(session)) {
        message(byId("watch-feedback"), error.message, "error");
        control.disabled = false;
        control.textContent = "+ Save";
      }
    }
  }

  async function dismissAlert(alert, control) {
    const session = state.session;
    if (!session) return;
    control.disabled = true;
    try {
      await api("DELETE", `/api/alerts/${encodeURIComponent(alert.id)}`, { session });
    } catch (error) {
      if (!isCurrent(session) || error.status !== 404) {
        if (isCurrent(session)) {
          message(byId("watch-feedback"), error.message, "error");
          control.disabled = false;
        }
        return;
      }
    }
    alerts = alerts.filter((item) => item.id !== alert.id);
    renderInbox();
  }

  byId("watch-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = byId("watch-query").value.trim();
    const name = byId("watch-name").value.trim();
    if (await createWatch(query, name, byId("watch-submit"))) byId("watch-form").reset();
  });

  byId("watches-refresh").addEventListener("click", () => {
    if (state.session) void load(state.session);
  });

  byId("watch-offer-save").addEventListener("click", async () => {
    const control = byId("watch-offer-save");
    if (!offered) return;
    if (await createWatch(offered, "", control)) {
      byId("watch-offer-text").textContent = "Saved. New papers will appear under Saved searches.";
      control.hidden = true;
    }
  });

  function offerSearch(query) {
    offered = query;
    const known = watches.some((watch) => watch.query.toLowerCase() === query.toLowerCase());
    offer.hidden = !state.session || !query;
    byId("watch-offer-save").hidden = known;
    byId("watch-offer-text").textContent = known
      ? "You already watch this search. New papers appear under Saved searches."
      : "Get papers newly registered on this topic every morning.";
  }

  byId("starter-load").addEventListener("click", async () => {
    const session = state.session;
    if (!session || starterRunning) return;
    starterRunning = true;
    const control = byId("starter-load");
    control.disabled = true;
    let saved = 0;
    for (const [index, doi] of SAMPLE_DOIS.entries()) {
      message(byId("starter-feedback"), `Importing paper ${index + 1} of ${SAMPLE_DOIS.length} from Crossref…`);
      try {
        await saveDoi(doi, session);
        saved += 1;
      } catch {
        // One unavailable paper should not stop the rest.
      }
      if (!isCurrent(session)) return;
    }
    starterRunning = false;
    control.disabled = false;
    message(byId("starter-feedback"));
    // The starter hides once the queue has papers, so report in the page-level notice.
    message(byId("notice"), `Loaded ${plural(saved, "sample paper")} into your queue. Open Details on any of them.`, "success");
    void refreshStats(session);
  });

  function afterRender(papers) {
    if (state.session) papersLoaded = true;
    byId("starter").hidden = !state.session || !papersLoaded || papers.length > 0 || starterRunning;
  }

  function start(session) {
    reset();
    panel.hidden = false;
    void load(session);
  }

  function reset() {
    loads += 1;
    watches = [];
    alerts = [];
    offered = "";
    papersLoaded = false;
    starterRunning = false;
    panel.hidden = true;
    offer.hidden = true;
    byId("starter").hidden = true;
    byId("watch-form").reset();
    byId("watch-list").replaceChildren();
    byId("inbox-list").replaceChildren();
    byId("inbox-count").textContent = "";
    byId("starter-load").disabled = false;
    byId("watch-offer-save").hidden = false;
    message(byId("watch-feedback"));
    message(byId("starter-feedback"));
  }

  return { start, reset, offerSearch, afterRender };
})();
