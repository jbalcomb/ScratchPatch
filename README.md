# ScratchPatch

A patch of scratch projects: proofs of concept and MVPs, each in its own folder.

| Project | What it is |
|---|---|
| [taskdeck/](taskdeck/) | TaskDeck: an Android app (Python/Flet) that runs pluggable jobs, with a command palette and pinned tiles. First real job: Daily Log → Google Sheet. |
| [taskdeck-desktop/](taskdeck-desktop/) | TaskDeck Desktop: TaskDeck for Windows in C++, first with Dear ImGui, later measured against a WinUI 3 / Windows App SDK build. |
| [budget/](budget/) | Budget: upload Bank of America exports from the phone; transactions land in SQLite, categorized by a hand-edited rules file, with balance checks and undo. Runs in Docker on the AI Workstation behind Tailscale. |
| [voice-rec/](voice-rec/) | Voice notes: recorded in TaskDeck on the phone, then transcribed (Whisper), categorized (llama.cpp) and archived in Postgres, an Obsidian vault and the knowledge graph on the AI Workstation. |
| [tab-ledger/](tab-ledger/) | Tab Ledger: a Chrome extension that records every window and tab, summarizes each page, tracks scrolling and copy/paste, and writes a script that reopens them. |
| [journal/](journal/) | Journal (planned): every run of every project recorded in full, with its files, on the device first and then in a service on the AI Workstation; recent days copied to Drive for agents. Design: [PRD](journal/PRD.md). |
| [taskdeck-keys/](taskdeck-keys/) | TaskDeck keys: one copy of every TaskDeck credential and job setting on the AI Workstation; the phone and desktop apps connect once and sync, so a key is entered once. Behind Tailscale. |
| [home-runner/](home-runner/) | Home Runner: a small authenticated HTTP service on the workstation that runs a fixed list of jobs, so TaskDeck can start them over Tailscale. |
| [discord-capture/](discord-capture/) | Discord Capture: pulls Discord server messages into SQLite, with a resumable historic backfill and a scheduled sync that stays far inside the rate limits. |
| [CrossMess/](CrossMess/) | Courier: a cross-device message bus. Signed messages, a fixed screening stage every message passes before any device acts on it, a gateway and NATS broker (in Docker on imustai, https://crossmess.tailc54221.ts.net), and device agents. Chosen channels also reach the phone as ntfy notifications. To send, see [SENDING.md](CrossMess/SENDING.md). |
| [photo-ocr/](photo-ocr/) | Photo OCR: phone photos of receipts and products read by local models on the AI Workstation, checked and reviewed, then used for a shopping list and for matching receipts to the bank transactions in budget. Immich holds the photos; one Docker service behind Tailscale; TaskDeck jobs on the phone. |
| [flow-maker/](flow-maker/) | Flow Maker: pipelines across the tailnet's machines (Chromers browser flows, Home Runner jobs, services), with the files passed along, and one list of every automation that exists. First: Bank of America exports into the budget service. |
| [pdf-parser/](pdf-parser/) | PDF Parser: a PDF from the phone becomes a folder of text (with fonts and positions), tables, images and OCR, plus a manifest for rebuilding the document later. Images get heuristic checks, then the local vision model, with retries. Docker service on the AI Workstation; a TaskDeck job on the phone. |
| [recommender/](recommender/) | Recommender: a personal recommendation engine for Spotify, then YouTube, Netflix and Prime Video. So far, a Docker service on the AI Workstation that captures Spotify listening (plays with device and skips, top items, Liked Songs, playlists) into SQLite, plus an importer for Spotify's privacy export. |

**Phone notifications (ntfy).** The phone's ntfy app follows imustai's ntfy server, https://ntfy.tailc54221.ts.net (container `develai-ntfy` in `~/develai/docker-compose.yml`, localhost port 8180). Topics: `imustai-alerts` (Gatus health checks, Diun image updates) and `flows` (Flow Maker results, through CrossMess). It has no login, so anything on the tailnet can read or post any topic; never send secrets through it. Programs that need a checked sender and a safe tap link post through CrossMess instead of to ntfy directly.

## Conventions

* One top-level folder per project, with its own README, dependencies and tests. Nothing project-specific at the root.
* GitHub Actions workflows must live in `.github/workflows/` at the root, so each is named after its
  project (`taskdeck-ci.yml`, ...), runs with `working-directory` set to the project folder, and only
  triggers on changes under that folder.
* Services on the AI Workstation (`imustai`) listen on `localhost` only, on a port no other service uses, and are
  reached from other devices through **Tailscale Serve on the workstation's own name**, one HTTPS port each:
  `sudo tailscale serve --bg --https=<port> http://127.0.0.1:<local port>` gives
  `https://imustai.tailc54221.ts.net:<port>`. Tailscale Services (`tailscale serve --service=svc:...`, their own
  `<service>.tailc54221.ts.net` name) don't work there: the workstation isn't a tagged node ("service hosts must be
  tagged nodes"). A service that needs its own name can get one from a Tailscale sidecar container, as pdf-parser
  does (`ts-pdf-parser` in `~/develai/docker-compose.yml`). HTTPS ports in use (`tailscale serve status`, 2026-12-12):

  | Port | localhost | What |
  |---|---|---|
  | 443 | 8092 | budget |
  | 8443 | 8180 | ntfy (legacy address; https://ntfy.tailc54221.ts.net via the ts-ntfy sidecar) |
  | 8444 | 8093 | photo-ocr |
  | 8445 | 8095 | voice-rec (setup.sh picks it) |
  | 8446 | 8796 | |
  | 8447 | 8101 | recommender screens (TaskDeck Playlist recording) |
  | 8448 | 8100 | recommender context and boosts |
  | 8449 | 8102 | taskdeck-keys |
  | 8765 | 8765 | home-runner (systemd user service, not Docker) |

  Local ports already taken: 8090 develai-status-api, 8092 budget, 8093 photo-ocr, 8095 voice-rec, 8096
  pdf-parser, 8097 llama-embed, 8098 h3-proxy, 8099 h3 (sd-server), 8100-8101 recommender, 8102 taskdeck-keys, 8103 crossmess-gateway, 8180 ntfy,
  4222 crossmess NATS (CrossMess has its own name from the ts-crossmess sidecar), 11435 llama.cpp;
  Serve also forwards TCP 8081, 8090, 8091, 8787 and 11435. The full list of services, with where each one's
  key lives, is in the platform's shared registry doc (not in the repo).
  Take the next free one and add it here.
