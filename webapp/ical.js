// Minimal iCalendar (RFC 5545) reading and writing for the family calendar.
// Only what the app needs: VEVENTs with SUMMARY, LOCATION, DESCRIPTION,
// DTSTART/DTEND, RRULE and X-BIRTH-YEAR. Everything else in an existing
// event is kept untouched when it is edited.

export const TZ = "Europe/Berlin";

// ------------------------------------------------------------------ parsing

export function unfold(text) {
  return text.replace(/\r?\n[ \t]/g, "");
}

function unescapeText(v) {
  return v.replace(/\\([\\;,nN])/g, (_, c) => (c === "n" || c === "N" ? "\n" : c));
}

/** One content line -> { name, params, value } */
export function parseLine(line) {
  // the value starts after the first ":" that is not inside a quoted parameter
  let inQuote = false, i = 0;
  for (; i < line.length; i++) {
    const c = line[i];
    if (c === '"') inQuote = !inQuote;
    else if (c === ":" && !inQuote) break;
  }
  const head = line.slice(0, i), value = line.slice(i + 1);
  const parts = head.split(";");
  const params = {};
  for (const p of parts.slice(1)) {
    const eq = p.indexOf("=");
    if (eq > 0) params[p.slice(0, eq).toUpperCase()] = p.slice(eq + 1).replace(/^"|"$/g, "");
  }
  return { name: parts[0].toUpperCase(), params, value };
}

/** Text of a component -> array of { name, params, value } for its direct properties. */
function props(lines) {
  return lines.map(parseLine);
}

/** Splits a calendar into its VEVENT blocks (arrays of raw lines). */
export function veventBlocks(text) {
  const lines = unfold(text).split(/\r?\n/);
  const blocks = [];
  let cur = null, depth = 0;
  for (const l of lines) {
    if (l === "BEGIN:VEVENT") { cur = []; depth = 0; continue; }
    if (cur) {
      if (l === "END:VEVENT" && depth === 0) { blocks.push(cur); cur = null; continue; }
      if (l.startsWith("BEGIN:")) depth++;          // VALARM etc.: skip their lines
      else if (l.startsWith("END:")) { depth--; continue; }
      if (depth === 0) cur.push(l);
    }
  }
  return blocks;
}

function tzOffsetMs(utcMs, tz) {
  const f = new Intl.DateTimeFormat("en-US", {
    timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
  const p = Object.fromEntries(f.formatToParts(new Date(utcMs)).map((x) => [x.type, x.value]));
  return Date.UTC(+p.year, p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - utcMs;
}

/** Wall-clock time in an IANA zone -> UTC milliseconds. */
export function zonedToUtc(y, mo, d, h, mi, s, tz) {
  const guess = Date.UTC(y, mo - 1, d, h, mi, s);
  let t = guess - tzOffsetMs(guess, tz);
  const again = guess - tzOffsetMs(t, tz);     // correct across a DST change
  if (again !== t) t = again;
  return t;
}

/** DTSTART/DTEND property -> { allDay: true, date: "YYYY-MM-DD" } or { allDay: false, ms } */
export function parseDateProp(p) {
  const v = p.value.trim();
  if (p.params.VALUE === "DATE" || /^\d{8}$/.test(v)) {
    return { allDay: true, date: `${v.slice(0, 4)}-${v.slice(4, 6)}-${v.slice(6, 8)}` };
  }
  const m = v.match(/^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)(Z?)$/);
  if (!m) return null;
  const [, y, mo, d, h, mi, s, z] = m.map((x, i) => (i && i < 7 ? +x : x));
  if (z) return { allDay: false, ms: Date.UTC(y, mo - 1, d, h, mi, s) };
  if (p.params.TZID) {
    try { return { allDay: false, ms: zonedToUtc(y, mo, d, h, mi, s, p.params.TZID) }; } catch { /* unknown zone */ }
  }
  return { allDay: false, ms: new Date(y, mo - 1, d, h, mi, s).getTime() };   // floating time
}

function parseDuration(v) {
  const m = v.match(/^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$/);
  if (!m) return 0;
  const [, sign, w, d, h, mi, s] = m;
  const ms = ((+w || 0) * 7 * 86400 + (+d || 0) * 86400 + (+h || 0) * 3600 + (+mi || 0) * 60 + (+s || 0)) * 1000;
  return sign === "-" ? -ms : ms;
}

export function addDays(isoDate, n) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const t = new Date(Date.UTC(y, m - 1, d + n));
  return t.toISOString().slice(0, 10);
}

/** A VEVENT block -> plain event object. */
export function parseEvent(lines) {
  const ps = props(lines);
  const get = (n) => ps.find((p) => p.name === n);
  const text = (n) => (get(n) ? unescapeText(get(n).value) : "");
  const start = get("DTSTART") && parseDateProp(get("DTSTART"));
  if (!start) return null;
  let end = get("DTEND") && parseDateProp(get("DTEND"));
  if (!end) {
    const dur = get("DURATION") ? parseDuration(get("DURATION").value) : 0;
    end = start.allDay
      ? { allDay: true, date: addDays(start.date, Math.max(1, Math.round(dur / 86400000))) }
      : { allDay: false, ms: start.ms + dur };
  }
  if (start.allDay !== end.allDay) {
    end = start.allDay ? { allDay: true, date: addDays(start.date, 1) } : { allDay: false, ms: start.ms };
  }
  const birth = parseInt(text("X-BIRTH-YEAR"), 10);
  return {
    uid: text("UID"),
    summary: text("SUMMARY"),
    location: text("LOCATION"),
    description: text("DESCRIPTION"),
    allDay: start.allDay,
    start, end,
    rrule: get("RRULE") ? get("RRULE").value : "",
    recurrenceId: get("RECURRENCE-ID") ? get("RECURRENCE-ID").value : "",
    birthYear: Number.isFinite(birth) ? birth : null,
  };
}

// ------------------------------------------------------------------ import

/** Raw top-level VEVENT and VTIMEZONE blocks (with BEGIN/END and nested VALARMs). */
export function splitCalendar(text) {
  const lines = unfold(text).split(/\r?\n/).filter((l) => l !== "");
  const timezones = [], events = [];
  let cur = null, kind = null, depth = 0;
  for (const l of lines) {
    if (!cur) {
      if (l === "BEGIN:VEVENT" || l === "BEGIN:VTIMEZONE") { cur = [l]; kind = l.slice(6); depth = 0; }
      continue;
    }
    cur.push(l);
    if (l === `END:${kind}` && depth === 0) {
      (kind === "VEVENT" ? events : timezones).push(cur);
      cur = null;
    } else if (l.startsWith("BEGIN:")) depth++;
    else if (l.startsWith("END:")) depth--;
  }
  return { timezones, events };
}

/** Property lines of a raw block that belong to the component itself (not to VALARMs). */
function ownLines(block) {
  const out = [];
  let depth = 0;
  for (const l of block.slice(1, -1)) {
    if (l.startsWith("BEGIN:")) depth++;
    else if (l.startsWith("END:")) depth--;
    else if (depth === 0) out.push(l);
  }
  return out;
}

/**
 * An .ics file -> importable items, one per UID (a series keeps its exceptions):
 * [{ uid, event (the master, parsed), recurring, text (a complete calendar object) }]
 */
export function importItems(text) {
  const { timezones, events } = splitCalendar(text);
  const groups = new Map();
  for (const block of events) {
    const ev = parseEvent(ownLines(block));
    if (!ev) continue;
    const uid = ev.uid || `import-${groups.size}-${Date.now()}`;
    if (!groups.has(uid)) groups.set(uid, { uid, blocks: [], master: null, first: null });
    const g = groups.get(uid);
    g.blocks.push(block);
    if (!ev.recurrenceId) g.master = ev;
    if (!g.first) g.first = ev;
  }
  const header = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//epaperdashboard//Familienkalender Import//DE"];
  return [...groups.values()].map((g) => {
    const used = new Set(g.blocks.flat().map((l) => parseLine(l).params.TZID).filter(Boolean));
    const tz = timezones.filter((b) => used.has((b.find((l) => l.startsWith("TZID:")) || "").slice(5)));
    const lines = [...header, ...tz.flat(), ...g.blocks.flat(), "END:VCALENDAR"];
    const event = g.master || g.first;
    return { uid: g.uid, event, recurring: !!(g.master && g.master.rrule), text: lines.map(fold).join("\r\n") + "\r\n" };
  });
}

/** Does an import item still matter from `fromMs` on (ends later, or repeats beyond it)? */
export function relevantFrom(item, fromMs) {
  const ev = item.event;
  const endMs = ev.allDay ? Date.parse(ev.end.date + "T00:00:00") : ev.end.ms;
  if (endMs >= fromMs) return true;
  if (!item.recurring) return false;
  const until = ev.rrule.match(/UNTIL=(\d{8})/);
  if (!until) return true;   // open-ended or COUNT series: may still run, keep it
  const u = until[1];
  return Date.parse(`${u.slice(0, 4)}-${u.slice(4, 6)}-${u.slice(6, 8)}T23:59:59`) >= fromMs;
}

// ------------------------------------------------------------------ writing

export function escapeText(v) {
  return String(v).replace(/\\/g, "\\\\").replace(/;/g, "\\;").replace(/,/g, "\\,").replace(/\r?\n/g, "\\n");
}

/** Folds a content line to at most 75 octets per line (RFC 5545 3.1). */
export function fold(line) {
  const enc = new TextEncoder();
  const out = [];
  let cur = "", bytes = 0, limit = 75;
  for (const ch of line) {
    const b = enc.encode(ch).length;
    if (bytes + b > limit) { out.push(cur); cur = " "; bytes = 1; limit = 75; }
    cur += ch; bytes += b;
  }
  out.push(cur);
  return out.join("\r\n");
}

const pad = (n, w = 2) => String(n).padStart(w, "0");

/** UTC ms -> "YYYYMMDDTHHMMSS" wall clock in Europe/Berlin */
export function berlinStamp(ms) {
  const off = tzOffsetMs(ms, TZ);
  const d = new Date(ms + off);
  return `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}T${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}00`;
}

export function utcStamp(ms) {
  const d = new Date(ms);
  return `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}T${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}Z`;
}

export const VTIMEZONE_BERLIN = [
  "BEGIN:VTIMEZONE", "TZID:Europe/Berlin",
  "BEGIN:DAYLIGHT", "TZOFFSETFROM:+0100", "TZOFFSETTO:+0200", "TZNAME:CEST",
  "DTSTART:19700329T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "END:DAYLIGHT",
  "BEGIN:STANDARD", "TZOFFSETFROM:+0200", "TZOFFSETTO:+0100", "TZNAME:CET",
  "DTSTART:19701025T030000", "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "END:STANDARD",
  "END:VTIMEZONE",
];

/** Properties this app owns; on edit they are replaced, everything else is kept. */
const OWNED = new Set(["SUMMARY", "LOCATION", "DESCRIPTION", "DTSTART", "DTEND", "DURATION",
  "RRULE", "X-BIRTH-YEAR", "DTSTAMP", "LAST-MODIFIED", "SEQUENCE"]);

/** Event fields (as edited in the form) -> property lines (unfolded). */
function ownedLines(ev, sequence) {
  const now = utcStamp(Date.now());
  const L = [`DTSTAMP:${now}`, `LAST-MODIFIED:${now}`, `SEQUENCE:${sequence}`,
    `SUMMARY:${escapeText(ev.summary)}`];
  if (ev.location) L.push(`LOCATION:${escapeText(ev.location)}`);
  if (ev.description) L.push(`DESCRIPTION:${escapeText(ev.description)}`);
  if (ev.allDay) {
    L.push(`DTSTART;VALUE=DATE:${ev.start.date.replace(/-/g, "")}`);
    L.push(`DTEND;VALUE=DATE:${ev.end.date.replace(/-/g, "")}`);
  } else {
    L.push(`DTSTART;TZID=${TZ}:${berlinStamp(ev.start.ms)}`);
    L.push(`DTEND;TZID=${TZ}:${berlinStamp(ev.end.ms)}`);
  }
  if (ev.rrule) L.push(`RRULE:${ev.rrule}`);
  if (ev.birthYear) L.push(`X-BIRTH-YEAR:${ev.birthYear}`);
  return L;
}

/** New calendar object for an event. */
export function buildCalendar(ev) {
  const L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//epaperdashboard//Familienkalender//DE", "CALSCALE:GREGORIAN"];
  if (!ev.allDay) L.push(...VTIMEZONE_BERLIN);
  L.push("BEGIN:VEVENT", `UID:${ev.uid}`, `CREATED:${utcStamp(Date.now())}`, ...ownedLines(ev, 0), "END:VEVENT", "END:VCALENDAR");
  return L.map(fold).join("\r\n") + "\r\n";
}

/**
 * Rewrites an existing calendar object: the master VEVENT (the one without
 * RECURRENCE-ID) gets the edited fields; all other lines stay as they are.
 */
export function updateCalendar(text, ev) {
  const lines = unfold(text).split(/\r?\n/).filter((l) => l !== "");
  const out = [];
  let inEvent = false, depth = 0, isMaster = true, buf = [], seq = 0;
  const hasBerlin = lines.some((l) => l === "TZID:Europe/Berlin");
  for (const l of lines) {
    if (l === "BEGIN:VEVENT") { inEvent = true; depth = 0; buf = [l]; isMaster = true; continue; }
    if (inEvent) {
      if (l === "END:VEVENT" && depth === 0) {
        if (isMaster) {
          const kept = [];
          let d = 0;
          for (const b of buf.slice(1)) {
            if (b.startsWith("BEGIN:")) d++;
            const name = parseLine(b).name;
            if (d === 0 && name === "SEQUENCE") seq = (parseInt(parseLine(b).value, 10) || 0) + 1;
            if (d === 0 && OWNED.has(name)) { /* replaced below */ }
            else kept.push(b);
            if (b.startsWith("END:")) d--;
          }
          out.push("BEGIN:VEVENT", ...ownedLines(ev, seq), ...kept, "END:VEVENT");
        } else {
          out.push(...buf, l);
        }
        inEvent = false;
        continue;
      }
      if (l.startsWith("BEGIN:")) depth++;
      else if (l.startsWith("END:")) depth--;
      if (depth === 0 && l.startsWith("RECURRENCE-ID")) isMaster = false;
      buf.push(l);
      continue;
    }
    // add our time zone once, right after the calendar header, if the event now needs it
    if (l === "END:VCALENDAR" && !ev.allDay && !hasBerlin) {
      const at = out.findIndex((x) => x === "BEGIN:VEVENT");
      out.splice(at < 0 ? out.length : at, 0, ...VTIMEZONE_BERLIN);
    }
    out.push(l);
  }
  return out.map(fold).join("\r\n") + "\r\n";
}
