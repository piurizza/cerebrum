#!/bin/sh
# check_database.sh <install folder>: the first account, made through the app,
# is in the install's own database, which no other machine can reach.
set -eu
cd "$1"
users=$(docker compose exec -T database psql -U cerebrum -Atc 'SELECT count(*) FROM users')
[ "$users" = 1 ] || { echo "there are $users accounts in the database"; exit 1; }
! docker compose port database 5432 2>/dev/null | grep -qv ":0$" ||
	{ echo "the database's port is open"; exit 1; }
