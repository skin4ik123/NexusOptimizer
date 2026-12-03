"""Common page of the PDF, photo and video sections."""
from __future__ import annotations

import os
import queue

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QSizePolicy,
                               QVBoxLayout, QWidget)

import NexusPDFOptimizer as core
from nexus_logic import SectionCore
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
        self._build_list_card()
        self.settings_card = w.Card(spacing=12)
        self.body.addWidget(self.settings_card)
        self.more = w.Expander(t("more_settings"), t(self.MORE_SUMMARY) if self.MORE_SUMMARY else "")
        self.build_settings(self.settings_card.layout(), self.more.body_layout)
        self.settings_card.layout().addWidget(self.more)
        self._build_action_bar()
        self.apply_settings()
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
        commands = w.CommandRow()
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
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        keep = self.progress.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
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
        self.btn_start = w.button(t(self.START_LABEL), "check", accent=True, big=True)
        self.btn_start.setMinimumWidth(260)
        self.btn_start.clicked.connect(self.start)
        row.addWidget(self.btn_start)
        bar.layout().addLayout(row)
        self.body.addWidget(bar)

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

    def select_all_hotkey(self):
        focus = self.window().focusWidget()
        if isinstance(focus, QLineEdit):
            focus.selectAll()
            return
        self.list.selectAll()

    def _sync_selection(self, *_):
        self._selected = set(self.list.selected_paths())

    def preview(self):
        if not self._can_begin():
            return
        path = next((p for p in self.files if p in self._selected and os.path.isfile(p)), None)
        path = path or next((p for p in self.files if os.path.isfile(p)), None)
        if not path:
            self.show_toast(t("no_files"), "warn")
            return
        from nexus_ui.dialogs import ComparisonDialog
        kind, payload = self.preview_payload(path)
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
        if self.THUMBS:
            for path in paths:
                if os.path.splitext(path)[1].lower() in core.IMAGE_EXTS:
                    self._thumb_request(path)

    def ui_files_removed(self, paths):
        self.list.model_.remove(paths)

    def ui_order_changed(self):
        selected = set(self._selected)
        self.list.model_.set_paths(self.files)
        model = self.list.model_
        sel = self.list.selectionModel()
        for path in selected:
            if path in model.paths:
                sel.select(model.index(model.paths.index(path)), sel.SelectionFlag.Select)

    def ui_count_changed(self):
        self.count_label.setText(str(len(self.files)))
        if not self.is_running:
            self.summary_label.setText(self.summary_idle_text())

    def ui_row_state(self, path, state, data=None):
        model = self.list.model_
        orig_size = self._sizes.get(path, 0)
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
        elif state == "fail":
            msg = core.tr_msg(str(data or ""))
            if len(msg) > 26:
                msg = msg[:25] + "…"
            model.update_info(path, state=state, progress=None, chip=f"✗ {msg}", chip_kind="err")
        del orig_size

    def ui_row_retarget(self, old, new):
        self.list.model_.rename(old, new)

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
        self.btn_start.setEnabled(not on)
        self.btn_stop.setVisible(on)
        self.app.update_nav_badges()

    def ui_summary(self, text):
        self.summary_label.setText(text)

    def ui_thumb(self, key, pil, size):
        kind, ident = key
        if kind != "row":
            return
        self.list.model_.update_info(ident, thumb=pil_to_pixmap(pil))

    # thumbnails for the photo list
    def _thumb_request(self, path):
        if self._thumb_q is None:
            self._thumb_q = queue.Queue()
            self._start_task(self._thumb_worker, name="thumbnails")
        self._thumb_q.put(path)

    def _thumb_worker(self):
        from PIL import Image, ImageOps
        while True:
            path = self._thumb_q.get()
            if path is None or core.app_closing.is_set():
                return
            try:
                image = core.ScanSessionStore.open_image(path, (224, 168))
                pil = ImageOps.fit(image.convert("RGB"), (112, 84), Image.Resampling.LANCZOS)
                self.msg_queue.put(("thumb", ("row", path), pil, (56, 42)))
            except Exception as error:
                core._log_exc("thumb worker", error)

    def leave(self):
        self._poll.stop()
        if self._thumb_q is not None:
            self._thumb_q.put(None)
        SectionCore.leave(self)

    def on_theme(self):
        super().on_theme()
        self.list.viewport().update()
