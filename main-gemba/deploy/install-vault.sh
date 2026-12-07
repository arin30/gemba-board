#!/bin/bash
# Installs the board's vault account on the vault machine. Run as root on that machine:
#   install-vault.sh <main_gemba wheel> <board ID> <board sender public key> <board address> <project>
# <board address> is the IPv4 address of the board machine. The vault accepts the board's key only from it.
# <project> is the project whose records the vault accepts.
# Safe to run again. The receiver settings are written once both custodian public keys
# exist (new-custodian-key.sh a and b); until then the vault refuses every deposit.
set -Eeuo pipefail
umask 077
test "$(hostname -s)" = gemba-vault
wheel="$1"; board="$2"; sender_pub="$3"; board_ip="${4:-}"; project="${5:-}"
# Trust boundary: the address goes into the key's from= option.
if [[ ! "$board_ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
  echo "Give the IPv4 address of the board machine as the fourth argument." >&2
  exit 1
fi
if [[ ! "$project" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$ ]]; then
  echo "Give the name of the project as the fifth argument." >&2
  exit 1
fi

home=/var/lib/gemba-vault
venv=/opt/gemba-vault/venv
config=/etc/gemba-v2/operator-vault.json
custodians=/root/gemba-custodians
as_vault() { runuser -u gemba-vault -- "$@"; }
vault_gpg() { as_vault gpg --homedir "$home/gnupg" --batch "$@"; }

# Trust boundary: exactly one ed25519 public key, from the board machine.
[[ "$(wc -l < "$sender_pub")" = 1 ]] && grep -q '^ssh-ed25519 ' "$sender_pub"
ssh-keygen -l -f "$sender_pub" >/dev/null

id gemba-vault >/dev/null 2>&1 || useradd --system --home-dir "$home" --shell /bin/sh gemba-vault
install -d -m 0700 -o gemba-vault -g gemba-vault "$home" "$home/gnupg" "$home/media"
install -d -m 0750 -o root -g gemba-vault /etc/gemba-v2

# The receiver uses only the standard library, so the wheel goes in without the web stack.
[[ -x "$venv/bin/python" ]] || python3 -m venv "$venv"
"$venv/bin/python" -m pip install --quiet --disable-pip-version-check --no-cache-dir \
  --no-index --no-deps --force-reinstall "$wheel"
chmod -R go+rX /opt/gemba-vault
as_vault "$venv/bin/python" -I -c 'import gemba_main.vault_receiver'

# The receipt signer is the vault's own key. Batch signing needs it without a passphrase.
if ! vault_gpg --list-secret-keys --with-colons | grep -q '^sec:'; then
  vault_gpg --pinentry-mode loopback --passphrase '' \
    --quick-generate-key "Gemba vault receipt signer" ed25519 sign never
fi
signer="$(vault_gpg --list-secret-keys --with-colons | awk -F: '/^fpr:/ {print $10; exit}')"

# Enroll the media directory once. The catalog refuses to start over on a used directory.
if [[ -z "$(ls -A "$home/media")" ]]; then
  as_vault "$venv/bin/python" -I -m gemba_main.vault_catalog init --root "$home/media" --board "$board"
fi

# Root owns the key list, so the vault account cannot widen its own access.
# from= limits the key to the board's LAN address.
cat > /etc/ssh/sshd_config.d/gemba-vault.conf <<'EOF'
Match User gemba-vault
    AuthorizedKeysFile /etc/ssh/gemba-vault.authorized_keys
    AuthenticationMethods publickey
EOF
printf 'restrict,from="%s",command="%s -I -m gemba_main.vault_receiver --config %s" %s\n' \
  "$board_ip" "$venv/bin/python" "$config" "$(cat "$sender_pub")" > /etc/ssh/gemba-vault.authorized_keys
chmod 0644 /etc/ssh/gemba-vault.authorized_keys /etc/ssh/sshd_config.d/gemba-vault.conf
sshd -t
systemctl reload ssh

if [[ ! -e "$config" && -f "$custodians/a.asc" && -f "$custodians/b.asc" ]]; then
  recipients=()
  for name in a b; do
    vault_gpg --import < "$custodians/$name.asc"
    recipients+=("$(gpg --batch --show-keys --with-colons "$custodians/$name.asc" | awk -F: '/^fpr:/ {print $10; exit}')")
  done
  python3 -I - "$config" "$board" "$project" "$home" "$signer" "${recipients[@]}" <<'SETTINGS'
import json, os, sys
config, board, project, home, signer, *recipients = sys.argv[1:]
settings = {
    "vault": "gemba-vault", "board": board, "projects": [project],
    "root": f"{home}/media", "gpg_home": f"{home}/gnupg",
    "signer": signer, "recipients": recipients,
}
with open(config + ".new", "x") as f:
    json.dump(settings, f, indent=2)
os.replace(config + ".new", config)
SETTINGS
  chgrp gemba-vault "$config"; chmod 0640 "$config"
fi

echo "Receipt signer: $signer"
echo "Host key: $(cat /etc/ssh/ssh_host_ed25519_key.pub)"
if [[ -e "$config" ]]; then echo "Custody settings: $config"; else echo "Waiting for custodian keys a and b in $custodians"; fi
df -h "$home" | tail -1
