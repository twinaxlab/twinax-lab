"""The public keys twinax releases are signed with (Ed25519, 32 bytes as hex). Only a release signed by one of these (or
by a key in /etc/twinax/release-keys.json, for a self-built twinax) is ever installed by the in-app update. A key that
file lists under "revoked" is never trusted, one of these included: {"keys": [...], "revoked": ["<hex>"]}. The private
key never enters this repository: it stays with whoever builds releases (tools/l6g-release.py keygen)."""
KEYS = [
    "549e2f2b553702916f9ee6f1e60bdd5bfdb24e3080e1e6ba82393c58a8b604bf",   # the owner's release key (made 2026-12-05; private key on the owner's workstation, ~/.config/twinax/release-key)
]
