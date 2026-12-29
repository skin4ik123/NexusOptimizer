"""Every user setting, driven through the real Qt window, with checks on the files
it produces: PDF profiles and custom DPI/quality, grey mode, originals,
output folder, file names, subfolders, target size, workers, sorting, merge;
photo profiles, formats, PNG effort, size, smart mode, target size; every
video profile, codec/container pairs, height, metadata, audio, CRF, GPU
fallback; scanner Save PDF with and without compression; themes, language;
and that the settings survive a restart. All inputs are generated.

Run:  python tests/test_settings.py   (headless on Linux, real desktop on Windows)
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RESTART = "--restarted" in sys.argv  # second process: a real restart of the program
root = Path(os.environ["NEXUS_SETTINGS_ROOT"]) if RESTART else Path(tempfile.mkdtemp(prefix="nexus-settings-"))
os.environ.update(APPDATA=str(root / "roaming"), LOCALAPPDATA=str(root / "local"), NEXUS_MULTI="1")
(root / "temp").mkdir(exist_ok=True)
tempfile.tempdir = str(root / "temp")
sys.argv = [sys.argv[0]]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qt_harness as qh  # noqa: E402
import NexusPDFOptimizer as nx  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

fitz = nx.fitz
failed = []
errors = []
_log_exc = nx._log_exc


def _record(where, error=None):
    errors.append(f"{where}: {error!r}")
    _log_exc(where, error)


nx._log_exc = _record


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + ("" if condition else f"  [{detail}]"), flush=True)
    if not condition:
        failed.append(name)


if RESTART:
    app, window = qh.start(nx)
    pdf = qh.section(app, window, "pdf")
    got = (pdf.preset(), pdf.dpi_slider.value(), pdf.q_slider.value(), pdf.gray_toggle.isChecked(),
           pdf.move_toggle.isChecked(), pdf.rename_edit.text(), pdf.target_edit.text(), pdf.outdir_edit.text(),
           pdf.workers_combo.currentText())
    check("pdf settings restored", got == ("custom", 111, 66, True, False, "{name}_p", "2.5", str(root), "4"), got)
    img = qh.section(app, window, "img")
    got = (img.q_slider.value(), img.max_edit.text(), img.fmt_combo.currentText(), img.smart_toggle.isChecked(),
           img.effort(), img.rename_edit.text())
    check("photo settings restored (empty template too)", got == (61, "1500", "WEBP", False, "smallest", ""), got)
    vid = qh.section(app, window, "vid")
    got = (vid.codec_combo.currentText(), vid.crf_slider.value(), vid.height_edit.text(), vid.metadata_toggle.isChecked())
    check("video settings restored", got == ("H.265", 30, "480", False), got)
    window._close_done = True  # no cleanup: the main run continues with this profile
    window.close()
    sys.exit(1 if failed else 0)

# ---------------------------------------------------------------- inputs
SRC = root / "src"
SRC.mkdir()


def jpeg(img, quality=90):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def text_page(seed=0):
    img = Image.new("L", (2480, 3508), 250)
    draw = ImageDraw.Draw(img)
    for row in range(130):
        for col in range(0, 2400, 37):
            draw.rectangle([col + 10, 40 + row * 26, col + 30 + (row * col + seed) % 9, 49 + row * 26], fill=28)
    return img.filter(ImageFilter.GaussianBlur(0.6))


def colour_page():
    img = Image.effect_noise((620, 877), 60).resize((2480, 3508), Image.Resampling.BICUBIC).convert("RGB")
    img = Image.blend(img, Image.new("RGB", img.size, (230, 222, 205)), 0.6)
    draw = ImageDraw.Draw(img)
    draw.ellipse((1500, 2600, 2200, 3300), outline=(40, 60, 190), width=18)  # a blue stamp
    for row in range(60):
        draw.rectangle([150, 200 + row * 30, 150 + (row * 37) % 1900 + 200, 212 + row * 30], fill=(30, 30, 40))
    return img


def photo(seed, size=(3000, 2000)):
    img = Image.effect_noise((size[0] // 10, size[1] // 10), 70 + seed).resize(size, Image.Resampling.BICUBIC).convert("RGB")
    draw = ImageDraw.Draw(img)
    for k in range(25):
        x, y = (k * 397 + seed * 101) % size[0], (k * 211) % size[1]
        draw.ellipse((x, y, x + 500, y + 350), fill=((k * 40) % 255, (k * 90) % 255, 160))
    return img.filter(ImageFilter.GaussianBlur(1.5))


def pdf_from_pages(path, pages, quality=88):
    with fitz.open() as doc:
        for img in pages:
            page = doc.new_page(width=595, height=842)
            page.insert_image(page.rect, stream=jpeg(img, quality))
        doc.save(path)
    return str(path)


scan_text = pdf_from_pages(SRC / "scan_text.pdf", [text_page(0), text_page(3)])
scan_color = pdf_from_pages(SRC / "scan_color.pdf", [colour_page()], 92)
word = str(SRC / "word.pdf")
with fitz.open() as doc:
    font = fitz.Font("cjk")
    for k in range(2):
        page = doc.new_page()
        page.insert_font(fontname="F0", fontbuffer=font.buffer)
        page.insert_text((60, 80), f"Crew list {k} / Судовая роль", fontname="F0", fontsize=14)
        page.insert_image(fitz.Rect(60, 120, 540, 480), stream=jpeg(photo(k, (1800, 1300)), 95))
    doc.save(word, garbage=3, deflate=True)
form = str(SRC / "form.pdf")
with fitz.open() as doc:
    page = doc.new_page()
    page.insert_text((60, 80), "Port form", fontsize=14)
    widget = fitz.Widget()
    widget.field_name, widget.field_type = "vessel", fitz.PDF_WIDGET_TYPE_TEXT
    widget.rect = fitz.Rect(60, 100, 300, 120)
    widget.field_value = "SAMPLE"
    page.add_widget(widget)
    page.insert_image(fitz.Rect(60, 150, 540, 600), stream=jpeg(photo(9, (2200, 2000)), 96))
    doc.save(form)
photos = []
for k in range(2):
    path = SRC / f"photo{k}.jpg"
    photo(k).save(path, quality=95)
    photos.append(str(path))
png = SRC / "shot.png"
shot = Image.new("RGB", (1200, 900), "white")
draw = ImageDraw.Draw(shot)
for i in range(80):
    draw.line((0, i * 11, 1200, i * 8), fill=(i * 3, 90, 200 - i * 2), width=2)
shot.save(png, compress_level=1)


def copies(files, tag):
    folder = Path(tempfile.mkdtemp(prefix=tag + "-", dir=root))
    return folder, [shutil.copy(f, folder) for f in files]


def images_of(path):
    with fitz.open(path) as doc:
        return [{"filter": doc.xref_get_key(x[0], "Filter")[1], "w": int(doc.xref_get_key(x[0], "Width")[1]),
                 "cs": doc.xref_get_key(x[0], "ColorSpace")[1], "len": len(doc.xref_stream_raw(x[0]) or b"")}
                for page in doc for x in page.get_images(full=True)]


# ---------------------------------------------------------------- window
settings = nx.load_settings()
settings.update(sound=False, scan_open_folder=False, last_section="pdf")
nx.save_settings(settings)
app, window = qh.start(nx)


def pump(condition, timeout=600):
    return qh.pump(app, condition, timeout)


def section(name):
    return qh.section(app, window, name)


def run(sec, paths, timeout=900):
    sec.clear_files()
    sec.add_paths([str(p) for p in paths])
    sec.start()
    done = pump(lambda: not sec.is_running, timeout)
    pump(lambda: False, 0.3)
    return done, {p: sec._states.get(p) for p in sec.files}


try:
    # ------------------------------------------------------------ PDF
    sec = section("pdf")
    inv = {v: k for k, v in sec.preset_map.items()}
    sizes = {}
    for key in ("smart", "aggressive", "max", "balanced", "quality", "structure", "images", "custom"):
        sec.preset_combo.setCurrentText(inv[key])
        _d, files = copies([scan_text, scan_color, word], "pdf-" + key)
        ok, states = run(sec, files)
        check(f"pdf profile {key}: every file processed", ok and all(v in ("done", "warn", "unchanged") for v in states.values()), states)
        outs = {Path(p).name.split("_nexus")[0].split(".pdf")[0]: p for p in sec.files}
        if os.path.isfile(outs.get("scan_color", "")):
            sizes[key] = os.path.getsize(outs["scan_color"])
        if os.path.isfile(outs.get("scan_text", "")) and nx.HAS_G4:
            filters = {i["filter"] for i in images_of(outs["scan_text"])}
            if key in ("quality", "structure"):
                check(f"pdf profile {key}: text scan keeps grey levels", "/CCITTFaxDecode" not in filters, filters)
            elif key in ("smart", "balanced", "aggressive", "images"):
                check(f"pdf profile {key}: text scan becomes 1-bit", filters == {"/CCITTFaxDecode"}, filters)
        if key == "structure" and os.path.isfile(outs.get("scan_color", "")):
            check("pdf profile structure: images untouched",
                  [i["len"] for i in images_of(scan_color)] == [i["len"] for i in images_of(outs["scan_color"])])
    check("pdf profiles order: max <= aggressive <= balanced <= quality",
          sizes.get("max", 0) <= sizes.get("aggressive", 0) <= sizes.get("balanced", 0) <= sizes.get("quality", 1 << 40), sizes)
    sec.preset_combo.setCurrentText(inv["custom"])
    widths = {}
    for dpi in (80, 200):
        sec.dpi_slider.setValue(dpi)
        sec.q_slider.setValue(60)
        _d, files = copies([scan_color], f"pdf-dpi{dpi}")
        ok, _s = run(sec, files)
        widths[dpi] = images_of(sec.files[0])[0]["w"] if ok else 0
    inches = 595 / 72
    check("pdf custom DPI sets the image density", abs(widths[80] / inches - 80) < 12 and abs(widths[200] / inches - 200) < 25, widths)
    sec.dpi_slider.setValue(130)
    sec.q_slider.setValue(85)
    _d, files = copies([scan_text], "pdf-q85")
    run(sec, files)
    check("pdf custom quality 85 keeps grey levels", "/CCITTFaxDecode" not in {i["filter"] for i in images_of(sec.files[0])})
    sec.preset_combo.setCurrentText(inv["smart"])
    sec.gray_toggle.setChecked(True)
    _d, files = copies([scan_color], "pdf-grey")
    ok, states = run(sec, files)
    spaces = {i["cs"] for i in images_of(sec.files[0])}
    check("pdf grey mode makes a colour scan grey", ok and spaces == {"/DeviceGray"}, (states, spaces))
    sec.gray_toggle.setChecked(False)
    folder, files = copies([scan_color], "pdf-move")
    sec.move_toggle.setChecked(True)
    run(sec, files)
    check("pdf originals moved to original/", (folder / "original" / "scan_color.pdf").is_file() and not Path(files[0]).exists(), os.listdir(folder))
    folder, files = copies([scan_color], "pdf-keep")
    sec.move_toggle.setChecked(False)
    run(sec, files)
    check("pdf originals renamed _original_ when not moved", (folder / "_original_scan_color.pdf").is_file(), os.listdir(folder))
    sec.move_toggle.setChecked(True)
    folder, files = copies([scan_color], "pdf-outdir")
    outdir = Path(tempfile.mkdtemp(prefix="out-", dir=root))
    sec.outdir_edit.setText(str(outdir))
    run(sec, files)
    check("pdf output folder: result there, source untouched", Path(files[0]).is_file() and len(os.listdir(outdir)) == 1, os.listdir(outdir))
    sec.outdir_edit.setText("")
    folder, files = copies([scan_color], "pdf-rename")
    sec.rename_edit.setText("{name}_x_{date}")
    run(sec, files)
    check("pdf file name template", any(re.fullmatch(r"scan_color_x_\d{8}\.pdf", n) for n in os.listdir(folder)), os.listdir(folder))
    folder, files = copies([scan_color], "pdf-samename")
    sec.rename_edit.setText("")
    run(sec, files)
    check("pdf empty template keeps the name", (folder / "scan_color.pdf").is_file() and (folder / "original" / "scan_color.pdf").is_file(), os.listdir(folder))
    sec.rename_edit.setText("{name}_nexus")
    folder = Path(tempfile.mkdtemp(prefix="pdf-recurse-", dir=root))
    (folder / "sub").mkdir()
    shutil.copy(scan_color, folder)
    shutil.copy(word, folder / "sub")
    for flag in (False, True):
        sec.recurse_toggle.setChecked(flag)
        sec.clear_files()
        sec.add_paths([str(folder)])
        assert pump(lambda: not sec.is_running, 15), "directory import timed out"
        check(f"pdf include subfolders = {flag}", len(sec.files) == (2 if flag else 1), sec.files)
    sec.recurse_toggle.setChecked(False)
    _d, files = copies([scan_color], "pdf-target")
    sec.target_edit.setText("0.15")
    ok, states = run(sec, files)
    size = os.path.getsize(sec.files[0])
    check("pdf target size met or reported", ok and (size <= 0.15 * 1048576 or states[sec.files[0]] == "warn"), (size, states))
    sec.target_edit.setText("0")
    for multi, workers in ((False, nx.t("auto")), (True, "2")):
        sec.multi_toggle.setChecked(multi)
        sec.workers_combo.setCurrentText(workers)
        _d, files = copies([scan_text, scan_color], f"pdf-multi{multi}")
        ok, states = run(sec, files)
        check(f"pdf all cores = {multi}, workers {workers}", ok and all(v == "done" for v in states.values()), states)
    sec.multi_toggle.setChecked(True)
    sec.workers_combo.setCurrentText(nx.t("auto"))
    _d, files = copies([scan_text, scan_color, word], "pdf-sort")
    sec.clear_files()
    sec.add_paths(files)
    for mode, key in (("name", lambda p: Path(p).name.lower()), ("size", lambda p: -os.path.getsize(p)), ("added", None)):
        sec.sort_combo.setCurrentText(next(k for k, v in sec._sort_labels.items() if v == mode))
        expect = sorted(files, key=key) if key else files
        check(f"pdf sort by {mode}", sec.list.model_.paths == expect and sec.files == expect, sec.list.model_.paths)
    _d, files = copies([form, word], "pdf-fonts")
    ok, states = run(sec, files)
    form_out, word_out = sec.files
    check("pdf fonts subset in a Word-like PDF", ok and os.path.getsize(word_out) < os.path.getsize(word) * 0.3, (states, os.path.getsize(word_out)))
    with fitz.open(form_out) as doc:
        values = [w.field_value for w in doc[0].widgets()]
    check("pdf form keeps its field", values == ["SAMPLE"], values)
    merged = root / "merged.pdf"
    sec.save_file_dialog = lambda title, name: str(merged)
    sec.clear_files()
    sec.add_paths([scan_text, word])
    sec.merge_pdfs()
    pump(lambda: not sec.is_running and merged.exists(), 120)
    with fitz.open(merged) as doc:
        check("pdf merge", doc.page_count == 4, doc.page_count)
    sec.preset_combo.setCurrentText(inv["custom"])
    sec.dpi_slider.setValue(111)
    sec.q_slider.setValue(66)
    sec.gray_toggle.setChecked(True)
    sec.move_toggle.setChecked(False)
    sec.rename_edit.setText("{name}_p")
    sec.target_edit.setText("2.5")
    sec.outdir_edit.setText(str(root))
    sec.workers_combo.setCurrentText("4")
    nx.save_settings(sec.collect_settings())

    # ------------------------------------------------------------ photos
    sec = section("img")
    for label, (key, side, quality) in sec.img_presets.items():
        if key == "custom":
            continue
        sec.preset_combo.setCurrentText(label)
        sec._on_preset(label)
        _d, files = copies(photos, "img-" + key)
        ok, states = run(sec, files)
        dims = [Image.open(p).size for p in sec.files]
        fits = all(max(d) <= side for d in dims) if side else all(max(d) == 3000 for d in dims)
        check(f"photo profile {key}", ok and fits and sec.q_slider.value() == quality and all(v == "done" for v in states.values()), (states, dims))
    for fmt, ext in (("WEBP", ".webp"), ("PNG", ".png"), ("JPEG", ".jpg")):
        sec.fmt_combo.setCurrentText(fmt)
        _d, files = copies(photos[:1], "img-" + fmt)
        ok, states = run(sec, files)
        check(f"photo format {fmt}", ok and sec.files[0].endswith(ext) and Image.open(sec.files[0]).format == fmt, sec.files)
    sec.fmt_combo.setCurrentText("PNG")
    png_sizes = {}
    for effort in ("fast", "balanced", "smallest"):
        sec.effort_combo.setCurrentText(next(k for k, v in sec._effort_map.items() if v == effort))
        _d, files = copies([png], "img-effort-" + effort)
        ok, _s = run(sec, files)
        png_sizes[effort] = os.path.getsize(sec.files[0]) if ok else 1 << 40
    if nx.HAS_OXIPNG:
        check("photo PNG: Balanced/Maximum smaller than Fast", png_sizes["balanced"] < png_sizes["fast"] and png_sizes["smallest"] <= png_sizes["balanced"] * 1.02, png_sizes)
    sec.effort_combo.setCurrentText(next(k for k, v in sec._effort_map.items() if v == "balanced"))
    sec.fmt_combo.setCurrentText("JPEG")
    sec.preset_combo.setCurrentText(nx.t("custom_params"))
    sec.max_edit.setText("800")
    sec.q_slider.setValue(70)
    _d, files = copies(photos[:1], "img-800")
    run(sec, files)
    check("photo custom longest side", max(Image.open(sec.files[0]).size) == 800, Image.open(sec.files[0]).size)
    for smart in (False, True):
        sec.smart_toggle.setChecked(smart)
        _d, files = copies(photos[:1], f"img-smart{smart}")
        ok, states = run(sec, files)
        check(f"photo smart = {smart}", ok and states[sec.files[0]] == "done", states)
    sec.max_edit.setText("1600")
    _d, files = copies(photos[:1], "img-target")
    sec.target_edit.setText("0.1")
    ok, states = run(sec, files)
    size = os.path.getsize(sec.files[0])
    check("photo target size met or reported", ok and (size <= 0.1 * 1048576 or states[sec.files[0]] == "warn"), (size, states))
    sec.target_edit.setText("0")
    folder, files = copies(photos[:1], "img-keep")
    sec.move_toggle.setChecked(False)
    run(sec, files)
    check("photo originals renamed when not moved", (folder / "_original_photo0.jpg").is_file(), os.listdir(folder))
    sec.move_toggle.setChecked(True)
    sec.q_slider.setValue(61)
    sec.max_edit.setText("1500")
    sec.fmt_combo.setCurrentText("WEBP")
    sec.effort_combo.setCurrentText(next(k for k, v in sec._effort_map.items() if v == "smallest"))
    sec.smart_toggle.setChecked(False)
    sec.rename_edit.setText("")  # keep the original name: an empty template is a choice
    nx.save_settings(sec.collect_settings())
    check("photo settings leave the PDF file name template alone", nx.load_settings().get("pdf_rename") == "{name}_p",
          nx.load_settings().get("pdf_rename"))

    # ------------------------------------------------------------ video
    import imageio_ffmpeg
    clip = str(SRC / "clip.mp4")
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
                    "-f", "lavfi", "-i", "sine=f=440", "-t", "2", "-c:v", "libx264", "-crf", "14", "-c:a", "aac",
                    "-metadata", "title=Private title", "-shortest", clip], check=True)

    def video_info(path):
        err = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True).stderr
        video = re.search(r"Video: (\w+).*?, (\d{2,5})x(\d{2,5})", err)
        audio = re.search(r"Audio: (\w+)", err)
        return {"codec": video.group(1) if video else None, "h": int(video.group(3)) if video else 0,
                "audio": audio.group(1) if audio else None, "title": bool(re.search(r"^\s+title\s+:", err, re.M))}

    sec = section("vid")
    names = {"H.264": "h264", "H.265": "hevc", "VP9": "vp9", "AV1": "av1"}
    for label, (key, codec, crf, preset, height, audio) in sec.vid_presets.items():
        if key == "custom":
            continue
        sec.preset_combo.setCurrentText(label)
        sec._on_preset(label)
        _d, files = copies([clip], "vid-" + key)
        ok, states = run(sec, files)
        info = video_info(sec.files[0]) if os.path.isfile(sec.files[0]) else {}
        check(f"video profile {key}", ok and info.get("codec") == names[codec] and (not height or info["h"] <= height)
              and states[sec.files[0]] in ("done", "warn"), (states, info))
    sec.preset_combo.setCurrentText(nx.t("custom_params"))
    for codec, container, expect in (("H.264", "MP4", "h264"), ("H.265", "MKV", "hevc"), ("VP9", "WebM", "vp9"),
                                     ("AV1", "WebM", "av1"), ("H.264", "AVI", "h264"), ("H.265", "AVI", "h264"),
                                     ("H.264", "WebM", "vp9")):
        sec.codec_combo.setCurrentText(codec)
        sec.container_combo.setCurrentText(container)
        _d, files = copies([clip], f"vid-{codec}-{container}")
        ok, states = run(sec, files)
        info = video_info(sec.files[0]) if os.path.isfile(sec.files[0]) else {}
        check(f"video {codec} in {container}", ok and info.get("codec") == expect and sec.files[0].lower().endswith("." + container.lower()), (states, info))
    sec.codec_combo.setCurrentText("H.264")
    sec.container_combo.setCurrentText("MP4")
    sec.height_edit.setText("360")
    _d, files = copies([clip], "vid-360")
    run(sec, files)
    check("video max height", video_info(sec.files[0])["h"] == 360)
    sec.height_edit.setText("0")
    for strip in (True, False):
        sec.metadata_toggle.setChecked(strip)
        _d, files = copies([clip], f"vid-meta{strip}")
        run(sec, files)
        check(f"video strip metadata = {strip}", video_info(sec.files[0])["title"] == (not strip))
    sec.metadata_toggle.setChecked(True)
    sec.audio_edit.setText("0")
    _d, files = copies([clip], "vid-mute")
    ok, states = run(sec, files)
    check("video audio 0 kbps removes the sound", ok and video_info(sec.files[0])["audio"] is None, video_info(sec.files[0]))
    sec.audio_edit.setText("128")
    crf_sizes = {}
    for crf in (18, 38):
        sec.crf_slider.setValue(crf)
        _d, files = copies([clip], f"vid-crf{crf}")
        run(sec, files)
        crf_sizes[crf] = os.path.getsize(sec.files[0])
    check("video CRF changes the size", crf_sizes[38] < crf_sizes[18], crf_sizes)
    sec.crf_slider.setValue(24)
    sec.hw_toggle.setChecked(True)
    _d, files = copies([clip], "vid-gpu")
    ok, states = run(sec, files)
    check("video GPU setting works with or without a GPU", ok and states[sec.files[0]] == "done", states)
    sec.codec_combo.setCurrentText("H.265")
    sec.crf_slider.setValue(30)
    sec.height_edit.setText("480")
    sec.metadata_toggle.setChecked(False)
    nx.save_settings(sec.collect_settings())

    # ------------------------------------------------------------ scanner (imported pages)
    sec = section("scan")
    page_files = []
    for k in range(2):
        path = SRC / f"page{k}.jpg"
        text_page(k).save(path, quality=90, dpi=(300, 300))
        page_files.append(str(path))
    out_folder = Path(tempfile.mkdtemp(prefix="scan-out-", dir=root))
    sec.folder_edit.setText(str(out_folder))
    inv = {v: k for k, v in sec._scan_preset_map.items()}
    for compress, preset in ((False, "smart"), (True, "smart"), (True, "quality")):
        sec.compress_toggle.setChecked(compress)
        sec.preset_combo.setCurrentText(inv[preset])
        sec._on_pdf_preset(inv[preset])
        before = set(os.listdir(out_folder))
        sec.add_paths(page_files)
        pump(lambda: len(sec.grid.model().thumbs) >= len(sec.pages), 60)
        sec.save_one_pdf()
        pump(lambda: not sec.is_running, 300)
        new = sorted(set(os.listdir(out_folder)) - before)
        filters = {i["filter"] for i in images_of(out_folder / new[0])} if new else set()
        if not compress:
            check("scanner Save PDF without compression keeps the JPEG pages", filters == {"/DCTDecode"}, filters)
        elif preset == "smart" and nx.HAS_G4:
            check("scanner Save PDF, Smart: text pages become 1-bit", filters == {"/CCITTFaxDecode"}, filters)
        elif preset == "quality":
            check("scanner Save PDF, Quality keeps grey levels", filters and "/CCITTFaxDecode" not in filters, filters)
        sec.clear_pages()
    saved_file = nx.SETTINGS_FILE
    nx.SETTINGS_FILE = root / "absent.json"
    try:
        defaults = nx.load_settings()
    finally:
        nx.SETTINGS_FILE = saved_file
    check("scanner custom quality defaults to 68, as in its form", defaults["scan_comp_q"] == 68, defaults["scan_comp_q"])
    legacy = root / "legacy.json"
    legacy.write_text('{"rename_template": "{name}_old"}', encoding="utf-8")
    nx.SETTINGS_FILE = legacy
    try:
        migrated = nx.load_settings()
    finally:
        nx.SETTINGS_FILE = saved_file
    check("3.11 settings: the PDF template carries over", migrated["pdf_rename"] == "{name}_old", migrated["pdf_rename"])

    # ------------------------------------------------------------ settings survive a restart
    restart = subprocess.run([sys.executable, __file__, "--restarted"], capture_output=True, text=True, timeout=300,
                             env={**os.environ, "NEXUS_SETTINGS_ROOT": str(root)})
    for line in restart.stdout.splitlines():
        if line.startswith(("PASS", "FAIL")):
            print(line, flush=True)
    check("restart run finished", restart.returncode == 0, restart.stdout[-800:] + restart.stderr[-800:])

    # ------------------------------------------------------------ themes and language
    from nexus_ui.theme import THEME
    for theme in ("Light", "Dark", "System"):
        before = len(errors)
        THEME.apply(app, theme)
        for name in ("pdf", "img", "vid", "scan", "hist", "settings", "support"):
            section(name)
            pump(lambda: False, 0.2)
        check(f"theme {theme} redraws every section", len(errors) == before, errors[before:])
    page = section("settings")
    for sound in (True, False):
        page.sound_toggle.setChecked(sound)
        pump(lambda: False, 0.1)
        check(f"sound setting saved = {sound}", nx.load_settings().get("sound") is sound)
    page.theme_seg.changed.emit("Dark")
    pump(lambda: False, 0.3)
    check("theme setting saved and applied", nx.load_settings().get("theme") == "Dark" and THEME.palette.dark)
    page.lang_seg.changed.emit("en")
    pump(lambda: False, 1.0)
    check("language switch to English", nx.LANG == "en" and nx.load_settings().get("lang") == "en"
          and section("pdf").title_label.text() == nx.t("pdf"))
    section("settings").lang_seg.changed.emit("ru")
    pump(lambda: False, 1.0)
    check("language switch back to Russian", nx.LANG == "ru" and section("settings").title_label.text() == nx.t("settings"))
    check("settings kept across the language switch", section("pdf").rename_edit.text() == "{name}_p",
          section("pdf").rename_edit.text())
finally:
    try:
        qh.close(app, window)
    except Exception as error:
        check("window closed", False, repr(error))

check("no errors were caught and logged", not errors, errors[:10])
shutil.rmtree(root, ignore_errors=True)
print("ALL OK" if not failed else f"{len(failed)} FAILED", flush=True)
sys.exit(1 if failed else 0)
