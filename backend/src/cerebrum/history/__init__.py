"""A vault's history: every save of a note, kept in a git repository beside
the vault's index. Off unless `CEREBRUM_HISTORY` or a vault's `history` says
so.

A save notes itself in a small journal (`journal.py`) while the note's file is
still locked (`recorder.py`), and a background task turns the journal into
commits (`worker.py`, `repository.py`). So a save never waits for git, and a
kill between the two loses nothing."""
