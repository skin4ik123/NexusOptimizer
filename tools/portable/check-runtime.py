"""Static checks for retained Python libraries."""
from pathlib import Path
import csv,hashlib,base64,re,subprocess
base=Path(__file__).resolve().parent
rt=base/"dist/runtime"
lib=rt/"lib"
n=0
for rec in sorted(lib.glob("*.dist-info/RECORD")):
    records=0
    with rec.open(encoding='utf-8') as fp:
        for path,sig,sz in csv.reader(fp):
            f=lib/path
            if '..' in f.parts or not sig.startswith("sha256=") or not f.is_file(): continue
            with f.open("rb") as data: digest=base64.urlsafe_b64encode(hashlib.file_digest(data,"sha256").digest()).rstrip(b"=").decode()
            if digest!=sig.split("=",1)[1]: raise RuntimeError(f)
            records+=1
    n+=records
    print(rec.parent.name,records,flush=True)
print("Verified retained RECORD entries",n)
binaries=[f for f in rt.rglob('*') if f.suffix.lower() in {'.dll','.pyd','.exe'}]
known={f.name.lower() for f in binaries}
system=set()
for f in binaries:
    proc=subprocess.Popen(["x86_64-w64-mingw32-objdump","-p",f],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    imports=set()
    for raw in proc.stdout:
        if b"DLL Name:" in raw: imports.add(raw.split(b"DLL Name:")[1].strip().lower().decode())
    if proc.wait(): print("Could not inspect",f)
    system.update(name for name in imports-known if not name.startswith(('api-ms-win-','ext-ms-win-')))
print("Inspected",len(binaries),"platform binaries. Other DLLs:",sorted(system))
