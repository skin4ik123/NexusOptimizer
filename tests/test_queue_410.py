"""4.1 queue acceptance tests using a private profile and synthetic images."""
from pathlib import Path
import json
import logging
import os
import sys
import tempfile
import time
from unittest.mock import patch


def run(root):
    os.environ.update(APPDATA=str(root / "roaming"), LOCALAPPDATA=str(root / "local"),
                      NEXUS_MULTI="1", NEXUS_SINGLE="0")
    tempfile.tempdir = str(root)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import qt_harness as qh
    import NexusPDFOptimizer as nx
    from PIL import Image
    from PySide6.QtCore import QItemSelectionModel
    from nexus_ui.dialogs import ComparisonDialog
    from nexus_ui.widgets import FileListModel
    import nexus_workers

    nx.ScanSessionStore.prepare()
    nx.save_settings({"lang": "ru", "sound": False})
    nx.set_lang("ru")
    app, window = qh.start(nx)
    section = qh.section(app, window, "img")

    def wait(predicate):
        assert qh.pump(app, predicate, 20), section.status_label.text()

    def shot(name):
        path = root / name
        Image.effect_noise((640, 480), 50).convert("RGB").save(path, quality=99)
        return str(path)

    originals = [shot(f"frame{i}.jpg") for i in range(3)]
    before = [Path(p).read_bytes() for p in originals]
    section.add_paths(originals)
    section.multi_toggle.setChecked(False)
    model = section.list.model_
    section.list.selectionModel().select(model.index(1), QItemSelectionModel.SelectionFlag.Select)
    assert section.btn_all.isVisible() and "(1)" in section.btn_start.text()
    wait(lambda: "frame1_nexus" in section.plan.text())
    section.btn_start.click()
    section.clear_files()
    section.remove_selected()
    assert len(section.files) == 3
    wait(lambda: not section.is_running)
    output = section.files[1]
    assert section._states[output] == "done" and section._selected == {output}
    assert Path(section._originals[output]).read_bytes() == before[1]
    for i in (0, 2):
        assert Path(originals[i]).read_bytes() == before[i]
        assert section._states[originals[i]] == "new"
    assert not section.btn_start.isEnabled() and section.btn_all.isVisible()
    with patch.object(nx, "process_image") as encode:
        section.preview()
        dialog = window.findChild(ComparisonDialog)
        wait(lambda: dialog.images is not None)
        assert not encode.called
        assert dialog.payload["input"] == output
        dialog.close()
    print("PASS selection, active-row guards and actual photo comparison")
    qh.section(app, window, "settings")._on_lang("en")
    section = qh.section(app, window, "img")
    assert section._selected == {output} and section._states[output] == "done"
    assert not section.pending_paths() and len(section.pending_paths(True)) == 2
    assert Path(section._originals[output]).read_bytes() == before[1]
    section.list.clearSelection()
    section.apply_sort("name")
    assert section.list.model_.rows == section._positions
    print("PASS language and sort preserve results")

    section.clear_files()
    section.rename_edit.setText("")
    section.move_toggle.setChecked(False)
    a, b = shot("a.jpg"), shot("_original_a.bmp")
    a_bytes = Path(a).read_bytes()
    section.add_paths([a, b])
    section.start()
    wait(lambda: not section.is_running)
    assert all(st == "done" for st in section._states.values()), section._states
    assert Path(section._originals[a]).read_bytes() == a_bytes
    assert section._originals[a] != section.files[1]
    assert Path(section.files[1]).is_file()
    print("PASS archive can never overwrite a planned output")

    section.clear_files()
    section.rename_edit.setText("{name}_nexus")
    section.move_toggle.setChecked(True)
    paths = [shot(f"cancel{i}.jpg") for i in range(4)]
    section.add_paths(paths)
    section.multi_toggle.setChecked(True)
    section.workers_combo.setCurrentText("2")
    real = nx.process_image

    def stop_after_commit(inp, out, *args):
        if inp == paths[0]:
            result = real(inp, out, *args)
            assert result[1]
            nx.stop_flag.set()
            return result
        assert nx.stop_flag.wait(10)
        return inp, False, "stopped", 0, 0

    with patch.object(nx, "process_image", stop_after_commit):
        section.start()
        wait(lambda: not section.is_running)
    recorded = json.loads(nx.HISTORY_FILE.read_text(encoding="utf8"))[0]
    assert recorded["count"] == 1 and recorded["names"] == ["cancel0_nexus.jpg"], recorded
    assert all(Path(p).exists() for p in paths)
    assert section._selected == set(paths[1:]) and section._resume == set(paths[1:])
    assert not section.list._anim.isActive()
    assert not {"run", "prog", "queued"}.intersection(section._states.values())
    print("PASS stop after publication drains results and selects unfinished tasks")
    section.multi_toggle.setChecked(False)
    with patch.object(nx, "process_image", side_effect=lambda inp, *_: (
            inp, False, "stopped" if nx.stop_flag.wait(10) else "timeout", 0, 0)):
        section.start()
        wait(lambda: "run" in section._states.values())
        t = time.monotonic()
        section.btn_stop.click()
        elapsed = time.monotonic() - t
        wait(lambda: not section.is_running)
        assert not section.list._anim.isActive()
        assert set(section.pending_paths()) == set(paths[1:])
        print(f"PASS stop control and retry selection ({elapsed * 1000:.1f} ms)")
    nx.stop_flag.clear()

    section.clear_files()
    missing, untouched = shot("missing.jpg"), shot("untouched.jpg")
    section.add_paths([missing, untouched])
    section._select_paths([missing])
    Path(missing).unlink()
    with patch.object(nx, "process_image") as encode:
        for _ in range(2):
            section.start()
            wait(lambda: not section.is_running)
            assert section._states[missing] == "fail"
            assert section.pending_paths() == [missing] and section._selected == {missing}
            assert section._states[untouched] == "new"
        assert not encode.called
    print("PASS failed preflight never broadens the retry selection")

    section.clear_files()
    folder = root / "mixed"
    folder.mkdir()
    photo = shot("mixed/frame.jpg")
    pdf = folder / "document.pdf"
    with nx.fitz.open() as doc:
        doc.new_page()
        doc.save(str(pdf))
    (folder / "ignore.txt").write_text("not media")
    with patch.object(section, "show_toast") as toast:
        section.import_paths([str(folder)])
        wait(lambda: not section.is_running)
        assert section.files == [photo]
        action = toast.call_args.args[2]
        action[1]()
        assert window.current.files == [str(pdf)]
    print("PASS background folder import distributes only supported files")

    dest = root / "keep.pdf"
    dest.write_bytes(b"existing")
    def lost_reply(payload, _progress):
        Path(payload["output"]).write_bytes(b"candidate")
        raise nx.ProcessingCancelled()
    with patch.object(nexus_workers, "request_pdf", lost_reply):
        result = nexus_workers.run_pdf(str(dest), str(root / "missing.pdf"), "smart", 0, 0, False)
        assert result[2] == "stopped" and not (root / "missing.pdf").exists()
        result = nexus_workers.run_pdf(a, str(dest), "smart", 0, 0, False)
        assert result[2] == "stopped" and dest.read_bytes() == b"existing"
    assert not list(root.glob(".nexus-*"))
    print("PASS interrupted worker reply cannot publish unaccounted PDF")

    model = FileListModel()
    items = [f"a{i}.jpg" for i in range(5000)]
    model.append(items)
    changes = []
    model.dataChanged.connect(lambda start, end, *_: changes.append((start.row(), end.row())))
    model.update_many(items, state="queued")
    assert changes == [(0, len(items) - 1)]
    model.remove(items[:100])
    model.remove(items[120:122])
    model.rename(items[122], "renamed")
    assert model.rows == {p: i for i, p in enumerate(model.paths)}
    print("PASS 5000 rows in one notification and consistent index")
    qh.close(app, window)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        try:
            run(Path(directory))
        finally:
            # Windows keeps the temporary profile locked while nexus.log is open.
            logging.shutdown()
