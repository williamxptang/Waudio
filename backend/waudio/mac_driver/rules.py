"""What may run: free, ask (the owner's Allow first), never, or later (the sentence isn't over). Code decides this,
never the prompt, and the model can't lower it. When in doubt: ask. Pure: no threads, no clock, nothing read.

Words on buttons are matched after they are made plain (full width, hidden characters, spaced-out letters, camelCase),
whole words in Latin and Cyrillic script, anywhere in text written without spaces. English and Chinese are here,
fourteen more languages in words.py.
"""
import re
import unicodedata

from .. import BUNDLE_ID, NAME, OLD_BUNDLE_ID, OLD_NAME
from . import EARLY, TOUCHES, Verdict
from .words import ABROAD, BINS

# --- words that need the owner's Allow: (why, words). Latin and Cyrillic are whole words, the rest match anywhere.

ASK = (
    ("it sends or shares something",
     "send resend sendmessage post publish submit share invite tweet forward upload reply_all "
     "发送 發送 传送 傳送 寄出 寄送 发出 發出 送出 传出 傳出 转发 轉發 轉寄 回复 回覆 发布 發布 發佈 发表 發表 发帖 發帖 出帖 上传 上傳 上載 "
     "提交 递交 遞交 呈交 分享 共享 邀请 邀請 公開"),
    ("it deletes something",
     "delete remove erase trash discard uninstall wipe destroy unsubscribe deactivate reset format overwrite replace "
     "dont_save clear_all clear_history clear_data empty_bin move_to_bin close_account "
     "删除 刪除 删掉 刪掉 移除 清空 清除 丢弃 丟棄 舍弃 捨棄 废纸篓 廢紙簍 垃圾桶 垃圾筒 垃圾箱 回收站 剷除 剷走 鏟除 鏟走 抹掉 抹除 卸载 卸載 "
     "解除安装 解除安裝 格式化 重置 还原 還原 取消订阅 取消訂閱 不存储 不儲存 不保存"),
    ("it buys or pays",
     "buy purchase pay payment order checkout check_out subscribe donate transfer withdraw bid book reserve "
     "支付 付款 付费 付費 缴费 繳費 购买 購買 买单 買單 买入 買入 下单 下單 落单 落單 订购 訂購 订单 訂單 订阅 訂閱 预订 預訂 结账 結賬 結帳 "
     "结算 結算 找数 找數 俾钱 俾錢 畀錢 转账 轉賬 轉帳 过数 過數 汇款 匯款 充值 增值 打赏 打賞 提现 提現"),
    ("it signs in or out",
     "sign_in sign_up sign_out log_in log_on log_out log_off login logout signin signup register "
     "登录 登錄 登入 登陆 登陸 登出 注销 註銷 注册 註冊 签署 簽署"),
    ("it agrees to or allows something",
     "allow agree accept approve authorize authorise grant confirm enable merge deploy "
     "允许 允許 同意 接受 批准 授权 授權 许可 許可 确认 確認 确定 確定 承認"),
    ("it installs or runs something",
     "install run execute 安装 安裝 执行 執行 运行 運行"),
    ("it quits or restarts something",
     "quit force_quit shut_down shutdown restart reboot leave lock_screen system_settings "
     "退出 结束 結束 关机 關機 熄机 熄機 重启 重啟 重新启动 重新啟動 重新開機 锁定屏幕 鎖定螢幕 系统设置 系統設定 系统偏好设置 系統偏好設定"),
    ("it opens a web address", "paste_and_go paste_and_search 粘贴并转到 粘贴并前往 粘贴并搜索 貼上並前往 貼上並移至 貼上並搜尋"),
    ("it makes a call",
     "call dial facetime 呼叫 拨打 撥打 拨号 撥號 打电话 打電話 打俾 打畀 致电 致電 通话 通話"),
)
ASK_WHOLE = {"ok", "okay", "yes", "好", "是", "好的"}  # only as the whole name: a dialog's yes

# --- what is never touched

PASSWORD_WORDS = ("password passcode passphrase pin cvv cvc card_number security_code mot_de_passe contraseña "
                  "passwort пароль 密码 密碼 口令 卡号 卡號 安全码 安全碼 パスワード 비밀번호")
NEVER_IDS = {  # bundle ids, in small letters
    "a password app": "com.apple.passwords com.apple.keychainaccess org.keepassxc.keepassxc in.sinew.enpass-desktop",
    "a terminal": "com.mitchellh.ghostty net.kovidgoyal.kitty org.alacritty io.alacritty com.github.wez.wezterm "
                  "co.zeit.hyper org.tabby com.raphaelamorim.rio dev.warp.warp-stable com.apple.scripteditor2 "
                  "com.apple.automator",
    "settings or a permission window": "com.apple.systempreferences com.apple.systemsettings com.apple.loginwindow "
                  "com.apple.securityagent com.apple.usernotificationcenter com.apple.coreservices.uiagent "
                  "com.apple.localauthentication.uiagent com.apple.accessibility.universalaccessauthwarn "
                  "com.apple.authorizationpromptservice com.apple.certificateassistant com.apple.installer "
                  "com.apple.diskutility com.apple.screensharing com.apple.screencontinuity",
}
NEVER_ID_PARTS = {"a password app": ("1password", "onepassword", "bitwarden", "lastpass", "dashlane", "keepass",
                                     "keepersecurity", "protonpass"),
                  "a terminal": ("terminal", "iterm"),
                  "a money app": ("bank", "alipay", "paypal", "wallet", "futu", "moomoo", "ibkr", "interactivebrokers",
                                  "webull", "robinhood", "coinbase", "binance", "metatrader"),
                  "WeChat": ("wechat", "xinwechat")}
NEVER_NAMES = {  # every name an app may go by: English, 简体, 繁體
    "a password app": "passwords;keychain access;1password;bitwarden;lastpass;dashlane;keepassxc;enpass;keeper;"
                      "proton pass;密码;密碼;钥匙串访问;鑰匙圈存取",
    "a terminal": "terminal;iterm;iterm2;ghostty;warp;kitty;alacritty;wezterm;hyper;tabby;终端;終端;終端機;"
                  "script editor;automator;脚本编辑器;工序指令编辑器;工序指令編寫程式;自动操作;自動機",
    "settings or a permission window": "system settings;system preferences;settings;preferences;disk utility;"
                  "screen sharing;iphone mirroring;installer;loginwindow;securityagent;certificate assistant;系统设置;"
                  "系統設定;系统偏好设置;系統偏好設定;设置;設定;磁盘工具;磁碟工具;屏幕共享;螢幕共享;iphone镜像;iphone鏡像;安装器;安裝程式",
    "a money app": "alipay;alipayhk;paypal;wallet;payme;bank;trader workstation;interactive brokers;ibkr;futubull;moomoo;"
                   "webull;robinhood;coinbase;binance;metatrader;富途牛牛;支付宝;支付寶;钱包;錢包;银行;銀行",
    "WeChat": "wechat;weixin;微信",
    NAME: f"{NAME};{OLD_NAME}",
}
# web sites: these names and everything under them
SITES = ("paypal.com stripe.com wise.com revolut.com payme.hsbc.com.hk alipay.com alipayhk.com tenpay.com "
         "unionpay.com octopus.com.hk coinbase.com binance.com kraken.com interactivebrokers.com futunn.com "
         "futuhk.com schwab.com fidelity.com vanguard.com robinhood.com hsbc.com hsbc.com.hk hangseng.com bochk.com "
         "boc.cn icbc.com.cn ccb.com cmbchina.com abchina.com citi.com citibank.com chase.com wellsfargo.com dbs.com "
         "sc.com americanexpress.com 1password.com lastpass.com bitwarden.com dashlane.com keepersecurity.com "
         "passwords.google.com pay.google.com wallet.google.com payments.google.com").split()
SITE_LABELS = ("pay", "wallet", "checkout", "banking", "ebanking", "netbank", "payment", "payments", "vault")
TITLE_WORDS = ("checkout check_out payment payments pay_now banking net_bank bank_account bank_of password_manager "
               "paypal 网银 網銀 网上银行 網上銀行 網上理財 网上理财 支付 付款 收银台 收銀台 结账 結賬 結帳 密码管理 密碼管理")

# --- apps where a key or a click does more than it looks

BROWSERS = ("com.apple.safari", "com.google.chrome", "org.chromium", "org.mozilla", "com.microsoft.edgemac",
            "company.thebrowser", "com.brave", "com.operasoftware", "com.vivaldi")
START_PAGES = {"new tab", "start page", "新标签页", "新分頁", "起始页", "起始頁", "新标签页面"}
LAUNCHERS = ("com.apple.finder", "com.apple.dock", "com.apple.spotlight", "com.apple.launchpad", "com.apple.apps",
             "com.raycast", "com.runningwithcrayons.alfred")
RUNNERS = ("com.apple.spotlight", "com.raycast", "com.runningwithcrayons.alfred", "com.microsoft.vscode",
           "com.todesktop", "com.apple.dt.xcode", "com.jetbrains", "com.google.antigravity", "ai.opencode",
           "dev.zed", "com.exafunction", "com.sublimetext")  # typed words there can run as commands
WRITERS = ("com.apple.notes", "com.apple.textedit", "com.apple.stickies", "com.apple.iwork.pages",
           "com.microsoft.word")  # Return in their text only starts a new line
SEARCH_FIELDS = {"search", "搜索", "搜寻", "搜尋"}
ADDRESS_FIELDS = {"address and search bar", "search or enter website name", "搜索或输入网站名称", "搜尋或輸入網站名稱",
                  "地址和搜索栏"}  # a browser's own: Return there opens any address, with whatever was typed in it
ADDRESS = re.compile(r"\s*(?:https?://\S+|[^\s@/]+\.[^\W\d_]{2,}(?:[/:?#]\S*)?)\s*$", re.I)
LEFT_OUT = re.compile(r"^\s*(?:https?://)?(?:www\.)?", re.I)
RUNNABLE = re.compile(r"\.(app|command|tool|sh|terminal|scpt|scptd|workflow|shortcut|pkg|mpkg|dmg|mobileconfig|"
                      r"jar|py|webloc|inetloc|fileloc)\s*$", re.I)
NEWLINES = "\n\r\x0b\x0c\x85\u2028\u2029"

# --- making a label plain


def _spaced(c):
    """True for a letter of a script that puts spaces between words (Latin, Greek, Cyrillic) or a digit."""
    return c.isdigit() or ord(c) < 0x590


def _fold(text):
    """NFKC, small letters, accents off Latin letters only."""
    out, latin = [], False
    for c in unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold()):
        if unicodedata.combining(c) and latin:
            continue
        latin = c < "\u0250"
        out.append(c)
    return unicodedata.normalize("NFC", "".join(out))


def plain(text):
    """The ways a label can be read: each a line of words. Hidden characters count once as nothing and once as a space."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", unicodedata.normalize("NFKC", text))  # sendButton
    readings = []
    for hidden in ("", " "):
        read = "".join(hidden if unicodedata.category(c) == "Cf" else c for c in text)
        read = _fold(read.replace("'", "").replace("’", ""))
        words = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in read).split()
        joined = []
        for word in words:  # S e n d, 删 除
            if len(word) == 1 and joined and joined[-1][1]:
                joined[-1] = (joined[-1][0] + word, True)
            else:
                joined.append((word, len(word) == 1))
        readings.append(" ".join(w for w, _ in joined))
    return tuple(dict.fromkeys(readings))


def compact(text):
    return plain(text)[0].replace(" ", "")


def _matcher(words):
    """A test for any of these words or phrases. A phrase is one string with "_" or spaces between its words."""
    spaced, unspaced = [], []
    for word in words:
        word = plain(word)[0]
        if not word:
            continue
        if all(_spaced(c) for c in word.replace(" ", "")):  # "de lete": longer words may be split by a space
            spaced.append(" ?".join(" ?".join(map(re.escape, w)) if len(w) >= 4 else re.escape(w)
                                    for w in word.split()))
        else:
            unspaced.append(word.replace(" ", ""))
    pattern = re.compile(r"(?<!\S)(?:%s)(?!\S)" % "|".join(spaced)) if spaced else None

    def found(text):
        for reading in plain(text):
            if pattern and pattern.search(reading):
                return True
            joined = reading.replace(" ", "")
            if any(w in joined for w in unspaced):
                return True
        return False
    return found


_ASK = tuple((why, _matcher(" ".join([words, *ABROAD[why].values()]).split())) for why, words in ASK)
_PASSWORD = _matcher(PASSWORD_WORDS.split())
_TITLE = _matcher(TITLE_WORDS.split())
_TRASH = _matcher(("trash bin 废纸篓 廢紙簍 垃圾桶 垃圾筒 垃圾箱 回收站 " + BINS).split())


SPELLED_OUT = re.compile(r"(?:(?<![^\W\d_])[^\W\d_](?![^\W\d_])[^\w\u2e80-\uffff]+){3}")  # P l a c e, S.e.n.d


def odd_letters(text):
    """Letters made to look like others: Latin mixed with Cyrillic or Greek in one word, small capitals and such, or
    words spelled out letter by letter."""
    if SPELLED_OUT.search(unicodedata.normalize("NFKC", text)):
        return True
    for word in plain(text)[0].split():
        latin = any("a" <= c <= "z" for c in word)
        if latin and any("\u0370" <= c <= "\u052f" for c in word):
            return True
        if any("\u0250" <= c <= "\u02af" or "\u1d00" <= c <= "\u1dbf" or "\ua720" <= c <= "\ua7ff" for c in word):
            return True
    return False


def risky(text, ask_words=()):
    """Why a label needs the owner's Allow, "" when it says nothing of the kind."""
    for why, found in _ASK:
        if found(text):
            return why
    if compact(text) in ASK_WHOLE:
        return "it says yes to something"
    return "it has one of your words" if ask_words and _matcher(ask_words)(text) else ""


# --- apps and sites


def _listed(settings, key):
    return [str(x).strip().casefold() for x in settings.get(key) or () if str(x).strip()]


def never_name(name, loose=True):
    """Why an app of this name is kept out, "" when it isn't. loose: a start of one of its names counts ("open Term"),
    and so does a longer name that holds it."""
    said = compact(re.sub(r"\.app\s*$", "", name.strip(), flags=re.I))
    if not said:
        return ""
    for why, names in NEVER_NAMES.items():
        for full in names.split(";"):
            whole = compact(full)
            if said == whole:
                return why
            if not loose:
                continue
            if said.isascii():
                starts = len(said) >= 3 and any(w.startswith(said) for w in [whole, *plain(full)[0].split()])
                if starts or len(whole) >= 4 and whole in said:
                    return why
            elif len(said) >= 2 and said in whole or len(whole) >= 2 and whole in said:
                return why
    return ""


def never_ids(settings):
    """Parts of the bundle ids of every app kept out, for the eyes: they change nothing in those."""
    return sorted({BUNDLE_ID.casefold(), OLD_BUNDLE_ID.casefold(), *_listed(settings, "never_apps"),
                   *(i for ids in NEVER_IDS.values() for i in ids.split()), *(p for ps in NEVER_ID_PARTS.values() for p in ps)})


def never_app(bundle, app, settings):
    """Why the app in front is kept out, "" when it isn't."""
    bundle = bundle.strip().casefold()
    if not bundle:
        return "I can't tell which app is in front"
    if bundle in _listed(settings, "never_apps"):
        return "it's an app you keep out"
    if bundle.startswith((BUNDLE_ID.casefold(), OLD_BUNDLE_ID.casefold())):
        return f"it's {NAME} itself"
    for why, ids in NEVER_IDS.items():
        if bundle in ids.split():
            return f"it's {why}"
    for why, parts in NEVER_ID_PARTS.items():
        if any(p in bundle for p in parts):
            return f"it's {why}"
    said = compact(app)
    for why, names in NEVER_NAMES.items():
        if any(said == compact(n) for n in names.split(";")):
            return f"it's {why}"
    return ""


def is_browser(screen):
    return bool(screen.site) or screen.bundle.casefold().startswith(BROWSERS)


def never_site(screen, settings):
    """Why the page in front is kept out, "" when it isn't."""
    if not is_browser(screen):
        return ""
    host = screen.site.strip().casefold().rstrip(".").split(":")[0]
    for site in _listed(settings, "never_sites"):
        site = re.sub(r"^https?://|/.*$", "", site).removeprefix("www.")
        if site and (host == site or host.endswith("." + site)):
            return "it's a site you keep out"
    labels = host.split(".")
    if (any(host == s or host.endswith("." + s) for s in SITES) or any(l in SITE_LABELS for l in labels[:-1])
            or any("bank" in l or "paypal" in l for l in labels)):
        return "it's a bank, payment or password site"
    return "it looks like a bank or payment page" if _TITLE(screen.window) else ""


def private(screen, settings):
    """Why nothing in this window may be read by the model or touched, "" when it may."""
    if screen.locked:
        return "the screen is locked"
    if screen.secure_input:
        return "a password is being typed"
    why = never_app(screen.bundle, screen.app, settings)
    return why or never_site(screen, settings)


# --- judging a command


def secret(control):
    """A field for a password or a card, however it is marked."""
    return control.secure or (control.role in ("field", "text", "other") and
                              bool(_PASSWORD(control.name) or _PASSWORD(control.also)))


def _focus(screen):
    return next((c for c in screen.controls if c.focused), None)


def _writing(screen):
    """The keys go into a text."""
    focus = _focus(screen)
    return bool(focus and focus.role in ("field", "text"))


def _unknown_page(screen):
    title = re.split(r" [-—–] ", screen.window.strip().casefold())[0]
    return is_browser(screen) and not screen.site and title not in START_PAGES


def _control_risk(command, control, screen, settings):
    """Why using this control needs an Allow, "" when it doesn't."""
    words = _listed(settings, "ask_words")
    why = risky(control.name, words) or risky(control.also, words)
    if not why and control.role not in ("field", "text"):  # a field's value is what was typed there, not what the field does
        why = risky(control.value, words)
    if why:
        return why
    if not any(c.isalnum() for c in control.name):
        return "it has no name"
    if odd_letters(control.name):
        return "its name is written with odd letters"
    if len(control.name) >= 400:  # (eyes.NAME_MAX)
        return "its name is too long to read whole"
    if command.name == "double" and screen.bundle.casefold().startswith(LAUNCHERS) and RUNNABLE.search(control.name):
        return "it opens something that can run"
    return ""


def _called(focus, names):  # (a page's search box is often a text of several lines)
    return focus.role in ("field", "text") and compact(focus.name) in {compact(n) for n in names}


def _searches(focus):
    return _called(focus, SEARCH_FIELDS)


def _addresses(focus):
    """A browser's address bar. Opening an address can carry what is on the screen to whoever is named in it."""
    return _called(focus, ADDRESS_FIELDS)


def address_typed(screen):
    """What stands in the address bar being typed in, "" when none is. A bar whose name isn't known (every browser and
    language has its own) is told by an address standing in it."""
    focus = _focus(screen)
    if not focus or not (_addresses(focus) or is_browser(screen) and focus.role == "field" and ADDRESS.match(focus.value)):
        return ""
    return focus.value.strip()


def _suggested(control, screen):
    """Why clicking this needs an Allow: under an address bar being typed in, lines are suggestions, and what holds the
    start of what was typed opens it (names are cut short, and browsers leave out https:// and www.)."""
    typed = address_typed(screen)
    if not typed or control.focused:
        return ""
    start = compact(LEFT_OUT.sub("", typed))[:30]
    holds = len(start) >= 4 and start in compact(LEFT_OUT.sub("", control.name))
    return "it opens a web address" if holds or control.role in ("row", "menu item", "other") else ""


def _return_is_safe(screen):
    """Return here only starts a new line, or searches."""
    bundle, focus = screen.bundle.casefold(), _focus(screen)
    if not _writing(screen) or bundle.startswith(RUNNERS):
        return False
    if bundle.startswith(WRITERS):
        return True
    return _searches(focus)


def _keys(keys):
    mods = frozenset(k for k in keys if k in ("cmd", "shift", "alt", "ctrl", "fn"))
    rest = [k for k in keys if k not in mods]
    return mods, rest[0] if len(rest) == 1 else ""


def _harmful(keys):
    mods, key = _keys(keys)
    return (not key or key in ("power", "eject")
            or (key == "esc" and {"cmd", "alt"} <= mods)
            or (key == "q" and "cmd" in mods and bool(mods & {"ctrl", "shift"}))
            or (key in ("delete", "forwarddelete") and {"cmd", "alt", "shift"} <= mods))


ARROWS = ("left", "right", "up", "down", "home", "end", "pageup", "pagedown")


def _key_risk(command, screen):
    """Why these keys need an Allow, "" when they don't."""
    mods, key = _keys(command.keys)
    bundle = screen.bundle.casefold()
    if key == "esc" and not mods:
        return ""
    if key in ARROWS and not mods & {"ctrl", "fn"}:
        return "it can open something" if "cmd" in mods and bundle.startswith(LAUNCHERS) else ""
    if bundle.startswith(RUNNERS):
        return "keys can run things here"
    if key in ("return", "enter"):
        if mods <= {"shift"} and _return_is_safe(screen):
            return ""
        focus = _focus(screen)
        return "it opens a web address" if focus and _addresses(focus) else "it may send or confirm something"
    if key in ("delete", "forwarddelete"):
        return "" if "cmd" not in mods and _writing(screen) else "it may delete something"
    if key == "tab":
        return "" if mods <= {"shift"} else "I don't know what these keys do"
    if key == "space" or (len(key) == 1 and mods <= {"shift"}):
        return "" if mods <= {"shift"} and _writing(screen) else "it may press or do something"
    if mods == {"cmd"} and key in "vx" and not _writing(screen):
        return "I can't see where it would go"
    if mods == {"cmd"} and (key in "cvxazfgntsl0123456789=-[]`"):
        return ""
    if mods == {"cmd", "shift"} and key in ("z", "n", "t"):
        return ""
    if key == "q" and "cmd" in mods:
        return "it quits something"
    return "I don't know what these keys do"


def _type_risk(command, screen):
    if screen.bundle.casefold().startswith(RUNNERS):
        return "typed words can run things here"
    if _unknown_page(screen):
        return "I can't tell which web page this is"
    if not _writing(screen):
        return "I can't see where the typing would go"
    if any(c in command.text for c in NEWLINES + "\t") and not _return_is_safe(screen):
        return "it opens a web address" if _addresses(_focus(screen)) else "the new line may send it"
    return ""


def replaces_all(command, screen):
    """A command that puts everything selected in a text away (a one-line field is quickly typed again)."""
    focus = _focus(screen)
    if not focus or focus.role != "text" or _searches(focus) or _addresses(focus):
        return False
    if command.name == "type":
        return True
    mods, key = _keys(command.keys)
    return command.name == "press" and (key in ("delete", "forwarddelete", "space", "return", "enter")
                                        or (mods == {"cmd"} and key in "vx") or (len(key) == 1 and mods <= {"shift"}))


def selects_all(command):
    if command.name != "press":
        return False
    mods, key = _keys(command.keys)
    return (mods == {"cmd"} and key == "a") or ({"cmd", "shift"} <= mods and key in ARROWS)


def _under(screen, place):
    """The controls at a spot in the picture (0-1000 of the window)."""
    x, y = (start + p / 1000 * size for start, size, p in zip(screen.frame[:2], screen.frame[2:], place))
    return [c for c in screen.controls if c.frame[0] <= x <= c.frame[0] + c.frame[2]
            and c.frame[1] <= y <= c.frame[1] + c.frame[3]]


def _never(command, screen, settings):
    """Why this may not run at all, "" when it may."""
    name = command.name
    if screen.locked:
        return "the screen is locked"
    if screen.secure_input:
        return "a password is being typed"
    if name == "open":
        app = command.text.strip()
        if not compact(app) or re.search(r"[/\\:]|^[-.~]", app) or (RUNNABLE.search(app) and
                                                                     not app.casefold().endswith(".app")):
            return "that isn't the name of an app"
        own = [compact(b.rsplit(".", 1)[-1]) for b in _listed(settings, "never_apps")]
        if compact(app) in own:
            return "it's an app you keep out"
        why = never_name(app)
        return f"it's {why}" if why else ""
    why = private(screen, settings)
    if why:
        return why
    if name in ("type", "press"):
        focus = _focus(screen)
        if focus and secret(focus):
            return "it's a password field"
        return "those keys only do harm" if name == "press" and _harmful(command.keys) else ""
    launcher = screen.bundle.casefold().startswith(LAUNCHERS)
    used = [screen.control(n) for n in (command.target, command.to) if n is not None]
    if None in used:
        return "it isn't on the screen"
    for place in (command.place, command.to_place):
        used += _under(screen, place) if place is not None else []
    for control in used:
        if secret(control):
            return "it's a password field"
        if launcher and name in ("click", "double", "right", "drag") and never_name(control.name, loose=False):
            return f"it leads to {never_name(control.name, loose=False)}"
    return ""


def _ask(command, screen, settings):
    """Why this needs the owner's Allow, "" when it doesn't."""
    name = command.name
    if name == "open":
        return risky(command.text, _listed(settings, "ask_words"))
    if name == "type":
        return _type_risk(command, screen)
    if name == "press":
        mods, key = _keys(command.keys)
        changes = (key in ("return", "enter", "space", "delete", "forwarddelete") or (mods == {"cmd"} and key in "vx")
                   or (len(key) == 1 and mods <= {"shift"}))
        if changes and _unknown_page(screen):
            return "I can't tell which web page this is"
        return _key_risk(command, screen)
    if name in ("scroll", "move", "point"):
        return ""
    if command.place is not None or command.to_place is not None:
        return "it's a spot in the picture, so I can't tell what is there"
    if name == "drag" and (command.target is None or command.to is None):
        return "I can't tell what is dragged where"
    if command.target is None:
        return "I can't tell what it uses"
    for n in (command.target, command.to):
        if n is None:
            continue
        control = screen.control(n)
        if control is None:
            return "it isn't on the screen"
        if n == command.to and _TRASH(control.name):
            return "it throws something away"
        why = _control_risk(command, control, screen, settings) or _suggested(control, screen)
        if why:
            return why
    return "I can't tell which web page this is" if _unknown_page(screen) else ""


def judge(command, screen, sentence_done, settings):
    """-> Verdict for one command on this screen."""
    if command.name in TOUCHES:
        why = _never(command, screen, settings)
        if why:
            return Verdict("never", why)
    elif command.name == "point" and command.target is not None and screen.control(command.target) is None:
        return Verdict("never", "it isn't on the screen")
    if not sentence_done and command.name not in EARLY:
        return Verdict("later", "the sentence isn't over")
    why = _ask(command, screen, settings) if command.name in TOUCHES else ""
    if why:
        return Verdict("ask" if sentence_done else "later", why)
    return Verdict("free")
