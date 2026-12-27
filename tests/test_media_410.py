"""Direct media and Qt checks. No GPU, live scanner or IPC service needed."""
import base64
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("NEXUS_MULTI", "1")
import qt_harness  # sets the headless screen before importing Qt
import NexusPDFOptimizer as nx
import nexus_media
from nexus_logic import TaskHost
from PIL import Image


class MediaTests(unittest.TestCase):
    def test_smart_preserves_pixels(self):
        ramp = Image.linear_gradient("L").resize((201, 87))
        rgb = Image.merge("RGB", (ramp, ramp.transpose(Image.Transpose.FLIP_TOP_BOTTOM), ramp))
        for mode in ("RGB", "RGBA", "P", "L", "LA", "I;16"):
            image = rgb.convert(mode)
            if mode == "RGBA":
                image.putalpha(ramp)
            before = image.convert("RGBA").convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
            self.assertEqual(before.tobytes(), nexus_media._smart_sample(image).tobytes(), mode)
        with patch.object(rgb, "convert", side_effect=AssertionError("full RGB copy")):
            self.assertEqual(nexus_media._smart_sample(rgb).size, (48, 48))

    def test_real_preview_uses_both_files_without_encoding(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(nx, "process_pdf") as encode:
            before, after = Path(tmp) / "before.pdf", Path(tmp) / "after.pdf"
            for pdf, color in ((before, (1, 0, 0)), (after, (0, 0, 1))):
                with nx.fitz.open() as doc:
                    doc.new_page(width=72, height=72)
                    page = doc.new_page(width=72, height=72)
                    page.draw_rect(page.rect, fill=color)
                    if pdf == before:
                        page.insert_text((1, 12), "source")
                    doc.save(pdf)
            originals = [p.read_bytes() for p in (before, after)]
            result = nx.pdf_preview({"original": str(before), "input": str(after), "page": 99})
            self.assertFalse(result["sample"])
            self.assertEqual((result["page"], result["pages"]), (1, 2))
            self.assertEqual([result["original_bytes"], result["new_bytes"]], list(map(len, originals)))
            for encoded, color in zip(result["images"], ((255, 0, 0), (0, 0, 255))):
                with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
                    self.assertEqual(image.getpixel((64, 64)), color)
            self.assertEqual([p.read_bytes() for p in (before, after)], originals)
            encode.assert_not_called()
            with nx.fitz.open() as doc:
                doc.new_page()
                doc.save(Path(tmp) / "other.pdf")
            with self.assertRaisesRegex(ValueError, "err_bad_result"):
                nx.pdf_preview({"original": str(before), "input": str(Path(tmp) / "other.pdf")})

    def test_attempts_follow_actual_ffmpeg_command(self):
        cases = [
            ("H.265", "AVI", ["h264_qsv", "h264_nvenc"], "H.264", "avi", ["libx264"]),
            ("VP9", "MP4", [], "VP9", "webm", ["libvpx-vp9"]),
            ("AV1", "MP4", [], "AV1", "mp4", ["libsvtav1", "libaom-av1"]),
        ]
        for codec, container, gpus, actual, ext, cpus in cases:
            events = []

            def run(command, label, duration, progress):
                if "-c:v" in command:
                    name = command[command.index("-c:v") + 1]
                    self.assertEqual(events[-1][3], name)
                    if name != cpus[-1]:
                        return 1, b"test retry"
                    Path(command[-1]).write_bytes(b"x" * 2048)
                return 0, b""

            with tempfile.TemporaryDirectory() as tmp, patch.multiple(
                    nx, TEMP_DIR=Path(tmp), find_ffmpeg=Mock(return_value="test"),
                    working_hw_encoders=Mock(return_value=gpus), _probe_duration=Mock(return_value=5),
                    ensure_disk_space=Mock(return_value=True), _run_ff=run):
                source = Path(tmp) / "input.mkv"
                source.write_bytes(b"x" * 4096)
                result = nx.process_video(str(source), str(Path(tmp) / "out.tmp"), codec, 24,
                                          "medium", 0, 0, container, encoder_cb=lambda *v: events.append(v))
                self.assertTrue(result[1], result)
                nx.working_hw_encoders.assert_called_once_with(actual)
                names = gpus + cpus
                self.assertEqual(events, [(actual, ext, "GPU" if name in gpus else "CPU", name,
                                           names[i - 1] if i else None) for i, name in enumerate(names)])

    def test_video_section_routes_single_and_batch(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from nexus_ui.sections.files import VideoSection

        app = QApplication.instance() or QApplication([])
        hardware = {"H.264": ["h264_nvenc"], "AV1": ["av1_qsv"]}
        with patch.multiple(nx, find_ffmpeg=Mock(return_value="test"), load_settings=Mock(return_value={}),
                            working_hw_encoders=lambda codec: hardware.get(codec, []),
                            resource_workers=Mock(side_effect=AssertionError("GUI preflight"))):
            section = VideoSection(TaskHost())
            self.assertTrue(qt_harness.pump(app, lambda: not section._probing, 3))
            self.assertFalse(section.speed_combo.isEnabled())  # NVENC ignores preset
            section.hw_toggle.setChecked(False)
            self.assertTrue(section.speed_combo.isEnabled())
            section.codec_combo.setCurrentText("AV1")
            self.assertFalse(section.speed_combo.isEnabled())  # CPU AV1 uses a fixed preset
            section.hw_toggle.setChecked(True)
            self.assertTrue(qt_harness.pump(app, lambda: not section._probing, 3))
            self.assertTrue(section.speed_combo.isEnabled())  # QSV honours preset
            section.codec_combo.setCurrentText("VP9")
            section.ui_section_message(("video_probe", "AV1", ["av1_qsv"]))  # late reply
            self.assertEqual(section.output_extension(None), ".webm")
            self.assertIn("VP9 · WebM", section.badge.text())
            self.assertFalse(section.speed_combo.isEnabled())
            with patch.object(nx, "LANG", "en"), patch.object(nx, "_log_exc") as log, patch.object(
                    nx, "working_hw_encoders", side_effect=OSError("test unavailable")):
                section.codec_combo.setCurrentText("H.265")
                self.assertTrue(qt_harness.pump(app, lambda: not section._probing, 3))
                log.assert_called_once()
                self.assertIn("GPU unavailable · CPU", section.video_hint.text())
                self.assertTrue(section.speed_combo.isEnabled())
            section.codec_combo.setCurrentText("H.264")
            section.files = ["a.mkv", "b.mkv"]
            section.list.model_.append(section.files)
            section.launch_batch = Mock()
            section.show_toast = Mock()
            section.start()
            args = section.launch_batch.call_args.kwargs
            with patch.object(nx, "process_video") as run:
                for inp, method in zip(section.files, ("single_fn", "serial_fn")):
                    args[method](inp, "out.mp4", Mock())
                    callback = run.call_args.kwargs["encoder_cb"]
                    callback("H.264", "mp4", "GPU", "h264_qsv", None)
                    callback("H.264", "mp4", "GPU", "h264_nvenc", "h264_qsv")
                    if inp == "b.mkv":
                        callback("H.264", "mp4", "CPU", "libx264", "h264_nvenc")
                    section.drain_messages(1)
                    section.ui_row_state(inp, "prog", 0.5)
            rows = section.list.model_.info
            self.assertEqual(rows["a.mkv"]["right"], "GPU · h264_nvenc")
            self.assertEqual(rows["b.mkv"]["right"], "CPU · libx264")
            self.assertEqual(section.show_toast.call_count, 2)
            self.assertIn("CPU", section.show_toast.call_args.args[0])
            section.ui_row_state("b.mkv", "done", (4096, 2048))
            model = section.list.model_
            self.assertIn("H.264 · MP4 · CPU · libx264", model.data(model.index(1), Qt.ItemDataRole.ToolTipRole))
            self.assertNotIn("libx264", rows["b.mkv"]["right"])
            section._poll.stop()
            section.deleteLater()


if __name__ == "__main__":
    unittest.main(verbosity=2)
