#!/usr/bin/env bash
# Build and install Obscura (https://github.com/h4ckf0r0day/obscura), the agents' fast browser, pinned to one
# release. Safe to rerun; run as root. The build runs third-party build scripts, so it runs as the unprivileged
# user `obscura`, never root; the binaries are then installed root-owned (that user can't change them).
#
#   scripts/install_obscura.sh            # build OBSCURA_VERSION (below) with rendering + stealth, install
#
# Then, once: put BROWSER_ENGINE=obscura and OBSCURA_CDP_TOKEN=<openssl rand -hex 32> in .env and run
# scripts/start_native.sh (it starts `obscura` on 127.0.0.1:9222), then restart the gateway and scheduler.
# Chromium stays installed: sessions move to it when a page fails in Obscura (docs/OBSCURA.md).
set -euo pipefail

OBSCURA_VERSION="${OBSCURA_VERSION:-v0.2.9}"
OBSCURA_COMMIT="${OBSCURA_COMMIT:-96b49561f5682443c560bd602829360d81b7b25f}"  # what v0.2.9 was when checked
HOME_DIR=/opt/obscura
BIN_DIR=/opt/obscura-bin

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get install -y -qq build-essential cmake clang libclang-dev llvm-dev pkg-config perl git curl >/dev/null

id obscura >/dev/null 2>&1 || useradd --system --create-home --home-dir "$HOME_DIR" --shell /usr/sbin/nologin obscura
chmod 750 "$HOME_DIR"

as_obscura() { sudo -u obscura -H bash -c "$1"; }

as_obscura '[[ -x ~/.cargo/bin/cargo ]] || { curl -sSf https://sh.rustup.rs -o ~/rustup-init.sh && sh ~/rustup-init.sh -y --profile minimal -q; }'
as_obscura "set -e; if [[ ! -d ~/src/.git ]]; then git clone -q --depth 1 --branch $OBSCURA_VERSION https://github.com/h4ckf0r0day/obscura.git ~/src
  else cd ~/src && git fetch -q --depth 1 origin tag $OBSCURA_VERSION && git -c advice.detachedHead=false checkout -q $OBSCURA_VERSION; fi"
got=$(as_obscura 'cd ~/src && git rev-parse HEAD')
if [[ "$got" != "$OBSCURA_COMMIT" ]]; then
  echo "$OBSCURA_VERSION is now commit $got, not the checked $OBSCURA_COMMIT: the tag moved. Stopping." >&2
  echo "Review the change, then rerun with OBSCURA_COMMIT=$got." >&2
  exit 1
fi
as_obscura 'cd ~/src && nice -n 10 ~/.cargo/bin/cargo build --release -q -p obscura-cli --bins --features render,stealth'

install -d -o root -g root -m 755 "$BIN_DIR"
install -o root -g root -m 755 "$HOME_DIR/src/target/release/obscura" "$HOME_DIR/src/target/release/obscura-worker" "$BIN_DIR/"
"$BIN_DIR/obscura" --version
