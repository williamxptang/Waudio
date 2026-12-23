"""The model server: a standalone local server (the model server in plan 6) that owns its machine's GPU and RAM and the engines
that use them — the LLM (llama-server), dictation (llama-server with the audio encoder), read-aloud (breeze-server)
and OCR (a model worker). It never calls a cloud service, holds no key, never falls back and knows nothing of its
clients: fallback is a setting of the frontend on the client (owner, 2026-12-09).

  config.py      its settings file (TOML): the engines, their commands, measured memory and deadlines
  ledger.py      admits an engine only if the GPU or RAM it needs is free with a margin kept
  engine.py      one engine: start (to ready, within its deadline), watch, unload / load, stop its whole group
  supervisor.py  all engines: ensure / stop / unload / load, the watch loop, the status file
  __main__.py    `python -m waudio.modelserver --config FILE check|run|status|wait`

Plan 6 phase 2. The front door (one port for every client, phase 3) and the GPU queue (phase 5) come later.
"""
