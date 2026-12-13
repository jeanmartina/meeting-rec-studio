"""MeetingRec Studio's library index and recording file operations."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import config_utils as cu
import gdrive_sync as drive

AUDIO_SUFFIXES = set(drive.AUDIO_SUFFIXES)
DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})(?:_(.*))?$")
METADATA = re.compile(r"^- \*\*([^:*]+):\*\* (.*)$")


def search_key(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", text.casefold())
        if not unicodedata.combining(char)
    )


def duration_label(seconds: float) -> str:
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def read_text(path: Path | None) -> str:
    if path:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return ""


@dataclass(frozen=True)
class Recording:
    stem: str
    title: str
    audio: Path | None
    markdown: Path | None
    text: Path | None
    markdown_content: str
    plain_content: str
    date: datetime
    duration: str
    languages: tuple[str, ...]
    mode: str
    keywords: str
    summary_md: Path | None
    summary_pdf: Path | None
    summary_content: str
    files: tuple[Path, ...]

    @property
    def transcribed(self) -> bool:
        return bool(self.markdown or self.text)

    @property
    def filename(self) -> str:
        path = self.audio or self.markdown or self.text
        return path.name if path else self.stem

    @property
    def search_label(self) -> str:
        return self.date.strftime("%d/%m/%Y · %H:%M")


def _recording(stem: str, files: list[Path], history: dict) -> Recording:
    summary_md = next((p for p in files if p.name.endswith(".summary.md")), None)
    summary_pdf = next((p for p in files if p.name.endswith(".summary.pdf")), None)
    md = next((p for p in files if p.suffix.lower() == ".md" and p != summary_md), None)
    txt = next((p for p in files if p.suffix.lower() == ".txt"), None)
    markdown = read_text(md)
    header, rule, body = markdown.partition("\n---\n")
    props = dict(
        parsed.groups() for line in header.splitlines()
        if (parsed := METADATA.match(line))
    )
    audio_files = [p for p in files if p.suffix.lower() in AUDIO_SUFFIXES]
    audio_name = props.get("Áudio", "").strip("\x60")
    audio = next((p for p in audio_files if p.name == audio_name), None)
    if audio is None and audio_files:
        audio = min(audio_files)
    record = history.get(audio, {})
    if not record and audio is None:
        for suffix in AUDIO_SUFFIXES:
            record = history.get(files[0].parent / (stem + suffix), {})
            if record:
                break

    match = DATE_PREFIX.fullmatch(stem)
    date = datetime.fromtimestamp(max(p.stat().st_mtime for p in files))
    if match:
        try:
            date = datetime.strptime(match[1], "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            pass
    recorded = props.get("Data") or record.get("started_at")
    if recorded:
        try:
            date = datetime.fromisoformat(recorded)
            if date.tzinfo:
                date = date.astimezone().replace(tzinfo=None)
        except ValueError:
            pass

    title = match[2].replace("_", " ") if match and match[2] else (
        "Gravação sem título" if match else stem.replace("_", " ")
    )
    duration = props.get("Duração", "")
    if not duration and "duration_seconds" in record:
        duration = duration_label(record["duration_seconds"])
    languages = tuple(dict.fromkeys(
        tag.upper() for tag in re.findall(r"\(([a-z]{2,3}),", props.get("Idioma(s) detectado(s)", ""))
    ))
    mode = props.get("Modo", "")
    if not mode and record:
        mode = "Nota Rápida" if record.get("mode") == "note" else "Reunião"

    plain = read_text(txt).strip()
    if not plain and markdown:
        plain = (body if rule else markdown).replace("**", "").replace("\x60", "").strip()
    summary_content = read_text(summary_md)
    keywords = search_key("\n".join([stem, title, mode, plain, markdown, summary_content, *(p.name for p in files)]))
    return Recording(stem, title, audio, md, txt, markdown, plain, date, duration, languages, mode, keywords,
                     summary_md, summary_pdf, summary_content, tuple(sorted(files)))


def read_library(directory: Path) -> list[Recording]:
    groups: dict[str, list[Path]] = {}
    for path in directory.iterdir():
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() in AUDIO_SUFFIXES | {".md", ".txt"} or path.name.endswith(".summary.pdf"):
            groups.setdefault(drive.library_stem(path), []).append(path)
    history = cu.recording_history()
    records = []
    for stem, paths in groups.items():
        try:
            records.append(_recording(stem, paths, history))
        except FileNotFoundError:
            continue
    return sorted(records, key=lambda row: (row.date, row.stem), reverse=True)


def rename_recording(record: Recording, requested_title: str) -> str:
    name = cu.sanitize_label(requested_title)
    if not name:
        raise ValueError("Digite um título com letras ou números.")
    date = DATE_PREFIX.fullmatch(record.stem)
    stem = f"{date[1]}_{name}" if date else name
    if stem == record.stem:
        return stem

    paths = record.files
    directory = paths[0].parent
    destinations = {p: directory / (stem + p.name[len(record.stem):]) for p in paths}
    with cu.state_lock("gdrive", blocking=False), cu.state_lock("library"):
        if any(drive.library_stem(p) == stem for p in directory.iterdir()):
            raise FileExistsError("Já existe uma gravação com esse nome.")
        moved = []
        try:
            for source, target in destinations.items():
                source.rename(target)
                moved.append((source, target))
            if record.markdown:
                new_md = destinations[record.markdown]
                old = new_md.read_text(encoding="utf-8")
                new = old.removeprefix(f"# Transcrição — {record.stem}\n")
                if new != old:
                    new = f"# Transcrição — {stem}\n" + new
                if record.audio:
                    new = new.replace(
                        f"- **Áudio:** \x60{record.audio.name}\x60",
                        f"- **Áudio:** \x60{destinations[record.audio].name}\x60", 1,
                    )
                if old != new:
                    cu.write_text_atomic(new_md, new)
            drive.rename_manifest(destinations)
        except (OSError, ValueError):
            for source, target in reversed(moved):
                target.rename(source)
            if record.markdown and "old" in locals():
                cu.write_text_atomic(record.markdown, old)
            raise

    if record.audio:
        entry = cu.recording_history().get(record.audio)
        if entry:
            cu.append_history({**entry, "audio_path": str(destinations[record.audio])})
    return stem
