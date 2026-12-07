"use strict";

// Library tools: collections, full-text search, bulk actions, board drag-and-drop,
// undoable deletes, and the weekly reading chart. Uses api(), state, and helpers from app.js.
const libraryDesk = (() => {
  const UNDO_SECONDS = 8;
  const pendingDeletes = new Map();
  let searchTimer = null;
  let searchNumber = 0;
  let toastTimer = null;
  let draggedId = null;

  // ----- Collections -----

  function collectionName(id) {
    return state.collections.find((item) => item.id === id)?.name;
  }

  async function loadCollections(session) {
    try {
      const { data } = await api("GET", "/api/collections", { session });
      if (!isCurrent(session)) return;
      state.collections = data.items;
      if (state.view.collection && !collectionName(state.view.collection)) state.view.collection = "";
      renderQueue();
      detailsDesk.refreshCollections();
    } catch (error) {
      if (isCurrent(session)) message(byId("notice"), `Collections unavailable. ${error.message}`, "error");
    }
  }

  function renderCollections(papers) {
    const counts = new Map();
    for (const paper of papers) {
      for (const id of paperCollections(paper)) counts.set(id, (counts.get(id) || 0) + 1);
    }
    byId("collection-bar").hidden = !state.session || papers.length === 0;
    const chips = state.collections.map((item) => {
      const chip = button(item.name, "tag-chip collection-chip");
      const count = counts.get(item.id) || 0;
      chip.append(element("span", "chip-count", String(count)));
      chip.setAttribute("aria-label", `${item.name}, ${count} ${count === 1 ? "paper" : "papers"}`);
      chip.setAttribute("aria-pressed", String(state.view.collection === item.id));
      chip.title = `Show only papers in ${item.name}`;
      chip.addEventListener("click", () => setView({ collection: state.view.collection === item.id ? "" : item.id }));
      return chip;
    });
    if (!chips.length) chips.push(element("span", "field-hint", "Group papers for a chapter, course, or project."));
    byId("collection-chips").replaceChildren(...chips);
    byId("collection-manage").hidden = state.collections.length === 0;

    const select = byId("bulk-collection");
    select.replaceChildren(new Option("Add to collection…", ""),
      ...state.collections.map((item) => new Option(item.name, item.id)));
    renderManager();
  }

  function renderManager() {
    const list = byId("collection-manager");
    list.replaceChildren(...state.collections.map((item) => {
      const row = element("li");
      const form = element("form", "collection-rename");
      const input = element("input");
      input.value = item.name;
      input.maxLength = 60;
      input.setAttribute("aria-label", `Rename ${item.name}`);
      const save = button("Rename");
      save.type = "submit";
      const remove = button("Delete", "button button-small button-danger");
      remove.title = "Delete the collection. Its papers stay in your queue.";
      form.append(input, save, remove);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        void runCollection("PATCH", item.id, { name: input.value }, "Collection renamed.");
      });
      remove.addEventListener("click", () => {
        void runCollection("DELETE", item.id, undefined, `Deleted “${item.name}”. Its papers are still in your queue.`);
      });
      row.append(form);
      return row;
    }));
  }

  async function runCollection(method, id, body, done) {
    const session = state.session;
    if (!session) return;
    try {
      await api(method, `/api/collections/${encodeURIComponent(id)}`, { body, session });
      if (!isCurrent(session)) return;
      if (method === "DELETE") {
        for (const paper of state.papers.values()) {
          if (paperCollections(paper).includes(id)) paper.collections = paperCollections(paper).filter((item) => item !== id);
        }
        if (state.view.collection === id) state.view.collection = "";
      }
      message(byId("notice"), done, "success");
      await loadCollections(session);
    } catch (error) {
      if (isCurrent(session)) message(byId("notice"), error.message, "error");
    }
  }

  byId("collection-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const session = state.session;
    const input = byId("collection-name");
    const name = input.value.trim();
    if (!session || !name) return;
    try {
      await api("POST", "/api/collections", { body: { name }, session });
      if (!isCurrent(session)) return;
      input.value = "";
      message(byId("notice"), `Created “${name}”. Add papers from Details or by selecting them.`, "success");
      await loadCollections(session);
    } catch (error) {
      if (isCurrent(session)) message(byId("notice"), error.message, "error");
    }
  });

  byId("collection-manage").addEventListener("click", () => {
    const list = byId("collection-manager");
    list.hidden = !list.hidden;
    byId("collection-manage").setAttribute("aria-expanded", String(!list.hidden));
  });

  // ----- Library search -----

  function searchActive() {
    return Boolean(state.search && state.view.text && state.search.text === state.view.text);
  }

  function byRelevance(left, right) {
    return state.search.rank.get(left.id) - state.search.rank.get(right.id);
  }

  function search(text) {
    clearTimeout(searchTimer);
    const number = ++searchNumber;
    if (!text) {
      state.search = null;
      renderQueue();
      return;
    }
    searchTimer = window.setTimeout(async () => {
      const session = state.session;
      if (!session) return;
      try {
        const { data } = await api("GET", `/api/papers?${new URLSearchParams({ q: text })}`, { session });
        if (!isCurrent(session) || number !== searchNumber) return;
        state.search = {
          text,
          terms: data.terms,
          rank: new Map(data.items.map((item, index) => [item.id, index])),
          matches: new Map(data.items.map((item) => [item.id, item.match])),
        };
        guideDesk.mark("searched");
        renderQueue();
      } catch (error) {
        if (isCurrent(session) && number === searchNumber) message(byId("filter-summary"), error.message, "error");
      }
    }, 300);
  }

  function highlighted(text, terms) {
    const fragment = document.createDocumentFragment();
    const lower = text.toLowerCase();
    let index = 0;
    while (index < text.length) {
      let next = -1;
      let length = 0;
      for (const term of terms) {
        const found = lower.indexOf(term, index);
        if (found >= 0 && (next < 0 || found < next)) {
          next = found;
          length = term.length;
        }
      }
      if (next < 0) break;
      fragment.append(text.slice(index, next), element("mark", "", text.slice(next, next + length)));
      index = next + length;
    }
    fragment.append(text.slice(index));
    return fragment;
  }

  // ----- Card decoration -----

  function decorateCard(card, paper) {
    const badges = [];
    if (paperHas(paper, "summary")) badges.push(["AI summary", "badge-summary"]);
    if (paperHas(paper, "abstract")) badges.push(["Abstract", ""]);
    if (Number.isInteger(paper.citations)) badges.push([`${paper.citations.toLocaleString()} citations`, ""]);
    if (paper.oa_url) badges.push(["Open access", "badge-open"]);
    for (const id of paperCollections(paper)) {
      const name = collectionName(id);
      if (name) badges.push([name, "badge-collection"]);
    }
    card.badges.hidden = badges.length === 0;
    card.badges.replaceChildren(...badges.map(([text, className]) => element("li", `badge ${className}`, text)));

    const match = searchActive() ? state.search.matches.get(paper.id) : null;
    card.snippet.hidden = !match?.snippet;
    if (match?.snippet) {
      const label = { notes: "In your notes", summary: "In the AI summary", abstract: "In the abstract" }[match.field] || "Match";
      card.snippet.replaceChildren(element("span", "snippet-label", `${label}: `), highlighted(match.snippet, state.search.terms));
    }
  }

  // ----- Selection and bulk actions -----

  function toggleSelected(id, selected) {
    if (selected) state.selected.add(id);
    else state.selected.delete(id);
    renderBulkBar();
  }

  function selectedPapers() {
    return [...state.selected].map((id) => state.papers.get(id)).filter(Boolean);
  }

  function renderBulkBar() {
    const count = state.selected.size;
    byId("bulk-bar").hidden = count === 0;
    byId("bulk-count").textContent = `${count} selected`;
    for (const card of state.cards.values()) card.check.checked = state.selected.has(card.id);
  }

  async function bulkUpdate(pendingText, makeBody, doneText) {
    const session = state.session;
    const papers = selectedPapers();
    if (!session || !papers.length) return;
    const controls = [...byId("bulk-bar").querySelectorAll("button, select, input")];
    controls.forEach((control) => { control.disabled = true; });
    message(byId("notice"), pendingText);
    let failed = 0;
    for (const paper of papers) {
      const body = makeBody(paper);
      if (!body) continue;
      try {
        const { data } = await api("PATCH", paperPath(paper.id), { body, session });
        if (!isCurrent(session)) return;
        state.papers.set(data.id, data);
      } catch {
        failed += 1;
      }
    }
    if (!isCurrent(session)) return;
    controls.forEach((control) => { control.disabled = false; });
    state.queueRevision += 1;
    renderQueue();
    void refreshStats(session);
    message(byId("notice"), failed ? `${doneText} ${failed} could not be updated.` : doneText, failed ? "error" : "success");
  }

  byId("bulk-status").addEventListener("change", (event) => {
    const status = event.target.value;
    event.target.value = "";
    if (!status) return;
    const label = statuses.find((item) => item.id === status).label;
    void bulkUpdate("Updating status…", (paper) => (paper.status === status ? null : { status }),
      `Moved ${state.selected.size} paper(s) to ${label}.`);
  });

  byId("bulk-tag-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = byId("bulk-tag");
    let tag;
    try {
      [tag] = parseTags(input.value);
    } catch (error) {
      message(byId("notice"), error.message, "error");
      return;
    }
    if (!tag) return;
    input.value = "";
    void bulkUpdate("Adding tag…", (paper) => {
      const tags = paperTags(paper);
      if (tags.includes(tag)) return null;
      if (tags.length >= MAX_TAGS) return null;
      return { tags: [...tags, tag] };
    }, `Tagged the selected papers #${tag}.`);
  });

  byId("bulk-collection").addEventListener("change", (event) => {
    const id = event.target.value;
    event.target.value = "";
    if (!id) return;
    void bulkUpdate("Adding to collection…", (paper) => {
      const current = paperCollections(paper);
      return current.includes(id) ? null : { collections: [...current, id] };
    }, `Added the selected papers to “${collectionName(id)}”.`);
  });

  byId("bulk-export").addEventListener("click", () => exportCsv(selectedPapers()));
  byId("bulk-delete").addEventListener("click", () => scheduleDelete([...state.selected]));
  byId("bulk-clear").addEventListener("click", () => {
    state.selected.clear();
    renderBulkBar();
  });
  byId("bulk-all").addEventListener("click", () => {
    for (const paper of state.visible) state.selected.add(paper.id);
    renderBulkBar();
  });

  // ----- Undoable deletes -----

  function isPendingDelete(id) {
    return pendingDeletes.has(id);
  }

  function showToast(text) {
    byId("toast-text").textContent = text;
    byId("toast").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { byId("toast").hidden = true; }, UNDO_SECONDS * 1000);
  }

  function scheduleDelete(ids) {
    const session = state.session;
    const papers = ids.map((id) => state.papers.get(id)).filter(Boolean);
    if (!session || !papers.length) return;
    const batch = { session, papers, timer: null };
    for (const paper of papers) {
      pendingDeletes.set(paper.id, batch);
      state.papers.delete(paper.id);
      state.selected.delete(paper.id);
    }
    batch.timer = window.setTimeout(() => { void commitDeletes(batch); }, UNDO_SECONDS * 1000);
    state.queueRevision += 1;
    renderQueue();
    renderResults();
    byId("toast-undo").onclick = () => undoDelete(batch);
    showToast(`${papers.length === 1 ? "Paper" : `${papers.length} papers`} deleted.`);
  }

  function undoDelete(batch) {
    clearTimeout(batch.timer);
    byId("toast").hidden = true;
    if (!isCurrent(batch.session)) return;
    for (const paper of batch.papers) {
      pendingDeletes.delete(paper.id);
      state.papers.set(paper.id, paper);
    }
    state.queueRevision += 1;
    renderQueue();
    renderResults();
    message(byId("notice"), "Delete undone.", "success");
  }

  async function commitDeletes(batch) {
    const failed = [];
    for (const paper of batch.papers) {
      if (pendingDeletes.get(paper.id) !== batch) continue;
      try {
        await api("DELETE", paperPath(paper.id), { session: batch.session });
      } catch (error) {
        if (error.status !== 404) failed.push(paper);
      } finally {
        pendingDeletes.delete(paper.id);
      }
    }
    if (!isCurrent(batch.session)) return;
    for (const paper of failed) state.papers.set(paper.id, paper);
    state.queueRevision += 1;
    if (failed.length) {
      renderQueue();
      message(byId("notice"), `${failed.length} paper(s) could not be deleted and were restored.`, "error");
    }
    void refreshStats(batch.session);
  }

  function flushDeletes(session, keepalive = false) {
    // Sign-out or closing the tab finishes pending deletes immediately.
    for (const [id, batch] of pendingDeletes) {
      clearTimeout(batch.timer);
      if (session && batch.session === session) {
        fetch(new URL(paperPath(id).slice(1), window.location.href), {
          method: "DELETE",
          headers: { Authorization: `Bearer ${session.token}` },
          credentials: "omit",
          keepalive,
        }).catch(() => {});
      }
    }
    pendingDeletes.clear();
    byId("toast").hidden = true;
  }

  window.addEventListener("pagehide", () => flushDeletes(state.session, true));

  // ----- Board drag and drop -----

  function dragStart(event, id) {
    if (state.layout !== "board") return;
    draggedId = id;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", id);
  }

  function makeDropTarget(section, status) {
    section.addEventListener("dragover", (event) => {
      if (!draggedId) return;
      event.preventDefault();
      section.classList.add("drop-target");
    });
    section.addEventListener("dragleave", (event) => {
      if (!section.contains(event.relatedTarget)) section.classList.remove("drop-target");
    });
    section.addEventListener("drop", (event) => {
      event.preventDefault();
      section.classList.remove("drop-target");
      const id = draggedId;
      draggedId = null;
      const card = state.cards.get(id);
      const paper = state.papers.get(id);
      if (!card || !paper || paper.status === status) return;
      card.status.value = status;
      card.status.dispatchEvent(new Event("change"));
    });
  }

  document.addEventListener("dragend", () => {
    draggedId = null;
    document.querySelectorAll(".drop-target").forEach((node) => node.classList.remove("drop-target"));
  });

  function setLayout(layout) {
    state.layout = layout;
    byId("layout-list").setAttribute("aria-pressed", String(layout === "list"));
    byId("layout-board").setAttribute("aria-pressed", String(layout === "board"));
    renderQueue();
  }

  byId("layout-list").addEventListener("click", () => setLayout("list"));
  byId("layout-board").addEventListener("click", () => setLayout("board"));

  // ----- Weekly reading chart -----

  const SVG = "http://www.w3.org/2000/svg";

  function svg(tag, attributes) {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
    return node;
  }

  function weekStart(date) {
    const day = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    day.setDate(day.getDate() - ((day.getDay() + 6) % 7));
    return day;
  }

  function renderActivity(papers) {
    const weeks = [];
    const thisWeek = weekStart(new Date());
    for (let back = 7; back >= 0; back -= 1) {
      const start = new Date(thisWeek);
      start.setDate(start.getDate() - back * 7);
      weeks.push({ start, count: 0 });
    }
    for (const paper of papers) {
      if (paper.status !== "read") continue;
      const finished = new Date(paper.read_at || paper.updated_at || paper.created_at);
      if (Number.isNaN(finished.getTime())) continue;
      const week = weeks.find((item, index) => finished >= item.start
        && (index === weeks.length - 1 || finished < weeks[index + 1].start));
      if (week) week.count += 1;
    }
    const total = weeks.reduce((sum, week) => sum + week.count, 0);
    byId("activity").hidden = papers.length === 0;
    byId("activity-total").textContent = `${total} in the last 8 weeks`;

    const width = 320;
    const height = 92;
    const top = 14;
    const bottom = 18;
    const slot = width / weeks.length;
    const barWidth = Math.min(22, slot - 8);
    const peak = Math.max(1, ...weeks.map((week) => week.count));
    const chart = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "activity-svg", role: "img",
      "aria-label": `Papers finished per week over the last 8 weeks: ${total} in total` });
    chart.append(svg("line", { x1: 0, x2: width, y1: height - bottom, y2: height - bottom, class: "activity-axis" }));
    weeks.forEach((week, index) => {
      const x = index * slot + (slot - barWidth) / 2;
      const label = week.start.toLocaleDateString([], { month: "short", day: "numeric" });
      const group = svg("g", { class: "activity-bar", tabindex: 0 });
      const tip = svg("title", {});
      tip.textContent = `Week of ${label}: ${week.count} paper${week.count === 1 ? "" : "s"} finished`;
      group.append(tip, svg("rect", { x: index * slot, y: 0, width: slot, height, class: "activity-hit" }));
      if (week.count) {
        const barHeight = Math.max(4, ((height - top - bottom) * week.count) / peak);
        const y = height - bottom - barHeight;
        // Rounded top, square base anchored on the axis.
        const r = Math.min(4, barWidth / 2, barHeight);
        group.append(svg("path", {
          class: "activity-fill",
          d: `M${x},${height - bottom} V${y + r} Q${x},${y} ${x + r},${y} H${x + barWidth - r} Q${x + barWidth},${y} ${x + barWidth},${y + r} V${height - bottom} Z`,
        }));
        if (week.count === peak || index === weeks.length - 1) {
          const value = svg("text", { x: x + barWidth / 2, y: y - 4, class: "activity-value", "text-anchor": "middle" });
          value.textContent = week.count;
          group.append(value);
        }
      }
      if (index % 2 === 1 || index === weeks.length - 1) {
        const tick = svg("text", { x: x + barWidth / 2, y: height - 4, class: "activity-tick", "text-anchor": "middle" });
        tick.textContent = index === weeks.length - 1 ? "This week" : label;
        group.append(tick);
      }
      chart.append(group);
    });
    byId("activity-chart").replaceChildren(chart);
    byId("activity-table").tBodies[0].replaceChildren(...weeks.map((week) => {
      const row = element("tr");
      row.append(element("td", "", week.start.toLocaleDateString()), element("td", "", String(week.count)));
      return row;
    }));
  }

  // ----- Lifecycle -----

  function afterRender(papers) {
    renderCollections(papers);
    renderBulkBar();
    renderActivity(papers);
    guideDesk.update();
  }

  function start(session) {
    void loadCollections(session);
  }

  function reset() {
    clearTimeout(searchTimer);
    searchNumber += 1;
    pendingDeletes.clear();
    byId("toast").hidden = true;
    byId("collection-bar").hidden = true;
    byId("collection-manager").hidden = true;
    byId("bulk-bar").hidden = true;
    byId("activity").hidden = true;
    byId("collection-name").value = "";
    setLayout("list");
  }

  return {
    start, reset, afterRender, search, searchActive, byRelevance, decorateCard, toggleSelected,
    scheduleDelete, isPendingDelete, flushDeletes, dragStart, makeDropTarget, collectionName,
    loadCollections,
  };
})();
