# An Ubuntu 24.04 GitHub Actions runner. `mac-runners add --kind linux` builds it with the
# runner version, architecture and sha256 of the latest release, and runs one container per
# runner with a named volume at /runner: the volume keeps the registration (.runner,
# .credentials) and the runner's own self-updates across restarts.
FROM ubuntu:24.04

ARG RUNNER_VERSION
ARG RUNNER_ARCH
ARG RUNNER_SHA256

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git jq sudo unzip zip xz-utils tzdata \
      python3 python3-venv python3-pip build-essential \
 && rm -rf /var/lib/apt/lists/*

# Jobs often call sudo (apt-get install): passwordless inside the container only.
RUN useradd -m -s /bin/bash runner \
 && echo 'runner ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/runner \
 && chmod 440 /etc/sudoers.d/runner

RUN test -n "$RUNNER_VERSION" && test -n "$RUNNER_ARCH" && test -n "$RUNNER_SHA256" \
 && mkdir /runner && cd /runner \
 && curl -fsSL --retry 5 -o runner.tar.gz \
      "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-${RUNNER_ARCH}-${RUNNER_VERSION}.tar.gz" \
 && echo "${RUNNER_SHA256}  runner.tar.gz" | sha256sum -c - \
 && tar xzf runner.tar.gz && rm runner.tar.gz \
 && ./bin/installdependencies.sh \
 && rm -rf /var/lib/apt/lists/* \
 && chown -R runner:runner /runner

COPY --chmod=755 entrypoint.sh /usr/local/bin/entrypoint.sh

USER runner
WORKDIR /runner
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
