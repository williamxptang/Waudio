// mac-driver's eyes in the app (backend/waudio/mac_driver/eyes.py is the other end): the front window's controls and its
// picture, the ring that shows what would be used, and the owner's own mouse. Here, not in Python, because the app holds
// the permissions. A request comes as one line, `WAUDIO_DRIVER {json}`; its answer goes back as `WAUDIO_SEEN {json}`.
//
//   {"id", "do": "look", "picture", "most", "ms", "wait"}  -> {"id", "screen": {…}} or {"id", "trouble": "no_access" | …}
//   {"id", "do": "check", "look", "n", "wait"}             -> {"id", "control": {"frame"} | null}
//                     ("wait": how long the backend waits; a request older than that is dropped unread)
//   {"id", "do": "near", "look", "x", "y", "wait"}        -> {"id", "near": {"size", "text": [{"said", "box"}], "shapes": [box]} | null}
//                     (what is around a spot, 0-1000 across and down, of that look's picture; boxes in its pixels)
//   {"id", "do": "show", "frame", "label", "tone", "seconds"} (no frame: clear the ring)
//   {"id", "do": "watch", "on"}                    then, on its own: {"owner": "moved" | "clicked" | "scrolled"}
//   {"id", "do": "state" | "ask_picture"}          -> {"id", "picture_allowed"}; only ask_picture may make macOS ask
//
// Chrome and Electron apps build their Accessibility tree only when asked, so a look sets `AXManualAccessibility`
// (Electron) on the front app and `AXEnhancedUserInterface` on a Chromium browser, once per app (never on one it is told to
// leave alone), and takes back at the end what it switched on.
import AppKit
import Carbon
import ScreenCaptureKit
import Vision

final class MacDriver {
    var send: ((String) -> Void)?  // one line to the backend

    private let queue = DispatchQueue(label: "mac-driver.eyes", qos: .userInitiated)  // every Accessibility read
    private let sight = DispatchQueue(label: "mac-driver.sight", qos: .userInitiated)  // Vision, one spot at a time
    private var looks: [(id: Int, pid: pid_t, window: AXUIElement, found: [Found])] = []  // the newest two (queue only)
    private var shot: (id: Int, jpeg: Data)?  // the newest look's picture, in memory only, until the session ends (queue only)
    private var sighted: Bool?  // Vision is ready to look around a spot; nil: not asked to get ready yet (queue only)
    private var asked: [pid_t: Bool] = [:]  // apps asked for their tree -> is it Chromium or Electron (queue only)
    private var watching = false  // a session runs (queue only)
    private var switched: [(app: AXUIElement, what: CFString)] = []  // what those looks switched on (queue only)
    private var ring: NSPanel?        // main thread from here down
    private var ringTimer: Timer?
    private var monitors: [Any] = []
    private var moves = OwnerMoves()
    private var lines: [TimeInterval] = []

    /// One request's JSON (never logged: it may name what is on the screen).
    func take(_ json: String) {
        guard let q = MacDriver.request(json) else { return }
        DispatchQueue.main.async { self.handle(q) }
    }

    private func handle(_ q: Request) {
        switch q.what {
        case "look":
            let front = NSWorkspace.shared.frontmostApplication
            let app = front.map { App(pid: $0.processIdentifier, name: $0.localizedName ?? "", bundle: $0.bundleIdentifier ?? "") }
            queue.async { if !q.tooOld() { self.look(q, app) } }
        case "check":
            let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier
            let ours = Set(NSApp.windows.filter { $0.ignoresMouseEvents }.map { $0.windowNumber })  // the pill, the ring
            queue.async { if !q.tooOld() { self.reply(q.id, ["control": self.check(q, front: pid, through: ours) as Any? ?? NSNull()]) } }
        case "near": queue.async { if !q.tooOld() { self.near(q) } }
        case "show": show(q.body); reply(q.id, [:])
        case "watch": watch(q.body["on"] as? Bool ?? false); reply(q.id, [:])
        case "state": reply(q.id, ["picture_allowed": CGPreflightScreenCaptureAccess()])
        case "ask_picture":  // only the owner's click in Settings sends this
            _ = CGRequestScreenCaptureAccess()
            reply(q.id, ["picture_allowed": CGPreflightScreenCaptureAccess()])
        default: reply(q.id, ["trouble": "unknown"])
        }
    }

    private func reply(_ id: Int, _ body: [String: Any]) {
        send?("WAUDIO_SEEN " + MacDriver.line(body.merging(["id": id]) { _, new in new }))
    }

    struct Request {
        let id: Int
        let what: String
        let body: [String: Any]
        var at = ProcessInfo.processInfo.systemUptime  // when it came

        /// The backend has given up on it: reading for it would only hold up what follows.
        func tooOld(now: TimeInterval = ProcessInfo.processInfo.systemUptime) -> Bool {
            guard let wait = body["wait"] as? Int else { return false }
            return now - at > Double(wait) / 1000
        }
    }

    /// A look's time: asked before every read that can be left out, and remembers that one was.
    final class Budget {
        private let end: Date
        private(set) var ran = false  // something was left out
        init(seconds: Double) { end = Date().addingTimeInterval(seconds) }
        func left() -> Bool {
            if Date() >= end { ran = true }
            return !ran
        }
    }

    /// The app took the switch, or has no such switch: no use asking it again.
    static func settled(_ error: AXError) -> Bool { error == .success || error == .attributeUnsupported }

    /// A browser or Electron app asked just now shows next to nothing: its tree is still being built.
    static func stillBuilding(first: Bool, web: Bool, found: Int) -> Bool { first && web && found <= 5 }
    struct App { let pid: pid_t; let name: String; let bundle: String }

    static func request(_ json: String) -> Request? {
        guard let body = (try? JSONSerialization.jsonObject(with: Data(json.utf8))) as? [String: Any],
              let id = body["id"] as? Int, let what = body["do"] as? String else { return nil }
        return Request(id: id, what: what, body: body)
    }

    static func line(_ body: [String: Any]) -> String {
        guard JSONSerialization.isValidJSONObject(body),
              let data = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys]) else { return "{}" }
        return String(decoding: data, as: UTF8.self)
    }

    // MARK: - looking

    struct Found {
        var el: AXUIElement?
        var role = ""          // the contract's plain word
        var own = ""           // the name the element itself gives: what check() compares
        var name = ""
        var value = ""
        var frame = CGRect.zero
        var enabled = true, secure = false, focused = false
        var also = ""          // its description, when its title is its name
        var onTop = false      // in an open menu, sheet or popover
    }

    /// An app no look may change: `leave` holds parts of bundle ids, in small letters.
    static func leftAlone(_ bundle: String, _ leave: [String]) -> Bool {
        leave.contains { !$0.isEmpty && bundle.lowercased().contains($0) }
    }

    private func switchOn(_ app: AXUIElement, _ what: CFString) -> AXError {
        var was: CFTypeRef?
        let already = AXUIElementCopyAttributeValue(app, what, &was) == .success && was as? Bool == true
        if already { return .success }  // (VoiceOver's, say: not ours to take back)
        let got = AXUIElementSetAttributeValue(app, what, kCFBooleanTrue)
        if got == .success { switched.append((app, what)) }
        return got
    }

    private func switchBack() {
        for s in switched { AXUIElementSetAttributeValue(s.app, s.what, kCFBooleanFalse) }
        switched = []
        asked = [:]
    }

    /// The backend is gone, or Waudio ends: what a session left in place goes (main thread; waits a second at most).
    func end() {
        watch(false)
        show([:])
        let back = DispatchSemaphore(value: 0)
        queue.async { back.signal() }
        _ = back.wait(timeout: .now() + 1)
    }

    private func look(_ q: Request, _ app: App?) {
        guard AXIsProcessTrusted() else { return reply(q.id, ["trouble": "no_access"]) }  // (never prompts)
        let session = CGSessionCopyCurrentDictionary() as? [String: Any]
        let mouse = CGEvent(source: nil)?.location ?? CGPoint(x: -1, y: -1)
        var screen: [String: Any] = ["app": app?.name ?? "", "bundle": app?.bundle ?? "", "window": "", "site": "",
                                     "frame": [0, 0, 0, 0], "controls": [Any](), "more": false, "mouse": [mouse.x, mouse.y],
                                     "locked": session?["CGSSessionScreenIsLocked"] as? Bool ?? false,
                                     "secure_input": IsSecureEventInputEnabled()]
        guard let app, screen["locked"] as? Bool != true else { return reply(q.id, ["screen": screen]) }
        let budget = Budget(seconds: Double(q.body["ms"] as? Int ?? 250) / 1000)
        let appEl = AXUIElementCreateApplication(app.pid)
        AXUIElementSetMessagingTimeout(appEl, 0.1)
        let first = asked[app.pid] == nil
        var web = asked[app.pid] ?? MacDriver.isChromium(app.bundle)
        if first, watching, !MacDriver.leftAlone(app.bundle, q.body["leave"] as? [String] ?? []) {
            let electron = switchOn(appEl, "AXManualAccessibility" as CFString)
            var settled = MacDriver.settled(electron)
            if web {
                settled = MacDriver.settled(switchOn(appEl, "AXEnhancedUserInterface" as CFString)) && settled
            }
            web = web || electron == .success
            if settled { asked[app.pid] = web }
        }
        var ref: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(appEl, kAXFocusedWindowAttribute as CFString, &ref)
        if err == .apiDisabled { return reply(q.id, ["trouble": "app_refused"]) }  // (macOS 27.3 allows app by app)
        // no window (an app with none open): still say which app is in front, so it can be told what to do
        guard let w = MacDriver.element(ref) else { return reply(q.id, ["screen": screen]) }
        let head = read(w, [kAXTitleAttribute, kAXPositionAttribute, kAXSizeAttribute, kAXDocumentAttribute])
        let window = MacDriver.rect(head[kAXPositionAttribute], head[kAXSizeAttribute])
        screen["window"] = MacDriver.oneLine(head[kAXTitleAttribute] as? String ?? "")
        screen["frame"] = MacDriver.numbers(window)

        let (found, more, site) = walk(appEl, w, window, most: q.body["most"] as? Int ?? 120, budget: budget)
        looks = Array((looks + [(q.id, app.pid, w, found)]).suffix(2))
        screen["more"] = more || MacDriver.stillBuilding(first: first, web: web, found: found.count)
        // (a page still building: Safari's window names its address by itself)
        screen["site"] = site.isEmpty ? MacDriver.host(URL(string: head[kAXDocumentAttribute] as? String ?? "")) : site
        screen["controls"] = found.enumerated().map { i, c -> [String: Any] in
            ["n": i + 1, "role": c.role, "name": c.name, "value": c.value, "also": c.also, "frame": MacDriver.numbers(c.frame),
             "enabled": c.enabled, "secure": c.secure, "focused": c.focused]
        }
        let done = screen
        guard q.body["picture"] as? Bool == true else { return reply(q.id, ["screen": done]) }
        guard CGPreflightScreenCaptureAccess() else {  // without it, asking for a picture would prompt
            return reply(q.id, ["screen": done, "picture_allowed": false])
        }
        picture(app.pid, window) { jpeg in
            var with = done
            if let jpeg { with["picture"] = jpeg.base64EncodedString() }
            self.queue.async { self.shot = self.watching ? jpeg.map { (q.id, $0) } : nil }  // before a question about it can come
            self.reply(q.id, ["screen": with, "picture_allowed": true])
        }
    }

    /// Breadth-first from what is on top (an open menu, sheet or popover), then the window, until the count or the time
    /// is used up.
    private func walk(_ appEl: AXUIElement, _ window: AXUIElement, _ bounds: CGRect, most: Int, budget: Budget)
        -> (found: [Found], more: Bool, site: String) {
        let everywhere = CGRect.infinite
        var queue: [(el: AXUIElement, clip: CGRect, onTop: Bool)] =
            openMenus(appEl, budget).map { ($0, everywhere, true) }
        for child in children(window) where budget.left() {
            let role = read(child, [kAXRoleAttribute])[kAXRoleAttribute] as? String
            if role == "AXSheet" || role == "AXPopover" { queue.append((child, bounds, true)) }
        }
        queue.append((window, bounds, false))
        var seen = Set<AXUIElement>(), found: [Found] = [], texts: [(frame: CGRect, text: String)] = []
        var site = "", full = false, i = 0
        while i < queue.count && budget.left() {
            let (el, clip, onTop) = queue[i]
            i += 1
            guard seen.insert(el).inserted else { continue }
            let a = read(el, [kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
                              kAXPositionAttribute, kAXSizeAttribute, kAXEnabledAttribute, kAXFocusedAttribute,
                              kAXSelectedAttribute, kAXPlaceholderValueAttribute, kAXChildrenAttribute, "AXVisibleRows"])
            let role = a[kAXRoleAttribute] as? String ?? ""
            let frame = MacDriver.rect(a[kAXPositionAttribute], a[kAXSizeAttribute])
            if !frame.isEmpty && !frame.intersects(clip) { continue }  // scrolled out of sight, and all inside it
            if role == "AXStaticText" {
                let text = MacDriver.oneLine((budget.left() ? value(el) as? String : nil) ?? a[kAXTitleAttribute] as? String ?? "")
                if !text.isEmpty && text.count <= 40 && MacDriver.visible(frame, in: clip) { texts.append((frame, text)) }
                continue
            }
            if role == "AXWebArea" && site.isEmpty && budget.left() { site = MacDriver.host(url(el)) }
            let secure = MacDriver.isSecure(role, a[kAXSubroleAttribute] as? String)
            let pressable = role == "AXImage" && actions(el, budget).contains(kAXPressAction)
            if MacDriver.visible(frame, in: clip), let word = MacDriver.word(
                    role, a[kAXSubroleAttribute] as? String, selectable: a[kAXSelectedAttribute] != nil, pressable: pressable) {
                if found.count >= most { full = true; break }
                var c = Found(el: el, role: word, frame: frame, enabled: a[kAXEnabledAttribute] as? Bool ?? true,
                              secure: secure, focused: a[kAXFocusedAttribute] as? Bool ?? false, onTop: onTop)
                (c.own, c.value) = nameAndValue(el, word, a, secure: secure, budget)
                c.also = MacDriver.also(a[kAXDescriptionAttribute], c.own)
                if budget.ran { break }  // half read: better not listed than listed under no name
                c.name = c.own.isEmpty ? MacDriver.oneLine(a[kAXPlaceholderValueAttribute] as? String ?? "") : c.own
                found.append(c)
            }
            var inner = clip
            if ["AXScrollArea", "AXTable", "AXOutline", "AXList", "AXWebArea"].contains(role) && !frame.isEmpty {
                inner = clip.intersection(frame)
            }
            let kids = (a["AXVisibleRows"] ?? a[kAXChildrenAttribute]) as? [AXUIElement] ?? []
            queue += kids.prefix(500).map { ($0, inner, onTop || role == "AXMenu") }
        }
        for k in found.indices where found[k].name.isEmpty {
            found[k].name = MacDriver.neighbour(found[k].frame, found[k].role, texts)
        }
        let order = MacDriver.readingOrder(found.map { $0.frame }, onTop: found.map { $0.onTop })
        return (order.map { found[$0] }, full || budget.ran, site)
    }

    /// Menus that are open now: a context menu under the app, or the menu of the selected menu-bar item.
    private func openMenus(_ appEl: AXUIElement, _ budget: Budget) -> [AXUIElement] {
        var menus = children(appEl).filter {
            budget.left() && read($0, [kAXRoleAttribute])[kAXRoleAttribute] as? String == "AXMenu"
        }
        var bar: CFTypeRef?
        if AXUIElementCopyAttributeValue(appEl, kAXMenuBarAttribute as CFString, &bar) == .success, let b = MacDriver.element(bar) {
            for item in children(b)
                where budget.left() && read(item, [kAXSelectedAttribute])[kAXSelectedAttribute] as? Bool == true {
                menus += children(item)
            }
        }
        return menus
    }

    /// (the name the element itself gives, its value). A password field's value is never read.
    private func nameAndValue(_ el: AXUIElement, _ word: String, _ a: [String: Any], secure: Bool,
                              _ budget: Budget) -> (String, String) {
        let title = a[kAXTitleAttribute] as? String ?? "", description = a[kAXDescriptionAttribute] as? String ?? ""
        let raw: Any? = secure || ["button", "menu item", "image"].contains(word) || !budget.left() ? nil : value(el)
        var name = MacDriver.name(title, description, word == "link" || word == "row" ? raw as? String ?? "" : "")
        if name.isEmpty && ["button", "link", "row", "menu item", "tab", "other"].contains(word) { name = childText(el, budget) }
        return (name, word == "link" || word == "row" ? "" : MacDriver.shown(word, raw))
    }

    private func childText(_ el: AXUIElement, _ budget: Budget) -> String {
        guard budget.left() else { return "" }
        var queue = children(el).map { ($0, 1) }, words: [String] = [], i = 0
        while i < queue.count && i < 20 && words.joined(separator: " ").count < 80 && budget.left() {
            let (child, depth) = queue[i]
            i += 1
            let a = read(child, [kAXRoleAttribute, kAXTitleAttribute, kAXDescriptionAttribute])
            let role = a[kAXRoleAttribute] as? String ?? ""
            let text = MacDriver.name(a[kAXTitleAttribute] as? String ?? "", a[kAXDescriptionAttribute] as? String ?? "",
                                      role == "AXStaticText" ? value(child) as? String ?? "" : "")
            if !text.isEmpty { words.append(text) } else if depth < 3 { queue += children(child).map { ($0, depth + 1) } }
        }
        return String(MacDriver.oneLine(words.joined(separator: " ")).prefix(80))  // (a row: what is in it)
    }

    /// The element of an earlier look, if it is still what it was, where it was, in the window still in front.
    private func check(_ q: Request, front: pid_t?, through: Set<Int>) -> [String: Any]? {
        guard let id = q.body["look"] as? Int, let n = q.body["n"] as? Int, let look = looks.first(where: { $0.id == id }),
              n >= 1, n <= look.found.count, let el = look.found[n - 1].el, front == look.pid else { return nil }
        let old = look.found[n - 1]
        let appEl = AXUIElementCreateApplication(look.pid)
        AXUIElementSetMessagingTimeout(appEl, 0.1)
        let budget = Budget(seconds: Double(q.body["wait"] as? Int ?? 500) / 1000)
        var ref: CFTypeRef?
        guard AXUIElementCopyAttributeValue(appEl, kAXFocusedWindowAttribute as CFString, &ref) == .success,
              let w = MacDriver.element(ref), CFEqual(w, look.window) else { return nil }
        let a = read(el, [kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
                          kAXPositionAttribute, kAXSizeAttribute, kAXEnabledAttribute, kAXSelectedAttribute])
        let role = a[kAXRoleAttribute] as? String ?? ""
        let frame = MacDriver.rect(a[kAXPositionAttribute], a[kAXSizeAttribute])
        let secure = MacDriver.isSecure(role, a[kAXSubroleAttribute] as? String)
        guard MacDriver.word(role, a[kAXSubroleAttribute] as? String, selectable: a[kAXSelectedAttribute] != nil,
                             pressable: true) == old.role,
              secure == old.secure, a[kAXEnabledAttribute] as? Bool ?? true,
              nameAndValue(el, old.role, a, secure: secure, budget).0 == old.own,
              MacDriver.also(a[kAXDescriptionAttribute], old.own) == old.also,
              MacDriver.stillThere(old.frame, frame),
              !covered(CGPoint(x: frame.midX, y: frame.midY), look.pid, through) else { return nil }
        return ["frame": MacDriver.numbers(frame)]
    }

    /// Another app's window lies over the point, so a click would land in that one. Both the list of windows and
    /// Accessibility must say so: a window that lets clicks through is in the list too.
    private func covered(_ at: CGPoint, _ pid: pid_t, _ through: Set<Int>) -> Bool {
        let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
        guard let top = MacDriver.topWindow(at, list, through), top != pid else { return false }
        let everything = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(everything, 0.1)
        var hit: AXUIElement?
        var owner: pid_t = 0
        guard AXUIElementCopyElementAtPosition(everything, Float(at.x), Float(at.y), &hit) == .success, let hit,
              AXUIElementGetPid(hit, &owner) == .success else { return true }
        return owner != pid
    }

    // MARK: around a spot

    /// What lies around a spot of the newest look's picture: the control Accessibility knows there, and the words and
    /// shapes Vision sees. Only what is there; which of it was meant is the backend's to decide.
    private func near(_ q: Request) {
        let none = { self.reply(q.id, ["near": NSNull()]) }
        guard sighted == true, let id = q.body["look"] as? Int, let shot, shot.id == id, let look = looks.first(where: { $0.id == id }),
              let x = q.body["x"] as? Double, let y = q.body["y"] as? Double,
              let source = CGImageSourceCreateWithData(shot.jpeg as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { return none() }
        let size = CGSize(width: image.width, height: image.height)
        let head = read(look.window, [kAXPositionAttribute, kAXSizeAttribute])
        let window = MacDriver.rect(head[kAXPositionAttribute], head[kAXSizeAttribute])
        guard !window.isEmpty else { return none() }
        let known = known(at: CGPoint(x: window.minX + x / 1000 * window.width, y: window.minY + y / 1000 * window.height), look.pid)
        let secret = look.found.filter { $0.secure }.map { MacDriver.inPicture($0.frame, window, size) }
        sight.async {  // not on our queue: the next look doesn't wait for it
            guard !q.tooOld(), let got = MacDriver.around(CGPoint(x: x / 1000 * size.width, y: y / 1000 * size.height), image, hiding: secret)
            else { return none() }
            let text = got.text + (known.map { [($0.name, MacDriver.inPicture($0.frame, window, size))] } ?? [])
            self.reply(q.id, ["near": ["size": [Double(size.width), Double(size.height)], "shapes": got.shapes.map(MacDriver.numbers),
                                       "text": text.map { ["said": $0.said, "box": MacDriver.numbers($0.box)] as [String: Any] }] as [String: Any]])
        }
    }

    /// The named control at a point of the screen, or the one it is part of. A password field is never told.
    private func known(at: CGPoint, _ pid: pid_t) -> (name: String, frame: CGRect)? {
        let appEl = AXUIElementCreateApplication(pid), budget = Budget(seconds: 0.1)
        AXUIElementSetMessagingTimeout(appEl, 0.1)
        var hit: AXUIElement?
        guard AXUIElementCopyElementAtPosition(appEl, Float(at.x), Float(at.y), &hit) == .success else { return nil }
        for _ in 0..<4 {
            guard let el = hit, budget.left() else { return nil }
            let a = read(el, [kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute, kAXPositionAttribute,
                              kAXSizeAttribute, kAXSelectedAttribute, kAXParentAttribute])
            let role = a[kAXRoleAttribute] as? String ?? "", sub = a[kAXSubroleAttribute] as? String
            if MacDriver.isSecure(role, sub) { return nil }
            if let word = MacDriver.word(role, sub, selectable: a[kAXSelectedAttribute] != nil, pressable: true) {
                let frame = MacDriver.rect(a[kAXPositionAttribute], a[kAXSizeAttribute])
                let name = nameAndValue(el, word, a, secure: false, budget).0
                return name.isEmpty || !frame.contains(at) ? nil : (name, frame)
            }
            hit = MacDriver.element(a[kAXParentAttribute] as CFTypeRef?)
        }
        return nil
    }

    /// A frame on the screen as a box in the window's picture.
    static func inPicture(_ f: CGRect, _ window: CGRect, _ size: CGSize) -> CGRect {
        guard window.width > 0, window.height > 0 else { return .zero }
        let kx = size.width / window.width, ky = size.height / window.height
        return CGRect(x: (f.minX - window.minX) * kx, y: (f.minY - window.minY) * ky, width: f.width * kx, height: f.height * ky)
    }

    /// Vision on the 160 by 100 pixels around a spot: the words it reads and the outlines it sees, as boxes in the picture.
    /// Nothing in or over the boxes to be hidden (password fields); no outline that the edge of those pixels cuts off.
    static func around(_ spot: CGPoint, _ image: CGImage, hiding: [CGRect] = [], reading: Bool = true) -> (text: [(said: String, box: CGRect)], shapes: [CGRect])? {
        let area = CGRect(x: spot.x - 80, y: spot.y - 50, width: 160, height: 100).integral
            .intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard !area.isEmpty, let part = image.cropping(to: area) else { return nil }
        let words = VNRecognizeTextRequest()
        words.recognitionLevel = .accurate
        words.usesLanguageCorrection = false
        let outlines = VNDetectContoursRequest()
        outlines.contrastAdjustment = 1
        outlines.detectsDarkOnLight = true
        outlines.maximumImageDimension = 512
        guard (try? VNImageRequestHandler(cgImage: part).perform(reading ? [words, outlines] : [outlines])) != nil else { return nil }
        func box(_ r: CGRect) -> CGRect {  // (Vision counts from the bottom left, in parts of one)
            CGRect(x: area.minX + r.minX * area.width, y: area.minY + (1 - r.maxY) * area.height,
                   width: r.width * area.width, height: r.height * area.height)
        }
        let whole = CGRect(x: 0, y: 0, width: image.width, height: image.height)
        let cut = { (b: CGRect) in  // at an edge that isn't the picture's own
            (b.minX < area.minX + 1 && area.minX > whole.minX) || (b.maxX > area.maxX - 1 && area.maxX < whole.maxX)
                || (b.minY < area.minY + 1 && area.minY > whole.minY) || (b.maxY > area.maxY - 1 && area.maxY < whole.maxY)
        }
        let hidden = { (b: CGRect) in hiding.contains { $0.intersects(b) } }
        return ((words.results ?? []).compactMap { w in w.topCandidates(1).first.map { (oneLine($0.string), box(w.boundingBox)) } }
                    .filter { !hidden($0.1) },
                (outlines.results?.first?.topLevelContours ?? []).prefix(200).map { box($0.normalizedPath.boundingBox) }
                    .filter { !hidden($0) && !cut($0) })
    }

    /// Vision's first reading in a new build took 36 s: it is done when a session starts, for nobody.
    private static func readyVision() {
        let blank = CGContext(data: nil, width: 160, height: 100, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceGray(),
                              bitmapInfo: CGImageAlphaInfo.none.rawValue)?.makeImage()
        if let blank { _ = around(CGPoint(x: 80, y: 50), blank) }
    }

    // MARK: Accessibility reads

    private func read(_ el: AXUIElement, _ names: [String]) -> [String: Any] {
        AXUIElementSetMessagingTimeout(el, 0.1)
        var out: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(el, names as CFArray, AXCopyMultipleAttributeOptions(), &out) == .success,
              let values = out as? [AnyObject], values.count == names.count else { return [:] }
        var got: [String: Any] = [:]
        for (name, v) in zip(names, values) {
            if v is NSNull { continue }
            if CFGetTypeID(v) == AXValueGetTypeID() && AXValueGetType(v as! AXValue) == .axError { continue }
            got[name] = v
        }
        return got
    }

    private func value(_ el: AXUIElement) -> Any? { read(el, [kAXValueAttribute])[kAXValueAttribute] }

    private func url(_ el: AXUIElement) -> URL? { read(el, ["AXURL"])["AXURL"] as? URL }

    private func children(_ el: AXUIElement) -> [AXUIElement] {
        read(el, [kAXChildrenAttribute])[kAXChildrenAttribute] as? [AXUIElement] ?? []
    }

    private func actions(_ el: AXUIElement, _ budget: Budget) -> [String] {
        guard budget.left() else { return [] }
        var out: CFArray?
        return AXUIElementCopyActionNames(el, &out) == .success ? out as? [String] ?? [] : []
    }

    private static func element(_ ref: CFTypeRef?) -> AXUIElement? {
        guard let ref, CFGetTypeID(ref) == AXUIElementGetTypeID() else { return nil }
        return (ref as! AXUIElement)
    }

    private static func rect(_ position: Any?, _ size: Any?) -> CGRect {
        var p = CGPoint.zero, s = CGSize.zero
        guard let position, let size, AXValueGetValue(position as! AXValue, .cgPoint, &p),
              AXValueGetValue(size as! AXValue, .cgSize, &s) else { return .zero }
        return CGRect(origin: p, size: s)
    }

    // MARK: rules of reading (no window needed)

    static func numbers(_ r: CGRect) -> [Double] { [r.minX, r.minY, r.width, r.height].map { $0.isFinite ? Double($0) : 0 } }

    static func isSecure(_ role: String, _ subrole: String?) -> Bool {
        role == "AXSecureTextField" || subrole == "AXSecureTextField"
    }

    /// An Accessibility role -> the word the model is told; nil = not something to use.
    static func word(_ role: String, _ subrole: String?, selectable: Bool, pressable: Bool) -> String? {
        if isSecure(role, subrole) { return "field" }
        switch role {
        case "AXButton", "AXDisclosureTriangle": return subrole == "AXTabButton" ? "tab" : "button"
        case "AXTextArea": return "text"
        case "AXTextField", "AXComboBox", "AXSearchField": return "field"
        case "AXLink": return "link"
        case "AXCheckBox", "AXSwitch": return "checkbox"
        case "AXRadioButton": return subrole == "AXTabButton" ? "tab" : "radio"
        case "AXMenuItem", "AXMenuBarItem": return "menu item"
        case "AXPopUpButton", "AXMenuButton": return "menu"
        case "AXSlider": return "slider"
        case "AXIncrementor", "AXColorWell", "AXDateField", "AXTimeField": return "other"
        case "AXRow", "AXCell": return selectable ? "row" : nil
        case "AXImage": return pressable ? "image" : nil
        default: return nil
        }
    }

    static func oneLine(_ s: String) -> String {
        String(s.split(whereSeparator: { $0.isWhitespace || $0.isNewline }).joined(separator: " ").prefix(400))
    }

    /// The first of title, description and value that says something.
    static func name(_ title: String, _ description: String, _ value: String) -> String {
        [title, description, value].lazy.map(oneLine).first { !$0.isEmpty } ?? ""
    }

    static func also(_ description: Any?, _ name: String) -> String {
        let more = oneLine(description as? String ?? "")
        return more == name ? "" : more
    }

    static func shown(_ word: String, _ value: Any?) -> String {
        if ["checkbox", "radio", "tab"].contains(word) {
            guard let n = value as? NSNumber else { return "" }
            return n.intValue == 1 ? "on" : "off"
        }
        if let s = value as? String { return oneLine(s) }
        if let n = value as? NSNumber { return String(format: "%g", n.doubleValue) }
        return ""
    }

    static func visible(_ frame: CGRect, in clip: CGRect) -> Bool {
        frame.width > 1 && frame.height > 1 && clip.contains(CGPoint(x: frame.midX, y: frame.midY))
    }

    /// What is on top first; then top to bottom, and left to right within a row (middles within 8 points).
    static func readingOrder(_ frames: [CGRect], onTop: [Bool]) -> [Int] {
        var out: [Int] = []
        for layer in [true, false] {
            var row: [Int] = []
            let ids = frames.indices.filter { onTop[$0] == layer }.sorted { frames[$0].midY < frames[$1].midY }
            for i in ids {
                if let first = row.first, frames[i].midY - frames[first].midY > 8 {
                    out += row.sorted { frames[$0].minX < frames[$1].minX }
                    row = []
                }
                row.append(i)
            }
            out += row.sorted { frames[$0].minX < frames[$1].minX }
        }
        return out
    }

    /// The short text that names an unnamed control: left of it, above it, or right of a checkbox or radio.
    static func neighbour(_ f: CGRect, _ word: String, _ texts: [(frame: CGRect, text: String)]) -> String {
        guard ["field", "text", "checkbox", "radio", "slider", "menu", "button"].contains(word) else { return "" }
        var best: (gap: CGFloat, text: String)?
        for t in texts {
            let beside = t.frame.minY < f.maxY && t.frame.maxY > f.minY
            var gap: CGFloat?
            if beside && ["checkbox", "radio"].contains(word) && (-4...30).contains(t.frame.minX - f.maxX) {
                gap = t.frame.minX - f.maxX
            } else if beside && word != "button" && (-4...200).contains(f.minX - t.frame.maxX) {
                gap = f.minX - t.frame.maxX
            } else if word != "button" && t.frame.minX < f.maxX && t.frame.maxX > f.minX && (-4...30).contains(f.minY - t.frame.maxY) {
                gap = f.minY - t.frame.maxY
            }
            if let gap, best == nil || gap < best!.gap { best = (gap, t.text) }
        }
        return best?.text ?? ""
    }

    /// Whose window is the front one at this point (`list`: front to back, as CGWindowListCopyWindowInfo gives it).
    static func topWindow(_ at: CGPoint, _ list: [[String: Any]], _ through: Set<Int>) -> pid_t? {
        for w in list {
            guard let box = w[kCGWindowBounds as String] as? [String: Any],
                  let frame = CGRect(dictionaryRepresentation: box as CFDictionary), frame.contains(at),
                  (w[kCGWindowAlpha as String] as? Double ?? 1) > 0.05,
                  !through.contains(w[kCGWindowNumber as String] as? Int ?? -1) else { continue }
            return (w[kCGWindowOwnerPID as String] as? Int).map { pid_t($0) }
        }
        return nil
    }

    static func stillThere(_ old: CGRect, _ new: CGRect) -> Bool {
        !new.isEmpty && abs(new.minX - old.minX) < old.width / 2 && abs(new.minY - old.minY) < old.height / 2
    }

    static func host(_ url: URL?) -> String {
        guard let url, ["http", "https"].contains(url.scheme?.lowercased() ?? "") else { return "" }
        return url.host?.lowercased() ?? ""
    }

    static func isChromium(_ bundle: String) -> Bool {
        ["com.google.Chrome", "org.chromium.Chromium", "com.microsoft.edgemac", "com.brave.Browser", "com.vivaldi.Vivaldi",
         "com.operasoftware.Opera", "company.thebrowser."].contains { bundle.hasPrefix($0) }
    }

    // MARK: - the picture

    /// The front window only, as JPEG; nil when it can't be had within 0.6 s. Called only once the permission is there.
    private func picture(_ pid: pid_t, _ window: CGRect, _ done: @escaping (Data?) -> Void) {
        let lock = NSLock()
        var answered = false
        let once = { (data: Data?) in
            lock.lock()
            let first = !answered
            answered = true
            lock.unlock()
            if first { done(data) }
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.6) { once(nil) }
        Task {
            guard let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            else { return once(nil) }
            let ours = content.windows.filter { $0.owningApplication?.processID == pid && $0.windowLayer == 0 }
            guard let i = MacDriver.bestWindow(window, ours.map { $0.frame }) else { return once(nil) }
            let filter = SCContentFilter(desktopIndependentWindow: ours[i])
            let setup = SCStreamConfiguration()
            let size = MacDriver.pictureSize(ours[i].frame.size, scale: CGFloat(filter.pointPixelScale))
            setup.width = Int(size.width)
            setup.height = Int(size.height)
            setup.showsCursor = false
            setup.ignoreShadowsSingleWindow = true
            let image = try? await SCScreenshotManager.captureImage(contentFilter: filter, configuration: setup)
            once(image.flatMap { NSBitmapImageRep(cgImage: $0).representation(using: .jpeg, properties: [.compressionFactor: 0.6]) })
        }
    }

    /// Which of the app's windows is the one that was read: the closest frame, if it is close.
    static func bestWindow(_ want: CGRect, _ frames: [CGRect]) -> Int? {
        let off = frames.map { abs($0.minX - want.minX) + abs($0.minY - want.minY) + abs($0.width - want.width) + abs($0.height - want.height) }
        guard let least = off.min(), least <= 40 else { return nil }
        return off.firstIndex(of: least)
    }

    static func pictureSize(_ points: CGSize, scale: CGFloat) -> CGSize {
        let w = points.width * scale, h = points.height * scale
        let k = min(1, 1280 / max(w, h, 1))
        return CGSize(width: max(1, (w * k).rounded()), height: max(1, (h * k).rounded()))
    }

    // MARK: - the ring

    /// Accessibility counts from the main screen's top left, AppKit from its bottom left.
    static func cocoa(_ r: CGRect, screenTop: CGFloat) -> CGRect {
        CGRect(x: r.minX, y: screenTop - r.maxY, width: r.width, height: r.height)
    }

    private func show(_ body: [String: Any]) {
        ringTimer?.invalidate()
        ring?.orderOut(nil)
        ring = nil
        guard let f = body["frame"] as? [Double], f.count == 4, f[2] > 0, f[3] > 0 else { return }
        let target = MacDriver.cocoa(CGRect(x: f[0], y: f[1], width: f[2], height: f[3]),
                                     screenTop: NSScreen.screens.first?.frame.maxY ?? 0)
        let view = RingView(label: String(MacDriver.oneLine(body["label"] as? String ?? "").prefix(80)), tone: body["tone"] as? String ?? "")
        let around = target.insetBy(dx: -6, dy: -6)
        let width = max(around.width, view.labelSize.width), extra = view.labelSize.height
        let top = NSScreen.screens.first { $0.frame.intersects(target) }?.visibleFrame.maxY ?? .infinity
        view.below = around.maxY + extra > top
        let frame = CGRect(x: around.minX, y: view.below ? around.minY - extra : around.minY,
                           width: width, height: around.height + extra)
        view.ring = CGRect(x: 0, y: view.below ? extra : 0, width: around.width, height: around.height)
        let panel = NSPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .screenSaver
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.sharingType = .none  // kept out of pictures (ours is of one window only, so never holds it anyway)
        panel.contentView = view
        if !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            panel.alphaValue = 0
            panel.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { $0.duration = 0.15; panel.animator().alphaValue = 1 }
        } else {
            panel.orderFrontRegardless()
        }
        ring = panel
        ringTimer = Timer.scheduledTimer(withTimeInterval: body["seconds"] as? Double ?? 6, repeats: false) { [weak self] _ in self?.show([:]) }
    }

    // MARK: - the owner's own hand

    static let ownEvent: Int64 = 0x57415544  // platforms/macos.py OWN_EVENT: on every event Waudio's hands post

    /// "moved" = more than 12 points within 0.3 s, so a brushed mouse doesn't count.
    struct OwnerMoves {
        var steps: [(at: TimeInterval, dx: CGFloat, dy: CGFloat)] = []
        mutating func moved(_ dx: CGFloat, _ dy: CGFloat, at: TimeInterval) -> Bool {
            steps = steps.filter { at - $0.at <= 0.3 } + [(at, dx, dy)]
            let x = steps.reduce(0) { $0 + $1.dx }, y = steps.reduce(0) { $0 + $1.dy }
            guard (x * x + y * y).squareRoot() > 12 else { return false }
            steps = []
            return true
        }
    }

    /// At most five lines in any second.
    static func allow(_ lines: inout [TimeInterval], at: TimeInterval) -> Bool {
        lines = lines.filter { at - $0 < 1 }
        guard lines.count < 5 else { return false }
        lines.append(at)
        return true
    }

    /// An event of ours -> nil; else what the owner did (nil while a movement is still small).
    static func ownerDid(_ type: NSEvent.EventType, tag: Int64, dx: CGFloat, dy: CGFloat, at: TimeInterval,
                         _ moves: inout OwnerMoves) -> String? {
        if tag == ownEvent { return nil }
        switch type {
        case .leftMouseDown, .rightMouseDown, .otherMouseDown: return "clicked"
        case .scrollWheel: return "scrolled"
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
            return moves.moved(dx, dy, at: at) ? "moved" : nil
        default: return nil
        }
    }

    private func watch(_ on: Bool) {
        monitors.forEach { NSEvent.removeMonitor($0) }
        monitors = []
        moves = OwnerMoves()
        queue.async {
            self.watching = on
            if on, self.sighted == nil {
                self.sighted = false
                self.sight.async {  // it can take a minute, and looks go on
                    MacDriver.readyVision()
                    self.queue.async { self.sighted = true }
                }
            }
            if !on { self.shot = nil }
            if !on { self.switchBack() }  // the end of a session (a look still under way switches nothing on again)
        }
        guard on else { return }
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
                                           .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel]
        let heard = { [weak self] (e: NSEvent) in
            guard let self else { return }
            let tag = e.cgEvent?.getIntegerValueField(.eventSourceUserData) ?? 0
            let moving = e.type != .scrollWheel
            guard let what = MacDriver.ownerDid(e.type, tag: tag, dx: moving ? e.deltaX : 0, dy: moving ? e.deltaY : 0,
                                                at: e.timestamp, &self.moves),
                  MacDriver.allow(&self.lines, at: e.timestamp) else { return }
            self.send?("WAUDIO_SEEN " + MacDriver.line(["owner": what]))
        }
        // other apps' events, and Waudio's own windows' (the global monitor doesn't see those)
        if let m = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: heard) { monitors.append(m) }
        if let m = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { heard($0); return $0 }) { monitors.append(m) }
    }
}

/// A rounded ring round a control with a small label. Each tone has its own line too, so colour isn't the only sign:
/// free = green, solid; ask = amber, dashed; never = red, dotted.
final class RingView: NSView {
    var ring = CGRect.zero
    var below = false  // the label under the ring (no room above)
    private let label: String
    private let tone: String
    private let font = NSFont.systemFont(ofSize: 12, weight: .semibold)

    init(label: String, tone: String) {
        self.label = label
        self.tone = tone
        super.init(frame: .zero)
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    var labelSize: CGSize {
        if label.isEmpty { return .zero }
        let text = (label as NSString).size(withAttributes: [.font: font])
        return CGSize(width: min(360, ceil(text.width) + 16), height: ceil(text.height) + 8)
    }

    static func style(_ tone: String) -> (color: NSColor, dashes: [CGFloat]) {
        switch tone {
        case "free": return (.systemGreen, [])
        case "ask": return (.systemOrange, [10, 6])
        default: return (.systemRed, [3, 4])
        }
    }

    override func draw(_ dirty: NSRect) {
        let (color, dashes) = RingView.style(tone)
        let path = NSBezierPath(roundedRect: ring.insetBy(dx: 2, dy: 2), xRadius: 8, yRadius: 8)
        path.lineWidth = 3
        if !dashes.isEmpty { path.setLineDash(dashes, count: dashes.count, phase: 0) }
        color.setStroke()
        path.stroke()
        guard !label.isEmpty else { return }
        let size = labelSize
        let box = CGRect(x: 0, y: below ? 0 : bounds.height - size.height, width: size.width, height: size.height - 2)
        NSColor(white: 0.1, alpha: 0.92).setFill()
        NSBezierPath(roundedRect: box, xRadius: 6, yRadius: 6).fill()
        let cut = NSMutableParagraphStyle()
        cut.lineBreakMode = .byTruncatingTail
        (label as NSString).draw(in: box.insetBy(dx: 8, dy: 3),
                                 withAttributes: [.font: font, .foregroundColor: NSColor.white, .paragraphStyle: cut])
    }
}
