#!/usr/bin/env bash
# Runs all local checks. Steps that share compiled packages run in one lane, lanes run in parallel.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

GOVULNCHECK_VERSION="v1.11.0"
FULL="false"
JOBS="${JOBS:-$(( ($(nproc) + 1) / 2 ))}"

usage() {
  cat >&2 <<'EOT'
usage: check.sh [--full]

  --full   also run the tests as ARMv7 and ARM64 binaries and the LiveKit stream test
           (needs qemu-arm, qemu-aarch64, ffmpeg, python3 and livekit-server)

Environment:
  JOBS     CPU budget for all lanes together (default: half of the CPUs)
EOT
}

case "${1:-}" in
  "") ;;
  --full) FULL="true" ;;
  -h|--help) usage; exit 0 ;;
  *) usage; exit 1 ;;
esac

required=(go gofmt git node npm shellcheck)
if [[ "$FULL" == true ]]; then
  required+=(qemu-arm qemu-aarch64 ffmpeg python3 "${LIVEKIT_SERVER:-livekit-server}" unshare ip)
fi
missing=()
for tool in "${required[@]}"; do
  command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
done
if [[ ${#missing[@]} -gt 0 ]]; then
  echo "missing tools: ${missing[*]}" >&2
  exit 1
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Same flags as the release builds, so tests, vet, govulncheck and builds share one set of compiled packages.
export CGO_ENABLED=0 GOFLAGS=-trimpath
export BOTPARTY_STREAMER_OUTPUT_DIR="$WORK/dist" BOTPARTY_STREAMER_VERSION=check

step() {
  local name="$1" start=$SECONDS
  shift
  if "$@" >"$WORK/$name.log" 2>&1; then
    printf 'ok    %-22s %4ds\n' "$name" "$((SECONDS - start))"
  else
    printf 'FAIL  %-22s %4ds\n' "$name" "$((SECONDS - start))"
    sed 's/^/      /' "$WORK/$name.log"
    return 1
  fi
}

build() { scripts/install-botparty-streamer.sh --arch "$1" --no-install; }
format() {
  local files
  files="$(gofmt -l cmd test)" || return 1
  [[ -z "$files" ]] || { echo "not formatted:"; echo "$files"; return 1; }
}
modules() { go mod verify && go mod tidy -diff; }
shell_scripts() { shellcheck scripts/*.sh; }
token_example() {
  cd examples/token-backend-node
  npm ci --no-fund --no-audit && node --check server.js && npm audit --audit-level=high
}
vulnerabilities() { go run "golang.org/x/vuln/cmd/govulncheck@$GOVULNCHECK_VERSION" ./...; }
# go vet has its own step, so go test does not need to repeat it.
tests() { go test -vet=off -count=1 "$@" ./...; }
stream() {
  go build -o "$WORK/viewer" ./test/stream &&
    python3 test/stream/run.py "$WORK/dist/botparty-streamer-check-linux-$(go env GOHOSTARCH)" "$WORK/viewer" "$1"
}

lane_static() {
  local rc=0
  step format format || rc=1
  step shell shell_scripts || rc=1
  step modules modules || rc=1
  step token-example token_example || rc=1
  return "$rc"
}
lane_amd64() {
  local rc=0
  step build-linux-amd64 build linux-amd64 || return 1
  step test tests || rc=1
  step vet go vet ./... || rc=1
  step govulncheck vulnerabilities || rc=1
  return "$rc"
}
lane_arm64() {
  step build-linux-arm64 build linux-arm64 || return 1
  [[ "$FULL" != true ]] || GOARCH=arm64 step test-arm64 tests -exec qemu-aarch64
}
lane_armv7() {
  step build-linux-armv7 build linux-arm || return 1
  [[ "$FULL" != true ]] || GOARCH=arm GOARM=7 step test-armv7 tests -exec qemu-arm
}
lane_darwin_amd64() { step build-darwin-amd64 build darwin-amd64; }
lane_darwin_arm64() { step build-darwin-arm64 build darwin-arm64; }
lane_windows_amd64() { step build-windows-amd64 build windows-amd64; }
lane_windows_arm64() { step build-windows-arm64 build windows-arm64; }

lanes=(amd64 static arm64 armv7 darwin_amd64 darwin_arm64 windows_amd64 windows_arm64)
parallel=$(( JOBS / 4 ))
(( parallel >= 1 )) || parallel=1
(( parallel <= ${#lanes[@]} )) || parallel=${#lanes[@]}
export GOMAXPROCS=$(( JOBS / parallel > 1 ? JOBS / parallel : 1 ))

failed=0
running=0
for lane in "${lanes[@]}"; do
  if (( running == parallel )); then
    wait -n || failed=1
    running=$((running - 1))
  fi
  "lane_$lane" &
  running=$((running + 1))
done
while (( running > 0 )); do
  wait -n || failed=1
  running=$((running - 1))
done

# Timing-sensitive, so it starts after the compile work is done.
if [[ "$FULL" == true && "$failed" == 0 ]]; then
  step stream-static stream static & static=$!
  step stream-http stream http & http=$!
  wait "$static" || failed=1
  wait "$http" || failed=1
fi

if [[ "$failed" != 0 ]]; then
  echo "checks failed after ${SECONDS}s" >&2
  exit 1
fi
echo "all checks passed in ${SECONDS}s"
