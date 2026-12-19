# Luma Assistant third-party notices

Luma Assistant uses the Qt application framework and PySide6 Python bindings from The Qt Company and their contributors. The distribution uses the GNU Lesser General Public License version 3 for those libraries. The accompanying `licenses/` directory contains the LGPL and the GNU GPL text it incorporates. Qt DLLs, frameworks, plugins and Python extension modules are separate shared libraries. Luma's terms permit replacing or modifying these libraries and reverse engineering for debugging your changes to them, as provided by the LGPL.

## Corresponding source

These versioned source downloads are available without a fee or account. Luma will keep the corresponding source available while offering these binaries.

| Bundled component | Corresponding source and build files |
| --- | --- |
| Qt 6.11.2, including the Qt PDF module and its PDFium snapshot | [Qt 6.11.2 source archive](https://download.qt.io/official_releases/qt/6.11/6.11.2/single/qt-everywhere-src-6.11.2.tar.xz). The Qt PDF and Chromium/PDFium files are under `qtwebengine`. [Qt third-party attributions](https://doc.qt.io/qt-6.11/licenses-used-in-qt.html) · [Qt PDF attributions](https://doc.qt.io/qt-6.11/qtpdf-licensing.html) |
| PySide6 and Shiboken 6.11.2 | [PySide6 6.11.2 source archive](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.2-src/pyside-setup-everywhere-src-6.11.2.tar.xz), including the bindings, generator and build scripts. |
| FFmpeg 7.1.5 shared libraries for Qt Multimedia, LGPL 2.1 or later | [FFmpeg 7.1.5 source](https://ffmpeg.org/releases/ffmpeg-7.1.5.tar.xz) · [Qt's exact provisioning source](https://github.com/qt/qt5/tree/v6.11.2/coin/provisioning/common), including `windows/install-ffmpeg.ps1`, `macos/install-ffmpeg-macos.sh` and `shared/ffmpeg_config_options.txt`. The Windows build also uses [zlib 1.3.1](https://zlib.net/fossils/zlib-1.3.1.tar.gz). |

Qt PDF includes code copyrighted by the PDFium and Chromium authors. The upstream copyright and license texts are in `licenses/PDFium.txt` and `licenses/Chromium.txt`. Qt's full bundled-code attribution records are in the corresponding Qt source archive and are also published in the links above. The FFmpeg license text is in `licenses/LGPL-2.1.txt`.

The packaged Python distributions keep their license files under the `.dist-info` directories in `_internal` on Windows or `Contents/Resources` in the macOS application. The Geist font license is beside the fonts in `luma/assets/geist/OFL.txt`. Windows uses the standard x64 PortAudio build for microphone input. See `licenses/PortAudio.txt` and `licenses/zlib.txt` for the bundled PortAudio and zlib license terms. Windows speech recognition uses faster-whisper 1.2.1. Its MIT license is included with that package. The local GGUF runtime uses llama-cpp-python and llama.cpp, both under the MIT license. See the bundled runtime's package metadata and [llama-cpp-python source](https://github.com/abetlen/llama-cpp-python). The release build changes its PyAV imports to run only when asking faster-whisper to open an audio file. Luma sends microphone samples directly and packages no PyAV wheel.

The Windows media integration includes Python/WinRT 3.2.1 under the MIT License. See `licenses/Python-WinRT.txt`.

## Using modified libraries

**Windows.** Exit Luma and create a separate copy of its extracted portable folder. Build the modified library from the corresponding source using the same architecture (x64), compiler ABI and Qt/PySide version. Replace the matching DLL or plugin in `_internal/PySide6`, or the matching Shiboken runtime in `_internal/shiboken6`. Keep the relative path and filename. Replace coupled components together if their interface changes. Launch `LumaAssistant.exe` from your copy. The app loads these files at runtime.

**macOS.** Qt libraries and plugin binaries are in `LumaAssistant.app/Contents/Frameworks/PySide6`; the Shiboken runtime is under `Contents/Frameworks/shiboken6`. Editing a library in Apple's sealed distribution bundle invalidates its signature. Build your compatible Qt/PySide libraries and install them into a build environment using the [Luma build instructions](https://github.com/niclasrz/Luma-Assistant/blob/main/docs/DEVELOPMENT.md). Run `scripts/release/build.sh --local` with that environment to produce a local application linked to your libraries. You can also sign and notarize your own distribution build with your own authorized Developer ID. Use the release tag to obtain the application source and build files for the distributed revision.
