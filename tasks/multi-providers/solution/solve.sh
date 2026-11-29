#!/bin/bash
# Apply the reference solution to the shipped app and migrate production.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd /app
git apply --whitespace=nowarn "$HERE/plentiful-providers.patch"
plentiful db upgrade
