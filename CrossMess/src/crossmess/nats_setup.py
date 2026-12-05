"""Phase B broker: NATS JetStream with one nkey per device.

Everything here is pure (files in, files out), so it can be tested without a server.

Layout in JetStream: one stream, CM, holding

    cm.fan.<channel>   fanout: every subscribed device gets it (one durable consumer per device)
    cm.q.<channel>     queue: one device claims it (one durable consumer per channel, shared)

Who may do what is decided by the server's own permissions, generated from devices.json:

- The gateway's nkey may publish to cm.> and use the JetStream API; it is the only publisher.
- A device's nkey may only pull from its own consumer (dev-<name>) and from the queue consumers of
  its channels (q-<channel>), and ack what it pulled. It cannot publish a message, create or delete
  consumers, read another device's consumer, or use another device's reply inbox.

So one leaked device key reads only that device's channels, and revoking it (remove-device) cuts
off only that device.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from crossmess.store import write_private

STREAM = "CM"
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
CHANNEL = re.compile(r"^[a-z0-9-]{1,48}$")


def fan_subject(channel: str) -> str:
    return f"cm.fan.{channel}"


def queue_subject(channel: str) -> str:
    return f"cm.q.{channel}"


def subject_for(channel: str, mode: str) -> str:
    return queue_subject(channel) if mode == "queue" else fan_subject(channel)


def channel_of(subject: str) -> str:
    """cm.fan.clip / cm.q.clip -> clip"""
    parts = subject.split(".")
    if len(parts) != 3 or parts[0] != "cm" or parts[1] not in ("fan", "q"):
        raise ValueError(f"not a CrossMess subject: {subject!r}")
    return parts[2]


def device_consumer(name: str) -> str:
    return f"dev-{name}"


def queue_consumer(channel: str) -> str:
    return f"q-{channel}"


def inbox_prefix(name: str) -> str:
    return f"_INBOX_{name}"


@dataclass(frozen=True)
class Device:
    name: str
    public_nkey: str
    channels: tuple[str, ...]


class Devices:
    """devices.json: each device's public nkey and channels. Seeds are never kept here."""

    def __init__(self, path: Path):
        self.path = path

    def records(self) -> dict[str, Device]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return {name: Device(name, r["public_nkey"], tuple(r["channels"])) for name, r in data.items()}

    def _save(self, devices: dict[str, Device]) -> None:
        data = {d.name: {"public_nkey": d.public_nkey, "channels": list(d.channels)}
                for d in sorted(devices.values(), key=lambda d: d.name)}
        write_private(self.path, json.dumps(data, indent=2) + "\n")

    def add(self, name: str, channels: list[str], public_nkey: str) -> Device:
        if not NAME.fullmatch(name):
            raise ValueError(f"device name must match {NAME.pattern}")
        channels = sorted(set(channels))
        if not channels or not all(CHANNEL.fullmatch(c) for c in channels):
            raise ValueError("channels must be one or more of lowercase letters, digits and dashes")
        if not public_nkey.startswith("U"):
            raise ValueError("a device key must be a user nkey (starts with U)")
        devices = self.records()
        if name in devices:
            raise ValueError(f"device {name!r} already exists")
        devices[name] = Device(name, public_nkey, tuple(channels))
        self._save(devices)
        return devices[name]

    def remove(self, name: str) -> bool:
        devices = self.records()
        if devices.pop(name, None) is None:
            return False
        self._save(devices)
        return True


def all_channels(devices: dict[str, Device]) -> list[str]:
    return sorted({c for d in devices.values() for c in d.channels})


def device_permissions(device: Device) -> dict:
    api = "$JS.API.CONSUMER"
    consumers = [device_consumer(device.name)] + [queue_consumer(c) for c in device.channels]
    publish = []
    for consumer in consumers:
        publish += [f"{api}.MSG.NEXT.{STREAM}.{consumer}", f"{api}.INFO.{STREAM}.{consumer}",
                    f"$JS.ACK.{STREAM}.{consumer}.>"]
    return {
        "publish": {"allow": publish},
        "subscribe": {"allow": [f"{inbox_prefix(device.name)}.>"]},
    }


GATEWAY_PERMISSIONS = {
    "publish": {"allow": ["cm.>", "$JS.API.>"]},
    "subscribe": {"allow": ["_INBOX.>"]},
}


def server_config(*, listen: str, store_dir: Path, gateway_nkey: str, devices: dict[str, Device],
                  max_payload: int = 128 * 1024) -> str:
    """nats-server.conf. NATS's config format accepts JSON values, so each value is written as JSON."""
    host, _, port = listen.rpartition(":")
    users = [{"nkey": gateway_nkey, "permissions": GATEWAY_PERMISSIONS}]
    users += [{"nkey": d.public_nkey, "permissions": device_permissions(d)}
              for d in sorted(devices.values(), key=lambda d: d.name)]
    lines = [
        "# Written by `python -m crossmess nats-setup` / add-device / remove-device. Edits are overwritten.",
        f"host: {json.dumps(host or '127.0.0.1')}",
        f"port: {int(port)}",
        f"max_payload: {int(max_payload)}",
        f"jetstream: {json.dumps({'store_dir': store_dir.as_posix(), 'max_file_store': 1 << 30, 'max_memory_store': 0})}",
        f"authorization: {json.dumps({'users': users}, indent=2)}",
        "",
    ]
    return "\n".join(lines)


def write_server_config(config_dir: Path, *, listen: str, gateway_nkey: str, store_dir: Path) -> Path:
    devices = Devices(config_dir / "devices.json").records()
    path = config_dir / "nats" / "nats-server.conf"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_private(path, server_config(listen=listen, store_dir=store_dir, gateway_nkey=gateway_nkey,
                                      devices=devices))
    return path


# --- Keys, settings and the server process ---------------------------------------------------------

def new_user_seed() -> tuple[str, str]:
    """A fresh user nkey: (seed, public key). Seeds start with SU, public keys with U."""
    import os

    import nkeys

    seed = nkeys.encode_seed(os.urandom(32), nkeys.PREFIX_BYTE_USER)
    return seed.decode(), nkeys.from_seed(bytearray(seed)).public_key.decode()


def public_of(seed: str) -> str:
    import nkeys

    return nkeys.from_seed(bytearray(seed.strip().encode())).public_key.decode()


def settings_path(config_dir: Path) -> Path:
    return config_dir / "nats" / "settings.json"


def setup(config_dir: Path, listen: str) -> Path:
    """Create the gateway's nkey if needed, record the settings, and write nats-server.conf."""
    seed_path = config_dir / "nats-gateway.nk"
    if not seed_path.exists():
        seed, _ = new_user_seed()
        write_private(seed_path, seed + "\n")
    store_dir = config_dir / "nats" / "jetstream"
    store_dir.mkdir(parents=True, exist_ok=True)
    settings = {"listen": listen, "gateway_nkey": public_of(seed_path.read_text(encoding="utf-8")),
                "store_dir": store_dir.as_posix()}
    write_private(settings_path(config_dir), json.dumps(settings, indent=2) + "\n")
    return rewrite(config_dir)


def rewrite(config_dir: Path) -> Path:
    """Regenerate nats-server.conf from settings.json and devices.json (after add/remove-device)."""
    try:
        settings = json.loads(settings_path(config_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{settings_path(config_dir)} not found; run nats-setup first") from None
    return write_server_config(config_dir, listen=settings["listen"], gateway_nkey=settings["gateway_nkey"],
                               store_dir=Path(settings["store_dir"]))


def run_server(exe: str, conf: Path, log_file: Path, *, poll_s: float = 2.0, stop=None) -> int:
    """Run nats-server and apply changes to its config file as they happen.

    A changed file is first checked with `nats-server -t`; a bad one is logged and ignored. A good
    one is reloaded in place (SIGHUP, clients stay connected) where signals exist, and on Windows,
    where they don't for a plain process, nats-server is restarted; clients reconnect by themselves
    and JetStream keeps everything on disk. Returns when nats-server exits on its own (the task or
    service manager starts it again) or `stop` is set.
    """
    import os
    import signal
    import subprocess
    import time

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as log:
        def note(text: str) -> None:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} crossmess nats-run: {text}\n")
            log.flush()

        def start():
            return subprocess.Popen([exe, "-c", str(conf)], stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=flags)

        process, mtime = start(), conf.stat().st_mtime
        try:
            while process.poll() is None:
                if stop is not None and stop.is_set():
                    break
                time.sleep(poll_s)
                current = conf.stat().st_mtime
                if current == mtime:
                    continue
                mtime = current
                check = subprocess.run([exe, "-t", "-c", str(conf)], capture_output=True, text=True,
                                       creationflags=flags)
                if check.returncode:
                    note(f"{conf} changed but does not check out; still running the old one: "
                         f"{(check.stdout + check.stderr).strip()}")
                    continue
                if hasattr(signal, "SIGHUP") and os.name != "nt":
                    process.send_signal(signal.SIGHUP)
                    note("config changed: reloaded")
                else:
                    process.terminate()
                    process.wait(timeout=30)
                    process = start()
                    note("config changed: restarted")
            return process.returncode or 0
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
