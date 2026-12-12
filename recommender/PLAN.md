# Recommender plan

The approved plan (2026-12-12):

1. **Spotify data and API access.** This step.
2. **Spotify recommender** that refreshes playlists on a schedule: a weekly deep discovery list, plus themed
   lists for listening contexts (driving all day for Instacart, coding in the lab, workouts) and for mood and
   genre. A learned engine with a feedback loop (plays, skips, saves of what it recommends), not an LLM
   picking songs.
3. **YouTube:** history and subscriptions in, picks out to a "Recommended" playlist (apps can't write to
   Watch Later).
4. **Netflix and Prime Video:** a recommendations page on the AI Workstation, opened on the home theater PC,
   with links to the titles, built from viewing-history exports.

## Done

* Sign-in (PKCE, no client secret; tokens in `~/.config/recommender/`, mode 600; paste-the-address fallback
  for signing in from another PC).
* Capture loop in Docker: player poll (device, progress, how each track ended), recently played, daily top
  items / Liked Songs / followed artists / playlists.
* Import of both privacy exports (extended streaming history and account data).
* Lists from phone screen recordings (`screens`): any Spotify list, including ones the API won't return
  (Discover Weekly, followed playlists), without waiting for the export; YouTube lists too.

## Next

* James: request the exports, create the Spotify app, sign in, start the container (README, Setup).
* After a week or two of capture: check that `segments` skips line up with the export's `skipped` /
  `reason_end` for the same days, and that device names separate the contexts.
* Merge `plays` from both sources into one listening log (the export and recently-played overlap).
* Step 2's design: candidate sources (Spotify removed its recommendations and related-artists calls for new
  apps), features, model, and the feedback loop.

## Open questions

1. **Spotify's Developer Policy** says not to "use the Spotify Platform or any Spotify Content to train a
   machine learning or AI model". A learned model fed from API data falls under that. The privacy export is
   your own personal data, obtained outside the API. Choices for step 2: train only on the export, use
   non-Spotify sources for candidates and features (for example MusicBrainz or ListenBrainz), or accept the
   risk for a private, one-user project. James decides.
2. **Candidates.** With recommendations and related artists gone, where do new tracks come from? Options:
   ListenBrainz / MusicBrainz similarity data, Last.fm's similar-artists API, Spotify search by genre or
   artist (10 results per call now), new releases from followed artists' albums.
3. **Contexts.** Device names may be enough to tell driving, lab and gym apart. If not: time of day, the
   export's `platform`, or a manual tag from the phone (a TaskDeck job).
