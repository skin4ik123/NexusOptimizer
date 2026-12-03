# -*- mode: python ; coding: utf-8 -*-
"""Build spec for Nexus Optimizer: a portable onefile exe and the onedir tree
that the installer ships."""
import os
from PyInstaller.utils.hooks import collect_all

# No "twain" here: TWAIN is called through a first-party ctypes binding, so no
# separate package is needed (see requirements.txt).
hiddenimports = ["pymupdf", "oxipng", "nexus_ui.app", "nexus_ui.sections.files",
                 "nexus_ui.sections.scan", "nexus_ui.sections.pages", "nexus_ui.dialogs",
                 "PIL.Image", "PIL.ImageOps", "PIL.ImageStat"]
datas, binaries = [], []
for pkg in ("imageio_ffmpeg", "comtypes", "pikepdf", "pillow_heif"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# The scanner worker (scanner/build_scanner.ps1): NexusScan64.exe and
# NexusScan32.exe with their own TWAIN managers in x64/ and x86/. Shipped as
# data, so PyInstaller copies the folder as it is, into scan/ of the bundle.
if not os.path.exists(os.path.join("scanner", "out", "NexusScan64.exe")):
    raise SystemExit("scanner/out is missing: run scanner\\build_scanner.ps1 first")
datas += [(os.path.join("scanner", "out"), "scan")]

a = Analysis(
    ["NexusPDFOptimizer.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # pymupdf.layout / pymupdf4llm / onnxruntime: the AI text-layout stack
    # PyMuPDF 2 declares as dependencies; it is installed with --no-deps
    # (requirements-pymupdf.txt) and must never end up in the build.
    # The window is Qt (PySide6): Tcl/Tk is not used any more.
    excludes=["numpy", "pandas", "scipy", "matplotlib", "onnxruntime",
              "pymupdf.layout", "pymupdf4llm", "pymupdf_layout",
              "PyQt5", "PyQt6", "IPython", "tkinter", "_tkinter", "customtkinter",
              "tkinterdnd2", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtNetwork", "PySide6.QtOpenGL", "PySide6.QtPdf"],
    noarchive=False,
)

# The PyInstaller hook for PyMuPDF 2 collects every data file of the package:
# about 50 MB of ONNX layout/table models (pymupdf.layout) and the C/C++
# development files. Nexus Optimizer uses neither; with them the installer
# grew from 72 to 120 MB. PyMuPDF 1.x shipped no data files at all.
_UNUSED_DATA = ("pymupdf/layout/", "pymupdf/mupdf-devel/", "pymupdf4llm/")
a.datas = [d for d in a.datas if not d[0].replace("\\", "/").startswith(_UNUSED_DATA)]
# Qt: widgets paint in software, so the software OpenGL renderer (20 MB) is
# never loaded; Qt's own translations are not used (the program has its own).
a.binaries = [b for b in a.binaries if os.path.basename(b[0]).lower() != "opengl32sw.dll"]
a.datas = [d for d in a.datas if "/translations/" not in d[0].replace("\\", "/")]

pyz = PYZ(a.pure)

# The PyInstaller splash screen is deliberately unused: there must be exactly
# one loading window, and the application draws its own (_boot_splash_thread).
_icon = "nexus.ico" if os.path.exists("nexus.ico") else None

# 1) Portable single file: dist/NexusOptimizer.exe
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="NexusOptimizer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=_icon,
)

# 2) onedir build for the installer: dist/NexusOptimizer/. Nothing is unpacked
# at startup, so the program opens in under a second. The modules (ffmpeg,
# Qt, comtypes, HEIF) live in _internal next to the exe.
exe_dir = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NexusOptimizer",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon=_icon,
)
coll = COLLECT(
    exe_dir,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="NexusOptimizer",
)
