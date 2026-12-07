# The vault (optional, for advanced installations)

The board works without a vault. Most installations do not need one. A backup of the data folder is sufficient.

A vault is a second machine that keeps an encrypted, signed copy of each edit that a person makes on the board.
With a vault, each edit waits for the receipt of the vault. If the vault is stopped or its disk is full, edits
stop, and no edit is lost.

This release has no page for the vault. You set it up with files and one environment variable. The steps below
are for a Linux machine with systemd, and they need root on both machines.

## Set up the vault machine

1. Make a machine with the host name `gemba-vault`. Give it a fixed address. Put it on other storage than the
   board machine, so that one failed disk cannot take both.
2. On the board machine, install `gnupg`. Make the board's sender key: `/etc/gemba-v2/vault-sender` and
   `vault-sender.pub`. Record the host key of the vault in `/etc/gemba-v2/vault-known-hosts` as
   `<vault address> <host key>`. Read the host key on the vault machine itself, not through the network.
3. Copy the board package (a wheel) and `vault-sender.pub` to the vault machine. Run
   `main-gemba/deploy/install-vault.sh <wheel> <board ID> <vault-sender.pub> <board address> <project>`.
   The vault refuses each deposit until step 5.
4. The custodian runs `main-gemba/deploy/new-custodian-key.sh a`, and then `b`, on the vault machine. The
   custodian saves each secret key when the script shows it. No other copy of the secret key exists.
5. Run `install-vault.sh` again with the same arguments. It writes `/etc/gemba-v2/operator-vault.json` with
   both custodians as recipients.

## Connect the board

Write the receipt configuration of the board: set `ssh_endpoint` to `gemba-vault@<vault address>`,
`ssh_identity` to `/etc/gemba-v2/vault-sender` and `ssh_host_keys` to `/etc/gemba-v2/vault-known-hosts`. Use the
receipt signer that `install-vault.sh` prints. Then start the board with the variable
`GEMBA_V2_OPERATOR_RECEIPTS` set to the path of that file.

A short edit stores about 30 KB. Check the free space of the vault regularly.

## Limits

- The vault setup is not tested in this repository on a new machine. Test it before you rely on it.
- The tools that restore a board from a vault are not in this release.
