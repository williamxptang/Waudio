"""The hub's callers and keys, from a terminal (Settings → Hub does the same):

    python -m waudio.hub callers                         list them (never their tokens)
    python -m waudio.hub add NAME [--services asr,tts,ocr,llm,speak] [--profiles default,fast] [--daily N]
                                                         make one: its token is shown this once
    python -m waudio.hub remove NAME
"""
import argparse, json, sys

from .. import platforms as osd
from .callers import Callers
from .errors import HubError


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m waudio.hub")
    sub = p.add_subparsers(dest="what", required=True)
    sub.add_parser("callers")
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("--services", default="")
    add.add_argument("--profiles", default="*")
    add.add_argument("--daily", type=int, default=0)
    rm = sub.add_parser("remove")
    rm.add_argument("name")
    a = p.parse_args(argv)
    callers = Callers(osd.data_dir() / "hub" / "callers.json")
    try:
        if a.what == "callers":
            print(json.dumps(callers.list(), indent=1))
        elif a.what == "add":
            token = callers.add(a.name, services=[s for s in a.services.split(",") if s] or None,
                                profiles=[s for s in a.profiles.split(",") if s], daily_calls=a.daily)
            print(f"{a.name}'s token (shown this once; it sends it as Authorization: Bearer …):\n{token}")
        elif a.what == "remove":
            print("removed" if callers.remove(a.name) else f"no caller named {a.name}")
    except HubError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
