# Sending a message through CrossMess

For programs and agents that want to reach Jim's devices: a phone notification, a desktop inbox entry, a
clipboard. You post one signed message to the gateway; the gateway screens it and passes it on. What each
device does with it (notify, copy, open a link) is set on the device, never by the message.

## What you need

- **A sender**: a name, a kind, and the channels it may post to. Whoever runs the gateway creates it and
  hands you a credentials file (JSON, mode 0600). Treat it like a password; it can't be shown again, only
  replaced. Ask for one rather than making your own.
- **The gateway**: `https://crossmess.tailc54221.ts.net` (tailnet only). The credentials file names it.
- **Python 3.11+ with `cryptography`**, and `CrossMess/src` on `PYTHONPATH`. The client only needs that
  one package; NATS isn't involved on the sending side.

## Send

From a shell:

```bash
PYTHONPATH=~/develai/ScratchPatch-CrossMess/CrossMess/src python3 -m crossmess send flows "Flow 'BofA to budget' started" \
    --creds ~/.config/crossmess/flowmaker.sender.json --ttl 86400
```

Text can come from stdin with `-` in place of the message. From Python:

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / "develai/ScratchPatch-CrossMess/CrossMess/src"))
from crossmess import client

creds = client.Credentials.load(Path.home() / ".config/crossmess/flowmaker.sender.json")
try:
    client.send(creds, "flows", "Flow 'BofA to budget' succeeded\n42 rows added\nhttps://docs.google.com/spreadsheets/d/...",
                ttl_s=86400)
except client.SendFailed as error:
    print(f"notification not sent: {error}", file=sys.stderr)  # error.status: HTTP status, or None if unreachable
```

- `ttl_s`: how long devices that are offline may still receive it. Up to 86400 (one day). Use the full day
  for anything a person should see.
- Text only (`text/plain`), up to 64 KB, but the phone shows about 1500 characters. Keep it short.
- Never put secrets in a message. Text that looks like a key or token is labelled `secret`, and devices
  hold it back.

## Failures

`client.send` raises `SendFailed`. Don't let a failed notification fail the work it reports on: log it and
carry on.

| status | meaning | do |
|---|---|---|
| None | gateway unreachable (imustai or the tailnet down) | retry later (for example 3 tries, 10 s / 60 s / 5 min apart), then give up |
| 502 | gateway up, broker unreachable | retry the same way |
| 429 | more than 30 messages a minute | wait a minute |
| 400 | channel not in your scope, or a malformed message | fix the call; retrying won't help |
| 401 | credentials revoked or wrong | ask for new credentials |
| 413 / 422 | too large / screening refused the content | change the content |

A retry after an error can occasionally deliver twice. That's harmless for notifications.

## Phone notifications (`flows` and other phone channels)

Some channels also go to the phone, as a plain notification in the ntfy app (server
`https://ntfy.tailc54221.ts.net`). For those channels the message's **layout** decides what the phone
shows:

```
Flow 'BofA to budget' failed          <- first line: the notification's title
Step 3 (budget import) timed out.     <- the rest: its text
https://docs.google.com/document/d/…  <- a link a tap opens
```

- A one-line message gets the channel name as its title.
- A tap opens the **first link** that is `https://` on an allowed host. For `flows` that's
  `docs.google.com` only (Sheets and Docs). Other links stay as plain text. If screening flags any link
  in the message (non-https, a hidden `user@host`, look-alike characters), the tap opens nothing.
- The phone always shows `from <sender> (<kind>)` under the text, so the receiver knows who sent it.

The phone trusts the gateway here instead of checking a signature itself (it only runs the ntfy app).
That's why the allowed hosts are fixed in the gateway's `phone.toml`, not chosen by the message.

## Flow Maker

Flow Maker has a sender named `flowmaker` (kind `script`, channel `flows`). Its credentials are on imustai
at `~/.config/crossmess/flowmaker.sender.json`. Suggested messages:

| when | title (first line) | rest |
|---|---|---|
| a flow starts | `Flow '<name>' started` | optional: what triggered it |
| it succeeds | `Flow '<name>' succeeded` | one-line summary, then the Google Sheet link with the results |
| it fails | `Flow '<name>' failed` | the failing step and a one-line reason, then the Google Doc link with the details |

Start notifications are optional. If flows run often, consider sending only success and failure.

To see what a device or the phone would do with a message without sending a notification, send it to a
channel you aren't allowed: the 400 confirms the credentials and the gateway are fine.
