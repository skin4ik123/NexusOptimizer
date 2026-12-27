"""Layered ("MRC") encoding of a scanned document page on white paper.

A page scan becomes three images, as office scanners' "high compression PDF"
does:

* the text: 1-bit CCITT G4 mask at up to 300 dpi, so letters stay crisp;
* the paper: the scan with the text painted out, at about 100 dpi (JPEG);
* black text in one grey through its mask, and coloured ink (stamps,
  signatures, pen) through a mask of its own with one colour per ~1 mm
  block at 25 dpi (JPEG 4:4:4), so black stays black and a blue stamp stays blue.

Only pages that are mostly white paper are taken. Tinted or aged paper,
photographs and anything the layers would not reproduce stay with the
ordinary JPEG path: every result is rendered back at reading size and
compared with the scan, and it must be at least as faithful as the JPEG it
replaces, over the whole page and in every ~5 mm square in colour (a photo
or a coloured field covers too little of a page to move its mean). Pillow only (no numpy), so it runs in the PDF worker's thread pool.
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
COLOUR_CHROMA = 40            # ink this colourful is a stamp, signature or pen
TILE = 16                     # fidelity is also checked in ~5 mm squares (at VIEW_DPI)
TILE_RATIO, TILE_SLACK = 1.5, 8   # a square may not look worse than 1.5 x the JPEG's error + 8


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


def _jpeg(img, quality, full_colour=False):
    buf = io.BytesIO()
    # 4:4:4 keeps thin coloured lines and small colour areas their own colour;
    # the default 4:2:0 averages colour over 2 x 2 pixels and mixes neighbours
    # (a red seal next to blue text turned purple)
    img.save(buf, "JPEG", quality=quality, optimize=True, subsampling=0 if full_colour else 2)
    return buf.getvalue()


def _fill_under_ink(small, keep, fallback, radius=4):
    """The paper layer under the text: each pixel the ink covered takes the
    colour of the paper right around it (normalised box average of uncovered
    pixels), so text in a highlighter band or on a coloured field leaves no
    white halo. Where no uncovered pixel is near, the paper estimate stays."""
    premultiplied = ImageChops.multiply(small, keep.convert(small.mode))
    num = premultiplied.filter(ImageFilter.BoxBlur(radius))
    den = keep.filter(ImageFilter.BoxBlur(radius))
    bands = [ImageMath.lambda_eval(
        lambda a: (a["n"] * 255) / (a["d"] + 0.0001) * (a["d"] > 10) + a["f"] * (a["d"] <= 10),
        n=n, d=den, f=f).convert("L") for n, f in zip(num.split(), fallback.split())]
    filled = Image.merge(small.mode, bands) if len(bands) > 1 else bands[0]
    return Image.composite(small, filled, keep)


def _tile_errors(shown, scan):
    """Mean of the worst colour channel's difference in every TILE square,
    after a 3 x 3 blur of both: the staircase of 1-bit letter edges (a 200 dpi
    mask) is not a difference anyone sees, flat patches on a photo are."""
    shown, scan = shown.filter(ImageFilter.BoxBlur(1)), scan.filter(ImageFilter.BoxBlur(1))
    channels = ImageChops.difference(shown, scan).split()
    worst = channels[0]
    for channel in channels[1:]:
        worst = ImageChops.lighter(worst, channel)
    return worst.reduce(TILE) if min(worst.size) >= TILE else worst.reduce(max(1, min(worst.size)))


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
           fg_quality: int = 50, compare_jpeg: Optional[bytes] = None,
           max_bytes: Optional[float] = None) -> Optional[dict]:
    """Layers of a page scan `img` ("L" or "RGB") scanned at `dpi`, or None
    when the page is not a document on white paper or the layers would show it
    worse than `compare_jpeg` (the JPEG this would replace). `max_bytes` is
    an exclusive cutoff for the final size. Unlike the soft mask budget, it
    must not change which mask resolution is tried or selected."""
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
    # Full-resolution masks take ~8 MiB each at 300 dpi. Drop references
    # after the last use; never close images which may alias the input.
    del weak

    # Paper layer at ~100 dpi: under the ink, the colour of the paper around it.
    bg_step = max(1, round(dpi / max(50.0, bg_dpi)))
    keep = ImageChops.invert(_grow(ink, 2)).reduce(bg_step)          # share of paper per pixel
    keep = keep.point(lambda v: 255 if v > 230 else (0 if v < 60 else v))
    small = img.reduce(bg_step) if bg_step > 1 else img
    background = _fill_under_ink(small, keep, paper.resize(small.size, Image.Resampling.BILINEAR))
    del small, keep
    colourful = False
    if background.mode == "RGB":
        r, g, b = background.split()
        spread = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                     ImageChops.darker(ImageChops.darker(r, g), b))
        colourful = sum(spread.histogram()[30:]) > spread.size[0] * spread.size[1] * 0.002
    bg_data = _jpeg(background, bg_quality, full_colour=colourful)
    if max_bytes is not None and len(bg_data) >= max_bytes:
        return None

    # Black text and coloured ink (stamps, signatures, pen) get separate
    # masks: black stays black, and a stamp's blue never mixes with the text
    # printed under it.
    colored = None
    if img.mode == "RGB":
        r, g, b = img.split()
        chroma = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                     ImageChops.darker(ImageChops.darker(r, g), b))
        # a 3 x 3 mean removes the colour fringes JPEG leaves on black
        # letters; stamp and pen strokes keep their colour
        tinted = chroma.filter(ImageFilter.BoxBlur(1)).point(lambda c: 255 if c > COLOUR_CHROMA else 0)
        colored = ImageChops.darker(ink, tinted)
        del r, g, b, chroma, tinted
        if ImageStat.Stat(colored).mean[0] / 255 < 0.00002:
            colored = None
    black = ink if colored is None else ImageChops.subtract(ink, colored)

    # Black ink is one grey, taken from the glyph cores (edges would make it pale).
    cores = ImageChops.darker(strong, black)
    share = ImageStat.Stat(cores).mean[0] / 255
    ink_level = 30
    if share >= 0.0002:
        ink_level = int(ImageStat.Stat(Image.composite(gray, Image.new("L", gray.size, 0), cores)).mean[0] / share)
    ink_level = max(0, min(120, ink_level))
    del ink, strong, cores, gray

    # Coloured ink: the mean colour of its pixels per ~1 mm block; empty
    # blocks take the page's mean ink colour, which keeps the tiny JPEG smooth.
    foreground, fg_data = None, b""
    if colored is not None:
        fg_step = max(1, round(dpi / FG_DPI))
        cshare = ImageStat.Stat(colored).mean[0] / 255
        inked = Image.new("RGB", img.size, 0)
        inked.paste(img, None, colored)
        mean_ink = [m / cshare for m in ImageStat.Stat(inked).mean]
        cover = colored.reduce(fg_step)
        bands = [ImageMath.lambda_eval(
            lambda a: (a["m"] * 255 / (a["c"] + 0.0001)) * (a["c"] > 6) + a["i"] * (a["c"] <= 6),
            m=band, c=cover, i=mean).convert("L")
            for band, mean in zip(inked.reduce(fg_step).split(), mean_ink)]
        foreground = Image.merge("RGB", bands)
        del inked
        fg_data = _jpeg(foreground, max(fg_quality, 70), full_colour=True)   # a few KB

    # Masks: the highest resolution within the budget.
    def mask_at(source, mask_dpi):
        if mask_dpi >= dpi * 0.98:
            scaled = source
        else:
            size = (max(16, round(width * mask_dpi / dpi)), max(16, round(height * mask_dpi / dpi)))
            scaled = source.resize(size, Image.Resampling.BOX).point(lambda v: 255 if v >= 112 else 0)
        bw = scaled.point(lambda v: 0 if v else 255, "1")   # ink is black (0)
        return bw, g4_stream(bw)

    chosen = None
    for mask_dpi in MASK_DPIS:
        if mask_dpi > dpi * 1.02:
            continue
        text = mask_at(black, mask_dpi)
        tint = mask_at(colored, mask_dpi) if colored is not None else None
        if text[1] is None or (tint is not None and tint[1] is None):
            return None
        total = len(text[1][0]) + (len(tint[1][0]) if tint else 0) + len(bg_data) + len(fg_data)
        chosen = (text, tint, total)
        if total <= budget:
            break
    if chosen is None:
        return None
    text, tint, total = chosen
    del black, colored
    if max_bytes is not None and total >= max_bytes:
        return None

    # What a viewer shows, at reading size, against the scan.
    def cover_of(bw):
        return ImageChops.invert(bw.convert("L").resize(view.size, Image.Resampling.BOX))   # 255 = ink
    if compare_jpeg is not None:
        # Compare what will actually be embedded, including JPEG colour loss.
        with Image.open(io.BytesIO(bg_data)) as decoded:
            background = decoded.copy()
        if tint is not None:
            with Image.open(io.BytesIO(fg_data)) as decoded:
                foreground = decoded.copy()
    shown = background.convert("L").resize(view.size, Image.Resampling.BILINEAR)
    if tint is not None:
        shown = Image.composite(foreground.convert("L").resize(view.size, Image.Resampling.BILINEAR), shown,
                                cover_of(tint[0]))
    shown = Image.composite(Image.new("L", view.size, ink_level), shown, cover_of(text[0]))
    mean, peak = _diff_stats(shown, view)
    if compare_jpeg is not None:
        with Image.open(io.BytesIO(compare_jpeg)) as other:
            other.draft("L", view.size)
            other = other.convert("L").resize(view.size, Image.Resampling.BOX)
        other_mean, other_peak = _diff_stats(other, view)
        # 5 %: shrinking both to reading size shifts letter edges by a fraction
        # of a pixel, which is noise rather than a difference anyone sees
        if mean > other_mean * 1.05 + 0.3 or peak > other_peak + 12:
            return None
        # ...and nowhere on the page, in colour: a passport photo or a coloured
        # field covers a few per cent of the page, so ruining it hardly moves
        # the page's mean, but its squares give it away
        scan_rgb = img if img.mode == "RGB" else img.convert("RGB")
        if view_step > 1:
            scan_rgb = scan_rgb.reduce(view_step)
        shown_rgb = background.convert("RGB").resize(view.size, Image.Resampling.BILINEAR)
        if tint is not None:
            shown_rgb = Image.composite(foreground.convert("RGB").resize(view.size, Image.Resampling.BILINEAR),
                                        shown_rgb, cover_of(tint[0]))
        shown_rgb = Image.composite(Image.new("RGB", view.size, (ink_level,) * 3), shown_rgb, cover_of(text[0]))
        with Image.open(io.BytesIO(compare_jpeg)) as other:
            other_rgb = other.convert("RGB").resize(view.size, Image.Resampling.BOX)
        mine, theirs = _tile_errors(shown_rgb, scan_rgb), _tile_errors(other_rgb, scan_rgb)
        worse = ImageMath.lambda_eval(lambda a: (a["m"] > a["t"] * TILE_RATIO + TILE_SLACK) * 255,
                                      m=mine, t=theirs).convert("L")
        if worse.getbbox() is not None:
            return None
    return {
        "text": {"data": text[1][0], "size": text[0].size, "black_is_1": text[1][1]},
        "ink_level": ink_level,
        "tint": None if tint is None else {"data": tint[1][0], "size": tint[0].size, "black_is_1": tint[1][1]},
        "fg": fg_data, "fg_size": foreground.size if foreground else None,
        "bg": bg_data, "bg_size": background.size, "bg_mode": background.mode,
        "bytes": total,
    }
