# Local converter

Drop images on **Converter** or use **Add images**, choose an output format and folder, then select **Convert locally**. Luma lists the encoders present in the installed Pillow build. It gives each output a unique name and preserves the original files.

Choose one image and select **Preview selected image** to check its dimensions and input size. The converter can import single-image HEIC/HEIF where the Qt decoder is present. Static SVG import supports self-contained vector shapes and local gradients. SVG and HEIC/HEIF are raster inputs.

- **Quality** controls JPEG, WebP and AVIF encoding.
- **Longest edge** scales down proportionally. Setting it to **Original** keeps the dimensions unless you separately allow resizing to meet a size cap.
- **Max size** uses decimal megabytes. At zero there is no output cap. With a cap, Luma tries lower quality first. It reduces dimensions further only if you select the resizing option. It reports unsatisfied caps and discards those candidates.
- **Keep EXIF metadata** includes camera tags where the output format supports them. The tags can include location. Compatible ICC color profiles are carried over separately. The results report when Luma composites transparency on white or cannot carry over a color profile or requested EXIF.

Conversion produces one static output for each static input. Multi-frame images are rejected so their animation or additional pages remain intact. Cancellation takes effect between encoding steps. Outputs already completed remain available.

## PDF pages

The **PDF** tab exports pages in order to numbered PNG files in a new folder. Choose 72–240 DPI. For large pages or documents, reduce DPI to stay within the pixel budget. The exporter supports unlocked PDFs up to 100 pages and 100 MB. If rendering fails or you cancel, Luma discards the unfinished export. PNGs contain rasterized pages and the source PDF retains any searchable text.

To combine up to 100 static images, choose **PDF** as the output format in **Converter**. The file list determines the page order. Each image is fitted proportionally to its own white A4 page at 144 DPI. The longest-edge control can reduce the embedded image resolution further. Use the individual image formats when you need an output-size cap or preserved image metadata.

## Audio and video

**Media** uses a separately installed FFmpeg executable. Install FFmpeg for your platform and select **Check FFmpeg**. Luma lists outputs whose encoders and container muxers are present. Depending on your installation, these include WAV, FLAC, MP3, M4A, Opus, H.264 MP4 and VP9 WebM. The input picker lists supported audio and video containers. [FFmpeg downloads](https://ffmpeg.org/download.html)

Choose an input, output directory and encoding options. Use the bitrate, sample rate and channel controls for audio. Video can be scaled down proportionally and uses a configurable target bitrate. Luma keeps the first stream of each requested type. Subtitle and data streams, additional tracks, chapters and copied metadata are excluded during conversion. Output files use unique names. The converter accepts sources up to 2 GB and stops conversions after 30 minutes.

FFmpeg runs as a local process with a fixed set of permitted demuxers and file-only input. The preview packages do not bundle FFmpeg. [FFmpeg licence and redistribution terms](https://ffmpeg.org/legal.html)

## Document text

In **Files**, search approved folders or use **Choose document** to select a local document directly. **Read text** extracts the body text of DOCX, searchable PDF, plain text, Markdown, CSV and JSON files. **Export text** saves the displayed text as UTF-8. Extraction is limited to 16 MB of input and 32,000 characters. PDF extraction reads up to the first 100 pages. The extractor omits layout, images, headers and footers in DOCX. Scanned PDFs require separate OCR.

**Summarize locally** sends an excerpt to the selected on-device model. Luma labels excerpt summaries and displays them in the Files panel. Files and summaries stay outside the conversation database unless you explicitly copy them there.
