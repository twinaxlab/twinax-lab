# Contributing to twinax

twinax is licensed under the Apache License, Version 2.0 (`LICENSE`). By contributing you agree that your contribution
is licensed under it too.

## Sign your work (DCO)

Every commit must carry a `Signed-off-by:` line (`git commit -s`), certifying the Developer Certificate of Origin 1.1
(https://developercertificate.org): you wrote the change, or have the right to submit it under the project's licence.

## What is never accepted

- Vendor device images, licence keys, key generators or anything that unlocks a vendor's product.
- Code, binaries, pictures or text copied from EVE-NG Pro, Cisco CML or any product whose licence does not allow it.
- Secrets, addresses or names of real machines and people.

## Python

twinax lab runs on Python 3.10 to 3.14. Python 3.15 is not supported yet.

## Before a pull request

Run the tests of what you changed:

- the server and the agent: `python3 -m unittest discover -s twinax/tests/unit` (needs PyYAML: `python3-yaml` on Debian,
  `python3-pyyaml` on Fedora)
- the app: `cd twinax/app && npm ci && npm test`
