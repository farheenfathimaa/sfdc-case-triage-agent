#!/usr/bin/env bash
# Build a Metadata API deployable zip for the Case Triage Agent permission set.
#
# Usage:
#   bash scripts/build_permissionset_zip.sh
#
# Output:
#   dist/Case_Triage_Agent.zip
#
# Upload the zip through Salesforce Workbench (Migration -> Deploy) or deploy it
# with any Metadata API client. The zip contains:
#   unpackaged/package.xml
#   unpackaged/permissionsets/Case_Triage_Agent.permissionset
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/salesforce/Case_Triage_Agent.permissionset-meta.xml"
MANIFEST="$ROOT/salesforce/package.xml"
OUT_DIR="$ROOT/dist"
OUT="$OUT_DIR/Case_Triage_Agent.zip"

for file in "$SOURCE" "$MANIFEST"; do
    if [[ ! -f "$file" ]]; then
        echo "Missing required file: $file" >&2
        exit 1
    fi
done

if ! command -v zip >/dev/null 2>&1; then
    echo "The 'zip' command is required. Install it and retry." >&2
    exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/unpackaged/permissionsets" "$OUT_DIR"
cp "$MANIFEST" "$STAGE/unpackaged/package.xml"
cp "$SOURCE" "$STAGE/unpackaged/permissionsets/Case_Triage_Agent.permissionset"

rm -f "$OUT"
(cd "$STAGE" && zip -q -r "$OUT" unpackaged)

echo "Built $OUT"
echo "Upload it in Workbench: Migration -> Deploy -> choose this zip."
