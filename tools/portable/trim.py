"""Remove unused wheel extras from the private staging tree."""
from pathlib import Path
import shutil
site = Path(__file__).resolve().parent/"dist/runtime/lib"
for name in ("bin", "pymupdf/layout", "pymupdf/mupdf-devel", "pymupdf4llm"):
    p = site/name
    if p.is_dir(): shutil.rmtree(p)
qt=site/"PySide6"
modules={"Core","Gui","Widgets","Svg","Test"}
keep={f"Qt6{name}.dll" for name in modules}|{f"Qt{name}.pyd" for name in modules}
for p in qt.iterdir():
    if p.is_dir():
        if p.name not in {"support","plugins"}: shutil.rmtree(p)
    elif p.suffix in {".exe",".lib",".pyi"} or p.name in {"opengl32sw.dll","pyside6qml.abi3.dll"} or (p.name.startswith("Qt") and p.name not in keep):
        p.unlink()
for p in (qt/"plugins").iterdir():
    if p.is_dir() and p.name not in {"platforms","imageformats","iconengines","styles"}: shutil.rmtree(p)
for name in ("plugins/platforms/qdirect2d.dll","plugins/imageformats/qpdf.dll"):
    (qt/name).unlink(missing_ok=True)
