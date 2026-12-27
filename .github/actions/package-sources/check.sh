#!/usr/bin/env bash
# Report locations only. A URL or the surrounding source may contain credentials.
set -euo pipefail
snapshot='https://snapshot\.debian\.org/archive/(debian|debian-security)/[0-9]{8}T[0-9]{6}Z/pool/'
archive='[^[:space:]"<>\x27]+\.(deb|apk)\b'
mirror='[^/[:space:]"<>\x27]+/debian(-security)?/pool/'

# The advisory catalogue records history. The API retains its APK lock and
# archives together and uses the original URLs only to populate a release.
cd "$(git rev-parse --show-toplevel)"
if git grep -niIoP --no-color -e "(?!$snapshot)https?://(?=$archive|$mirror)" -- . \
    ':!tests/**' ':!repository_checks/**' ':!docs/**' ':!notes/**' ':!*.md' \
    ':!requirements/checker-advisories.json' ':!containers/checks/apk.lock.json'; then
    echo 'Direct OS archive URL above. Use a dated Debian snapshot or retain the verified APKs before locking them.' >&2
    exit 1
else
    status=$?
    if [[ $status != 1 ]]; then exit "$status"; fi
fi
