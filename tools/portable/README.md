# Portable Windows x64 build

This optional Linux cross-build makes an unsigned ZIP. The Windows installer
still uses the PowerShell build in the project root. The portable executable
runs the local embedded interpreter and the application's normal entry point.
It shares settings and history with an installed copy.

Use Debian with Python 3.13, uv, MinGW-w64 (GCC, windres and objdump for
x86_64), curl, unzip and the standard license texts in /usr/share/common-licenses.
First build the scanner release helpers with scanner/build_scanner.ps1.
Copy its entire output folder to the build host, including the two TWAIN
subdirectories and .config files. Test helpers are rejected.

From the project root use a fresh private staging directory. prep.sh retrieves
the pinned Python runtime and Windows wheels. It checks the runtime digest,
the retained wheel hashes and native imports. Inspect the dependency report
before packaging.

```bash
stage=$(mktemp -d)
cp -R tools/portable/. "$stage/"
bash "$stage/prep.sh" "$PWD"
python3.13 -B "$stage/package.py" "$PWD" --scanner "$PWD/scanner/out" --zip
(cd "$stage" && sha256sum -c ./*.zip.sha256)
```

The ZIP and SHA-256 file are in the staging directory. Keep the staging folder
private and dedicated to this build. Only the generated dist tree is archived.
After extraction on a clean Windows desktop, launch NexusOptimizer.exe, open a
file, close the application, and run the two scanner helpers with the layout
argument. Run tests/test_packaged.py with --exe pointing at the extracted EXE
to exercise real background workers and cancellation.

The launcher resources, manifest, package checks and portable.txt are pinned
to this release. Update all of them when changing APP_VERSION or dependencies.
