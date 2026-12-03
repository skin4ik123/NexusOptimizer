# Nexus Optimizer 3.12.0

Includes everything from 3.11.1 (taskbar icon, smoother window, faster lists, originals reliably moved to original/).

## Smaller files

- Black-and-white text scans become 1-bit CCITT G4 pages at 300 dpi instead of 130 dpi JPEG: in tests a plain text scan from an office MFP came out about 2.3 to 2.7 times smaller and noticeably sharper (no JPEG blur or paper noise). This happens only when nothing would be lost: pages with any colour (a blue signature, a stamp, a logo), grey areas (shading, photos), tinted or aged paper, or pale marks such as pencil notes keep every grey level as before. The "Quality" profile and a custom quality of 85 or more never use 1-bit. The smaller of the 1-bit and the JPEG result is kept.
- Embedded fonts are reduced to the glyphs the document uses. PDFs exported from Word or LibreOffice with whole fonts shrank by up to two thirds in tests (4.7 MB → 190 KB with the photos compressed too); typeset papers by 5–20 %. Text, copy-and-paste and rendering stay identical (checked page by page). PDFs with form fields or annotations keep their fonts whole, because typing into a field may need glyphs that are not on the page yet.
- PNG results are re-optimised losslessly with oxipng in Balanced and Maximum modes: 10–60 % smaller (30 % on average in tests), pixels, transparency, ICC profile and DPI identical. It runs in a background process, so the window stays responsive.
- JPEG photos are unchanged: alternative encoders (mozjpeg, jpegli) were measured on real photos and did not beat the current encoder at equal quality.

## Faster

- A PDF that cannot be made smaller is recognised before the full page-by-page check of the result: a 300-page text book took 15 s to report "already optimized", now 8 s.

## Settings

- Every setting was re-checked through the real window after these changes (tests/test_settings.py, 90+ checks: all PDF, photo and video profiles, custom values, grey mode, originals, output folder, file names, subfolders, target size, workers, sorting, merge, scanner Save PDF, themes, language, restart).
- Fixed: the PDF file name template was overwritten by the photo template every time photos were compressed (both used one stored value). PDF now keeps its own; a template saved by 3.11 carries over.
- Fixed: an empty photo file name template (keep the original name) came back as "{name}_nexus" after a restart.
- Fixed: the scanner's custom compression quality showed 55 on first start although its form and the Smart profile use 68.
- Fixed: the freeze log could record short pauses (0.1 s) as freezes.

## Libraries

- PyMuPDF 2.2 (MuPDF 1.28.6), Pillow 13, CustomTkinter 6, pikepdf 10.18, tkinterdnd2 0.7, FFmpeg 9.0.2 (imageio-ffmpeg 0.8.2), pillow-heif 1.9, new: pyoxipng 9.1 (MIT). Same output sizes for photos and PDFs on the benchmark set; PDF compression 6–10 % faster.
- PyMuPDF 2 lists an optional AI text-layout stack (onnxruntime, numpy and others, about 120 MB) as dependencies; Nexus Optimizer uses only the core: it is installed without them (requirements-pymupdf.txt) and the build leaves out the ~50 MB of ONNX layout models the package ships. The installer grows only by the newer FFmpeg (72 → 77 MB).

## Verification

- tests/test_settings.py: every user setting through the window (also run by the Windows build, with its own FFmpeg).
- tests/test_packaged.py: the installed program's worker produces 1-bit G4 and runs oxipng (catches a build that left libtiff or oxipng out).
- tests/test_core.py: 1-bit path (polarity, also for inverted /Decode sources; 300 dpi kept; page matches the original), refusals (blue signature, grey shading, pale pencil, Quality profile), font subsetting with identical text and whole fonts in forms, lossless PNG. Existing scan tests keep checking the JPEG path with a photo block on the page.
- Benchmark set (Wikimedia Commons photos and scans, IRS forms and a 300-page publication, arXiv papers, generated MFP scans and Word-like PDFs): 69.2 MB → 20.6 MB, previously 22.6 MB.
