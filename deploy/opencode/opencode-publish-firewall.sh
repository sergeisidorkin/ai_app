#!/usr/bin/env bash
# Explicit outbound filter for personal-console publish traffic.
# Isolation does not depend on missing IP masquerade.
set -euo pipefail

PUBLISH_NETWORK="${OPENCODE_PUBLISH_NETWORK:-opencode-publish}"
PUBLISH_BRIDGE="${OPENCODE_PUBLISH_BRIDGE:-br-opencode-pub}"
FWD_CHAIN="OPENCODE-PUB-FWD"
IN_CHAIN="OPENCODE-PUB-IN"

log() { printf '%s\n' "$*" >&2; }
fail() { log "$*"; exit 1; }

command -v iptables >/dev/null 2>&1 || fail "iptables is required"
command -v docker >/dev/null 2>&1 || fail "docker is required"

valid_user_id() {
  [[ "${1:-}" =~ ^[1-9][0-9]*$ ]] || fail "user_id must be a positive integer"
}

publish_ip_for_user() {
  local user_id="$1"
  docker inspect -f "{{(index .NetworkSettings.Networks \"$PUBLISH_NETWORK\").IPAddress}}" "opencode-u-${user_id}" 2>/dev/null || true
}

valid_publish_ip() {
  [[ "${1:-}" =~ ^172\.30\.240\.([0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-4][0-9]|25[0-4])$ ]]
}

comment_for_user() {
  printf 'opencode-u-%s-inet\n' "$1"
}

delete_commented_rules() {
  local ipt="$1"
  local table="$2"
  local chain="$3"
  local comment="$4"
  local line
  while "$ipt" -t "$table" -S "$chain" 2>/dev/null | grep -F -- "$comment" >/dev/null; do
    line="$("$ipt" -t "$table" -S "$chain" | grep -F -- "$comment" | head -n 1)"
    [[ -n "$line" ]] || break
    # shellcheck disable=SC2086
    "$ipt" -t "$table" ${line/-A/-D} >/dev/null 2>&1 || break
  done
}

apply_user_internet() {
  local user_id="$1"
  local wanted="$2"
  local comment ip
  valid_user_id "$user_id"
  [[ "$wanted" == "on" || "$wanted" == "off" ]] || fail "internet flag must be on or off"
  comment="$(comment_for_user "$user_id")"
  delete_commented_rules iptables filter OPENCODE-PUB-FWD "$comment"
  delete_commented_rules iptables nat POSTROUTING "$comment"
  delete_commented_rules ip6tables filter OPENCODE-PUB-FWD "$comment"
  if [[ "$wanted" != "on" ]]; then
    return 0
  fi
  ip="$(publish_ip_for_user "$user_id")"
  if ! valid_publish_ip "$ip"; then
    log "console $user_id has no publish address"
    return 1
  fi
  # Allow this console to start forwarded connections, then SNAT them.
  # Other consoles stay on the default DROP. Service DSH is untouched.
  iptables -I OPENCODE-PUB-FWD 2 -s "$ip" -m comment --comment "$comment" -j RETURN
  iptables -t nat -I POSTROUTING 1 -s "$ip" -m comment --comment "$comment" -j MASQUERADE
}

reapply_enabled_consoles() {
  local runtime user_id flag
  shopt -s nullglob
  for runtime in "${OPENCODE_ROOT:-/opt/opencode}"/users/u-*/runtime.env; do
    user_id="$(basename "$(dirname "$runtime")")"
    user_id="${user_id#u-}"
    [[ "$user_id" =~ ^[1-9][0-9]*$ ]] || continue
    flag=""
    if [[ -f "$runtime" ]]; then
      flag="$(awk -F= '$1=="OPENCODE_INTERNET"{print $2}' "$runtime" | tail -n 1)"
    fi
    if [[ "$flag" == "1" ]]; then
      # A reaped console keeps OPENCODE_INTERNET=1 after its container is gone.
      # Skip that restore and drop leftover source-IP exceptions so a later
      # console cannot inherit the released address. `fail`/`exit` is not used
      # here: one missing container must not abort the rest of the loop.
      if ! apply_user_internet "$user_id" on; then
        log "skipping internet restore for stopped console $user_id"
        apply_user_internet "$user_id" off || true
      fi
    else
      apply_user_internet "$user_id" off || true
    fi
  done
}

if [[ "${1:-}" == "apply-user" ]]; then
  [[ "$(id -u)" -eq 0 ]] || fail "opencode-publish-firewall.sh must run as root"
  [[ $# -eq 3 ]] || fail "usage: opencode-publish-firewall.sh apply-user <user_id> <on|off>"
  docker network inspect "$PUBLISH_NETWORK" >/dev/null 2>&1 \
    || fail "docker network $PUBLISH_NETWORK is missing"
  if ! apply_user_internet "$2" "$3"; then
    exit 1
  fi
  exit 0
fi

[[ "$(id -u)" -eq 0 ]] || fail "opencode-publish-firewall.sh must run as root"

docker network inspect "$PUBLISH_NETWORK" >/dev/null 2>&1 \
  || fail "docker network $PUBLISH_NETWORK is missing"
[[ "$(docker network inspect -f '{{.Internal}}' "$PUBLISH_NETWORK")" == "false" ]] \
  || fail "docker network $PUBLISH_NETWORK must not be internal"
bridge_name="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$PUBLISH_NETWORK")"
[[ "$bridge_name" == "$PUBLISH_BRIDGE" ]] \
  || fail "docker network $PUBLISH_NETWORK must use bridge $PUBLISH_BRIDGE"

ensure_chain() {
  local ipt="$1"
  local chain="$2"
  "$ipt" -nL "$chain" >/dev/null 2>&1 || "$ipt" -N "$chain"
}

ensure_jump() {
  local ipt="$1"
  shift
  "$ipt" -C "$@" >/dev/null 2>&1 || "$ipt" -I "$@"
}

install_family() {
  local ipt="$1"
  command -v "$ipt" >/dev/null 2>&1 || return 0

  # Docker creates DOCKER-USER; create it early so rules can land before dockerd.
  "$ipt" -nL DOCKER-USER >/dev/null 2>&1 || "$ipt" -N DOCKER-USER

  ensure_chain "$ipt" "$FWD_CHAIN"
  "$ipt" -F "$FWD_CHAIN"
  # Replies for published-port and other host-initiated flows.
  "$ipt" -A "$FWD_CHAIN" -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
  # Host loopback publish is local delivery, not a new forward into the bridge.
  "$ipt" -A "$FWD_CHAIN" -j DROP

  ensure_chain "$ipt" "$IN_CHAIN"
  "$ipt" -F "$IN_CHAIN"
  # Replies to host connections, including docker-proxy / published ports.
  "$ipt" -A "$IN_CHAIN" -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
  # MCP OAuth discovery uses the public issuer on host nginx :443.
  # RFC 8414 requires that issuer to match the metadata URL, so the console
  # must reach host TLS. Internet forward stays dropped.
  "$ipt" -A "$IN_CHAIN" -p tcp --dport 443 -j RETURN
  # Consoles must not start connections to other host services.
  "$ipt" -A "$IN_CHAIN" -j DROP

  ensure_jump "$ipt" DOCKER-USER -i "$PUBLISH_BRIDGE" -j "$FWD_CHAIN"
  ensure_jump "$ipt" DOCKER-USER -o "$PUBLISH_BRIDGE" -j "$FWD_CHAIN"
  ensure_jump "$ipt" INPUT -i "$PUBLISH_BRIDGE" -j "$IN_CHAIN"
}

install_family iptables
install_family ip6tables
reapply_enabled_consoles

log "opencode-publish firewall is active on $PUBLISH_BRIDGE"
