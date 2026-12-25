#!/usr/bin/env bash
# Convenience script: place Model_Byelaws_2014.pdf then build the FAISS index.
#
# Usage:
#   ./scripts/setup_byelaw_index.sh /path/to/Model_Byelaws_2014.pdf
set -e

SRC="$1"
DEST_DIR="$(dirname "$0")/../data/byelaws"
DEST="$DEST_DIR/Model_Byelaws_2014.pdf"

if [ -z "$SRC" ]; then
  echo "Usage: $0 /path/to/Model_Byelaws_2014.pdf"
  exit 1
fi

mkdir -p "$DEST_DIR"
cp "$SRC" "$DEST"
echo "Copied Bye-laws PDF to $DEST"

echo "Building FAISS index (this downloads the embedding model on first run)..."
export FLASK_APP=run.py
flask build-byelaw-index
echo "Done. The ByeLaw AI Assistant is ready to use."
