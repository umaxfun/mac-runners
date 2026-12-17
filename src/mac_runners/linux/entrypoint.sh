#!/bin/bash
# Registers the runner on its first start (RUNNER_TOKEN, valid one hour), then runs it.
# Later starts find .runner in the volume and only run it.
set -euo pipefail
cd /runner
if [ ! -f .runner ]; then
    : "${RUNNER_URL:?RUNNER_URL is not set}"
    : "${RUNNER_NAME:?RUNNER_NAME is not set}"
    : "${RUNNER_TOKEN:?not registered yet and no RUNNER_TOKEN: run mac-runners remove, then add again}"
    ./config.sh --url "$RUNNER_URL" --token "$RUNNER_TOKEN" --name "$RUNNER_NAME" \
        --labels "${RUNNER_LABELS:-}" --unattended --replace --work _work
fi
unset RUNNER_TOKEN
exec ./run.sh
