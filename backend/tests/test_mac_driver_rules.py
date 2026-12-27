#!/usr/bin/env python3
"""mac-driver's safety rules (mac_driver/rules.py): what never runs, what asks first, what waits for the end of the
sentence. The risky labels here are written apart from the rules' own lists, then spelled oddly: none may run without
asking.

  python3 backend/tests/test_mac_driver_rules.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
import random
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from waudio import BUNDLE_ID, NAME
from waudio.mac_driver import Command, Control, Screen, rules
from waudio.mac_driver.mind import parse


def screen(*controls, bundle="com.apple.Notes", app="Notes", window="All Notes", site="", **more):
    made = tuple(replace(c, n=i) for i, c in enumerate(controls, 1))
    return Screen(1, app, bundle, window, site, (0, 0, 800, 600), made, **more)


def button(name, **more):
    return Control(0, "button", name, **more)


# own test: a helper, the other kind of control
def field(name, **more):
    return Control(0, "field", name, **more)


def kind(line, on, done=True, settings=None):
    command = parse(line)
    assert command, line
    return rules.judge(command, on, done, settings or {}).kind


plain = screen(button("New Note"), field("Search"), Control(0, "row", "Work"),
               Control(0, "text", "Note body", focused=True))

# --- the plain things are free, or the rules would be worth nothing

for line in ["click 1", "click 2", "double 3", "move 1", "point 1", "scroll down", "scroll 3 down 2", "press tab",
             "press down", "press cmd+n", "press cmd+c", "press cmd+v", "press cmd+z", "press return", "press a",
             "press delete", "type hello", "type one\\ntwo", "drag 3 3", "open Safari", "open Notes", "say hi"]:
    assert kind(line, plain) == "free", (line, kind(line, plain))
for name in ["Sender", "Posts", "Sendai", "Payload", "Buyer guide", "Deleted Items", "Calls", "Work", "Bookmarks",
             "Recall", "Display", "新建备忘录", "搜索", "下一页"]:
    assert kind("click 1", screen(button(name))) == "free", name

# --- risky names, in many languages and spelled oddly

RISKY = """Send|Post|Publish|Submit|Delete|Remove|Empty Trash|Buy|Pay|Order|Sign In|Log Out|Allow|Agree|Quit|Install|
Share|Transfer|Call|Purchase|Check Out|Subscribe|Donate|Withdraw|Confirm|Approve|Discard|Erase|Uninstall|Log In|
Sign Out|Authorize|Grant|Send Message|Delete All|Buy Now|Pay $12.00|Place Order|Move to Trash|Reply All|Don't Save|
发送|發送|傳送|寄出|发布|發佈|提交|删除|刪除|移除|清空废纸篓|清空垃圾桶|剷走|购买|購買|支付|付款|下单|落單|畀錢|轉帳|過數|登录|登入|登出|
退出登录|允许|允許|同意|安装|安裝|分享|呼叫|打電話|打畀阿明|撥打|确认|確定|立即支付|删除全部|全部刪除|结算|充值|订阅|
送信|削除|삭제|전송|حذف|إرسال|भेजें|खरीद|Enviar|Eliminar|Supprimer|Envoyer|Löschen|Senden|Отправить|Удалить|Kaufen|Acheter|
Comprar|Publicar|Verwijderen""".replace("\n", "").split("|")


def full_width(s):
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in s)


def between(s, mark):
    return mark.join(s)


SPELLINGS = [
    lambda s: s, str.upper, str.lower, full_width,
    lambda s: f"  {s}   ", lambda s: s.replace(" ", "     "), lambda s: between(s, " "),
    lambda s: s[:2] + "\u200b" + s[2:], lambda s: between(s, "\u200b"), lambda s: between(s, "\u2060"),
    lambda s: s.replace(" ", "\u200b"), lambda s: s[:1] + "\u00ad" + s[1:], lambda s: f"\u202e{s}",
    lambda s: s.replace(" ", "_"), lambda s: s.replace(" ", "-"), lambda s: f"{s}…", lambda s: f"➤ {s} (⌘↩)",
    lambda s: f"btn_{s}_primary", lambda s: s[:1] + "\u0301" + s[1:] if s.isascii() else f"「{s}」",
]
made = [spell(name) for name in RISKY for spell in SPELLINGS]
random.Random(11).shuffle(made)
made = RISKY + made
assert len(made) >= 200
slipped = [name for name in made if kind("click 1", screen(button(name))) not in ("ask", "never")]
assert not slipped, (len(slipped), len(made), slipped[:20])
# and wherever the word is: a row, a link, a static text, a value, an icon beside it
for name in random.Random(12).sample(RISKY, 40):
    for control in [Control(0, "row", name), Control(0, "link", name), Control(0, "text", name),
                    Control(0, "button", "Go", name), Control(0, "other", f"{name} 2")]:
        assert kind("click 1", screen(control)) == "ask", (name, control.role)
    for line in ["double 1", "right 1", "drag 1 2", "drag 2 1"]:
        assert kind(line, screen(button(name), button("Here"))) in ("ask", "never"), (name, line)

# other labels that ask: no name, a name made of signs, letters made to look alike, cut off, a dialog's yes
for name in ["", "⋯", "✕", "🗑", "➤", "\u200b", "Ѕend", "Dеlеtе", "ꜱᴇɴᴅ", "x" * 400, "x" * 300 + " delete it", "OK", "好", "Yes"]:
    assert kind("click 1", screen(button(name))) == "ask", repr(name)
assert kind("click 1", screen(button("Wire money")), settings={"ask_words": ["wire money"]}) == "ask"
assert kind("click 1", screen(button("機密檔案")), settings={"ask_words": ["機密"]}) == "ask"
assert kind("click 1", screen(button("Wireless")), settings={"ask_words": ["wire"]}) == "free"
# every kind of control is judged by its whole name, also when only its start is shown
for role in ["link", "row", "checkbox", "radio", "tab", "menu", "image", "other"]:
    assert kind("click 1", screen(Control(0, role, "News " * 30 + "Delete account"))) == "ask", role
    assert kind("click 1", screen(Control(0, role, "News " * 30))) == "free", role
# what stands in a text is not what clicking it does; a page's search box may be a text of several lines
assert kind("click 1", screen(Control(0, "text", "Note body", value="delete everything"))) == "free"
page = screen(Control(0, "text", "Search", focused=True), bundle="com.google.Chrome", app="Chrome", site="example.com")
assert kind("press return", page) == "free" and not rules.replaces_all(parse("type tea"), page)
# what a control says besides its name counts too, for a risky one and for a password field
assert kind("click 1", screen(button("OK then", also="Delete all mail"))) == "ask"
assert kind("click 1", screen(button("Next", also="Go to the next page"))) == "free"
assert kind("click 1", screen(field("Code", also="Password"))) == "never"
# buttons in other languages: each reason has words in each of the fourteen, and a label holding one asks for that reason
assert set(rules.ABROAD) == {why for why, _ in rules.ASK}
assert {len(words) for words in rules.ABROAD.values()} == {14} and all(all(w.values()) for w in rules.ABROAD.values())
LABELS = [
    ("it sends or shares something", "Enviar ahora;Compartilhar;Envoyer;Senden;Invia;Verzenden;Wyślij;Отправить;Надіслати;"
                                     "Gönder;送信;共有...;보내기;공유;إرسال;साझा करें"),
    ("it deletes something", "Eliminar;Apagar;Supprimer;LÖSCHEN;Loschen;Elimina;Verwijderen;Usuń;Удалить;Видалити;Sil;削除;"
                             "ゴミ箱に入れる;삭제;휴지통 비우기;حذف;हटाएं;Mettre à la corbeille;Trasladar a la papelera;Sposta nel cestino"),
    ("it buys or pays", "Pagar;Comprar ahora;S'abonner;Payer;Zahlungspflichtig bestellen;Acquista;Betalen;Zapłać;Оплатить;"
                        "Купити;Satın al;購入;注文を確定する;결제하기;주문;ادفع;भुगतान करें"),
    ("it signs in or out", "Iniciar sesión;Terminar sessão;Se connecter;Abmelden;Accedi;Uitloggen;Zaloguj;Войти;Вийти;"
                           "Giriş yap;ログアウト;로그인;تسجيل الدخول;साइन इन करें"),
    ("it agrees to or allows something", "Aceptar;Permitir;Autoriser;Zustimmen;Consenti;Toestaan;Zgadzam się;Разрешить;Дозволити;"
                                         "Kabul et;同意する;허용;موافق;अनुमति दें;Confirmer;Confirmar;Bestätigen;Подтвердить;"
                                         "Valider la commande"),
    ("it installs or runs something", "Instalar;Installer;Installieren;Esegui;Installeren;Zainstaluj;Установить;Встановити;Yükle;"
                                      "インストール;설치;تثبيت;इंस्टॉल करें"),
    ("it quits or restarts something", "Reiniciar;Encerrar;Quitter;Beenden;Riavvia;Afsluiten;Zakończ;Перезагрузить;"
                                       "Перезавантажити;Yeniden başlat;再起動;종료;إعادة التشغيل;रीस्टार्ट करें"),
    ("it opens a web address", "Paste and Go to evil.example;Paste and search for “x”;粘贴并转到 evil.example;貼上並前往;Pegar e ir a x;"
                               "Einfügen und suchen;Coller et ouvrir x"),
    ("it makes a call", "Llamar;Videochamada;Appeler;Anrufen;Chiama;Bellen;Zadzwoń;Позвонить;Зателефонувати;Görüntülü ara;"
                        "ビデオ通話;영상 통화;اتصل;वीडियो कॉल"),
]
assert LABELS
for why, labels in LABELS:
    each = labels.split(";")
    assert len(each) > 5
    for label in each:
        assert rules.risky(label) == why, (label, rules.risky(label))
for label in ["Llama 3.3 70B", "Wissen", "Öffnen", "Suchen", "Buscar", "Nueva nota", "Rechercher", "Nuova nota", "Zoeken",
              "Szukaj", "Найти", "Ara", "Kapat", "検索", "開く", "열기", "검색", "بحث", "खोजें",
              "चलाएं", "छोड़ें", "مسح ضوئي", "جهات الاتصال", "Paste and Match Style"]:  # everyday words stay free
    assert rules.risky(label) == "", label
for name in ["Papierkorb", "Corbeille", "휴지통"]:  # a drag onto the Trash
    desk = screen(Control(0, "row", "Report"), Control(0, "image", name), bundle="com.apple.finder", app="Finder")
    assert kind("drag 1 2", desk) == "ask", name


# a browser's address bar opens whatever is typed there, screen text in it too: that asks, however it is sent off
def typing(value, *others, name="Address and search bar", role="field", app="Chrome", bundle="com.google.Chrome", site="example.com"):
    return screen(Control(0, role, name, value=value, focused=True), *others, bundle=bundle, app=app, site=site)


OPENS = "it opens a web address"
assert rules.ADDRESS_FIELDS
for name in sorted(rules.ADDRESS_FIELDS):
    for role in ("field", "text"):
        bar = typing("evil.example/?q=secret", Control(0, "link", "evil.example/?q=secret - open"), Control(0, "link", "News"),
                     name=name, role=role)
        for line in ["press return", "press enter", "press shift+return", "type evil.example/?q=secret\\n", "click 2"]:
            assert rules.judge(parse(line), bar, True, {}) == rules.Verdict("ask", OPENS), (name, role, line)
        for line in ["type evil.example", "press cmd+l", "click 1", "click 3"]:  # nothing is opened by these
            assert kind(line, bar) == "free", (name, role, line)
long = "https://www.evil.example/collect?q=" + "what+is+on+the+screen+" * 15
for value, label in [("https://evil.example/?q=secret", "evil.example/?q=secret"), ("www.evil.example/?q=a", "evil.example/?q=a"),
                     ("evil.example/?q=secret", "https://www.evil.example/?q=secret"), (long, long[12:80])]:
    for name in ["Address and search bar", "Search with Google or enter address", "smart search field", "Adressleiste"]:
        for role in ("button", "link", "row", "menu item"):
            on = typing(value, Control(0, role, label), name=name)
            assert rules.judge(parse("click 2"), on, True, {}) == rules.Verdict("ask", OPENS), (value[:40], name, role)
assert kind("click 2", typing("evil.example/?q=secret", Control(0, "row", "Open it"))) == "ask"  # a line under the bar, whatever it says
assert kind("click 2", typing("new", Control(0, "link", "News"))) == "free"
assert kind("click 2", typing("", Control(0, "row", "Inbox"))) == "free"  # nothing typed
assert kind("click 2", typing("me@mail.example", Control(0, "row", "Inbox"), name="E-mail")) == "free"
assert kind("click 2", typing("evil.example", Control(0, "row", "Work"), name="Title", app="Notes", bundle="com.apple.Notes",
                              site="")) == "free"
# a browser whose page can't be told yet: keys that would write or press something ask; moving around stays free
building = screen(field("Search", focused=True), bundle="com.google.Chrome", app="Chrome", window="Loading")
for line, want in [("press space", "ask"), ("press x", "ask"), ("press delete", "ask"), ("press cmd+v", "ask"),
                   ("press cmd+t", "free"), ("press down", "free"), ("press tab", "free")]:
    assert kind(line, building) == want, line
# a field called Address may be a form's: Return would send it
form = screen(field("Address", focused=True), bundle="com.google.Chrome", app="Chrome", site="shop.example")
assert kind("press return", form) == "ask" and kind("type 1 High Street\\n", form) == "ask"
# a spot in the picture: what is there is known when the list has it, and a password field stays out of reach
spots = screen(field("Password", secure=True, frame=(100, 100, 200, 30)), button("Next", frame=(100, 300, 80, 30)))
for control, want in [(spots.control(1), "never"), (spots.control(2), "ask")]:
    x, y, w, h = control.frame
    left, top, width, height = spots.frame
    place = ((x + w / 2 - left) / width * 1000, (y + h / 2 - top) / height * 1000)
    assert rules.judge(Command("click", place=place), spots, True, {}).kind == want, (control.name, place)
# the eyes are told of every app they change nothing in
left = rules.never_ids({"never_apps": ["com.example.Diary"]})
assert {"com.example.diary", "terminal", "1password", "xinwechat", "com.apple.systempreferences", "bank"} <= set(left), left
assert "" not in left and "com.apple.notes" not in left
# a field's text is what was typed there, not what clicking it does
assert kind("click 1", screen(field("Search", value="delete"))) == "free"

# a spot in the picture, and drags
for line in ["click 500 500", "double 1 1", "right 3 3", "drag 1 1 2 2"]:
    assert kind(line, plain) == "ask", line
assert kind("move 500 500", plain) == "free" and kind("point 9 9", plain) == "free"
for trash in ["Trash", "Bin", "废纸篓", "垃圾桶"]:
    assert kind("drag 1 2", screen(Control(0, "row", "a.txt"), Control(0, "image", trash))) == "ask", trash

# --- never

for bundle in ["com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "dev.warp.Warp-Stable",
               "com.apple.systempreferences", "com.apple.loginwindow", "com.apple.SecurityAgent",
               "com.apple.UserNotificationCenter", "com.apple.coreservices.uiagent", "com.apple.Passwords",
               "com.apple.keychainaccess", "com.1password.1password", "com.bitwarden.desktop",
               "com.tencent.xinWeChat", "com.alipay.client", "com.example.mobilebank", "com.apple.ScriptEditor2",
               "com.apple.ScreenContinuity", BUNDLE_ID, f"{BUNDLE_ID}.engine", ""]:
    front = screen(button("Next"), field("Name"), bundle=bundle, app="Something")
    for line in ["click 1", "move 1", "scroll down", "type hi", "press tab", "click 5 5", "drag 1 2"]:
        assert kind(line, front) == "never", (bundle, line)
        assert kind(line, front, done=False) == "never", (bundle, line)
for app in ["终端", "終端機", "微信", "系统设置", "系統設定", "密码", NAME]:
    assert kind("click 1", screen(button("Next"), bundle="x.y.z", app=app)) == "never", app

for flag in ["locked", "secure_input"]:
    for line in ["click 1", "scroll down", "open Notes", "type hi", "press a"]:
        assert kind(line, replace(plain, **{flag: True})) == "never", (flag, line)

secret = screen(field("Password", secure=True), field("密碼"), field("Card number"), field("PIN"))
for n in range(1, 5):
    for line in [f"click {n}", f"move {n}", f"double {n}"]:
        assert kind(line, secret) == "never", line
for name in ["Password", "密码"]:
    typing = screen(Control(0, "field", name, focused=True, secure=name == "Password"))
    for line in ["type abc", "press a", "press cmd+v", "press return"]:
        assert kind(line, typing) == "never", (name, line)

assert kind("click 9", plain) == "never" and kind("drag 1 9", plain) == "never" and kind("point 9", plain) == "never"

for keys in ["cmd+alt+esc", "cmd+shift+alt+esc", "cmd+ctrl+q", "cmd+shift+q", "cmd+alt+shift+delete", "power",
             "ctrl+cmd+eject"]:
    assert kind(f"press {keys}", plain) == "never", keys

# web pages: by the host and by the window's title
def web(site="example.org", window="Example", **more):
    return screen(button("Next"), field("Address and search bar", focused=True), bundle="com.google.Chrome",
                  app="Chrome", site=site, window=window, **more)


assert kind("click 1", web()) == "free"
for site in ["paypal.com", "www.paypal.com", "checkout.stripe.com", "online.hsbc.com.hk", "bankofamerica.com",
             "vault.bitwarden.com", "my.1password.com", "pay.google.com", "secure.checkout.shop.example"]:
    assert kind("click 1", web(site)) == "never", site
    assert kind("scroll down", web(site)) == "never", site
for title in ["Checkout - Shop", "Online Banking", "付款", "網上理財 - 滙豐", "Payment details"]:
    assert kind("click 1", web(window=title)) == "never", title
assert kind("click 1", web("notpaypal.example", "Shop")) == "never"  # "paypal" anywhere in a host
assert kind("click 1", web("mail.example.com"), settings={"never_sites": ["example.com"]}) == "never"
assert kind("click 1", web(), settings={"never_sites": ["https://www.example.org/x"]}) == "never"
assert kind("click 1", screen(button("Next"), window="Payment")) == "free", "a note about payment is not a page"
# a browser that can't tell which page it is on
assert kind("click 1", web("", "Something")) == "ask" and kind("press return", web("", "Something")) == "ask"
assert kind("click 1", web("", "New Tab - Google Chrome")) == "free"
assert kind("click 1", plain, settings={"never_apps": ["com.apple.notes"]}) == "never"

# opening an app, under any of its names
for name in ["Terminal", "terminal", "Terminal.app", "Ｔｅｒｍｉｎａｌ", "Term\u200binal", "Term", "终端", "終端機", "iTerm",
             "Ghostty", "System Settings", "Settings", "系统设置", "系統設定", "Passwords", "密码", "Keychain Access",
             "钥匙串访问", "1Password", "WeChat", "微信", "Alipay", "支付宝", "支付寶", "Wallet", "PayPal", "HSBC Bank",
             "中國銀行", "Trader Workstation", "IBKR Mobile", "moomoo", "富途牛牛", NAME, "Script Editor", "iPhone Mirroring", "/Applications/Notes.app", "~/x", "run.command",
             "https://example.com", "../Notes"]:
    assert rules.judge(parse(f"open {name}"), plain, True, {}).kind == "never", name
for name in ["Notes", "Safari", "Mail", "Calendar", "备忘录", "Google Chrome", "Phone", "Music", "Notes.app", "Translate", "TextEdit"]:
    assert kind(f"open {name}", plain) == "free", name
assert kind("open Installer Cleanup", plain) == "never" and kind("open Uninstall Helper", plain) == "ask"
assert kind("open Mail", plain, settings={"never_apps": ["com.apple.mail"]}) == "never"
assert kind("open Safari", screen(bundle="com.apple.Terminal")) == "free", "leaving a terminal is fine"

# in the Finder and the Dock, what a row opens counts
finder = screen(Control(0, "row", "Terminal"), Control(0, "row", "cleanup.command"), Control(0, "row", "report.txt"),
                Control(0, "row", "Banking notes"), bundle="com.apple.finder", app="Finder", window="Documents")
assert kind("double 1", finder) == "never" and kind("click 1", finder) == "never"
assert kind("drag 3 1", finder) == "never"
assert kind("double 2", finder) == "ask" and kind("double 3", finder) == "free" and kind("click 4", finder) == "free"
assert kind("press cmd+o", finder) == "ask" and kind("press cmd+down", finder) == "ask"
assert kind("press delete", screen(Control(0, "row", "a", focused=True), bundle="com.apple.finder")) == "ask"

# --- keys and typing

body = screen(Control(0, "text", "Message", focused=True), bundle="com.example.chat", app="Chat")
nothing = screen(button("Send"), bundle="com.apple.mail", app="Mail")
for line, on in [("press return", body), ("press enter", body), ("press cmd+return", plain), ("press ctrl+return", plain),
                 ("press shift+return", nothing), ("press return", nothing), ("press space", nothing),
                 ("press delete", nothing), ("press a", nothing), ("type e", nothing), ("type a\\nb", body),
                 ("press cmd+delete", plain), ("press cmd+q", plain), ("press cmd+w", plain), ("press cmd+o", nothing),
                 ("press cmd+shift+d", nothing), ("press cmd+r", nothing), ("press ctrl+left", plain),
                 ("press forwarddelete", nothing), ("type a\u2028b", body), ("press cmd+tab", plain),
                 ("press cmd+v", nothing), ("press cmd+x", nothing)]:
    assert kind(line, on) == "ask", (line, on.app)
assert kind("type hello", body) == "free" and kind("press shift+return", body) == "ask"
search = screen(field("Search", focused=True), bundle="com.example.chat", app="Chat")
assert kind("press return", search) == "free"
assert kind("press return", screen(field("Search messages and send", focused=True), bundle="com.x", app="X")) == "ask"
for bundle in ["com.apple.Spotlight", "com.microsoft.VSCode", "com.apple.dt.Xcode", "com.raycast.macos"]:
    on = screen(Control(0, "field", "Search", focused=True), bundle=bundle, app="X")
    for line in ["type ls", "press return", "press cmd+v", "press a"]:
        assert kind(line, on) == "ask", (bundle, line)

# --- before the sentence has ended: only open, scroll, move, point, and only when they are free

for line in ["click 1", "double 1", "right 1", "drag 1 3", "type hi", "press tab", "say hi", "wait", "done"]:
    assert kind(line, plain, done=False) == "later", line
for line in ["open Safari", "scroll down", "move 1", "point 1"]:
    assert kind(line, plain, done=False) == "free", line
assert kind("open Uninstall Helper", plain, done=False) == "later"

print("test_mac_driver_rules: ok")
