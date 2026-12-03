# Nexus Optimizer 4.0.0

A new interface in the Windows 11 style. Everything the program did before works as before; settings, file names and scan sessions carry over.

## Look and feel

- Built on Qt (PySide6) instead of Tk: a native Windows window; Qt itself rescales the window when it moves to a monitor with another scale, instead of the whole interface being rebuilt.
- Windows 11 design: navigation pane with a sliding selection mark, cards, toggle switches, rounded controls, Segoe UI Variable, light and dark themes that follow Windows (Settings → Theme: Auto / Dark / Light), Mica backdrop on Windows 11 22H2 and later, dark title bar in the dark theme. Windows 10 is fully supported with the same look on a solid background.
- Notifications slide in at the bottom right, with "Open folder" after a run.
- Settings and Support are pages of the window, as in Windows Settings.
- Dragging files onto the window highlights the area they go to.
- The command row above a list folds its labels into icons with tooltips when the window is narrow.

## Smaller scanned documents

- A document scanned on white paper (letters, forms, crew lists, certificates) is stored in layers, as office scanners' "high compression PDF" does: the text as a crisp 1-bit layer at up to 300 dpi, the paper as a light 100 dpi picture, and coloured ink (blue stamps, signatures, pen) through a mask of its own with its own colour, so black text stays black and a stamp stays blue. An A4 page takes about 80–100 KB in the Smart profile (it was 130–300 KB), with sharper letters than before. Scanner → Save PDF with compression uses the same profiles.
- The text layer uses the highest of 300, 240 or 200 dpi that keeps the page within about 100 KB (Balanced about 90, Strong about 65, Maximum about 60 KB); a dense page of small print still reads well at 200 dpi.
- Every layered page is drawn back at reading size and compared with the scan: it must be at least as faithful as the JPEG it replaces, otherwise the JPEG stays. Tinted or aged paper, photographs and grey shading keep the JPEG; the High quality profile never uses layers.
- Scans at exactly 200 dpi now count as text scans (rounding kept them on JPEG).
- Checked: MuPDF, PDFium (Edge, Chrome), Poppler and Ghostscript show layered pages correctly; rotated pages, an image shared by several pages, page margins, ICC profiles, invisible OCR text, grey mode, target size and compressing a file twice all keep working. JPEG 2000 was measured as an alternative and was 55 % larger at the same fidelity, so JPEG stays.

## Faster

- File lists show thousands of files at once (only the visible rows are drawn); 300 photos appear immediately.
- The scanner page grid draws only visible thumbnails; selection, rotation and reordering stay instant with large sessions.

## Scanner

- Page selection works like Explorer: click, Ctrl, Shift, Ctrl+A, the round check mark; a click on empty space clears it.
- Dragging pages out to Explorer, mail or a messenger (as PDF or JPG) and dropping them back to reorder work as before.

## History

- The history of operations is now kept across sessions (up to 1000 operations) until you clear it on the History page; the totals count every kept operation. Closing still clears the lists and temporary scans.

## Fixes

- "Open folder" in notifications opens the folder again (it did nothing).
- The program starts when it was last closed on a monitor left of or above the main one (a negative window position stopped the start).
- Windows and dialogs fit small screens (1024 × 768, or 1366 × 768 at 125 %); a short window shrinks the file list instead of squashing input fields.
- Settings are no longer lost when Windows briefly locks settings.json (antivirus, another thread reading it).
- A notification shown on a page that is not on screen goes away on time.
- DPI fields are labelled for photos and the background; the scanner log tells what the saved PDF holds ("text 300 dpi, background 100 dpi").
- Long switch labels in the scanner column wrap instead of being cut; the drag-out format shows "PDF" in full.
- Scanner: restoring an original waits for a running rotation; the recovery window runs one operation at a time.
- Clearing or shrinking a list of thousands of files is instant.

## Changes in detail

- The PDF file name template, the photo template and the scanner's compression quality keep their values exactly as in 3.12.
- Removed: CustomTkinter, tkinterdnd2, Tcl/Tk. Added: PySide6 6.12 (LGPL-3.0, see THIRD_PARTY_NOTICES.md).
- The freeze log (nexus.log, "UI stall") stays.

## Verification

- tests/test_lifecycle.py, test_pages_ui.py, test_settings.py and the scanner end-to-end test drive the real Qt window (offscreen on Linux, the desktop on Windows): every setting, every section, close and reopen, cancellation while busy, comparison window, recovery window, themes, language switch, restart.
