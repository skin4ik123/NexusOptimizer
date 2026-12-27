"""Scanner section: devices and options on the left, the page grid on the right.

Scanning runs in a separate worker process (ScanJob): a crashing driver cannot
take the program or the pages already received with it. Pages arrive one by
one, are straightened / checked for blank backs in a background thread, and
live in the session store until the list is cleared.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import (QAbstractListModel, QByteArray, QItemSelection, QMimeData, QModelIndex,
                            QPoint, QRect, QRectF, QSize, Qt, QTimer, QUrl)
from PySide6.QtGui import QDrag, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListView, QListWidget, QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QSizePolicy, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

import NexusPDFOptimizer as core
import nexus_media
from nexus_logic import SectionCore
from nexus_ui import icons, widgets as w
from nexus_ui.sections.base import Page, open_folder, pil_to_pixmap
from nexus_ui.theme import THEME, parse_color

t = core.t
safe_int = core.safe_int
PAGES_MIME = "application/x-nexus-pages"
CARD_W, CARD_H = 112, 168
THUMB_W, THUMB_H = 92, 118


def _tr(ru, en):
    return en if core.LANG == "en" else ru


def _needs_review(section):
    return bool(section and section._transient_recovery) or core.ScanSessionStore.interrupted()


def _close_choice(window, count):
    box = QMessageBox(window)
    box.setWindowTitle(t("scanner"))
    box.setIcon(QMessageBox.Icon.Warning)
    if count:
        box.setText(_tr(f"Есть несохранённый документ. Страниц — {count}.",
                        f"Your scan has unsaved changes ({count} pages)."))
        action = (_tr("Сохранить PDF и проверить пропуски", "Export PDF and review skipped scans")
                  if _needs_review(window._sections.get("scan"))
                  else _tr("Экспортировать в PDF и выйти", "Export PDF and exit"))
    else:
        box.setText(_tr("Проверьте пропущенные или незавершённые сканы перед выходом.",
                        "Review skipped or interrupted scans before closing."))
        action = _tr("Открыть восстановление", "Review scans")
    box.setInformativeText(_tr("При выходе временные сканы будут удалены. Исходные файлы останутся на месте.",
                               "Closing removes temporary scans. Imported originals are kept."))
    export = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    back = box.addButton(_tr("Вернуться", "Go back"), QMessageBox.ButtonRole.RejectRole)
    discard = box.addButton(_tr("Удалить временные и выйти", "Discard scans and exit"),
                            QMessageBox.ButtonRole.DestructiveRole)
    box.setDefaultButton(back)
    box.setEscapeButton(back)
    box.exec()
    return "discard" if box.clickedButton() is discard else "export" if box.clickedButton() is export else "back"


def confirm_scan_close(window):
    """Called before the window cancels tasks or deletes session files."""
    if getattr(window, "_confirming_scan_close", False):
        return False
    section = window._sections.get("scan")
    if section and (section.is_running or section._edit_busy or section._recovery_busy):
        # A scanner may have delivered another raster that the UI has not
        # acknowledged yet. Do not set app_closing while it is in flight.
        window.show_section("scan", animate=False)
        section.show_toast(t("other_task_running"), "warn")
        return False
    count = core.ScanSessionStore.unsaved_count(section.pages if section else None)
    if not count and not _needs_review(section):
        return True
    window._confirming_scan_close = True
    try:
        answer = _close_choice(window, count)
    finally:
        window._confirming_scan_close = False
    if answer == "discard":
        return True
    window.show_section("scan", animate=False)
    if answer == "export":
        if count:
            window.current.save_one_pdf(close_after=True)
        else:
            window.current.show_recovery()
    return False


class PageModel(QAbstractListModel):
    def __init__(self, section):
        super().__init__()
        self.section = section
        self.thumbs: dict = {}
        self.rows = {}

    @property
    def pages(self):
        return self.section.pages

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.pages)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.pages):
            return None
        if role == Qt.ItemDataRole.UserRole:
            return self.pages[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return str(index.row() + 1)
        return None

    def flags(self, index):
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        return base | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else base | Qt.ItemFlag.ItemIsDropEnabled

    def supportedDropActions(self):
        return Qt.DropAction.CopyAction | Qt.DropAction.MoveAction

    def reset(self):
        self.beginResetModel()
        self.rows = {path: row for row, path in enumerate(self.pages)}
        self.endResetModel()

    def appended(self, count):
        if count <= 0:
            return
        end = len(self.pages) - 1
        self.beginInsertRows(QModelIndex(), end - count + 1, end)
        for row in range(end - count + 1, end + 1):
            self.rows[self.pages[row]] = row
        self.endInsertRows()

    def changed_path(self, path):
        row = self.rows.get(path)
        if row is not None:
            self.dataChanged.emit(self.index(row), self.index(row))


class PageDelegate(QStyledItemDelegate):
    def __init__(self, grid):
        super().__init__(grid)
        self.grid = grid

    def sizeHint(self, option, index):
        return QSize(CARD_W, CARD_H)

    @staticmethod
    def rects(rect: QRect):
        card = QRectF(rect).adjusted(4, 4, -4, -4)
        thumb = QRectF(card.center().x() - THUMB_W / 2, card.top() + 6, THUMB_W, THUMB_H)
        foot_y = thumb.bottom() + 6
        check = QRectF(card.left() + 7, foot_y + 2, 18, 18)
        rot_r = QRectF(card.right() - 25, foot_y, 22, 22)
        rot_l = QRectF(rot_r.left() - 23, foot_y, 22, 22)
        number = QRectF(check.right() + 2, foot_y, rot_l.left() - check.right() - 4, 22)
        return card, thumb, check, rot_l, rot_r, number

    def paint(self, painter, option, index):
        p = THEME.palette
        path = index.data(Qt.ItemDataRole.UserRole)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        target = self.grid.drop_row == index.row()
        card, thumb, check, rot_l, rot_r, number = self.rects(option.rect)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(parse_color(p.layer))
        painter.drawRoundedRect(card, 8, 8)
        fill = parse_color(p.accent_soft) if selected else (parse_color(p.hover) if hover else parse_color(p.layer))
        border = parse_color(p.warn) if target else (parse_color(p.accent) if selected else parse_color(p.stroke))
        painter.setBrush(fill)
        painter.setPen(QPen(border, 2 if (selected or target) else 1))
        painter.drawRoundedRect(card, 8, 8)
        pix = self.grid.model().thumbs.get(path)
        if isinstance(pix, QPixmap) and not pix.isNull():
            ratio = max(1.0, pix.devicePixelRatio())
            pw, ph = pix.width() / ratio, pix.height() / ratio
            scale = min(THUMB_W / max(1, pw), THUMB_H / max(1, ph), 1.0)
            dw, dh = pw * scale, ph * scale
            painter.drawPixmap(QRectF(thumb.center().x() - dw / 2, thumb.center().y() - dh / 2, dw, dh),
                               pix, QRectF(pix.rect()))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(parse_color(p.control))
            painter.drawRoundedRect(thumb, 4, 4)
            painter.setPen(parse_color(p.text3))
            painter.drawText(thumb, Qt.AlignmentFlag.AlignCenter, "…")
        painter.setPen(QPen(parse_color(p.accent if selected else p.text3), 1.4))
        painter.setBrush(parse_color(p.accent) if selected else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(check)
        if selected:
            painter.drawPixmap(check.adjusted(2, 2, -2, -2).toRect(), icons.pixmap("check", p.on_accent, 14))
        font = QFont(option.font)
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(parse_color(p.text2))
        painter.drawText(number, Qt.AlignmentFlag.AlignCenter, str(index.row() + 1))
        for rect, name in ((rot_l, "rot_l"), (rot_r, "rot_r")):
            if hover and self.grid.hover_button == (index.row(), name):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(parse_color(p.hover))
                painter.drawRoundedRect(rect, 4, 4)
            painter.drawPixmap(rect.adjusted(3, 3, -3, -3).toRect(), icons.pixmap(name, p.text2, 16))
        painter.restore()


class PageGrid(QListView):
    """Thumbnails of the scanned pages: Explorer-like selection, reordering by
    dragging, and dragging pages out to Explorer / mail as PDF or JPG."""

    def __init__(self, section):
        super().__init__()
        self.section = section
        self.setObjectName("PageGrid")
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setSpacing(2)
        self.setUniformItemSizes(True)
        self.setGridSize(QSize(CARD_W + 4, CARD_H + 4))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setModel(PageModel(section))
        self.setItemDelegate(PageDelegate(self))
        self.drop_row = None
        self.hover_button = None

    def _control_at(self, pos):
        index = self.indexAt(pos)
        if not index.isValid():
            return index, None
        _card, _thumb, check, rot_l, rot_r, _num = PageDelegate.rects(self.visualRect(index))
        for rect, name in ((check, "check"), (rot_l, "rot_l"), (rot_r, "rot_r")):
            if rect.adjusted(-2, -2, 2, 2).contains(QPoint(pos)):
                return index, name
        return index, None

    def mousePressEvent(self, event):
        index, control = self._control_at(event.position().toPoint())
        if control and event.button() == Qt.MouseButton.LeftButton:
            path = index.data(Qt.ItemDataRole.UserRole)
            if control == "check":
                self.selectionModel().select(index, self.selectionModel().SelectionFlag.Toggle)
            elif control == "rot_l":
                self.section.rotate_pages([path], 90)
            elif control == "rot_r":
                self.section.rotate_pages([path], 270)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        index, control = self._control_at(event.position().toPoint())
        hover = (index.row(), control) if control in ("rot_l", "rot_r") else None
        if hover != self.hover_button:
            self.hover_button = hover
            self.viewport().update()
        super().mouseMoveEvent(event)

    def startDrag(self, supported):
        index = self.currentIndex()
        if not index.isValid():
            return
        path = index.data(Qt.ItemDataRole.UserRole)
        pages, files = self.section.export_for_drag(path)
        if not pages:
            return
        mime = QMimeData()
        mime.setData(PAGES_MIME, QByteArray(json.dumps({"source": path, "pages": pages}).encode("utf-8")))
        if files:
            mime.setUrls([QUrl.fromLocalFile(f) for f in files])
        drag = QDrag(self)
        drag.setMimeData(mime)
        pix = self.model().thumbs.get(path)
        if isinstance(pix, QPixmap) and not pix.isNull():
            preview = pix.scaledToWidth(int(64 * pix.devicePixelRatio()), Qt.TransformationMode.SmoothTransformation)
            preview.setDevicePixelRatio(pix.devicePixelRatio())
            drag.setPixmap(preview)
        result = drag.exec(Qt.DropAction.CopyAction)
        self.drop_row = None
        self.viewport().update()
        if result == Qt.DropAction.CopyAction and not self.section._last_drop_internal:
            self.section._log("⇱ " + t("drag_exported").format(n=len(pages)))
        self.section._last_drop_internal = False

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasFormat(PAGES_MIME) or mime.hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        mime = event.mimeData()
        if mime.hasFormat(PAGES_MIME) or mime.hasUrls():
            index = self.indexAt(event.position().toPoint())
            row = index.row() if index.isValid() else None
            if row != self.drop_row:
                self.drop_row = row
                self.viewport().update()
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.drop_row = None
        self.viewport().update()

    def dropEvent(self, event):
        mime = event.mimeData()
        index = self.indexAt(event.position().toPoint())
        target = index.data(Qt.ItemDataRole.UserRole) if index.isValid() else None
        self.drop_row = None
        if mime.hasFormat(PAGES_MIME):
            info = json.loads(bytes(mime.data(PAGES_MIME)).decode("utf-8"))
            self.section._last_drop_internal = True
            self.section.move_pages(info["source"], target)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        elif mime.hasUrls():
            paths = [os.path.normpath(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
            self.section.add_paths(paths)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.model().rowCount() == 0:
            painter = QPainter(self.viewport())
            area = self.viewport().rect()
            painter.drawPixmap(QPoint(area.center().x() - 20, area.center().y() - 70),
                               icons.pixmap("scan", THEME.palette.text3, 40))
            painter.setPen(parse_color(THEME.palette.text2))
            painter.drawText(QRect(area.left() + 20, area.center().y() - 20, area.width() - 40, 90),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                             t("empty_pages_hint"))
            painter.end()


def combo(mapping, width=None) -> QComboBox:
    box = QComboBox()
    box.addItems(list(mapping))
    box.setMinimumWidth(110)
    box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return box


class ScanSection(Page, SectionCore):
    EXTS = core.IMAGE_EXTS
    EMPTY_KEY = "no_pages_scan"
    MODE = "Scan"

    def __init__(self, app):
        Page.__init__(self, app, t("scanner"))
        self.init_core(app)
        self.devices = []
        self.pages = core.ScanSessionStore.load()
        core.ScanSessionStore.sweep(self.pages)
        self._job = None
        self._job_info: dict = {}
        self._pages_q: queue.Queue = queue.Queue()
        self._thumb_q = None
        self._thumb_tickets = {}
        self._listing = False
        self._transient_recovery = []
        self._pending_originals = {}
        self._journal_pending = False
        self._active_device_key = None
        self._recovery_window = None
        self._last_drop_internal = False
        self._build()
        self.apply_settings()
        self._poll = QTimer(self)
        self._poll.setInterval(60)
        self._poll.timeout.connect(self.drain_messages)
        self._poll.start()
        self._start_task(self._page_worker, name="scan-pages")
        self.grid.model().reset()
        for path in self.pages:
            self.request_thumb(path, (THUMB_W, THUMB_H), ("page", path))
        self.pages_changed()
        self.update_recovery()
        if self.pages:
            self._log(t("scan_restored").format(n=len(self.pages)))
        self.refresh_scanners()

    # ------------------------------------------------------------------ layout
    def _build(self):
        body = QHBoxLayout()
        body.setSpacing(12)
        self.body.addLayout(body, 1)
        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFixedWidth(366)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("PageContent")
        left = QVBoxLayout(inner)
        left.setContentsMargins(0, 0, 8, 0)
        left.setSpacing(8)
        scroll.setWidget(inner)
        body.addWidget(scroll)

        dev = w.Card(spacing=6)
        dev.layout().addWidget(w.label(t("scanner"), "strong"))
        self.dev_list = QListWidget()
        self.dev_list.setFixedHeight(96)
        self.dev_list.setObjectName("FileList")
        self.dev_list.itemSelectionChanged.connect(lambda: self.remember_device())
        dev.layout().addWidget(self.dev_list)
        dev_tools = w.CommandRow()
        self.refresh_btn = dev_tools.add(w.button(t("refresh_dev"), "refresh"))
        self.refresh_btn.clicked.connect(self.refresh_scanners)
        dev_tools.add_stretch()
        diag = dev_tools.add(w.button(t("diagnostics"), "pulse", subtle=True))
        diag.clicked.connect(self.save_diagnostics)
        dev.layout().addWidget(dev_tools)
        self.dev_note = w.label("", "caption", wrap=True)
        dev.layout().addWidget(self.dev_note)
        left.addWidget(dev)

        opts = w.Card(spacing=6)
        opts.layout().addWidget(w.label(t("scan_settings"), "strong"))
        self.ui_toggle = w.ToggleSwitch(t("scan_use_ui"), wrap=True)
        self.ui_toggle.toggled.connect(self._toggle_ui_mode)
        opts.layout().addWidget(self.ui_toggle)
        self.ui_hint = w.label(t("scan_hint_ui"), "caption", wrap=True)
        opts.layout().addWidget(self.ui_hint)
        self.opts_box = QWidget()
        grid = QVBoxLayout(self.opts_box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self._src_map = {t("scan_src_flatbed"): "flatbed", t("scan_src_feeder"): "feeder", t("scan_src_duplex"): "duplex"}
        self._col_map = {t("scan_col_color"): "color", t("scan_col_gray"): "gray", t("scan_col_bw"): "bw"}
        self._dpi_map = {f"{d} dpi": d for d in core.SCAN_DPIS}
        self._pap_map = {"A4": "a4", "Letter": "letter", "Legal": "legal", t("scan_pap_auto"): "auto"}
        self.src_combo, self.col_combo = combo(self._src_map), combo(self._col_map)
        self.dpi_combo, self.pap_combo = combo(self._dpi_map), combo(self._pap_map)
        for caption, box in ((t("scan_source"), self.src_combo), (t("scan_color"), self.col_combo),
                             (t("scan_dpi"), self.dpi_combo), (t("scan_paper"), self.pap_combo)):
            name = w.label(caption)
            name.setFixedWidth(94)
            grid.addLayout(w.hbox(name, box))
        opts.layout().addWidget(self.opts_box)
        left.addWidget(opts)

        after = w.Card(spacing=6)
        after.layout().addWidget(w.label(t("scan_after"), "strong"))
        after.layout().addWidget(w.label(t("session_scan_hint"), "caption", wrap=True))
        self.deskew_toggle = w.ToggleSwitch(t("scan_deskew"), True, wrap=True)
        self.blank_toggle = w.ToggleSwitch(t("scan_skip_blank"), True, wrap=True)
        after.layout().addWidget(self.deskew_toggle)
        after.layout().addWidget(self.blank_toggle)
        left.addWidget(after)

        folder = w.Card(spacing=6)
        folder.layout().addWidget(w.label(t("folder"), "strong"))
        self.folder_edit = QLineEdit(str(Path.home() / "Documents" / "NexusScan"))
        browse = w.button("", "folder", tip=t("folder"))
        browse.clicked.connect(self._browse_folder)
        folder.layout().addLayout(w.hbox(self.folder_edit, browse))
        self.open_after_toggle = w.ToggleSwitch(t("open_after"), True, wrap=True)
        folder.layout().addWidget(self.open_after_toggle)
        self.drag_combo = QComboBox()
        self.drag_combo.addItems(["PDF", "JPG"])
        # sized by the style from its items: a fixed 90 px cut "PDF" to "PDI" on Windows
        self.drag_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.drag_combo.setMinimumWidth(100)
        folder.layout().addLayout(w.hbox(w.label(t("drag_format")), self.drag_combo, None))
        left.addWidget(folder)

        comp = w.Card(spacing=6)
        comp.layout().addWidget(w.label(t("comp_settings"), "strong"))
        self.compress_toggle = w.ToggleSwitch(t("compress_doc"), True, wrap=True)
        self.compress_toggle.toggled.connect(self._toggle_comp_ui)
        comp.layout().addWidget(self.compress_toggle)
        self.comp_box = QWidget()
        cb = QVBoxLayout(self.comp_box)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(6)
        self._scan_preset_map = {t("smart_pdf"): "smart", t("aggressive"): "aggressive", t("max_compress"): "max",
                                 t("balanced"): "balanced", t("quality"): "quality", t("custom"): "custom"}
        self.preset_combo = combo(self._scan_preset_map)
        self.preset_combo.textActivated.connect(self._on_pdf_preset)
        cb.addWidget(self.preset_combo)
        self.comp_dpi = QLineEdit("130")
        self.comp_dpi.setFixedWidth(60)
        self.comp_q = QLineEdit("68")
        self.comp_q.setFixedWidth(52)
        cb.addLayout(w.hbox(QLabel(t("photo_dpi")), self.comp_dpi, 10, QLabel(t("quality_short")), self.comp_q, None))
        cb.addWidget(w.label(t("text_layer_hint"), "tertiary", wrap=True))
        self.gray_toggle = w.ToggleSwitch(t("gray_pdf"), wrap=True)
        cb.addWidget(self.gray_toggle)
        comp.layout().addWidget(self.comp_box)
        left.addWidget(comp)
        left.addStretch(1)

        right = w.Card(spacing=8, margins=(12, 10, 12, 10))
        head = QHBoxLayout()
        head.addWidget(w.label(t("scan_pages"), "strong"))
        self.pages_count = w.label("0", "tertiary")
        head.addWidget(self.pages_count)
        head.addStretch(1)
        self.recovery_button = w.button(t("recovery_pages"), "page_off", subtle=True)
        self.recovery_button.clicked.connect(self.show_recovery)
        self.recovery_row = w.CommandRow()   # collapses to its icon on a narrow window
        self.recovery_row.add_stretch()
        self.recovery_row.add(self.recovery_button)
        head.addWidget(self.recovery_row)
        right.layout().addLayout(head)
        self.grid = PageGrid(self)
        self.grid.selectionModel().selectionChanged.connect(self._selection_changed)
        right.layout().addWidget(self.grid, 1)
        tools = w.CommandRow()
        tools.add(w.button("", "rot_l", subtle=True, tip="↺ 90°")).clicked.connect(lambda: self.rotate_selected(90))
        tools.add(w.button("", "rot_r", subtle=True, tip="↻ 90°")).clicked.connect(lambda: self.rotate_selected(270))
        tools.add(w.button("180°", "rot_180", subtle=True)).clicked.connect(lambda: self.rotate_selected(180))
        tools.add(w.button(t("scan_select_all"), "select_all", subtle=True)).clicked.connect(self.select_all_pages)
        tools.add_stretch()
        tools.add(w.button(t("restore_original"), "restore", subtle=True)).clicked.connect(self.restore_original)
        tools.add(w.button(t("remove_sel"), "minus", subtle=True)).clicked.connect(self.remove_pages)
        clear = tools.add(w.button(t("clear_list"), "trash", subtle=True))
        clear.clicked.connect(self.clear_pages)
        clear.setToolTip(f"{t('clear_list')} · Ctrl+Delete, Ctrl+Shift+N")
        right.layout().addWidget(tools)
        self.sel_label = w.label("", "tertiary")
        right.layout().addWidget(self.sel_label)
        body.addWidget(right, 1)

        bar = w.Card(spacing=8, margins=(16, 10, 16, 12))
        self.toasts.above = bar
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        keep = self.progress.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.progress.setSizePolicy(keep)
        self.progress.hide()
        bar.layout().addWidget(self.progress)
        self.scan_btn = w.button(self.scan_label(), "scan", accent=True, big=True)
        self.scan_btn.setToolTip(f"{t('scan_btn')} · F2, Ctrl+Shift+S")
        self.scan_btn.clicked.connect(self.scan)
        save_pdf = w.button(t("save_pdf"), "save_pdf", big=True)
        save_pdf.clicked.connect(self.save_one_pdf)
        save_jpg = w.button(t("save_jpg"), "save_img", big=True)
        save_jpg.clicked.connect(self.save_jpg)
        stop = w.button(t("stop_esc"), "stop", danger=True, big=True)
        stop.clicked.connect(self._stop)
        bar.layout().addLayout(w.hbox(self.scan_btn, save_pdf, save_jpg, stop, None))
        self.log_box = QPlainTextEdit()
        self.log_box.setObjectName("Log")
        self.log_box.setReadOnly(True)
        self.log_box.setFixedHeight(78)
        self.log_box.setMaximumBlockCount(2000)
        bar.layout().addWidget(self.log_box)
        self.body.addWidget(bar)

    # ------------------------------------------------------------------ settings
    @staticmethod
    def _label_for(mapping, value, default_label):
        return next((lb for lb, v in mapping.items() if v == value), default_label)

    def apply_settings(self):
        s = self.settings
        self.compress_toggle.setChecked(bool(s.get("scan_compress", True)))
        key = s.get("scan_pdf_preset_key")
        if not key:
            legacy = s.get("scan_pdf_preset")
            legacy_keys = {table[label]: k for table in core.TRANSLATIONS.values()
                           for label, k in (("smart_pdf", "smart"), ("aggressive", "aggressive"),
                                            ("max_compress", "max"), ("balanced", "balanced"),
                                            ("quality", "quality"), ("custom", "custom"))}
            key = legacy_keys.get(legacy, "smart")
        self.preset_combo.setCurrentText(self._label_for(self._scan_preset_map, key, t("smart_pdf")))
        self.comp_dpi.setText(str(safe_int(s.get("scan_comp_dpi"), 130, 50, 300)))
        self.comp_q.setText(str(safe_int(s.get("scan_comp_q"), 68, 20, 95)))
        self.gray_toggle.setChecked(bool(s.get("scan_gray", False)))
        self.open_after_toggle.setChecked(bool(s.get("scan_open_folder", True)))
        if s.get("scan_folder"):
            self.folder_edit.setText(s["scan_folder"])
        self.ui_toggle.setChecked(bool(s.get("scan_use_ui", False)))
        self.src_combo.setCurrentText(self._label_for(self._src_map, s.get("scan_source"), t("scan_src_flatbed")))
        self.col_combo.setCurrentText(self._label_for(self._col_map, s.get("scan_color"), t("scan_col_color")))
        self.dpi_combo.setCurrentText(self._label_for(self._dpi_map, safe_int(s.get("scan_dpi"), 300), "300 dpi"))
        self.pap_combo.setCurrentText(self._label_for(self._pap_map, s.get("scan_paper"), "A4"))
        self.deskew_toggle.setChecked(bool(s.get("scan_deskew", True)))
        self.blank_toggle.setChecked(bool(s.get("scan_skip_blank", True)))
        self.drag_combo.setCurrentText("JPG" if s.get("scan_drag_format") == "jpg" else "PDF")
        self._toggle_comp_ui()
        self._toggle_ui_mode()

    def scan_opts(self) -> dict:
        return {"ui": self.ui_toggle.isChecked(), "source": self._src_map.get(self.src_combo.currentText(), "flatbed"),
                "color": self._col_map.get(self.col_combo.currentText(), "color"),
                "dpi": self._dpi_map.get(self.dpi_combo.currentText(), 300),
                "paper": self._pap_map.get(self.pap_combo.currentText(), "a4")}

    def preset_key(self):
        return self._scan_preset_map.get(self.preset_combo.currentText(), "smart")

    def drag_format(self):
        return "jpg" if self.drag_combo.currentText() == "JPG" else "pdf"

    def collect_settings(self):
        s = core.load_settings()
        opts = self.scan_opts()
        s.update({
            "scan_compress": self.compress_toggle.isChecked(), "scan_pdf_preset": self.preset_combo.currentText(),
            "scan_pdf_preset_key": self.preset_key(), "scan_comp_dpi": safe_int(self.comp_dpi.text(), 130, 50, 300),
            "scan_comp_q": safe_int(self.comp_q.text(), 68, 20, 95), "scan_gray": self.gray_toggle.isChecked(),
            "scan_folder": self.folder_edit.text(), "scan_open_folder": self.open_after_toggle.isChecked(),
            "scan_use_ui": opts["ui"], "scan_source": opts["source"], "scan_color": opts["color"],
            "scan_dpi": opts["dpi"], "scan_paper": opts["paper"], "scan_deskew": self.deskew_toggle.isChecked(),
            "scan_skip_blank": self.blank_toggle.isChecked(), "scan_drag_format": self.drag_format(),
        })
        device = self.selected_device()
        if device is not None:
            s["scan_device"] = device.key
            profiles = s.get("scan_profiles", {})
            if not isinstance(profiles, dict):
                profiles = {}
            profiles[device.key] = {**opts, "deskew": self.deskew_toggle.isChecked(),
                                    "skip_blank": self.blank_toggle.isChecked()}
            s["scan_profiles"] = profiles
        return s

    def _toggle_comp_ui(self, *_):
        self.comp_box.setVisible(self.compress_toggle.isChecked())

    def _toggle_ui_mode(self, *_):
        on = self.ui_toggle.isChecked()
        self.opts_box.setVisible(not on)
        self.ui_hint.setVisible(on)

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, t("folder"), self.folder_edit.text())
        if folder:
            self.folder_edit.setText(os.path.normpath(folder))

    def _on_pdf_preset(self, choice):
        values = {t("smart_pdf"): (130, 68), t("aggressive"): (96, 45), t("max_compress"): (85, 40),
                  t("balanced"): (120, 60), t("quality"): (220, 85)}
        if choice in values:
            dpi, quality = values[choice]
            self.comp_dpi.setText(str(dpi))
            self.comp_q.setText(str(quality))

    # ------------------------------------------------------------------ devices
    def refresh_scanners(self):
        if self._listing:
            return
        self._listing = True
        self.refresh_btn.setEnabled(False)
        self.dev_note.setText(t("scan_searching"))
        queue_ = self.msg_queue

        def work():
            try:
                devices, notes = core.list_scanners()
            except Exception as error:
                core._log_exc("refresh scanners", error)
                devices, notes = [], [{"code": "internal", "detail": str(error)}]
            wia_off = False
            if not any(d.backend == "wia" for d in devices):
                wia_off = core.wia_service_running() is False
            queue_.put(("scan_devices", (devices, notes, wia_off)))
        self._start_task(work, name="scan-list")

    def apply_devices(self, devices, notes, wia_off):
        self._listing = False
        self.devices = devices
        self.refresh_btn.setEnabled(True)
        self.dev_list.blockSignals(True)
        self.dev_list.clear()
        for device in devices:
            self.dev_list.addItem(device.label)
        want = core.load_settings().get("scan_device") or ""
        index = next((i for i, d in enumerate(devices) if d.key == want), 0)
        if devices:
            self.dev_list.setCurrentRow(index)
        self.dev_list.blockSignals(False)
        if devices:
            self.remember_device(save_previous=False)
        codes = {n.get("code") for n in notes}
        if "helpers_missing" in codes:
            note = t("scan_err_helpers_missing")
        elif not devices:
            note = t("scan_no_devices") + ("\n\n" + t("scan_err_wia_service") if wia_off else "")
        else:
            note = t("scan_found").format(n=len(devices))
        self.dev_note.setText(note)
        self._log(f"{t('scanner')}: " + (", ".join(d.label for d in devices) or "—"))
        for n in notes:
            core.log.info("scanner note: %s", n)

    def selected_device(self):
        row = self.dev_list.currentRow()
        if 0 <= row < len(self.devices):
            return self.devices[row]
        return self.devices[0] if len(self.devices) == 1 else None

    def remember_device(self, save_previous=True):
        device = self.selected_device()
        if device is None:
            return
        settings = core.load_settings()
        profiles = settings.get("scan_profiles", {})
        if not isinstance(profiles, dict):
            profiles = {}
        if save_previous and self._active_device_key and self._active_device_key != device.key:
            profiles[self._active_device_key] = {**self.scan_opts(), "deskew": self.deskew_toggle.isChecked(),
                                                 "skip_blank": self.blank_toggle.isChecked()}
        if self._active_device_key != device.key:
            profile = profiles.get(device.key, {})
            if profile:
                self.ui_toggle.setChecked(bool(profile.get("ui", False)))
                self.src_combo.setCurrentText(self._label_for(self._src_map, profile.get("source"), t("scan_src_flatbed")))
                self.col_combo.setCurrentText(self._label_for(self._col_map, profile.get("color"), t("scan_col_color")))
                self.dpi_combo.setCurrentText(self._label_for(self._dpi_map, profile.get("dpi", 300), "300 dpi"))
                self.pap_combo.setCurrentText(self._label_for(self._pap_map, profile.get("paper"), "A4"))
                self.deskew_toggle.setChecked(bool(profile.get("deskew", True)))
                self.blank_toggle.setChecked(bool(profile.get("skip_blank", True)))
                self._toggle_ui_mode()
            self._active_device_key = device.key
        settings["scan_device"] = device.key
        settings["scan_profiles"] = profiles
        core.save_settings(settings)

    def save_diagnostics(self):
        path, _ = QFileDialog.getSaveFileName(self, t("diagnostics"), "NexusOptimizer-scanner.json", "JSON (*.json)")
        if not path:
            return
        device = self.selected_device()
        info = self._job_info
        report = {"version": core.APP_VERSION, "requested": self.scan_opts(), "actual": info.get("actual"),
                  "warnings": info.get("warnings", []), "error": info.get("error"),
                  "received": info.get("received", 0), "saved": info.get("added", 0),
                  "recoverable": len(core.ScanSessionStore.recovery()),
                  "device": {"name": device.name, "backend": device.backend, "arch": device.arch} if device else None}
        try:
            with core.AtomicOutput(path, core.TEMP_DIR) as stage:
                Path(stage.path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                stage.commit()
            self.show_toast(t("diagnostics_saved"), "ok")
        except OSError as error:
            self.show_toast(str(error), "err")

    def _save_pages(self, *, exported=False):
        try:
            core.ScanSessionStore.save(self.pages, exported=exported, originals=self._pending_originals)
        except OSError as error:
            self._journal_pending = True
            core._log_exc("scan page acknowledgement", error)
            self.show_toast(str(error), "err")
            return False
        self._journal_pending = False
        self._pending_originals.clear()
        return True

    def can_rebuild_scan(self):
        """Changing language destroys this object and reloads the disk session."""
        current = self.app.current or self
        if self.is_running or self._edit_busy or self._recovery_busy:
            current.toast(t("other_task_running"), "warn")
            return False
        if self._transient_recovery:
            current.toast(_tr("Перед сменой языка восстановите пропущенные сканы на вкладке «Сканер».",
                              "Restore skipped scans on the Scanner page before changing language."), "warn")
            return False
        if self._journal_pending or core.ScanSessionStore.load() != self.pages:
            if not self._save_pages() or core.ScanSessionStore.load() != self.pages:
                current.toast(_tr("Не удалось сохранить сеанс сканера. Проверьте место на диске и доступ к файлам.",
                                  "Could not save the scan session. Check free disk space and file access."), "err")
                return False
        return True

    def update_recovery(self, count=None):
        if count is None:
            count = len(core.ScanSessionStore.recovery())
        count += len(self._transient_recovery)
        text = t("recovery_count").format(n=count) if count else t("recovery_pages")
        self.recovery_row.set_text(self.recovery_button, text)

    def show_recovery(self):
        from nexus_ui.dialogs import RecoveryDialog
        window = self._recovery_window
        try:
            if window is not None and window.isVisible():
                window.refresh()
                window.raise_()
                return
        except RuntimeError:
            pass
        self._recovery_window = RecoveryDialog(self)
        self._recovery_window.finished.connect(self._forget_recovery_thumbs)
        self._recovery_window.show()

    def _forget_recovery_thumbs(self, *_):
        for key in list(self._thumb_tickets):
            if key[0] == "recovery":
                self._thumb_tickets.pop(key, None)

    # ------------------------------------------------------------------ scanning
    @staticmethod
    def scan_label():
        return f"{t('scan_btn')} · F2"   # F2 scans on this page

    def scan(self):
        if self._job is not None:
            self.cancel_scan()
            return
        if self.is_running or not self._can_begin():
            return
        device = self.selected_device()
        if device is None:
            self.show_toast(t("scan_pick_device") if self.devices else t("scan_no_devices"), "warn")
            return
        opts = self.scan_opts()
        out_dir = core.TEMP_DIR / f"scanjob_{time.time_ns()}"
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.show_toast(str(error), "err")
            return
        parent = int(self.window().winId()) if sys.platform == "win32" else 0
        self._job_info = {"opts": opts, "device": device, "out": str(out_dir), "added": 0, "blank": 0,
                          "straight": 0, "error": None, "warnings": [], "feeder": None, "dpi": opts["dpi"]}
        job = core.ScanJob(device, opts, str(out_dir), parent, lambda ev: self.msg_queue.put(("scan_event", ev)))
        try:
            job.start()
        except Exception as error:
            core._log_exc("scan start", error)
            self.show_toast(t("scan_err_helpers_missing"), "err")
            return
        self._job = job
        self.is_running = True
        self.app.update_nav_badges()
        core.save_settings(self.collect_settings())
        self._log(f"——— {device.label} ———")
        self.scan_btn.setText(t("scan_cancel"))
        w.fit_button(self.scan_btn)
        self.set_status(t("scan_st_opening"), "warn")
        self.msg_queue.put(("busy", True))

    def cancel_scan(self):
        if self._job is None:
            return
        self.set_status(t("stopping"), "warn")
        self._log("⏹ " + t("stopping"))
        self._job.cancel()

    def _stop(self):
        if self._job is not None:
            self.cancel_scan()
        else:
            SectionCore._stop(self)

    def start(self):
        self.scan()

    def _on_scan_event(self, ev: dict):
        info = self._job_info
        kind = ev.get("event")
        if kind == "status":
            code = ev.get("code")
            if code == "opening":
                self.set_status(t("scan_st_opening"), "warn")
            elif code == "waiting_ui":
                self.set_status(t("scan_st_waiting_ui"), "warn")
            elif code == "scanning":
                n = info.get("received", 0)
                self.set_status(t("scan_st_scanning").format(n=n) if n else t("scan_st_scanning0"), "warn")
        elif kind == "settings":
            info["actual"] = dict(ev)
            info["feeder"] = bool(ev.get("feeder"))
            if ev.get("dpi"):
                info["dpi"] = ev.get("dpi")
            color = {"color": t("scan_col_color"), "gray": t("scan_col_gray"), "bw": t("scan_col_bw")}.get(
                ev.get("color"), ev.get("color"))
            src = (t("scan_src_duplex") if ev.get("duplex") else t("scan_src_feeder") if ev.get("feeder")
                   else t("scan_src_flatbed"))
            self._log(f"{ev.get('dpi')} dpi · {color} · {src}")
        elif kind == "warning":
            code = ev.get("code", "")
            text = t("scan_warn_" + code) if ("scan_warn_" + code) in core.TRANSLATIONS.get(core.LANG, {}) else code
            if "{dpi}" in text:
                text = text.format(dpi=ev.get("dpi", ""))
            info["warnings"].append(text)
            self._log("⚠ " + text)
        elif kind == "page":
            info.setdefault("raw_paths", []).append(ev["path"])
            info["received"] = info.get("received", 0) + 1
            self.set_status(t("scan_st_scanning").format(n=info["received"]), "warn")
            self._pages_q.put(("page", ev, dict(info["opts"]), info.get("feeder"), info.get("dpi"),
                               self.deskew_toggle.isChecked(), self.blank_toggle.isChecked()))
        elif kind == "error":
            info["error"] = ev
            self._log("✗ " + self._error_text(ev))
        elif kind == "done":
            self._pages_q.put(("done", ev))

    def _page_worker(self):
        while True:
            item = self._pages_q.get()
            if item is None or core.app_closing.is_set():
                return
            if item[0] == "done":
                self.msg_queue.put(("scan_finished", item[1]))
                continue
            _kind, event, opts, feeder, dpi, deskew, skip_blank = item
            use_feeder = feeder if feeder is not None else opts.get("source") != "flatbed"
            try:
                result = core.finalize_scan_page(event["path"], core.ScanSessionStore.DIR, opts.get("color", "color"),
                                                 deskew, skip_blank and bool(use_feeder),
                                                 float(event.get("dpi") or dpi or 0))
            except Exception as error:
                core._log_exc("scan page", error)
                result = {"path": None, "blank": False, "angle": 0.0, "error": str(error)[:120],
                          "recovery_path": event["path"]}
            try:
                core.ScanSessionStore.record_result(result)
            except OSError as error:
                core._log_exc("scan recovery record", error)
                result = {**result, "record_failed": True}
            self.msg_queue.put(("scan_page_ready", result))

    def _add_scanned_page(self, res: dict):
        info = self._job_info
        if res.get("record_failed"):
            if res.get("recovery_path"):
                self._transient_recovery.append({"path": res["recovery_path"],
                                                 "reason": "blank" if res.get("blank") else "error"})
                self.show_toast(_tr("Пропущенный скан доступен только в текущем сеансе. Откройте восстановление.",
                                    "A skipped scan is available only in this session. Open recovery."), "warn")
            elif res.get("path") and res.get("raw"):
                self._pending_originals[res["path"]] = res["raw"]
        if not res.get("path"):
            self.update_recovery()
        if res.get("blank"):
            info["blank"] = info.get("blank", 0) + 1
            self._log("◌ " + t("scan_blank_skipped"))
            return
        path = res.get("path")
        if not path:
            if res.get("error"):
                self._log("✗ " + res["error"])
            return
        if abs(res.get("angle") or 0) >= 0.2:
            info["straight"] = info.get("straight", 0) + 1
        info["added"] = info.get("added", 0) + 1
        self.pages.append(path)
        self._save_pages()
        self.grid.model().appended(1)
        self.request_thumb(path, (THUMB_W, THUMB_H), ("page", path))
        self.pages_changed()
        self.grid.scrollToBottom()
        self._log(f"✓ {t('scan_page_n').format(n=len(self.pages))}")

    def _finish_scan(self, ev: dict):
        info = self._job_info
        self._job = None
        self.is_running = False
        self.app.update_nav_badges()
        if self._busy:
            self._busy = False
            self.ui_busy(False)
        self.scan_btn.setText(self.scan_label())
        w.fit_button(self.scan_btn)
        try:
            if not any(os.path.isfile(p) for p in info.get("raw_paths", [])):
                shutil.rmtree(info.get("out", ""), ignore_errors=True)
        except Exception:
            pass
        added, blank, straight = info.get("added", 0), info.get("blank", 0), info.get("straight", 0)
        parts = [t("scan_done_n").format(n=added)]
        if blank:
            parts.append(t("scan_blank_n").format(n=blank))
        if straight:
            parts.append(t("scan_straight_n").format(n=straight))
        summary = "  ·  ".join(parts)
        err = info.get("error")
        if err:
            text = self._error_text(err)
            if added:
                text += "\n" + t("scan_kept_n").format(n=added)
            self.set_status(t("error"), "err")
            self.ui_progress(0)
            self.show_toast(text, "err", timeout=10000)
        elif ev.get("cancelled"):
            self.set_status(t("stopped"), "warn")
            self.ui_progress(0)
            self.show_toast(t("scan_cancelled") + (f"  ·  {summary}" if added else ""), "warn")
        else:
            self.set_status(t("ready"))
            self.ui_progress(1.0)
            kind = "warn" if (info.get("warnings") or (not added and not blank)) else "ok"
            text = summary
            if info.get("warnings"):
                text += "\n" + info["warnings"][-1]
            if not added and not blank:
                text = t("scan_no_pages_came")
            self.show_toast(text, kind)
            if added and core.load_settings().get("sound", True):
                core.play_sound()
        self._log(summary)

    @staticmethod
    def _error_text(ev: dict) -> str:
        code = ev.get("code") or "driver_error"
        table = core.TRANSLATIONS.get(core.LANG, core.TRANSLATIONS["ru"])
        text = table.get("scan_err_" + code) or table.get("scan_err_driver_error", code)
        detail = (ev.get("detail") or "").strip()
        if code in ("driver_error", "internal", "device_open_failed") and detail:
            text += f" ({detail[:90]})"
        return text

    # ------------------------------------------------------------------ pages
    @staticmethod
    def _import_sources(paths):
        """Directory enumeration and potentially slow stat calls run off the GUI thread."""
        for path in paths:
            if core.stop_flag.is_set():
                return
            try:
                if os.path.isdir(path):
                    with os.scandir(path) as entries:
                        for entry in entries:
                            if core.stop_flag.is_set():
                                return
                            if (not entry.name.startswith("_original_")
                                    and os.path.splitext(entry.name)[1].lower() in core.IMAGE_EXTS
                                    and entry.is_file()):
                                yield entry.path
                elif os.path.splitext(path)[1].lower() in core.IMAGE_EXTS and os.path.isfile(path):
                    yield path
                else:
                    yield None
            except OSError as exc:
                core._log_exc("scan import directory", exc)
                yield None

    @staticmethod
    def _import_frames(path):
        if os.path.splitext(path)[1].lower() not in (".tif", ".tiff"):
            yield path
            return
        with Image.open(path) as im:
            if not getattr(im, "is_animated", False):
                yield path
                return
            # n_frames can walk every directory in the TIFF, including those
            # we never need if the user presses Esc. Seek one frame at a time.
            index = 0
            while not core.stop_flag.is_set():
                try:
                    im.seek(index)
                except EOFError:
                    break
                dpi = (im.info.get("dpi") or (0, 0))[0]
                mode = "1" if im.mode == "1" else "L" if im.mode in ("L", "I;16") else "RGB"
                with im.convert(mode) as frame:
                    base = core.ScanSessionStore.DIR / f"page_{time.time_ns()}"
                    out = core.save_page_image(frame, str(base), dpi)
                yield out
                index += 1

    def _import_worker(self, paths, pages, known):
        batch = []
        skipped = 0
        error = ""
        last_update = time.monotonic()

        def publish():
            nonlocal last_update
            if not batch:
                return
            # Editing is disabled during import. Commit before signalling the
            # UI, so a crash after this point restores exactly this batch.
            pages.extend(batch)
            core.ScanSessionStore.save(pages)
            self.msg_queue.put(("scan_imported", list(batch)))
            batch.clear()
            last_update = time.monotonic()

        try:
            for path in self._import_sources(paths):
                if path is None:
                    skipped += 1
                    continue
                key = os.path.normcase(os.path.abspath(path))
                if key in known:
                    continue
                known.add(key)
                frames = self._import_frames(path)
                while not core.stop_flag.is_set():
                    try:
                        page = next(frames)
                    except (StopIteration, core.ProcessingCancelled):
                        break
                    except (ValueError, OSError, Image.DecompressionBombError) as exc:
                        core._log_exc("scan import", exc)
                        skipped += 1
                        break
                    batch.append(page)
                    if len(batch) >= 128 or time.monotonic() - last_update >= 0.2:
                        publish()
            publish()
        except Exception as exc:
            core._log_exc("scan import", exc)
            error = str(exc)[:160] or t("error")
        finally:
            self.msg_queue.put(("scan_import_end", skipped, error, core.stop_flag.is_set()))

    def _append_imported(self, added):
        self.pages.extend(added)
        self.grid.model().appended(len(added))
        for path in added:
            self.request_thumb(path, (THUMB_W, THUMB_H), ("page", path))
        self.pages_changed()
        self.grid.scrollToBottom()
        self._log(f"+ {len(added)}")

    def add_paths(self, paths):
        """Small drops of ordinary images stay synchronous and in drop order."""
        if (not paths or self.is_running or self._edit_busy or self._recovery_busy
                or getattr(self.app, "_confirming_scan_close", False)):
            if paths:
                self.show_toast(t("other_task_running"), "warn")
            return []
        paths = [os.path.normpath(str(path)) for path in paths]
        known = {os.path.normcase(os.path.abspath(p)) for p in self.pages}
        fast_exts = core.IMAGE_EXTS - {".tif", ".tiff"}
        if len(paths) > 64 or any(os.path.splitext(p)[1].lower() not in fast_exts for p in paths):
            if self._can_begin():
                self.is_running = True
                self.ui_running(True)
                self.ui_busy(True)
                self.set_status(_tr("Импорт страниц…", "Importing pages…"))
                self._start_task(self._import_worker, args=(paths, list(self.pages), known), name="scan-import")
            return []
        added = []
        for path in paths:
            key = os.path.normcase(os.path.abspath(path))
            if key in known:
                self._log("○ " + t("page_already_added").format(name=os.path.basename(path)))
            elif os.path.isfile(path):
                known.add(key)
                added.append(path)
        if added:
            try:
                core.ScanSessionStore.save(self.pages + added)
            except OSError as error:
                self.show_toast(str(error), "err")
                return []
            self._append_imported(added)
        return added

    def selected_pages(self):
        rows = sorted(i.row() for i in self.grid.selectionModel().selectedIndexes())
        return [self.pages[r] for r in rows if r < len(self.pages)]

    def _selection_changed(self, *_):
        self.update_count()

    def pages_changed(self):
        self.update_count()
        self.grid.viewport().update()

    def update_count(self):
        total = len(self.pages)
        selected = len(self.grid.selectionModel().selectedIndexes())
        self.pages_count.setText(str(total))
        if selected:
            self.sel_label.setText(t("pages_selected").format(n=selected, total=total))
            w.set_prop(self.sel_label, "tone", "accent")
        else:
            self.sel_label.setText(t("pages_dnd_hint") if total else "")
            w.set_prop(self.sel_label, "tone", "")

    def select_pages(self, paths):
        model = self.grid.model()
        sel = self.grid.selectionModel()
        selection = QItemSelection()
        start = last = None
        for row in sorted({model.rows[path] for path in paths if path in model.rows}):
            if last is None or row != last + 1:
                if start is not None:
                    selection.select(model.index(start), model.index(last))
                start = row
            last = row
        if start is not None:
            selection.select(model.index(start), model.index(last))
        sel.select(selection, sel.SelectionFlag.ClearAndSelect)

    def select_all_pages(self):
        if self.pages and len(self.selected_pages()) == len(self.pages):
            self.grid.clearSelection()
        else:
            self.grid.selectAll()

    def select_all_hotkey(self):
        focus = self.window().focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit)):
            focus.selectAll()
            return
        if self.pages:
            self.grid.selectAll()

    def move_pages(self, src, target):
        """Put the page (or the selection it belongs to) at target's place;
        target None = the end."""
        if src not in self.pages or not self.can_edit_pages():
            return
        selection = self.selected_pages()
        block = selection if src in selection else [src]
        if target in block:
            return
        moved = set(block)
        rest = [p for p in self.pages if p not in moved]
        if target is None or target not in rest:
            at = len(rest)
        else:
            at = rest.index(target)
            if self.pages.index(src) < self.pages.index(target):
                at += 1  # moving forward lands after the target, so the end is reachable
        order = rest[:at] + block + rest[at:]
        if order == self.pages:
            return
        self.pages[:] = order
        self._save_pages()
        self.grid.model().reset()
        self.select_pages(block)
        self.pages_changed()

    def export_for_drag(self, path):
        if path not in self.pages:
            return [], []
        selection = self.selected_pages()
        pages = selection if path in selection else [path]
        try:
            files = self._export_pages(pages)
        except Exception as error:
            core._log_exc("drag export", error)
            files = []
        fmt = self.drag_format()
        settings = core.load_settings()
        if settings.get("scan_drag_format") != fmt:
            settings["scan_drag_format"] = fmt
            core.save_settings(settings)
        return pages, files

    def _export_pages(self, pages):
        root = core.TEMP_DIR / "drag_out"
        self._sweep_drag_exports(root)
        folder = root / str(time.time_ns())
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        numbers = [self.pages.index(p) + 1 for p in pages]
        if self.drag_format() == "jpg":
            files = []
            for n, p in zip(numbers, pages):
                out = str(folder / f"scan_{stamp}_p{n:02d}.jpg")
                if self._plain_jpg(p, out, stop=None):
                    files.append(out)
            return files
        if len(numbers) == 1:
            label = f"p{numbers[0]:02d}"
        elif numbers == list(range(numbers[0], numbers[-1] + 1)):
            label = f"p{numbers[0]:02d}-{numbers[-1]:02d}"
        else:
            label = f"{len(numbers)}p"
        out = str(folder / f"scan_{stamp}_{label}.pdf")
        ok, msg, _added, _skipped = nexus_media.images_to_pdf(core._DetachedContext(), pages, out)
        if not ok:
            self._log("✗ " + core.tr_msg(msg))
            return []
        return [out]

    @staticmethod
    def _sweep_drag_exports(root):
        """Explorer copies after the button is released: old exports go only
        after half an hour (and with TEMP_DIR on exit)."""
        try:
            for item in root.iterdir():
                if item.is_dir() and time.time() - item.stat().st_mtime > 1800:
                    shutil.rmtree(item, ignore_errors=True)
        except OSError:
            pass

    def can_edit_pages(self):
        if core.app_closing.is_set():
            return False
        busy = self.app.busy_section()
        saving = self.is_running and self._job is None
        if self._edit_busy or self._recovery_busy or saving or (busy is not None and busy is not self):
            self.show_toast(t("other_task_running"), "warn")
            return False
        return True

    def rotate_selected(self, degrees):
        targets = self.selected_pages()
        if not targets:
            self.show_toast(t("select_pages_first"), "warn")
            return
        self.rotate_pages(targets, degrees)

    def rotate_pages(self, paths, degrees):
        wanted = set(paths)
        targets = [p for p in self.pages if p in wanted]
        if not targets or not self.can_edit_pages():
            return
        self._edit_busy = True
        queue_ = self.msg_queue

        def work():
            mapping = {}
            try:
                for p in targets:
                    try:
                        mapping[p] = core.rotate_page_file(p, degrees, core.ScanSessionStore.DIR, cancellable=False)
                    except Exception as error:
                        core._log_exc("rotate page", error)
            finally:
                queue_.put(("scan_rotated", mapping))
        self._start_task(work)

    def apply_rotation(self, mapping):
        self._edit_busy = False
        if not mapping:
            return
        selection = self.selected_pages()
        self.pages[:] = [mapping.get(p, p) for p in self.pages]
        self._save_pages()
        self.grid.model().reset()
        self.select_pages([mapping.get(p, p) for p in selection])
        for old, new in mapping.items():
            self._thumb_tickets.pop(("page", old), None)
            self.grid.model().thumbs.pop(old, None)
            self.request_thumb(new, (THUMB_W, THUMB_H), ("page", new))
        self.pages_changed()

    def restore_original(self):
        # not while a rotation is still writing page files (it ends with
        # apply_rotation, which would clear that guard)
        if self.is_running or not self.can_edit_pages():
            return
        selection = self.selected_pages()
        if not selection:
            self.show_toast(t("select_pages_first"), "warn")
            return
        mapping = {}
        for path in selection:
            original = core.ScanSessionStore.original(path)
            if original != path or core.ScanSessionStore.rotation(path):
                if original != path:
                    core.ScanSessionStore.recover_page(path)
                core.ScanSessionStore.rotate(original, -core.ScanSessionStore.rotation(original))
                mapping[path] = original
        self.apply_rotation(mapping)
        self.update_recovery()

    def remove_hotkey(self):
        self.remove_pages()

    def remove_pages(self):
        if self.is_running or not self.can_edit_pages():
            return
        selection = self.selected_pages()
        if not selection:
            self.show_toast(t("select_pages_first"), "warn")
            return
        self._remove_to_recovery(selection)

    def clear_pages(self):
        if self.is_running or not self.can_edit_pages():
            return
        self._remove_to_recovery(self.pages)

    def _remove_to_recovery(self, paths):
        if not paths:
            return
        try:
            count = core.ScanSessionStore.recover_many(paths)
        except OSError as error:
            core._log_exc("scan recovery", error)
            self.show_toast(str(error), "err")
            return
        removed = set(paths)
        self.pages[:] = [p for p in self.pages if p not in removed]
        for path in removed:
            self._thumb_tickets.pop(("page", path), None)
            self.grid.model().thumbs.pop(path, None)
        self.grid.model().reset()
        self.pages_changed()
        self.update_recovery(count)

    # ------------------------------------------------------------------ saving
    def ensure_folder(self, *, fallback=True) -> str:
        folder = self.folder_edit.text().strip() or str(Path.home() / "Documents" / "NexusScan")
        if any(Path(folder).resolve().is_relative_to(Path(root).resolve())
               for root in (core.ScanSessionStore.DIR, core.TEMP_DIR)):
            raise PermissionError(_tr("Выберите папку вне временного хранилища.",
                                      "Choose a folder outside temporary storage."))
        ok, err = core.ensure_writable_dir(folder)
        if not ok:
            if not fallback:
                raise PermissionError(err or t("error"))
            folder = str(Path.home() / "Documents" / "NexusScan")
            ok2, err2 = core.ensure_writable_dir(folder)
            if not ok2:
                raise PermissionError(err or err2 or "no write")
            self.folder_edit.setText(folder)
            self._log(f"⚠ {err} → {folder}")
        return folder

    def save_one_pdf(self, *, close_after=False):
        if not self._can_begin():
            return
        if not self.pages:
            self.show_toast(t("no_pages_scan"), "warn")
            return
        if self.is_running:
            return
        try:
            folder = self.ensure_folder(fallback=not close_after)
        except Exception as error:
            self.show_toast(str(error), "err")
            return
        self.is_running = True
        self.ui_running(True)
        now = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_pdf = core.unique_out_path(str(Path(folder) / f"document_{now}.pdf"))
        raw_pdf = str(core.TEMP_DIR / f"doc_raw_{now}.pdf")
        compress, preset = self.compress_toggle.isChecked(), self.preset_key()
        dpi = safe_int(self.comp_dpi.text(), 130, 50, 300)
        quality = safe_int(self.comp_q.text(), 68, 20, 95)
        gray, pages, open_after = self.gray_toggle.isChecked(), list(self.pages), self.open_after_toggle.isChecked()
        q = self.msg_queue

        def work():
            complete = False
            try:
                core.TEMP_DIR.mkdir(parents=True, exist_ok=True)
                q.put(("log", f"→ PDF ({len(pages)})…"))
                span = 0.5 if compress else 1.0
                ok, msg, _added, skipped = core.images_to_pdf(
                    pages, raw_pdf if compress else out_pdf,
                    progress_cb=lambda i, n: q.put(("progress", span * i / max(1, n), f"{i}/{n}")))
                if msg == "stopped":
                    q.put(("stopped", None))
                    return
                if not ok:
                    q.put(("log", f"✗ {core.tr_msg(msg)}"))
                    q.put(("toast", core.tr_msg(msg), "err", None))
                    return
                if compress:
                    _i, ok2, msg2, _orig, _new = core.nexus_workers.run_pdf(
                        raw_pdf, out_pdf, preset, dpi, quality, gray,
                        progress=lambda f: q.put(("progress", 0.5 + 0.5 * f, f"{int(f * 100)}%")),
                        threads=min(4, core.MAX_WORKERS))
                    if msg2 == "stopped" or core.stop_flag.is_set():
                        q.put(("stopped", None))
                        return
                    if not ok2:
                        if msg2 != "err_no_gain":
                            q.put(("log", "⚠ " + core.tr_msg(msg2)))
                        core.copy_atomic(raw_pdf, out_pdf, core.TEMP_DIR, core.stop_flag)
                size = os.path.getsize(out_pdf)
                note = core.pdf_scan_summary(out_pdf) if compress else ""
                q.put(("log", f"✓ PDF: {out_pdf} ({size / 1024:.0f} KB)" + (f" · {note}" if note else "")))
                text = f"{t('pdf_created')} {os.path.basename(out_pdf)}  ·  {core.human_size(size)}"
                if skipped:
                    text += f"  ·  ✗ {t('skipped_n').format(n=skipped)}"
                q.put(("toast", text, "warn" if skipped else "ok", folder))
                core.add_history({"time": datetime.now().strftime("%d.%m %H:%M"), "mode": "Scan→PDF",
                                  "count": len(pages), "saved_mb": 0, "folder": folder,
                                  "names": [os.path.basename(out_pdf)]})
                if open_after:
                    q.put(("open_folder", folder))
                q.put(("progress", 1, t("done")))
                complete = not skipped and _added >= len(pages) and not core.stop_flag.is_set()
            except Exception as error:
                core._log_exc("scan save pdf", error)
                q.put(("toast", str(error)[:160], "err", None))
            finally:
                try:
                    if os.path.isfile(raw_pdf):
                        os.unlink(raw_pdf)
                except Exception:
                    pass
                q.put(("save_end", pages if complete else None, close_after))
        self._start_task(work)

    def save_jpg(self):
        if not self._can_begin():
            return
        if not self.pages:
            self.show_toast(t("no_pages"), "warn")
            return
        if self.is_running:
            return
        try:
            folder = self.ensure_folder()
        except Exception as error:
            self.show_toast(str(error), "err")
            return
        self.is_running = True
        self.ui_running(True)
        pages, compress = list(self.pages), self.compress_toggle.isChecked()
        base_q = safe_int(self.comp_q.text(), 68, 20, 95)
        quality = max(40, min(92, base_q + (0 if compress else 25)))
        open_after = self.open_after_toggle.isChecked()
        q = self.msg_queue
        plain = self._plain_jpg

        def work():
            complete = False
            try:
                ok_n = 0
                stamp = datetime.now().strftime("%H%M%S")
                for i, p in enumerate(pages, 1):
                    if core.stop_flag.is_set():
                        break
                    out = core.unique_out_path(str(Path(folder) / f"scan_{i:02d}_{stamp}.jpg"))
                    ok, msg = False, ""
                    if compress:
                        _a, ok, msg, _o, _n = core.process_image(p, out, quality, 0, "JPEG", True)
                        if not ok and msg == "err_no_gain":
                            ok = plain(p, out)
                    else:
                        ok = plain(p, out)
                    if ok:
                        ok_n += 1
                        q.put(("log", f"✓ {os.path.basename(out)}"))
                    else:
                        q.put(("log", f"✗ {i}: {core.tr_msg(msg)}"))
                    q.put(("progress", i / len(pages), f"{i}/{len(pages)}"))
                q.put(("log", f"JPG: {ok_n}/{len(pages)} → {folder}"))
                q.put(("toast", f"JPG: {ok_n}/{len(pages)}", "ok" if ok_n == len(pages) else "warn", folder))
                core.add_history({"time": datetime.now().strftime("%d.%m %H:%M"), "mode": "Scan→files",
                                  "count": ok_n, "saved_mb": 0, "folder": folder})
                if open_after:
                    q.put(("open_folder", folder))
                complete = ok_n == len(pages) and not core.stop_flag.is_set()
            finally:
                q.put(("save_end", pages if complete else None, False))
        self._start_task(work)

    @staticmethod
    def _plain_jpg(src: str, out: str, stop=core.stop_flag) -> bool:
        return core.plain_scan_jpeg(src, out, stop)

    # ------------------------------------------------------------------ thumbnails
    def request_thumb(self, path, size, key):
        if self._thumb_q is None:
            self._thumb_q = queue.Queue()
            self._start_task(self._thumb_worker, name="thumbnails")
        ticket = object()
        self._thumb_tickets[key] = ticket
        self._thumb_q.put((path, size, key, ticket))

    def _thumb_worker(self):
        while True:
            item = self._thumb_q.get()
            if item is None or core.app_closing.is_set():
                return
            path, size, key, ticket = item
            if self._thumb_tickets.get(key) is not ticket:
                continue
            try:
                px2 = (size[0] * 2, size[1] * 2)
                image = core.ScanSessionStore.open_image(path, (px2[0] * 2, px2[1] * 2)).convert("RGB")
                image.thumbnail(px2, Image.Resampling.LANCZOS)
                if self._thumb_tickets.get(key) is ticket:
                    self.msg_queue.put(("thumb", (key, ticket), image, size))
            except Exception as error:
                core._log_exc("thumb worker", error)

    # ------------------------------------------------------------------ core hooks
    def ui_thumb(self, request, pil, size):
        key, ticket = request
        if self._thumb_tickets.get(key) is not ticket:
            return
        self._thumb_tickets.pop(key)
        kind, ident = key
        if kind == "recovery":
            window = self._recovery_window
            try:
                if window is not None and window.isVisible():
                    window.apply_thumb(ident, pil, size)
            except RuntimeError:
                pass
            return
        pix = pil_to_pixmap(pil)
        pix.setDevicePixelRatio(2.0)
        self.grid.model().thumbs[ident] = pix
        self.grid.model().changed_path(ident)

    def ui_progress(self, value, text=None):
        self.progress.show()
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

    def ui_log(self, text):
        self.log_box.appendPlainText(text)

    def ui_toast(self, text, kind="ok", action=None, timeout=6000):
        self.toast(text, kind, action, timeout)

    def ui_badge(self, text):
        self.set_badge(text)

    def ui_running(self, on):
        if on:
            self.progress.show()
        self.app.update_nav_badges()

    def ui_section_message(self, item):
        kind = item[0]
        if kind == "scan_event":
            self._on_scan_event(item[1])
        elif kind == "scan_devices":
            self.apply_devices(*item[1])
        elif kind == "scan_page_ready":
            self._add_scanned_page(item[1])
        elif kind == "scan_finished":
            self._finish_scan(item[1])
        elif kind == "scan_imported":
            self._append_imported(item[1])
        elif kind == "scan_import_end":
            _, skipped, error, stopped = item
            self.is_running = False
            self.ui_running(False)
            self.ui_busy(False)
            self.ui_progress(0 if stopped or error else 1)
            if error:
                self.set_status(t("error"), "err")
                self.show_toast(error, "err")
            elif stopped:
                self.set_status(t("stopped"), "warn")
            else:
                self.set_status(t("ready"))
                if skipped:
                    self.show_toast(t("skipped_n").format(n=skipped), "warn")
        elif kind == "scan_rotated":
            self.apply_rotation(item[1])
        elif kind == "scan_refresh":
            self.grid.model().reset()
            self.pages_changed()
        elif kind == "open_folder":
            open_folder(item[1])
        elif kind == "save_end":
            self.is_running = False
            self.ui_running(False)
            if item[1] == self.pages and self._save_pages(exported=True) and item[2]:
                if _needs_review(self):
                    self.show_recovery()
                else:
                    QTimer.singleShot(0, self.window().close)
        elif kind == "scan_recovered":
            self._recovery_busy = False
            new = [p for p in dict.fromkeys(item[1]) if p not in self.pages]
            self.pages.extend(new)
            restored = set(item[1])
            self._transient_recovery = [r for r in self._transient_recovery if r["path"] not in restored]
            self._save_pages()
            self.grid.model().appended(len(new))
            for path in new:
                self.request_thumb(path, (THUMB_W, THUMB_H), ("page", path))
            self.pages_changed()
            self.update_recovery()
            self.show_toast(t("restore_count").format(n=len(item[1])), "ok")
            window = self._recovery_window
            try:
                if window is not None and window.isVisible():
                    window.refresh()
                    window.set_busy(False)
            except RuntimeError:
                pass
        elif kind == "recovery_saved":
            self._recovery_busy = False
            self.show_toast(t("saved_count").format(n=item[1]), "ok")
            window = self._recovery_window
            try:
                if window is not None and window.isVisible():
                    window.set_busy(False)
            except RuntimeError:
                pass

    def leave(self):
        """Pages stay in the session until the list is cleared."""
        if self._job is not None:
            self._job.cancel()
        self._pages_q.put(None)
        self._thumb_tickets.clear()
        if self._thumb_q is not None:
            self._thumb_q.put(None)
        self._poll.stop()
        SectionCore.leave(self)

    def on_theme(self):
        super().on_theme()
        self.grid.viewport().update()
