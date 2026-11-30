# Private preview and release checks

The 0.1.0 release candidate uses the existing bundle version and the exact Git commit as its build identifier. macOS packages target Apple Silicon on macOS 26.2 or later. The Windows workflow targets a portable x64 preview with an executable and its companion libraries. Keep the folder together on upgrades. Removing the portable folder leaves the app data directory in place. Review the source revision, native smoke reports and Windows CI artifacts together. The [development guide](DEVELOPMENT.md) describes how to reproduce the builds.

## Distribution prerequisites

- Validate macOS microphone permission grant, denial and revocation in the installed app. Run the equivalent checks on physical Windows x64, including device changes. Exercise full voice and local AI workloads on an 8 GB machine. The Windows preview uses a separately installed local AI runtime for development and needs a verified model setup path for public users.
- Obtain a Developer ID Application identity and verify notarization, stapling and Gatekeeper on a clean Mac. Check Authenticode, SmartScreen, Defender and clean portable setup or installer removal on Windows.
- Use a test-owned Google OAuth client and test account to verify account connect, reconnect and revoke, and event changes. Prepare Google's consent and verification materials for the scopes actually used. [Google OAuth verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)
- Establish DNS, hosting and HTTPS for the approved product hostname. Finish the public privacy copy, release notes and versioned artifact links before publication.

## Source and binary licensing

MIT is a candidate for Luma-owned code once the [imported source and asset rights](SOURCE_BASELINE.md) are confirmed. Verify the provenance of the orb and icon assets and the rights of any third-party contributors. Publish applicable notices with each platform's exact binary inventory.

- The standard community PySide6 wheels include LGPL and GPL components. Both packaging paths exclude the unused Qt Virtual Keyboard. Confirm the remaining modules and plugins against the exact binary inventories, supply the required notices and corresponding source, and verify how a recipient can replace the LGPL libraries in a signed installation. Qt PDF is available under LGPLv3 or GPLv2 alongside commercial licensing and includes PDFium. [Qt licensing](https://doc.qt.io/qt-6/licensing.html) · [Qt PDF licensing](https://doc.qt.io/qt-6/qtpdf-index.html#licenses-and-attributions)
- PyInstaller permits distributing its generated executables under the application's chosen terms, subject to the bundled dependencies. [PyInstaller licence and exception](https://pyinstaller.org/en/stable/license.html)
- Review the exact model variants, pinned repositories and license texts. Light and Balanced use Apache 2.0 Qwen variants. Quality uses a Qwen Research 3B variant whose terms restrict use to research or evaluation. Select and benchmark a candidate suitable for general use before offering Quality in a public download. Weights are downloaded separately after user confirmation. [Qwen Balanced licence](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/blob/main/LICENSE) · [Qwen Quality licence](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE)
- The optional converter uses separately installed FFmpeg, qpdf and Poppler. The preview includes the FFmpeg libraries distributed with Qt Multimedia for desktop audio. The Windows package excludes the optional Pillow-HEIF wheel. Review the licenses and notices of each bundled dependency and codec whenever the package composition changes. [FFmpeg terms](https://ffmpeg.org/legal.html) · [qpdf licence](https://github.com/qpdf/qpdf/blob/main/LICENSE.txt) · [Poppler project](https://poppler.freedesktop.org/) · [Pillow-HEIF bundled licences](https://github.com/bigcat88/pillow_heif/blob/master/LICENSES_bundled.txt)

Luma bundles Geist Sans v1.9.2 under the SIL Open Font License 1.1. Both packages include the license and copyright notice alongside the unmodified desktop fonts. [Official Geist release](https://github.com/vercel/geist-font/releases/tag/v1.9.2)


- Desktop weather uses the free, noncommercial Open-Meteo endpoint and attributes its data in Luma. Confirm service terms for the intended distribution model before commercial use. Review provider terms for default web retrieval and optional Brave or SearXNG configuration. [Open-Meteo terms](https://open-meteo.com/en/terms)
- Apple Vision and ScreenCaptureKit come from macOS. Windows OCR uses separately installed Tesseract and language data. Confirm notices and availability for the specific binaries used in a distribution. Check the pinned converted Whisper and Sherpa wake-word model artifacts individually before changing how they are offered. The packages keep model weights outside the app.
