# TaskDeck keys

One copy of every TaskDeck credential (API keys, the Google service-account key, tokens) and each job's
plain settings, on the AI Workstation. TaskDeck on the phone and TaskDeck Desktop are each **connected
once** and then fetch what changed, so a key is entered once, not on every device, and a device that loses
its keys gets them back by syncing. Each device still keeps its own copy and works from it when the
workstation is off.

Why and how it fits with the apps: [taskdeck/docs/CREDENTIALS.md](../taskdeck/docs/CREDENTIALS.md).

Python standard library only (HTTP server and SQLite). Listens on `localhost:8102`; reached from your
devices through Tailscale Serve on the workstation's own name, **`https://imustai.tailc54221.ts.net:8449`**.

## Install on the workstation

1. Start it:

   ```bash
   cd ScratchPatch/taskdeck-keys
   mkdir -p ~/taskdeck-keys            # the data folder; made by you so it belongs to you
   docker compose up -d --build
   curl -s http://127.0.0.1:8102/api/health
   ```

2. Give it an HTTPS address on your tailnet, the same way as the other services on the workstation (see
   the root README's Conventions):

   ```bash
   sudo tailscale serve status                                   # 8449 should still be free
   sudo tailscale serve --bg --https=8449 http://127.0.0.1:8102
   ```

   Check from the phone's browser: `https://imustai.tailc54221.ts.net:8449/api/health`. (A Tailscale Service, `--service=svc:keys`, doesn't
   work here: the workstation isn't a tagged node.)

**After pulling new code:** `git pull && docker compose up -d --build`.

## Connect a device

On the workstation:

```bash
docker exec taskdeck-keys python -m keys_service pair
```

It prints a code like `K7QM-3XPD`, good once for 10 minutes. In TaskDeck: **Settings → Credentials →
Connect**, enter the address and the code. The device gets its own token (kept in its vault; the service
keeps only a hash of it). Five wrong codes in a row cancel every open code.

```bash
docker exec taskdeck-keys python -m keys_service devices          # connected devices, last seen
docker exec taskdeck-keys python -m keys_service revoke <id>      # disconnect one (lost phone)
docker exec taskdeck-keys python -m keys_service history          # who changed what (never values)
```

## How changes meet

* Every change gets a revision number. A device sends, with each change, the revision it last saw of that
  key (`base`). If the key changed on the workstation since, the change is **refused (409) with the
  workstation's value**, and the device asks you which to keep; nothing is overwritten silently.
* Removing a key is an explicit action, kept as a removal so other devices learn of it. An empty value is
  refused: a blank field never erases a key.

## What protects the keys here

The values are stored as they are, in `~/taskdeck-keys/keys.sqlite3`: the folder is `0700` and the file
`0600`, the same protection as `~/.config/secrets.env`. The service only listens on `localhost`, every
request but health and pairing needs a device token, and nothing logs values or request bodies.

Anyone who can read your home folder on the workstation can read the keys. The encrypted backup (stage 3
in CREDENTIALS.md) is the copy meant to leave the machine.

## API

See the docstring at the top of [keys_service/server.py](keys_service/server.py).

## Tests

```bash
python -m pytest -q
```
