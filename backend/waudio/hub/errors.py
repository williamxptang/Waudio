"""Every failure the hub answers is one of these kinds, so the router knows what it may do about it and the caller gets
a plain status and reason."""
import math

# kind: (HTTP status, may the router try the next backend and cool this one down?)
KINDS = {
    "user": (400, False),     # the request is wrong (a bad value, a voice that doesn't exist): no backend helps
    "missing": (404, False),  # an unknown profile, path or service
    "denied": (403, False),   # this caller may not use that service or profile
    "auth": (401, False),     # no token, or one the hub doesn't know
    "quota": (429, False),    # this caller has used its day
    "busy": (503, True),      # the backend said wait (429, 503 with Retry-After)
    "down": (502, True),      # the backend can't be reached, answered 5xx, or sent nothing in time
    "refused": (502, True),   # the backend refused the hub's own key or login (Wbridge's 401, the model server's certificate)
    "fatal": (502, True),     # the backend answered, but not something usable
    "unsupported": (400, True),  # this backend can't take this kind of request (a request shape it doesn't answer): the
                                 # route's next backend may, and this one isn't cooled down for it
    "reserved": (503, True),  # the owner keeps the model server's GPU free for other work: the next backend answers,
                              # and the model server isn't cooled down (its CPU services still answer)
    "no_room": (503, True),   # this Mac's memory budget refused the load: the next backend may answer, nothing is rested
    "broken": (502, False),   # the answer failed after its first byte: never spliced with another backend's
}


class HubError(Exception):
    def __init__(self, kind, message, retry_after=None):
        assert kind in KINDS, kind
        super().__init__(message)
        self.kind = kind
        self.retry_after = None if retry_after is None else max(1, int(math.ceil(retry_after)))

    @property
    def status(self):
        return KINDS[self.kind][0]

    @property
    def fallback(self):
        return KINDS[self.kind][1]


def from_status(status, message, retry_after=None):
    """A backend's HTTP answer that isn't 200 -> its HubError."""
    if status in (429, 503):
        return HubError("busy", message, retry_after or 5)
    if status in (401, 403):
        return HubError("refused", message)
    if status == 404:
        return HubError("missing", message)
    if 400 <= status < 500:
        return HubError("user", message)
    return HubError("down", message)
