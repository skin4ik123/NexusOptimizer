"""Scanner page grid and file-list follow-ups, driven through the real Qt window.

  - every thumbnail stays reachable when the pages outgrow the window;
  - selection (click, Ctrl, Shift, the check mark, empty space, Ctrl+A) and
    rotation of one page, of a selection and of a whole upside-down stack;
  - reordering, also of a selection and onto the last place;
  - dragging pages out exports them as PDF or JPG; dropping them back on the
    grid reorders instead of importing copies; pictures from outside import;
  - compressed photos can still be merged into one PDF afterwards;
  - a large drop shows every file at once;
  - an original another program holds is moved once released, or reported.

Run:  python tests/test_pages_ui.py
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def scenario(name, root):
    # Every scenario runs in a new process with its own settings and temp.
    os.environ.update(APPDATA=str(root / "roaming"), LOCALAPPDATA=str(root / "local"), NEXUS_MULTI="1")
    (root / "temp").mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(root / "temp")
    sys.argv = [sys.argv[0]]
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import qt_harness as qh
    import NexusPDFOptimizer as nx
    from PIL import Image, ImageDraw
    from PySide6.QtCore import QByteArray, QMimeData, QPoint, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent
    from PySide6.QtTest import QTest

    def page_image(path, number, size=(620, 877), quality=90):
        image = Image.new("RGB", size, (246, 246, 240))
        draw = ImageDraw.Draw(image)
        draw.rectangle((40, 40, size[0] - 40, 140), fill=(30, 60, 160))
        draw.text((60, 70), f"PAGE {number}", fill=(255, 255, 255))
        image.save(path, quality=quality, dpi=(150, 150))
        return str(path)

    swallowed = []
    original_log_exc = nx._log_exc

    def record(where, error=None):
        swallowed.append(f"{where}: {error!r}")
        original_log_exc(where, error)

    nx._log_exc = record
    nx.ScanSessionStore.prepare()
    settings = nx.load_settings()
    settings.update(sound=False, scan_open_folder=False, last_section="pdf")
    nx.save_settings(settings)
    source = root / "in"
    source.mkdir()
    app, window = qh.start(nx)

    def settle(seconds=0.3):
        qh.pump(app, timeout=seconds)

    def click(sec, path, modifier=Qt.KeyboardModifier.NoModifier, where="thumb"):
        grid = sec.grid
        grid.doItemsLayout()   # icon-mode layout is lazy; a click must hit the card it aims at
        index = grid.model().index(sec.pages.index(path))
        grid.scrollTo(index)   # a small screen shows only part of the grid
        settle(0.05)
        rect = grid.visualRect(index)
        from nexus_ui.sections.scan import PageDelegate
        _card, thumb, check, _l, _r, _n = PageDelegate.rects(rect)
        point = (check if where == "check" else thumb).center().toPoint()
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, modifier, point)
        settle(0.05)

    def drop_on(grid, mime, point):
        event = QDropEvent(QPointF(point), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        grid.dropEvent(event)
        settle(0.1)

    try:
        if name == "scroll":
            sec = qh.section(app, window, "scan")
            pages = [page_image(source / f"p{i:02d}.jpg", i) for i in range(1, 41)]
            sec.add_paths(pages)
            assert sec.pages == pages, "dropped pictures become pages in order"
            assert sec.grid.model().rowCount() == 40
            assert qh.pump(app, lambda: len(sec.grid.model().thumbs) == 40, 40), "every page gets its thumbnail"
            grid = sec.grid
            bar = grid.verticalScrollBar()
            assert bar.maximum() > 0, "40 pages do not fit, the grid must scroll"
            grid.scrollToBottom()
            settle()
            last = grid.visualRect(grid.model().index(39))
            assert grid.viewport().rect().contains(last.center()), "the last page can be scrolled into view"
            bar.setValue(0)
            settle()
            scanned = nx.ScanSessionStore.DIR / "page_new.jpg"
            page_image(scanned, 41)
            sec._add_scanned_page({"path": str(scanned)})
            settle()
            newest = grid.visualRect(grid.model().index(40))
            assert grid.viewport().rect().contains(newest.center()), "a page arriving from the scanner is shown"
            assert sec.pages_count.text() == "41", sec.pages_count.text()
            sec.add_paths([pages[0]])
            assert len(sec.pages) == 41 and sec.pages.count(pages[0]) == 1, "the same picture is not added twice"

        elif name == "selection":
            sec = qh.section(app, window, "scan")
            pages = [page_image(source / f"p{i}.jpg", i) for i in range(1, 7)]
            sec.add_paths(pages)
            settle()
            p = list(sec.pages)
            click(sec, p[0])
            assert sec.selected_pages() == [p[0]], (sec.selected_pages(), sec.grid.visualRect(sec.grid.model().index(0)),
                                                   sec.grid.viewport().size(), sec.grid.isVisible())
            click(sec, p[2], Qt.KeyboardModifier.ShiftModifier)
            assert sec.selected_pages() == p[0:3], sec.selected_pages()
            click(sec, p[5], Qt.KeyboardModifier.ControlModifier)
            assert sec.selected_pages() == p[0:3] + [p[5]]
            assert "4" in sec.sel_label.text() and "6" in sec.sel_label.text(), sec.sel_label.text()
            assert sec.pages_count.text() == "6"
            click(sec, p[1])
            assert sec.selected_pages() == [p[1]], "a plain click selects only this page"
            click(sec, p[1], Qt.KeyboardModifier.ControlModifier)
            assert sec.selected_pages() == [], "Ctrl+click on the selected page clears it"
            click(sec, p[3], where="check")
            click(sec, p[4], where="check")
            assert sec.selected_pages() == [p[3], p[4]], "the check mark adds without Ctrl"
            click(sec, p[3], where="check")
            assert sec.selected_pages() == [p[4]], "the check mark also removes"
            empty = QPoint(sec.grid.viewport().width() - 5, sec.grid.viewport().height() - 5)
            QTest.mouseClick(sec.grid.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, empty)
            settle(0.05)
            assert sec.selected_pages() == [], "a click on empty space clears the selection"
            assert "4" not in sec.sel_label.text()
            sec.grid.setFocus()
            sec.select_all_hotkey()
            assert len(sec.selected_pages()) == 6, "Ctrl+A selects every page"
            sec.grid.clearSelection()

            # Per-page rotation needs no selection; a picture from outside is
            # copied into the session first, the original stays.
            before = Path(p[0]).read_bytes()
            sec.rotate_pages([p[0]], 90)
            assert qh.pump(app, lambda: not sec._edit_busy and sec.pages[0] != p[0]), "rotation did not apply"
            first = sec.pages[0]
            assert nx.ScanSessionStore.rotation(first) == 90 and Path(p[0]).read_bytes() == before
            with nx.ScanSessionStore.open_image(first) as image:
                assert image.width > image.height

            # 180° for a whole stack that came in upside down.
            sec.select_all_pages()
            sec.rotate_selected(180)
            assert qh.pump(app, lambda: not sec._edit_busy and all(nx.ScanSessionStore.owns(x) for x in sec.pages)), "180° did not apply"
            assert nx.ScanSessionStore.rotation(sec.pages[0]) == 270
            assert all(nx.ScanSessionStore.rotation(x) == 180 for x in sec.pages[1:])
            assert len(sec.selected_pages()) == 6, "the selection follows the rotated copies"

            # Rotation is not blocked by an earlier Stop.
            nx.stop_flag.set()
            sec.rotate_pages([sec.pages[1]], 90)
            assert qh.pump(app, lambda: not sec._edit_busy and nx.ScanSessionStore.rotation(sec.pages[1]) == 270)
            nx.stop_flag.clear()

            # Reorder: forward onto a card takes its place, so a page can reach
            # the end; a selection moves as one block.
            q = list(sec.pages)
            sec.grid.clearSelection()
            sec.move_pages(q[0], q[2])
            assert sec.pages == [q[1], q[2], q[0], q[3], q[4], q[5]], sec.pages
            sec.move_pages(q[3], q[5])
            assert sec.pages[-1] == q[3]
            sec.move_pages(q[5], q[1])
            assert sec.pages[0] == q[5]
            order = list(sec.pages)
            sec.select_pages([order[0], order[1]])
            sec.move_pages(order[0], None)
            assert sec.pages == order[2:] + order[:2], sec.pages
            assert nx.ScanSessionStore.load() == sec.pages, "the order is saved"
            assert sec.selected_pages() == order[:2], "the moved block stays selected"

            # Remove without a selection explains what to do.
            sec.grid.clearSelection()
            toasts = []
            sec.toast = lambda text, kind="ok", action=None, timeout=6000: toasts.append((text, kind))
            sec.remove_pages()
            assert len(sec.pages) == 6 and toasts and toasts[-1][1] == "warn"

        elif name == "drag-out":
            import pymupdf as fitz
            from nexus_ui.sections.scan import PAGES_MIME
            sec = qh.section(app, window, "scan")
            pages = [page_image(source / f"p{i}.jpg", i) for i in range(1, 5)]
            sec.add_paths(pages)
            settle()
            sec.rotate_pages([sec.pages[2]], 270)
            assert qh.pump(app, lambda: not sec._edit_busy and nx.ScanSessionStore.owns(sec.pages[2]))
            p = list(sec.pages)
            assert sec.drag_combo.currentText() == "PDF"

            # One page, not selected: a one-page PDF named after its number.
            pages_out, files = sec.export_for_drag(p[1])
            assert pages_out == [p[1]] and len(files) == 1 and files[0].endswith("_p02.pdf"), files
            with fitz.open(files[0]) as doc:
                assert doc.page_count == 1

            # A selection travels together, in page order, rotated as shown.
            sec.select_pages([p[2], p[0]])
            pages_out, files = sec.export_for_drag(p[2])
            assert pages_out == [p[0], p[2]] and len(files) == 1, files
            with fitz.open(files[0]) as doc:
                assert doc.page_count == 2
                assert doc[0].rect.width < doc[0].rect.height
                assert doc[1].rect.width > doc[1].rect.height, "rotation is applied in the export"
            sec.drag_combo.setCurrentText("JPG")
            _pages, files = sec.export_for_drag(p[0])
            assert [Path(f).suffix for f in files] == [".jpg", ".jpg"], files
            with Image.open(files[1]) as image:
                assert image.width > image.height
            assert all(Path(x).read_bytes() for x in p), "pages are untouched"
            assert nx.load_settings().get("scan_drag_format") == "jpg", "the format is remembered"

            # Dropped back on a card of the same grid: reorder, no copies.
            sec.grid.clearSelection()
            sec.drag_combo.setCurrentText("PDF")
            _pages, files = sec.export_for_drag(p[0])
            mime = QMimeData()
            mime.setData(PAGES_MIME, QByteArray(json.dumps({"source": p[0], "pages": [p[0]]}).encode("utf-8")))
            mime.setUrls([QUrl.fromLocalFile(f) for f in files])
            target = sec.grid.visualRect(sec.grid.model().index(3)).center()
            drop_on(sec.grid, mime, target)
            assert sec.pages == [p[1], p[2], p[3], p[0]], sec.pages
            assert len(sec.pages) == 4, "own export was not imported as new pages"

            # Pictures from outside dropped on the grid are imported.
            outside = page_image(source / "outside.jpg", 9)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(outside)])
            drop_on(sec.grid, mime, QPoint(5, 5))
            assert sec.pages[-1] == outside and len(sec.pages) == 5

        elif name == "photo-merge":
            import pymupdf as fitz
            sec = qh.section(app, window, "img")
            big = []
            for i in range(3):
                path = source / f"photo{i}.jpg"
                Image.effect_noise((1800, 1300), 40 + i).convert("RGB").save(path, quality=97)
                big.append(str(path))
            small = source / "small.jpg"
            Image.new("RGB", (120, 90), (200, 30, 30)).save(small, quality=30)
            sec.add_paths(big + [str(small)])
            sec.multi_toggle.setChecked(False)
            sec.start()
            assert sec.is_running
            assert qh.pump(app, lambda: not sec.is_running, 120), "compression did not finish"
            states = {Path(x).name: sec._states[x] for x in sec.files}
            assert sum(state == "done" for state in states.values()) >= 3, states
            assert set(states.values()) <= {"done", "unchanged"}, states
            assert all(os.path.isfile(x) for x in sec.files), f"the list points to files that are gone: {sec.files}"
            assert all("_nexus" in Path(x).name for x in sec.files if sec._states[x] == "done")
            out = root / "merged.pdf"
            sec.save_file_dialog = lambda title, name: str(out)
            sec.to_pdf()
            assert qh.pump(app, lambda: not sec.is_running and out.exists(), 60), "no PDF"
            with fitz.open(out) as doc:
                assert doc.page_count == 4, f"every photo is in the PDF, got {doc.page_count}"
            before = sorted(x.name for x in source.rglob("*"))
            sec.start()
            settle(1.0)
            assert not sec.is_running
            assert sorted(x.name for x in source.rglob("*")) == before, "nothing new was written"

        elif name == "pdf-merge":
            # The real button, the save dialog's answer (forward slashes, as the
            # Windows dialog gives), the toast and its "Open folder" button.
            import pymupdf as fitz
            from PySide6.QtWidgets import QFileDialog
            import nexus_ui.sections.base as base
            sec = qh.section(app, window, "pdf")
            parts = []
            for i, pages in enumerate((2, 1)):
                path = source / f"part{i}.pdf"
                with fitz.open() as doc:
                    for k in range(pages):
                        doc.new_page().insert_text((72, 72), f"part {i} page {k}")
                    doc.set_toc([[1, f"Part {i}", 1]])
                    doc.save(path)
                parts.append(str(path))
            sec.add_paths(parts)
            out = root / "merged result.pdf"
            QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (out.as_posix(), "PDF (*.pdf)"))
            opened = []
            base.QDesktopServices.openUrl = staticmethod(lambda url: opened.append(url.toLocalFile()) or True)
            sec.btn_extra.click()
            assert qh.pump(app, lambda: not sec.is_running and out.exists(), 60), "Merge made no PDF"
            with fitz.open(out) as doc:
                assert doc.page_count == 3, doc.page_count
                assert [t[1] for t in doc.get_toc()] == ["Part 0", "Part 1"], doc.get_toc()
            assert qh.pump(app, lambda: sec.toasts.current is not None and sec.toasts.current.action_button is not None, 5), \
                "no toast with Open folder"
            sec.toasts.current.action_button.click()
            settle(0.2)
            assert opened and Path(opened[0]).resolve() == out.parent.resolve(), f"Open folder opened {opened}"
            # a toast whose page is not shown still goes away when its time is up
            sec.toast("done while away")
            qh.section(app, window, "img")
            sec.toasts.current.dismiss()
            assert qh.pump(app, lambda: sec.toasts.current is None, 3), "a toast on a hidden page stayed"

        elif name == "hotkeys":
            from PySide6.QtWidgets import QApplication
            window.activateWindow()
            QApplication.setActiveWindow(window)
            settle(0.2)

            def press(key, modifier=Qt.KeyboardModifier.NoModifier, target=None):
                QTest.keyClick(target or QApplication.focusWidget() or window, key, modifier)
                settle(0.1)
            # F2 scans on the scanner page only; a second F2 never stops a scan
            pdf = qh.section(app, window, "pdf")
            calls = []
            from nexus_ui.sections.scan import ScanSection
            original_scan = ScanSection.scan
            ScanSection.scan = lambda self: calls.append("scan")
            try:
                press(Qt.Key.Key_F2)
                assert window.current is pdf and calls == [], "F2 does nothing outside the scanner"
                qh.section(app, window, "scan")
                press(Qt.Key.Key_F2)
                assert calls == ["scan"], calls
                press(Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
                assert calls == ["scan", "scan"], "Ctrl+Shift+S scans too"
                window.current._job = object()       # a scan is running
                press(Qt.Key.Key_F2)
                press(Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
                assert calls == ["scan", "scan"], "neither shortcut stops a running scan"
                window.current._job = None
            finally:
                ScanSection.scan = original_scan
            # Ctrl+Delete clears the current page's list
            pdf = qh.section(app, window, "pdf")
            docs = []
            for i in range(3):
                path = source / f"doc{i}.pdf"
                path.write_bytes(b"%PDF-1.4\n%%EOF\n")
                docs.append(str(path))
            pdf.add_paths(docs)
            assert len(pdf.files) == 3
            pdf.more.set_expanded(True)
            settle(0.2)
            pdf.rename_edit.setFocus()
            settle(0.1)
            assert QApplication.focusWidget() is pdf.rename_edit
            pdf.rename_edit.setText("report final")
            pdf.rename_edit.setCursorPosition(0)
            press(Qt.Key.Key_Delete, Qt.KeyboardModifier.ControlModifier, pdf.rename_edit)
            assert len(pdf.files) == 3, "Ctrl+Delete in a text field edits the text, not the list"
            assert pdf.rename_edit.text().strip() == "final", pdf.rename_edit.text()
            # Ctrl+Shift+N has no meaning in text: it clears the list even from a field
            press(Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier, pdf.rename_edit)
            assert pdf.files == [] and pdf.rename_edit.text().strip() == "final", pdf.files
            pdf.add_paths(docs)
            assert len(pdf.files) == 3
            pdf.list.setFocus()
            press(Qt.Key.Key_Delete, Qt.KeyboardModifier.ControlModifier, pdf.list)
            assert pdf.files == [], pdf.files
            assert all(Path(x).exists() for x in docs), "clearing the list never touches files"
            sec = qh.section(app, window, "scan")
            pages = [page_image(source / f"h{i}.jpg", i) for i in range(1, 4)]
            sec.add_paths(pages)
            settle()
            sec.grid.setFocus()
            press(Qt.Key.Key_Delete, Qt.KeyboardModifier.ControlModifier, sec.grid)
            assert sec.pages == [], sec.pages
            assert len(nx.ScanSessionStore.recovery()) >= 3, "cleared pages can be restored"

        elif name == "big-list":
            sec = qh.section(app, window, "img")
            photos = []
            for i in range(300):
                path = source / f"b{i:03d}.jpg"
                Image.new("RGB", (120, 90), (i % 255, 90, 140)).save(path, quality=30)
                photos.append(str(path))
            began = time.perf_counter()
            sec.add_paths(photos)
            settle(0.05)
            took = time.perf_counter() - began
            assert sec.list.model_.rowCount() == 300 and sec.count_label.text() == "300", "every file is listed at once"
            assert took < 3.0, f"300 files took {took:.2f} s"
            assert sec.list.model_.paths == sec.files, "rows are in list order"
            sec._sort_labels and sec.sort_combo.setCurrentText(next(k for k, v in sec._sort_labels.items() if v == "name"))
            assert sec.list.model_.paths == sorted(photos, key=lambda x: Path(x).name.lower())
            sec.clear_files()
            assert sec.list.model_.rowCount() == 0 and not sec.files

        elif name == "busy-original":
            held = {}
            real_rename, real_unlink = os.rename, os.unlink

            def check(path):
                if time.monotonic() < held.get(os.path.abspath(path), 0):
                    raise PermissionError(13, "used by another process", path)

            def rename(src, dst, *args, **kwargs):
                check(src)
                return real_rename(src, dst, *args, **kwargs)

            def unlink(path, *args, **kwargs):
                check(path)
                return real_unlink(path, *args, **kwargs)
            os.rename, os.unlink, os.remove = rename, unlink, unlink
            sec = qh.section(app, window, "img")
            photos = []
            for i in range(8):
                path = source / f"busy{i}.jpg"
                Image.effect_noise((900, 700), 30 + i).convert("RGB").save(path, quality=97)
                photos.append(str(path))
            held[os.path.abspath(photos[2])] = time.monotonic() + 1.0
            held[os.path.abspath(photos[5])] = time.monotonic() + 3600
            sec.add_paths(photos)
            sec.multi_toggle.setChecked(True)
            sec.move_toggle.setChecked(True)
            toasts = []
            original_toast = sec.toast
            sec.toast = lambda text, kind="ok", action=None, timeout=6000: (toasts.append((text, kind)),
                                                                             original_toast(text, kind, action, timeout))
            sec.start()
            assert qh.pump(app, lambda: not sec.is_running, 120), "compression did not finish"
            settle(0.5)
            originals = source / "original"
            moved = sorted(x.name for x in originals.iterdir())
            assert moved == sorted(Path(x).name for i, x in enumerate(photos) if i != 5), moved
            assert os.path.isfile(photos[5]), "the held original stays untouched"
            assert not (originals / "busy5.jpg").exists(), "and no copy of it lands in original/"
            assert toasts and toasts[-1][1] == "warn" and "1" in toasts[-1][0], toasts
            os.rename, os.unlink, os.remove = real_rename, real_unlink, real_unlink
            assert all("busy5.jpg" in x or "used by another process" in x
                       for x in swallowed if x.startswith("move_to_original")), swallowed
            swallowed[:] = [x for x in swallowed if not x.startswith("move_to_original")]
        else:
            raise SystemExit(f"unknown scenario {name}")
        settle()
        assert not swallowed, f"errors caught and logged during the scenario: {swallowed}"
    finally:
        qh.close(app, window)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario")
    parser.add_argument("--root")
    parser.add_argument("only", nargs="*")
    args = parser.parse_args()
    if args.scenario:
        import faulthandler
        faulthandler.dump_traceback_later(210, exit=True)   # a hang reports where it is
        scenario(args.scenario, Path(args.root))
    else:
        failed = 0
        with tempfile.TemporaryDirectory(prefix="nexus-pages-") as directory:
            for name in args.only or ("scroll", "selection", "drag-out", "photo-merge", "pdf-merge", "hotkeys", "big-list", "busy-original"):
                case = Path(directory) / name
                case.mkdir()
                run = subprocess.run([sys.executable, __file__, "--scenario", name, "--root", str(case)],
                                     capture_output=True, text=True, timeout=240)
                if run.returncode:
                    failed += 1
                    lines = (run.stdout + run.stderr).strip().splitlines()
                    hung = any("Timeout (0:03:30)" in line for line in lines)
                    tail = "\n".join(lines[-60:] if hung else lines[-6:])
                    print(f"FAIL test_{name.replace('-', '_')}\n{tail}", flush=True)
                else:
                    print(f"PASS test_{name.replace('-', '_')}", flush=True)
        print("ALL OK" if not failed else f"{failed} FAILED", flush=True)
        sys.exit(1 if failed else 0)
