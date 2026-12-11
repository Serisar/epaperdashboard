# Family dashboard (e-paper)

Seeed XIAO ePaper Display Board **EE04** (ESP32-S3 Plus) with a Waveshare 7.5" V2
black/white panel (800×480, UC8179), mounted **portrait**. The firmware rotates the
rendered image by 180° (`PANEL_ROTATION` in `EE04_Dashboard.ino`) to match the mount.
Shows a shared family calendar, bin collections, holidays, weather and the next
trains at the local station. Calendar and image rendering run on a homeserver; the
board only downloads a finished 1-bit image. The texts are in German.

```
 iPhone / Android ──CalDAV──► cal.example.com  (Radicale)
                                    │
 Open-Meteo, Transitous,            ▼
 OpenHolidays, bin iCal ──► dash.example.com  (dashboard service: renders the 1-bit image)
                                    │  HTTPS, home network / Tailscale only
                                    ▼
                    EE04 wakes up every 5 min, fetches, draws, deep-sleeps
```

Plus a small web calendar (`webapp/`) to edit the same calendars in the browser.

## Layout of this repository

| Path | What |
|---|---|
| `server/radicale/` | CalDAV server (compose, config, access rules) → `/srv/docker/radicale` |
| `server/dashboard/` | Image service (Python, Pillow) → `/srv/docker/dashboard` |
| `server/family.env.example` | The two calendar users → `/srv/docker/family.env` |
| `server/setup.sh` | One-time server setup: secrets, service login, calendars |
| `server/set-password.sh` | Set a calendar password (run it yourself) |
| `server/Caddyfile.snippet` | `cal.` and `dash.` site blocks for Caddy |
| `server/Caddyfile.kalender.snippet` | `kalender.` site block (web calendar) |
| `firmware/EE04_Dashboard/` | Display firmware; needs `secrets.h` (from `secrets.h.example`) |
| `EE04_HelloWorld_Debug/` | Minimal sketch to test board and panel |
| `webapp/` | Web calendar (plain HTML/CSS/JS); needs `config.js` (from `config.example.js`) |
| `webapp/devserver.py` | Local test server: app + `/dav` proxy to a local Radicale |

## Configuration (not in git)

| File | Contents |
|---|---|
| `/srv/docker/family.env` | user names of the two calendar users |
| `/srv/docker/dashboard/.env` | display key, CalDAV password, bin iCal link, location (`LAT`/`LON`), station (`STOP_ID`, `STATION_NAME`), `CITY_LINES`/`CITY_SIDE`/`ARRIVAL_TEXT`, `CAL_USERS`, `HOLIDAY_REGION` — see `.env.example` |
| `webapp/config.js` | users shown in the login list and their tags |
| `firmware/EE04_Dashboard/secrets.h` | Wi-Fi, dashboard host, display key |

After changing `.env`: `docker compose up -d` in `/srv/docker/dashboard`.

## Calendars

| Calendar (folder) | Who can edit | Who can see | On the display |
|---|---|---|---|
| Gemeinsam (`a/gemeinsam`) | both | both | no tag |
| Geburtstage (`a/geburtstage`) | both | both | cake icon, age if a birth year is set |
| A (`a/privat`) | both | both | tag of A |
| B (`b/privat`) | both | both | tag of B |
| Privat (`<user>/vertraulich`) | owner | owner only | never shown |

`a` and `b` are the two users from `family.env`. User B sees the shared calendars and
each partner sees the other's calendar through symlinks (`b/gemeinsam`, `b/geburtstage`,
`b/a`, `a/b`), so both phones discover everything under their own login. The display
service has no access to the *Privat* calendars (rights file), and skips them in code
as well. Public and school holidays come from the OpenHolidays API; bin dates from an
iCal link (`BIN_ICS_URL`).

### Connecting a phone (Tailscale must be on when away from home)

- **iPhone:** Settings → Calendar → Accounts → Add Account → Other →
  *Add CalDAV Account*. Server `cal.example.com`, your user name and password.
- **Android:** install **DAVx⁵** → *Login with URL and user name* →
  `https://cal.example.com/`, user name, password → select the calendars.

## Web calendar

Home network / Tailscale only. "Angemeldet bleiben" keeps the login in the browser's
local storage, otherwise it lasts for the tab.

- Month and list view; calendars can be hidden via the chips below the header.
- Create, edit, move between calendars, delete. Repeating events are edited as a
  whole series (single occurrences cannot be changed separately in the web app;
  rules created on a phone are kept as "Benutzerdefiniert").
- **Importieren**: takes an `.ics` file (e.g. a Google Calendar export: calendar.google.com →
  Settings → Import & export → Export, unzip) with a preview to pick events and a
  target calendar. Series are imported with their exceptions; past events are skipped
  by default; events whose UID already exists are skipped, so importing twice is safe.
- Birthdays: choose the calendar *Geburtstage*; with a birth year the age is shown
  in the app and on the display (`X-BIRTH-YEAR`).
- The page footer credits the data sources used by the display.
- Caddy serves the files and forwards `/dav/*` to Radicale (`X-Script-Name: /dav`,
  `WWW-Authenticate` removed so the browser shows no login popup). Strict CSP.
- Deploy: copy `webapp/*.html|css|js|svg` (including `config.js`) to the site folder.
- Local test: run a Radicale on `127.0.0.1:5232`, then `python webapp/devserver.py`.

## Display firmware

Arduino IDE / arduino-cli, board **XIAO_ESP32S3_PLUS**, **PSRAM: OPI PSRAM**
(`sketch.yaml` sets both; the sketch refuses to compile without PSRAM). Needs the
**Seeed_GFX** library.

- `secrets.h`: Wi-Fi name/password, dashboard host and `DISPLAY_KEY` (from the server's `.env`).
- `root_ca.h`: Let's Encrypt trust anchors (ISRG Root X1, X2, Root YE).
- Buttons: **KEY0** redraw, **KEY1** next view (overview → station), **KEY2** overview.
- The server decides the sleep time (`X-Sleep`): every 5 minutes, night pause
  23:00–06:00. An unchanged image (ETag) is not redrawn.
- Battery: `adc / 4096 × 7.16` V (Seeed wiki), 40 readings per wake-up; the server
  maps the average to percent and logs every wake-up to `data/battery.csv`.
  Spread > 150 mV or a value outside 2.8–4.3 V means "no battery" (USB only) and
  shows "Akku –".
- The XIAO needs its external U.FL antenna, otherwise Wi-Fi does not work.
- Flashing only works while the board is awake: press RESET, then upload within
  ~45 s (after a reset it stays awake 30 s and repeats its log on USB serial).

### Over-the-air updates

Only the first OTA-capable build has to be flashed over USB; after that:

1. Compile and export the binary (Arduino IDE: *Sketch → Export Compiled Binary*, or
   `arduino-cli compile --build-path build …` → `build/EE04_Dashboard.ino.bin`).
2. Copy it to the server as `firmware/firmware.bin` next to the dashboard's
   `docker-compose.yml` (upload under another name, then `mv`, so the server never
   reads half a file):

   ```
   scp build/EE04_Dashboard.ino.bin <you>@<server>:/srv/docker/dashboard/firmware/firmware.bin.tmp
   ssh <you>@<server> mv /srv/docker/dashboard/firmware/firmware.bin.tmp /srv/docker/dashboard/firmware/firmware.bin
   ```

3. At its next wake-up (≤ 5 min, not during the night pause) the board sees that the
   server's MD5 differs from its own, downloads the file into its second app slot
   (the default 16 MB partition scheme has two 2 MB slots), checks the MD5 and restarts.
   A press on KEY0 starts this right away.

`/health` shows `firmware.running` (what the board reported last), `offered` and
`available`. A new build confirms itself once it has reached the server; if it crashes
or cannot reach the server in 4 tries (20 s apart), the bootloader returns to the old
build at the next start, and the old build will not install that MD5 again. Updates are
skipped below 3.55 V on battery.

## Troubleshooting

- **Display flashes, then fades to almost white, board restarts:** the ribbon cable lost
  contact, even if it looks seated. Unplug USB, open the connector latch, push the ribbon
  fully in (contacts facing **up** on the EE04), close the latch. When mounting, fix the
  ribbon with tape so it cannot pull on the connector.
- **"BUSY wait timed out" in the serial log:** ribbon inserted upside down.
- **No Wi-Fi:** the external U.FL antenna is missing or loose.
- Check whether the board talks to the server: `data/battery.csv` gets a line per
  wake-up (`boot` = reset/power-on, `timer` = normal 5-minute wake).

## Checking the service

- `https://dash.example.com/health` — which sources work.
- `https://dash.example.com/preview.png?view=main&key=<DISPLAY_KEY>` — the current image
  (`view=bahn` for the station view).

## Data sources and licenses

- Train times: [Transitous](https://transitous.org/) ([data sources](https://transitous.org/sources/)),
  map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
  Timetable information without guarantee.
- Weather: [Open-Meteo](https://open-meteo.com/) (CC BY 4.0).
- Holidays: [OpenHolidays API](https://www.openholidaysapi.org/).
- Icons: [Material Design Icons](https://pictogrammers.com/library/mdi/) (Pictogrammers Free License,
  see `server/dashboard/app/fonts/LICENSE`).

Private, non-commercial use. Code under the MIT license (`LICENSE`).
