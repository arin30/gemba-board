// Gemba board enhancements. Every page works without this script: links, forms and
// disclosures are plain HTML. The script only adds conveniences on top of them.
"use strict";

// Escape closes the phone menu drawer, the help bubble or the account menu and puts focus back on its button.
document.addEventListener("keydown", (event) => {
  const open = document.querySelector(":is(.mobile-menu, .help-bubble, .profile)[open]");
  if (event.key === "Escape" && open) {
    open.open = false;
    open.querySelector("summary").focus();
  }
});

// A click outside the help bubble or the account menu closes it.
document.addEventListener("click", (event) => {
  const open = document.querySelector(":is(.help-bubble, .profile)[open]");
  if (open && !open.contains(event.target)) open.open = false;
});

// A save's receipt stays in view under the top bar (AF-008). The section the save returned to lands
// just below the receipt, however tall the receipt is (AF-154); without script, a fixed 5rem allows for it.
const receipt = document.querySelector("main > .receipt");
if (receipt) {
  document.documentElement.style.scrollPaddingTop = `${parseFloat(getComputedStyle(receipt).top) + receipt.offsetHeight + 8}px`;
  if (location.hash) document.getElementById(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView();
}

// The help bubble (U-93) shows its answers in its own panel. It asks the board for the Help sections that match
// the question. Without script, or when the board does not answer, its form opens the Help page instead.
const bubble = document.querySelector(".help-bubble");
bubble?.addEventListener("toggle", () => {
  if (bubble.open) bubble.querySelector("input").focus();
});
bubble?.querySelector("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = new URLSearchParams(new FormData(event.target));
  const response = await fetch("/api/help/search?" + question, { credentials: "same-origin" }).catch(() => null);
  if (!response?.ok || response.redirected) return (location.href = "/help?" + question);
  const found = bubble.querySelector(".help-found");
  const answers = (await response.json()).answers.slice(0, 3); // the panel is small
  if (!answers.length) {
    const none = document.createElement("p");
    none.className = "empty";
    none.textContent = "No section matches those words. Try other words, or open all Help topics.";
    return found.replaceChildren(none);
  }
  const list = document.createElement("ol");
  for (const answer of answers) {
    const link = document.createElement("a");
    link.href = "/help#" + answer.id;
    link.textContent = answer.title;
    const summary = document.createElement("span");
    summary.className = "meta";
    summary.textContent = answer.summary;
    list.appendChild(document.createElement("li")).append(link, " ", summary);
  }
  found.replaceChildren(list);
});

// Phone tables read as stacked cards (console_style.html). Each cell gets its column's name in
// data-label, from the header row: the thead row, or a first row made only of header cells.
// Explicit roles keep the table structure for screen readers once the cells are restyled as blocks.
for (const table of document.querySelectorAll("main table")) {
  const first = table.rows[0];
  const header = table.tHead ? table.tHead.rows[0] : first;
  if (!header || [...header.cells].some((cell) => cell.tagName !== "TH")) continue;
  const labels = [];
  for (const cell of header.cells) {
    for (let span = 0; span < cell.colSpan; span++) labels.push(cell.textContent.trim());
  }
  table.setAttribute("role", "table");
  for (const group of table.querySelectorAll(":scope > thead, :scope > tbody, :scope > tfoot")) group.setAttribute("role", "rowgroup");
  for (const row of table.rows) {
    row.setAttribute("role", "row");
    let column = 0;
    for (const cell of row.cells) {
      if (row === header) cell.setAttribute("role", "columnheader");
      else if (cell.tagName === "TH") cell.setAttribute("role", "rowheader");
      else cell.setAttribute("role", "cell");
      if (row !== header && labels[column]) cell.dataset.label = labels[column];
      column += cell.colSpan;
    }
  }
  table.classList.add("cards");
}

// Desktop: a button at the start of the top bar collapses the sidebar to the icon rail (console_style.html).
// The choice is kept in a cookie, so the server renders the next page the same way (board.py).
// The icon is the Atlassian Design System "sidebar collapse" icon (see THIRD_PARTY_NOTICES.md).
const app = document.querySelector(".app");
const brand = document.querySelector(".brand");
if (app && brand) {
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "rail-toggle";
  toggle.innerHTML = '<svg class="icon" aria-hidden="true" focusable="false" viewBox="0 0 16 16" width="16" height="16"><path d="M2 2.5a.5.5 0 0 0-.5.5v10a.5.5 0 0 0 .5.5h2v-11zm3.5 0v11H14a.5.5 0 0 0 .5-.5V3a.5.5 0 0 0-.5-.5zM0 3a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H2a2 2 0 0 1-2-2zm7.97 4.47 2.5-2.5 1.06 1.06L9.56 8l1.97 1.97-1.06 1.06-2.5-2.5a.75.75 0 0 1 0-1.06" fill-rule="evenodd"/></svg><span class="sr"></span>';
  const name = () => {
    toggle.title = app.classList.contains("rail-collapsed") ? "Expand sidebar" : "Collapse sidebar";
    toggle.querySelector(".sr").textContent = toggle.title;
  };
  toggle.addEventListener("click", () => {
    const collapsed = app.classList.toggle("rail-collapsed");
    document.cookie = `gemba_rail=${collapsed ? "collapsed" : "open"}; path=/; max-age=31536000; samesite=strict`;
    name();
  });
  name();
  brand.before(toggle);
}

// Disclosure sections in the page remember whether the reader left them open or closed,
// per page and summary text. The phone menu drawer is outside main and always starts closed.
// A save's receipt (?saved=, &action=, &undo=) and the counts after " · " in a summary change
// with each save, so neither is part of the key: a section stays as left after saving (F-21, F-24).
const pageQuery = new URLSearchParams(location.search);
for (const name of ["saved", "action", "undo"]) pageQuery.delete(name);
function rememberOpen(details) {
  const label = details.querySelector("summary")?.textContent.trim().split(" · ")[0];
  const key = `gemba-open:${location.pathname}?${pageQuery}:${label}`;
  const saved = localStorage.getItem(key);
  if (saved !== null) details.open = saved === "open";
  details.addEventListener("toggle", () => localStorage.setItem(key, details.open ? "open" : "closed"));
}
for (const details of document.querySelectorAll("main details")) rememberOpen(details);

// Leaving a page after typing into a form that has not been sent asks first. Sending clears it.
let unsaved = false;
document.addEventListener("input", (event) => {
  if (event.target.closest("main form[method=post i]")) unsaved = true;
});
window.addEventListener("beforeunload", (event) => {
  if (unsaved) event.preventDefault();
});

// A form being sent shows it at once: its button reads "Saving…" and a second press is ignored
// until the board answers with its receipt (F-27). The button is not disabled, because a disabled
// button would not send its own name and value (for example Grant or Keep).
document.addEventListener("submit", (event) => {
  unsaved = false;
  const form = event.target;
  if (form.method !== "post") return;
  // An offline browser cannot reach the board (D-N23): the form is not sent and says that what was typed is only
  // in this tab. Without script the browser shows its own error instead.
  if (!navigator.onLine) {
    event.preventDefault();
    unsaved = true;
    if (!form.querySelector(".offline")) form.insertAdjacentHTML("afterbegin", '<p role="alert" class="offline">Not sent: this browser is offline. What you typed is only in this tab, not on the board, until you send it again.</p>');
    return;
  }
  if (form.dataset.pending) return event.preventDefault();
  form.dataset.pending = "true";
  const button = event.submitter;
  if (button?.tagName === "BUTTON") {
    button.dataset.label = button.textContent;
    button.textContent = "Saving…";
    button.setAttribute("aria-disabled", "true");
  }
});
// Back to a page the browser kept in memory: its forms can be sent again.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  for (const form of document.querySelectorAll("form[data-pending]")) delete form.dataset.pending;
  for (const button of document.querySelectorAll("button[data-label]")) {
    button.textContent = button.dataset.label;
    button.removeAttribute("aria-disabled");
  }
});
