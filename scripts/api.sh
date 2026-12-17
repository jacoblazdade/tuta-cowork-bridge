#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# GET on the local read-only REST API with the API key from the Keychain (never in argv).
#   scripts/api.sh /health              process and session state
#   scripts/api.sh '/health?deep=true'  also reads the folder list (logs in if needed)
#   scripts/api.sh /auth                session state, which credential items exist
# Mail routes (/folders, /emails, ...) print mailbox content to the terminal.
source "$(dirname "$0")/lib.sh"
[[ "${1:-}" == /* ]] || die "usage: scripts/api.sh /path[?query]   (see docs/INTEGRATION.md)"
local_get "$1"
echo
