#!/usr/bin/env python3
"""Reading a PDF aloud (backend/waudio/engine/pdftext.py), on PDFs made by pdf_kit.py: its pages' text as paragraphs
(lines joined, a broken word mended, page numbers dropped), a scanned page through the page reader (its picture as a
JPEG), the page to go on from, the limits of one call (read in pieces it is the same text, nothing lost or twice), the
time OCR may take, and the PDFs it can't read.

  python3 backend/tests/test_pdftext.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pdf_kit
from waudio.engine import pdftext

PAGE_1 = ["The first paragraph goes on over", "two lines of the page, at length.", "Short end.", "",
          "A second para-", "graph here, broken in a word.", "7"]


def a_pages_text_comes_as_paragraphs():
    out = pdftext.read(pdf_kit.make([pdf_kit.text_page(PAGE_1)]))
    assert [p["text"] for p in out["parts"]] == [
        "The first paragraph goes on over two lines of the page, at length. Short end.",
        "A second paragraph here, broken in a word."], out["parts"]  # the page number "7" is gone
    assert {p["page"] for p in out["parts"]} == {1} and out["next"] is None and out["pages"] == 1, out
    short = pdftext.read(pdf_kit.make([pdf_kit.text_page(["The end."])]), ocr=lambda image: "never asked")
    assert short["parts"] == [{"page": 1, "text": "The end."}] and short["ocr"] == [], short  # little text, no picture: its text


def lines_join_by_their_script():
    cases = [("one\ntwo", ["one two"]), ("中文第一行\n第二行", ["中文第一行第二行"]), ("a\n\nb", ["a", "b"]),
             ("well-\nknown", ["wellknown"]), ("Well-\nKnown", ["Well- Known"]), ("12\nText.", ["Text."])]
    assert cases
    for text, want in cases:
        assert pdftext.paragraphs(text) == want, (text, pdftext.paragraphs(text))


def a_scanned_page_goes_to_the_page_reader():
    seen = []

    def ocr(image):
        seen.append(image[:3])
        return "Scanned words.\n\nMore of them."
    out = pdftext.read(pdf_kit.make([pdf_kit.text_page(PAGE_1), pdf_kit.scan_page()]), ocr=ocr)
    assert seen == [b"\xff\xd8\xff"], seen  # once, for the scan only, its picture as a JPEG
    assert [p for p in out["parts"] if p["page"] == 2] == [{"page": 2, "text": "Scanned words."}, {"page": 2, "text": "More of them."}]
    assert out["ocr"] == [2] and out["unread"] == [], out
    blind = pdftext.read(pdf_kit.make([pdf_kit.scan_page(), pdf_kit.text_page(PAGE_1)]))  # no page reader
    assert blind["unread"] == [1] and blind["parts"] and all(p["page"] == 2 for p in blind["parts"]), blind


def a_large_scan_goes_to_the_reader_cut_down():
    from PIL import Image
    import io
    sides = []

    def ocr(image):
        sides.append(Image.open(io.BytesIO(image)).size)
        return "Words."
    pdftext.read(pdf_kit.make([pdf_kit.scan_page(w=3000, h=200)]), ocr=ocr)
    assert sides and max(sides[0]) <= pdftext.MAX_SIDE, sides


def odd_scans_are_read_or_left_unread():
    """A see-through scan goes to the reader on white (as the page looks), not black; a damaged one (wide: it must be
    decoded to be cut down) leaves its page unread, and the rest of the PDF is read."""
    from PIL import Image
    import io
    shades = []

    def ocr(image):
        shades.append(sum(Image.open(io.BytesIO(image)).convert("L").get_flattened_data()) / (200 * 100))
        return "Words."
    pdftext.read(pdf_kit.make([pdf_kit.clear_scan_page()]), ocr=ocr)
    assert shades and shades[0] > 200, shades  # white (255), not black (0)
    out = pdftext.read(pdf_kit.make([pdf_kit.damaged_scan_page(w=3000), pdf_kit.text_page(PAGE_1)]), ocr=lambda image: "Words.")
    assert 1 in out["unread"] and any(p["page"] == 2 for p in out["parts"]), out


def read_in_pieces_it_is_the_same_text():
    """With a small limit each call stops at a page and says where to go on; the pieces together are the whole."""
    pages = [pdf_kit.text_page([f"Page {i} says this much.", f"And {i} adds a line."]) for i in range(1, 8)]
    pdf = pdf_kit.make(pages)
    whole = pdftext.read(pdf)["parts"]
    got, first, calls = [], 1, 0
    while first is not None:
        out = pdftext.read(pdf, first, max_chars=120)
        assert out["first"] == first and out["parts"] and sum(len(p["text"]) + 1 for p in out["parts"]) <= 120, out
        got += out["parts"]
        first = out["next"]
        calls += 1
    assert calls > 2 and got == whole, (calls, got, whole)
    small = pdftext.read(pdf, 1, max_answer=200)  # the answer's size limits it too
    assert small["next"] is not None and small["parts"], small


def one_page_over_the_limit_gives_what_fits():
    pdf = pdf_kit.make([pdf_kit.text_page([f"Paragraph {i} is a sentence." , ""]) for i in range(1, 2)]
                       + [pdf_kit.text_page(sum(([f"Para {i} of a long page, one full line.", "Done."] for i in range(30)), []))])
    out = pdftext.read(pdf, 2, max_chars=300)
    assert out["parts"] and sum(len(p["text"]) + 1 for p in out["parts"]) <= 300 and out["next"] is None, out


def ocr_time_is_limited_per_call():
    """Each scan takes 40 s (a stand-in clock): the first call reads two (it stops once 60 s are spent), the next goes on."""
    now = [0.0]

    def ocr(image):
        now[0] += 40
        return "Words."
    pdf = pdf_kit.make([pdf_kit.scan_page() for _ in range(5)])
    out = pdftext.read(pdf, ocr=ocr, clock=lambda: now[0])
    assert out["ocr"] == [1, 2] and out["next"] == 3, out
    again = pdftext.read(pdf, 3, ocr=ocr, clock=lambda: now[0])
    assert again["ocr"] == [3, 4] and again["next"] == 5, again


def a_calls_time_is_limited():
    """Each look at a stand-in clock moves it 20 s on: a call stops once 90 s are spent, and the next goes on from there."""
    now = [0.0]

    def clock():
        now[0] += 20
        return now[0]
    pdf = pdf_kit.make([pdf_kit.text_page([f"Page {i} of many."]) for i in range(1, 9)])
    out = pdftext.read(pdf, clock=clock)
    assert out["parts"] and out["next"] is not None and out["next"] < 8, out
    assert pdftext.read(pdf, out["next"], clock=clock)["first"] == out["next"]


def what_it_cant_read_says_why():
    pdf = pdf_kit.make([pdf_kit.text_page(PAGE_1)])
    cases = [(b"GIF89a not a pdf", "not a PDF"), (pdf_kit.locked(pdf), "the PDF is locked with a password"),
             (pdf[:60], "the PDF can't be read (damaged)"), (pdf_kit.make([]), "the PDF has no pages")]
    assert cases
    for data, why in cases:
        try:
            pdftext.read(data)
            assert False, f"read: {why}"
        except pdftext.PdfError as e:
            assert str(e) == why, (str(e), why)
    # locked in a way only an optional package opens (AES without cryptography): locked, not a crash
    import pypdf
    from pypdf.errors import DependencyError
    real = pypdf.PdfReader.decrypt

    def needs_a_package(self, password):
        raise DependencyError("cryptography is required for AES algorithm")
    pypdf.PdfReader.decrypt = needs_a_package
    try:
        pdftext.read(pdf_kit.locked(pdf))
        assert False, "read an AES PDF"
    except pdftext.PdfError as e:
        assert str(e) == "the PDF is locked with a password", e
    finally:
        pypdf.PdfReader.decrypt = real


a_pages_text_comes_as_paragraphs()
lines_join_by_their_script()
a_scanned_page_goes_to_the_page_reader()
a_large_scan_goes_to_the_reader_cut_down()
odd_scans_are_read_or_left_unread()
read_in_pieces_it_is_the_same_text()
one_page_over_the_limit_gives_what_fits()
ocr_time_is_limited_per_call()
a_calls_time_is_limited()
what_it_cant_read_says_why()
print("pdf text checks: ok")
