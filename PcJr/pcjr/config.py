"""Layered INI/JSON/TSV configuration loader for PcJr.

Layer order (later layers override earlier ones):
  1. config/global.ini
  2. config/os/<os_name>.ini
  3. config/roles/<role>.ini
  4. config/devices/<hostname>.ini

Secrets (ntfy URL, topic, token) are loaded strictly from outside the repo:
  - environment variables (PCJR_NTFY_URL, PCJR_NTFY_TOPIC, PCJR_NTFY_TOKEN)
  - %LOCALAPPDATA%/PcJr/secrets.ini (or XDG_CONFIG_HOME/pcjr/secrets.ini)
"""

from __future__ import annotations

import configparser
import csv
import json
import os
import platform
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_data_dir() -> Path:
    override = os.environ.get("PCJR_DATA_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        # Keep user data in %APPDATA%\PcJr so Velopack's %LOCALAPPDATA%\PcJr install dir cannot wipe it.
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "PcJr"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "pcjr"


def default_secrets_path() -> Path:
    override = os.environ.get("PCJR_SECRETS_FILE")
    if override:
        return Path(override)
    if os.name == "nt":
        # Keep user data in %APPDATA%\PcJr so Velopack's %LOCALAPPDATA%\PcJr install dir cannot wipe it.
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "PcJr" / "secrets.ini"
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "pcjr" / "secrets.ini"


def detect_os_name() -> str:
    sys_name = platform.system().lower()
    if sys_name.startswith("win"):
        return "windows"
    if sys_name == "darwin":
        return "macos"
    return "linux"


def load_ini(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    return {section: dict(parser.items(section)) for section in parser.sections()}


def merge_ini(base: dict[str, dict[str, str]], overlay: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    merged: dict[str, dict[str, str]] = {k: dict(v) for k, v in base.items()}
    for section, values in overlay.items():
        merged.setdefault(section, {}).update(values)
    return merged


def load_tsv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        return [
            {k.strip(): (v.strip() if isinstance(v, str) else "") for k, v in row.items() if k is not None}
            for row in reader
            if any((v or "").strip() for v in row.values())
        ]


def load_fwv(path: Path) -> list[dict[str, str]]:
    """Load a Fixed-Width Values (.fwv) file using column start offsets from the header.

    Blank lines and comment lines starting with '#' or ';' are ignored.
    Column spans run from each header token's start index to the next header token's
    start index (with the final column extending to the end of the line), so values
    with spaces (e.g. 'Office Hub', 'Living Room') stay intact.
    """
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped and not stripped.startswith(("#", ";")):
            header_idx = idx
            break
    if header_idx is None:
        return []

    header = lines[header_idx]
    matches = list(re.finditer(r"\S+", header))
    if not matches:
        return []

    spans: list[tuple[str, int, int | None]] = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else None
        spans.append((m.group(0), start, end))

    rows: list[dict[str, str]] = []
    for line in lines[header_idx + 1 :]:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        row: dict[str, str] = {}
        for name, start, end in spans:
            if start >= len(line):
                row[name] = ""
            elif end is None:
                row[name] = line[start:].strip()
            else:
                row[name] = line[start:end].strip()
        rows.append(row)
    return rows


def load_json(path: Path) -> Any:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


@dataclass
class Secrets:
    ntfy_url: str = ""
    ntfy_topic: str = ""
    ntfy_token: str = ""


def load_secrets(path: Path | None = None) -> Secrets:
    data = load_ini(path or default_secrets_path()).get("ntfy", {})
    return Secrets(
        ntfy_url=(os.environ.get("PCJR_NTFY_URL") or data.get("url") or "").strip().rstrip("/"),
        ntfy_topic=(os.environ.get("PCJR_NTFY_TOPIC") or data.get("topic") or "").strip(),
        ntfy_token=(os.environ.get("PCJR_NTFY_TOKEN") or data.get("token") or "").strip(),
    )


@dataclass
class PcJrConfig:
    config_dir: Path
    os_name: str
    hostname: str
    role: str = ""
    settings: dict[str, dict[str, str]] = field(default_factory=dict)
    policies: list[dict[str, Any]] = field(default_factory=list)
    services: list[dict[str, str]] = field(default_factory=list)
    updaters: list[dict[str, str]] = field(default_factory=list)
    sync_apps: list[dict[str, str]] = field(default_factory=list)
    shortcuts: list[dict[str, Any]] = field(default_factory=list)
    window_rules: list[dict[str, Any]] = field(default_factory=list)
    loaded_files: list[str] = field(default_factory=list)

    def get(self, section: str, key: str, default: str = "") -> str:
        return self.settings.get(section, {}).get(key, default)

    def get_int(self, section: str, key: str, default: int = 0) -> int:
        raw = self.get(section, key, "")
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    def get_float(self, section: str, key: str, default: float = 0.0) -> float:
        raw = self.get(section, key, "")
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    def get_bool(self, section: str, key: str, default: bool = False) -> bool:
        raw = self.get(section, key, "").strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
        if raw in {"0", "false", "no", "off"}:
            return False
        return default


def load_config(
    config_dir: Path | None = None,
    os_name: str | None = None,
    hostname: str | None = None,
    role: str | None = None,
) -> PcJrConfig:
    cfg_dir = config_dir or (default_repo_root() / "config")
    target_os = (os_name or detect_os_name()).lower()
    host = (hostname or socket.gethostname()).lower()

    loaded_files: list[str] = []
    settings: dict[str, dict[str, str]] = {}

    def apply_ini(path: Path) -> None:
        if path.is_file():
            nonlocal settings
            settings = merge_ini(settings, load_ini(path))
            loaded_files.append(str(path))

    apply_ini(cfg_dir / "global.ini")
    apply_ini(cfg_dir / "os" / f"{target_os}.ini")

    device_path = cfg_dir / "devices" / f"{host}.ini"
    device_ini = load_ini(device_path)
    resolved_role = (role or device_ini.get("device", {}).get("role") or "").strip().lower()
    if resolved_role:
        apply_ini(cfg_dir / "roles" / f"{resolved_role}.ini")
    apply_ini(device_path)

    policies_path = cfg_dir / "os" / f"{target_os}_policies.json"
    os_shortcuts_path = cfg_dir / "os" / f"{target_os}_shortcuts.json"
    shortcuts_path = cfg_dir / "devices" / f"{host}_shortcuts.json"
    os_window_rules_path = cfg_dir / "os" / f"{target_os}_window_rules.json"
    device_window_rules_path = cfg_dir / "devices" / f"{host}_window_rules.json"

    def load_table(stem: str) -> list[dict[str, str]]:
        fwv_path = cfg_dir / "os" / f"{target_os}_{stem}.fwv"
        if fwv_path.is_file():
            loaded_files.append(str(fwv_path))
            return load_fwv(fwv_path)
        tsv_path = cfg_dir / "os" / f"{target_os}_{stem}.tsv"
        if tsv_path.is_file():
            loaded_files.append(str(tsv_path))
            return load_tsv(tsv_path)
        return []

    policies_data = load_json(policies_path)
    if policies_path.is_file():
        loaded_files.append(str(policies_path))
    services = load_table("services")
    updaters = load_table("updaters")
    sync_apps = load_table("sync")

    shortcuts: list[dict[str, Any]] = []
    if os_shortcuts_path.is_file():
        shortcuts.extend(list(load_json(os_shortcuts_path).get("shortcuts", [])))
        loaded_files.append(str(os_shortcuts_path))
    if shortcuts_path.is_file():
        by_id = {str(s.get("id", "")): s for s in shortcuts}
        for entry in load_json(shortcuts_path).get("shortcuts", []):
            by_id[str(entry.get("id", ""))] = entry
        shortcuts = list(by_id.values())
        loaded_files.append(str(shortcuts_path))

    window_rules: list[dict[str, Any]] = []
    if os_window_rules_path.is_file():
        window_rules.extend(list(load_json(os_window_rules_path).get("rules", [])))
        loaded_files.append(str(os_window_rules_path))
    if device_window_rules_path.is_file():
        by_id = {str(r.get("id", "")): r for r in window_rules}
        for entry in load_json(device_window_rules_path).get("rules", []):
            by_id[str(entry.get("id", ""))] = entry
        window_rules = list(by_id.values())
        loaded_files.append(str(device_window_rules_path))

    return PcJrConfig(
        config_dir=cfg_dir,
        os_name=target_os,
        hostname=host,
        role=resolved_role,
        settings=settings,
        policies=list(policies_data.get("policies", [])) if isinstance(policies_data, dict) else [],
        services=services,
        updaters=updaters,
        sync_apps=sync_apps,
        shortcuts=shortcuts,
        window_rules=window_rules,
        loaded_files=loaded_files,
    )
