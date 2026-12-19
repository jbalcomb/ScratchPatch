"""`python -m crossmess <command>`.

  serve           start the gateway (default 127.0.0.1:8766; put `tailscale serve` in front of it);
                  with <config>/phone.toml it also posts readable copies of chosen channels to a phone's ntfy
  gateway-key     print the gateway's public key, creating the key first if needed
  ntfy-setup      write ntfy's server.yml and the gateway (write) and device (read) tokens
  nats-setup      Phase B: the gateway's NATS key and nats-server.conf (JetStream, per-device permissions)
  nats-run        run nats-server with that config and apply changes to it (add/remove-device)
  add-device      create a device's NATS key (shown once) limited to its channels
  remove-device   revoke a device's NATS key
  devices         list NATS devices and their channels
  ntfy-run        run ntfy with that config, without a console window, appending to a log
  add-sender      create a sender and write its credentials file (shown once, not kept here)
  remove-sender   revoke a sender
  senders         list senders, their kind and channels
  send            send a message with a credentials file: send CHANNEL TEXT (or - for stdin)
  mcp             run an MCP server (stdio) that lets an AI agent send with a credentials file
  device-init     write <config>/device.toml for this device's agent
  device          run the device agent (subscribe, verify, re-screen, act per device.toml)
  inbox           show the latest inbox entries
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import re
import subprocess
import sys
from pathlib import Path

from crossmess import client
from crossmess import mcp as mcp_server
from crossmess.desktop import Clipboard, Notifier
from crossmess.device import ConfigError, DeviceAgent, DeviceConfig, subscribe
from crossmess.gateway import ORIGIN_KINDS
from crossmess.ntfy import all_of, publisher
from crossmess.ntfy_setup import ntfy_hasher, write_config
from crossmess.phone import PhoneConfig, PhoneConfigError, phone_publisher
from crossmess.screen import Ruleset
from crossmess.server import RateLimit, Service, make_server
from crossmess.store import CONFIG_DIR, Senders, load_gateway_key, public_key_text, write_private

PROJECT = Path(__file__).resolve().parents[2]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="crossmess")
    parser.add_argument("--config", type=Path, default=CONFIG_DIR, help="key and senders folder (default %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="start the gateway")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--ntfy", default="http://127.0.0.1:2586", help="ntfy base URL (default %(default)s)")
    serve.add_argument("--ntfy-token-file", type=Path, help="file holding an ntfy access token, if ntfy needs one")
    serve.add_argument("--data", type=Path, default=PROJECT / "data", help="audit log folder")
    serve.add_argument("--nats", help="publish to this NATS server instead of ntfy (Phase B), e.g. nats://127.0.0.1:4222")
    serve.add_argument("--also-ntfy", action="store_true",
                       help="with --nats: publish to ntfy as well, while devices move over (envelopes stay within 4096)")
    serve.add_argument("--max-envelope", type=int,
                       help="largest envelope to publish (default 4096 for ntfy's limit, 98304 for NATS)")
    serve.add_argument("--rate", type=int, default=30, help="messages per sender per minute (default 30)")
    serve.add_argument("--log-file", help="append the log here instead of printing it")

    sub.add_parser("gateway-key", help="print the gateway's public key")

    setup = sub.add_parser("ntfy-setup", help="write ntfy's server.yml and the gateway and device tokens")
    setup.add_argument("--ntfy-exe", required=True, help="the ntfy binary, used to bcrypt the users' passwords")
    setup.add_argument("--listen", default="127.0.0.1:2586")

    run = sub.add_parser("ntfy-run", help="run ntfy with <config>/ntfy/server.yml, no console window, output to a log")
    run.add_argument("--ntfy-exe", required=True)
    run.add_argument("--log-file", type=Path, required=True)

    nsetup = sub.add_parser("nats-setup", help="write nats-server.conf and the gateway's NATS key")
    nsetup.add_argument("--listen", default="127.0.0.1:4222")

    nrun = sub.add_parser("nats-run", help="run nats-server with <config>/nats/nats-server.conf")
    nrun.add_argument("--nats-exe", required=True)
    nrun.add_argument("--log-file", type=Path, required=True)

    adev = sub.add_parser("add-device", help="create a device's NATS key")
    adev.add_argument("name")
    adev.add_argument("--channels", required=True, help="comma-separated channels it may receive")
    adev.add_argument("--out", type=Path, help="seed file (default <config>/<name>.device.nk)")

    rdev = sub.add_parser("remove-device", help="revoke a device's NATS key")
    rdev.add_argument("name")

    sub.add_parser("devices", help="list NATS devices")

    add = sub.add_parser("add-sender", help="create a sender")
    add.add_argument("name")
    add.add_argument("--kind", required=True, choices=sorted(ORIGIN_KINDS))
    add.add_argument("--channels", required=True, help="comma-separated channels it may post to")
    add.add_argument("--gateway", default="", help="gateway URL to record in the credentials file")
    add.add_argument("--out", type=Path, help="credentials file (default <config>/<name>.sender.json)")
    add.add_argument("--paste-string", action="store_true",
                     help="also print the credentials as one line to paste into TaskDeck's Send to Devices")

    remove = sub.add_parser("remove-sender", help="revoke a sender")
    remove.add_argument("name")

    sub.add_parser("senders", help="list senders")

    init = sub.add_parser("device-init", help="write <config>/device.toml for this device's agent")
    broker = init.add_mutually_exclusive_group(required=True)
    broker.add_argument("--ntfy", help="ntfy URL, e.g. https://<machine>.<tailnet>.ts.net:2586")
    broker.add_argument("--nats", help="NATS URL (Phase B), e.g. nats://<machine>.<tailnet>.ts.net:4222")
    init.add_argument("--name", help="with --nats: this device's name from add-device")
    init.add_argument("--gateway-key", help="the gateway's public key (default: this machine's gateway)")
    init.add_argument("--token-file", default="ntfy-device.token", help="device token, relative to the config folder")
    init.add_argument("--force", action="store_true", help="replace an existing device.toml")

    switch = sub.add_parser("device-broker", help="move this device's agent to NATS or back to ntfy, keeping its policy")
    switch.add_argument("broker", choices=["nats", "ntfy"])
    switch.add_argument("--url", help="nats: the NATS URL, e.g. nats://<machine>.<tailnet>.ts.net:4222")
    switch.add_argument("--name", help="nats: this device's name from add-device")

    device = sub.add_parser("device", help="run the device agent")
    device.add_argument("--data", type=Path, default=PROJECT / "data", help="inbox and device log folder")
    device.add_argument("--log-file", help="append the log here instead of printing it")

    inbox = sub.add_parser("inbox", help="show the latest inbox entries")
    inbox.add_argument("-n", type=int, default=10)
    inbox.add_argument("--data", type=Path, default=PROJECT / "data")

    send = sub.add_parser("send", help="send a message")
    send.add_argument("channel")
    send.add_argument("text", help="the message, or - to read stdin")
    send.add_argument("--creds", type=Path, required=True, help="a credentials file from add-sender")
    send.add_argument("--gateway", help="gateway URL (default: the one in the credentials file)")
    send.add_argument("--mode", default="fanout", choices=["fanout", "queue"])
    send.add_argument("--ttl", type=int, default=600, help="seconds until it expires (default 600)")
    send.add_argument("--content-type", default="text/plain")

    mcp = sub.add_parser("mcp", help="run the MCP server for AI agents (stdio)")
    mcp.add_argument("--creds", type=Path, required=True, help="a credentials file from add-sender (--kind agent)")
    mcp.add_argument("--gateway", help="gateway URL (default: the one in the credentials file)")
    mcp.add_argument("--channels", help="comma-separated channels to offer (default: the credentials file's)")

    args = parser.parse_args(argv)
    senders = Senders(args.config / "senders.json")

    if args.command == "gateway-key":
        print(public_key_text(load_gateway_key(args.config / "gateway.key")))
        return 0

    if args.command == "ntfy-setup":
        path = write_config(args.config, ntfy_hasher(args.ntfy_exe), args.listen)
        print(path)
        return 0

    if args.command == "ntfy-run":
        # Under pythonw on Windows this keeps ntfy's console from popping up at logon. It exits
        # when ntfy does, so the scheduled task's watchdog (or systemd) brings both back.
        args.log_file.parent.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with args.log_file.open("a", encoding="utf-8") as log:
            command = [args.ntfy_exe, "serve", "--config", str(args.config / "ntfy" / "server.yml")]
            return subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, creationflags=flags).returncode

    if args.command in ("nats-setup", "nats-run", "add-device", "remove-device", "devices"):
        return nats_command(args)

    if args.command == "device-broker":
        return device_broker(args)

    if args.command == "add-sender":
        channels = [c.strip() for c in args.channels.split(",") if c.strip()]
        try:
            creds = senders.add(args.name, args.kind, channels)
        except ValueError as error:
            print(f"crossmess: {error}", file=sys.stderr)
            return 2
        creds["gateway"] = args.gateway
        creds["channels"] = sorted(set(channels))
        out = args.out or args.config / f"{args.name}.sender.json"
        write_private(out, json.dumps(creds, indent=2) + "\n")
        print(f"sender {args.name!r} ({args.kind}) may post to: {', '.join(sorted(set(channels)))}")
        print(f"credentials: {out}  (give this file to the sender; the gateway keeps only its public half)")
        if args.paste_string:
            line = base64.urlsafe_b64encode(json.dumps(creds, separators=(",", ":")).encode()).decode().rstrip("=")
            print("paste into TaskDeck (Send to Devices > settings > Sender credentials); it is a secret:")
            print(f"courier-sender:{line}")
        return 0

    if args.command == "remove-sender":
        if not senders.remove(args.name):
            print(f"crossmess: no sender named {args.name!r}", file=sys.stderr)
            return 1
        print(f"removed {args.name!r}; its secret stops working at once")
        return 0

    if args.command == "senders":
        for name, r in sorted(senders.records().items()):
            print(f"{name:24} {r['kind']:7} {', '.join(r['channels'])}")
        return 0

    if args.command == "send":
        return send_message(args)

    if args.command == "mcp":
        return run_mcp(args)

    if args.command == "device-init":
        return device_init(args)

    if args.command == "inbox":
        path = args.data / "inbox.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()[-args.n:] if path.is_file() else []
        for line in lines:
            e = json.loads(line)
            body = e["body"] if e["body"] is not None else "(not stored: it looks like a secret)"
            print(f"{e['at']}  {e['channel']}  {e['sender']}  {','.join(e['labels'])}\n    {body}")
        return 0

    if args.command == "device":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                            filename=args.log_file, encoding="utf-8")
        try:
            config = DeviceConfig.load(args.config / "device.toml")
        except ConfigError as error:
            logging.error("%s", error)
            return 2
        agent = DeviceAgent(config, Ruleset.load(), args.data, Clipboard(), Notifier())
        broker = config.nats.url if config.nats else config.ntfy
        logging.info("crossmess device agent: %s -> %s", ", ".join(sorted(config.subscriptions)), broker)
        try:
            if config.nats:
                run_nats_device(config, agent)
            else:
                subscribe(config, agent, args.data / "device-state.json")
        except KeyboardInterrupt:
            pass
        return 0

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        filename=args.log_file, encoding="utf-8")
    rules = Ruleset.load()
    if args.nats:
        from crossmess.nats_bus import NatsPublisher

        publish = NatsPublisher(args.nats, args.config / "nats-gateway.nk", args.config / "devices.json",
                                max_age_s=int(rules.limits["max_lifetime_s"])).start()
        broker, max_envelope = args.nats, args.max_envelope or 98304
        if args.also_ntfy:
            token = args.ntfy_token_file.read_text(encoding="utf-8").strip() if args.ntfy_token_file else None
            nats_publish = publish
            publish = all_of(nats_publish, publisher(args.ntfy, token))
            publish.close = nats_publish.close
            broker, max_envelope = f"{args.nats} and {args.ntfy}", args.max_envelope or 4096
    else:
        token = args.ntfy_token_file.read_text(encoding="utf-8").strip() if args.ntfy_token_file else None
        publish, broker, max_envelope = publisher(args.ntfy, token), args.ntfy, args.max_envelope or 4096
    phone_path = args.config / "phone.toml"
    if phone_path.is_file():
        try:
            phone = PhoneConfig.load(phone_path)
        except PhoneConfigError as error:
            logging.error("%s", error)
            return 2
        close = getattr(publish, "close", None)
        publish = all_of(publish, phone_publisher(phone))
        if close:
            publish.close = close
        broker += f"; phone copies of {', '.join(sorted(phone.routes))} -> {phone.ntfy}"
    service = Service(
        rules, load_gateway_key(args.config / "gateway.key"), senders, publish,
        args.data, rate=RateLimit(args.rate, 60), max_envelope=max_envelope,
    )
    server = make_server(service, args.host, args.port)
    info = service.describe()
    logging.info("crossmess gateway on http://%s:%d -> %s; key %s; ruleset %s",
                 args.host, args.port, broker, info["public_key"], info["ruleset"])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if args.nats:
            publish.close()
    return 0


def nats_command(args) -> int:
    from crossmess import nats_setup

    devices = nats_setup.Devices(args.config / "devices.json")
    try:
        if args.command == "nats-setup":
            print(nats_setup.setup(args.config, args.listen))
            return 0
        if args.command == "nats-run":
            conf = args.config / "nats" / "nats-server.conf"
            return nats_setup.run_server(args.nats_exe, conf, args.log_file)
        if args.command == "devices":
            for name, d in sorted(devices.records().items()):
                print(f"{name:24} {', '.join(d.channels)}")
            return 0
        if args.command == "add-device":
            seed, public = nats_setup.new_user_seed()
            channels = [c.strip() for c in args.channels.split(",") if c.strip()]
            device = devices.add(args.name, channels, public)
            out = args.out or args.config / f"{args.name}.device.nk"
            write_private(out, seed + "\n")
            nats_setup.rewrite(args.config)
            print(f"device {device.name!r} may receive: {', '.join(device.channels)}")
            print(f"key: {out}  (copy it to that device's config folder; only its public half is kept here)")
            print("nats-run applies the change within seconds; the gateway creates its consumer on the next message.")
            return 0
        if args.command == "remove-device":
            if not devices.remove(args.name):
                print(f"crossmess: no device named {args.name!r}", file=sys.stderr)
                return 1
            nats_setup.rewrite(args.config)
            print(f"removed {args.name!r}; its key stops working when nats-run applies the change")
            return 0
    except ValueError as error:
        print(f"crossmess: {error}", file=sys.stderr)
        return 2
    raise AssertionError(args.command)


def run_nats_device(config: DeviceConfig, agent: DeviceAgent) -> None:
    import asyncio

    from crossmess.nats_bus import run_device

    async def main() -> None:
        stop = asyncio.Event()
        await run_device(config.nats.url, config.nats.name, config.nats.seed, sorted(config.subscriptions),
                         agent.handle, stop)

    asyncio.run(main())


DEVICE_TOML = """\
# Courier device agent. Each subscription sets the most this device will do with a channel's
# messages; nothing in a message can raise it. Restart the agent to apply changes.
ntfy = {ntfy}
token_file = {token_file}
gateway_keys = [{gateway_key}]
accept_rulesets = []  # pin screening ruleset hashes; empty accepts any

[[subscriptions]]
channel = "clip"
action = "clipboard"       # inbox | notify | clipboard | open-url
clear_after = 90           # seconds until the clipboard is cleared, if it still holds this; 0 keeps it
allow_multiline = false    # pasting a line break into a terminal runs the line
allow_shell_chars = true   # ; | & $ ` < > on a single line: nothing runs until you press Enter
toppings = [
  {{ filter = "drop-labels", labels = ["secret", "ai_injection", "ai_suspicious"] }},
]

[[subscriptions]]
channel = "agent-inbox"
action = "notify"
"""


def device_init(args) -> int:
    path = args.config / "device.toml"
    if path.exists() and not args.force:
        print(f"crossmess: {path} exists; pass --force to replace it", file=sys.stderr)
        return 1
    key = args.gateway_key
    if not key:
        try:
            key = public_key_text(load_gateway_key(args.config / "gateway.key", create=False))
        except FileNotFoundError:
            print("crossmess: no gateway on this machine; pass --gateway-key", file=sys.stderr)
            return 2
    if args.nats:
        if not args.name:
            print("crossmess: --nats needs --name (the name given to add-device)", file=sys.stderr)
            return 2
        secret = f"{args.name}.device.nk"
        text = DEVICE_TOML.format(ntfy='""', token_file='""', gateway_key=json.dumps(key))
        text = text.replace('ntfy = ""\ntoken_file = ""\n', "")
        nats_table = ("[nats]  # Phase B broker; remove this table (and add ntfy, token_file) to go back to ntfy\n"
                      f"url = {json.dumps(args.nats)}\nname = {json.dumps(args.name)}\n"
                      f"seed_file = {json.dumps(secret)}  # from add-device, in this folder\n\n")
        text = text.replace("[[subscriptions]]", nats_table + "[[subscriptions]]", 1)
    else:
        secret = args.token_file
        text = DEVICE_TOML.format(ntfy=json.dumps(args.ntfy.rstrip("/")), token_file=json.dumps(args.token_file),
                                  gateway_key=json.dumps(key))
    if not (args.config / secret).is_file():
        print(f"crossmess: warning: {args.config / secret} doesn't exist yet; copy it there from the gateway machine",
              file=sys.stderr)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    print(path)
    return 0


TABLE_HEADER = re.compile(r"^\s*\[\[?\s*[A-Za-z0-9_.-]+\s*\]\]?\s*(#.*)?$")


def without_nats_table(text: str) -> str:
    """device.toml with its [nats] table (header up to the next table) taken out."""
    lines, out, skipping = text.splitlines(keepends=True), [], False
    for line in lines:
        if TABLE_HEADER.match(line):
            skipping = line.split("#", 1)[0].strip() == "[nats]"
        if not skipping:
            out.append(line)
    return "".join(out)


def device_broker(args) -> int:
    """Add or remove device.toml's [nats] table. Everything else in the file (the policy) stays."""
    path = args.config / "device.toml"
    try:
        before = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"crossmess: no {path}; create it with device-init", file=sys.stderr)
        return 1
    text = without_nats_table(before)
    if args.broker == "nats":
        if not args.url or not args.name:
            print("crossmess: device-broker nats needs --url and --name", file=sys.stderr)
            return 2
        seed = f"{args.name}.device.nk"
        if not (args.config / seed).is_file():
            print(f"crossmess: {args.config / seed} not found; run add-device {args.name} on the gateway machine "
                  "and copy the key here", file=sys.stderr)
            return 1
        table = ("[nats]  # Phase B broker; `crossmess device-broker ntfy` takes this table out again\n"
                 f"url = {json.dumps(args.url)}\nname = {json.dumps(args.name)}\nseed_file = {json.dumps(seed)}\n\n")
        lines = text.splitlines(keepends=True)
        at = next((i for i, line in enumerate(lines) if TABLE_HEADER.match(line)), len(lines))
        if at == len(lines) and lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        text = "".join(lines[:at] + [table] + lines[at:])
    path.with_name("device.toml.bak").write_text(before, encoding="utf-8", newline="\n")
    path.write_text(text, encoding="utf-8", newline="\n")
    try:
        config = DeviceConfig.load(path)
    except (ConfigError, OSError, KeyError, ValueError) as error:
        path.write_text(before, encoding="utf-8", newline="\n")
        print(f"crossmess: the result didn't load ({error}); {path} is unchanged", file=sys.stderr)
        return 1
    broker = config.nats.url if config.nats else config.ntfy
    print(f"{path}: now uses {broker} (previous version in device.toml.bak). Restart the device agent.")
    return 0


def send_message(args) -> int:
    try:
        creds = client.Credentials.load(args.creds, args.gateway)
    except (OSError, ValueError, KeyError) as error:
        print(f"crossmess: {error}", file=sys.stderr)
        return 2
    text = sys.stdin.read() if args.text == "-" else args.text
    try:
        reply = client.send(creds, args.channel, text, content_type=args.content_type, mode=args.mode,
                            ttl_s=args.ttl)
    except client.SendFailed as failure:
        print(f"crossmess: {failure}", file=sys.stderr)
        return 1
    print(json.dumps(reply))
    return 0


def run_mcp(args) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="courier-mcp %(levelname)s %(message)s")
    try:
        creds = client.Credentials.load(args.creds, args.gateway)
    except (OSError, ValueError, KeyError) as error:
        print(f"crossmess: {error}", file=sys.stderr)
        return 2
    channels = [c.strip() for c in args.channels.split(",") if c.strip()] if args.channels else creds.channels
    # JSON-RPC lines are UTF-8 and end in LF on every platform.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    mcp_server.serve(mcp_server.Server(creds, channels))
    return 0

if __name__ == "__main__":
    sys.exit(main())
