"""Windows 11 (Fluent) look for Nexus Optimizer: palettes, fonts, the style
sheet and window effects (Mica backdrop, dark title bar).

Colours follow the Windows 11 design language with the program's teal accent.
Mica is used on Windows 11 22H2+ only when DWM accepts it; everywhere else
(and with NEXUS_NO_MICA=1) the window paints a solid background.
"""
from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QPalette


@dataclass(frozen=True)
class Palette:
    dark: bool
    window: str
    layer: str          # cards
    layer_alt: str      # lists and inner panels
    layer_mica: str     # cards over the Mica backdrop
    hover: str
    pressed: str
    stroke: str
    divider: str
    text: str
    text2: str
    text3: str
    disabled: str
    accent: str
    accent_hover: str
    accent_pressed: str
    on_accent: str
    accent_soft: str
    ok: str
    ok_soft: str
    warn: str
    warn_soft: str
    err: str
    err_soft: str
    info: str
    info_soft: str
    control: str
    control_hover: str
    control_pressed: str
    control_border: str
    control_bottom: str
    scroll: str
    shadow: str


LIGHT = Palette(
    dark=False, window="#F3F3F3", layer="#FFFFFF", layer_alt="#F9F9F9",
    layer_mica="rgba(255, 255, 255, 178)", hover="rgba(0, 0, 0, 10)", pressed="rgba(0, 0, 0, 18)",
    stroke="#E5E5E5", divider="rgba(0, 0, 0, 20)",
    text="#1B1B1B", text2="#5C5C5C", text3="#8A8A8A", disabled="#A6A6A6",
    accent="#0E9384", accent_hover="#0C8275", accent_pressed="#0A6E64", on_accent="#FFFFFF",
    accent_soft="rgba(14, 147, 132, 30)",
    ok="#0F7B0F", ok_soft="#DFF6DD", warn="#9D5D00", warn_soft="#FFF4CE",
    err="#C42B1C", err_soft="#FDE7E9", info="#005FB8", info_soft="#E6F2FB",
    control="#FFFFFF", control_hover="#F9F9F9", control_pressed="#F5F5F5",
    control_border="#E0E0E0", control_bottom="#C8C8C8", scroll="rgba(0, 0, 0, 90)",
    shadow="rgba(0, 0, 0, 40)",
)

DARK = Palette(
    dark=True, window="#202020", layer="#2B2B2B", layer_alt="#272727",
    layer_mica="rgba(255, 255, 255, 13)", hover="rgba(255, 255, 255, 15)", pressed="rgba(255, 255, 255, 10)",
    stroke="#363636", divider="rgba(255, 255, 255, 21)",
    text="#FFFFFF", text2="#CFCFCF", text3="#9D9D9D", disabled="#6E6E6E",
    accent="#2FD4C2", accent_hover="#54DCCD", accent_pressed="#29B8A9", on_accent="#062622",
    accent_soft="rgba(47, 212, 194, 34)",
    ok="#6CCB5F", ok_soft="#393D1B", warn="#FCE100", warn_soft="#433519",
    err="#FF99A4", err_soft="#442726", info="#60CDFF", info_soft="#1F3A4D",
    control="#2D2D2D", control_hover="#323232", control_pressed="#272727",
    control_border="#383838", control_bottom="#454545", scroll="rgba(255, 255, 255, 110)",
    shadow="rgba(0, 0, 0, 90)",
)

FONT_FAMILIES = ("Segoe UI Variable Text", "Segoe UI", "Selawik", "Noto Sans", "DejaVu Sans")
DISPLAY_FAMILIES = ("Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Selawik",
                    "Noto Sans", "DejaVu Sans")


def _first_family(candidates) -> str:
    available = set(QFontDatabase.families())
    return next((name for name in candidates if name in available), QFont().defaultFamily())


class Theme(QObject):
    """Current palette; `changed` fires after a switch (icons repaint on it)."""

    changed = Signal()

    def __init__(self):
        super().__init__()
        self.mode = "System"        # "Light" / "Dark" / "System"
        self.palette = LIGHT
        self.mica = False
        self.family = ""
        self.display_family = ""

    def system_is_dark(self) -> bool:
        try:
            return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except Exception:
            return False

    def resolve(self, mode: str | None = None) -> Palette:
        mode = mode or self.mode
        dark = self.system_is_dark() if mode == "System" else mode == "Dark"
        return DARK if dark else LIGHT

    def apply(self, app, mode: str | None = None):
        if mode:
            self.mode = mode
        self.palette = self.resolve()
        if not self.family:
            self.family = _first_family(FONT_FAMILIES)
            self.display_family = _first_family(DISPLAY_FAMILIES)
        font = QFont(self.family)
        font.setPixelSize(14)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        app.setFont(font)
        app.setPalette(qt_palette(self.palette))
        from nexus_ui import icons
        icons.prepare_qss_images(self.palette)
        app.setStyleSheet(style_sheet(self.palette, self.family, self.display_family, self.mica))
        self.changed.emit()

    def color(self, name: str) -> QColor:
        return parse_color(getattr(self.palette, name))


THEME = Theme()


def parse_color(value: str) -> QColor:
    value = value.strip()
    if value.startswith("rgba"):
        r, g, b, a = (int(float(part)) for part in value[value.index("(") + 1:-1].split(","))
        return QColor(r, g, b, a)
    return QColor(value)


def qt_palette(p: Palette) -> QPalette:
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: p.window, QPalette.ColorRole.Base: p.layer,
        QPalette.ColorRole.AlternateBase: p.layer_alt, QPalette.ColorRole.Text: p.text,
        QPalette.ColorRole.WindowText: p.text, QPalette.ColorRole.Button: p.control,
        QPalette.ColorRole.ButtonText: p.text, QPalette.ColorRole.Highlight: p.accent,
        QPalette.ColorRole.HighlightedText: p.on_accent, QPalette.ColorRole.ToolTipBase: p.layer,
        QPalette.ColorRole.ToolTipText: p.text, QPalette.ColorRole.PlaceholderText: p.text3,
        QPalette.ColorRole.Link: p.accent, QPalette.ColorRole.Mid: p.stroke,
    }
    for role, value in roles.items():
        pal.setColor(role, parse_color(value))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, parse_color(p.disabled))
    return pal


def style_sheet(p: Palette, family: str, display: str, mica: bool) -> str:
    from nexus_ui import icons
    img = icons.qss_image_paths()
    card = p.layer_mica if mica else p.layer
    return f"""
* {{ font-family: "{family}"; outline: none; }}
QWidget {{ color: {p.text}; }}
QMainWindow, QWidget#Root {{ background: transparent; }}
QWidget#Page, QWidget#PageContent, QScrollArea#PageScroll, QScrollArea#PageScroll > QWidget > QWidget {{ background: transparent; }}
QLabel {{ background: transparent; }}
QLabel[role="title"] {{ font-family: "{display}"; font-size: 28px; font-weight: 600; }}
QLabel[role="subtitle"] {{ font-family: "{display}"; font-size: 20px; font-weight: 600; }}
QLabel[role="strong"] {{ font-weight: 600; }}
QLabel[role="caption"] {{ font-size: 12px; color: {p.text2}; }}
QLabel[role="secondary"] {{ color: {p.text2}; }}
QLabel[role="tertiary"] {{ color: {p.text3}; font-size: 12px; }}
QLabel[role="appname"] {{ font-family: "{display}"; font-size: 15px; font-weight: 600; }}
QLabel[tone="ok"] {{ color: {p.ok}; }}
QLabel[tone="warn"] {{ color: {p.warn}; }}
QLabel[tone="err"] {{ color: {p.err}; }}
QLabel[tone="accent"] {{ color: {p.accent}; }}
QLabel#Badge {{ background: {p.accent_soft}; color: {p.accent}; border-radius: 10px; padding: 2px 10px;
               font-size: 12px; font-weight: 600; }}
QFrame#Card {{ background: {card}; border: 1px solid {p.stroke}; border-radius: 8px; }}
QFrame#Inset {{ background: {p.layer_alt}; border: 1px solid {p.stroke}; border-radius: 6px; }}
QFrame#Divider {{ background: {p.divider}; max-height: 1px; min-height: 1px; border: none; }}
QFrame#NavPane {{ background: transparent; border: none; }}

QPushButton, QToolButton {{
    background: {p.control}; border: 1px solid {p.control_border}; border-bottom-color: {p.control_bottom};
    border-radius: 4px; padding: 5px 12px; min-height: 22px; color: {p.text};
}}
QPushButton:hover, QToolButton:hover {{ background: {p.control_hover}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {p.control_pressed}; color: {p.text2}; border-bottom-color: {p.control_border}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {p.disabled}; background: {p.control}; }}
QPushButton[accent="true"] {{ background: {p.accent}; color: {p.on_accent}; border: 1px solid {p.accent_pressed};
                             border-bottom-color: {p.accent_pressed}; font-weight: 600; }}
QPushButton[accent="true"]:hover {{ background: {p.accent_hover}; }}
QPushButton[accent="true"]:pressed {{ background: {p.accent_pressed}; color: {p.on_accent}; }}
QPushButton[accent="true"]:disabled {{ background: {p.stroke}; color: {p.disabled}; border-color: {p.stroke}; }}
QPushButton[danger="true"] {{ color: {p.err}; }}
QPushButton[subtle="true"], QToolButton[subtle="true"] {{ background: transparent; border: 1px solid transparent; }}
QPushButton[subtle="true"]:hover, QToolButton[subtle="true"]:hover {{ background: {p.hover}; }}
QPushButton[subtle="true"]:pressed, QToolButton[subtle="true"]:pressed {{ background: {p.pressed}; }}
QPushButton[big="true"] {{ min-height: 30px; padding: 6px 22px; font-size: 14px; }}
QToolButton {{ padding: 4px 8px; }}
QToolButton::menu-indicator {{ image: none; }}

QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit {{
    background: {p.control}; border: 1px solid {p.control_border}; border-bottom: 1px solid {p.control_bottom};
    border-radius: 4px; padding: 5px 8px; selection-background-color: {p.accent}; selection-color: {p.on_accent};
}}
QLineEdit, QSpinBox {{ min-height: 20px; }}  /* a short window shrinks the file list, never the fields */
QLineEdit:hover, QSpinBox:hover {{ background: {p.control_hover}; }}
QLineEdit:focus, QSpinBox:focus {{ border-bottom: 2px solid {p.accent}; padding-bottom: 4px; background: {p.layer}; }}
QLineEdit:disabled {{ color: {p.disabled}; }}
QPlainTextEdit#Log {{ background: {p.layer_alt}; font-family: "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace;
                     font-size: 12px; color: {p.text2}; border-radius: 6px; }}

QComboBox {{
    background: {p.control}; border: 1px solid {p.control_border}; border-bottom-color: {p.control_bottom};
    border-radius: 4px; padding: 5px 30px 5px 10px; min-height: 22px;
}}
QComboBox:hover {{ background: {p.control_hover}; }}
QComboBox:on {{ background: {p.control_pressed}; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url("{img['chevron']}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {p.layer}; border: 1px solid {p.stroke}; border-radius: 8px; padding: 4px;
    selection-background-color: {p.hover}; selection-color: {p.text}; outline: none;
}}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 0 10px; border-radius: 4px; }}
QComboBox QAbstractItemView::item:selected {{ background: {p.hover}; }}

QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 4px; border: 1px solid {p.text3}; background: {p.control}; }}
QCheckBox::indicator:hover {{ background: {p.control_hover}; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url("{img['check']}"); }}
QCheckBox::indicator:checked:hover {{ background: {p.accent_hover}; }}
QCheckBox:disabled {{ color: {p.disabled}; }}
QRadioButton {{ spacing: 8px; }}

QSlider::groove:horizontal {{ height: 4px; background: {p.control_bottom}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {p.accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {p.control}; border: 4px solid {p.accent}; width: 12px; height: 12px;
                             margin: -8px 0; border-radius: 10px; }}
QSlider::handle:horizontal:hover {{ border-width: 3px; width: 14px; height: 14px; margin: -8px 0; }}

QProgressBar {{ background: {p.control_bottom}; border: none; border-radius: 2px; max-height: 4px; min-height: 4px; text-align: center; }}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 2px; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.scroll}; border-radius: 3px; min-height: 32px; margin: 0 2px; }}
QScrollBar::handle:vertical:hover {{ margin: 0 1px; border-radius: 4px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.scroll}; border-radius: 3px; min-width: 32px; margin: 2px 0; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QListView, QListWidget, QTreeView {{ background: transparent; border: none; }}
QListView#FileList, QListView#PageGrid, QListWidget#History {{ background: {p.layer_alt}; border: 1px solid {p.stroke}; border-radius: 6px; }}

QToolTip {{ background: {p.layer}; color: {p.text}; border: 1px solid {p.stroke}; border-radius: 4px; padding: 6px 8px; }}
QMenu {{ background: {p.layer}; border: 1px solid {p.stroke}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: 4px; }}
QMenu::item:selected {{ background: {p.hover}; }}
QMenu::separator {{ height: 1px; background: {p.divider}; margin: 4px 6px; }}
QDialog {{ background: {p.window}; }}
QMessageBox {{ background: {p.window}; }}
"""


# ---------------------------------------------------------------------------------- Windows
class _Margins(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int), ("right", ctypes.c_int),
                ("top", ctypes.c_int), ("bottom", ctypes.c_int)]


def windows_build() -> int:
    try:
        return sys.getwindowsversion().build if sys.platform == "win32" else 0
    except Exception:
        return 0


def mica_supported() -> bool:
    return windows_build() >= 22621 and os.environ.get("NEXUS_NO_MICA") != "1"


def set_dark_title_bar(widget, dark: bool):
    if sys.platform != "win32":
        return
    try:
        value = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(widget.winId()), 20, ctypes.byref(value),
                                                   ctypes.sizeof(value))
    except Exception:
        pass


def enable_mica(widget) -> bool:
    """Mica behind the whole window; False leaves the solid background."""
    if not mica_supported():
        return False
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        backdrop = ctypes.c_int(2)  # DWMSBT_MAINWINDOW
        if dwm.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop)) != 0:
            return False
        margins = _Margins(-1, -1, -1, -1)
        return dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins)) == 0
    except Exception:
        return False


def with_mica(palette: Palette, mica: bool) -> Palette:
    return replace(palette, layer=palette.layer_mica) if mica else palette
