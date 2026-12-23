"""Read aloud: shorthand the voice models read letter by letter, written out the way a person says it,
just before a piece goes to the model (the pill still shows the text as written).

    $1bn -> 1 billion dollars      £2.5m -> 2.5 million pounds      €300k -> 300 thousand euros
    $5tn -> 5 trillion dollars     US$4 million -> 4 million US dollars      a 2bn deal -> a 2 billion deal

Only money with a scale (k, m, mn, bn, b, tn, or the word: thousand … trillion), and "bn" / "tn" after a
number on their own ("m" and "k" alone are metres and kilos too). Plain amounts ("$12.99") are left to the
model, which reads those well.

In Chinese and Japanese (not English, which the models read well) brackets become pauses and citation marks go:
    人工智能（AI）的发展 -> 人工智能，AI，的发展      【重要】请注意 -> 重要，请注意      研究表明[1]，-> 研究表明，
Quotation marks (「」『』) stay. language() says which a piece is in; Breeze's accent line goes by it too.
(The model server's own copy of the app's engine/spoken.py (server split phase 3): the server runs without the app's code.)
"""
import re

# the currency symbol -> its name, as said after the amount ("yen" has no plural)
CURRENCIES = {
    "US$": "US dollars", "HK$": "Hong Kong dollars", "NZ$": "New Zealand dollars", "AU$": "Australian dollars", "CA$": "Canadian dollars",
    "A$": "Australian dollars", "R$": "reais",
    "C$": "Canadian dollars", "S$": "Singapore dollars", "$": "dollars", "£": "pounds", "€": "euros",
    "¥": "yen", "₹": "rupees",
}
SCALES = {"k": "thousand", "m": "million", "mn": "million", "b": "billion", "bn": "billion", "tn": "trillion",
          "thousand": "thousand", "million": "million", "billion": "billion", "trillion": "trillion"}

_SYMBOL = "|".join(re.escape(s) for s in sorted(CURRENCIES, key=len, reverse=True))
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
# a symbol, the amount, then the scale: letters right after the number ("$1bn"), a word after a space ("$1 billion")
# the edges are Latin letters and digits only: Chinese and Japanese run straight on ("价值$1bn的")
MONEY = re.compile(rf"(?<![A-Za-z0-9_$£€¥₹])({_SYMBOL})\s?({_NUMBER})(?:(k|m|mn|bn|b|tn)|\s(thousand|million|billion|trillion))(?![A-Za-z0-9_])", re.I)
BARE = re.compile(rf"(?<![A-Za-z0-9_.,$£€¥₹])({_NUMBER})(bn|tn)(?![A-Za-z0-9_])", re.I)


def _money(m):
    symbol = next(s for s in CURRENCIES if s.lower() == m.group(1).lower())
    return f"{m.group(2)} {SCALES[(m.group(3) or m.group(4)).lower()]} {CURRENCIES[symbol]}"


def money(text):
    """The text with money shorthand written out; anything else as it was."""
    if not text:
        return text
    text = MONEY.sub(_money, text)
    return BARE.sub(lambda m: f"{m.group(1)} {SCALES[m.group(2).lower()]}", text)


HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u30fc\uff66-\uff9f]")  # hiragana, katakana (also half-width) and ー, not ・
LATIN_WORD = re.compile(r"[A-Za-z]+")
_NAMES = lambda names: "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))
WRITTEN_OUT = re.compile(rf"\d[\d,.]*\s(?:{_NAMES(SCALES.values())})(?:\s(?:{_NAMES(CURRENCIES.values())}))?")  # money()'s own


def language(text):
    """"ja" (it has kana) or "zh" for a piece with more Chinese characters and kana than English
    words (not counting the ones money() wrote out), None for anything else (English, Korean …: read as it always was)."""
    text = text or ""
    kana, han = len(KANA.findall(text)), len(HAN.findall(text))
    english = LATIN_WORD.findall(WRITTEN_OUT.sub(" ", text))
    if not kana + han or kana + han <= len(english):
        return None
    return "ja" if kana else "zh"


OPEN, CLOSE = "（([［【〔", "）)]］】〕"
CITATION = re.compile(r"[\[［【]\s*(?:\d{1,3}(?:\s*[,，、\-–]\s*\d{1,3})*|[a-z])\s*[\]］】]")  # [1] [1, 2] ［12］ 【3】 [a]
PAIR = re.compile(rf"[{re.escape(OPEN)}]([^{re.escape(OPEN + CLOSE)}]*)[{re.escape(CLOSE)}]")  # an innermost pair
STRAY = re.compile(rf"[{re.escape(OPEN + CLOSE)}]")
SAYABLE = re.compile(r"[^\W_]")
NO_COMMA_AFTER = "。！？；：、，,.!?;:「『“‘…‥—～~"
NO_COMMA_BEFORE = "。！？；：、，,.!?;:」』”’…‥—～~"


def brackets(text):
    """Brackets in a Chinese or Japanese piece -> commas (a pause either side), citation marks and brackets
    with nothing to say dropped; other pieces as they were."""
    if not text or language(text) is None:
        return text
    text = CITATION.sub("", text)
    while True:  # innermost pair first, so nested ones come apart too
        said = PAIR.sub(lambda m: f"，{m[1].strip()}，" if SAYABLE.search(m[1]) else "", text)
        if said == text:
            break
        text = said
    text = STRAY.sub("，", text)  # one the sentence split cut from its partner
    text = re.sub(r"\s*，[\s，]*", "，", text)
    text = re.sub(rf"(?:^|(?<=[{re.escape(NO_COMMA_AFTER)}]))，|，(?=[{re.escape(NO_COMMA_BEFORE)}]|$)", "", text)
    return text


def said(text):
    """The piece as it goes to the voice model."""
    return brackets(money(text))
