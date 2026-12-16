"""Shared configuration, state, PipeWire device discovery, and desktop notification helpers."""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

HOME = Path.home()
STATE_DIR = HOME / ".local" / "state" / "meeting-rec"
SHARE_DIR = HOME / ".local" / "share" / "meeting-rec"
VENV_PYTHON = SHARE_DIR / "venv" / "bin" / "python"
CONFIG_PATH = STATE_DIR / "config.json"
ACTIVE_PATH = STATE_DIR / "active.json"
LEVELS_PATH = STATE_DIR / "levels.json"
TRANSCRIBING_PATH = STATE_DIR / "transcribing.json"
SUMMARIZING_PATH = STATE_DIR / "summarizing.json"
SYNCING_PATH = STATE_DIR / "gdrive_syncing.json"
SYNC_ERROR_PATH = STATE_DIR / "gdrive_sync_error.json"
HISTORY_PATH = STATE_DIR / "history.jsonl"
LOG_PATH = STATE_DIR / "meeting-rec.log"

DEFAULT_OUTPUT_DIR = HOME / "Downloads" / "Transcripts"

DEFAULT_CONFIG: dict[str, Any] = {
    "output_dir": str(DEFAULT_OUTPUT_DIR),
    "format": "mp3",  # "mp3" (discrete stereo -joint_stereo 0), "ogg" (opus), "flac"
    "auto_transcribe": True,
    "keep_audio": True,
    "copy_note_to_clipboard": True,
    "whisper_model": "turbo",  # "turbo", "medium", "small"
    "multilingual": True,
    "preferred_languages": ["pt", "en", "es", "it"],
    "sample_rate": 48000,
    "mute_warning_seconds": 6.0,
    "auto_summarize": True,
    "ai_provider": "codex",
    "ai_model": "",
    "ai_effort": "",
    "default_meeting_template": "reuniao_executiva",
    "default_note_template": "nota_pessoal",
    "gdrive_enabled": False,
    "gdrive_auto_sync": True,
    "gdrive_sync_audio": False,
    "gdrive_folder_id": "",
    "gdrive_folder_name": "",
    "gdrive_folder_path": "",
    "gdrive_account_email": "",
    "plaud_auto_detect": True,
    "plaud_custom_path": "",
    "plaud_keywords": "plaud, nicebuild",
    "plaud_ble_address": "",
}


def sanitize_label(label: str) -> str:
    cleaned = re.sub(r"[^\w\-. ]+", "", label.strip())
    return re.sub(r"\s+", "_", cleaned).strip("._-")[:60]


def ensure_dirs() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SHARE_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    Path(cfg["output_dir"]).expanduser().mkdir(parents=True, exist_ok=True)


def load_config() -> dict[str, Any]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    write_json_atomic(CONFIG_PATH, merged)


@contextmanager
def state_lock(name: str, *, blocking: bool = True):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / f"{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def update_config(changes: dict[str, Any]) -> None:
    with state_lock("config"):
        cfg = load_config()
        cfg.update(changes)
        save_config(cfg)


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_json_if_alive(path: Path) -> dict[str, Any] | None:
    data = read_json(path)
    if not data:
        return None
    pid = data.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return data


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def append_history(entry: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with state_lock("history"), HISTORY_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def recording_history() -> dict[Path, dict[str, Any]]:
    try:
        lines = HISTORY_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    records = {}
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("event") == "recorded" and entry.get("audio_path"):
            records[Path(entry["audio_path"]).resolve()] = entry
    return records


def copy_text_to_clipboard(text: str) -> bool:
    if not text or not os.environ.get("DISPLAY"):
        return False
    try:
        proc = subprocess.Popen(
            ["/usr/bin/python3", str(SHARE_DIR / "clipboard_helper.py")],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        with proc.stdin as pipe:
            pipe.write(text.encode("utf-8"))
    except OSError:
        return False
    return True


def notify(title: str, body: str, icon: str = "audio-input-microphone", urgency: str = "normal") -> None:
    try:
        subprocess.run(
            ["notify-send", "-a", "MeetingRec", "-u", urgency, "-i", icon, title, body],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except Exception:
        pass


def _parse_wpctl_inspect_nick(node_id: str) -> str | None:
    try:
        out = subprocess.check_output(
            ["wpctl", "inspect", node_id],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except Exception:
        return None
    for key in ("node.description", "node.nick", "device.description"):
        m = re.search(rf'{re.escape(key)}\s*=\s*"([^"]+)"', out)
        if m:
            return m.group(1).strip()
    return None


def get_default_audio_devices() -> dict[str, str]:
    """Return human-friendly names and PipeWire node names for default mic & sink."""
    result = {
        "source_name": "",
        "source_label": "Microfone padrão",
        "sink_name": "",
        "sink_label": "Saída padrão",
    }
    try:
        result["source_name"] = subprocess.check_output(
            ["pactl", "get-default-source"], text=True, stderr=subprocess.DEVNULL, timeout=2
        ).strip()
    except Exception:
        pass
    try:
        result["sink_name"] = subprocess.check_output(
            ["pactl", "get-default-sink"], text=True, stderr=subprocess.DEVNULL, timeout=2
        ).strip()
    except Exception:
        pass

    src_label = _parse_wpctl_inspect_nick("@DEFAULT_AUDIO_SOURCE@")
    sink_label = _parse_wpctl_inspect_nick("@DEFAULT_AUDIO_SINK@")
    if src_label:
        result["source_label"] = src_label
    elif result["source_name"]:
        result["source_label"] = result["source_name"]
    if sink_label:
        result["sink_label"] = sink_label
    elif result["sink_name"]:
        result["sink_label"] = result["sink_name"]
    return result


def get_latest_transcript() -> Path | None:
    cfg = load_config()
    out_dir = Path(cfg["output_dir"]).expanduser()
    if not out_dir.exists():
        return None
    candidates = []
    for path in out_dir.glob("*.md"):
        if path.name.endswith(".summary.md"):
            continue
        try:
            candidates.append((path.stat().st_mtime, path))
        except FileNotFoundError:
            continue
    return max(candidates)[1] if candidates else None
