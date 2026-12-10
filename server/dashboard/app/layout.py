"""Drawing for the EE04 family dashboard (portrait 480x800, 1-bit).

Pure layout: takes already-fetched data and returns PIL images. Data comes from
sources.py. Icons: Material Design Icons (Pictogrammers), Apache 2.0.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 800, 480          # panel, landscape (native orientation)
PW, PH = H, W            # portrait canvas the layout is drawn on
HERE = Path(__file__).parent

# Liberation Sans has the same metrics as Arial (used for the Windows previews).
FONT_REGULAR = os.environ.get("DASH_FONT", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
FONT_BOLD = os.environ.get("DASH_FONT_BOLD", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")
STATION_NAME = os.environ.get("STATION_NAME", "Bahnhof")   # header of the station view
ARRIVAL_TEXT = os.environ.get("ARRIVAL_TEXT", "endet hier")   # trains from the city ending here
FONT_MDI = os.environ.get("DASH_FONT_ICONS", str(HERE / "fonts" / "materialdesignicons-webfont.ttf"))


WD_SHORT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
WD_LONG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]
MDI = {
    "sunset": "\U000F059A",     # weather-sunset (sun on the horizon)
    "residual": "\U000F0D2E",   # sack       -> Restmüll
    "recycling": "\U000F044C",  # recycle    -> Gelber Sack / Wertstoffe
    "paper": "\U000F03D7",      # package-variant-closed -> Papier
    "bio": "\U000F032A",        # leaf       -> Bio
    "cake": "\U000F00EB",       # cake-variant -> birthday
    "holiday": "\U000F09D3",    # calendar-star -> holiday / special day
    "school": "\U000F0474",     # school -> school holidays
    "umbrella": "\U000F054A",   # umbrella (filled) -> rain probability
    "arrival": "\U000F0342",    # login (arrow into a door) -> train arriving here
    "bin_other": "\U000F0A7A",  # trash-can-outline -> other bin notices ("Tonnentausch")
}
BIN_NAMES = {"residual": "Restmüll", "bio": "Bio", "recycling": "Gelber Sack", "paper": "Papier"}
BIN_ORDER = ["residual", "bio", "recycling", "paper"]

_fonts: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
ROW = 23
GUTTER = 92
TIMECOL = 96


def wmo_icon(code: int) -> str:
    """WMO weather code (Open-Meteo) -> Material Design Icons weather glyph."""
    table = [
        ((0, 1), 0xF0599),                        # weather-sunny
        ((2,), 0xF0595),                          # weather-partly-cloudy
        ((3,), 0xF0590),                          # weather-cloudy
        ((45, 48), 0xF0591),                      # weather-fog
        ((51, 53, 55, 61, 63, 65), 0xF0597),      # weather-rainy: one drop
        ((80, 81, 82), 0xF0F33),                  # weather-partly-rainy: sun + drop (showers)
        ((56, 57, 66, 67), 0xF067F),              # weather-snowy-rainy: sleet / freezing rain
        ((71, 73, 75, 77, 85, 86), 0xF0598),      # weather-snowy
        ((95,), 0xF067E),                         # weather-lightning-rainy
        ((96, 99), 0xF0592),                      # weather-hail
    ]
    for codes, cp in table:
        if code in codes:
            return chr(cp)
    return chr(0xF0590)


def font(size: int, bold: bool = False, path: str | None = None) -> ImageFont.FreeTypeFont:
    p = path or (FONT_BOLD if bold else FONT_REGULAR)
    if (p, size) not in _fonts:
        _fonts[(p, size)] = ImageFont.truetype(p, size)
    return _fonts[(p, size)]


def mdi_font(size: int):
    return font(size, path=FONT_MDI)


def entries_for_day(events: list[dict], day: dt.date, now: dt.datetime) -> list[dict]:
    """Events touching `day`, each with a German time label for that day."""
    out = []
    for e in events:
        s, en = e["start"], e["end"]
        if isinstance(s, dt.datetime):
            sd, ed = s.date(), en.date() if en.time() > dt.time(0) else en.date() - dt.timedelta(days=1)
            if not (sd <= day <= ed) or en <= now:
                continue
            if sd == ed:
                label = f"{s:%H:%M}–{en:%H:%M}"
            elif day == sd:
                label = f"ab {s:%H:%M}"
            elif day == ed:
                label = f"bis {en:%H:%M}"
            else:
                label = "ganztägig"
            sort = (1, s.time() if day == sd else dt.time(0))
        else:
            if not (s <= day < en):
                continue
            days = (en - s).days
            label = f"Tag {(day - s).days + 1}/{days}" if days > 1 else "ganztägig"
            sort = (0, dt.time(0))
        out.append({**e, "label": label, "sort": sort})
    out.sort(key=lambda x: (x["kind"] == "event", x["sort"]))
    return out


def fit(draw: ImageDraw.ImageDraw, text: str, f, max_w: float) -> str:
    if draw.textlength(text, font=f) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=f) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def badge(draw, x, y, text, f, pad=4, h=None, align="left"):
    """Inverted (white on black) label; returns its width."""
    w = int(draw.textlength(text, font=f)) + 2 * pad
    h = h or f.size + 4
    if align == "right":
        x -= w
    draw.rounded_rectangle([x, y, x + w, y + h], radius=3, fill=0)
    draw.text((x + pad, y + h / 2), text, font=f, fill=1, anchor="lm")
    return w


def german_date(d: dt.date) -> str:
    return f"{WD_LONG[d.weekday()]}, {d.day}. {MONTHS[d.month - 1]}"


def short_dest(name: str, compact: bool = False) -> str:
    for a, b in ((" Hauptbahnhof", " Hbf"), (" Bahnhof", ""), ("Frankfurt (Main)", "Frankfurt"),
                 (" (Lahn)", ""), (" (Taunus)", ""), (" (Hessen)", "")):
        name = name.replace(a, b)
    if compact:
        name = name.replace(" Hbf", "")
    return name


def header(draw, now: dt.datetime, title: str | None = None, batt=78, width=W, stamp=True):
    draw.rectangle([0, 0, width, 54], fill=0)
    kw, stand, akku = f"KW {now.isocalendar().week}", f"Stand {now:%H:%M}", (f"Akku {batt} %" if batt is not None else "Akku –")
    if not stamp:   # variant used only to decide whether the content changed
        stand, akku = "Stand --:--", "Akku --"
    # Title left; the calendar week large and vertically centred; time and
    # battery small and stacked at the far right.
    sf = font(14, True)
    sw = max(draw.textlength(stand, font=sf), draw.textlength(akku, font=sf))
    draw.text((width - 10, 17), stand, font=sf, fill=1, anchor="rm")
    draw.text((width - 10, 38), akku, font=sf, fill=1, anchor="rm")
    kx = width - 10 - sw - 14
    draw.line([kx + 7, 12, kx + 7, 42], fill=1, width=1)
    kf = font(24, True)
    draw.text((kx - 4, 27), kw, font=kf, fill=1, anchor="rm")
    # Title in the space left of the calendar week. The date uses the short weekday
    # ("Do, 10. Dezember"), which always fits; only an unusually long custom title
    # (STATION_NAME) is set smaller.
    d = now.date()
    text = title or f"{WD_LONG[d.weekday()][:2]}, {d.day}. {MONTHS[d.month - 1]}"
    room = kx - 4 - draw.textlength(kw, font=kf) - 16 - 12
    tsize = 30 if width >= 700 else 24
    while tsize > 16 and draw.textlength(text, font=font(tsize, True)) > room:
        tsize -= 1
    draw.text((12, 27), text, font=font(tsize, True), fill=1, anchor="lm")


def person_tag(draw, x1, y, who):
    """Outlined, fixed-width tag (Ni / Na), right-aligned at x1."""
    w, h = 32, 19
    draw.rounded_rectangle([x1 - w, y, x1, y + h], radius=3, outline=0, width=2)
    draw.text((x1 - w / 2, y + h / 2), who, font=font(14, True), fill=0, anchor="mm")


def draw_calendar(draw, now, events, bins, x0, y0, x1, y1):
    """Agenda list, one block per day. Bin collections are the first entry of
    their day: all icons side by side, then the names separated by commas."""
    today = now.date()
    y = y0
    for i in range(21):
        day = today + dt.timedelta(days=i)
        items = entries_for_day(events, day, now)
        # known bins in a fixed order, other notices ("other:<text>") after them
        day_bins = sorted(bins.get(day, []), key=lambda b: BIN_ORDER.index(b) if b in BIN_ORDER else 99)
        if day_bins:
            items = [{"kind": "bins", "bins": day_bins, "who": None, "title": "", "label": ""}] + items
        lines = max(1, len(items))
        need = lines * ROW + 6
        if y + need > y1:
            # Last day only partly fits: show what fits, end with a "more" line.
            avail = int((y1 - y - 6) // ROW)
            if avail < 1:
                break
            if avail == 1:  # a lone "+ n weitere" says nothing; show the first entry instead
                items = items[:1]
            else:
                more = len(items) - (avail - 1)
                items = items[:avail - 1] + [{"kind": "more", "title": f"+ {more} weitere", "who": None, "label": ""}]
            lines, need = avail, avail * ROW + 6
        is_today = i == 0
        if is_today:
            draw.rounded_rectangle([x0 - 8, y - 5, x1 + 10, y + need - 3], radius=9, outline=0, width=2)
        if i < 2:
            draw.text((x0, y + 2), "Heute" if is_today else "Morgen", font=font(17, True), fill=0)
        else:
            # weekday and date in fixed columns with a thin divider, so every
            # date starts at the same x no matter how wide "Mi" or "Do" is
            draw.text((x0, y + 2), WD_SHORT[day.weekday()], font=font(17, True), fill=0)
            draw.line([x0 + 29, y + 4, x0 + 29, y + 18], fill=0, width=1)
            draw.text((x0 + 37, y + 2), f"{day.day:02d}.{day.month:02d}.", font=font(17, True), fill=0)
        ex = x0 + GUTTER
        if not items:
            draw.text((ex, y + 3), "–", font=font(16), fill=0)
        for k, e in enumerate(items):
            ly = y + k * ROW
            if e["kind"] == "more":
                draw.text((ex + TIMECOL, ly + 2), e["title"], font=font(16), fill=0)
                continue
            if e["kind"] == "bins":
                bx = ex
                for b in e["bins"]:
                    draw.text((bx, ly), MDI.get(b, MDI["bin_other"]), font=mdi_font(22), fill=0)
                    bx += 24
                names = ", ".join(BIN_NAMES.get(b) or b.split(":", 1)[-1] for b in e["bins"])
                draw.text((bx + 4, ly + 1), fit(draw, names, font(18), x1 - bx - 4), font=font(18), fill=0)
                continue
            if e["kind"] == "birthday":
                draw.text((ex, ly), MDI["cake"], font=mdi_font(20), fill=0)
            elif e["kind"] in ("holiday", "school"):
                draw.text((ex, ly), MDI[e["kind"]], font=mdi_font(20), fill=0)
            else:
                draw.text((ex, ly + 3), e["label"], font=font(15, True), fill=0)
            tx, maxw = ex + TIMECOL, x1 - ex - TIMECOL
            if e["kind"] in ("birthday", "holiday", "school"):
                tx, maxw = ex + 26, x1 - ex - 26
            if e["who"]:
                maxw -= 38
                person_tag(draw, x1, ly + 2, e["who"])
            f = font(18, True) if e["kind"] == "holiday" else font(18)
            draw.text((tx, ly + 1), fit(draw, e["title"], f, maxw), font=f, fill=0)
        y += need
        if not is_today:
            draw.line([x0 + GUTTER, y - 4, x1, y - 4], fill=0)


def ink_width(draw, text, f) -> tuple[float, float]:
    """(left offset, width) of the pixels a text actually draws, anchor 'ls'."""
    l, _, r, _ = draw.textbbox((0, 0), text, font=f, anchor="ls")
    return l, r - l


def text_centered(draw, cx, y, text, f, anchor_v="t"):
    """Draws text so its visible pixels are centred on cx (not its advance width)."""
    l, w = ink_width(draw, text, f)
    draw.text((cx - w / 2 - l, y), text, font=f, fill=0, anchor="l" + anchor_v)


def rain_label(draw, cx, cy, pct, size):
    """Umbrella icon + rain probability, centred together on cx."""
    text, tf, icf, gap = f"{pct}%", font(size, True), mdi_font(size + 4), 3
    il, iw = ink_width(draw, MDI["umbrella"], icf)
    tl, tw = ink_width(draw, text, tf)
    left = cx - (iw + gap + tw) / 2
    draw.text((left - il, cy), MDI["umbrella"], font=icf, fill=0, anchor="lm")
    draw.text((left + iw + gap - tl, cy), text, font=tf, fill=0, anchor="lm")


def draw_weather_column(draw, wx, now, x0, y0, x1):
    """Portrait: "Heute", sun times, today large, rain chart, then the next two days small.
    Returns the bottom y."""
    daily = wx["daily"]
    cx = (x0 + x1) / 2
    draw.text((cx, y0), "Heute", font=font(18, True), fill=0, anchor="mt")
    draw_sun_row(draw, wx, x0, x1, y0 + 38, gap=24, size=17)
    # today: icon + text block, centred as one group in the column
    glyph = wmo_icon(daily["weather_code"][0])
    l, _, r, _ = draw.textbbox((0, 0), glyph, font=mdi_font(80), anchor="mm")
    icon_w = r - l
    tmax, tmin = round(daily["temperature_2m_max"][0]), round(daily["temperature_2m_min"][0])
    t_max, t_min = f"{tmax}°", f"{tmin}°"
    rain = f"{daily['precipitation_probability_max'][0]}%"
    text_w = max(draw.textlength(t_max, font=font(32, True)), draw.textlength(t_min, font=font(20)),
                 24 + draw.textlength(rain, font=font(17, True)))
    gap = 12
    left = cx - (icon_w + gap + text_w) / 2
    draw.text((left + icon_w / 2, y0 + 104), glyph, font=mdi_font(80), fill=0, anchor="mm")
    tx = left + icon_w + gap
    draw.text((tx, y0 + 64), t_max, font=font(32, True), fill=0)
    draw.text((tx, y0 + 100), t_min, font=font(20), fill=0)
    draw.text((tx, y0 + 138), MDI["umbrella"], font=mdi_font(21), fill=0, anchor="lm")
    draw.text((tx + 24, y0 + 138), rain, font=font(17, True), fill=0, anchor="lm")
    draw_rain_chart(draw, wx, now, x0 + 4, y0 + 158, x1 - 4)
    # next two days
    y = y0 + 222
    draw.line([x0 + 4, y, x1 - 4, y], fill=0)
    y += 8
    colw = (x1 - x0) / 2
    for i in (1, 2):
        c = x0 + colw * (i - 1) + colw / 2
        d = dt.date.fromisoformat(daily["time"][i])
        text_centered(draw, c, y, f"{WD_SHORT[d.weekday()]} {d.day:02d}.", font(16, True))
        text_centered(draw, c, y + 42, wmo_icon(daily["weather_code"][i]), mdi_font(48), anchor_v="m")
        tmax, tmin = round(daily["temperature_2m_max"][i]), round(daily["temperature_2m_min"][i])
        text_centered(draw, c, y + 68, f"{tmax}° / {tmin}°", font(16, True))
        rain_label(draw, c, y + 96, daily["precipitation_probability_max"][i], 14)
    return y + 108


def draw_rain_chart(draw, wx, now, x0, y0, x1, gh=34):
    """Today's hourly rain probability, 0-24 h, one bar per hour."""
    probs = wx["hourly"]["precipitation_probability"][:24]
    bw = (x1 - x0) / 24
    gy = y0 + 4
    draw.line([x0, gy + gh, x1, gy + gh], fill=0)
    for h in range(24):
        p = probs[h] or 0
        bx = x0 + h * bw
        if p:
            draw.rectangle([bx + 1, gy + gh - gh * p / 100, bx + bw - 1, gy + gh], fill=0)
    for h in (0, 6, 12, 18, 24):
        draw.line([x0 + h * bw, gy + gh, x0 + h * bw, gy + gh + 3], fill=0)
        anchor = "la" if h == 0 else ("ra" if h == 24 else "ma")
        draw.text((x0 + h * bw, gy + gh + 4), str(h), font=font(12, True), fill=0, anchor=anchor)


def arrow(draw, cx, cy, up: bool, s=6):
    """Small solid up/down arrow (font arrows render poorly in 1-bit)."""
    if up:
        draw.polygon([(cx - s, cy + 1), (cx + s, cy + 1), (cx, cy - s)], fill=0)
        draw.rectangle([cx - 1, cy, cx + 1, cy + s], fill=0)
    else:
        draw.polygon([(cx - s, cy - 1), (cx + s, cy - 1), (cx, cy + s)], fill=0)
        draw.rectangle([cx - 1, cy - s, cx + 1, cy], fill=0)


def draw_sun_row(draw, wx, x0, x1, cy, gap=34, size=18):
    """Sunrise left, sun on the horizon in the middle, sunset right."""
    sr, ss = wx["daily"]["sunrise"][0][-5:], wx["daily"]["sunset"][0][-5:]
    cx = (x0 + x1) / 2
    f = font(size, True)
    draw.text((cx, cy), MDI["sunset"], font=mdi_font(32), fill=0, anchor="mm")
    draw.text((cx - gap, cy), sr, font=f, fill=0, anchor="rm")
    arrow(draw, cx - gap - draw.textlength(sr, font=f) - 9, cy, up=True, s=5)
    draw.text((cx + gap, cy), ss, font=f, fill=0, anchor="lm")
    arrow(draw, cx + gap + draw.textlength(ss, font=f) + 9, cy, up=False, s=5)


def train_status(r) -> str:
    if r["cancelled"]:
        return "fällt aus"
    return f"{r['delay']:+d}" if r["delay"] else ""


def train_time(draw, x, y, planned, delay, cancelled, tf):
    """Real time (planned + delay). A late one is underlined, so it is clear the
    delay is already included; a cancelled train keeps its planned time."""
    late = bool(delay) and delay > 0 and not cancelled
    t = planned if cancelled else planned + dt.timedelta(minutes=delay or 0)
    s = f"{t:%H:%M}"
    draw.text((x, y), s, font=tf, fill=0)
    if late:
        w = draw.textlength(s, font=tf)
        draw.rectangle([x, y + 18, x + w, y + 19], fill=0)


def draw_trains_compact(draw, rows, x0, y0, x1, y1, title="Bahnhof"):
    """One time column: departures, and arrivals of trains that end here (marked
    with an arrival icon and ARRIVAL_TEXT in bold) | line | destination | delay."""
    y = y0
    if title:
        draw.text((x0, y0), title, font=font(17, True), fill=0)
        y += 22
    tx, lx, dx = x0 + 20, x0 + 68, x0 + 118     # time, line, destination
    for c, t in ((tx, "Zeit"), (lx, "Linie"), (dx, "nach")):
        draw.text((c, y), t, font=font(12), fill=0)
    y += 16
    for r in rows:
        if y + 22 > y1:
            break
        tf = font(17, True)
        arrival = not r["dep"]
        if arrival:
            draw.text((x0 + 8, y + 10), MDI["arrival"], font=mdi_font(18), fill=0, anchor="mm")
            train_time(draw, tx, y, r["arr"], r.get("arr_delay"), r["cancelled"], tf)
        else:
            train_time(draw, tx, y, r["dep"], r.get("dep_delay"), r["cancelled"], tf)
        badge(draw, lx, y, r["line"], font(14, True), pad=4, h=20)
        # narrow column: a cancelled train is crossed out instead of saying "fällt aus"
        status = "" if r["cancelled"] else train_status(r)
        sw = draw.textlength(status, font=font(16, True)) + 4 if status else 0
        df = font(16, True) if arrival else font(16)
        dest = ARRIVAL_TEXT if arrival else short_dest(r["dest"], compact=True)
        draw.text((dx, y + 1), fit(draw, dest, df, x1 - dx - sw), font=df, fill=0)
        if status:
            draw.text((x1, y + 1), status, font=font(16, True), fill=0, anchor="ra")
        if r["cancelled"]:
            draw.line([x0, y + 10, x1, y + 10], fill=0, width=2)
        y += 24


def new_canvas(w=W, h=H):
    img = Image.new("1", (w, h), 1)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"  # no anti-aliasing: crisp 1-bit text
    return img, draw


# ---------------------------------------------------------------- views

def placeholder(draw, x0, y0, x1, y1, text):
    draw.text(((x0 + x1) / 2, (y0 + y1) / 2), text, font=font(16, True), fill=0, anchor="mm")


def render_main(now, wx, trains, events, bins, batt, stamp=True) -> Image.Image:
    """Portrait: calendar on top, weather (left) and trains (right) below.
    wx / trains may be None when the source is unavailable."""
    img, draw = new_canvas(PW, PH)
    header(draw, now, batt=batt, width=PW, stamp=stamp)
    weather_h = 338                      # height of draw_weather_column
    top = PH - weather_h - 4
    draw_calendar(draw, now, events, bins, 14, 68, PW - 20, top - 12)
    draw.line([8, top - 8, PW - 8, top - 8], fill=0, width=2)
    split = 206
    if wx:
        draw_weather_column(draw, wx, now, 6, top, split - 8)
    else:
        placeholder(draw, 6, top, split - 8, PH - 4, "Wetter nicht verfügbar")
    draw.line([split, top, split, PH - 4], fill=0, width=2)
    if trains is not None:
        draw_trains_compact(draw, trains, split + 10, top, PW - 10, PH - 2)
    else:
        placeholder(draw, split + 10, top, PW - 10, PH - 4, "Fahrplan nicht verfügbar")
    return img


def render_bahn(now, trains, batt, stamp=True) -> Image.Image:
    """Portrait station view: the full-width train list."""
    img, draw = new_canvas(PW, PH)
    header(draw, now, title=STATION_NAME, batt=batt, width=PW, stamp=stamp)
    if trains is not None:
        draw_trains_compact(draw, trains, 14, 64, PW - 14, PH - 4, title=None)
    else:
        placeholder(draw, 0, 60, PW, PH, "Fahrplan nicht verfügbar")
    return img


def to_panel_bytes(img: Image.Image) -> bytes:
    """1-bit image -> 48000 bytes for the 800x480 panel: rows MSB-first, 1 = black.
    Portrait images are rotated so their top lies on the panel's left edge
    (mount the display turned 90 degrees clockwise)."""
    img = img.convert("1")
    if img.height > img.width:
        img = img.rotate(90, expand=True)
    assert img.size == (W, H), img.size
    # PIL packs mode "1" as MSB-first with 1 = white; invert for 1 = black.
    return bytes(b ^ 0xFF for b in img.tobytes())
