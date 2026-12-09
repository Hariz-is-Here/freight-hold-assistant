import time
from collections import defaultdict, deque
from threading import Lock


class RateLimit:
    def __init__(self, limit: int, seconds: int):
        self.limit, self.seconds = limit, seconds
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            hits = self.hits[key]
            while hits and now - hits[0] > self.seconds:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True


SIGN_IN = RateLimit(30, 60)
AI_CALLS = RateLimit(20, 60)
AI_NOTE = "You've used the AI 20 times in the last minute, so this answer was made without it. It comes back on its own in a minute."
