"""PDFs for the checks of reading PDFs (test_pdftext.py, test_waudio_api_pdf.py, browser/tools/ocr-test.mjs's fixture):
written here object by object, so each check knows exactly what a page holds.

    make([text_page(["A line.", "", "Next paragraph."]), scan_page()]) -> PDF bytes
    text_page(lines): a page whose text is these lines (an empty one: a blank line between paragraphs)
    scan_page(): a page that is only a picture (a JPEG, as a scanner makes)
    damaged_scan_page(): the same, its JPEG cut off halfway (its size reads, its picture doesn't)
    clear_scan_page(): a black picture that is wholly see-through (its soft mask all 0): a page that looks white
    locked(pdf): the same PDF locked with a password
"""
import io


def text_page(lines):
    return ("text", list(lines))


def scan_page(w=200, h=100):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), (255, 255, 255)).save(out, "JPEG")
    return ("scan", out.getvalue(), w, h)


def damaged_scan_page(w=200, h=100):
    kind, jpeg, w, h = scan_page(w, h)
    return (kind, jpeg[:len(jpeg) // 2], w, h)


def clear_scan_page(w=200, h=100):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), (0, 0, 0)).save(out, "JPEG")
    return ("scan", out.getvalue(), w, h, bytes(w * h))  # the soft mask: 0 everywhere (nothing shows)


def _esc(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make(pages):
    objs = {}  # number -> bytes
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    kids, n = [], 4
    for page in pages:
        page_no, content_no = n, n + 1
        n += 2
        if page[0] == "text":
            ops = ["BT /F1 12 Tf 14 TL 72 760 Td"]
            for line in page[1]:
                ops.append(f"({_esc(line)}) Tj T*" if line else "T*")
            ops.append("ET")
            stream = "\n".join(ops).encode("latin-1")
            res = b"<< /Font << /F1 3 0 R >> >>"
        else:
            _, jpeg, w, h, *mask = page
            image_no = n
            n += 1
            soft = ""
            if mask:
                import zlib
                mask_no = n
                n += 1
                packed = zlib.compress(mask[0])
                objs[mask_no] = (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceGray "
                                 f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(packed)} >>\nstream\n").encode() + packed + b"\nendstream"
                soft = f" /SMask {mask_no} 0 R"
            objs[image_no] = (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB "
                              f"/BitsPerComponent 8 /Filter /DCTDecode{soft} /Length {len(jpeg)} >>\nstream\n").encode() + jpeg + b"\nendstream"
            stream = f"q {w * 2} 0 0 {h * 2} 72 400 cm /Im1 Do Q".encode()
            res = f"<< /XObject << /Im1 {image_no} 0 R >> >>".encode()
        objs[content_no] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
        objs[page_no] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources " + res
                         + f" /Contents {content_no} 0 R >>".encode())
        kids.append(page_no)
    objs[2] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode() + objs[num] + b"\nendobj\n"
    xref = len(out)
    size = max(objs) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for num in range(1, size):
        out += (f"{offsets[num]:010d} 00000 n \n" if num in offsets else "0000000000 65535 f \n").encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def locked(pdf, password="secret"):
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    w.encrypt(password)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()
