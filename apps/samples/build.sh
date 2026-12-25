#!/bin/bash
# Build bigOS UI toolkit comparison samples and stage signed app bundles.
#
# Usage:
#   apps/samples/build.sh [--list] [--no-sign] [--install] [--out DIR] <sample>...
#
# Samples: qtquick gtk4-rust slint tauri gpui egui
#
# Build natively for the target architecture (x86-64 for nested/QEMU, aarch64
# on the S9 or an arm64 builder). Private signing keys stay in build/dev/ and
# are never committed.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SAMPLES=(qtquick gtk4-rust slint tauri gpui egui)
OUT_DEFAULT="$ROOT/build/ui-samples"
OUT="$OUT_DEFAULT"
DO_SIGN=1
DO_INSTALL=0
SELECTED=()

usage() {
    sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --list)
            printf '%s\n' "${SAMPLES[@]}"
            exit 0
            ;;
        --no-sign)
            DO_SIGN=0
            ;;
        --install)
            DO_INSTALL=1
            ;;
        --out)
            shift
            [ "$#" -gt 0 ] || { echo "build.sh: --out needs a directory" >&2; exit 2; }
            OUT=$1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        -*)
            echo "build.sh: unknown option $1" >&2
            exit 2
            ;;
        *)
            SELECTED+=("$1")
            ;;
    esac
    shift
done

if [ "${#SELECTED[@]}" -eq 0 ]; then
    usage
    exit 2
fi

for sample in "${SELECTED[@]}"; do
    known=0
    for candidate in "${SAMPLES[@]}"; do
        [ "$sample" = "$candidate" ] && known=1
    done
    [ "$known" -eq 1 ] || { echo "build.sh: unknown sample '$sample' (use --list)" >&2; exit 2; }
done

MINISIGN=${MINISIGN:-$(command -v minisign || true)}
[ -n "$MINISIGN" ] || MINISIGN="$ROOT/build/dev/minisign"
APP_KEY=${BIGOS_APP_SIGNING_KEY:-$ROOT/build/dev/app_ed25519}
APPCTL=${BIGOS_APPCTL:-bigos-appctl}
PUBKEY_DIR=${BIGOS_PUBKEY_DIR:-/etc/bigos/trusted-keys}

stage_sample() {
    local sample=$1 binary=$2
    local src="$ROOT/apps/samples/$sample"
    local manifest_info app_id entry stage
    manifest_info=$(python3 - "$src/manifest.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
print(m["app_id"])
print(m["entrypoint"])
PY
)
    app_id=$(printf '%s\n' "$manifest_info" | sed -n '1p')
    entry=$(printf '%s\n' "$manifest_info" | sed -n '2p')
    stage="$OUT/$app_id"
    rm -rf "$stage"
    mkdir -p "$stage/$(dirname "$entry")"
    cp "$src/manifest.json" "$stage/manifest.json"
    if [ -d "$src/share" ]; then
        cp -a "$src/share" "$stage/share"
    fi
    [ -x "$binary" ] || { echo "build.sh: missing built binary $binary" >&2; exit 1; }
    cp "$binary" "$stage/$entry"
    chmod 755 "$stage/$entry"

    if [ "$DO_SIGN" -eq 1 ]; then
        if [ -s "$APP_KEY" ] && [ -x "$MINISIGN" ]; then
            "$MINISIGN" -S -W -s "$APP_KEY" -m "$stage/manifest.json" \
                -x "$stage/manifest.json.minisig" >/dev/null
        else
            echo "build.sh: warning: $app_id stays unsigned (missing $APP_KEY or minisign)" >&2
        fi
    fi
    echo "staged bundle: $stage"
    if [ "$DO_INSTALL" -eq 1 ]; then
        [ -f "$stage/manifest.json.minisig" ] || {
            echo "build.sh: refusing --install without a signature for $app_id" >&2
            exit 1
        }
        if [ "$(id -u)" -eq 0 ]; then
            "$APPCTL" install --bundle "$stage" --manifest "$stage/manifest.json" \
                --pubkey-dir "$PUBKEY_DIR"
        else
            sudo "$APPCTL" install --bundle "$stage" --manifest "$stage/manifest.json" \
                --pubkey-dir "$PUBKEY_DIR"
        fi
    fi
}

build_qtquick() {
    local src="$ROOT/apps/samples/qtquick"
    local build="$src/build"
    local gen=()
    command -v ninja >/dev/null 2>&1 && gen=(-G Ninja)
    cmake -S "$src" -B "$build" "${gen[@]}" -DCMAKE_BUILD_TYPE=Release
    cmake --build "$build" --parallel
    stage_sample qtquick "$build/bigos-sample-qtquick"
}

build_gtk4() {
    local src="$ROOT/apps/samples/gtk4-rust"
    cargo build --release --manifest-path "$src/Cargo.toml"
    stage_sample gtk4-rust "$src/target/release/bigos-sample-gtk4"
}

build_slint() {
    local src="$ROOT/apps/samples/slint"
    cargo build --release --manifest-path "$src/Cargo.toml"
    stage_sample slint "$src/target/release/bigos-sample-slint"
}

build_tauri() {
    local src="$ROOT/apps/samples/tauri"
    cargo build --release --manifest-path "$src/src-tauri/Cargo.toml"
    stage_sample tauri "$src/src-tauri/target/release/bigos-sample-tauri"
}

build_gpui() {
    local src="$ROOT/apps/samples/gpui"
    cargo build --release --manifest-path "$src/Cargo.toml"
    stage_sample gpui "$src/target/release/bigos-sample-gpui"
}

build_egui() {
    local src="$ROOT/apps/samples/egui"
    cargo build --release --manifest-path "$src/Cargo.toml"
    stage_sample egui "$src/target/release/bigos-sample-egui"
}

for sample in "${SELECTED[@]}"; do
    case "$sample" in
        qtquick) build_qtquick ;;
        gtk4-rust) build_gtk4 ;;
        slint) build_slint ;;
        tauri) build_tauri ;;
        gpui) build_gpui ;;
        egui) build_egui ;;
    esac
done
