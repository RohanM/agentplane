#!/usr/bin/env bash
# Runs every check Tendril has, in order: the Rust checks, then the web
# typecheck and build, then the end-to-end test against the built binary.
set -euo pipefail

cd "$(dirname "$0")/.."
cargo=$(command -v cargo || echo "$HOME/.cargo/bin/cargo")

step() {
  printf '\n==> %s\n' "$*"
  "$@"
}

step "$cargo" fmt --check
step "$cargo" clippy --all-targets -- -D warnings
step "$cargo" test
step pnpm --dir web install --frozen-lockfile
step pnpm --dir web typecheck
step pnpm --dir web build
step "$cargo" build
step pnpm --dir web exec playwright install chromium
step pnpm --dir web e2e
