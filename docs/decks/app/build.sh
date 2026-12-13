#!/bin/sh
# Stage the multi-deck Databricks App: home page at /, one folder per deck. Usage: build.sh [OUT_DIR] (default /tmp/ontos-decks-app)
set -eu
HERE=$(cd "$(dirname "$0")" && pwd); DECKS=$(dirname "$HERE"); OUT=${1:-/tmp/ontos-decks-app}
rm -rf "$OUT"; mkdir -p "$OUT"
cp "$HERE/index.html" "$HERE/deck.html" "$HERE/app.yaml" "$HERE/ontos-logo.svg" "$HERE/favicon.ico" "$OUT/"
for pair in pitch:ontos-pitch ontologies:ontos-ontologies access-policies:access-policies-odrl arf:arf; do
  name=${pair%%:*}; src=$DECKS/${pair#*:}
  # Not every deck is checked in; skip the ones that aren't here.
  [ -f "$src/deck.html" ] || { echo "skip $name (no $src/deck.html)"; continue; }
  mkdir -p "$OUT/$name/assets"
  cp "$src/deck.html" "$src/speaker-notes.html" "$OUT/$name/"
  cp "$src/assets/"* "$OUT/$name/assets/"
done
echo "staged $OUT"
