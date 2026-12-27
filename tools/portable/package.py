"""Stage current source plus the scanner's release binaries. Optionally build a ZIP."""
import argparse, hashlib, shutil, struct, zipfile, re, sys
from pathlib import Path
base = Path(__file__).resolve().parent
d = base / "dist"
parser = argparse.ArgumentParser()
parser.add_argument("project",type=Path)
parser.add_argument("--scanner",type=Path,help="NexusScan output directory, defaults to <project>/scanner/out")
parser.add_argument("--zip",action="store_true",help="write archive and SHA256SUMS after successful staging")
parser.add_argument("--ui-only", action="store_true",help="stage only, without scanner binaries")
args = parser.parse_args()
if args.zip and args.ui_only: parser.error("The final ZIP must include release scanner workers.")
src = args.project.resolve()
scan = (args.scanner or src/"scanner/out").resolve()
def require(ok,text):
    if not ok: raise SystemExit(str(text))
def copy(f,to):
    require(f.is_file() and not f.is_symlink(), f"Not a file: {f}")
    to.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(f,to)
def sha(f):
    with f.open("rb") as fp: return hashlib.file_digest(fp,"sha256").hexdigest()
def pe(f, machine, laa=False):
    with open(f,"rb") as fp:
        require(fp.read(2)==b'MZ',f)
        fp.seek(60)
        fp.seek(struct.unpack("<I",fp.read(4))[0])
        hdr=fp.read(24)
        require(hdr[:4]==b'PE\0\0' and struct.unpack_from('<H',hdr,4)[0]==machine,f)
        if laa: require(struct.unpack_from('<H',hdr,22)[0]&32,f"Needs LARGEADDRESSAWARE: {f}")
require(re.search(r'^APP_VERSION\s*=\s*"4\.1\.0"',(src/"NexusPDFOptimizer.py").read_text(encoding="utf-8"),re.M),'Wrong APP_VERSION')
require(sha(src/"nexus.ico")==sha(base/"nexus.ico"),'Icon changed. Rebuild the launcher.')
pe(d/"NexusOptimizer.exe",0x8664)
for key in ("python313.dll","python3.dll","python313.zip","python313._pth","lib/PySide6/plugins/platforms/qwindows.dll","lib/pymupdf/_mupdf.pyd","lib/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe"):
    require((d/"runtime"/key).is_file(),key)
a = base/"staging-app"
require(not a.exists(),f"Inspect previous staging directory {a} before retrying.")
if not args.ui_only:
    import sys
    for bits,machine in ((64,0x8664),(32,0x14c)):
        helper=scan/f"NexusScan{bits}.exe"
        pe(helper,machine,bits==32)
        require((scan/(helper.name+".config")).is_file(),f"Missing {helper.name}.config")
        require(b'FakeWia' not in helper.read_bytes(),f"Test-only scanner helper: {helper}")
try:
    for f in [src/"NexusPDFOptimizer.py",*src.glob("nexus_*.py"),*src.glob("nexus_ui/**/*.py")]:
        compile(f.read_bytes(),str(f),"exec")
        copy(f,a/f.relative_to(src))
    for rel in ("requirements.txt","requirements-pymupdf.txt","scanner/build_scanner.ps1","scanner/twain/README.md"):
        copy(src/rel,a/rel)
    for pattern in ("*.cs","*.csproj","*.manifest"):
        for f in src.glob("scanner/NexusScan/"+pattern):
            copy(f,a/f.relative_to(src))
    if not args.ui_only:
        for bits,sub in ((64,"x64"),(32,"x86")):
            for name in (f"NexusScan{bits}.exe",f"NexusScan{bits}.exe.config"):
                copy(scan/name,a/"scanner/out"/name)
            name=Path(sub)/"TWAINDSM.dll"
            require(sha(scan/name)==sha(src/"scanner/twain"/name),name)
            copy(scan/name,a/"scanner/out"/name)
    for name in ("LICENSE","THIRD_PARTY_NOTICES.md"):
        copy(src/name,d/name)
    if (src/"CHANGELOG-4.1.0.md").is_file():
        copy(src/"CHANGELOG-4.1.0.md",d/"CHANGELOG-4.1.0.md")
    for name in ("launcher.c","launcher.manifest","launcher.rc","make-launcher.sh","nexus.ico","constraints.txt","trim.py"):
        copy(base/name,a/"portable"/name)
    for lic in ("Apache-2.0","GPL-3","LGPL-3","LGPL-2.1","MPL-2.0"):
        copy(Path("/usr/share/common-licenses")/lic,d/"licenses"/(lic+".txt"))
    copy(base/"portable.txt",d/"Portable.txt")
    # No deletion outside the private generated packaging directory.
    if (d/"app").exists(): shutil.rmtree(d/"app")
    a.replace(d/"app")
finally:
    if a.exists(): shutil.rmtree(a)
print('Staged',d,'(no scanner)' if args.ui_only else '(x64+x86)')
if not args.zip: sys.exit(0)
result=base/"NexusOptimizer-4.1.0-Windows-x64-Portable.zip"
with zipfile.ZipFile(result.with_suffix('.part'),"w",zipfile.ZIP_DEFLATED,compresslevel=5) as z:
    for p in sorted(d.rglob('*')):
        rel=p.relative_to(d)
        require(not p.is_symlink(),p)
        if p.is_dir() or '__pycache__' in rel.parts or p.suffix=='.pyc': continue
        require(not any(i in {'.git','.env','.venv'} for i in rel.parts),p)
        z.write(p,'NexusOptimizer/'+rel.as_posix())
with zipfile.ZipFile(result.with_suffix('.part')) as z:
    require(z.testzip() is None,'Bad ZIP')
result.with_suffix('.part').replace(result)
line=f"{sha(result)}  {result.name}"
result.with_name(result.name+'.sha256').write_text(line+'\n',encoding='ascii')
print(line)
