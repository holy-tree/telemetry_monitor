"""Temporary indexed storage for playback of the current run."""

import json
import sqlite3


class RunHistory:
    def __init__(self):
        # SQLite removes this temporary database automatically when it is closed.
        self._db = sqlite3.connect("")
        self._db.execute("PRAGMA temp_store = FILE")
        self._db.execute("CREATE TABLE samples (seq INTEGER PRIMARY KEY, payload TEXT NOT NULL)")

    def append(self, sample: dict):
        seq = sample["seq"]
        self._db.execute("INSERT INTO samples VALUES (?, ?)",
                         (seq, json.dumps(sample, separators=(",", ":"))))
        if seq % 256 == 255:
            self._db.commit()

    def read(self, first_seq: int, last_seq: int) -> list[dict]:
        rows = self._db.execute("SELECT payload FROM samples WHERE seq BETWEEN ? AND ? ORDER BY seq",
                                (first_seq, last_seq))
        return [json.loads(payload) for (payload,) in rows]

    def close(self):
        self._db.close()
