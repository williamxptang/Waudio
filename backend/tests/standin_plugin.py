#!/usr/bin/env python3
"""A stand-in plugin for the plugin host's checks: the guideline's protocol (docs/plugins.md), its misbehaviours
chosen with flags:

  --no-hello         never answers its hello
  --hang             "action:slow" never answers, and ignores its cancel
  --polite           "action:slow" answers its cancel ("cancelled")
  --crash            exits (code 3) on any call
  --ignore-stdin     doesn't exit when its stdin closes (and ignores SIGTERM): only SIGKILL ends it
  --child PATH       starts a child in its process group that writes its pid to PATH (to see the whole group end)
  --silent-job       "job:quiet" sends no progress and never ends
  --env PATH         writes the environment it was given to PATH
  --use SERVICE      "action:use" calls the hub's SERVICE with its token -> {ok, message: the status}
  --lease DEVICE     "action:lease" asks the host for DEVICE (exclusive) -> the host's answer as its message
  --starts PATH      appends its pid to PATH when it starts (to count its starts)
  --hello-to PATH    writes the hello it was given to PATH
  --listen PATH      "action:lease" asks for the mic alone with its stream (--listen-for S: a lease of S seconds),
                     reads the stream and writes what it gets to PATH, a line each: header, chunk, end
  --seen PATH        appends every line it is sent to PATH
  --bad-page         "status" answers in a shape the host doesn't take (extra keys, a group inside a group)
  --slow-job         "job:quiet" takes 10 steps of 0.3 s; cancelled, it answers what it did ("stopped after step N")
  --linger S         after its stdin closes, waits S seconds, writes "bye" to --bye's path, and exits
  --bye PATH         (with --linger)

"action:change" answers with the params it was given (as JSON) as its message. A message from its extension part
({"part": body}) is sent back to the part as {"echo": body}.
"""
import argparse, json, os, signal, subprocess, sys, threading, time, urllib.error, urllib.request

a = argparse.ArgumentParser()
for flag in ("--no-hello", "--hang", "--polite", "--crash", "--ignore-stdin", "--silent-job"):
    a.add_argument(flag, action="store_true")
a.add_argument("--child", default="")
a.add_argument("--env", default="")
a.add_argument("--use", default="")
a.add_argument("--lease", default="")
a.add_argument("--starts", default="")
a.add_argument("--hello-to", default="")
a.add_argument("--slow-job", action="store_true")
a.add_argument("--seen", default="")
a.add_argument("--bad-page", action="store_true")
a.add_argument("--listen", default="")
a.add_argument("--listen-for", type=float, default=0.0)
a.add_argument("--linger", type=float, default=0.0)
a.add_argument("--bye", default="")
args = a.parse_args()
if args.starts:
    with open(args.starts, "a") as f:
        f.write(f"{os.getpid()}\n")
lock = threading.Lock()
token = [""]  # this run's hub token, from the hello
replies = {}
cancels = set()
if args.ignore_stdin:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if args.child:
    child = subprocess.Popen([sys.executable, "-c", "import os, time; open(%r, 'w').write(str(os.getpid())); "
                              "time.sleep(600)" % args.child])
if args.env:
    open(args.env, "w").write(json.dumps(dict(os.environ)))


def say(obj):
    with lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def ask_host(req, rid):
    ev = threading.Event()
    replies[rid] = [ev, None]
    say({"request": req["request"], "rid": rid, **{k: v for k, v in req.items() if k != "request"}})
    ev.wait(10)
    return replies.pop(rid)[1]


def listen(path):
    """Read the mic stream (docs/plugins.md: a kind byte, a 4-byte big-endian length, the body) and write what came."""
    import socket, struct
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(path)
    buf = b""
    with open(args.listen, "a") as out:
        while True:
            data = s.recv(65536)
            if not data:
                out.write("end\n")
                return
            buf += data
            while len(buf) >= 5:
                kind, size = struct.unpack(">cI", buf[:5])
                if len(buf) < 5 + size:
                    break
                buf = buf[5 + size:]
                out.write(("header" if kind == b"H" else "chunk") + "\n")
                out.flush()


def handle(msg):
    cid, method = msg["id"], msg.get("method")
    if args.crash:
        os._exit(3)
    if method == "status" and args.bad_page:
        return say({"id": cid, "result": {"title": "Stand-in", "html": "<b>no</b>", "rows": [],
                                          "groups": [{"title": "g", "rows": [], "groups": [{"title": "inner"}]}]}})
    if method == "status":
        return say({"id": cid, "result": {"title": "Stand-in", "rows": [{"label": "state", "value": "fine", "tone": "ok"}]}})
    if method == "check":
        return say({"id": cid, "result": {"title": "Check", "rows": []}})
    if method == "action:slow":
        while True:
            time.sleep(0.05)
            if cid in cancels and args.polite:
                return say({"id": cid, "error": {"kind": "cancelled", "message": "stopped as asked"}})
            if cid in cancels and not args.hang:
                return
    if method == "job:quiet":
        if args.silent_job:
            time.sleep(600)
        if args.slow_job:
            for i in range(10):
                if cid in cancels:
                    return say({"id": cid, "result": {"ok": False, "message": f"stopped after step {i}"}})
                say({"id": cid, "progress": (i + 1) / 10, "message": f"step {i + 1}"})
                time.sleep(0.3)
            return say({"id": cid, "result": {"ok": True, "message": "done"}})
        for i in range(3):
            say({"id": cid, "progress": (i + 1) / 3, "message": f"step {i + 1}"})
            time.sleep(0.1)
        return say({"id": cid, "result": {"ok": True, "message": "done"}})
    if method == "action:use":
        path, body = {"llm": ("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}),
                      "speak": (f"/v1/{os.environ.get('WAUDIO_APP', 'waudio')}/speak", {"input": "Hi."})}.get(
            args.use, ("/v1/audio/speech", {"input": "Hi.", "voice": "rose"}))
        req = urllib.request.Request(os.environ["WAUDIO_HUB_URL"] + path, json.dumps(body).encode(),
                                     {"Content-Type": "application/json",
                                      "Authorization": "Bearer " + token[0]})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20) as r:
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
        return say({"id": cid, "result": {"ok": status == 200, "message": str(status)}})
    if method == "action:change":  # what it was asked to change, as its message (the params it was given)
        return say({"id": cid, "result": {"ok": True, "message": json.dumps(msg.get("params", {}), sort_keys=True)}})
    if method == "action:lease" and args.listen:
        got = ask_host({"request": "lease", "device": "mic", "exclusive": True, "stream": True,
                        **({"seconds": args.listen_for} if args.listen_for else {})}, f"r{cid}")
        path = ((got or {}).get("result") or {}).get("stream")
        if path:
            threading.Thread(target=listen, args=(path,), daemon=True).start()
        return say({"id": cid, "result": {"ok": bool(path), "message": json.dumps(got)}})
    if method == "action:lease":
        got = ask_host({"request": "lease", "device": args.lease, "exclusive": True}, f"r{cid}")
        return say({"id": cid, "result": {"ok": "result" in (got or {}), "message": json.dumps(got)}})
    say({"id": cid, "error": {"kind": "user", "message": f"no method {method}"}})


for line in sys.stdin:
    if args.seen:
        with open(args.seen, "a") as f:
            f.write(line)
    msg = json.loads(line)
    if "hello" in msg:
        token[0] = msg["hello"].get("token", "")
        if args.hello_to:
            open(args.hello_to, "w").write(json.dumps(msg["hello"]))
        if not args.no_hello:
            say({"hello": {"ok": True}})
    elif "cancel" in msg:
        cancels.add(msg["cancel"])
    elif "part" in msg:  # from its extension part: echoed back to the part through the host
        threading.Thread(target=lambda m=msg: ask_host({"request": "part", "body": {"echo": m["part"]}},
                                                       f"p{time.monotonic_ns()}"), daemon=True).start()
    elif "reply" in msg:
        if msg["reply"] in replies:
            replies[msg["reply"]][1] = msg
            replies[msg["reply"]][0].set()
    elif "id" in msg:
        threading.Thread(target=handle, args=(msg,), daemon=True).start()
if args.ignore_stdin:
    while True:
        time.sleep(1)
if args.linger:
    time.sleep(args.linger)
    if args.bye:
        open(args.bye, "w").write("bye")
    os._exit(0)
