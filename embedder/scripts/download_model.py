"""Download the embedding model into a folder, checking every file's SHA-256.

    python scripts/download_model.py <folder>

The files, their sources (pinned to a Hugging Face commit) and their
checksums are in `embedder/model_pin.json`. A file already in the folder
with the right checksum is kept. The Docker build runs this, so a running
service needs no network; a source checkout runs it once into
`embedder/models/multilingual-e5-small` to run the embedder or its tests.

Standard library only: the build stage runs it before anything is installed.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_PIN = Path(__file__).resolve().parents[1] / "model_pin.json"
_CHUNK = 1 << 20
_ATTEMPTS = 8


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(url: str, target: Path) -> bool:
    """Stream `url` into `target`, continuing a partial file with a Range
    request. Returns whether it continued rather than starting over."""
    start = target.stat().st_size if target.is_file() else 0
    headers = {"User-Agent": "cerebrum-build"}
    if start:
        headers["Range"] = f"bytes={start}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        # A server that ignores Range sends the whole file again (200), so
        # only a 206 may be appended to what is already there.
        resumed = bool(start) and response.status == 206
        with target.open("ab" if resumed else "wb") as out:
            while chunk := response.read(_CHUNK):
                out.write(chunk)
    return resumed


def download_file(entry: dict[str, Any], folder: Path) -> None:
    """Fetch one pinned file into `folder`. Whatever arrives is kept in a
    `.part` file and continued on the next try; a try that ends short, or
    breaks off, is retried (at most `_ATTEMPTS` in all). The checksum is the
    only way a file is accepted."""
    name, url, expected = entry["name"], entry["url"], entry["sha256"]
    size = entry.get("size")
    final = folder / name
    if final.is_file() and sha256_of(final) == expected:
        print(f"{name}: already present")
        return
    partial = folder / f"{name}.part"
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            resumed = _fetch(url, partial)
        except urllib.error.HTTPError as error:
            if error.code == 416:
                # The partial file is no shorter than the real one, so it
                # cannot be continued: start over.
                print(
                    f"{name}: partial file is not a prefix, restarting", file=sys.stderr
                )
                partial.unlink(missing_ok=True)
                continue
            if 400 <= error.code < 500 and error.code not in (408, 429):
                # Not found or forbidden: waiting will not change it.
                raise SystemExit(f"{name}: {url} answered {error.code}") from error
            print(f"{name}: attempt {attempt} failed: {error}", file=sys.stderr)
            time.sleep(2 * attempt)
            continue
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            # A connection dropped mid-body is an IncompleteRead, which is
            # not an OSError. What arrived stays: the next attempt continues
            # from there.
            print(f"{name}: attempt {attempt} failed: {error}", file=sys.stderr)
            time.sleep(2 * attempt)
            continue
        actual = sha256_of(partial)
        if actual == expected:
            partial.replace(final)
            print(f"{name}: downloaded, checksum ok")
            return
        length = partial.stat().st_size
        if isinstance(size, int) and length < size:
            # A body that ended early without an error: keep it and go on.
            print(f"{name}: got {length} of {size} bytes, continuing", file=sys.stderr)
            continue
        partial.unlink(missing_ok=True)
        if not resumed:
            # A whole file with the wrong checksum, and no size to say it was
            # cut short, is not the pinned file: retrying cannot fix it.
            raise SystemExit(f"{name}: checksum {actual} does not match {expected}")
        # A continued file may just have had a bad start: fetch it afresh.
        print(f"{name}: continued download failed its checksum", file=sys.stderr)
    partial.unlink(missing_ok=True)
    raise SystemExit(f"{name}: could not download {url}")


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit(__doc__)
    folder = Path(argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    pin = json.loads(DEFAULT_PIN.read_text(encoding="utf-8"))
    for entry in pin["files"]:
        download_file(entry, folder)


if __name__ == "__main__":
    main(sys.argv)
