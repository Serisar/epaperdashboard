// Familienkalender: month and list view on top of Radicale (CalDAV).

import { Dav, AuthError, ConflictError } from "./dav.js";
import { addDays, buildCalendar, updateCalendar, veventBlocks, parseEvent, zonedToUtc, TZ,
  importItems, relevantFrom } from "./ical.js";
import { USERS } from "./config.js";

const TAGS = Object.fromEntries(USERS.map((u) => [u.user, u.tag]));
const WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
const WD_LONG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"];
const MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
  "September", "Oktober", "November", "Dezember"];
const LIST_DAYS = 60;
const MAX_CHIPS = 4;

const $ = (s) => document.querySelector(s);
const pad = (n) => String(n).padStart(2, "0");

/** Small DOM builder; text is always inserted as text, never as HTML. */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// ------------------------------------------------------------------ dates (local time)

const isoOf = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const dateOf = (iso) => { const [y, m, d] = iso.split("-").map(Number); return new Date(y, m - 1, d); };
const todayIso = () => isoOf(new Date());
const fmtTime = (ms) => { const d = new Date(ms); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
const weekday = (iso) => (dateOf(iso).getDay() + 6) % 7;   // Monday = 0
const longDate = (iso) => { const d = dateOf(iso); return `${WD_LONG[weekday(iso)]}, ${d.getDate()}. ${MONTHS[d.getMonth()]}`; };

/** The local days an event touches, as ISO dates. */
function daysOf(ev) {
  let first, last;
  if (ev.allDay) {
    first = ev.start.date;
    last = addDays(ev.end.date, -1);
  } else {
    first = isoOf(new Date(ev.start.ms));
    last = isoOf(new Date(Math.max(ev.start.ms, ev.end.ms - 1)));
  }
  if (last < first) last = first;
  const out = [];
  for (let d = first; d <= last && out.length < 400; d = addDays(d, 1)) out.push(d);
  return out;
}

/** Time label of an event on one of its days. */
function timeLabel(ev, day) {
  const days = daysOf(ev);
  if (ev.allDay) return days.length > 1 ? `Tag ${days.indexOf(day) + 1}/${days.length}` : "ganztägig";
  if (days.length === 1) return `${fmtTime(ev.start.ms)}–${fmtTime(ev.end.ms)}`;
  if (day === days[0]) return `ab ${fmtTime(ev.start.ms)}`;
  if (day === days[days.length - 1]) return `bis ${fmtTime(ev.end.ms)}`;
  return "ganztägig";
}

const isBirthday = (ev) => ev.cal.key === "geburtstage";
// "privat" (shown to both) and "vertraulich" (only for its owner) belong to the
// logged-in user; the partner's calendar is linked in under the partner's name
const calTag = (cal) => (cal.key === "privat" || cal.key === "vertraulich"
  ? TAGS[state.dav.user] : TAGS[cal.key] || null);
const tagOf = (ev) => calTag(ev.cal);

function titleOf(ev, day) {
  if (isBirthday(ev) && ev.birthYear) return `${ev.summary} (${dateOf(day).getFullYear() - ev.birthYear})`;
  return ev.summary || "(ohne Titel)";
}

function sortKey(ev) {
  return [isBirthday(ev) ? 0 : ev.allDay ? 1 : 2, ev.allDay ? 0 : ev.start.ms];
}
const bySort = (a, b) => { const x = sortKey(a), y = sortKey(b); return x[0] - y[0] || x[1] - y[1]; };

// ------------------------------------------------------------------ state

const state = {
  dav: null,
  cals: [],
  hidden: new Set(JSON.parse(localStorage.getItem("hiddenCals") || "[]")),
  view: localStorage.getItem("view") || (matchMedia("(max-width: 700px)").matches ? "list" : "month"),
  cursor: todayIso(),          // a day inside the shown month / first day of the list
  events: [],
  loadSeq: 0,
};

function range() {
  if (state.view === "list") return [state.cursor, addDays(state.cursor, LIST_DAYS)];
  const first = dateOf(state.cursor.slice(0, 8) + "01");
  const start = addDays(isoOf(first), -weekday(isoOf(first)));
  return [start, addDays(start, 42)];
}

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("error", isError);
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, isError ? 7000 : 3000);
}

// ------------------------------------------------------------------ login

function storedLogin() {
  const raw = sessionStorage.getItem("login") || localStorage.getItem("login");
  try { return raw ? JSON.parse(raw) : null; } catch { return null; }
}

async function start(login) {
  const dav = new Dav(login.user, login.password);
  state.cals = await dav.calendars();       // throws AuthError on a wrong password
  state.dav = dav;
  $("#login").hidden = true;
  $("#app").hidden = false;
  render();
  await load();
}

async function onLogin(e) {
  e.preventDefault();
  const f = e.target;
  const login = { user: f.user.value, password: f.password.value };
  $("#login-error").hidden = true;
  try {
    await start(login);
    (f.remember.checked ? localStorage : sessionStorage).setItem("login", JSON.stringify(login));
    f.password.value = "";
  } catch (err) {
    $("#login-error").textContent = err instanceof AuthError ? err.message : `Server nicht erreichbar (${err.message})`;
    $("#login-error").hidden = false;
  }
}

function logout() {
  sessionStorage.removeItem("login");
  localStorage.removeItem("login");
  location.reload();
}

// ------------------------------------------------------------------ loading

async function load() {
  const seq = ++state.loadSeq;
  const [from, to] = range();
  const fromMs = dateOf(from).getTime(), toMs = dateOf(to).getTime();
  const visible = state.cals.filter((c) => !state.hidden.has(c.href));
  try {
    const lists = await Promise.all(visible.map((c) => state.dav.events(c, fromMs, toMs)));
    if (seq !== state.loadSeq) return;     // a newer load is under way
    state.events = lists.flat();
    render();
  } catch (err) {
    if (err instanceof AuthError) return logout();
    toast(`Laden fehlgeschlagen: ${err.message}`, true);
  }
}

// ------------------------------------------------------------------ rendering

function eventsByDay() {
  const map = new Map();
  for (const ev of state.events) {
    for (const d of daysOf(ev)) {
      if (!map.has(d)) map.set(d, []);
      map.get(d).push(ev);
    }
  }
  for (const list of map.values()) list.sort(bySort);
  return map;
}

function render() {
  const d = dateOf(state.cursor);
  $("#title").textContent = state.view === "month"
    ? `${MONTHS[d.getMonth()]} ${d.getFullYear()}`
    : `ab ${d.getDate()}. ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
  for (const b of document.querySelectorAll(".seg button")) b.classList.toggle("active", b.dataset.view === state.view);
  renderLegend();
  const main = $("#main");
  main.replaceChildren(state.view === "month" ? renderMonth() : renderList());
}

function renderLegend() {
  $("#legend").replaceChildren(...state.cals.map((c) => {
    const off = state.hidden.has(c.href);
    const tag = calTag(c);
    return h("button", {
      class: "legend-item" + (off ? " off" : ""), "aria-pressed": String(!off),
      title: off ? "Einblenden" : "Ausblenden",
      onclick: () => {
        off ? state.hidden.delete(c.href) : state.hidden.add(c.href);
        localStorage.setItem("hiddenCals", JSON.stringify([...state.hidden]));
        load();
        renderLegend();
      },
    }, swatch(c.color), c.name, tag ? h("span", { class: "tag" }, tag) : null,
    c.key === "vertraulich" ? " · nur für dich" : null, c.writable ? null : " (nur lesen)");
  }));
}

function swatch(color) {
  const s = h("span", { class: "swatch" });
  s.style.background = color;
  return s;
}

function chip(ev, day) {
  const el = h("button", { class: "chip" + (ev.allDay ? " allday" : ""), title: `${timeLabel(ev, day)} ${titleOf(ev, day)}`,
    onclick: (e) => { e.stopPropagation(); openEditor(ev); } },
  ev.allDay ? null : h("span", { class: "time" }, timeLabel(ev, day).replace(/–.*/, "")),
  isBirthday(ev) ? "🎂 " : null,
  h("span", { class: "label" }, titleOf(ev, day)),
  tagOf(ev) ? h("span", { class: "tag" }, tagOf(ev)) : null);
  el.style.setProperty("--cal", ev.cal.color);
  return el;
}

function renderMonth() {
  const [from] = range();
  const byDay = eventsByDay();
  const month = dateOf(state.cursor).getMonth();
  const grid = h("div", { class: "month" }, WD.map((w) => h("div", { class: "wd" }, w)));
  for (let i = 0; i < 42; i++) {
    const day = addDays(from, i);
    const list = byDay.get(day) || [];
    const cell = h("div", {
      class: ["cell", dateOf(day).getMonth() !== month && "other", day === todayIso() && "today",
        weekday(day) >= 5 && "weekend"].filter(Boolean).join(" "),
      onclick: () => openEditor(null, day),
      title: `Neuer Termin am ${longDate(day)}`,
    }, h("div", { class: "num" }, dateOf(day).getDate()));
    const chips = h("div", { class: "chips" }, list.slice(0, MAX_CHIPS).map((ev) => chip(ev, day)));
    if (list.length > MAX_CHIPS) {
      chips.append(h("button", { class: "more", onclick: (e) => { e.stopPropagation(); showList(day); } },
        `+ ${list.length - MAX_CHIPS} weitere`));
    }
    cell.append(chips);
    grid.append(cell);
  }
  return grid;
}

function renderList() {
  const [from, to] = range();
  const byDay = eventsByDay();
  const wrap = h("div", { class: "list" });
  let any = false;
  for (let day = from; day < to; day = addDays(day, 1)) {
    const list = byDay.get(day);
    if (!list) continue;
    any = true;
    wrap.append(h("section", { class: "day" + (day === todayIso() ? " today" : "") },
      h("h3", {}, day === todayIso() ? `Heute · ${longDate(day)}` : longDate(day)),
      list.map((ev) => {
        const row = h("button", { class: "item", onclick: () => openEditor(ev) },
          h("span", { class: "when" }, timeLabel(ev, day)),
          h("span", { class: "what" },
            h("span", { class: "label" }, isBirthday(ev) ? "🎂 " : "", titleOf(ev, day)),
            ev.location ? h("span", { class: "where" }, ev.location) : null),
          tagOf(ev) ? h("span", { class: "tag" }, tagOf(ev)) : null);
        row.style.setProperty("--cal", ev.cal.color);
        return row;
      })));
  }
  if (!any) wrap.append(h("p", { class: "empty" }, `Keine Termine in den nächsten ${LIST_DAYS} Tagen.`));
  return wrap;
}

function showList(day) {
  state.view = "list";
  state.cursor = day;
  localStorage.setItem("view", "list");
  render();
  load();
}

// ------------------------------------------------------------------ editor

let editing = null;   // { href, etag, text, cal, master } for an existing event

const form = () => $("#editor-form");

function setMode() {
  const f = form();
  const cal = state.cals.find((c) => c.href === f.cal.value);
  const birthday = cal?.key === "geburtstage";
  f.classList.toggle("birthday", birthday);
  const allDay = birthday || f.allDay.checked;
  f.startTime.hidden = f.endTime.hidden = allDay;
  f.startTime.parentElement.classList.toggle("hidden", allDay);
  f.endTime.parentElement.classList.toggle("hidden", allDay);
  f.querySelector(".lbl-start").textContent = birthday ? "Datum" : "Beginn";
}

function fillForm(ev, cal) {
  const f = form();
  f.reset();
  f.cal.replaceChildren(...state.cals.filter((c) => c.writable || c === cal)
    .map((c) => h("option", { value: c.href }, c.name + (calTag(c) ? ` (${calTag(c)})` : ""))));
  f.cal.value = cal.href;
  f.summary.value = ev.summary || "";
  f.location.value = ev.location || "";
  f.description.value = ev.description || "";
  f.allDay.checked = ev.allDay;
  f.birthYear.value = ev.birthYear || "";
  if (ev.allDay) {
    f.startDate.value = ev.start.date;
    f.endDate.value = addDays(ev.end.date, -1);
    f.startTime.value = "09:00";
    f.endTime.value = "10:00";
  } else {
    const s = new Date(ev.start.ms), e = new Date(ev.end.ms);
    f.startDate.value = isoOf(s); f.startTime.value = fmtTime(ev.start.ms);
    f.endDate.value = isoOf(e); f.endTime.value = fmtTime(ev.end.ms);
  }
  const known = [...f.repeat.options].some((o) => o.value === ev.rrule && o.value !== "custom");
  f.repeat.querySelector('[value="custom"]').hidden = known || !ev.rrule;
  f.repeat.value = !ev.rrule ? "" : known ? ev.rrule : "custom";
  setMode();
}

async function openEditor(instance, day) {
  const f = form();
  $("#editor-error").hidden = true;
  editing = null;
  if (instance) {
    try {
      const { text, etag } = await state.dav.get(instance.href);
      const blocks = veventBlocks(text).map(parseEvent).filter(Boolean);
      const master = blocks.find((b) => !b.recurrenceId) || blocks[0];
      editing = { href: instance.href, etag, text, cal: instance.cal, master };
      fillForm(master, instance.cal);
    } catch (err) {
      return toast(`Termin konnte nicht geladen werden: ${err.message}`, true);
    }
    $("#editor-title").textContent = "Termin bearbeiten";
  } else {
    const cal = state.cals.find((c) => c.writable && c.key === "gemeinsam") || state.cals.find((c) => c.writable);
    if (!cal) return toast("Kein beschreibbarer Kalender vorhanden.", true);
    const [y, m, dd] = (day || todayIso()).split("-").map(Number);
    const s = zonedToUtc(y, m, dd, 9, 0, 0, TZ);
    fillForm({ allDay: false, start: { ms: s }, end: { ms: s + 3600000 }, rrule: "" }, cal);
    $("#editor-title").textContent = "Neuer Termin";
  }
  const readonly = editing && !editing.cal.writable;
  $("#delete").hidden = !editing || readonly;
  $("#save").disabled = !!readonly;
  $("#readonly-hint").hidden = !readonly;
  $("#series-hint").hidden = !(editing && editing.master.rrule);
  $("#editor").showModal();
  f.summary.focus();
}

function formEvent() {
  const f = form();
  const cal = state.cals.find((c) => c.href === f.cal.value);
  const birthday = cal.key === "geburtstage";
  const allDay = birthday || f.allDay.checked;
  const ev = {
    summary: f.summary.value.trim(),
    location: birthday ? "" : f.location.value.trim(),
    description: f.description.value.trim(),
    allDay,
    birthYear: birthday && f.birthYear.value ? parseInt(f.birthYear.value, 10) : null,
  };
  if (!ev.summary) throw new Error("Bitte einen Titel eingeben.");
  if (!f.startDate.value) throw new Error("Bitte ein Datum wählen.");
  const endDate = birthday || !f.endDate.value ? f.startDate.value : f.endDate.value;
  if (allDay) {
    if (endDate < f.startDate.value) throw new Error("Das Ende liegt vor dem Beginn.");
    ev.start = { allDay: true, date: f.startDate.value };
    ev.end = { allDay: true, date: addDays(endDate, 1) };
  } else {
    const [y, m, d] = f.startDate.value.split("-").map(Number);
    const [y2, m2, d2] = endDate.split("-").map(Number);
    const [hh, mm] = (f.startTime.value || "09:00").split(":").map(Number);
    const [hh2, mm2] = (f.endTime.value || "10:00").split(":").map(Number);
    ev.start = { allDay: false, ms: zonedToUtc(y, m, d, hh, mm, 0, TZ) };
    ev.end = { allDay: false, ms: zonedToUtc(y2, m2, d2, hh2, mm2, 0, TZ) };
    if (ev.end.ms <= ev.start.ms) throw new Error("Das Ende muss nach dem Beginn liegen.");
  }
  if (birthday) ev.rrule = "FREQ=YEARLY";
  else if (f.repeat.value === "custom") ev.rrule = editing?.master.rrule || "";
  else ev.rrule = f.repeat.value;
  return { ev, cal };
}

async function save(e) {
  e.preventDefault();
  try {
    const { ev, cal } = formEvent();
    if (!editing) {
      ev.uid = crypto.randomUUID();
      await state.dav.put(`${cal.href}${ev.uid}.ics`, buildCalendar(ev), { create: true });
    } else {
      const text = updateCalendar(editing.text, ev);
      if (cal.href === editing.cal.href) {
        await state.dav.put(editing.href, text, { etag: editing.etag });
      } else {   // moved to another calendar
        const name = editing.href.split("/").pop();
        await state.dav.put(`${cal.href}${name}`, text, { create: true });
        await state.dav.remove(editing.href, editing.etag);
      }
    }
    $("#editor").close();
    toast("Gespeichert");
    await load();
  } catch (err) {
    if (err instanceof AuthError) return logout();
    $("#editor-error").textContent = err instanceof ConflictError ? err.message : err.message;
    $("#editor-error").hidden = false;
  }
}

async function remove() {
  if (!editing) return;
  const series = editing.master.rrule ? " (die ganze Serie)" : "";
  if (!confirm(`„${editing.master.summary}“${series} wirklich löschen?`)) return;
  try {
    await state.dav.remove(editing.href, editing.etag);
    $("#editor").close();
    toast("Gelöscht");
    await load();
  } catch (err) {
    $("#editor-error").textContent = err.message;
    $("#editor-error").hidden = false;
  }
}

// ------------------------------------------------------------------ import (.ics, e.g. a Google export)

let importList = [];

const startMs = (ev) => (ev.allDay ? dateOf(ev.start.date).getTime() : ev.start.ms);

function importWhen(item) {
  const ev = item.event;
  const d = new Date(startMs(ev));
  const date = `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}`;
  const time = ev.allDay ? "" : ` ${fmtTime(ev.start.ms)}`;
  return (item.recurring ? "↻ ab " : "") + date + time;
}

function openImport() {
  const f = $("#import-form");
  f.reset();
  const writable = state.cals.filter((c) => c.writable && c.key !== "geburtstage");
  f.cal.replaceChildren(...writable.map((c) =>
    h("option", { value: c.href }, c.name + (calTag(c) ? ` (${calTag(c)})` : ""))));
  const own = writable.find((c) => c.key === "privat");
  if (own) f.cal.value = own.href;
  importList = [];
  $("#import-list").replaceChildren();
  $("#import-head").hidden = true;
  $("#import-error").hidden = true;
  $("#import-run").disabled = true;
  $("#importer").showModal();
}

async function readImport() {
  const f = $("#import-form");
  const file = f.file.files[0];
  $("#import-error").hidden = true;
  if (!file) return;
  try {
    let items = importItems(await file.text());
    if (f.futureOnly.checked) {
      const from = dateOf(todayIso()).getTime();
      items = items.filter((i) => relevantFrom(i, from));
    }
    items.sort((a, b) => startMs(a.event) - startMs(b.event));
    importList = items;
    $("#import-list").replaceChildren(...items.map((item, i) =>
      h("label", { class: "import-item" },
        h("input", { type: "checkbox", checked: true, "data-i": i, onchange: updateImportCount }),
        h("span", { class: "when" }, importWhen(item)),
        h("span", { class: "label", title: item.event.summary }, item.event.summary || "(ohne Titel)"))));
    $("#import-head").hidden = !items.length;
    updateImportCount();
    if (!items.length) throw new Error("Keine (passenden) Termine in der Datei gefunden.");
  } catch (err) {
    $("#import-error").textContent = err.message;
    $("#import-error").hidden = false;
  }
}

function importChecks() {
  return [...document.querySelectorAll("#import-list input[type=checkbox]")];
}

function updateImportCount() {
  const n = importChecks().filter((c) => c.checked).length;
  $("#import-count").textContent = `${n} von ${importList.length} ausgewählt`;
  $("#import-run").disabled = n === 0;
}

async function runImport(e) {
  e.preventDefault();
  const f = $("#import-form");
  const cal = state.cals.find((c) => c.href === f.cal.value);
  const chosen = importChecks().filter((c) => c.checked).map((c) => importList[+c.dataset.i]);
  let added = 0, skipped = 0, failed = 0, firstError = "";
  $("#import-run").disabled = true;
  for (const [i, item] of chosen.entries()) {
    $("#import-count").textContent = `Importiere ${i + 1} von ${chosen.length} …`;
    const name = item.uid.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 120) + ".ics";
    try {
      await state.dav.put(`${cal.href}${name}`, item.text, { create: true });
      added++;
    } catch (err) {
      if (err instanceof AuthError) return logout();
      if (err instanceof ConflictError) skipped++;      // already there (same UID)
      else { failed++; firstError ||= `${item.event.summary}: ${err.message}`; }
    }
  }
  $("#importer").close();
  const parts = [`${added} importiert`];
  if (skipped) parts.push(`${skipped} schon vorhanden`);
  if (failed) parts.push(`${failed} fehlgeschlagen (${firstError})`);
  toast(parts.join(", "), failed > 0);
  await load();
}

// ------------------------------------------------------------------ navigation

function move(dir) {
  if (state.view === "month") {
    const d = dateOf(state.cursor);
    state.cursor = isoOf(new Date(d.getFullYear(), d.getMonth() + dir, 1));
  } else {
    state.cursor = addDays(state.cursor, dir * 30);
  }
  render();
  load();
}

function setView(v) {
  state.view = v;
  localStorage.setItem("view", v);
  if (v === "list") state.cursor = todayIso();
  render();
  load();
}

// ------------------------------------------------------------------ start

function init() {
  $("#login-form").user.replaceChildren(...USERS.map((u) => h("option", { value: u.user }, u.name)));
  $("#login-form").addEventListener("submit", onLogin);
  $("#prev").addEventListener("click", () => move(-1));
  $("#next").addEventListener("click", () => move(1));
  $("#today").addEventListener("click", () => { state.cursor = todayIso(); render(); load(); });
  $("#view-month").addEventListener("click", () => setView("month"));
  $("#view-list").addEventListener("click", () => setView("list"));
  $("#new").addEventListener("click", () => openEditor(null, state.view === "month" ? todayIso() : state.cursor));
  $("#logout").addEventListener("click", logout);
  $("#import").addEventListener("click", openImport);
  $("#import-form").addEventListener("submit", runImport);
  $("#import-form").file.addEventListener("change", readImport);
  $("#import-form").futureOnly.addEventListener("change", readImport);
  $("#import-cancel").addEventListener("click", () => $("#importer").close());
  $("#import-all").addEventListener("click", () => { importChecks().forEach((c) => { c.checked = true; }); updateImportCount(); });
  $("#import-none").addEventListener("click", () => { importChecks().forEach((c) => { c.checked = false; }); updateImportCount(); });
  $("#editor-form").addEventListener("submit", save);
  $("#cancel").addEventListener("click", () => $("#editor").close());
  $("#delete").addEventListener("click", remove);
  form().cal.addEventListener("change", setMode);
  form().allDay.addEventListener("change", setMode);
  form().startDate.addEventListener("change", () => {
    const f = form();
    if (!f.endDate.value || f.endDate.value < f.startDate.value) f.endDate.value = f.startDate.value;
  });
  // refresh every 5 minutes while the page is visible
  setInterval(() => { if (state.dav && !document.hidden && !$("#editor").open) load(); }, 5 * 60 * 1000);

  const login = storedLogin();
  if (login) {
    start(login).catch(() => { $("#login").hidden = false; });
  } else {
    $("#login").hidden = false;
  }
}

init();
