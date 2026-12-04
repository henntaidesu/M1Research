#!/bin/bash
# ===========================================================================
#  start_relay.sh - macOS / Linux version of start_relay.bat (laptop RELAY mode)
#
#  Starts ONLY the web frontend (Vite, port 9500). No local backend: /api and /health
#  are proxied to the server web, so the data path is
#      headset (USB, adb reverse tcp:9500) - this Mac :9500 - server web :9500 - backend
#  Then, in another Terminal tab, keep the headset guard running for the whole session:
#      node tools/quest_mac.mjs up
#
#  Usage:   bash start_relay.sh [target]
#  Target (first match wins):
#      1. first argument          bash start_relay.sh http://nas.makurochan.com:9500
#      2. conf.ini  [relay] target = http://...
#      3. BackendConfig.ServerUrl (http://nas.makurochan.com:9500)
#
#  Written for the bash 3.2 that ships with macOS. Keep LF line endings (.gitattributes).
# ===========================================================================
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WEBSITE_DIR="$SCRIPT_DIR/CoreCode/frontend"
CONF_INI="$SCRIPT_DIR/conf.ini"
BACKEND_CONFIG="$SCRIPT_DIR/QuestProScene/webFaceEmotionRec2/Assets/Scripts/BackendConfig.cs"
WEB_PORT=9500

if [ -t 1 ]; then
    C_OK=$'\033[32m'; C_WARN=$'\033[33m'; C_ERR=$'\033[31m'; C_DIM=$'\033[90m'; C_T=$'\033[36m'; C_0=$'\033[0m'
else
    C_OK=''; C_WARN=''; C_ERR=''; C_DIM=''; C_T=''; C_0=''
fi
ok()   { echo "${C_OK}[OK]    $*${C_0}"; }
warn() { echo "${C_WARN}[WARN]  $*${C_0}"; }
err()  { echo "${C_ERR}[ERROR] $*${C_0}"; }
dim()  { echo "${C_DIM}        $*${C_0}"; }

# Homebrew / nodejs.org installers put node here; a Terminal opened by Finder may not have them in PATH
for d in /opt/homebrew/bin /usr/local/bin; do
    case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
done
export PATH

# ===================== server address the headset app expects =====================
SERVER_URL=""
if [ -f "$BACKEND_CONFIG" ]; then
    SERVER_URL="$(sed -n 's/.*const string ServerUrl[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$BACKEND_CONFIG" | head -1)"
fi
[ -n "$SERVER_URL" ] || SERVER_URL="http://nas.makurochan.com:9500"
SERVER_URL="${SERVER_URL%/}"

# ===================== relay target =====================
TARGET=""
TARGET_SRC=""
if [ $# -ge 1 ] && [ -n "$1" ]; then
    TARGET="$1"; TARGET_SRC="command line"
fi
# conf.ini holds secrets: only the [relay] target value is read, nothing else is printed
if [ -z "$TARGET" ] && [ -f "$CONF_INI" ]; then
    TARGET="$(awk '
        { line=$0; sub(/^[ \t]+/, "", line); sub(/[ \t\r]+$/, "", line) }
        line ~ /^\[.+\]$/ { s=tolower(substr(line, 2, length(line)-2)); gsub(/^[ \t]+|[ \t]+$/, "", s); next }
        s == "relay" && line ~ /^target[ \t]*[=:]/ { sub(/^target[ \t]*[=:][ \t]*/, "", line); split(line, a, /[ \t]/); print a[1]; exit }
    ' "$CONF_INI" 2>/dev/null)"
    [ -n "$TARGET" ] && TARGET_SRC="conf.ini [relay] target"
fi
if [ -z "$TARGET" ]; then
    TARGET="$SERVER_URL"; TARGET_SRC="default (BackendConfig.ServerUrl)"
fi
TARGET="${TARGET%/}"
case "$TARGET" in
    http://*|https://*) ;;
    *) err "Relay target must start with http:// or https:// : $TARGET   [from $TARGET_SRC]"; exit 2 ;;
esac
TARGET_HOST="$(printf '%s' "$TARGET" | sed -E 's#^https?://##; s#/.*$##; s#:[0-9]+$##')"
case "$TARGET_HOST" in
    localhost|127.*|\[::1\]|::1)
        err "Relay target $TARGET is this machine. Relay mode must point at the server web (e.g. $SERVER_URL)."
        exit 2 ;;
esac

echo "${C_T}===========================================================================${C_0}"
echo "${C_T} M1 RELAY (macOS) - web only, no local backend${C_0}"
echo "${C_T} /api and /health on this Mac are proxied to: $TARGET   [from $TARGET_SRC]${C_0}"
echo "${C_T}===========================================================================${C_0}"
if [ "$TARGET" != "$SERVER_URL" ]; then
    warn "The relay target is not the headset's built-in server $SERVER_URL."
    dim  "Formal collection must relay to that server, or the session's data goes to another backend."
    dim  "The in-VR connection panel will refuse this Mac; quest_mac.mjs doctor reports it."
fi

# ===================== Node.js =====================
if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
    err "Node.js 18+ not found. Install it:  brew install node   (or the LTS .pkg from https://nodejs.org)"
    exit 1
fi
NODE_MAJOR="$(node -p "process.versions.node.split('.')[0]" 2>/dev/null)"
case "$NODE_MAJOR" in ''|*[!0-9]*) NODE_MAJOR=0 ;; esac
if [ "$NODE_MAJOR" -lt 18 ]; then
    err "Node.js $(node --version 2>/dev/null) is too old: Vite needs 18+.  brew upgrade node"
    exit 1
fi

# ===================== frontend deps =====================
# node_modules copied from Windows has only the win32 esbuild binary: vite then dies at start-up.
# Check that esbuild really runs on this platform, not just that node_modules exists.
deps_ok() {
    [ -f "$WEBSITE_DIR/node_modules/vite/package.json" ] || return 1
    (cd "$WEBSITE_DIR" && node -e "const p=require.resolve('esbuild',{paths:[require.resolve('vite')]});require(p).transformSync('let a=1')") >/dev/null 2>&1
}
npm_install() {
    # npm ci starts from a clean node_modules (needed when it came from Windows); plain install if there is no lockfile
    if [ -f "$WEBSITE_DIR/package-lock.json" ]; then (cd "$WEBSITE_DIR" && npm ci "$@"); else (cd "$WEBSITE_DIR" && npm install "$@"); fi
}
if ! deps_ok; then
    if [ -d "$WEBSITE_DIR/node_modules" ]; then
        echo "Frontend dependencies are missing or built for another OS (copied from Windows?) - reinstalling ..."
    else
        echo "Installing frontend dependencies ..."
    fi
    if ! npm_install; then
        echo "npm failed, retrying with the npmmirror registry ..."
        npm_install --registry=https://registry.npmmirror.com
    fi
    if ! deps_ok; then
        err "Frontend dependencies could not be installed. Check the network and run this again."
        exit 1
    fi
    ok "Frontend dependencies installed for $(uname -s) $(uname -m)."
fi

# ===================== port 9500 =====================
port_pids() {
    if command -v lsof >/dev/null 2>&1; then
        lsof -nP -iTCP:"$WEB_PORT" -sTCP:LISTEN -t 2>/dev/null | sort -u
    fi
}
PIDS="$(port_pids)"
if [ -n "$PIDS" ]; then
    CUR="$(curl -s --noproxy '*' --max-time 3 "http://127.0.0.1:$WEB_PORT/m1web.json" 2>/dev/null)"
    case "$CUR" in
        *'"relay":true'*)
            CUR_T="$(printf '%s' "$CUR" | sed -n 's/.*"target":"\([^"]*\)".*/\1/p')"
            echo "Port $WEB_PORT already has an M1 relay running (target $CUR_T)."
            ;;
        *) echo "Port $WEB_PORT is already in use:" ;;
    esac
    for p in $PIDS; do ps -o pid=,command= -p "$p" 2>/dev/null | cut -c1-160; done
    printf "End that process and continue? [y/N] (N after 15 s) "
    ANS=""
    read -t 15 -r ANS || true
    echo
    case "$ANS" in
        y|Y|yes|YES)
            for p in $PIDS; do kill "$p" 2>/dev/null; done
            sleep 1
            if [ -n "$(port_pids)" ]; then
                for p in $(port_pids); do kill -9 "$p" 2>/dev/null; done
                sleep 1
            fi
            if [ -n "$(port_pids)" ]; then err "Port $WEB_PORT is still in use."; exit 1; fi
            ;;
        *) echo "Cancelled: close the program using port $WEB_PORT first."; exit 1 ;;
    esac
fi

# ===================== server check =====================
echo
echo "Checking the server ..."
# DNS: what this Mac resolves (the relay uses the same resolver) vs. a public resolver.
# A stale cache after the server's IP changed looks exactly like "the server is down".
DNS_OUT="$(node -e '
const dns = require("dns"); const host = process.argv[1];
const sys = new Promise(r => dns.lookup(host, { all: true, family: 4 }, (e, a) => r(e ? [] : a.map(x => x.address))));
const pub = new Promise(r => { const R = new dns.promises.Resolver({ timeout: 2500, tries: 1 }); R.setServers(["1.1.1.1", "8.8.8.8"]);
  R.resolve4(host).then(a => r(a), () => r([])); });
Promise.all([sys, pub]).then(([s, p]) => { console.log("SYS=" + s.join(",")); console.log("PUB=" + p.join(",")); });
' "$TARGET_HOST" 2>/dev/null)"
DNS_SYS="$(printf '%s\n' "$DNS_OUT" | sed -n 's/^SYS=//p')"
DNS_PUB="$(printf '%s\n' "$DNS_OUT" | sed -n 's/^PUB=//p')"
IS_IP=0
case "$TARGET_HOST" in *[!0-9.]*) ;; *) IS_IP=1 ;; esac
if [ "$IS_IP" = 1 ]; then
    :
elif [ -z "$DNS_SYS" ]; then
    err "$TARGET_HOST does not resolve on this Mac (public DNS says: ${DNS_PUB:-no answer})."
else
    MATCH=0
    if [ -z "$DNS_PUB" ]; then
        MATCH=1
    else
        for a in $(printf '%s' "$DNS_SYS" | tr ',' ' '); do
            case ",$DNS_PUB," in *",$a,"*) MATCH=1 ;; esac
        done
    fi
    if [ "$MATCH" = 1 ]; then
        ok "$TARGET_HOST -> $DNS_SYS"
    else
        warn "$TARGET_HOST resolves to $DNS_SYS on this Mac, but public DNS says $DNS_PUB."
        dim  "The server's IP changed and this Mac (or the venue router) still caches the old one. Flush it:"
        dim  "    sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder"
        dim  "then run this script again. If it persists, the venue's DNS server is caching it: wait or change DNS."
    fi
fi
TMP_HC="$(mktemp -t m1relay_hc.XXXXXX)"
TMP_AU="$(mktemp -t m1relay_au.XXXXXX)"
HC_CODE="$(curl -s -o "$TMP_HC" -w '%{http_code}' --noproxy '*' --connect-timeout 5 --max-time 10 "$TARGET/health" 2>/dev/null)"
[ -n "$HC_CODE" ] || HC_CODE=000
if [ "$HC_CODE" = 200 ]; then
    if grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' "$TMP_HC"; then
        ok "$TARGET/health - HTTP 200, server web and backend are reachable."
    else
        warn "$TARGET/health answered HTTP 200, but not with the backend's status ok. Is the target really the M1 server web?"
    fi
else
    if [ "$HC_CODE" = 000 ]; then
        err "$TARGET/health - no connection. Check the venue network (outbound port ${TARGET##*:} may be blocked) / the server address / DNS above."
    else
        err "$TARGET/health - HTTP $HC_CODE. The server web answered, but its backend did not."
    fi
    dim "The relay starts anyway; the headset gets errors until the server is reachable."
fi
AUTH_CODE="$(curl -s -o "$TMP_AU" -w '%{http_code}' --noproxy '*' --connect-timeout 5 --max-time 10 "$TARGET/api/auth/status" 2>/dev/null)"
[ -n "$AUTH_CODE" ] || AUTH_CODE=000
if [ "$AUTH_CODE" = 200 ]; then
    if grep -Eq '"required"[[:space:]]*:[[:space:]]*true' "$TMP_AU"; then
        ok "Server login is enabled. Log in on this Mac at http://localhost:$WEB_PORT"
    else
        warn "The server has NO login password: anyone who can reach port 9500 can see subject data."
        dim  "For external venues set conf.ini [auth] password ON THE SERVER first."
    fi
elif [ "$HC_CODE" != 000 ]; then
    warn "Could not read $TARGET/api/auth/status - HTTP $AUTH_CODE. Make sure a login password is set on the server."
fi
rm -f "$TMP_HC" "$TMP_AU"

# ===================== reminders =====================
echo
echo "Notes:"
echo " * The headset connects over USB only. Plug it into this Mac, then in ANOTHER Terminal tab run"
echo "   and keep open for the whole session:"
echo "       cd \"$SCRIPT_DIR\" && node tools/quest_mac.mjs up"
echo "   It builds the adb tunnel, starts the app, rebuilds the tunnel when it drops and restarts a crashed app."
echo " * Headset view: http://localhost:$WEB_PORT/m1view/stream on this Mac (also forwarded to the server web)."
echo " * Operator page on this Mac: http://localhost:$WEB_PORT  - log in there, same as on the server."
echo " * This window keeps the Mac from idle-sleeping (caffeinate). Closing the LID still sleeps it."
echo " * Keep this window open during the session. Ctrl+C stops the relay."
echo

# ===================== start =====================
printf '\033]0;M1 RELAY - web %s to %s\007' "$WEB_PORT" "$TARGET"
export VITE_API_PROXY_TARGET="$TARGET"
export M1_RELAY=1
unset VITE_LAN_BEACON
cd "$WEBSITE_DIR" || exit 1
if command -v caffeinate >/dev/null 2>&1; then
    exec caffeinate -i -s npm run dev
fi
exec npm run dev
