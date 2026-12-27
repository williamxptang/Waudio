#!/usr/bin/env python3
"""mac-driver's aim (mac_driver/aim.py): from a rough spot to the exact one when what lies around it makes it plain, and
None whenever it doesn't.

  python3 backend/tests/test_mac_driver_aim.py
"""
import scratch  # noqa: F401 (first: its temp files go to a test run's folder)
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
from waudio.mac_driver import Around
from waudio.mac_driver.aim import named, sure, unchanged

# the words ask for this, and nothing else
for words, said in [("click the Reply button", "Reply"), ("Reply", "reply"), ("click Save As.", "Save As"), ("open Budget 2026", "Budget 2026"),
                    ("press the Open button please", "Open"), ("open The Reader", "The Reader")]:
    assert named(words, said), (words, said)
for words, said in [("click the star icon next to Reply", "Reply"), ("click Save As", "Save"), ("click Save", "Save As"), ("open Reading list", "Open"),
                    ("don't click Reply", "Reply"), ("click Reply and then Close", "Reply"), ("click the button", ""), ("click the button", "the"),
                    ("click Replying", "Reply"), ("the one left of Open", "Open")]:
    assert not named(words, said), (words, said)

WHOLE = (1280, 800)
at = lambda x, y: (x / 1.28, y / 0.8)  # pixels -> thousandths


def aim(words, spot, text=(), shapes=()):
    """-> the exact place in pixels, or None."""
    got = sure(words, at(*spot), Around(WHOLE, tuple(text), tuple(shapes)))
    return got and tuple(round(v * size / 1000) for v, size in zip(got, WHOLE))


save, reply = ("Save", (100, 100, 40, 14)), ("Reply", (200, 100, 40, 14))
star, bell = (300, 100, 16, 16), (340, 100, 16, 16)

# what was asked for by its name
assert aim("click Reply", (190, 100), [save, reply], [star]) == (220, 107)
assert aim("click Reply", (190, 100), [reply, ("Reply", (190, 95, 60, 24))]) == (220, 107), "a button and its own words are one thing"
assert aim("click Reply", (190, 100), [reply, ("Reply", (200, 140, 40, 14))]) is None, "two of that name"
assert aim("click the star next to Reply", (195, 105), [reply], [star]) is None, "Reply only says where"
assert aim("click Reply", (165, 107), [reply]) == (220, 107) and aim("click Reply", (150, 107), [reply]) is None, "too far off"
assert aim("click Reply", (2, 2), [("Reply", (0, 0, 0, 0))]) is None, "a box without a size"
# one shape, with nothing else close by
assert aim("click the star", (306, 104), [], [star]) == (308, 108), "on it"
assert aim("click the star", (293, 104), [], [star, bell]) == (308, 108), "just beside it"
assert aim("click the star", (290, 104), [], [star]) is None, "farther off"
assert aim("click the star", (325, 104), [], [star, (331, 100, 16, 16)]) is None, "between two"
assert aim("click the star", (308, 104), [save], [star]) is None, "words around it"
# a shape in pieces is one, and a background is none
assert aim("click the bell", (345, 105), [], [(340, 100, 16, 11), (345, 113, 6, 3)]) == (348, 108)
assert aim("click the star", (308, 108), [], [(230, 60, 160, 90), star]) == (308, 108)
assert aim("click the star", (308, 108), [], [(230, 60, 150, 95)]) is None
# nothing there, or nobody could look
assert aim("click the star", (308, 108)) is None and sure("click the star", (1, 1), None) is None
# never off the picture
assert aim("click the star", (1278, 100), [], [(1276, 96, 12, 8)]) is None

# --- is it still the same at the spot? (two pictures, as the app sends them)


def shot(*boxes, size=WHOLE, back="white", text="Reply"):
    im, out = Image.new("RGB", size, back), io.BytesIO()
    draw = ImageDraw.Draw(im)
    draw.text((640, 395), text, fill="black")
    for box in boxes:
        draw.rectangle(box, fill="gray")
    im.save(out, "JPEG", quality=60)
    return out.getvalue()


spot = at(650, 400)
assert unchanged(shot(), shot(), spot)
assert unchanged(shot(), shot((100, 100, 500, 700)), spot), "changed elsewhere"
assert unchanged(shot(), shot((670, 392, 671, 408)), spot), "a text cursor that blinks"
assert unchanged(shot(), shot((0, 0, 9, 9)), at(1279, 799)) and not unchanged(shot(), shot((1270, 790, 1279, 799)), at(1279, 799)), "at the edge"
for other in [shot(text="Delete"), shot(text=""), shot((610, 380, 690, 420)), shot((655, 390, 675, 410)), shot(back="black"),
              shot(size=(1280, 700)), b"no picture", b"", None]:
    assert not unchanged(shot(), other, spot) and not unchanged(other, shot(), spot)
print("test_mac_driver_aim: ok")
