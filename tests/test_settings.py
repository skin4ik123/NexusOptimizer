"""Every user setting, driven through the real window, with checks on the files
it produces: PDF profiles and custom DPI/quality, grey mode, originals,
output folder, file names, subfolders, target size, workers, sorting, merge;
photo profiles, formats, PNG effort, size, smart mode, target size; every
video profile, codec/container pairs, height, metadata, audio, CRF, GPU
fallback; scanner Save PDF with and without compression; themes, language;
and that the settings survive a restart. All inputs are generated.

Run:  python tests/test_settings.py   (needs a display; xvfb-run on Linux)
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
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import NexusPDFOptimizer as nx  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

fitz = nx.fitz
failed = []
errors = []
_log_exc = nx._log_exc


def _record(where, error=None):
    # tkdnd 2.9.5 is built for Tcl 8.6; a Python on Tcl 9 runs without it
    if where != "tkdnd init":
        errors.append(f"{where}: {error!r}")
    _log_exc(where, error)


nx._log_exc = _record


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + ("" if condition else f"  [{detail}]"), flush=True)
    if not condition:
        failed.append(name)


if RESTART:
    app = nx.App()
    app.update()
    pdf = (app.show("pdf"), app.current)[1]
    got = (pdf.preset_map[pdf.preset_var.get()], pdf.dpi_var.get(), pdf.q_var.get(), pdf.gray_var.get(),
           pdf.move_var.get(), pdf.rename_var.get(), pdf.target_var.get(), pdf.outdir_var.get(), pdf.workers_var.get())
    check("pdf settings restored", got == ("custom", 111, 66, True, False, "{name}_p", "2.5", str(root), "4"), got)
    img = (app.show("img"), app.current)[1]
    got = (img.q_var.get(), img.max_var.get(), img.fmt_var.get(), img.smart_var.get(),
           img._effort_map.get(img.effort_var.get()), img.rename_var.get())
    check("photo settings restored (empty template too)", got == (61, "1500", "WEBP", False, "smallest", ""), got)
    vid = (app.show("vid"), app.current)[1]
    check("video settings restored", (vid.codec_var.get(), vid.crf_var.get(), vid.height_var.get(), vid.metadata_var.get())
          == ("H.265", 30, "480", False))
    app.destroy()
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
    widget.field_value = "EVORA"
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
app = nx.App()
app.geometry("1000x700+0+0")
app.update()


def pump(condition, timeout=600):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update()
        if condition():
            return True
        time.sleep(0.02)
    return False


def section(name):
    app.show(name)
    return app.current


def run(sec, paths, timeout=900):
    sec._clear()
    sec.add_paths([str(p) for p in paths])
    pump(lambda: not sec._row_backlog, 60)
    sec._start()
    done = pump(lambda: not sec.is_running, timeout)
    pump(lambda: False, 0.3)
    return done, {p: sec._rows[p]["state"] for p in sec.files if p in sec._rows}


try:
    # ------------------------------------------------------------ PDF
    sec = section("pdf")
    inv = {v: k for k, v in sec.preset_map.items()}
    sizes = {}
    for key in ("smart", "aggressive", "max", "balanced", "quality", "structure", "images", "custom"):
        sec.preset_var.set(inv[key])
        sec._preset_change(inv[key])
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
    sec.preset_var.set(inv["custom"])
    sec._preset_change(inv["custom"])
    widths = {}
    for dpi in (80, 200):
        sec.dpi_var.set(dpi)
        sec.q_var.set(60)
        _d, files = copies([scan_color], f"pdf-dpi{dpi}")
        ok, _s = run(sec, files)
        widths[dpi] = images_of(sec.files[0])[0]["w"] if ok else 0
    inches = 595 / 72
    check("pdf custom DPI sets the image density", abs(widths[80] / inches - 80) < 12 and abs(widths[200] / inches - 200) < 25, widths)
    sec.dpi_var.set(130)
    sec.q_var.set(85)
    _d, files = copies([scan_text], "pdf-q85")
    run(sec, files)
    check("pdf custom quality 85 keeps grey levels", "/CCITTFaxDecode" not in {i["filter"] for i in images_of(sec.files[0])})
    sec.preset_var.set(inv["smart"])
    sec._preset_change(inv["smart"])
    sec.gray_var.set(True)
    _d, files = copies([scan_color], "pdf-grey")
    ok, states = run(sec, files)
    spaces = {i["cs"] for i in images_of(sec.files[0])}
    check("pdf grey mode makes a colour scan grey", ok and spaces == {"/DeviceGray"}, (states, spaces))
    sec.gray_var.set(False)
    folder, files = copies([scan_color], "pdf-move")
    sec.move_var.set(True)
    run(sec, files)
    check("pdf originals moved to original/", (folder / "original" / "scan_color.pdf").is_file() and not Path(files[0]).exists(), os.listdir(folder))
    folder, files = copies([scan_color], "pdf-keep")
    sec.move_var.set(False)
    run(sec, files)
    check("pdf originals renamed _original_ when not moved", (folder / "_original_scan_color.pdf").is_file(), os.listdir(folder))
    sec.move_var.set(True)
    folder, files = copies([scan_color], "pdf-outdir")
    outdir = Path(tempfile.mkdtemp(prefix="out-", dir=root))
    sec.outdir_var.set(str(outdir))
    run(sec, files)
    check("pdf output folder: result there, source untouched", Path(files[0]).is_file() and len(os.listdir(outdir)) == 1, os.listdir(outdir))
    sec.outdir_var.set("")
    folder, files = copies([scan_color], "pdf-rename")
    sec.rename_var.set("{name}_x_{date}")
    run(sec, files)
    check("pdf file name template", any(re.fullmatch(r"scan_color_x_\d{8}\.pdf", n) for n in os.listdir(folder)), os.listdir(folder))
    folder, files = copies([scan_color], "pdf-samename")
    sec.rename_var.set("")
    run(sec, files)
    check("pdf empty template keeps the name", (folder / "scan_color.pdf").is_file() and (folder / "original" / "scan_color.pdf").is_file(), os.listdir(folder))
    sec.rename_var.set("{name}_nexus")
    folder = Path(tempfile.mkdtemp(prefix="pdf-recurse-", dir=root))
    (folder / "sub").mkdir()
    shutil.copy(scan_color, folder)
    shutil.copy(word, folder / "sub")
    for flag in (False, True):
        sec.recurse_var.set(flag)
        sec._clear()
        sec.add_paths([str(folder)])
        check(f"pdf include subfolders = {flag}", len(sec.files) == (2 if flag else 1), sec.files)
    sec.recurse_var.set(False)
    _d, files = copies([scan_color], "pdf-target")
    sec.target_var.set("0.15")
    ok, states = run(sec, files)
    size = os.path.getsize(sec.files[0])
    check("pdf target size met or reported", ok and (size <= 0.15 * 1048576 or states[sec.files[0]] == "warn"), (size, states))
    sec.target_var.set("0")
    for multi, workers in ((False, nx.t("auto")), (True, "2")):
        sec.multi_var.set(multi)
        sec.workers_var.set(workers)
        _d, files = copies([scan_text, scan_color], f"pdf-multi{multi}")
        ok, states = run(sec, files)
        check(f"pdf all cores = {multi}, workers {workers}", ok and all(v == "done" for v in states.values()), states)
    sec.multi_var.set(True)
    sec.workers_var.set(nx.t("auto"))
    _d, files = copies([scan_text, scan_color, word], "pdf-sort")
    sec._clear()
    sec.add_paths(files)
    for mode, key in (("name", lambda p: Path(p).name.lower()), ("size", lambda p: -os.path.getsize(p)), ("added", None)):
        sec._sort_var.set(next(k for k, v in sec._sort_labels.items() if v == mode))
        sec._on_sort()
        expect = [str(sec._rows[p]["frame"]) for p in (sorted(files, key=key) if key else files)]
        check(f"pdf sort by {mode}", [str(w) for w in sec.rowsarea.pack_slaves()] == expect)
    _d, files = copies([form, word], "pdf-fonts")
    ok, states = run(sec, files)
    form_out, word_out = sec.files
    check("pdf fonts subset in a Word-like PDF", ok and os.path.getsize(word_out) < os.path.getsize(word) * 0.3, (states, os.path.getsize(word_out)))
    with fitz.open(form_out) as doc:
        values = [w.field_value for w in doc[0].widgets()]
    check("pdf form keeps its field", values == ["EVORA"], values)
    merged = root / "merged.pdf"
    asked = nx.filedialog.asksaveasfilename
    nx.filedialog.asksaveasfilename = lambda **kw: str(merged)
    try:
        sec._clear()
        sec.add_paths([scan_text, word])
        sec._merge_pdfs()
        pump(lambda: not sec.is_running and merged.exists(), 120)
    finally:
        nx.filedialog.asksaveasfilename = asked
    with fitz.open(merged) as doc:
        check("pdf merge", doc.page_count == 4, doc.page_count)
    sec.preset_var.set(inv["custom"])
    sec._preset_change(inv["custom"])
    sec.dpi_var.set(111)
    sec.q_var.set(66)
    sec.gray_var.set(True)
    sec.move_var.set(False)
    sec.rename_var.set("{name}_p")
    sec.target_var.set("2.5")
    sec.outdir_var.set(str(root))
    sec.workers_var.set("4")
    nx.save_settings(sec._collect())

    # ------------------------------------------------------------ photos
    sec = section("img")
    for label, (key, side, quality) in sec.img_presets.items():
        if key == "custom":
            continue
        sec.img_preset_var.set(label)
        sec._on_img_preset(label)
        _d, files = copies(photos, "img-" + key)
        ok, states = run(sec, files)
        dims = [Image.open(p).size for p in sec.files]
        fits = all(max(d) <= side for d in dims) if side else all(max(d) == 3000 for d in dims)
        check(f"photo profile {key}", ok and fits and sec.q_var.get() == quality and all(v == "done" for v in states.values()), (states, dims))
    for fmt, ext in (("WEBP", ".webp"), ("PNG", ".png"), ("JPEG", ".jpg")):
        sec.fmt_var.set(fmt)
        _d, files = copies(photos[:1], "img-" + fmt)
        ok, states = run(sec, files)
        check(f"photo format {fmt}", ok and sec.files[0].endswith(ext) and Image.open(sec.files[0]).format == fmt, sec.files)
    sec.fmt_var.set("PNG")
    png_sizes = {}
    for effort in ("fast", "balanced", "smallest"):
        sec.effort_var.set(next(k for k, v in sec._effort_map.items() if v == effort))
        _d, files = copies([png], "img-effort-" + effort)
        ok, _s = run(sec, files)
        png_sizes[effort] = os.path.getsize(sec.files[0]) if ok else 1 << 40
    if nx.HAS_OXIPNG:
        check("photo PNG: Balanced/Maximum smaller than Fast", png_sizes["balanced"] < png_sizes["fast"] and png_sizes["smallest"] <= png_sizes["balanced"] * 1.02, png_sizes)
    sec.effort_var.set(next(k for k, v in sec._effort_map.items() if v == "balanced"))
    sec.fmt_var.set("JPEG")
    sec.img_preset_var.set(nx.t("custom_params"))
    sec.max_var.set("800")
    sec.q_var.set(70)
    _d, files = copies(photos[:1], "img-800")
    run(sec, files)
    check("photo custom longest side", max(Image.open(sec.files[0]).size) == 800, Image.open(sec.files[0]).size)
    for smart in (False, True):
        sec.smart_var.set(smart)
        _d, files = copies(photos[:1], f"img-smart{smart}")
        ok, states = run(sec, files)
        check(f"photo smart = {smart}", ok and states[sec.files[0]] == "done", states)
    sec.max_var.set("1600")
    _d, files = copies(photos[:1], "img-target")
    sec.target_var.set("0.1")
    ok, states = run(sec, files)
    size = os.path.getsize(sec.files[0])
    check("photo target size met or reported", ok and (size <= 0.1 * 1048576 or states[sec.files[0]] == "warn"), (size, states))
    sec.target_var.set("0")
    folder, files = copies(photos[:1], "img-keep")
    sec.move_var.set(False)
    run(sec, files)
    check("photo originals renamed when not moved", (folder / "_original_photo0.jpg").is_file(), os.listdir(folder))
    sec.move_var.set(True)
    sec.q_var.set(61)
    sec.max_var.set("1500")
    sec.fmt_var.set("WEBP")
    sec.effort_var.set(next(k for k, v in sec._effort_map.items() if v == "smallest"))
    sec.smart_var.set(False)
    sec.rename_var.set("")  # keep the original name: an empty template is a choice
    nx.save_settings(sec._collect())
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
        sec.vid_preset_var.set(label)
        sec._on_vid_preset(label)
        _d, files = copies([clip], "vid-" + key)
        ok, states = run(sec, files)
        info = video_info(sec.files[0]) if os.path.isfile(sec.files[0]) else {}
        check(f"video profile {key}", ok and info.get("codec") == names[codec] and (not height or info["h"] <= height)
              and states[sec.files[0]] in ("done", "warn"), (states, info))
    sec.vid_preset_var.set(nx.t("custom_params"))
    for codec, container, expect in (("H.264", "MP4", "h264"), ("H.265", "MKV", "hevc"), ("VP9", "WebM", "vp9"),
                                     ("AV1", "WebM", "av1"), ("H.264", "AVI", "h264"), ("H.265", "AVI", "h264"),
                                     ("H.264", "WebM", "vp9")):
        sec.codec_var.set(codec)
        sec.container_var.set(container)
        _d, files = copies([clip], f"vid-{codec}-{container}")
        ok, states = run(sec, files)
        info = video_info(sec.files[0]) if os.path.isfile(sec.files[0]) else {}
        check(f"video {codec} in {container}", ok and info.get("codec") == expect and sec.files[0].lower().endswith("." + container.lower()), (states, info))
    sec.codec_var.set("H.264")
    sec.container_var.set("MP4")
    sec.height_var.set("360")
    _d, files = copies([clip], "vid-360")
    run(sec, files)
    check("video max height", video_info(sec.files[0])["h"] == 360)
    sec.height_var.set("0")
    for strip in (True, False):
        sec.metadata_var.set(strip)
        _d, files = copies([clip], f"vid-meta{strip}")
        run(sec, files)
        check(f"video strip metadata = {strip}", video_info(sec.files[0])["title"] == (not strip))
    sec.metadata_var.set(True)
    sec.audio_var.set("0")
    _d, files = copies([clip], "vid-mute")
    ok, states = run(sec, files)
    check("video audio 0 kbps removes the sound", ok and video_info(sec.files[0])["audio"] is None, video_info(sec.files[0]))
    sec.audio_var.set("128")
    crf_sizes = {}
    for crf in (18, 38):
        sec.crf_var.set(crf)
        _d, files = copies([clip], f"vid-crf{crf}")
        run(sec, files)
        crf_sizes[crf] = os.path.getsize(sec.files[0])
    check("video CRF changes the size", crf_sizes[38] < crf_sizes[18], crf_sizes)
    sec.crf_var.set(24)
    sec.hw_var.set(True)
    _d, files = copies([clip], "vid-gpu")
    ok, states = run(sec, files)
    check("video GPU setting works with or without a GPU", ok and states[sec.files[0]] == "done", states)
    sec.codec_var.set("H.265")
    sec.crf_var.set(30)
    sec.height_var.set("480")
    sec.metadata_var.set(False)
    nx.save_settings(sec._collect())

    # ------------------------------------------------------------ scanner (imported pages)
    sec = section("scan")
    page_files = []
    for k in range(2):
        path = SRC / f"page{k}.jpg"
        text_page(k).save(path, quality=90, dpi=(300, 300))
        page_files.append(str(path))
    out_folder = Path(tempfile.mkdtemp(prefix="scan-out-", dir=root))
    sec.folder_var.set(str(out_folder))
    inv = {v: k for k, v in sec._scan_preset_map.items()}
    for compress, preset in ((False, "smart"), (True, "smart"), (True, "quality")):
        sec.compress_var.set(compress)
        sec._toggle_comp_ui()
        sec.pdf_preset_var.set(inv[preset])
        sec._on_pdf_preset(inv[preset])
        before = set(os.listdir(out_folder))
        sec.add_paths(page_files)
        pump(sec._cards_ready, 60)
        sec._save_one_pdf()
        pump(lambda: not sec.is_running, 300)
        new = sorted(set(os.listdir(out_folder)) - before)
        filters = {i["filter"] for i in images_of(out_folder / new[0])} if new else set()
        if not compress:
            check("scanner Save PDF without compression keeps the JPEG pages", filters == {"/DCTDecode"}, filters)
        elif preset == "smart" and nx.HAS_G4:
            check("scanner Save PDF, Smart: text pages become 1-bit", filters == {"/CCITTFaxDecode"}, filters)
        elif preset == "quality":
            check("scanner Save PDF, Quality keeps grey levels", filters and "/CCITTFaxDecode" not in filters, filters)
        sec._clear_pages()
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
    for theme in ("Light", "Dark", "System"):
        before = len(errors)
        nx.ctk.set_appearance_mode(theme)
        for name in ("pdf", "img", "vid", "scan", "hist"):
            section(name)
            pump(lambda: False, 0.2)
        check(f"theme {theme} redraws every section", len(errors) == before, errors[before:])
    window = nx.SettingsWindow(app)
    pump(lambda: False, 0.5)
    for sound in (True, False):
        window.sound_var.set(sound)
        window._on_sound()
        check(f"sound setting saved = {sound}", nx.load_settings().get("sound") is sound)
    window._on_lang("EN")
    pump(lambda: False, 1.0)
    check("language switch to English", nx.LANG == "en" and nx.load_settings().get("lang") == "en")
    window = nx.SettingsWindow(app)
    pump(lambda: False, 0.5)
    window._on_lang("RU")
    pump(lambda: False, 1.0)
    check("language switch back to Russian", nx.LANG == "ru")
    check("settings kept across the language switch", app._sections and section("pdf").rename_var.get() == "{name}_p")
finally:
    try:
        app.destroy()
    except Exception:
        pass

check("no errors were caught and logged", not errors, errors[:10])
shutil.rmtree(root, ignore_errors=True)
print("ALL OK" if not failed else f"{len(failed)} FAILED", flush=True)
sys.exit(1 if failed else 0)
