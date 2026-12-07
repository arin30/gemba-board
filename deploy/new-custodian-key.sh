#!/bin/bash
# Makes one recovery custodian key. The custodian runs it as root in the vault container,
# once for "a" and once for "b":
#   new-custodian-key.sh a
# The secret key is made in memory, shown once for the custodian to save, then erased.
# Only the public key stays on the vault. Never paste the secret key into a chat or a file
# on the board, the vault or the Mac.
set -Eeuo pipefail
umask 077
name="$1"
[[ "$name" = a || "$name" = b ]]
out="/root/gemba-custodians/$name.asc"
[[ ! -e "$out" ]]

work="$(mktemp -d -p /dev/shm)"   # tmpfs: the secret key never reaches a disk
trap 'rm -rf "$work"' EXIT
key_gpg() { gpg --homedir "$work" --batch "$@"; }

# Restores run gpg with --pinentry-mode error, so the key has no passphrase.
# Your password manager entry is what protects it.
key_gpg --pinentry-mode loopback --passphrase '' \
  --quick-generate-key "Gemba recovery custodian $name" ed25519 sign never
fpr="$(key_gpg --list-keys --with-colons | awk -F: '/^fpr:/ {print $10; exit}')"
key_gpg --pinentry-mode loopback --passphrase '' --quick-add-key "$fpr" cv25519 encr never

echo
echo "Save everything from BEGIN to END in your password manager as \"Gemba custodian $name ($fpr)\"."
echo "It is shown only now."
echo
key_gpg --armor --export-secret-keys "$fpr"
echo
read -r -p "Press Enter once it is saved. " _
clear || true

install -d -m 0700 /root/gemba-custodians
key_gpg --armor --export "$fpr" > "$out"
echo "Custodian $name public key: $out ($fpr)"
