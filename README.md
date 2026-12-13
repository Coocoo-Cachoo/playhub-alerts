# Play Hub alerts

A small Discord bot for Disney Lorcana players. It checks Ravensburger Play Hub
around the clock (in ~5.5-hour shifts, see `loop.py`) and posts to Discord
through webhooks:

- **Set Championships** near a home area: a quiet post for each new one, an
  @everyone when a small event opens registration, and one list message that
  the bot keeps up to date.
- **Local Qualifier Set Champs** within set drive times of one or more home
  areas, as lists the bot keeps editing, plus a short alert for each new one.
- Alert posts are removed after a set number of hours; the lists stay, and
  are only edited when something on them changes.

Settings and memory are kept in a separate private repository, so this code
can be public.

## Setup
1. Copy `bot_config.example.py` to `bot_config.py` in a **private** repo and
   fill it in. Create an empty `data/` folder there too.
2. In this repo: Settings → Secrets and variables → Actions
   - variable `PRIVATE_REPO`: `owner/name` of the private repo
   - secret `PRIVATE_REPO_TOKEN`: a fine-grained token with Contents
     read and write on that repo only
   - secret `DISCORD_WEBHOOK_URL`: the Set Championships channel's webhook
   - secret `LQ_WEBHOOK_URL`: the Local Qualifier channel's webhook (optional)
3. Actions tab → "Play Hub alerts" → Run workflow (starts a shift now).

The first run posts only the lists: it remembers what already exists, so the
channels don't get flooded.

Test locally without posting: `BOT_PRIVATE_DIR=path/to/private DRY_RUN=1 python bot.py`
