#!/bin/bash
# Start the Console with the settings in .env.local. That file holds credentials
# and is ignored by Git; this script must never contain any.
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f .env.local ]]; then
  printf '缺少 .env.local。请先运行：cp .env.example .env.local，再填入自己的配置。\n' >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
source ./.env.local
set +a

exec ./start-console.command
