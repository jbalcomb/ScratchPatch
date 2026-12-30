from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pcjr.probes.linux.probes import (
    probe_browsers,
    probe_policies,
    probe_security,
    probe_services,
    probe_startup,
    probe_storage,
    probe_updates,
)


class TestLinuxProbes(unittest.TestCase):
    def test_startup_policies_browsers_updates_storage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            autostart = root / ".config" / "autostart"
            autostart.mkdir(parents=True)
            (autostart / "syncthing.desktop").write_text("[Desktop Entry]\nName=Syncthing\n", encoding="utf-8")

            policy_file = root / "pcjr.json"
            policy_file.write_text(json.dumps({"AlwaysOpenPdfExternally": True}), encoding="utf-8")

            ext_dir = root / ".config" / "google-chrome" / "Default" / "Extensions" / "efaidnbmnnnibpcajpcglclefindmkaj" / "1.0"
            ext_dir.mkdir(parents=True)
            (ext_dir / "manifest.json").write_text(json.dumps({"name": "Adobe Acrobat PDF", "version": "1.0"}), encoding="utf-8")

            reboot_flag = root / "reboot-required"
            reboot_flag.write_text("linux-image\n", encoding="utf-8")

            tmp_cache = root / "cache"
            tmp_cache.mkdir()
            (tmp_cache / "a.bin").write_bytes(b"x" * 100)

            self.assertEqual(len(probe_startup(home=root)["items"]), 1)
            pols = probe_policies([{"id": "chrome-pdf", "path": str(policy_file), "key": "AlwaysOpenPdfExternally"}])
            self.assertTrue(pols["policies"][0]["value"])
            self.assertEqual(len(probe_browsers(home=root)["pdf_extensions"]), 1)
            self.assertTrue(probe_updates(reboot_flag_path=reboot_flag)["pending_reboot"])
            st = probe_storage(roots=[("tier1", "cache", tmp_cache, "auto-prune-by-age")])
            self.assertEqual(st["categories"][0]["file_count"], 1)

    def test_services_and_security_parsers(self) -> None:
        svc = probe_services(run_cmd=lambda cmd: (0, "sshd.service enabled\ntailscaled.service enabled\n", ""))
        self.assertEqual(svc["status"], "ok")
        self.assertEqual(len(svc["services"]), 2)
        self.assertEqual(svc["services"][0]["name"], "sshd")

        sec = probe_security(run_cmd=lambda cmd: (0, "Status: active\n", ""))
        self.assertTrue(sec["firewall"]["profiles"][0]["enabled"])


if __name__ == "__main__":
    unittest.main()
