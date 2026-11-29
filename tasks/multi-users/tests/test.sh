#!/bin/bash

# Verifier for multi-users. Runs with no network; pytest and
# pytest-json-ctrf are in the image (environment/Dockerfile).
#
# APP_DIR (default /app) is the control plane under test. TESTS_DIR defaults to
# the directory this script is in (/tests under Harbor). The tests never touch
# $APP_DIR/var: they unpack seed-var.tar.gz and app-data-snapshot.tar.gz into pytest's
# temporary directory, run `plentiful db upgrade` there and work on copies.

APP_DIR="${APP_DIR:-/app}"
TESTS_DIR="${TESTS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
LOG_DIR="${LOG_DIR:-/logs/verifier}"
PYTHON="${PYTHON:-python3}"

mkdir -p "$LOG_DIR"
echo 0 > "$LOG_DIR/reward.txt"

# Keep the agent's whole change as one file next to the reward, for review.
if [ -d "$APP_DIR/.git" ]; then
  (cd "$APP_DIR" && git add -A -N . && git diff HEAD -- . ':(exclude)var') \
    > "$LOG_DIR/agent.patch" 2>/dev/null
fi

# Nothing in the environment may point the app at another database or fleet.
unset PLENTIFUL_VAR_DIR PLENTIFUL_DB PLENTIFUL_AWS_STATE PLENTIFUL_AWS_REGION \
      PLENTIFUL_AWS_ACCOUNT_ID PLENTIFUL_MAX_START_ATTEMPTS PLENTIFUL_OPS_EMAIL \
      PLENTIFUL_LOW_QUOTA_THRESHOLD PLENTIFUL_API_PAGE_SIZE PLENTIFUL_API_MAX_PAGE_SIZE \
      PLENTIFUL_ADMIN_TOKEN PLENTIFUL_AWS_BILLS_DIR PLENTIFUL_LEGACY_COSTING \
      PLENTIFUL_COST_RATE_SOURCES PLENTIFUL_ZONE_HEALTH_WINDOW_DAYS \
      PLENTIFUL_ZONE_LOSS_THRESHOLD_PERCENT PLENTIFUL_ZONE_HEALTH_MIN_INSTANCES \
      PLENTIFUL_WEBHOOKS_DIR PLENTIFUL_AUTH_CACHE_TTL_S

export PYTHONDONTWRITEBYTECODE=1
export PYTHONHASHSEED=0

# The tests are mounted read-only; pytest's temporary directories go elsewhere.
BASETEMP="$(mktemp -d "${TMPDIR:-/tmp}/plentiful-verifier.XXXXXX")"

# The app is installed in the image (editable), so it is importable from anywhere and
# `plentiful` on PATH runs whatever is in $APP_DIR.
cd "$TESTS_DIR" || exit 0
"$PYTHON" -m pytest "$TESTS_DIR" \
  -c "$TESTS_DIR/pytest.ini" --rootdir "$TESTS_DIR" \
  -p no:cacheprovider \
  --basetemp "$BASETEMP" \
  --ctrf "$LOG_DIR/ctrf.json" \
  -rA -v --durations=15
PYTEST_EXIT_CODE=$?

rm -rf "$BASETEMP"

if [ $PYTEST_EXIT_CODE -eq 0 ]; then
  echo 1 > "$LOG_DIR/reward.txt"
else
  echo 0 > "$LOG_DIR/reward.txt"
fi

exit 0
