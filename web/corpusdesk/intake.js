"use strict";

const intakeDesk = (() => {
  const journalLookup = byId("journal-lookup-form");
  const journalForm = byId("journal-screen-form");
  const shortlistForm = byId("shortlist-form");
  const forms = [journalLookup, journalForm, shortlistForm];
  const fields = forms.map((form) => form.querySelector("fieldset"));
  const journalMatch = byId("journal-match");
  const preview = byId("intake-preview");
  const previewTitle = byId("intake-title");
  const previewFeedback = byId("intake-feedback");
  const saveButton = byId("intake-save");
  const saveFeedback = byId("intake-save-feedback");
  const candidates = byId("intake-candidates");
  const errors = byId("intake-errors");
  let rows = [];
  let busy = false;

  function updateControls() {
    fields.forEach((fieldset) => { fieldset.disabled = busy; });
    let selected = 0;
    for (const row of rows) {
      row.checkbox.disabled = busy || row.saved;
      if (row.checkbox.checked) selected += 1;
    }
    const selection = byId("intake-selection");
    const count = `${selected} selected`;
    if (selection.textContent !== count) selection.textContent = count;
    saveButton.disabled = busy || selected === 0;
  }

  async function run(control, feedback, pending, action) {
    const session = state.session;
    if (!session || busy) return;
    busy = true;
    updateControls();
    message(feedback, pending);
    let focusTarget = control;
    try {
      focusTarget = await action(session) ?? control;
    } catch (error) {
      if (isCurrent(session)) message(feedback, error.message, "error");
    } finally {
      if (isCurrent(session)) {
        busy = false;
        updateControls();
        if (document.activeElement === control || document.activeElement === document.body) {
          focusTarget.focus();
        }
      }
    }
  }

  function clearPreview() {
    rows = [];
    candidates.replaceChildren();
    errors.replaceChildren();
    errors.hidden = true;
    preview.hidden = true;
    byId("intake-actions").hidden = true;
    message(previewFeedback);
    message(saveFeedback);
  }

  function reset() {
    busy = false;
    forms.forEach((form) => form.reset());
    byId("journal-screen").open = false;
    byId("doi-shortlist").open = false;
    journalMatch.replaceChildren();
    journalForm.hidden = true;
    for (const id of ["journal-feedback", "journal-screen-feedback", "shortlist-feedback"]) {
      message(byId(id));
    }
    clearPreview();
    updateControls();
  }

  journalLookup.addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = byId("journal-query").value.trim();
    const feedback = byId("journal-feedback");
    if (!query) {
      message(feedback, "Enter a journal title.", "error");
      return;
    }
    await run(byId("journal-search"), feedback, "Finding journals in Crossref…", async (session) => {
      journalForm.hidden = true;
      journalMatch.replaceChildren();
      message(byId("journal-screen-feedback"));
      const params = new URLSearchParams({ q: query });
      const { data } = await api("GET", `/api/journals?${params}`, { session });
      if (!isCurrent(session)) return;
      for (const { title, issn, publisher } of data.items) {
        const option = element("option", "", [title, issn, publisher].filter(Boolean).join(" · "));
        option.value = issn;
        journalMatch.append(option);
      }
      if (!journalMatch.options.length) {
        message(feedback, "No journals matched. Try another title.");
        return;
      }
      const prompt = element("option", "", "Choose a journal and ISSN");
      prompt.value = "";
      journalMatch.prepend(prompt);
      journalMatch.value = "";
      journalForm.hidden = false;
      message(feedback, "Choose the ISSN you want to screen.");
      return journalMatch;
    });
  });

  journalForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const issn = journalMatch.value;
    if (!issn) return;
    const feedback = byId("journal-screen-feedback");
    const from = byId("journal-from").value;
    const to = byId("journal-to").value;
    if (from && to && from > to) {
      message(feedback, "The start date must be on or before the end date.", "error");
      return;
    }
    message(feedback);
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries({
      q: byId("journal-topic").value.trim(),
      from,
      to,
      exclude: byId("journal-exclude").value.trim(),
    })) {
      if (value) params.set(key, value);
    }
    const query = params.toString();
    const path = `/api/journals/${encodeURIComponent(issn)}/works`;
    const journal = journalMatch.selectedOptions[0].textContent;
    await showCandidates(byId("journal-submit"), "Journal candidates", async (session) => {
      const { data } = await api("GET", query ? `${path}?${query}` : path, { session });
      return { ...data, source: journal };
    });
  });

  shortlistForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const feedback = byId("shortlist-feedback");
    const dois = byId("shortlist-dois").value.split("\n").map((line) => line.trim()).filter(Boolean);
    if (dois.length < 1 || dois.length > 10) {
      message(feedback, "Enter between 1 and 10 DOI entries, one per line.", "error");
      return;
    }
    message(feedback);
    await showCandidates(byId("shortlist-preview"), "DOI shortlist candidates", async (session) => {
      const { data } = await api("POST", "/api/papers/preview", { body: { dois }, session });
      return data;
    });
  });

  async function showCandidates(control, title, load) {
    if (busy || !state.session) return;
    clearPreview();
    previewTitle.textContent = title;
    preview.hidden = false;
    await run(control, previewFeedback, "Checking Crossref…", async (session) => {
      const { items, source, duplicates = 0, errors: failures = [] } = await load(session);
      if (!isCurrent(session)) return;
      rows = items.map(createCandidate);
      candidates.replaceChildren(...rows.map((row) => row.item));
      errors.replaceChildren(...failures.map(({ input, error }) => {
        const item = element("li", "message", `${input} — ${error}`);
        item.dataset.tone = "error";
        return item;
      }));
      errors.hidden = failures.length === 0;
      byId("intake-actions").hidden = rows.length === 0;
      const count = rows.length
        ? `${rows.length} candidate${rows.length === 1 ? "" : "s"} from Crossref.`
        : "No candidates found in Crossref.";
      const duplicateNote = duplicates
        ? `${duplicates} duplicate entr${duplicates === 1 ? "y" : "ies"} skipped.`
        : "";
      message(previewFeedback, [source, [count, duplicateNote].filter(Boolean).join(" ")].filter(Boolean).join(" · "));
      return previewTitle;
    });
  }

  function createCandidate(paper, index) {
    const item = element("li", "intake-candidate");
    const checkbox = element("input");
    checkbox.id = `intake-choice-${index}`;
    checkbox.type = "checkbox";
    checkbox.addEventListener("change", updateControls);

    const title = element("label", "", displayTitle(paper));
    title.htmlFor = checkbox.id;
    const authors = Array.isArray(paper.authors) ? paper.authors.filter(Boolean) : [];
    const names = authors.slice(0, 3).join(", ") + (authors.length > 3 ? " et al." : "");
    const metadata = [names, paper.year, paper.journal].filter(Boolean).join(" · ");
    const note = element("p", "message");
    note.id = `intake-row-status-${index}`;
    checkbox.setAttribute("aria-describedby", note.id);
    if ([...state.papers.values()].some((saved) => saved.doi === paper.doi)) {
      message(note, "Already in your queue.", "success");
    }
    const content = element("div");
    content.append(title, element("p", "paper-meta", metadata), doiLink(paper.doi), note);
    item.append(checkbox, content);
    return { item, checkbox, note, doi: paper.doi, saved: false };
  }

  saveButton.addEventListener("click", async () => {
    const selected = rows.filter((row) => row.checkbox.checked && !row.saved);
    if (selected.length === 0) return;
    await run(saveButton, saveFeedback, "Saving selected papers…", async (session) => {
      for (const row of selected) {
        message(row.note, "Saving…");
        try {
          const status = await saveDoi(row.doi, session);
          if (!isCurrent(session)) return;
          row.saved = true;
          row.checkbox.checked = false;
          message(row.note, status === 201 ? "Saved to To read." : "Already in your queue.", "success");
        } catch (error) {
          if (!isCurrent(session)) return;
          message(row.note, error.message, "error");
        }
      }
      const failed = selected.filter((row) => !row.saved);
      if (failed.length < selected.length) {
        renderResults();
        void refreshStats(session);
      }
      if (failed.length) {
        const count = failed.length === 1 ? "1 paper could not be saved." : `${failed.length} papers could not be saved.`;
        message(saveFeedback, `${count} Choose Save selected to retry.`, "error");
      } else {
        message(saveFeedback, "Selected papers are in your reading queue.", "success");
      }
      return saveFeedback;
    });
  });

  return { reset };
})();
