#!/usr/bin/env bash
# Chief of Staff installer for macOS and Linux (docs/deployment.md#install-on-your-own-machine).
#
#   curl -fsSL https://raw.githubusercontent.com/<owner>/chief-of-staff/main/install.sh \
#     | COS_REPO=https://github.com/<owner>/chief-of-staff bash -s -- --memory ~/juno-memory
#
# or, from a checkout:   ./install.sh --memory ../juno-memory [--https cos.example.com | --tunnel] [--voice]
#
# It needs Docker with Compose v2 and never installs system software itself. It:
#   1. gets the app's source (this checkout, or a clone of COS_REPO into --dir),
#   2. writes app/.env once (a fresh access key and webhook secret; owner-only; never overwritten),
#   3. builds and starts the app (plus Caddy for --https, or Cloudflare Tunnel for --tunnel),
#   4. imports the agent's memory and records the hosting mode.
# Run it again to update: it pulls, rebuilds and restarts, and keeps .env and the data volume.
set -euo pipefail

DIR="${COS_DIR:-$HOME/chief-of-staff}"
MEMORY=""
DOMAIN=""
TUNNEL=0
VOICE=0
DRY=0
YES=0

say() { printf '%s\n' "$*"; }
die() { printf 'install: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY" = 1 ]; then say "+ $*"; else "$@" < /dev/null; fi; }  # never let a command read the script (curl | bash)
usage() { sed -n '2,16p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;;
    --memory) MEMORY="$2"; shift 2 ;;
    --https) DOMAIN="$2"; shift 2 ;;
    --tunnel) TUNNEL=1; shift ;;
    --voice) VOICE=1; shift ;;
    --dry-run) DRY=1; shift ;;
    -y|--yes) YES=1; shift ;;
    -h|--help) usage 0 ;;
    *) die "unknown option $1 (try --help)" ;;
  esac
done
[ -n "$DOMAIN" ] && [ "$TUNNEL" = 1 ] && die "pick one: --https <domain> or --tunnel"

ask() {  # ask "question" default -> answer (reads the terminal even when piped from curl)
  local answer=""
  if [ "$YES" = 1 ] || [ ! -r /dev/tty ]; then printf '%s' "$2"; return; fi
  printf '%s [%s]: ' "$1" "$2" > /dev/tty
  read -r answer < /dev/tty || true
  printf '%s' "${answer:-$2}"
}

# 1. What this machine has
case "$(uname -s)" in
  Darwin|Linux) ;;
  *) die "this installer is for macOS and Linux; on Windows, use WSL2 or docs/deployment.md" ;;
esac
if [ "$DRY" = 0 ]; then
  command -v docker > /dev/null || die "Docker is needed: https://docs.docker.com/get-docker/ (or OrbStack on a Mac)"
  docker compose version > /dev/null 2>&1 || die "Docker Compose v2 is needed (docker compose version)"
  docker info > /dev/null 2>&1 || die "Docker is installed but not running; start it and try again"
fi

# 2. The memory folder
[ -n "$MEMORY" ] || MEMORY="$(ask "Your agent's memory folder (<agent>-memory)" "")"
[ -n "$MEMORY" ] || die "--memory <folder> is needed (docs/memory.md; examples/memory is a starting point)"
[ "$DRY" = 1 ] || [ -f "$MEMORY/memory.json" ] || die "no memory.json in $MEMORY"
MEMORY="$(cd "$MEMORY" 2>/dev/null && pwd || printf '%s' "$MEMORY")"

# 3. The source
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$HERE" ] && [ -f "$HERE/app/docker-compose.yml" ]; then
  SRC="$HERE"
  say "Using this checkout: $SRC"
elif [ -d "$DIR/.git" ]; then
  SRC="$DIR"
  say "Updating $SRC"
  run git -C "$SRC" pull --ff-only
else
  [ -n "${COS_REPO:-}" ] || die "set COS_REPO to the app's git URL (or run ./install.sh from a checkout)"
  SRC="$DIR"
  say "Getting the app into $SRC"
  run git clone --depth 1 "$COS_REPO" "$SRC"
fi
APP="$SRC/app"

# 4. app/.env, once
ENV="$APP/.env"
rand() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }
setkey() {  # setkey KEY VALUE: add or replace one line in .env
  if grep -q "^$1=" "$ENV"; then
    local tmp; tmp="$(mktemp)"
    grep -v "^$1=" "$ENV" > "$tmp"; cat "$tmp" > "$ENV"; rm -f "$tmp"
  fi
  printf '%s=%s\n' "$1" "$2" >> "$ENV"
}
EXTRAS="push"; [ "$VOICE" = 1 ] && EXTRAS="push,voice"
FIRST=0
if [ "$DRY" = 1 ]; then
  say "+ write $ENV (new access key and webhook secret, mode 600) unless it exists"
elif [ ! -f "$ENV" ]; then
  FIRST=1
  umask 077
  cp "$APP/.env.example" "$ENV"
  chmod 600 "$ENV"
  setkey COS_API_TOKEN "$(rand)"
  setkey COS_HOOK_SECRET "$(rand)"
  say "Wrote $ENV with a new access key."
fi
if [ "$DRY" = 0 ]; then
  setkey COS_MEMORY_DIR "$MEMORY"
  setkey COS_EXTRAS "$EXTRAS"
  [ -n "$DOMAIN" ] && setkey COS_DOMAIN "$DOMAIN"
  if [ "$TUNNEL" = 1 ] && ! grep -q '^TUNNEL_TOKEN=.' "$ENV"; then
    TOKEN="${TUNNEL_TOKEN:-$(ask "Cloudflare tunnel token (Zero Trust → Networks → Tunnels)" "")}"
    [ -n "$TOKEN" ] || die "--tunnel needs a tunnel token (TUNNEL_TOKEN=... ./install.sh --tunnel)"
    setkey TUNNEL_TOKEN "$TOKEN"
  fi
  grep -q '^ANTHROPIC_API_KEY=.' "$ENV" || say "Note: add ANTHROPIC_API_KEY to $ENV for the brief and replies."
fi

# 5. Build and start
PROFILES=()
MODE="self-hosted"
URL="http://127.0.0.1:8700"
[ -n "$DOMAIN" ] && { PROFILES=(--profile https); URL="https://$DOMAIN"; }
[ "$TUNNEL" = 1 ] && { PROFILES=(--profile tunnel); MODE="hybrid"; URL=""; }
say "Building and starting (the first build takes a few minutes)…"
run docker compose --project-directory "$APP" -f "$APP/docker-compose.yml" ${PROFILES[@]+"${PROFILES[@]}"} up -d --build

if [ "$DRY" = 0 ]; then
  for _ in $(seq 1 60); do
    curl -fsS http://127.0.0.1:8700/health > /dev/null 2>&1 && break
    sleep 2
  done
  curl -fsS http://127.0.0.1:8700/health > /dev/null 2>&1 || die "the app didn't start; see: docker compose --project-directory $APP logs cos"
fi

# 6. Memory and hosting mode
run docker compose --project-directory "$APP" -f "$APP/docker-compose.yml" exec -T cos cos import --memory /memory
if [ "$DRY" = 0 ]; then
  KEY="$(grep '^COS_API_TOKEN=' "$ENV" | cut -d= -f2-)"
  put() { curl -fsS -X PUT -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
            --data "$2" "http://127.0.0.1:8700/api/settings/$1" > /dev/null; }
  if [ "$FIRST" = 1 ]; then  # on updates, keep whatever was chosen in Settings since
    put hosting "{\"mode\": \"$MODE\"}" || say "Couldn't set the hosting mode; set it in Settings → Advanced."
  fi
  [ -n "$URL" ] && [ -n "$DOMAIN" ] && { put appUrl "\"$URL\"" || true; }
fi

say ""
say "Chief of Staff is running."
OPEN="$URL"
[ -n "$OPEN" ] || OPEN="the tunnel's https address (then set it in Settings → Advanced → Server address)"
say "  Open:        $OPEN"
say "  Sign in:     the access key in $ENV (COS_API_TOKEN)"
say "  Ready?       docker compose --project-directory $APP exec cos cos hosting"
say "  Update:      run this installer again"
