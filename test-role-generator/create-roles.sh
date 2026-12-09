#!/usr/bin/env bash
# Creates a Teleport role for each name in roles.txt using `tctl create`.
#
# Usage:
#   ./create-roles.sh [roles-file]
#
# Env vars:
#   FORCE=1    use `tctl create -f` to overwrite existing roles
#   DRY_RUN=1  print the role YAML instead of creating it
set -euo pipefail

ROLES_FILE="${1:-$(dirname "$0")/roles.txt}"
FORCE_FLAG=""
[[ "${FORCE:-0}" == "1" ]] && FORCE_FLAG="-f"

if [[ ! -f "$ROLES_FILE" ]]; then
  echo "Roles file not found: $ROLES_FILE" >&2
  exit 1
fi

if [[ "${DRY_RUN:-0}" != "1" ]] && ! command -v tctl >/dev/null 2>&1; then
  echo "tctl not found in PATH" >&2
  exit 1
fi

created=0
failed=0

while IFS= read -r role || [[ -n "$role" ]]; do
  # Trim whitespace; skip blank lines and comments
  role="$(echo "$role" | xargs)"
  [[ -z "$role" || "$role" == \#* ]] && continue

  yaml=$(cat <<EOF
kind: role
version: v7
metadata:
  name: ${role}
  description: "Test role ${role}"
  labels:
    purpose: test
spec:
  allow:
    logins: []
    node_labels: {}
  deny: {}
EOF
)

  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    echo "---"
    echo "$yaml"
    continue
  fi

  if echo "$yaml" | tctl create $FORCE_FLAG >/dev/null; then
    echo "created: $role"
    created=$((created + 1))
  else
    echo "FAILED:  $role" >&2
    failed=$((failed + 1))
  fi
done < "$ROLES_FILE"

if [[ "${DRY_RUN:-0}" != "1" ]]; then
  echo "Done. Created: $created, Failed: $failed"
  [[ $failed -eq 0 ]] || exit 1
fi
