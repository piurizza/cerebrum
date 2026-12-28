#!/bin/sh
# Cerebrum installer: sets up and starts a Cerebrum server with Docker, with
# no clone and no file editing.
#
#   curl -fsSL https://github.com/piurizza/cerebrum/releases/latest/download/install.sh | sh
#
# Run it again to update: it replaces compose.yaml with its release's copy,
# pulls the images and restarts, and never touches .env or your notes. Until
# a run gets Cerebrum answering, every run shows the first account's invite
# token, so rerunning after a failed first install still shows it.
#
# Optional settings, read from the environment on a fresh install only:
#   CEREBRUM_INSTALL_DIR   where to install (default: ~/cerebrum-server)
#   CEREBRUM_PORT          HTTP port (default: 7811)
#   CEREBRUM_HTTPS_PORT    HTTPS port (default: 7812)
#   CEREBRUM_BIND_ADDRESS  127.0.0.1 = this machine only (default);
#                          0.0.0.0 or a LAN address = phone and other devices
#   CEREBRUM_TLS_SAN       extra HTTPS certificate names, e.g. IP:192.0.2.10
#   CEREBRUM_SEMANTIC_SEARCH  1 = also run the embedder container, so search
#                          finds notes by meaning (needs about 1 GB of memory)
#   CEREBRUM_DATABASE_URL  a PostgreSQL server of your own (16 or newer), such
#                          as postgresql://user:password@host:5432/cerebrum;
#                          without it, one is set up beside Cerebrum
#
# Testing hooks (CI runs the installer against locally built images):
#   CEREBRUM_COMPOSE_SOURCE  copy this local compose file instead of downloading
#   CEREBRUM_SKIP_PULL=1     don't pull images
#   CEREBRUM_VERSION         image tag to pin in a fresh .env

set -eu

# Replaced with the release tag (e.g. v0.3.0) when the release publishes this
# file; left as-is, the installer follows the latest release.
RELEASE_TAG="__CEREBRUM_RELEASE_TAG__"
REPO="piurizza/cerebrum"
HEALTH_TIMEOUT_SECS=120
# Same defaults as docker-compose.yml.
DEFAULT_PORT=7811
DEFAULT_HTTPS_PORT=7812
DEFAULT_BIND_ADDRESS=127.0.0.1

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
fail() {
	printf '\nError: %s\n' "$*" >&2
	exit 1
}

check_not_root() {
	if [ "$(id -u)" -eq 0 ]; then
		fail "don't run the installer as root or with sudo: your notes would end up owned by root. Run it as your own user."
	fi
}

check_tools() {
	command -v docker >/dev/null 2>&1 || fail "Docker isn't installed. Install Docker Desktop (macOS, Windows) or Docker Engine (Linux): https://docs.docker.com/get-docker/"
	if ! docker_info=$(docker info 2>&1); then
		case "$docker_info" in
		*"permission denied"*)
			fail "your user can't talk to Docker yet. On Linux, add yourself to the docker group, then log out and back in:
    sudo usermod -aG docker \"\$USER\"
Being in that group is equivalent to root access on this machine; see https://docs.docker.com/engine/install/linux-postinstall/"
			;;
		*)
			fail "Docker is installed but not running. Start Docker Desktop, or on Linux: sudo systemctl start docker"
			;;
		esac
	fi
	docker compose version >/dev/null 2>&1 || fail "the Docker Compose v2 plugin (docker compose) is missing: https://docs.docker.com/compose/install/"
	check_compose_version
	if command -v curl >/dev/null 2>&1; then
		HTTP_GET="curl -fsSL"
	elif command -v wget >/dev/null 2>&1; then
		HTTP_GET="wget -qO-"
	else
		fail "neither curl nor wget is installed; install one and run the installer again."
	fi
}

# 2.20 leaves the database out without a word, and older ones refuse the file.
check_compose_version() {
	compose_version=$(docker compose version --short)
	numbers=${compose_version#v}
	major=${numbers%%.*}
	minor=${numbers#*.}
	minor=${minor%%[!0-9]*}
	case "$major$minor" in
	"" | *[!0-9]*) return 0 ;; # A build of someone's own: they know.
	esac
	if [ "$major" -lt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -lt 21 ]; }; then
		fail "Docker Compose $compose_version is too old: Cerebrum needs 2.21 or newer. Update Docker Desktop, or on Linux the docker-compose-plugin package: https://docs.docker.com/compose/install/
Nothing was changed."
	fi
}

random_hex() {
	if command -v openssl >/dev/null 2>&1; then
		openssl rand -hex 32
	else
		od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
	fi
}

# Value of KEY in .env, or empty. Last assignment wins, like Compose.
env_value() {
	sed -n "s/^$1=//p" .env | tail -n 1
}

compose_default_version() {
	sed -n 's/.*CEREBRUM_VERSION:-\([^}]*\)}.*/\1/p' "$1" 2>/dev/null | head -n 1
}

fetch_compose_file() {
	if [ -n "${CEREBRUM_COMPOSE_SOURCE:-}" ]; then
		cp "$CEREBRUM_COMPOSE_SOURCE" compose.yaml.tmp
	else
		if [ "$RELEASE_TAG" = "__CEREBRUM_RELEASE_TAG__" ]; then
			url="https://github.com/$REPO/releases/latest/download/compose.yaml"
		else
			url="https://github.com/$REPO/releases/download/$RELEASE_TAG/compose.yaml"
		fi
		$HTTP_GET "$url" >compose.yaml.tmp || fail "couldn't download $url"
	fi
	mv compose.yaml.tmp compose.yaml
}

# The database's settings, for .env.
database_env() {
	if [ -n "${CEREBRUM_DATABASE_URL:-}" ]; then
		# In quotes, or Compose would read a $ in it as a variable.
		say "CEREBRUM_DATABASE_URL='$CEREBRUM_DATABASE_URL'"
	else
		say "CEREBRUM_DATABASE_PASSWORD=$(random_hex)"
	fi
}

check_database_url() {
	case "${CEREBRUM_DATABASE_URL:-}" in
	*"'"*) fail "CEREBRUM_DATABASE_URL has a ' in it, which .env can't hold. Write it as %27." ;;
	"" | postgresql://* | postgres://*) ;;
	*) fail "CEREBRUM_DATABASE_URL must be like postgresql://user:password@host:5432/cerebrum" ;;
	esac
}

# The database keeps the password it was made with, and .env can have another:
# one that was lost, or was put back from before 1.0, or a run that was cut off
# here. So every run sets it, as Compose reads it from .env. Inside the
# container no password is asked for.
give_database_the_password() {
	if [ -n "$(env_value CEREBRUM_DATABASE_URL)" ]; then
		return 0
	fi
	docker compose up -d --wait database || fail_with_logs "The database didn't start." database
	docker compose exec -T database psql -q -v ON_ERROR_STOP=1 -U cerebrum >/dev/null <<-'EOF'
		\getenv password POSTGRES_PASSWORD
		SET log_statement = 'none';
		ALTER USER cerebrum PASSWORD :'password';
	EOF
}

write_env() {
	jwt_secret=$(random_hex)
	setup_token=$(random_hex)
	# Only the owner may read it: the JWT secret signs every login.
	(
		umask 077
		{
			say "# Written by the Cerebrum installer on $(date -u +%Y-%m-%d). Keep it private:"
			say "# AUTH_JWT_SECRET signs every login. See .env.example in the repo for all settings."
			say "AUTH_JWT_SECRET=$jwt_secret"
			say "AUTH_SETUP_TOKEN=$setup_token"
			database_env
			say "CEREBRUM_UID=$(id -u)"
			say "CEREBRUM_GID=$(id -g)"
			say "CEREBRUM_PORT=${CEREBRUM_PORT:-$DEFAULT_PORT}"
			say "CEREBRUM_HTTPS_PORT=${CEREBRUM_HTTPS_PORT:-$DEFAULT_HTTPS_PORT}"
			say "CEREBRUM_BIND_ADDRESS=${CEREBRUM_BIND_ADDRESS:-$DEFAULT_BIND_ADDRESS}"
			say "CEREBRUM_TLS_SAN=${CEREBRUM_TLS_SAN:-}"
			if [ "$own_data_folder" = true ]; then
				say "# Kept out of the notes folder, so that it can be synced or shared."
				say "CEREBRUM_INDEX_PATH=/data/cerebrum/index.sqlite3"
				say "CEREBRUM_AUTH_DB_PATH=/data/cerebrum/auth.sqlite3"
			fi
			if [ "$(uname -s)" = "Darwin" ]; then
				# Docker Desktop's file sharing doesn't deliver change events
				# reliably, so notes edited outside Cerebrum need polling.
				say "WATCHFILES_FORCE_POLLING=1"
			fi
			if [ -n "${CEREBRUM_VERSION:-}" ]; then
				say "CEREBRUM_VERSION=$CEREBRUM_VERSION"
			fi
			if [ "${CEREBRUM_SEMANTIC_SEARCH:-}" = "1" ]; then
				# The embedder is a compose profile; the backend reaches it by
				# its service name on the compose network.
				say "COMPOSE_PROFILES=semantic"
				say "CEREBRUM_EMBEDDINGS_URL=http://embedder:8000"
			fi
		} >.env.tmp
		mkdir -p vault
		if [ "$own_data_folder" = true ]; then
			mkdir -p data
			[ -n "$override" ] || write_override
		fi
	)
	mv .env.tmp .env
}

# Whether a fresh install keeps its accounts and search index in a folder of
# their own, in `own_data_folder`. Accounts that are there already, in either
# place, are used: .env was lost, or a backup put back. An override file someone
# has is left as it is, so without the mount the folder can't be used.
choose_data_folder() {
	own_data_folder=true
	override=""
	mounted=false
	for file in compose.override.yaml compose.override.yml \
		docker-compose.override.yaml docker-compose.override.yml; do
		if [ -e "$file" ]; then
			override=$file
			if grep -q '^[^#]*:/data/cerebrum' "$file"; then
				mounted=true
			fi
		fi
	done
	if [ -e data/auth.sqlite3 ]; then
		if [ -e vault/.cerebrum/auth.sqlite3 ]; then
			fail "there are accounts in both data/auth.sqlite3 and vault/.cerebrum/auth.sqlite3 in $INSTALL_DIR, and no .env to say which are in use. Move the older one somewhere else, with its -wal and -shm files, and run the installer again."
		fi
		if [ -n "$override" ] && [ "$mounted" = false ]; then
			fail "there are accounts in $INSTALL_DIR/data, but $override doesn't mount that folder. Under services, backend, volumes, add this line and run the installer again:
    - ./data:/data/cerebrum"
		fi
	elif [ -e vault/.cerebrum/auth.sqlite3 ]; then
		own_data_folder=false
	elif [ -n "$override" ] && [ "$mounted" = false ]; then
		own_data_folder=false
	fi
}

# In a file of its own: compose.yaml is replaced by every update, and a mount
# there would make Docker create the folder, as root, on older installs.
write_override() {
	cat >compose.override.yaml <<-EOF
		# Written by the Cerebrum installer. Yours to add to: updates leave this
		# file alone.
		services:
		  backend:
		    volumes:
		      - \${CEREBRUM_DATA_HOST_PATH:-./data}:/data/cerebrum
	EOF
}

port_in_use() {
	command -v nc >/dev/null 2>&1 || return 1
	nc -z "$1" "$2" >/dev/null 2>&1
}

probe_host() {
	case "$1" in
	"" | 0.0.0.0) say 127.0.0.1 ;;
	*) say "$1" ;;
	esac
}

# Fresh install: check the ports it is about to write, before writing
# anything, so a conflict is fixed by rerunning with another port.
check_fresh_ports_free() {
	host=$(probe_host "${CEREBRUM_BIND_ADDRESS:-$DEFAULT_BIND_ADDRESS}")
	for port in "${CEREBRUM_PORT:-$DEFAULT_PORT}" "${CEREBRUM_HTTPS_PORT:-$DEFAULT_HTTPS_PORT}"; do
		if port_in_use "$host" "$port"; then
			fail "port $port is already in use by another program. Run the installer again with two free ports, for example:
    CEREBRUM_PORT=7821 CEREBRUM_HTTPS_PORT=7822 sh install.sh"
		fi
	done
}

# Existing install: its own running stack holds the ports, which is fine.
check_existing_ports_free() {
	if [ -n "$(docker compose ps -q 2>/dev/null)" ]; then
		return 0
	fi
	for var in CEREBRUM_PORT CEREBRUM_HTTPS_PORT; do
		port=$(env_value "$var")
		if port_in_use "$PROBE_HOST" "$port"; then
			fail "port $port is already in use by another program. Choose a free one in $INSTALL_DIR/.env ($var=...) and run the installer again."
		fi
	done
}

fail_with_logs() {
	say ""
	say "Last log lines:"
	docker compose logs --no-color --tail 20 "${2:-backend}" || true
	token_hint=""
	if [ "$installed" = false ]; then
		token_hint=" The invite token is saved in $INSTALL_DIR/.env (AUTH_SETUP_TOKEN) and will be shown again after a successful run."
	fi
	fail "$1 Your install is in $INSTALL_DIR; fix the problem above, then run the installer again.$token_hint"
}

start_stack() {
	# `up` itself fails when the backend never turns healthy (the frontend
	# waits for it), so its failure needs the logs as much as a timeout does.
	if ! docker compose up -d --remove-orphans; then
		fail_with_logs "Cerebrum didn't start."
	fi
}

wait_until_healthy() {
	url="http://$PROBE_HOST:$(env_value CEREBRUM_PORT)/api/health"
	elapsed=0
	while [ "$elapsed" -lt "$HEALTH_TIMEOUT_SECS" ]; do
		if $HTTP_GET "$url" >/dev/null 2>&1; then
			return 0
		fi
		sleep 3
		elapsed=$((elapsed + 3))
	done
	fail_with_logs "Cerebrum didn't answer on $url within $HEALTH_TIMEOUT_SECS seconds."
}

# "0.3.0", or "0.3.0 (pinned)" when .env pins a version; empty for "latest".
version_label() {
	pinned=$(env_value CEREBRUM_VERSION)
	if [ -n "$pinned" ]; then
		say "$pinned (pinned in .env)"
	elif [ "$1" != "latest" ]; then
		say "$1"
	fi
}

main() {
	check_not_root
	check_tools

	# Docker Compose names the project after this folder, so each install is
	# its own project: two installs, or an install next to a source checkout
	# (usually a folder named cerebrum), never control each other's containers.
	INSTALL_DIR=${CEREBRUM_INSTALL_DIR:-$HOME/cerebrum-server}
	if [ -d "$INSTALL_DIR/.git" ] || [ -f "$INSTALL_DIR/docker-compose.build.yml" ]; then
		fail "$INSTALL_DIR is a copy of the Cerebrum source code. Install somewhere else, e.g.: CEREBRUM_INSTALL_DIR=\$HOME/cerebrum-notes sh install.sh"
	fi
	mkdir -p "$INSTALL_DIR"
	cd "$INSTALL_DIR"

	fresh=false
	[ -f .env ] || fresh=true
	# Written once a run gets Cerebrum answering: until then the invite token
	# has never been shown, so every run shows it.
	installed=false
	[ -f .installed ] && installed=true
	check_database_url
	if [ "$fresh" = true ]; then
		check_fresh_ports_free
	fi
	previous=$(compose_default_version compose.yaml)
	if [ "$fresh" = true ]; then
		choose_data_folder
	fi

	step "Downloading the Cerebrum configuration"
	fetch_compose_file
	current=$(compose_default_version compose.yaml)

	if [ "$fresh" = true ]; then
		step "Creating secrets and the notes folder in $INSTALL_DIR"
		write_env
		# New secrets mean a new invite token, which has never been shown.
		rm -f .installed
		installed=false
	elif [ -z "$(env_value CEREBRUM_DATABASE_URL)$(env_value CEREBRUM_DATABASE_PASSWORD)" ]; then
		# An install from before 1.0.
		{
			say ""
			database_env
		} >>.env
	fi

	# Compose prefers shell variables over .env, while this script reads only
	# .env: without these the stack could bind a port the health check never
	# probes. A fresh .env has already taken the settings above. This includes
	# every setting an admin can also change in the app (and CEREBRUM_VAULTS,
	# which carries them per vault): a variable left in the shell would lock
	# that field in the app without .env saying so.
	unset CEREBRUM_DATABASE_URL CEREBRUM_DATABASE_PASSWORD CEREBRUM_VERSION CEREBRUM_UID CEREBRUM_GID AUTH_JWT_SECRET AUTH_SETUP_TOKEN \
		WATCHFILES_FORCE_POLLING WATCHER_POLL_INTERVAL_MS CEREBRUM_DAILY_NOTE_FOLDER VITE_DAILY_NOTE_FOLDER \
		CEREBRUM_TEMPLATES_FOLDER VITE_TEMPLATES_FOLDER CEREBRUM_VAULT_HOST_PATH \
		CEREBRUM_DATA_HOST_PATH CEREBRUM_INDEX_PATH CEREBRUM_AUTH_DB_PATH \
		CEREBRUM_TLS_SAN CEREBRUM_BIND_ADDRESS CEREBRUM_PORT CEREBRUM_HTTPS_PORT \
		CEREBRUM_LINK_FORMAT CEREBRUM_HOME_NOTE CEREBRUM_TIMEZONE \
		CEREBRUM_DAILY_HEADING \
		CEREBRUM_ACTIVITY_LOG CEREBRUM_ACTIVITY_RETENTION_DAYS \
		CEREBRUM_TRASH_RETENTION_DAYS CEREBRUM_TOKEN_MAX_DAYS \
		CEREBRUM_MAIN_VAULT_ACCESS CEREBRUM_ADMINS_USE_EVERY_VAULT \
		CEREBRUM_VAULTS CEREBRUM_ALLOW_REMOTE_IMAGES \
		COMPOSE_PROFILES CEREBRUM_EMBEDDINGS_URL

	PROBE_HOST=$(probe_host "$(env_value CEREBRUM_BIND_ADDRESS)")
	if [ "$fresh" = false ]; then
		check_existing_ports_free
	fi

	if [ "${CEREBRUM_SKIP_PULL:-}" != "1" ]; then
		step "Downloading the Cerebrum images (the first time takes a few minutes)"
		docker compose pull
	fi

	step "Starting Cerebrum"
	give_database_the_password
	start_stack

	step "Waiting for Cerebrum to answer"
	wait_until_healthy

	url_host=$PROBE_HOST
	[ "$url_host" != 127.0.0.1 ] || url_host=localhost
	url="http://$url_host:$(env_value CEREBRUM_PORT)"
	label=$(version_label "${current:-latest}")
	say ""
	if [ "$installed" = false ]; then
		say "Cerebrum ${label:+$label }is running at $url"
		say ""
		say "Open it, choose Register, and paste this as the Invite token:"
		say "    $(env_value AUTH_SETUP_TOKEN)"
		say "The token only works for the first account, so create yours now."
		say ""
		say "To use Cerebrum from your phone or other computers, see"
		say "https://piurizza.github.io/cerebrum/running/https/"
	elif [ -z "$(env_value CEREBRUM_VERSION)" ] && [ -n "$previous" ] && [ "$previous" != "$current" ]; then
		say "Cerebrum updated from $previous to $current and running at $url"
	else
		say "Cerebrum ${label:+$label }restarted and running at $url"
	fi
	: >.installed
}

main "$@"
