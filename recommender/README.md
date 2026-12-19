# Recommender

A personal recommendation engine: learn what James listens to and watches, and recommend more of it.
Spotify first (recommendation playlists), then YouTube (a "Recommended" playlist) and Netflix / Prime Video
(a page on the AI Workstation with links to titles).

**Step 1: capture Spotify data.** A small service on the AI Workstation signs in to
Spotify once, then keeps a SQLite store of every play (with the device and whether the track was cut short),
your top tracks and artists, Liked Songs, followed artists and playlists. The privacy data export, once
Spotify sends it, adds the full history with skip flags.

**Step 2: context and boosts** ([below](#context-and-boosts-step-2)): where you are, which machine is in use,
and a boost button for a song you're really feeling. No model yet: that's step 3 ([PLAN.md](PLAN.md)).

Python 3.10+, standard library only. Runs in its own Docker container.

## Setup

Steps 1 and 2 are on Spotify's sites, under your account. Nothing here needs your password, and no
secret goes in the repo.

1. **Ask Spotify for your data** (it's slow, so do it first). Go to
   [spotify.com/account/privacy](https://www.spotify.com/account/privacy/), tick **Extended streaming
   history** (every play since the account began, with skip and shuffle flags; up to 30 days) and
   **Account data** too (only the last year and fewer fields, but faster, about 5 days). Confirm the email
   Spotify sends. Spotify emails a download link when each is ready.
2. **Make a Spotify app** at [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard)
   → **Create app**:
   * Name and description: anything ("Recommender").
   * Redirect URI: `http://127.0.0.1:8899/callback` exactly (Spotify allows plain `http` only for
     `127.0.0.1`, not `localhost`).
   * Which API: **Web API**. Accept the terms, save, and copy the **Client ID**. The client secret
     isn't used (sign-in uses PKCE).
   * Under **User Management**, add the email of the Spotify account to read, if it isn't the owner's.

   Since March 2026 a development-mode app needs its owner to have **Spotify Premium** and allows at most
   5 users. That's fine for one person.
3. **On the workstation**, add the Client ID to `~/.config/secrets.env`:
   ```bash
   echo 'SPOTIFY_CLIENT_ID=paste-it-here' >> ~/.config/secrets.env
   mkdir -p ~/recommender ~/.config/recommender
   cd ScratchPatch/recommender && docker compose build
   ```
4. **Sign in** (once, then every six months):
   ```bash
   docker compose run --rm recommender python -m recommender spotify login
   ```
   It prints a link. Open it, approve, and you're done if the browser is on the workstation. From another
   PC, the page after approving won't load: copy its whole address from the address bar and paste it into
   the terminal. The tokens go to `~/.config/recommender/spotify-token.json`, readable only by you.
5. **Start it:** `docker compose up -d`. Check on it with
   `docker compose run --rm recommender python -m recommender spotify status` and `docker logs recommender`.
6. **When the export email arrives**, download the zip into `~/recommender/` and import it (re-importing is
   harmless):
   ```bash
   docker compose run --rm recommender python -m recommender spotify import-history /data/my_spotify_data.zip
   ```

After changing the code: `git pull && docker compose up -d --build`.

## What runs when

| Job | How often | API call | Why that often |
|---|---|---|---|
| player | 30 s while playing, 60 s idle | `GET /me/player` | The only call that says which **device** is playing and how far into a track you got, so a skip can be told from a finished song. |
| recent | 20 min | `GET /me/player/recently-played` | Spotify keeps only your last 50 plays there (about 2.5 hours). A full page of 50 logs a warning. |
| library | daily | `GET /me/top/*`, `/me/tracks`, `/me/following`, `/me/playlists`, `/playlists/{id}/items` | Slow-changing taste signals. Playlist contents are re-read only when a playlist's `snapshot_id` changes. |

That's about 3,000 requests a day, nearly all of them the player poll. Spotify's development quota is a
rolling 30-second window per developer account; on a 429 the client waits Retry-After x 1.5 + 1 s.

The six-month sign-in: since July 2026 a refresh token expires six months after you sign in, however often
it's used. The service logs a warning daily in the last 14 days; when it runs out, every job waits an hour
between tries, so running `login` again is all it takes.

## Lists from screen recordings

The fastest way in, no waiting on Spotify: record your phone's screen while you scroll through a list, and
`screens import` turns the video into the list. It also gets lists the API won't give: since February 2026
the API returns the songs only for playlists you own, so Discover Weekly, Release Radar, daylists and
playlists you follow come only this way.

It samples the video 3 times a second, reads each frame with tesseract, pairs title and artist lines into
rows, and joins the frames on the rows they share. A row is read in several frames and the reading with
the most confidence behind it wins, so one blurry frame doesn't decide a title. Then `resolve` looks each
Spotify row up and stores its track URI (and album, duration) like any other track the capture has seen.

### Recording (Android)

1. **Quick Settings → Screen record** (Samsung: Screen recorder; add the tile with the pencil icon if it
   isn't there). Choose **no audio**, and leave **show touches** off. If it offers to record **a single
   app**, pick Spotify: notifications stay out of the video.
2. Turn on **Do Not Disturb** so a notification doesn't cover rows. Phone upright; don't change font size or
   zoom mid-recording.
3. Open the playlist (or Liked Songs, or an album) and scroll to the very top. **Start recording**, wait a
   second.
4. **Scroll with steady, short swipes**, about half a screen each, and let each one settle. Don't fling: a
   swipe that travels more than one screen between the frames read leaves a gap (the import warns you
   where). About a screen a second is safe; a 300-song playlist takes 2 to 3 minutes.
5. Keep going until the **Recommended** songs under the playlist come up (reading stops there, so those
   aren't counted as yours), or past the last row. Hold a second, stop the recording.
6. **One list per video**, and don't tap rows (the mini player at the bottom is ignored).
7. Rename the video after the list (`Road Trip Mix.mp4`) or pass `--name`. Android names recordings
   `Screen_recording_2026…`.

### Sending recordings from the phone (TaskDeck)

A long recording is too big to attach anywhere (a 55-second one passes 30 MB). TaskDeck's **Playlist
recording** job sends it straight from the phone to the workstation over Tailscale; the `recommender-screens`
container reads it with the same import as above, and only the list comes back (shown on the phone, and saved
as a small TSV beside the video). Setup, once:

1. It uses the context service's `RECOMMENDER_TOKEN` from `~/.config/secrets.env` (made in the context
   setup below). Without it anyone on the tailnet could send videos.
2. `docker compose up -d --build` starts `recommender-screens` with the rest. Check:
   `curl -s http://127.0.0.1:8101/api/health` (it says whether ffmpeg and tesseract are there).
3. Serve it on the workstation's Tailscale name, port 8447 (the next one after 8443-8446; the workstation
   isn't a tagged node, so Tailscale Services don't work there):
   ```bash
   sudo tailscale serve --bg --https=8447 http://127.0.0.1:8101
   ```
   Check from the phone's browser: `https://imustai.tailc54221.ts.net:8447/api/health`. That's the job's default address.
4. In TaskDeck, open **Playlist recording**, tap the tune icon and paste the token.

**Copies in Google Drive (optional).** Each list read by the service also goes to Google Drive as
`Recommender/playlists/<List name>.tsv` (replaced when the same list is read again), where it can be read
from anywhere. It signs in with TaskDeck's own Google client ("TaskDeck Phone", in the platform registry doc)
and only the `drive.file` permission, so it sees nothing in the Drive but what it made:

1. Add `GOOGLE_DRIVE_CLIENT_ID=...` and `GOOGLE_DRIVE_CLIENT_SECRET=...` (that client's values) to
   `~/.config/secrets.env`.
2. `docker compose run --rm recommender-screens python -m recommender drive login`: it prints a code; enter
   it at google.com/device on any device and approve. It ends with the folder's link.
3. `docker compose up -d recommender-screens` (restart, so the service picks up the sign-in).

While the client's Google app is in **Testing**, Google ends the sign-in after 7 days; publishing it (Google
Auth Platform, Audience, Publish app: `drive.file` needs no review) makes it last. `drive status` says where
things stand; `drive upload FILE.tsv` sends any list by hand.

Videos sent this way are kept in `~/recommender/screens/uploads/`; the lists go into `recommender.db` like any
other import (`screens list`, `show`, `resolve` work on them). A video sent twice is read once. The service
reads one video at a time; a 1-minute recording takes about a minute. The phone sends the video in 4 MB
pieces (`/api/uploads`), so a dropped connection only costs the piece in flight: the job asks how much
arrived and carries on. A half-sent video waits in `uploads/` as `<id>.part`. Endpoints are listed at the top
of `src/recommender/screens/server.py`.

### Importing

Copy the videos into `~/recommender/screens/` on the workstation (Syncthing, USB, anything), then:

```bash
docker compose run --rm recommender python -m recommender screens import /data/screens --app spotify
docker compose run --rm recommender python -m recommender screens list
docker compose run --rm recommender python -m recommender screens show 1 --tsv /data/screens/list-1.tsv
docker compose run --rm recommender python -m recommender screens resolve      # needs the Spotify sign-in
```

A folder imports every video in it that hasn't been read before (by file hash; `--again` to reread).
`show` marks with `?` rows read in only one frame: those are the ones worth a glance. `resolve` matches
title and artist against search results (a title cut short with "…" matches on its start) and leaves rows
it isn't sure of unmatched. Search is the Spotify API, so the policy question in PLAN.md applies to
what it returns, not to the list itself.

`--app youtube` reads YouTube's Watch later, playlists and history (title, channel). `--app generic`
gives first line / other lines for anything else. Netflix and Prime Video show titles as artwork, not
text, so OCR can't read them; their viewing-history exports (step 4) are the way in there.

### How small can the videos get?

A phone records the screen in colour at full resolution and 30-60 frames a second, with sound; reading uses
none of the colour or sound and a fraction of the frames. `screens compress-test` finds out how far a
recording can shrink and still give the same list: it reads the original, then makes smaller copies (codec,
compression level, frame rate, width; always gray and silent), reads each one the same way and compares the
lists row by row. It also measures keeping only the frames the reader can use, as PNG. Nothing goes into the
database.

Put 10-15 recordings in a folder, picked to be hard: dark and light screens, slow scrolls and fast flings,
long lists, one from YouTube. Then:

```bash
mkdir -p ~/recommender/screens/test   # copy the recordings in (from screens/uploads/ or the phone)
docker compose run --rm recommender-screens python -m recommender screens compress-test \
    /data/screens/test --jobs 4 --csv /data/screens/test/results.csv
```

For each recording it lists every copy with its size, its share of the original, the OCR confidence and
`same`, or how many rows were read differently, missing or extra (with examples). At the end, across all of
them: each copy's size per minute of video, how many recordings it read the same, the smallest one that read
every recording the same, and one step bigger for a margin.

It reads every copy, so it takes about as long as importing each recording 16 times; `--jobs` reads several
at once (tesseract gets one core each). `--variant h265:32:12:1080` (codec:crf:fps:width, repeatable) tests
only the ones you name, for a second, finer round. `--keep DIR` keeps the copies and frames to look at.


## The store

`~/recommender/recommender.db` (SQLite). Every API object is also kept whole in a `raw` column.

| Table | What |
|---|---|
| `plays` | One row per play. `source` `recent` (from the API every 20 min) or `export` (the privacy export: `platform`, `ms_played`, `reason_start`, `reason_end`, `skipped`, `shuffle`, `offline`). |
| `segments` | What the player poll saw: a stretch of one track on one device. `device_name`, `device_type`, `first/last_progress_ms`, `ended_by` = `finished`, `switched` (cut short: likely a skip), `restarted`, `device_changed` or `stopped`. View `segment_plays` adds `fraction_heard` and the track name. |
| `tracks`, `artists` | Metadata for every URI seen; artists from top/followed lists carry `genres`. |
| `top_items` | Daily snapshot of top 100 tracks and artists for `short_term` (~4 weeks), `medium_term` (~6 months), `long_term` (years). |
| `saved_tracks`, `followed_artists` | Liked Songs and followed artists, with `first_seen` / `removed_at`. |
| `playlists`, `playlist_items` | Your playlists and, for ones you own or collaborate on, their tracks. |
| `screen_captures`, `screen_items` | Lists read from screen recordings: one capture per video (app, list name, file hash, warnings), its rows in order with `title`, `subtitle`, how many `frames` each was read in, every distinct `readings`, and `track_uri` once resolved. View `screen_lists` has the latest capture of each list. |

Device names are what tell listening contexts apart later (the phone in the car, the PC in the lab, the
gym). Giving each device a clear name in Spotify helps.

## Spotify API limits that shape this

* Gone for new apps since November 2024: recommendations, audio features and analysis, related artists,
  and Spotify's own editorial playlists. So recommendations have to come from our own model.
* February 2026 changes for new apps: no batch `GET /tracks` or `/artists`, no artist top tracks, no
  other users' playlists' contents, `/playlists/{id}/tracks` became `/playlists/{id}/items` (entries carry
  `item`, not `track`), `popularity` and `followers` removed, search capped at 10 results. This code only
  uses calls that still exist.
* Spotify's Developer Policy forbids using Spotify Content from the API to train a machine learning
  model. See PLAN.md, open question 1.

## Commands

```bash
cd recommender && PYTHONPATH=src python -m recommender spotify <command>
```

`login`, `status`, `run` (the loop; Docker runs `python -m recommender run`, which is this loop plus the context service), `poll`, `recent`, `library` (one job each, for testing), `import-history PATH`.
And `python -m recommender screens import|list|show|resolve|serve` (above; needs `ffmpeg` and `tesseract`
installed outside Docker).
Settings: `SPOTIFY_CLIENT_ID`, `SPOTIFY_REDIRECT_URI` (default `http://127.0.0.1:8899/callback`),
`SPOTIFY_TOKEN_FILE` (default `~/.config/recommender/spotify-token.json`), `RECOMMENDER_HOME` (default `~/recommender`).

Tests: `cd recommender && python -m pytest -q`. They use made-up data only: never commit a real export,
token or database (`.gitignore` covers `data/`, `*.db`, the token file).

## Context and boosts (step 2)

The same container also runs a small **context service** on the workstation's `127.0.0.1:8100`, reached from
the phone and the other machines at **https://imustai.tailc54221.ts.net:8448** (Tailscale Serve). It
records, as timestamped events in the same `recommender.db`:

* **Boosts.** Tap a button while a song plays and it gets +1 for that play, with how far into the track
  you were, the device and the context. Tap three times and it's +3. That's a graded "how much I liked it"
  signal on top of Like, finishing a track and skipping.
* **Where the phone is.** [OwnTracks](https://owntracks.org) posts its location: home, gym, driving, out.
* **Home Wi-Fi.** From OwnTracks' reports (on Wi-Fi or mobile data, and the network name when the phone
  sends it), or from any automation app that can post on connect and disconnect.
* **Which machines are in use.** A one-file agent on each PC reports active or idle once a minute.

Nothing is decided at capture time. `python -m recommender context now` and `... context timeline` work out
the context from the raw events with simple rules (`src/recommender/context/classify.py`), so the rules
can change and be re-run over old data:

| Label | When |
|---|---|
| `driving` | moving at 15 km/h or more, not on home Wi-Fi |
| `gym` | inside the gym's circle |
| `lab` | at home (home Wi-Fi, or inside the home circle) and the coding or AI workstation is in use |
| `couch` | at home and the home theater PC is in use |
| `home` | at home otherwise |
| `out` | somewhere else, not driving: stores on an Instacart day, for one |
| `laptop` | location unknown, a laptop in use |
| `unknown` | no recent location and nothing in use |

### Setup on the workstation

1. **Make a token** the phone and the agents will send, and add it to the secrets file:
   ```bash
   cd ScratchPatch/recommender && docker compose build
   echo "RECOMMENDER_TOKEN=$(docker compose run --rm -T recommender python -m recommender context token)" >> ~/.config/secrets.env
   ```
2. **Name your places, Wi-Fi and machines.** Copy [context.example.json](context.example.json) to
   `~/recommender/context.json` and fill it in. For the home and gym coordinates, long-press the spot in
   Google Maps and copy the numbers it shows. `home_ssids` is your Wi-Fi's name (all of them, if the
   bands have different names). Under `machines`, use the names you'll give the agents (step 4 below) and say
   what each is for: `lab`, `couch` or `laptop`. Edits apply at once, no restart. The file stays out of git.
3. **Restart** with the new code: `git pull && docker compose up -d --build`. `docker logs recommender` shows
   `context service on http://127.0.0.1:8100`.
4. **Serve it on the workstation's Tailscale name**, port 8448:
   ```bash
   sudo tailscale serve --bg --https=8448 http://127.0.0.1:8100
   ```
   Check with `curl https://imustai.tailc54221.ts.net:8448/health` from another machine: it says `ok`.

### The boost button (phone)

The phone needs Tailscale on, as it already does for budget.

**One tap from the home screen (recommended):** the free Android app **HTTP Shortcuts** (Play Store or
F-Droid) puts a request on a home-screen button, no browser:

1. New shortcut, **Regular shortcut**. Name `Boost`, pick an icon.
2. Method **POST**, URL `https://imustai.tailc54221.ts.net:8448/api/boost`.
3. Request headers: `Authorization` = `Bearer <your token>`.
4. Request body: custom text, type `application/json`, content `{"amount": 1, "source": "shortcut"}`.
5. Response handling: show as a **toast** (it shows the song and the count, or "Nothing is playing").
6. Long-press the shortcut, **Place on home screen**.

**Or the page:** open `https://imustai.tailc54221.ts.net:8448/?token=<your token>` once in Chrome (the
token is saved in the page and removed from the address), then Chrome menu, **Add to Home screen**. It's a
big +1 button that shows what it boosted. Adding `?go=1` to the home-screen link boosts as soon as it opens.

A boost reads what's playing straight from Spotify, so it works for any device, the car included. If
Spotify can't be reached it uses what the capture loop saw in the last two minutes.

### Phone location and Wi-Fi (OwnTracks)

Install **OwnTracks** (Play Store), then in its settings:

1. **Connection**, mode **HTTP**. Host `https://imustai.tailc54221.ts.net:8448/owntracks`.
2. **Identification**: username anything (e.g. `james`), password = the token, device ID `phone`, tracker
   ID two letters.
3. **Monitoring mode**: **Significant** is the battery-friendly default and is enough for home and gym. For
   driving, **Move** mode reports every few seconds while moving; use it if driving days look patchy in
   `context timeline`. Advanced: "Locator interval" 60 s is a good middle ground.
4. Give OwnTracks location permission **Allow all the time** and exempt it from battery optimization, or
   Android stops it in the background.
5. Optional: in **Regions**, add `Home` and `Gym` circles; the enter/leave events are stored too.

The tap on the paper-plane icon sends a report now; `.../api/status?token=<token>` shows the last one.

**Wi-Fi:** OwnTracks says whether the phone is on Wi-Fi or mobile data in every report, and the network
name when Android lets it (often not, especially with a VPN like Tailscale on). On Wi-Fi inside the home
circle counts as home Wi-Fi, which covers it. If you want the instant connect/disconnect moments too, have
an automation app (Tasker or MacroDroid) POST on Wi-Fi change to
`/api/wifi` with the same `Authorization` header and `{"connected": true, "ssid": "YourWifiName"}` (or
`{"connected": false}`).

### Activity agent (each PC)

[agent/activity_agent.py](agent/activity_agent.py) is one Python file, standard library only. It sends
`{"machine": "htpc", "active": true, "idle_s": 12}` once a minute: active means keyboard or mouse input in
the last 5 minutes (on Linux, typing in an SSH session counts too). Nothing else leaves the machine unless
you add `"report_app": true`, which also sends the name of the program in front (`Code.exe`, `kodi.exe`),
handy for telling coding from gaming on a laptop.

On each machine, make `~/.config/recommender/agent.json` (on Windows, `C:\Users\<you>\.config\recommender\agent.json`):

```json
{"url": "https://imustai.tailc54221.ts.net:8448", "token": "<your token>", "machine": "htpc"}
```

Use the machine names from `context.json`: `coding-ws`, `ai-ws`, `htpc`, `laptop-1`, `laptop-2`, `laptop-3`
(or your own). Test with `python activity_agent.py --once`: it prints what it sent.

* **Windows** (needs Python 3 from python.org with "Add to PATH"): from the `agent` folder,
  `powershell -ExecutionPolicy Bypass -File install-windows.ps1`. It copies the agent next to
  `agent.json` and starts it hidden at every login.
* **Linux**: the steps are at the top of [agent/recommender-activity.service](agent/recommender-activity.service)
  (a systemd user service). Idle time comes from GNOME, `xprintidle` on X11, or `loginctl`; on a machine
  you mostly use over SSH (the AI workstation), terminal typing is what counts.
* **macOS**: `python3 activity_agent.py` from a login item or a launchd agent; idle time comes from `ioreg`.

A laptop away from home with Tailscale off just misses its reports; that's fine.

### New tables and commands

| Table / view | What |
|---|---|
| `boosts` | One row per tap: `boosted_at`, `amount`, track, `progress_ms`, device, `segment_id` (the play in `segments`), `context` (JSON, the label and signals then) |
| `segment_boosts`, `track_boosts` | Boost totals per play and per track |
| `locations` | OwnTracks reports: `lat`, `lon`, `acc_m`, `vel_kmh`, `conn` (w/m/o), `ssid`, `inregions` |
| `region_events` | OwnTracks region enter/leave |
| `wifi_events` | Wi-Fi connect/disconnect posted by an automation app |
| `machine_sessions` | Agent heartbeats folded into stretches: `machine`, `state` active/idle, `started_at`, `last_seen` |

```bash
docker compose run --rm recommender python -m recommender context now                 # context right now
docker compose run --rm -T recommender python -m recommender context timeline --since 2026-12-01 > ~/recommender/timeline.tsv
```

`timeline` writes every captured play with its context at the start, how much of it was heard, how it
ended and its boosts: the table the model (step 3) learns from.

Your location history lives only in `~/recommender/recommender.db` on the workstation, behind Tailscale.
The service has no login page beyond the token, so don't expose port 8100 or 8448 publicly
(no Funnel).

## Song catalog (step 3, part 1)

Every song in your lists, once, with which lists it's in and where its characteristics come from. This is
what the taste model learns from: each list is a context (Poolside Disco = workout, Getting Things Done =
lab, Liked Songs = all-time), and a song in two lists says more than a song in one.

```bash
docker compose run --rm recommender python -m recommender taste build
```

`build` does, in order:

1. **lists**: Liked Songs and your own playlists from the API (exact tracks; needs a `spotify library`
   sync), every Spotify list read from a screen recording (Spotify-made and gifted playlists, which the API
   won't give), every TSV in `~/recommender/taste/lists/` and any named on the command line (the list takes
   the file's name). A list found
   in more than one place comes from the API first, then TSV, then the recording. Rows read off a screen
   join an existing song when title and artist are close enough (OCR slips, titles cut with "…").
2. **resolve**: each song's Spotify track and ISRC, by search (skipped when not signed in). Two rows that
   turn out to be one track are merged.
3. **link**: each song on Deezer (by ISRC, else by search: BPM, loudness, popularity, and the 30-second
   preview the audio analysis will use) and MusicBrainz (recording, artist, tags and genres). MusicBrainz
   allows one request a second and answers 503 when busy (waited out, so a few warnings are normal), so
   the first run takes about 45 minutes for 700 songs. A song whose lookup fails stays for the next run;
   later runs only look up new songs.
4. **export**: `~/recommender/taste/catalog.tsv`, and a copy in Google Drive under `Recommender/taste`
   if `drive login` was done.

Each step is also its own command: `taste lists [TSV ...]`, `taste resolve`, `taste link`, `taste export
[--tsv FILE]`, and `taste status` for counts and how the lists overlap. `--again` redoes resolve or link.

Spotify only identifies songs here (URI, ISRC) and will write the playlists; the characteristics come from
Deezer and MusicBrainz, so no Spotify content trains the model (PLAN.md, open question 1).

| Table | What |
|---|---|
| `songs` | One row per song: `title`, `artist`, `track_uri`, `isrc`, `release_date`, `duration_ms`, `match_score`, `deezer_id`, `bpm`, `gain`, `deezer_rank`, `mb_recording`, `mb_artist`, `tags` (JSON, genres first) |
| `song_lists` | Which lists each song is in: `list_name`, `song_id`, `position`, `source` (api, tsv, screens) |
| `song_links` | Raw Deezer and MusicBrainz answers per song |

### What songs sound like (taste features)

```bash
docker compose build recommender-audio
docker compose run --rm recommender-audio python -m recommender taste features --limit 5
docker compose run --rm recommender-audio python -m recommender taste features
```

For each catalog song on Deezer: download its 30-second preview (not kept), then measure tempo, key,
loudness, and run Essentia's Discogs-EffNet models for an embedding (what it sounds like, for similarity),
moods (danceable, happy, sad, aggressive, relaxed, party, acoustic, electronic, voice; 0..1) and 400 Discogs
styles. The models download once to `~/recommender/models` (CC BY-NC-SA, fine for personal use). About a
second or two per song. Results go to `song_audio` and into `catalog.tsv` (tempo, key, loudness, the moods,
the 3 strongest styles). `--limit 5` first is a quick check that the models load.

The image is separate (`Dockerfile.audio`, about 1.5 GB: Essentia with TensorFlow) and has the `tools`
profile, so `docker compose up` doesn't start it.

### What you like, per context (taste pool, taste train)

```bash
docker compose run --rm recommender python -m recommender taste pool
docker compose run --rm recommender-audio python -m recommender taste features
docker compose run --rm recommender-audio python -m recommender taste train
```

`pool` gathers songs you *haven't* chosen from the same neighbourhood: top tracks of the artists in your
lists and of their related artists (Deezer, about 4,000 songs). `features` then analyses them too (an hour or
two). `train` learns, for each context, what sets the chosen songs apart from the pool (and, for workout and
lab, from your other lists):

| Context | Chosen songs |
|---|---|
| workout | Poolside Disco; the ones also in Liked Songs count 3x |
| lab | Getting Things Done to Move Up; liked ones 3x |
| general | Liked Songs and KMT - Beast Mode (reported for comparison; too varied to pick from) |
| discovery: (bucket) | Liked Songs and KMT in one bucket, against pool songs in the same bucket |

Buckets: energy (calm / medium-energy / high-energy, thirds of your liked songs by danceable, party,
aggressive and not-relaxed, nudged by tempo) x genre family (Electronic, Rock, Funk / Soul...). A bucket
needs 20 liked songs; smaller ones fold into their family, then into "mixed".

Two scorers on what the songs sound like: a logistic regression on moods, tempo bands, loudness, mode and the
400 Discogs styles (its weights are the readable "what you like"), and embedding similarity to the chosen
songs. The regularisation and the mix of the two are picked by 5-fold cross-validation, and the held-out AUC
(0.5 = guessing, 1 = perfect) goes in `report.tsv`. Change the contexts with `~/recommender/taste/contexts.json`
(same shape as `model.CONTEXTS`).

Written to `~/recommender/taste/` and Drive `Recommender/taste`: `report.tsv`, `weights-<context>.tsv`
(every feature's weight, with its average in your chosen songs and in the pool), and the first picks,
30 each, at most 2 per artist, with Deezer and Spotify-search links and the top reasons: `workout-picks.tsv`,
`lab-picks.tsv`, and `discovery.tsv` (new artists only, the 30 shared across the buckets by size, with a
bucket column). `liked-buckets.tsv` lists which bucket each liked song fell in. Playlists in Spotify come once the
Spotify sign-in is set up.
