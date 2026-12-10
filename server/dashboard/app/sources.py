"""Data sources for the dashboard: weather, trains, calendar, holidays, bins.

Every source is cached; when a fetch fails the last good result is used.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.parse
import urllib.request


def _env_list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


# Location and station come from the environment (.env, not in git).
LAT, LON = os.environ.get("LAT", ""), os.environ.get("LON", "")
STOP_ID = os.environ.get("STOP_ID", "")          # Transitous stop id, see .env.example
USER_AGENT = "epaperdashboard/0.1 (+https://github.com/Serisar/epaperdashboard; non-commercial)"
RAIL_MODES = {"SUBURBAN", "REGIONAL_RAIL", "REGIONAL_FAST_RAIL", "LONG_DISTANCE", "HIGHSPEED_RAIL", "RAIL"}
# Trains coming home from the city: their arrival time is shown as well.
# CITY_LINES: lines that run to the city; CITY_SIDE: destinations on the city side
# (a train on one of these lines heading there is outbound, not coming home).
CITY_LINES = set(_env_list("CITY_LINES"))
CITY_SIDE = tuple(_env_list("CITY_SIDE"))


def get_json(url: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def fetch_weather() -> dict:
    if not (LAT and LON):
        raise RuntimeError("LAT/LON not set")
    q = urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON, "timezone": "Europe/Berlin", "forecast_days": 3,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,sunrise,sunset",
        "hourly": "precipitation_probability",
    })
    return get_json(f"https://api.open-meteo.com/v1/forecast?{q}")


def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()


def fetch_stoptimes(arrivals: bool, n: int = 90) -> list[dict]:
    if not STOP_ID:
        raise RuntimeError("STOP_ID not set")
    q = urllib.parse.urlencode({"stopId": STOP_ID, "n": n, "arriveBy": str(arrivals).lower(),
                                "direction": "LATER"})
    data = get_json(f"https://api.transitous.org/api/v5/stoptimes?{q}")
    key = "Arrival" if arrivals else "Departure"
    rows = []
    for st in data.get("stopTimes", []):
        if st.get("mode") not in RAIL_MODES:
            continue
        p = st["place"]
        planned = p.get("scheduled" + key) or p.get(key.lower())
        if not planned:
            continue
        planned_t = _ts(planned)
        actual_t = _ts(p.get(key.lower()) or planned)
        rows.append({
            "trip": st.get("tripId"),
            "time": planned_t,
            "delay": round((actual_t - planned_t).total_seconds() / 60) if st.get("realTime") else None,
            "line": st.get("routeShortName") or st.get("displayName") or "?",
            "dest": st.get("headsign", ""),
            "origin": (st.get("tripFrom") or {}).get("name", ""),
            "cancelled": bool(st.get("cancelled") or st.get("tripCancelled") or p.get("cancelled")),
        })
    return rows


def from_city(line: str, dest: str) -> bool:
    return line in CITY_LINES and not any(s in dest for s in CITY_SIDE)


def fetch_trains(now: dt.datetime) -> list[dict]:
    """One row per train: its departure, or its arrival if it comes from the city and ends here."""
    deps = fetch_stoptimes(False)
    arrs = [a for a in fetch_stoptimes(True) if from_city(a["line"], a["dest"])]
    trips: dict[str, dict] = {}
    for d in deps:
        trips[d["trip"]] = {**d, "dep": d["time"], "dep_delay": d["delay"], "arr": None, "arr_delay": None}
    # Arrival times only for trains from the city that end here (someone to pick
    # up); a train that continues is listed with its departure only.
    for a in arrs:
        if a["trip"] in trips:
            continue
        trips[a["trip"]] = {**a, "dep": None, "dep_delay": None, "arr": a["time"], "arr_delay": a["delay"]}
    # Both lists are cut off after n entries; only keep the period both cover.
    horizon = min([max(r["time"] for r in lst) for lst in (deps, arrs) if lst], default=None)
    def real(planned, delay):
        return planned + dt.timedelta(minutes=delay or 0) if planned else None

    rows = []
    for t in trips.values():
        # real times = planned + current delay (None without live data)
        t["arr_real"], t["dep_real"] = real(t["arr"], t["arr_delay"]), real(t["dep"], t["dep_delay"])
        t["delay"] = t["dep_delay"] if t["dep"] else t["arr_delay"]
        # gone once it has left (or arrived, if it ends here)
        if (t["dep_real"] or t["arr_real"]) < now - dt.timedelta(minutes=1):
            continue
        if horizon and (t["arr"] or t["dep"]) > horizon:
            continue
        t["sort"] = t["arr_real"] or t["dep_real"]
        rows.append(t)
    rows.sort(key=lambda r: r["sort"])
    return rows


def sample_calendar(now: dt.datetime) -> list[dict]:
    """Fake events for the layout.

    Timed events: start/end are datetimes. All-day events: start/end are dates,
    end exclusive (as in iCalendar). who: a CAL_USERS tag = personal, None = shared.
    kind: event | birthday | holiday.
    """
    today = now.date()
    tz = now.tzinfo

    def t(day, hh, mm=0):
        return dt.datetime.combine(today + dt.timedelta(days=day), dt.time(hh, mm), tz)

    def d(day):
        return today + dt.timedelta(days=day)

    E = lambda s, e, title, who=None, kind="event": {"start": s, "end": e, "title": title, "who": who, "kind": kind}
    return [
        E(t(0, 9), t(0, 10), "Schon vorbei (wird ausgeblendet)"),
        E(t(0, 18, 30), t(0, 21), "Abendessen bei Mama & Papa"),
        E(t(0, 20, 15), t(0, 22, 40), "Kino: Spätvorstellung", "Bo"),
        E(d(1), d(2), "Geburtstag Oma Ilse (84)", kind="birthday"),
        E(d(1), d(4), "Lisa zu Besuch"),
        E(t(1, 10), t(1, 11, 30), "Wocheneinkauf"),
        E(t(1, 15), t(1, 17), "Frisbee-Training", "Al"),
        E(d(2), d(3), "1. Advent", kind="holiday"),
        E(t(2, 14, 30), t(2, 17), "Kaffee bei Lisa & Tom"),
        E(t(3, 7, 45), t(3, 8, 30), "Zahnarzt", "Bo"),
        E(t(3, 19), t(3, 21), "Elternabend"),
        E(t(7, 18), t(7, 19, 30), "Yoga", "Bo"),
        E(t(5, 6), t(6, 20), "Dienstreise Hamburg", "Al"),
        E(t(5, 17, 30), t(5, 18), "Auto in die Werkstatt", "Bo"),
        E(t(6, 16), t(6, 16, 15), "Paket abholen", "Bo"),
        E(t(8, 19, 30), t(8, 22), "Spieleabend"),
        E(d(9), d(12), "Urlaub", "Bo"),
    ]


def sample_bins(today: dt.date) -> dict[dt.date, list[str]]:
    d = lambda n: today + dt.timedelta(days=n)
    return {d(1): ["bio"], d(3): ["recycling"], d(4): ["residual", "paper"], d(6): ["residual"],
            d(8): ["bio"], d(10): ["residual", "recycling"]}


# ---------------------------------------------------------------- calendar (Radicale / CalDAV)

import base64
import logging
import threading
import time
import xml.etree.ElementTree as ET

import icalendar
import recurring_ical_events

log = logging.getLogger("sources")

CALDAV_URL = os.environ.get("CALDAV_URL", "http://radicale:5232").rstrip("/")
CALDAV_USER = os.environ.get("CALDAV_USER", "dashboard")
CALDAV_PASSWORD = os.environ.get("CALDAV_PASSWORD", "")
# calendar owner -> tag shown on the display, CAL_USERS=alice:Al,bob:Bo
CAL_USERS = dict(x.split(":", 1) for x in _env_list("CAL_USERS"))
# calendars (by collection name) that belong to both: no tag
SHARED_CALENDARS = set(os.environ.get("SHARED_CALENDARS", "gemeinsam,geburtstage").split(","))
BIRTHDAY_CALENDARS = set(os.environ.get("BIRTHDAY_CALENDARS", "geburtstage").split(","))
# strictly private calendars ("Privat"): only for their owner, never on the display
PRIVATE_CALENDARS = set(os.environ.get("PRIVATE_CALENDARS", "vertraulich").split(","))
DAYS_AHEAD = 21

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
PROPFIND = b"""<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:displayname/></d:prop></d:propfind>"""


def _dav(method: str, path: str, body: bytes | None = None, depth: str | None = None) -> bytes:
    req = urllib.request.Request(CALDAV_URL + path, data=body, method=method)
    token = base64.b64encode(f"{CALDAV_USER}:{CALDAV_PASSWORD}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    if depth is not None:
        req.add_header("Depth", depth)
    if body:
        req.add_header("Content-Type", "application/xml; charset=utf-8")
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


def list_calendars(user: str) -> list[str]:
    """Hrefs of the calendar collections below /<user>/."""
    root = ET.fromstring(_dav("PROPFIND", f"/{user}/", PROPFIND, depth="1"))
    hrefs = []
    for resp in root.findall("d:response", NS):
        if resp.find(".//d:resourcetype/c:calendar", NS) is not None:
            hrefs.append(resp.findtext("d:href", namespaces=NS))
    return hrefs


def _local(v, tz) -> dt.datetime | dt.date:
    if isinstance(v, dt.datetime):
        return v.astimezone(tz) if v.tzinfo else v.replace(tzinfo=tz)
    return v


def fetch_calendar(now: dt.datetime) -> list[dict]:
    """All events from today on, recurrences expanded, in the layout's format."""
    tz = now.tzinfo
    start = dt.datetime.combine(now.date(), dt.time(0), tz)
    end = start + dt.timedelta(days=DAYS_AHEAD)
    events, seen = [], set()
    for user, tag in CAL_USERS.items():
        for href in list_calendars(user):
            name = href.rstrip("/").rsplit("/", 1)[-1]
            if name in PRIVATE_CALENDARS:   # never shown (Radicale denies access anyway)
                continue
            cal = icalendar.Calendar.from_ical(_dav("GET", href))
            for ev in recurring_ical_events.of(cal).between(start, end):
                s = _local(ev.get("DTSTART").dt, tz)
                key = (str(ev.get("UID")), str(s))
                if key in seen:          # shared calendars appear under both users
                    continue
                seen.add(key)
                if ev.get("DTEND") is not None:
                    e = _local(ev.get("DTEND").dt, tz)
                elif ev.get("DURATION") is not None:
                    e = s + ev.get("DURATION").dt
                else:
                    e = s + dt.timedelta(days=1) if not isinstance(s, dt.datetime) else s
                if isinstance(s, dt.datetime) != isinstance(e, dt.datetime):
                    e = s + dt.timedelta(days=1)
                title = str(ev.get("SUMMARY") or "(ohne Titel)").strip()
                if name in BIRTHDAY_CALENDARS and ev.get("X-BIRTH-YEAR"):   # set by the web app
                    try:
                        title += f" ({s.year - int(str(ev.get('X-BIRTH-YEAR')))})"
                    except ValueError:
                        pass
                events.append({
                    "start": s, "end": e,
                    "title": title,
                    # tag = owner of the calendar: "privat" belongs to the logged-in user,
                    # the partner's calendar is linked in under the partner's name
                    "who": None if name in SHARED_CALENDARS else CAL_USERS.get(name, tag),
                    "kind": "birthday" if name in BIRTHDAY_CALENDARS else "event",
                })
    return events


# ---------------------------------------------------------------- holidays (OpenHolidays API)

HOLIDAY_REGION = os.environ.get("HOLIDAY_REGION", "DE-HE")


def fetch_holidays(today: dt.date) -> list[dict]:
    """Public and school holidays of HOLIDAY_REGION (a German state), as calendar entries."""
    frm, to = today - dt.timedelta(days=60), today + dt.timedelta(days=DAYS_AHEAD + 1)
    q = urllib.parse.urlencode({"countryIsoCode": "DE", "subdivisionCode": HOLIDAY_REGION, "languageIsoCode": "DE",
                                "validFrom": frm.isoformat(), "validTo": to.isoformat()})
    out = []

    def name(h):
        return next((n["text"] for n in h["name"] if n["language"] == "DE"), h["name"][0]["text"])

    for h in get_json(f"https://openholidaysapi.org/PublicHolidays?{q}"):
        s = dt.date.fromisoformat(h["startDate"])
        out.append({"start": s, "end": s + dt.timedelta(days=1), "title": name(h), "who": None, "kind": "holiday"})
    for h in get_json(f"https://openholidaysapi.org/SchoolHolidays?{q}"):
        s, e = dt.date.fromisoformat(h["startDate"]), dt.date.fromisoformat(h["endDate"])
        one = dt.timedelta(days=1)
        # only the first and the last day, not every day of a six-week break
        out.append({"start": s, "end": s + one, "title": f"{name(h)} bis {e:%d.%m.}", "who": None, "kind": "school"})
        if e > s:
            out.append({"start": e, "end": e + one, "title": f"Letzter Tag {name(h)}", "who": None, "kind": "school"})
    return out


# ---------------------------------------------------------------- bin collection (EAW iCal)

BIN_ICS_URL = os.environ.get("BIN_ICS_URL", "")
BIN_KEYWORDS = [("rest", "residual"), ("bio", "bio"), ("papier", "paper"), ("pappe", "paper"),
                ("gelb", "recycling"), ("wertstoff", "recycling"), ("verpack", "recycling")]


def fetch_bins(today: dt.date) -> dict[dt.date, list[str]]:
    if not BIN_ICS_URL:
        return {}
    req = urllib.request.Request(BIN_ICS_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        cal = icalendar.Calendar.from_ical(r.read())
    out: dict[dt.date, list[str]] = {}
    for ev in recurring_ical_events.of(cal).between(today, today + dt.timedelta(days=DAYS_AHEAD)):
        d = ev.get("DTSTART").dt
        d = d.date() if isinstance(d, dt.datetime) else d
        summary = str(ev.get("SUMMARY", "")).strip()
        # one entry may name several bins ("Biotonne, Gelbe Tonne, Restmülltonne")
        kinds = [k for word, k in BIN_KEYWORDS if word in summary.lower()]
        if not kinds and summary:          # e.g. "Tonnentausch": show its own text
            kinds = ["other:" + summary]
        day = out.setdefault(d, [])
        for k in kinds:
            if k not in day:
                day.append(k)
    return out


# ---------------------------------------------------------------- caching

class Cached:
    """Calls fn at most every ttl seconds; on failure keeps serving the last result."""

    def __init__(self, name: str, fn, ttl: float):
        self.name, self.fn, self.ttl = name, fn, ttl
        self.value, self.at, self.ok = None, 0.0, False
        self.lock = threading.Lock()

    def get(self, *args):
        with self.lock:
            if time.monotonic() - self.at < self.ttl and self.at:
                return self.value
            try:
                self.value, self.ok = self.fn(*args), True
                self.at = time.monotonic()
            except Exception as e:  # network, parse, auth ...
                log.warning("%s failed: %s", self.name, e)
                self.ok = False
                # retry after at most 2 minutes, not after the full ttl
                self.at = time.monotonic() - max(0.0, self.ttl - 120)
            return self.value


weather = Cached("weather", fetch_weather, 20 * 60)
trains = Cached("trains", fetch_trains, 60)
calendar = Cached("calendar", fetch_calendar, 30)
holidays = Cached("holidays", fetch_holidays, 12 * 3600)
bins = Cached("bins", fetch_bins, 6 * 3600)
