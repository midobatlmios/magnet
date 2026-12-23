// The keys of the inbox (spec 8.1) and of the accuracy sample. Every page also works without this file.
"use strict";

document.documentElement.classList.add("js");

const csrf = document.querySelector("meta[name=csrf]").content;
const list = document.getElementById("items");
const bulk = document.getElementById("bulk");
let last = sessionStorage.getItem("last"); // where the last answer can be changed, also after a reload

function say(text, kind) {
  const box = document.getElementById("message");
  box.className = "toast"; // over the page: the list must not jump
  box.replaceChildren();
  if (!text) return;
  const p = document.createElement("p");
  p.className = "notice " + kind;
  p.textContent = text;
  box.append(p);
}

async function send(form, button) {
  const data = new URLSearchParams(new FormData(form, button));
  const url = button && button.hasAttribute("formaction") ? button.formAction : form.action;
  try {
    const answer = await fetch(url, {
      method: "POST", body: data, headers: { "accept": "application/json", "x-csrf-token": csrf },
    });
    if (answer.headers.get("content-type").startsWith("application/json")) return await answer.json();
    return { ok: false, text: await answer.text() };
  } catch {
    return { ok: false, text: "Magnet does not answer. Is it running?" };
  }
}

// ---- a list of files to answer

const box = (row) => row.querySelector("input[form=bulk]"); // none in the sample: one answer per file
const rows = () => list ? [...list.querySelectorAll(".item:not([hidden])")] : [];
const current = () => document.querySelector(".item.current:not([hidden])");
const picked = () => rows().filter((row) => box(row)?.checked);
const size = (some) => some.reduce((n, row) => n + Number(row.dataset.files), 0);
const members = (row) => [...row.querySelectorAll(".members input")]; // the files of a group
const pick = (row, on) => { if (box(row)) box(row).checked = on; };

function go(row) {
  if (!row) return;
  document.querySelectorAll(".item.current").forEach((other) => other.classList.remove("current"));
  row.classList.add("current");
  row.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
}

function move(step) {
  const all = rows();
  const at = all.indexOf(current());
  go(all[Math.min(all.length - 1, Math.max(0, at + step))]);
}

function showPicked() {
  if (!bulk) return;
  const n = size(picked());
  bulk.hidden = n === 0;
  list.classList.toggle("picking", n > 0);
  document.getElementById("keys").hidden = n > 0;
  document.getElementById("selected").textContent = n === 1 ? "1 file:" : n + " files:";
}

function count(answered, change) {
  const add = (id, n) => {
    const place = document.getElementById(id);
    if (place) place.textContent = Number(place.textContent.replace(/\D/g, "")) + n;
  };
  const all = size(answered);
  const guesses = answered.reduce((n, row) => n + Number(row.dataset.guess), 0);
  add("guess", change * guesses);
  add("other", change * (all - guesses));
  add("left", change * all);
  if ("waiting" in list.dataset) add("waiting", change * all);
}

let running = 0;
async function answer(form, button, answered) {
  // The next file is there at once; a refused answer brings the file back.
  const all = rows();
  const after = all.slice(all.indexOf(answered[answered.length - 1]) + 1).find((r) => !answered.includes(r));
  const next = answered.includes(current()) ? after || all.filter((r) => !answered.includes(r)).pop() : null;
  const partly = answered.some((row) => members(row).some((m) => !m.checked));
  const sent = send(form, button);
  answered.forEach((row) => {
    row.hidden = true;
    pick(row, false);
  });
  count(answered, -1);
  showPicked();
  go(next);
  running += 1;
  const result = await sent;
  running -= 1;
  if (result.ok) {
    last = answered.length === 1 && answered[0].dataset.file ? "/files/" + answered[0].dataset.file : result.again || last;
    if (last) sessionStorage.setItem("last", last);
    say(result.text, "done");
  } else {
    answered.forEach((row) => { row.hidden = false; });
    count(answered, 1);
    say(result.text, "problem");
    go(answered[0]);
  }
  if (running) return;
  if (result.ok && list.dataset.then) location.href = list.dataset.then;
  else if (rows().length === 0 || (result.ok && partly)) location.reload(); // what was unticked still waits
}

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (bulk && form === bulk) {
    event.preventDefault();
    if (picked().length) answer(form, event.submitter, picked());
  } else if (list && "answer" in form.dataset) {
    event.preventDefault();
    answer(form, event.submitter, [form.closest(".item")]);
  } else if (form.getAttribute("action").endsWith("/open")) {
    event.preventDefault();
    const result = await send(form, event.submitter);
    say(result.text, "problem");
  } else if (form.dataset.sure && !window.confirm(form.dataset.sure)) {
    event.preventDefault();
  }
});

document.addEventListener("change", (event) => {
  if (event.target.matches("select[data-go]")) event.target.form.requestSubmit();
});

if (list) {
  showPicked();
  go(rows()[0]);
  list.addEventListener("click", (event) => go(event.target.closest(".item")));
  list.addEventListener("change", (event) => {
    const row = event.target.closest(".item");
    // The box of a group stands for its ticked files.
    if (event.target.matches(".members input") && box(row)) {
      box(row).value = members(row).filter((m) => m.checked).map((m) => m.value).join(" ");
    }
    showPicked();
  });
}

document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.altKey || event.metaKey) return;
  const inside = event.target;
  if (inside.matches("textarea, select, input:not([type=checkbox])")) return;
  // By place for the digits: on a French keyboard they need Shift.
  const digit = /^(?:Digit|Numpad)([1-9])$/.exec(event.code);
  const key = digit ? digit[1] : event.key.toLowerCase();
  const row = current();
  const act = {
    j: () => move(1), arrowdown: () => move(1), k: () => move(-1), arrowup: () => move(-1),
    a: () => {
      const on = picked().length < rows().length;
      rows().forEach((r) => pick(r, on));
      showPicked();
    },
    " ": () => { box(row)?.click(); },
    enter: () => { const why = row.querySelector("details"); why.open = !why.open; },
    escape: () => { rows().forEach((r) => pick(r, false)); showPicked(); },
    z: () => { if (last) location.href = last; },
  };
  if (list && row && Object.hasOwn(act, key)) {
    if ((key === "enter" || key === " ") && inside.matches("a, button, summary, input")) return;
    event.preventDefault();
    if (!event.repeat || key === "j" || key === "k" || key.startsWith("arrow")) act[key]();
    return;
  }
  if (event.repeat || !row) return; // a key held down must not answer the next file too
  const place = list && picked().length && key !== "o" ? bulk : row;
  const button = place.querySelector('[data-key="' + CSS.escape(key) + '"]');
  if (button) {
    event.preventDefault();
    button.click();
  }
});
