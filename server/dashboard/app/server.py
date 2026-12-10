"""HTTP service for the EE04 family dashboard.

GET /display.bin?view=main|bahn&mv=<battery mV>&rssi=<dBm>&wake=<reason>
    Header X-Display-Key: <DISPLAY_KEY>
    -> 48000 bytes for the 800x480 panel (1 bit per pixel, 1 = black),
       ETag, and X-Sleep: seconds until the display should wake up next.
       If-None-Match with the current ETag -> 304 (no redraw needed).
       Header X-FW-MD5: MD5 of the running firmware. If FIRMWARE_PATH holds a
       different build, the answer carries X-FW-Update: <its MD5>.
GET /firmware.bin
    Header X-Display-Key -> the firmware image for over-the-air updates (X-MD5 header).
GET /preview.png?view=main|bahn&key=<DISPLAY_KEY>
    -> the same image as PNG, for checking in a browser.
GET /health
    -> source status as JSON.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import layout
import sources

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("dashboard")

TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Berlin"))
DISPLAY_KEY = os.environ.get("DISPLAY_KEY", "")
REFRESH_SECONDS = int(os.environ.get("REFRESH_SECONDS", "300"))
NIGHT_START = int(os.environ.get("NIGHT_START", "23"))   # hour; 0 disables the night pause
NIGHT_END = int(os.environ.get("NIGHT_END", "6"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
VIEWS = ("main", "bahn")
# Firmware for over-the-air updates; upload a new build here (see README).
FIRMWARE_PATH = Path(os.environ.get("FIRMWARE_PATH", "/firmware/firmware.bin"))
_fw_cache: dict = {"key": None, "md5": None}


def firmware_md5() -> str | None:
    """MD5 of the firmware file, recomputed only when the file changes."""
    try:
        st = FIRMWARE_PATH.stat()
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _fw_cache["key"] != key:
        _fw_cache.update(key=key, md5=hashlib.md5(FIRMWARE_PATH.read_bytes()).hexdigest())
    return _fw_cache["md5"]


last_battery: dict = {"pct": None, "mv": None, "at": None}
last_firmware: dict = {"running": None, "offered": None}

# LiPo / Li-ion open-circuit voltage (mV) -> charge (%), linear in between
BATTERY_CURVE = [(3300, 0), (3500, 5), (3600, 12), (3650, 20), (3700, 30), (3750, 40),
                 (3800, 50), (3900, 65), (4000, 80), (4100, 90), (4200, 100)]


# Without a battery (USB only) the charger keeps toggling and the reading jumps:
# a spread above this between the lowest and highest of the 40 readings means "no battery".
BATTERY_MAX_SPREAD = int(os.environ.get("BATTERY_MAX_SPREAD", "150"))


def battery_present(mv, mvmin, mvmax) -> bool:
    if mv is None or not 2800 <= mv <= 4300:
        return False
    if mvmin is not None and mvmax is not None and mvmax - mvmin > BATTERY_MAX_SPREAD:
        return False
    return True


def battery_percent(mv: int | None) -> int | None:
    if mv is None:
        return None
    if mv <= BATTERY_CURVE[0][0]:
        return 0
    for (v0, p0), (v1, p1) in zip(BATTERY_CURVE, BATTERY_CURVE[1:]):
        if mv <= v1:
            return round(p0 + (p1 - p0) * (mv - v0) / (v1 - v0))
    return 100


def sleep_seconds(now: dt.datetime) -> int:
    """Until the next refresh slot, or until the morning during the night pause."""
    if NIGHT_START and (now.hour >= NIGHT_START or now.hour < NIGHT_END):
        wake = now.replace(hour=NIGHT_END, minute=0, second=0, microsecond=0)
        if wake <= now:
            wake += dt.timedelta(days=1)
        return int((wake - now).total_seconds())
    secs = REFRESH_SECONDS - int(now.timestamp()) % REFRESH_SECONDS
    return max(60, secs)


LOG_HEADER = ["time", "mv", "mvmin", "mvmax", "percent", "rssi", "wake", "view"]


def log_battery(now, mv, mvmin, mvmax, pct, rssi, wake, view):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = DATA_DIR / "battery.csv"
        if path.exists():
            with path.open() as f:
                if f.readline().strip() != ",".join(LOG_HEADER):   # older format: keep it aside
                    path.rename(DATA_DIR / f"battery-{now:%Y%m%d-%H%M%S}.csv")
        new = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(LOG_HEADER)
            w.writerow([now.isoformat(timespec="seconds"), mv, mvmin, mvmax, pct, rssi, wake, view])
    except OSError as e:
        log.warning("battery log: %s", e)


def build(view: str, now: dt.datetime):
    """Returns (image, content image). The content image leaves out the update time
    and the battery level, so it only differs when something worth redrawing for
    changed; the ETag is computed from it."""
    batt = last_battery["pct"]
    trains = sources.trains.get(now)
    if view == "bahn":
        return (layout.render_bahn(now, trains, batt),
                layout.render_bahn(now, trains, batt, stamp=False))
    events = list(sources.calendar.get(now) or []) + list(sources.holidays.get(now.date()) or [])
    bins = sources.bins.get(now.date()) or {}
    wx = sources.weather.get()
    return (layout.render_main(now, wx, trains, events, bins, batt),
            layout.render_main(now, wx, trains, events, bins, batt, stamp=False))


def _int(q, name):
    try:
        return int(q[name][0])
    except (KeyError, ValueError, IndexError):
        return None


class Handler(BaseHTTPRequestHandler):
    server_version = "dashboard"
    sys_version = ""

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def _key_ok(self, q) -> bool:
        given = self.headers.get("X-Display-Key") or (q.get("key") or [""])[0]
        return bool(DISPLAY_KEY) and hmac.compare_digest(given.encode(), DISPLAY_KEY.encode())

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        now = dt.datetime.now(TZ)

        if url.path == "/health":
            status = {c.name: c.ok for c in (sources.weather, sources.trains, sources.calendar,
                                              sources.holidays, sources.bins)}
            fw = {**last_firmware, "available": firmware_md5()}
            return self._send(200, json.dumps({"sources": status, "battery": last_battery,
                                               "firmware": fw}).encode(), "application/json")

        if url.path not in ("/display.bin", "/preview.png", "/firmware.bin"):
            return self._send(404, b"not found")
        if not self._key_ok(q):
            return self._send(403, b"forbidden")

        if url.path == "/firmware.bin":
            try:
                data = FIRMWARE_PATH.read_bytes()
            except OSError:
                return self._send(404, b"no firmware")
            log.info("sending firmware %s (%d bytes)", hashlib.md5(data).hexdigest(), len(data))
            return self._send(200, data, "application/octet-stream",
                              {"X-MD5": hashlib.md5(data).hexdigest()})

        view = (q.get("view") or ["main"])[0]
        if view not in VIEWS:
            view = "main"

        if url.path == "/display.bin":
            mv, mvmin, mvmax = _int(q, "mv"), _int(q, "mvmin"), _int(q, "mvmax")
            pct = battery_percent(mv) if battery_present(mv, mvmin, mvmax) else None
            last_battery.update(pct=pct, mv=mv, mvmin=mvmin, mvmax=mvmax, at=now.isoformat(timespec="seconds"))
            log_battery(now, mv, mvmin, mvmax, pct, _int(q, "rssi"), (q.get("wake") or [""])[0], view)

        try:
            img, content = build(view, now)
        except Exception:
            log.exception("render failed")
            return self._send(500, b"render failed")

        if url.path == "/preview.png":
            buf = io.BytesIO()
            img.save(buf, "PNG")
            return self._send(200, buf.getvalue(), "image/png")

        data = layout.to_panel_bytes(img)
        etag = '"' + hashlib.sha1(content.tobytes()).hexdigest()[:16] + '"'
        headers = {"ETag": etag, "X-Sleep": str(sleep_seconds(now))}
        running = (self.headers.get("X-FW-MD5") or "").strip().lower()
        if running:
            available = firmware_md5()
            last_firmware.update(running=running, at=now.isoformat(timespec="seconds"))
            if available and available != running:
                headers["X-FW-Update"] = available
                last_firmware["offered"] = available
        if self.headers.get("If-None-Match") == etag:
            return self._send(304, b"", headers=headers)
        return self._send(200, data, "application/octet-stream", headers)


def main():
    if not DISPLAY_KEY:
        raise SystemExit("DISPLAY_KEY is not set")
    port = int(os.environ.get("PORT", "8080"))
    log.info("listening on :%d", port)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
