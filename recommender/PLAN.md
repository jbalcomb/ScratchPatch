# Recommender plan

The approved plan (2026-12-12):

1. **Spotify data and API access.**
2. **Context and feedback capture** (added 2026-12-12): phone location (home, gym, driving), home Wi-Fi,
   which of James's machines is in use, and a boost button (+1 for the song playing now, repeatable) as a
   graded liking signal.
3. **Spotify recommender** that refreshes playlists on a schedule: a weekly deep discovery list, plus themed
   lists for listening contexts (driving all day for Instacart, coding in the lab, workouts) and for mood and
   genre. A learned engine with a feedback loop (plays, skips, saves of what it recommends), not an LLM
   picking songs.
4. **YouTube:** history and subscriptions in, picks out to a "Recommended" playlist (apps can't write to
   Watch Later).
5. **Netflix and Prime Video:** a recommendations page on the AI Workstation, opened on the home theater PC,
   with links to the titles, built from viewing-history exports.

## Step 3 plan (approved 2026-12-12)

1. **Catalog** (`taste build`, done; `taste features` for step 2, `taste pool` + `taste train` for steps 3-4 as TSVs, written 2026-12-13): every song in the lists once, with its lists, Spotify URI and ISRC,
   Deezer and MusicBrainz links.
2. **Characteristics.** Free databases first (AcousticBrainz dump, GetSongBPM, ReccoBeats, Deezer BPM),
   then Essentia models on each song's 30-second Deezer preview for the gaps and for every song's
   embedding: tempo, key, loudness, danceability, arousal/valence, moods, vocal/instrumental, Discogs
   genre/style scores, a 1280-number embedding. Plus release year and MusicBrainz/ListenBrainz tags. A
   desktop listener that analyses whole songs as they play is an optional later add-on.
3. **Taste weights per context.** Workout (Poolside Disco, liked ones strongly), lab (Getting Things
   Done), general (Liked Songs; KMT where it overlaps). Each against a few thousand similar unchosen
   tracks. Logistic regression on the readable features (weights you can read) plus embedding similarity.
4. **Candidates and first output.** ListenBrainz similar artists/recordings, Deezer related artists, new
   releases from liked artists; known songs filtered out; three playlists of 30: Workout Picks, Lab
   Picks, Discovery.
5. **Feedback loop.** Boosts, skips, saves and full plays from capture; weekly retrain; the boost weight
   is learned.

**Discovery by buckets (approved 2026-12-13).** One model for all of Liked Songs guessed barely better
than chance (held-out AUC 0.61): the list is too varied. So Liked Songs (and KMT) are split into named
buckets first, from what is already measured: energy (calm / medium / high, the thirds of his own liked
songs on danceable, party, aggressive and not-relaxed, nudged by tempo) x genre family (the Discogs parent
with most weight: Electronic, Rock, Funk / Soul...). A bucket needs 20 liked songs; smaller ones merge into
their family, then into "mixed". Pool songs go in the bucket they'd fall in by the same rule. One model per
bucket learns what he picks within it; Discovery's 30 picks are shared by bucket size, new artists only.
`liked-buckets.tsv` shows where each liked song landed. Later, if wanted: Deezer's explicit flag,
MusicBrainz tags, lyric tone (gentle / positive / raunchy / silly) from LRCLIB lyrics.

Spotify identifies songs and writes playlists; no Spotify content trains the model.

## Done

* Sign-in (PKCE, no client secret; tokens in `~/.config/recommender/`, mode 600; paste-the-address fallback
  for signing in from another PC).
* Capture loop in Docker: player poll (device, progress, how each track ended), recently played, daily top
  items / Liked Songs / followed artists / playlists.
* Import of both privacy exports (extended streaming history and account data).
* Step 2: context service in the same container (`recommender.context`): boost endpoint and page, OwnTracks
  receiver, Wi-Fi events, machine activity stretches, rule-based context labels computed on read
  (`context now`, `context timeline`), and the one-file activity agent for Windows, Linux and macOS.
* Lists from phone screen recordings (`screens`): any Spotify list, including ones the API won't return
  (Discover Weekly, followed playlists), without waiting for the export; YouTube lists too.

## Next

* James: request the exports, create the Spotify app, sign in, start the container (README, Setup).
* James: step 2 setup (README, Context and boosts): token, `context.json`, Tailscale Serve on port 8448,
  HTTP Shortcuts boost button, OwnTracks, the agent on six machines.
* After a week or two of context: check `context timeline` against what you remember (driving days,
  gym, lab), tune the thresholds in `context.json` / `classify.py`, and decide whether OwnTracks
  Significant mode is enough for driving or Move mode is needed.
* After a week or two of capture: check that `segments` skips line up with the export's `skipped` /
  `reason_end` for the same days, and that device names separate the contexts.
* Merge `plays` from both sources into one listening log (the export and recently-played overlap).
* Step 3's design: candidate sources (Spotify removed its recommendations and related-artists calls for new
  apps), features, model, and the feedback loop.

## Open questions

1. **Spotify's Developer Policy** says not to "use the Spotify Platform or any Spotify Content to train a
   machine learning or AI model". A learned model fed from API data falls under that. The privacy export is
   your own personal data, obtained outside the API. Choices for step 3: train only on the export, use
   non-Spotify sources for candidates and features (for example MusicBrainz or ListenBrainz), or accept the
   risk for a private, one-user project. James decides.
2. **Candidates.** With recommendations and related artists gone, where do new tracks come from? Options:
   ListenBrainz / MusicBrainz similarity data, Last.fm's similar-artists API, Spotify search by genre or
   artist (10 results per call now), new releases from followed artists' albums.
3. **Contexts.** Answered by step 2's signals. Still open: how the model uses them (one model with context as a
   feature, or per-context playlists trained on that context's plays), and how much weight a boost gets
   compared to a Like, a full listen and a skip. Start by learning that weight rather than fixing it.
