"""The local language model's worker process: python -m waudio.mac_driver.qwen4, started by llm.py, never by hand.

It runs oMLX's engine for picture models, without oMLX's server, on oMLX's own Python 3.11: this file and all it
imports from waudio must work there. llm.py starts it in a sandbox (no network, hardly anywhere to write), and the
engine is set to keep what it has read in memory only. The engine's asyncio loop runs in a thread of its own; the
worker's calls run on it and wait.

Calls: read(messages) reads them ahead (one token), so the next call that starts the same is fast;
stream(messages, max_tokens, …) sends each new piece of text as an event "text" (what it thinks is left out); awake(on)
keeps the graphics chip from resting; forget() drops all it has read, the model stays loaded. Pictures come as arrays
beside the messages (the JPEG's bytes). Nothing said or shown is logged.
"""
import asyncio, base64, gc, importlib, io, logging, threading, time

from ..worker import __main__ as worker

SIDE = 1000  # pixels of a picture as the model sees it: a place in it is told as 0-1000
STOP_EVERY_S = 0.02  # how often a running answer looks whether it was told to stop
AWAKE_EVERY_S = 0.5  # Apple's GPU rests after about a second without work, and is slow to wake
# what only loading and answering would import: the copy script (copy_llm_engine.py) imports them to find the libraries
ALSO_USED = ("omlx.engine_core", "omlx.patches.qwen35_oq_a8", "omlx.patches.mlx_vlm_qwen4_exp_compat",
             "omlx.patches.mlx_vlm_mtp", "omlx.custom_kernels.quant_matmul.fast", "omlx.utils.model_loading",
             "mlx_vlm.models.qwen4_exp")

log = logging.getLogger("waudio.worker")


def parts(everything=False):
    """oMLX's modules this worker uses, imported: -> (mlx.core, engine.vlm, SchedulerConfig, ModelSettings)."""
    import mlx.core as mx
    import tiktoken  # noqa: F401 (the model's own tokenizer code needs it)
    from PIL import Image  # noqa: F401
    from omlx.engine import vlm
    from omlx.model_settings import ModelSettings
    from omlx.scheduler import SchedulerConfig
    if everything:
        for name in ALSO_USED:
            importlib.import_module(name)
    return mx, vlm, SchedulerConfig, ModelSettings


def squared(jpeg, part=None, side=SIDE):
    """The picture, or a part of it (left, top, width, height in thousandths), as a square. Qwen4 mixes up pixels and thousandths when it gives a place in a picture: in this one
    they are the same, whatever the window's shape (45 of 45 places right; as it was, 12 of 45). A second look's picture may be
    smaller (mind.PART_SIDE): there too it answered in thousandths, 313 of 313 times."""
    from PIL import Image
    out = io.BytesIO()
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    x, y, w, h = (at * size / 1000 for at, size in zip(part or (0, 0, 1000, 1000), im.size * 2))
    im.resize((side, side), Image.Resampling.LANCZOS, box=(x, y, x + w, y + h)).save(out, "JPEG", quality=90)
    return out.getvalue()


def engine_messages(messages, arrays):
    """The messages as oMLX takes them: each picture (an array of the JPEG's bytes) as a data URL, made square."""
    def part(p):
        if p["type"] != "picture":
            return p
        data = base64.b64encode(squared(arrays[p["n"]].tobytes(), p.get("part"), p.get("side", SIDE))).decode()
        return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}}
    return [{**m, "content": m["content"] if isinstance(m["content"], str) else [part(p) for p in m["content"]]}
            for m in messages]


class Spoken:
    """Of the text as it comes, what follows the thinking: <think> … </think> at the start is dropped, also when it
    thinks though it was told not to."""
    START, END = "<think>", "</think>"

    def __init__(self, thinking):
        self.thinking, self.held = thinking, ""  # held None: everything from here on is the answer
        self.answered = not thinking

    def add(self, new):
        if self.held is not None:
            self.held += new
            began = self.held.lstrip()[:len(self.START)]
            if not self.thinking and not self.START.startswith(began):
                new, self.held = self.held, None  # an answer right away
            elif self.END in self.held:
                new, self.held, self.answered = self.held.split(self.END, 1)[1], None, False
            else:
                return ""
        if not self.answered:
            new = new.lstrip()  # the empty line after it
            self.answered = bool(new)
        return new


class Llm:
    methods = ("read", "stream", "awake", "forget")

    def __init__(self, start):
        """start: model (its folder), fast_reading, fast_reading_from, draft, compress_bits, cache_gb
        (options.py), never (the cache folder that is never made)."""
        self.mx, *engine_parts = parts()
        for name in ("omlx", "mlx_vlm", "transformers"):  # their ordinary lines are not ours, and could quote a prompt
            logging.getLogger(name).setLevel(logging.WARNING)
        self.ticking = None
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="llm-engine").start()
        self.engine = self._wait(self._load(start, *engine_parts))
        self._warm_up()
        self.info = {"memory_gb": self._memory_gb(), "cannot_compress": self.cannot_compress}

    async def _load(self, start, vlm, SchedulerConfig, ModelSettings):
        # oMLX keeps picture data on disk whenever it has a cache folder, even with "memory only" on:
        # its picture memory is made without one, before anything is loaded
        cache = vlm.VisionFeatureSSDCache
        vlm.VisionFeatureSSDCache = lambda **kw: cache(**{**kw, "cache_dir": None})
        settings = ModelSettings()
        settings.a8_prefill_enabled = start["fast_reading"]
        settings.a8_prefill_min_tokens = start["fast_reading_from"]
        settings.mtp_enabled = start["draft"] != "off"  # drafting: faster writing
        if start["draft"] not in ("off", "auto"):
            settings.mtp_fixed_depth = int(start["draft"])
        settings.turboquant_kv_enabled = bool(start["compress_bits"])
        if start["compress_bits"]:  # (its other format, "turboquant", does nothing for Qwen4, without an error)
            settings.turboquant_kv_scheme = f"affine{start['compress_bits']}"
            settings.turboquant_kv_bits = float(start["compress_bits"])
        settings.trust_remote_code = True  # the model folder brings its tokenizer
        settings.enable_thinking = False
        model = start["model"]
        name = model.rstrip("/").rsplit("/", 1)[-1]
        config = SchedulerConfig(max_num_seqs=4, completion_batch_size=4, paged_ssd_cache_dir=start["never"],
                                 hot_cache_only=True, hot_cache_max_size=start["cache_gb"] * 1024**3, model_name=name, model_path=model)
        engine = vlm.VLMBatchedEngine(model, trust_remote_code=True, scheduler_config=config, model_settings=settings,
                                      enable_thinking=False)
        await engine.start()
        # oMLX leaves compression out, without an error, for a model whose memory it can't compress
        scheduler = engine._engine.engine.scheduler if start["compress_bits"] else None
        self.cannot_compress = scheduler is not None and scheduler._turboquant_kv_bits is None
        return engine

    def _warm_up(self):
        """The first answer after loading is slow (about 6 s): it is given here, to nobody."""
        from PIL import Image, ImageDraw
        screen = "\n".join(f"{n} button Item {n} in the list" for n in range(1, 111))  # about a screen's worth
        picture = Image.new("RGB", (320, 200), "white")
        ImageDraw.Draw(picture).rectangle((40, 40, 200, 100), fill="blue")
        jpeg = io.BytesIO()
        picture.save(jpeg, "JPEG")
        url = "data:image/jpeg;base64," + base64.b64encode(jpeg.getvalue()).decode()
        self._wait(self._generate([{"role": "user", "content": screen + "\n\nAnswer: ready"}], 16, lambda: False))
        try:
            self._wait(self._generate([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}},
                                                                    {"type": "text", "text": "Answer: ready"}]}],
                                      16, lambda: False))
        except Exception as e:  # it still drives by the list of controls
            log.warning(f"the model can't read pictures ({type(e).__name__})")

    def _wait(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result()

    def _memory_gb(self):
        return round((self.mx.get_active_memory() + self.mx.get_cache_memory()) / 1e9, 1)

    def read(self, args, arrays, call):
        return self._answer({**args, "max_tokens": 1}, arrays, call), []

    def stream(self, args, arrays, call):
        return self._answer(args, arrays, call, lambda text: call.emit("text", {"text": text})), []

    def _answer(self, args, arrays, call, say=None):
        try:
            answer = self._wait(self._generate(engine_messages(args["messages"], arrays), args["max_tokens"],
                                              call.stopped, say, args))
        except Exception as e:  # its kind only: the engine's own words can quote what it was given
            raise RuntimeError(f"the model failed ({type(e).__name__})") from None
        return {**answer, "memory_gb": self._memory_gb()}

    async def _generate(self, messages, max_tokens, stopped, say=None, how={}):
        began = time.monotonic()
        got = {"text": "", "first_s": None, "prompt_tokens": 0, "reused_tokens": 0, "cut": False}

        level = how.get("thinking", "off")
        thinking = level != "off"
        extra, spoken = {}, Spoken(thinking)
        if thinking and max_tokens > 1:  # (1: only reading ahead)
            extra = {"thinking_budget": how["thinking_tokens"]}
            max_tokens += how["thinking_tokens"]

        async def write():
            async for out in self.engine.stream_chat(
                    messages, max_tokens=max_tokens, temperature=how.get("temperature", 0.0), top_p=how.get("top_p", 1.0),
                    top_k=how.get("top_k", 0), repetition_penalty=1.0, presence_penalty=0.0,
                    chat_template_kwargs={"reasoning_effort": level}, **extra):
                got["prompt_tokens"], got["reused_tokens"] = out.prompt_tokens, out.cached_tokens
                got["cut"] = got["cut"] or out.finish_reason == "length"
                new = spoken.add(out.new_text) if out.new_text else ""
                if new:
                    if got["first_s"] is None:
                        got["first_s"] = time.monotonic() - began
                    got["text"] += new
                    if say:
                        say(new)

        # a task of its own, so a stop reaches it while it is still reading (no text yet): cancelling it makes the
        # engine drop the request
        task, cut = asyncio.ensure_future(write()), False
        while not task.done():
            if not cut and stopped():
                cut = task.cancel()
            await asyncio.wait({task}, timeout=STOP_EVERY_S)
        if not task.cancelled():
            task.result()
        return {**got, "stopped": cut, "total_s": time.monotonic() - began}

    def forget(self, args, arrays, call):
        """What was said and shown goes: the text already read, the pictures, and the memory they took."""
        core, pictures = self.engine._engine, self.engine._vision_cache

        def drop():  # on the engine's own thread, as oMLX does it when it closes
            scheduler = core.engine.scheduler
            scheduler.reset()
            scheduler.paged_ssd_cache_manager.clear_hot_cache()  # (memory only: it is told to write nothing)
            with pictures._memory_lock:  # as its close() does, but it stays in use
                for held in (pictures._memory_cache, pictures._memory_grid, pictures._memory_entry_bytes):
                    held.clear()
                pictures._memory_bytes = 0
            gc.collect()
            self.mx.clear_cache()
        core._mlx_executor.submit(drop).result()
        return {"memory_gb": self._memory_gb()}, []

    def awake(self, args, arrays, call):
        self.loop.call_soon_threadsafe(self._keep_awake, bool(args["on"]))
        return None, []

    def _keep_awake(self, on):
        if on and (not self.ticking or self.ticking.done()):
            self.ticking = self.loop.create_task(self._tick())
        elif not on and self.ticking:
            self.ticking.cancel()
            self.ticking = None

    async def _tick(self):
        mx = self.mx

        def touch():
            mx.eval(mx.zeros((1,), dtype=mx.float32) + 1)
        try:
            while True:
                await self.loop.run_in_executor(self.engine._engine._mlx_executor, touch)
                await asyncio.sleep(AWAKE_EVERY_S)
        except Exception as e:  # answers still come, the first after a silence later
            log.warning(f"the graphics chip can't be kept awake ({type(e).__name__}: {e})")


def main():
    worker.main({"llm": Llm})


if __name__ == "__main__":
    main()
