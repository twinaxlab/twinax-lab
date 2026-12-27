# Security

## What twinax is built for

twinax is a lab tool for trusted people on a network they trust: your own machines at home, or a room where everyone knows
each other. It is not built to face the internet, nor to hold off a user who attacks it on purpose.

- Accounts, roles and folder locks keep people's work apart and prevent accidents. They are not a barrier against someone
  determined to get around them.
- Anyone who runs twinax for a class, a company or a shared network is responsible for securing that setup: who can reach
  the server, who gets an account, and what else runs beside it.
- A problem that takes an attacker, signed in or on the same network, is welcome as a contribution, but it does not hold up
  a release.
- What an honest user can run into is a bug we want to fix: lost work, a crash, or a downloaded lab file that does harm
  when it is opened.

## Reporting a vulnerability

Please report a security problem privately, not in a public issue: use **"Report a vulnerability"** on the repository's
**Security** tab (GitHub private vulnerability reporting). Say what you found, how to reproduce it and which version or
commit you ran. You get an answer in the advisory thread; a fix is released before the details are made public, and you
are credited unless you ask not to be.

Only the latest release is supported. twinax is a self-hosted tool: there is no hosted service to report against.

## What a twinax server collects

Nothing leaves your machines. twinax runs fully offline: it sends no telemetry, no usage data and no crash reports to
anyone, and it has no account with us. It contacts the outside only when you ask it to (downloading an image, a
container or an example lab you chose, an off-server backup to a machine you name, or looking for a new release), with
one exception: once a Windows image is on the server, it downloads the free driver disk Windows needs (`virtio-win.iso`,
from the Fedora project) if the machine has none. Install your distribution's `virtio-win` package and nothing is downloaded. The
daily look for a new release is off until an administrator turns it on in Settings > Updates; even then it only reads the
project's public release list, and nothing is installed until you choose. The desktop app does look by itself, when it
starts and once a day: it reads the release's checksum file on GitHub and sends nothing about you or your labs.

## What a twinax server keeps locally

Everything below stays on your own server and its members, under `/var/lib/twinax` (server) and the agent's folders
(members). Delete a file there and it is gone.

| What | Why | Kept |
|---|---|---|
| Lab files, device disks and save points | your labs | until you delete them |
| Console records of every device, from its first byte | scrollback and the console history | the newest 4 MB per boot and 16 MB per device |
| Event and audit history (device and link changes, starts, stops, who did what, console shares) | the History view | 90 days |
| Device usage samples (CPU, memory) | the usage graphs | 7 days |
| Packet captures you start | the capture view | until you delete them |
| User accounts (password hashes), API tokens, roles | sign-in | until you delete them |
| Off-server backup key (only its public half is ever shown) and backup snapshots on the machine you chose | backups | until you delete them |
| Images and containers you installed or uploaded | running devices | until you delete them |

Console tickets and console shares are kept in memory only: a restart forgets them.

## Hardening notes

- Change the default account's password at the first sign-in (the app asks for it).
- Put the server behind HTTPS (a certificate of your own) before anyone signs in over an untrusted network.
- Members talk to the server over the network you give them; keep that network to machines you trust.
