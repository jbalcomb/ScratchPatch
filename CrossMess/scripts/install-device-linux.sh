#!/usr/bin/env bash
# Install the Courier device agent as a systemd user service tied to your graphical session
# (the clipboard and notifications need it).
#
# Creates .venv, writes ~/.config/courier/device.toml if there is none, and installs and starts
# courier-device.service. Needs wl-copy (Wayland) or xclip (X11) for the clipboard and notify-send
# for notifications. Copy ntfy-device.token from the gateway machine's ~/.config/courier first.
# Rerunning it is safe; an existing device.toml is kept.
#
#   scripts/install-device-linux.sh https://box.tailnet.ts.net:2586 <gateway key>
#   scripts/install-device-linux.sh --nats nats://box.tailnet.ts.net:4222 NAME [gateway key]
#
# With --nats the agent uses NATS (Phase B) with its own key: run add-device NAME on the gateway
# machine and copy NAME.device.nk here first. An existing device.toml is switched in place
# (device-broker), keeping its policy; `python -m crossmess device-broker ntfy` switches back.
set -euo pipefail

nats="" name=""
if [ "${1:-}" = "--nats" ]; then
    nats="${2:-}" name="${3:-}"
    [ -n "$nats" ] && [ -n "$name" ] \
        || { echo "Usage: $0 --nats nats://<broker>.<tailnet>.ts.net:4222 NAME [gateway key]" >&2; exit 1; }
    shift 3
    ntfy=""
    gateway_key="${1:-}"
else
    ntfy="${1:-}"
    gateway_key="${2:-}"
fi
project="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
src="$project/src"
data="$project/data"
config="$HOME/.config/courier"
unit="$HOME/.config/systemd/user/courier-device.service"

python="$(command -v python3 || true)"
[ -n "$python" ] || { echo "python3 not found." >&2; exit 1; }
"$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || { echo "$python is older than 3.11." >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemd not found." >&2; exit 1; }
command -v wl-copy >/dev/null || command -v xclip >/dev/null \
    || echo "Note: install wl-clipboard (Wayland) or xclip (X11), or clipboard actions will fail."
command -v notify-send >/dev/null || echo "Note: install libnotify (notify-send), or notifications will fail."

[ -x "$project/.venv/bin/python" ] || "$python" -m venv "$project/.venv" \
    || { echo "Creating .venv failed; on Debian/Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
venv_python="$project/.venv/bin/python"
"$venv_python" -m pip install --quiet --disable-pip-version-check "cryptography>=42"
uses_nats=0
{ [ -n "$nats" ] || grep -Eq '^[[:space:]]*\[nats\]' "$HOME/.config/courier/device.toml" 2>/dev/null; } && uses_nats=1
[ "$uses_nats" = 1 ] && "$venv_python" -m pip install --quiet --disable-pip-version-check "nats-py>=2.17" "nkeys>=0.2"

mkdir -p "$config" "$data" "$(dirname "$unit")"
chmod 700 "$config"
if [ -n "$nats" ]; then
    [ -f "$config/$name.device.nk" ] || { echo "No device key at $config/$name.device.nk. On the gateway" \
        "machine run add-device $name --channels ... and copy the key here." >&2; exit 1; }
elif [ "$uses_nats" = 0 ] && [ ! -f "$config/ntfy-device.token" ]; then
    echo "No device token at $config/ntfy-device.token. Copy it from the gateway machine." >&2; exit 1
fi

if [ -f "$config/device.toml" ] && [ -n "$nats" ]; then
    (cd "$src" && "$venv_python" -m crossmess device-broker nats --url "$nats" --name "$name" >/dev/null)
    echo "Switched $config/device.toml to NATS ($nats); the previous version is device.toml.bak."
elif [ ! -f "$config/device.toml" ]; then
    if [ -n "$nats" ]; then
        args=(device-init --nats "$nats" --name "$name")
    else
        [ -n "$ntfy" ] || { echo "Usage: $0 https://<broker>.<tailnet>.ts.net:2586 [gateway key]" >&2; exit 1; }
        args=(device-init --ntfy "$ntfy")
    fi
    [ -n "$gateway_key" ] && args+=(--gateway-key "$gateway_key")
    (cd "$src" && "$venv_python" -m crossmess "${args[@]}" >/dev/null)
    echo "Wrote $config/device.toml."
else
    echo "Kept $config/device.toml."
fi

cat > "$unit" <<EOF
[Unit]
Description=Courier device agent: acts on messages per $config/device.toml
PartOf=graphical-session.target
After=graphical-session.target

[Service]
WorkingDirectory=$src
ExecStart=$venv_python -m crossmess device --data $data
Restart=always
RestartSec=10

[Install]
WantedBy=graphical-session.target
EOF
systemctl --user daemon-reload
systemctl --user enable courier-device.service >/dev/null
systemctl --user restart courier-device.service

cat <<EOF
Courier Device is installed (systemd user service courier-device, started with your desktop session).

Policy:  $config/device.toml   (systemctl --user restart courier-device after editing it)
Inbox:   cd $src && ../.venv/bin/python -m crossmess inbox
Logs:    journalctl --user -u courier-device, $data/device.jsonl
Remove:  scripts/uninstall-device-linux.sh
EOF
