#!/bin/sh
# Tries out a version of Cerebrum before it is released, on this machine and with its
# Docker: installs the last release, fills it with made-up notes, upgrades it, lets
# eight assistants use it while the server is killed, and goes back to the release.
#
#   curl -fsSL https://raw.githubusercontent.com/piurizza/cerebrum/main/deploy/check_release.sh | sh
#
# It needs Docker and curl, about 2 GB of disk and some ten minutes. It makes an install of
# its own in ~/cerebrum-release-check, on other ports, and removes it at the end; an install you
# have is never touched. What it found is in
# ~/cerebrum-release-check-report.txt.
#
# Settings, from the environment:
#   CHECK_FROM    the release to start from, such as v1.0.2 (default: the latest)
#   CHECK_TO      the version to try, a tag of the images (default: next, which is
#                 what will be released)
#   CHECK_NOTES   how many notes (default: 1500)
#   CHECK_BACK=0  don't go back to the release at the end
#   CHECK_KEEP=1  leave the install there
#   CEREBRUM_SKIP_PULL=1  CHECK_TO is an image made on this machine

set -eu

REPO="piurizza/cerebrum"
IMAGES="ghcr.io/piurizza/cerebrum"
TO=${CHECK_TO:-next}
NOTES=${CHECK_NOTES:-1500}
NAME="cerebrum-release-check"
DIR="$HOME/$NAME"
REPORT="$DIR-report.txt"
# Between the kills, and before and after them.
BUSY_SECONDS=12
skip_pull=${CEREBRUM_SKIP_PULL:-}

# Compose lets variables of the shell win over an install's own settings: with someone's
# notes folder or project name in them, this would work on their install.
for name in $(env | LC_ALL=C sed -n -E 's/^((AUTH|CEREBRUM|COMPOSE|LOG|MAX|MCP|OIDC|VITE|WATCHER|WATCHFILES)_[A-Z0-9_]*)=.*/\1/p'); do
	unset "$name" || exit 1
done
[ -z "${CEREBRUM_VAULT_HOST_PATH:-}${COMPOSE_PROJECT_NAME:-}${COMPOSE_FILE:-}" ] || exit 1
export COMPOSE_PROJECT_NAME="$NAME" CEREBRUM_INSTALL_DIR="$DIR" CEREBRUM_PORT=7861 CEREBRUM_HTTPS_PORT=7862

step() { printf '\n==> %s\n' "$*"; }
fail() {
	printf 'FAILED: %s\n' "$*"
	exit 1
}
# Says what the command said only when it fails.
quiet() {
	"$@" >"$DIR-files/said" 2>&1 || {
		cat "$DIR-files/said"
		fail "$*"
	}
}
compose() { docker compose --project-directory "$DIR" --progress quiet "$@"; }

# A file of the version to try: from the copy of the source code this script is in, or
# else of the commit the image was made from.
new_file() {
	if [ "$source" = true ]; then
		cp "$here/../$1" "$DIR-files/$2"
	else
		curl -fsSL "https://raw.githubusercontent.com/$REPO/$commit/$1" -o "$DIR-files/$2"
	fi
}

ask() {
	docker run --rm --label "$NAME" --network "${NAME}_default" --user "$(id -u):$(id -g)" \
		-v "$DIR-files:/check" -v "$DIR/vault:/vault" \
		"$IMAGES-backend:$TO" python -u /check/check_release.py "$@"
}

made_from() {
	docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$IMAGES-$1:$TO"
}

answers() {
	for _ in $(seq 150); do
		! curl -fsS -m 5 "http://127.0.0.1:7861/api/health" >/dev/null 2>&1 || return 0
		sleep 2
	done
	return 1
}

runs() {
	image=$(docker inspect --format '{{.Config.Image}}' "$(compose ps -q backend)")
	[ "$image" = "$IMAGES-backend:$1" ] || fail "$image runs, not $1"
}

install_release() {
	[ ! -f "$DIR/.env" ] || sed -i.bak '/^CEREBRUM_VERSION=/d' "$DIR/.env"
	# A release never changes: what is here already needs no download.
	skip=""
	if docker image inspect "$IMAGES-backend:${FROM#v}" "$IMAGES-frontend:${FROM#v}" >/dev/null 2>&1; then
		skip=1
	fi
	quiet env CEREBRUM_SKIP_PULL="$skip" sh "$DIR-files/old-install.sh"
	runs "${FROM#v}"
}

install_new() {
	sed -i.bak '/^CEREBRUM_VERSION=/d' "$DIR/.env"
	echo "CEREBRUM_VERSION=$TO" >>"$DIR/.env"
	quiet env CEREBRUM_SKIP_PULL=1 CEREBRUM_COMPOSE_SOURCE="$DIR-files/compose.yaml" \
		sh "$DIR-files/new-install.sh"
	runs "$TO"
}

# The log says nothing that should worry anyone.
check_log() {
	compose logs --no-color backend >"$DIR-files/log-$1.txt" 2>&1
	grep -e "one process answers" "$DIR-files/log-$1.txt" | tail -n 1 || true
	if grep -n -e "Traceback" -e "[Dd]amaged" -e "ERROR" -e "CRITICAL" "$DIR-files/log-$1.txt" | head -n 20 | grep .; then
		fail "the log of $1 has errors"
	fi
}

# With the server stopped: where Docker Desktop shares a folder, a second program that
# opens the index could be what damages it.
check_index() {
	compose stop backend
	compose run --rm --no-deps -T backend python - <<-'P'
		import os, pathlib, sqlite3, sys
		vault = pathlib.Path(os.environ["CEREBRUM_VAULT_PATH"])
		index = os.environ.get("CEREBRUM_INDEX_PATH") or vault / ".cerebrum/index.sqlite3"
		said = sqlite3.connect(f"file:{index}?mode=ro", uri=True).execute("PRAGMA quick_check").fetchall()
		print("the search index:", said[0][0])
		sys.exit(said != [("ok",)])
	P
	compose up -d
}

# The containers, networks and volumes of a project with this name.
ours() { docker "$1" ls -q "$2" --filter "label=com.docker.compose.project=$NAME"; }

remove() {
	# Again and again: one that is just ending itself can't be removed, and a network
	# only once nothing uses it.
	for _ in 1 2 3 4 5 6 7 8 9 10; do
		asking=$(docker ps -aq --filter "label=$NAME")
		left="$asking$(ours container -a)$(ours network -q)$(ours volume -q)"
		[ -n "$left" ] || break
		# shellcheck disable=SC2046,SC2086 # one word for each
		{
			docker rm -f -v $asking $(ours container -a)
			docker network rm $(ours network -q)
			docker volume rm $(ours volume -q)
		} >/dev/null 2>&1 || true
		sleep 1
	done
	[ -z "$left" ] || echo "Some of the containers, networks or volumes of $NAME are still there" || :
	rm -rf "$DIR" "$DIR-files"
}

main() {
	step "This machine"
	docker version --format 'Docker {{.Server.Version}} on {{.Server.Os}}/{{.Server.Arch}}'
	docker info --format '{{.OperatingSystem}}, {{.NCPU}} cores, {{.MemTotal}} bytes of memory'
	uname -srm
	date -u +%Y-%m-%dT%H:%M:%SZ

	step "Getting $TO"
	if [ "$skip_pull" != 1 ]; then
		docker pull -q "$IMAGES-backend:$TO"
		docker pull -q "$IMAGES-frontend:$TO"
	fi
	commit=$(made_from backend)
	[ "$commit" = "$(made_from frontend)" ] ||
		fail "the images of $TO are of two commits: they are just being published. Try again in some minutes"
	echo "$TO is ${commit:-made here}"
	new_file deploy/check_release.py check_release.py
	new_file deploy/install.sh new-install.sh
	new_file docker-compose.yml compose.yaml

	FROM=${CHECK_FROM:-}
	if [ -z "$FROM" ]; then
		FROM=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest")
		FROM=${FROM##*/}
	fi
	tries=20
	[ -z "${CHECK_FROM:-}" ] || tries=1
	until curl -fsSL "https://github.com/$REPO/releases/download/$FROM/install.sh" -o "$DIR-files/old-install.sh"; do
		tries=$((tries - 1))
		[ "$tries" -gt 0 ] || fail "can't get the installer of $FROM"
		echo "A new release has no files for some minutes: trying again in 30 seconds"
		sleep 30
	done

	step "Installing $FROM"
	install_release
	echo "CEREBRUM_HISTORY=true" >>"$DIR/.env"
	compose up -d

	step "Filling it"
	ask fill "$NOTES" "$(sed -n 's/^AUTH_SETUP_TOKEN=//p' "$DIR/.env")"
	ask speed "$FROM"
	check_log "$FROM"

	step "Upgrading to $TO"
	install_new
	ask same
	ask speed "$TO"

	step "A note written by another program"
	printf '# outsidenote\n\nWritten on the host.\n' >"$DIR/vault/outsidenote.md"
	ask outside outsidenote.md

	step "Eight assistants at once, and the server is killed twice"
	ask busy 2 &
	busy=$!
	for _ in 1 2; do
		sleep "$BUSY_SECONDS"
		compose kill -s KILL backend
		compose up -d --no-deps backend
		# On a slow machine the next one could come before it is back.
		answers || fail "the server didn't come back after it was killed"
	done
	sleep "$BUSY_SECONDS"
	: >"$DIR-files/enough"
	wait "$busy" || fail "the server answered wrongly while it was busy"
	ask same
	check_log "$TO"
	check_index
	ask same

	if [ "${CHECK_BACK:-1}" = 1 ]; then
		step "Going back to $FROM"
		install_release
		ask same
		step "And to $TO again"
		install_new
		ask same
		check_log "$TO"
	fi
	step "PASSED: $FROM to $TO"
}

here=$(cd "$(dirname "$0")" && pwd)
command -v docker >/dev/null 2>&1 || fail "Docker isn't installed"
source=false
[ ! -f "$here/check_release.py" ] || [ ! -f "$here/../docker-compose.yml" ] || source=true
# What is there already isn't this run's to delete.
[ ! -e "$DIR" ] && [ ! -e "$DIR-files" ] || fail "$DIR or $DIR-files is there already. Look at it, and delete both"
docker info >/dev/null 2>&1 || fail "Docker doesn't answer"
already=$(ours container -a) || fail "Docker doesn't answer"
already=$already$(ours network -q) || fail "Docker doesn't answer"
already=$already$(ours volume -q) || fail "Docker doesn't answer"
[ -z "$already" ] || fail "Docker has containers, networks or volumes of a project named $NAME already. Look at them, and delete them if nobody needs them"
# Ctrl-C ends what runs, and what follows still tidies up.
trap 'echo "Stopped: tidying up" || :' INT TERM HUP
mkdir "$DIR-files"

# Not `|| true` after `tee`: that, too, would let a failed command pass.
set +e
# In a shell of its own, so that what it says is shown and kept, and it is tidied up.
(
	# Not `main || code=$?`: inside that, a failed command would not stop it.
	set +e
	(
		set -e
		main
	)
	code=$?
	# After a failure the assistants may still be at work, and keep this waiting.
	: >"$DIR-files/enough"
	if [ "$code" != 0 ] && [ -f "$DIR/compose.yaml" ]; then
		step "The end of the log"
		compose logs --no-color --timestamps --tail 4000 backend | grep -v '" 20[0-9]' | tail -n 60 || true
		step "The end of the proxy's log"
		compose logs --no-color --timestamps --tail 4000 frontend | grep -v '" 20[0-9] ' | cut -c1-240 | tail -n 60 || true
		step "FAILED, see above"
	fi
	echo "$code" >"$DIR-files/code"
) 2>&1 | tee "$REPORT"
set -e
# No such file when it was stopped.
code=$(cat "$DIR-files/code" 2>/dev/null) || code=130
[ "${CHECK_KEEP:-}" = 1 ] || remove
echo "The report is $REPORT"
exit "$code"
