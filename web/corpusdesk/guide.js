"use strict";

// Getting-started checklist, help dialog, and keyboard shortcuts. Progress flags live in
// localStorage per username; they hold no paper data or credentials.
const guideDesk = (() => {
  const help = byId("help-dialog");
  let flags = {};

  const steps = [
    { id: "save", text: "Save your first paper from a Crossref search or a DOI.", action: "Find papers",
      done: (papers) => papers.length > 0, go: () => byId("discovery-input").focus() },
    { id: "details", text: "Open a paper's Details to see its abstract, citations, and links.", action: "Show me",
      done: () => flags.details, go: () => document.querySelector(".paper-controls .button-primary")?.focus() },
    { id: "organize", text: "Tag a paper or add it to a collection.", action: "Show me",
      done: (papers) => papers.some((paper) => paperTags(paper).length || paperCollections(paper).length),
      go: () => byId("collection-name").focus() },
    { id: "progress", text: "Move a paper to Reading or Read, in the list or on the board.", action: "Open board",
      done: (papers) => papers.some((paper) => paper.status !== "to_read"), go: () => byId("layout-board").click() },
    { id: "search", text: "Search your library: it looks inside abstracts, notes, and summaries.", action: "Search",
      done: () => flags.searched, go: () => byId("queue-filter").focus() },
  ];

  function storageKey() {
    return state.session ? `corpusdesk-guide:${state.session.username}` : null;
  }

  function load() {
    try {
      flags = JSON.parse(localStorage.getItem(storageKey()) || "{}") || {};
    } catch {
      flags = {};
    }
  }

  function save() {
    try {
      if (storageKey()) localStorage.setItem(storageKey(), JSON.stringify(flags));
    } catch {
      // Storage can be unavailable in private windows; the checklist still works for this visit.
    }
  }

  function mark(flag) {
    if (!state.session || flags[flag]) return;
    flags[flag] = true;
    save();
    update();
  }

  function update() {
    const guide = byId("guide");
    if (!state.session) {
      guide.hidden = true;
      return;
    }
    const papers = [...state.papers.values()];
    const done = steps.map((step) => Boolean(step.done(papers)));
    const count = done.filter(Boolean).length;
    guide.hidden = Boolean(flags.dismissed) || count === steps.length;
    byId("guide-reopen").hidden = !flags.dismissed;
    byId("guide-progress").textContent = `${count} of ${steps.length} done. Each step shows one part of CorpusDesk.`;
    byId("guide-steps").replaceChildren(...steps.map((step, index) => {
      const item = element("li", done[index] ? "is-done" : "");
      const mark = element("span", "guide-mark", done[index] ? "✓" : String(index + 1));
      mark.setAttribute("aria-hidden", "true");
      item.append(mark, element("span", "guide-text", step.text));
      if (done[index]) {
        item.append(element("span", "visually-hidden", " Done."));
      } else {
        const go = button(step.action, "text-button");
        go.addEventListener("click", step.go);
        item.append(go);
      }
      return item;
    }));
  }

  byId("guide-dismiss").addEventListener("click", () => {
    flags.dismissed = true;
    save();
    update();
    byId("help-toggle").focus();
  });

  byId("guide-reopen").addEventListener("click", () => {
    flags.dismissed = false;
    save();
    help.close();
    update();
    byId("guide").scrollIntoView({ block: "center" });
  });

  byId("help-toggle").addEventListener("click", () => help.showModal());
  byId("help-close").addEventListener("click", () => help.close());
  help.addEventListener("click", (event) => {
    if (event.target === help) help.close();
  });

  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.closest?.("input, textarea, select, [contenteditable='true']")) return;
    if (document.querySelector("dialog[open]")) return;
    if (event.key === "?") {
      event.preventDefault();
      help.showModal();
    } else if (!state.session) {
      return;
    } else if (event.key === "f" || event.key === "F") {
      if (byId("queue-tools").hidden) return;
      event.preventDefault();
      byId("queue-filter").focus();
    } else if (event.key === "b" || event.key === "B") {
      if (byId("queue-tools").hidden) return;
      event.preventDefault();
      byId(state.layout === "board" ? "layout-list" : "layout-board").click();
    }
  });

  function start() {
    load();
    update();
  }

  function reset() {
    flags = {};
    byId("guide").hidden = true;
    byId("guide-reopen").hidden = true;
  }

  return { start, reset, update, mark };
})();
