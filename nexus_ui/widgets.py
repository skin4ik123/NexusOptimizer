"""Windows 11 style building blocks: navigation pane, cards, toggle switch,
expander, info bar toasts and the virtualised file list."""
from __future__ import annotations

import os

from PySide6.QtCore import (QAbstractListModel, QEasingCurve, QModelIndex, QPoint, QPropertyAnimation, QRect,
                            QRectF, QSize, Qt, QTimer, QVariantAnimation, Property, Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QFrame, QGraphicsOpacityEffect, QHBoxLayout,
                               QLabel, QListView, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget)

from nexus_ui import icons
from nexus_ui.theme import THEME, parse_color


def color(name: str) -> QColor:
    return parse_color(getattr(THEME.palette, name))


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def set_prop(widget, name, value):
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def button(text: str = "", icon_name: str | None = None, accent=False, subtle=False, big=False,
           danger=False, tip: str | None = None) -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if accent:
        btn.setProperty("accent", True)
    if subtle:
        btn.setProperty("subtle", True)
    if big:
        btn.setProperty("big", True)
    if danger:
        btn.setProperty("danger", True)
    if icon_name:
        btn.setProperty("iconName", icon_name)
        btn.setIconSize(QSize(16, 16))
        refresh_icon(btn)
    if tip:
        btn.setToolTip(tip)
    fit_button(btn)
    return btn


def fit_button(btn):
    """Width from the real font: QSS padding + icon are not in Qt's hint."""
    from nexus_ui.theme import THEME as _T
    font = QFont(_T.family or btn.font().family())
    font.setPixelSize(14)
    if btn.property("accent"):
        font.setWeight(QFont.Weight.DemiBold)
    text_w = QFontMetrics(font).horizontalAdvance(btn.text()) if btn.text() else 0
    icon_w = 24 if btn.property("iconName") else 0
    pad = 46 if btn.property("big") else 28
    btn.setMinimumWidth(text_w + icon_w + (pad if btn.text() else 12))
    btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)


class CommandRow(QWidget):
    """Buttons in a row; when the labels do not fit they collapse to icons
    with tooltips, as the Windows 11 command bar does."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(4)
        self.buttons = []
        self.compact = False

    def add(self, btn):
        btn.setProperty("fullText", btn.text())
        if btn.text():
            btn.setToolTip(btn.text())
        self.buttons.append(btn)
        self.lay.addWidget(btn)
        return btn

    def add_stretch(self):
        self.lay.addStretch(1)

    def minimumSizeHint(self):
        # icons only: the row must be able to shrink below its labelled width
        return QSize(sum(44 for _ in self.buttons) + 4 * len(self.buttons), 34)

    def sizeHint(self):
        return QSize(sum(full for full, _icon in self._widths()) + 4 * len(self.buttons), 34)

    def _widths(self):
        from nexus_ui.theme import THEME as _T
        font = QFont(_T.family or self.font().family())
        font.setPixelSize(14)
        fm = QFontMetrics(font)
        return [(fm.horizontalAdvance(b.property("fullText") or "") + 46, 40) for b in self.buttons]

    def set_text(self, btn, text):
        """Change a label later without breaking the collapsed state."""
        btn.setProperty("fullText", text)
        btn.setToolTip(text)
        self._state = None
        self.updateGeometry()
        self._relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        widths = self._widths()
        available = self.width() - 4 * len(self.buttons) - 8
        labelled = [True] * len(self.buttons)
        # secondary commands (right side, added last) give up their labels first
        for index in range(len(self.buttons) - 1, -1, -1):
            total = sum(full if keep else icon for keep, (full, icon) in zip(labelled, widths))
            if total <= available:
                break
            labelled[index] = False
        state = tuple(labelled)
        if state != getattr(self, "_state", None):
            self._state = state
            self.compact = not all(labelled)
            for keep, b in zip(labelled, self.buttons):
                b.setText(b.property("fullText") if keep else "")
                fit_button(b)
                if not keep:
                    b.setMinimumWidth(40)


def refresh_icon(widget):
    name = widget.property("iconName")
    if not name:
        return
    role = "on_accent" if widget.property("accent") else ("err" if widget.property("danger") else "text")
    widget.setIcon(icons.themed(name, role, 16))


def refresh_icons(root: QWidget):
    for widget in [root, *root.findChildren(QAbstractButton)]:
        if widget.property("iconName"):
            refresh_icon(widget)


class Card(QFrame):
    def __init__(self, parent=None, margins=(16, 14, 16, 14), spacing=10, horizontal=False):
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        lay.setContentsMargins(*margins)
        lay.setSpacing(spacing)

    def add(self, widget, stretch=0):
        self.layout().addWidget(widget, stretch)
        return widget


def hbox(*widgets, spacing=8, margins=(0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for widget in widgets:
        if widget is None:
            lay.addStretch(1)
        elif isinstance(widget, int):
            lay.addSpacing(widget)
        elif isinstance(widget, (QHBoxLayout, QVBoxLayout)):
            lay.addLayout(widget)
        else:
            lay.addWidget(widget)
    return lay


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("Divider")
    return line


# ------------------------------------------------------------------ toggle switch
class ToggleSwitch(QAbstractButton):
    """Windows 11 toggle: pill track, sliding knob, optional label on the right."""

    def __init__(self, text: str = "", checked: bool = False, parent=None, wrap: bool = False):
        super().__init__(parent)
        self._wrap = wrap
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QVariantAnimation(self, duration=140, easingCurve=QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._moved)
        self.toggled.connect(self._animate)
        if wrap:
            # in a narrow column a long label wraps onto a second line instead of being cut off
            policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def _animate(self, on):
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _moved(self, value):
        self._pos = float(value)
        self.update()

    def setChecked(self, on):  # noqa: N802 - Qt naming
        super().setChecked(on)
        anim = getattr(self, "_anim", None)
        if anim is None or anim.state() != QVariantAnimation.State.Running:
            self._pos = 1.0 if on else 0.0
            self.update()

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        text_w = fm.horizontalAdvance(self.text()) + 12 if self.text() else 0
        return QSize(40 + text_w, 28)

    def minimumSizeHint(self):
        if not self._wrap:
            return super().minimumSizeHint()
        fm = QFontMetrics(self.font())
        longest = max((fm.horizontalAdvance(word) for word in self.text().split()), default=0)
        return QSize(56 + longest if self.text() else 40, 28)

    def hasHeightForWidth(self):
        return self._wrap and bool(self.text())

    def heightForWidth(self, width):
        if not self._wrap or not self.text():
            return 28
        box = QFontMetrics(self.font()).boundingRect(QRect(0, 0, max(10, width - 52), 10000),
                                                     Qt.TextFlag.TextWordWrap, self.text())
        return max(28, box.height() + 8)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(0.5, (self.height() - 20) / 2 + 0.5, 40, 20)
        on = self.isChecked()
        hover = self.underMouse()
        if not self.isEnabled():
            fill, border, knob = QColor(0, 0, 0, 0), color("disabled"), color("disabled")
        elif on:
            fill = color("accent_hover" if hover else "accent")
            border, knob = fill, color("on_accent")
        else:
            fill = color("hover") if hover else QColor(0, 0, 0, 0)
            border, knob = color("text2"), color("text2")
        p.setPen(QPen(border, 1))
        p.setBrush(fill)
        p.drawRoundedRect(track, 10, 10)
        radius = 6 if hover and self.isEnabled() else 5
        cx = track.left() + 10 + self._pos * 20
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(knob)
        p.drawEllipse(QRectF(cx - radius, track.center().y() - radius, radius * 2, radius * 2))
        if self.text():
            p.setPen(color("text" if self.isEnabled() else "disabled"))
            p.drawText(QRect(52, 0, self.width() - 52, self.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
                       | (Qt.TextFlag.TextWordWrap if self._wrap else Qt.TextFlag(0)), self.text())
        p.end()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


# ------------------------------------------------------------------ navigation pane
class NavItem(QAbstractButton):
    def __init__(self, key: str, text: str, icon_name: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.icon_name = icon_name
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(40)
        self.badge = ""

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(4, 2, -4, -2)
        if self.isChecked():
            p.setBrush(color("hover"))
        elif self.isDown():
            p.setBrush(color("pressed"))
        elif self.underMouse():
            p.setBrush(color("hover"))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 5, 5)
        role = "accent" if self.isChecked() else "text"
        pix = icons.pixmap(self.icon_name, getattr(THEME.palette, role), 18)
        p.drawPixmap(QPoint(18, (self.height() - 18) // 2), pix)
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(color("text"))
        p.drawText(QRect(50, 0, self.width() - 60, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        if self.badge:
            fm = QFontMetrics(self.font())
            w = fm.horizontalAdvance(self.badge) + 14
            badge = QRectF(self.width() - w - 14, (self.height() - 18) / 2, w, 18)
            p.setBrush(color("accent"))
            p.drawRoundedRect(badge, 9, 9)
            p.setPen(color("on_accent"))
            small = QFont(self.font())
            small.setPixelSize(11)
            small.setWeight(QFont.Weight.DemiBold)
            p.setFont(small)
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, self.badge)
        p.end()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


class NavigationPane(QFrame):
    """Left navigation with an accent pill that slides to the selected item."""

    selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("NavPane")
        self.setFixedWidth(232)
        self.items: dict = {}
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(6, 8, 6, 10)
        self._lay.setSpacing(2)
        self._indicator = QWidget(self)
        self._indicator.setFixedSize(3, 16)
        self._indicator.hide()
        self._anim = QPropertyAnimation(self._indicator, b"pos", self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.current = None
        THEME.changed.connect(self._restyle)
        self._restyle()

    def _restyle(self):
        self._indicator.setStyleSheet(f"background: {THEME.palette.accent}; border-radius: 1px;")
        for item in self.items.values():
            item.update()

    def add_header(self, widget):
        self._lay.addWidget(widget)

    def add_item(self, key, text, icon_name) -> NavItem:
        item = NavItem(key, text, icon_name, self)
        item.clicked.connect(lambda _=False, k=key: self.select(k, emit=True))
        self.items[key] = item
        self._lay.addWidget(item)
        return item

    def add_stretch(self):
        self._lay.addStretch(1)

    def add_widget(self, widget):
        self._lay.addWidget(widget)

    def select(self, key, emit=False, animate=True):
        for k, item in self.items.items():
            item.setChecked(k == key)
        self.current = key
        target = self.items.get(key)
        if target is not None:
            QTimer.singleShot(0, lambda: self._move_indicator(target, animate))
        if emit:
            self.selected.emit(key)

    def _move_indicator(self, target, animate):
        end = QPoint(target.x() + 4, target.y() + (target.height() - 16) // 2)
        self._indicator.raise_()
        if not self._indicator.isVisible() or not animate:
            self._indicator.move(end)
            self._indicator.show()
            return
        self._anim.stop()
        self._anim.setStartValue(self._indicator.pos())
        self._anim.setEndValue(end)
        self._anim.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.current in self.items:
            self._move_indicator(self.items[self.current], False)


# ------------------------------------------------------------------ expander
class Expander(QWidget):
    """A header that folds a block of rarely used settings in and out."""

    def __init__(self, title: str, summary: str = "", parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.header = QToolButton()
        self.header.setProperty("subtle", True)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setText(f"{title}  ·  {summary}" if summary else title)
        self.header.setProperty("iconName", "chevron_right")
        self.header.setIconSize(QSize(14, 14))
        refresh_icon(self.header)
        self.header.clicked.connect(self.toggle)
        lay.addWidget(self.header, 0, Qt.AlignmentFlag.AlignLeft)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(4, 0, 0, 0)
        self.body_layout.setSpacing(8)
        self.body.hide()
        lay.addWidget(self.body)
        self.expanded = False

    def toggle(self):
        self.set_expanded(not self.expanded)

    def set_expanded(self, on: bool):
        self.expanded = on
        self.body.setVisible(on)
        self.header.setProperty("iconName", "chevron" if on else "chevron_right")
        refresh_icon(self.header)
        if on:
            effect = QGraphicsOpacityEffect(self.body)
            self.body.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", self.body)
            anim.setDuration(160)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.finished.connect(lambda: self.body.setGraphicsEffect(None))
            anim.start()
            self._anim = anim


# ------------------------------------------------------------------ info bar toast
class InfoBar(QFrame):
    closed = Signal()
    SEVERITY = {"ok": ("success", "ok", "ok_soft"), "warn": ("warn", "warn", "warn_soft"),
                "err": ("error", "err", "err_soft"), "info": ("info", "info", "info_soft")}

    def __init__(self, text: str, kind: str = "ok", action=None, parent=None):
        super().__init__(parent)
        self.kind = kind if kind in self.SEVERITY else "info"
        icon_name, fg, bg = self.SEVERITY[self.kind]
        self.setObjectName("InfoBar")
        p = THEME.palette
        self.setStyleSheet(f"QFrame#InfoBar {{ background: {getattr(p, bg)}; border: 1px solid {p.stroke};"
                           f" border-radius: 8px; }} QLabel {{ color: {p.text}; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 8, 10)
        lay.setSpacing(10)
        glyph = QLabel()
        glyph.setPixmap(icons.pixmap(icon_name, getattr(p, fg), 18))
        lay.addWidget(glyph, 0, Qt.AlignmentFlag.AlignTop)
        self.text = QLabel(text)
        self.text.setWordWrap(True)
        self.text.setMinimumWidth(220)
        self.text.setMaximumWidth(420)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.text, 1)
        self.action_button = None
        if action:
            caption, callback = action
            self.action_button = button(caption, "external")
            # clicked(bool) would land in the callback's first parameter (the
            # folder of "Open folder" became False and nothing opened)
            self.action_button.clicked.connect(lambda _checked=False, run=callback: run())
            self.action_button.clicked.connect(self.dismiss)
            lay.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignVCenter)
        close = QToolButton()
        close.setProperty("subtle", True)
        close.setProperty("iconName", "close")
        close.setIconSize(QSize(12, 12))
        refresh_icon(close)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.dismiss)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(180)
        self._closing = False
        self._fade.finished.connect(self._faded)

    def show_animated(self):
        self.show()
        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    def dismiss(self):
        if self._closing or self.isHidden():
            return
        self._closing = True
        if not self.isVisible():
            # its page is not on screen (another section is shown): no fade to
            # watch, and waiting for one left the toast up for good
            self._done()
            return
        self._fade.stop()
        self._fade.setStartValue(self._effect.opacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _faded(self):
        if self._closing:
            self._done()

    def _done(self):
        self.hide()
        self.closed.emit()
        self.deleteLater()


class ToastHost:
    """Keeps one info bar in the bottom-right corner of a widget."""

    def __init__(self, host: QWidget):
        self.host = host
        self.current: InfoBar | None = None
        self.above: QWidget | None = None   # toasts sit above this bar, never over its buttons

    def show(self, text, kind="ok", action=None, timeout=6000) -> InfoBar:
        if self.current is not None:
            try:
                self.current.hide()
                self.current.deleteLater()
            except RuntimeError:
                pass
        bar = InfoBar(text, kind, action, self.host)
        bar.adjustSize()
        self.current = bar
        self.place()
        bar.raise_()
        bar.show_animated()
        timer = QTimer(bar)  # dies with its bar
        timer.setSingleShot(True)
        timer.timeout.connect(bar.dismiss)
        timer.start(max(2500, timeout + (4000 if action else 0)))
        bar.closed.connect(lambda b=bar: setattr(self, "current", None) if self.current is b else None)
        return bar

    def place(self):
        bar = self.current
        if bar is None:
            return
        try:
            hint = bar.sizeHint()
        except RuntimeError:
            self.current = None
            return
        w = min(hint.width(), max(280, self.host.width() - 48))
        bar.resize(w, bar.heightForWidth(w) if bar.hasHeightForWidth() else hint.height())
        bottom = self.host.height() - 24
        if self.above is not None and self.above.isVisible():
            bottom = self.above.mapTo(self.host, QPoint(0, 0)).y() - 12
        bar.move(self.host.width() - bar.width() - 24, max(8, bottom - bar.height()))


# ------------------------------------------------------------------ top-level geometry
def screen_area(widget=None):
    screen = (widget.screen() if widget is not None else None) or QGuiApplication.primaryScreen()
    return screen.availableGeometry()


def fit_window(win, anchor=None, width=None, height=None, center_on=None):
    """Keep a top-level window, frame included, on its monitor and clear of
    the taskbar. As in 3.12, a small screen lowers the minimum size instead of
    pushing the window off the monitor. Before the first show the frame is
    unknown and a typical one (16 x 40) is assumed; call again once shown."""
    area = screen_area(anchor or win)
    frame, inner = win.frameGeometry(), win.geometry()
    if win.isVisible() and frame.width() > inner.width():
        extra_w, extra_h = frame.width() - inner.width(), frame.height() - inner.height()
    else:
        extra_w, extra_h = 16, 40
    max_w, max_h = max(320, area.width() - extra_w), max(240, area.height() - extra_h)
    wanted = getattr(win, "_wanted_minimum", None)
    if wanted is None:
        wanted = win._wanted_minimum = (win.minimumWidth(), win.minimumHeight())
    win.setMinimumSize(min(wanted[0], max_w), min(wanted[1], max_h))
    w_, h_ = width or inner.width(), height or inner.height()
    w_, h_ = max(win.minimumWidth(), min(w_, max_w)), max(win.minimumHeight(), min(h_, max_h))
    if (w_, h_) != (inner.width(), inner.height()):
        win.resize(w_, h_)
    frame = win.frameGeometry()
    fw, fh = max(frame.width(), w_ + (extra_w if not win.isVisible() else 0)), \
        max(frame.height(), h_ + (extra_h if not win.isVisible() else 0))
    if center_on is not None:
        c = center_on.frameGeometry().center()
        x, y = c.x() - fw // 2, c.y() - fh // 2
    else:
        x, y = frame.left(), frame.top()
    x = max(area.left(), min(x, area.right() + 1 - fw))
    y = max(area.top(), min(y, area.bottom() + 1 - fh))
    if (x, y) != (frame.left(), frame.top()):
        win.move(x, y)


# ------------------------------------------------------------------ file list
class FileListModel(QAbstractListModel):
    PathRole = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.paths: list = []
        self.rows = {}
        self.request_thumb = None
        self.info: dict = {}     # path -> dict(state, progress, chip, chip_kind, right, right_accent, thumb, size)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.paths)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.paths):
            return None
        path = self.paths[index.row()]
        if role == Qt.ItemDataRole.ToolTipRole:
            encoder = self.info.get(path, {}).get("encoder")
            return f"{path}\n{encoder}" if encoder else path
        if role == self.PathRole:
            return path
        if role == Qt.ItemDataRole.DisplayRole:
            return os.path.basename(path)
        return None

    def set_paths(self, paths):
        self.beginResetModel()
        self.paths = list(paths)
        self.rows = {p: i for i, p in enumerate(self.paths)}
        keep = set(self.paths)
        for path in self.paths:
            self.info.setdefault(path, {"state": "new"})
        for path in [p for p in self.info if p not in keep]:
            self.info.pop(path, None)
        self.endResetModel()

    def append(self, paths):
        if not paths:
            return
        self.beginInsertRows(QModelIndex(), len(self.paths), len(self.paths) + len(paths) - 1)
        for path in paths:
            self.rows[path] = len(self.paths)
            self.paths.append(path)
            self.info.setdefault(path, {"state": "new"})
        self.endInsertRows()

    def remove(self, paths):
        gone = set(paths)
        if len(gone) > 64:
            # many rows: one reset instead of a signal (and a list shift) per row
            self.beginResetModel()
            self.paths = [p for p in self.paths if p not in gone]
            self.rows = {p: i for i, p in enumerate(self.paths)}
            for path in gone:
                self.info.pop(path, None)
            self.endResetModel()
            return
        for row in range(len(self.paths) - 1, -1, -1):
            if self.paths[row] in gone:
                self.beginRemoveRows(QModelIndex(), row, row)
                self.info.pop(self.paths.pop(row), None)
                self.rows = {p: i for i, p in enumerate(self.paths)}
                self.endRemoveRows()

    def rename(self, old, new):
        row = self.rows.pop(old, None)
        if row is None:
            return
        self.rows[new] = row
        self.paths[row] = new
        self.info[new] = self.info.pop(old, {"state": "new"})
        self.changed(new)

    def update_info(self, path, **values):
        entry = self.info.get(path)
        if entry is None:
            return
        entry.update(values)
        self.changed(path)

    def changed(self, path):
        row = self.rows.get(path)
        if row is not None:
            index = self.index(row)
            self.dataChanged.emit(index, index)

    def update_many(self, paths, **values):
        """Batch notifications for contiguous rows, also after sorting."""
        rows = []
        for path in paths:
            row = self.rows.get(path)
            if row is not None:
                self.info[path].update(values)
                rows.append(row)
        if not rows:
            return
        rows.sort()
        start = last = rows[0]
        for row in rows[1:]:
            if row != last + 1:
                self.dataChanged.emit(self.index(start), self.index(last))
                start = row
            last = row
        self.dataChanged.emit(self.index(start), self.index(last))


class FileItemDelegate(QStyledItemDelegate):
    ROW_H = 60

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.phase = 0.0

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.ROW_H)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        model = index.model()
        path = model.paths[index.row()]
        info = model.info.get(path, {})
        p = THEME.palette
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.setPen(Qt.PenStyle.NoPen)
        if selected:
            painter.setBrush(parse_color(p.accent_soft))
            painter.drawRoundedRect(rect, 6, 6)
            painter.setBrush(parse_color(p.accent))
            painter.drawRoundedRect(QRectF(rect.left(), rect.center().y() - 9, 3, 18), 1.5, 1.5)
        elif hover:
            painter.setBrush(parse_color(p.hover))
            painter.drawRoundedRect(rect, 6, 6)
        # thumbnail or extension badge
        thumb_rect = QRectF(rect.left() + 12, rect.center().y() - 21, 42, 42)
        thumb = info.get("thumb")
        if thumb is None and model.request_thumb and not info.get("requested"):
            info["requested"] = True
            model.request_thumb(path)
        if isinstance(thumb, QPixmap) and not thumb.isNull():
            clip = QPainterPath()
            clip.addRoundedRect(thumb_rect, 5, 5)
            painter.setClipPath(clip)
            scaled = thumb.scaled(thumb_rect.size().toSize() * 2, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                  Qt.TransformationMode.SmoothTransformation)
            scaled.setDevicePixelRatio(2)
            sw, sh = scaled.width() / 2, scaled.height() / 2
            painter.drawPixmap(QRectF(thumb_rect.center().x() - sw / 2, thumb_rect.center().y() - sh / 2, sw, sh),
                               scaled, QRectF(scaled.rect()))
            painter.setClipping(False)
        else:
            painter.setBrush(parse_color(p.control))
            painter.setPen(QPen(parse_color(p.stroke), 1))
            painter.drawRoundedRect(thumb_rect, 5, 5)
            ext = os.path.splitext(path)[1].lstrip(".").upper()[:4] or "?"
            font = QFont(option.font)
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(parse_color(p.text2))
            painter.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, ext)
        # right side: chip or progress, then size
        chip_w = 132
        chip_rect = QRectF(rect.right() - chip_w - 10, rect.center().y() - 12, chip_w, 24)
        size_rect = QRectF(chip_rect.left() - 178, rect.top(), 170, rect.height())
        state = info.get("state", "new")
        if state in ("run", "prog"):
            bar = QRectF(chip_rect.left() + 6, chip_rect.center().y() - 2, chip_w - 12, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(parse_color(p.control_bottom))
            painter.drawRoundedRect(bar, 2, 2)
            painter.setBrush(parse_color(p.accent))
            if state == "prog" and info.get("progress") is not None:
                value = max(0.0, min(1.0, float(info["progress"])))
                painter.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * value, bar.height()), 2, 2)
            else:
                seg = bar.width() * 0.35
                x = bar.left() - seg + (bar.width() + seg) * self.phase
                painter.setClipRect(bar)
                painter.drawRoundedRect(QRectF(x, bar.top(), seg, bar.height()), 2, 2)
                painter.setClipping(False)
        elif info.get("chip"):
            kind = info.get("chip_kind", "muted")
            fg, bg = {"ok": (p.ok, p.ok_soft), "warn": (p.warn, p.warn_soft), "err": (p.err, p.err_soft),
                      "muted": (p.text2, p.control)}.get(kind, (p.text2, p.control))
            font = QFont(option.font)
            font.setPixelSize(12)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = QFontMetrics(font)
            text = fm.elidedText(info["chip"], Qt.TextElideMode.ElideRight, chip_w - 16)
            w = min(chip_w, fm.horizontalAdvance(text) + 20)
            pill = QRectF(chip_rect.right() - w, chip_rect.top(), w, chip_rect.height())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(parse_color(bg))
            painter.drawRoundedRect(pill, 12, 12)
            painter.setPen(parse_color(fg))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)
        font = QFont(option.font)
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(parse_color(p.accent if info.get("right_accent") else p.text2))
        right = info.get("right") or info.get("size_text", "")
        painter.drawText(size_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                         QFontMetrics(font).elidedText(right, Qt.TextElideMode.ElideLeft, int(size_rect.width())))
        # name and folder
        left = thumb_rect.right() + 14
        text_w = int(size_rect.left() - left - 12)
        name_font = QFont(option.font)
        name_font.setPixelSize(14)
        name_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(name_font)
        painter.setPen(parse_color(p.text))
        name = QFontMetrics(name_font).elidedText(os.path.basename(path), Qt.TextElideMode.ElideMiddle, text_w)
        painter.drawText(QRectF(left, rect.top() + 9, text_w, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
        folder_font = QFont(option.font)
        folder_font.setPixelSize(12)
        painter.setFont(folder_font)
        painter.setPen(parse_color(p.text3))
        folder = QFontMetrics(folder_font).elidedText(os.path.dirname(path), Qt.TextElideMode.ElideMiddle, text_w)
        painter.drawText(QRectF(left, rect.top() + 30, text_w, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, folder)
        painter.restore()


class FileListView(QListView):
    """Virtualised list: only visible rows are painted, thousands stay fast."""

    def __init__(self, empty_text: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("FileList")
        self.model_ = FileListModel(self)
        self.setModel(self.model_)
        self.delegate = FileItemDelegate(self)
        self.setItemDelegate(self.delegate)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setSpacing(0)
        self.empty_text = empty_text
        self._anim = QTimer(self)
        self._anim.setInterval(33)
        self._anim.timeout.connect(self._tick)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def _tick(self):
        self.delegate.phase = (self.delegate.phase + 0.025) % 1.0
        busy = any(v.get("state") == "run" for v in self.model_.info.values())
        if not busy:
            self._anim.stop()
        self.viewport().update()

    def ensure_animation(self):
        if not self._anim.isActive():
            self._anim.start()

    def selected_paths(self):
        return [self.model_.paths[i.row()] for i in self.selectionModel().selectedIndexes()
                if i.row() < len(self.model_.paths)]

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.model_.rowCount() == 0 and self.empty_text:
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            area = self.viewport().rect()
            pix = icons.pixmap("drop", THEME.palette.text3, 40)
            painter.drawPixmap(QPoint(area.center().x() - 20, area.center().y() - 60), pix)
            painter.setPen(color("text2"))
            painter.drawText(QRect(area.left() + 20, area.center().y() - 10, area.width() - 40, 60),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                             self.empty_text)
            painter.end()


class DropOverlay(QWidget):
    """Shown over the page while files are dragged across the window."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.text = ""
        self.hide()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        fill = color("accent")
        fill.setAlpha(28)
        p.setBrush(fill)
        pen = QPen(color("accent"), 2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(rect, 12, 12)
        pix = icons.pixmap("drop", THEME.palette.accent, 44)
        p.drawPixmap(QPoint(int(rect.center().x()) - 22, int(rect.center().y()) - 56), pix)
        font = QFont(self.font())
        font.setPixelSize(18)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(color("accent"))
        p.drawText(QRectF(rect.left(), rect.center().y() - 4, rect.width(), 40), Qt.AlignmentFlag.AlignCenter, self.text)
        p.end()
