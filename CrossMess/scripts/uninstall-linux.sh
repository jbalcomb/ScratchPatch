#!/usr/bin/env bash
# Stop and remove the Courier services (gateway, ntfy and, if installed, NATS) and their
# `tailscale serve` entries. Keys, tokens, senders, devices, bin/ and data/ (logs, audit log,
# message caches) are kept.
set -euo pipefail
gateway_port="${1:-8766}"
ntfy_port="${2:-2586}"
nats_port="${3:-4222}"
units="$HOME/.config/systemd/user"

for service in courier-gateway courier-nats courier-ntfy; do
    if [ -f "$units/$service.service" ]; then
        systemctl --user disable --now "$service.service" || true
        rm -f "$units/$service.service"
        echo "Removed the $service service."
    elif [ "$service" != courier-nats ]; then
        echo "No $service service installed."
    fi
done
systemctl --user daemon-reload
if command -v tailscale >/dev/null; then
    for port in "$gateway_port" "$ntfy_port"; do
        tailscale serve --https="$port" off 2>/dev/null && echo "Removed the tailscale serve entry for port $port."
    done
    tailscale serve --tcp="$nats_port" off 2>/dev/null && echo "Removed the tailscale serve entry for port $nats_port."
fi
echo "Kept: ~/.config/courier (keys, tokens, senders, devices), bin/ and data/."
