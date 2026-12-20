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

[[ "$(id -u)" -eq 0 ]] || fail "opencode-publish-firewall.sh must run as root"
command -v iptables >/dev/null 2>&1 || fail "iptables is required"
command -v docker >/dev/null 2>&1 || fail "docker is required"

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

log "opencode-publish firewall is active on $PUBLISH_BRIDGE"
