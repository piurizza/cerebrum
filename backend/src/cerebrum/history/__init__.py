"""A vault's history: every save of a note, kept in a SQLite file beside the
vault's index. Off unless `CEREBRUM_HISTORY` or a vault's `history` says so.

A save writes its version while the note's file is still locked
(`recorder.py`, `versions.py`). A background task finds what other programs
changed and drops old versions (`worker.py`)."""
