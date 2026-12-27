"""mac-driver's hands, as the other parts know them: Hands(allowed=None) with do(), release() and app(). The work is the
platform's (platforms/macos_hands.py); where there is none yet, using them says so.
"""
import sys

from . import Trouble

if sys.platform == "darwin":
    from ..platforms.macos_hands import Hands
else:
    class Hands:
        def __init__(self, allowed=None):
            pass

        def do(self, command, screen, stopped):
            raise Trouble("This works only on a Mac for now.")

        def app(self, name):
            raise Trouble("This works only on a Mac for now.")

        def release(self):
            pass  # nothing is ever held
