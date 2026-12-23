"""The hub's record: one JSON line per call in its call log (who, which service, which backends were tried, the status,
how long, how much: never the text, audio or image itself), and the usage per caller per day in usage.json (kept 62
days), which also answers a caller's daily cap."""
import json, os, threading, time
from pathlib import Path

KEEP_DAYS = 62
COUNTS = ("calls", "errors", "refused", "tokens_in", "tokens_out", "audio_s", "chars", "pages")
TURNED_AWAY = (401, 403, 429)  # refused by the hub itself (no token, not allowed, over its day): not a call made
LOOKS = ("catalog", "status", "plugin-job", "grant")  # reading the hub's own lists: not a call to a service (never toward a day's cap)


class Usage:
    def __init__(self, folder, log_path, clock=time.time):
        self.path = Path(folder) / "usage.json"
        self.log_path = Path(log_path) if log_path else None
        self.clock = clock
        self.lock = threading.Lock()
        try:
            self.days = json.loads(self.path.read_text()) if self.path.exists() else {}
            if not isinstance(self.days, dict) or not all(isinstance(v, dict) for v in self.days.values()):
                raise ValueError("not a table of days")
        except ValueError:  # damaged: kept beside, and counting starts again (never a reason the app can't start)
            os.replace(self.path, self.path.with_name(f"usage.damaged-{int(clock())}.json"))
            self.days = {}

    def today(self):
        return time.strftime("%Y-%m-%d", time.localtime(self.clock()))

    def calls_today(self, caller):
        with self.lock:
            return self.days.get(self.today(), {}).get(caller, {}).get("calls", 0)

    def record(self, line):
        """line: {caller, service, profile, backend, tried, status, ms, ...counts}: logged, and counted for its day."""
        day = self.today()
        with self.lock:
            totals = self.days.setdefault(day, {}).setdefault(line["caller"], {k: 0 for k in COUNTS})
            status = line.get("status") or 200
            if line.get("service") in LOOKS:
                totals["looks"] = totals.get("looks", 0) + 1
            elif status in TURNED_AWAY:
                totals["refused"] = totals.get("refused", 0) + 1
            else:
                totals["calls"] += 1
                totals["errors"] += 1 if status >= 400 else 0
            for k in COUNTS[3:]:
                totals[k] = round(totals.get(k, 0) + (line.get(k) or 0), 2)
            for old in sorted(self.days)[:-KEEP_DAYS]:
                del self.days[old]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.days, indent=1))
            os.replace(tmp, self.path)
            if self.log_path is not None:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.clock())), **line},
                                       ensure_ascii=False) + "\n")

    def summary(self, days=7):
        with self.lock:
            return {d: self.days[d] for d in sorted(self.days)[-days:]}
