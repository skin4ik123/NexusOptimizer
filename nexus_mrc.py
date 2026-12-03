"""Layered ("MRC") encoding of a scanned document page on white paper.

A page scan becomes three images, as office scanners' "high compression PDF"
does:

* the text: 1-bit CCITT G4 mask at up to 300 dpi, so letters stay crisp;
* the paper: the scan with the text painted out, at about 100 dpi (JPEG);
* the ink colour: one colour per ~1 mm block at 25 dpi (JPEG), painted
  through the text mask, so blue stamps and signatures keep their colour.

Only pages that are mostly white paper are taken. Tinted or aged paper,
photographs and anything the layers would not reproduce stay with the
ordinary JPEG path: every result is rendered back at reading size and
compared with the scan, and it must be at least as faithful as the JPEG it
replaces. Pillow only (no numpy), so it runs in the PDF worker's thread pool.
"""
from __future__ import annotations

import io
from typing import Optional

from PIL import Image, ImageChops, ImageFilter, ImageMath, ImageStat

FG_DPI = 25          # ink colour: a block of about 1 mm
VIEW_DPI = 75        # fidelity is judged at reading size
MASK_DPIS = (300, 240, 200)   # text mask: the highest that fits the budget
MIN_PAPER_LEVEL = 200         # median paper brightness: white office paper
MAX_PAPER_CHROMA = 18         # tinted paper stays JPEG
MIN_PAPER_SHARE = 0.50        # at least half the page is bare paper
MAX_PHOTO_SHARE = 0.02        # flat mid-tones (photographs, shading)


def _percentile(hist, q):
    total = sum(hist)
    acc = 0
    for value, count in enumerate(hist):
        acc += count
        if acc >= total * q:
            return value
    return 255


def _diff_stats(a, b):
    """Mean and 99.5th percentile of the absolute difference (grey)."""
    hist = ImageChops.difference(a, b).histogram()
    total = sum(hist) or 1
    mean = sum(v * c for v, c in enumerate(hist)) / total
    acc = 0
    for value in range(255, -1, -1):
        acc += hist[value]
        if acc > total * 0.005:
            return mean, value
    return mean, 0


def _grow(mask, radius):
    """Dilate a 0/255 mask by `radius` pixels with shifted copies (MaxFilter
    is several times slower on a 300 dpi page)."""
    out = mask
    for d in range(1, radius + 1):
        out = ImageChops.lighter(out, ImageChops.offset(mask, d, 0))
        out = ImageChops.lighter(out, ImageChops.offset(mask, -d, 0))
    rows = out
    for d in range(1, radius + 1):
        out = ImageChops.lighter(out, ImageChops.offset(rows, 0, d))
        out = ImageChops.lighter(out, ImageChops.offset(rows, 0, -d))
    return out


def _jpeg(img, quality):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def g4_stream(bw) -> Optional[tuple]:
    """CCITT G4 data of a mode "1" image and the BlackIs1 value under which
    a PDF reader decodes each pixel to the value it has in `bw`."""
    buf = io.BytesIO()
    bw.save(buf, "TIFF", compression="group4", tiffinfo={278: bw.size[1]})
    with Image.open(io.BytesIO(buf.getvalue())) as tiff:
        offsets, counts = tiff.tag_v2.get(273), tiff.tag_v2.get(279)
        photometric = tiff.tag_v2.get(262)
    if not offsets or len(offsets) != 1 or photometric not in (0, 1):
        return None
    return buf.getvalue()[offsets[0]:offsets[0] + counts[0]], photometric == 1


def encode(img, dpi: float, budget: int, bg_dpi: float = 100, bg_quality: int = 50,
           fg_quality: int = 50, compare_jpeg: Optional[bytes] = None) -> Optional[dict]:
    """Layers of a page scan `img` ("L" or "RGB") scanned at `dpi`, or None
    when the page is not a document on white paper or the layers would show it
    worse than `compare_jpeg` (the JPEG this would replace)."""
    if img.mode not in ("L", "RGB") or dpi < MASK_DPIS[-1] * 0.98:
        return None
    gray = img.convert("L") if img.mode == "RGB" else img
    width, height = gray.size
    # Local paper colour: the bright envelope of a ~220 px copy.
    step = max(1, round(max(width, height) / 220))
    small = img.reduce(step) if step > 1 else img
    paper = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.BoxBlur(2))
    paper_gray = paper.convert("L") if paper.mode == "RGB" else paper
    level = _percentile(paper_gray.histogram(), 0.5)
    if level < MIN_PAPER_LEVEL:
        return None
    if paper.mode == "RGB":
        r, g, b = paper.split()
        chroma = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                     ImageChops.darker(ImageChops.darker(r, g), b))
        if _percentile(chroma.histogram(), 0.5) > MAX_PAPER_CHROMA:
            return None
    view_step = max(1, round(dpi / VIEW_DPI))
    view = gray.reduce(view_step)
    paper_view = paper_gray.resize(view.size, Image.Resampling.BILINEAR)
    near_paper = ImageChops.darker(
        ImageChops.subtract(paper_view, view).point(lambda d: 255 if d < 30 else 0),
        paper_view.point(lambda p: 255 if p >= level - 25 else 0))
    if ImageStat.Stat(near_paper).mean[0] / 255 < MIN_PAPER_SHARE:
        return None
    spread = ImageChops.subtract(view.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MaxFilter(3)),
                                 view.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MinFilter(3)))
    flat_mid = ImageChops.darker(spread.point(lambda s: 255 if s < 20 else 0),
                                 view.point(lambda v: 255 if 60 < v < level - 50 else 0))
    if ImageStat.Stat(flat_mid).mean[0] / 255 > MAX_PHOTO_SHARE:
        return None

    # Ink: weak contrast against the local paper that touches a strong core.
    # Stains and paper grain have no core; faint strokes of a letter do.
    strong_at = paper_gray.point(lambda p: max(0, min(int(p * 0.60), p - 60)))
    weak_at = paper_gray.point(lambda p: max(0, min(int(p * 0.80), p - 32)))
    strong = ImageChops.subtract(strong_at.resize((width, height), Image.Resampling.BILINEAR), gray)
    strong = strong.point(lambda d: 255 if d else 0)
    weak = ImageChops.subtract(weak_at.resize((width, height), Image.Resampling.BILINEAR), gray)
    weak = weak.point(lambda d: 255 if d else 0)
    ink = ImageChops.darker(weak, _grow(strong, 2))

    # Paper layer: ink painted over with the paper colour, at ~100 dpi.
    paper_full = paper.resize((width, height), Image.Resampling.BILINEAR)
    bg_step = max(1, round(dpi / max(50.0, bg_dpi)))
    background = Image.composite(paper_full, img, _grow(ink, 2)).reduce(bg_step)
    bg_data = _jpeg(background, bg_quality)

    # Ink colour from the glyph cores (edges would turn black text grey);
    # blocks without ink take the page's mean ink colour, which keeps the
    # tiny JPEG smooth.
    fg_step = max(1, round(dpi / FG_DPI))
    fg_size = (max(1, width // fg_step), max(1, height // fg_step))
    share = ImageStat.Stat(strong).mean[0] / 255
    if share < 0.0003:
        foreground = Image.new(img.mode, fg_size, 0)
    else:
        inked = Image.composite(img, Image.new(img.mode, img.size, 0), strong)
        mean_ink = [m / share for m in ImageStat.Stat(inked).mean]
        cover = strong.reduce(fg_step)
        bands = [ImageMath.lambda_eval(
            lambda a: (a["m"] * 255 / (a["c"] + 0.0001)) * (a["c"] > 6) + a["i"] * (a["c"] <= 6),
            m=band, c=cover, i=mean).convert("L")
            for band, mean in zip(inked.reduce(fg_step).split(), mean_ink)]
        foreground = Image.merge(img.mode, bands) if len(bands) > 1 else bands[0]
    fg_data = _jpeg(foreground, fg_quality)

    # Text mask: the highest resolution within the budget.
    chosen = None
    for mask_dpi in MASK_DPIS:
        if mask_dpi > dpi * 1.02:
            continue
        if mask_dpi >= dpi * 0.98:
            scaled = ink
        else:
            size = (max(16, round(width * mask_dpi / dpi)), max(16, round(height * mask_dpi / dpi)))
            scaled = ink.resize(size, Image.Resampling.BOX).point(lambda v: 255 if v >= 112 else 0)
        bw = scaled.point(lambda v: 0 if v else 255, "1")   # ink is black (0)
        stream = g4_stream(bw)
        if stream is None:
            return None
        chosen = (bw, stream)
        if len(stream[0]) + len(bg_data) + len(fg_data) <= budget:
            break
    if chosen is None:
        return None
    bw, (mask_data, black_is_1) = chosen

    # What a viewer shows, at reading size, against the scan.
    coverage = bw.convert("L").resize(view.size, Image.Resampling.BOX)   # 255 = paper
    shown = Image.composite(background.convert("L").resize(view.size, Image.Resampling.BILINEAR),
                            foreground.convert("L").resize(view.size, Image.Resampling.BILINEAR),
                            coverage)
    mean, peak = _diff_stats(shown, view)
    if compare_jpeg is not None:
        with Image.open(io.BytesIO(compare_jpeg)) as other:
            other.draft("L", view.size)
            other = other.convert("L").resize(view.size, Image.Resampling.BOX)
        other_mean, other_peak = _diff_stats(other, view)
        if mean > other_mean + 0.3 or peak > other_peak + 12:
            return None
    return {
        "mask": mask_data, "mask_size": bw.size, "black_is_1": black_is_1,
        "bg": bg_data, "bg_size": background.size, "bg_mode": background.mode,
        "fg": fg_data, "fg_size": foreground.size, "fg_mode": foreground.mode,
        "bytes": len(mask_data) + len(bg_data) + len(fg_data),
    }
