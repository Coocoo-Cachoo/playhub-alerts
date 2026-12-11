"""Local Qualifier watcher.

About once an hour, reads Play Hub around each home area in
bot_config.LQ_ZONES, finds Set Champs carrying a Local Qualifier template, and
posts to the LQ channel's webhook (LQ_WEBHOOK_URL):

  - one list per board in LQ_ZONES that the bot keeps editing, one line
    per event
  - a one-line alert for a new LQ Set Champ, pinged by that area's rules
  - an LQ Set Champ that was cancelled, or that lost its LQ template
  - a Set Champ template the bot has never seen (often a new season's LQ
    flag), so the template list can be updated

Run on its own:  LQ_FORCE=1 DRY_RUN=1 python lq.py
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import bot
from bot import C

WEBHOOK = os.environ.get("LQ_WEBHOOK_URL", "").strip()
DRY_RUN = os.environ.get("DRY_RUN") == "1" or not WEBHOOK
FORCE = os.environ.get("LQ_FORCE") == "1"
SENT = []  # alert messages posted this run (deleted after ALERT_TTL_HOURS)
ROUTER = "https://router.project-osrm.org/route/v1/driving/{},{};{},{}?overview=false"


# ---------------------------------------------------------------- Discord
def mentions_for(ping):
    """(text, allowed_mentions) for 'everyone', '<@user id>' or '<@&role id>'."""
    if ping == "everyone":
        return "@everyone", {"parse": ["everyone"]}
    if ping and ping.startswith("<@&"):
        return ping, {"roles": [ping[3:-1]]}
    if ping and ping.startswith("<@"):
        return ping, {"users": [ping.strip("<@!>")]}
    return "", {"parse": []}


def send(content, ping=None, embeds=None):
    text, allowed = mentions_for(ping)
    payload = {"content": (f"{text}\n{content}" if text else content)[:2000],
               "allowed_mentions": allowed}
    if embeds:
        payload["embeds"] = embeds
    else:
        payload["flags"] = 4  # no link previews
    if DRY_RUN:
        print(f"\n[DRY RUN LQ] {payload['content']}")
        for e in embeds or []:
            print(f"--- {e.get('title', '')}\n{e.get('description', '')}")
        return
    msg = bot.discord("POST", WEBHOOK + "?wait=true", payload)
    if msg.get("id"):
        SENT.append(msg["id"])


# ---------------------------------------------------------------- distance
def miles(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 7918 * math.asin(math.sqrt(a))


def drive_minutes(state, zone, lat, lon, key):
    """Driving time from the zone's home point, looked up once per store."""
    cache = state["lq"].setdefault("drive", {})
    ck = f"{zone['name']}:{key}"
    if ck in cache:
        return cache[ck]
    mins = None
    try:
        req = urllib.request.Request(ROUTER.format(zone["lon"], zone["lat"], lon, lat),
                                     headers={"User-Agent": bot.PLAYHUB_HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        mins = round(data["routes"][0]["duration"] / 60)
        time.sleep(1)  # the free router asks for at most one request a second
    except Exception:  # noqa: BLE001
        pass
    if mins is None:  # rough fallback; not cached so a real time replaces it later
        return round(miles(zone["lat"], zone["lon"], lat, lon) * 1.17 / 63 * 60)
    cache[ck] = mins
    return mins


# ---------------------------------------------------------------- Play Hub
def events_near(zone):
    q = urllib.parse.urlencode({
        "game_slug": "disney-lorcana", "latitude": zone["lat"], "longitude": zone["lon"],
        "num_miles": zone["search_miles"], "display_status": "upcoming", "page_size": 100})
    return bot.playhub_all(f"{bot.API}/events/?{q}")


def where(e):
    store = e.get("store") or {}
    lat, lon = store.get("latitude"), store.get("longitude")
    if lat is None:
        lon, lat = ((e.get("coordinates") or {}).get("coordinates") or [None, None])[:2]
    return lat, lon, store.get("id") or e["id"]


def cancelled(e):
    return (e.get("event_status") or "").upper() in ("CANCELLED", "CANCELED")


# ---------------------------------------------------------------- formatting
def fmt_drive(mins):
    h, m = divmod(int(mins), 60)
    return f"{h}h {m:02d}m" if h else f"{m} min"


def status_dot(f):
    return "🔴" if f["full"] else "🟢" if f["rph_open"] else "⏳"


def short_time(f):
    return f["start"].astimezone(f["tz"]).strftime("%-I:%M%p").replace(":00", "")


def event_line(f, e, mins, show_drive):
    bits = [f"{status_dot(f)} [{bot.display_name(f['store'])}]({f['url']})"]
    if f["city"]:
        bits.append(f["city"])
    bits.append(short_time(f))
    bits.append(f"{f['registered']}/{f['cap']}" if f["cap"] else "cap ?")
    if show_drive:
        bits.append(f"~{fmt_drive(mins)}")
    return " · ".join(bits)


def board_text(title, items, show_drive):
    """items: [(facts, event, mins)] → one message, grouped by day."""
    head = (f"## {title}\n-# 🟢 open · ⏳ not open yet · 🔴 full · "
            f"updated <t:{int(time.time())}:R>")
    if not items:
        return head + "\n\nNone right now."
    lines, day = [], None
    for f, e, mins in sorted(items, key=lambda x: x[0]["start"]):
        d = f["start"].astimezone(f["tz"]).date()
        if d != day:
            lines.append(f"\n**{d.strftime('%a, %b')} {d.day}**")
            day = d
        lines.append(event_line(f, e, mins, show_drive))
    out = head
    for i, line in enumerate(lines):
        rest = len(lines) - i
        if len(out) + len(line) + 60 > 2000:
            return out + f"\n-# …and more on Play Hub ({rest} lines cut)"
        out += "\n" + line
    return out


def update_board(lq, title, text):
    """Edit this board's message in place, or post it if it's missing."""
    boards = lq.setdefault("boards", {})
    payload = {"content": text, "allowed_mentions": {"parse": []}, "flags": 4}
    if DRY_RUN:
        print(f"\n[DRY RUN LQ BOARD]\n{text}")
        return
    mid = boards.get(title)
    if mid:
        try:
            bot.discord("PATCH", f"{WEBHOOK}/messages/{mid}", payload)
            return
        except urllib.error.HTTPError as err:
            if err.code not in (403, 404):
                raise
    boards[title] = bot.discord("POST", WEBHOOK + "?wait=true", payload)["id"]


def board_for(zone, mins):
    for limit, title in zone["boards"]:
        if mins <= limit:
            return title
    return None


# ---------------------------------------------------------------- main
def due(lq):
    last = lq.get("last_check")
    if FORCE or not last:
        return True
    gap = datetime.now(timezone.utc) - datetime.fromisoformat(last)
    return gap >= timedelta(minutes=C.LQ_CHECK_EVERY_MIN)


def run(state):
    first = "lq" not in state
    lq = state.setdefault("lq", {"events": {}, "templates_seen": []})
    if not DRY_RUN:
        bot.cleanup_alerts(lq.setdefault("alerts", []), WEBHOOK)
    if not due(lq):
        return
    print("Checking Local Qualifiers…")
    known = set(C.LQ_TEMPLATES) | set(C.REGULAR_TEMPLATES) | set(lq["templates_seen"])
    seen_now, new_templates = {}, {}

    for zone in C.LQ_ZONES:
        listed = events_near(zone)
        # Set Champ templates we don't know yet (checked on every zone's list).
        for e in bot.find_set_championships(listed):
            t = e.get("event_configuration_template")
            if t and t not in known:
                new_templates.setdefault(t, e)
        for e in listed:
            if e.get("event_configuration_template") not in C.LQ_TEMPLATES or cancelled(e):
                continue
            lat, lon, key = where(e)
            if lat is None:
                continue
            mins = drive_minutes(state, zone, lat, lon, key)
            if board_for(zone, mins):
                seen_now[str(e["id"])] = (e, zone, mins)
    print(f"  {len(seen_now)} LQ Set Champ(s) inside the drive limits")

    for t, e in new_templates.items():
        lq["templates_seen"].append(t)
        if first:
            continue
        f = bot.event_facts(e)
        send("🧩 **New Set Championship template spotted on Play Hub.** "
             "This is often a new season's LQ flag. If it's an LQ, add it to LQ_TEMPLATES.\n"
             f"Template `{t}`\nExample: **{bot.display_name(f['store'])}**, {f['city']} · {f['url']}",
             ping=C.LQ_MENTION)

    boards = {title: [] for z in C.LQ_ZONES for _, title in z["boards"]}
    for eid, (e, zone, mins) in seen_now.items():
        f = bot.event_facts(e)
        title = board_for(zone, mins)
        boards[title].append((f, e, mins))
        rec = lq["events"].get(eid)
        lq["events"][eid] = {"zone": zone["name"], "start": f["start"].isoformat(),
                             "store": f["store"], "url": f["url"]}
        if rec or first:
            continue
        small = zone.get("everyone_max_cap") and f["cap"] and f["cap"] <= zone["everyone_max_cap"]
        when = f["start"].astimezone(f["tz"]).strftime("%a %b %-d")
        send(f"🏅 **New LQ Set Champ** · {title}\n"
             f"{when} · {event_line(f, e, mins, title != zone['boards'][0][1])}",
             ping="everyone" if small else zone["ping"])

    for z in C.LQ_ZONES:
        for i, (_, title) in enumerate(z["boards"]):
            update_board(lq, title, board_text(title, boards[title], show_drive=i > 0))

    # LQ events we knew that weren't listed this time: cancelled, unflagged, or a hiccup.
    now = datetime.now(timezone.utc)
    for eid, rec in list(lq["events"].items()):
        if datetime.fromisoformat(rec["start"]) < now:
            del lq["events"][eid]
            continue
        if eid in seen_now:
            continue
        e = bot.playhub_get(f"{bot.API}/events/{eid}/")
        if e is None or cancelled(e):
            send(f"❌ **LQ Set Champ cancelled or removed:** {bot.display_name(rec['store'])}\n{rec['url']}")
            del lq["events"][eid]
        elif e.get("event_configuration_template") not in C.LQ_TEMPLATES:
            send("⚠️ **An LQ Set Champ lost its LQ template.** Either the store changed it, "
                 "or Play Hub changed how LQs are marked and the bot needs updating.\n"
                 f"{bot.display_name(rec['store'])} · {rec['url']}", ping=C.LQ_MENTION)
            del lq["events"][eid]

    bot.remember_alerts(lq.setdefault("alerts", []), SENT)
    lq["last_check"] = bot.now_iso()


if __name__ == "__main__":
    st = bot.load_state() or {"events": {}, "tickets": {}, "unmatched_tickets": {}}
    run(st)
    if os.environ.get("LQ_SAVE") == "1":
        bot.save_state(st)
