# Local converter

Drop images on **Converter** or use **Add files**, choose a format, then select **Convert**. The export folder and encoding controls are under **Options**. Luma lists available encoders, gives each output a unique name, and preserves the originals.

Every file dialog offers the supported formats and **All files**. Luma identifies a chosen or dropped file from its content, not only its extension, and opens the category that handles it: images, PDF, audio and video, or documents. A HEIC photo saved with a `.jpg` name still converts. Files Luma cannot convert are skipped with a message that names them. **All files** lets you pick any file; it does not make every format convertible.

Luma remembers the last output format of each category and the last export folder you converted into. When every queued image already has the selected format, Luma switches to a useful alternative, for example HEIC to JPEG, and says so. After a successful export, **Show in Finder** (or **Show in Explorer**) selects the new file.

You can also say or type requests such as **Convert this image to HEIC**, **Convert this PDF into PNG images**, **Convert the video to MP3**, or **Wandle dieses Bild in HEIC um**. Luma opens the matching category with that output selected. A named file, such as **Convert holiday.heic to JPEG**, is added only when it has a single match in your indexed folders. Otherwise, drop the file or choose it. Nothing converts until you select **Convert** or **Export**.

Choose one image and select **Preview** to check its dimensions and input size. The converter can read and export single-image HEIC and HEIF with a working local codec. Static SVG import supports self-contained vector shapes and local gradients. Luma rasterizes SVG inputs.

- **Quality** controls JPEG, WebP, AVIF, HEIC and HEIF encoding.
- **Longest edge** scales down proportionally. Setting it to **Original** keeps the dimensions unless you separately allow resizing to meet a size cap.
- **Max size** uses decimal megabytes. At zero there is no output cap. With a cap, Luma tries lower quality first. It reduces dimensions further only if you select the resizing option. It reports unsatisfied caps and discards those candidates.
- **Keep EXIF metadata** includes camera tags where the output format supports them. The tags can include location. Compatible ICC color profiles are carried over separately. The results report when Luma composites transparency on white or cannot carry over a color profile or requested EXIF.

Conversion produces one static output for each static input. Multi-frame images are rejected so their animation or additional pages remain intact. Cancellation takes effect between encoding steps. Outputs already completed remain available.

## HEIC and HEIF

Copy a supported image, then say or type **Convert the image I just copied to HEIC**. Luma stages the image and selects HEIC. Review the destination and choose **Convert**. If macOS requires a direct paste action, select **Paste image** in Converter. Clipboard images are read into memory and exported locally without EXIF. The original clipboard item stays in place. Clipboard history can remain off. If the local HEIC encoder fails its availability check, Luma reports that before reading the clipboard.

On macOS, Luma uses Qt's system codec. HEIC and HEIF appear in the format selector when the codec passes an encode and decode check. The converter can carry over compatible RGB color profiles and transparency and applies input orientation before export. The macOS codec does not carry over EXIF tags. Luma reports this when you request EXIF export.

For a Windows source installation, run `python -m pip install -e ".[heif]"` in the development environment and restart Luma. This enables the optional Pillow-HEIF codec, which can carry over EXIF when selected. The Windows preview package omits that wheel because it contains a GPL-licensed HEVC encoder. [Pillow-HEIF bundled licenses](https://github.com/bigcat88/pillow_heif/blob/master/LICENSES_bundled.txt)

## PDF pages

Choose **PDF** from the tool selector to export pages in order to numbered PNG files in a new folder. Choose 72–240 DPI. For large pages or documents, reduce DPI to stay within the pixel budget. The exporter supports unlocked PDFs up to 100 pages and 100 MB. If rendering fails or you cancel, Luma discards the unfinished export. PNGs contain rasterized pages and the source PDF retains any searchable text.

To combine up to 100 static images, choose **PDF** as the output format in **Converter**. The file list determines the page order. Each image is fitted proportionally to its own white A4 page at 144 DPI. The longest-edge control can reduce the embedded image resolution further. Use the individual image formats when you need an output-size cap or preserved image metadata.

In **PDF**, choose **Optimize file size** to compress uncompressed streams and PDF objects while keeping original image resolution and searchable text. Luma exports a new copy only when it is smaller. Rewriting a signed document can affect its signature. Install qpdf and add it to your system PATH. [qpdf optimization options](https://qpdf.readthedocs.io/en/stable/cli.html#optimizing-file-size)

Choose **Extract embedded images** to save standalone images and their masks as PNG, ordered by PDF page. This option uses the `pdfimages` utility from Poppler on your system PATH. Both tools accept unlocked PDFs up to 100 pages and 100 MB and stop on cancellation. They are installed separately from Luma. [Poppler project](https://poppler.freedesktop.org/)

## Audio and video

**Converter → Audio and video** uses a separately installed FFmpeg executable. Install FFmpeg for your platform and select **Check FFmpeg**. Luma lists outputs whose encoders and container muxers are present. Depending on your installation, these include WAV, FLAC, MP3, M4A, Opus, H.264 MP4 and VP9 WebM. The input picker lists supported audio and video containers. [FFmpeg downloads](https://ffmpeg.org/download.html)

Choose an input, output directory and encoding options. For a source without video, such as a WAV or M4A recording, video outputs are unavailable. When FFmpeg reports the source duration, progress is shown as a percentage. Use the bitrate, sample rate and channel controls for audio. Video can be scaled down proportionally and uses a configurable target bitrate. Luma keeps the first stream of each requested type. Subtitle and data streams, additional tracks, chapters and copied metadata are excluded during conversion. Output files use unique names. The converter accepts sources up to 2 GB and stops conversions after 30 minutes.

FFmpeg runs as a local process with a fixed set of permitted demuxers and file-only input. The preview packages do not bundle FFmpeg. [FFmpeg licence and redistribution terms](https://ffmpeg.org/legal.html)

## Document text

In **Converter → Files and documents**, search approved folders or use **Choose document** to select a local document directly. **Read text** extracts the body text of DOCX, searchable PDF, plain text, Markdown, CSV and JSON files. **Export text** saves the displayed text as UTF-8. Extraction is limited to 16 MB of input and 32,000 characters. PDF extraction reads up to the first 100 pages. The extractor omits layout, images, headers and footers in DOCX. Scanned PDFs require separate OCR.

**Summarize locally** sends an excerpt to the selected on-device model. Luma labels excerpt summaries and displays them in the Files panel. Files and summaries stay outside the conversation database unless you explicitly copy them there.

To rename an indexed regular file, select it in **Files and documents**, choose **Rename**, enter the new name, and check both names in the confirmation. Luma keeps the folder and extension. If the selected file changes, its folder access is revoked, or the destination is taken, the rename stops. Completed renames appear in the local command log.
