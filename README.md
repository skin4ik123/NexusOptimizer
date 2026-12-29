<div align="center">

<img src="docs/images/logo.png" width="112" alt="Nexus Optimizer">

# Nexus Optimizer

### Compress files and scan to PDF on Windows.

Pick a few PDFs, photos or videos, or process a whole folder. Preview the file
destinations, then compare the results with the originals. Everything runs on
your PC, including video encoding on supported GPUs. No account or upload required.

[![Version](https://img.shields.io/github/v/tag/skin4ik123/NexusOptimizer?label=version&sort=semver&color=0e7c6b&style=flat-square)](https://nexus.internetdeco.com/nexusoptimizer) [![Windows](https://img.shields.io/badge/Windows%2010%20%C2%B7%2011-64--bit-0ea5e9?style=flat-square&logo=windows&logoColor=white)](https://nexus.internetdeco.com/nexusoptimizer) [![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/) [![Licence](https://img.shields.io/badge/licence-AGPL--3.0-7c3aed?style=flat-square)](LICENSE) [![Telemetry](https://img.shields.io/badge/telemetry-none-10b981?style=flat-square)](#privacy)

**[Download for Windows x64](https://nexus.internetdeco.com/nexusoptimizer#download)** · [Website](https://nexus.internetdeco.com/nexusoptimizer) · [Support the work](#support-the-work)

<img src="docs/images/main.png" alt="Two of seven PDFs selected for compression in Nexus Optimizer 4.1.0">

</div>

## Support the work

Nexus Optimizer is free and stays free — no subscription, no paid tier, no ads.
It is written by one person in his own time. If it saved you an hour, a coffee is
a fair trade.

<div align="center">

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?style=for-the-badge&logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/clfankitm8) [![Binance Pay](https://img.shields.io/badge/Binance%20Pay-90127003-F0B90B?style=for-the-badge&logo=binance&logoColor=black)](https://nexus.internetdeco.com/nexusoptimizer#support) [![USDT TRC20](https://img.shields.io/badge/USDT-TRC20-26A17B?style=for-the-badge&logo=tether&logoColor=white)](https://nexus.internetdeco.com/nexusoptimizer#support)

</div>

| Method | Details |
| --- | --- |
| **Buy Me a Coffee** | [buymeacoffee.com/clfankitm8](https://buymeacoffee.com/clfankitm8) — card, one-off or monthly |
| **Binance Pay** | ID `90127003` |
| **USDT · TRC20** | wallet address below |

```text
TLbuKujXxfZgAobVsQZ9igTFiGCB12x6Tq
```

All methods, with QR codes, are on the
[website](https://nexus.internetdeco.com/nexusoptimizer#support). Stars and bug reports help
just as much as money.

## What it does

| Feature | Details |
| --- | --- |
| **PDF compression** | A "smart" profile reads the document and picks its own settings. Every image is decided on its own: scans are brought down to the target density by the real placement on the page and encoded at a decent quality, already small JPEGs are kept unless a quality change produces a meaningful gain, 1-bit and transparent images are never touched. A document scanned on white paper is stored in layers, as office scanners' "high compression PDF" does: the text as a crisp 1-bit layer at up to 300 dpi, the paper as a light background, and coloured ink (stamps, signatures) through a mask of its own — about 80–100 KB per A4 page, with sharper letters than a JPEG of three times the size. Plain black-and-white text scans become 1-bit CCITT G4 pages. Every layered page is checked against the scan; tinted paper, photographs and shading keep every grey level as a JPEG. Embedded fonts are reduced to the glyphs in use, except in forms. The OCR text layer, bookmarks, links and forms survive. |
| **Photos** | Batch resize and recompress, JPEG/PNG/WebP, HEIC and AVIF from phones, ICC profiles kept, EXIF orientation applied. |
| **Video** | H.264, H.265, AV1 and VP9 with GPU encoding — Intel QSV, NVENC, AMF or Media Foundation, detected automatically and falling back to the processor. |
| **Scanning** | WIA and TWAIN, including the 32-bit TWAIN drivers most office MFPs install. Flatbed, document feeder and two-sided scanning with the program's own settings or in the driver's window. Pages appear as they are scanned; skewed pages are straightened, blank backs skipped; pages can be rotated without reencoding, reordered, and recovered after a crash. Suspected blank or removed pages can be restored during the session. Normal close clears temporary scans; export the pages you want to keep. A crashing driver cannot take the program down. |
| **Explorer menu** | "Compress with Nexus Optimizer" on files and folders, plus a "Send to" shortcut that keeps working on Windows 11 24H2. |
| **Originals preserved** | No code path deletes a source file before the result is confirmed written. |
| **Folders, not just files** | Drop a folder, optionally recurse, choose where results go and how they are named. |
| **History** | Every run recorded with actual sizes and separate counts for compressed, unchanged and failed files, kept across sessions until you clear it. |

A Windows 11-style interface (Qt) that runs on Windows 10 as well; Russian and English, light and dark themes following Windows.

<table>
<tr>
<td width="33%"><img src="docs/images/photos.png" alt="Photo thumbnails with file sizes before and after compression"></td>
<td width="33%"><img src="docs/images/video.png" alt="Video queue with codec, resolution and encoding speed controls"></td>
<td width="33%"><img src="docs/images/scanner.png" alt="Scanner with two of ten pages selected"></td>
</tr>
<tr>
<td align="center"><b>Photos</b><br>Check the savings for each image</td>
<td align="center"><b>Video</b><br>Choose a codec and size</td>
<td align="center"><b>Scanner</b><br>Review pages before export</td>
</tr>
</table>

## Working with a queue

Select rows and press **Ctrl+Enter** to compress that selection. With no selection,
the main button processes every eligible row. Its count tells you what will run.
After a stop, unfinished rows are selected for the next run. To compare a saved
result with the actual original, select its row and choose **Compare with original**.

Check the output line before starting. When saving next to the source, the original
moves to the `original` subfolder or gets the `_original_` prefix. Set a separate
output folder to leave original names and locations unchanged. The preview uses
the first file and actual names may change if another program creates a file.

Before closing a scan session, export the pages you want to keep and review the
recovery list. A failed or partial export keeps the window open. Deliberately
discarding the session deletes its temporary pages.

## Compression controls

Photos offer Fast, Balanced and Maximum compression. JPEG resizing reduces
pixels in the decoder before allocating the full image. PNG compression keeps
transparency and never quantizes colours unless the conversion is lossless;
Balanced and Maximum then re-optimise the PNG losslessly with oxipng (in a
background process, so the window stays responsive).
Animated pictures are skipped rather than losing frames.

PDFs and photos accept a target size in MB (0 means no limit). The program keeps
a readability floor and reports when a target cannot be reached. Candidate
results are decoded and validated before they replace a destination file;
cancellation, errors and files that are already small preserve existing results.
PDF retries always start from the original, avoiding repeated JPEG generations.

The comparison window shows real processing of a selected PDF page or photo.
A PDF page preview estimates its share of a requested size; the complete PDF
can need different settings. PDF batches reuse isolated native processes, with
parallelism limited by current available memory. Video height is a maximum and
never enlarges a smaller video; metadata removal is optional.

## Privacy

Files are processed locally and never uploaded. There is no account, no licence
server and no telemetry. The log stays in `%APPDATA%\NexusOptimizer` and never
contains file contents.

## System requirements

- Windows 10 version 21H2 or Windows 11, 64-bit
- About 700 MB of free disk space
- 4 GB of memory; 8 GB is more comfortable for video
- Nothing to download first: the program carries its own Python and Visual C++
  runtime, and the installer runs on the .NET Framework that is part of Windows
- No internet connection required, during install or afterwards

## Installing

Download `NexusOptimizer-Setup-<version>.exe` from the
[website](https://nexus.internetdeco.com/nexusoptimizer#download) and run it. It installs for the current
user by default and needs no administrator rights.

The 4.1.0 installer is unsigned. Windows may show an unknown publisher.
Compare the file's SHA-256 with the value on the download page or in the
[GitHub release](https://github.com/skin4ik123/NexusOptimizer/releases/tag/v4.1.0).

Silent install:

```powershell
NexusOptimizer-Setup-4.1.0.exe /S
NexusOptimizer-Setup-4.1.0.exe /S /allusers /nodesktop
NexusOptimizer-Setup-4.1.0.exe /S /dir="C:\Apps\Nexus Optimizer" /nomenu
```

## Building from source

For the embedded runtime used in Setup 4.1.0 and the portable x64 ZIP, see the
[build notes](tools/portable/README.md). The Windows build below packages the
application with PyInstaller.

Requires Windows, Python 3.11+, the [.NET 10 SDK](https://dotnet.microsoft.com/download)
(it also builds the .NET Framework 4.6.2 installer and scanner worker) and
[WiX 5](https://wixtoolset.org/) (`dotnet tool install --global wix`).

```powershell
./build_installer.ps1
```

This creates the virtual environment, builds the scanner worker and the
application with PyInstaller,
runs the tests, packages the MSI and produces the branded installer in
`artifacts/`. The version comes from `APP_VERSION` in `NexusPDFOptimizer.py` and
from nowhere else.

To run from source without building:

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\pip install --no-deps -r requirements-pymupdf.txt
.\.venv\Scripts\python NexusPDFOptimizer.py
```

## Licence

Nexus Optimizer is licensed under the **GNU Affero General Public License v3.0** —
see [LICENSE](LICENSE).

The reason is MuPDF: PDF compression uses PyMuPDF by Artifex Software, which is
distributed under the AGPL-3.0. Bundling it means the combined work carries the
same licence. FFmpeg, also bundled, is a GPL-3.0 build and is compatible with it.

In practice: you may use, study, modify and redistribute Nexus Optimizer, and
anyone who distributes a modified version must publish their source under the
same terms.

Third-party components and their licences:
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Scanning

Scanning runs in a separate worker, `NexusScan64.exe` and `NexusScan32.exe`
(`scanner/NexusScan`, C# on .NET Framework 4.6.2, which is part of Windows):

- a process can load only TWAIN drivers of its own bitness, and most office
  MFPs still install 32-bit ones — the 32-bit worker reaches them;
- WIA runs on the worker's single-threaded COM apartment, as it must;
- a driver that crashes or hangs takes the worker down, never the program or
  the pages already scanned.

TWAIN and WIA are first-party code written against the public specifications.
Earlier versions used the `pytwain` package, which is GPL-2.0-only and
therefore incompatible with both AGPL-3.0 (PyMuPDF) and GPL-3.0 (FFmpeg).

The TWAIN Data Source Manager is bundled in both bitnesses; provenance and
checksums are in [scanner/twain/README.md](scanner/twain/README.md). For
testing without a scanner there is a virtual one:
[tools/virtual-scanner](tools/virtual-scanner/README.md).

## Known limitations

- The builds are not code-signed, so SmartScreen warns on download. A SHA-256
  checksum is published with every release.
- Video encoding on a machine without a supported GPU falls back to the
  processor and is correspondingly slower.
- Scanning is tested end to end against the virtual scanner (TWAIN, both
  bitnesses) and a simulated WIA device. Real drivers differ in what they
  support; the program falls back to the nearest setting and says so.

---

<div align="center">

Crafted by Artur Yurchuk

</div>
