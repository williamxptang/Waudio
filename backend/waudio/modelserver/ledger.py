"""The memory ledger: an engine is admitted only if the GPU or RAM it needs (its measured numbers) is free with the
margin kept. Free memory is read live (nvidia-smi per card, the kernel's MemAvailable), so memory held by anything
else on the machine counts too; engines admitted but still starting have taken little of theirs yet, so their whole
measured need is reserved on top (two starts never share the same free space). A refusal says what is short and who
holds the memory, in plain words.

Never swap, never out of memory (owner's rule): admitting is the only way an engine starts.
"""
import os, signal, subprocess, threading

import psutil


GPU_READ_S = 5.0  # one hard limit for a GPU reading


def gpu_free_mib(card=0):
    """Free memory on a GPU card, MiB (nvidia-smi), or None when it can't be read within GPU_READ_S (then nothing is
    admitted to it). The reading runs in a thread of its own: an nvidia-smi stuck in the driver, or one whose output
    stays open, is left behind (killed, not waited for), never waited on."""
    box = {}

    def read():
        try:
            p = subprocess.Popen(["nvidia-smi", f"--id={card}", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True,
                                 start_new_session=True)
        except OSError:
            return
        box["proc"] = p
        try:
            box["out"] = p.stdout.read()
        except (OSError, ValueError):
            pass

    th = threading.Thread(target=read, daemon=True, name="nvidia-smi")
    th.start()
    th.join(GPU_READ_S)
    if th.is_alive():
        p = box.get("proc")
        if p is not None:
            try:
                os.killpg(p.pid, signal.SIGKILL)  # it and anything it started; nobody waits for them here (once
            except (ProcessLookupError, PermissionError):  # killed, its Popen reaps it when collected: no zombie,
                pass                                        # test_modelserver_ending.py checks)
        return None
    p = box.get("proc")
    if p is not None:
        try:
            p.wait(1)
        except subprocess.TimeoutExpired:
            pass
    try:
        return int(box["out"].split()[0])
    except (KeyError, ValueError, IndexError):
        return None


def ram_free_mib():
    """RAM the kernel says is available without swapping, MiB."""
    return int(psutil.virtual_memory().available / 2 ** 20)


class Ledger:
    def __init__(self, cfg, gpu_free=gpu_free_mib, ram_free=ram_free_mib):
        self.cfg = cfg
        self.gpu_free = gpu_free  # (card) -> MiB or None
        self.ram_free = ram_free

    def admit(self, spec, holders, starting=(), gpu_only=False):
        """(True, "") if spec fits now, else (False, the reason).
        holders: names of the engines running now (for the reason). starting: specs admitted but still starting (their
        need is reserved). gpu_only: only the GPU is checked (loading back an unloaded engine, which kept its RAM)."""
        held = f" ({', '.join(holders)} running)" if holders else ""
        if spec.device == "gpu":
            free = self.gpu_free(spec.card)
            if free is None:
                return False, f"{spec.name}: GPU {spec.card}'s free memory can't be read (nvidia-smi), so nothing is started on it"
            free -= sum(s.gpu_mib for s in starting if s.device == "gpu" and s.card == spec.card)
            need = spec.gpu_mib - (spec.unloaded_gpu_mib if gpu_only else 0)  # loading back: what the unload freed
            if free - need < self.cfg.margin_gpu_mib:
                return False, (f"{spec.name} needs {need} MiB of GPU memory and {self.cfg.margin_gpu_mib} MiB "
                               f"kept free; {max(free, 0)} MiB is free{held}")
        if gpu_only:
            return True, ""
        free = self.ram_free() - sum(s.ram_mib for s in starting)
        if free - spec.ram_mib < self.cfg.margin_ram_mib:
            return False, (f"{spec.name} needs {spec.ram_mib} MiB of RAM and {self.cfg.margin_ram_mib} MiB kept free; "
                           f"{max(free, 0)} MiB is available{held}")
        return True, ""
