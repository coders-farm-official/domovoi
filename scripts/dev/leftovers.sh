#!/usr/bin/env bash
# What development left behind, removed with your yes: scripts/dev/leftovers.py.
exec python3 "$(dirname "$0")/leftovers.py" "$@"
