"""Example settings. Copy to bot_config.py in your private repo and fill in.

Store names must match how they appear on Ravensburger Play Hub.
"""

# ---------------------------------------------------------------- Set Championships
# Centre of the area searched (straight-line miles, as Play Hub measures).
LATITUDE = 0.0
LONGITUDE = 0.0
RADIUS_MILES = 100

# @everyone and ticket-site tracking only for events with a player cap at or
# below this. Bigger events still get a quiet post and show on the list.
MAX_PLAYERS_FOR_EVERYONE = 16

# Never @everyone for these stores ("name starts with", case-insensitive).
NEVER_EVERYONE = []

# Left out entirely, by Play Hub store id: {store_id: "why"}.
EXCLUDE_STORE_IDS = {}

# Cities that count as local (no bold city shown on the list).
LOCAL_CITIES = []

# Your time zone, and the note shown at the top of the list.
HOME_TZ = "America/Los_Angeles"
TIME_NOTE = "Times are local time"

# Notes shown under a store's events: {"start of store name": "note"}.
STORE_NOTES = {}

# Store websites to watch for Set Championship tickets. Each entry:
#   {"name": ..., "kind": "shopify" | "bigcommerce" | "bookwhen" | "rendered" | "squarespace",
#    "url": ..., "page": ..., "stores": [Play Hub store names],
#    "host_hint": {store: [words]}, "accounts": {...}, "pages": {...},
#    "urls": [events page, shop page]}   (squarespace: pages to look for Set Champs on)
TICKET_SOURCES = []

# Stores whose Set Champs are always small enough for @everyone, even when a
# ticket can't be matched to a Play Hub event.
ALWAYS_SMALL = []

# Warn once a ticket website can't be read this many checks in a row.
SOURCE_FAIL_WARN_AFTER = 12

# A ticket counts if its title has one of these and names Lorcana or a set in SETS.
TICKET_WORDS = ["set champ", "set championship"]

# Alert posts are deleted after this many hours (0 keeps them). Lists stay.
ALERT_TTL_HOURS = 48

PINNED_MAX_CHARS = 1950

# Lorcana sets, oldest to newest, so each set's Set Champs get their own section.
SETS = ["Hyperia City"]
SET_COLORS = {}
DEFAULT_COLORS = [0x3BA7FF, 0xFF5FA8, 0x3DDC97, 0xF5D547]
STORE_DISPLAY_NAMES = {}
SIGNUP_GIF = ""
ALERT_COLOR = 0xFF2D2D

# ---------------------------------------------------------------- Local Qualifiers
# Who gets tagged: "<@user id>" or "<@&role id>". Blank: no tag.
LQ_MENTION = ""

# Play Hub event templates: {template_id: "label"}. The bot posts when it sees
# a Set Champ template that's in neither list.
LQ_TEMPLATES = {}
REGULAR_TEMPLATES = {}

# Home areas. Each event goes in the first section ("board") whose drive limit
# (minutes) it fits; the optional third value is the section colour.
# everyone_max_cap: @everyone at or below this cap, else `ping`.
LQ_ZONES = [
    # {"name": "Home", "lat": 0.0, "lon": 0.0, "search_miles": 100,
    #  "everyone_max_cap": 20, "ping": LQ_MENTION,
    #  "boards": [(60, "Local", 0xF0B232), (240, "Drivable", 0x00A8FC)]},
]

LQ_CHECK_EVERY_MIN = 5

# ---------------------------------------------------------------- extras
# Tagged alone for early signs and when a ticket website can't be read.
OWNER_MENTION = LQ_MENTION

# Stores whose bigger events (over the @everyone limit) still get a quiet
# "Tickets are up" post when their own tickets go on sale.
QUIET_TICKET_POSTS = []

# A temporary fast watch. While any store in it has no ticket on sale and its
# event hasn't started, its ticket site is read every "every_min" minutes.
WATCH = {}
# WATCH = {
#     "set": "Hyperia City", "every_min": 1, "fail_warn_min": 10,
#     "sources": ["Ticket source name"],
#     "stores": {"Store name": "2027-01-02T10:00"},   # event start, home time
#     "calendars": [{"name": "cal", "store": "Store name", "url": "...", "page": "..."}],
# }
