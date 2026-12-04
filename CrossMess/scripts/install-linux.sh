#!/usr/bin/env bash
# Install Courier's Phase A broker (ntfy) and gateway as systemd user services and publish both
# on your tailnet.
#
# Creates .venv with Courier's one dependency (cryptography); downloads ntfy into bin/, refusing
# it unless its SHA-256 matches the one pinned below; writes ~/.config/courier (gateway signing
# key, ntfy's server.yml with no anonymous access, a write-only gateway token and a read-only
# device token, all mode 600); installs and starts courier-ntfy and courier-gateway user services
# (restart on failure); and, if Tailscale is installed, runs `tailscale serve` for both ports.
# Rerunning it is safe: keys, tokens, senders and the audit log are kept.
#
# With --nats (Phase B) it also installs nats-server (pinned and hash-checked like ntfy) as
# courier-nats, with a key per device, serves its port on the tailnet (plain TCP inside
# Tailscale's encryption), and has the gateway publish to NATS and ntfy both, so devices can move
# to NATS one at a time. Once NATS is installed, reruns keep it.
#
#   scripts/install-linux.sh                 # gateway 8766, ntfy 2586
#   scripts/install-linux.sh 9766 9586
#   scripts/install-linux.sh --nats          # and NATS on 4222
set -euo pipefail

want_nats=0
ports=()
for arg in "$@"; do
    case "$arg" in
        --nats) want_nats=1 ;;
        *) ports+=("$arg") ;;
    esac
done
gateway_port="${ports[0]:-8766}"
ntfy_port="${ports[1]:-2586}"
nats_port="${ports[2]:-4222}"

# Pinned: v2.35.0 (2026-10-30) fixes anonymous writes to protected topics via the Matrix gateway.
ntfy_version="2.35.0"
# Pinned: nats-server v2.15.3, SHA-256 of the release tarballs from its SHA256SUMS.
nats_version="2.15.3"
case "$(uname -m)" in
    x86_64)
        arch=amd64; nats_arch=amd64
        ntfy_sha256=da694a751d8c1681a39bd45682631837508dfd5721ad6226768617fac181a9bc
        nats_sha256=32e18c1e78d7ef4f86e483070eef3abb2647c3d4d67e29668077c7ad81da0797 ;;
    aarch64|arm64)
        arch=arm64; nats_arch=arm64
        ntfy_sha256=c0dd07b61c42d28ce9b710750d9f6920041146f517f29da5ed4c00a1892062b3
        nats_sha256=4a2088b3ec7103bf79d6484f55e80ab5d10204811d9ae6f7a33e8544d98dd45d ;;
    armv7l)
        arch=armv7; nats_arch=arm7
        ntfy_sha256=c514a8f4a9f9c894829f2d82fa6001545a4fd318202f28b946278ce83bb09d76
        nats_sha256=a7619752fc73450e40ea4946c64f7a4d6cb8939dc5b3b55dd9c11c508b4c2851 ;;
    *) echo "No ntfy build pinned for $(uname -m)." >&2; exit 1 ;;
esac

project="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
src="$project/src"
data="$project/data"
bin="$project/bin"
config="$HOME/.config/courier"
units="$HOME/.config/systemd/user"
ntfy="$bin/ntfy"
nats="$bin/nats-server"
use_nats=$want_nats
[ -f "$config/nats/nats-server.conf" ] && use_nats=1

python="$(command -v python3 || true)"
[ -n "$python" ] || { echo "python3 not found." >&2; exit 1; }
"$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || { echo "$python is older than 3.11." >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemd not found." >&2; exit 1; }

# 1. venv
[ -x "$project/.venv/bin/python" ] || "$python" -m venv "$project/.venv" \
    || { echo "Creating .venv failed; on Debian/Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
venv_python="$project/.venv/bin/python"
"$venv_python" -m pip install --quiet --disable-pip-version-check "cryptography>=42"
[ "$use_nats" = 1 ] && "$venv_python" -m pip install --quiet --disable-pip-version-check "nats-py>=2.17" "nkeys>=0.2"

# 2. ntfy (and nats-server), verified against the pinned hashes
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
install_pinned() {  # name version url sha256 path-in-tarball target service
    local name="$1" version="$2" url="$3" sha256="$4" member="$5" target="$6" service="$7"
    if [ -x "$target" ] && [ "$(cat "$bin/$name.version" 2>/dev/null)" = "$version" ]; then
        return 0
    fi
    echo "Downloading $url"
    "$python" -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$url" "$tmp/$name.tar.gz"
    local hash
    hash="$(sha256sum "$tmp/$name.tar.gz" | cut -d' ' -f1)"
    if [ "$hash" != "$sha256" ]; then
        echo "$name download has SHA-256 $hash, expected $sha256. Not installing it." >&2
        exit 1
    fi
    tar -xzf "$tmp/$name.tar.gz" -C "$tmp" "$member"
    systemctl --user stop "$service" 2>/dev/null || true
    mkdir -p "$bin"
    install -m 755 "$tmp/$member" "$target"
    echo "$version" > "$bin/$name.version"
}
ntfy_name="ntfy_${ntfy_version}_linux_${arch}"
install_pinned ntfy "$ntfy_version" \
    "https://github.com/binwiederhier/ntfy/releases/download/v${ntfy_version}/${ntfy_name}.tar.gz" \
    "$ntfy_sha256" "$ntfy_name/ntfy" "$ntfy" courier-ntfy.service
if [ "$use_nats" = 1 ]; then
    nats_name="nats-server-v${nats_version}-linux-${nats_arch}"
    install_pinned nats-server "$nats_version" \
        "https://github.com/nats-io/nats-server/releases/download/v${nats_version}/${nats_name}.tar.gz" \
        "$nats_sha256" "$nats_name/nats-server" "$nats" courier-nats.service
fi

# 3. Keys, tokens and the brokers' config, readable only by you
mkdir -p "$config" "$data" "$units"
chmod 700 "$config"
gateway_key="$(cd "$src" && "$venv_python" -m crossmess gateway-key)"
(cd "$src" && "$venv_python" -m crossmess ntfy-setup --ntfy-exe "$ntfy" --listen "127.0.0.1:$ntfy_port" >/dev/null)
[ "$use_nats" = 1 ] && (cd "$src" && "$venv_python" -m crossmess nats-setup --listen "127.0.0.1:$nats_port" >/dev/null)

# 4. systemd user services
cat > "$units/courier-ntfy.service" <<EOF
[Unit]
Description=Courier broker (ntfy, private: tokens only)
After=network-online.target

[Service]
ExecStart=$ntfy serve --config $config/ntfy/server.yml
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
gateway_after="courier-ntfy.service"
gateway_args="--ntfy http://127.0.0.1:$ntfy_port --ntfy-token-file $config/ntfy-gateway.token"
gateway_what="ntfy"
services="courier-ntfy.service courier-gateway.service"
if [ "$use_nats" = 1 ]; then
    cat > "$units/courier-nats.service" <<EOF
[Unit]
Description=Courier Phase B broker (NATS JetStream, a key per device)
After=network-online.target

[Service]
WorkingDirectory=$src
ExecStart=$venv_python -m crossmess nats-run --nats-exe $nats --log-file $data/nats.log
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
    gateway_after="courier-ntfy.service courier-nats.service"
    gateway_args="$gateway_args --nats nats://127.0.0.1:$nats_port --also-ntfy"
    gateway_what="NATS and ntfy"
    services="courier-ntfy.service courier-nats.service courier-gateway.service"
fi
cat > "$units/courier-gateway.service" <<EOF
[Unit]
Description=Courier gateway: screens, signs and publishes messages to $gateway_what
After=$gateway_after
Wants=$gateway_after

[Service]
WorkingDirectory=$src
ExecStart=$venv_python -m crossmess serve --port $gateway_port $gateway_args --data $data --log-file $data/gateway.log
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
# shellcheck disable=SC2086
systemctl --user enable $services >/dev/null
# shellcheck disable=SC2086
systemctl --user restart $services

# Without lingering, user services stop when you log out and don't start at boot.
loginctl enable-linger "$USER" 2>/dev/null \
    || echo "Note: run 'sudo loginctl enable-linger $USER' so Courier starts at boot and survives logout."

wait_healthy() {  # url, json field
    for _ in $(seq 15); do
        sleep 1
        if "$python" -c "import json,sys,urllib.request; sys.exit(not json.load(urllib.request.urlopen(sys.argv[1], timeout=2)).get(sys.argv[2]))" "$1" "$2" 2>/dev/null; then
            return 0
        fi
    done
    return 1
}
wait_port() {
    for _ in $(seq 15); do
        sleep 1
        "$python" -c "import socket,sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2).close()" "$1" 2>/dev/null && return 0
    done
    return 1
}
wait_healthy "http://127.0.0.1:$ntfy_port/v1/health" healthy \
    || { echo "ntfy didn't come up on port $ntfy_port. See: journalctl --user -u courier-ntfy" >&2; exit 1; }
if [ "$use_nats" = 1 ]; then
    wait_port "$nats_port" \
        || { echo "nats-server didn't come up on port $nats_port. See: journalctl --user -u courier-nats, $data/nats.log" >&2; exit 1; }
fi
wait_healthy "http://127.0.0.1:$gateway_port/health" ok \
    || { echo "The gateway didn't come up on port $gateway_port. See: journalctl --user -u courier-gateway, $data/gateway.log" >&2; exit 1; }
echo "ntfy is up on http://127.0.0.1:$ntfy_port and the gateway on http://127.0.0.1:$gateway_port."
[ "$use_nats" = 1 ] && echo "NATS is up on nats://127.0.0.1:$nats_port."

# 5. Tailscale (NATS speaks its own protocol, so it gets a TCP forward; WireGuard encrypts it)
host="<this machine>.<tailnet>.ts.net"
if ! command -v tailscale >/dev/null; then
    echo "Tailscale isn't installed. Once it is:"
    echo "  tailscale serve --bg --https=$gateway_port http://127.0.0.1:$gateway_port"
    echo "  tailscale serve --bg --https=$ntfy_port http://127.0.0.1:$ntfy_port"
    [ "$use_nats" = 1 ] && echo "  tailscale serve --bg --tcp=$nats_port tcp://127.0.0.1:$nats_port"
elif tailscale serve --bg --https="$gateway_port" "http://127.0.0.1:$gateway_port" \
    && tailscale serve --bg --https="$ntfy_port" "http://127.0.0.1:$ntfy_port" \
    && { [ "$use_nats" = 0 ] || tailscale serve --bg --tcp="$nats_port" "tcp://127.0.0.1:$nats_port"; }; then
    host="$(tailscale status --json | "$python" -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
else
    echo "tailscale serve failed (above). If it's a permission error: sudo tailscale set --operator=$USER, then rerun."
fi
base="https://$host"

cat <<EOF

Gateway URL:   $base:$gateway_port
ntfy URL:      $base:$ntfy_port   (devices subscribe here)
Gateway key:   $gateway_key   (devices verify envelopes with this)
Device token:  $config/ntfy-device.token   (read-only; copy it to each device agent)
EOF
if [ "$use_nats" = 1 ]; then
    cat <<EOF
NATS URL:      nats://$host:$nats_port   (devices moved to NATS subscribe here, each with its own key)

Add a device:  cd $src && ../.venv/bin/python -m crossmess add-device NAME --channels clip,agent-inbox
EOF
fi
cat <<EOF

Add a sender:  cd $src && ../.venv/bin/python -m crossmess add-sender NAME --kind script --channels clip --gateway $base:$gateway_port
Logs:          journalctl --user -u courier-ntfy -u courier-gateway, $data/gateway.log, $data/audit.jsonl
Remove:        scripts/uninstall-linux.sh
EOF
