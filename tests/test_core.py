# -*- coding: utf-8 -*-
"""
Tests for the pure functions of Nexus Optimizer (no GUI).
Run:  python tests\test_core.py   or   python -m pytest tests
Only pillow (and PyMuPDF for the PDF checks) are needed; no window is opened.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import NexusPDFOptimizer as nexus  # noqa: E402
from NexusPDFOptimizer import (  # noqa: E402
    safe_int, safe_filename, apply_rename, unique_out_path,
    _resolve_video_out, video_out_ext, resolve_pdf_params,
    _same_format_family, collect_files, _brace_parse, effective_workers,
    TRANSLATIONS,
)


def test_explorer_command_for_bundled_windows_host():
    from types import SimpleNamespace
    from unittest.mock import patch

    root = os.path.abspath("Nexus Optimizer")
    entry = os.path.join(root, "app", "NexusPDFOptimizer.py")
    exe = os.path.join(root, "NexusOptimizer.exe")
    with patch.object(nexus, "sys", SimpleNamespace(executable=exe)), patch.object(nexus, "__file__", entry):
        assert nexus.is_frozen()
        assert nexus._shell_command() == f'"{exe}" "%1"'
        with patch.object(nexus, "__file__", os.path.join(root, "other", "NexusPDFOptimizer.py")):
            assert not nexus.is_frozen()
        python = os.path.join(root, "python.exe")
        nexus.sys.executable = python
        assert not nexus.is_frozen()
        assert nexus._shell_command() == f'"{python}" "{entry}" "%1"'
        nexus.sys.frozen = True
        assert nexus.is_frozen()


def test_safe_int():
    assert safe_int("42") == 42
    assert safe_int("42,7") == 42
    assert safe_int("", 5) == 5
    assert safe_int("abc", 7) == 7
    assert safe_int(None, 3) == 3
    assert safe_int("999", 0, 0, 100) == 100
    assert safe_int("-5", 0, 0, 100) == 0
    assert safe_int(" 12 ") == 12


def test_safe_filename():
    assert safe_filename('a<b>:c"/d\\e|f?g*h') == "a_b__c__d_e_f_g_h"
    assert safe_filename("  name.  ") == "name"
    assert safe_filename("...") == "file"
    assert safe_filename("обычное имя") == "обычное имя"


def test_apply_rename():
    assert apply_rename("", r"C:\x\Отчёт.pdf") == "Отчёт"
    assert apply_rename("{name}_nexus", r"C:\x\doc.pdf") == "doc_nexus"
    out = apply_rename("{name}_{date}", r"C:\x\doc.pdf")
    assert out.startswith("doc_") and len(out) == len("doc_") + 8


def test_unique_out_path():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "f.pdf")
        assert unique_out_path(p) == p
        open(p, "w").close()
        p2 = unique_out_path(p)
        assert p2.endswith("f_2.pdf")
        open(p2, "w").close()
        assert unique_out_path(p).endswith("f_3.pdf")


def test_resolve_video_out():
    out, codec = _resolve_video_out("a.xxx", "H.264", "MP4")
    assert out == "a.mp4" and codec == "H.264"
    out, codec = _resolve_video_out("a.mp4", "VP9", "MP4")
    assert out == "a.webm" and codec == "VP9"       # VP9 does not live in MP4
    out, codec = _resolve_video_out("a.mp4", "H.265", "AVI")
    assert codec == "H.264"                          # AVI: H.264 only
    out, codec = _resolve_video_out("a.mp4", "AV1", "AVI")
    assert codec == "H.264" and out.endswith(".avi")  # AVI is always H.264
    out, codec = _resolve_video_out("a.mp4", "H264", "WebM")
    assert codec == "VP9" and out.endswith(".webm")
    assert video_out_ext("VP9", "MP4") == ".webm"
    assert video_out_ext("H.264", "MKV") == ".mkv"


def test_resolve_pdf_params():
    scan = {"is_scanned_like": True, "avg_image_dpi": 300}
    scan_low = {"is_scanned_like": True, "avg_image_dpi": 150}
    text = {"is_scanned_like": False, "avg_image_dpi": 0}
    assert resolve_pdf_params("smart", 0, 0, scan) == (130, 68, False)
    assert resolve_pdf_params("smart", 0, 0, scan_low) == (150, 70, False)
    assert resolve_pdf_params("smart", 0, 0, text) == (150, 76, False)
    assert resolve_pdf_params("aggressive", 0, 0, text) == (96, 45, False)
    assert resolve_pdf_params("structure", 0, 0, text)[2] is True
    d, q, s = resolve_pdf_params("custom", 999, 1, text)
    assert d == 300 and q == 20 and s is False       # clamping works


# ---- PDF engine: per-image pipeline on synthetic scans ----
#
# Each case below once broke a real document: MuPDF's rewrite_images turned
# grey scans into a doubled mess and CMYK scans into a black rectangle, shrank
# 1-bit scans until the letters fell apart and never brought a scan down to
# the requested density. The checks look at pixels and PDF objects, not at
# "the function returned OK".

def _fitz():
    import pymupdf as fitz
    return fitz


def _jpeg(img, quality=90, optimize=False):
    import io
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=optimize)
    return buf.getvalue()


def _scan_image(width, height, mode="RGB", picture=True):
    """Page-like picture: light paper, dark 'text' strokes, some noise, and by
    default a grey photo block (as on most scanned forms), which keeps the
    page on the JPEG path; picture=False is plain text, the 1-bit path."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (width, height), (236, 232, 220))
    draw = ImageDraw.Draw(img)
    for row in range(height // 24):
        y = 20 + row * 24
        for col in range(0, width - 40, 37):
            draw.rectangle([col + 10, y, col + 10 + 22 + (row * col) % 9, y + 9],
                           fill=(30, 30, 34))
    if picture:
        box = (width // 2, height // 2, width // 2 + width // 3, height // 2 + height // 4)
        for x in range(box[0], box[2], 4):
            shade = 70 + (x - box[0]) * 120 // max(1, box[2] - box[0])
            draw.rectangle([x, box[1], x + 3, box[3]], fill=(shade, shade, shade))
    noise = Image.effect_noise((width, height), 12).convert("RGB")
    img = Image.blend(img, noise, 0.04)
    return img.convert(mode) if mode != "RGB" else img


def _render(path, dpi=60, page=0):
    from PIL import Image
    fitz = _fitz()
    doc = fitz.open(path)
    pix = doc[page].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    doc.close()
    return img


def _psnr(a, b):
    import math
    from PIL import ImageChops
    if a.size != b.size:
        b = b.resize(a.size)
    hist = ImageChops.difference(a, b).histogram()
    mse = sum(c * i * i for i, c in enumerate(hist)) / (sum(hist) or 1)
    return 99.0 if mse < 1e-9 else 10 * math.log10(65025 / mse)


def _image_xrefs(path):
    fitz = _fitz()
    doc = fitz.open(path)
    res = {}
    for page in doc:
        for item in page.get_images(full=True):
            res[item[0]] = (doc.xref_get_key(item[0], "Width")[1],
                            doc.xref_get_key(item[0], "Filter")[1],
                            doc.xref_get_key(item[0], "ColorSpace")[1])
    doc.close()
    return res


def _compress(src, out, preset="smart", gray=False, threads=1):
    if os.path.exists(out):
        os.unlink(out)
    return nexus.process_pdf(src, out, preset, 0, 0, gray, threads=threads)


def _a4_doc():
    fitz = _fitz()
    return fitz.open(), fitz.paper_rect("a4")


def test_pdf_grey_and_cmyk_scans_survive():
    """The two scan types the old engine destroyed must stay what they were."""
    with tempfile.TemporaryDirectory() as d:
        for mode in ("L", "CMYK"):
            doc, a4 = _a4_doc()
            page = doc.new_page(width=a4.width, height=a4.height)
            # 2480 px across A4 = 300 dpi, as an office MFP scans by default
            page.insert_image(page.rect, stream=_jpeg(_scan_image(2480, 3508, mode)))
            src = os.path.join(d, f"scan_{mode}.pdf")
            doc.save(src)
            doc.close()
            out = os.path.join(d, f"out_{mode}.pdf")
            _i, ok, msg, orig, new = _compress(src, out, "balanced")
            assert ok, f"{mode}: {msg}"
            assert new < orig
            quality = _psnr(_render(src), _render(out))
            assert quality > 28, f"{mode}: picture damaged ({quality:.1f} dB)"


def test_pdf_scan_reaches_target_density_and_keeps_text_layer():
    """A 300 dpi scan comes down to the target density on both axes, the
    invisible OCR text and the bookmarks stay untouched."""
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        for _ in range(2):
            page = doc.new_page(width=a4.width, height=a4.height)
            page.insert_image(page.rect, stream=_jpeg(_scan_image(2480, 3508)))
            page.insert_text((72, 100), "Searchable contract text", fontsize=11,
                             render_mode=3)
        doc.set_toc([[1, "Contract", 1], [1, "Annex", 2]])
        src = os.path.join(d, "scan300.pdf")
        doc.save(src)
        doc.close()
        out = os.path.join(d, "out.pdf")
        _i, ok, msg, orig, new = _compress(src, out, "balanced")   # 120 dpi
        assert ok, msg
        res = fitz.open(out)
        info = res[0].get_image_info()[0]
        width_pt = res[0].rect.width
        dpi = info["width"] / (width_pt / 72.0)
        assert 110 <= dpi <= 125, f"density {dpi:.0f} dpi instead of 120"
        assert "Searchable contract text" in res[0].get_text()
        assert len(res.get_toc()) == 2
        assert res.page_count == 2
        res.close()


def test_pdf_rotated_scan_density_from_matrix():
    """A scan inserted on its side: density comes from the placement matrix,
    not from the bounding box (which would overstate it 1.4x)."""
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        page = doc.new_page(width=a4.width, height=a4.height)
        page.insert_image(page.rect, stream=_jpeg(_scan_image(3508, 2480)), rotate=90)
        src = os.path.join(d, "rot.pdf")
        doc.save(src)
        doc.close()
        out = os.path.join(d, "out.pdf")
        _i, ok, msg, _o, _n = _compress(src, out, "balanced")
        assert ok, msg
        res = fitz.open(out)
        info = res[0].get_image_info()[0]
        assert abs(info["width"] - round(3508 * 120 / 300)) <= 2, info["width"]
        res.close()


def test_pdf_untouchables_stay_byte_identical():
    """1-bit scans, transparency and an already compact JPEG stay unchanged."""
    from PIL import Image
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        # 1-bit page: shrinking it would break the letters apart
        page = doc.new_page(width=a4.width, height=a4.height)
        bw = _scan_image(2480, 3508, "L").point(lambda v: 255 if v > 128 else 0).convert("1")
        import io
        buf = io.BytesIO()
        bw.save(buf, "PNG")
        page.insert_image(page.rect, stream=buf.getvalue())
        # transparency (soft mask)
        page = doc.new_page(width=a4.width, height=a4.height)
        rgba = _scan_image(1600, 1600).convert("RGBA")
        rgba.putalpha(Image.linear_gradient("L").resize((1600, 1600)))
        buf = io.BytesIO()
        rgba.save(buf, "PNG")
        page.insert_image(fitz.Rect(50, 50, 450, 450), stream=buf.getvalue())
        # JPEG at 140 dpi on A4 = within 1.3x of a 130 dpi target
        page = doc.new_page(width=a4.width, height=a4.height)
        page.insert_image(page.rect, stream=_jpeg(_scan_image(1157, 1637), 40, True))
        # and one ordinary 300 dpi scan, so the file does shrink and a result
        # is written (otherwise this test would pass without checking a thing)
        page = doc.new_page(width=a4.width, height=a4.height)
        page.insert_image(page.rect, stream=_jpeg(_scan_image(2480, 3508)))
        src = os.path.join(d, "mixed.pdf")
        doc.save(src)
        doc.close()

        def decoded(path):
            pdf = fitz.open(path)
            res = {}
            for x in _image_xrefs(path):
                res[(pdf.xref_get_key(x, "Width")[1],
                     pdf.xref_get_key(x, "Height")[1])] = pdf.xref_stream(x)
            pdf.close()
            return res

        before = decoded(src)
        out = os.path.join(d, "out.pdf")
        _i, ok, msg, _o, _n = nexus.process_pdf(src, out, "smart", 0, 0, False)
        assert ok, msg
        after = decoded(out)
        for size in (("2480", "3508"), ("1600", "1600"), ("1157", "1637")):
            if size == ("2480", "3508"):
                continue  # two images share this size; checked below by count
            assert after.get(size) == before[size], f"image {size} was re-encoded"
        # the 1-bit page is still there at full size, the 300 dpi scan is not
        sizes = sorted(_image_xrefs(out).values())
        widths = sorted(int(w) for w, _f, _c in sizes)
        assert 2480 in widths, f"1-bit scan was shrunk: {widths}"
        assert widths.count(2480) == 1, f"the 300 dpi scan was not shrunk: {widths}"


def test_pdf_shared_logo_decided_once_by_largest_placement():
    """One logo object on every page, once shown large: it is sized for the
    largest placement, and stays a single shared object."""
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        logo = _jpeg(_scan_image(1800, 600), 92)
        first = None
        for i in range(4):
            page = doc.new_page(width=a4.width, height=a4.height)
            rect = fitz.Rect(50, 50, 545, 215) if i == 2 else fitz.Rect(50, 40, 170, 80)
            if first is None:
                first = page.insert_image(rect, stream=logo)
            else:
                page.insert_image(rect, xref=first)
        src = os.path.join(d, "logo.pdf")
        doc.save(src)
        doc.close()
        out = os.path.join(d, "out.pdf")
        _i, ok, msg, _o, _n = _compress(src, out, "balanced")    # 120 dpi
        assert ok, msg
        imgs = _image_xrefs(out)
        assert len(imgs) == 1, f"the shared logo split into {len(imgs)} objects"
        width = int(next(iter(imgs.values()))[0])
        # largest placement: 495 pt wide -> 120 dpi -> ~825 px
        assert 780 <= width <= 870, width


def test_pdf_inverted_grey_and_palette_images_render_the_same():
    """Decode [1 0] (inverted grey) and an indexed (palette) image: the new
    stream holds the visible pixels, the old decode/palette must not linger."""
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        page = doc.new_page(width=a4.width, height=a4.height)
        xref = page.insert_image(page.rect, stream=_jpeg(_scan_image(2480, 3508, "L")))
        # flip the stored pixels and compensate with /Decode [1 0]
        from PIL import ImageOps
        inverted = ImageOps.invert(_scan_image(2480, 3508, "L"))
        doc.update_stream(xref, _jpeg(inverted), compress=0)
        doc.xref_set_key(xref, "Filter", "/DCTDecode")
        doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
        doc.xref_set_key(xref, "Decode", "[1 0]")
        page = doc.new_page(width=a4.width, height=a4.height)
        import io
        buf = io.BytesIO()
        _scan_image(2480, 3508).quantize(64).save(buf, "PNG")
        page.insert_image(page.rect, stream=buf.getvalue())
        src = os.path.join(d, "special.pdf")
        doc.save(src)
        doc.close()
        out = os.path.join(d, "out.pdf")
        _i, ok, msg, _o, _n = _compress(src, out, "balanced")
        assert ok, msg
        for pno in (0, 1):
            q = _psnr(_render(src, page=pno), _render(out, page=pno))
            assert q > 26, f"page {pno + 1}: {q:.1f} dB"


def test_pdf_forced_grey_keeps_text_layer():
    """'Grayscale for scans' used to re-render pages into pictures, which threw
    away the OCR text, links and bookmarks. Now only the image turns grey."""
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        page = doc.new_page(width=a4.width, height=a4.height)
        page.insert_image(page.rect, stream=_jpeg(_scan_image(1240, 1754)))
        page.insert_text((72, 100), "Invoice 4471", fontsize=11, render_mode=3)
        page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(72, 90, 200, 104),
                          "uri": "https://example.com"})
        src = os.path.join(d, "color.pdf")
        doc.save(src)
        doc.close()
        out = os.path.join(d, "grey.pdf")
        _i, ok, msg, _o, _n = _compress(src, out, "smart", gray=True)
        assert ok, msg
        res = fitz.open(out)
        cs = [res.xref_get_key(x[0], "ColorSpace")[1] for x in res[0].get_images(full=True)]
        assert cs == ["/DeviceGray"], cs
        assert "Invoice 4471" in res[0].get_text()
        assert len(res[0].get_links()) == 1
        res.close()


def test_pdf_threads_give_the_same_document():
    """The single-file path processes images in a thread pool; the result must
    be the same as the one-thread path, page for page."""
    with tempfile.TemporaryDirectory() as d:
        doc, a4 = _a4_doc()
        for i in range(6):
            page = doc.new_page(width=a4.width, height=a4.height)
            page.insert_image(page.rect, stream=_jpeg(_scan_image(1800, 2546)))
        src = os.path.join(d, "multi.pdf")
        doc.save(src)
        doc.close()
        one = os.path.join(d, "one.pdf")
        many = os.path.join(d, "many.pdf")
        r1 = _compress(src, one, "balanced", threads=1)
        r4 = _compress(src, many, "balanced", threads=4)
        assert r1[1] and r4[1], (r1[2], r4[2])
        for pno in range(6):
            assert _psnr(_render(one, page=pno), _render(many, page=pno)) > 60


def test_same_format_family():
    assert _same_format_family("a.jpg", "JPEG")
    assert _same_format_family("a.JPEG", "jpeg")
    assert not _same_format_family("a.png", "JPEG")
    assert _same_format_family("a.png", "PNG")
    assert not _same_format_family("a.heic", "JPEG")


def test_collect_files():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "a.pdf").write_text("x")
        (Path(d) / "b.txt").write_text("x")
        (Path(d) / "_original_c.pdf").write_text("x")
        sub = Path(d) / "sub"
        sub.mkdir()
        (sub / "d.pdf").write_text("x")
        orig = Path(d) / "original"
        orig.mkdir()
        (orig / "e.pdf").write_text("x")

        flat = collect_files(d, {".pdf"}, recurse=False)
        assert [os.path.basename(p) for p in sorted(flat)] == ["a.pdf"]

        deep = sorted(os.path.basename(p) for p in collect_files(d, {".pdf"}, recurse=True))
        assert deep == ["a.pdf", "d.pdf"]            # original/ and _original_ are skipped

        single = collect_files(str(Path(d) / "a.pdf"), {".pdf"}, recurse=False)
        assert len(single) == 1


def test_brace_parse():
    assert _brace_parse("{C:\\a b\\f.pdf} {C:\\c.pdf}") == ["C:\\a b\\f.pdf", "C:\\c.pdf"]
    assert _brace_parse("C:\\one.pdf") == ["C:\\one.pdf"]


def test_effective_workers():
    assert effective_workers("auto", 8, 100) >= 1
    assert effective_workers("4", 8, 100) == 4
    assert effective_workers("12", 8, 100) == 8      # cap
    assert effective_workers("12", 8, 2) == 2        # never more than the number of files
    assert effective_workers("garbage", 8, 4) >= 1


class _HeldFiles:
    """Windows semantics of a file another program has open: it can be read,
    but not renamed or deleted until that program lets go."""

    def __init__(self):
        self.until = {}

    def hold(self, path, seconds):
        import time
        self.until[os.path.abspath(path)] = time.monotonic() + seconds

    def __enter__(self):
        import time
        self.saved = os.rename, os.unlink, os.remove

        def check(path):
            if time.monotonic() < self.until.get(os.path.abspath(path), 0):
                raise PermissionError(13, "used by another process", path)

        def rename(src, dst, *args, **kwargs):
            check(src)
            return self.saved[0](src, dst, *args, **kwargs)

        def unlink(path, *args, **kwargs):
            check(path)
            return self.saved[1](path, *args, **kwargs)
        os.rename, os.unlink, os.remove = rename, unlink, unlink
        return self

    def __exit__(self, *exc):
        os.rename, os.unlink, os.remove = self.saved


def test_original_moves_after_a_brief_lock():
    """A reader that holds the original for a moment (thumbnailer, antivirus,
    sync client) must not leave it in place with a copy in original/."""
    with tempfile.TemporaryDirectory() as d, _HeldFiles() as held:
        photo = os.path.join(d, "photo.jpg")
        Path(photo).write_bytes(b"x" * 100)
        held.hold(photo, 0.3)
        assert nexus.move_to_original(photo)
        assert not os.path.exists(photo)
        assert Path(d, "original", "photo.jpg").read_bytes() == b"x" * 100

        renamed = os.path.join(d, "doc.pdf")
        Path(renamed).write_bytes(b"pdf")
        held.hold(renamed, 0.3)
        assert nexus.protect_original(renamed)
        assert sorted(os.listdir(d)) == ["_original_doc.pdf", "original"]


def test_original_held_for_long_stays_without_a_copy():
    with tempfile.TemporaryDirectory() as d, _HeldFiles() as held:
        photo = os.path.join(d, "photo.jpg")
        Path(photo).write_bytes(b"x" * 100)
        held.hold(photo, 30)
        assert not nexus.move_to_original(photo, patience=0.3)
        assert Path(photo).read_bytes() == b"x" * 100
        assert not os.listdir(os.path.join(d, "original")), "no stray copy in original/"


def _text_scan_pdf(path, extra=None, decode_inverted=False):
    """One A4 page: a 300 dpi greyscale MFP-like text scan."""
    import io
    from PIL import Image, ImageDraw, ImageOps
    fitz = _fitz()
    img = _scan_image(2480, 3508, "L", picture=False)
    img = Image.eval(img, lambda v: 250 if v > 180 else v)  # white office paper
    if extra:
        img = img.convert("RGB")
        extra(ImageDraw.Draw(img))
    doc, a4 = _a4_doc()
    page = doc.new_page(width=a4.width, height=a4.height)
    xref = page.insert_image(page.rect, stream=_jpeg(img, 88))
    if decode_inverted:
        doc.update_stream(xref, _jpeg(ImageOps.invert(img.convert("L")), 88), compress=0)
        doc.xref_set_key(xref, "Filter", "/DCTDecode")
        doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
        doc.xref_set_key(xref, "Decode", "[1 0]")
    doc.save(path)
    doc.close()
    return img


def _first_image_filter(path):
    fitz = _fitz()
    with fitz.open(path) as doc:
        xref = doc[0].get_images(full=True)[0][0]
        return doc.xref_get_key(xref, "Filter")[1], doc.xref_get_key(xref, "Width")[1]


def test_text_scan_becomes_sharp_1bit_g4():
    """A plain black-and-white text scan is stored as CCITT G4 at 300 dpi:
    far smaller than a JPEG and sharper; black stays black (also for an
    inverted /Decode source), and the text matches the original."""
    from PIL import ImageChops
    if not nexus.HAS_G4:
        print("SKIP 1-bit: Pillow without libtiff")
        return
    with tempfile.TemporaryDirectory() as d:
        for inverted in (False, True):
            src, out = os.path.join(d, f"t{inverted}.pdf"), os.path.join(d, f"o{inverted}.pdf")
            _text_scan_pdf(src, decode_inverted=inverted)
            _i, ok, msg, orig, new = _compress(src, out, "smart")
            assert ok, msg
            flt, width = _first_image_filter(out)
            assert flt == "/CCITTFaxDecode", flt
            assert width == "2480", "1-bit text keeps 300 dpi"
            assert new < orig * 0.4, (orig, new)
            a = _render(src, dpi=100).point(lambda v: 255 if v > 150 else 0)
            b = _render(out, dpi=100).point(lambda v: 255 if v > 150 else 0)
            differ = ImageChops.difference(a, b).histogram()[255] / (a.size[0] * a.size[1])
            assert differ < 0.01, f"inverted={inverted}: {differ:.3%} of the page differs"
            assert sum(b.histogram()[255:]) > 0.6 * a.size[0] * a.size[1], "paper stays white"


def test_1bit_is_refused_when_something_would_be_lost():
    """Colour (a blue signature), grey shading, pale pencil notes, and the
    "quality" preset never turn the page into plain 1-bit: it stays a picture
    with every grey level, or (white paper) layers that keep that picture
    under the text."""
    if not nexus.HAS_G4:
        print("SKIP 1-bit: Pillow without libtiff")
        return
    cases = {
        "blue signature": lambda dr: [dr.line((300, 3000 + k, 900, 2950 + k), fill=(20, 40, 200), width=5)
                                       for k in (0, 12)],
        "grey shading": lambda dr: dr.rectangle((200, 300, 2300, 700), fill=(190, 190, 190)),
        "pale pencil": lambda dr: [dr.line((300 + k * 40, 2600, 1600 + k * 30, 2700 + k * 25),
                                           fill=(200, 200, 200), width=3) for k in range(5)],
    }
    with tempfile.TemporaryDirectory() as d:
        for name, extra in cases.items():
            src, out = os.path.join(d, "s.pdf"), os.path.join(d, "o.pdf")
            _text_scan_pdf(src, extra)
            _i, ok, msg, _o, _n = _compress(src, out, "smart")
            assert ok, f"{name}: {msg}"
            assert _first_image_filter(out)[0] == "/DCTDecode", name
        src, out = os.path.join(d, "q.pdf"), os.path.join(d, "qo.pdf")
        _text_scan_pdf(src)
        _i, ok, msg, _o, _n = _compress(src, out, "quality")
        assert not ok or _first_image_filter(out)[0] != "/CCITTFaxDecode", "quality keeps grey"


def _office_scan_pdf(path, paper=(247, 247, 245), stamp=True):
    """One A4 page as an office MFP scans it at 300 dpi: printed text and a
    table, a blue stamp and signature, grey paper noise, JPEG."""
    import io
    import math
    from PIL import Image, ImageChops, ImageDraw
    fitz = _fitz()
    doc, a4 = _a4_doc()
    page = doc.new_page(width=a4.width, height=a4.height)
    text = ("INVENTORY LIST  unit 12  sample warehouse, section B. "
            "Item, type, origin, date and place of issue, document number. ") * 9
    page.insert_textbox(fitz.Rect(50, 60, a4.width - 50, 380), text, fontsize=10)
    for row in range(14):
        y = 400 + row * 24
        page.draw_line(fitz.Point(50, y), fitz.Point(a4.width - 50, y))
        page.insert_text((56, y + 16), f"{row + 1:2d}  ITEM {row:02d}   A1   XYZ   1990-0{row % 9 + 1}-12   N{4470120 + row}",
                         fontsize=9)
    pix = page.get_pixmap(dpi=300)
    doc.close()
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    img = ImageChops.multiply(img, Image.new("RGB", img.size, paper))
    draw = ImageDraw.Draw(img)
    if stamp:
        cx, cy = 1750, 3000
        draw.ellipse((cx - 220, cy - 220, cx + 220, cy + 220), outline=(40, 70, 175), width=12)
        draw.ellipse((cx - 180, cy - 180, cx + 180, cy + 180), outline=(40, 70, 175), width=6)
        draw.line([(300 + t * 6, 3050 + 60 * math.sin(t / 9)) for t in range(110)], fill=(25, 35, 120), width=7)
    img = Image.blend(img, Image.effect_noise(img.size, 18).convert("RGB"), 0.03)
    doc, a4 = _a4_doc()
    doc.new_page(width=a4.width, height=a4.height).insert_image(a4, stream=_jpeg(img, 90))
    doc.save(path)
    doc.close()


def _text_masks(path) -> list:
    """1-bit masks of page 1: the black text painted as a stencil, and the
    mask the coloured-ink layer paints through. (xref, width, filter)."""
    fitz = _fitz()
    with fitz.open(path) as doc:
        found = []
        for x in doc[0].get_images(full=True):
            candidates = [x[0]]
            kind, value = doc.xref_get_key(x[0], "Mask")
            if kind == "xref":
                candidates.append(int(value.split()[0]))
            for mask in candidates:
                if doc.xref_get_key(mask, "ImageMask")[1] == "true":
                    found.append((mask, int(doc.xref_get_key(mask, "Width")[1]),
                                  doc.xref_get_key(mask, "Filter")[1]))
        return found


def test_office_scan_becomes_crisp_layers_under_100kb():
    """A document on white paper (text, table, blue stamp and signature)
    becomes a 1-bit text layer over a light paper layer: about 100 KB per A4
    page in the smart profile, the stamp stays blue and the page looks like
    the scan. Tinted paper stays an ordinary JPEG."""
    if not nexus.HAS_G4:
        print("SKIP layers: Pillow without libtiff")
        return
    from PIL import ImageChops
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "scan.pdf"), os.path.join(d, "out.pdf")
        _office_scan_pdf(src)
        _i, ok, msg, orig, new = _compress(src, out, "smart", threads=2)
        assert ok, msg
        masks = _text_masks(out)
        assert masks, "a white-paper document becomes layers"
        assert masks[0][2] == "/CCITTFaxDecode" and masks[0][1] >= 1650, ("text mask: G4, 200 dpi or more", masks)
        assert new <= 110 * 1024, f"{new // 1024} KB for one A4 page"
        a, b = _render(src, dpi=100), _render(out, dpi=100)
        hist = ImageChops.difference(a.convert("L"), b.convert("L")).histogram()
        mean = sum(i * c for i, c in enumerate(hist)) / sum(hist)
        assert mean < 8, f"the page looks different: {mean:.1f}"

        def blue(path):
            with fitz.open(path) as doc:
                pix = doc[0].get_pixmap(dpi=100, clip=fitz.Rect(360, 659, 480, 781))   # the stamp
            return sum(1 for i in range(0, len(pix.samples), 3)
                       if pix.samples[i + 2] - pix.samples[i] > 40)
        assert blue(out) >= blue(src) * 0.5 > 0, (blue(src), blue(out))
        assert _compress(src, os.path.join(d, "a.pdf"), "aggressive")[3] > 0
        assert os.path.getsize(os.path.join(d, "a.pdf")) <= new, "aggressive is not larger"

        tinted, tout = os.path.join(d, "tinted.pdf"), os.path.join(d, "tinted_out.pdf")
        _office_scan_pdf(tinted, paper=(236, 222, 178))
        _i, ok, msg, _o, _n = _compress(tinted, tout, "smart", threads=2)
        assert ok, msg
        assert not _text_masks(tout), "tinted paper stays a JPEG"


def _colour_scan_pdf(path, photo=True, highlight=False):
    """A 300 dpi A4 scan with invented data: text, and either a continuous-tone
    portrait over a light coloured guilloche (an ID page) or yellow highlighter
    bands across the text."""
    import math
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    fitz = _fitz()
    doc, a4 = _a4_doc()
    page = doc.new_page(width=a4.width, height=a4.height)
    for i in range(30):
        page.insert_text((60, 80 + i * 18), f"SAMPLE {i:02d}  specimen record entry with invented data", fontsize=11)
    pix = page.get_pixmap(dpi=300)
    doc.close()
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    draw = ImageDraw.Draw(img)
    if photo:
        for k, colour in enumerate([(235, 225, 170), (200, 225, 235), (240, 205, 215)] * 4):
            draw.line([(x, 2300 + 300 * math.sin(x / (40 + k * 3) + k)) for x in range(900, 2400, 3)], fill=colour, width=3)
        # a textured portrait like a real photo (a smooth one is caught as "flat grey")
        face = Image.radial_gradient("L").resize((560, 750)).point(lambda v: 60 + v * 0.6)
        shade = ImageDraw.Draw(face)
        shade.ellipse((60, -80, 500, 260), fill=45)            # dark hair
        shade.ellipse((150, 300, 230, 360), fill=70)           # eyes
        shade.ellipse((330, 300, 410, 360), fill=70)
        shade.rectangle((0, 600, 560, 750), fill=55)           # dark jacket
        texture = Image.effect_noise((560, 750), 90).convert("L").filter(ImageFilter.GaussianBlur(5)).point(lambda v: 128 + (v - 128) * 4)
        face = ImageChops.add(face, texture, 1, -128)
        img.paste(face.convert("RGB"), (250, 2050))
    if highlight:
        band = Image.new("RGB", img.size, "white")
        bands = ImageDraw.Draw(band)
        for row in (3, 4, 10, 17):
            top = int((80 + row * 18 - 11) * 300 / 72)
            bands.rectangle((240, top, 2150, top + 60), fill=(255, 238, 85))
        img = ImageChops.multiply(img, band)
    img = ImageChops.multiply(img, Image.new("RGB", img.size, (247, 247, 245)))
    img = Image.blend(img, Image.effect_noise(img.size, 18).convert("RGB"), 0.03).filter(ImageFilter.GaussianBlur(0.7))
    doc, a4 = _a4_doc()
    doc.new_page(width=a4.width, height=a4.height).insert_image(a4, stream=_jpeg(img, 90))
    doc.save(path)
    doc.close()


def test_photo_and_colour_on_a_scan_are_not_damaged():
    """A scanned ID page (portrait, coloured guilloche) is not split into text
    and paper layers: the portrait's dark areas would become flat ink and the
    colours would fade. It stays a JPEG and the portrait looks like the scan."""
    if not nexus.HAS_G4:
        print("SKIP layers: Pillow without libtiff")
        return
    from PIL import ImageChops
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "id.pdf"), os.path.join(d, "id_out.pdf")
        _colour_scan_pdf(src, photo=True)
        _i, ok, msg, _o, _n = _compress(src, out, "smart", threads=2)
        assert ok, msg
        assert not _text_masks(out), "a scan with a photo stays a JPEG"
        def portrait(path):
            with fitz.open(path) as doc:
                pix = doc[0].get_pixmap(dpi=75, clip=fitz.Rect(60, 492, 194, 672))
            from PIL import Image
            return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        hist = ImageChops.difference(portrait(src), portrait(out)).convert("L").histogram()
        assert sum(i * c for i, c in enumerate(hist)) / sum(hist) < 8, "the portrait changed"


def test_highlighter_keeps_its_colour_in_layers():
    """Text with highlighter bands still becomes layers, and the bands keep
    their yellow: under the letters the paper layer takes the band's colour
    (no white halo) and colour is not averaged over 2 x 2 pixels."""
    if not nexus.HAS_G4:
        print("SKIP layers: Pillow without libtiff")
        return
    fitz = _fitz()
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "hl.pdf"), os.path.join(d, "hl_out.pdf")
        _colour_scan_pdf(src, photo=False, highlight=True)
        _i, ok, msg, _o, _n = _compress(src, out, "smart", threads=2)
        assert ok, msg
        assert _text_masks(out), "highlighted text on white paper becomes layers"
        def yellow(path):
            with fitz.open(path) as doc:
                pix = doc[0].get_pixmap(dpi=100, clip=fitz.Rect(70, 125, 300, 129))   # inside row 3's band
            s = pix.samples
            return sum((s[i] + s[i + 1]) / 2 - s[i + 2] for i in range(0, len(s), 3)) / (len(s) // 3)
        assert yellow(out) > yellow(src) - 10, (yellow(src), yellow(out))


def test_pdf_fonts_are_subset_but_form_fonts_stay_whole():
    """An embedded whole font shrinks to the glyphs in use with identical
    text; a PDF with form fields keeps its fonts whole."""
    fitz = _fitz()
    font = fitz.Font("cjk")
    with tempfile.TemporaryDirectory() as d:
        for form in (False, True):
            doc = fitz.open()
            page = doc.new_page()
            page.insert_font(fontname="F0", fontbuffer=font.buffer)
            page.insert_text((72, 100), "Crew list 12 / Судовая роль", fontname="F0", fontsize=14)
            if form:
                widget = fitz.Widget()
                widget.field_name, widget.field_type = "name", fitz.PDF_WIDGET_TYPE_TEXT
                widget.rect = fitz.Rect(72, 150, 300, 170)
                page.add_widget(widget)
            src, out = os.path.join(d, f"f{form}.pdf"), os.path.join(d, f"o{form}.pdf")
            doc.save(src, garbage=3, deflate=True)
            doc.close()
            _i, ok, msg, orig, new = _compress(src, out, "smart")
            if form:
                assert not ok or new > orig * 0.5, "form fonts stay whole"
            else:
                assert ok, msg
                assert new < orig * 0.2, (orig, new)
                with fitz.open(out) as res:
                    assert "Судовая роль" in res[0].get_text()


def test_png_reoptimised_losslessly():
    from PIL import Image, ImageChops, ImageDraw
    if not nexus.HAS_OXIPNG:
        print("SKIP oxipng not installed")
        return
    img = Image.new("RGB", (900, 700), "white")
    draw = ImageDraw.Draw(img)
    for i in range(60):
        draw.line((0, i * 12, 900, i * 9), fill=(i * 4, 90, 200 - i * 3), width=2)
    draw.text((40, 40), "Screenshot-like PNG", fill="black")
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "s.png"), os.path.join(d, "o.png")
        img.save(src, compress_level=1)
        _i, ok, msg, orig, new = nexus.process_image(src, out, 78, 0, "PNG", True, "balanced")
        assert ok, msg
        plain = len(nexus.Image.open(src).tobytes())
        assert new < orig
        with Image.open(out) as res:
            assert ImageChops.difference(res.convert("RGB"), img).getbbox() is None, "pixels identical"


def test_translations_complete():
    """The languages must match key for key: a missing one shows the reader
    the internal key name instead of a sentence."""
    ru = set(TRANSLATIONS["ru"])
    en = set(TRANSLATIONS["en"])
    assert ru == en, f"differ: {sorted(ru ^ en)[:10]}"


if __name__ == "__main__":
    fails = 0  # noqa: E303
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                fails += 1
                print(f"FAIL {name}: {e}")
    print("=" * 40)
    print("ALL OK" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)
