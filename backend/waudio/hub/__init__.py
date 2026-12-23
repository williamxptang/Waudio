"""The hub (plan 6): one local API on this Mac for dictation (asr), read-aloud (tts), reading pages (ocr) and the LLM,
used by Waudio's own features, its plugins and the owner's other programs.

    settings.py   the [hub] table of config.toml: which backends serve each service, in order; fallback; limits
    errors.py     HubError: every failure typed (user, denied, quota, busy, down, auth, fatal, missing)
    callers.py    who may call: a token per caller (kept hashed), the services and LLM profiles it may use, a daily cap
    usage.py      one log line per call (never its content) and the day's usage per caller
    backends.py   where calls go: mac (Waudio's own models, in this process), server (the model server, on its own machine),
                  and Wbridge (the LLM bridge on this Mac: every LLM call goes there, its bytes passed through)
    router.py     a call's way through the backends: fallback only before the answer's first byte, cool-downs, a cap on
                  hops, health checked in the background, the "needs attention" list
    server.py     the HTTP API (127.0.0.1 only): OpenAI-style where a standard exists, the hub's own paths for the rest

Rules (owner's): the model server is a local server and never sees a key or a caller's token; Wbridge's key stays on the Mac;
fallback is the owner's setting; a backend or plugin never retries on its own (the hub does, and says so).
"""
