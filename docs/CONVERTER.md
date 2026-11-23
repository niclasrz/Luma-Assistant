# Integrated image conversion

This feature is under active development. Conversion runs locally; no file is uploaded to a server.

## Available outputs

The interface lists raster formats supported by the installed Pillow codecs, including PNG, JPEG, WebP, TIFF, BMP, GIF, and AVIF **when an encoder is installed**. HEIC/HEIF, SVG, animated images, PDF, documents, audio and video require separate format-aware modules and are not yet universally available.

Use the new **Open Command Center** menu item or the recognized voice command **“Luma, open converter”**. Drag files into the converter, choose an output, optionally set a maximum size in decimal MB, and export locally.

Original inputs are preserved. Output file names are unique. A requested size limit is checked against the actual exported byte count. If it cannot be met without unacceptable changes, an error is shown; dimension reduction requires the explicit **Allow resizing** option.

The converter limits files to 250 MB of input data and 40 megapixels each by default and does not silently flatten animation. Large conversions run on a worker thread, and cancellation is checked between files. Supported formats depend on installed local codecs.

**Not yet release-ready:** macOS packaging and live UI/manual conversion require verification on physical machines. Future work includes HEIC/HEIF support, animated conversions, PDF/document/video tools, advanced previews, and more rigorous image fidelity tests.
