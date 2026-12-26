#!/bin/bash
# DISABLED — do not wipe production article/purchase history.
#
# This script previously TRUNCATE'd articles, purchases, jobs, logs, corpus, etc.
# That caused client-visible data loss (e.g. pre-2026-09-05 articles).
# Clearing operational history is permanently blocked.
#
# If you truly need a wipe for a disposable env, do it manually with an
# explicit SQL session after taking a backup — do not re-enable this script.
set -euo pipefail

echo "REFUSED: scripts/vps_clear_history.sh is disabled."
echo "It will not truncate articles, purchases, jobs, or related tables."
echo "Production history must not be cleared by this script."
exit 1
