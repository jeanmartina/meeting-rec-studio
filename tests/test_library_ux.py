"""Cover title, date, folder and Drive workflows with an isolated local library."""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from test_integrations import LocalFixture, SOURCE
import ai_summarizer as ai
import config_utils as cu
import gdrive_sync as drive
import gdrive_worker
import plaud_importer as plaud
import studio_library as library
import transcribe_worker as transcription


class TitlesAndDates(LocalFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(cu, "TRANSCRIBING_PATH", self.state / "transcribing.json"))

    def transcribe(self, path, metadata=None):
        fake_whisper = SimpleNamespace(WhisperModel=MagicMock())
        segments = [transcription.Segment(start=0, end=3, text="Olá! Revisamos as ações do próximo trimestre.",
                                          speaker=None)]
        with (patch.dict(sys.modules, {"faster_whisper": fake_whisper}),
              patch.object(transcription, "_probe_audio", return_value=(1, 63)),
              patch.object(transcription, "_extract_mono_wav"),
              patch.object(transcription, "_transcribe_channel", return_value=(segments, "pt", 0.98))):
            return transcription.transcribe_file(path, metadata=metadata, send_notification=False,
                                                 summarize_override=False)

    def test_transcription_and_summary_update_an_automatic_title_and_preserve_manual_title(self):
        stem = "2026-12-16_09-20-00_Plaud_2"
        folder = self.output / "Pautas"
        folder.mkdir()
        audio = folder / (stem + ".ogg")
        audio.write_bytes(b"fixture")
        result = self.transcribe(audio)
        path = Path(result["markdown_path"])
        self.assertEqual(path.parent, folder)
        metadata = library.metadata(path.read_text())
        self.assertEqual(metadata["Título"], "Revisamos as ações do próximo trimestre")
        self.assertEqual(metadata["Data"], "2026-12-16 09:20:00")
        self.assertEqual(metadata["Data da gravação"], "2026-12-16 09:20:00")
        response = {"title": "Resumo Executivo — Ações para o próximo trimestre",
                    "pt": "### Decisões\nPriorizar revisão.", "languages": ["pt"]}
        with patch.object(ai, "run_cli", return_value=json.dumps(response)):
            summary = ai.summarize(Path(result["text_path"]))
            self.assertTrue(summary.read_text().startswith("# Ações para o próximo trimestre\n"))
            self.assertEqual(library.metadata(path.read_text())["Título"], "Ações para o próximo trimestre")
            self.transcribe(audio)
            record, = library.read_library(self.output)
            self.assertEqual(record.title, "Ações para o próximo trimestre")
            new = library.rename_recording(record, "Ações, prazos e revisão da direção!")
            record, = library.read_library(self.output)
            self.assertEqual(new, record.rel_stem)
            self.transcribe(record.audio)
            ai.summarize(record.markdown)
        record, = library.read_library(self.output)
        self.assertEqual(record.title, "Ações, prazos e revisão da direção!")
        self.assertEqual(library.metadata(record.markdown.read_text())["Título manual"], "sim")
        self.assertEqual(record.date, datetime(2026, 12, 16, 9, 20))

    def test_existing_files_use_metadata_then_summary_then_label_then_speech(self):
        stem = "2026-12-16_11-30-00_Plaud"
        md = self.output / f"{stem}.md"
        md.write_text("- **Data:** 2026-12-17 19:45:00\n\n---\n\n[00:00] **Você:** "
                      "Olá! Revisão de ações prioritárias para toda a equipe técnica regional.")
        record, = library.read_library(self.output)
        self.assertEqual(record.title, "Revisão de ações prioritárias para toda a equipe")
        self.assertEqual(record.date, datetime(2026, 12, 16, 11, 30))
        summary = self.output / f"{stem}.summary.md"
        summary.write_text("# Resumo em Português (PT-BR)\n\n# Resumo — Capacitação técnica\n")
        record, = library.read_library(self.output)
        self.assertEqual(record.title, "Capacitação técnica")
        md.write_text("- **Título:** Gestão de Operações\n" + md.read_text())
        self.assertEqual(library.read_library(self.output)[0].title, "Gestão de Operações")
        (self.output / "2026-12-15_08-00-00_Café_da_manhã.ogg").touch()
        (self.output / "2026-12-10_08-00-00.ogg").touch()
        self.assertEqual([r.title for r in library.read_library(self.output)],
                         ["Gestão de Operações", "Café da manhã", library.UNTITLED])

    def test_audio_only_manual_title_retains_exact_text_across_transcription(self):
        audio = self.output / "2026-12-16_09-00-00_Plaud.ogg"
        audio.write_bytes(b"audio")
        record, = library.read_library(self.output)
        library.rename_recording(record, "Gravação sem título")
        record, = library.read_library(self.output)
        self.assertEqual(record.title, "Gravação sem título")
        self.assertFalse(record.transcribed)
        self.transcribe(record.audio)
        record, = library.read_library(self.output)
        self.assertEqual(record.title, "Gravação sem título")
        self.assertEqual(library.metadata(record.markdown.read_text())["Título manual"], "sim")

    def test_real_date_priority_history_and_search_and_sort(self):
        path = self.output / "audio.ogg"
        path.touch()
        date = datetime(2026, 12, 12, 10, 30)
        os.utime(path, (date.timestamp(), date.timestamp()))
        self.assertEqual(transcription.recording_date(path, {}), date)
        self.assertEqual(transcription.recording_date(path, {"started_at": "2026-12-11T15:30:00"}),
                         datetime(2026, 12, 11, 15, 30))
        folder = self.output / "Produção"
        folder.mkdir()
        first = folder / "2026-12-16_08-30-00.ogg"
        first.write_bytes(b"audio")
        first.with_suffix(".md").write_text("- **Título:** Zelo e cuidado\n- **Data:** 2026-12-30\n"
                                           "- **Duração:** 59:59\n\n---\n\nTexto da gravação.")
        first.with_suffix(".summary.md").write_text("# Resumo\nAções urgentes.")
        cu.append_history({"event": "recorded", "audio_path": str(first), "started_at": "2026-12-16T08:30:01"})
        (self.output / "2026-12-15_07-00-00.ogg").touch()
        (self.output / "2026-12-15_07-00-00.md").write_text("- **Título:** Árvore\n- **Duração:** 1:01:00\n")
        rows = library.read_library(self.output)
        item = rows[0]
        self.assertEqual(item.date, datetime(2026, 12, 16, 8, 30, 1))
        self.assertEqual(item.search_label, "16/12/2026 · 08:30 · Quarta-feira")
        for term in ("16/12/2026", "2026-12-16", "Dezembro", "Quarta-feira", "Produção",
                     "zelo", "texto da gravação", "ações urgentes"):
            self.assertIn(library.search_key(term), item.keywords)
        self.assertEqual(library.sort_recordings(rows, "oldest")[0].date, date)
        self.assertEqual(library.sort_recordings(rows, "title")[0].title, "Árvore")
        self.assertEqual(library.sort_recordings(rows, "duration")[0].title, "Árvore")
        now = datetime(2026, 12, 16, 12)
        self.assertEqual([library.date_group(datetime(2026, 12, day), now) for day in (16, 15, 14, 13)],
                         ["Hoje", "Ontem", "Esta semana", "Dezembro de 2026"])

    def test_cli_device_delete_requires_yes_before_contacting_worker(self):
        env = {**os.environ, "HOME": str(self.root), "PYTHONPATH": str(SOURCE)}
        cli = SOURCE.parents[1] / "bin" / "meeting-rec"
        proc = subprocess.run([sys.executable, str(cli), "plaud-ble-delete", "--address", "AA:BB:CC:DD:EE:FF",
                               "--ids", "123"], env=env, capture_output=True, text=True, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--yes", proc.stderr)


class Folders(LocalFixture):
    def test_folder_operations_preserve_sidecars_history_and_dedup(self):
        for unsafe in ("", ".", "..", ".hidden", "a/b", "a\\b"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                library.create_folder(self.output, unsafe)
        library.create_folder(self.output, "Reuniões")
        target = self.output / "Reuniões"
        (self.output / "Atalho").symlink_to(target)
        (self.output / ".oculta").mkdir()
        self.assertEqual(library.list_folders(self.output), ["Reuniões"])
        with self.assertRaises(ValueError):
            library.folder_path(self.output, "Atalho")
        suffixes = (".ogg", ".mp3", ".flac", ".wav", ".md", ".txt", ".summary.md", ".summary.pdf")
        for suffix in suffixes:
            (self.output / ("projeto" + suffix)).write_text(suffix)
        cu.append_history({"event": "recorded", "audio_path": str(self.output / "projeto.ogg")})
        cu.write_json_atomic(plaud.imported_path(), {"ble:key": {"file": "projeto.ogg"}})
        cu.write_json_atomic(drive.manifest_path(), {"projeto.md": {"drive_file_id": "remote"}})
        record, = library.read_library(self.output)
        new = library.move_recording(record, "Reuniões")
        self.assertEqual(new, "Reuniões/projeto")
        self.assertEqual({p.name for p in target.iterdir()}, {"projeto" + suffix for suffix in suffixes})
        self.assertIn(target / "projeto.ogg", cu.recording_history())
        self.assertNotIn(self.output / "projeto.ogg", cu.recording_history())
        self.assertEqual(cu.read_json(plaud.imported_path())["ble:key"]["file"], "Reuniões/projeto.ogg")
        library.rename_folder(self.output, "Reuniões", "Pesquisa")
        self.assertEqual(library.read_library(self.output)[0].folder, "Pesquisa")
        self.assertEqual(drive.read_manifest()["Pesquisa/projeto.md"]["drive_file_id"], "remote")
        with self.assertRaises(ValueError):
            library.delete_folder(self.output, "Pesquisa")
        unrelated = self.output / "Pesquisa" / "unrelated.zip"
        unrelated.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            library.delete_folder(self.output, "Pesquisa", move_to_root=True)
        self.assertEqual(unrelated.read_bytes(), b"keep")
        unrelated.unlink()
        collision = self.output / "projeto.flac"
        collision.touch()
        with self.assertRaises(FileExistsError):
            library.delete_folder(self.output, "Pesquisa", move_to_root=True)
        collision.unlink()
        library.delete_folder(self.output, "Pesquisa", move_to_root=True)
        self.assertEqual(library.read_library(self.output)[0].rel_stem, "projeto")
        self.assertEqual(cu.read_json(plaud.imported_path())["ble:key"]["file"], "projeto.ogg")
        self.assertEqual(drive.read_manifest()["projeto.md"]["drive_file_id"], "remote")
        self.assertIn(self.output / "projeto.ogg", cu.recording_history())

    def test_failed_manifest_write_rolls_back_files_and_history(self):
        library.create_folder(self.output, "Equipe")
        audio = self.output / "base.ogg"
        audio.write_bytes(b"audio")
        audio.with_suffix(".md").write_text("Transcrição")
        cu.append_history({"event": "recorded", "audio_path": str(audio)})
        cu.write_json_atomic(drive.manifest_path(), {"base.md": {"drive_file_id": "remote"}})
        write = cu.write_text_atomic

        def fail(path, value):
            if path == drive.manifest_path():
                raise OSError("Manifesto indisponível")
            return write(path, value)

        record, = library.read_library(self.output)
        with patch.object(cu, "write_text_atomic", side_effect=fail), self.assertRaises(OSError):
            library.move_recording(record, "Equipe")
        self.assertEqual(library.read_library(self.output)[0].files, record.files)
        self.assertEqual(list((self.output / "Equipe").iterdir()), [])
        self.assertIn(audio, cu.recording_history())
        self.assertIn("base.md", drive.read_manifest())

    def test_drive_subfolder_mirroring_preserves_remote_file_ids_and_incremental_dedup(self):
        cu.update_config({"gdrive_enabled": True, "gdrive_folder_id": "root-id", "gdrive_account_email": "mock"})
        library.create_folder(self.output, "Equipe")
        (self.output / "Equipe" / "pauta.md").write_text("Pauta da equipe")
        (self.output / "pauta.md").write_text("Pauta da raiz")
        service = MagicMock()
        files = service.files.return_value
        remote_folders = {"Equipe": "team-id"}
        files.list.return_value.execute.side_effect = lambda **_: {
            "files": [{"name": name, "id": sid} for name, sid in remote_folders.items()]}
        files.generateIds.return_value.execute.side_effect = [{"ids": ["root-file"]}, {"ids": ["team-file"]}]
        files.create.return_value.execute.return_value = {"id": "research-id"}
        with (patch.object(gdrive_worker, "service_for", return_value=service),
              patch.object(gdrive_worker, "credentials"),
              patch.object(gdrive_worker, "media_for", return_value=MagicMock()),
              patch.multiple(cu, SYNCING_PATH=self.state / "syncing.json", SYNC_ERROR_PATH=self.state / "error.json")):
            self.assertEqual(gdrive_worker.run_sync(None)["uploaded"], 2)
            self.assertEqual([call.kwargs["body"]["parents"] for call in files.create.call_args_list],
                             [["root-id"], ["team-id"]])
            self.assertEqual(gdrive_worker.run_sync("Equipe/pauta")["skipped"], 1)
            self.assertEqual(gdrive_worker.run_sync("pauta")["skipped"], 1)
            library.rename_folder(self.output, "Equipe", "Pesquisa")
            self.assertEqual(gdrive_worker.run_sync(None)["updated"], 1)
            self.assertEqual(files.create.call_args.kwargs["body"], {
                "name": "Pesquisa", "mimeType": drive.FOLDER_MIME, "parents": ["root-id"]})
            self.assertEqual(files.update.call_args.kwargs, {
                "fileId": "team-file", "body": {"name": "pauta.md"}, "fields": "id",
                "addParents": "research-id", "removeParents": "team-id"})
            remote_folders["Pesquisa"] = "research-id"
            self.assertEqual(gdrive_worker.run_sync(None)["skipped"], 2)
            record = next(r for r in library.read_library(self.output) if r.folder == "Pesquisa")
            library.rename_recording(record, "Pauta da equipe")
            record = next(r for r in library.read_library(self.output) if r.folder == "Pesquisa")
            new = library.move_recording(record, "")
            self.assertEqual(gdrive_worker.run_sync(new)["updated"], 1)
            self.assertEqual(files.update.call_args.kwargs["addParents"], "root-id")
            self.assertEqual(files.update.call_args.kwargs["removeParents"], "research-id")
            self.assertEqual(drive.read_manifest()["Pauta_da_equipe.md"]["drive_file_id"], "team-file")
            self.assertEqual(files.generateIds.call_count, 2)
