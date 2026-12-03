# What development left behind, removed with your yes: scripts/dev/leftovers.py.
& python (Join-Path $PSScriptRoot "leftovers.py") @args
exit $LASTEXITCODE
