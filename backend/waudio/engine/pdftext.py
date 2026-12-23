"""A PDF's text, page by page, as paragraphs to read aloud (the API's pdf command; the browser's "Read this PDF").

A page with text gives its text (pypdf, pure Python: it runs wherever the app does); a page that is only a picture (a
scan) gives the text the page reader finds in its largest picture (ocr: PNG or JPEG bytes -> text, the hub's). One call
reads from a page on until a limit: the characters one reading takes, the bytes an answer to the browser may have, or
the time OCR may take; `next` is the page to go on from (None: the end).

    read(data, first=1, ocr=None) -> {"pages", "first", "last", "next", "parts": [{"page", "text"}], "ocr", "unread"}
    PdfError: the PDF can't be read (its words: not a PDF, locked, damaged, no pypdf)
"""
import io, json, re, statistics, time

MAX_CHARS = 200_000      # what one reading takes (the API's MAX_CHARS)
MAX_SIDE = 2400          # a scanned page's picture goes to the page reader at most this many pixels on a side
MAX_JPEG = 8_000_000     # bytes: a scan's JPEG up to this goes as it is (the page reading takes 12 MB)
MAX_ANSWER = 900_000     # bytes of the parts as JSON with \u escapes (a native host's answer to Chrome is at most 1 MB)
OCR_BUDGET_S = 60.0      # OCR time one call may spend (at least one page is read)
TIME_BUDGET_S = 90.0     # all the time one call may spend, text and OCR (a huge or crafted PDF can't hold the app)
SCANNED_CHARS = 20       # a page with fewer characters of text than this is taken for a picture
CJK = re.compile(r"[㐀-鿿぀-ヿ가-힯＀-￯]")
END = re.compile(r"[.!?:;。！？：；\"'”’)\]]$")


class PdfError(Exception):
    pass


def _join(a, b):
    """Two lines of one paragraph: a word a hyphen broke is joined, two CJK characters touch, else a space."""
    if re.search(r"\w-$", a) and b[:1].islower():
        return a[:-1] + b
    if CJK.match(a[-1:]) and CJK.match(b[:1]):
        return a + b
    return a + " " + b


def paragraphs(text):
    """A page's text -> its paragraphs. A blank line ends one; so does a line ending a sentence that is clearly shorter
    than the page's usual line (the last line of a paragraph). A line that is only a number (a page number) goes."""
    out = []
    for block in re.split(r"\n[ \t]*\n", text or ""):
        lines = [l.strip() for l in block.split("\n")]
        lines = [l for l in lines if l and not re.fullmatch(r"[-–—\s]*\d{1,4}[-–—\s]*", l)]
        if not lines:
            continue
        usual = statistics.median(len(l) for l in lines)
        para = ""
        for i, l in enumerate(lines):
            para = _join(para, l) if para else l
            last_of_para = END.search(l) and len(l) < 0.75 * usual and i < len(lines) - 1
            if last_of_para:
                out.append(para)
                para = ""
        if para:
            out.append(para)
    return out


def _picture(page):
    """A page's largest picture as PNG or JPEG bytes (None: none, or none that can be read)."""
    best, size = None, 0
    try:
        images = list(page.images)
    except Exception:  # a picture pypdf can't take apart
        return None
    for img in images:
        try:
            w, h = img.image.size
        except Exception:
            continue
        if w * h > size:
            best, size = img, w * h
    if best is None:
        return None
    try:
        w, h = best.image.size
        if best.data[:3] == b"\xff\xd8\xff" and max(w, h) <= MAX_SIDE and len(best.data) <= MAX_JPEG:
            return best.data  # a JPEG of a usual size as it is
        from PIL import Image
        image = best.image
        if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:  # see-through: on white (as a page is)
            rgba = image.convert("RGBA")
            image = Image.new("RGB", rgba.size, (255, 255, 255))
            image.paste(rgba, mask=rgba.getchannel("A"))
        else:
            image = image.convert("RGB")
        image.thumbnail((MAX_SIDE, MAX_SIDE))  # (a larger one cut down: no picture past the API's own picture limit)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=92)
        return out.getvalue()
    except Exception:  # a damaged picture (or one too large to open): the page is left unread
        return None


def read(data, first=1, ocr=None, max_chars=MAX_CHARS, max_answer=MAX_ANSWER, ocr_budget_s=OCR_BUDGET_S,
         time_budget_s=TIME_BUDGET_S, clock=time.monotonic):
    try:
        from pypdf import PdfReader
        from pypdf.errors import DependencyError, PdfReadError
    except ImportError:
        raise PdfError("reading PDFs needs the pypdf package") from None
    if b"%PDF-" not in data[:1024]:
        raise PdfError("not a PDF")
    started = clock()
    try:
        doc = PdfReader(io.BytesIO(data))
        if doc.is_encrypted and not doc.decrypt(""):
            raise PdfError("the PDF is locked with a password")
        pages = len(doc.pages)
    except PdfError:
        raise
    except DependencyError:  # locked in a way only an optional package opens (AES: cryptography)
        raise PdfError("the PDF is locked with a password") from None
    except (PdfReadError, ValueError, KeyError, TypeError, OSError):
        raise PdfError("the PDF can't be read (damaged)") from None
    if pages == 0:
        raise PdfError("the PDF has no pages")
    first = min(max(1, int(first)), pages)
    parts, ocred, unread = [], [], []
    chars, size, spent = 0, 2, 0.0
    n = first
    while n <= pages:
        if n > first and clock() - started >= time_budget_s:
            break  # this call's time is used: the next call goes on from here
        page = doc.pages[n - 1]
        try:
            text = page.extract_text() or ""
        except Exception:  # a page pypdf can't read: its picture, if it has one
            text = ""
        # a page with (almost) no text and a picture is a scan: its picture goes to the page reader (its own few
        # words stay if the reader finds none); a page with little text and no picture is just that text
        picture = _picture(page) if len(text.strip()) < SCANNED_CHARS else None
        by_ocr = picture is not None and ocr is not None
        if by_ocr:
            if spent >= ocr_budget_s and n > first:
                break  # OCR's time for this call is used: the next call goes on from here
            t0 = clock()
            seen = ocr(picture) or ""
            spent += clock() - t0
            if seen.strip():
                text = seen
                ocred.append(n)
        found = [{"page": n, "text": p} for p in paragraphs(text)]
        more_chars = sum(len(p["text"]) + 1 for p in found)
        more_size = sum(len(json.dumps(p)) + 1 for p in found)
        if chars + more_chars > max_chars or size + more_size > max_answer:
            if parts:
                if by_ocr and n in ocred:
                    ocred.remove(n)  # read again from here next time
                break  # this page goes in the next call
            while found and (chars + more_chars > max_chars or size + more_size > max_answer):  # one page over the
                gone = found.pop()  # limits on its own: what fits (the rest of the page isn't read)
                more_chars -= len(gone["text"]) + 1
                more_size -= len(json.dumps(gone)) + 1
        if not found:
            unread.append(n)
        parts += found
        chars += more_chars
        size += more_size
        n += 1
    return {"pages": pages, "first": first, "last": n - 1, "next": n if n <= pages else None, "parts": parts,
            "ocr": ocred, "unread": unread}
