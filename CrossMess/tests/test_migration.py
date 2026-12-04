"""Moving from ntfy to NATS: the gateway publishing to both, and device-broker switching a device."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from crossmess.__main__ import main, without_nats_table
from crossmess.device import DeviceConfig
from crossmess.envelope import Envelope
from crossmess.ntfy import PublishFailed, all_of

from test_nats import NATS_SERVER

ENV = Envelope(1, "0" * 26, "clip", "fanout", "", "", "", "text/plain", "hi")


class AllOfTests(unittest.TestCase):
    def test_every_broker_gets_it(self):
        got = []
        all_of(lambda e: got.append(("nats", e.id)), lambda e: got.append(("ntfy", e.id)))(ENV)
        self.assertEqual(got, [("nats", ENV.id), ("ntfy", ENV.id)])

    def test_one_failure_fails_the_publish_but_the_others_still_get_it(self):
        got = []

        def down(env):
            raise PublishFailed("ntfy down")

        with self.assertRaises(PublishFailed) as caught:
            all_of(down, lambda e: got.append(e.id))(ENV)
        self.assertEqual(got, [ENV.id])
        self.assertIn("ntfy down", str(caught.exception))


class DeviceBrokerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "ntfy-device.token").write_text("tk_device\n")
        self.run_cli("device-init", "--ntfy", "https://box.ts.net:2586", "--gateway-key", "A" * 43 + "=")
        path = self.dir / "device.toml"
        # A policy edited by hand, which switching must keep.
        path.write_text(path.read_text().replace("allow_shell_chars = true", "allow_shell_chars = false"))
        self.policy = path.read_text()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--config", str(self.dir), *args])
        return code, out.getvalue() + err.getvalue()

    def load(self):
        return DeviceConfig.load(self.dir / "device.toml")

    def test_to_nats_and_back_keeps_the_policy(self):
        (self.dir / "laptop.device.nk").write_text("SUAFAKESEED\n")
        code, out = self.run_cli("device-broker", "nats", "--url", "nats://box.ts.net:4222", "--name", "laptop")
        self.assertEqual(code, 0, out)
        config = self.load()
        self.assertEqual((config.nats.url, config.nats.name), ("nats://box.ts.net:4222", "laptop"))
        self.assertFalse(config.subscriptions["clip"].allow_shell_chars)
        self.assertEqual((self.dir / "device.toml.bak").read_text(), self.policy)

        code, out = self.run_cli("device-broker", "ntfy")
        self.assertEqual(code, 0, out)
        self.assertIsNone(self.load().nats)
        self.assertEqual((self.dir / "device.toml").read_text(), self.policy)

    def test_switching_twice_leaves_one_nats_table(self):
        (self.dir / "laptop.device.nk").write_text("SUAFAKESEED\n")
        for url in ("nats://old.ts.net:4222", "nats://new.ts.net:4222"):
            self.assertEqual(self.run_cli("device-broker", "nats", "--url", url, "--name", "laptop")[0], 0)
        text = (self.dir / "device.toml").read_text()
        self.assertEqual(text.count("[nats]"), 1)
        self.assertEqual(self.load().nats.url, "nats://new.ts.net:4222")

    def test_refused_without_the_device_key(self):
        code, out = self.run_cli("device-broker", "nats", "--url", "nats://box.ts.net:4222", "--name", "laptop")
        self.assertEqual(code, 1)
        self.assertIn("add-device laptop", out)
        self.assertEqual((self.dir / "device.toml").read_text(), self.policy)

    def test_a_result_that_does_not_load_is_rolled_back(self):
        path = self.dir / "device.toml"
        path.write_text(self.policy.replace('ntfy = "https://box.ts.net:2586"\n', ""))  # no ntfy to fall back to
        broken = path.read_text()
        code, out = self.run_cli("device-broker", "ntfy")
        self.assertEqual(code, 1)
        self.assertIn("unchanged", out)
        self.assertEqual(path.read_text(), broken)

    def test_array_lines_that_start_with_a_bracket_are_not_tables(self):
        text = 'a = [\n  ["x", "y"],\n]\n[nats]\nurl = "n"\n[[subscriptions]]\nchannel = "clip"\n'
        self.assertEqual(without_nats_table(text), 'a = [\n  ["x", "y"],\n]\n[[subscriptions]]\nchannel = "clip"\n')


@unittest.skipUnless(NATS_SERVER, "nats-server not found (bin/, PATH or CROSSMESS_NATS_SERVER)")
class BothBrokersLive(unittest.TestCase):
    """`serve --nats --also-ntfy` as a process: one message reaches a NATS device and ntfy."""

    def test_one_send_reaches_both(self):
        import asyncio
        import json
        import os
        import socket
        import subprocess
        import sys
        import threading
        import time
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from crossmess import client
        from crossmess.nats_bus import run_device

        config = Path(tempfile.mkdtemp())
        nats_port, gateway_port = free_port(), free_port()
        with contextlib.redirect_stdout(io.StringIO()):
            main(["--config", str(config), "nats-setup", "--listen", f"127.0.0.1:{nats_port}"])
            main(["--config", str(config), "add-device", "laptop", "--channels", "clip"])
            main(["--config", str(config), "add-sender", "s", "--kind", "script", "--channels", "clip",
                  "--gateway", f"http://127.0.0.1:{gateway_port}", "--out", str(config / "s.json")])
        (config / "ntfy-gateway.token").write_text("tk_gateway\n")

        ntfy_got = []

        class Ntfy(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                ntfy_got.append((self.path, self.headers.get("Authorization"), json.loads(body)["id"]))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        ntfy = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=ntfy.serve_forever, daemon=True).start()
        nats = subprocess.Popen([NATS_SERVER, "-c", str(config / "nats" / "nats-server.conf")],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        gateway = subprocess.Popen(
            [sys.executable, "-m", "crossmess", "--config", str(config), "serve", "--port", str(gateway_port),
             "--nats", f"nats://127.0.0.1:{nats_port}", "--also-ntfy",
             "--ntfy", f"http://127.0.0.1:{ntfy.server_address[1]}",
             "--ntfy-token-file", str(config / "ntfy-gateway.token"), "--data", str(config / "data")],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.time() + 20
            while True:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{gateway_port}/health", timeout=1):
                        break
                except OSError:
                    if time.time() > deadline or gateway.poll() is not None:
                        self.fail(f"gateway didn't start: {gateway.stderr.read().decode() if gateway.poll() else ''}")
                    time.sleep(0.3)

            reply = client.send(client.Credentials.load(config / "s.json"), "clip", "to both")

            got = []

            def handle(channel, text):
                got.append((channel, json.loads(text)["id"]))
                return type("Outcome", (), {"result": "done", "reason": ""})()

            async def go():
                stop = asyncio.Event()
                seed = (config / "laptop.device.nk").read_text().strip()
                task = asyncio.create_task(run_device(f"nats://127.0.0.1:{nats_port}", "laptop", seed, ["clip"],
                                                      handle, stop, fetch_wait=0.5))
                await asyncio.sleep(3)
                stop.set()
                await asyncio.gather(task, return_exceptions=True)

            asyncio.run(go())
            self.assertEqual(got, [("clip", reply["id"])])
            self.assertEqual(ntfy_got, [("/clip", "Bearer tk_gateway", reply["id"])])
        finally:
            gateway.terminate()
            gateway.wait(timeout=10)
            nats.terminate()
            nats.wait(timeout=10)
            ntfy.shutdown()
            ntfy.server_close()


def free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    unittest.main()
