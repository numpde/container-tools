#!/usr/bin/env bash
# Compare the exact locked binaries independently of the historical snapshot.
set -euo pipefail
inputs=$(mktemp -d)
trap 'rm -rf -- "$inputs"' EXIT
jq -er '(.packages // [.])[] | select(.file | endswith(".deb")) |
    [.name, .version, .sha256] | @tsv' "$2" | LC_ALL=C sort > "$inputs/locked"
cut -f1 "$inputs/locked" | docker run -i --rm --pull never --read-only --user "$(id -u):$(id -g)" \
    --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --cpus 2 --memory 512m \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=256m "$1" bash -euo pipefail -c '
    . /etc/os-release
    [[ $VERSION_CODENAME == bookworm ]]
    mapfile -t packages
    for name in "${packages[@]}"; do [[ $name =~ ^[a-z0-9][a-z0-9+.-]+$ ]]; done
    mkdir -p /tmp/lists/partial
    sed "s|http://|https://|g" /etc/apt/sources.list.d/debian.sources > /tmp/debian.sources
    printf "%s\n" "Dir::Etc::sourcelist \"/tmp/debian.sources\";" "Dir::Etc::sourceparts \"-\";" \
        "Dir::State::lists \"/tmp/lists\";" "#clear APT::Update::Post-Invoke;" > /tmp/apt.conf
    apt-get -c /tmp/apt.conf -o Acquire::Retries=3 --error-on=any update >&2
    apt-cache -c /tmp/apt.conf --no-all-versions show "${packages[@]}"
' | awk '/^Package: / {name=$2} /^Version: / {version=$2} /^SHA256: / {print name "\t" version "\t" $2}' \
    | LC_ALL=C sort > "$inputs/current"
diff -u --label locked --label bookworm "$inputs/locked" "$inputs/current"
