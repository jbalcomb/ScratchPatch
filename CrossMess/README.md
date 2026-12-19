# Courier

Carry short messages (text, links, small images) from a web page, a script or an AI agent to every
device you own, where a local agent decides what to do with each one: show it, put it on the
clipboard, open it, or hand it to a handler. **A message is data and never chooses its own action.**

Design doc: <https://claude.ai/artifact/4GTHDgziygR7nYupHYqdcj> (threat model, message format,
components, phase plan).

So far: the signed envelope, the fixed screening stage, the Phase A gateway that admits messages
over HTTP and publishes them to a private ntfy, and the device agent that acts on them (clipboard,
notifications, inbox, links), with install scripts for Windows, Linux and (device agent only) macOS.

**Where it runs now:** the gateway and NATS run in Docker on imustai, at https://crossmess.tailc54221.ts.net.
- To send a message from a program or agent (including Flow Maker's phone notifications), see [SENDING.md](SENDING.md).
- To run or change the service, see [deploy/imustai.md](deploy/imustai.md).
- Phone copies of chosen channels go to the ntfy app through `phone.toml` (see `src/crossmess/phone.py`).

```
sender ──make_submission──▶ gateway.admit ──signed envelope──▶ broker ──▶ agent.receive ──▶ toppings ──▶ action tier
            (sender_sig)      token check, screen, gw_sig                   verify, re-screen
```

| Module | What it does |
|---|---|
| `crossmess/ruleset.toml` | The fixed screening rules. Its SHA-256 is stamped into every envelope; agents can pin the hashes they accept. |
| `crossmess/screen.py` | `screen()`: reject, or normalize and label a body. Stages only add labels; the optional AI classifier runs last and can't vouch for anything. |
| `crossmess/envelope.py` | The envelope dataclass, canonical JSON, Ed25519 signing, ULIDs, `make_submission()` for senders. |
| `crossmess/gateway.py` | `admit()`: token scope, timestamps, sender signature, screening, gateway signature. |
| `crossmess/agent.py` | `receive()`: gateway signature, ruleset pin, expiry, replay window, re-screen with the local ruleset. `native_text()`: the only place LF becomes CRLF (Windows). |
| `crossmess/server.py` | The Phase A gateway HTTP API: `POST /messages`, per-sender rate limit, duplicate-ID handling, an audit log with no bodies. |
| `crossmess/store.py` | Gateway key and `senders.json` (public keys and secret hashes only; re-read when it changes). |
| `crossmess/ntfy.py` | Publishes admitted envelopes to a self-hosted ntfy topic per channel. |
| `crossmess/device.py` | The device agent: `device.toml` policy, toppings, action tiers and their guards, inbox, and the ntfy subscriber that resumes after the last message. |
| `crossmess/desktop.py` | Clipboard and notifications on Windows (Win32, kept out of clipboard history and cloud sync; WinRT toasts), macOS (pbcopy, osascript) and Linux (wl-copy or xclip, notify-send). |
| `crossmess/client.py` | Sending side: loads a credentials file, signs, posts, and turns gateway refusals into plain reasons. |
| `crossmess/mcp.py` | MCP server (stdio) with one tool, `send_to_devices`, so an AI agent can send as its own sender. |
| `crossmess/ntfy_setup.py` | Writes ntfy's private `server.yml`: no anonymous access, a write-only gateway token, a read-only device token. |
| `crossmess/nats_setup.py` | Phase B: `nats-server.conf` with one JetStream stream and server-enforced permissions per device key (`devices.json`); `nats-run` applies changes while it runs. |
| `crossmess/nats_bus.py` | Phase B: the gateway's JetStream publisher (keeps consumers in step with the devices) and the device's pull loop (a queue message a device doesn't act on goes back for another). |
| `crossmess/__main__.py` | `python -m crossmess serve · gateway-key · add-sender · remove-sender · senders · send · mcp · ntfy-setup · ntfy-run · nats-setup · nats-run · add-device · remove-device · devices · device-init · device-broker · device · inbox`. |

Line endings: LF is canonical everywhere inside Courier (stored, signed, hashed, sent), like git's
object store. Agents convert to the host's form only when text leaves Courier.

## Install (Phase A: ntfy + gateway)

```powershell
# Windows: two logon tasks, "Courier ntfy" and "Courier Gateway", restarted within 5 minutes if they die
powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
```
```bash
# Linux: systemd user services courier-ntfy and courier-gateway (Restart=always)
bash scripts/install-linux.sh
```

The script creates `.venv`, downloads ntfy 2.35.0 into `bin/` (refused unless its SHA-256 matches
the pinned one), writes `~/.config/courier` (readable only by you), starts both services, and runs
`tailscale serve` so devices reach them at `https://<machine>.<tailnet>.ts.net:8766` (gateway) and
`:2586` (ntfy). It prints the gateway's public key and where the device token is. Rerunning it is
safe; keys, tokens and senders are kept. macOS can't host the broker (ntfy's server doesn't run
there), but it can run device agents.

ntfy is private: anonymous access is denied and its web app is off. The gateway holds a
write-only token (`ntfy-gateway.token`) and devices share a read-only one (`ntfy-device.token`),
so nothing reaches a channel except through the gateway. Per-device broker credentials come in
Phase B.

```powershell
cd src
..\.venv\Scripts\python -m crossmess add-sender laptop-agent --kind agent --channels clip,agent-inbox --gateway https://<machine>.<tailnet>.ts.net:8766
..\.venv\Scripts\python -m crossmess send clip "git status" --creds $HOME\.config\courier\laptop-agent.sender.json
```

`add-sender` writes the sender's credentials file once (private key + bearer secret); the gateway
keeps only the public key and the secret's SHA-256. `remove-sender` revokes it at once.
`gateway-key` prints the public key device agents verify envelopes with (also at `GET /gateway-key`).

| Status | Meaning |
|---|---|
| 202 | Admitted and published; the reply lists the labels |
| 200 | Same sender and id seen before; not published again |
| 400 / 422 | Invalid envelope or credentials scope / content rejected by screening |
| 401 | Unknown sender secret |
| 413 | Envelope over `--max-envelope` (ntfy's 4 KB message limit by default) |
| 429 | Over `--rate` messages per minute for this sender |
| 502 | ntfy unreachable; safe to retry with the same submission |

## Labels

Screening adds these; device policy acts on them.

| Label | Meaning |
|---|---|
| `trailing_newline_removed` | Body ended in whitespace holding a newline (would run on paste) |
| `ansi_removed`, `control_removed`, `cr_normalized` | Terminal escapes, control characters or a lone CR were removed |
| `bidi_removed`, `invisible_removed` | Direction overrides, zero-width, tag or variation-selector-supplement characters were removed |
| `multiline`, `shell_chars`, `long` | Shape of the text after normalization |
| `has_url`, `url_not_https`, `url_userinfo`, `url_idn`, `url_mixed_script` | Links and lookalike tricks |
| `secret` | Looks like a private key, cloud or API token, or a JWT |
| `origin_agent`, `origin_script`, `origin_web` | Set from the sender's token, never from the request |
| `ai_suspicious`, `ai_injection`, `ai_unavailable` | Optional classifier; `clean` adds nothing |

## Tests

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install "cryptography>=42" "pytest>=8"
.venv\Scripts\python -m pytest
```

## Device agent

Each device runs an agent that subscribes to ntfy with the read-only device token, verifies and
re-screens every envelope, runs the subscription's toppings, and does at most what
`~/.config/courier/device.toml` allows for that channel. Nothing in a message can raise it.

```powershell
# Windows: logon task "Courier Device" (it needs your session for the clipboard)
powershell -ExecutionPolicy Bypass -File scripts\install-device-windows.ps1 -Ntfy https://<broker>.<tailnet>.ts.net:2586 -GatewayKey <key>
```
```bash
# Linux: systemd user service tied to your desktop session; needs wl-copy or xclip, and notify-send
bash scripts/install-device-linux.sh https://<broker>.<tailnet>.ts.net:2586 <gateway key>
```
```bash
# macOS: LaunchAgent net.courier.device in your login session (KeepAlive); uses pbcopy and osascript
bash scripts/install-device-macos.sh https://<broker>.<tailnet>.ts.net:2586 <gateway key>
```

Copy `ntfy-device.token` from the broker machine's `~/.config/courier` first. On the broker
machine itself both arguments can be left out. `python -m crossmess inbox` shows what arrived.

| Action | What it does | Refused when |
|---|---|---|
| `inbox` | Appends to `data/inbox.jsonl` | Never; a `secret` body is not written to disk |
| `notify` | Desktop notification (first 240 characters) and the inbox | Never; a `secret` body is hidden |
| `clipboard` | Copies with native line endings; clears after `clear_after` s if still unchanged | Not text; `ai_injection`; `secret`, `multiline`, `shell_chars` unless allowed |
| `open-url` | Opens one https link in the browser | Anything but a single https URL; `url_*`, `ai_*` or `secret` labels |

When a clipboard or open-url action is refused, you get a notification saying why (never the
text itself). Toppings: filters `drop-labels`, `allow-origins`, `allow-senders`; mutations
`single-line`, `trim`, `max-length`. Labels about origin and content stay with a message whatever
the toppings do; guards about the body's shape (`multiline`, `shell_chars`, `long`) look at the
body actually being delivered, so `single-line` can make a message copyable. Over ntfy a `queue`
message goes to every device like `fanout`; over NATS one device claims it.

## Send from the phone

TaskDeck's **Send to Devices** job signs submissions on the phone and posts them to the gateway.
Create its sender with `--paste-string` and paste the printed line into the job's settings:

```powershell
..\.venv\Scripts\python -m crossmess add-sender phone --kind human --channels clip,agent-inbox --gateway https://<machine>.<tailnet>.ts.net:8766 --paste-string
```

The line is the credentials file in one line (`courier-sender:` + base64), so treat it as a secret.
On imustai, run it as `docker exec crossmess-gateway python -m crossmess add-sender ...` (see
[deploy/imustai.md](deploy/imustai.md)).

## Notifications to the phone (ntfy app)

The phone has no CrossMess agent. It runs the ntfy app, which follows imustai's own ntfy server, separate
from the private ntfy of Phase A:

- **Server:** https://ntfy.tailc54221.ts.net, container `develai-ntfy` in `~/develai/docker-compose.yml`,
  localhost port 8180, `ts-ntfy` sidecar. Messages are kept for 72 hours.
- **Topics the phone follows:** `imustai-alerts` (Gatus health checks, Diun image updates) and `flows`
  (Flow Maker, through CrossMess).
- **No login:** anything on the tailnet can read or post any topic, so never send a secret through it.

For the channels listed in `~/crossmess/config/phone.toml`, the gateway posts a readable copy of each admitted
message to that ntfy. The first line is the title and the sender is always named. A tap opens a link only if it
is https on the channel's allowed hosts and screening didn't flag it, and text that looks like a secret is
held back (rules in `src/crossmess/phone.py`). The phone trusts the gateway and ntfy rather than checking a
signature, so route only channels whose senders you'd accept that for. To add a channel, add a
`[channels.NAME]` table, run `docker restart crossmess-gateway`, and subscribe the phone to its topic.

## Send from an AI agent (MCP)

Give each agent its own sender, so it can be revoked on its own and devices can tell it apart:

```powershell
..\.venv\Scripts\python -m crossmess add-sender claude --kind agent --channels clip,agent-inbox --gateway https://<machine>.<tailnet>.ts.net:8766
```

Then register it as a stdio MCP server. For Claude Code:

```powershell
claude mcp add courier --scope user --env PYTHONPATH=C:\path\to\CrossMess\src -- C:\path\to\CrossMess\.venv\Scripts\python.exe -m crossmess mcp --creds C:\Users\you\.config\courier\claude.sender.json
```

The tool, `send_to_devices`, offers only the sender's channels and takes plain text up to 3,000
characters. The gateway stamps `origin_agent` from the sender's token, screening runs as for any
sender, and each device's policy decides what happens; the agent learns only whether the gateway
admitted the message and which labels it got. Prompt injection can still make an agent send
something, which is why every agent message carries `origin_agent` and devices can filter on it
with `drop-labels` or `allow-origins`.

## Move to NATS (Phase B)

ntfy gives every device the same read token. NATS JetStream gives each device its own key, which
the server limits to that device's channels, so a leaked key exposes one device and
`remove-device` cuts off only that one. It also lets one device claim a `queue` message.

Devices move one at a time: while some still use ntfy, the gateway publishes to both.

1. On the gateway machine, add NATS. It installs nats-server 2.15.3 (hash-checked), adds the
   "Courier NATS" task (or `courier-nats` service), serves port 4222 on the tailnet, and switches
   the gateway to `serve --nats ... --also-ntfy`. Reruns keep NATS.

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Nats
   ```
   ```bash
   bash scripts/install-linux.sh --nats
   ```

2. For each device, create its key on the gateway machine and copy the `NAME.device.nk` it writes
   to that device's `~/.config/courier`:

   ```powershell
   ..\.venv\Scripts\python -m crossmess add-device laptop --channels clip,agent-inbox
   ```

3. On the device, rerun its install script with the NATS URL and its name. An existing
   `device.toml` keeps its policy: only a `[nats]` table is added (`device-broker`), and the
   previous file is saved as `device.toml.bak`.

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install-device-windows.ps1 -Nats nats://<machine>.<tailnet>.ts.net:4222 -Name laptop
   ```
   ```bash
   bash scripts/install-device-linux.sh --nats nats://<machine>.<tailnet>.ts.net:4222 laptop   # or install-device-macos.sh
   ```

To go back, run `python -m crossmess device-broker ntfy` and restart the agent. `devices` lists
the keys and `remove-device NAME` revokes one; `nats-run` applies both within seconds. NATS
traffic is plain TCP inside Tailscale's WireGuard tunnel, like the rest of Courier's traffic.

While the gateway publishes to both brokers, envelopes stay within ntfy's 4 KB limit. If
either broker refuses a message, the gateway answers 502 and the sender retries with the same id.
NATS and the device agents both drop a repeat, so nothing arrives twice.

## Next

Phase A is complete. From Phase B, the MCP server and the NATS transport are in. Still to do: move
the remaining devices to NATS and then retire ntfy, and a native agent for phones.
