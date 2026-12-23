#!/usr/bin/env python3
"""Read aloud's spoken form (engine/spoken.py): money shorthand the voice models read letter by letter is
written out; in Chinese and Japanese, brackets become pauses and citation marks go; everything else is left
as it was. Also which language a piece is in (Breeze's accent line goes by it).

  python3 backend/tests/test_spoken.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio.engine.spoken import brackets, language, money

WRITTEN_OUT = [  # (as written, as said)
    ("a $1bn firm", "a 1 billion dollars firm"),
    ("worth $1.5bn now", "worth 1.5 billion dollars now"),
    ("£2.5m in fees", "2.5 million pounds in fees"),
    ("€300k a year", "300 thousand euros a year"),
    ("$5tn of debt", "5 trillion dollars of debt"),
    ("¥2bn", "2 billion yen"),
    ("US$4 million", "4 million US dollars"),
    ("HK$10bn", "10 billion Hong Kong dollars"),
    ("$1,200m", "1,200 million dollars"),
    ("$3BN", "3 billion dollars"),
    ("$7 billion and $8m", "7 billion dollars and 8 million dollars"),
    ("a 2bn deal", "a 2 billion deal"),
    ("4.2tn", "4.2 trillion"),
    ("AU$5m", "5 million Australian dollars"),
    ("CA$5m", "5 million Canadian dollars"),
    ("价值$1bn的公司", "价值1 billion dollars的公司"),  # Chinese runs straight on: no space needed
    ("估值5bn美元", "估值5 billion美元"),
    ("日本は¥2bnを", "日本は2 billion yenを"),
]
LEFT_AS_IT_WAS = [
    "The ticket cost $12.99, or about £10.50 in London.",  # plain amounts: the models read these well
    "She ran 5m and lifted 20k of stone.",                  # m and k alone are metres and kilos too
    "Version 2bn3 of the file",                             # not a scale: letters run on
    "Call ext. $1bnx",                                      # not a scale either
    "",
    "Nothing to change here.",
]

assert WRITTEN_OUT and LEFT_AS_IT_WAS
for written, said in WRITTEN_OUT:
    assert money(written) == said, (written, money(written), said)
for text in LEFT_AS_IT_WAS:
    assert money(text) == text, (text, money(text))
assert money(None) is None

LANGUAGE_OF = [  # (piece, its language: None = read as now)
    ("今天早上下了一场小雨。", "zh"),
    ("人工智能（AI）的发展速度远超预期。", "zh"),
    ("今朝は小雨が降っていました。", "ja"),
    ("カフェラテを買いました。", "ja"),
    ("ｶﾌｪﾗﾃを買いました。", "ja"),                    # half-width katakana
    ("人工知能（AI）の進歩は速い。", "ja"),
    ("The tea is still warm.", None),
    ("I met 王 yesterday at the station.", None),  # a name in Chinese inside English: still English
    ("用 OpenAI 的 API 接口。", "zh"),                  # more characters than English words: Chinese
    ("Use the OpenAI API 接口。", None),               # fewer: English
    ("iPhone 好", None),                               # as many: English (they must outnumber)
    ("안녕하세요", None),
    ("ﾃﾞｽ ﾈ", "ja"),                             # Korean: not one of Breeze's own
    (money("达$1bn。"), "zh"),                          # the English words money() writes out don't make it English
    (money("は¥2bn。"), "ja"),
    ("Hong Kong dollars (港元)", None),                # typed currency words are English words
    ("New Zealand dollars, or 纽币.", None),
    ("", None),
]
assert LANGUAGE_OF
for piece, lang in LANGUAGE_OF:
    assert language(piece) == lang, (piece, language(piece), lang)
assert language(None) is None

BRACKETS_SAID = [  # (as written, as said)
    ("人工智能（AI）的发展", "人工智能，AI，的发展"),
    ("我在咖啡店（就是那家老店）买了咖啡。", "我在咖啡店，就是那家老店，买了咖啡。"),
    ("人工智能（AI）。", "人工智能，AI。"),                       # no comma before the full stop
    ("【重要】请注意安全。", "重要，请注意安全。"),               # a heading mark: no comma first
    ("研究表明[1]，效果很好。", "研究表明，效果很好。"),          # a citation goes
    ("见文献［12］和【3】。", "见文献和。"),
    ("如上所述[1, 2]。", "如上所述。"),
    ("角の喫茶店（二十年続いている古いお店です）で買いました。", "角の喫茶店，二十年続いている古いお店です，で買いました。"),
    ("東京(とうきょう)に行きました。", "東京，とうきょう，に行きました。"),  # half-width too
    ("这是空括号（）和符号（※）。", "这是空括号和符号。"),            # nothing to say inside: gone
    ("外层（内层（最里面）结束）完。", "外层，内层，最里面，结束，完。"),  # nested
    ("只有开头（没有结尾。", "只有开头，没有结尾。"),                # a bracket cut off by the sentence split
    ("他说「你好」。", "他说「你好」。"),
    ("他说……（笑）好吧。", "他说……笑，好吧。"),                     # no comma next to an ellipsis or a dash
    ("走——（笑）——停。", "走——笑——停。"),
    ("真的～（笑）", "真的～笑"),
    ("该理论已被证实。[12][13]", "该理论已被证实。"),               # a citation after the full stop
    ("研究表明……[1]", "研究表明……"),                           # quotation marks are not brackets
]
BRACKETS_LEFT = [
    "The model (a small one) runs fast [1].",   # English: the models read these well
    "See figure [a] and (b).",
    "没有括号的中文句子。",
    "",
]
assert BRACKETS_SAID and BRACKETS_LEFT
for written, said in BRACKETS_SAID:
    assert brackets(written) == said, (written, brackets(written), said)
for text in BRACKETS_LEFT:
    assert brackets(text) == text, (text, brackets(text))
assert brackets(None) is None
print("spoken checks: ok")
