#!/usr/bin/env sh
# Build the prebuilt Tailwind stylesheet served from app/static/css/tailwind.min.css.
#
# Run this after adding or changing Tailwind classes in app/templates or
# app/static/js, then commit the regenerated CSS. Node is only needed here,
# never at runtime or in the Docker image. CI fails if the committed file is stale.
set -eu
cd "$(dirname "$0")/.."
TAILWIND_VERSION=3.4.19
npx --yes "tailwindcss@${TAILWIND_VERSION}" \
  --config tailwind.config.js \
  --input app/static/src/tailwind.css \
  --output app/static/css/tailwind.min.css \
  --minify
