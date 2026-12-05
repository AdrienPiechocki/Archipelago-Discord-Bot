# Archipelago Discord Bot

Discord bot to use the console of an [Archipelago](https://archipelago.gg) room without leaving Discord, and to collect the players' YAML / APWORLD files and test the generation: `/hint` with autocomplete, hints sorted by player in a forum (and struck through once found), pings for the players involved, server logs, and room restart.

## How it works

The bot connects to the Archipelago server as a `TextOnly` client, **one connection per slot linked** to a Discord player (the server assigns `!hint` to the connected slot, hence one connection per player). It reads the server messages, the slot's inventory and its list of hints. It never checks a location.

## Installation

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # then fill it in (see below)
.venv/bin/python bot.py
```

### With Docker

```sh
cp .env.example .env   # fill in DISCORD_TOKEN
docker compose up -d --build
docker compose logs -f
```

The first build also builds the Archipelago generator (see *YAML and APWORLD uploads*) and takes a few minutes.

`data.json` lives in the `bot-data` volume (it survives rebuilds). To back it up: `docker compose cp bot:/data/data.json .`. Only `DISCORD_TOKEN` is required in `.env`; `DATA_FILE` is already set by the image.

### Creating the Discord bot

1. https://discord.com/developers/applications → **New Application** (the account's email address must be verified).
2. **Bot** tab: **Reset Token** (this is the `DISCORD_TOKEN`) and enable **Message Content Intent** (required for `!hint`).
3. **OAuth2 → URL Generator**: scopes `bot` + `applications.commands`, then open the URL to invite the bot.
4. Useful permissions: view channel, send messages, read message history; in the hints forum: create posts, send messages in posts, and manage posts (to reopen an archived post).

### Configuration (`.env`)

| Variable | Purpose |
|---|---|
| `DISCORD_TOKEN` | Required. The bot token. |
| `GUILD_ID` | Optional. Your Discord server ID (developer mode → right-click the server → copy ID): slash commands appear instantly instead of taking up to 1 h. Leave empty if the bot serves several servers. |
| `ADMIN_ROLE` | Optional. Name of the role allowed to use admin commands (default: `ArchipelagoAdmin`). The role must exist on the server. |
| `DATA_FILE` | Optional. Storage file (default: `data.json`). |
| `UPLOADS_DIR` | Optional. Where uploaded files are kept (default: `uploads/` next to `DATA_FILE`). |
| `JOBS_DIR` | Folder shared with the generator, set by the Docker image. Without it, files can be uploaded but not tested. |
| `AP_VERSION`, `GEN_TIMEOUT` | Optional, Docker Compose. Archipelago version of the generator; maximum seconds per generation (default 600). |

## Setting up on a Discord server (admins)

Restricted to the `@ArchipelagoAdmin` role.

| Command | Effect |
|---|---|
| `/apserver host:… [password] [channel]` | Server address (e.g. `archipelago.gg:38281`), optional room password, and the channel where the bot posts its messages. **First command to run.** |
| `/apchannel [channel]` | Restricts the bot to one channel: elsewhere, commands are refused with a private pointer to it (admins are exempt). The bot's messages, hints and `!` commands move there too, overriding the `/apserver` channel. The hint forum, log and DeathLink channels stay as configured. Without a channel: disables the restriction. |
| `/apforum [forum]` | Posts hints in a forum, one post per slot. With no argument: disables it. |
| `/aplogs [channel] [items]` | Relays server messages to a channel. `items`: important only (default), all, or none. With no channel: disables it. |
| `/apdeathlink [channel]` | Announces DeathLinks in a dedicated channel (see below). With no argument: disables it. |
| `/aproom [url]` | Restarts the room if it stops (see below). With no argument: disables it. |
| `/recap` | Public summary of the game: checks, goals, deaths, hints, awards and per-slot stats (see below). |
| `/reset [confirm]` | Wipes this server's config, all links and hint tracking (disconnects every slot). Requires `confirm:yes`. Irreversible. |
| `/ap !admin …` | Archipelago server administration commands (private reply). |

## Player commands

**Linking your slots.** Each player runs `/link slot:<exact slot name>`; a player can link **several** slots. The last linked slot becomes the *active slot*, used by default.

| Command | Effect |
|---|---|
| `/link slot` | Links a slot (checks that it can be reached). |
| `/unlink [slot]` | Removes a slot (the active one by default). |
| `/slot [slot]` | With no argument: lists your slots (⭐ = active). With one: switches the active slot. |
| `/status` | Shows the server configuration and the connection state of every linked slot (private reply, no passwords). |
| `/hint [item] [slot]` | Requests a hint. With no item: shows your hint points. |
| `/hint_location location [slot]` | Hint for a location in your world. |
| `/items [filter] [filter_regex] [slot]` | Lists the game's items in columns. `filter`: contained text; `filter_regex`: regular expression (case-insensitive, e.g. `^Progressive\|Key$`). |
| `/ap command [slot]` | Any console command (`players`, `status`, `release`, `collect`, `remaining`, `missing`, `help`…). |

`!xxx` commands typed in the configured channel are also forwarded to the console with your active slot (`!hint Sword`, `!players`, `!release`…). `!admin` commands (which contain a password) only go through `/ap`.

**Badges** in autocomplete and `/items`: ✅ item already received · 🔃 already hinted (also for locations in `/hint_location`). Discord limits autocomplete to 25 suggestions: the most relevant come first (start of the name, then all typed words in any order; items neither received nor hinted before the others) and a last line indicates how many are hidden. `/items` shows them all.

## Hints

When a hint is created, the bot posts it with a ping for the player who receives the item and the one who owns it:

```
💡 @slot1 needs Sword at @slot2 in Chest
```

- **Forum** (`/apforum`): one post per slot; the hint is added to the posts of **both** players involved (a single ping). Otherwise, it is posted in the configured channel.
- **Found hint** (the location is checked): the message is struck through and marked ✅. Hints found while the bot was stopped are struck through at restart.
- The reply to `/hint` repeats the hint message with a link to the exact forum message, or "✅ Item already found" if the location is already checked.
- A hint that has already been posted is never reposted (for example "Hint was previously used, no points deducted.").
- When the server reports a different seed (new game), hint tracking and death counters are reset automatically; links and forum posts are kept.
- If posting a hint fails (missing channel, permissions), it is posted the next time the server sends it again (for example by rerunning `/hint`).

## DeathLink

With `/apdeathlink channel:#deaths`, each DeathLink is announced in that channel with a random funny message (edit `DEATH_MESSAGES` in `bot.py` to change them), pinging the player who died (unlinked slots appear by name), with the cause of death underneath when the game provides one:

```
💀 @player est mort, la honte !
> player fell into the lava
-# Mort n°3 pour ce slot · 12 au total dans la partie
```

The bot's connections carry the `DeathLink` tag to receive these events; it never sends one. At least one linked slot must be connected, and only deaths from players who enabled DeathLink in their game are seen.

Deaths are counted per slot and for the whole game. The counters reset on a new seed or `/reset`; deaths that happen while the bot is disconnected are not counted.

## Game recap

`/recap` posts the statistics of the linked slots, plus the death count of every slot that triggered a DeathLink (linked or not). Progress, goals and received items come from the Archipelago server: run it while the room is up, or at least without having restarted the bot since. Deaths and hints are only those the bot saw. "Items given" only counts items received by other linked slots. Locations checked and items received through `release` or `collect` are not counted, provided the bot was connected when it happened.

## YAML and APWORLD uploads

Players send their files to the bot, which tests that they generate. Requires Docker Compose (the `generator` service).

| Command | Who | Effect |
|---|---|---|
| `/yaml send file` | everyone | Saves your YAML (same file name = replaced) and test-generates it alone. Errors are returned privately with the full log. |
| `/yaml check file` · `/yaml remove file` | owner or admin | Reruns the test / removes the file. |
| `/participants` | admin | Posts in the current channel the list of players and their games (from the submitted YAMLs), with the number of players, games and distinct titles, each YAML's test result (✅ ❌ ❔) and whether a matching APWORLD was submitted (recognized by the game named in its manifest). There is **one such message per server**, edited automatically on every change, so you can pin it. Running the command again posts a new one and deletes the old one. A long list switches to one line per game, then is truncated. It survives `/reset` (shown empty). |
| `/uploads state:on\|off` | admin | Opens or closes `/yaml send` and `/apworld send` (open by default; `/reset` reopens). While closed, only admins can send; checking, listing and removing still work. The change is announced in the `/apserver` channel (or where the command was run). |
| `/yaml list` | everyone | All submitted YAMLs: ✅ generates · ❌ fails · ❔ not checked. |
| `/apworld send file` | everyone | Submits a custom world, **used immediately**. The affected YAMLs are re-checked: errors and a summary go privately to the sender, nothing is posted publicly. Only its author or an admin can replace it. |
| `/apworld list` | everyone | Submitted APWORLDs. |
| `/apworld remove name` | author or admin | Deletes an APWORLD. |
| `/generate` | admin | Generates the multiworld with all submitted YAMLs and sends the zip privately (**it contains the spoiler log**). Upload it to <https://archipelago.gg/uploads>, then `/apserver`. |

Limits: YAML 256 KB, APWORLD 50 MB, no limit on the number of files. Slot names must be unique. A zip too large for Discord stays in `uploads/<server id>/last_generation.zip` (`docker compose cp bot:/data/uploads/<server id>/last_generation.zip .`). `/reset` deletes the uploaded files.

The single-YAML test runs the fill only (`--skip_output`): no output files, so no ROM needed. It can pass while the full `/generate` fails. For games that need a base ROM, `/generate` requires it: uncomment the `./roms` volume in `docker-compose.yml` and put the ROMs there under the file names Archipelago expects. An APWORLD needing Python packages that Archipelago doesn't ship won't load (add them in `Dockerfile.generator`).

The Archipelago version is set by `AP_VERSION` in `.env` (default 0.6.8); after changing it: `docker compose up -d --build`.

### Security

An APWORLD is **arbitrary Python code**, and there is no review: **anyone who can use the bot's commands can run code on the machine hosting it.** Only use this on a server where you trust every member (you can restrict `/apworld` in Discord: Server settings → Integrations → the bot).

The only protection is **isolation**: generation runs in the `generator` container, with no network, a read-only filesystem, no capabilities, and no access to the bot token or `data.json`. It only shares two folders with the bot for requests and results. Do not loosen it.

This limits the damage but is not a guarantee: a malicious APWORLD can still read the other submitted YAMLs, falsify check results or the zip produced by `/generate`, leave a process running in the generator until it is restarted, or exploit a container vulnerability. If in doubt: `/apworld remove`, then `docker compose restart generator`. Never run `worker.py` directly on your machine.

## Server logs

`/aplogs` relays: item sends (📦), connections (🟢) and disconnections (🔴), goals (🏆), chat (💬), release / collect / countdown. Hints are not relayed (they have their forum), nor are connections from text clients such as this bot. No pings: mentions are disabled. Lines are batched every 3 s to respect Discord's limits; during a large burst, the oldest may be dropped.

## Keeping the room alive (archipelago.gg)

archipelago.gg shuts a room down after 2 h without a **new location checked**. Staying connected does not count as activity. With `/aproom url:https://archipelago.gg/room/<id>`, if all linked slots are disconnected, the bot notifies in the channel and visits the room page, which restarts it (save preserved). It reacts within a few seconds of the disconnection, then for 3 min revisits the page every 15 s and retries its connections every 5 s (afterwards: page every 2 min). The shutdown itself cannot be prevented, so a short interruption remains.

Limitations: the port may change after a restart (rerun `/apserver` if needed); with no linked slot, the bot cannot detect the shutdown and visits the page every 10 min. This timeout exists to save resources on a shared site: it's up to you to judge whether that's acceptable for your game, otherwise host the room yourself.

## Notes

- Only players who ran `/link` are mentioned and detected; others appear by their slot name. A hint where neither the receiver nor the owner is linked is not seen.
- Hints posted before message tracking was added cannot be struck through automatically.
- `data.json` contains passwords in plain text (permissions 600): do not commit it.
- Tests: `pip install -r requirements-dev.txt && python -m pytest`.
- Dependencies: `discord.py`, `websockets`, `python-dotenv`, `regex` (timeout against slow regexes), `PyYAML`.
