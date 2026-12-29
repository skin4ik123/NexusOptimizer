#!/bin/bash
set -euo pipefail
SRC=$(realpath "${1:?Provide the Nexus Optimizer 4.1.0 source directory}")
cd "$(dirname "$0")"
umask 077
if [[ -e dist/runtime ]]; then echo "Use a clean staging folder" >&2; exit 1; fi
export UV_CONCURRENT_DOWNLOADS=1 UV_CONCURRENT_INSTALLS=1 UV_CONCURRENT_BUILDS=1 RAYON_NUM_THREADS=1
mkdir -p dist/runtime/lib dist/app
name=python-3.13.17-embed-amd64.zip
sha=9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38
curl -fsSL --proto '=https' --max-time 90 --retry 2 --max-filesize 12582912 "https://www.python.org/ftp/python/3.13.17/$name" -o "$name"
echo "$sha  $name" | sha256sum -c -
unzip -oq "$name" -d dist/runtime
cat > dist/runtime/python313._pth <<'PTH'
python313.zip
.
../app
lib
import site
PTH
cat > constraints.txt <<'TXT'
pikepdf==10.18.3
comtypes==1.5.0
pillow==13.0.0
pillow-heif==1.9.0
lxml==6.2.1
packaging==26.4
PySide6-Essentials==6.12.1
shiboken6==6.12.1
pyoxipng==9.1.1
imageio-ffmpeg==0.8.2
pymupdf==2.2
TXT
grep -v '^pyinstaller' "$SRC/requirements.txt" >runtime.in
runtime=('uv' '--no-config' '--no-cache' 'pip' 'install' '--target' 'dist/runtime/lib' '--python-version' '3.13.17' '--python-platform' 'x86_64-pc-windows-msvc' '--only-binary' ':all:' '--index-url' 'https://pypi.org/simple' '--link-mode' 'copy' '-c' 'constraints.txt')
"${runtime[@]}" -r runtime.in
"${runtime[@]}" --no-deps -r "$SRC/requirements-pymupdf.txt"
python3.13 -B trim.py
cp dist/runtime/lib/PySide6/msvcp140.dll dist/runtime/
cp "$SRC/nexus.ico" ./nexus.ico
bash make-launcher.sh dist/NexusOptimizer.exe
python3.13 -B check-runtime.py
du -sh dist/runtime
