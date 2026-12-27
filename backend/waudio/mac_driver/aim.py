"""Where exactly a click on a spot in the picture goes, when what lies around the spot (eyes.near) makes it plain: then no
second look by the model is needed. Unsure is None, and the model looks closer.

With Qwen4 on 313 clicks on drawn pages (dots, icons, buttons, lists; light, dark, on a photo) it was sure of 209 and
right each time. (Its first version took "the star next to Reply" for Reply: hence named().)
"""
import io
import math
import re

NAMED = 40                   # pixels: what was asked for by name is no farther from the spot than this
NEAR, NEXT, JOIN = 8, 16, 2  # pixels: the shape this close, the next one no closer than this; pieces this close are one shape
LARGE = (150, 95)            # an outline this wide or high is a background, not a thing
SPOT = (40, 30)              # pixels each way from a spot: what a click there is about
CHANGED, SHARE = 40, .01     # it changed: more than this share of them is this much lighter or darker (a blinking text cursor isn't)
FILL = set("click press tap hit push open select choose double right please the a an on button row item tab link menu now".split())


def _joined(boxes):
    """Outlines that nearly touch, as one: a bell and its clapper."""
    boxes, again = [list(b) for b in boxes if b[2] < LARGE[0] and b[3] < LARGE[1]], True
    while again:
        again = False
        for i, p in enumerate(boxes):
            for j in range(i + 1, len(boxes)):
                q = boxes[j]
                if all(max(p[k], q[k]) - min(p[k] + p[k + 2], q[k] + q[k + 2]) <= JOIN for k in (0, 1)):
                    x, y = min(p[0], q[0]), min(p[1], q[1])
                    boxes[i] = [x, y, max(p[0] + p[2], q[0] + q[2]) - x, max(p[1] + p[3], q[1] + q[3]) - y]
                    del boxes[j]
                    again = True
                    break
            if again:
                break
    return boxes


def _away(box, x, y):
    return math.hypot(max(box[0] - x, 0, x - box[0] - box[2]), max(box[1] - y, 0, y - box[1] - box[3]))


def named(words, said):
    """The words ask for this and nothing else: "click the Reply button", but not "the star next to Reply"."""
    order, name = (re.findall(r"\w+", text.casefold()) for text in (words, said))
    if not set(name) - {"the", "a", "an"}:
        return False
    return any(order[i:i + len(name)] == name and set(order[:i] + order[i + len(name):]) <= FILL
               for i in range(len(order) - len(name) + 1))


def sure(words, place, around):
    """-> the exact place (0-1000 across and down), or None. Sure is: the one thing there is called what the owner asked
    for; or nothing is written there, and there is one shape at the spot with no other close by."""
    if around is None:
        return None
    x, y = (at / 1000 * size for at, size in zip(place, around.size))
    said = [box for text, box in around.text if min(box[2:]) > 0 and named(words, text)]
    # a control and the words on it are one thing
    said = [b for i, b in enumerate(said) if not any(_away(c, b[0] + b[2] / 2, b[1] + b[3] / 2) == 0 and (c[2] * c[3], -j) > (b[2] * b[3], -i)
                                                    for j, c in enumerate(said) if j != i)]
    if said:
        box = said[0] if len(said) == 1 and _away(said[0], x, y) <= NAMED else None
    elif around.text:
        box = None
    else:
        near = sorted((_away(b, x, y), b) for b in _joined(around.shapes))
        box = near[0][1] if near and near[0][0] <= NEAR and (len(near) == 1 or near[1][0] >= NEXT) else None
    if box is None:
        return None
    exact = tuple(round((box[k] + box[k + 2] / 2) / around.size[k] * 1000, 1) for k in (0, 1))
    return exact if all(0 <= v <= 1000 for v in exact) else None


def unchanged(before, after, place):
    """At this place (0-1000), two pictures of the window show the same. One that can't be read never does."""
    if not (before and after):
        return False
    if before == after:
        return True
    import numpy as np
    from PIL import Image
    try:
        first, second = (Image.open(io.BytesIO(jpeg)).convert("L") for jpeg in (before, after))
    except (OSError, ValueError):
        return False
    if first.size != second.size:
        return False
    x, y = (at / 1000 * size for at, size in zip(place, first.size))
    box = (max(int(x) - SPOT[0], 0), max(int(y) - SPOT[1], 0), min(int(x) + SPOT[0], first.width), min(int(y) + SPOT[1], first.height))
    first, second = (np.asarray(im.crop(box), dtype=int) for im in (first, second))
    return bool((abs(first - second) > CHANGED).mean() <= SHARE)
