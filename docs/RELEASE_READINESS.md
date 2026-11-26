# Private preview and release checks

The private preview covers Apple Silicon on macOS and a portable Windows x64 build. Review the source revision, native smoke reports and Windows CI artifacts together. The [development guide](DEVELOPMENT.md) describes how to reproduce the builds.

## Distribution prerequisites

- Validate macOS microphone permission grant, denial and revocation in the installed app. Run the equivalent checks on physical Windows x64, including device changes. Exercise full voice and local AI workloads on an 8 GB machine. The Windows preview uses a separately installed local AI runtime for development and needs a verified model setup path for public users.
- Obtain a Developer ID Application identity and verify notarization, stapling and Gatekeeper on a clean Mac. Check Authenticode, SmartScreen, Defender and clean portable setup or installer removal on Windows.
- Use test-owned Google OAuth and cloud AI credentials to verify account connect and revoke, event changes and provider responses. Prepare Google's consent and verification materials for the scopes actually used. [Google OAuth verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)
- Establish DNS, hosting and HTTPS for the approved product hostname. Finish the public privacy copy, release notes and versioned artifact links before publication.

## Source and binary licensing

MIT is a candidate for Luma-owned code once the [imported source and asset rights](SOURCE_BASELINE.md) are confirmed. Verify the provenance of the orb and icon assets and the rights of any third-party contributors. Publish applicable notices with each platform's exact binary inventory.

- The standard community PySide6 wheels include LGPL and GPL components. Review the modules and Qt plugins present in each package, the corresponding source and notices, and the way signed builds permit lawful library replacement. Qt PDF is available under LGPLv3 or GPLv2 alongside commercial licensing and includes PDFium. [Qt licensing](https://doc.qt.io/qt-6/licensing.html) · [Qt PDF licensing](https://doc.qt.io/qt-6/qtpdf-index.html#licenses-and-attributions)
- PyInstaller permits distributing its generated executables under the application's chosen terms, subject to the bundled dependencies. [PyInstaller licence and exception](https://pyinstaller.org/en/stable/license.html)
- Review the exact model variants, pinned repositories and license texts. Light and Balanced use Apache 2.0 Qwen variants. Quality uses a Qwen Research 3B variant whose terms restrict use to research or evaluation. Select and benchmark a candidate suitable for general use before offering Quality in a public download. Weights are downloaded separately after user confirmation. [Qwen Balanced licence](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct/blob/main/LICENSE) · [Qwen Quality licence](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE)
- The optional converter uses separately installed FFmpeg, qpdf and Poppler. The preview includes the FFmpeg libraries distributed with Qt Multimedia for desktop audio. The Windows package excludes the optional Pillow-HEIF wheel. Review the licenses and notices of each bundled dependency and codec whenever the package composition changes. [FFmpeg terms](https://ffmpeg.org/legal.html) · [qpdf licence](https://github.com/qpdf/qpdf/blob/main/LICENSE.txt) · [Poppler project](https://poppler.freedesktop.org/) · [Pillow-HEIF bundled licences](https://github.com/bigcat88/pillow_heif/blob/master/LICENSES_bundled.txt)

Luma bundles Geist Sans v1.9.2 under the SIL Open Font License 1.1. Both packages include the license and copyright notice alongside the unmodified desktop fonts. [Official Geist release](https://github.com/vercel/geist-font/releases/tag/v1.9.2)
