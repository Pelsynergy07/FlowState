#!/bin/bash
# Builds FlowState for macOS end to end:
#   1. the Parakeet speech helper (Swift, FluidAudio/CoreML)
#   2. FlowState.app (PyInstaller)
#   3. helper copied into FlowState.app/Contents/Helpers, bundle signed
#   4. dist_macos/FlowState-macOS.zip (release asset the in-app updater
#      installs) and dist_macos/FlowState-<version>.dmg (for people)
#
# Requirements: Apple silicon, macOS 14+, Xcode Command Line Tools (Swift 6),
# and the project's .venv with requirements-macos.txt installed.
#
# Signing: uses FlowState's own certificate (packaging/macos_signing.sh), so
# macOS keeps people's permissions when they update. Set
# FLOWSTATE_SIGN_IDENTITY to use another identity, such as a "Developer ID
# Application: ..." one (then notarize the dmg with `xcrun notarytool`).
# With neither, the app is signed ad hoc: fine for trying it on this Mac, but
# never release that, because everyone would lose their permissions.

set -euo pipefail

PACKAGING_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$PACKAGING_DIR")"
PYTHON="$PROJECT_ROOT/.venv/bin/python"
HELPER_DIR="$PROJECT_ROOT/native/macos/FlowStateParakeet"
DIST="$PACKAGING_DIR/dist"
OUT="$PACKAGING_DIR/dist_macos"
APP="$DIST/FlowState.app"
KEYCHAIN="$HOME/Library/Keychains/flowstate-signing.keychain-db"
KEYCHAIN_ARGS=()
if [ -n "${FLOWSTATE_SIGN_IDENTITY:-}" ]; then
  IDENTITY="$FLOWSTATE_SIGN_IDENTITY"
elif [ -e "$KEYCHAIN" ]; then
  IDENTITY="$(bash "$PACKAGING_DIR/macos_signing.sh" unlock)"
  [ -n "$IDENTITY" ] || { echo "FlowState's signing certificate could not be read." >&2; exit 1; }
  KEYCHAIN_ARGS=(--keychain "$KEYCHAIN")
else
  IDENTITY="-"
  echo "WARNING: no signing certificate, signing ad hoc. Do not release this build." >&2
fi

if [ "$(uname -m)" != "arm64" ]; then
  echo "FlowState for macOS is built on Apple silicon." >&2
  exit 1
fi

VERSION="$("$PYTHON" -c "import sys; sys.path.insert(0, '$PROJECT_ROOT/src'); import flowstate; print(flowstate.__version__)")"
echo "== FlowState $VERSION for macOS =="

echo "== 1/4: Parakeet speech helper =="
swift build -c release --package-path "$HELPER_DIR"
HELPER_BUILD="$(swift build -c release --package-path "$HELPER_DIR" --show-bin-path)"

echo "== 2/4: FlowState.app =="
"$PYTHON" -m PyInstaller "$PACKAGING_DIR/flowstate_macos.spec" \
  --distpath "$DIST" --workpath "$PACKAGING_DIR/build_macos" --clean --noconfirm

echo "== 3/4: bundle helper and sign =="
mkdir -p "$APP/Contents/Helpers"
# Only the executable: FluidAudio's resource bundle holds text-to-speech
# data that speech recognition never reads (and isn't a signable bundle).
cp "$HELPER_BUILD/FlowStateParakeet" "$APP/Contents/Helpers/"
# (The odd expansion is for macOS's bash 3.2, where an empty array is "unbound".)
codesign --force --options runtime --timestamp=none ${KEYCHAIN_ARGS[@]+"${KEYCHAIN_ARGS[@]}"} \
  --sign "$IDENTITY" "$APP/Contents/Helpers/FlowStateParakeet"
codesign --force --deep --options runtime --timestamp=none ${KEYCHAIN_ARGS[@]+"${KEYCHAIN_ARGS[@]}"} \
  --entitlements "$PACKAGING_DIR/macos_entitlements.plist" --sign "$IDENTITY" "$APP"
codesign --verify --deep --strict "$APP"

echo "== 4/4: zip and dmg =="
rm -rf "$OUT" && mkdir -p "$OUT"
ditto -c -k --keepParent "$APP" "$OUT/FlowState-macOS.zip"
# The disk-image window shows drag-to-Applications and the first-launch
# steps for an app macOS can't verify yet (packaging/macos_dmg).
BG="$(mktemp -d)"
"$PYTHON" "$PACKAGING_DIR/macos_dmg/make_background.py" "$BG"
tiffutil -cathidpicheck "$BG/background.png" "$BG/background@2x.png" -out "$BG/background.tiff" >/dev/null
"$PYTHON" -m dmgbuild -s "$PACKAGING_DIR/macos_dmg/dmg_settings.py" \
  -D app="$APP" -D background="$BG/background.tiff" "FlowState" "$OUT/FlowState-$VERSION.dmg"
rm -rf "$BG"
cp "$OUT/FlowState-$VERSION.dmg" "$OUT/FlowState-macOS.dmg"

echo ""
echo "Done:"
echo "  $APP"
echo "  $OUT/FlowState-macOS.zip   (attach to the GitHub release for in-app updates)"
echo "  $OUT/FlowState-$VERSION.dmg"
