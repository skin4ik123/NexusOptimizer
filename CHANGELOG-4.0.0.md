# Nexus Optimizer 4.0.0

A new interface in the Windows 11 style. Everything the program did before works as before; settings, file names and scan sessions carry over.

## Look and feel

- Built on Qt (PySide6) instead of Tk: a native Windows window; Qt itself rescales the window when it moves to a monitor with another scale, instead of the whole interface being rebuilt.
- Windows 11 design: navigation pane with a sliding selection mark, cards, toggle switches, rounded controls, Segoe UI Variable, light and dark themes that follow Windows (Settings → Theme: Auto / Dark / Light), Mica backdrop on Windows 11 22H2 and later, dark title bar in the dark theme. Windows 10 is fully supported with the same look on a solid background.
- Notifications slide in at the bottom right, with "Open folder" after a run.
- Settings and Support are pages of the window, as in Windows Settings.
- Dragging files onto the window highlights the area they go to.
- The command row above a list folds its labels into icons with tooltips when the window is narrow.

## Faster

- File lists show thousands of files at once (only the visible rows are drawn); 300 photos appear immediately.
- The scanner page grid draws only visible thumbnails; selection, rotation and reordering stay instant with large sessions.

## Scanner

- Page selection works like Explorer: click, Ctrl, Shift, Ctrl+A, the round check mark; a click on empty space clears it.
- Dragging pages out to Explorer, mail or a messenger (as PDF or JPG) and dropping them back to reorder work as before.

## Changes in detail

- The PDF file name template, the photo template and the scanner's compression quality keep their values exactly as in 3.12.
- Removed: CustomTkinter, tkinterdnd2, Tcl/Tk. Added: PySide6 6.12 (LGPL-3.0, see THIRD_PARTY_NOTICES.md).
- The freeze log (nexus.log, "UI stall") stays.

## Verification

- tests/test_lifecycle.py, test_pages_ui.py, test_settings.py and the scanner end-to-end test drive the real Qt window (offscreen on Linux, the desktop on Windows): every setting, every section, close and reopen, cancellation while busy, comparison window, recovery window, themes, language switch, restart.
