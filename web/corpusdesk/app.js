"use strict";

const byId = (id) => document.getElementById(id);
const statuses = [
  { id: "to_read", label: "To read", symbol: "○" },
  { id: "reading", label: "Reading", symbol: "◐" },
  { id: "read", label: "Read", symbol: "●" },
];

const state = {
  session: null,
  authMode: "login",
  papers: new Map(),
  cards: new Map(),
  results: [],
  pendingImports: new Set(),
  queueRevision: 0,
  queueRequests: 0,
  statsRequests: 0,
  inspectorRequests: [],
  inspectorGeneration: 0,
  view: { text: "", status: "", tag: "", collection: "", sort: "newest" },
  visible: [],
  collections: [],
  selected: new Set(),
  layout: "list",
  search: null,
};

const TAG_PATTERN = /^[a-z0-9][a-z0-9-]{0,29}$/;
const MAX_TAGS = 8;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className = "button button-small") {
  const control = element("button", className, text);
  control.type = "button";
  return control;
}

function message(node, text = "", tone = "") {
  node.textContent = text;
  node.dataset.tone = tone;
}

const sensitiveKey = /authorization|password|token|credentials?|secret|cookie|user.?name/i;

function redactString(value, token) {
  let result = value;
  if (token) result = result.split(token).join("[redacted]");
  return result
    .replace(/(?:authorization|password|token|credentials?|secret|cookie|user.?name)\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;]+)/gi, "[redacted]")
    .replace(/\bBearer\s+[A-Za-z0-9._~+/=-]+/gi, "[redacted]")
    .replace(/\b[A-Za-z0-9_-]{43}\b/g, "[redacted]");
}

function responsePreview(path, data, format, token) {
  if (path.startsWith("/api/auth/")) return "Authentication response hidden.";
  if (data === null) return "No response body.";
  const safe = format === "json"
    ? JSON.stringify(data, (key, value) => {
      if (sensitiveKey.test(key) || redactString(key, token) !== key) return undefined;
      return typeof value === "string" ? redactString(value, token) : value;
    }, 2)
    : redactString(data, token);
  const limit = 1800;
  return safe.length > limit ? safe.slice(0, limit).trimEnd() + "\n…" : safe;
}

function requestRow(entry) {
  const row = element("li", "request-row");
  const detail = element("details");
  const summary = element("summary");
  const content = element("span", "request-content");
  const path = element("span", "request-path", entry.path);
  const timing = element("span", "request-timing");
  const status = element("span", "request-code", entry.status ?? "Network error");
  if (entry.status >= 200 && entry.status < 300) status.classList.add("is-success");
  if (entry.status >= 400 && entry.status < 500) status.classList.add("is-client-error");
  if (!entry.status || entry.status >= 500) status.classList.add("is-server-error");

  timing.append(status, document.createTextNode(`${entry.ms} ms`));
  content.append(element("span", "request-method", entry.method), timing, path);
  summary.append(content);
  detail.append(summary, element("pre", "request-preview", entry.preview));
  row.append(detail);
  return row;
}

function updateInspectorCount() {
  const count = state.inspectorRequests.length;
  byId("request-count").textContent = `${count} request${count === 1 ? "" : "s"}`;
  byId("inspector-empty").hidden = count > 0;
}

function logRequest(entry, generation) {
  if (generation !== state.inspectorGeneration) return;
  state.inspectorRequests.unshift(entry);
  const list = byId("request-log");
  list.prepend(requestRow(entry));
  if (state.inspectorRequests.length > 40) {
    state.inspectorRequests.pop();
    list.lastElementChild.remove();
  }
  updateInspectorCount();
}

function clearInspector(preservePublic = false) {
  state.inspectorGeneration += 1;
  state.inspectorRequests = preservePublic
    ? state.inspectorRequests.filter((entry) => entry.path === "/" || entry.path.startsWith("/api/auth/"))
    : [];
  byId("request-log").replaceChildren(...state.inspectorRequests.map(requestRow));
  updateInspectorCount();
}

class RequestError extends Error {
  constructor(text, status) {
    super(text);
    this.status = status;
  }
}

async function api(method, path, { body, form, session = state.session, expect = "json" } = {}) {
  const started = performance.now();
  const generation = state.inspectorGeneration;
  const pathname = path.split("?")[0];
  const headers = { Accept: expect === "text" ? "text/plain" : "application/json" };
  if (session) headers.Authorization = `Bearer ${session.token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  let data = null;
  let format = "text";

  try {
    const url = new URL(path.slice(1) || "./", window.location.href);
    response = await fetch(url, {
      method,
      headers,
      body: form ?? (body === undefined ? undefined : JSON.stringify(body)),
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
    });
    const text = await response.text();
    if (text) {
      format = response.headers.get("Content-Type")?.includes("json") ? "json" : "text";
      data = text;
      if (format === "json") {
        try {
          data = JSON.parse(text);
        } catch {
          format = "text";
        }
      }
    }
  } catch {
    throw new RequestError("The request could not reach CorpusDesk. Try again.");
  } finally {
    logRequest({
      method,
      path: pathname,
      status: response?.status,
      ms: Math.round(performance.now() - started),
      preview: response ? responsePreview(pathname, data, format, session?.token) : "The request did not complete.",
    }, generation);
  }

  if (response.status === 401 && session && isCurrent(session)) {
    closeSession("Your session ended. Log in to continue.", "error");
  }
  if (!response.ok) {
    const detail = typeof data?.error === "string" ? redactString(data.error, session?.token) : "";
    throw new RequestError(detail || `The request returned HTTP ${response.status}.`, response.status);
  }
  if (response.status !== 204 && format !== expect) {
    throw new RequestError("CorpusDesk returned an unexpected response format.", response.status);
  }
  return { data, status: response.status };
}

function isCurrent(session) {
  return state.session === session;
}

function enableDesk(enabled) {
  byId("authentication").hidden = enabled;
  byId("signed-out").hidden = enabled;
  byId("account").hidden = !enabled;
  byId("refresh").hidden = !enabled;
  byId("discovery-input").disabled = !enabled;
  byId("discovery-submit").disabled = !enabled;
  byId("research-intake").hidden = !enabled;
  if (!enabled) {
    byId("queue-tools").hidden = true;
    byId("tag-filters").hidden = true;
    byId("progress").hidden = true;
  }
}

function closeSession(text, tone) {
  clearTimeout(state.session?.timer);
  libraryDesk.flushDeletes(state.session);
  state.session = null;
  state.papers.clear();
  state.cards.clear();
  state.results = [];
  state.pendingImports.clear();
  state.queueRevision += 1;
  state.queueRequests += 1;
  state.statsRequests += 1;
  byId("account-name").textContent = "";
  byId("username").value = "";
  byId("password").value = "";
  byId("discovery-form").reset();
  byId("discovery-input").readOnly = false;
  byId("discovery-submit").textContent = "Search";
  byId("refresh").disabled = false;
  byId("logout").disabled = false;
  byId("paper-groups").replaceChildren();
  state.view = { text: "", status: "", tag: "", collection: "", sort: "newest" };
  state.visible = [];
  state.collections = [];
  state.selected.clear();
  state.search = null;
  byId("queue-filter").value = "";
  byId("status-filter").value = "";
  byId("queue-sort").value = "newest";
  message(byId("filter-summary"));
  clearFilters.hidden = true;
  revealPassword(false);
  byId("auth-strength").hidden = true;
  enableDesk(false);
  intakeDesk.reset();
  accountDesk.reset();
  libraryDesk.reset();
  detailsDesk.reset();
  adminDesk.reset();
  guideDesk.reset();
  watchDesk.reset();
  renderResults();
  renderStats();
  clearInspector(true);
  message(byId("queue-feedback"), "Log in to see your reading queue.");
  message(byId("stats-feedback"));
  message(byId("discovery-feedback"));
  message(byId("auth-feedback"));
  message(byId("notice"), text, tone);
  byId("username").focus();
}

function passwordStrength(value, username) {
  if (!value) return null;
  if (value.length < 10) return { score: 0, label: "too short, use at least 10 characters" };
  if (username && value.toLowerCase().includes(username.toLowerCase())) {
    return { score: 0, label: "contains the username" };
  }
  const variety = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((pattern) => pattern.test(value)).length;
  let score = 1 + (value.length >= 14) + (value.length >= 18) + (variety >= 3);
  if (/^(.)\1+$/.test(value) || /^(?:password|qwerty|0123456789|1234567890)/i.test(value)) score = 1;
  return { score: Math.min(score, 4), label: ["", "weak", "fair", "strong", "very strong"][Math.min(score, 4)] };
}

function renderStrength(container, value, username) {
  const result = passwordStrength(value, username);
  container.hidden = !result;
  if (!result) return;
  container.dataset.score = String(result.score);
  container.querySelector(".strength-label").textContent = `Password strength: ${result.label}`;
}

function revealPassword(show) {
  byId("password").type = show ? "text" : "password";
  byId("password-reveal").textContent = show ? "Hide" : "Show";
  byId("password-reveal").setAttribute("aria-pressed", String(show));
}

byId("password-reveal").addEventListener("click", () => {
  revealPassword(byId("password").type === "password");
  byId("password").focus();
});

function updateAuthStrength() {
  const container = byId("auth-strength");
  if (state.authMode !== "register") {
    container.hidden = true;
    return;
  }
  renderStrength(container, byId("password").value, byId("username").value.trim());
}

byId("password").addEventListener("input", updateAuthStrength);
byId("username").addEventListener("input", updateAuthStrength);

function setAuthMode(mode) {
  const register = mode === "register";
  state.authMode = mode;
  byId("auth-title").textContent = register ? "Create an account" : "Log in";
  byId("auth-description").textContent = register ? "Start a private reading queue." : "Open your private queue.";
  byId("auth-switch").textContent = register ? "Back to log in" : "Create an account";
  byId("auth-submit").textContent = register ? "Create account" : "Log in";
  byId("password").autocomplete = register ? "new-password" : "current-password";
  byId("auth-hint").hidden = !register;
  byId("password").value = "";
  revealPassword(false);
  updateAuthStrength();
  message(byId("auth-feedback"));
}

byId("auth-switch").addEventListener("click", () => {
  setAuthMode(state.authMode === "login" ? "register" : "login");
  message(byId("notice"));
  byId("username").focus();
});

byId("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const { authMode } = state;
  const pendingControls = [byId("auth-submit"), byId("auth-switch")];
  pendingControls.forEach((control) => { control.disabled = true; });
  const body = {
    username: byId("username").value.trim(),
    password: byId("password").value,
  };
  byId("password").value = "";
  revealPassword(false);
  updateAuthStrength();
  message(byId("notice"));
  message(byId("auth-feedback"), authMode === "register" ? "Creating account…" : "Logging in…");

  try {
    const { data } = await api("POST", `/api/auth/${authMode}`, { body, session: null });
    if (authMode === "register") {
      setAuthMode("login");
      message(byId("auth-feedback"), "Account created. Log in to open your queue.", "success");
      byId("password").focus();
      return;
    }

    const expiry = Date.parse(data?.expires_at);
    if (typeof data?.token !== "string" || !Number.isFinite(expiry) || expiry <= Date.now()) {
      throw new RequestError("CorpusDesk returned an invalid session.");
    }
    const session = { token: data.token, timer: null, expiresAt: expiry, username: body.username.toLowerCase() };
    state.session = session;
    session.timer = window.setTimeout(() => {
      if (isCurrent(session)) closeSession("Your session expired. Log in to continue.", "error");
    }, Math.min(expiry - Date.now(), 60 * 60 * 1000));
    byId("account-name").textContent = body.username.toLowerCase();
    message(byId("auth-feedback"));
    enableDesk(true);
    accountDesk.start(session);
    byId("discovery-input").focus();
    void refreshQueue(session);
    void refreshStats(session);
    void startSession(session);
  } catch (error) {
    const safeMessage = [body.username, body.password].reduce(
      (text, secret) => secret ? text.split(secret).join("[redacted]") : text,
      error.message,
    );
    message(byId("auth-feedback"), safeMessage, "error");
    byId("password").focus();
  } finally {
    pendingControls.forEach((control) => { control.disabled = false; });
  }
});

async function startSession(session) {
  // Role and optional features decide which tools appear; the server enforces both again.
  try {
    const { data } = await api("GET", "/api/auth/session", { session });
    if (!isCurrent(session)) return;
    session.role = data.role === "admin" ? "admin" : "reader";
    session.features = { summaries: Boolean(data.features?.summaries) };
  } catch {
    if (!isCurrent(session)) return;
    session.role = "reader";
    session.features = { summaries: false };
  }
  adminDesk.start(session);
  detailsDesk.start(session);
  libraryDesk.start(session);
  guideDesk.start(session);
  watchDesk.start(session);
}

byId("logout").addEventListener("click", async () => {
  const session = state.session;
  if (!session) return;
  byId("logout").disabled = true;
  message(byId("notice"), "Logging out…");
  try {
    await api("POST", "/api/auth/logout", { session });
    if (isCurrent(session)) closeSession("Logged out.", "success");
  } catch (error) {
    if (isCurrent(session)) message(byId("notice"), error.message, "error");
  } finally {
    if (isCurrent(session)) byId("logout").disabled = false;
  }
});

byId("clear-inspector").addEventListener("click", () => clearInspector());
void api("GET", "/", { session: null }).catch(() => {});

function displayTitle(paper) {
  return typeof paper.title === "string" && paper.title.trim() ? paper.title.trim() : "(untitled)";
}

function doiLink(value) {
  const link = element("a", "doi", value);
  link.href = "https://doi.org/" + value.split("/").map(encodeURIComponent).join("/");
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.setAttribute("aria-label", `Open DOI ${value} in a new tab`);
  return link;
}

function paperDetails(paper) {
  const title = element("h3", "paper-title", displayTitle(paper));
  title.title = title.textContent;
  if (title.textContent.length > 65) title.tabIndex = 0;

  const authors = Array.isArray(paper.authors)
    ? paper.authors.filter((author) => typeof author === "string" && author.trim())
    : [];
  const names = authors.length > 0
    ? authors.slice(0, 3).join(", ") + (authors.length > 3 ? " et al." : "")
    : "Author unavailable";
  const meta = element("p", "paper-meta", [names, paper.year].filter(Boolean).join(" · "));
  if (authors.length > 3) meta.title = authors.join(", ");

  const content = element("div");
  content.append(title, meta);
  if (typeof paper.doi === "string" && paper.doi) {
    content.append(doiLink(paper.doi));
  }
  return content;
}

function recognizedDoi(value) {
  return /^(?:10\.\d{4,9}\/|doi:\s*|https?:\/\/(?:dx\.)?doi\.org(?:\/|$))/i.test(value);
}

function setDiscoveryButton() {
  const value = byId("discovery-input").value.trim();
  byId("discovery-submit").textContent = recognizedDoi(value) ? "Import DOI" : "Search";
}

function renderResults() {
  const list = byId("search-results");
  list.replaceChildren();
  list.hidden = state.results.length === 0;
  for (const paper of state.results) {
    const item = element("li", "search-result");
    const saved = [...state.papers.values()].some((record) => record.doi === paper.doi);
    const pending = state.pendingImports.has(paper.doi);
    const save = button(saved ? "Saved" : pending ? "Saving…" : "+ Save");
    save.disabled = saved || pending;
    save.setAttribute("aria-label", saved ? `Saved ${displayTitle(paper)}` : `Save ${displayTitle(paper)}`);
    save.addEventListener("click", () => { void importDoi(paper.doi, state.session); });
    item.append(paperDetails(paper), save);
    list.append(item);
  }
}

async function saveDoi(doi, session) {
  const { data, status } = await api("POST", "/api/papers", { body: { doi }, session });
  if (isCurrent(session)) storePaper(data);
  return status;
}

async function importDoi(doi, session) {
  if (!session || state.pendingImports.has(doi)) return;
  const restoreFocus = byId("search-results").contains(document.activeElement);
  state.pendingImports.add(doi);
  renderResults();
  message(byId("notice"));
  message(byId("discovery-feedback"), "Importing from Crossref…");

  try {
    const status = await saveDoi(doi, session);
    if (!isCurrent(session)) return;
    if (status === 201) {
      message(byId("discovery-feedback"), "Paper saved to To read.", "success");
    } else {
      message(byId("discovery-feedback"), "This paper is already in your queue.", "success");
    }
    void refreshStats(session);
  } catch (error) {
    if (isCurrent(session)) message(byId("discovery-feedback"), error.message, "error");
  } finally {
    if (isCurrent(session)) {
      state.pendingImports.delete(doi);
      renderResults();
      if (restoreFocus && document.activeElement === document.body) byId("discovery-input").focus();
    }
  }
}

byId("discovery-input").addEventListener("input", setDiscoveryButton);
byId("discovery-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const session = state.session;
  const input = byId("discovery-input");
  const query = input.value.trim();
  if (!session || !query || input.readOnly) return;

  const importMode = recognizedDoi(query);
  const submit = byId("discovery-submit");
  input.readOnly = true;
  submit.disabled = true;
  submit.textContent = importMode ? "Importing…" : "Searching…";
  byId("watch-offer").hidden = true;
  if (importMode) {
    await importDoi(query, session);
  } else {
    state.results = [];
    renderResults();
    message(byId("discovery-feedback"), "Searching Crossref…");
    try {
      const params = new URLSearchParams({ q: query, rows: "5" });
      const { data } = await api("GET", `/api/search?${params}`, { session });
      if (!isCurrent(session)) return;
      state.results = data.items;
      renderResults();
      const count = state.results.length;
      watchDesk.offerSearch(query);
      message(byId("discovery-feedback"), count > 0
        ? `${count} result${count === 1 ? "" : "s"} from Crossref.`
        : "No matching papers. Try a different title, author, or topic.");
    } catch (error) {
      if (isCurrent(session)) message(byId("discovery-feedback"), error.message, "error");
    }
  }
  if (isCurrent(session)) {
    input.readOnly = false;
    submit.disabled = false;
    setDiscoveryButton();
  }
});

function renderStats(data) {
  for (const status of statuses) {
    const count = data?.[status.id];
    byId(`count-${status.id}`).textContent = Number.isInteger(count) ? count : "—";
  }
  const total = statuses.reduce((sum, status) => sum + (Number.isInteger(data?.[status.id]) ? data[status.id] : 0), 0);
  const read = Number.isInteger(data?.read) ? data.read : 0;
  byId("progress").hidden = total === 0;
  byId("progress-bar").max = total || 1;
  byId("progress-bar").value = read;
  byId("progress-label").textContent = total
    ? `${read} of ${total} paper${total === 1 ? "" : "s"} read (${Math.round((100 * read) / total)}%)`
    : "";
}

async function refreshStats(session) {
  const requestNumber = ++state.statsRequests;
  const feedback = byId("stats-feedback");
  feedback.textContent = "Updating reading totals…";

  try {
    const { data } = await api("GET", "/api/stats", { session });
    if (isCurrent(session) && requestNumber === state.statsRequests) {
      renderStats(data);
      message(feedback);
    }
  } catch (error) {
    if (isCurrent(session) && requestNumber === state.statsRequests) {
      renderStats();
      message(feedback, `Reading totals unavailable. ${error.message}`, "error");
    }
  }
}

async function refreshQueue(session) {
  const requestNumber = ++state.queueRequests;
  const revision = state.queueRevision;
  const refresh = byId("refresh");
  const feedback = byId("queue-feedback");
  refresh.disabled = true;
  message(feedback, "Loading your queue…");

  try {
    const { data } = await api("GET", "/api/papers", { session });
    if (!isCurrent(session) || requestNumber !== state.queueRequests) return;
    if (revision !== state.queueRevision) {
      void refreshQueue(session);
      return;
    }
    state.papers = new Map(data.items.filter((paper) => !libraryDesk.isPendingDelete(paper.id))
      .map((paper) => [paper.id, paper]));
    renderQueue();
    renderResults();
  } catch (error) {
    if (isCurrent(session) && requestNumber === state.queueRequests) {
      message(feedback, error.message, "error");
    }
  } finally {
    if (isCurrent(session) && requestNumber === state.queueRequests) refresh.disabled = false;
  }
}

function storePaper(paper) {
  state.papers.set(paper.id, paper);
  state.queueRevision += 1;
  renderQueue();
}

function paperPath(id) {
  return `/api/papers/${encodeURIComponent(id)}`;
}

byId("refresh").addEventListener("click", () => {
  const session = state.session;
  if (!session) return;
  void refreshQueue(session);
  void refreshStats(session);
});

function paperTags(paper) {
  return Array.isArray(paper.tags) ? paper.tags.filter((tag) => typeof tag === "string") : [];
}

const sorters = {
  newest: (left, right) => Date.parse(right.created_at) - Date.parse(left.created_at),
  oldest: (left, right) => Date.parse(left.created_at) - Date.parse(right.created_at),
  updated: (left, right) => Date.parse(right.updated_at || right.created_at) - Date.parse(left.updated_at || left.created_at),
  title: (left, right) => displayTitle(left).localeCompare(displayTitle(right), undefined, { sensitivity: "base" }),
  year: (left, right) => (right.year || 0) - (left.year || 0),
};

function paperCollections(paper) {
  return Array.isArray(paper.collections) ? paper.collections.filter((id) => typeof id === "string") : [];
}

function paperHas(paper, field) {
  return typeof paper[`has_${field}`] === "boolean" ? paper[`has_${field}`] : Boolean(paper[field]);
}

function matchesView(paper) {
  const { text, status, tag, collection } = state.view;
  if (status && paper.status !== status) return false;
  if (tag && !paperTags(paper).includes(tag)) return false;
  if (collection && !paperCollections(paper).includes(collection)) return false;
  if (!text) return true;
  // Server results cover abstracts and summaries; the local match bridges the wait for them.
  if (libraryDesk.searchActive()) return state.search.rank.has(paper.id);
  const authors = Array.isArray(paper.authors) ? paper.authors : [];
  const haystack = [displayTitle(paper), ...authors, paper.doi, paper.journal, paper.notes, paper.year, ...paperTags(paper)]
    .filter((value) => value !== undefined && value !== null).join(" ").toLowerCase();
  return text.toLowerCase().split(/\s+/).every((word) => haystack.includes(word));
}

function setView(changes) {
  Object.assign(state.view, changes);
  byId("queue-filter").value = state.view.text;
  byId("status-filter").value = state.view.status;
  byId("queue-sort").value = state.view.sort;
  renderQueue();
}

function renderTagFilters(papers) {
  const counts = new Map();
  for (const paper of papers) {
    for (const tag of paperTags(paper)) counts.set(tag, (counts.get(tag) || 0) + 1);
  }
  if (state.view.tag && !counts.has(state.view.tag)) state.view.tag = "";
  const container = byId("tag-filters");
  container.hidden = counts.size === 0;
  const chips = [...counts.entries()].sort(([left], [right]) => left.localeCompare(right)).map(([tag, count]) => {
    const chip = button(`#${tag} ${count}`, "tag-chip");
    chip.setAttribute("aria-pressed", String(state.view.tag === tag));
    chip.setAttribute("aria-label", `Show papers tagged ${tag} (${count})`);
    chip.addEventListener("click", () => setView({ tag: state.view.tag === tag ? "" : tag }));
    return chip;
  });
  container.replaceChildren(element("span", "tag-filters-label", "Tags"), ...chips);
}

const clearFilters = button("Clear filters", "text-button");
clearFilters.hidden = true;
clearFilters.addEventListener("click", () => {
  setView({ text: "", status: "", tag: "", collection: "" });
  libraryDesk.search("");
  byId("queue-filter").focus();
});
byId("filter-summary").after(clearFilters);

byId("queue-filter").addEventListener("input", (event) => {
  setView({ text: event.target.value.trim() });
  libraryDesk.search(event.target.value.trim());
});
byId("status-filter").addEventListener("change", (event) => setView({ status: event.target.value }));
byId("queue-sort").addEventListener("change", (event) => setView({ sort: event.target.value }));

function renderQueue() {
  const groups = byId("paper-groups");
  const activeControl = document.activeElement;
  const restoreFocus = groups.contains(activeControl);
  const allPapers = [...state.papers.values()];
  const searching = libraryDesk.searchActive();
  const orderedPapers = allPapers.filter(matchesView)
    .sort(searching ? libraryDesk.byRelevance : sorters[state.view.sort] || sorters.newest);
  state.visible = orderedPapers;
  renderTagFilters(allPapers);
  const filtered = Boolean(state.view.text || state.view.status || state.view.tag || state.view.collection);
  byId("queue-tools").hidden = allPapers.length === 0;
  byId("queue-sort").disabled = searching;
  clearFilters.hidden = !filtered;
  message(byId("filter-summary"), filtered
    ? `Showing ${orderedPapers.length} of ${allPapers.length} paper${allPapers.length === 1 ? "" : "s"}${searching ? ", best matches first" : ""}.`
    : "");

  for (const id of state.cards.keys()) {
    if (!state.papers.has(id)) state.cards.delete(id);
  }
  for (const id of state.selected) {
    if (!state.papers.has(id)) state.selected.delete(id);
  }

  const board = state.layout === "board" && !searching;
  groups.classList.toggle("board", board);
  const cardRow = (paper) => {
    let card = state.cards.get(paper.id);
    if (!card) {
      card = createPaperCard(paper);
      state.cards.set(paper.id, card);
    }
    synchronizeCard(card, paper);
    card.row.draggable = board;
    return card.row;
  };

  const sections = [];
  const groupSection = (id, label, symbol, papers) => {
    const heading = element("h3", `group-heading ${id}`);
    heading.id = `group-${id}`;
    if (symbol) {
      const glyph = element("span", "", symbol);
      glyph.setAttribute("aria-hidden", "true");
      heading.append(glyph);
    }
    heading.append(document.createTextNode(label));
    if (board) heading.append(element("span", "group-count", String(papers.length)));
    const list = element("ul", "group-list");
    list.append(...papers.map(cardRow));
    if (board && !papers.length) list.append(element("li", "drop-hint", "Drag papers here"));
    const section = element("section", "paper-group");
    section.dataset.status = id;
    section.setAttribute("aria-labelledby", heading.id);
    section.append(heading, list);
    if (board) libraryDesk.makeDropTarget(section, id);
    return section;
  };
  if (searching) {
    if (orderedPapers.length) sections.push(groupSection("search", `Best matches for “${state.view.text}”`, "", orderedPapers));
  } else {
    for (const status of statuses) {
      const papers = orderedPapers.filter((paper) => paper.status === status.id);
      if (papers.length || (board && allPapers.length)) sections.push(groupSection(status.id, status.label, status.symbol, papers));
    }
  }
  groups.replaceChildren(...sections);
  if (restoreFocus && activeControl.isConnected) activeControl.focus({ preventScroll: true });
  let emptyText = "";
  if (!allPapers.length) emptyText = "Your queue is empty. Search Crossref or import a DOI above.";
  else if (!orderedPapers.length) emptyText = searching ? "No saved paper matches every word. Try fewer words." : "No papers match these filters.";
  message(byId("queue-feedback"), emptyText);
  libraryDesk.afterRender(allPapers);
  watchDesk.afterRender(allPapers);
}

function csvCell(value) {
  let text = value === undefined || value === null ? "" : String(value);
  // Spreadsheet apps run cells that start with these characters as formulas.
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
}

function downloadFile(text, name, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = element("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

byId("export-csv").addEventListener("click", () => {
  const papers = state.visible;
  if (!papers.length) {
    message(byId("notice"), "There are no papers to export.", "error");
    return;
  }
  exportCsv(papers);
});

function exportCsv(papers) {
  const names = new Map(state.collections.map((item) => [item.id, item.name]));
  const header = ["title", "authors", "year", "journal", "doi", "url", "status", "tags", "collections",
    "citations", "open_access_url", "notes", "saved_at", "updated_at", "read_at"];
  const rows = papers.map((paper) => [
    displayTitle(paper), (Array.isArray(paper.authors) ? paper.authors : []).join("; "), paper.year,
    paper.journal, paper.doi, paper.url, paper.status, paperTags(paper).join("; "),
    paperCollections(paper).map((id) => names.get(id)).filter(Boolean).join("; "),
    paper.citations, paper.oa_url, paper.notes, paper.created_at, paper.updated_at, paper.read_at,
  ]);
  const csv = "\ufeff" + [header, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
  downloadFile(csv, `corpusdesk-queue-${new Date().toISOString().slice(0, 10)}.csv`, "text/csv;charset=utf-8");
  message(byId("notice"), `Exported ${papers.length} paper${papers.length === 1 ? "" : "s"} to CSV.`, "success");
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.target.closest?.("input, textarea, select, [contenteditable='true']")) return;
  const input = byId("discovery-input");
  if (input.disabled) return;
  event.preventDefault();
  input.focus();
});

function synchronizeCard(card, paper) {
  card.check.checked = state.selected.has(paper.id);
  libraryDesk.decorateCard(card, paper);
  const note = typeof paper.notes === "string" ? paper.notes : "";
  if (card.notes.value === card.savedNote) card.notes.value = note;
  card.savedNote = note;
  card.row.dataset.status = paper.status;
  card.status.value = paper.status;
  const tags = paperTags(paper);
  const tagText = tags.join(", ");
  if (card.tagInput.value === card.savedTags) card.tagInput.value = tagText;
  card.savedTags = tagText;
  card.tagList.hidden = tags.length === 0;
  card.tagList.replaceChildren(...tags.map((tag) => {
    const item = element("li");
    const chip = button(`#${tag}`, "tag-chip");
    chip.setAttribute("aria-label", `Show papers tagged ${tag}`);
    chip.addEventListener("click", () => setView({ tag }));
    item.append(chip);
    return item;
  }));
}

function parseTags(value) {
  const tags = [...new Set(value.split(",").map((tag) => tag.trim().toLowerCase()).filter(Boolean))];
  if (tags.length > MAX_TAGS) throw new RequestError(`Use at most ${MAX_TAGS} tags.`);
  const invalid = tags.find((tag) => !TAG_PATTERN.test(tag));
  if (invalid) throw new RequestError(`"${invalid.slice(0, 40)}" is not a valid tag. Use letters, digits, and hyphens.`);
  return tags;
}

function showPanel(card, name) {
  for (const [key, panel] of Object.entries(card.panels)) {
    panel.hidden = key !== name;
    card.toggles[key].setAttribute("aria-expanded", String(key === name));
  }
}

async function runPaperAction(card, pendingText, action) {
  const session = state.session;
  if (!session || card.pending) return;
  card.pending = true;
  const { controls, feedback, row } = card;
  const activeControl = document.activeElement;
  row.setAttribute("aria-busy", "true");
  controls.forEach((control) => { control.disabled = true; });
  message(feedback, pendingText);
  const stillOpen = () => isCurrent(session) && state.cards.get(card.id) === card;

  try {
    await action(session, stillOpen);
  } catch (error) {
    if (stillOpen()) {
      card.status.value = state.papers.get(card.id).status;
      message(feedback, error.message, "error");
    }
  } finally {
    if (stillOpen()) {
      card.pending = false;
      row.removeAttribute("aria-busy");
      controls.forEach((control) => { control.disabled = false; });
      if (row.contains(activeControl) && document.activeElement === document.body) activeControl.focus();
    }
  }
}

function createPaperCard(paper) {
  const row = element("li", "paper-card");
  const status = element("select");
  status.setAttribute("aria-label", `Reading status for ${displayTitle(paper)}`);
  for (const item of statuses) {
    const option = element("option", "", `${item.symbol} ${item.label}`);
    option.value = item.id;
    status.append(option);
  }

  const toggles = {
    notes: button("Notes"),
    tags: button("Tags"),
    bibtex: button("BibTeX"),
    deletion: button("Delete", "button button-small button-danger"),
  };
  toggles.notes.title = "Write private reading notes";
  toggles.tags.title = "Label this paper with short tags";
  toggles.bibtex.title = "Get a BibTeX citation from Crossref";
  toggles.deletion.title = "Remove from your queue (you can undo for a few seconds)";
  const details = button("Details", "button button-small button-primary");
  details.title = "Abstract, AI summary, citations, collections, and links";
  details.setAttribute("aria-haspopup", "dialog");
  details.addEventListener("click", () => detailsDesk.open(paper.id));
  const controls = element("div", "paper-controls");
  controls.append(status, details, ...Object.values(toggles));

  const check = element("input", "paper-check");
  check.type = "checkbox";
  check.setAttribute("aria-label", `Select ${displayTitle(paper)}`);
  check.addEventListener("change", () => libraryDesk.toggleSelected(paper.id, check.checked));

  const notes = element("textarea");
  notes.rows = 4;
  notes.maxLength = 2000;
  notes.value = typeof paper.notes === "string" ? paper.notes : "";
  const notesLabel = element("label", "", "Reading notes");
  notesLabel.append(notes);
  const saveNote = button("Save note", "button button-small button-primary");
  saveNote.type = "submit";
  const notesFooter = element("div", "form-footer");
  notesFooter.append(saveNote);
  const noteForm = element("form", "paper-editor");
  noteForm.append(notesLabel, notesFooter);

  const tagInput = element("input");
  tagInput.type = "text";
  tagInput.maxLength = 300;
  tagInput.autocomplete = "off";
  tagInput.spellcheck = false;
  tagInput.placeholder = "thesis, chapter-2, methods";
  const tagLabel = element("label", "", "Tags, separated by commas");
  tagLabel.append(tagInput);
  const saveTags = button("Save tags", "button button-small button-primary");
  saveTags.type = "submit";
  const tagFooter = element("div", "form-footer");
  tagFooter.append(saveTags, element("span", "field-hint", `Up to ${MAX_TAGS} tags: lowercase letters, digits, hyphens.`));
  const tagForm = element("form", "paper-editor");
  tagForm.append(tagLabel, tagFooter);
  const tagList = element("ul", "tag-list");
  tagList.setAttribute("aria-label", "Tags");

  const citation = element("textarea");
  citation.rows = 7;
  citation.readOnly = true;
  citation.spellcheck = false;
  const citationLabel = element("label", "", "BibTeX citation");
  citationLabel.append(citation);
  const copy = button("Copy BibTeX");
  const download = button("Download .bib");
  const citationFooter = element("div", "form-footer");
  citationFooter.append(copy, download);
  const citationPanel = element("div", "paper-editor");
  citationPanel.append(citationLabel, citationFooter);

  const cancel = button("Cancel");
  const confirm = button("Confirm delete", "button button-small button-danger");
  const confirmationFooter = element("div", "form-footer");
  confirmationFooter.append(cancel, confirm);
  const confirmation = element("div", "paper-editor");
  confirmation.append(element("p", "message", "Remove this paper and its notes?"), confirmationFooter);

  const card = {
    id: paper.id,
    row,
    status,
    notes,
    savedNote: notes.value,
    tagInput,
    tagList,
    savedTags: "",
    check,
    badges: element("ul", "paper-badges"),
    snippet: element("p", "paper-snippet"),
    pending: false,
    toggles,
    panels: { notes: noteForm, tags: tagForm, bibtex: citationPanel, deletion: confirmation },
    controls: [status, details, ...Object.values(toggles), notes, saveNote, tagInput, saveTags, copy, download, cancel, confirm],
    feedback: element("p", "message"),
  };
  card.feedback.setAttribute("role", "status");
  card.feedback.setAttribute("aria-atomic", "true");
  for (const [name, panel] of Object.entries(card.panels)) {
    panel.id = `paper-${paper.id}-${name}`;
    toggles[name].setAttribute("aria-controls", panel.id);
  }
  showPanel(card);
  card.badges.hidden = true;
  card.snippet.hidden = true;
  const head = element("div", "paper-head");
  head.append(check, paperDetails(paper));
  row.append(head, card.badges, card.snippet, tagList, controls, card.feedback, ...Object.values(card.panels));
  row.addEventListener("dragstart", (event) => libraryDesk.dragStart(event, paper.id));
  wirePaperCard(card, { noteForm, tagForm, citation, copy, download, cancel, confirm });
  return card;
}

function wirePaperCard(card, { noteForm, tagForm, citation, copy, download, cancel, confirm }) {
  const path = paperPath(card.id);

  card.status.addEventListener("change", () => {
    const status = card.status.value;
    void runPaperAction(card, "Updating reading status…", async (session, stillOpen) => {
      const { data } = await api("PATCH", path, { body: { status }, session });
      if (!stillOpen()) return;
      storePaper(data);
      const label = statuses.find((item) => item.id === status).label;
      message(card.feedback, `Moved to ${label}.`, "success");
      void refreshStats(session);
    });
  });

  card.toggles.notes.addEventListener("click", () => {
    if (!card.panels.notes.hidden) {
      showPanel(card);
      return;
    }
    showPanel(card, "notes");
    card.notes.focus();
    void runPaperAction(card, "Loading the saved paper…", async (session, stillOpen) => {
      const { data } = await api("GET", path, { session });
      if (!stillOpen()) return;
      storePaper(data);
      message(card.feedback);
    });
  });

  noteForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const notes = card.notes.value;
    void runPaperAction(card, "Saving note…", async (session, stillOpen) => {
      const { data } = await api("PATCH", path, { body: { notes }, session });
      if (!stillOpen()) return;
      card.savedNote = notes;
      storePaper(data);
      message(card.feedback, "Note saved.", "success");
    });
  });

  card.toggles.tags.addEventListener("click", () => {
    const open = card.panels.tags.hidden;
    showPanel(card, open ? "tags" : undefined);
    message(card.feedback);
    if (open) card.tagInput.focus();
  });

  tagForm.addEventListener("submit", (event) => {
    event.preventDefault();
    let tags;
    try {
      tags = parseTags(card.tagInput.value);
    } catch (error) {
      message(card.feedback, error.message, "error");
      card.tagInput.focus();
      return;
    }
    void runPaperAction(card, "Saving tags…", async (session, stillOpen) => {
      const { data } = await api("PATCH", path, { body: { tags }, session });
      if (!stillOpen()) return;
      card.savedTags = card.tagInput.value = tags.join(", ");
      storePaper(data);
      message(card.feedback, tags.length ? "Tags saved." : "Tags removed.", "success");
    });
  });

  card.toggles.bibtex.addEventListener("click", () => {
    if (!card.panels.bibtex.hidden) {
      showPanel(card);
      return;
    }
    void runPaperAction(card, "Preparing BibTeX…", async (session, stillOpen) => {
      const { data } = await api("GET", `${path}/bibtex`, { expect: "text", session });
      if (!stillOpen()) return;
      citation.value = data;
      showPanel(card, "bibtex");
      message(card.feedback, "BibTeX citation ready.", "success");
      citation.focus();
    });
  });

  copy.addEventListener("click", async () => {
    const session = state.session;
    try {
      await navigator.clipboard.writeText(citation.value);
      if (isCurrent(session)) message(card.feedback, "BibTeX copied.", "success");
    } catch {
      if (!isCurrent(session)) return;
      citation.focus();
      citation.select();
      message(card.feedback, "Citation selected. Use your keyboard’s copy shortcut.");
    }
  });

  download.addEventListener("click", () => {
    const key = state.papers.get(card.id)?.doi || card.id;
    downloadFile(citation.value, `${key.replace(/[^a-z\d._-]+/gi, "-").slice(0, 100)}.bib`, "text/plain;charset=utf-8");
  });

  card.toggles.deletion.addEventListener("click", () => {
    if (!card.panels.deletion.hidden) {
      showPanel(card);
      return;
    }
    message(card.feedback);
    showPanel(card, "deletion");
    cancel.focus();
  });

  cancel.addEventListener("click", () => {
    showPanel(card);
    card.toggles.deletion.focus();
  });

  confirm.addEventListener("click", () => {
    showPanel(card);
    libraryDesk.scheduleDelete([card.id]);
    byId("queue-title").focus();
  });
}
