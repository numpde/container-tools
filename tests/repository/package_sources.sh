#!/usr/bin/env bash
set -euo pipefail
check=$(realpath .github/actions/package-sources/check.sh)
repo=$(mktemp -d)
trap 'rm -rf -- "$repo"' EXIT
cd "$repo"
git init -q
mkdir -p containers/checks
echo 'https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/tool.apk' > containers/checks/apk.lock.json
cat > build.sh <<'EOF'
https://snapshot.debian.org/archive/debian-security/20261227T000000Z/pool/updates/main/e/expat/libexpat1.deb
https://deb.debian.org/debian/dists/bookworm/InRelease
https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/APKINDEX.tar.gz
EOF
git add .
bash "$check"
cat >> build.sh <<'EOF'
https://deb.debian.org/debian/pool/main/m/make-dfsg/$filename
https://example.invalid/other/package.deb
https://example.invalid/tool.apk?token=private
EOF
status=0
output=$(bash "$check" 2>&1) || status=$?
if [[ $status != 1 || $output == *private* ]]; then exit 1; fi
for line in 4 5 6; do
    grep -q "^build.sh:$line:" <<< "$output"
done
