"""Comparison (before / after) and scan recovery windows."""
from __future__ import annotations

import base64
import io
import queue
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QScrollArea,
                               QVBoxLayout, QWidget)

import NexusPDFOptimizer as core
import nexus_workers
from nexus_support import copy_atomic
from nexus_ui import widgets as w
from nexus_ui.sections.base import pil_to_pixmap
from nexus_ui.sections.pages import Segmented
from nexus_ui.theme import THEME

t = core.t


def _center(dialog, parent, width, height):
    top = parent.window() if parent is not None else None
    w.fit_window(dialog, top, width, height, center_on=top)


class _FittedDialog(QDialog):
    """Re-checks its place once the real frame size is known."""

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_fitted", False):
            self._fitted = True
            QTimer.singleShot(0, lambda: w.fit_window(self, self.parentWidget()))


class ComparisonDialog(_FittedDialog):
    """Before / after of the first selected file with the current settings.
    PDF pages are rendered by a headless worker; nothing native runs here."""

    def __init__(self, section, kind, payload):
        super().__init__(section.window())
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.section, self.kind, self.payload = section, kind, dict(payload)
        self.messages = queue.Queue()
        self.images = None
        self._closed = False
        self._actual = bool(payload.get("original"))
        self._center = (0.5, 0.5)
        self._drag = None
        self.setWindowTitle(t("compare_actual" if self._actual else "preview_title"))
        self.setMinimumSize(820, 560)
        _center(self, section, 1080, 740)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(w.label(Path(payload["input"]).name, "subtitle"))
        head.addStretch(1)
        self.view = Segmented([("page", t("whole_page")), ("detail", t("detail_view"))], "page")
        self.view_mode = "page"
        self.view.changed.connect(lambda v: setattr(self, "view_mode", v))
        self.view.changed.connect(lambda _v: self._draw())
        head.addWidget(self.view)
        root.addLayout(head)
        self.status = w.label(t("preview_loading"), "secondary")
        root.addWidget(self.status)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.pictures = []
        for key in ("before", "after"):
            col = QVBoxLayout()
            col.setSpacing(6)
            col.addWidget(w.label(t(key), "strong"), 0, Qt.AlignmentFlag.AlignHCenter)
            frame = QLabel("…")
            frame.setObjectName("Inset")
            frame.installEventFilter(self)
            frame.setAlignment(Qt.AlignmentFlag.AlignCenter)
            frame.setMinimumSize(220, 220)
            frame.setStyleSheet(f"QLabel#Inset {{ background: {THEME.palette.layer_alt}; border: 1px solid "
                                f"{THEME.palette.stroke}; border-radius: 8px; }}")
            col.addWidget(frame, 1)
            body.addLayout(col, 1)
            self.pictures.append(frame)
        root.addLayout(body, 1)
        foot = QHBoxLayout()
        self.note = w.label(t("preview_sample") if kind == "pdf" else "", "caption", wrap=True)
        if self._actual:
            self.note.setText(t("actual_note"))
        foot.addWidget(self.note, 1)
        if kind == "pdf":
            foot.addWidget(w.label(t("preview_page")))
            self.page_combo = QComboBox()
            self.page_combo.addItem("1")
            self.page_combo.setMinimumWidth(80)
            self.page_combo.textActivated.connect(lambda v: self._load(int(v) - 1))
            foot.addWidget(self.page_combo)
        close = w.button(t("close"))
        close.clicked.connect(self.close)
        foot.addWidget(close)
        root.addLayout(foot)
        self._redraw = QTimer(self)
        self._redraw.setSingleShot(True)
        self._redraw.setInterval(90)
        self._redraw.timeout.connect(self._draw)
        self._poll = QTimer(self)
        self._poll.setInterval(80)
        self._poll.timeout.connect(self._drain)
        self._poll.start()
        self._load(0)

    def _load(self, page):
        if self.section._preview_busy or not self.section._can_begin():
            return
        self.section._preview_busy = True
        payload = {**self.payload, "page": page, "op": "preview"}
        self.status.setText(t("preview_loading"))
        self.images = None
        self._center = (0.5, 0.5)
        for frame in self.pictures:
            frame.setText("…")
        if self.kind == "pdf":
            self.page_combo.setEnabled(False)
        kind, messages = self.kind, self.messages

        def work():
            try:
                if self._closed:
                    return
                if kind == "pdf":
                    result = nexus_workers.request_pdf(payload)
                    result["pil"] = []
                    for encoded in result.pop("images"):
                        with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
                            result["pil"].append(image.copy())
                elif self._actual:
                    paths = (payload["original"], payload["input"])
                    result = {"pil": [core.ScanSessionStore.open_image(path, (2600, 2600)).convert("RGB")
                                      for path in paths],
                              "original_bytes": Path(paths[0]).stat().st_size,
                              "new_bytes": Path(paths[1]).stat().st_size, "status": "OK"}
                else:
                    core.TEMP_DIR.mkdir(parents=True, exist_ok=True)
                    suffix = ".jpg" if payload["format"].upper() in ("JPEG", "JPG") else "." + payload["format"].lower()
                    output = str(core.TEMP_DIR / f"preview_{time.time_ns()}{suffix}")
                    try:
                        res = core.process_image(payload["input"], output, payload["quality"], payload["max_side"],
                                                 payload["format"], payload["smart"], payload["effort"],
                                                 payload["target_bytes"])
                        if not res[1] and res[2] not in ("err_no_gain", "err_target_unreachable"):
                            raise ValueError(res[2])
                        pil = [core.ScanSessionStore.open_image(path, (2600, 2600)).convert("RGB")
                               for path in (payload["input"], output if res[1] else payload["input"])]
                        result = {"pil": pil, "original_bytes": res[3], "new_bytes": res[4], "status": res[2]}
                    finally:
                        Path(output).unlink(missing_ok=True)
                messages.put(("result", result))
            except Exception as error:
                messages.put(("error", str(error) or "stopped"))
            finally:
                self.section._preview_busy = False
        self.section._start_task(work, name="comparison")

    def _drain(self):
        try:
            while True:
                kind, result = self.messages.get_nowait()
                if self.kind == "pdf":
                    self.page_combo.setEnabled(True)
                if kind == "error":
                    self.status.setText(core.tr_msg(result))
                    w.set_prop(self.status, "tone", "err")
                    continue
                self.images = result["pil"]
                self.status.setText(f"{core.human_size(result['original_bytes'])} → {core.human_size(result['new_bytes'])}")
                w.set_prop(self.status, "tone", "accent")
                if self.kind == "pdf":
                    self.page_combo.blockSignals(True)
                    self.page_combo.clear()
                    self.page_combo.addItems([str(i + 1) for i in range(result["pages"])])
                    self.page_combo.setCurrentText(str(result["page"] + 1))
                    self.page_combo.blockSignals(False)
                    if not self._actual:
                        key = "preview_target_sample" if self.payload.get("target_bytes") else "preview_sample"
                        self.note.setText(t(key))
                elif result.get("status") in ("OK_TARGET_MISSED", "err_target_unreachable"):
                    self.note.setText(t("target_missed"))
                self._draw()
        except queue.Empty:
            pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.images:
            self._redraw.start()

    def eventFilter(self, obj, event):
        if obj in self.pictures and self.images and self.view_mode == "detail":
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag = (event.position(), self._center)
                obj.setCursor(Qt.CursorShape.ClosedHandCursor)
                return True
            if kind == QEvent.Type.MouseMove and self._drag:
                origin, (cx, cy) = self._drag
                delta = event.position() - origin
                width, height = self.images[1].size
                scale = self.devicePixelRatioF() or 1.0
                self._center = (min(1., max(0., cx - delta.x() * scale / width)),
                                min(1., max(0., cy - delta.y() * scale / height)))
                self._redraw.start(16)
                return True
            if kind == QEvent.Type.MouseButtonRelease and self._drag:
                self._drag = None
                obj.setCursor(Qt.CursorShape.OpenHandCursor)
                return True
        return super().eventFilter(obj, event)

    def _draw(self):
        if self._closed or not self.images:
            return
        width = max(200, self.pictures[0].width() - 16)
        height = max(200, self.pictures[0].height() - 16)
        detail = self.view_mode == "detail"
        reference = self.images[1]
        ratio_dev = self.devicePixelRatioF() or 1.0
        for image, frame in zip(self.images, self.pictures):
            if not self._drag:
                frame.setCursor(Qt.CursorShape.OpenHandCursor if detail else Qt.CursorShape.ArrowCursor)
            if detail:
                crop_w = min(reference.width, int(width * ratio_dev))
                crop_h = min(reference.height, int(height * ratio_dev))
                cw = min(image.width, int(crop_w * image.width / reference.width))
                ch = min(image.height, int(crop_h * image.height / reference.height))
                left = max(0, min(image.width - cw, round(image.width * self._center[0] - cw / 2)))
                top = max(0, min(image.height - ch, round(image.height * self._center[1] - ch / 2)))
                view = image.crop((left, top, left + cw, top + ch))
            else:
                view = image.copy()
            view.thumbnail((int(width * ratio_dev), int(height * ratio_dev)), Image.Resampling.LANCZOS)
            pix = pil_to_pixmap(view)
            pix.setDevicePixelRatio(ratio_dev)
            frame.setPixmap(pix)

    def closeEvent(self, event):
        self._closed = True
        self.images = None
        self._poll.stop()
        super().closeEvent(event)


class RecoveryDialog(_FittedDialog):
    """Scans the program set aside (blank, failed, interrupted): restore them
    into the session or save the received originals."""

    def __init__(self, section):
        super().__init__(section.window())
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.section = section
        self.rows = {}
        self.setWindowTitle(t("recovery_pages"))
        self.setMinimumSize(650, 440)
        _center(self, section, 840, 620)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        root.addWidget(w.label(t("recovery_pages"), "subtitle"))
        root.addWidget(w.label(t("session_scan_hint"), "secondary", wrap=True))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setObjectName("PageContent")
        self.area = QVBoxLayout(inner)
        self.area.setSpacing(6)
        self.area.setContentsMargins(0, 0, 6, 0)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)
        self.restore_button = w.button(t("restore_selected"), "restore", accent=True)
        self.restore_button.clicked.connect(self._restore)
        self.save_button = w.button(t("save_raw"), "save")
        self.save_button.clicked.connect(self._save)
        close = w.button(t("close"))
        close.clicked.connect(self.close)
        root.addLayout(w.hbox(self.restore_button, self.save_button, None, close))
        self.refresh()

    def refresh(self):
        while self.area.count():
            item = self.area.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.rows.clear()
        records = core.ScanSessionStore.recovery() + list(getattr(self.section, "_transient_recovery", []))
        seen = set()
        for index, record in enumerate(records, 1):
            path = record["path"]
            if path in seen or not Path(path).is_file():
                continue
            seen.add(path)
            row = w.Card(horizontal=True, margins=(10, 8, 14, 8), spacing=12)
            thumb = QLabel("…")
            thumb.setFixedSize(72, 88)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.layout().addWidget(thumb)
            box = QCheckBox(t("scan_page_n").format(n=index) + " · " + t("recovery_" + record.get("reason", "error")))
            box.setChecked(True)
            row.layout().addWidget(box, 1)
            self.area.addWidget(row)
            self.rows[path] = {"box": box, "thumb": thumb}
            self.section.request_thumb(path, (72, 88), ("recovery", path))
        if not seen:
            self.area.addWidget(w.label(t("recovery_empty"), "secondary"), 0, Qt.AlignmentFlag.AlignHCenter)
        self.area.addStretch(1)

    def selected(self):
        return [path for path, row in self.rows.items() if row["box"].isChecked()]

    def _busy(self) -> bool:
        """One recovery operation at a time, and none while the section works."""
        section = self.section
        if section._recovery_busy or section.is_running or section._edit_busy:
            section.show_toast(t("other_task_running"), "warn")
            return True
        return False

    def set_busy(self, busy: bool):
        self.section._recovery_busy = busy
        self.restore_button.setEnabled(not busy)
        self.save_button.setEnabled(not busy)

    def _restore(self):
        paths = self.selected()
        if not paths or self._busy():
            return
        self.set_busy(True)
        section = self.section

        def work():
            restored = core.ScanSessionStore.restore(paths)
            section.msg_queue.put(("scan_recovered", restored))
        section._start_task(work, name="restore-scans")

    def _save(self):
        paths = self.selected()
        if not paths or self._busy():
            return
        folder = QFileDialog.getExistingDirectory(self, t("save_raw"))
        if not folder or self._busy():
            return
        self.set_busy(True)
        section = self.section

        def work():
            count = 0
            for index, path in enumerate(paths, 1):
                try:
                    output = core.unique_out_path(str(Path(folder) / f"scan_original_{index:03d}{Path(path).suffix}"))
                    copy_atomic(path, output, core.TEMP_DIR, core.stop_flag)
                    count += 1
                except Exception as error:
                    core._log_exc("save received scan", error)
            section.msg_queue.put(("recovery_saved", count, folder))
        section._start_task(work, name="save-received-scans")

    def apply_thumb(self, path, pil, display):
        row = self.rows.get(path)
        if row:
            pix = pil_to_pixmap(pil)
            row["thumb"].setPixmap(pix.scaled(QSize(*display), Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation))
