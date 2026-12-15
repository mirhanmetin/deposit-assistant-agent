"""The small, in-memory pieces the API's demo login is built from. No web framework here.

**This is a demo login, not real authentication.** Tokens, limits and locks live in the memory of
one process and are gone on restart. Every table is bounded: a client that sends endless new
tokens, thread ids or officer ids cannot make the server run out of memory (when a table is full
the oldest entry is dropped, which a real deployment would handle better).
"""

import hashlib
import math
import secrets
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Hashable
from dataclasses import dataclass

from deposit_assistant.ui_handlers import Login

Clock = Callable[[], float]


def fingerprint(token: str) -> str:
    """What the server keeps instead of the token itself (also the rate-limit key)."""
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class _Entry:
    login: Login
    expires_at: float


class TokenStore:
    """Opaque random bearer tokens mapped to the `Login` kept on the server.

    The client only ever holds the random string; who it stands for, and its role, never come
    from the client. Only a hash of each token is stored.
    """

    def __init__(
        self,
        *,
        customer_ttl: float,
        officer_ttl: float,
        clock: Clock = time.monotonic,
        max_tokens: int = 1000,
    ) -> None:
        self._ttl = {"customer": customer_ttl, "officer": officer_ttl}
        self._clock = clock
        self._max = max_tokens
        self._entries: dict[str, _Entry] = {}  # insertion order = issue order
        self._lock = threading.Lock()

    def issue(self, login: Login) -> str:
        token = secrets.token_urlsafe(32)  # 256 bits from the OS random source
        now = self._clock()
        with self._lock:
            self._drop_expired(now)
            while len(self._entries) >= self._max:
                del self._entries[next(iter(self._entries))]
            self._entries[fingerprint(token)] = _Entry(login, now + self._ttl[login.role])
        return token

    def get(self, token: str) -> Login | None:
        key = fingerprint(token)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= self._clock():
                del self._entries[key]
                return None
            return entry.login

    def revoke(self, token: str) -> None:
        with self._lock:
            self._entries.pop(fingerprint(token), None)

    def _drop_expired(self, now: float) -> None:
        for key in [k for k, e in self._entries.items() if e.expires_at <= now]:
            del self._entries[key]


class RateLimiter:
    """At most `limit` hits per `window` seconds for each key (a sliding window)."""

    def __init__(
        self, limit: int, window: float, *, clock: Clock = time.monotonic, max_keys: int = 10_000
    ) -> None:
        self._limit = limit
        self._window = window
        self._clock = clock
        self._max = max_keys
        self._hits: dict[Hashable, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: Hashable) -> bool:
        """Count one hit; False (and not counted) if the key is over its limit."""
        now = self._clock()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= self._max:
                    self._make_room(now)
                hits = self._hits[key] = deque()
            while hits and hits[0] <= now - self._window:
                hits.popleft()
            if len(hits) >= self._limit:
                return False
            hits.append(now)
            return True

    def retry_after(self, key: Hashable) -> int:
        """Whole seconds until the key may try again."""
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return 1
            return max(1, math.ceil(hits[0] + self._window - self._clock()))

    def _make_room(self, now: float) -> None:
        for key in [k for k, h in self._hits.items() if not h or h[-1] <= now - self._window]:
            del self._hits[key]
        while len(self._hits) >= self._max:
            del self._hits[next(iter(self._hits))]


class PinGuard:
    """Locks an officer id after too many wrong PINs.

    It counts failures for whatever id was typed, existing or not, so the answer to a wrong PIN
    and to an unknown id is the same. While locked, even the right PIN is refused (otherwise the
    lock would tell an attacker when they had guessed it).
    """

    def __init__(
        self,
        *,
        max_failures: int = 5,
        lock_seconds: float = 60,
        clock: Clock = time.monotonic,
        max_keys: int = 1000,
    ) -> None:
        self._max_failures = max_failures
        self._lock_seconds = lock_seconds
        self._clock = clock
        self._max = max_keys
        # key -> [failures, time of the last failure, locked until]
        self._state: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int | None:
        """Seconds left on the lock, or None if the id may try."""
        with self._lock:
            state = self._state.get(key)
            if state is None:
                return None
            remaining = state[2] - self._clock()
            return math.ceil(remaining) if remaining > 0 else None

    def failure(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            state = self._state.get(key)
            if state is None:
                if len(self._state) >= self._max:
                    self._make_room(now)
                state = self._state[key] = [0, now, 0]
            elif now - state[1] > self._lock_seconds and state[2] <= now:
                state[0] = 0  # old failures are forgotten
            state[0] += 1
            state[1] = now
            if state[0] >= self._max_failures:
                state[0] = 0
                state[2] = now + self._lock_seconds

    def success(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)

    def _make_room(self, now: float) -> None:
        for key in [
            k for k, s in self._state.items() if s[2] <= now and now - s[1] > self._lock_seconds
        ]:
            del self._state[key]
        while len(self._state) >= self._max:
            del self._state[next(iter(self._state))]


class StripedLocks:
    """A fixed number of locks, shared out by key: the table cannot grow.

    Two requests with the same key always wait for each other. Two different keys may share a
    lock now and then, which only makes one wait a little; it never lets two same-key requests
    run together.
    """

    def __init__(self, stripes: int = 64) -> None:
        self._locks = [threading.Lock() for _ in range(stripes)]

    def for_key(self, key: str) -> threading.Lock:
        return self._locks[zlib.crc32(key.encode()) % len(self._locks)]
