#!/bin/bash

# Verifier for multi-currencies. Runs with no network; pytest and
# pytest-json-ctrf are in the image (environment/Dockerfile).
#
# APP_DIR (default /app) is the control plane under test. TESTS_DIR defaults to
# the directory this script is in (/tests under Harbor). LOG_DIR and PYTHON can be
# overridden for local runs.

APP_DIR="${APP_DIR:-/app}"
TESTS_DIR="${TESTS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
LOG_DIR="${LOG_DIR:-/logs/verifier}"
PYTHON="${PYTHON:-python3}"

mkdir -p "$LOG_DIR"
echo 0 > "$LOG_DIR/reward.txt"

# Keep the agent's whole change as one file next to the reward, for review.
if [ -d "$APP_DIR/.git" ]; then
  (cd "$APP_DIR" && git add -A -N . && git diff HEAD) > "$LOG_DIR/agent.patch" 2>/dev/null
fi

# Nothing in the environment may point the app at another database or change its rules.
unset PLENTIFUL_VAR_DIR PLENTIFUL_DB PLENTIFUL_AWS_STATE PLENTIFUL_AWS_REGION \
      PLENTIFUL_AWS_ACCOUNT_ID PLENTIFUL_MAX_START_ATTEMPTS PLENTIFUL_OPS_EMAIL \
      PLENTIFUL_LOW_QUOTA_THRESHOLD PLENTIFUL_API_PAGE_SIZE PLENTIFUL_API_MAX_PAGE_SIZE \
      PLENTIFUL_ADMIN_TOKEN PLENTIFUL_LEGACY_COSTING PLENTIFUL_COST_RATE_SOURCES \
      PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT

export PYTHONDONTWRITEBYTECODE=1

# The tests keep their var directories under pytest's tmp path, never in $APP_DIR/var.
cd "$TESTS_DIR" || exit 0
"$PYTHON" -m pytest "$TESTS_DIR" \
  -c "$TESTS_DIR/pytest.ini" --rootdir "$TESTS_DIR" \
  -p no:cacheprovider \
  --basetemp "${VERIFIER_TMP:-/tmp/plentiful-verifier}" \
  --ctrf "$LOG_DIR/ctrf.json" \
  -rA -v --durations=20
PYTEST_EXIT_CODE=$?

if [ $PYTEST_EXIT_CODE -eq 0 ]; then
  echo 1 > "$LOG_DIR/reward.txt"
else
  echo 0 > "$LOG_DIR/reward.txt"
fi

exit 0
