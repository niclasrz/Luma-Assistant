"""Build searchable test PDFs without depending on the host's font configuration."""

from pathlib import Path

SAMPLE_PAGES = ("Sample first page", "Zweiter Absatz in Zürich")


def write_searchable_pdf(path: Path, pages: tuple[str, ...] = SAMPLE_PAGES) -> None:
    page_ids = range(4, 4 + 2 * len(pages), 2)
    children = " ".join(f"{number} 0 R" for number in page_ids)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{children}] /Count {len(pages)} >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for number, phrase in zip(page_ids, pages, strict=True):
        text = phrase.encode("cp1252").hex()
        stream = f"BT /F1 18 Tf 25 130 Td <{text}> Tj ET\n".encode("ascii")
        objects.extend([
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 180] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {number + 1} 0 R >>"
            ).encode("ascii"),
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream",
        ])

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, content in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode("ascii") + content + b"\nendobj\n")
    cross_reference = len(pdf)
    count = len(objects) + 1
    pdf.extend(f"xref\n0 {count}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size {count} /Root 1 0 R >>\nstartxref\n{cross_reference}\n%%EOF\n".encode("ascii"))
    path.write_bytes(pdf)
