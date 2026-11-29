#!/bin/bash
# Apply the reference solution and migrate the shipped production history.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd /app
git apply --whitespace=nowarn "$HERE/plentiful-currencies.patch"
plentiful db upgrade
