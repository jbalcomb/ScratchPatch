# Recommender

A personal recommendation engine: learn what James listens to and watches, and recommend more of it.
Spotify first (recommendation playlists), then YouTube (a "Recommended" playlist) and Netflix / Prime Video
(a page on the AI Workstation with links to titles).

**Step 1, this folder so far: capture Spotify data.** A small service on the AI Workstation signs in to
Spotify once, then keeps a SQLite store of every play (with the device and whether the track was cut short),
your top tracks and artists, Liked Songs, followed artists and playlists. The privacy data export, once
Spotify sends it, adds the full history with skip flags. No model yet: that's step 2 ([PLAN.md](PLAN.md)).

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
as a small CSV beside the video). Setup, once:

1. Put a token in `~/.config/secrets.env`: `RECOMMENDER_TOKEN=$(openssl rand -hex 24)` (the context service
   uses the same one). Without it anyone on the tailnet could send videos.
2. `docker compose up -d --build` starts `recommender-screens` with the rest. Check:
   `curl -s http://127.0.0.1:8099/api/health` (it says whether ffmpeg and tesseract are there).
3. Publish it as the Tailscale Service `recommender-screens`: define it (port 443) in the Tailscale admin
   console (Services), then `sudo tailscale serve --service=svc:recommender-screens --https=443 http://127.0.0.1:8099`,
   and approve the workstation as its host if asked. Check from the phone's browser:
   `https://recommender-screens.tailc54221.ts.net/api/health`.
4. In TaskDeck, open **Playlist recording**, tap the tune icon and paste the token.

Videos sent this way are kept in `~/recommender/screens/uploads/`; the lists go into `recommender.db` like any
other import (`screens list`, `show`, `resolve` work on them). A video sent twice is read once. The service
reads one video at a time; a 1-minute recording takes about a minute. Endpoints are listed at the top of
`src/recommender/screens/server.py`.

### Importing

Copy the videos into `~/recommender/screens/` on the workstation (Syncthing, USB, anything), then:

```bash
docker compose run --rm recommender python -m recommender screens import /data/screens --app spotify
docker compose run --rm recommender python -m recommender screens list
docker compose run --rm recommender python -m recommender screens show 1 --csv /data/screens/list-1.csv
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

`login`, `status`, `run` (the loop), `poll`, `recent`, `library` (one job each, for testing), `import-history PATH`.
And `python -m recommender screens import|list|show|resolve|serve` (above; needs `ffmpeg` and `tesseract`
installed outside Docker).
Settings: `SPOTIFY_CLIENT_ID`, `SPOTIFY_REDIRECT_URI` (default `http://127.0.0.1:8899/callback`),
`SPOTIFY_TOKEN_FILE` (default `~/.config/recommender/spotify-token.json`), `RECOMMENDER_HOME` (default `~/recommender`).

Tests: `cd recommender && python -m pytest -q`. They use made-up data only: never commit a real export,
token or database (`.gitignore` covers `data/`, `*.db`, the token file).
