#!/usr/bin/env bash
# Build the static site and deploy it to the fishmap Cloudflare Pages project.
# Uses the local wrangler login; no Cloudflare secrets are stored in the repo.

set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v wrangler >/dev/null 2>&1; then
  echo "wrangler not found in PATH. Install it with 'npm install -g wrangler'." >&2
  exit 1
fi

python3 scripts/export_static.py
wrangler pages deploy dist --project-name fishmap --branch main
