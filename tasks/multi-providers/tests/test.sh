#!/bin/bash

# Verifier for multi-providers. Runs with no network; pytest and
# pytest-json-ctrf are in the image (environment/Dockerfile).
#
# APP_DIR (default /app) is the control plane under test. TESTS_DIR defaults to
# the directory this script is in (/tests under Harbor).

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

# The instruction says so: the three provider clients are restored before grading.
for name in aws baseten fireworks; do
  cp "$TESTS_DIR/providers/$name.py" "$APP_DIR/plentiful/providers/$name.py"
done
find "$APP_DIR/plentiful/providers" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null

# Nothing in the environment may point the app at another database or fleet.
unset PLENTIFUL_VAR_DIR PLENTIFUL_DB PLENTIFUL_AWS_STATE PLENTIFUL_AWS_REGION \
      PLENTIFUL_AWS_ACCOUNT_ID PLENTIFUL_MAX_START_ATTEMPTS PLENTIFUL_OPS_EMAIL \
      PLENTIFUL_LOW_QUOTA_THRESHOLD PLENTIFUL_API_PAGE_SIZE PLENTIFUL_API_MAX_PAGE_SIZE \
      PLENTIFUL_ADMIN_TOKEN PLENTIFUL_AWS_BILLS_DIR PLENTIFUL_LEGACY_COSTING \
      PLENTIFUL_COST_RATE_SOURCES PLENTIFUL_ZONE_HEALTH_WINDOW_DAYS \
      PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT PLENTIFUL_ZONE_HEALTH_MIN_INSTANCES

export PYTHONDONTWRITEBYTECODE=1

# The tests keep their var directories under pytest's tmp path, never in $APP_DIR/var.
cd "$TESTS_DIR" || exit 0
"$PYTHON" -m pytest "$TESTS_DIR" \
  -c "$TESTS_DIR/pytest.ini" --rootdir "$TESTS_DIR" \
  -p no:cacheprovider \
  --ctrf "$LOG_DIR/ctrf.json" \
  -rA -v --durations=15
PYTEST_EXIT_CODE=$?

if [ $PYTEST_EXIT_CODE -eq 0 ]; then
  echo 1 > "$LOG_DIR/reward.txt"
else
  echo 0 > "$LOG_DIR/reward.txt"
fi

exit 0
