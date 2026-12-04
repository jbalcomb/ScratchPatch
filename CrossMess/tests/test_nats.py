import asyncio
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from crossmess.__main__ import main
from crossmess.device import DeviceConfig
from crossmess.envelope import make_submission
from crossmess.gateway import Token, admit
from crossmess.nats_bus import disposition
from crossmess.nats_setup import (
    Devices,
    channel_of,
    device_permissions,
    public_of,
    server_config,
    subject_for,
)
from crossmess.screen import Ruleset
from crossmess.store import load_gateway_key, public_key_text

RULES = Ruleset.load()
PROJECT = Path(__file__).resolve().parents[1]


def find_nats_server() -> str | None:
    """CROSSMESS_NATS_SERVER, else bin/nats-server(.exe) from the install script, else PATH."""
    for candidate in (os.environ.get("CROSSMESS_NATS_SERVER"), PROJECT / "bin" / "nats-server.exe",
                      PROJECT / "bin" / "nats-server", shutil.which("nats-server")):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


NATS_SERVER = find_nats_server()


class SubjectsAndPermissions(unittest.TestCase):
    def test_subjects(self):
        self.assertEqual(subject_for("clip", "fanout"), "cm.fan.clip")
        self.assertEqual(subject_for("clip", "queue"), "cm.q.clip")
        self.assertEqual(channel_of("cm.q.agent-inbox"), "agent-inbox")
        for bad in ("cm.clip", "cm.x.clip", "other.fan.clip", "cm.fan.a.b"):
            with self.assertRaises(ValueError):
                channel_of(bad)

    def test_device_may_only_pull_and_ack_its_own_consumers(self):
        device = SimpleNamespace(name="laptop", channels=("clip", "agent-inbox"))
        perms = device_permissions(device)
        publish = perms["publish"]["allow"]
        self.assertIn("$JS.API.CONSUMER.MSG.NEXT.CM.dev-laptop", publish)
        self.assertIn("$JS.API.CONSUMER.MSG.NEXT.CM.q-clip", publish)
        self.assertIn("$JS.ACK.CM.dev-laptop.>", publish)
        self.assertFalse(any(s.startswith("cm.") for s in publish), "a device must not publish messages")
        self.assertFalse(any("CREATE" in s or "DELETE" in s or s.endswith(">") and "ACK" not in s for s in publish))
        self.assertEqual(perms["subscribe"]["allow"], ["_INBOX_laptop.>"])

    def test_server_config_has_no_anonymous_user(self):
        devices = {"laptop": SimpleNamespace(name="laptop", public_nkey="UDEV", channels=("clip",))}
        text = server_config(listen="127.0.0.1:4222", store_dir=Path("/x/js"), gateway_nkey="UGW", devices=devices)
        self.assertIn('"nkey": "UGW"', text)
        self.assertIn('"nkey": "UDEV"', text)
        self.assertNotIn("no_auth_user", text)
        self.assertIn("port: 4222", text)


class Disposition(unittest.TestCase):
    def outcome(self, result, reason=""):
        return SimpleNamespace(result=result, reason=reason)

    def test_fanout(self):
        self.assertEqual(disposition("fanout", self.outcome("done")), "ack")
        self.assertEqual(disposition("fanout", self.outcome("refused")), "ack")
        self.assertEqual(disposition("fanout", self.outcome("failed")), "nak")
        self.assertEqual(disposition("fanout", self.outcome("invalid", "envelope has expired")), "term")

    def test_queue_passes_on_what_it_didnt_act_on(self):
        self.assertEqual(disposition("queue", self.outcome("done")), "ack")
        self.assertEqual(disposition("queue", self.outcome("refused")), "nak")
        self.assertEqual(disposition("queue", self.outcome("dropped")), "nak")
        self.assertEqual(disposition("queue", self.outcome("invalid", "envelope already delivered")), "nak")
        self.assertEqual(disposition("queue", self.outcome("invalid", "gateway signature does not verify")), "term")
        self.assertEqual(disposition("queue", self.outcome("rejected")), "term")


class Commands(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--config", str(self.dir), *args])
        return code, out.getvalue()

    def test_setup_add_and_remove_device(self):
        self.assertEqual(self.run_cli("nats-setup", "--listen", "127.0.0.1:4333")[0], 0)
        conf = self.dir / "nats" / "nats-server.conf"
        gateway_public = public_of((self.dir / "nats-gateway.nk").read_text())
        self.assertIn(gateway_public, conf.read_text())

        code, out = self.run_cli("add-device", "laptop", "--channels", "clip,agent-inbox")
        self.assertEqual(code, 0, out)
        seed = (self.dir / "laptop.device.nk").read_text().strip()
        self.assertTrue(seed.startswith("SU"))
        record = Devices(self.dir / "devices.json").records()["laptop"]
        self.assertEqual(record.public_nkey, public_of(seed))
        self.assertNotIn(seed, (self.dir / "devices.json").read_text())
        self.assertIn(record.public_nkey, conf.read_text())

        self.assertEqual(self.run_cli("add-device", "laptop", "--channels", "clip")[0], 2)  # exists
        self.assertEqual(self.run_cli("add-device", "Bad Name", "--channels", "clip")[0], 2)
        self.assertEqual(self.run_cli("remove-device", "laptop")[0], 0)
        self.assertNotIn(record.public_nkey, conf.read_text())

    def test_device_init_for_nats_loads(self):
        load_gateway_key(self.dir / "gateway.key")
        self.run_cli("nats-setup")
        self.run_cli("add-device", "laptop", "--channels", "clip")
        code, _ = self.run_cli("device-init", "--nats", "nats://box.ts.net:4222", "--name", "laptop")
        self.assertEqual(code, 0)
        config = DeviceConfig.load(self.dir / "device.toml")
        self.assertEqual((config.nats.url, config.nats.name), ("nats://box.ts.net:4222", "laptop"))
        self.assertTrue(config.nats.seed.startswith("SU"))
        self.assertEqual(config.ntfy, "")
        self.assertNotIn(config.nats.seed, repr(config))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(NATS_SERVER, "nats-server not found (bin/, PATH or CROSSMESS_NATS_SERVER)")
class LiveBroker(unittest.TestCase):
    """Against a real nats-server: delivery, queue claiming, and the permissions that keep devices apart."""

    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        cls.port = free_port()
        quiet = contextlib.redirect_stdout(io.StringIO())
        with quiet:
            main(["--config", str(cls.dir), "nats-setup", "--listen", f"127.0.0.1:{cls.port}"])
            main(["--config", str(cls.dir), "add-device", "alpha", "--channels", "clip,jobs"])
            main(["--config", str(cls.dir), "add-device", "beta", "--channels", "clip,jobs"])
            main(["--config", str(cls.dir), "add-device", "gamma", "--channels", "other"])
        conf = cls.dir / "nats" / "nats-server.conf"
        cls.server = subprocess.Popen([NATS_SERVER, "-c", str(conf)], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while time.time() < deadline:
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", cls.port), timeout=1):
                break
            time.sleep(0.2)
        cls.url = f"nats://127.0.0.1:{cls.port}"
        from crossmess.nats_bus import NatsPublisher

        cls.publisher = NatsPublisher(cls.url, cls.dir / "nats-gateway.nk", cls.dir / "devices.json").start()
        cls.gw_key = load_gateway_key(cls.dir / "gateway.key")
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        cls.sender = Ed25519PrivateKey.generate()

    @classmethod
    def tearDownClass(cls):
        cls.publisher.close()
        cls.server.terminate()
        cls.server.wait(timeout=10)

    def seed(self, name):
        return (self.dir / f"{name}.device.nk").read_text().strip()

    def publish(self, channel, body, mode="fanout"):
        token = Token("t", "script", frozenset({channel}), self.sender.public_key())
        env = admit(make_submission(self.sender, channel, body, mode=mode), token, RULES, self.gw_key)
        self.publisher(env)
        return env

    def receive(self, names_channels, seconds=3.0, results=None):
        """Run device loops for `seconds`; return {name: [(channel, envelope id)]}."""
        from crossmess.nats_bus import run_device

        got = {name: [] for name in names_channels}

        def handler(name):
            def handle(channel, text):
                got[name].append((channel, json.loads(text)["id"]))
                return SimpleNamespace(result=(results or {}).get(name, "done"), reason="")
            return handle

        async def go():
            stop = asyncio.Event()
            tasks = [asyncio.create_task(run_device(self.url, n, self.seed(n), chans, handler(n), stop,
                                                    fetch_wait=0.5))
                     for n, chans in names_channels.items()]
            await asyncio.sleep(seconds)
            stop.set()
            await asyncio.gather(*tasks, return_exceptions=True)

        asyncio.run(go())
        return got

    def test_fanout_reaches_each_subscribed_device_once(self):
        env = self.publish("clip", "hello everyone")
        got = self.receive({"alpha": ["clip"], "beta": ["clip"]})
        self.assertEqual(got["alpha"], [("clip", env.id)])
        self.assertEqual(got["beta"], [("clip", env.id)])

    def test_queue_message_is_claimed_by_one_device(self):
        env = self.publish("jobs", "do this once", mode="queue")
        got = self.receive({"alpha": ["jobs"], "beta": ["jobs"]})
        self.assertEqual(len(got["alpha"]) + len(got["beta"]), 1, got)
        self.assertIn(("jobs", env.id), got["alpha"] + got["beta"])

    def test_queue_message_refused_by_one_device_goes_to_another(self):
        env = self.publish("jobs", "only beta will take this", mode="queue")
        got = self.receive({"alpha": ["jobs"], "beta": ["jobs"]}, seconds=8.0, results={"alpha": "refused"})
        self.assertIn(("jobs", env.id), got["beta"], got)

    def test_republished_id_is_stored_once(self):
        env = self.publish("clip", "twice")
        self.publisher(env)
        got = self.receive({"alpha": ["clip"]})
        self.assertEqual(got["alpha"], [("clip", env.id)])

    def test_devices_cannot_publish_or_read_each_other(self):
        import nats

        async def go():
            results = {}
            nc = await nats.connect(self.url, nkeys_seed_str=self.seed("gamma"), inbox_prefix="_INBOX_gamma",
                                    allow_reconnect=False)
            errors = []

            async def on_error(error):
                errors.append(str(error))

            nc._error_cb = on_error
            await nc.publish("cm.fan.clip", b"forged")
            await nc.flush()
            js = nc.jetstream()
            sub = await js.pull_subscribe_bind(durable="dev-alpha", stream="CM", inbox_prefix=b"_INBOX_gamma.")
            try:
                await sub.fetch(1, timeout=1)
                results["read_other"] = "allowed"
            except Exception as error:  # noqa: BLE001 - any refusal will do
                results["read_other"] = type(error).__name__
            await asyncio.sleep(0.5)
            await nc.close()
            results["errors"] = errors
            return results

        results = asyncio.run(go())
        self.assertNotEqual(results["read_other"], "allowed")
        self.assertTrue(any("ermissions" in e for e in results["errors"]), results)

    def test_unknown_key_is_refused(self):
        import nats
        from crossmess.nats_setup import new_user_seed

        async def go():
            seed, _ = new_user_seed()
            await nats.connect(self.url, nkeys_seed_str=seed, allow_reconnect=False, max_reconnect_attempts=0,
                               connect_timeout=2)

        with self.assertRaises(Exception):
            asyncio.run(go())


@unittest.skipUnless(NATS_SERVER, "nats-server not found (bin/, PATH or CROSSMESS_NATS_SERVER)")
class NatsRun(unittest.TestCase):
    """nats-run applies add-device / remove-device without anyone restarting anything."""

    def test_device_changes_take_effect(self):
        import threading

        import nats

        from crossmess.nats_setup import run_server

        d = Path(tempfile.mkdtemp())
        port = free_port()
        quiet = contextlib.redirect_stdout(io.StringIO())
        with quiet:
            main(["--config", str(d), "nats-setup", "--listen", f"127.0.0.1:{port}"])
            main(["--config", str(d), "add-device", "first", "--channels", "clip"])
        stop = threading.Event()
        thread = threading.Thread(target=run_server, args=(NATS_SERVER, d / "nats" / "nats-server.conf",
                                                           d / "nats.log"), kwargs={"poll_s": 0.3, "stop": stop})
        thread.start()
        url = f"nats://127.0.0.1:{port}"

        async def can_connect(name: str) -> bool:
            try:
                nc = await nats.connect(url, nkeys_seed_str=(d / f"{name}.device.nk").read_text().strip(),
                                        allow_reconnect=False, max_reconnect_attempts=0, connect_timeout=2)
            except Exception:  # noqa: BLE001 - refused
                return False
            await nc.close()
            return True

        def eventually(name: str, expected: bool) -> bool:
            deadline = time.time() + 15
            while time.time() < deadline:
                if asyncio.run(can_connect(name)) == expected:
                    return True
                time.sleep(0.3)
            return False

        try:
            self.assertTrue(eventually("first", True))
            with quiet:
                main(["--config", str(d), "add-device", "second", "--channels", "clip"])
            self.assertTrue(eventually("second", True), (d / "nats.log").read_text(errors="replace")[-2000:])
            with quiet:
                main(["--config", str(d), "remove-device", "first"])
            self.assertTrue(eventually("first", False))
            self.assertTrue(eventually("second", True))
        finally:
            stop.set()
            thread.join(timeout=60)


if __name__ == "__main__":
    unittest.main()
