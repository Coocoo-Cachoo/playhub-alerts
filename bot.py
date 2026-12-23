"""Set Championship Discord bot.

Checks Ravensburger Play Hub (and a few store websites that sell tickets)
for Lorcana Set Championships near a home area, posts to Discord through a
webhook, and keeps one "Upcoming Set Championships" message up to date.

Run:  DISCORD_WEBHOOK_URL=... python bot.py
Test without posting:  DRY_RUN=1 python bot.py
Settings live in bot_config.py and memory in data/setchamps_state.json, both
in the private folder named by BOT_PRIVATE_DIR (see bot_config.example.py).
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
# Settings and memory can live in a separate private checkout (BOT_PRIVATE_DIR),
# so this code can be public while store notes and rules stay private.
PRIVATE_DIR = os.environ.get("BOT_PRIVATE_DIR", "").strip()
if PRIVATE_DIR and os.path.exists(os.path.join(PRIVATE_DIR, "bot_config.py")):
    sys.path.append(os.path.abspath(PRIVATE_DIR))  # after this folder: our own code wins
else:
    PRIVATE_DIR = HERE
import bot_config as C  # noqa: E402

STATE_PATH = os.path.join(PRIVATE_DIR, "data", "setchamps_state.json")
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
DRY_RUN = os.environ.get("DRY_RUN") == "1" or not WEBHOOK
HOME = ZoneInfo(C.HOME_TZ)
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}


# ---------------------------------------------------------------- helpers
def starts(name, prefixes):
    n = norm(name)
    return any(n.startswith(norm(p)) for p in prefixes)


def norm(s):
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower().replace("’", "'").replace("'", ""))


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_state():
    if not os.path.exists(STATE_PATH):
        return None
    with open(STATE_PATH) as f:
        return json.load(f)


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


# ---------------------------------------------------------------- Discord
def discord(method, url, payload=None):
    if DRY_RUN:
        p = payload or {}
        print(f"\n[DRY RUN] {method}\n{p.get('content', '')}")
        for e in p.get("embeds", []):
            print(f"--- embed (color {e['color']:06x}) {e.get('title', '')}\n{e['description']}"
                  + (f"\n[image] {e['image']['url']}" if e.get("image") else ""))
        return {"id": "dry-run"}
    data = json.dumps(payload).encode() if payload is not None else None
    for _ in range(5):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Content-Type": "application/json", "User-Agent": "SetChampsBot/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = float(json.loads(e.read() or b"{}").get("retry_after", 2))
                time.sleep(wait + 0.5)
                continue
            raise
    raise RuntimeError("Discord kept rate-limiting")


SENT = []  # alert messages posted this run (deleted after ALERT_TTL_HOURS)


def post(content, everyone=False, embeds=None):
    payload = {
        "content": content[:2000],
        "allowed_mentions": {"parse": ["everyone"] if everyone else []},
    }
    if embeds:
        payload["embeds"] = embeds
    else:
        payload["flags"] = 4  # don't unfurl links into big previews
    msg = discord("POST", WEBHOOK + "?wait=true", payload)
    if not DRY_RUN and msg.get("id"):
        SENT.append(msg["id"])
    return msg


def remember_alerts(lst, ids):
    lst.extend({"id": i, "at": now_iso()} for i in ids)
    ids.clear()


def cleanup_alerts(lst, webhook):
    """Delete this bot's alert posts once they're older than ALERT_TTL_HOURS."""
    ttl = getattr(C, "ALERT_TTL_HOURS", 0)
    if not ttl or not webhook or DRY_RUN:
        return
    cutoff = datetime.now(timezone.utc).timestamp() - ttl * 3600
    for a in list(lst):
        if datetime.fromisoformat(a["at"]).timestamp() > cutoff:
            continue
        try:
            discord("DELETE", f"{webhook}/messages/{a['id']}")
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404):  # already gone is fine; otherwise try next run
                print(f"  could not delete an old alert ({e.code})", file=sys.stderr)
                continue
        lst.remove(a)


def when_line(start, tz=None):
    """'Saturday, January 16 · 12:00 PM PT' (+ the store's own time if it differs)."""
    def one(z):
        t = start.astimezone(z)
        zone = re.sub(r"^([A-Z])[SD]T$", r"\1T", t.strftime("%Z"))  # PST/PDT -> PT
        return f"{t.strftime('%-I:%M %p')} {zone}"
    home = start.astimezone(HOME)
    line = f"{home.strftime('%A, %B')} {home.day} · {one(HOME)}"
    if tz and start.astimezone(tz).utcoffset() != home.utcoffset():
        line += f" ({one(tz)} local)"
    return line


def alert_post(store, city_line, event_name, when, seats, price, buy_url, playhub_url, note,
               lq=False, playhub_open=False):
    """The urgent @everyone post when seats can be picked up. One fact per line,
    the sign-up link first, so it reads at a glance on a phone."""
    links = []
    if buy_url:
        links.append(f"[**Buy ticket**]({buy_url})")
    if playhub_url and (playhub_open or not buy_url):
        links.append(f"[Register on Play Hub]({playhub_url})")
    lines = [f"## 👉 {' · '.join(links)}" if links else "",
             f"📅 **{when}**" if when else "📅 Date not listed yet",
             f"📍 {store}" + (f" · {city_line}" if city_line else ""),
             f"🏆 {event_name}" + (" · 🏅 LQ" if lq else ""),
             f"👥 {seats}" if seats else "",
             f"💵 {price} entry" if price else "",
             f"🔗 [Play Hub listing]({playhub_url})" if playhub_url and buy_url and not playhub_open else "",
             f"-# {note}" if note else "",
             "-# ⚡ Spots go fast."]
    embed = {"title": f"🚨 SET CHAMP SIGN-UPS OPEN · {C.MAX_PLAYERS_FOR_EVERYONE} PLAYERS OR LESS",
             "description": "\n".join(x for x in lines if x)[:4000], "color": C.ALERT_COLOR}
    if C.SIGNUP_GIF:
        embed["image"] = {"url": C.SIGNUP_GIF}
    short = f"{store} · {when.split(' · ')[0]}" if when else store
    post(f"@everyone\n# 🚨 SIGN UP NOW: {short}", everyone=True, embeds=[embed])


def seats_text(cap, left=None, registered=None):
    if left is not None and cap:
        return f"{left} of {cap} seats left"
    if left is not None:
        return f"{left} seats left"
    if registered and cap:
        return f"{registered}/{cap} signed up"
    return f"{cap} players max" if cap else ""


def signup_alert(f, ticket):
    """@everyone for a Play Hub event whose seats can be picked up now."""
    city = ""
    if f["city"] and norm(f["city"]) not in [norm(c) for c in C.LOCAL_CITIES]:
        city = f"**{f['city']}, {STATE_NAMES.get(f['state'], f['state'])}**"
    buy = ticket["url"] if ticket and ticket["available"] else None
    alert_post(display_name(f["store"]), city, f"{f['set']} Set Championship",
               when_line(f["start"], f["tz"]),
               seats_text(f["cap"], (ticket or {}).get("left") if buy else None,
                          None if buy else f["registered"]),
               (ticket or {}).get("price"), buy, f["url"], note_for(f["store"]), f.get("lq"),
               playhub_open=f["rph_open"] and not f["full"])


def webhook_channel():
    """Which channel the webhook currently posts to (changes if you move it in Discord)."""
    if DRY_RUN:
        return "dry-run"
    try:
        return str(discord("GET", WEBHOOK).get("channel_id"))
    except Exception as err:  # noqa: BLE001
        print(f"  could not look up webhook channel: {err}", file=sys.stderr)
        return None


def payload_key(payload):
    """Fingerprint of a list message, ignoring its "Updated <t:…:R>" stamp,
    so the message is only edited when something on it actually changed."""
    p = json.loads(json.dumps(payload))
    p["content"] = re.sub(r"<t:\d+:R>", "", p.get("content", ""))
    return hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()[:16]


CHANNEL_CHECK_EVERY_S = 1800  # look for a moved webhook at most this often


def edit_or_post_pinned(state, payload):
    payload = dict(payload, allowed_mentions={"parse": []})
    mid = state.get("pinned_message_id")
    key = payload_key(payload)
    same = bool(mid) and state.get("pinned_key") == key
    if same and not DRY_RUN and time.time() - state.get("channel_checked_at", 0) < CHANNEL_CHECK_EVERY_S:
        return  # nothing changed; leave the message alone
    channel = webhook_channel()
    state["channel_checked_at"] = time.time()
    moved = bool(channel and state.get("pinned_channel_id") and channel != state["pinned_channel_id"])
    if moved:
        print("  webhook was moved to another channel; posting a fresh list there", file=sys.stderr)
    if same and not moved and not DRY_RUN:
        return
    if mid and not moved and not DRY_RUN:
        try:
            discord("PATCH", f"{WEBHOOK}/messages/{mid}", payload)
            if channel:
                state["pinned_channel_id"] = channel
            state["pinned_key"] = key
            print("  list message updated")
            return
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404):
                raise
            print("  list message not found; posting a new one", file=sys.stderr)
    msg = discord("POST", WEBHOOK + "?wait=true", payload)
    if not DRY_RUN:
        state["pinned_message_id"] = msg["id"]
        state["pinned_channel_id"] = str(msg.get("channel_id") or channel)
        state["pinned_key"] = key
        post("📌 New **Upcoming Set Championships** list posted above. Pin it so it's easy to find.")


# ---------------------------------------------------------------- Play Hub
API = "https://api.ravensburgerplay.com/api/v2"
PLAYHUB_HEADERS = {
    "User-Agent": "PlayHubAlerts/1.0 (community Discord alerts)",
    "Accept": "application/json",
    "Origin": "https://tcg.ravensburgerplay.com",
    "Referer": "https://tcg.ravensburgerplay.com/",
}


def playhub_get(url, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=PLAYHUB_HEADERS)
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            time.sleep(0.25)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == tries - 1:
                raise
        except Exception:  # noqa: BLE001
            if attempt == tries - 1:
                raise
        time.sleep(2 * (attempt + 1))


def playhub_all(url):
    out, page = [], 1
    while True:
        data = playhub_get(f"{url}&page={page}")
        if not data:
            return out
        out.extend(data.get("results", []))
        if not data.get("next"):
            return out
        page += 1


def set_in_name(name):
    n = norm(name)
    for st in sorted(C.SETS, key=len, reverse=True):
        if norm(st) in n:
            return st
    return None


def find_set_championships(events):
    """Official Set Champs share an event template; most are named 'Set Champ...'.
    Each one gets e['_set']: the set named by most events on its template."""
    by_template = defaultdict(list)
    for e in events:
        if e.get("event_configuration_template"):
            by_template[e["event_configuration_template"]].append(e)
    chosen = []
    for template, evs in by_template.items():
        named = [e for e in evs if re.search(r"set\s*champ", e.get("name") or "", re.I)]
        if len(named) / len(evs) < 0.6:
            continue
        sets = Counter(x for x in (set_in_name(e.get("name")) for e in evs) if x)
        label = sets.most_common(1)[0][0] if sets else None
        for e in evs:
            e["_set"] = label or set_in_name(e.get("name")) or f"Unnamed set ({template[:6]})"
        chosen.extend(evs)
    return chosen


def upcoming_set_champs():
    q = urllib.parse.urlencode({
        "game_slug": "disney-lorcana",
        "latitude": C.LATITUDE,
        "longitude": C.LONGITUDE,
        "num_miles": C.RADIUS_MILES,
        "display_status": "upcoming",
        "page_size": 100,
    })
    events = playhub_all(f"{API}/events/?{q}")
    scs = find_set_championships(events)
    out = []
    for e in scs:
        store = e.get("store") or {}
        if store.get("id") in C.EXCLUDE_STORE_IDS:
            continue
        if (e.get("event_status") or "SCHEDULED").upper() in ("CANCELLED", "CANCELED"):
            continue
        out.append(e)
    return out


def event_facts(e):
    store = e.get("store") or {}
    tz = ZoneInfo(e.get("timezone") or C.HOME_TZ)
    start = datetime.fromisoformat(e["start_datetime"].replace("Z", "+00:00"))
    cap = e.get("capacity")
    reg = e.get("registered_user_count") or 0
    life = ((e.get("settings") or {}).get("event_lifecycle_status") or "").upper()
    return {
        "id": str(e["id"]),
        "store": store.get("name") or "Unknown store",
        "city": store.get("city") or "",
        "state": store.get("state") or "",
        "tz": tz,
        "start": start,
        "home_date": start.astimezone(HOME).date(),
        "local_date": start.astimezone(tz).date(),
        "cap": cap,
        "registered": reg,
        "full": bool(cap) and reg >= cap,
        "rph_open": life == "REGISTRATION_OPEN",
        "url": f"https://tcg.ravensburgerplay.com/events/{e['id']}",
        "set": e.get("_set") or "Unknown set",
        "lq": e.get("event_configuration_template") in getattr(C, "LQ_TEMPLATES", {}),
    }


# ---------------------------------------------------------------- ticket sites
def http_get(url, accept="text/html"):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def is_sc_ticket(title):
    """A Lorcana Set Championship ticket: the title says "set champ(ionship)"
    and names either Lorcana or a Lorcana set. Stores don't always write
    "Lorcana" (one store's ticket is just "Hyperia City
    Set Championship"), so a set name from bot_config.SETS counts too.
    Spaces are ignored, so "SetChamp" and "Set-Championship" also match."""
    t = norm(title).replace(" ", "")
    if not any(norm(w).replace(" ", "") in t for w in C.TICKET_WORDS):
        return False
    return "lorcana" in t or any(norm(st).replace(" ", "") in t for st in C.SETS)


def read_shopify(src):
    base = src["url"].rstrip("/")
    data = json.loads(http_get(base + "/products.json?limit=250", "application/json"))
    root = base.split("/collections/")[0]
    out = []
    for p in data.get("products", []):
        out.append({
            "title": p["title"],
            "url": f"{root}/products/{p['handle']}",
            "available": any(v.get("available") for v in p.get("variants", [])),
            "text": p.get("body_html") or "",
            "price": _price(None, "$" + str((p.get("variants") or [{}])[0].get("price") or "")),
        })
    return out


def read_bigcommerce(src):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(http_get(src["url"]), "html.parser")
    out, seen = [], set()
    for card in soup.select("article.card"):
        a = card.select_one(".card-title a")
        if not a or a.get("href") in seen:
            continue
        seen.add(a.get("href"))
        out.append({
            "title": a.get_text(strip=True),
            "url": a.get("href"),
            "available": "out of stock" not in card.get_text(" ").lower(),
        })
    for t in out:  # the product page has the seat cap, stock, price and the add-to-cart button
        if not is_sc_ticket(t["title"]):
            continue
        try:
            psoup = BeautifulSoup(http_get(t["url"]), "html.parser")
        except Exception:  # noqa: BLE001  (can't confirm checkout, so no ping this check)
            t["available"] = False
            continue
        t["text"] = psoup.get_text(" ")
        view = psoup.select_one(".productView") or psoup  # not the related-products strip
        text = view.get_text(" ")
        cart = view.select_one("#form-action-addToCart, [data-button-type='add-cart'], "
                               "input[value*='Add to Cart' i]")
        left = re.search(r"current\s+stock:?\s*(\d+)", text, re.I)
        t["left"] = int(left.group(1)) if left else None
        t["price"] = _price(view.select_one("[data-product-price-without-tax], .price--withoutTax"),
                            text)
        t["available"] = bool(
            t["available"] and cart is not None and not cart.has_attr("disabled")
            and not re.search(r"\bout of stock\b|\bsold out\b", text, re.I)
            and (t["left"] is None or t["left"] > 0))
    return out


def _price(el, text=""):
    """'$25.00' from a price element, else the first price in the text."""
    m = re.search(r"\$\s?(\d{1,4}(?:\.\d{2})?)", el.get_text(" ") if el else text)
    if not m:
        return None
    v = float(m.group(1))
    return f"${v:.0f}" if v == int(v) else f"${v:.2f}"


def read_rendered(src):
    """Script-built pages: open in headless Chrome and read the visible text."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:  # only installed on the runs that need it
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "playwright"], check=True)
        from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except Exception:  # noqa: BLE001
            browser = p.chromium.launch()
        page = browser.new_page(user_agent=BROWSER_UA)
        page.goto(src["url"], wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)
        out, seen = [], set()
        # Show the next month too, if there's a "next" button.
        for _ in range(2):
            lines = [x.strip() for x in page.inner_text("body").splitlines() if x.strip()]
            for i, line in enumerate(lines):
                if line not in seen and is_sc_ticket(line):
                    seen.add(line)
                    near = " ".join(lines[i:i + 8]).lower()  # the event's own card
                    sold = re.search(r"sold out|\bfull\b|waitlist|waiting list|closed", near)
                    buy = re.search(r"\b(register|buy|book|get tickets?|sign up|add to cart|checkout)\b", near)
                    out.append({"title": line, "url": src["url"], "available": bool(buy and not sold),
                                "text": near})
            nxt = page.locator("button[aria-label*='next' i], button:has-text('Next')")
            if nxt.count() == 0:
                break
            nxt.first.click()
            page.wait_for_timeout(2500)
        browser.close()
    return out


def read_bookwhen(src):
    """Bookwhen booking pages. One page per location account.
    A page only lists the next several events, so the Lorcana-only view is
    read too; it reaches Set Champs that are weeks out. Links open the event
    itself, with its "Add to basket" button."""
    from bs4 import BeautifulSoup
    out = []
    for account, store in src["accounts"].items():
        page = f"https://bookwhen.com/{account}"
        rows = {}
        for url in (f"{page}?tags=Lorcana", page):
            soup = BeautifulSoup(http_get(url), "html.parser")
            for row in soup.select("tr[data-hook=agenda_list_item]"):
                if row.get("data-event"):
                    rows.setdefault(row["data-event"], (row, url))
        for ev, (row, url) in rows.items():
            title = row.select_one(".summary").get_text(" ", strip=True) if row.select_one(".summary") else ""
            m = re.search(r"-(\d{8})\d{6}$", ev)
            text = row.get_text(" ").lower()
            out.append({
                "title": title,
                "url": f"{url}#focus={ev}",
                "available": not re.search(r"\bfull\b|sold out|waiting list|waitlist", text),
                "store": store,
                "text": row.get_text(" "),
                "date": (int(m.group(1)[4:6]), int(m.group(1)[6:8])) if m else None,
            })
    return out


BUY_WORDS = ("add to cart", "purchase", "buy now", "buy ticket", "register", "sign up")


def _page_facts(url):
    """(soup, page text, date of the event or None) for a Squarespace page."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(http_get(url), "html.parser")
    main = soup.select_one("main") or soup
    when = None
    for t in main.select("time[datetime]"):
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", t.get("datetime", ""))
        if m:
            when = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
            break
    return soup, main.get_text(" "), when


def _can_buy(soup):
    """A buy or register button is on the page and nothing says sold out."""
    main = soup.select_one("main") or soup
    if re.search(r"\bsold\s*out\b", main.get_text(" "), re.I):
        return False
    for el in main.select("button, a, input[type=submit]"):
        label = (el.get_text(" ") or el.get("value") or "").strip().lower()
        cls = " ".join(el.get("class") or []).lower()
        if "add-to-cart" in cls or any(label.startswith(w) for w in BUY_WORDS):
            return True
    return False


def read_squarespace(src):
    """Squarespace stores that sell event entries from their own site.
    Reads the listing pages in src["urls"] (an events page, a shop page),
    opens each upcoming Set Champ on them, and follows a product link from
    the event page if the entry is sold as a product. A ticket counts as
    open only when the page has a buy/register button and isn't sold out."""
    from bs4 import BeautifulSoup
    root = re.match(r"https?://[^/]+", src["urls"][0]).group(0)
    found = {}
    for list_url in src["urls"]:
        soup = BeautifulSoup(http_get(list_url), "html.parser")
        for a in soup.select("a[href]"):
            href = urllib.parse.urljoin(root + "/", a["href"].split("?")[0])
            if not href.startswith(root) or href.rstrip("/") == list_url.rstrip("/"):
                continue
            text = a.get_text(" ", strip=True)
            if not is_sc_ticket(text):  # "View Event" links: take the title from their card
                box = a.find_parent(["article", "li"])
                heads = box.select("h1, h2, h3") if box else []
                text = heads[0].get_text(" ", strip=True) if len(heads) == 1 else ""
            if is_sc_ticket(text):
                found.setdefault(href, text)
    out, today = [], datetime.now(HOME).date()
    for url, title in found.items():
        soup, text, when = _page_facts(url)
        if when and when < today:
            continue  # past event still linked from the site
        buy_url, can_buy = url, _can_buy(soup)
        if not can_buy:  # entry sold as a separate product: follow its link
            for a in (soup.select_one("main") or soup).select("a[href*='/p/'], a[href*='/shop']"):
                prod = urllib.parse.urljoin(root + "/", a["href"])
                if not prod.startswith(root):
                    continue
                psoup, ptext, _ = _page_facts(prod)
                buy_url, can_buy, text = prod, _can_buy(psoup), text + " " + ptext
                break
        h1 = soup.select_one("main h1")
        out.append({
            "title": h1.get_text(" ", strip=True) if h1 else title,
            "url": buy_url,
            "available": can_buy,
            "text": text,
            "date": (when.month, when.day) if when else None,
        })
    return out


READERS = {"bookwhen": read_bookwhen, "shopify": read_shopify, "bigcommerce": read_bigcommerce,
           "rendered": read_rendered, "squarespace": read_squarespace}

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def dates_in_title(title):
    """(month, day) pairs written like 1/2, 01.02.27, Jan 2nd, January 2."""
    t = title.lower()
    found = [(int(m), int(d)) for m, d in re.findall(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-]\d{2,4})?\b", t)]
    for mon, day in re.findall(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})", t):
        found.append((MONTHS[mon], int(day)))
    return [(m, d) for m, d in found if 1 <= m <= 12 and 1 <= d <= 31]


def ticket_store(src, title):
    for store, words in (src.get("host_hint") or {}).items():
        if any(w in title.lower() for w in words):
            return store
    hinted = set((src.get("host_hint") or {}).keys())
    rest = [s for s in src["stores"] if s not in hinted]
    return (rest or src["stores"])[0]


def match_ticket(ticket, store_prefix, facts_list):
    candidates = [f for f in facts_list if starts(f["store"], [store_prefix])]
    dates = [ticket["date"]] if ticket.get("date") else dates_in_title(ticket["title"])
    if dates:
        hits = [f for f in candidates if (f["local_date"].month, f["local_date"].day) in dates]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None  # ambiguous
    return candidates[0] if len(candidates) == 1 and not dates else None


CAP_PATTERNS = [
    r"\b(\d{1,3})\s*(?:players?|seats?|spots?|participants?)\b(?!\s*(?:left|remaining|available|open))",
    r"\b(?:max(?:imum)?|cap(?:acity)?|limit(?:ed)?(?:\s+to)?)\D{0,12}(\d{1,3})\b",
]


def ticket_cap(ticket):
    """Seat count written in a ticket's title or description ("16 players max")."""
    text = re.sub(r"<[^>]+>", " ", f"{ticket.get('title', '')} {ticket.get('text', '')}")
    for pat in CAP_PATTERNS:
        for m in re.finditer(pat, text, re.I):
            n = int(m.group(1))
            if 4 <= n <= 256:
                return n
    return None


def small_enough(f):
    return bool(f["cap"]) and f["cap"] <= C.MAX_PLAYERS_FOR_EVERYONE


def source_needed(src, state, facts_list):
    """Every store ticket site is read on every ticket check (at most every
    TICKET_EVERY_MIN minutes), because a store can put tickets up before its
    event is on Play Hub, and those get the same @everyone (Dec 21 rule)."""
    return True


# {event_id: ticket link} for every matched event, including ones too big for
# an @everyone. Only used for links on posts and the list, never for pings.
TICKET_LINKS = {}


def gather_tickets(state, facts_list):
    """Returns {event_id: ticket} and a list of tickets with no matching event."""
    by_event, unmatched = {}, []
    errors = state.setdefault("source_errors", {})
    for src in C.TICKET_SOURCES:
        if not source_needed(src, state, facts_list):
            continue
        try:
            items = [t for t in READERS[src["kind"]](src) if is_sc_ticket(t["title"])]
            errors[src["name"]] = 0
        except Exception as err:  # noqa: BLE001
            errors[src["name"]] = errors.get(src["name"], 0) + 1
            print(f"  could not read ticket source #{C.TICKET_SOURCES.index(src) + 1} "
                  f"({type(err).__name__})", file=sys.stderr)
            if errors[src["name"]] == C.SOURCE_FAIL_WARN_AFTER:
                post(f"⚠️ The bot hasn't been able to read **{src['name']}**'s website for a while "
                     f"({src['url']}). Ticket alerts for that store may be missed until it recovers.")
            continue
        for t in items:
            store = t.get("store") or ticket_store(src, t["title"])
            t["store"] = store
            t["source"] = src["name"]
            t["cap"] = ticket_cap(t)
            f = match_ticket(t, store, facts_list)
            if f:
                TICKET_LINKS[f["id"]] = t["url"]
                if not f["cap"] and t["cap"]:
                    f["cap"] = t["cap"]  # Play Hub left the cap blank; the store page has it
                if small_enough(f):  # ticket tracking only for small events
                    by_event.setdefault(f["id"], t)
            else:
                unmatched.append(t)
    return by_event, unmatched


# When the bot runs in a loop (loop.py), store websites are read at most this
# often; Play Hub is checked every time. 0 = read them on every check.
TICKET_EVERY_MIN = float(os.environ.get("TICKET_EVERY_MIN") or 0)
_TICKETS = {"at": 0.0, "data": None}


def tickets_for_check(state, facts_list):
    if _TICKETS["data"] is not None and time.time() - _TICKETS["at"] < TICKET_EVERY_MIN * 60:
        return _TICKETS["data"]
    data = gather_tickets(state, facts_list)
    _TICKETS.update(at=time.time(), data=data)
    return data


# ---------------------------------------------------------------- formatting
def fmt_time(dt, tz):
    return dt.astimezone(tz).strftime("%-I:%M%p %Z")


def time_line(f):
    home = fmt_time(f["start"], HOME)
    if f["start"].astimezone(f["tz"]).utcoffset() != f["start"].astimezone(HOME).utcoffset():
        home += "/" + fmt_time(f["start"], f["tz"])
    return home


def display_name(store):
    for raw, nice in C.STORE_DISPLAY_NAMES.items():
        if norm(store) == norm(raw):
            return nice
    name = re.sub(r",?\s+(LLC|Inc\.?|L\.L\.C\.)$", "", store.strip(), flags=re.I)
    if name.isupper():
        name = name.title()
    return name


def store_line(f):
    line = f"**{display_name(f['store'])}**"
    if f["city"] and norm(f["city"]) not in [norm(c) for c in C.LOCAL_CITIES]:
        line += f" · __**{f['city']}, {STATE_NAMES.get(f['state'], f['state'])}**__"
    return line


def note_for(store):
    for prefix, note in C.STORE_NOTES.items():
        if starts(store, [prefix]):
            return note
    return None


def status_badge(f, ticket):
    if ticket and not ticket["available"]:
        return "🔴 Tickets sold out"
    if f["full"]:
        return "🔴 Full"
    if (f["rph_open"] and not f["full"]) or (ticket and ticket["available"]):
        return "🟢 Open"
    return "⏳ Not open yet"


def store_ticket_page(store):
    """The page where this store sells Set Champ tickets, if it sells them online."""
    for src in C.TICKET_SOURCES:
        pages = src.get("pages") or {}
        for prefix, url in pages.items():
            if starts(store, [prefix]):
                return url
        if starts(store, src["stores"]) and src.get("page"):
            return src["page"]
    return None


def ticket_page(f):
    """This event's own ticket link if we have it, else the store's ticket page."""
    return TICKET_LINKS.get(f["id"]) or store_ticket_page(f["store"])


def buy_line(f, ticket):
    """What to click to get in, for @everyone posts."""
    links = []
    if ticket and ticket["available"]:
        links.append(f"[Buy ticket]({ticket['url']})")
    elif ticket_page(f):
        links.append(f"[Ticket page]({ticket_page(f)})")
    if f["rph_open"] and not f["full"]:
        links.append(f"[Register on Play Hub]({f['url']})")
    return "👉 **Get in:** " + " · ".join(links) if links else ""


def event_block(f, ticket=None, with_note=True):
    players = (f"👥 {f['registered']}/{f['cap']} players" if f["cap"] else "👥 cap not listed")
    lines = [
        store_line(f),
        f"🕑 {time_line(f)} · {players} · {status_badge(f, ticket)}" + (" · 🏅 LQ" if f.get("lq") else ""),
        f"🔗 [Play Hub]({f['url']})" + (
            f" · 🎟️ [Tickets]({ticket['url']})" if ticket
            else f" · 🎟️ [Tickets]({TICKET_LINKS[f['id']]})" if f["id"] in TICKET_LINKS
            else f" · 🎟️ [Ticket page]({store_ticket_page(f['store'])})" if store_ticket_page(f["store"])
            else ""),
    ]
    note = note_for(f["store"]) if with_note else None
    if note:
        lines.append(f"-# {note}")
    return "\n".join(lines)


def day_header(d):
    return f"__**📅 {d.strftime('%A, %B')} {d.day}**__"


def set_sections(facts_list, tickets, with_notes=True):
    """[(set name, first start, [description chunks])], one chunk per embed (<= 4000 chars)."""
    by_set = defaultdict(list)
    for f in facts_list:
        by_set[f["set"]].append(f)
    out = []
    for name, evs in sorted(by_set.items(), key=lambda kv: min(f["start"] for f in kv[1])):
        days = []
        for f in sorted(evs, key=lambda x: x["start"]):
            if not days or days[-1][0] != f["home_date"]:
                days.append((f["home_date"], []))
            days[-1][1].append(event_block(f, tickets.get(f["id"]), with_notes))
        chunks, cur = [], ""
        for d, blocks in days:
            part = day_header(d) + "\n" + "\n\n".join(blocks)
            if cur and len(cur) + len(part) + 2 > 4000:
                chunks.append(cur)
                cur = part
            else:
                cur = f"{cur}\n\n{part}" if cur else part
        chunks.append(cur)
        out.append((name, len(evs), chunks))
    return out


def pinned_payload(facts_list, tickets):
    content = (f"# 🏆 Upcoming Set Championships\n"
               f"-# {getattr(C, 'TIME_NOTE', 'Times are local time')} · Updated <t:{int(time.time())}:R>")
    if not facts_list:
        return {"content": content + "\n\nNone posted right now.", "embeds": []}

    def build(with_notes):
        sections = set_sections(facts_list, tickets, with_notes)
        many = len(sections) > 1
        embeds = []
        for i, (name, count, chunks) in enumerate(sections):
            color = C.SET_COLORS.get(name, C.DEFAULT_COLORS[i % len(C.DEFAULT_COLORS)])
            for j, chunk in enumerate(chunks):
                emb = {"description": chunk, "color": color}
                if j == 0:
                    tag = "  🆕 NEXT SET" if many and i > 0 else ""
                    emb["title"] = f"✨ {name} Set Championships ({count}){tag}"
                embeds.append(emb)
        return embeds

    embeds = build(True)
    total = lambda es: sum(len(e.get("title", "")) + len(e["description"]) for e in es)
    if total(embeds) > 5900 or len(embeds) > 10:
        embeds = build(False)  # drop store notes to fit Discord's limits
    while (total(embeds) > 5900 or len(embeds) > 10) and embeds:
        last = embeds[-1]
        cut = last["description"].rsplit("\n\n", 1)
        if len(cut) == 2:
            last["description"] = cut[0] + "\n\n-# …more on Play Hub"
        else:
            embeds.pop()
    return {"content": content, "embeds": embeds}


# ---------------------------------------------------------------- main
def main():
    try:
        _main()
    except Exception:
        import traceback
        state = load_state() or {"events": {}, "tickets": {}, "unmatched_tickets": {}}
        state["last_error"] = {"at": now_iso(), "error": traceback.format_exc()[-1500:]}
        state["runs"] = (state.get("runs", []) + [now_iso() + " FAILED"])[-12:]
        save_state(state)
        raise


def _main():
    state = load_state()
    first_run = state is None
    state = state or {"events": {}, "tickets": {}, "unmatched_tickets": {}}

    print("Checking Play Hub…")
    raw = upcoming_set_champs()
    facts_list = [event_facts(e) for e in raw]
    print(f"  {len(facts_list)} upcoming Set Championships within {C.RADIUS_MILES} miles")
    tickets, unmatched = tickets_for_check(state, facts_list)
    print(f"  {len(tickets)} matched ticket listing(s), {len(unmatched)} unmatched")

    # Ticket log: when each listing first appeared and when it sold out.
    for t in list(tickets.values()) + unmatched:
        log = state["tickets"].setdefault(t["url"], {"title": t["title"], "first_seen": now_iso()})
        if not t["available"] and "sold_out_at" not in log:
            log["sold_out_at"] = now_iso()

    for f in facts_list:
        ev = state["events"].setdefault(f["id"], {"posted": False, "everyone": False})
        ev["start"] = f["start"].isoformat()
        ticket = tickets.get(f["id"])
        if ticket and not ticket["available"]:
            ev["sold_out"] = True
        ticket_open = bool(ticket and ticket["available"])
        if ticket and not ticket["available"]:
            is_open = False  # the store's own tickets are gone: no seats to pick up
        else:
            is_open = (f["rph_open"] and not f["full"]) or ticket_open
        can_ping = small_enough(f) and not starts(f["store"], C.NEVER_EVERYONE)
        if ticket and ticket["url"] in state.setdefault("ticket_pinged", {}):
            ev.update(posted=True, everyone=True, ticket=True)  # its @everyone went out from the store ticket

        if first_run:  # remember what's already out there; don't spam
            ev.update(posted=True, everyone=is_open and can_ping, ticket=bool(ticket))
            continue

        block = event_block(f, ticket, with_note=True)
        if is_open and can_ping and not ev["everyone"]:
            signup_alert(f, ticket)
            ev.update(posted=True, everyone=True, ticket=bool(ticket))
        elif not ev["posted"]:
            why = ""
            if ticket and not ticket["available"]:
                why = "\n-# Tickets are sold out."
            elif not is_open:
                why = "\n-# Registration isn't open yet. You'll get a ping when it opens." if can_ping \
                    else "\n-# Registration isn't open yet."
            post(f"🆕 **New Set Championship posted**\n\n{block}{why}")
            ev.update(posted=True, ticket=bool(ticket))
        elif ticket and not ev.get("ticket"):
            post(f"🎟️ **Tickets are up**\n\n{block}\n\n👉 [Buy ticket]({ticket['url']})")
            ev["ticket"] = True

    # Tickets we couldn't tie to a Play Hub event yet.
    for t in unmatched:
        seen = state["unmatched_tickets"]
        if t["url"] in seen or not t["available"]:
            continue  # only tickets with seats left to pick up
        cap = t.get("cap")
        small = starts(t["store"], C.ALWAYS_SMALL) or (bool(cap) and cap <= C.MAX_PLAYERS_FOR_EVERYONE)
        if cap and not small:
            seen[t["url"]] = now_iso()
            continue  # over 16: Play Hub will post it quietly
        seen[t["url"]] = now_iso()
        if first_run:
            if small:
                state.setdefault("ticket_pinged", {})[t["url"]] = now_iso()
            continue
        ping = small and not starts(t["store"], C.NEVER_EVERYONE)
        note = note_for(t["store"])
        buy = f"👉 **Get in:** [Buy ticket]({t['url']})"
        seats = f" · 👥 {cap} players" if cap else ""
        if t.get("date"):
            seats = f" · 📅 {MONTH_NAMES[t['date'][0] - 1]} {t['date'][1]}" + seats
        block = f"**{display_name(t['store'])}**{seats}\n{t['title']}" + (f"\n-# {note}" if note else "")
        if not small:
            post(f"🎟️ **Set Championship tickets found**\n\n{block}\n\n{buy}\n"
                 f"-# Seat count isn't listed yet. You'll get a ping if it's {C.MAX_PLAYERS_FOR_EVERYONE} or fewer.")
            continue
        if ping:
            state.setdefault("ticket_pinged", {})[t["url"]] = now_iso()
            when = None
            if t.get("date"):
                m, d = t["date"]
                today = datetime.now(HOME).date()
                year = today.year + (1 if (m, d) < (today.month, today.day) else 0)
                when = datetime(year, m, d).strftime("%A, %B ") + str(d)
            alert_post(display_name(t["store"]), "", t["title"], when,
                       seats_text(cap, t.get("left")), t.get("price"), t["url"], None, note)
        else:
            post(f"🎟️ **Set Championship tickets found**\n\n{block}\n\n{buy}")

    # Forget events that have passed (not ones that merely vanished from one
    # check, so a Play Hub hiccup can't cause repeat posts).
    cutoff = datetime.now(timezone.utc)
    for eid, ev in list(state["events"].items()):
        start = ev.get("start")
        if start and datetime.fromisoformat(start) < cutoff:
            del state["events"][eid]

    edit_or_post_pinned(state, pinned_payload(facts_list, tickets))
    remember_alerts(state.setdefault("alerts", []), SENT)
    cleanup_alerts(state["alerts"], WEBHOOK)
    state["runs"] = (state.get("runs", []) + [now_iso()])[-12:]
    save_state(state)

    # Local Qualifier watch (its own channel; every LQ_CHECK_EVERY_MIN minutes).
    if getattr(C, "LQ_ZONES", None) and os.environ.get("LQ_WEBHOOK_URL"):
        sys.modules.setdefault("bot", sys.modules[__name__])
        import lq
        try:
            lq.run(state)
        except Exception as err:  # noqa: BLE001  (never let it break Set Champs alerts)
            import traceback
            print(f"  LQ check failed ({type(err).__name__})", file=sys.stderr)
            state.setdefault("lq", {})["last_error"] = {
                "at": now_iso(), "error": traceback.format_exc()[-1500:]}
        save_state(state)
    print("Done." + (" (first run: saved what's posted now, no pings)" if first_run else ""))


if __name__ == "__main__":
    main()
