#!/bin/sh
# Backs up a running install, deletes its database and puts the backup back, as
# website/docs/running/backups.md says. CI runs it on an install to throw away.
#
#   sh deploy/check_restore.sh <install folder>

set -eu

here=$(cd "$(dirname "$0")" && pwd)
cd "$1"
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
docker compose exec -T backend python -m cerebrum.backup >"$archive"
docker compose down --volumes

docker compose run --rm -T backend python -m cerebrum.restore <"$archive"
docker compose up -d
sh "$here/check_database.sh" .

# Not while Cerebrum uses it, and not over accounts by mistake.
refuses() {
	if said=$(docker compose run --rm -T backend python -m cerebrum.restore <"$archive" 2>&1); then
		echo "restored, but should have said: $1" >&2
		exit 1
	fi
	echo "$said"
	echo "$said" | grep -q -e "$1"
}
refuses "Stop it first"
docker compose stop backend
refuses "add --replace"
docker compose run --rm -T backend python -m cerebrum.restore --replace <"$archive"
docker compose up -d
sh "$here/check_database.sh" .
