"""What `check_release.sh` asks a server: does it still have everything, does it stay
right while many use it and it is killed, and how fast is it.

Runs in the backend's image, on the install's own network, with Python alone."""

from __future__ import annotations

import hashlib
import http.client
import json
import multiprocessing
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

API = "http://frontend/api"
STATE = Path("/check/state.json")
# There once the assistants may stop.
ENOUGH = Path("/check/enough")
VAULT = Path("/vault")
ADMIN = {"username": "check", "password": "check release password 1"}
AGENTS = 8
FOLDERS = ("work", "home/garden", "会議", "Été 2026", "a & b")
SOUNDS = [one + two for one in "bdfgklmnprstvz" for two in "aeiou"]
WORDS = ["".join(random.Random(n).choices(SOUNDS, k=2 + n % 3)) for n in range(3000)]
# While the backend starts, the proxy in front of it says these.
AWAY = (502, 503, 504)


class WrongError(Exception):
    """The server did something it must not do."""


class AwayError(Exception):
    """Nobody answered."""


def call(
    path: str,
    token: str = "",
    *,
    data: Any = None,
    text: str | None = None,
    method: str = "",
) -> Any:
    body = text.encode() if text is not None else data and json.dumps(data).encode()
    headers = {
        "Content-Type": "text/markdown" if text is not None else "application/json",
        "Accept": "application/json, text/event-stream",
        "X-Requested-With": "check",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        API + path, data=body, headers=headers, method=method or None
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            said = answer.read()
    except urllib.error.HTTPError as exc:
        if exc.code in AWAY:
            said = exc.read()[:200].decode(errors="replace")
            raise AwayError(f"{exc.code} {' '.join(said.split())}") from exc
        said = exc.read()[:300].decode(errors="replace")
        raise WrongError(f"{method or 'GET'} {path}: {exc.code} {said}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise AwayError(str(exc)) from exc
    return json.loads(said) if said else None


def note_url(path: str) -> str:
    return f"/notes/{quote(path)}"


def save(path: str, token: str, text: str) -> str:
    """Returns the note as it is now: with the dates the server adds."""
    saved: str = call(note_url(path), token, text=text, method="PUT")["content"]
    return saved


def search(token: str, query: str) -> list[dict[str, Any]]:
    """As an assistant does, over MCP."""
    asked = {"name": "search-notes", "arguments": {"query": query}}
    data = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": asked}
    answer = call("/mcp/", token, data=data)
    if "error" in answer or answer["result"].get("isError"):
        raise WrongError(f"search-notes {query}: {json.dumps(answer)[:300]}")
    hits: list[dict[str, Any]] = answer["result"]["structuredContent"]["result"]
    return hits


def must_find(token: str, word: str, path: str) -> None:
    found = [hit["path"] for hit in search(token, word)]
    if path not in found:
        raise WrongError(f"a search for {word} finds {found}, not {path}")


def ready(seconds: float = 300) -> None:
    """Waits until the server answers and has read every note."""
    until = time.monotonic() + seconds
    state = "no answer"
    while time.monotonic() < until:
        try:
            token = call("/auth/login", data=ADMIN)["access_token"]
            state = call("/vaults", token)[0]["status"]
            if state == "ready":
                return
        except AwayError as exc:
            state = str(exc)
        time.sleep(1)
    raise WrongError(f"not ready after {seconds:.0f} seconds: {state}")


def own_word(name: str) -> str:
    """A word that only the note `name` has."""
    digits = hashlib.sha256(name.encode()).hexdigest()[:16]
    return "zq" + "".join(chr(ord("a") + int(digit, 16)) for digit in digits)


def body_of(name: str, chance: random.Random) -> str:
    said = [" ".join(chance.choices(WORDS, k=40)) for _ in range(chance.randint(1, 8))]
    tag = chance.choice(("team", "idea", "log"))
    said.insert(chance.randint(0, len(said)), f"{own_word(name)} café 会議 🌱")
    return f"---\ntags: [{tag}]\n---\n# Note {name}\n\n" + "\n\n".join(said) + "\n"


def history_of(path: str, token: str) -> list[str]:
    return [one["id"] for one in call(f"{note_url(path)}/history", token)["versions"]]


def version(path: str, one: str, token: str) -> str:
    text: str = call(f"{note_url(path)}/history/{one}", token)["content"]
    return text


def fill(number: int, setup_token: str) -> None:
    """Accounts, tokens, notes, older versions of some, and a deleted one."""
    call("/auth/register", data={**ADMIN, "token": setup_token})
    ready()
    login = call("/auth/login", data=ADMIN)["access_token"]
    # One for each agent: the proxy limits how often one token may ask.
    tokens = [
        call("/tokens", login, data={"name": f"agent {n}"})["token"]
        for n in range(AGENTS)
    ]
    chance = random.Random(1)
    notes = {}
    edited = []
    for n in range(number):
        name = f"n{n}"
        path = f"{FOLDERS[n % len(FOLDERS)]}/{name}.md"
        token = tokens[n % AGENTS]
        text = save(path, token, body_of(name, chance))
        if n % 20 == 0:
            edited.append(path)
            for again in range(2):
                text = save(path, token, f"{text}\nEdit {again}\n")
        notes[path] = text
    save("gone.md", tokens[0], "# Gone\n")
    call(note_url("gone.md"), tokens[0], method="DELETE")
    history = {}
    until = time.monotonic() + 120
    for n, path in enumerate(notes):
        # As many as were saved.
        due = 3 if path in edited else 1
        while len(ids := history_of(path, tokens[n % AGENTS])) < due:
            if time.monotonic() > until:
                raise WrongError(f"{path} has {len(ids)} versions, not {due}")
            time.sleep(0.5)
        history[path] = dict.fromkeys(ids, "")
    for path in edited:
        history[path] = {one: version(path, one, tokens[0]) for one in history[path]}
    state = {"tokens": tokens, "notes": notes, "history": history}
    STATE.write_text(json.dumps(state), encoding="utf-8")
    print(f"made {len(notes)} notes, {len(edited)} of them with older versions")


def same() -> None:
    """Everything that was saved is there, as it was."""
    ready()
    state = json.loads(STATE.read_text(encoding="utf-8"))
    tokens = state["tokens"]
    for token in tokens:
        call("/vaults", token)
    wrong = []
    for n, (path, text) in enumerate(state["notes"].items()):
        token = tokens[n % AGENTS]
        name = path.rsplit("/", 1)[-1].removesuffix(".md")
        try:
            if call(note_url(path), token)["content"] != text:
                wrong.append(f"{path} has another text")
            if (VAULT / path).read_text(encoding="utf-8") != text:
                wrong.append(f"the file of {path} has another text")
            must_find(token, own_word(name), path)
        except (WrongError, OSError) as exc:
            wrong.append(str(exc))
    for n, (path, versions) in enumerate(state["history"].items()):
        token = tokens[n % AGENTS]
        now = history_of(path, token)
        if lost := set(versions) - set(now):
            wrong.append(f"{path} lost {len(lost)} of {len(versions)} versions")
            continue
        for one, text in versions.items():
            if text and version(path, one, token) != text:
                wrong.append(f"version {one} of {path} has another text")
    trash = [note["original_path"] for note in call("/trash", tokens[0])["notes"]]
    if trash != ["gone.md"]:
        wrong.append(f"the trash has {trash}, not the deleted note")
    if wrong:
        print("\n".join(wrong[:20]))
        raise WrongError(f"{len(wrong)} things are not as they were")
    print(
        f"{len(state['notes'])} notes, their versions, the accounts and the trash are"
        " as they were"
    )


def _work(number: int, token: str, run: str) -> dict[str, Any]:
    """Saves, edits and searches, as an assistant that is busy."""
    chance = random.Random(f"{run}{number}")
    saved: dict[str, str] = {}
    done: dict[str, Any] = {"saved": saved, "unsure": [], "asked": 0, "away": []}
    is_away = False
    done["wrong"] = []
    # Longer only when `check_release.sh` is gone.
    until = time.monotonic() + 1800
    count = 0
    while time.monotonic() < until and not ENOUGH.exists():
        count += 1
        name = f"{run}-{number}-{count}"
        path = f"busy/{name}.md"
        what = chance.random()
        try:
            if what < 0.2 or not saved:
                text = body_of(name, chance)
                done["unsure"] = [path, text]
                saved[path] = save(path, token, text)
                must_find(token, own_word(name), path)
            elif what < 0.35:
                path = chance.choice(list(saved))
                text = f"{saved[path]}\nEdit {count}\n"
                done["unsure"] = [path, text]
                saved[path] = save(path, token, text)
            else:
                search(token, " ".join(chance.choices(WORDS, k=chance.randint(1, 5))))
            done["unsure"] = []
            done["asked"] += 1
            is_away = False
        except AwayError as exc:
            # Until the next answer it is the same time.
            if not is_away:
                when = datetime.now(UTC).strftime("%H:%M:%S.%f")[:-3]
                done["away"].append(f"{when} {exc}")
            is_away = True
            # A save nobody confirmed may be there or not.
            if done["unsure"]:
                _settle(done, token, time.monotonic() + 300)
            time.sleep(0.2)
        except WrongError as exc:
            done["wrong"].append(str(exc))
            if len(done["wrong"]) > 20:
                break
    return done


def _settle(done: dict[str, Any], token: str, until: float) -> None:
    """Saves again what nobody confirmed, until someone does."""
    path, text = done["unsure"]
    while time.monotonic() < until:
        try:
            done["saved"][path] = save(path, token, text)
        except AwayError:
            time.sleep(0.2)
            continue
        done["unsure"] = []
        return
    raise WrongError("the server didn't come back")


def busy(kills: int) -> None:
    """Many at once. `check_release.sh` kills the server `kills` times meanwhile."""
    state = json.loads(STATE.read_text(encoding="utf-8"))
    with multiprocessing.Pool(AGENTS) as pool:
        work = [(n, token, "busy") for n, token in enumerate(state["tokens"])]
        answers = pool.starmap(_work, work)
    wrong = [one for answer in answers for one in answer["wrong"]]
    away = max((answer["away"] for answer in answers), key=len)
    for answer in answers:
        state["notes"] |= answer["saved"]
    STATE.write_text(json.dumps(state), encoding="utf-8")
    print(
        f"{sum(answer['asked'] for answer in answers)} answers to {AGENTS} assistants,"
        f" {sum(len(answer['saved']) for answer in answers)} notes saved,"
        f" away {len(away)} times"
    )
    if wrong:
        print("\n".join(wrong[:20]))
        raise WrongError(f"{len(wrong)} answers were wrong")
    # Coming back, it can answer once and be away again.
    if not kills <= len(away) <= 2 * kills:
        print("\n".join(away[:20]))
        raise WrongError(f"killed {kills} times, the server was away {len(away)} times")


def _ask(number: int, token: str, seconds: float) -> list[float]:
    chance = random.Random(number)
    took = []
    until = time.monotonic() + seconds
    while (began := time.monotonic()) < until:
        search(token, " ".join(chance.choices(WORDS, k=chance.choice((1, 2, 3, 6)))))
        took.append(time.monotonic() - began)
    return took


def speed(name: str) -> None:
    """Searches a second, compared with those of an earlier run."""
    ready()
    state = json.loads(STATE.read_text(encoding="utf-8"))
    seconds = 6
    measured = {}
    for agents in (1, AGENTS):
        with multiprocessing.Pool(agents) as pool:
            work = [
                (n, token, seconds) for n, token in enumerate(state["tokens"][:agents])
            ]
            # The first finds the server cold.
            pool.starmap(_ask, [(n, token, 1) for n, token, _ in work])
            took = sorted(one for some in pool.starmap(_ask, work) for one in some)
        each = len(took) / seconds
        measured[str(agents)] = each
        middle = took[len(took) // 2] * 1000
        line = (
            f"{agents} at once: {each:.0f} searches a second, half in {middle:.1f} ms"
        )
        for other, before in state.get("speed", {}).items():
            change = each / before[str(agents)]
            line += f"; {change:.2f} times {other}"
            line += " -- SLOWER" if change < 0.8 else ""
        print(line)
    state.setdefault("speed", {})[name] = measured
    STATE.write_text(json.dumps(state), encoding="utf-8")


def outside(path: str) -> None:
    """A file that another program wrote is found."""
    token = json.loads(STATE.read_text(encoding="utf-8"))["tokens"][0]
    name = path.removesuffix(".md")
    began = time.monotonic()
    while time.monotonic() - began < 60:
        if any(hit["path"] == path for hit in search(token, name)):
            print(f"found after {time.monotonic() - began:.0f} seconds")
            return
        time.sleep(0.5)
    raise WrongError(f"{path}, written by another program, is not found")


def main(command: str, *given: str) -> None:
    try:
        match command:
            case "fill":
                fill(int(given[0]), given[1])
            case "same":
                same()
            case "busy":
                busy(int(given[0]))
            case "speed":
                speed(given[0])
            case "outside":
                outside(given[0])
            case _:
                sys.exit(f"no such check: {command}")
    except (WrongError, AwayError) as exc:
        sys.exit(f"WRONG: {exc}")


if __name__ == "__main__":
    main(*sys.argv[1:])
