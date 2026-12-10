// CalDAV access to Radicale through the same-origin /dav/ path (see Caddy config).

import { veventBlocks, parseEvent } from "./ical.js";
import { USERS } from "./config.js";

export const DAV = "/dav";
const NS_D = "DAV:", NS_C = "urn:ietf:params:xml:ns:caldav", NS_A = "http://apple.com/ns/ical/";

export class AuthError extends Error {}
export class ConflictError extends Error {}

function b64(s) {
  return btoa(String.fromCharCode(...new TextEncoder().encode(s)));
}

export class Dav {
  constructor(user, password) {
    this.user = user;
    this.auth = "Basic " + b64(`${user}:${password}`);
  }

  async req(method, path, { body, depth, headers = {} } = {}) {
    const h = { Authorization: this.auth, ...headers };
    if (depth !== undefined) h.Depth = String(depth);
    if (body && !h["Content-Type"]) h["Content-Type"] = "application/xml; charset=utf-8";
    const r = await fetch(path, { method, headers: h, body, credentials: "omit", cache: "no-store" });
    if (r.status === 401) throw new AuthError("Benutzername oder Passwort falsch");
    if (r.status === 412) throw new ConflictError("Der Termin wurde inzwischen woanders geändert. Bitte neu laden.");
    if (!r.ok && r.status !== 207) throw new Error(`${method} ${path}: ${r.status}`);
    return r;
  }

  /** The calendars this user can see: [{ href, key, name, color, writable }] */
  async calendars() {
    const body = `<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="${NS_C}" xmlns:a="${NS_A}">
  <d:prop><d:resourcetype/><d:displayname/><a:calendar-color/><d:current-user-privilege-set/></d:prop>
</d:propfind>`;
    const r = await this.req("PROPFIND", `${DAV}/${this.user}/`, { body, depth: 1 });
    const doc = new DOMParser().parseFromString(await r.text(), "application/xml");
    const out = [];
    for (const resp of doc.getElementsByTagNameNS(NS_D, "response")) {
      if (!resp.getElementsByTagNameNS(NS_C, "calendar").length) continue;
      const href = resp.getElementsByTagNameNS(NS_D, "href")[0].textContent;
      const key = decodeURIComponent(href.replace(/\/$/, "").split("/").pop());
      const name = resp.getElementsByTagNameNS(NS_D, "displayname")[0]?.textContent || key;
      const color = (resp.getElementsByTagNameNS(NS_A, "calendar-color")[0]?.textContent || "#607D8B").slice(0, 7);
      const privs = [...resp.getElementsByTagNameNS(NS_D, "privilege")].map((p) => p.firstElementChild?.localName);
      const writable = privs.includes("write") || privs.includes("all") || privs.includes("write-content");
      out.push({ href, key, name, color, writable });
    }
    // own calendar, partner's calendar, shared, birthdays, then the strictly private one
    const order = { privat: 0, gemeinsam: 2, geburtstage: 3, vertraulich: 4 };
    for (const u of USERS) order[u.user] = 1;
    return out.sort((a, b) => (order[a.key] ?? 9) - (order[b.key] ?? 9) || a.name.localeCompare(b.name));
  }

  /** Expanded event instances between two UTC instants: [{ ...event, href, etag }] */
  async events(cal, fromMs, toMs) {
    const stamp = (ms) => new Date(ms).toISOString().replace(/[-:]/g, "").slice(0, 15) + "Z";
    const range = `start="${stamp(fromMs)}" end="${stamp(toMs)}"`;
    const body = `<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="${NS_C}">
  <d:prop><d:getetag/><c:calendar-data><c:expand ${range}/></c:calendar-data></d:prop>
  <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
    <c:time-range ${range}/>
  </c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>`;
    const r = await this.req("REPORT", cal.href, { body, depth: 1 });
    const doc = new DOMParser().parseFromString(await r.text(), "application/xml");
    const out = [];
    for (const resp of doc.getElementsByTagNameNS(NS_D, "response")) {
      const href = resp.getElementsByTagNameNS(NS_D, "href")[0]?.textContent;
      const etag = resp.getElementsByTagNameNS(NS_D, "getetag")[0]?.textContent || "";
      const data = resp.getElementsByTagNameNS(NS_C, "calendar-data")[0]?.textContent;
      if (!href || !data) continue;
      for (const block of veventBlocks(data)) {
        const ev = parseEvent(block);
        if (ev) out.push({ ...ev, href, etag, cal });
      }
    }
    return out;
  }

  /** Raw calendar object + ETag (for editing). */
  async get(href) {
    const r = await this.req("GET", href);
    return { text: await r.text(), etag: r.headers.get("ETag") || "" };
  }

  async put(href, text, { etag, create } = {}) {
    const headers = { "Content-Type": "text/calendar; charset=utf-8" };
    if (create) headers["If-None-Match"] = "*";
    else if (etag) headers["If-Match"] = etag;
    await this.req("PUT", href, { body: text, headers });
  }

  async remove(href, etag) {
    await this.req("DELETE", href, { headers: etag ? { "If-Match": etag } : {} });
  }
}
