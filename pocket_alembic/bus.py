"""The live channel behind Server-Sent Events.

Every state change calls notify(). A stream waits on the condition and
wakes when its Alembic (or, for the index, any public Alembic) moves, or
every keepalive interval to send a comment line.
"""

import threading


class Bus:
    def __init__(self, max_streams=40):
        self.cond = threading.Condition()
        self.index_rev = 0
        self.revs = {}  # aid -> latest rev
        self.kinds = {}  # aid -> [(rev, kind), ...] (recent)
        self.closed = False
        self.streams = threading.BoundedSemaphore(max_streams)
        self.max_streams = max_streams

    def notify(self, aid, rev, kinds, index=False):
        with self.cond:
            self.revs[aid] = rev
            log = self.kinds.setdefault(aid, [])
            log.extend((rev, k) for k in kinds)
            del log[:-100]
            if index:
                self.index_rev += 1
            self.cond.notify_all()

    def kinds_since(self, aid, rev):
        with self.cond:
            seen, out = set(), []
            for r, k in self.kinds.get(aid, []):
                if r > rev and k not in seen:
                    seen.add(k)
                    out.append(k)
            return out

    def wait(self, check, timeout):
        """Wait until check() is true or timeout. Returns check()."""
        with self.cond:
            return self.cond.wait_for(lambda: self.closed or check(), timeout)

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
