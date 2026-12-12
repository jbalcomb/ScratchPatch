# Playlist recording

One job in the **Capture** category. It sends a screen recording of a Spotify (or YouTube) list from the
phone to the recommender's screens service on the AI Workstation, over Tailscale, and gets the list back.
The workstation does the reading (ffmpeg and tesseract, the same import as `python -m recommender screens
import`); the phone only sends the video. So a long recording never has to fit an upload limit anywhere
else: a 55-second recording is past 30 MB, a 3-minute one a few hundred.

## Setup

1. On the workstation, start the `recommender-screens` container and publish it as the Tailscale Service
   `recommender-screens`: [recommender/README.md](../../../recommender/README.md), *Sending recordings from the
   phone*.
2. On the phone, connect Tailscale.
3. Open the job, tap the **tune** icon and paste the **Token** (`RECOMMENDER_TOKEN` from
   `~/.config/secrets.env` on the workstation; kept in the vault as the `recommender_token` credential). The
   **Screens service URL** defaults to `https://recommender-screens.tailc54221.ts.net`; if the workstation
   serves it on its own name instead, set it to that address (e.g. `https://imustai.tailc54221.ts.net:8099`).

When the job opens it checks `GET /api/health`: it says when the service is down, when the phone isn't on
Tailscale, when ffmpeg or tesseract is missing there, and when the token is needed but not set.

## Using it

Record the list as in [recommender/README.md](../../../recommender/README.md) (*Recording (Android)*: short
steady swipes, Do Not Disturb, stop after the Recommended songs come up). Then:

| Field | What |
|---|---|
| Screen recording | Browse to the video (Android keeps them in Movies or DCIM/Screen recordings) |
| List name | e.g. *Road Trip Mix*; blank uses the file name |
| App | `spotify` (title, artist), `youtube` (title, channel) or `generic` |

**Read list** sends the video (the bar shows MB sent), then waits while the workstation reads it (the bar
follows the seconds of video read; about a second of work per second of video). Cancel stops the wait; the
workstation carries on and the list still goes into its store.

The result: the list, one row per song with `?` on rows read in only one frame (worth a glance), the
warnings (a fast swipe that may have skipped rows), and the CSV:

* saved **beside the video** as `<List name>.csv` (or `<List name> (2).csv`: an earlier one is never
  overwritten), small enough to share anywhere;
* also at **CSV on the workstation**, a link to the service's copy.

A video sent twice is read once: the second run brings back the first list and says so.
