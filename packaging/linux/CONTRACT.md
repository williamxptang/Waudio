# The model server's contract (version 1.0)

This is what the model server promises its callers: the Mac's hub, and any other program on the network that calls it.
The same facts are kept as data in [`backend/waudio/modelserver/contract.json`](../../backend/waudio/modelserver/contract.json).
The server reads it to answer `GET /v1/contract`, and the checks hold the server and the hub to it (`backend/tests/test_modelserver_contract.py`). Ask a running server
what it offers with `GET /v1/contract`.

**Names are fixed.** The header and path names below are written out as they are, not built from the app's name. If
the app or the server is renamed, no name here may change, so no caller breaks. A new name only comes with a new
contract version. The server's code reads these names from `contract.json` itself, and a check renames a copy of the
server and finds every name unchanged.

## Versions

- **The contract's version** (`1.0`) changes when something here changes:
  - the minor number when something is added, so older callers keep working;
  - the major number when something is taken away or changes meaning.
- **The server's own version** is separate. It is the release it runs, and it is in `GET /status` and `GET /v1/contract`.
- `GET /v1/contract` is new in this version. An older server passes that path to its LLM, which can start the LLM, so
  don't probe it blind. Ask `GET /status` first, which every version answers at once without starting anything. Its
  `contract` field is the contract's version, and a server without that field is older and has no `/v1/contract`.

## Headers

| Header | On | Means |
|---|---|---|
| `X-Waudio-Wait` | request | The longest the caller will wait for an engine, in seconds. A wait above the LLM's start limit plus a minute counts as that. Without it: the server's `wait_s` |
| `X-Waudio-Priority` | request | A GPU call's class: `live`, `normal` or `background`. Taken only from the addresses in `[server] control_from`; anyone else's call gets the server's `default_priority` |
| `X-Waudio-State` | answer | What the engine behind the call is doing, on the answers the server makes itself (see "States") |
| `Retry-After` | answer | On a 503: seconds before trying again |
| `X-Sample-Rate`, `X-Sample-Format` | answer | On read-aloud's sound: samples per second, and `s16le` |

The server never passes `X-Waudio-Wait` on to an engine.

## States

`X-Waudio-State` is one of these:
- `starting`, `ready`, `loading`, `unloading`, `unloaded`, `stopping`, `stopped`, `failed`, `refused`: the engine's
  own state;
- `reserved`: the owner keeps the GPU free.

A 503 with `reserved` means "try another backend now", not "wait here".

## Errors

Every error the server makes itself is JSON, including a request line it can't read and a method it doesn't serve:

```json
{"error": {"code": 503, "message": "why, in words", "type": "unavailable_error"}}
```

The type is `unavailable_error` on a 503 and `invalid_request_error` otherwise. A 503 always carries `Retry-After`
(a second at least) and, when an engine is the reason, `X-Waudio-State`. An error the LLM itself returns on a
passed-through path is passed on as it made it.

## Services

### Live

| Service | Method and path | Role | Notes |
|---|---|---|---|
| contract | `GET /v1/contract` | — | `{version, server, server_version, services: {name: live / off / planned}}`. Never reaches the LLM |
| status | `GET /status` | — | `server {state, version, host, …}` (host: its machine's name, which clients show it by), `time`, `engines {name: {role, state, reason, device, since, model, …}}`, `ram_free_mib`, `gpu_free_mib` (only with a GPU engine), `gpu_queue`, `modes`, `front`, `contract` (the contract's version) |
| status page | `GET /` | — | The same, as a page for people |
| gpu | `GET /gpu` | — | The GPU queue, by card. Open to any caller |
| gpu controls | `POST /gpu` | control | One of `{pin: engine or null}`, `{free: engine}`, `{mode: {engine: mode}}`, `{free_after: seconds}`, `{reserve: seconds or true or null}`. JSON only, only from `control_from`, only to the machine's own address or name. Answers, by the control: `{free_after_s}`, `{reserved_until}`, `{engine, mode, when}`, `{pinned}`, `{freed}`; 400 for a control it can't take, 409 for one it can't do now, 403 from an address not in `control_from` or to another host name, 415 for a body that isn't JSON, 405 for a method other than GET or POST |
| transcriptions | `POST /v1/audio/transcriptions` | asr | JSON `{audio: base64 WAV, stream, language, context (or prompt), prefix, strict, max_tokens, response_format: json or text}`, or OpenAI's form upload with the sound in the field `file`. Answer `{text, language, raw, capped, looped, cut, tokens, seconds}` (`raw`: the engine's words before the language tag and any repeat were taken off; `capped`: it hit its token limit; `looped`/`cut`: a repeat was stopped or cut off), or the text alone as `text/plain` for `text`; streamed as server-sent events `transcript.text.delta`, `transcript.text.done` (with the same fields), `error` |
| speech | `POST /v1/audio/speech` | tts | `{input, voice, persona, mood, seed, temperature, top_p, top_k, response_format: pcm or wav}`. Sound streamed as it is made (see "Sound") |
| voices | `GET /v1/audio/voices` | tts | `{voices: [name]}` |
| ocr | `POST /v1/waudio/ocr` | ocr | `{image: base64 PNG or JPEG}` → `{text, blocks: [...]}` |
| models | `GET /v1/models`, `GET /models` | llm | The model named as the owner named it. Answered from a copy while the LLM is down |
| props | `GET /props` | llm | llama-server's `/props` (`default_generation_settings.n_ctx`, …): the model named, never its path |
| chat, completions | `POST /v1/chat/completions`, `POST /v1/completions` | llm | Passed to the LLM unchanged, streamed or whole |
| llama-server | `/completion`, `/completions`, `/chat`, `/tokenize`, `/detokenize`, `/infill`, `/embedding`, `/embeddings`, `/rerank`, `/reranking`, `/apply-template`, `/slots`, `/health`, `/v1/health`, `/metrics`, `/sleep`, `/lora-adapters` | llm | Passed to the LLM unchanged |

A service whose role no engine has on a server is `off` in `GET /v1/contract`, and its paths answer 404 there.

### How LLM paths are passed

- **What is passed:** a path whose first part is one of `/v1`, `/completion`, `/completions`, `/chat`, `/tokenize`,
  `/detokenize`, `/infill`, `/embedding`, `/embeddings`, `/rerank`, `/reranking`, `/apply-template`,
  `/lora-adapters`, `/slots`, `/props`, `/health`, `/metrics`, `/models` or `/sleep` goes to the LLM unchanged. That
  includes any `/v1/…` path the server doesn't serve itself, the planned paths among them until they are served.
- **Quick paths:** `/health`, `/v1/health`, `/props`, `/slots`, `/metrics`, and any `HEAD` or `OPTIONS` call, answer at
  once and never start the LLM. While it isn't ready they get a 503.
- **The model lists** answer from a copy while the LLM is down.
- **Every other LLM call** starts a stopped LLM and waits up to `X-Waudio-Wait`.
- **Any other path** is 404, and so is any `/v1/audio/…` path not listed above.

## Sound

Read-aloud's sound is 24,000 samples a second, one channel, 16-bit little-endian (`s16le`).
- With `pcm` the samples come alone.
- With `wav` they come after a 44-byte RIFF header whose two sizes are `0xFFFFFFFF`: a stream of unknown length.

### Planned

These are not served yet. They are listed so callers can be designed against them.

| Service | Path | Notes |
|---|---|---|
| embeddings | `POST /v1/embeddings` | OpenAI's embeddings, from an engine of their own on the CPU. Today the path reaches the LLM, as llama-server's |
| rerank | `POST /v1/rerank` | Documents ranked for a query, from an engine of their own on the CPU. Today the path reaches the LLM |
| search | `POST /v1/search` | `{collection, query}` → the collection's best passages |
| mcp | `POST /mcp` | The server's tools over the Model Context Protocol |
| client keys | every path | `Authorization: Bearer <the caller's own key>`. This version asks for no key: run it only on a network you trust. That and `control_from` are the guard |

## Not part of this contract

- `X-Waudio-Backend` and `X-Waudio-Tried` are the Mac hub's own answer headers to its callers (`docs/hub.md`). The
  model server neither sends nor reads them.
- The server's settings file, its call log and its status file on disk are its own business, not promises to callers.

## TLS

Over https, a caller pins the server's certificate: the SHA-256 of its DER bytes, as hex. On the Mac that is
`[hub] server_cert_sha256`. A new certificate must be trusted again.
