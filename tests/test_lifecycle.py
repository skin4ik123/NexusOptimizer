"""Exercise the real Qt window, asynchronous previews and normal-close cleanup."""
import argparse
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def scenario(name, root):
    # Every scenario runs in a new process, as a real reopening does.
    os.environ.update(APPDATA=str(root / "roaming"), LOCALAPPDATA=str(root / "local"), NEXUS_MULTI="1")
    (root / "temp").mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(root / "temp")
    sys.argv = [sys.argv[0]]
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import qt_harness as qh
    import NexusPDFOptimizer as nx
    from PIL import Image, ImageDraw, ImageGrab
    from PySide6.QtGui import QGuiApplication
    from nexus_support import AtomicOutput
    import nexus_media

    def close(app, window):
        qh.close(app, window)
        assert not nx.ScanSessionStore.DIR.exists(), "Scan session remained"
        assert not nx.TEMP_DIR.exists(), "Temporary output remained"

    def screenshot(app, widget, label):
        folder = os.environ.get("NEXUS_VERIFY_SCREENSHOTS")
        if not folder:
            return
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        widget.raise_()
        widget.activateWindow()
        qh.pump(app, timeout=0.6)
        if os.name == "nt":
            frame = widget.frameGeometry()
            ratio = widget.devicePixelRatioF()
            ImageGrab.grab(bbox=(int(frame.left() * ratio), int(frame.top() * ratio),
                                 int(frame.right() * ratio), int(frame.bottom() * ratio))).save(target / (label + ".png"))
        else:
            widget.grab().save(str(target / (label + ".png")))

    def visible_controls(app, window, control=None):
        assert qh.pump(app, lambda: window.isVisible() and window.width() >= 400)
        screen = window.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        frame = window.frameGeometry()
        assert area.contains(frame.topLeft()), (frame, area)
        assert frame.right() <= area.right() + 1, "Window extends beyond monitor"
        assert frame.bottom() <= area.bottom() + 1, "Window is covered by the taskbar"
        if control is not None:
            assert control.isVisible(), "Action control is hidden"
            bottom = control.mapTo(window, control.rect().bottomLeft()).y()
            assert bottom <= window.height(), "Action control is clipped"

    nx.ScanSessionStore.prepare()
    if name == "reopen":
        assert nx.ScanSessionStore.load() == []
        kept = [x.get("mode") for x in nx.load_json(nx.HISTORY_FILE, [])]
        assert "Image" in kept, f"the previous session's history of operations is kept: {kept}"
        # closed on a monitor left of the main one: Tk-style "+-1800" must not stop the start
        settings = nx.load_settings()
        settings["window_geo"] = {"main": "1180x780+-1800+-40"}
        nx.save_settings(settings)
        app, window = qh.start(nx)
        visible_controls(app, window)
        assert qh.section(app, window, "pdf").files == []
        assert qh.section(app, window, "img").files == []
        assert qh.section(app, window, "scan").pages == []
        close(app, window)
        return

    image = Image.effect_noise((800, 1100), 45).convert("RGB")
    ImageDraw.Draw(image).rectangle((30, 50, 400, 230), fill=(20, 100, 190))
    source = root / "imported.jpg"
    image.save(source, quality=96)
    source_bytes = source.read_bytes()
    scan = nx.ScanSessionStore.DIR / "page_fixture.png"
    image.save(scan, compress_level=2)
    nx.ScanSessionStore.record_result({"path": str(scan), "raw": str(scan)})
    nx.ScanSessionStore.save([str(scan)])
    if name == "seed":
        image.save(root / "exported.png")
        nx.ScanSessionStore.save([str(scan)], exported=True)
        settings = nx.load_settings()
        settings.update(last_section="scan", sound=False)
        nx.save_settings(settings)
        nx.add_history({"mode": "Scan", "count": 1, "saved_mb": 1, "folder": str(root)})
        print("Seeded interrupted scan session and external export", flush=True)
        return
    if name == "normal-close":
        settings = nx.load_settings()
        settings["window_geo"] = {"main": "1400x1000+900+600"}
        nx.save_settings(settings)
    app, window = qh.start(nx)
    section = qh.section(app, window, "img")
    section.add_paths([str(source)])

    if name == "busy-close":
        output = root / "existing.jpg"
        output.write_bytes(b"existing result must survive cancellation")
        entered = threading.Event()
        original = nexus_media._image_ok
        results = []

        def delayed_validation(path, size):
            entered.set()
            assert nx.stop_flag.wait(10), "Close never cancelled the worker"
            assert nx.TEMP_DIR.exists(), "Cleanup ran before the active writer finished"
            return original(path, size)
        nexus_media._image_ok = delayed_validation
        section._start_task(lambda: results.append(nx.process_image(str(source), str(output), 65, 0, "JPEG", False)))
        assert qh.pump(app, entered.is_set), "Real image processing did not reach validation"
        close(app, window)
        assert results and results[0][2] == "stopped", results
        assert output.read_bytes() == b"existing result must survive cancellation"
        assert source.read_bytes() == source_bytes
        assert not list(root.glob(".nexus-*"))
        return

    pdf = root / "exported.pdf"
    assert nx.images_to_pdf([str(source), str(source)], str(pdf))[0]
    pdf_bytes = pdf.read_bytes()
    if name == "comparison":
        from nexus_ui.dialogs import ComparisonDialog
        section = qh.section(app, window, "pdf")
        dialog = ComparisonDialog(section, "pdf", {"input": str(pdf), "preset": "custom", "dpi": 130, "quality": 55,
                                                   "gray": False, "target_bytes": len(pdf_bytes) // 2})
        dialog.show()
        assert qh.pump(app, lambda: dialog.images is not None, 60), dialog.status.text()
        assert len(dialog.images) == 2
        assert [dialog.page_combo.itemText(i) for i in range(dialog.page_combo.count())] == ["1", "2"]
        dialog.images = None
        dialog._load(1)
        assert qh.pump(app, lambda: dialog.images is not None, 60), dialog.status.text()
        assert dialog.page_combo.currentText() == "2"
        visible_controls(app, dialog, dialog.page_combo)
        screenshot(app, dialog, "comparison")
        dialog.close()
        section = qh.section(app, window, "scan")
        assert qh.pump(app, lambda: str(scan) in section.grid.model().thumbs)
        section.select_pages([str(scan)])
        scan_bytes = scan.read_bytes()
        for angle in (90, 180, 270, 0):
            section.grid.model().thumbs.pop(str(scan), None)
            section.rotate_selected(90)
            assert qh.pump(app, lambda: not section._edit_busy and str(scan) in section.grid.model().thumbs)
            assert nx.ScanSessionStore.rotation(str(scan)) == angle
            assert section.selected_pages() == [str(scan)], "Selection kept across rotation"
        assert scan.read_bytes() == scan_bytes
        section.remove_pages()
        assert nx.ScanSessionStore.recovery()[0]["path"] == str(scan)
        section.show_recovery()
        assert qh.pump(app, lambda: section._recovery_window is not None and section._recovery_window.rows)
        screenshot(app, section._recovery_window, "recovery")
        section._recovery_window.close()
        restored = nx.ScanSessionStore.restore([str(scan)])
        assert restored == [str(scan)] and not nx.ScanSessionStore.recovery()
        close(app, window)
        assert source.read_bytes() == source_bytes and pdf.read_bytes() == pdf_bytes
        return

    section.effort_combo.setCurrentText(nx.t("effort_fast"))
    section.target_edit.setText("0,5")
    pdf_section = qh.section(app, window, "pdf")
    pdf_section.add_paths([str(pdf)])
    pdf_section.target_edit.setText("5")
    visible_controls(app, window, pdf_section.btn_start)
    screenshot(app, window, "pdf")
    assert qh.section(app, window, "img") is section and section.files == [str(source)]
    visible_controls(app, window, section.btn_start)
    screenshot(app, window, "photos")
    video = qh.section(app, window, "vid")
    video.metadata_toggle.setChecked(False)
    visible_controls(app, window, video.btn_start)
    screenshot(app, window, "video")
    scanner = qh.section(app, window, "scan")
    assert scanner.pages == [str(scan)]
    visible_controls(app, window, scanner.scan_btn)
    screenshot(app, window, "scanner")
    nx.add_history({"mode": "Image", "count": 1, "saved_mb": 1, "folder": str(root)})
    qh.section(app, window, "hist")
    screenshot(app, window, "history")
    qh.section(app, window, "settings")
    screenshot(app, window, "settings")
    nx.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    scratch = nx.TEMP_DIR / "scratch.png"
    image.save(scratch)
    scratch.chmod(0o400)
    candidate = AtomicOutput(root / "unfinished.pdf", nx.TEMP_DIR)
    candidate.__enter__()
    Path(candidate.path).write_bytes(b"incomplete")
    close(app, window)
    assert [x.get("mode") for x in nx.load_json(nx.HISTORY_FILE, [])] == ["Image"], "history kept after close"
    assert not Path(candidate.path).exists(), "A candidate on the destination volume remained"
    assert not (root / "unfinished.pdf").exists()
    assert source.read_bytes() == source_bytes and pdf.read_bytes() == pdf_bytes
    settings = nx.load_settings()
    assert settings["img_effort"] == "fast" and settings["pdf_target_mb"] == "5", settings
    assert settings["vid_strip_metadata"] is False
    assert "main" in settings.get("window_geo", {}), "Window position is remembered"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario")
    parser.add_argument("--root")
    args = parser.parse_args()
    if args.scenario:
        import faulthandler
        faulthandler.dump_traceback_later(135, exit=True)   # a hang reports where it is
        scenario(args.scenario, Path(args.root))
    else:
        with tempfile.TemporaryDirectory(prefix="nexus-lifecycle-") as directory:
            root = Path(directory)
            for name in ("normal-close", "reopen", "busy-close", "comparison"):
                case = root / ("normal-close" if name == "reopen" else name)
                case.mkdir(exist_ok=True)
                subprocess.run([sys.executable, __file__, "--scenario", name, "--root", str(case)],
                               check=True, timeout=150)
                print("PASS test_gui_" + name.replace("-", "_"), flush=True)
        print("ALL OK", flush=True)
