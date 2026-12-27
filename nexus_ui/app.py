"""Main window of Nexus Optimizer (Qt)."""
from __future__ import annotations

import os
import re
import sys
import threading
import time
import traceback

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QStackedWidget,
                               QVBoxLayout, QWidget)

import NexusPDFOptimizer as core
from nexus_logic import TaskHost, classify_paths
from nexus_ui import icons, theme as theme_mod, widgets as w
from nexus_ui.theme import THEME

t = core.t

NAV = (("pdf", "pdf", "doc"), ("img", "photo", "img"), ("vid", "video", "vid"),
       ("scan", "scanner", "scan"), ("hist", "history", "history"))
FOOTER = (("support", "support", "heart"), ("settings", "settings", "gear"))


def section_classes():
    from nexus_ui.sections.files import ImageSection, PdfSection, VideoSection
    from nexus_ui.sections.scan import ScanSection
    from nexus_ui.sections.pages import HistoryPage, SettingsPage, SupportPage
    return {"pdf": PdfSection, "img": ImageSection, "vid": VideoSection, "scan": ScanSection,
            "hist": HistoryPage, "settings": SettingsPage, "support": SupportPage}


def app_icon() -> QIcon:
    result = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 128, 256):
        result.addPixmap(icons.pixmap("logo", "#12A493", size, 1.0))
    return result


class MainWindow(QWidget, TaskHost):
    paths_classified = Signal(object, object)

    def __init__(self):
        QWidget.__init__(self)
        TaskHost.__init__(self)
        self.setObjectName("Root")
        self.setWindowTitle(f"{core.APP_NAME} v{core.APP_VERSION}")
        self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)
        self.paths_classified.connect(self._routed)
        self.setMinimumSize(1000, 680)
        self.mica = theme_mod.mica_supported()
        if self.mica:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._saved_files: dict = {}
        self.current = None
        self._current_name = ""
        self._closing = False
        self._close_done = False
        self._cleanup_tries = 0
        self._build_shell()
        self._shortcuts()
        THEME.changed.connect(self._on_theme)
        try:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_system_scheme)
        except Exception:
            pass
        self.restore_geometry()
        settings = core.load_settings()
        start = settings.get("last_section", "pdf")
        self.show_section(start if start in ("pdf", "img", "vid", "scan", "hist") else "pdf", animate=False)
        self._ipc = QTimer(self)
        self._ipc.setInterval(250)
        self._ipc.timeout.connect(self._poll_ipc)
        self._start_stall_watch()

    # ------------------------------------------------------------------ shell
    def _build_shell(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.nav = w.NavigationPane()
        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(14, 10, 8, 16)
        head_lay.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(icons.pixmap("logo", "#12A493", 28))
        head_lay.addWidget(logo)
        head_lay.addWidget(w.label(core.APP_NAME, "appname"))
        head_lay.addStretch(1)
        self.nav.add_header(head)
        for key, tkey, icon_name in NAV:
            self.nav.add_item(key, t(tkey), icon_name)
        self.nav.add_stretch()
        for key, tkey, icon_name in FOOTER:
            self.nav.add_item(key, t(tkey), icon_name)
        foot = w.label(f"v{core.APP_VERSION}  ·  Crafted by {core.APP_AUTHOR}", "tertiary")
        foot.setContentsMargins(16, 8, 8, 0)
        self.nav.add_widget(foot)
        self.nav.selected.connect(lambda key: self.show_section(key))
        root.addWidget(self.nav)
        self.content = QWidget()
        self.content.setObjectName("Content")
        content_lay = QVBoxLayout(self.content)
        content_lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        content_lay.addWidget(self.stack)
        root.addWidget(self.content, 1)
        self.overlay = w.DropOverlay(self.content)

    def _shortcuts(self):
        def bind(seq, handler):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(handler)
        bind("Ctrl+Return", lambda: self._call("start"))
        bind("Ctrl+Enter", lambda: self._call("start"))
        bind("Delete", lambda: self._call("remove_hotkey"))
        bind("Ctrl+O", lambda: self._call("add_dialog"))
        bind("Escape", self.cancel_current_task)
        bind("Ctrl+A", lambda: self._call("select_all_hotkey"))
        bind("F2", self.scan_hotkey)
        bind("Ctrl+Shift+S", self.scan_hotkey)
        # a focused text field keeps Ctrl+Delete (delete the next word)
        bind("Ctrl+Delete", self.clear_hotkey)
        bind("Ctrl+Shift+N", lambda: self.clear_hotkey(text_key=False))

    def scan_hotkey(self):
        """F2 on the scanner page: scan. Other pages ignore it. It never stops a
        scan that is running (Esc does), so a second press cannot lose pages."""
        section = self.current
        if getattr(section, "_job", None) is None and hasattr(section, "scan"):
            try:
                section.scan()
            except Exception as error:
                core._log_exc("hotkey", error)

    def clear_hotkey(self, text_key=True):
        """Ctrl+Delete or Ctrl+Shift+N: clear the list of the current page
        (scanned pages go to the recovery list, as with the button); not while
        it is working. Only Ctrl+Delete (text_key) means something in a text field."""
        focus = QApplication.focusWidget()
        if not text_key:
            focus = None
        if isinstance(focus, QLineEdit):
            # in a text field Ctrl+Delete keeps its usual meaning: delete the
            # next word (Qt 6 does not claim it for the field by itself)
            if not focus.isReadOnly():
                focus.cursorWordForward(True)
                focus.del_()
            return
        if isinstance(focus, (QAbstractSpinBox, QPlainTextEdit, QTextEdit)):
            return
        section = self.current
        if getattr(section, "is_running", False):
            return
        handler = getattr(section, "clear_pages", None) or getattr(section, "clear_files", None)
        if handler is not None:
            try:
                handler()
            except Exception as error:
                core._log_exc("hotkey", error)

    def _call(self, name):
        section = self.current
        handler = getattr(section, name, None)
        if handler is None and name == "remove_hotkey":
            handler = getattr(section, "remove_selected", None)
        if handler is not None:
            try:
                handler()
            except Exception as error:
                core._log_exc("hotkey", error)

    def paintEvent(self, _event):
        painter = QPainter(self)
        if not self.mica:
            painter.fillRect(self.rect(), THEME.color("window"))
        painter.end()

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_fitted", False):
            self._fitted = True
            QTimer.singleShot(0, self.fit_to_screen)
        theme_mod.set_dark_title_bar(self, THEME.palette.dark)
        if self.mica and not getattr(self, "_mica_on", False):
            self._mica_on = theme_mod.enable_mica(self)
            if not self._mica_on:
                self.mica = False
                THEME.mica = False
                THEME.apply(QApplication.instance())
                self.update()

    # ------------------------------------------------------------------ sections
    def show_section(self, name, animate=True):
        classes = section_classes()
        if name not in classes:
            name = "pdf"
        if name == self._current_name and self.current is not None:
            return
        self._current_name = name
        self.nav.select(name, animate=animate)
        if name not in self._sections:
            page = classes[name](self)
            self._sections[name] = page
            self.stack.addWidget(page)
            saved = self._saved_files.pop(name, None)
            if saved is not None:
                page.restore_queue(saved)
        page = self._sections[name]
        self.current = page
        self.stack.setCurrentWidget(page)
        if animate:
            self._entrance(page)
        if name in ("pdf", "img", "vid", "scan", "hist"):
            # remembered in memory and written on close: a click between
            # sections must never wait on settings.json
            self._last_section = name

    def _entrance(self, page):
        effect = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b"opacity", page)
        fade.setDuration(180)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        slide = QPropertyAnimation(page, b"pos", page)
        slide.setDuration(220)
        slide.setStartValue(QPoint(0, 24))
        slide.setEndValue(QPoint(0, 0))
        slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade.finished.connect(lambda: page.setGraphicsEffect(None))
        fade.start()
        slide.start()
        page._entrance_anims = (fade, slide)

    def update_nav_badges(self):
        for key, item in self.nav.items.items():
            section = self._sections.get(key)
            busy = bool(section is not None and (getattr(section, "is_running", False)
                                                 or getattr(section, "_scanning", False)))
            item.badge = "…" if busy and key != self._current_name else ""
            item.update()

    def cancel_current_task(self):
        section = self.busy_section() or self.current
        if section is not None and hasattr(section, "_stop"):
            section._stop()

    def can_rebuild(self):
        scan = self._sections.get("scan")
        return self.busy_section() is None and (scan is None or scan.can_rebuild_scan())

    def rebuild(self, *, prepared=False):
        """Language switch: rebuild every page, keeping the file lists."""
        if not prepared and not self.can_rebuild():
            return False
        name = self._current_name or "pdf"
        for key, section in list(self._sections.items()):
            if hasattr(section, "save_queue"):
                self._saved_files[key] = section.save_queue()
            try:
                section.leave()
            except Exception as error:
                core._log_exc("rebuild section", error)
            self.stack.removeWidget(section)
            section.deleteLater()
        self._sections.clear()
        self.current = None
        self._current_name = ""
        old = self.layout()
        while old.count():
            item = old.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        QWidget().setLayout(old)  # detach the old layout
        self._build_shell()
        self.show_section(name, animate=False)
        return True

    # ------------------------------------------------------------------ theme
    def _on_theme(self):
        theme_mod.set_dark_title_bar(self, THEME.palette.dark)
        for section in self._sections.values():
            if hasattr(section, "on_theme"):
                section.on_theme()
        self.nav.update()
        self.update()

    def _on_system_scheme(self, *_):
        if THEME.mode == "System":
            THEME.apply(QApplication.instance())

    # ------------------------------------------------------------------ files from outside
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not event.source():
            event.acceptProposedAction()
            self.overlay.text = t("drop_here") if "drop_here" in core.TRANSLATIONS.get(core.LANG, {}) else t("drop_strip")
            self.overlay.setGeometry(self.content.rect())
            self.overlay.raise_()
            self.overlay.show()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls() and not event.source():
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.overlay.hide()

    def dropEvent(self, event):
        self.overlay.hide()
        paths = [os.path.normpath(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.dispatch(paths)

    def dispatch(self, paths):
        section = self.current
        if not hasattr(section, "add_paths"):
            self.route_paths(paths)
        elif hasattr(section, "import_paths") and self._current_name != "scan":
            section.import_paths(paths)
        else:
            section.add_paths(paths)

    def route_paths(self, paths):
        """Folder sampling for a forwarded launch must not block the event loop."""
        if self._closing or not paths:
            return

        def classify():
            try:
                self.paths_classified.emit(classify_paths(paths), paths)
            finally:
                with self._task_lock:
                    self._tasks.discard(threading.current_thread())

        thread = threading.Thread(target=classify, name="route-files", daemon=True)
        with self._task_lock:
            self._tasks.add(thread)
        thread.start()

    def _routed(self, best, paths):
        if self._closing:
            return
        self.show_section(best or "pdf")
        self.current.import_paths(paths)

    def _poll_ipc(self):
        messages = []
        try:
            while True:
                messages.append(core._IPC_QUEUE.get_nowait())
        except Exception:
            pass
        if messages:
            if any(m.get("activate") for m in messages):
                self.activate()
            paths = [p for m in messages for p in (m.get("paths") or [])]
            if paths:
                self.route_paths(paths)

    def activate(self):
        self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    def start_services(self, cli_paths):
        if core.is_frozen() or os.environ.get("NEXUS_SINGLE") == "1":
            core._start_instance_server()
        self._ipc.start()
        try:
            core.context_menu_health_check()
        except Exception as error:
            core._log_exc("menu health call", error)
        if cli_paths:
            QTimer.singleShot(450, lambda: self.route_paths(cli_paths))

    # ------------------------------------------------------------------ geometry
    def restore_geometry(self):
        geo = (core.load_settings().get("window_geo") or {}).get("main")
        screen = QGuiApplication.primaryScreen()
        width, height, x, y = 1180, 780, None, None
        if isinstance(geo, str):
            # "WxH+X+Y" as Tk writes it; a monitor left of or above the main one
            # gives "+-1800", which int() refuses
            match = re.fullmatch(r"(\d+)x(\d+)([+-]{1,2}\d+)([+-]{1,2}\d+)", geo.strip())
            try:
                if match:
                    def offset(text):
                        return int(text.replace("+-", "-").replace("-+", "-").lstrip("+"))
                    width, height = int(match.group(1)), int(match.group(2))
                    x, y = offset(match.group(3)), offset(match.group(4))
                    screen = QGuiApplication.screenAt(QPoint(x + 40, y + 20)) or screen
            except ValueError:
                width, height, x, y = 1180, 780, None, None
        area = screen.availableGeometry()
        wanted = getattr(self, "_wanted_minimum", None) or (self.minimumWidth(), self.minimumHeight())
        self._wanted_minimum = wanted
        self.setMinimumSize(min(wanted[0], max(320, area.width() - 16)), min(wanted[1], max(240, area.height() - 40)))
        width = max(self.minimumWidth(), min(width, area.width() - 16))
        height = max(self.minimumHeight(), min(height, area.height() - 40))
        if x is None or not area.adjusted(-8, -8, 8, 8).intersects(QRect(x, y, width, height)):
            x = area.left() + (area.width() - width) // 2
            y = area.top() + (area.height() - height) // 2
        x = max(area.left(), min(x, area.right() - width))
        y = max(area.top(), min(y, area.bottom() - height - 32))
        self.resize(width, height)
        self.move(x, y)

    def fit_to_screen(self):
        """The frame (title bar, borders) is known only once the window is
        shown: shrink and move it so the whole window is on its monitor and
        clear of the taskbar."""
        w.fit_window(self)

    def save_geometry(self):
        if self.isMaximized() or self.isMinimized():
            rect = self.normalGeometry()
        else:
            rect = self.geometry()
            rect = QRect(self.frameGeometry().topLeft(), rect.size())
        settings = core.load_settings()
        geos = settings.get("window_geo") if isinstance(settings.get("window_geo"), dict) else {}
        geos["main"] = f"{rect.width()}x{rect.height()}+{rect.x()}+{rect.y()}"
        settings["window_geo"] = geos
        if getattr(self, "_last_section", None):
            settings["last_section"] = self._last_section
        core.save_settings(settings)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.overlay.isVisible():
            self.overlay.setGeometry(self.content.rect())

    # ------------------------------------------------------------------ closing
    def closeEvent(self, event):
        if self._close_done:
            event.accept()
            return
        event.ignore()
        if self._closing:
            return
        from nexus_ui.sections.scan import confirm_scan_close
        if not confirm_scan_close(self):
            return
        self._closing = True
        try:
            self.save_geometry()
        except Exception as error:
            core._log_exc("save geometry", error)
        core.app_closing.set()
        core.stop_flag.set()
        self.setWindowTitle(t("closing"))
        for section in self._sections.values():
            try:
                section.leave()
            except Exception as error:
                core._log_exc("close section", error)
        self._terminator = core.kill_active_processes()
        QTimer.singleShot(40, self._finish_close)

    def _finish_close(self):
        if self.tasks_alive() or (self._terminator and self._terminator.is_alive()):
            QTimer.singleShot(50, self._finish_close)
            return
        try:
            core.ScanSessionStore.clear()
            # the history of operations stays (History page, "Clear history")
            core.cleanup_stage_journal(core.TEMP_DIR)
            core.remove_owned_tree(core.TEMP_DIR)
        except OSError as error:
            self._cleanup_tries += 1
            if self._cleanup_tries < 10:
                QTimer.singleShot(200, self._finish_close)
                return
            core._log_exc("close cleanup", error)
        self._close_done = True
        self.close()
        QApplication.instance().quit()

    # ------------------------------------------------------------------ diagnostics
    def _start_stall_watch(self):
        """Log how long the window stopped handling events and where (> 0.5 s)."""
        beat = [time.monotonic()]
        ui_thread = threading.get_ident()
        pulse = QTimer(self)
        pulse.setInterval(100)
        pulse.timeout.connect(lambda: beat.__setitem__(0, time.monotonic()))
        pulse.start()

        def watch():
            stack, started, last_report = None, 0.0, 0.0
            while not core.app_closing.is_set():
                time.sleep(0.2)
                now = time.monotonic()
                last_beat = beat[0]
                late = now - last_beat
                if late > 0.5 and stack is None:
                    frame = sys._current_frames().get(ui_thread)
                    stack = "".join(traceback.format_stack(frame, limit=10)) if frame else "?"
                    started = last_beat
                elif late <= 0.5 and stack is not None:
                    if now - last_report > 10 and last_beat - started > 0.5:
                        core.log.info("UI stall %.1f s; UI thread was at:\n%s", last_beat - started, stack)
                        last_report = now
                    stack = None
        threading.Thread(target=watch, daemon=True, name="ui-watch").start()


class Splash(QWidget):
    """Loading card shown while the window is built (mirrors make_splash.py)."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.SplashScreen
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(460, 240)
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x() - 230, screen.center().y() - 120)

    def paintEvent(self, _event):
        from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainterPath
        from PySide6.QtCore import QRectF
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 12, 12)
        gradient = QLinearGradient(0, 0, 0, self.height())
        gradient.setColorAt(0, QColor(16, 32, 29))
        gradient.setColorAt(1, QColor(13, 20, 19))
        p.fillPath(path, gradient)
        p.drawPixmap(QPoint(self.width() // 2 - 28, 46), icons.pixmap("logo", "#2FD4C2", 56))
        title = QFont(THEME.display_family or THEME.family)
        title.setPixelSize(28)
        title.setWeight(QFont.Weight.DemiBold)
        p.setFont(title)
        p.setPen(QColor("#E8EEEC"))
        p.drawText(QRect(0, 112, self.width(), 40), Qt.AlignmentFlag.AlignCenter, core.APP_NAME)
        body = QFont(THEME.family)
        body.setPixelSize(15)
        p.setFont(body)
        p.setPen(QColor("#6F807B"))
        p.drawText(QRect(0, 150, self.width(), 26), Qt.AlignmentFlag.AlignCenter,
                   "PDF · Фото · Видео · Сканер" if core.LANG == "ru" else "PDF · Photo · Video · Scanner")
        small = QFont(THEME.family)
        small.setPixelSize(11)
        p.setFont(small)
        p.setPen(QColor("#5A6B66"))
        p.drawText(QRect(14, self.height() - 26, 300, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   core.APP_CREDIT)
        p.drawText(QRect(self.width() - 114, self.height() - 26, 100, 18),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"v{core.APP_VERSION}")
        p.fillRect(QRect(0, self.height() - 5, self.width(), 5), QColor("#1D2B28"))
        p.fillRect(QRect(0, self.height() - 5, self.width() // 3, 5), QColor("#2FD4C2"))
        p.end()


def create_app(argv=None):
    app = QApplication.instance() or QApplication(argv or sys.argv[:1])
    app.setApplicationName(core.APP_NAME)
    app.setStyle("Fusion")
    settings = core.load_settings()
    core.set_lang(settings.get("lang", "ru"))
    THEME.mica = theme_mod.mica_supported()
    THEME.apply(app, settings.get("theme", "System"))
    return app


def run(cli_paths=None):
    app = create_app()
    splash = Splash()
    splash.show()
    app.processEvents()
    window = MainWindow()
    window.show()
    splash.close()
    window.start_services(cli_paths or [])
    return app.exec()
