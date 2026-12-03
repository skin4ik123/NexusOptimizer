"""Line icons in the Windows 11 style, drawn for Nexus Optimizer (24 x 24,
1.6 px strokes, round joins). Coloured at runtime; cached per colour/size."""
from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_S = 'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"'

PATHS = {
    "doc": f'<path {_S} d="M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/>'
           f'<path {_S} d="M14 3v5h5M9 13h6M9 16.5h6"/>',
    "img": f'<rect {_S} x="3.5" y="4.5" width="17" height="15" rx="2.5"/>'
           f'<circle {_S} cx="9" cy="9.5" r="1.6"/><path {_S} d="M4 17l4.6-4.4a1.2 1.2 0 0 1 1.7 0L16 18M13.5 15.5l2-2a1.2 1.2 0 0 1 1.7 0l2.8 2.7"/>',
    "vid": f'<rect {_S} x="3" y="6" width="13" height="12" rx="2.5"/><path {_S} d="M16 10.5l4.2-2.6a.6.6 0 0 1 .9.5v7.2a.6.6 0 0 1-.9.5L16 13.5"/>',
    "scan": f'<rect {_S} x="3" y="10" width="18" height="8" rx="2"/><path {_S} d="M5 10l1.5-5.2A1 1 0 0 1 7.5 4h9a1 1 0 0 1 1 .8L19 10M7 14h7M17 14h.01"/>',
    "history": f'<path {_S} d="M4 12a8 8 0 1 0 2.4-5.7M4 4v4h4"/><path {_S} d="M12 8v4.3l3 1.8"/>',
    "gear": f'<circle {_S} cx="12" cy="12" r="3"/><path {_S} d="M12 2.8l1.6 1.9 2.4-.6.7 2.4 2.4.8-.6 2.4L20.4 12l-1.9 1.6.6 2.4-2.4.7-.8 2.4-2.4-.6L12 20.4l-1.6-1.9-2.4.6-.7-2.4-2.4-.8.6-2.4L3.6 12l1.9-1.6-.6-2.4 2.4-.7.8-2.4 2.4.6z"/>',
    "heart": f'<path {_S} d="M12 20s-7.5-4.6-7.5-10A4.2 4.2 0 0 1 12 7.3 4.2 4.2 0 0 1 19.5 10C19.5 15.4 12 20 12 20z"/>',
    "plus": f'<path {_S} d="M12 5v14M5 12h14"/>',
    "minus": f'<path {_S} d="M5 12h14"/>',
    "trash": f'<path {_S} d="M4.5 6.5h15M9.5 6.5V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v1.5M6.5 6.5l.9 12.6A1 1 0 0 0 8.4 20h7.2a1 1 0 0 0 1-.9l.9-12.6M10 10.5v6M14 10.5v6"/>',
    "clear": f'<path {_S} d="M14.5 4.5l5 5-8.8 8.8a2 2 0 0 1-1.4.6H6.6L4.4 16.7a1.5 1.5 0 0 1 0-2.1z"/><path {_S} d="M9.6 9.4l5 5M11 19h9"/>',
    "folder": f'<path {_S} d="M3.5 7.5a2 2 0 0 1 2-2h3.8l2 2h7.2a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    "check": f'<path {_S} d="M5 12.5l4.5 4.5L19 7.5"/>',
    "stop": f'<rect {_S} x="6" y="6" width="12" height="12" rx="2"/>',
    "compare": f'<rect {_S} x="3.5" y="5" width="7" height="14" rx="1.5"/><rect {_S} x="13.5" y="5" width="7" height="14" rx="1.5"/><path {_S} d="M12 3v18"/>',
    "merge": f'<path {_S} d="M12 3.5l8.5 4.3L12 12 3.5 7.8z"/><path {_S} d="M3.5 12L12 16.3 20.5 12M3.5 16.2L12 20.5l8.5-4.3"/>',
    "sort": f'<path {_S} d="M7 4v16M4 7l3-3 3 3M17 20V4M14 17l3 3 3-3"/>',
    "rot_l": f'<path {_S} d="M4.5 9A8 8 0 1 1 6 16.5"/><path {_S} d="M4 4.5V9h4.5"/>',
    "rot_r": f'<path {_S} d="M19.5 9A8 8 0 1 0 18 16.5"/><path {_S} d="M20 4.5V9h-4.5"/>',
    "rot_180": f'<path {_S} d="M5 9a7.5 7.5 0 0 1 13.4-2.2M19 15a7.5 7.5 0 0 1-13.4 2.2"/><path {_S} d="M19 3.5v4h-4M5 20.5v-4h4"/>',
    "select_all": f'<rect {_S} x="3.5" y="3.5" width="17" height="17" rx="2.5" stroke-dasharray="3 2.4"/><path {_S} d="M8 12.2l2.8 2.8L16.5 9.3"/>',
    "restore": f'<path {_S} d="M9 14L4.5 9.5 9 5"/><path {_S} d="M4.5 9.5h9.5a5.5 5.5 0 0 1 0 11H9"/>',
    "save": f'<path {_S} d="M12 4v11M7.5 10.5L12 15l4.5-4.5M4.5 15v3a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-3"/>',
    "save_pdf": f'<path {_S} d="M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path {_S} d="M12 10v7M9.5 14.5L12 17l2.5-2.5"/>',
    "save_img": f'<rect {_S} x="3.5" y="4.5" width="12" height="11" rx="2"/><path {_S} d="M4 13l3-3 4 4M18.5 11v9M16 17.5l2.5 2.5 2.5-2.5"/>',
    "refresh": f'<path {_S} d="M19.5 12A7.5 7.5 0 1 1 17.3 6.7M19.5 4v4h-4"/>',
    "info": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M12 11v5.5M12 7.8h.01"/>',
    "warn": f'<path {_S} d="M12 4l9 15.5H3z"/><path {_S} d="M12 10v4.5M12 17.3h.01"/>',
    "error": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M9 9l6 6M15 9l-6 6"/>',
    "success": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M8.2 12.3l2.6 2.6 5-5.3"/>',
    "close": f'<path {_S} d="M6 6l12 12M18 6L6 18"/>',
    "chevron": f'<path {_S} d="M6 9l6 6 6-6"/>',
    "chevron_right": f'<path {_S} d="M9 6l6 6-6 6"/>',
    "chevron_up": f'<path {_S} d="M6 15l6-6 6 6"/>',
    "drop": f'<path {_S} d="M12 3.5v10M8 9.5l4 4 4-4"/><path {_S} d="M4 13.5l1.6 5a1.5 1.5 0 0 0 1.4 1h10a1.5 1.5 0 0 0 1.4-1l1.6-5"/>',
    "code": f'<path {_S} d="M8.5 7L3.5 12l5 5M15.5 7l5 5-5 5M13.5 4.5l-3 15"/>',
    "pulse": f'<path {_S} d="M3 12h4l2.2-5.5 4 11 2.3-5.5H21"/>',
    "keyboard": f'<rect {_S} x="3" y="6.5" width="18" height="11" rx="2"/>'
                f'<path {_S} d="M7 10h.01M10 10h.01M13 10h.01M16 10h.01M7.5 14h9"/>',
    "globe": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M3.5 12h17M12 3.5c2.4 2.4 3.5 5.2 3.5 8.5s-1.1 6.1-3.5 8.5M12 3.5C9.6 5.9 8.5 8.7 8.5 12s1.1 6.1 3.5 8.5"/>',
    "theme": f'<circle {_S} cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor"/>',
    "sound": f'<path {_S} d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z"/><path {_S} d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11"/>',
    "menu": f'<rect {_S} x="4" y="4" width="16" height="16" rx="2.5"/><path {_S} d="M8 9h8M8 12h8M8 15h5"/>',
    "external": f'<path {_S} d="M13.5 4.5h6v6M19.5 4.5l-8 8M18 14v4.5a1 1 0 0 1-1 1H5.5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1H10"/>',
    "play": f'<path {_S} d="M8 5.5v13a.8.8 0 0 0 1.2.7l10.2-6.5a.8.8 0 0 0 0-1.4L9.2 4.8a.8.8 0 0 0-1.2.7z"/>',
    "pages": f'<rect {_S} x="7" y="3.5" width="13" height="15" rx="1.8"/><path {_S} d="M4 7v11.5a2 2 0 0 0 2 2h10"/>',
    "page_off": f'<rect {_S} x="5" y="3.5" width="14" height="17" rx="1.8"/><path {_S} d="M9 9.5l6 6M15 9.5l-6 6"/>',
    "logo": '<rect x="1.5" y="1.5" width="21" height="21" rx="5.5" fill="currentColor"/>'
            '<path d="M8 16.5v-9l8 9v-9" fill="none" stroke="#FFFFFF" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
}

_cache: dict = {}
_qss_dir: Path | None = None
_qss_paths: dict = {}


def svg(name: str, color: str) -> bytes:
    body = PATHS[name].replace("currentColor", color)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>').encode("utf-8")


def pixmap(name: str, color, size: int = 20, ratio: float = 2.0) -> QPixmap:
    color = color.name(QColor.NameFormat.HexArgb) if isinstance(color, QColor) else str(color)
    key = (name, color, size, ratio)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    renderer = QSvgRenderer(QByteArray(svg(name, color)))
    side = max(1, int(round(size * ratio)))
    image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, side, side))
    painter.end()
    pix = QPixmap.fromImage(image)
    pix.setDevicePixelRatio(ratio)
    _cache[key] = pix
    return pix


def icon(name: str, color, size: int = 20, disabled_color=None) -> QIcon:
    result = QIcon(pixmap(name, color, size))
    if disabled_color is not None:
        result.addPixmap(pixmap(name, disabled_color, size), QIcon.Mode.Disabled)
    return result


def themed(name: str, role: str = "text", size: int = 20) -> QIcon:
    from nexus_ui.theme import THEME
    p = THEME.palette
    return icon(name, getattr(p, role), size, p.disabled)


def prepare_qss_images(palette) -> None:
    """Style sheets need files: the check mark and the combo box chevron."""
    global _qss_dir
    if _qss_dir is None:
        _qss_dir = Path(tempfile.mkdtemp(prefix="nexus-ui-"))
        atexit.register(shutil.rmtree, _qss_dir, True)
    for name, color in (("check", palette.on_accent), ("chevron", palette.text2)):
        path = _qss_dir / f"{name}-{color.strip('#').replace(' ', '').replace(',', '-').replace('(', '').replace(')', '')}.svg"
        if not path.exists():
            path.write_bytes(svg(name, color))
        _qss_paths[name] = path.as_posix()


def qss_image_paths() -> dict:
    return dict(_qss_paths)
