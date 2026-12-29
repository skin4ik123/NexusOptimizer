"""PDF, photo and video sections."""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QSlider, QWidget

import NexusPDFOptimizer as core
from nexus_ui import widgets as w
from nexus_ui.sections.base import FileSection

t = core.t
safe_int = core.safe_int


def slider(low, high, value, width=140):
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(low, high)
    s.setValue(value)
    s.setFixedWidth(width)
    s.setCursor(Qt.CursorShape.PointingHandCursor)
    value_label = QLabel(str(value))
    value_label.setFixedWidth(28)
    s.valueChanged.connect(lambda v: value_label.setText(str(v)))
    return s, value_label


def ext_filter(label, exts):
    return f"{label} ({' '.join('*' + e for e in sorted(exts))});;All (*.*)"


class PdfSection(FileSection):
    EXTS = {".pdf"}
    EMPTY_KEY = "add_pdfs"
    MODE = "PDF"
    FILE_FILTER = "PDF (*.pdf);;All (*.*)"
    WORKERS_KEY = "pdf_workers"
    FILES_LABEL = "pdf_files"
    START_LABEL = "compress_selected_pdf"
    SORT_KEY = "pdf_sort"
    PREVIEW = True
    EXTRA = ("merge_pdf", "merge_pdfs")
    MORE_SUMMARY = "more_pdf"

    def __init__(self, app):
        super().__init__(app, t("pdf"))

    def build_settings(self, card, more):
        self.preset_map = {
            t("smart_pdf"): "smart", t("aggressive_scans"): "aggressive", t("max_compression"): "max",
            t("balance"): "balanced", t("high_quality"): "quality", t("structure_only"): "structure",
            t("images_only"): "images", t("custom_params"): "custom",
        }
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(list(self.preset_map))
        self.preset_combo.setMinimumWidth(240)
        self.preset_combo.currentTextChanged.connect(self._preset_change)
        self.custom = QWidget()
        lay = QHBoxLayout(self.custom)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.dpi_slider, self.dpi_label = slider(50, 220, 130, 110)
        self.q_slider, self.q_label = slider(25, 85, 55, 100)
        for item in (QLabel(t("photo_dpi")), self.dpi_slider, self.dpi_label, QLabel(t("quality_short")), self.q_slider, self.q_label):
            lay.addWidget(item)
        self.custom.setToolTip(t("text_layer_hint"))
        self.custom.hide()
        self.gray_toggle = w.ToggleSwitch(t("gray_scan_pdf"))
        card.addLayout(self.row(w.label(t("preset"), "strong"), self.preset_combo, self.custom, None,
                                self.gray_toggle, stretch=False))
        self.build_common_more(more, template_key="pdf_rename", target_kind="pdf", outdir_key="pdf_outdir")

    def _preset_change(self, choice):
        self.custom.setVisible(self.preset_map.get(choice) == "custom")

    def apply_settings(self):
        s = self.settings
        key = s.get("pdf_preset_key") or "smart"
        self.preset_combo.setCurrentText(next((lb for lb, k in self.preset_map.items() if k == key), t("smart_pdf")))
        self._preset_change(self.preset_combo.currentText())
        self.dpi_slider.setValue(safe_int(s.get("pdf_dpi"), 130, 50, 300))
        self.q_slider.setValue(safe_int(s.get("pdf_quality"), 55, 20, 95))
        self.gray_toggle.setChecked(bool(s.get("pdf_gray", False)))
        self.multi_toggle.setChecked(bool(s.get("pdf_multi", True)))
        self.move_toggle.setChecked(bool(s.get("pdf_move", True)))
        self.recurse_toggle.setChecked(bool(s.get("pdf_recurse", False)))
        self.rename_edit.setText(str(s.get("pdf_rename", "{name}_nexus")))

    def preset(self):
        return self.preset_map.get(self.preset_combo.currentText(), "smart")

    def collect_settings(self):
        s = core.load_settings()
        s.update({
            "pdf_preset_key": self.preset(), "pdf_dpi": self.dpi_slider.value(), "pdf_quality": self.q_slider.value(),
            "pdf_gray": self.gray_toggle.isChecked(), "pdf_multi": self.multi_toggle.isChecked(),
            "pdf_move": self.move_toggle.isChecked(), "pdf_recurse": self.recurse_toggle.isChecked(),
            "pdf_outdir": self._outdir(), "pdf_workers": self.workers_setting(),
            "pdf_target_mb": self.target_edit.text(), "pdf_rename": self.rename_edit.text(),
        })
        return s

    def preview_payload(self, path):
        return "pdf", {"input": path, "preset": self.preset(), "dpi": self.dpi_slider.value(),
                       "quality": self.q_slider.value(), "gray": self.gray_toggle.isChecked(),
                       "target_bytes": self.target_bytes()}

    def output_extension(self, path):
        return ".pdf"

    def start(self):
        if not self._can_begin():
            return
        if not self.files:
            self.show_toast(t(self.EMPTY_KEY), "warn")
            return
        preset, dpi, quality = self.preset(), self.dpi_slider.value(), self.q_slider.value()
        gray, multi = self.gray_toggle.isChecked(), self.multi_toggle.isChecked()
        workers = core.effective_workers(self.workers_setting(), 8, len(self.files)) if multi else 1
        target_bytes = self.target_bytes()
        pages_workers = core.effective_workers(self.workers_setting(), 8, 8) if multi else 1
        queue_ = self.msg_queue

        def single(inp, out, put_prog):
            queue_.put(("log", f"{os.path.basename(inp)} — {t('single_pdf_note')}"))
            result = core.nexus_workers.run_pdf(inp, out, preset, dpi, quality, gray,
                                                progress=lambda f: put_prog(f, f"{int(f * 100)}%"),
                                                threads=pages_workers, target_bytes=target_bytes)
            return result, out

        def serial(i, o, pcb):
            cb = (lambda f: pcb(f, f"{int(f * 100)}%")) if pcb else None
            return core.nexus_workers.run_pdf(i, o, preset, dpi, quality, gray, progress=cb, target_bytes=target_bytes)

        self.launch_batch(ext_fn=lambda inp: ".pdf", serial_fn=serial, workers=workers, mode="PDF", single_fn=single)

    def merge_pdfs(self):
        if not self._can_begin():
            return
        if not self.files:
            self.show_toast(t("no_files"), "warn")
            return
        out = self.save_file_dialog(t("merge_pdf"), "merged.pdf")
        if not out:
            return
        self.is_running = True
        self.ui_running(True)
        files = list(self.files)
        q = self.msg_queue
        self._log(t("merge_pdf") + "…")

        def work():
            try:
                ok, msg, added, skipped = core.merge_pdfs(files, out, progress_cb=lambda i, n: q.put(
                    ("progress", i / max(1, n), f"{i}/{n}")))
                if ok:
                    core.add_history({"time": datetime.now().strftime("%d.%m %H:%M"), "mode": "PDF merge",
                                      "count": added, "saved_mb": 0, "folder": os.path.dirname(out),
                                      "names": [os.path.basename(out)] + [os.path.basename(x) for x in files[:4]]})
                    text = f"{t('pdf_created')} {os.path.basename(out)}"
                    if skipped:
                        text += f"  ·  ✗ {t('skipped_n').format(n=skipped)}"
                    q.put(("toast", text, "warn" if skipped else "ok", os.path.dirname(out)))
                else:
                    q.put(("toast", core.tr_msg(msg), "err", None))
            finally:
                q.put(("op_end", None))
        self._start_task(work)


class ImageSection(FileSection):
    EXTS = core.IMAGE_EXTS
    EMPTY_KEY = "add_photos"
    MODE = "Photo"
    THUMBS = True
    FILE_FILTER = ext_filter("Images", core.IMAGE_EXTS)
    WORKERS_KEY = "img_workers"
    FILES_LABEL = "photo_files"
    START_LABEL = "compress_selected_photo"
    SORT_KEY = "img_sort"
    PREVIEW = True
    EXTRA = ("merge_pdf", "to_pdf")
    MORE_SUMMARY = "more_img"

    def __init__(self, app):
        self._applying = True
        super().__init__(app, t("photo"))
        if core.HAS_HEIF:
            self.set_badge("HEIC / HEIF")

    def build_settings(self, card, more):
        self.img_presets = {t(k): (k, ms, q) for k, ms, q in core.IMG_PRESETS}
        self.img_presets[t("custom_params")] = ("custom", -1, -1)
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(list(self.img_presets))
        self.preset_combo.setMinimumWidth(280)
        self.preset_combo.textActivated.connect(self._on_preset)
        self.smart_toggle = w.ToggleSwitch(t("smart_photo"), True)
        card.addLayout(self.row(w.label(t("ready_profile"), "strong"), self.preset_combo, None, self.smart_toggle,
                                stretch=False))
        self.q_slider, self.q_label = slider(40, 92, 75, 150)
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItems(["JPEG", "WEBP", "PNG"])
        self.max_edit = QLineEdit("1200")
        self.max_edit.setFixedWidth(80)
        more.addLayout(self.row(t("photo_quality"), self.q_slider, self.q_label, 14, t("format"), self.fmt_combo, 14,
                                t("max_side"), self.max_edit, w.label(t("no_resize"), "tertiary")))
        self.build_common_more(more, template_key="img_rename", target_kind="img", effort=True, outdir_key="img_outdir")
        self.q_slider.valueChanged.connect(self._mark_custom)
        self.max_edit.textChanged.connect(self._mark_custom)

    def _mark_custom(self, *_):
        if self._applying:
            return
        val = self.img_presets.get(self.preset_combo.currentText())
        if not val or val[0] == "custom":
            return
        if val[1] == safe_int(self.max_edit.text(), -1) and val[2] == self.q_slider.value():
            return
        self.preset_combo.setCurrentText(t("custom_params"))

    def _on_preset(self, choice):
        val = self.img_presets.get(choice)
        if not val or val[1] == -1:
            self.more.set_expanded(True)
            return
        _key, max_side, quality = val
        self._applying = True
        try:
            self.max_edit.setText(str(max_side))
            self.q_slider.setValue(quality)
        finally:
            self._applying = False

    def apply_settings(self):
        self._applying = True
        s = self.settings
        self.q_slider.setValue(safe_int(s.get("img_quality"), 78, 20, 100))
        self.max_edit.setText(str(safe_int(s.get("img_max_side"), 0, 0, 20000)))
        self.fmt_combo.setCurrentText(s.get("img_format", "JPEG"))
        self.multi_toggle.setChecked(bool(s.get("img_multi", True)))
        self.move_toggle.setChecked(bool(s.get("img_move", True)))
        self.smart_toggle.setChecked(bool(s.get("img_smart", True)))
        self.recurse_toggle.setChecked(bool(s.get("img_recurse", False)))
        self.rename_edit.setText(str(s.get("img_rename", "{name}_nexus")))
        key = s.get("img_preset_key") or ""
        label = next((lb for lb, v in self.img_presets.items() if v[0] == key), None)
        if not label:
            q, ms = self.q_slider.value(), safe_int(self.max_edit.text(), 0)
            label = next((lb for lb, v in self.img_presets.items() if v[1] == ms and v[2] == q), t("custom_params"))
        self.preset_combo.setCurrentText(label)
        self._applying = False

    def collect_settings(self):
        s = core.load_settings()
        val = self.img_presets.get(self.preset_combo.currentText())
        s.update({
            "img_preset_key": val[0] if val else "", "img_quality": self.q_slider.value(),
            "img_max_side": safe_int(self.max_edit.text(), 0, 0, 20000), "img_format": self.fmt_combo.currentText(),
            "img_multi": self.multi_toggle.isChecked(), "img_move": self.move_toggle.isChecked(),
            "img_smart": self.smart_toggle.isChecked(), "img_recurse": self.recurse_toggle.isChecked(),
            "img_outdir": self._outdir(), "img_workers": self.workers_setting(),
            "img_target_mb": self.target_edit.text(), "img_effort": self.effort(), "img_rename": self.rename_edit.text(),
        })
        return s

    def preview_payload(self, path):
        return "image", {"input": path, "format": self.fmt_combo.currentText(), "quality": self.q_slider.value(),
                         "max_side": safe_int(self.max_edit.text(), 0, 0, 20000), "smart": self.smart_toggle.isChecked(),
                         "effort": self.effort(), "target_bytes": self.target_bytes()}

    def output_extension(self, path):
        fmt = self.fmt_combo.currentText().lower()
        return ".jpg" if fmt == "jpeg" else f".{fmt}"

    def start(self):
        if not self._can_begin():
            return
        if not self.files:
            self.show_toast(t(self.EMPTY_KEY), "warn")
            return
        quality, max_side = self.q_slider.value(), safe_int(self.max_edit.text(), 0, 0, 20000)
        fmt, smart, multi = self.fmt_combo.currentText(), self.smart_toggle.isChecked(), self.multi_toggle.isChecked()
        workers = core.effective_workers(self.workers_setting(), 12, len(self.files)) if multi else 1
        effort, target_bytes = self.effort(), self.target_bytes()
        ext = self.output_extension(None)
        self.launch_batch(ext_fn=lambda inp: ext, workers=workers, mode="Photo",
                          serial_fn=lambda i, o, pcb: core.process_image(i, o, quality, max_side, fmt, smart,
                                                                         effort, target_bytes))

    def to_pdf(self):
        if not self._can_begin():
            return
        if not self.files:
            self.show_toast(t("no_files"), "warn")
            return
        out = self.save_file_dialog(t("merge_pdf"), "photos.pdf")
        if not out:
            return
        self.is_running = True
        self.ui_running(True)
        files = list(self.files)
        q = self.msg_queue
        self._log("→ PDF…")

        def work():
            try:
                ok, msg, added, skipped = core.images_to_pdf(files, out, progress_cb=lambda i, n: q.put(
                    ("progress", i / max(1, n), f"{i}/{n}")))
                if ok:
                    core.add_history({"time": datetime.now().strftime("%d.%m %H:%M"), "mode": "IMG→PDF",
                                      "count": added, "saved_mb": 0, "folder": os.path.dirname(out)})
                    text = f"{t('pdf_created')} {os.path.basename(out)}"
                    if skipped:
                        text += f"  ·  ✗ {t('skipped_n').format(n=skipped)}"
                    q.put(("toast", text, "warn" if skipped else "ok", os.path.dirname(out)))
                else:
                    q.put(("toast", core.tr_msg(msg), "err", None))
            finally:
                q.put(("op_end", None))
        self._start_task(work)


def _video_text(ru, en):
    return en if core.LANG == "en" else ru


def _video_format(codec, extension):
    container = "WebM" if extension.lower() == "webm" else extension.upper()
    return f"{codec} · {container}"


class VideoSection(FileSection):
    EXTS = core.VIDEO_EXTS
    EMPTY_KEY = "add_videos"
    MODE = "Video"
    FILE_FILTER = ext_filter("Video", core.VIDEO_EXTS)
    FILES_LABEL = "video_files"
    START_LABEL = "compress_selected_video"
    SORT_KEY = "vid_sort"
    MORE_SUMMARY = "more_vid"

    def __init__(self, app):
        self._applying = True
        self._hardware = {}
        self._probing = False
        self._reported_retries = set()
        super().__init__(app, t("video"))
        self.codec_combo.currentTextChanged.connect(self._refresh_video)
        self.container_combo.currentTextChanged.connect(self._refresh_video)
        self.hw_toggle.toggled.connect(self._refresh_video)
        self._refresh_video()

    def build_settings(self, card, more):
        self.vid_presets = {t(k): (k, codec, crf, preset, h, a) for k, codec, crf, preset, h, a in core.VID_PRESETS}
        self.vid_presets[t("custom_params")] = ("custom", None, None, None, None, None)
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(list(self.vid_presets))
        self.preset_combo.setMinimumWidth(320)
        self.preset_combo.textActivated.connect(self._on_preset)
        self.hw_toggle = w.ToggleSwitch(t("hw_accel"), True)
        card.addLayout(self.row(w.label(t("ready_profile"), "strong"), self.preset_combo, None, self.hw_toggle,
                                stretch=False))
        self.codec_combo = QComboBox()
        self.codec_combo.addItems(["H.264", "H.265", "VP9", "AV1"])
        self.container_combo = QComboBox()
        self.container_combo.addItems(["MP4", "MKV", "WebM", "AVI"])
        self.crf_slider, self.crf_label = slider(16, 34, 24, 130)
        more.addLayout(self.row(t("codec"), self.codec_combo, 14, t("container"), self.container_combo, 14, "CRF",
                                self.crf_slider, self.crf_label))
        self.speed_combo = QComboBox()
        self.speed_combo.addItems(["ultrafast", "fast", "medium", "slow", "veryslow"])
        self.height_edit = QLineEdit("0")
        self.height_edit.setFixedWidth(70)
        self.audio_edit = QLineEdit("128")
        self.audio_edit.setFixedWidth(70)
        more.addLayout(self.row(t("encode_speed"), self.speed_combo, 14, t("max_height"), self.height_edit, 14,
                                t("audio_kbps"), self.audio_edit))
        self.video_hint = w.label("", "tertiary", wrap=True)
        more.addWidget(self.video_hint)
        self.build_common_more(more, template_key="vid_rename", workers=False, outdir_key="vid_outdir")
        self.metadata_toggle = w.ToggleSwitch(t("strip_metadata"), bool(self.settings.get("vid_strip_metadata", True)))
        more.addLayout(self.row(self.metadata_toggle))
        self.codec_combo.currentTextChanged.connect(self._mark_custom)
        self.crf_slider.valueChanged.connect(self._mark_custom)
        self.speed_combo.currentTextChanged.connect(self._mark_custom)
        self.height_edit.textChanged.connect(self._mark_custom)
        self.audio_edit.textChanged.connect(self._mark_custom)

    def _mark_custom(self, *_):
        if self._applying:
            return
        val = self.vid_presets.get(self.preset_combo.currentText())
        if not val or val[1] is None:
            return
        _k, codec, crf, preset, height, audio = val
        current = (self.codec_combo.currentText(), self.crf_slider.value(), self.speed_combo.currentText(),
                   safe_int(self.height_edit.text(), -1), safe_int(self.audio_edit.text(), -1))
        if (codec, crf, preset, height, audio) != current:
            self.preset_combo.setCurrentText(t("custom_params"))

    def _on_preset(self, choice):
        val = self.vid_presets.get(choice)
        if not val or val[1] is None:
            self.more.set_expanded(True)
            return
        _key, codec, crf, preset, height, audio = val
        self._applying = True
        try:
            self.codec_combo.setCurrentText(codec)
            self.crf_slider.setValue(crf)
            self.speed_combo.setCurrentText(preset)
            self.height_edit.setText(str(height))
            self.audio_edit.setText(str(audio))
        finally:
            self._applying = False

    def output_extension(self, path):
        return core.video_out_ext(self.codec_combo.currentText(), self.container_combo.currentText())

    def _detect_ffmpeg(self, codec):
        # Probe only the effective codec. The user may have changed the
        # selection by the time we finish, so tag the reply with that codec.
        encoders = None
        try:
            if core.find_ffmpeg():
                encoders = core.working_hw_encoders(codec)
            else:
                encoders = []
                self.msg_queue.put(("log", "⚠ " + t("ffmpeg_no")))
        except core.ProcessingCancelled:
            pass
        except Exception as error:
            # An optional probe must not finish an unrelated active batch.
            core._log_exc("video encoder probe", error)
            encoders = []
        finally:
            self.msg_queue.put(("video_probe", codec, encoders))

    def _refresh_video(self):
        out, codec = core._resolve_video_out("video", self.codec_combo.currentText(),
                                             self.container_combo.currentText())
        fmt = _video_format(codec, os.path.splitext(out)[1][1:])
        supported = codec in core.HW_PRIORITY
        self.hw_toggle.setEnabled(supported)
        check_hw = supported and self.hw_toggle.isChecked()
        hw = self._hardware.get(codec) if check_hw else []
        if hw is None:
            if not self._probing and not self.is_running and not core.stop_flag.is_set():
                self._probing = True
                self._start_task(self._detect_ffmpeg, args=(codec,), name="video-encoders")
            hint = _video_text("Проверка GPU…", "Checking GPU…") if self._probing else "GPU / CPU"
            speed = not self._probing and codec in ("H.264", "H.265")
        else:
            # The current FFmpeg arguments use the speed preset only for QSV
            # and the x264/x265 software encoders. Preserve the stored choice.
            speed = hw[0].endswith("_qsv") if hw else codec in ("H.264", "H.265")
            if hw:
                hint = _video_text(f"Доступен {hw[0]}", f"{hw[0]} available")
            elif check_hw:
                hint = _video_text("GPU недоступен · CPU", "GPU unavailable · CPU")
            else:
                hint = "CPU"
            if not speed:
                hint += _video_text(" · Скорость задаёт кодировщик", " · Encoder controls speed")
        self.speed_combo.setEnabled(speed)
        self.video_hint.setText(fmt + " · " + hint + _video_text(
            " · Чем ниже CRF, тем выше качество", " · Lower CRF gives higher quality"))
        if not self.is_running:
            self.set_badge(fmt)

    def ui_running(self, on):
        super().ui_running(on)
        if on:
            self._reported_retries.clear()
        else:
            self._refresh_video()

    def ui_section_message(self, item):
        if item[0] == "video_probe":
            _, codec, encoders = item
            self._probing = False
            if encoders is not None:
                self._hardware[codec] = encoders
            self._refresh_video()
        elif item[0] == "video_encoder":
            _, path, codec, extension, device, name, previous = item
            fmt = _video_format(codec, extension)
            encoder = f"{device} · {name}"
            self.set_badge(fmt)
            self.list.model_.update_info(path, right=encoder, right_accent=True, encoder=f"{fmt} · {encoder}")
            self._log(f"{os.path.basename(path)} · {fmt} · {encoder}")
            # A failed second GPU can still fall back to the CPU. Announce
            # each device transition once, even in a long batch.
            if previous and device not in self._reported_retries:
                self._reported_retries.add(device)
                self.show_toast(_video_text(f"Ошибка {previous}. Повтор через {encoder}",
                                            f"{previous} failed. Retrying with {encoder}"), "warn")
        else:
            super().ui_section_message(item)

    def ui_row_state(self, path, state, data=None):
        row = self.list.model_.info.get(path)
        if row and state not in ("prog", "done", "warn"):
            row.update(right="", right_accent=False)
            if state in ("queued", "run"):
                row.pop("encoder", None)
        super().ui_row_state(path, state, data)

    def apply_settings(self):
        self._applying = True
        s = self.settings
        self.codec_combo.setCurrentText(s.get("vid_codec", "H.264"))
        self.container_combo.setCurrentText(s.get("vid_container", "MP4"))
        self.crf_slider.setValue(safe_int(s.get("vid_crf"), 24, 14, 40))
        self.speed_combo.setCurrentText(s.get("vid_preset", "medium"))
        self.height_edit.setText(str(safe_int(s.get("vid_height"), 0, 0, 8700)))
        self.audio_edit.setText(str(safe_int(s.get("vid_audio"), 128, 0, 320)))
        self.multi_toggle.setChecked(bool(s.get("vid_multi", True)))
        self.move_toggle.setChecked(bool(s.get("vid_move", True)))
        self.hw_toggle.setChecked(bool(s.get("vid_hw", True)))
        self.recurse_toggle.setChecked(bool(s.get("vid_recurse", False)))
        self.rename_edit.setText(str(s.get("vid_rename", "{name}_nexus")))
        key = s.get("vid_profile_key") or ""
        label = next((lb for lb, v in self.vid_presets.items() if v[0] == key), None)
        if not label:
            label = next((lb for lb, v in self.vid_presets.items()
                          if v[1] == self.codec_combo.currentText() and v[2] == self.crf_slider.value()),
                         t("custom_params"))
        self.preset_combo.setCurrentText(label)
        self._applying = False

    def collect_settings(self):
        s = core.load_settings()
        val = self.vid_presets.get(self.preset_combo.currentText())
        s.update({
            "vid_profile_key": val[0] if val else "", "vid_codec": self.codec_combo.currentText(),
            "vid_container": self.container_combo.currentText(), "vid_crf": self.crf_slider.value(),
            "vid_preset": self.speed_combo.currentText(),
            "vid_height": safe_int(self.height_edit.text(), 0, 0, 8700),
            "vid_audio": safe_int(self.audio_edit.text(), 128, 0, 320), "vid_multi": self.multi_toggle.isChecked(),
            "vid_move": self.move_toggle.isChecked(), "vid_hw": self.hw_toggle.isChecked(),
            "vid_strip_metadata": self.metadata_toggle.isChecked(), "vid_recurse": self.recurse_toggle.isChecked(),
            "vid_outdir": self._outdir(), "vid_rename": self.rename_edit.text(),
        })
        return s

    def start(self):
        if not self._can_begin():
            return
        if not self.files:
            self.show_toast(t(self.EMPTY_KEY), "warn")
            return
        if not core.find_ffmpeg():
            self.show_toast(t("ffmpeg_missing"), "err", timeout=10000)
            return
        codec, container = self.codec_combo.currentText(), self.container_combo.currentText()
        crf, preset = self.crf_slider.value(), self.speed_combo.currentText()
        height = safe_int(self.height_edit.text(), 0, 0, 8700)
        audio = safe_int(self.audio_edit.text(), 128, 0, 320)
        use_hw = self.hw_toggle.isChecked() and self.hw_toggle.isEnabled()
        strip = self.metadata_toggle.isChecked()
        workers = min(2, len(self.files)) if self.multi_toggle.isChecked() else 1
        ext = self.output_extension(None)
        queue_ = self.msg_queue

        def encode(inp, out, put_prog):
            return core.process_video(
                inp, out, codec, crf, preset, height, audio, container, use_hw,
                progress_cb=put_prog, strip_metadata=strip,
                encoder_cb=lambda *args: queue_.put(("video_encoder", inp, *args)))

        def single(inp, out, put_prog):
            queue_.put(("log", t("encoding_one") + os.path.basename(inp)))
            return encode(inp, out, put_prog), out

        self.launch_batch(ext_fn=lambda inp: ext, workers=workers, mode="Video", single_fn=single,
                          serial_fn=encode)
