#!/usr/bin/env python3
"""Auto-Rejoin Roblox nhiều tab cho Android / Cloud Phone (Termux + Root/Shizuku/ADB).

Tính năng chính:
- Hỗ trợ nhiều tab Roblox đồng thời (nhiều APK khác package name).
- Chọn game nhanh từ danh sách phổ biến, dán link Roblox/VIP server hoặc nhập Place ID.
- Gán 1 game chung cho tất cả tab hoặc mỗi tab 1 game / 1 server VIP riêng.
- Hỗ trợ Freeform / Multi-Window (mở nhiều tab cửa sổ nổi giống máy tính) & chia khung màn hình.
- Chống crash loop độc lập từng tab, dọn RAM trước khi mở lại, chạy nền daemon.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

VERSION = "1.0.0"

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
GAMES_FILE = BASE_DIR / "games_preset.json"
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "rejoin.log"
PID_FILE = BASE_DIR / "rejoin.pid"
STATUS_FILE = BASE_DIR / "status.json"

PKG_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+)+$")
PLACE_ID_RE = re.compile(r"^\d{4,20}$")
LINK_CODE_RE = re.compile(r"^[a-zA-Z0-9_-]{3,128}$")
ROBLOX_PKG_HINT_RE = re.compile(r"(^com\.roblox\.|roblox|rblx|\brbx\b)", re.IGNORECASE)


def _pkg_in_text(pkg: str, text: str) -> bool:
    """Khớp chính xác tên package, tránh nhầm lẫn tiền tố (vd com.roblox.client vs .vnggames hay clien1 vs clien10)."""
    return bool(re.search(rf"(?<![a-zA-Z0-9_.]){re.escape(pkg)}(?![a-zA-Z0-9_.:])", text))

DEFAULT_GAMES: list[dict[str, str]] = [
    {"name": "Blox Fruits", "place_id": "2753915549", "category": "Anime / Farm"},
    {"name": "King Legacy", "place_id": "4520749081", "category": "Anime / Farm"},
    {"name": "Fisch", "place_id": "16732694052", "category": "Fishing / AFK"},
    {"name": "Grow a Garden", "place_id": "126884695634066", "category": "Simulator / AFK"},
    {"name": "Pet Simulator 99", "place_id": "8737899170", "category": "Simulator / AFK"},
    {"name": "Anime Defenders", "place_id": "17017769292", "category": "Tower Defense"},
    {"name": "Anime Vanguards", "place_id": "16146692051", "category": "Tower Defense"},
    {"name": "Sol's RNG", "place_id": "15532962292", "category": "RNG / AFK"},
    {"name": "Bee Swarm Simulator", "place_id": "1537690962", "category": "Simulator / AFK"},
    {"name": "The Strongest Battlegrounds", "place_id": "10449761463", "category": "Battlegrounds"},
    {"name": "Jujutsu Shenanigans", "place_id": "9551646936", "category": "Battlegrounds"},
    {"name": "Blade Ball", "place_id": "13772394625", "category": "Action"},
    {"name": "Doors", "place_id": "6516141723", "category": "Horror"},
    {"name": "Murder Mystery 2", "place_id": "142823291", "category": "Action"},
    {"name": "Adopt Me!", "place_id": "920587237", "category": "Roleplay"},
    {"name": "Brookhaven RP", "place_id": "4924922222", "category": "Roleplay"},
]

DEFAULT_GAME_SPEC: dict[str, str] = {
    "name": "Blox Fruits",
    "place_id": "2753915549",
    "private_server_code": "",
    "share_url": "",
}

DEFAULT_CONFIG: dict = {
    "backend": "auto",
    "watch_mode": "multiwindow",
    "deep_link_format": "experiences",
    "freeform_mode": True,
    "auto_tile_windows": True,
    "check_interval": 10,
    "relaunch_delay": 4,
    "launch_grace": 35,
    "stagger_delay": 5,
    "rejoin_interval_min": 0,
    "crash_loop_threshold": 3,
    "crash_loop_window": 90,
    "crash_loop_backoff": 30,
    "force_stop_on_relaunch": True,
    "keep_screen_awake": True,
    "use_wake_lock": True,
    "max_log_lines": 1500,
    "shared_game": dict(DEFAULT_GAME_SPEC),
    "custom_games": [],
    "tabs": [],
}


@dataclasses.dataclass
class CmdResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclasses.dataclass
class TabHealth:
    package: str
    alive: bool
    has_task: bool
    visible: bool
    focused: bool
    crashed_dialog: bool
    task_id: Optional[int] = None


@dataclasses.dataclass
class TabRuntimeState:
    last_launch_ts: float = 0.0
    last_check_ts: float = 0.0
    relaunch_count: int = 0
    crash_timestamps: list[float] = dataclasses.field(default_factory=list)
    backoff_until: float = 0.0
    status: str = "INIT"
    last_reason: str = ""
    last_relaunch_at: str = ""


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def is_valid_package(pkg: str) -> bool:
    return bool(pkg and PKG_RE.match(pkg.strip()))


def sanitize_pos_int(val: object, default: int, minimum: int = 1, maximum: int = 86400) -> int:
    try:
        num = int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if num < minimum or num > maximum:
        return default
    return num


def sanitize_nonneg_int(val: object, default: int, maximum: int = 86400) -> int:
    return sanitize_pos_int(val, default, minimum=0, maximum=maximum)


def load_games_catalog(cfg: Optional[dict] = None) -> list[dict[str, str]]:
    """Tải danh sách game phổ biến từ file preset (fallback về danh sách tích hợp) + custom_games."""
    games: list[dict[str, str]] = []
    if GAMES_FILE.is_file():
        try:
            loaded = json.loads(GAMES_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                for item in loaded:
                    if isinstance(item, dict) and PLACE_ID_RE.match(str(item.get("place_id", ""))):
                        games.append(
                            {
                                "name": str(item.get("name", item["place_id"])),
                                "place_id": str(item["place_id"]),
                                "category": str(item.get("category", "Preset")),
                            }
                        )
        except (OSError, json.JSONDecodeError):
            games = []

    if not games:
        games = [dict(g) for g in DEFAULT_GAMES]

    if cfg and isinstance(cfg.get("custom_games"), list):
        seen_ids = {g["place_id"] for g in games}
        for item in cfg["custom_games"]:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("place_id", "")).strip()
            if PLACE_ID_RE.match(pid) and pid not in seen_ids:
                games.append(
                    {
                        "name": str(item.get("name", f"Game {pid}")),
                        "place_id": pid,
                        "category": "Đã lưu",
                    }
                )
                seen_ids.add(pid)
    return games


def parse_game_input(raw: str, games: Optional[list[dict[str, str]]] = None) -> Optional[dict[str, str]]:
    """Phân tích lựa chọn game: số thứ tự menu, Place ID, link roblox.com hoặc roblox://."""
    text = raw.strip()
    if not text:
        return None

    catalog = games if games is not None else load_games_catalog()

    if text.isdigit():
        idx = int(text)
        if 1 <= idx <= len(catalog):
            chosen = catalog[idx - 1]
            return {
                "name": chosen["name"],
                "place_id": chosen["place_id"],
                "private_server_code": "",
                "share_url": "",
            }
        if PLACE_ID_RE.match(text):
            matched_name = next((g["name"] for g in catalog if g["place_id"] == text), f"Place {text}")
            return {
                "name": matched_name,
                "place_id": text,
                "private_server_code": "",
                "share_url": "",
            }
        return None

    if text.lower().startswith("roblox://"):
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query)
        place_id = (qs.get("placeId") or [""])[0]
        if not place_id:
            match_pid = re.search(r"placeId=(\d+)", text)
            if match_pid:
                place_id = match_pid.group(1)
        link_code = (qs.get("linkCode") or qs.get("privateServerLinkCode") or [""])[0]
        if PLACE_ID_RE.match(place_id):
            matched_name = next((g["name"] for g in catalog if g["place_id"] == place_id), f"Place {place_id}")
            return {
                "name": matched_name,
                "place_id": place_id,
                "private_server_code": link_code if LINK_CODE_RE.match(link_code) else "",
                "share_url": "",
            }
        return None

    if re.match(r"^https?://", text, re.IGNORECASE):
        parsed = urllib.parse.urlparse(text)
        host = (parsed.hostname or "").lower()
        if not (host == "roblox.com" or host.endswith(".roblox.com")):
            return None
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path.startswith("/share"):
            return {
                "name": "Roblox Share Link",
                "place_id": "",
                "private_server_code": "",
                "share_url": text,
            }

        match_path = re.search(r"/(?:[a-z]{2}/)?games/(\d+)(?:/([^/?#]+))?", parsed.path)
        if not match_path:
            return None
        place_id = match_path.group(1)
        slug_name = (match_path.group(2) or "").replace("-", " ").strip()
        link_code = (qs.get("privateServerLinkCode") or qs.get("linkCode") or [""])[0]
        matched_name = next((g["name"] for g in catalog if g["place_id"] == place_id), slug_name or f"Place {place_id}")
        return {
            "name": matched_name,
            "place_id": place_id,
            "private_server_code": link_code if LINK_CODE_RE.match(link_code) else "",
            "share_url": "",
        }

    # Cho phép tìm nhanh theo tên game (khớp duy nhất hoặc khớp gần nhất)
    lowered = text.lower()
    exact = [g for g in catalog if g["name"].lower() == lowered]
    if exact:
        g = exact[0]
        return {"name": g["name"], "place_id": g["place_id"], "private_server_code": "", "share_url": ""}
    partial = [g for g in catalog if lowered in g["name"].lower()]
    if len(partial) == 1:
        g = partial[0]
        return {"name": g["name"], "place_id": g["place_id"], "private_server_code": "", "share_url": ""}
    return None


def normalize_game_spec(spec: Optional[dict]) -> dict[str, str]:
    base = dict(DEFAULT_GAME_SPEC)
    if not isinstance(spec, dict):
        return base
    share_url = str(spec.get("share_url", "")).strip()
    place_id = str(spec.get("place_id", "")).strip()
    code = str(spec.get("private_server_code", "")).strip()
    name = str(spec.get("name", "")).strip()
    if share_url.startswith("https://") and "roblox.com/share" in share_url:
        return {
            "name": name or "Roblox Share Link",
            "place_id": place_id if PLACE_ID_RE.match(place_id) else "",
            "private_server_code": "",
            "share_url": share_url,
        }
    if PLACE_ID_RE.match(place_id):
        return {
            "name": name or f"Place {place_id}",
            "place_id": place_id,
            "private_server_code": code if LINK_CODE_RE.match(code) else "",
            "share_url": "",
        }
    return base


def build_launch_uri(game_spec: dict[str, str], deep_link_format: str = "experiences") -> str:
    share_url = game_spec.get("share_url", "").strip()
    if share_url:
        return share_url
    place_id = game_spec.get("place_id", DEFAULT_GAME_SPEC["place_id"]).strip()
    code = game_spec.get("private_server_code", "").strip()

    if deep_link_format == "legacy":
        if code:
            return f"roblox://placeId={place_id}&linkCode={urllib.parse.quote(code)}"
        return f"roblox://placeId={place_id}"
    if deep_link_format == "https":
        if code:
            return f"https://www.roblox.com/games/{place_id}?privateServerLinkCode={urllib.parse.quote(code)}"
        return f"https://www.roblox.com/games/{place_id}"

    if code:
        return f"roblox://experiences/start?placeId={place_id}&linkCode={urllib.parse.quote(code)}"
    return f"roblox://experiences/start?placeId={place_id}"


def normalize_config(raw: Optional[dict]) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if isinstance(raw, dict):
        for key in (
            "backend",
            "watch_mode",
            "deep_link_format",
            "freeform_mode",
            "auto_tile_windows",
            "force_stop_on_relaunch",
            "keep_screen_awake",
            "use_wake_lock",
            "custom_games",
        ):
            if key in raw:
                cfg[key] = raw[key]

        cfg["check_interval"] = sanitize_pos_int(raw.get("check_interval"), 10, minimum=2, maximum=3600)
        cfg["relaunch_delay"] = sanitize_nonneg_int(raw.get("relaunch_delay"), 4, maximum=120)
        cfg["launch_grace"] = sanitize_pos_int(raw.get("launch_grace"), 35, minimum=5, maximum=600)
        cfg["stagger_delay"] = sanitize_nonneg_int(raw.get("stagger_delay"), 5, maximum=60)
        cfg["rejoin_interval_min"] = sanitize_nonneg_int(raw.get("rejoin_interval_min"), 0, maximum=1440)
        cfg["crash_loop_threshold"] = sanitize_pos_int(raw.get("crash_loop_threshold"), 3, minimum=1, maximum=20)
        cfg["crash_loop_window"] = sanitize_pos_int(raw.get("crash_loop_window"), 90, minimum=10, maximum=3600)
        cfg["crash_loop_backoff"] = sanitize_pos_int(raw.get("crash_loop_backoff"), 30, minimum=5, maximum=3600)
        cfg["max_log_lines"] = sanitize_pos_int(raw.get("max_log_lines"), 1500, minimum=100, maximum=20000)

        if "shared_game" in raw:
            cfg["shared_game"] = normalize_game_spec(raw["shared_game"])

        tabs: list[dict] = []
        seen_pkgs: set[str] = set()
        for item in raw.get("tabs", []) if isinstance(raw.get("tabs"), list) else []:
            if not isinstance(item, dict):
                continue
            pkg = str(item.get("package", "")).strip()
            if not is_valid_package(pkg) or pkg in seen_pkgs:
                continue
            seen_pkgs.add(pkg)
            override = item.get("game_override")
            tabs.append(
                {
                    "package": pkg,
                    "label": str(item.get("label") or pkg),
                    "enabled": bool(item.get("enabled", True)),
                    "game_override": normalize_game_spec(override) if isinstance(override, dict) else None,
                }
            )
        cfg["tabs"] = tabs

    if cfg["backend"] not in ("auto", "su", "rish", "adb"):
        cfg["backend"] = "auto"
    if cfg["watch_mode"] not in ("multiwindow", "process", "foreground"):
        cfg["watch_mode"] = "multiwindow"
    if cfg["deep_link_format"] not in ("experiences", "legacy", "https"):
        cfg["deep_link_format"] = "experiences"
    for bool_key in (
        "freeform_mode",
        "auto_tile_windows",
        "force_stop_on_relaunch",
        "keep_screen_awake",
        "use_wake_lock",
    ):
        cfg[bool_key] = bool(cfg[bool_key])
    return cfg


def load_config(path: Path = CONFIG_FILE) -> dict:
    if not path.is_file():
        return normalize_config(None)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return normalize_config(data)
    except (OSError, json.JSONDecodeError):
        return normalize_config(None)


def save_config(cfg: dict, path: Path = CONFIG_FILE) -> None:
    normalized = normalize_config(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def get_tab_game(tab: dict, cfg: dict) -> dict[str, str]:
    override = tab.get("game_override")
    if isinstance(override, dict):
        return normalize_game_spec(override)
    return normalize_game_spec(cfg.get("shared_game"))


class ShellBackend:
    """Thực thi lệnh Android shell thông qua Root (su), Shizuku (rish) hoặc ADB."""

    def __init__(self, mode: str, argv_prefix: list[str]) -> None:
        self.mode = mode
        self.argv_prefix = argv_prefix

    def run(self, command: str, timeout: int = 20) -> CmdResult:
        try:
            proc = subprocess.run(
                [*self.argv_prefix, command],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return CmdResult(proc.returncode, proc.stdout or "", proc.stderr or "")
        except subprocess.TimeoutExpired:
            return CmdResult(124, "", f"Hết thời gian chờ ({timeout}s)")
        except OSError as exc:
            return CmdResult(127, "", str(exc))


def _find_binary(name: str, env_key: Optional[str] = None) -> Optional[str]:
    if env_key:
        override = os.environ.get(env_key, "").strip()
        if override and Path(override).is_file():
            return override
    found = shutil.which(name)
    if found:
        return found
    for candidate in (
        BASE_DIR / name,
        Path.home() / ".local" / "bin" / name,
        Path("/data/local/tmp") / name,
        Path("/system/bin") / name,
        Path("/system/xbin") / name,
        Path("/sbin") / name,
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _probe_su() -> Optional[ShellBackend]:
    su_bin = _find_binary("su", "SU_BIN")
    if not su_bin:
        return None
    for prefix in ([su_bin, "-c"], [su_bin, "0", "sh", "-c"]):
        backend = ShellBackend("su", prefix)
        res = backend.run("id", timeout=6)
        if res.ok and ("uid=0" in res.stdout or res.stdout.strip() != ""):
            return backend
    return None


def _probe_rish() -> Optional[ShellBackend]:
    rish_bin = _find_binary("rish", "RISH_BIN")
    if not rish_bin:
        return None
    backend = ShellBackend("rish", [rish_bin, "-c"])
    res = backend.run("echo RISH_OK", timeout=6)
    if res.ok and "RISH_OK" in res.stdout:
        return backend
    return None


def _probe_adb() -> Optional[ShellBackend]:
    adb_bin = _find_binary("adb", "ADB_BIN")
    if not adb_bin:
        return None
    serial = os.environ.get("ADB_SERIAL", "").strip()
    prefix = [adb_bin, "-s", serial, "shell"] if serial else [adb_bin, "shell"]
    backend = ShellBackend("adb", prefix)
    res = backend.run("echo ADB_OK", timeout=6)
    if res.ok and "ADB_OK" in res.stdout:
        return backend
    return None


def detect_backend(preferred: str = "auto") -> Optional[ShellBackend]:
    probers: dict[str, Callable[[], Optional[ShellBackend]]] = {
        "su": _probe_su,
        "rish": _probe_rish,
        "adb": _probe_adb,
    }
    if preferred in probers:
        return probers[preferred]()
    for name in ("su", "rish", "adb"):
        backend = probers[name]()
        if backend is not None:
            return backend
    return None


def detect_roblox_packages(backend: ShellBackend) -> list[str]:
    """Quét toàn bộ package Roblox (bản gốc, VNG, clone) đang cài trên máy."""
    res = backend.run("pm list packages", timeout=15)
    if not res.ok:
        return []
    pkgs: list[str] = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line.startswith("package:"):
            continue
        pkg = line[len("package:") :].strip()
        if is_valid_package(pkg) and ROBLOX_PKG_HINT_RE.search(pkg):
            pkgs.append(pkg)
    return sorted(set(pkgs))


def is_package_installed(backend: ShellBackend, pkg: str) -> bool:
    if not is_valid_package(pkg):
        return False
    res = backend.run(f"pm path {shlex.quote(pkg)}", timeout=10)
    return res.ok and "package:" in res.stdout


def get_screen_size(backend: ShellBackend) -> tuple[int, int]:
    """Đọc độ phân giải màn hình hiện tại qua wm size."""
    res = backend.run("wm size", timeout=8)
    override_m = re.search(r"Override size:\s*(\d+)x(\d+)", res.stdout)
    phys_m = re.search(r"Physical size:\s*(\d+)x(\d+)", res.stdout)
    match = override_m or phys_m
    if match:
        return int(match.group(1)), int(match.group(2))
    return 720, 1280


def compute_tile_bounds(count: int, width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Tính tọa độ (left, top, right, bottom) chia đều màn hình cho N tab Freeform."""
    if count <= 0:
        return []
    top_pad = max(36, int(height * 0.04))
    bottom_pad = max(36, int(height * 0.04))
    gap = 8
    usable_h = max(200, height - top_pad - bottom_pad)
    usable_w = max(200, width - gap * 2)

    if count == 1:
        return [(gap, top_pad, width - gap, top_pad + usable_h)]

    is_landscape = width >= height
    if count == 2:
        if is_landscape:
            half_w = (usable_w - gap) // 2
            return [
                (gap, top_pad, gap + half_w, top_pad + usable_h),
                (gap * 2 + half_w, top_pad, width - gap, top_pad + usable_h),
            ]
        half_h = (usable_h - gap) // 2
        return [
            (gap, top_pad, width - gap, top_pad + half_h),
            (gap, top_pad + half_h + gap, width - gap, top_pad + usable_h),
        ]

    if count == 3:
        if is_landscape:
            col_w = (usable_w - gap * 2) // 3
            return [
                (gap + i * (col_w + gap), top_pad, gap + i * (col_w + gap) + col_w, top_pad + usable_h)
                for i in range(3)
            ]
        half_w = (usable_w - gap) // 2
        half_h = (usable_h - gap) // 2
        return [
            (gap, top_pad, gap + half_w, top_pad + half_h),
            (gap * 2 + half_w, top_pad, width - gap, top_pad + half_h),
            (gap, top_pad + half_h + gap, width - gap, top_pad + usable_h),
        ]

    cols = 2 if not is_landscape else (3 if count > 4 else 2)
    rows = (count + cols - 1) // cols
    cell_w = (usable_w - gap * (cols - 1)) // cols
    cell_h = (usable_h - gap * (rows - 1)) // rows
    boxes: list[tuple[int, int, int, int]] = []
    for idx in range(count):
        r = idx // cols
        c = idx % cols
        left = gap + c * (cell_w + gap)
        top = top_pad + r * (cell_h + gap)
        boxes.append((left, top, left + cell_w, top + cell_h))
    return boxes


def parse_runtime_snapshot(output: str, packages: list[str]) -> dict[str, TabHealth]:
    """Phân tích output gộp (pidof, ps, focus, window, activities) thành trạng thái từng tab."""
    pidof_alive: dict[str, bool] = {pkg: False for pkg in packages}
    ps_names: set[str] = set()
    focus_lines: list[str] = []
    window_lines: list[str] = []
    activity_lines: list[str] = []

    section = "PIDOF"
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line == "---PS---":
            section = "PS"
            continue
        if line == "---FOCUS---":
            section = "FOCUS"
            continue
        if line == "---WINDOWS---":
            section = "WINDOWS"
            continue
        if line == "---ACTIVITIES---":
            section = "ACTIVITIES"
            continue

        if section == "PIDOF" and line.startswith("PIDOF:") and "=" in line:
            pkg_part, pid_part = line[len("PIDOF:") :].split("=", 1)
            if pkg_part in pidof_alive and pid_part.strip():
                pidof_alive[pkg_part] = True
        elif section == "PS" and line:
            ps_names.add(line)
        elif section == "FOCUS" and line:
            focus_lines.append(line)
        elif section == "WINDOWS" and line:
            window_lines.append(line)
        elif section == "ACTIVITIES" and line:
            activity_lines.append(line)

    focus_blob = "\n".join(focus_lines)

    # Phân tích Task / ActivityRecord từ dumpsys activity activities
    has_task: dict[str, bool] = {pkg: False for pkg in packages}
    visible_map: dict[str, bool] = {pkg: False for pkg in packages}
    task_ids: dict[str, Optional[int]] = {pkg: None for pkg in packages}

    current_task_pkgs: set[str] = set()
    current_task_id: Optional[int] = None
    for line in activity_lines:
        if "Task{" in line or "TaskRecord{" in line:
            tid_m = re.search(r"#(\d+)", line) or re.search(r"taskId=(\d+)", line)
            current_task_id = int(tid_m.group(1)) if tid_m else None
            current_task_pkgs = {pkg for pkg in packages if _pkg_in_text(pkg, line)}
            for pkg in current_task_pkgs:
                has_task[pkg] = True
                if current_task_id is not None and task_ids[pkg] is None:
                    task_ids[pkg] = current_task_id
                if "visible=true" in line or "mVisibleRequested=true" in line:
                    visible_map[pkg] = True

        for pkg in packages:
            if _pkg_in_text(pkg, line):
                if "finishing=true" not in line and "destroyed=true" not in line:
                    has_task[pkg] = True
                t_m = re.search(r"\bt(\d+)\b", line) or re.search(r"#(\d+)", line)
                if t_m and task_ids[pkg] is None:
                    task_ids[pkg] = int(t_m.group(1))
                if "visible=true" in line or "state=RESUMED" in line or "mResumedActivity" in line or "topResumedActivity" in line:
                    visible_map[pkg] = True

        if current_task_pkgs and ("visible=true" in line or "mVisibleRequested=true" in line):
            for pkg in current_task_pkgs:
                visible_map[pkg] = True

    # Kiểm tra crash/ANR dialog gắn với từng package
    crashed_map: dict[str, bool] = {pkg: False for pkg in packages}
    for i, wline in enumerate(window_lines):
        if "Application Error" in wline or "Application Not Responding" in wline or "Not Responding" in wline:
            neighborhood = "\n".join(window_lines[max(0, i - 2) : min(len(window_lines), i + 4)])
            matched = [pkg for pkg in packages if _pkg_in_text(pkg, neighborhood) or _pkg_in_text(pkg, focus_blob)]
            if matched:
                for pkg in matched:
                    crashed_map[pkg] = True

    result: dict[str, TabHealth] = {}
    for pkg in packages:
        in_ps = any(_pkg_in_text(pkg, line) for line in ps_names)
        alive = pidof_alive[pkg] or in_ps
        focused = _pkg_in_text(pkg, focus_blob)
        if not visible_map[pkg] and any(_pkg_in_text(pkg, wl) and "isVisible=true" in wl for wl in window_lines):
            visible_map[pkg] = True
        result[pkg] = TabHealth(
            package=pkg,
            alive=alive,
            has_task=has_task[pkg],
            visible=visible_map[pkg] or focused,
            focused=focused,
            crashed_dialog=crashed_map[pkg],
            task_id=task_ids[pkg],
        )
    return result


def collect_runtime_snapshot(
    backend: ShellBackend,
    packages: list[str],
    watch_mode: str = "multiwindow",
) -> dict[str, TabHealth]:
    """Thu thập trạng thái toàn bộ các tab trong 1 lần gọi shell duy nhất."""
    if not packages:
        return {}
    valid_pkgs = [p for p in packages if is_valid_package(p)]
    if not valid_pkgs:
        return {}

    quoted_pkgs = " ".join(shlex.quote(p) for p in valid_pkgs)
    pkg_regex = "|".join(re.escape(p) for p in valid_pkgs)

    parts = [
        f"for p in {quoted_pkgs}; do printf 'PIDOF:%s=%s\\n' \"$p\" \"$(pidof \"$p\" 2>/dev/null)\"; done",
        "echo '---PS---'",
        "ps -A -o PID,NAME 2>/dev/null || ps -e -o PID,NAME 2>/dev/null || ps 2>/dev/null",
    ]
    if watch_mode in ("multiwindow", "foreground"):
        parts.extend(
            [
                "echo '---FOCUS---'",
                "dumpsys window displays 2>/dev/null | grep -E 'mCurrentFocus|mFocusedApp' | head -n 8",
                "echo '---WINDOWS---'",
                f"dumpsys window windows 2>/dev/null | grep -E 'Window #|Application Error|Application Not Responding|Not Responding|isVisible|{pkg_regex}' | head -n 80",
                "echo '---ACTIVITIES---'",
                f"dumpsys activity activities 2>/dev/null | grep -E 'Task\\{{|TaskRecord\\{{|ActivityRecord\\{{|topResumedActivity|mResumedActivity|visible=|mVisibleRequested=|state=|taskId=|{pkg_regex}' | head -n 160",
            ]
        )

    res = backend.run("; ".join(parts), timeout=20)
    return parse_runtime_snapshot(res.stdout, valid_pkgs)


def wake_screen_if_off(backend: ShellBackend) -> None:
    res = backend.run(
        "dumpsys power 2>/dev/null | grep -E 'Display Power: state=OFF|mWakefulness=Asleep|mWakefulness=Dozing' >/dev/null && input keyevent KEYCODE_WAKEUP",
        timeout=8,
    )
    _ = res


def enable_freeform_settings(backend: ShellBackend, packages: Optional[list[str]] = None) -> dict[str, object]:
    """Bật các cờ Freeform / Multi-Window có sẵn của Android để mở nhiều tab giống máy tính."""
    cmds = [
        "settings put global enable_freeform_support 1",
        "settings put global force_resizable_activities 1",
        "settings put secure force_resizable_activities 1",
        "settings put global enable_non_resizable_multi_window 1",
        "settings put global development_enable_freeform_windows_support 1",
    ]
    applied = 0
    errors: list[str] = []
    for cmd in cmds:
        res = backend.run(cmd, timeout=8)
        if res.ok:
            applied += 1
        elif res.stderr.strip():
            errors.append(res.stderr.strip())

    resized_pkgs: list[str] = []
    for pkg in packages or []:
        if not is_valid_package(pkg):
            continue
        res = backend.run(f"am compat enable FORCE_RESIZE_APP {shlex.quote(pkg)} 2>/dev/null || true", timeout=8)
        if res.ok:
            resized_pkgs.append(pkg)

    check_res = backend.run(
        "printf 'freeform=%s\\nresizable_global=%s\\nnon_resizable_mw=%s\\n' "
        "\"$(settings get global enable_freeform_support 2>/dev/null)\" "
        "\"$(settings get global force_resizable_activities 2>/dev/null)\" "
        "\"$(settings get global enable_non_resizable_multi_window 2>/dev/null)\"",
        timeout=8,
    )
    return {
        "applied_count": applied,
        "errors": errors,
        "compat_pkgs": resized_pkgs,
        "current": check_res.stdout.strip(),
    }


def launch_tab(
    backend: ShellBackend,
    pkg: str,
    uri: str,
    *,
    freeform: bool = True,
    force_stop: bool = True,
    relaunch_delay: float = 4.0,
    keep_screen_awake: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[bool, str]:
    """Khởi chạy hoặc mở lại 1 tab Roblox cụ thể kèm fallback nếu ROM không hỗ trợ cờ Freeform."""
    if not is_valid_package(pkg):
        return False, f"Package không hợp lệ: {pkg}"

    if keep_screen_awake:
        wake_screen_if_off(backend)

    q_pkg = shlex.quote(pkg)
    q_uri = shlex.quote(uri)

    if force_stop:
        backend.run(f"am force-stop {q_pkg}", timeout=10)
        if relaunch_delay > 0:
            sleep_fn(relaunch_delay)

    def _run_am_start(use_freeform: bool) -> CmdResult:
        mode_flag = "--windowingMode 5 " if use_freeform else ""
        cmd = f"am start {mode_flag}-a android.intent.action.VIEW -d {q_uri} -p {q_pkg}"
        return backend.run(cmd, timeout=15)

    res = _run_am_start(freeform)
    combined = f"{res.stdout}\n{res.stderr}"

    if freeform and (not res.ok or "Unknown option" in combined or "windowingMode" in combined):
        res = _run_am_start(False)
        combined = f"{res.stdout}\n{res.stderr}"

    if "unable to resolve Intent" in combined or "Error: Activity not started" in combined:
        # Fallback: mở launcher activity của bản clone trước rồi mới gửi deep link
        mode_flag = "--windowingMode 5 " if freeform else ""
        launch_res = backend.run(
            f"monkey -p {q_pkg} -c android.intent.category.LAUNCHER 1 2>/dev/null || "
            f"am start {mode_flag}-p {q_pkg}",
            timeout=12,
        )
        if not launch_res.ok and freeform:
            backend.run(f"monkey -p {q_pkg} -c android.intent.category.LAUNCHER 1", timeout=12)
        sleep_fn(3.0)
        res = _run_am_start(freeform)
        combined = f"{res.stdout}\n{res.stderr}"

    if res.ok and "Error:" not in combined:
        return True, "OK"
    return False, (combined.strip() or f"exit={res.returncode}")


def tile_windows(backend: ShellBackend, packages: list[str]) -> dict[str, bool]:
    """Sắp xếp các tab Freeform đang mở thành lưới cửa sổ giống máy tính."""
    valid_pkgs = [p for p in packages if is_valid_package(p)]
    if not valid_pkgs:
        return {}
    width, height = get_screen_size(backend)
    bounds = compute_tile_bounds(len(valid_pkgs), width, height)
    snapshot = collect_runtime_snapshot(backend, valid_pkgs, watch_mode="multiwindow")

    results: dict[str, bool] = {}
    for pkg, box in zip(valid_pkgs, bounds):
        health = snapshot.get(pkg)
        if not health or health.task_id is None:
            results[pkg] = False
            continue
        left, top, right, bottom = box
        tid = health.task_id
        res = backend.run(
            f"am task resize {tid} {left} {top} {right} {bottom} 2>/dev/null || "
            f"cmd activity task resize {tid} {left} {top} {right} {bottom} 2>/dev/null",
            timeout=8,
        )
        results[pkg] = res.ok
    return results


def should_relaunch_tab(
    health: Optional[TabHealth],
    state: TabRuntimeState,
    cfg: dict,
    now_ts: float,
) -> tuple[bool, str]:
    """Quyết định có cần mở lại tab hay không dựa trên chế độ theo dõi, grace period & lịch hẹn."""
    if now_ts < state.backoff_until:
        return False, "backoff"

    grace = cfg["launch_grace"]
    if state.last_launch_ts > 0 and (now_ts - state.last_launch_ts) < grace:
        return False, "grace"

    if health is None:
        return True, "no_snapshot"
    if health.crashed_dialog:
        return True, "crash_dialog"
    if not health.alive:
        return True, "process_dead"

    mode = cfg["watch_mode"]
    if mode == "multiwindow" and not health.has_task:
        return True, "task_closed"
    if mode == "foreground" and not (health.focused or health.visible):
        return True, "left_foreground"

    rejoin_min = cfg["rejoin_interval_min"]
    if rejoin_min > 0 and state.last_launch_ts > 0:
        if (now_ts - state.last_launch_ts) >= (rejoin_min * 60):
            return True, "scheduled_refresh"

    return False, "ok"


class Logger:
    def __init__(self, log_file: Path = LOG_FILE, quiet: bool = False, max_lines: int = 1500) -> None:
        self.log_file = log_file
        self.quiet = quiet
        self.max_lines = max_lines
        self._writes = 0

    def log(self, level: str, msg: str) -> None:
        line = f"[{now_str()}] [{level}] {msg}"
        if not self.quiet:
            print(line, flush=True)
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self._writes += 1
            if self._writes % 50 == 0:
                self._trim()
        except OSError:
            pass

    def _trim(self) -> None:
        try:
            lines = self.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) > self.max_lines:
                kept = lines[-self.max_lines :]
                self.log_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
        except OSError:
            pass


class TabMonitor:
    """Bộ theo dõi & tự mở lại đồng thời nhiều tab Roblox."""

    def __init__(
        self,
        backend: ShellBackend,
        cfg: dict,
        logger: Logger,
        *,
        time_fn: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
        status_path: Path = STATUS_FILE,
    ) -> None:
        self.backend = backend
        self.cfg = normalize_config(cfg)
        self.logger = logger
        self.time_fn = time_fn
        self.sleep_fn = sleep_fn
        self.status_path = status_path
        self.running = True
        self.states: dict[str, TabRuntimeState] = {}
        self._wake_lock_held = False

        for tab in self.enabled_tabs():
            self.states[tab["package"]] = TabRuntimeState(status="STARTING")

    def enabled_tabs(self) -> list[dict]:
        return [t for t in self.cfg.get("tabs", []) if t.get("enabled", True)]

    def acquire_wake_lock(self) -> None:
        if not self.cfg.get("use_wake_lock", True):
            return
        if shutil.which("termux-wake-lock"):
            try:
                subprocess.run(["termux-wake-lock"], capture_output=True, timeout=5)
                self._wake_lock_held = True
            except OSError:
                pass

    def release_wake_lock(self) -> None:
        if self._wake_lock_held and shutil.which("termux-wake-unlock"):
            try:
                subprocess.run(["termux-wake-unlock"], capture_output=True, timeout=5)
            except OSError:
                pass
        self._wake_lock_held = False

    def launch_all_initial(self) -> None:
        tabs = self.enabled_tabs()
        if not tabs:
            return
        now_ts = self.time_fn()
        snapshot = collect_runtime_snapshot(
            self.backend, [t["package"] for t in tabs], watch_mode=self.cfg["watch_mode"]
        )
        launched_any = False
        for idx, tab in enumerate(tabs):
            pkg = tab["package"]
            state = self.states.setdefault(pkg, TabRuntimeState())
            health = snapshot.get(pkg)
            if health and health.alive and not health.crashed_dialog:
                state.status = "ALIVE"
                state.last_launch_ts = now_ts
                self.logger.log("INFO", f"Tab [{tab['label']}] ({pkg}) đang chạy sẵn, giữ nguyên.")
                continue

            if launched_any and self.cfg["stagger_delay"] > 0:
                self.sleep_fn(self.cfg["stagger_delay"])
            game_spec = get_tab_game(tab, self.cfg)
            uri = build_launch_uri(game_spec, self.cfg["deep_link_format"])
            self.logger.log("INFO", f"Mở tab {idx + 1}/{len(tabs)} [{tab['label']}] -> {game_spec['name']}")
            ok, msg = launch_tab(
                self.backend,
                pkg,
                uri,
                freeform=self.cfg["freeform_mode"],
                force_stop=self.cfg["force_stop_on_relaunch"],
                relaunch_delay=float(self.cfg["relaunch_delay"]),
                keep_screen_awake=self.cfg["keep_screen_awake"],
                sleep_fn=self.sleep_fn,
            )
            now_after = self.time_fn()
            state.last_launch_ts = now_after
            state.last_relaunch_at = now_str()
            state.relaunch_count += 1
            state.status = "LAUNCHED" if ok else "ERROR"
            state.last_reason = "initial_launch" if ok else msg
            launched_any = True

        if launched_any and self.cfg["freeform_mode"] and self.cfg["auto_tile_windows"]:
            self.sleep_fn(2.0)
            tile_windows(self.backend, [t["package"] for t in tabs])
        self.write_status()

    def run_once(self) -> dict[str, str]:
        tabs = self.enabled_tabs()
        if not tabs:
            return {}
        pkgs = [t["package"] for t in tabs]
        snapshot = collect_runtime_snapshot(self.backend, pkgs, watch_mode=self.cfg["watch_mode"])
        now_ts = self.time_fn()
        actions: dict[str, str] = {}
        relaunched_any = False

        for tab in tabs:
            pkg = tab["package"]
            state = self.states.setdefault(pkg, TabRuntimeState())
            state.last_check_ts = now_ts
            health = snapshot.get(pkg)
            need_relaunch, reason = should_relaunch_tab(health, state, self.cfg, now_ts)

            if not need_relaunch:
                if reason == "ok":
                    state.status = "ALIVE"
                elif reason == "backoff":
                    state.status = "BACKOFF"
                elif reason == "grace":
                    state.status = "GRACE"
                actions[pkg] = reason
                continue

            # Kiểm tra crash loop cho riêng tab này (không ảnh hưởng các tab khác)
            if reason != "scheduled_refresh":
                window = self.cfg["crash_loop_window"]
                state.crash_timestamps = [ts for ts in state.crash_timestamps if (now_ts - ts) <= window]
                state.crash_timestamps.append(now_ts)
                if len(state.crash_timestamps) >= self.cfg["crash_loop_threshold"]:
                    backoff = self.cfg["crash_loop_backoff"]
                    state.backoff_until = now_ts + backoff
                    state.status = "BACKOFF"
                    state.last_reason = f"crash_loop({reason})"
                    self.logger.log(
                        "WARN",
                        f"Tab [{tab['label']}] ({pkg}) văng {len(state.crash_timestamps)} lần liên tiếp -> tạm nghỉ {backoff}s.",
                    )
                    actions[pkg] = "backoff_triggered"
                    continue

            if relaunched_any and self.cfg["stagger_delay"] > 0:
                self.sleep_fn(self.cfg["stagger_delay"])

            game_spec = get_tab_game(tab, self.cfg)
            uri = build_launch_uri(game_spec, self.cfg["deep_link_format"])
            self.logger.log(
                "WARN",
                f"Phát hiện [{tab['label']}] ({pkg}) gặp '{reason}' -> vô lại game: {game_spec['name']}",
            )
            ok, msg = launch_tab(
                self.backend,
                pkg,
                uri,
                freeform=self.cfg["freeform_mode"],
                force_stop=self.cfg["force_stop_on_relaunch"],
                relaunch_delay=float(self.cfg["relaunch_delay"]),
                keep_screen_awake=self.cfg["keep_screen_awake"],
                sleep_fn=self.sleep_fn,
            )
            after_ts = self.time_fn()
            state.last_launch_ts = after_ts
            state.last_relaunch_at = now_str()
            state.relaunch_count += 1
            state.status = "RELAUNCHED" if ok else "ERROR"
            state.last_reason = reason if ok else f"{reason}: {msg}"
            actions[pkg] = f"relaunch:{reason}" if ok else f"error:{msg}"
            relaunched_any = True

        if relaunched_any and self.cfg["freeform_mode"] and self.cfg["auto_tile_windows"]:
            self.sleep_fn(1.5)
            tile_windows(self.backend, pkgs)

        self.write_status()
        return actions

    def write_status(self) -> None:
        payload = {
            "updated_at": now_str(),
            "pid": os.getpid(),
            "backend": self.backend.mode,
            "watch_mode": self.cfg["watch_mode"],
            "freeform_mode": self.cfg["freeform_mode"],
            "tabs": [],
        }
        for tab in self.enabled_tabs():
            pkg = tab["package"]
            st = self.states.get(pkg, TabRuntimeState())
            game = get_tab_game(tab, self.cfg)
            payload["tabs"].append(
                {
                    "package": pkg,
                    "label": tab["label"],
                    "game_name": game["name"],
                    "place_id": game["place_id"],
                    "status": st.status,
                    "relaunch_count": st.relaunch_count,
                    "last_reason": st.last_reason,
                    "last_relaunch_at": st.last_relaunch_at,
                }
            )
        try:
            self.status_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def run_forever(self, launch_on_start: bool = True) -> None:
        self.acquire_wake_lock()
        try:
            if launch_on_start:
                self.launch_all_initial()
            interval = self.cfg["check_interval"]
            self.logger.log(
                "INFO",
                f"Đang theo dõi {len(self.enabled_tabs())} tab (chu kỳ {interval}s, chế độ '{self.cfg['watch_mode']}', quyền '{self.backend.mode}').",
            )
            while self.running:
                self.sleep_fn(interval)
                if not self.running:
                    break
                self.run_once()
        finally:
            self.release_wake_lock()
            self.logger.log("INFO", "Đã dừng trình theo dõi Auto-Rejoin.")


# --- Giao diện chọn game & cài đặt tương tác ---


def print_games_menu(catalog: list[dict[str, str]]) -> None:
    print("\n=== DANH SÁCH GAME ROBLOX PHỔ BIẾN ===")
    for idx, game in enumerate(catalog, 1):
        print(f"  {idx:2d}. {game['name']:<28} (ID: {game['place_id']}) [{game['category']}]")
    print("------------------------------------------")
    print("  • Nhập SỐ THỨ TỰ (1..N) hoặc nhập thẳng Place ID / dán link Roblox / gõ tên game.")


def prompt_choose_game(catalog: list[dict[str, str]], title: str = "Chọn game") -> dict[str, str]:
    print_games_menu(catalog)
    while True:
        raw = input(f"{title}: ").strip()
        parsed = parse_game_input(raw, catalog)
        if not parsed:
            print("  [!] Không nhận diện được game/link. Hãy nhập số thứ tự, Place ID (số), hoặc link https://www.roblox.com/games/...")
            continue
        if not parsed["share_url"] and not parsed["private_server_code"]:
            vip = input("  Mã/Link Server VIP (Enter nếu vào server thường Public): ").strip()
            if vip:
                vip_parsed = parse_game_input(vip, catalog)
                if vip_parsed and vip_parsed["private_server_code"]:
                    parsed["private_server_code"] = vip_parsed["private_server_code"]
                elif vip_parsed and vip_parsed["share_url"]:
                    parsed = vip_parsed
                elif LINK_CODE_RE.match(vip):
                    parsed["private_server_code"] = vip
                else:
                    print("  [!] Không đọc được mã VIP, dùng server Public.")
        print(f"  -> Đã chọn: {parsed['name']} (Place ID: {parsed['place_id'] or 'Share Link'})")
        return parsed


def interactive_setup(cfg: dict, backend: Optional[ShellBackend]) -> dict:
    print("\n====================================================")
    print(f"  ROBLOX MULTI-TAB AUTO-REJOIN v{VERSION} - CÀI ĐẶT")
    print("====================================================")

    detected_pkgs = detect_roblox_packages(backend) if backend else []
    existing_map = {t["package"]: t for t in cfg.get("tabs", [])}

    print("\n1) Chọn các tab Roblox muốn chạy cùng lúc:")
    if detected_pkgs:
        print("  Các bản Roblox tìm thấy trên máy:")
        for idx, pkg in enumerate(detected_pkgs, 1):
            print(f"    [{idx}] {pkg}")
        sel = input("  Nhập các số muốn bật (vd: 1,2,3 hoặc 'all' để chọn hết) [all]: ").strip()
        if not sel or sel.lower() == "all":
            chosen_pkgs = list(detected_pkgs)
        else:
            chosen_pkgs = []
            for token in re.split(r"[\s,]+", sel):
                if token.isdigit():
                    i = int(token)
                    if 1 <= i <= len(detected_pkgs) and detected_pkgs[i - 1] not in chosen_pkgs:
                        chosen_pkgs.append(detected_pkgs[i - 1])
    else:
        print("  (Chưa tìm thấy package Roblox tự động hoặc chưa kết nối được Root/Shizuku.)")
        chosen_pkgs = list(existing_map.keys())

    extra = input("  Thêm package clone khác ngoài danh sách (cách nhau dấu phẩy, Enter bỏ qua): ").strip()
    if extra:
        for pkg in re.split(r"[\s,]+", extra):
            pkg = pkg.strip()
            if is_valid_package(pkg) and pkg not in chosen_pkgs:
                chosen_pkgs.append(pkg)
            elif pkg:
                print(f"  [!] Bỏ qua package không hợp lệ: {pkg}")

    if not chosen_pkgs:
        chosen_pkgs = ["com.roblox.client"]
        print("  -> Dùng mặc định: com.roblox.client")

    catalog = load_games_catalog(cfg)
    print("\n2) Cách gán game cho các tab:")
    print("  [1] Tất cả tab vào chung 1 game / 1 server")
    print("  [2] Chọn riêng game / link VIP cho từng tab")
    assign_mode = input("  Chọn [1/2] (mặc định 1): ").strip()

    tabs: list[dict] = []
    if assign_mode == "2":
        for idx, pkg in enumerate(chosen_pkgs, 1):
            label = input(f"\n  Tên gợi nhớ cho Tab {idx} ({pkg}) [Tab {idx}]: ").strip() or f"Tab {idx}"
            game = prompt_choose_game(catalog, f"  Chọn game cho {label}")
            tabs.append({"package": pkg, "label": label, "enabled": True, "game_override": game})
        cfg["shared_game"] = tabs[0]["game_override"]
    else:
        shared_game = prompt_choose_game(catalog, "Chọn game chung cho tất cả tab")
        cfg["shared_game"] = shared_game
        for idx, pkg in enumerate(chosen_pkgs, 1):
            default_label = existing_map.get(pkg, {}).get("label") or f"Tab {idx}"
            tabs.append({"package": pkg, "label": default_label, "enabled": True, "game_override": None})

    cfg["tabs"] = tabs

    print("\n3) Tùy chọn đa cửa sổ giống máy tính (Freeform Multi-Window):")
    ff = input("  Bật mở tab dạng cửa sổ nổi Freeform & tự chia khung màn hình? [Y/n]: ").strip().lower()
    cfg["freeform_mode"] = ff not in ("n", "no", "0")
    cfg["auto_tile_windows"] = cfg["freeform_mode"]

    print("\n4) Chế độ phát hiện văng game:")
    print("  [1] multiwindow - Phát hiện cả khi mất tiến trình, bảng crash hoặc đóng task (Khuyên dùng nhiều tab)")
    print("  [2] process     - Chỉ mở lại khi tiến trình tắt hẳn hoặc có bảng crash")
    wm = input("  Chọn [1/2] (mặc định 1): ").strip()
    cfg["watch_mode"] = "process" if wm == "2" else "multiwindow"

    interval_raw = input("  Chu kỳ kiểm tra (giây, khuyên dùng 8-15s) [10]: ").strip()
    if interval_raw:
        cfg["check_interval"] = sanitize_pos_int(interval_raw, 10, minimum=2, maximum=3600)

    save_config(cfg)
    print(f"\n[OK] Đã lưu cấu hình {len(tabs)} tab vào {CONFIG_FILE}")
    return cfg


def interactive_switch_game(cfg: dict) -> dict:
    catalog = load_games_catalog(cfg)
    tabs = cfg.get("tabs", [])
    if len(tabs) > 1:
        print("\nCác tab hiện có:")
        print("  [0] Đổi game CHUNG cho TẤT CẢ các tab")
        for idx, tab in enumerate(tabs, 1):
            g = get_tab_game(tab, cfg)
            print(f"  [{idx}] {tab['label']} ({tab['package']}) -> {g['name']}")
        choice = input("Chọn phạm vi đổi game [0]: ").strip() or "0"
    else:
        choice = "0"

    if choice == "0" or not choice.isdigit() or int(choice) < 1 or int(choice) > len(tabs):
        game = prompt_choose_game(catalog, "Chọn game mới cho tất cả tab")
        cfg["shared_game"] = game
        for tab in tabs:
            tab["game_override"] = None
    else:
        target = tabs[int(choice) - 1]
        game = prompt_choose_game(catalog, f"Chọn game mới cho {target['label']}")
        target["game_override"] = game

    # Lưu game mới vào custom_games nếu chưa có trong catalog
    if game.get("place_id") and not any(g["place_id"] == game["place_id"] for g in catalog):
        cfg.setdefault("custom_games", []).append({"name": game["name"], "place_id": game["place_id"]})

    save_config(cfg)
    print(f"[OK] Đã cập nhật game thành công trong {CONFIG_FILE}")
    return cfg


# --- Quản lý tiến trình nền (daemon) ---


def read_running_pid(pid_file: Path = PID_FILE) -> Optional[int]:
    if not pid_file.is_file():
        return None
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def cmd_daemon(args: argparse.Namespace) -> int:
    existing = read_running_pid()
    if existing:
        print(f"Auto-Rejoin đang chạy sẵn (PID={existing}). Dùng 'stop' trước nếu muốn chạy lại.")
        return 0
    cfg = load_config()
    if not cfg.get("tabs"):
        print("Chưa cấu hình tab Roblox nào. Hãy chạy: python3 roblox_rejoin.py setup")
        return 1
    backend = detect_backend(cfg["backend"])
    if backend is None:
        print("Không tìm thấy quyền Root (su), Shizuku (rish) hoặc ADB.")
        return 1

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_fh = LOG_FILE.open("a", encoding="utf-8")
    cmd = [sys.executable, str(Path(__file__).resolve()), "start", "--quiet"]
    if args.no_initial_launch:
        cmd.append("--no-initial-launch")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            start_new_session=True,
        )
    finally:
        log_fh.close()
    PID_FILE.write_text(f"{proc.pid}\n", encoding="utf-8")
    print(f"[OK] Đã bật Auto-Rejoin chạy nền (PID={proc.pid}).")
    print(f"     Xem trạng thái: python3 {Path(__file__).name} status")
    print(f"     Xem nhật ký:    python3 {Path(__file__).name} logs -f")
    return 0


def cmd_stop(_: argparse.Namespace) -> int:
    pid = read_running_pid()
    if not pid:
        PID_FILE.unlink(missing_ok=True)
        print("Auto-Rejoin hiện không chạy.")
        return 0
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            time.sleep(0.2)
            try:
                os.kill(pid, 0)
            except OSError:
                break
        else:
            os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    PID_FILE.unlink(missing_ok=True)
    print(f"[OK] Đã dừng Auto-Rejoin (PID={pid}).")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    pid = read_running_pid()
    cfg = load_config()
    print(f"Trạng thái daemon: {'ĐANG CHẠY (PID=' + str(pid) + ')' if pid else 'ĐÃ TẮT'}")
    print(f"Chế độ theo dõi:  {cfg['watch_mode']} | Freeform PC: {'BẬT' if cfg['freeform_mode'] else 'TẮT'}")

    if STATUS_FILE.is_file():
        try:
            st = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            print(f"Cập nhật lúc:      {st.get('updated_at', '?')} (quyền: {st.get('backend', '?')})")
            print("\nChi tiết từng tab:")
            for item in st.get("tabs", []):
                print(
                    f"  • {item['label']} ({item['package']}): {item['status']} | "
                    f"Game: {item['game_name']} | Rejoin: {item['relaunch_count']} lần"
                    + (f" | Lý do cuối: {item['last_reason']}" if item.get("last_reason") else "")
                )
            return 0
        except (OSError, json.JSONDecodeError):
            pass

    print("\nDanh sách tab trong cấu hình:")
    for tab in cfg.get("tabs", []):
        g = get_tab_game(tab, cfg)
        mark = "BẬT" if tab.get("enabled", True) else "TẮT"
        print(f"  • [{mark}] {tab['label']} ({tab['package']}) -> {g['name']}")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    if not LOG_FILE.is_file():
        print("Chưa có file log nào.")
        return 0
    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in lines[-args.lines :]:
        print(line)
    if not args.follow:
        return 0
    try:
        with LOG_FILE.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(0, os.SEEK_END)
            while True:
                chunk = fh.readline()
                if chunk:
                    print(chunk, end="", flush=True)
                else:
                    time.sleep(0.5)
    except KeyboardInterrupt:
        return 0


def cmd_check(_: argparse.Namespace) -> int:
    cfg = load_config()
    backend = detect_backend(cfg["backend"])
    if backend is None:
        print("[LỖI] Không tìm thấy quyền Root (su), Shizuku (rish) hoặc ADB.")
        print("      Trên Cloud Phone (UgPhone/Redfinger/...), hãy bật Root trong cài đặt máy rồi thử lại.")
        return 1

    print(f"[OK] Quyền điều khiển: {backend.mode}")
    w, h = get_screen_size(backend)
    print(f"[OK] Độ phân giải màn hình: {w}x{h}")

    pkgs = detect_roblox_packages(backend)
    print(f"[OK] Tìm thấy {len(pkgs)} app Roblox:")
    for pkg in pkgs:
        print(f"     - {pkg}")

    res = backend.run(
        "printf 'enable_freeform_support=%s\\nforce_resizable_activities=%s\\nenable_non_resizable_multi_window=%s\\n' "
        "\"$(settings get global enable_freeform_support 2>/dev/null)\" "
        "\"$(settings get global force_resizable_activities 2>/dev/null)\" "
        "\"$(settings get global enable_non_resizable_multi_window 2>/dev/null)\"",
        timeout=8,
    )
    print("[INFO] Trạng thái Freeform Android:")
    for line in res.stdout.splitlines():
        print(f"     {line}")
    return 0


def cmd_setup_freeform(_: argparse.Namespace) -> int:
    cfg = load_config()
    backend = detect_backend(cfg["backend"])
    if backend is None:
        print("[LỖI] Cần Root (su), Shizuku (rish) hoặc ADB để bật Freeform Android.")
        return 1
    pkgs = detect_roblox_packages(backend)
    for tab in cfg.get("tabs", []):
        if tab["package"] not in pkgs:
            pkgs.append(tab["package"])
    res = enable_freeform_settings(backend, pkgs)
    print(f"[OK] Đã áp dụng {res['applied_count']}/5 thiết lập Freeform / Multi-Window.")
    if res["compat_pkgs"]:
        print(f"[OK] Đã bật FORCE_RESIZE_APP cho: {', '.join(res['compat_pkgs'])}")
    print("Giá trị hiện tại:")
    print(res["current"])
    print("\nLưu ý: Trên một số Cloud Phone, cần khởi động lại (Reboot) Cloud Phone 1 lần để SystemUI nhận chế độ Freeform.")
    return 0


def cmd_launch_all(_: argparse.Namespace) -> int:
    cfg = load_config()
    if not cfg.get("tabs"):
        print("Chưa có tab nào trong config.json. Chạy 'setup' trước.")
        return 1
    backend = detect_backend(cfg["backend"])
    if backend is None:
        print("[LỖI] Không tìm thấy quyền su/rish/adb.")
        return 1
    logger = Logger(quiet=False)
    monitor = TabMonitor(backend, cfg, logger)
    monitor.launch_all_initial()
    return 0


def cmd_tile(_: argparse.Namespace) -> int:
    cfg = load_config()
    backend = detect_backend(cfg["backend"])
    if backend is None:
        print("[LỖI] Không tìm thấy quyền su/rish/adb.")
        return 1
    pkgs = [t["package"] for t in cfg.get("tabs", []) if t.get("enabled", True)]
    if not pkgs:
        pkgs = detect_roblox_packages(backend)
    results = tile_windows(backend, pkgs)
    for pkg, ok in results.items():
        print(f"  • {pkg}: {'Đã chia khung' if ok else 'ROM không hỗ trợ resize tự động hoặc app chưa mở'}")
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    cfg = load_config()
    if not cfg.get("tabs"):
        print("Chưa cấu hình tab Roblox nào. Đang mở trình cài đặt...")
        backend = detect_backend(cfg["backend"])
        cfg = interactive_setup(cfg, backend)
    backend = detect_backend(cfg["backend"])
    if backend is None:
        print("[LỖI] Không tìm thấy quyền Root (su), Shizuku (rish) hoặc ADB.")
        return 1

    PID_FILE.write_text(f"{os.getpid()}\n", encoding="utf-8")
    logger = Logger(quiet=args.quiet, max_lines=cfg["max_log_lines"])
    monitor = TabMonitor(backend, cfg, logger)

    def _handle_sig(_signum: int, _frame: object) -> None:
        monitor.running = False

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    try:
        monitor.run_forever(launch_on_start=not args.no_initial_launch)
    finally:
        if read_running_pid() == os.getpid():
            PID_FILE.unlink(missing_ok=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="roblox_rejoin.py",
        description="Auto-Rejoin nhiều tab Roblox cho Android / Cloud Phone",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("setup", help="Cài đặt chọn tab Roblox, chọn game & chế độ cửa sổ nổi")
    sub.add_parser("games", help="Đổi nhanh game / Server VIP cho các tab")
    sub.add_parser("check", help="Kiểm tra quyền Root/Shizuku/ADB và phát hiện các bản Roblox")
    sub.add_parser("setup-freeform", help="Bật chế độ đa cửa sổ Freeform giống máy tính cho Android")
    sub.add_parser("launch-all", help="Mở đồng loạt tất cả các tab đã cấu hình")
    sub.add_parser("tile", help="Chia lại vị trí cửa sổ các tab đang mở")

    p_start = sub.add_parser("start", help="Chạy theo dõi trực tiếp trên màn hình terminal")
    p_start.add_argument("--quiet", action="store_true", help="Không in ra stdout (chỉ ghi log)")
    p_start.add_argument("--no-initial-launch", action="store_true", help="Không tự mở app khi vừa bật monitor")

    p_daemon = sub.add_parser("daemon", help="Chạy ngầm 24/24 ở nền")
    p_daemon.add_argument("--no-initial-launch", action="store_true", help="Không tự mở app khi vừa bật daemon")

    sub.add_parser("status", help="Xem trạng thái hoạt động của từng tab")
    sub.add_parser("stop", help="Dừng tiến trình chạy ngầm")

    p_logs = sub.add_parser("logs", help="Xem nhật ký hoạt động")
    p_logs.add_argument("-n", "--lines", type=int, default=40, help="Số dòng cuối cần hiển thị")
    p_logs.add_argument("-f", "--follow", action="store_true", help="Theo dõi log theo thời gian thực")

    return parser


def interactive_launcher() -> int:
    """Menu nhanh khi người dùng chỉ chạy `python3 roblox_rejoin.py` không truyền tham số."""
    cfg = load_config()
    if not cfg.get("tabs"):
        backend = detect_backend(cfg["backend"])
        interactive_setup(cfg, backend)
        ans = input("\nBạn có muốn chạy Auto-Rejoin ngay bây giờ không? [Y/n]: ").strip().lower()
        if ans not in ("n", "no", "0"):
            return cmd_start(argparse.Namespace(quiet=False, no_initial_launch=False))
        return 0

    print("\n=== ROBLOX MULTI-TAB AUTO-REJOIN ===")
    print(f"Đang cấu hình {len([t for t in cfg['tabs'] if t.get('enabled', True)])} tab:")
    for idx, tab in enumerate(cfg["tabs"], 1):
        g = get_tab_game(tab, cfg)
        print(f"  • Tab {idx}: {tab['label']} ({tab['package']}) -> {g['name']}")
    print("\nChọn thao tác:")
    print("  [1] Bắt đầu Auto-Rejoin trực tiếp (start)")
    print("  [2] Chạy ngầm 24/24 (daemon)")
    print("  [3] Đổi nhanh game / Server VIP")
    print("  [4] Cài đặt lại danh sách tab (setup)")
    print("  [5] Bật Freeform đa cửa sổ giống PC (setup-freeform)")
    print("  [6] Xem trạng thái / Kiểm tra máy (status & check)")
    print("  [7] Dừng chạy ngầm (stop)")
    choice = input("Nhập số [1-7]: ").strip()
    ns = argparse.Namespace(quiet=False, no_initial_launch=False, lines=40, follow=False)
    dispatch = {
        "1": lambda: cmd_start(ns),
        "2": lambda: cmd_daemon(ns),
        "3": lambda: (interactive_switch_game(cfg), 0)[1],
        "4": lambda: (interactive_setup(cfg, detect_backend(cfg["backend"])), 0)[1],
        "5": lambda: cmd_setup_freeform(ns),
        "6": lambda: (cmd_check(ns), cmd_status(ns))[1],
        "7": lambda: cmd_stop(ns),
    }
    fn = dispatch.get(choice)
    if fn is None:
        print("Thoát.")
        return 0
    return fn()


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        return interactive_launcher()

    cfg = load_config()
    if args.command == "setup":
        interactive_setup(cfg, detect_backend(cfg["backend"]))
        return 0
    if args.command == "games":
        interactive_switch_game(cfg)
        return 0

    handlers = {
        "check": cmd_check,
        "setup-freeform": cmd_setup_freeform,
        "launch-all": cmd_launch_all,
        "tile": cmd_tile,
        "start": cmd_start,
        "daemon": cmd_daemon,
        "status": cmd_status,
        "logs": cmd_logs,
        "stop": cmd_stop,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
