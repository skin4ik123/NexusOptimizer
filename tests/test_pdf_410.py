"""Contrast, layered scan fidelity and memory regressions on synthetic pages."""
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf as fitz
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import NexusPDFOptimizer as nexus
import nexus_mrc


def _page(path, width, height, pattern):
    with fitz.open() as doc:
        page = doc.new_page(width=width, height=height)
        page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
        if pattern != "white":
            x0 = width - 1 if pattern == "edge" else 0
            x1 = 200 if pattern == "half" else width
            page.draw_rect((x0, 0, x1, height), color=None, fill=(0, 0, 0))
        doc.save(path)


def test_blank_and_black_pages_including_antialiased_edges():
    with tempfile.TemporaryDirectory() as tmp:
        for width, height in [(595, 842), (596, 842), (596, 841), (595, 841)]:
            paths = {}
            for kind in ("white", "black", "half", "edge"):
                paths[kind] = str(Path(tmp) / f"{kind}-{width}-{height}.pdf")
                _page(paths[kind], width, height, kind)
                assert nexus._pdf_output_ok(paths[kind], 1, paths[kind])
            for solid in ("black", "white"):
                assert not nexus._pdf_output_ok(paths[solid], 1, paths["half"])
            # A mark confined to the final column still counts in the full render.
            assert not nexus._pdf_output_ok(paths["white"], 1, paths["edge"])


def test_contrast_preserves_thresholds_and_ignores_row_padding():
    for span in (0, 3, 4, 15, 16, 255):
        pix = SimpleNamespace(width=2, height=2, x=0, y=0, stride=3,
                              samples=bytes([0, span, 255] * 2))
        page = SimpleNamespace(rect=fitz.Rect(0, 0, 4, 4), get_pixmap=lambda **kw: pix)
        assert nexus._pdf_page_contrast(page, fitz.Matrix(0.5, 0.5)) == (span, span)


def _scan(mode):
    img = Image.new(mode, (600, 800), "white")
    draw = ImageDraw.Draw(img)
    for y in range(30, 700, 25):
        for x in range(40, 500, 40):
            draw.rectangle((x, y, x + 18, y + 3), fill="black")
    if mode == "RGB":
        draw.ellipse((400, 670, 520, 790), outline=(30, 65, 170), width=6)
    jpg = io.BytesIO()
    img.resize((260, 347), Image.Resampling.LANCZOS).save(jpg, "JPEG", quality=55)
    return img, jpg.getvalue()


def test_layered_cutoff_is_exclusive_and_keeps_fidelity_checks():
    if not nexus.HAS_G4:
        return
    for mode in ("L", "RGB"):
        img, jpg = _scan(mode)
        before = img.tobytes()
        ref = nexus_mrc.encode(img, 300, 100000, compare_jpeg=jpg)
        assert ref and bool(ref["tint"]) == (mode == "RGB")
        with patch.object(nexus_mrc, "g4_stream") as encode_mask:
            assert nexus_mrc.encode(img, 300, 100000, compare_jpeg=jpg, max_bytes=1) is None
            encode_mask.assert_not_called()
        with patch.object(nexus_mrc, "_tile_errors", wraps=nexus_mrc._tile_errors) as tiles:
            assert nexus_mrc.encode(img, 300, 100000, compare_jpeg=jpg, max_bytes=ref["bytes"]) is None
            tiles.assert_not_called()
            result = nexus_mrc.encode(img, 300, 100000, compare_jpeg=jpg, max_bytes=ref["bytes"] + 0.5)
            assert result == ref and tiles.call_count == 2
        assert img.tobytes() == before


def test_size_cutoff_does_not_preempt_lower_resolution_mask():
    if not nexus.HAS_G4:
        return
    img, _ = _scan("L")
    large = nexus_mrc.encode(img, 300, 100000)
    small = nexus_mrc.encode(img, 300, 1)
    assert small["bytes"] < large["bytes"]
    assert nexus_mrc.encode(img, 300, 1, max_bytes=large["bytes"]) == small


def test_encoded_paper_is_checked_instead_of_uncompressed_pixels():
    if not nexus.HAS_G4:
        return
    img, jpg = _scan("L")
    encode = nexus_mrc._jpeg

    def black_paper(image, *args, **kwargs):
        return encode(Image.new(image.mode, image.size, 0), *args, **kwargs)

    with patch.object(nexus_mrc, "_jpeg", black_paper):
        assert nexus_mrc.encode(img, 300, 100000, compare_jpeg=jpg) is None


def test_large_scan_reserves_working_buffers_in_addition_to_samples():
    w, h = 2480, 3508
    job = dict(w=w, h=h, n=3, samples=range(w * h * 3), new_w=1075, new_h=1520,
               gray=False, layers=True, bilevel=(w, h))
    size = nexus._pdf_encode_memory(job)
    assert size > len(job["samples"]) * 4
    assert nexus.PDF_INFLIGHT_BYTES // size == 2
    assert nexus._pdf_encode_memory(dict(job, gray=True)) < size
    assert nexus._pdf_encode_memory(dict(job, bilevel=None)) < size


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print("PASS", name, flush=True)
