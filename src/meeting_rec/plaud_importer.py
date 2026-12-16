"""Detect Plaud storage and copy selected recordings into the local library."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import config_utils as cu
from gdrive_sync import library_stem, relative_name

SUFFIXES = {".mp3", ".wav", ".opus", ".m4a", ".ogg", ".flac", ".aac"}
BLE_TIP = ("Acorde o Plaud Note Pro (pressione o botão) e feche/desconecte o app no celular "
           "para ele aparecer no Bluetooth.")


def call_ble(command: str, *args: str, context: dict | None = None) -> dict:
    worker = Path(__file__).resolve().with_name("plaud_ble_worker.py")
    options = [str(cu.VENV_PYTHON), str(worker), command, *args]
    if context is not None:
        options.append("--context-stdin")
    try:
        proc = subprocess.run(options, capture_output=True, text=True, check=False,
                              input=json.dumps(context) if context is not None else "",
                              timeout=None if command in {"pull", "delete"} else 60)
        result = json.loads(proc.stdout)
        if isinstance(result, dict) and "status" in result:
            return result
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("O serviço Bluetooth excedeu o tempo limite.") from exc
    except ValueError:
        pass
    raise RuntimeError("O serviço Bluetooth não respondeu. Confira a instalação e o virtualenv.")


@dataclass(frozen=True)
class Audio:
    root: Path
    path: Path
    size: int
    mtime_ns: int

    @property
    def relative(self) -> str:
        return self.path.relative_to(self.root).as_posix()

    @property
    def key(self) -> str:
        return f"{self.relative}:{self.size}:{self.mtime_ns}"


def imported_path() -> Path:
    return cu.STATE_DIR / "plaud_imported.json"


def prepare_destination(directory: Path) -> None:
    root = Path(cu.load_config()["output_dir"]).expanduser().resolve()
    if directory.is_symlink():
        raise ValueError("A pasta de destino é um link simbólico.")
    if directory.parent.resolve() == root and not directory.is_dir():
        raise FileNotFoundError("A pasta de destino não está mais na biblioteca.")
    directory.mkdir(parents=True, exist_ok=True)


def keywords(config: dict) -> tuple[str, ...]:
    return tuple(word.strip().casefold() for word in re.split(r"[,;]", config["plaud_keywords"]) if word.strip())


def matches(text: str, words: tuple[str, ...]) -> bool:
    return any(word in text.casefold() for word in words)


def usb_found(words: tuple[str, ...], sysfs: Path = Path("/sys/bus/usb/devices")) -> bool:
    for device in sysfs.glob("*"):
        for field in ("manufacturer", "product"):
            try:
                if matches((device / field).read_text(errors="replace"), words):
                    return True
            except OSError:
                pass
    return False


def find_mounts(words: tuple[str, ...], bases=None, gio_mounts=()) -> set[Path]:
    if bases is None:
        user = cu.HOME.name
        bases = (Path("/media") / user, Path("/run/media") / user, Path(f"/run/user/{os.getuid()}/gvfs"))
    paths = set()
    for base in bases:
        try:
            paths.update(p.resolve() for p in base.iterdir() if p.is_dir() and matches(p.name, words))
        except OSError:
            continue
    for name, path in gio_mounts:
        if path.is_dir() and matches(f"{name} {path.name}", words):
            paths.add(path.resolve())
    return paths


def discover(root: Path, imported: dict | None = None) -> list[Audio]:
    root = root.expanduser().resolve()
    imported = imported if imported is not None else cu.read_json(imported_path()) or {}
    audio = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        for name in files:
            path = Path(folder) / name
            if name.startswith(".") or path.suffix.lower() not in SUFFIXES or path.is_symlink():
                continue
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            item = Audio(root, path, stat.st_size, stat.st_mtime_ns)
            if item.key not in imported and item.size:
                audio.append(item)
    return sorted(audio, key=lambda item: (item.mtime_ns, item.path), reverse=True)


def scan(path: Path | None = None, *, gio_mounts=()) -> tuple[bool, list[Path], list[Audio]]:
    cfg = cu.load_config()
    words = keywords(cfg)
    custom = cfg["plaud_custom_path"]
    mounts = {path.expanduser().resolve()} if path is not None else find_mounts(words, gio_mounts=gio_mounts)
    if path is None and custom:
        mounts.add(Path(custom).expanduser().resolve())
    available = sorted(root for root in mounts if root.is_dir())
    if path is not None and not available:
        raise ValueError("A pasta selecionada não está disponível.")
    imported = cu.read_json(imported_path()) or {}
    output = Path(cfg["output_dir"]).expanduser().resolve()
    items = {item.key: item for root in available if root != output for item in discover(root, imported)
             if not item.path.is_relative_to(output)}
    return usb_found(words), available, list(items.values())


def copy_recordings(items: list[Audio], directory: Path) -> tuple[list[Path], list[str]]:
    paths, errors = [], []
    with cu.state_lock("plaud"), cu.state_lock("library"):
        prepare_destination(directory)
        imported = cu.read_json(imported_path()) or {}
        stems = {library_stem(p) for p in directory.iterdir()}
        for item in items:
            if item.key in imported:
                continue
            date = datetime.fromtimestamp(item.mtime_ns / 1e9).strftime("%Y-%m-%d_%H-%M-%S")
            base = cu.sanitize_label(item.path.stem) or "Plaud"
            stem = f"{date}_{base}"
            suffix = item.path.suffix
            index = 2
            while stem in stems:
                stem = f"{date}_{base}_{index}"
                index += 1
            target = directory / (stem + suffix)
            try:
                with tempfile.NamedTemporaryFile(dir=directory, prefix=".plaud-") as spool:
                    with item.path.open("rb") as source:
                        stat = os.fstat(source.fileno())
                        if stat.st_size != item.size or stat.st_mtime_ns != item.mtime_ns:
                            raise OSError("O áudio foi alterado após a busca.")
                        shutil.copyfileobj(source, spool)
                        spool.flush()
                        end = os.fstat(source.fileno())
                        if spool.tell() != item.size or end.st_mtime_ns != item.mtime_ns:
                            raise OSError("O áudio foi alterado durante a cópia.")
                    os.link(spool.name, target)
                    try:
                        imported[item.key] = {"file": relative_name(target),
                                              "imported_at": datetime.now().isoformat(timespec="seconds")}
                        cu.write_json_atomic(imported_path(), imported)
                    except OSError:
                        imported.pop(item.key, None)
                        target.unlink()
                        raise
                stems.add(stem)
                paths.append(target)
            except OSError as exc:
                errors.append(f"{item.relative}: {exc}")
    return paths, errors


def transcribe_imports(paths: list[Path], directory: Path, summarize: bool | None) -> list[str]:
    errors = []
    worker = Path(__file__).resolve().with_name("transcribe_worker.py")
    cu.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with cu.LOG_PATH.open("a", encoding="utf-8") as log:
        for path in paths:
            command = [str(cu.VENV_PYTHON), str(worker), str(path), "--output-dir", str(directory),
                       "--mono", "--keep-audio"]
            if summarize is not None:
                command.append("--summarize" if summarize else "--no-summarize")
            try:
                result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=False)
                if result.returncode:
                    errors.append(f"{path.name}: falha na transcrição.")
            except OSError as exc:
                errors.append(f"{path.name}: {exc}")
    return errors


def finish_ble_imports(result: dict, directory: Path, transcribe: bool, summarize: bool | None) -> dict:
    from gdrive_sync import sync_if_enabled

    paths = [Path(path) for path in result.get("paths", [])]
    if transcribe and paths:
        result.setdefault("errors", []).extend(transcribe_imports(paths, directory, summarize))
    elif cu.load_config()["gdrive_sync_audio"]:
        for path in paths:
            sync_if_enabled(directory, path.stem)
    return result


USB_ONLY = ("Dispositivo Plaud detectado via USB sem pasta montada. "
            "No Note Pro, use Bluetooth. Para outros gravadores, também é possível escolher uma pasta.")


class VolumeWatcher:
    """Run filesystem discovery off the GTK main loop after plug events and USB polls."""

    def __init__(self, callback):
        from gi.repository import Gio, GLib

        self.callback = callback
        self.glib = GLib
        self.monitor = Gio.VolumeMonitor.get()
        self.handlers = [self.monitor.connect(event, self.refresh) for event in
                         ("mount-added", "mount-removed", "volume-added", "volume-removed")]
        self.timer = GLib.timeout_add_seconds(10, self.refresh)
        self.closed = self.busy = False
        self.refresh()

    def refresh(self, *_args):
        if self.closed or self.busy:
            return True
        if not cu.load_config()["plaud_auto_detect"]:
            self.callback(False, [], [])
            return True
        self.busy = True
        mounts = [(mount.get_name(), Path(path)) for mount in self.monitor.get_mounts()
                  if (path := mount.get_root().get_path())]

        def work():
            try:
                result = scan(gio_mounts=mounts)
            except (OSError, ValueError):
                result = (False, [], [])
            self.glib.idle_add(self.finish, result)

        threading.Thread(target=work, daemon=True).start()
        return True

    def finish(self, result):
        self.busy = False
        if not self.closed:
            self.callback(*result)
        return False

    def close(self):
        self.closed = True
        self.glib.source_remove(self.timer)
        for handler in self.handlers:
            self.monitor.disconnect(handler)
