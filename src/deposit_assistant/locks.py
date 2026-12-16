"""Locks shared by the graph and the API."""

import threading
import zlib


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
