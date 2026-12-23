# The second canonical builder of the phone's native libraries (README.md
# beside this file): Debian, so it shares no userland with the first (the
# bare Ubuntu runner). Pinned by digest, its packages from one dated Debian
# snapshot. native/canonical/build.sh runs inside it, its build step with
# the network off (docker run --network none).
FROM debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
# (trixie-20261123-slim)
ENV DEBIAN_FRONTEND=noninteractive
RUN set -eu; \
    printf '%s\n' \
      'Types: deb' \
      'URIs: http://snapshot.debian.org/archive/debian/20261124T000000Z' \
      'Suites: trixie trixie-updates' \
      'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' \
      '' \
      'Types: deb' \
      'URIs: http://snapshot.debian.org/archive/debian-security/20261124T000000Z' \
      'Suites: trixie-security' \
      'Components: main' \
      'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
      'Check-Valid-Until: no' \
      > /etc/apt/sources.list.d/debian.sources; \
    apt-get -o Acquire::Retries=10 update -qq; \
    apt-get -o Acquire::Retries=10 install -y -qq --no-install-recommends \
      ca-certificates curl git unzip gcc libc6-dev make perl rustup >/dev/null; \
    rm -rf /var/lib/apt/lists/*; \
    { echo "base debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0"; \
      echo "apt snapshot 20261124T000000Z"; \
      dpkg-query -W -f='apt ${Package} ${Version}\n' ca-certificates curl git unzip gcc libc6-dev make perl rustup; \
    } > /etc/domovoi-native-env.txt
ENV PATH=/usr/lib/rustup/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    TZ=UTC LANG=C.UTF-8 LC_ALL=C.UTF-8
