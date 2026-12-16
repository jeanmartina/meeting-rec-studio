"""System Python client for the isolated Google Drive worker and sync manifest."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import config_utils as cu

FOLDER_MIME = "application/vnd.google-apps.folder"
TEXT_SUFFIXES = (".md", ".txt", ".summary.pdf")
AUDIO_SUFFIXES = (".mp3", ".ogg", ".flac", ".wav", ".opus", ".m4a", ".aac", ".webm")


def manifest_path() -> Path:
    return cu.STATE_DIR / "gdrive_sync_state.json"


def library_stem(path: Path) -> str:
    for suffix in (".summary.md", ".summary.pdf", ".title.json"):
        if path.name.endswith(suffix):
            return path.name.removesuffix(suffix)
    return path.stem


def relative_name(path: Path, directory: Path | None = None) -> str:
    root = (directory or Path(cu.load_config()["output_dir"]).expanduser()).resolve()
    path = path.absolute()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name


def relative_stem(path: Path, directory: Path) -> str:
    return Path(relative_name(path, directory)).with_name(library_stem(path)).as_posix()


def visible_folder(path: Path) -> bool:
    return (not path.name.startswith(".") and "\\" not in path.name
            and not path.is_symlink() and path.is_dir())


def eligible(path: Path, audio: bool) -> bool:
    allowed = TEXT_SUFFIXES + (AUDIO_SUFFIXES if audio else ())
    return not path.name.startswith(".") and not path.is_symlink() and path.is_file() and path.name.lower().endswith(allowed)


def fingerprint(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino]


def read_manifest() -> dict:
    return cu.read_json(manifest_path()) or {}


def call(command: str, *args: str) -> dict:
    worker = Path(__file__).resolve().with_name("gdrive_worker.py")
    proc = subprocess.run([str(cu.VENV_PYTHON), str(worker), command, *args],
                          capture_output=True, text=True, check=False)
    try:
        result = json.loads(proc.stdout)
    except ValueError as exc:
        raise RuntimeError("O serviço do Google Drive não respondeu. Verifique o virtualenv e a instalação.") from exc
    if proc.returncode:
        raise RuntimeError(result.get("error", "Falha na operação do Google Drive."))
    return result


def sync_if_enabled(directory: Path, stem: str) -> None:
    cfg = cu.load_config()
    if cfg["gdrive_enabled"] and cfg["gdrive_auto_sync"]:
        root = Path(cfg["output_dir"]).expanduser().resolve()
        directory = directory.resolve()
        if directory == root or (directory.parent == root and visible_folder(directory)):
            try:
                result = call("sync-stem", (directory / stem).relative_to(root).as_posix())
                if result.get("failed"):
                    cu.notify("Erro na sincronização com o Drive", "Abra o Studio para verificar o estado.", "dialog-warning")
            except (OSError, RuntimeError) as exc:
                cu.notify("Erro na sincronização com o Drive", str(exc), "dialog-warning")


def list_folders(service, parent: str, search: str = "") -> list[dict]:
    escaped = parent.replace("\\", "\\\\").replace("'", "\\'")
    query = f"'{escaped}' in parents and mimeType = '{FOLDER_MIME}' and trashed = false"
    matched = []
    token = None
    while True:
        page = service.files().list(q=query, fields="nextPageToken,files(id,name)",
                                    orderBy="name_natural", pageSize=100, pageToken=token).execute(num_retries=2)
        matched.extend(item for item in page.get("files", []) if search.casefold() in item["name"].casefold())
        token = page.get("nextPageToken")
        if not token:
            return matched


def ensure_subfolder(service, parent: str, name: str) -> str:
    for folder in list_folders(service, parent, name):
        if folder["name"] == name:
            return folder["id"]
    return service.files().create(body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]},
                                  fields="id").execute(num_retries=2)["id"]


def sync_file(service, path: Path, folder_id: str, account: str, manifest: dict, media_factory, *,
              key: str | None = None, parent: str | None = None) -> str:
    from datetime import datetime

    key = key or path.name
    parent = parent or folder_id
    previous = manifest.get(key, {})
    same_target = previous.get("folder_id") == folder_id and previous.get("account") == account
    entry = dict(previous) if same_target else {}
    remote_id = entry.get("drive_file_id")
    old_parent = entry.get("remote_parent", folder_id)
    with path.open("rb") as source:
        stat = os.fstat(source.fileno())
        signature = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino]
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        same_content = entry.get("sha256") == digest
        if (remote_id and not entry.get("pending") and entry.get("remote_name") == path.name
                and same_content and old_parent == parent):
            entry.update(fingerprint=signature, remote_key=key)
            outcome = "skipped"
        else:
            files = service.files()
            if not remote_id:
                remote_id = files.generateIds(count=1, space="drive", type="files").execute(num_retries=2)["ids"][0]
                entry.update(drive_file_id=remote_id, folder_id=folder_id, account=account,
                             remote_parent=parent, pending=True)
                manifest[key] = entry
                cu.write_json_atomic(manifest_path(), manifest)
                old_parent = parent
            body = {"name": path.name}
            move = dict(addParents=parent, removeParents=old_parent) if parent != old_parent and remote_id else {}
            if entry.get("pending"):
                try:
                    files.create(body={**body, "id": remote_id, "parents": [parent]},
                                 media_body=media_factory(source, path), fields="id").execute(num_retries=2)
                except Exception as exc:
                    if getattr(getattr(exc, "resp", None), "status", None) != 409:
                        raise
                    source.seek(0)
                    files.update(fileId=remote_id, body=body, media_body=media_factory(source, path),
                                 fields="id", **move).execute(num_retries=2)
                outcome = "uploaded"
            else:
                media = {} if same_content else {"media_body": media_factory(source, path)}
                files.update(fileId=remote_id, body=body, fields="id", **media, **move).execute(num_retries=2)
                outcome = "updated"
            entry.update(sha256=digest, synced_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                         remote_name=path.name, fingerprint=signature, remote_parent=parent, remote_key=key)
            entry.pop("pending", None)
        entry.pop("error", None)
    manifest[key] = entry
    cu.write_json_atomic(manifest_path(), manifest)
    return outcome


def relocated_manifest(manifest: dict, destinations: dict[str, str]) -> dict:
    result = manifest.copy()
    for old, new in destinations.items():
        if old in manifest:
            entry = manifest[old]
            result.pop(old, None)
            result[new] = {**entry, "remote_key": entry.get("remote_key", old)}
        else:
            result.pop(new, None)
    return result


def recording_status(paths: list[Path], cfg: dict, manifest: dict, job: dict | None, error: dict | None) -> str:
    if not cfg["gdrive_enabled"] or not paths:
        return ""
    root = Path(cfg["output_dir"]).expanduser()
    stem = relative_stem(paths[0], root)
    if job and (job.get("stem") is None or job["stem"] == stem):
        return "🔄 Sincronizando"
    if error and (error.get("stem") is None or error["stem"] == stem):
        return "⚠️ Erro no Drive"
    pending = False
    for path in paths:
        key = relative_name(path, root)
        entry = manifest.get(key, {})
        if entry.get("folder_id") != cfg["gdrive_folder_id"] or entry.get("account") != cfg["gdrive_account_email"]:
            pending = True
            continue
        if entry.get("error"):
            return "⚠️ Erro no Drive"
        try:
            pending |= (entry.get("fingerprint") != fingerprint(path) or entry.get("remote_name") != path.name
                        or entry.get("remote_key", path.name) != key or bool(entry.get("pending")))
        except OSError:
            pending = True
    return "📤 Drive pendente" if pending else "☁️ No Drive"
