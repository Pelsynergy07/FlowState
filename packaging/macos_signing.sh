#!/bin/bash
# FlowState's own signing certificate for macOS, made on this Mac for free.
#
# macOS ties a permission (Accessibility, Screen Recording...) to an app's
# signature. Without a certificate every build counts as a different app, so
# people had to allow FlowState again after each update. Signed with the same
# certificate, an update counts as the same app.
#
# It doesn't replace an Apple Developer ID: a new download still needs
# "Open Anyway" once, because Apple doesn't know this certificate.
#
#   packaging/macos_signing.sh create   make the certificate (once, ever)
#   packaging/macos_signing.sh unlock   print the identity, ready to sign with
#
# The private key lives in its own keychain, and that keychain's password in
# the login keychain. Neither is ever part of this repository. KEEP THEM: a
# release signed with a new certificate asks everyone for permissions again.

set -euo pipefail

NAME="FlowState Signing"
KEYCHAIN="$HOME/Library/Keychains/flowstate-signing.keychain-db"
PASSWORD_ITEM="FlowState signing keychain"

password() { security find-generic-password -s "$PASSWORD_ITEM" -w; }

case "${1:-}" in
  create)
    if [ -e "$KEYCHAIN" ]; then
      echo "There already is a certificate in $KEYCHAIN; keeping it." >&2
      exit 1
    fi
    work="$(mktemp -d)"
    trap 'rm -rf "$work"' EXIT
    chmod 700 "$work"
    cat > "$work/cert.conf" <<CONF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $NAME
[ext]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
CONF
    /usr/bin/openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 9125 \
      -config "$work/cert.conf" -keyout "$work/key.pem" -out "$work/cert.pem" 2>/dev/null
    secret="$(/usr/bin/openssl rand -hex 24)"
    /usr/bin/openssl pkcs12 -export -inkey "$work/key.pem" -in "$work/cert.pem" -name "$NAME" \
      -out "$work/identity.p12" -passout "pass:$secret"
    security add-generic-password -a "$USER" -s "$PASSWORD_ITEM" -T /usr/bin/security -w "$secret"
    security create-keychain -p "$secret" "$KEYCHAIN"
    security import "$work/identity.p12" -k "$KEYCHAIN" -P "$secret" -T /usr/bin/codesign >/dev/null
    security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$secret" "$KEYCHAIN" >/dev/null
    echo "Created \"$NAME\" in $KEYCHAIN"
    ;;
  unlock)
    [ -e "$KEYCHAIN" ] || exit 1
    security unlock-keychain -p "$(password)" "$KEYCHAIN"
    security set-keychain-settings -lut 3600 "$KEYCHAIN"  # locks itself again
    security find-identity -p codesigning "$KEYCHAIN" | awk -v name="$NAME" 'index($0, name) {print $2; exit}'
    ;;
  *)
    echo "usage: $0 create|unlock" >&2
    exit 2
    ;;
esac
