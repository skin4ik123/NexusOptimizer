"""Shared helpers for tests that drive the real Qt window.

Linux runs headless (offscreen platform); Windows uses the real desktop."""
import os
import sys
import time

if sys.platform != "win32" and not os.environ.get("QT_QPA_PLATFORM"):
    # headless, with a Full HD screen (the default offscreen screen is 800 x 600);
    # NEXUS_TEST_SCREEN=1024x720 checks a small monitor
    import tempfile as _tempfile
    _w, _h = (os.environ.get("NEXUS_TEST_SCREEN") or "1920x1080").split("x")
    _config = os.path.join(_tempfile.gettempdir(), f"nexus-offscreen-screen-{_w}x{_h}.json")
    with open(_config, "w", encoding="utf-8") as _f:
        _f.write('{"screens":[{"name":"S1","x":0,"y":0,"width":%d,"height":%d,'
                 '"logicalDpi":96,"logicalDpiX":96,"logicalDpiY":96,"dpr":1}]}' % (int(_w), int(_h)))
    os.environ["QT_QPA_PLATFORM"] = "offscreen:configfile=" + _config


def start(nx):
    # a failed check must end the test with its traceback, not wait on the
    # program's error message box that nobody closes on a build machine
    sys.excepthook = sys.__excepthook__
    from nexus_ui import app as qtapp
    app = qtapp.create_app([sys.argv[0]])
    window = qtapp.MainWindow()
    window.show()
    window.start_services([])
    return app, window


def pump(app, condition=lambda: False, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(condition())


def section(app, window, name):
    window.show_section(name, animate=False)
    pump(app, timeout=0.2)
    return window.current


def close(app, window, timeout=30):
    # Synthetic sessions are deliberately discarded by the test harness.
    # Interactive decisions are exercised separately in test_scan_410.
    from unittest.mock import patch
    with patch("nexus_ui.sections.scan._close_choice", return_value="discard"):
        window.close()
    assert pump(app, lambda: window._close_done, timeout), "Normal close did not finish"
