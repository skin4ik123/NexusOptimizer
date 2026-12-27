"""Common page of the PDF, photo and video sections."""
from __future__ import annotations

import os
import queue

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QSizePolicy,
                               QVBoxLayout, QWidget)

import NexusPDFOptimizer as core
from nexus_logic import SectionCore, plan_output
from nexus_ui import widgets as w
from nexus_ui.theme import THEME

t = core.t


def pil_to_pixmap(image) -> QPixmap:
    image = image.convert("RGBA")
    data = image.tobytes("raw", "RGBA")
    qimage = QImage(data, image.width, image.height, image.width * 4, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimage.copy())


def open_folder(folder: str):
    if folder:
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


class Page(QWidget):
    """A section page: header + body + optional bottom bar, with a toast host."""

    def __init__(self, app, title: str):
        super().__init__()
        self.setObjectName("Page")
        self.app = app
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 18, 28, 18)
        root.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.title_label = w.label(title, "title")
        head.addWidget(self.title_label)
        head.addStretch(1)
        self.badge = QLabel()
        self.badge.setObjectName("Badge")
        self.badge.hide()
        head.addWidget(self.badge)
        self.status_label = w.label(t("ready"), "secondary")
        head.addWidget(self.status_label)
        root.addLayout(head)
        self.body = root
        self.toasts = w.ToastHost(self)

    def set_status(self, text: str, kind: str = "muted"):
        self.status_label.setText(text)
        w.set_prop(self.status_label, "tone", {"ok": "ok", "warn": "warn", "err": "err"}.get(kind, ""))

    def set_badge(self, text: str):
        self.badge.setText(text)
        self.badge.setVisible(bool(text))

    def toast(self, text, kind="ok", action=None, timeout=6000):
        if action and isinstance(action[1], str):
            folder = action[1]
            action = (action[0], lambda f=folder: open_folder(f))
        return self.toasts.show(text, kind, action, timeout)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.toasts.place()

    # hooks for the window
    def on_theme(self):
        w.refresh_icons(self)

    def leave(self):
        pass


class FileSection(Page, SectionCore):
    FILE_FILTER = "All (*.*)"
    SETTINGS_PREFIX = "pdf"
    WORKERS_KEY = ""
    OUTDIR_KEY = ""
    FILES_LABEL = "pdf_files"
    START_LABEL = "compress_selected_pdf"
    SORT_KEY = ""
    PREVIEW = False
    EXTRA = None        # (label key, method name)
    MORE_SUMMARY = ""

    def __init__(self, app, title):
        Page.__init__(self, app, title)
        self.init_core(app)
        self._thumb_q = None
        self._thumb_cache = {}
        self._resume = set()
        self._plan_serial = 0
        self._build_list_card()
        self.settings_card = w.Card(spacing=12)
        self.body.addWidget(self.settings_card)
        self.more = w.Expander(t("more_settings"), t(self.MORE_SUMMARY) if self.MORE_SUMMARY else "")
        self.build_settings(self.settings_card.layout(), self.more.body_layout)
        self.settings_card.layout().addWidget(self.more)
        self._build_action_bar()
        self.apply_settings()
        self._plan_timer = QTimer(self)
        self._plan_timer.setSingleShot(True)
        self._plan_timer.setInterval(120)
        self._plan_timer.timeout.connect(self._read_plan)
        for edit in (self.rename_edit, self.outdir_edit):
            edit.textChanged.connect(self._refresh_actions)
        for name in ("fmt_combo", "codec_combo", "container_combo"):
            if hasattr(self, name):
                getattr(self, name).currentTextChanged.connect(self._refresh_actions)
        self.move_toggle.toggled.connect(self._refresh_actions)
        self.move_toggle.setToolTip(t("rename_original"))
        if self.THUMBS:
            self.list.model_.request_thumb = self._thumb_request
        self._refresh_actions()
        self._poll = QTimer(self)
        self._poll.setInterval(60)
        self._poll.timeout.connect(self.drain_messages)
        self._poll.start()
        self.ui_count_changed()

    # ------------------------------------------------------------- layout
    def _build_list_card(self):
        card = w.Card(spacing=8, margins=(12, 10, 12, 12))
        head = QHBoxLayout()
        head.setSpacing(6)
        title = w.label(t(self.FILES_LABEL), "strong")
        head.addWidget(title)
        self.count_label = w.label("0", "tertiary")
        head.addWidget(self.count_label)
        head.addStretch(1)
        self.commands = commands = w.CommandRow()
        self.btn_add = commands.add(w.button(t("add_files"), "plus", subtle=True))
        self.btn_add.clicked.connect(self.add_dialog)
        self.btn_remove = commands.add(w.button(t("remove"), "minus", subtle=True))
        self.btn_remove.clicked.connect(self.remove_selected)
        self.btn_clear = commands.add(w.button(t("clear_list"), "trash", subtle=True))
        self.btn_clear.clicked.connect(self.clear_files)
        self.btn_clear.setToolTip(f"{t('clear_list')} · Ctrl+Delete, Ctrl+Shift+N")
        commands.add_stretch()
        if self.EXTRA:
            key, method = self.EXTRA
            self.btn_extra = commands.add(w.button(t(key), "merge", subtle=True))
            self.btn_extra.clicked.connect(getattr(self, method))
        if self.PREVIEW:
            self.btn_preview = commands.add(w.button(t("preview"), "compare", subtle=True))
            self.btn_preview.clicked.connect(self.preview)
        self.sort_combo = QComboBox()
        self.sort_combo.setMinimumWidth(190)
        self._sort_labels = {t("sort_added"): "added", t("sort_name"): "name", t("sort_size"): "size"}
        self.sort_combo.addItems(list(self._sort_labels))
        current = self.settings.get(self.SORT_KEY, "added") if self.SORT_KEY else "added"
        self.sort_combo.setCurrentText(next((k for k, v in self._sort_labels.items() if v == current), t("sort_added")))
        self.sort_combo.currentTextChanged.connect(self._on_sort)
        head.addWidget(self.sort_combo)
        card.layout().addLayout(head)
        card.layout().addWidget(commands)
        hint = w.label(t("drop_strip"), "tertiary")
        card.layout().addWidget(hint)
        self.list = w.FileListView(t("empty_files_hint"))
        self.list.setMinimumHeight(96)   # gives way first when the window is short
        self.list.selectionModel().selectionChanged.connect(self._sync_selection)
        card.layout().addWidget(self.list, 1)
        self.body.addWidget(card, 1)

    def _build_action_bar(self):
        bar = w.Card(spacing=8, margins=(16, 10, 16, 12))
        self.toasts.above = bar
        self.plan = w.label("", "caption")
        self.plan.setTextFormat(Qt.TextFormat.PlainText)
        self.plan.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.plan.hide()
        bar.layout().addWidget(self.plan)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        keep = self.progress.sizePolicy()
        keep.setRetainSizeWhenHidden(False)
        self.progress.setSizePolicy(keep)
        self.progress.hide()
        bar.layout().addWidget(self.progress)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.summary_label = w.label("", "secondary", wrap=True)
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row.addWidget(self.summary_label, 1)
        self.btn_stop = w.button(t("stop_esc"), "stop", danger=True, big=True)
        self.btn_stop.clicked.connect(self._stop)
        self.btn_stop.hide()
        row.addWidget(self.btn_stop)
        self.btn_all = w.button("", subtle=True)
        self.btn_all.clicked.connect(self._start_all)
        row.addWidget(self.btn_all)
        self.btn_start = w.button(t(self.START_LABEL), "check", accent=True, big=True)
        self.btn_start.setToolTip("Ctrl+Enter")
        self.btn_start.clicked.connect(self.start)
        row.addWidget(self.btn_start)
        bar.layout().addLayout(row)
        self.body.addWidget(bar)

    def _start_all(self):
        self._force_all = True
        try:
            self.start()
        finally:
            self._force_all = False

    def _preview_path(self):
        return next((p for p in self.files if not self._selected or p in self._selected), None)

    def _refresh_actions(self, *_):
        if not hasattr(self, "_plan_timer"):
            return
        self._plan_serial += 1
        self._plan_timer.stop()
        self.plan.hide()
        self.move_toggle.setEnabled(not self._outdir() and not self.is_running)
        if self.is_running:
            self.btn_all.hide()
            return
        all_pending = self.pending_paths(True)
        chosen = self.pending_paths() if self._selected else all_pending
        if not chosen:
            text = t("not_eligible" if self._selected and all_pending else "no_pending")
            if not self.files:
                text = t(self.START_LABEL)
        else:
            key = "start_selected" if self._selected else "start_all"
            if self._resume and self._resume == self._selected:
                key = "resume_count"
            text = t(key).format(n=len(chosen))
        self.btn_start.setText(text)
        self.btn_start.setEnabled(bool(chosen))
        self.btn_all.setText(t("start_all").format(n=len(all_pending)))
        self.btn_all.setVisible(len(chosen) < len(all_pending))
        w.fit_button(self.btn_all)
        w.fit_button(self.btn_start)
        if self.PREVIEW:
            path = self._preview_path()
            label = "compare_actual" if path in self._originals else "preview_action"
            self.commands.set_text(self.btn_preview, t(label))
            self.btn_preview.setEnabled(bool(path))
        if chosen:
            self._plan_path = chosen[0]
            self._plan_timer.start()

    def _read_plan(self):
        # Filename collisions can involve slow network storage. Discard late
        # answers after a new selection or a change to the output options.
        path = self._plan_path
        serial = self._plan_serial
        ext, folder = self.output_extension(path), self._outdir()
        template, move = self.opt_template(), self.opt_move()
        messages = self.msg_queue

        def work():
            output, same = plan_output(path, ext, folder, template)
            output = path if same else output
            original = path if folder else core.original_destination(path, move)
            if original == path and same:
                output = core.unique_out_path(os.path.splitext(path)[0] + "_nexus" + ext)
            messages.put(("plan", serial, path, output, original, bool(folder)))
        self._start_task(work, name="output-plan")

    def ui_other_files(self, groups, added, skipped):
        summary = t("import_report").format(n=added, skipped=skipped)
        labels = {"pdf": t("pdf"), "img": t("photo"), "vid": t("video")}
        details = " · ".join(f"{labels[key]} {len(entries)}" for key, entries in groups.items())

        def distribute():
            if self.app.busy_section() is not None:
                self.show_toast(t("other_task_running"), "warn")
                return
            for name, entries in groups.items():
                self.app.show_section(name, animate=False)
                page = self.app.current
                page._append_entries(entries)
            self.app.show_section(max(groups, key=lambda key: len(groups[key])), animate=False)

        self.show_toast(summary + "   ·   " + details, "warn", (t("distribute"), distribute), 10000)

    def ui_section_message(self, item):
        if item[0] != "plan" or item[1] != self._plan_serial:
            return
        _, _, path, output, original, external = item
        def describe(full):
            target = output if full or external else os.path.basename(output)
            if original == path:
                action = t("kept_in_place")
            else:
                name = original if full else os.path.relpath(original, os.path.dirname(path) or ".")
                action = t("original_action").format(name=name)
            return t("plan_note").format(output=target, original=action)
        self.plan.setToolTip(describe(True))
        self.plan.setText(self.plan.fontMetrics().elidedText(describe(False), Qt.TextElideMode.ElideMiddle,
                                                           max(300, self.width() - 105)))
        self.plan.show()

    def save_queue(self):
        """Keep raw queue state across translation changes, never widget objects."""
        keys = ("files", "_sizes", "_states", "_added_seq", "_seq_counter", "_details", "_originals", "_resume")
        data = {key: getattr(self, key) for key in keys}
        data["_selected"] = self._selected.copy()
        data["encoders"] = {p: row["encoder"] for p, row in self.list.model_.info.items() if "encoder" in row}
        return data

    def restore_queue(self, state):
        encoders = state.pop("encoders")
        for key, value in state.items():
            setattr(self, key, value)
        self._reindex()
        self.ui_files_added(self.files)
        for path, value in self._states.items():
            if value != "new":
                self.ui_row_state(path, value, self._details.get(path))
            if path in encoders:
                self.list.model_.info[path]["encoder"] = encoders[path]
        self._select_paths(self._selected)
        self.ui_count_changed()

    # helpers to build settings rows
    def row(self, *items, stretch=True) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setSpacing(8)
        for item in items:
            if isinstance(item, str):
                lay.addWidget(w.label(item))
            elif isinstance(item, int):
                lay.addSpacing(item)
            elif item is None:
                lay.addStretch(1)
            else:
                lay.addWidget(item)
        if stretch:
            lay.addStretch(1)
        return lay

    def build_common_more(self, more, *, template_key: str, workers: bool = True, recurse=True,
                          target_kind: str | None = None, effort=False, outdir_key: str = ""):
        self.multi_toggle = w.ToggleSwitch(t("all_cores"), True)
        self.move_toggle = w.ToggleSwitch(t("save_original"), True)
        self.recurse_toggle = w.ToggleSwitch(t("recurse"), False)
        items = [self.multi_toggle, 18, self.move_toggle, 18, self.recurse_toggle]
        if workers:
            self.workers_combo = QComboBox()
            self.workers_combo.addItems([t("auto"), "2", "4", "6", "8", "12"])
            cur = str(self.settings.get(self.WORKERS_KEY, "auto"))
            self.workers_combo.setCurrentText(t("auto") if cur == "auto" else cur)
            items += [18, w.label(t("workers")), self.workers_combo]
        more.addLayout(self.row(*items))
        self.rename_edit = QLineEdit("{name}_nexus")
        self.rename_edit.setFixedWidth(180)
        more.addLayout(self.row(t("filename_template"), self.rename_edit, w.label(t("name_hint"), "tertiary")))
        if target_kind:
            self.target_edit = QLineEdit(str(self.settings.get(target_kind + "_target_mb", "0")))
            self.target_edit.setFixedWidth(80)
            items = [t("target_size"), self.target_edit]
            if effort:
                self._effort_map = {t("effort_fast"): "fast", t("effort_balanced"): "balanced",
                                    t("effort_smallest"): "smallest"}
                self.effort_combo = QComboBox()
                self.effort_combo.addItems(list(self._effort_map))
                current = self.settings.get("img_effort", "balanced")
                self.effort_combo.setCurrentText(next((k for k, v in self._effort_map.items() if v == current),
                                                      t("effort_balanced")))
                items += [18, w.label(t("effort")), self.effort_combo]
            more.addLayout(self.row(*items))
            more.addWidget(w.label(t("target_hint"), "tertiary", wrap=True))
        if outdir_key:
            self.outdir_edit = QLineEdit(self.settings.get(outdir_key, ""))
            self.outdir_edit.setPlaceholderText(t("out_same"))
            self.outdir_edit.setMinimumWidth(320)
            browse = w.button("", "folder", tip=t("out_dir"))
            browse.clicked.connect(self._browse_outdir)
            clear = w.button("", "close", subtle=True)
            clear.clicked.connect(lambda: self.outdir_edit.clear())
            more.addLayout(self.row(t("out_dir"), self.outdir_edit, browse, clear))

    def _browse_outdir(self):
        folder = QFileDialog.getExistingDirectory(self, t("out_dir"), self.outdir_edit.text() or "")
        if folder:
            self.outdir_edit.setText(os.path.normpath(folder))

    def workers_setting(self) -> str:
        value = self.workers_combo.currentText() if hasattr(self, "workers_combo") else "auto"
        return "auto" if value == t("auto") else value

    # ------------------------------------------------------------- options for the core
    def opt_outdir(self):
        return self.outdir_edit.text() if hasattr(self, "outdir_edit") else ""

    def opt_move(self):
        return self.move_toggle.isChecked() if hasattr(self, "move_toggle") else True

    def opt_template(self):
        return self.rename_edit.text() if hasattr(self, "rename_edit") else "{name}_nexus"

    def opt_recurse(self):
        return self.recurse_toggle.isChecked() if hasattr(self, "recurse_toggle") else False

    def sort_mode(self):
        return self._sort_labels.get(self.sort_combo.currentText(), "added")

    def target_bytes(self):
        return core.parse_target_bytes(self.target_edit.text()) if hasattr(self, "target_edit") else 0

    def effort(self):
        return self._effort_map.get(self.effort_combo.currentText(), "balanced") if hasattr(self, "effort_combo") else "balanced"

    # to be provided by subclasses
    def build_settings(self, card_layout, more_layout):
        pass

    def apply_settings(self):
        pass

    def start(self):
        pass

    # ------------------------------------------------------------- actions
    def add_dialog(self):
        start = core.load_settings().get("last_dir") or ""
        paths, _ = QFileDialog.getOpenFileNames(self, t("add_files"), start, self.FILE_FILTER)
        if paths:
            settings = core.load_settings()
            settings["last_dir"] = os.path.dirname(paths[0])
            core.save_settings(settings)
            self.add_paths([os.path.normpath(p) for p in paths])

    def _on_sort(self, _text=None):
        if self.SORT_KEY:
            settings = core.load_settings()
            settings[self.SORT_KEY] = self.sort_mode()
            core.save_settings(settings)
        self.apply_sort(self.sort_mode())
        self._refresh_actions()

    def select_all_hotkey(self):
        focus = self.window().focusWidget()
        if isinstance(focus, QLineEdit):
            focus.selectAll()
            return
        self.list.selectAll()

    def _sync_selection(self, *_):
        self._selected = set(self.list.selected_paths())
        self._refresh_actions()

    def preview(self):
        if not self._can_begin():
            return
        path = self._preview_path()
        if not path or not os.path.isfile(path):
            self.show_toast(t("no_result" if path else "no_files"), "warn")
            return
        from nexus_ui.dialogs import ComparisonDialog
        kind, payload = self.preview_payload(path)
        if path in self._originals:
            original = self._originals[path]
            if not os.path.isfile(original) or core.paths_alias(original, path):
                self.show_toast(t("original_missing"), "warn")
                return
            payload["original"] = original
        ComparisonDialog(self, kind, payload).show()

    def preview_payload(self, path):
        raise NotImplementedError

    def save_file_dialog(self, title, initial_name):
        start = os.path.join(os.path.dirname(self.files[0]), initial_name) if self.files else initial_name
        path, _ = QFileDialog.getSaveFileName(self, title, start, "PDF (*.pdf)")
        if path and not path.lower().endswith(".pdf"):
            path += ".pdf"
        return path

    # ------------------------------------------------------------- core hooks
    def ui_files_added(self, paths):
        for path in paths:
            self.list.model_.info[path] = {"state": "new", "size_text": core.human_size(self._sizes.get(path, 0))}
        self.list.model_.append(paths)

    def ui_files_removed(self, paths):
        for path in paths:
            self._thumb_cache.pop(path, None)
            self._resume.discard(path)
        self.list.model_.remove(paths)

    def _select_paths(self, paths):
        model = self.list.model_
        rows = sorted(model.rows[p] for p in paths if p in model.rows)
        selection = QItemSelection()
        if rows:
            first = last = rows[0]
            for i in rows[1:]:
                if i != last + 1:
                    selection.select(model.index(first), model.index(last))
                    first = i
                last = i
            selection.select(model.index(first), model.index(last))
        self.list.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def ui_order_changed(self):
        selected = self._selected.copy()
        self.list.model_.set_paths(self.files)
        self._select_paths(selected)

    def set_queued(self, paths):
        changed = []
        for path in paths:
            if path in self._states and self._states[path] not in ("done", "warn"):
                self._states[path] = "queued"
                self._details.pop(path, None)
                changed.append(path)
        self.list.model_.update_many(changed, state="queued", chip=t("queued"), chip_kind="muted", progress=None)

    def _finish_interrupted(self):
        remaining = set()
        queued = []
        active = 0
        for path in self._batch_paths:
            state = self._states.get(path)
            if state in ("run", "prog"):
                self.set_state(path, "interrupted")
                active += 1
                remaining.add(path)
            elif state in ("new", "queued", "interrupted"):
                queued.append(path)
                remaining.add(path)
                self._states[path] = "new"
        self.list.model_.update_many(queued, state="new", chip="", progress=None)
        self._resume = remaining
        # An empty selection means "all". A failed preflight or late stop
        # must not silently expand the scope of the next Ctrl+Enter.
        if remaining:
            self._select_paths(remaining)
        self.ui_summary(t("stopped_summary").format(
            completed=len(self._batch_paths) - len(remaining), active=active, pending=len(queued)))

    def ui_count_changed(self):
        self.count_label.setText(str(len(self.files)))
        if not self.is_running:
            self.summary_label.setText(self.summary_idle_text())
            self._refresh_actions()

    def ui_row_state(self, path, state, data=None):
        model = self.list.model_
        if state == "queued":
            model.update_info(path, state=state, chip=t("queued"), chip_kind="muted", progress=None)
        elif state == "run":
            model.update_info(path, state=state, chip="", progress=None)
            self.list.ensure_animation()
        elif state == "prog":
            model.update_info(path, state=state, chip="", progress=float(data or 0))
        elif state in ("done", "warn"):
            orig, new = data
            pct = int(round((1 - new / orig) * 100)) if orig else 0
            model.update_info(path, state=state, progress=None,
                              chip=(f"✓ −{pct}%" if state == "done" else f"≈ −{pct}%"),
                              chip_kind="ok" if state == "done" else "warn",
                              right=f"{core.human_size(orig)} → {core.human_size(new)}", right_accent=True)
        elif state in ("unchanged", "limit"):
            model.update_info(path, state=state, progress=None,
                              chip=t("already_optimized") if state == "unchanged" else t("target_unreachable"),
                              chip_kind="muted" if state == "unchanged" else "warn")
        elif state == "interrupted":
            model.update_info(path, state=state, progress=None, chip=t("interrupted_item"), chip_kind="warn")
        elif state == "fail":
            msg = core.tr_msg(str(data or ""))
            if len(msg) > 26:
                msg = msg[:25] + "…"
            model.update_info(path, state=state, progress=None, chip=f"✗ {msg}", chip_kind="err")

    def ui_row_retarget(self, old, new):
        self._thumb_cache.pop(old, None)
        self.list.model_.rename(old, new)
        if self.THUMBS:
            info = self.list.model_.info[new]
            info.pop("thumb", None)
            info.pop("requested", None)

    def ui_progress(self, value, text=None):
        self.progress.setRange(0, 1000)
        self.progress.setValue(int(max(0.0, min(1.0, float(value))) * 1000))
        if text:
            self.set_status(text)

    def ui_busy(self, on):
        self.progress.show()
        if on:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 1000)
            self.progress.setValue(0)

    def ui_status(self, text, kind="muted"):
        self.set_status(text, kind)

    def ui_toast(self, text, kind="ok", action=None, timeout=6000):
        self.toast(text, kind, action, timeout)

    def ui_badge(self, text):
        self.set_badge(text)

    def ui_running(self, on):
        if on:
            self.progress.show()
        if on:
            self._resume.clear()
        else:
            self.list._anim.stop()
            self.progress.hide()
        for name in ("btn_add", "btn_clear", "btn_remove", "btn_extra", "btn_preview", "btn_start"):
            if hasattr(self, name):
                getattr(self, name).setEnabled(not on)
        self.settings_card.setEnabled(not on)
        self.btn_start.setVisible(not on)
        self.btn_stop.setVisible(on)
        self._refresh_actions()
        self.app.update_nav_badges()

    def ui_summary(self, text):
        self.summary_label.setText(text)

    def ui_thumb(self, key, pil, size):
        kind, ident = key
        if kind != "row":
            return
        path, token = ident
        info = self.list.model_.info.get(path)
        if not info or info.get("requested") is not token:
            return
        self.list.model_.update_info(path, thumb=pil_to_pixmap(pil))
        self._thumb_cache[path] = None
        if len(self._thumb_cache) > 256:
            expired = next(iter(self._thumb_cache))
            self._thumb_cache.pop(expired)
            old = self.list.model_.info.get(expired, {})
            old.pop("thumb", None)
            old.pop("requested", None)

    # thumbnails for the photo list
    def _thumb_request(self, path):
        if self._thumb_q is None:
            self._thumb_q = queue.Queue()
            self._start_task(self._thumb_worker, name="thumbnails")
        token = object()
        self.list.model_.info[path]["requested"] = token
        self._thumb_q.put((path, token))

    def _thumb_worker(self):
        from PIL import Image, ImageOps
        while True:
            item = self._thumb_q.get()
            if item is None or core.app_closing.is_set():
                return
            path, token = item
            try:
                image = core.ScanSessionStore.open_image(path, (224, 168))
                pil = ImageOps.fit(image.convert("RGB"), (112, 84), Image.Resampling.LANCZOS)
                self.msg_queue.put(("thumb", ("row", (path, token)), pil, (56, 42)))
            except Exception as error:
                core._log_exc("thumb worker", error)

    def leave(self):
        self._poll.stop()
        self._plan_timer.stop()
        self.list.model_.request_thumb = None
        if self._thumb_q is not None:
            self._thumb_q.put(None)
        SectionCore.leave(self)

    def on_theme(self):
        super().on_theme()
        self.list.viewport().update()
