#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
out=${1:-NexusOptimizer.exe}
tmp=$(mktemp -d)
trap 'rm -f "$tmp/res.o"; rmdir "$tmp"' EXIT
x86_64-w64-mingw32-windres --target=pe-x86-64 -O coff launcher.rc -o "$tmp/res.o"
x86_64-w64-mingw32-gcc -Wall -Wextra -Werror -O2 -s -municode -mwindows -static-libgcc launcher.c "$tmp/res.o" -lshell32 -luser32 -Wl,--nxcompat,--dynamicbase,--high-entropy-va,--no-insert-timestamp -o "$out"
