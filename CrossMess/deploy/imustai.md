# CrossMess on imustai (operations)

Runbook for whoever looks after the AI Workstation. Moved here from Velociraptor on 2026-12-18.

## What runs

| container | what | listens on (localhost only) | tailnet |
|---|---|---|---|
| `crossmess-gateway` | the gateway: senders post here, it screens, signs and publishes | 127.0.0.1:8103 | https://crossmess.tailc54221.ts.net |
| `crossmess-nats` | NATS JetStream, run by `crossmess nats-run` (reloads on config changes) | 127.0.0.1:4222 | nats://crossmess.tailc54221.ts.net:4222 |
| `ts-crossmess` | Tailscale sidecar for both (in `~/develai/docker-compose.yml`, serve config `~/develai/tailscale/serve/crossmess.json`) | | |

- Compose: `~/develai/ScratchPatch-CrossMess/CrossMess/compose.yaml`. Both containers use host networking,
  run as uid 1000, and restart unless stopped. Image `crossmess:local`, built from the Dockerfile there
  (Python 3.12, a pinned nats-server 2.15.3 checked by SHA-256).
- Keys and settings: `~/crossmess/config` (0700, files 0600), which is `/config` in the containers:
  - `gateway.key`: the gateway's signing key. Every device trusts its public half. Losing it means
    re-trusting every device.
  - `senders.json`, `devices.json`: who may send, and which devices may receive which channels.
  - `nats-gateway.nk`, `nats/`: the gateway's NATS key, the server config, and the JetStream store.
  - `phone.toml`: which channels also go to the phone's ntfy (`develai-ntfy`, 127.0.0.1:8180) and which
    link hosts a tap may open.
- Logs: `docker logs crossmess-gateway`; `~/crossmess/data/nats.log`. Every admission or refusal is in
  `~/crossmess/data/audit.jsonl` (never the message text).
- Health: Gatus checks `CrossMess gateway` (https health) and `CrossMess NATS` (tcp 4222), group Apps, and
  alerts to `imustai-alerts`.
- Sender credentials kept on this machine: `~/.config/crossmess/` (Flow Maker's `flowmaker.sender.json`).

## Everyday commands

Run from anywhere on imustai. `CROSSMESS_CONFIG=/config` is set in the image, so no `--config` is needed.

```bash
docker exec crossmess-gateway python -m crossmess senders
docker exec crossmess-gateway python -m crossmess add-sender NAME --kind script --channels CH1,CH2 --gateway https://crossmess.tailc54221.ts.net --out /config/NAME.sender.json
docker exec crossmess-gateway python -m crossmess remove-sender NAME
docker exec crossmess-gateway python -m crossmess devices
docker exec crossmess-gateway python -m crossmess add-device NAME --channels CH1,CH2
docker exec crossmess-gateway python -m crossmess remove-device NAME
```

- `add-sender` writes the credentials file into `~/crossmess/config`. Move it to whoever needs it, and
  don't leave it there: the gateway keeps only the public half.
- `add-device` writes `NAME.device.nk` (the device's NATS seed) into `~/crossmess/config`. Copy it to the
  device's `~/.config/courier/`, then delete it here. `nats-run` reloads NATS within seconds. The gateway
  creates the device's queues on its next message, so the device logs `ServiceUnavailableError` until
  then; that's expected.
- A new phone channel: add a `[channels.NAME]` table to `phone.toml` (format in `src/crossmess/phone.py`),
  then `docker restart crossmess-gateway`.

## Update after a code change

The folder is a copy of the CrossMess branch (not yet a git worktree, because the branch hadn't been
pushed). Once it is pushed, replace the folder with a worktree:
`git -C ~/develai/ScratchPatch worktree add ~/develai/ScratchPatch-CrossMess CrossMess`, keeping
`~/crossmess` untouched. Then:

```bash
cd ~/develai/ScratchPatch-CrossMess/CrossMess && docker compose up -d --build
```

Senders and devices notice nothing but a few seconds of 502s or reconnects.

## Devices

| device | broker | channels |
|---|---|---|
| velociraptor (Windows, "Courier Device" task) | nats://crossmess.tailc54221.ts.net:4222 | agent-inbox, clip |

The phone has no CrossMess agent. It gets the `phone.toml` channels through the ntfy app.

## Known gaps

- `develai-ntfy` has no access control, so anyone on the tailnet can read or post to any topic, including
  `flows`. Adding ntfy users would mean giving the phone's ntfy app a login for its subscriptions.
- One NATS server, no replicas. JetStream is on disk in `~/crossmess/config/nats/jetstream`; messages expire
  after at most a day anyway. Back up `~/crossmess/config` (it holds the keys); `data/` is logs only.
- Velociraptor still has the old gateway's files in `C:\develai\ScratchPatch\CrossMess\bin` and its
  ntfy tokens in `~/.config/courier`. They're unused now.
