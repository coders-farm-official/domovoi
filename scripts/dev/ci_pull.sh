#!/usr/bin/env bash
# Pull a Docker Hub image on a CI runner so that a registry error costs a
# minute, not the job (.github/workflows/ci.yml, the pytest shards: the
# Flyway image answered 502 twice in a day).
#
#   ci_pull.sh IMAGE@sha256:DIGEST
#
# Five tries with growing pauses, from Docker Hub and from Google's pull-through
# copy of it (mirror.gcr.io) in turn. The digest names the image's bytes, so it
# is the same image whichever registry serves it; an image without one is
# refused. Prints the name it was pulled by on stdout (give that to
# `docker run`); everything else goes to stderr.
set -uo pipefail

if [ "$#" -ne 1 ]; then
  echo "usage: ci_pull.sh IMAGE@sha256:DIGEST" >&2
  exit 2
fi
image=$1
case "$image" in
  *@sha256:*) ;;
  *) echo "ci_pull.sh: $image is not pinned by digest" >&2; exit 2 ;;
esac

# Overridable for the script's own tests (domovoi/tests/test_ci_pull.py).
pause=${CI_PULL_PAUSE:-10}
limit=${CI_PULL_LIMIT:-180}

refs=("$image" "mirror.gcr.io/$image")
for attempt in 1 2 3 4 5; do
  ref=${refs[$(((attempt - 1) % 2))]}
  if timeout --kill-after=10 "$limit" docker pull --quiet "$ref" >&2; then
    echo "$ref"
    exit 0
  fi
  echo "::warning::pull try $attempt of 5 failed: $ref" >&2
  if [ "$attempt" -lt 5 ]; then sleep $((pause * attempt)); fi
done
echo "::error::could not pull $image in 5 tries" >&2
exit 1
