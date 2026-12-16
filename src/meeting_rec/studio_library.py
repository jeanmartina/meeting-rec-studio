"""MeetingRec Studio's library index and recording file operations."""

from __future__ import annotations

import json
import re
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import config_utils as cu
import gdrive_sync as drive

AUDIO_SUFFIXES = set(drive.AUDIO_SUFFIXES)
DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})(?:_(.*))?$")
METADATA = re.compile(r"^- \*\*([^:*]+):\*\* (.*)$")
TITLE_SUFFIX = ".title.json"
UNTITLED = "Gravação sem título"
WEEKDAYS = ("Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira",
            "Sexta-feira", "Sábado", "Domingo")
MONTHS = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
          "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")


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


def metadata(markdown: str) -> dict[str, str]:
    return dict(parsed.groups() for line in markdown.partition("\n---\n")[0].splitlines()
                if (parsed := METADATA.match(line)))


def parse_date(value) -> datetime | None:
    try:
        date = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return date.astimezone().replace(tzinfo=None) if date.tzinfo else date


def stem_date(stem: str) -> datetime | None:
    match = DATE_PREFIX.fullmatch(stem)
    if match:
        return parse_date(match[1][:10] + " " + match[1][11:].replace("-", ":"))
    return None


def generic_title(title: str) -> bool:
    return not title or bool(re.fullmatch(
        r"(?:plaud(?:[ _]+\d+)?|gravacao sem titulo(?:[ _]+\d+)?|\d+)",
        search_key(title.replace("_", " ")),
    )) or DATE_PREFIX.fullmatch(title) is not None


def stem_title(stem: str) -> str:
    match = DATE_PREFIX.fullmatch(stem)
    title = ((match[2] or "") if match else stem).replace("_", " ").strip()
    return "" if generic_title(title) else title


def compact_title(value: str, limit: int = 55) -> str:
    value = " ".join(value.split()).strip(" -*#\x60")
    if len(value) > limit:
        partial = value[:limit + 1].rsplit(" ", 1)[0]
        value = partial if len(partial) <= limit else value[:limit]
    return value.rstrip(" ,;:.!?…—–")


def speech_title(text: str) -> str:
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "- **", "---")):
            continue
        line = line.replace("**", "").strip(" *")
        line = re.sub(r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?\]?\s*(?:(?:-->|[-–—])\s*)?)+",
                      "", line)
        line = re.sub(r"^(?:\[(?:speaker|falante|locutor)[^\]]*\]|"
                      r"(?:você|participantes?|(?:speaker|falante|locutor)[ _-]*\d*)\s*:)\s*",
                      "", line, flags=re.IGNORECASE)
        for phrase in re.split(r"(?<=[.!?])\s+", line):
            if (sum(char.isalnum() for char in phrase) >= 4
                    and "nenhuma fala detectada" not in search_key(phrase)
                    and search_key(phrase.strip(" ,.!?")) not in {"ola", "bom dia", "boa tarde", "boa noite"}):
                return compact_title(phrase)
    return ""


def clean_summary_title(value: str) -> str:
    value = " ".join(value.split()).strip(" #*\x60")
    value = re.sub(r"^(?:[🇧🇷🌐]+\s*)?(?:resumo(?: executivo| da reuni[aã]o| da gravaç[aã]o"
                   r"| em portugu[eê]s\s*\(PT-BR\))?"
                   r"|summary(?: in original language)?)(?:\s*[—–:\-]\s*|$)", "", value,
                   flags=re.IGNORECASE)
    title = compact_title(value)
    return "" if generic_title(title) else title


def summary_title(markdown: str) -> str:
    for heading in re.findall(r"^#\s+([^\n]+)", markdown, flags=re.MULTILINE):
        if title := clean_summary_title(heading):
            return title
    return clean_summary_title(metadata(markdown).get("Título", ""))


def title_path(directory: Path, stem: str) -> Path:
    return directory / (stem + TITLE_SUFFIX)


def title_metadata(directory: Path, stem: str, markdown: str) -> tuple[str, bool, str]:
    path = title_path(directory, stem)
    sidecar = {} if path.is_symlink() else (cu.read_json(path) or {})
    props = metadata(markdown)
    if isinstance(sidecar.get("title"), str) and sidecar["title"].strip():
        return sidecar["title"].strip(), True, ""
    title = props.get("Título", "").strip()
    origin = props.get("Origem do título", "")
    if props.get("Título manual", "").casefold() == "sim":
        return title or stem_title(stem), True, ""
    return ("" if generic_title(title) else title), bool(stem_title(stem) and not origin), origin


def with_title(markdown: str, title: str, *, manual: bool = False, origin: str = "") -> str:
    header, rule, body = markdown.partition("\n---\n")
    fields = {"Título", "Título manual", "Origem do título"}
    lines = header.rstrip().splitlines()
    lines = [line for line in lines if not ((match := METADATA.match(line)) and match[1] in fields)]
    title_lines = [f"- **Título:** {title}"]
    if manual:
        title_lines.append("- **Título manual:** sim")
    elif origin:
        title_lines.append(f"- **Origem do título:** {origin}")
    if rule:
        return "\n".join([*lines, *title_lines]) + "\n\n---\n" + body
    if metadata(markdown):
        return "\n".join([*lines, *title_lines]) + "\n"
    return "\n".join(title_lines) + "\n\n---\n\n" + markdown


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
    folder: str = ""

    @property
    def rel_stem(self) -> str:
        return f"{self.folder}/{self.stem}" if self.folder else self.stem

    @property
    def transcribed(self) -> bool:
        return bool(self.markdown or self.text)

    @property
    def filename(self) -> str:
        path = self.audio or self.markdown or self.text
        return path.name if path else self.stem

    @property
    def search_label(self) -> str:
        return self.date.strftime("%d/%m/%Y · %H:%M") + f" · {WEEKDAYS[self.date.weekday()]}"


def _recording(stem: str, files: list[Path], history: dict, folder: str) -> Recording:
    summary_md = next((p for p in files if p.name.endswith(".summary.md")), None)
    summary_pdf = next((p for p in files if p.name.endswith(".summary.pdf")), None)
    md = next((p for p in files if p.suffix.lower() == ".md" and p != summary_md), None)
    txt = next((p for p in files if p.suffix.lower() == ".txt"), None)
    markdown = read_text(md)
    _, rule, body = markdown.partition("\n---\n")
    props = metadata(markdown)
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

    date = (parse_date(record.get("started_at")) or stem_date(stem)
            or parse_date(props.get("Data da gravação"))
            or (datetime.fromtimestamp(audio.stat().st_mtime) if audio else None)
            or parse_date(props.get("Data"))
            or datetime.fromtimestamp(min(p.stat().st_mtime for p in files)))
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
    title, _, _ = title_metadata(files[0].parent, stem, markdown)
    title = (title or summary_title(summary_content) or stem_title(stem) or speech_title(plain)
             or ("Gravação sem fala detectada" if md or txt else UNTITLED))
    keywords = search_key("\n".join([stem, title, mode, folder, plain, markdown, summary_content,
                                     date.strftime("%d/%m/%Y %Y-%m-%d %H:%M"),
                                     MONTHS[date.month - 1], WEEKDAYS[date.weekday()],
                                     *(p.name for p in files)]))
    return Recording(stem, title, audio, md, txt, markdown, plain, date, duration, languages, mode, keywords,
                     summary_md, summary_pdf, summary_content, tuple(sorted(files)), folder)


def list_folders(directory: Path) -> list[str]:
    return sorted((p.name for p in directory.iterdir() if drive.visible_folder(p)), key=search_key)


def folder_path(directory: Path, name: str, *, must_exist: bool = True) -> Path:
    if (not name.strip() or name.startswith(".") or any(c in name for c in "/\\\0")
            or any(ord(c) < 32 for c in name)):
        raise ValueError("Digite um nome de pasta válido.")
    path = directory / name
    if path.is_symlink() or (must_exist and not path.is_dir()):
        raise ValueError("A pasta selecionada não está disponível.")
    return path


def read_library(directory: Path) -> list[Recording]:
    directory = directory.resolve()
    records = []
    with cu.state_lock("library"):
        history = cu.recording_history()
        for folder in ["", *list_folders(directory)]:
            groups: dict[str, list[Path]] = {}
            for path in (directory / folder).iterdir():
                if drive.eligible(path, True):
                    groups.setdefault(drive.library_stem(path), []).append(path)
            for stem, paths in groups.items():
                try:
                    manual = title_path(directory / folder, stem)
                    if not manual.is_symlink() and manual.is_file():
                        paths.append(manual)
                    records.append(_recording(stem, paths, history, folder))
                except FileNotFoundError:
                    continue
    return sort_recordings(records, "recent")


def sort_recordings(records, order: str) -> list[Recording]:
    if order == "title":
        return sorted(records, key=lambda row: (search_key(row.title), row.date, row.rel_stem))
    if order == "duration":
        def seconds(row):
            parts = row.duration.split(":")
            return sum(int(part) * 60 ** i for i, part in enumerate(reversed(parts))) if all(
                part.isdecimal() for part in parts) else -1

        return sorted(records, key=lambda row: (seconds(row), row.date, row.rel_stem), reverse=True)
    return sorted(records, key=lambda row: (row.date, row.rel_stem), reverse=order != "oldest")


def date_group(date: datetime, now: datetime | None = None) -> str:
    today = (now or datetime.now()).date()
    day = date.date()
    if day == today:
        return "Hoje"
    if day == today - timedelta(days=1):
        return "Ontem"
    if today - timedelta(days=today.weekday()) <= day < today:
        return "Esta semana"
    return f"{MONTHS[day.month - 1]} de {day.year}"


@contextmanager
def _edit_library():
    with (cu.state_lock("transcription", blocking=False), cu.state_lock("summary", blocking=False),
          cu.state_lock("gdrive", blocking=False), cu.state_lock("plaud", blocking=False), cu.state_lock("library"),
          cu.state_lock("history")):
        yield


def _record_files(directory: Path, stem: str) -> list[Path]:
    return [p for p in directory.iterdir() if drive.library_stem(p) == stem
            and (drive.eligible(p, True) or p == title_path(directory, stem) and p.is_file() and not p.is_symlink())]


def _check_active(paths):
    active = cu.read_json_if_alive(cu.ACTIVE_PATH)
    if active and active.get("audio_path"):
        audio = Path(active["audio_path"]).resolve()
        if any(audio == path or audio.is_relative_to(path) for path in paths):
            raise ValueError("Aguarde o fim da gravação ativa.")


def _history_after(relocate, root: Path, content: str) -> str:
    result = []
    for line in content.splitlines(keepends=True):
        try:
            entry = json.loads(line)
        except ValueError:
            result.append(line)
            continue
        changed = False
        if isinstance(entry, dict):
            for key in ("audio_path", "markdown_path", "text_path", "summary_path"):
                value = entry.get(key)
                if isinstance(value, str) and Path(value).is_absolute() and Path(value).is_relative_to(root):
                    new = relocate(Path(value).relative_to(root).as_posix())
                    if new:
                        entry[key] = str(root / new)
                        changed = True
        result.append(json.dumps(entry, ensure_ascii=False) + "\n" if changed else line)
    return "".join(result)


def _transaction(root: Path, moves: dict[Path, Path], relocate, *, writes=None, remove=None):
    """Apply local file and state changes under the caller's locks, undoing a failed edit."""
    from plaud_importer import imported_path

    def snapshot(path):
        return path.read_text(encoding="utf-8") if path.exists() else None

    _check_active(moves)
    for source, target in moves.items():
        if source.is_symlink() or not source.exists():
            raise FileNotFoundError(source)
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"Já existe um item com o nome {target.name}.")

    operations = []
    history = snapshot(cu.HISTORY_PATH)
    if history:
        updated = _history_after(relocate, root, history)
        if updated != history:
            operations.append((cu.HISTORY_PATH, history, updated))
    for state_path, is_drive in ((drive.manifest_path(), True), (imported_path(), False)):
        previous = snapshot(state_path)
        if previous is None:
            continue
        original = json.loads(previous)
        if is_drive:
            paths = set(original)
            for source in moves:
                files = source.iterdir() if source.is_dir() else (source,)
                paths.update(path.relative_to(root).as_posix() for path in files if drive.eligible(path, True))
            changes = {key: new for key in paths if (new := relocate(key))}
            updated = drive.relocated_manifest(original, changes)
        else:
            updated = original.copy()
            for key, entry in original.items():
                if isinstance(entry, dict) and isinstance(entry.get("file"), str):
                    if new := relocate(entry["file"]):
                        updated[key] = {**entry, "file": new}
        if updated != original:
            operations.append((state_path, previous, json.dumps(updated, indent=2, ensure_ascii=False) + "\n"))
    operations.extend(writes or ())

    moved = []
    written = []
    try:
        for source, target in moves.items():
            source.rename(target)
            moved.append((source, target))
        for path, previous, value in operations:
            cu.write_text_atomic(path, value)
            written.append((path, previous))
        if remove:
            remove.rmdir()
    except BaseException:
        # Restore the metadata at its temporary location before restoring file paths.
        try:
            for path, previous in reversed(written):
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    cu.write_text_atomic(path, previous)
        finally:
            for source, target in reversed(moved):
                target.rename(source)
        raise


def create_folder(directory: Path, name: str) -> None:
    with cu.state_lock("gdrive", blocking=False), cu.state_lock("library"):
        folder_path(directory.resolve(), name, must_exist=False).mkdir()


def rename_folder(directory: Path, old_name: str, new_name: str) -> None:
    root = directory.resolve()
    with _edit_library():
        old = folder_path(root, old_name)
        new = folder_path(root, new_name, must_exist=False)
        if new == old:
            return

        def relocate(key):
            prefix = old_name + "/"
            return f"{new_name}/{key[len(prefix):]}" if key.startswith(prefix) else None

        _transaction(root, {old: new}, relocate)


def _check_stem_collision(directory: Path, stem: str):
    if any(drive.library_stem(path) == stem for path in directory.iterdir()):
        raise FileExistsError(f"Já existe uma gravação com o nome {stem}.")


def delete_folder(directory: Path, name: str, *, move_to_root: bool = False) -> None:
    root = directory.resolve()
    with _edit_library():
        old = folder_path(root, name)
        entries = list(old.iterdir())
        if not entries:
            old.rmdir()
            return
        if not move_to_root:
            raise ValueError("Mova as gravações para a raiz antes de remover uma pasta ocupada.")
        if any(not drive.eligible(p, True) and
               (not p.name.endswith(TITLE_SUFFIX) or p.is_symlink() or not p.is_file()) for p in entries):
            raise ValueError("A pasta contém arquivos ou subpastas fora da biblioteca.")
        stems = {drive.library_stem(p) for p in entries}
        for stem in stems:
            _check_stem_collision(root, stem)

        def relocate(key):
            path = Path(key)
            if path.parent == Path(name) and drive.library_stem(path) in stems:
                return path.name
            return None

        _transaction(root, {p: root / p.name for p in entries}, relocate, remove=old)


def _record_root(record: Recording) -> Path:
    parent = record.files[0].parent
    return parent.parent if record.folder else parent


def move_recording(record: Recording, target_folder: str) -> str:
    if target_folder == record.folder:
        return record.rel_stem
    root = _record_root(record)
    with _edit_library():
        source = folder_path(root, record.folder) if record.folder else root
        target = folder_path(root, target_folder) if target_folder else root
        _check_stem_collision(target, record.stem)
        files = _record_files(source, record.stem)
        if not files:
            raise FileNotFoundError("A gravação não está mais na biblioteca.")

        def relocate(key):
            path = Path(key)
            if path.parent == Path(record.folder) and drive.library_stem(path) == record.stem:
                return (Path(target_folder) / path.name).as_posix()
            return None

        _transaction(root, {p: target / p.name for p in files}, relocate)
    return (Path(target_folder) / record.stem).as_posix()


def rename_recording(record: Recording, requested_title: str) -> str:
    title = " ".join(requested_title.split())
    name = cu.sanitize_label(title)
    if not name:
        raise ValueError("Digite um título com letras ou números.")
    date = DATE_PREFIX.fullmatch(record.stem)
    stem = f"{date[1]}_{name}" if date else name
    root = _record_root(record)
    with _edit_library():
        directory = folder_path(root, record.folder) if record.folder else root
        files = _record_files(directory, record.stem)
        if not files:
            raise FileNotFoundError("A gravação não está mais na biblioteca.")
        moves = {}
        if stem != record.stem:
            _check_stem_collision(directory, stem)
            moves = {p: directory / (stem + p.name[len(record.stem):]) for p in files}
        _check_active(files)

        def relocate(key):
            path = Path(key)
            if moves and path.parent == Path(record.folder) and drive.library_stem(path) == record.stem:
                return path.with_name(stem + path.name[len(record.stem):]).as_posix()
            return None

        manual = title_path(directory, record.stem)
        markdown = directory / (record.stem + ".md")
        writes = []
        if markdown in files:
            old = markdown.read_text(encoding="utf-8")
            new = old.replace(f"# Transcrição — {record.stem}\n", f"# Transcrição — {stem}\n", 1)
            for source, target in moves.items():
                if source.suffix.lower() in AUDIO_SUFFIXES:
                    new = new.replace(f"- **Áudio:** `{source.name}`", f"- **Áudio:** `{target.name}`", 1)
            writes.append((moves.get(markdown, markdown), old, with_title(new, title, manual=True)))
        if markdown not in files or manual in files:
            if manual.is_symlink():
                raise ValueError("Os metadados de título usam um link simbólico.")
            old = manual.read_text(encoding="utf-8") if manual in files else None
            destination = moves.get(manual, title_path(directory, stem))
            writes.append((destination, old, json.dumps({"title": title}, ensure_ascii=False) + "\n"))
        _transaction(root, moves, relocate, writes=writes)
    return (Path(record.folder) / stem).as_posix()
