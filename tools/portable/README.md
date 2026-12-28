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

## Installer using the embedded runtime

The 4.1.0 local Setup build uses the same MSI and WPF wizard as the Windows
build. Rebuild the ZIP from this revision first. The bundled script must
recognize NexusOptimizer.exe for Explorer registration.

1. In a clean Windows staging directory extract the ZIP and use its inner
   NexusOptimizer folder as the payload. NexusOptimizer.exe must sit directly
   under that folder. Replace the ZIP extraction instructions in Portable.txt
   with a Start menu launch instruction, retaining the runtime and licensing
   notes in Build.txt.
2. Run the WiX command from step 4 of build_installer.ps1 with that payload,
   installer/Assets, the x64 target and both UI and Util extensions from
   WiX 5.0.2. Keep the existing UpgradeCode and per-user installation path.
3. Publish installer/Setup/NexusOptimizerSetup.csproj as in step 5, passing
   the absolute MSI path and APP_VERSION for both version properties. For a
   Linux SDK host add -p:EnableWindowsTargeting=true. Deliver the resulting
   NexusOptimizer-Setup-4.1.0.exe. The wizard backs up profile data around
   the MSI upgrade.
4. In a disposable Windows profile test the wizard, shortcuts, both scanner
   helpers in app/scanner/out, tests/test_packaged.py and uninstall. Install
   the previous release, create test settings, history and a scan, upgrade
   using Setup and check that all three files are unchanged.
