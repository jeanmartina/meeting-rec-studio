"""GTK controls for local summaries, Drive folder selection, and Plaud imports."""

from __future__ import annotations

import re
import threading
from datetime import datetime
from pathlib import Path

from gi.repository import Gdk, GLib, Gtk, Pango

import ai_summarizer as ai
import config_utils as cu
import gdrive_sync as drive
import plaud_importer as plaud

RECORDER = str(cu.HOME / ".local/bin/meeting-rec")


def combo(options, selected):
    widget = Gtk.ComboBoxText()
    for key, name in options:
        widget.append(key, name)
    if not widget.set_active_id(selected):
        widget.set_active(0)
    return widget


def title(text):
    return Gtk.Label(label=text, xalign=0, wrap=True)


def button(text, handler):
    widget = Gtk.Button(label=text)
    widget.connect("clicked", handler)
    return widget


def add(box, *children):
    for child in children:
        box.pack_start(child, False, False, 0)


def page(notebook, name):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9, margin=14)
    notebook.append_page(box, Gtk.Label(label=name))
    return box


class StudioIntegrations:
    def background(self, work, done):
        app = self.get_application()
        app.hold()

        def run():
            try:
                result, error = work(), ""
            except (OSError, ValueError, RuntimeError, GLib.Error) as exc:
                result, error = None, str(exc)
            GLib.idle_add(finish, result, error)

        def finish(result, error):
            try:
                if not self.closed:
                    done(result, error)
            finally:
                app.release()
            return False

        threading.Thread(target=run, daemon=True).start()

    def build_integrations(self, layout):
        strip = Gtk.Box(spacing=8, margin_start=16, margin_end=16, margin_top=8)
        self.drive_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        strip.pack_start(self.drive_label, True, True, 0)
        self.sync_button = button("🔄 Sincronizar", self.sync_library)
        self.plaud_button = button("📥 Plaud", self.open_plaud)
        add(strip, self.sync_button, button("Pasta do Drive…", self.pick_drive), self.plaud_button)
        add(layout, strip)
        self.plaud_hint = title(plaud.USB_ONLY)
        self.plaud_hint.set_no_show_all(True)
        add(layout, self.plaud_hint)
        self.drive_cfg = cu.load_config()
        self.drive_manifest = {}
        self.drive_job = self.drive_error = self.summary_job = None
        self.plaud_result = (False, [], [])
        self.plaud_watcher = plaud.VolumeWatcher(self.on_plaud)

    def refresh_integrations(self):
        self.drive_cfg = cfg = cu.load_config()
        self.drive_manifest = drive.read_manifest()
        self.drive_job = cu.read_json_if_alive(cu.SYNCING_PATH)
        self.drive_error = cu.read_json(cu.SYNC_ERROR_PATH)
        self.summary_job = cu.read_json_if_alive(cu.SUMMARIZING_PATH)
        email = cfg["gdrive_account_email"]
        folder = cfg["gdrive_folder_path"] or cfg["gdrive_folder_name"]
        if self.drive_job:
            status = "☁️ Sincronizando…"
        elif self.drive_error and cfg["gdrive_enabled"]:
            status = "⚠️ Erro no Drive — " + str(self.drive_error.get("error", ""))
        elif cfg["gdrive_enabled"]:
            status = f"☁️ Drive · {folder} · {email}"
        elif email:
            status = f"☁️ Drive · Selecionar pasta · {email}"
        else:
            status = "Drive desconectado"
        self.drive_label.set_text(status)
        self.drive_label.set_tooltip_text(status)
        self.sync_button.set_sensitive(cfg["gdrive_enabled"] and not self.drive_job)

    def sync_library(self, _widget=None, stem=None):
        self.sync_button.set_sensitive(False)

        def done(ok, detail):
            self.refresh_integrations()
            self._refresh_status()
            if ok:
                self._set_feedback(detail)
            else:
                self._error("Não foi possível sincronizar tudo", detail)

        self._launch(RECORDER, "sync", *([stem] if stem else []), done=done)

    def record_drive_status(self, record):
        paths = [path for path in record.files
                 if drive.eligible(path, self.drive_cfg["gdrive_sync_audio"])]
        return drive.recording_status(paths, self.drive_cfg, self.drive_manifest, self.drive_job, self.drive_error)

    def build_summary(self, notebook):
        tab = page(notebook, "✨ Resumo")
        controls = Gtk.Box(spacing=6)
        self.template = combo(ai.list_templates(), self.drive_cfg["default_meeting_template"])
        controls.pack_start(self.template, True, True, 0)
        self.generate = button("⚡ Gerar / Regerar", self.generate_summary)
        self.pdf = button("📄 Gerar PDF", self.make_pdf)
        self.copy_summary = button("📋 Copiar Resumo", self.copy_summary_text)
        add(controls, self.generate, self.pdf, self.copy_summary)
        add(tab, controls)
        view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            left_margin=18, right_margin=18, top_margin=14, pixels_below_lines=4)
        view.get_style_context().add_class("transcript")
        self.summary_buffer = view.get_buffer()
        for index, scale in enumerate((1.4, 1.25, 1.12), 1):
            self.summary_buffer.create_tag(f"h{index}", weight=Pango.Weight.BOLD, scale=scale,
                                           foreground="#286044", pixels_above_lines=8)
        self.summary_buffer.create_tag("strong", weight=Pango.Weight.BOLD)
        self.summary_buffer.create_tag("table", family="monospace", foreground="#34584a")
        scroll = Gtk.ScrolledWindow()
        scroll.add(view)
        tab.pack_start(scroll, True, True, 0)

    def render_summary(self, record):
        selected = (self.drive_cfg["default_note_template"] if record.mode == "Nota Rápida"
                    else self.drive_cfg["default_meeting_template"])
        existing = self.template.get_active_id()
        self.template.remove_all()
        for key, name in ai.list_templates():
            self.template.append(key, name)
        if not self.template.set_active_id(selected or existing):
            self.template.set_active(0)
        buffer = self.summary_buffer
        buffer.set_text("")
        if not record.summary_content:
            buffer.set_text("Gere um resumo a partir da transcrição.")
            return
        meta, pt, original = ai.split_summary(record.summary_content)
        content = "\n\n".join(filter(None, [f"# {meta['Título']}" if meta.get("Título") else "", pt, original]))
        for line in content.splitlines():
            end = buffer.get_end_iter()
            heading = re.match(r"^(#{1,6})\s+(.+)$", line)
            if heading:
                buffer.insert_with_tags_by_name(end, heading[2] + "\n", f"h{min(3, len(heading[1]))}")
            elif line.startswith("|"):
                if not re.fullmatch(r"[|:\s-]+", line):
                    buffer.insert_with_tags_by_name(end, line + "\n", "table")
            else:
                line = re.sub(r"^[-*] ", "• ", line)
                for index, part in enumerate(re.split(r"\*\*([^*]+)\*\*", line)):
                    if index % 2:
                        buffer.insert_with_tags_by_name(buffer.get_end_iter(), part, "strong")
                    else:
                        buffer.insert(buffer.get_end_iter(), part)
                buffer.insert(buffer.get_end_iter(), "\n")

    def summary_status(self, record, mutable):
        self.generate.set_sensitive(record.transcribed and mutable and not self.summary_job)
        self.pdf.set_sensitive(bool(record.summary_md) and mutable)
        self.copy_summary.set_sensitive(bool(record.summary_content))

    def document_job(self, command, running, success):
        self.action_running = True
        self._refresh_status()
        self._set_feedback(running, temporary=False)

        def done(ok, detail):
            self.action_running = False
            self._refresh_status()
            self._queue_scan()
            self._set_feedback(success if ok else "")
            if not ok:
                self._error("Operação não concluída", detail)

        self._launch(*command, done=done)

    def generate_summary(self, _widget):
        record = self.selected
        path = record.markdown or record.text
        template_id = self.template.get_active_id()
        if path and template_id and self._can_change(record):
            self.document_job([RECORDER, "summarize", str(path), "--template", template_id],
                              "✨ Gerando resumo…", "Resumo gerado.")

    def copy_summary_text(self, _widget):
        text = self.selected.summary_content
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(text, -1)
        if not cu.copy_text_to_clipboard(text):
            clipboard.store()
        self._set_feedback("Resumo copiado.")

    def make_pdf(self, _widget):
        record = self.selected
        if not record.summary_md or not self._can_change(record):
            return
        dialog, box = self._dialog("Exportar resumo em PDF", "Gerar PDF")
        _, _, original = ai.split_summary(record.summary_content)
        options = (("all", "Ambos"), ("pt", "Português"), ("original", "Idioma Original"))
        section = combo(options if original else (options[1],), "all")
        add(box, title("Versão para exportar"), section)
        open_pdf = Gtk.CheckButton(label="Abrir PDF após gerar", active=True)
        save_as = Gtk.CheckButton(label="Salvar uma cópia em outro local…")
        add(box, save_as, open_pdf)
        dialog.show_all()
        accepted = dialog.run() == Gtk.ResponseType.OK
        chosen, extra, open_after = section.get_active_id(), save_as.get_active(), open_pdf.get_active()
        dialog.destroy()
        if not accepted:
            return
        default = record.summary_md.with_suffix(".pdf")
        output = default
        if extra:
            chooser = Gtk.FileChooserDialog(title="Salvar cópia do PDF", transient_for=self,
                                            action=Gtk.FileChooserAction.SAVE)
            chooser.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Salvar", Gtk.ResponseType.OK)
            chooser.set_do_overwrite_confirmation(True)
            chooser.set_current_name(default.name)
            accepted = chooser.run() == Gtk.ResponseType.OK
            if accepted:
                output = Path(chooser.get_filename())
                if output.suffix.lower() != ".pdf":
                    output = output.with_name(output.name + ".pdf")
            chooser.destroy()
            if not accepted:
                return

        def after(ok, detail):
            self.action_running = False
            self._queue_scan()
            self._refresh_status()
            if not ok:
                self._error("Erro ao exportar PDF", detail)
                return
            if output.resolve() != default.resolve():
                try:
                    from tempfile import NamedTemporaryFile
                    import shutil

                    with NamedTemporaryFile(dir=output.parent, prefix=".meeting-rec-", delete=False) as handle:
                        staged = Path(handle.name)
                        try:
                            with default.open("rb") as source:
                                shutil.copyfileobj(source, handle)
                            handle.close()
                            staged.replace(output)
                        finally:
                            staged.unlink(missing_ok=True)
                except OSError as exc:
                    self._error("O PDF está na biblioteca. Não foi possível salvar a cópia", str(exc))
                    return
            self._set_feedback("PDF gerado.")
            if open_after:
                self._launch("xdg-open", str(output))

        self.action_running = True
        self._refresh_status()
        self._launch(RECORDER, "export-pdf", str(record.summary_md), "--section", chosen, done=after)

    def ai_preferences(self, notebook, cfg):
        box = page(notebook, "IA & Templates")
        auto = Gtk.CheckButton(label="Gerar resumo automaticamente após transcrever", active=cfg["auto_summarize"])
        providers = [(key, name if ai.locate_cli(key) else f"{name} · CLI indisponível")
                     for key, name in ai.PROVIDERS.items()]
        provider = combo(providers, cfg["ai_provider"])
        model = Gtk.Entry(text=cfg["ai_model"], placeholder_text="Padrão do CLI")
        meeting = combo(ai.list_templates(), cfg["default_meeting_template"])
        note = combo(ai.list_templates(), cfg["default_note_template"])
        add(box, auto, title("CLI autenticado"), provider, title("Modelo"), model,
            title("Template padrão de reunião"), meeting, title("Template padrão de Nota Rápida"), note)
        add(box, title("O CLI usa sua sessão autenticada. O provedor selecionado recebe o texto da reunião."))
        add(box, button("Editar templates…", lambda _: self.template_editor(meeting, note)))
        return lambda: {"auto_summarize": auto.get_active(), "ai_provider": provider.get_active_id(),
                        "ai_model": model.get_text().strip(), "default_meeting_template": meeting.get_active_id(),
                        "default_note_template": note.get_active_id()}

    def template_editor(self, *defaults):
        dialog, box = self._dialog("Templates de resumo", "Fechar")
        dialog.set_default_size(680, 480)
        listing = combo(ai.list_templates(), "reuniao_executiva")
        editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
        buffer = editor.get_buffer()
        scroll = Gtk.ScrolledWindow()
        scroll.add(editor)
        add(box, listing)
        box.pack_start(scroll, True, True, 0)
        message = title("")
        controls = Gtk.Box(spacing=8)
        add(box, controls, message)

        def refresh(selected):
            for widget in (listing, *defaults):
                key = selected if widget == listing else widget.get_active_id()
                widget.remove_all()
                for template_id, name in ai.list_templates():
                    widget.append(template_id, name)
                if not widget.set_active_id(key or ""):
                    widget.set_active(0)

        def changed(widget):
            key = widget.get_active_id()
            if key:
                buffer.set_text(ai.load_template(key))
                remove.set_sensitive(ai.template_path(key).exists())

        def edit(action):
            key = listing.get_active_id()
            content = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            try:
                if action == "delete":
                    confirm = Gtk.MessageDialog(transient_for=dialog, modal=True, buttons=Gtk.ButtonsType.OK_CANCEL,
                                                text="Remover o template salvo ou restaurar a versão incluída?")
                    response = confirm.run()
                    confirm.destroy()
                    if response != Gtk.ResponseType.OK:
                        return
                    ai.template_path(key).unlink()
                    refresh(key)
                elif action == "save":
                    ai.save_template(key, content)
                    remove.set_sensitive(True)
                else:
                    naming, pane = self._dialog("ID do template", "Salvar")
                    naming.set_transient_for(dialog)
                    entry = Gtk.Entry(activates_default=True)
                    add(pane, title("Use letras, números, hífen ou sublinhado."), entry)
                    naming.show_all()
                    response, name = naming.run(), entry.get_text().strip()
                    naming.destroy()
                    if response != Gtk.ResponseType.OK:
                        return
                    if name in dict(ai.list_templates()):
                        raise ValueError("Já existe um template com esse ID.")
                    ai.save_template(name, content if action == "duplicate" else "### Resumo\n")
                    refresh(name)
                message.set_text("Templates atualizados.")
            except (OSError, ValueError) as exc:
                message.set_text(str(exc))

        remove = button("Remover / Restaurar", lambda _: edit("delete"))
        add(controls, button("Salvar edição", lambda _: edit("save")),
            button("Novo", lambda _: edit("new")), button("Duplicar", lambda _: edit("duplicate")), remove)
        listing.connect("changed", changed)
        changed(listing)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def drive_preferences(self, notebook, cfg):
        box = page(notebook, "Google Drive")
        account = title("")
        guidance = title("No Google Cloud, ative a API Google Drive. Em Google Auth Platform, "
                         "use o modo de teste e adicione seu e-mail como usuário de teste. "
                         "Crie um cliente OAuth do tipo Aplicativo para computador e importe o JSON.")
        guidance.set_max_width_chars(65)
        auto = Gtk.CheckButton(label="Sincronizar após transcrição, resumo e PDF", active=cfg["gdrive_auto_sync"])
        audio = Gtk.CheckButton(label="Sincronizar também os áudios", active=cfg["gdrive_sync_audio"])
        actions = Gtk.Box(spacing=6)
        status = title("")
        add(box, account, guidance, actions, auto, audio, status)

        def update():
            current = cu.load_config()
            account.set_text("Conta · " + (current["gdrive_account_email"] or "Desconectada") + "\nPasta · "
                             + (current["gdrive_folder_path"] or "Nenhuma pasta selecionada"))
            pick.set_sensitive(bool(current["gdrive_account_email"]))
            disconnect.set_sensitive(bool(current["gdrive_account_email"]))

        def perform(command, *args):
            actions.set_sensitive(False)
            status.set_text("Conclua a autorização no navegador…" if command == "connect" else "Aguarde…")

            def done(_result, error):
                if box.get_parent() is None:
                    return
                actions.set_sensitive(True)
                status.set_text(error or "Configuração atualizada.")
                update()
                self.refresh_integrations()

            self.background(lambda: drive.call(command, *args), done)

        def choose_client(_widget):
            chooser = Gtk.FileChooserDialog(title="Importar credenciais OAuth do Google", transient_for=self,
                                            action=Gtk.FileChooserAction.OPEN)
            chooser.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Importar", Gtk.ResponseType.OK)
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.OK else None
            chooser.destroy()
            if path:
                perform("import-client", path)

        pick = button("Escolher pasta…", lambda _: (self.pick_drive(), update()))
        disconnect = button("Desconectar", lambda _: perform("disconnect"))
        add(actions, button("Importar JSON…", choose_client), button("Conectar", lambda _: perform("connect")),
            pick, disconnect)
        update()
        return lambda: {"gdrive_auto_sync": auto.get_active(), "gdrive_sync_audio": audio.get_active()}

    def pick_drive(self, _widget=None):
        if not cu.load_config()["gdrive_account_email"]:
            self._error("Google Drive desconectado", "Conecte sua conta em Preferências → Google Drive.")
            return
        dialog, box = self._dialog("Pasta de destino do Google Drive", "Usar esta pasta")
        dialog.set_default_size(550, 420)
        trail = [("root", "Meu Drive")]
        breadcrumb = title("")
        toolbar = Gtk.Box(spacing=6)
        search = Gtk.SearchEntry(placeholder_text="Buscar subpastas nesta pasta…")
        status = title("")
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        scroll = Gtk.ScrolledWindow()
        scroll.add(rows)
        busy, closed = False, False

        def filter_rows(row):
            return search.get_text().casefold() in row.folder["name"].casefold()

        def render(folders):
            for row in rows.get_children():
                rows.remove(row)
            for folder in folders:
                row = Gtk.ListBoxRow()
                row.folder = folder
                row.add(Gtk.Label(label="📁 " + folder["name"], xalign=0, margin=8))
                rows.add(row)
            rows.show_all()

        def request(command="list-folders", *params):
            nonlocal busy
            if busy:
                return
            busy = True
            toolbar.set_sensitive(False)
            rows.set_sensitive(False)
            dialog.set_response_sensitive(Gtk.ResponseType.OK, False)
            folder_id = trail[-1][0]
            breadcrumb.set_text(" / ".join(name for _, name in trail))
            status.set_text("Aguarde…")

            def done(result, error):
                nonlocal busy
                if closed:
                    return
                busy = False
                toolbar.set_sensitive(True)
                rows.set_sensitive(True)
                back.set_sensitive(len(trail) > 1)
                status.set_text(error)
                if error:
                    render([])
                    return
                if command == "create-folder":
                    trail.append((result["id"], result["name"]))
                    request()
                else:
                    render(result["folders"])
                    status.set_text("" if result["folders"] else "Nenhuma subpasta.")
                    dialog.set_response_sensitive(Gtk.ResponseType.OK, True)

            self.background(lambda: drive.call(command, folder_id, *params), done)

        def ascend(_widget):
            if len(trail) > 1:
                trail.pop()
                search.set_text("")
                request()

        def enter(_widget, row):
            if not busy:
                trail.append((row.folder["id"], row.folder["name"]))
                search.set_text("")
                request()

        def create(_widget):
            naming, pane = self._dialog("Nova pasta no Drive", "Criar")
            naming.set_transient_for(dialog)
            entry = Gtk.Entry(activates_default=True)
            add(pane, title("Nome da pasta"), entry)
            naming.show_all()
            response, name = naming.run(), entry.get_text().strip()
            naming.destroy()
            if response == Gtk.ResponseType.OK and name:
                request("create-folder", name)

        back = button("Voltar", ascend)
        add(toolbar, back, button("Nova pasta…", create))
        toolbar.pack_start(search, True, True, 0)
        add(box, breadcrumb, toolbar)
        box.pack_start(scroll, True, True, 0)
        add(box, status, title("Abra uma subpasta com clique duplo. Confirme para usar a pasta exibida acima."))
        rows.set_filter_func(filter_rows)
        rows.connect("row-activated", enter)
        search.connect("search-changed", lambda _: rows.invalidate_filter())
        dialog.show_all()
        request()
        accepted = dialog.run() == Gtk.ResponseType.OK
        closed = True
        dialog.destroy()
        if accepted:
            folder, name = trail[-1]
            cu.update_config({"gdrive_enabled": True, "gdrive_folder_id": folder, "gdrive_folder_name": name,
                              "gdrive_folder_path": " / ".join(name for _, name in trail)})
            self.refresh_integrations()
            self._refresh_status()

    def plaud_preferences(self, notebook, cfg):
        box = page(notebook, "Plaud USB")
        auto = Gtk.CheckButton(label="Detectar dispositivos Plaud automaticamente", active=cfg["plaud_auto_detect"])
        custom = Gtk.Entry(text=cfg["plaud_custom_path"], placeholder_text="Pasta personalizada (opcional)")
        words = Gtk.Entry(text=cfg["plaud_keywords"])
        add(box, auto, title("Pasta personalizada"), custom, title("Palavras para identificar o dispositivo"), words,
            button("🔍 Procurar Plaud agora", lambda _: self.open_plaud(path=Path(custom.get_text().strip())
                                                                      if custom.get_text().strip() else None)),
            button("📥 Importar áudios de pasta…", self.choose_plaud_folder))
        return lambda: {"plaud_auto_detect": auto.get_active(), "plaud_custom_path": custom.get_text().strip(),
                        "plaud_keywords": words.get_text().strip()}

    def on_plaud(self, usb, mounts, items):
        self.plaud_result = (usb, mounts, items)
        self.plaud_hint.set_visible(usb and not mounts)
        self.plaud_button.set_label(f"📥 Plaud · {len(items)}" if items else "📥 Plaud")
        context = self.plaud_button.get_style_context()
        if items or usb:
            context.add_class("suggested-action")
        else:
            context.remove_class("suggested-action")

    def choose_plaud_folder(self, _widget=None):
        chooser = Gtk.FileChooserDialog(title="Selecionar pasta de áudios", transient_for=self,
                                        action=Gtk.FileChooserAction.SELECT_FOLDER)
        chooser.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Procurar áudios", Gtk.ResponseType.OK)
        path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.OK else None
        chooser.destroy()
        if path:
            self.open_plaud(path=Path(path))

    def open_plaud(self, _widget=None, *, path=None):
        self.plaud_button.set_sensitive(False)
        mounts = [(mount.get_name(), Path(local)) for mount in self.plaud_watcher.monitor.get_mounts()
                  if (local := mount.get_root().get_path())]

        def done(result, error):
            self.plaud_button.set_sensitive(True)
            if error:
                self._error("Não foi possível procurar áudios", error)
            elif result[2]:
                self.plaud_dialog(result[2])
            else:
                usb, available, _ = result
                dialog, pane = self._dialog("Importar do Plaud", "Selecionar pasta…")
                add(pane, title(plaud.USB_ONLY if usb and not available
                                else "Nenhum áudio novo encontrado. Você pode selecionar uma pasta manualmente."))
                dialog.show_all()
                response = dialog.run()
                dialog.destroy()
                if response == Gtk.ResponseType.OK:
                    self.choose_plaud_folder()

        self.background(lambda: plaud.scan(path, gio_mounts=mounts), done)

    def plaud_dialog(self, items):
        dialog, box = self._dialog("Importar áudios do Plaud", "Importar selecionados")
        dialog.set_default_size(650, 400)
        scroll = Gtk.ScrolledWindow()
        listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=6)
        scroll.add(listing)
        box.pack_start(scroll, True, True, 0)
        choices = []
        for item in items:
            date = datetime.fromtimestamp(item.mtime_ns / 1e9).strftime("%d/%m/%Y %H:%M")
            check = Gtk.CheckButton(label=f"{item.relative} · {date} · {GLib.format_size(item.size)}", active=True)
            add(listing, check)
            choices.append((item, check))
        transcribe = Gtk.CheckButton(label="Transcrever automaticamente", active=True)
        summarize = Gtk.CheckButton(label="Gerar resumo após transcrever", active=True)
        transcribe.connect("toggled", lambda control: summarize.set_sensitive(control.get_active()))
        add(box, transcribe, summarize)
        dialog.show_all()
        accepted = dialog.run() == Gtk.ResponseType.OK
        selected = [item for item, check in choices if check.get_active()]
        should_transcribe, should_summarize = transcribe.get_active(), summarize.get_active()
        dialog.destroy()
        if not accepted or not selected:
            return
        directory = Path(cu.load_config()["output_dir"]).expanduser().resolve()
        self.plaud_button.set_sensitive(False)

        def run():
            paths, errors = plaud.copy_recordings(selected, directory)
            if should_transcribe:
                errors.extend(plaud.transcribe_imports(paths, directory, should_summarize))
            return len(paths), errors

        def finish(result, error):
            self.plaud_button.set_sensitive(True)
            self.plaud_watcher.refresh()
            self._queue_scan()
            count, errors = result or (0, [])
            message = f"{count} áudio(s) importado(s)."
            if error or errors:
                self._error(message, error or "\n".join(errors))
            else:
                self._set_feedback(message)

        self.background(run, finish)
