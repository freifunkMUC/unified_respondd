#!/usr/bin/env bash
# Starts the image the way the README describes (unprivileged, read-only root
# filesystem, no capabilities but NET_RAW, config mounted) against a stand-in
# controller and checks that it behaves.
# Usage: tests/container/smoke.sh <image> [expected package version]
set -euo pipefail

image=${1:?usage: $0 <image> [version]}
version=${2:-}
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
stub=unified-respondd-stub-$$
run=unified-respondd-run-$$

cleanup() {
  docker rm -f "$stub" "$run" >/dev/null 2>&1 || true
  rm -rf "${work:?}"
}
trap cleanup EXIT

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

py=/opt/unified-respondd/bin/python
hardening=(--read-only --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges:true)

# Entrypoint and the three backends are installed
docker run --rm "${hardening[@]}" "$image" --help | grep -q -- --dry-run \
  || fail "--help does not show --dry-run"
docker run --rm "${hardening[@]}" --entrypoint "$py" "$image" \
  -c 'import dataclasses_json, geopy, requests, pyunifi.controller, yaml
from unified_respondd.backends import omada, uisp, unifi' \
  || fail "a backend does not import"
[ "$(docker run --rm "${hardening[@]}" --entrypoint id "$image" -u)" = 65532 ] || fail "not UID 65532"
if [ -n "$version" ]; then
  got=$(docker run --rm "${hardening[@]}" --entrypoint "$py" "$image" \
    -c 'import importlib.metadata as m; print(m.version("unified_respondd"))')
  [ "$got" = "$version" ] || fail "package version $got, expected $version"
fi

# Without a config file it fails with a clear message
if out=$(docker run --rm "${hardening[@]}" "$image" 2>&1); then
  fail "started without a config file"
fi
grep -q "Could not locate configuration file" <<< "$out" || fail "unexpected error without config: $out"

# --dry-run against the stand-in controller, config mounted as in the README
cat >"$work/config.yaml" <<EOF
backend: uisp
controller_url: http://127.0.0.1:8080
token: dummy
multicast_enabled: false
multicast_address: ff05::2:1001
multicast_port: 1001
unicast_address: "::1"
unicast_port: 11002
interface: lo
verbose: false
EOF
chmod a+rX "$work" "$here/stub-controller.py"
chmod a+r "$work/config.yaml"

docker run -d --name "$stub" "${hardening[@]}" -v "$here/stub-controller.py:/stub.py:ro" \
  --entrypoint "$py" "$image" /stub.py >/dev/null
for _ in $(seq 1 30); do
  docker exec "$stub" "$py" -c 'import socket; socket.create_connection(("127.0.0.1", 8080), 2)' \
    2>/dev/null && break
  sleep 1
done

net=(--network "container:$stub")
cfg=(-v "$work/config.yaml:/etc/unified-respondd/config.yaml:ro")
out=$(docker run --rm "${hardening[@]}" "${net[@]}" "${cfg[@]}" "$image" --dry-run 2>/dev/null) \
  || fail "--dry-run failed"
grep -q '^\[\|^{' <<< "$out" || fail "--dry-run printed no JSON: $out"

# The service itself: binds the socket on lo (NET_RAW) and keeps running
docker run -d --name "$run" "${hardening[@]}" --cap-add NET_RAW "${net[@]}" "${cfg[@]}" "$image" >/dev/null
sleep 5
[ "$(docker inspect -f '{{.State.Running}}' "$run")" = true ] || {
  docker logs "$run" 2>&1 | tail -20 >&2
  fail "the service exited"
}
if docker logs "$run" 2>&1 | grep -q Traceback; then
  docker logs "$run" 2>&1 | tail -20 >&2
  fail "the service logged a traceback"
fi

echo "smoke test passed: $image"
