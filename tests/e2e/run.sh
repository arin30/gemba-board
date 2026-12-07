#!/usr/bin/env bash
# The rehearsal: one work item goes from its capture to its merge, with a stand-in agent and a stand-in forge.
# docs/rehearsal.md tells what the rehearsal shows. It needs Docker and about 10 minutes.
#
#   tests/e2e/run.sh
#
# The script prints PASS or FAIL in its last lines and ends with 0 only for PASS. Docker removes the container.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

docker build -q -t gemba-board-rehearsal-base .
docker build -q -t gemba-board-rehearsal -f tests/e2e/Dockerfile .
docker run --rm gemba-board-rehearsal
