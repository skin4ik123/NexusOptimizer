"""History, settings and support pages."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

import NexusPDFOptimizer as core
from nexus_ui import icons, widgets as w
from nexus_ui.sections.base import Page, open_folder
from nexus_ui.theme import THEME

t = core.t


class Segmented(QFrame):
    """Windows 11 segmented control (one choice of a few)."""

    changed = Signal(str)

    def __init__(self, options, current):
        super().__init__()
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = {}
        for value, text in options:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("segment", True)
            b.setChecked(value == current)
            b.clicked.connect(lambda _=False, v=value: self.changed.emit(v))
            self.group.addButton(b)
            self.buttons[value] = b
            lay.addWidget(b)
        # the checked segment is semibold: size every segment for that, or its label is cut
        bold = QFont(THEME.family or self.font().family())
        bold.setPixelSize(14)
        bold.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(bold)
        for b in self.buttons.values():
            b.setMinimumWidth(metrics.horizontalAdvance(b.text()) + 32)
        self.restyle()

    def set(self, value):
        if value in self.buttons:
            self.buttons[value].setChecked(True)

    def restyle(self):
        p = THEME.palette
        self.setStyleSheet(
            f"QFrame#Segmented {{ background: {p.control}; border: 1px solid {p.control_border}; border-radius: 5px; }}"
            f"QPushButton[segment=\"true\"] {{ background: transparent; border: none; border-radius: 4px;"
            f" padding: 4px 14px; min-height: 20px; color: {p.text2}; }}"
            f"QPushButton[segment=\"true\"]:hover {{ background: {p.hover}; }}"
            f"QPushButton[segment=\"true\"]:checked {{ background: {p.accent}; color: {p.on_accent}; font-weight: 600; }}")


def setting_card(icon_name, title, description, control) -> w.Card:
    card = w.Card(horizontal=True, margins=(16, 12, 16, 12), spacing=14)
    glyph = QLabel()
    glyph.setProperty("iconName", icon_name)
    glyph.setPixmap(icons.pixmap(icon_name, THEME.palette.text, 20))
    card.layout().addWidget(glyph, 0, Qt.AlignmentFlag.AlignVCenter)
    text = QVBoxLayout()
    text.setSpacing(2)
    text.addWidget(w.label(title))
    if description:
        text.addWidget(w.label(description, "caption", wrap=True))
    card.layout().addLayout(text, 1)
    card.layout().addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    return card


class ScrollPage(Page):
    def __init__(self, app, title):
        super().__init__(app, title)
        self.status_label.hide()
        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setObjectName("PageContent")
        self.inner = QVBoxLayout(inner)
        self.inner.setContentsMargins(0, 0, 6, 0)
        self.inner.setSpacing(6)
        scroll.setWidget(inner)
        self.body.addWidget(scroll, 1)

    def on_theme(self):
        super().on_theme()
        for glyph in self.findChildren(QLabel):
            name = glyph.property("iconName")
            if name:
                glyph.setPixmap(icons.pixmap(name, THEME.palette.text, 20))
        for seg in self.findChildren(Segmented):
            seg.restyle()


class SettingsPage(ScrollPage):
    def __init__(self, app):
        super().__init__(app, t("settings"))
        s = core.load_settings()
        self.lang_seg = Segmented([("ru", "RU"), ("en", "EN")], core.LANG)
        self.lang_seg.changed.connect(self._on_lang)
        self.inner.addWidget(setting_card("globe", t("language"), "", self.lang_seg))
        self._theme_map = (("System", t("auto")), ("Dark", t("th_dark")), ("Light", t("th_light")))
        self.theme_seg = Segmented(self._theme_map, s.get("theme", "System"))
        self.theme_seg.changed.connect(self._on_theme)
        self.inner.addWidget(setting_card("theme", t("theme"), "", self.theme_seg))
        self.sound_toggle = w.ToggleSwitch("", bool(s.get("sound", True)))
        self.sound_toggle.toggled.connect(self._on_sound)
        self.inner.addWidget(setting_card("sound", t("sound_done"), "", self.sound_toggle))
        self.ctx_toggle = w.ToggleSwitch("", core.is_context_menu_registered())
        self.ctx_toggle.toggled.connect(self._on_ctx)
        self.inner.addWidget(setting_card("menu", t("ctx_menu"), t("ctx_hint").replace("\n", " "), self.ctx_toggle))
        self.inner.addWidget(setting_card("keyboard", t("hotkeys"), t("hotkeys_list"), QWidget()))
        note = w.label(t("session_cleanup_hint"), "caption", wrap=True)
        note.setContentsMargins(4, 10, 4, 0)
        self.inner.addWidget(note)
        self.inner.addStretch(1)

    def _on_lang(self, new):
        if new == core.LANG:
            return
        busy = self.app.busy_section()
        if busy is not None:
            busy.show_toast(t("other_task_running"), "warn")
            self.lang_seg.set(core.LANG)
            return
        if not self.app.can_rebuild():
            self.lang_seg.set(core.LANG)
            return
        for section in self.app._sections.values():
            collect = getattr(section, "collect_settings", None)
            if collect:
                data = collect()
                if isinstance(data, dict):
                    core.save_settings(data)
        core.set_lang(new)
        settings = core.load_settings()
        settings["lang"] = new
        core.save_settings(settings)
        self.app.rebuild(prepared=True)

    def _on_theme(self, mode):
        settings = core.load_settings()
        settings["theme"] = mode
        core.save_settings(settings)
        THEME.apply(QApplication.instance(), mode)

    def _on_sound(self, on):
        settings = core.load_settings()
        settings["sound"] = bool(on)
        core.save_settings(settings)

    def _on_ctx(self, on):
        ok = core.register_context_menu() if on else core.unregister_context_menu()
        if not ok:
            self.ctx_toggle.blockSignals(True)
            self.ctx_toggle.setChecked(not on)
            self.ctx_toggle.blockSignals(False)
            self.toast(t("ctx_fail"), "err")
            return
        if core._hkcu_menu_invisible() and core.is_frozen():
            core._elevate_menu_flag("--register-menu-hklm" if on else "--unregister-menu-hklm")


class SupportPage(ScrollPage):
    def __init__(self, app):
        super().__init__(app, t("support_title"))
        card = w.Card(margins=(24, 22, 24, 22), spacing=14)
        head = QHBoxLayout()
        head.setSpacing(14)
        heart = QLabel()
        heart.setProperty("iconName", "heart")
        heart.setPixmap(icons.pixmap("heart", THEME.palette.accent, 32))
        head.addWidget(heart)
        head.addWidget(w.label(t("support_title"), "subtitle"))
        head.addStretch(1)
        card.layout().addLayout(head)
        text = w.label(t("support_text"), "secondary", wrap=True)
        card.layout().addWidget(text)
        support = w.button(t("support_open"), "heart", accent=True, big=True)
        support.clicked.connect(lambda: core.open_url(core.PROJECT_SUPPORT))
        source = w.button(t("source_code"), "code", big=True)
        source.clicked.connect(lambda: core.open_url(core.PROJECT_SOURCE))
        card.layout().addLayout(w.hbox(support, source, None))
        card.layout().addWidget(w.label(t("source_hint"), "tertiary", wrap=True))
        self.inner.addWidget(card)
        self.inner.addStretch(1)

    def on_theme(self):
        super().on_theme()
        for glyph in self.findChildren(QLabel):
            if glyph.property("iconName") == "heart":
                glyph.setPixmap(icons.pixmap("heart", THEME.palette.accent, 32))


class HistoryRow(QFrame):
    def __init__(self, item, time_s):
        super().__init__()
        self.folder = item.get("folder") or ""
        self.setObjectName("HistoryRow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 14, 9)
        lay.setSpacing(12)
        tm = time_s.split(" ")[1] if " " in time_s else time_s
        when = w.label(tm, "tertiary")
        when.setFixedWidth(44)
        lay.addWidget(when)
        mode = w.label(core._localize_mode(item.get("mode", "—")), "strong")
        mode.setFixedWidth(150)
        lay.addWidget(mode)
        count = w.label(f"×{item.get('count', 0)}", "secondary")
        count.setFixedWidth(48)
        lay.addWidget(count)
        folder = w.label(self.folder, "tertiary")
        folder.setMinimumWidth(80)
        lay.addWidget(folder, 1)
        saved = float(item.get("saved_mb") or 0)
        amount = w.label(f"−{core.human_size(saved * 1048576)}" if saved > 0 else "—", "strong")
        amount.setProperty("tone", "accent")
        lay.addWidget(amount)
        if self.folder:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(self.folder)
        self.restyle()

    def restyle(self):
        p = THEME.palette
        self.setStyleSheet(f"QFrame#HistoryRow {{ background: {p.layer}; border: 1px solid {p.stroke}; border-radius: 6px; }}"
                           f"QFrame#HistoryRow:hover {{ background: {p.control_hover}; }}")

    def mousePressEvent(self, event):
        if self.folder and os.path.isdir(self.folder):
            open_folder(self.folder)
        super().mousePressEvent(event)


class HistoryPage(ScrollPage):
    def __init__(self, app):
        super().__init__(app, t("history_title"))
        clear = w.button(t("history_clear"), "trash", danger=True)
        clear.clicked.connect(self._clear)
        self.status_label.hide()
        self.body.itemAt(0).layout().addWidget(clear)
        stats = QHBoxLayout()
        stats.setSpacing(10)
        self._stats = []
        for index, caption in enumerate((t("total_saved"), t("files_done"), t("operations"))):
            card = w.Card(margins=(18, 14, 18, 14), spacing=2)
            value = w.label("0", "subtitle")
            if index == 0:
                value.setProperty("tone", "accent")
            card.layout().addWidget(value)
            card.layout().addWidget(w.label(caption, "caption"))
            stats.addWidget(card, 1)
            self._stats.append(value)
        self.body.insertLayout(1, stats)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        self.inner.addLayout(self.rows)
        self.empty = w.label(t("history_empty_hint"), "secondary")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.inner.addWidget(self.empty)
        self.inner.addStretch(1)
        self.reload()

    def showEvent(self, event):
        super().showEvent(event)
        self.reload()

    def reload(self):
        while self.rows.count():
            item = self.rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        hist = core.load_json(core.HISTORY_FILE, [])
        every = [x for x in (hist if isinstance(hist, list) else []) if isinstance(x, dict)]
        rows = every[:200]   # the newest are listed; the totals count every kept operation
        saved_mb = sum(float(x.get("saved_mb") or 0) for x in every)
        files = sum(core.safe_int(x.get("count"), 0) for x in every)
        self._stats[0].setText(core.human_size(saved_mb * 1048576))
        self._stats[1].setText(str(files))
        self._stats[2].setText(str(len(every)))
        today = datetime.now().strftime("%d.%m")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%d.%m")
        last_day = None
        for item in rows:
            time_s = str(item.get("time", ""))
            day = time_s.split(" ")[0] if " " in time_s else time_s
            if day != last_day:
                last_day = day
                caption = t("today") if day == today else (t("yesterday") if day == yesterday else day)
                head = w.label(str(caption).upper(), "tertiary")
                head.setContentsMargins(4, 10, 0, 2)
                self.rows.addWidget(head)
            self.rows.addWidget(HistoryRow(item, time_s))
        self.empty.setVisible(not rows)

    def _clear(self):
        core.save_json(core.HISTORY_FILE, [])
        self.reload()

    def on_theme(self):
        super().on_theme()
        for row in self.findChildren(HistoryRow):
            row.restyle()
