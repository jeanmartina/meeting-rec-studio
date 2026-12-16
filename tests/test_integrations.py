"""Exercise summary, PDF, Drive and Plaud workflows with temporary local data."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SOURCE = Path(__file__).resolve().parents[1] / "src/meeting_rec"
sys.path.insert(0, str(SOURCE))

import ai_summarizer as ai
import config_utils as cu
import gdrive_sync as drive
import gdrive_worker as worker
import plaud_importer as plaud
import studio_library as library


class LocalFixture(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(work)
        self.state = self.root / "state"
        self.output = self.root / "Transcripts"
        self.output.mkdir()
        self.enterContext(patch.multiple(cu, STATE_DIR=self.state, CONFIG_PATH=self.state / "config.json",
                                        ACTIVE_PATH=self.state / "active.json",
                                        SUMMARIZING_PATH=self.state / "summarizing.json",
                                        HISTORY_PATH=self.state / "history.jsonl", LOG_PATH=self.state / "meeting-rec.log"))
        self.config = {**cu.DEFAULT_CONFIG, "output_dir": str(self.output)}
        cu.save_config(self.config)


class SummaryTests(LocalFixture):
    def test_model_normalization_and_cache_choices(self):
        self.assertEqual(ai.normalize_model_and_effort("codex", "GPT-6.2-Sol xhigh", ""),
                         ("gpt-6.2-sol", "xhigh"))
        self.assertEqual(ai.normalize_model_and_effort("claude", "Claude-Opus-4-6 HIGH", "low"),
                         ("claude-opus-4-6", "low"))
        cache = self.root / ".codex" / "models_cache.json"
        cu.write_json_atomic(cache, {"models": [{"slug": "gpt-6.2-sol"}, {"slug": "gpt-custom"},
                                                {"slug": "Invalid Display Name"}]})
        with patch.object(cu, "HOME", self.root):
            models = ai.available_models("codex")
        self.assertEqual(models.count("gpt-6.2-sol"), 1)
        self.assertIn("gpt-custom", models)
        self.assertNotIn("Invalid Display Name", models)

    def test_reasoning_effort_arguments(self):
        def run(args, **_kwargs):
            if args[0] == "/mock/codex":
                self.assertIn('model_reasoning_effort="xhigh"', args)
                self.assertIn("gpt-6.2-sol", args)
                Path(args[args.index("--output-last-message") + 1]).write_text("Done")
            elif args[1] == "--help":
                return subprocess.CompletedProcess(args, 0, "  --effort <level>  Effort\n", "")
            else:
                self.assertIn("--effort", args)
                self.assertEqual(args[args.index("--effort") + 1], "high")
            return subprocess.CompletedProcess(args, 0, "Done", "")

        ai.claude_supports_effort.cache_clear()
        self.addCleanup(ai.claude_supports_effort.cache_clear)
        with patch.object(ai, "locate_cli", side_effect=lambda key: "/mock/" + key), \
                patch.object(ai.subprocess, "run", side_effect=run):
            self.assertEqual(ai.run_cli("codex", "GPT-6.2-Sol xhigh", "Synthetic"), "Done")
            self.assertEqual(ai.run_cli("claude", "sonnet", "Synthetic", effort="high"), "Done")
        with patch.object(ai, "locate_cli", return_value="/older/claude"), \
                patch.object(ai, "claude_supports_effort", return_value=False), \
                patch.object(ai.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Done", "")) as run:
            ai.run_cli("claude", "sonnet", "Synthetic", effort="high")
        self.assertNotIn("--effort", run.call_args.args[0])
        self.assertIn("esforço padrão", cu.LOG_PATH.read_text())

    def test_cli_failures_surface_auth_or_model_without_logging_credentials(self):
        failure = subprocess.CompletedProcess([], 1, "Error: authorization: Bearer private-synthetic-secret",
                                               "Your access token could not be refreshed. Please log out and sign in again.")
        with patch.object(ai, "locate_cli", return_value="/mock/codex"), \
                patch.object(ai.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "env -u CODEX_HOME codex login"):
                ai.run_cli("codex", "", "Synthetic")
        text = cu.LOG_PATH.read_text()
        self.assertIn("could not be refreshed", text)
        self.assertIn("stdout", text)
        self.assertNotIn("private-synthetic-secret", text)
        event = {"type": "turn.failed", "error": {"message": "Invalid model: fixture-model"}}
        failure = subprocess.CompletedProcess([], 1, json.dumps(event), "")
        with patch.object(ai, "locate_cli", return_value="/mock/codex"), \
                patch.object(ai.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "Invalid model: fixture-model"):
                ai.run_cli("codex", "fixture-model", "Synthetic")

    def test_authentication_launcher_targets_desktop_codex_session(self):
        with patch.object(ai, "locate_cli", side_effect=lambda key: "/mock/" + key):
            self.assertEqual(ai.login_command("codex")[-5:], ["env", "-u", "CODEX_HOME", "/mock/codex", "login"])
            self.assertEqual(ai.login_command("claude")[-3:], ["/mock/claude", "auth", "login"])

    def example(self, code):
        path = self.output / f"fixture_{code}.md"
        path.write_text(f"# Transcrição\n- **Idioma(s) detectado(s):** ({code}, 99%)\n"
                        "- **Modo:** Nota Rápida\n\n---\n\nMeeting text.\n")
        return path

    def test_pt_summary_and_bilingual_en_es_it(self):
        for code in ("pt", "en", "es", "it"):
            with self.subTest(code=code):
                path = self.example(code)
                response = {"title": "Revisão", "languages": [code], "pt": "### Decisão\nAprovada.",
                            "original": {code: "### Original\nComplete summary."} if code != "pt" else {}}
                with patch.object(ai, "run_cli", return_value=json.dumps(response)) as invoke:
                    result = ai.summarize(path, provider="claude" if code == "es" else "codex")
                meta, pt, other = ai.split_summary(result.read_text())
                self.assertEqual(meta["Template"], "nota_pessoal")
                self.assertEqual(meta["Bilingual"], "Não" if code == "pt" else "Sim")
                self.assertIn("Aprovada.", pt)
                self.assertEqual(bool(other), code != "pt")
                self.assertIn("Meeting text.", invoke.call_args.args[2])
                if other:
                    self.assertIn(ai.LANGUAGE_NAMES[code], other)
                self.assertFalse(cu.SUMMARIZING_PATH.exists())

    def test_mixed_languages_can_be_detected_from_content(self):
        path = self.example("pt")
        response = {"languages": ["pt", "en"], "pt": "Resumo", "original": {"en": "Summary"}}
        with patch.object(ai, "run_cli", return_value=json.dumps(response)):
            meta, _, other = ai.split_summary(ai.summarize(path).read_text())
        self.assertEqual(meta["Idioma(s) da reunião"], "Português, English")
        self.assertIn("Summary", other)

    def test_missing_original_preserves_previous_summary(self):
        path = self.example("en")
        output = path.with_name(path.stem + ai.SUMMARY_SUFFIX)
        output.write_text("Preserved")
        with patch.object(ai, "run_cli", return_value='{"languages":["en"],"pt":"Resumo","original":{}}'):
            with self.assertRaisesRegex(ValueError, "idiomas originais"):
                ai.summarize(path)
        self.assertEqual(output.read_text(), "Preserved")
        self.assertFalse(cu.SUMMARIZING_PATH.exists())

    def test_custom_overrides_and_long_transcript(self):
        ai.save_template("nota_pessoal", "### Ações personalizadas")
        ai.save_template("meu_template", "### Minha seção")
        self.assertIn("personalizadas", ai.load_template("nota_pessoal"))
        self.assertIn("meu_template", dict(ai.list_templates()))
        with self.assertRaises(ValueError):
            ai.save_template("../escape", "bad")
        path = self.output / "long.txt"
        path.write_text("Plan the accessibility audit.\n" * 5500)
        calls = []

        def respond(_provider, _model, prompt, **_kwargs):
            calls.append(len(prompt))
            if "3.000 caracteres" in prompt:
                return '{"languages":["en"],"notes":"Plan an audit."}'
            self.assertIn("### Minha seção", prompt)
            return '{"languages":["en"],"pt":"Agendar auditoria.","original":{"en":"Plan an audit."}}'

        with patch.object(ai, "run_cli", side_effect=respond):
            summary = ai.summarize(path, "meu_template")
        self.assertGreater(len(calls), 2)
        self.assertLess(max(calls), ai.MAX_CHARS + 2500)
        self.assertIn("Agendar auditoria.", summary.read_text())

    def test_cli_adapters_pass_stdin_and_capture_final_message(self):
        def run(argv, **kwargs):
            self.assertEqual(kwargs["input"], "Prompt and transcript")
            self.assertNotIn("Prompt and transcript", argv)
            if argv[0] == "/mock/codex":
                self.assertIn("--skip-git-repo-check", argv)
                Path(argv[argv.index("--output-last-message") + 1]).write_text("Final Codex")
                return subprocess.CompletedProcess(argv, 0, "Other output", "")
            self.assertIn("-p", argv)
            self.assertIn("--model", argv)
            return subprocess.CompletedProcess(argv, 0, "Final Claude", "")

        with patch.object(ai, "locate_cli", side_effect=lambda key: "/mock/" + key), \
                patch.object(ai.subprocess, "run", side_effect=run):
            self.assertEqual(ai.run_cli("codex", "", "Prompt and transcript"), "Final Codex")
            self.assertEqual(ai.run_cli("claude", "sonnet", "Prompt and transcript"), "Final Claude")


class PDFTests(LocalFixture):
    def test_real_multipage_pdf_and_section_selection(self):
        path = self.output / "fixture.summary.md"
        path.write_text("# Reunião\n- **Título:** Reunião de avaliação\n- **Duração:** 01:10\n"
                        "- **Idioma(s) da reunião:** Português, English\n- **Template:** reuniao_executiva\n\n"
                        f"{ai.PT_HEADING}\n\n### Ações\n\n"
                        "| Ação | Responsável | Prazo |\n| --- | --- | --- |\n| Rever | João | Amanhã |\n\n"
                        + "- Revisão da apresentação.\n" * 170
                        + f"\n---\n\n{ai.ORIGINAL_HEADING} (English)\n\n### Decisions\n\nOriginal text.\n")
        python = cu.VENV_PYTHON if cu.VENV_PYTHON.is_file() else Path(sys.executable)
        for section in ("all", "pt", "original"):
            with self.subTest(section=section):
                pdf = self.root / (section + ".pdf")
                subprocess.run([str(python), str(SOURCE / "pdf_exporter.py"), str(path),
                                "--section", section, "--output", str(pdf)], check=True, capture_output=True)
                content = pdf.read_bytes()
                self.assertTrue(content.startswith(b"%PDF-"))
                self.assertGreater(len(content), 2000)
                info = subprocess.check_output(["pdfinfo", str(pdf)], text=True)
                pages = int(next(line.split()[-1] for line in info.splitlines() if line.startswith("Pages:")))
                self.assertGreaterEqual(pages, 2 if section != "original" else 1)
                text = subprocess.check_output(["pdftotext", str(pdf), "-"], text=True)
                self.assertIn("Reunião de avaliação", text)
                self.assertIn(f"Página 1 de {pages}", text)
                self.assertEqual("João" in text, section != "original")
                self.assertEqual("Original text." in text, section != "pt")


class DriveTests(LocalFixture):
    def test_folder_listing_pages_and_search(self):
        service = MagicMock()
        request = service.files.return_value.list.return_value
        request.execute.side_effect = [
            {"files": [{"id": "1", "name": "Pesquisa"}], "nextPageToken": "second"},
            {"files": [{"id": "2", "name": "Reuniões"}]},
        ]
        self.assertEqual(drive.list_folders(service, "root", "UNI"), [{"id": "2", "name": "Reuniões"}])
        self.assertIn("'root' in parents", service.files.return_value.list.call_args.kwargs["q"])
        self.assertEqual(service.files.return_value.list.call_args.kwargs["pageToken"], "second")

    def test_incremental_sync_filter_and_in_place_rename(self):
        service = MagicMock()
        files = service.files.return_value
        files.generateIds.return_value.execute.side_effect = [{"ids": ["text-id"]}, {"ids": ["audio-id"]}]
        text = self.output / "meeting.md"
        text.write_text("First version.")
        (self.output / "meeting.mp3").write_bytes(b"audio")
        (self.output / "omit.pdf").write_bytes(b"unrelated")
        cu.update_config({"gdrive_enabled": True, "gdrive_folder_id": "folder", "gdrive_account_email": "mock"})
        with patch.object(worker, "service_for", return_value=service), patch.object(worker, "credentials"), \
                patch.object(worker, "media_for", return_value=MagicMock()), \
                patch.multiple(cu, SYNCING_PATH=self.state / "syncing.json", SYNC_ERROR_PATH=self.state / "error.json"):
            self.assertEqual(worker.run_sync(None), {"uploaded": 1, "updated": 0, "skipped": 0, "failed": 0})
            self.assertEqual(worker.run_sync("meeting")["skipped"], 1)
            text.write_text("Updated notes.")
            self.assertEqual(worker.run_sync("meeting")["updated"], 1)
            self.assertEqual(files.update.call_args.kwargs["fileId"], "text-id")
            cu.update_config({"gdrive_sync_audio": True})
            self.assertEqual(worker.run_sync(None)["uploaded"], 1)
            record, = library.read_library(self.output)
            new = library.rename_recording(record, "Renamed")
            self.assertEqual(worker.run_sync(new)["updated"], 2)
            self.assertEqual(files.create.call_count, 2)
            self.assertEqual(drive.read_manifest()["Renamed.md"]["drive_file_id"], "text-id")

    def test_desktop_oauth_client_import_is_private(self):
        source = self.root / "oauth.json"
        source.write_text(json.dumps({"installed": {"client_id": "mock", "client_secret": "mock",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token"}}))
        worker.import_client(source)
        self.assertEqual(worker.client_path().stat().st_mode & 0o777, 0o600)


class PlaudTests(LocalFixture):
    def test_simulated_mount_detection_discovery_copy_and_dedup(self):
        base = self.root / "media"
        mount = base / "PLAUD_NOTE"
        recordings = mount / "RECORD"
        recordings.mkdir(parents=True)
        source = recordings / "Recording.AAC"
        content = b"synthetic audio"
        source.write_bytes(content)
        (recordings / "Notes.txt").write_text("unrelated")
        (recordings / "Fake.mp3").symlink_to(source)
        bus = self.root / "usb" / "2-3"
        bus.mkdir(parents=True)
        (bus / "manufacturer").write_text("NiceBuild")
        words = plaud.keywords(self.config)
        self.assertTrue(plaud.usb_found(words, bus.parent))
        self.assertEqual(plaud.find_mounts(words, [base]), {mount})
        self.assertEqual(plaud.find_mounts(words, [], [("Plaud", mount)]), {mount})
        _, _, items = plaud.scan(mount)
        self.assertEqual(len(items), 1)
        paths, errors = plaud.copy_recordings(items, self.output)
        self.assertEqual(errors, [])
        self.assertEqual(paths[0].suffix, ".AAC")
        self.assertEqual(paths[0].read_bytes(), content)
        self.assertEqual(source.read_bytes(), content)
        self.assertEqual(plaud.discover(mount), [])
        self.assertEqual(plaud.copy_recordings(items, self.output), ([], []))
        self.assertIn(items[0].key, cu.read_json(plaud.imported_path()))

    def test_summary_and_pdf_are_recording_sidecars(self):
        for name in ("meeting.md", "meeting.summary.md", "meeting.summary.pdf"):
            (self.output / name).write_text("test")
        record, = library.read_library(self.output)
        new = library.rename_recording(record, "novo")
        self.assertEqual(new, "novo")
        self.assertEqual({p.name for p in self.output.iterdir()},
                         {"novo.md", "novo.summary.md", "novo.summary.pdf"})
