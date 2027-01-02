#!/bin/sh
# Tries out a version of Cerebrum before it is released, on this machine and with its
# Docker: installs the last release, fills it with made-up notes, upgrades it, lets
# eight assistants use it while the server is killed, and goes back to the release.
#
#   curl -fsSL https://raw.githubusercontent.com/piurizza/cerebrum/main/deploy/check_release.sh | sh
#
# It needs Docker and curl, about 2 GB of disk and some ten minutes. It makes an install of
# its own in ~/cerebrum-check, on other ports, and removes it at the end; an install you
# have is never touched. What it found is in ~/cerebrum-check-report.txt.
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
DIR="$HOME/cerebrum-check"
REPORT="$HOME/cerebrum-check-report.txt"
BUSY_SECONDS=40
# Settings of the installer that someone has set for an install of their own.
unset CEREBRUM_VERSION CEREBRUM_COMPOSE_SOURCE CEREBRUM_DATABASE_URL CEREBRUM_BIND_ADDRESS \
	CEREBRUM_TLS_SAN CEREBRUM_SEMANTIC_SEARCH CEREBRUM_PROCESSES COMPOSE_PROFILES
export CEREBRUM_INSTALL_DIR="$DIR" CEREBRUM_PORT=7861 CEREBRUM_HTTPS_PORT=7862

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
	if [ -f "$here/check_release.sh" ]; then
		cp "$here/../$1" "$DIR-files/$2"
	else
		curl -fsSL "https://raw.githubusercontent.com/$REPO/$commit/$1" -o "$DIR-files/$2"
	fi
}

ask() {
	docker run --rm --network cerebrum-check_default --user "$(id -u):$(id -g)" \
		-v "$DIR-files:/check" -v "$DIR/vault:/vault" \
		"$IMAGES-backend:$TO" python -u /check/check_release.py "$@"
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
	if grep -n -i -e "Traceback" -e "damaged" -e " ERROR " -e "CRITICAL" "$DIR-files/log-$1.txt" | head -n 20 | grep .; then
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
		said = sqlite3.connect(index).execute("PRAGMA quick_check").fetchall()
		print("the search index:", said[0][0])
		sys.exit(said != [("ok",)])
	P
	compose up -d
}

remove() {
	[ -f "$DIR/compose.yaml" ] || return 0
	compose down --volumes --remove-orphans >/dev/null 2>&1 || true
}

main() {
	step "This machine"
	docker version --format 'Docker {{.Server.Version}} on {{.Server.Os}}/{{.Server.Arch}}'
	docker info --format '{{.OperatingSystem}}, {{.NCPU}} cores, {{.MemTotal}} bytes of memory'
	uname -srm
	date -u +%Y-%m-%dT%H:%M:%SZ

	step "Getting $TO"
	if [ "${CEREBRUM_SKIP_PULL:-}" != 1 ]; then
		docker pull -q "$IMAGES-backend:$TO"
		docker pull -q "$IMAGES-frontend:$TO"
	fi
	commit=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$IMAGES-backend:$TO")
	echo "$TO is ${commit:-made here}"
	new_file deploy/check_release.py check_release.py
	new_file deploy/install.sh new-install.sh
	new_file docker-compose.yml compose.yaml

	FROM=${CHECK_FROM:-}
	if [ -z "$FROM" ]; then
		FROM=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest")
		FROM=${FROM##*/}
	fi
	curl -fsSL "https://github.com/$REPO/releases/download/$FROM/install.sh" -o "$DIR-files/old-install.sh"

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

	step "Eight assistants for $BUSY_SECONDS seconds, and the server is killed twice"
	ask busy "$BUSY_SECONDS" one &
	busy=$!
	for _ in 1 2; do
		sleep $((BUSY_SECONDS / 4))
		compose kill -s KILL backend
		compose up -d --no-deps backend
	done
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
[ ! -e "$DIR" ] && [ ! -e "$DIR-files" ] || fail "$DIR or $DIR-files is there already, from an earlier run: look at it, then delete both"
mkdir "$DIR-files"

# In a shell of its own, so that what it says is shown and kept, and it is tidied up.
(
	# Not `main || code=$?`: inside that, a failed command would not stop it.
	set +e
	(
		set -e
		main
	)
	code=$?
	if [ "$code" != 0 ] && [ -f "$DIR/compose.yaml" ]; then
		step "The end of the log"
		compose logs --no-color --tail 2000 backend | grep -v '" 20[0-9] ' | tail -n 60 || true
		step "FAILED, see above"
	fi
	echo "$code" >"$DIR-files/code"
) 2>&1 | tee "$REPORT"
code=$(cat "$DIR-files/code")
if [ "${CHECK_KEEP:-}" != 1 ]; then
	remove
	rm -rf "$DIR" "$DIR-files"
fi
echo "The report is $REPORT"
exit "$code"
