"""Standalone offscreen checks for scanner import, recovery and safe close."""
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch


def scenario(root):
    os.environ.update(APPDATA=str(root / "app"), LOCALAPPDATA=str(root / "local"), NEXUS_MULTI="1")
    tempfile.tempdir = str(root)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import qt_harness as qh
    import NexusPDFOptimizer as nx
    from nexus_ui import app as qtapp
    from nexus_ui.sections import scan
    from PIL import Image
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    sys.excepthook = sys.__excepthook__
    store = nx.ScanSessionStore
    store.prepare()
    source = root / "import.png"
    Image.new("RGB", (64, 86), "navy").save(source)
    original = source.read_bytes()
    front = store.DIR / "page_front.png"
    front.write_bytes(original)
    back = store.DIR / "page_next.png"
    back.write_bytes(original)
    store.save([str(front), str(source)])
    store.record_result({"path": str(back), "raw": str(back)})
    with patch.object(store, "_write", wraps=store._write) as write:
        store.recover_many([str(front), str(back), str(front)])
        assert write.call_count == 1
    assert store.load() == [str(source)]
    assert [r["path"] for r in store.recovery()] == [str(front), str(back)]
    store.restore([str(front), str(back)])
    assert store.unsaved_count() == 3
    # Crash after restoration but before the pending pages are acknowledged.
    (store.DIR / "owner.json").write_text('{"pid":0}', encoding="utf-8")
    store.prepare()
    pages = store.load()
    assert [Path(p).name for p in pages] == [source.name, front.name, back.name]
    store.save(pages, exported=True)
    assert not store.unsaved_count()
    store.rotate(pages[1], 90)
    assert store.unsaved_count() == 3
    store.rotate(pages[1], 270)
    assert not store.unsaved_count()
    store.save(list(reversed(pages)))
    assert store.unsaved_count() == 3
    print("OK recovery, pending pages, restart, order and rotation")

    nx.save_settings({"sound": False, "scan_open_folder": False, "last_section": "pdf"})
    app = qtapp.create_app()
    window = qtapp.MainWindow()
    window.show()
    with patch.object(scan.ScanSection, "refresh_scanners"):
        with patch.object(scan, "_close_choice", return_value="back") as decision:
            assert not window.close() and not window._closing
            assert decision.call_args.args[1] == 3
        sec = qh.section(app, window, "scan")
    sec.compress_toggle.setChecked(False)
    sec.folder_edit.setText(str(root / "out"))
    sec.open_after_toggle.setChecked(False)

    def settled():
        # The first export also loads the PDF runtime on a cold Windows VM.
        # This is a completion check, not a wall-clock benchmark.
        assert qh.pump(app, lambda: not sec.is_running, 45), sec.status_label.text()

    def dismiss():
        box = QApplication.activeModalWidget()
        assert box.defaultButton() is box.escapeButton()
        box.defaultButton().click()

    QTimer.singleShot(30, dismiss)
    assert not window.close() and not window._closing
    with patch.object(scan, "_close_choice", return_value="discard"):
        assert scan.confirm_scan_close(window)
        sec._job = object()
        sec.is_running = True
        assert not window.close() and not window._closing
        assert not nx.app_closing.is_set() and len(store.load()) == 3
        sec._job = None
        sec.is_running = False
    assert qh.pump(app, lambda: len(sec.grid.model().thumbs) == 3)
    with patch.object(store, "_write", side_effect=OSError("test: disk full")):
        sec.clear_pages()
    assert sec.pages == store.load() and len(sec.pages) == 3
    with patch.object(store, "_write", wraps=store._write) as write:
        sec.clear_pages()
        assert write.call_count == 1
    assert not sec.pages and not store.load() and len(store.recovery()) == 3
    assert scan.confirm_scan_close(window)
    raw = store.DIR / "raw_interrupted.png"
    raw.write_bytes(original)
    store.sweep([])
    with patch.object(scan, "_close_choice", return_value="export") as decision, patch.object(sec, "show_recovery") as review:
        assert not window.close() and not window._closing
        assert decision.call_args.args[1] == 0 and review.call_count == 1
    sec.ui_section_message(("scan_recovered", store.restore([str(raw)])))
    assert sec.pages == [str(raw)] and store.unsaved_count() == 1
    assert qh.pump(app, lambda: str(raw) in sec.grid.model().thumbs)
    sec.clear_pages()
    print("OK close choices, active scan, rollback on disk error, one clear transaction")

    # Disk pressure during both worker recording and UI acknowledgement must
    # never let a language switch reconstruct the scanner from an empty index.
    received = store.DIR / "raw_received.png"
    prepared = store.DIR / "page_processed.png"
    received.write_bytes(original)
    prepared.write_bytes(original)
    event = ("page", {"path": str(received)}, {}, True, 150, False, True)
    settings = qh.section(app, window, "settings")
    language = nx.LANG
    target = "en" if language == "ru" else "ru"
    with (patch.object(nx, "finalize_scan_page", return_value={"path": str(prepared), "raw": str(received)}),
          patch.object(store, "record_result", side_effect=OSError("test: full during record")),
          patch.object(store, "save", side_effect=OSError("test: full during acknowledgement"))):
        sec._pages_q.put(event)
        assert qh.pump(app, lambda: sec.pages == [str(prepared)])
        settings._on_lang(target)
        assert nx.LANG == language and not window.rebuild()
        assert window._sections["scan"] is sec and not store.load()
    settings._on_lang(target)
    with patch.object(scan.ScanSection, "refresh_scanners"):
        sec = qh.section(app, window, "scan")
    assert nx.LANG == target and sec.pages == store.load() == [str(prepared)]
    assert store.original(str(prepared)) == str(received)
    sec.compress_toggle.setChecked(False)
    sec.open_after_toggle.setChecked(False)
    sec.folder_edit.setText(str(root / "review"))
    failed = store.DIR / "raw_failed.png"
    failed.write_bytes(original)
    with (patch.object(nx, "finalize_scan_page", return_value={"recovery_path": str(failed), "error": "fixture"}),
          patch.object(store, "record_result", side_effect=OSError("test: recovery failed"))):
        sec._pages_q.put(event)
        assert qh.pump(app, lambda: sec._transient_recovery)
    assert not window.rebuild() and window._sections["scan"] is sec
    with patch.object(scan, "_close_choice", return_value="export"), patch.object(sec, "show_recovery") as review:
        assert not window.close()
        settled()
        assert review.called and not window._closing and failed.exists()
    sec.ui_section_message(("scan_recovered", store.restore([str(failed)])))
    assert not sec._transient_recovery and window.can_rebuild()
    sec.clear_pages()
    blank = store.DIR / "raw_blank.png"
    blank.write_bytes(original)
    store.record_result({"blank": True, "recovery_path": str(blank)})
    with patch.object(scan, "_close_choice", return_value="back") as decision:
        assert not window.close() and decision.called and blank.exists()
    sec.ui_section_message(("scan_recovered", store.restore([str(blank)])))
    assert qh.pump(app, lambda: str(blank) in sec.grid.model().thumbs)
    sec.clear_pages()
    sec.folder_edit.setText(str(root / "out"))
    print("OK language switch after disk errors, temporary recovery and suspected blank scans")

    # Invalidate queued and in-flight thumbnails when the files are removed.
    entered, release = threading.Event(), threading.Event()
    decoded = []
    open_image = store.open_image

    def slow_image(path, size):
        decoded.append(path)
        entered.set()
        assert release.wait(5)
        return open_image(path, size)

    more = root / "second.png"
    more.write_bytes(original)
    with patch.object(store, "open_image", side_effect=slow_image):
        assert sec.add_paths([str(source), str(more)]) == [str(source), str(more)]
        assert entered.wait(3)
        sec.clear_pages()
        assert sec.add_paths([str(source)]) == [str(source)]
        release.set()
        assert qh.pump(app, lambda: str(source) in sec.grid.model().thumbs)
    assert decoded == [str(source), str(source)]
    assert set(sec.grid.model().thumbs) == {str(source)}
    sec.clear_pages()
    print("OK stale thumbnails skipped")

    folder = root / "tiff"
    folder.mkdir()
    tif = folder / "pages.tiff"
    frames = [Image.new("L", (60, 90), c) for c in (16, 64, 128)]
    frames[0].save(tif, save_all=True, append_images=frames[1:])
    original_tif = tif.read_bytes()
    entered.clear()
    release.clear()
    write_image = nx.save_page_image

    def slow_frame(*args):
        assert threading.current_thread() is not threading.main_thread()
        entered.set()
        assert release.wait(5)
        return write_image(*args)

    with patch.object(nx, "save_page_image", side_effect=slow_frame):
        sec.add_paths([str(tif)])
        assert sec.is_running and entered.wait(3)
        assert not window.close() and not window._closing
        sec._stop()
        release.set()
        settled()
    assert not sec.pages and not store.load()
    sec.add_paths([str(source), str(folder), str(more)])
    settled()
    assert len(sec.pages) == 5 and sec.pages == store.load()
    assert sec.pages[0] == str(source) and sec.pages[-1] == str(more)
    for path, color in zip(sec.pages[1:4], (16, 64, 128)):
        with Image.open(path) as image:
            assert image.getpixel((0, 0)) == color
    print("OK cancel TIFF, mixed folder drop order and session journal")

    with patch.object(scan, "_close_choice", return_value="export"):
        with patch.object(nx, "images_to_pdf", return_value=(False, "err_add_pages", 0, 5)):
            assert not window.close() and not window._closing
            settled()
        assert store.unsaved_count() and not window._closing
        bad = root / "broken.png"
        bad.write_bytes(b"invalid image for a partial PDF")
        sec.add_paths([str(bad)])
        assert not window.close() and not window._closing
        settled()
        assert store.unsaved_count() and not window._closing
        with nx.fitz.open(next((root / "out").glob("*.pdf"))) as doc:
            assert doc.page_count == 5
        sec.select_pages([str(bad)])
        sec.remove_pages()
        assert len(sec.pages) == 5
    sec.save_jpg()
    settled()
    assert len(list((root / "out").glob("*.jpg"))) == 5
    assert not store.unsaved_count() and scan.confirm_scan_close(window)
    sec.move_pages(sec.pages[0], None)
    assert store.unsaved_count() == 5
    with patch.object(scan, "_close_choice", return_value="export") as decision:
        assert not window.close() and not window._closing
        assert qh.pump(app, lambda: window._close_done, 45)
        assert decision.call_count == 1
    assert len(list((root / "out").glob("*.pdf"))) == 2
    assert not store.DIR.exists()
    assert source.read_bytes() == original and tif.read_bytes() == original_tif
    print("OK export failure, partial export, JPG and PDF, original files intact")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="nx_scan_410_") as folder:
        try:
            scenario(Path(folder))
        finally:
            # Windows keeps the temporary profile locked while nexus.log is open.
            logging.shutdown()
