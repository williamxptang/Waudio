"""Session grants (docs/hub.md, "Session grants"): a program that keeps nothing between its runs (Claude Code, a script)
asks the owner for a short grant to one plugin's actions instead of holding a long-lived token.

- The ask needs no token. It names the asker (as it calls itself), the plugin, and a code of three words the asker also
  shows the owner where they are looking (Claude prints it in the chat). The owner sees both in one dialog and allows
  only when the codes match, so another program can't ask in its name (RFC 8628's pattern).
- One ask is open at a time, a caller asks at most ASKS times in ASK_WINDOW_S, and after a No it isn't asked again for
  DENIED_PAUSE_S.
- On Allow the asker's poll gets a `wg_` token, once: for that plugin's actions only, for GRANT_S at most, dropped
  after IDLE_S unused, revocable in Settings → Hub → Who can use it. Only its hash is kept, in memory: every grant ends when the app
  quits.

The owner's dialog (OwnerPrompt) is also what asks the owner's yes for an outside caller's action that changes
something (server.py, plugins/host.py run_for): one dialog at a time, No when it can't be shown or isn't answered."""
import hashlib, hmac, logging, re, secrets, threading, time

from .callers import Caller
from .errors import HubError

log = logging.getLogger(__name__)

PREFIX = "wg_"
ASK_S = 120  # how long an ask (or an action's yes) waits for the owner
GRANT_S = 3600  # a grant's whole life
IDLE_S = 600  # a grant unused this long ends
ASKS, ASK_WINDOW_S = 3, 600  # asks per caller in the window
ALL_ASKS = 6  # asks from every caller together in the window (an asker's name is its own claim: renaming gains nothing)
DENIED_PAUSE_S = 300  # after a No, the same caller isn't asked again this long
NOS_FOR_ALL = 2  # this many No's (to anyone) in the window pause every ask for DENIED_PAUSE_S
ACTION_NOS = 3  # the owner's No to this many of a grant's actions ends the grant
DAILY_CALLS = 1000  # a grant's caller's calls a day (grant.<asker>; Settings → Hub → Who can use it can't change it: it has no entry)
KEEP_ANSWERED_S = 120  # an answered ask is kept this long for its poll (its token, unpolled, goes with it)
SHOWN = 300  # the most of a caller's text a dialog shows: anything longer is refused, never shown cut
ASKER = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")  # how an asker may call itself (no dots: grant.<asker> is its name)
CODE = re.compile(r"^[a-z]{2,10}-[a-z]{2,10}-[a-z]{2,10}$")
PLUGIN = re.compile(r"^[a-z0-9][a-z0-9.-]{1,40}$")
SAFE = re.compile(r"[^A-Za-z0-9 .,:;/_=&%?#@+()'-]")  # what a dialog shows of text a caller supplied


def shown(text, limit=200):
    """Text a caller supplied, as the owner's dialog may show it: safe characters only, cut short."""
    s = SAFE.sub("·", str(text))
    return s if len(s) <= limit else s[:limit - 1] + "…"


def fits(text, limit=SHOWN):
    """Can the owner see all of it? (A dialog never asks about text it doesn't show whole.)"""
    return len(str(text)) <= limit


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _takes_remember(fn):
    """How a platform's ask_owner takes the remember button: "keyword" (a parameter named remember, or **kw),
    "position" (only *args: the fourth argument), or None (it has no such button)."""
    import inspect
    try:
        ps = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return None
    if any(p.kind == p.VAR_KEYWORD or (p.name == "remember" and p.kind != p.POSITIONAL_ONLY) for p in ps):
        return "keyword"
    if any(p.kind == p.VAR_POSITIONAL or (p.name == "remember" and p.kind == p.POSITIONAL_ONLY) for p in ps):
        return "position"
    return None


class OwnerPrompt:
    """The owner's Allow / Deny, one dialog at a time. ask(title, text, timeout_s) -> True (Allow), False (the owner's
    Deny, or the dialog shown and not answered in time), None (never shown: no dialog on this platform, it failed, or
    its turn didn't come in time). Only True is a yes. fn: the platform's dialog (platforms ask_owner)."""

    def __init__(self, fn=None):
        self.fn = fn
        self.lock = threading.Lock()

    def ask(self, title, text, timeout_s=ASK_S, remember=None):
        """remember: the label of a third button (an action's "remember"): its press answers "remember" (a yes)."""
        if self.fn is None:
            return None
        if not self.lock.acquire(timeout=timeout_s):  # another dialog is open: this one's wait counts from now
            return None
        try:
            how = _takes_remember(self.fn) if remember else None
            answer = (self.fn(title, text, timeout_s, remember=remember) if how == "keyword" else
                      self.fn(title, text, timeout_s, remember) if how == "position" else
                      self.fn(title, text, timeout_s))  # a platform's dialog without the button: Allow is once
            return "remember" if remember and answer == "remember" else answer is True
        except Exception:  # a dialog that fails is never a Yes (nor the owner's No)
            return None
        finally:
            self.lock.release()


class Grants:
    def __init__(self, prompt=None, clock=time.monotonic):
        """prompt: the OwnerPrompt that asks the owner. clock: seconds (a check's own clock)."""
        self.prompt = prompt or OwnerPrompt()
        self.clock = clock
        self.lock = threading.Lock()
        self.asks = {}  # ask id -> {asker, plugin, code, state: pending|allowed|denied|taken, token?, at}
        self.grants = {}  # token hash -> {asker, plugin, at, last}
        self.recent = {}  # asker -> times of its asks
        self.denied_at = {}  # asker -> when the owner last said No
        self.nos = []  # when the owner said No to any ask
        self.action_nos = {}  # grant hash -> the owner's No's to its actions
        self.caller_nos = {}  # a long-lived caller's name -> when the owner said No to its actions
        self.describe = lambda pid: None  # pid -> the plugin's name, or None when it can't be granted (set by the host)
        self.on_allow = lambda pid, asker: None  # told after the owner's Allow (set by the host: the plugin hears it)

    # --- asking ---

    def ask(self, asker, plugin, code):
        """-> the ask's id (poll it). HubError when the ask can't be made now (and why)."""
        if not isinstance(asker, str) or not ASKER.match(asker):
            raise HubError("user", "caller: what the program calls itself, lower-case letters, digits, _ - (up to 32)")
        if not isinstance(plugin, str) or not PLUGIN.match(plugin):
            raise HubError("user", "plugin: a plugin's id")
        if not isinstance(code, str) or not CODE.match(code):
            raise HubError("user", "code: three short lower-case words joined by - (e.g. maple-tiger-seven), shown to "
                                   "the owner where they are looking")
        now = self.clock()
        with self.lock:
            self._tidy(now)
            if any(a["state"] == "pending" for a in self.asks.values()):
                raise HubError("busy", "another ask is waiting for the owner: try again when it is answered", ASK_S)
            pause = self.denied_at.get(asker, -1e18) + DENIED_PAUSE_S - now
            if pause > 0:
                raise HubError("quota", f"the owner said no to {asker} a moment ago", pause)
            if len(self.nos) >= NOS_FOR_ALL:  # No's to several askers: every ask waits (a renamed asker too)
                raise HubError("quota", "the owner said no to several asks: no ask is shown for a while",
                               self.nos[-1] + DENIED_PAUSE_S - now)
            times = [t for t in self.recent.get(asker, []) if now - t < ASK_WINDOW_S]
            if len(times) >= ASKS:
                raise HubError("quota", f"{asker} has asked {ASKS} times in {ASK_WINDOW_S // 60} minutes",
                               times[0] + ASK_WINDOW_S - now)
            every = sorted(t for ts in self.recent.values() for t in ts if now - t < ASK_WINDOW_S)
            if len(every) >= ALL_ASKS:
                raise HubError("quota", f"{ALL_ASKS} asks in {ASK_WINDOW_S // 60} minutes: try again later",
                               every[0] + ASK_WINDOW_S - now)
            self.recent[asker] = times + [now]  # counted before the plugin is looked up: a probe costs an ask
            aid = secrets.token_urlsafe(12)  # open now, so no other ask starts while the plugin is looked up
            self.asks[aid] = {"asker": asker, "plugin": plugin, "code": code, "state": "pending", "at": now}
        name = self.describe(plugin)
        if name is None:
            with self.lock:
                self.asks.pop(aid, None)
            raise HubError("missing", f"no plugin {plugin} can be granted (not found, not approved, or off)")
        text = (f"A program calling itself “{asker}” asks to use {shown(name, 80)} for "
                f"{GRANT_S // 60} minutes.\n\nCode: {code}\n\nAllow only if this is the code it showed you.")
        threading.Thread(target=self._answer, args=(aid, text), daemon=True, name="grant ask").start()
        return aid

    def _answer(self, aid, text):
        answer = self.prompt.ask("Session grant", text, ASK_S)  # True Allow, False the owner's No, None never shown
        now = self.clock()
        with self.lock:
            ask = self.asks.get(aid)
            if ask is None or ask["state"] != "pending":
                return
            ask["at"] = now
            if answer is not True or self.describe(ask["plugin"]) is None:  # (turned off while the dialog was open)
                ask["state"] = "denied"
                if answer is False:  # only the owner's own No pauses the asker (and, twice, every ask)
                    self.denied_at[ask["asker"]] = now
                    self.nos.append(now)
                return
            token = PREFIX + secrets.token_urlsafe(24)
            self.grants[_hash(token)] = {"asker": ask["asker"], "plugin": ask["plugin"], "at": now, "last": now}
            ask.update(state="allowed", token=token)
            told = (ask["plugin"], ask["asker"])
        try:  # (outside the lock: the plugin may take a moment to start)
            self.on_allow(*told)
        except Exception as e:  # the grant stands; the plugin just didn't hear of it
            log.info(f"grants: telling {told[0]} of its grant: {type(e).__name__}")

    def poll(self, aid):
        """-> {state: pending | denied | allowed (with its token, this once) | taken}; HubError for an unknown ask."""
        now = self.clock()
        with self.lock:
            self._tidy(now)
            ask = self.asks.get(aid)
            if ask is None:
                raise HubError("missing", "no such ask (or it was answered long ago)")
            if ask["state"] != "allowed":
                return {"state": ask["state"]}
            token = ask.pop("token")
            ask["state"] = "taken"
            return {"state": "allowed", "token": token, "plugin": ask["plugin"], "expires_in": GRANT_S,
                    "idle_s": IDLE_S}

    # --- using ---

    def who(self, token):
        """The grant's caller (grant.<asker>, the plugin's actions only), or None when it ended or never was."""
        if not token or not token.startswith(PREFIX):
            return None
        h = _hash(token)
        now = self.clock()
        with self.lock:
            self._tidy(now)
            found = next((g for k, g in self.grants.items() if hmac.compare_digest(k, h)), None)
            if found is None:
                return None
            found["last"] = now
            return Caller(f"grant.{found['asker']}", kind="grant", services=[f"plugin:{found['plugin']}"],
                          profiles=[], daily_calls=DAILY_CALLS, token_sha256=h)

    def may_ask(self, caller):
        """None if the owner may be asked about this long-lived caller's action now, else why not."""
        now = self.clock()
        with self.lock:
            nos = [t for t in self.caller_nos.get(caller.name, []) if now - t < ASK_WINDOW_S]
            if len(nos) >= ACTION_NOS and now - nos[-1] < DENIED_PAUSE_S:
                return f"the owner said no to {caller.name} {len(nos)} times: not asked again for a while"
            return None

    def alive(self, caller):
        """Is this grant's caller's grant still open (not ended, not revoked)?"""
        now = self.clock()
        with self.lock:
            self._tidy(now)
            return getattr(caller, "token_sha256", "") in self.grants

    def owner_said_no(self, caller):
        """The owner refused one of a caller's actions: ACTION_NOS of them end a grant; a long-lived caller isn't
        asked about its actions again for DENIED_PAUSE_S after ACTION_NOS in ASK_WINDOW_S (no dialog spam)."""
        h = getattr(caller, "token_sha256", "")
        with self.lock:
            if caller.kind != "grant":
                now = self.clock()
                self.caller_nos[caller.name] = [t for t in self.caller_nos.get(caller.name, [])
                                                if now - t < ASK_WINDOW_S] + [now]
                return
            if h not in self.grants:
                return
            self.action_nos[h] = self.action_nos.get(h, 0) + 1
            if self.action_nos[h] >= ACTION_NOS:
                del self.grants[h]

    def list(self):
        """The open grants, for the owner's page: {id, caller, plugin, left_s, idle_s} (never a token)."""
        now = self.clock()
        with self.lock:
            self._tidy(now)
            return [{"id": k[:12], "caller": f"grant.{g['asker']}", "plugin": g["plugin"],
                     "left_s": int(g["at"] + GRANT_S - now), "idle_s": int(now - g["last"])}
                    for k, g in self.grants.items()]

    def revoke(self, gid):
        """End a grant now (its id from list()). -> found?"""
        with self.lock:
            k = next((k for k in self.grants if gid and k[:12] == gid), None)
            if k is None:
                return False
            del self.grants[k]
            return True

    def revoke_plugin(self, pid):
        """End every grant to a plugin (forgotten, turned off)."""
        with self.lock:
            for k in [k for k, g in self.grants.items() if g["plugin"] == pid]:
                del self.grants[k]

    def _tidy(self, now):
        for x in self.asks.values():  # a dialog that never came back (it can't: OwnerPrompt waits ASK_S): a No
            if x["state"] == "pending" and now - x["at"] >= 2 * ASK_S + 30:
                x.update(state="denied", at=now)
        for k in [k for k, g in self.grants.items() if now - g["at"] >= GRANT_S or now - g["last"] >= IDLE_S]:
            del self.grants[k]
        for aid in [a for a, x in self.asks.items() if x["state"] != "pending" and now - x["at"] >= KEEP_ANSWERED_S]:
            del self.asks[aid]
        for who in list(self.recent):
            self.recent[who] = [t for t in self.recent[who] if now - t < ASK_WINDOW_S]
            if not self.recent[who]:
                del self.recent[who]
        for who in [w for w, t in self.denied_at.items() if now - t >= DENIED_PAUSE_S]:
            del self.denied_at[who]
        self.nos = [t for t in self.nos if now - t < DENIED_PAUSE_S]
        for h in [h for h in self.action_nos if h not in self.grants]:
            del self.action_nos[h]
        for who in list(self.caller_nos):
            self.caller_nos[who] = [t for t in self.caller_nos[who] if now - t < ASK_WINDOW_S]
            if not self.caller_nos[who]:
                del self.caller_nos[who]
