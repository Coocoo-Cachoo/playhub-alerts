"""Runs the bot over and over for one GitHub Actions shift.

GitHub's own schedule often starts runs late or skips them, so instead each
run stays up for about 5.5 hours and checks on its own clock. An hourly
schedule keeps one more run waiting in line, so the next shift starts as soon
as this one ends. Times are Pacific:

  12 AM - 7 AM               off (a shift that reaches midnight stops)
  Saturday 10:30 AM - 1:30 PM  Play Hub every 2 min
  any other time             Play Hub every 5 min
  store ticket websites      at most every 5 min (TICKET_EVERY_MIN), or faster
                             for stores on the temporary WATCH in bot_config
  Local Qualifiers           every LQ_CHECK_EVERY_MIN (5 min, not faster on Saturdays)

Memory is pushed to the private repo as soon as something that matters
changes (a post was made, an event was seen), and otherwise every 30 minutes.

Test without posting:  BOT_PRIVATE_DIR=... DRY_RUN=1 SHIFT_MINUTES=6 python loop.py
"""
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

os.environ.setdefault("TICKET_EVERY_MIN", "5")
import bot  # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
SHIFT_S = float(os.environ.get("SHIFT_MINUTES", "330")) * 60
CHECK_BUDGET_S = 240           # leave room for one last check and the final save
SAVE_EVERY_S = 30 * 60
PUSH = os.environ.get("DRY_RUN") != "1" and os.environ.get("NO_PUSH") != "1"

# Bookkeeping that changes every check; not worth a commit on its own.
VOLATILE = {"runs", "channel_checked_at", "source_errors", "source_fail_since",
            "source_error_codes"}
VOLATILE_LQ = {"last_check", "last_edit"}


def minutes_between_checks(now):
    """None means off."""
    if now.hour < 7:
        return None
    if now.weekday() == 5 and (10, 30) <= (now.hour, now.minute) < (13, 30):
        return 2
    return 5


def wake_every(now, state):
    """How often to wake up: the Play Hub clock, or the fast watch's if it's on."""
    every = minutes_between_checks(now)
    if every and bot.watch_active(state, now):
        return min(every, bot.C.WATCH["every_min"])
    return every


def next_check(now, every):
    """Next clock mark on the interval (e.g. :00, :05, :10…)."""
    base = now.replace(second=0, microsecond=0)
    return base + timedelta(minutes=every - base.minute % every)


def meaningful(state):
    s = json.loads(json.dumps(state or {}))
    for k in VOLATILE:
        s.pop(k, None)
    for k in VOLATILE_LQ:
        (s.get("lq") or {}).pop(k, None)
    return json.dumps(s, sort_keys=True)


def git(*args):
    return subprocess.run(["git", "-C", bot.PRIVATE_DIR, *args], capture_output=True, text=True)


def push_state():
    if not PUSH:
        return True
    git("add", "data/setchamps_state.json")
    if git("diff", "--cached", "--quiet").returncode == 0:
        return True
    git("commit", "-q", "-m", "bot state")
    for attempt in range(3):
        if git("pull", "-q", "--rebase").returncode == 0 and git("push", "-q").returncode == 0:
            return True
        time.sleep(5 * (attempt + 1))
    print("  could not save memory to the private repo; will retry", file=sys.stderr)
    return False


def wait_for_morning():
    """A run that starts before 7 AM (the 3:37-6:07 AM schedules, there so a
    late or skipped GitHub start doesn't cost the first hour) waits for 7 AM
    instead of ending. The wait counts toward the shift, so this shift ends
    early and the next run in line takes over. Runs that start right after
    midnight (more than 4.5 hours early) still end at once."""
    now = datetime.now(PT)
    if minutes_between_checks(now) is not None:
        return
    seven = now.replace(hour=7, minute=0, second=0, microsecond=0)
    wait = (seven - now).total_seconds()
    if 0 < wait <= 4.5 * 3600:
        print(f"{now:%-I:%M %p}: early start; waiting until 7:00 AM.")
        sys.stdout.flush()
        time.sleep(wait + 1)


CRASH_WARN_MIN = 10


def tell_owner(text):
    """Best effort: the crash may be Discord itself."""
    try:
        bot.owner_post(text)
    except Exception:  # noqa: BLE001
        traceback.print_exc()


def main():
    started = time.monotonic()
    wait_for_morning()
    saved_key = meaningful(bot.load_state())
    saved_at = time.monotonic()
    checks = crashes = 0
    crashing_since, told = None, False
    while True:
        now = datetime.now(PT)
        every = minutes_between_checks(now)
        if every is None:
            print(f"{now:%-I:%M %p}: off hours (12-7 AM); ending this shift.")
            break

        bot.PLAYHUB_EVERY_MIN = every
        try:
            bot.main()
            crashing_since = None
        except Exception:  # noqa: BLE001  (bot.main saved the error; keep the shift going)
            traceback.print_exc()
            crashes += 1
            crashing_since = crashing_since or time.monotonic()
            if not told and time.monotonic() - crashing_since >= CRASH_WARN_MIN * 60:
                told = True
                tell_owner("⚠️ The bot has crashed on every check for the last "
                           f"{CRASH_WARN_MIN} minutes, so no alerts go out until it's fixed.")
        checks += 1
        sys.stdout.flush()

        key = meaningful(bot.load_state())
        if key != saved_key or time.monotonic() - saved_at >= SAVE_EVERY_S:
            if push_state():
                saved_key, saved_at = key, time.monotonic()

        wake = next_check(datetime.now(PT), wake_every(datetime.now(PT), bot.load_state()) or every)
        wait = (wake - datetime.now(PT)).total_seconds()
        if time.monotonic() - started + wait + CHECK_BUDGET_S > SHIFT_S:
            print("Shift time used up; the next run takes over.")
            break
        if minutes_between_checks(wake) is None:
            print("Off hours start before the next check; ending this shift.")
            break
        time.sleep(max(wait, 0))

    push_state()
    print(f"{checks} check(s) this shift.")
    if crashes > checks / 2:  # end as failed, so GitHub sends its failure email
        sys.exit(f"{crashes} of {checks} checks crashed this shift.")


if __name__ == "__main__":
    main()
