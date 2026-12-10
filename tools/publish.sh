#!/usr/bin/env bash
# GitHub-only releases follow pay-to-play-wire 4c92a3b tools/ops/publish.sh.
# Prepare freezes clean source and qualifies exact bytes. Publish consumes that
# reviewable directory, uploads a draft, then verifies downloaded bytes first.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd -- "$root"
[[ $# == 1 && $1 =~ ^(prepare|release)$ ]] || exit 2
action=$1
[[ -v TAG_INPUT_ORIGIN && $TAG_INPUT_ORIGIN == 'command line' && -v TAG_INPUT && $TAG_INPUT =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] \
    || { printf '%s\n' 'Supply TAG=vX.Y.Z on the Make command line.' >&2; exit 2; }
tag=$TAG_INPUT
version=${tag#v}
source "$root/tools/inference_native.sh"
inference_diagnostic=''
inference_retirement_confirmed=true
inference_cancellation_status=0
scratch=''
finish() {
    local status=$? report_status=0 message=$inference_diagnostic
    trap - EXIT
    if [[ -n $scratch ]]; then message+="Release inputs and receipts retained at $scratch."$'\n'; fi
    if "$inference_retirement_confirmed" && [[ -n $message ]]; then
        inference_native 'release reporting' 10 stdio printf '%s' "$message" || report_status=$?
        if [[ $status == 0 ]]; then status=$report_status; fi
    fi
    exit "$status"
}
trap finish EXIT
native() {
    local operation=$1 budget=$2 status=0
    shift 2
    inference_native "$operation" "$budget" stdio "$@" || status=$?
    if ! "$inference_retirement_confirmed"; then
        if [[ $status == 0 ]]; then status=2; fi
        exit "$status"
    fi
    return "$status"
}
nested() {
    local operation=$1 status=0
    shift
    controller_native "$operation" untimed stdio "$@" || status=$?
    if ! "$inference_retirement_confirmed"; then
        if [[ $status == 0 ]]; then status=2; fi
        exit "$status"
    fi
    return "$status"
}
fail() { printf '%s\n' "$1" >&2; exit 2; }
private_directory() {
    [[ $1 == /* && $1 != / && ! $1 =~ [[:cntrl:],] && $(realpath -e -- "$1") == "$1" \
        && -d $1 && ! -L $1 && $(stat -c '%u:%a' -- "$1") == "$(id -u):700" ]] \
        || fail 'Release inputs require a canonical caller-owned mode 0700 directory below root without mount delimiters.'
}
# The documented default is local release work, never committed source.
# Caller overrides stay explicit and must already exist as private directories.
default_release_path() {
    local base="$root/release-artifacts" directory="$root/release-artifacts/$tag"
    if [[ $action == prepare && ! -e $base && ! -L $base ]]; then
        mkdir -m 700 -- "$base" || fail 'Cannot create private release-artifacts directory.'
    fi
    private_directory "$base"
    if [[ $action == prepare && ! -e $directory && ! -L $directory ]]; then
        mkdir -m 700 -- "$directory" || fail 'Cannot create private versioned release-artifacts directory.'
    fi
    private_directory "$directory"
    printf '%s\n' "$directory"
}
require_clean_source() {
    local checkout_status
    checkout_status=$(git status --porcelain) || fail 'Cannot inspect Git checkout status; no clean-source claim was established.'
    [[ -z $checkout_status ]] || fail 'Commit or remove pending checkout changes before preparing or publishing a release.'
}
require_unchanged_source() {
    local observed
    observed=$(git rev-parse HEAD) || fail 'Cannot inspect the source revision; retain these release inputs.'
    [[ $observed == "$commit" ]] || fail 'The source revision changed during release preparation; retain these inputs.'
    require_clean_source
}
require_clean_source
commit=$(git rev-parse HEAD) || fail 'Cannot inspect the committed source revision.'
shopt -s nullglob
notes=("$root"/notes/*_release_"$tag".md)
[[ ${#notes[@]} == 1 && -f ${notes[0]} && ! -L ${notes[0]} ]] \
    || fail 'Write exactly one authored notes/NNN_release_vX.Y.Z.md for this tag before committing the release source.'
note_path=${notes[0]#"$root"/}
if note_entry=$(git ls-tree --format='%(objectmode) %(objecttype) %(objectname)' "$commit" -- "$note_path"); then :; else
    fail 'Cannot inspect the authored release note in the committed source.'
fi
[[ $note_entry =~ ^100(644|755)\ blob\ [0-9a-f]{40}$ ]] \
    || fail 'The authored release note must be a regular file in the committed source.'
if ! git show "$commit:$note_path" | cmp -s -- "${notes[0]}" -; then
    fail 'The authored release note must match the file committed at the source revision.'
fi
wheel=linux_idmap-$version-py3-none-any.whl
sdist=linux_idmap-$version.tar.gz
lock=linux_idmap-$version-install.lock
record=linux_idmap-$version-release.json
manifest=linux_idmap-$version-sha256.json
names=("$wheel" "$sdist" "$lock" "$record" "$manifest")

if [[ $action == prepare ]]; then
    if [[ -v OUTPUT_INPUT_ORIGIN && $OUTPUT_INPUT_ORIGIN == 'command line' ]]; then
        [[ -v OUTPUT_INPUT && -n $OUTPUT_INPUT ]] \
            || fail 'OUTPUT cannot be empty; select an existing private directory or omit OUTPUT for release-artifacts/<tag>.'
        scratch=$OUTPUT_INPUT
        private_directory "$scratch"
    else
        scratch=$(default_release_path)
    fi
    [[ -z $(find "$scratch" -mindepth 1 -maxdepth 1 -print -quit) ]] || fail 'Release preparation OUTPUT must be empty; preserve preceding evidence separately.'
    source "$root/tools/wheelhouse_path.sh"
    select_wheelhouse
    require_wheelhouse_pool
    source "$root/tools/docker_context.sh"
    select_docker_context
    mkdir -m 700 -- "$scratch/artifacts"
    native 'capture committed release note' 30 git show "$commit:$note_path" > "$scratch/release-notes.md"
    nested 'release package build' env WHEELHOUSE_INPUT_ORIGIN='command line' WHEELHOUSE_INPUT="$wheelhouse_directory" OUTPUT_INPUT_ORIGIN='command line' OUTPUT_INPUT="$scratch/artifacts" bash "$root/tools/linux_idmap.sh" build > "$scratch/release-build.log" 2>&1
    [[ -f $scratch/artifacts/$wheel && -f $scratch/artifacts/$sdist ]] || fail 'TAG must match the built package version.'
    nested 'exact release artifact qualification' env WHEELHOUSE_INPUT_ORIGIN='command line' WHEELHOUSE_INPUT="$wheelhouse_directory" ARTIFACTS_INPUT_ORIGIN='command line' ARTIFACTS_INPUT="$scratch/artifacts" bash "$root/tools/linux_idmap.sh" package > "$scratch/release-test.log" 2>&1
    require_unchanged_source
    if [[ -v OUTPUT_INPUT_ORIGIN && $OUTPUT_INPUT_ORIGIN == 'command line' ]]; then
        printf 'Prepared exact artifacts, logs and authored release notes at %s. Review them, then run make publish/release TAG=%s ARTIFACTS=%q.\n' "$scratch" "$tag" "$scratch"
    else
        printf 'Prepared exact artifacts, logs and authored release notes at %s. Review them, then run make publish/release TAG=%s.\n' "$scratch" "$tag"
    fi
    exit
fi

if [[ -v ARTIFACTS_INPUT_ORIGIN && $ARTIFACTS_INPUT_ORIGIN == 'command line' ]]; then
    [[ -v ARTIFACTS_INPUT && -n $ARTIFACTS_INPUT ]] \
        || fail 'ARTIFACTS cannot be empty; select a reviewed private directory or omit ARTIFACTS for release-artifacts/<tag>.'
    publication_inputs=$ARTIFACTS_INPUT
    private_directory "$publication_inputs"
else
    publication_inputs=$(default_release_path)
fi
umask 077
scratch=$(mktemp -d -t container-tools-publication.XXXXXXXX)
mkdir -m 700 -- "$scratch/assets"
for name in "${names[@]}"; do
    native 'capture qualified artifact' 30 cp --no-dereference -- "$publication_inputs/artifacts/$name" "$scratch/assets/$name"
    [[ -f $scratch/assets/$name && ! -L $scratch/assets/$name ]] || fail 'Every release artifact must be a regular file without a link.'
done
for name in release-build.log release-test.log release-notes.md; do
    native 'capture release evidence' 30 cp --no-dereference -- "$publication_inputs/$name" "$scratch/$name"
    [[ -f $scratch/$name && ! -L $scratch/$name ]] || fail 'Release logs and authored notes must be regular files without links.'
done
if ! git show "$commit:$note_path" | cmp -s -- "$scratch/release-notes.md" -; then
    fail 'Prepared release prose differs from the committed authored note; prepare the intended source again.'
fi
[[ $(python3 -I -S -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["source_revision"])' "$scratch/assets/$record") == "$commit" ]] || fail 'Prepared artifacts must identify the current committed source.'

verify_qualified_artifacts() {
    local marker checksum name extra
    local -A qualified=()
    while read -r marker checksum name extra; do
        [[ $marker == QUALIFIED_SHA256 ]] || continue
        case "$name" in "$wheel"|"$sdist"|"$lock"|"$record"|"$manifest") ;; *) fail 'Qualification returned an unexpected artifact name.' ;; esac
        [[ -z $extra && $checksum =~ ^[0-9a-f]{64}$ && ! -v qualified["$name"] ]] \
            || fail 'Qualification returned a malformed or duplicate artifact receipt.'
        qualified["$name"]=$checksum
    done < "$scratch/release-test.log"
    [[ ${#qualified[@]} == 5 ]] || fail 'Exact installed-artifact qualification did not return all five artifact hashes.'
    for name in "${names[@]}"; do
        [[ $(sha256sum "$scratch/assets/$name" | cut -d ' ' -f1) == "${qualified[$name]}" ]] \
            || fail 'Release artifact bytes differ from the successful qualification receipt.'
    done
}
verify_qualified_artifacts
mapfile -t push_urls < <(git remote get-url --push --all origin)
[[ ${#push_urls[@]} == 1 ]] || fail 'Origin must have exactly one GitHub push URL.'
push_url=${push_urls[0]}
case "$push_url" in
    git@github.com:*|https://github.com/*|ssh://git@github.com/*) ;;
    *) fail 'Origin must use a canonical github.com push URL without embedded credentials.' ;;
esac
routing_status=0
native 'Git URL routing inspection' 30 git config --null --get-regexp '^url\..*\.(insteadof|pushinsteadof)$' > "$scratch/url-rewrites" || routing_status=$?
[[ $routing_status == 0 || $routing_status == 1 ]] || fail 'Cannot inspect Git URL routing; retain the response before retrying.'
while IFS= read -r -d '' rule; do
    [[ $rule == *$'\n'* ]] || fail 'Git returned malformed URL routing configuration.'
    prefix=${rule#*$'\n'}
    [[ $push_url != "$prefix"* ]] || fail 'A Git URL rewrite matches the captured destination; choose canonical routing before publication.'
done < "$scratch/url-rewrites"
native 'GitHub repository inspection' 30 gh repo view "$push_url" --json nameWithOwner --jq .nameWithOwner > "$scratch/repository"
repository=$(cat "$scratch/repository")
[[ $repository == numpde/container-tools ]] || fail 'Origin must identify numpde/container-tools.'
# GitHub's REST tag endpoint omits drafts; GraphQL includes both release states.
release_query='query($owner: String!, $name: String!, $tag: String!) {
    repository(owner: $owner, name: $name) {
        release(tagName: $tag) { databaseId tagName isDraft tagCommit { oid } }
    }
}'
resource_status=0
native 'existing GitHub release inspection' 30 gh api --hostname github.com graphql \
    -f owner="${repository%/*}" -f name="${repository#*/}" -f tag="$tag" -f query="$release_query" > "$scratch/existing-release" 2> "$scratch/existing-release.stderr" || resource_status=$?
release_observation=$(python3 -I -S -B "$root/tools/github_release.py" lookup "$resource_status" "$scratch/existing-release")
draft_id=
release_state=absent
case $release_observation in
    absent) ;;
    exists)
        observed_identity=$(python3 -I -S -B "$root/tools/github_release.py" identity "$tag" "$commit" "$scratch/existing-release") \
            || fail 'Cannot identify the release and its qualified source; no remote writes were attempted.'
        read -r draft_id release_state <<< "$observed_identity"
        validation=resumable-assets
        if [[ $release_state == published ]]; then validation=published-assets; fi
        native 'inspect resumable GitHub draft' 30 gh api --hostname github.com \
            "repos/$repository/releases/$draft_id" > "$scratch/existing-draft.json"
        python3 -I -S -B "$root/tools/github_release.py" "$validation" "$draft_id" "$tag" \
            "linux-idmap $version" "$scratch/release-notes.md" "$scratch/existing-draft.json" \
            "${names[@]}" release-build.log release-test.log > "$scratch/existing-assets"
        mkdir -- "$scratch/previously-uploaded"
        while IFS=$'\t' read -r asset_id name; do
            native 'acquire existing draft asset' 120 gh api --hostname github.com -H 'Accept: application/octet-stream' \
                "repos/$repository/releases/assets/$asset_id" > "$scratch/previously-uploaded/$name"
            qualified_file=$scratch/assets/$name
            if [[ $name == release-build.log || $name == release-test.log ]]; then qualified_file=$scratch/$name; fi
            cmp -- "$qualified_file" "$scratch/previously-uploaded/$name" \
                || fail 'Existing release bytes differ from the qualified release; no remote writes were attempted.'
        done < "$scratch/existing-assets"
        ;;
    *) fail 'Cannot establish release absence; inspect the retained response before retrying.' ;;
esac
if [[ $release_state == published ]]; then
    require_unchanged_source
    printf 'Confirmed already published https://github.com/%s/releases/tag/%s\n' "$repository" "$tag"
    exit
fi
if git show-ref --verify --quiet "refs/tags/$tag"; then
    tag_object=$(git rev-parse "refs/tags/$tag")
else
    git tag -a "$tag" "$commit" -m "Release linux-idmap $version"
    tag_object=$(git rev-parse "refs/tags/$tag")
fi
[[ $(git rev-parse "$tag_object^{}") == "$commit" ]] || fail 'The existing local tag identifies another source commit.'
require_unchanged_source
# Use the existing gh identity for this HTTPS push only; never rewrite host
# credential configuration or carry tokens into build/test containers.
native 'release tag push' 120 git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push "$push_url" "$tag_object:refs/tags/$tag"
if [[ -z $draft_id ]]; then
    native 'draft release creation' 120 gh release create "$tag" --repo "$repository" --verify-tag --draft --title "linux-idmap $version" \
        --notes-file "$scratch/release-notes.md" "$scratch/assets/"* "$scratch/release-build.log" "$scratch/release-test.log"
    native 'created draft identification' 30 gh api --hostname github.com graphql \
        -f owner="${repository%/*}" -f name="${repository#*/}" -f tag="$tag" -f query="$release_query" > "$scratch/created-draft.json"
    observed_identity=$(python3 -I -S -B "$root/tools/github_release.py" identity "$tag" "$commit" "$scratch/created-draft.json")
    read -r draft_id release_state <<< "$observed_identity"
    [[ $release_state == draft ]] || fail 'The created release is already public; retry to verify it without publication writes.'
else
    for name in "${names[@]}" release-build.log release-test.log; do
        [[ ! -f $scratch/previously-uploaded/$name ]] || continue
        qualified_file=$scratch/assets/$name
        if [[ $name == release-build.log || $name == release-test.log ]]; then qualified_file=$scratch/$name; fi
        native 'upload missing qualified draft asset' 120 gh api --hostname github.com --method POST \
            -H 'Content-Type: application/octet-stream' \
            "https://uploads.github.com/repos/$repository/releases/$draft_id/assets?name=$name" --input "$qualified_file"
    done
fi
native 'uploaded draft inspection' 30 gh api --hostname github.com "repos/$repository/releases/$draft_id" > "$scratch/draft.json"
python3 -I -S -B "$root/tools/github_release.py" assets "$draft_id" "$tag" "linux-idmap $version" "$scratch/release-notes.md" "$scratch/draft.json" \
    "${names[@]}" release-build.log release-test.log > "$scratch/draft.assets"
mkdir -- "$scratch/downloaded"
while IFS=$'\t' read -r asset_id name; do
    native 'uploaded draft asset acquisition' 120 gh api --hostname github.com -H 'Accept: application/octet-stream' \
        "repos/$repository/releases/assets/$asset_id" > "$scratch/downloaded/$name"
done < "$scratch/draft.assets"
for name in "${names[@]}"; do
    cmp -- "$scratch/assets/$name" "$scratch/downloaded/$name" \
        || fail 'Downloaded artifact differs from the qualified bytes; retain the draft for inspection.'
done
for name in release-build.log release-test.log; do
    cmp -- "$scratch/$name" "$scratch/downloaded/$name" \
        || fail 'Downloaded qualification log differs; retain the draft for inspection.'
done
native 'verified release publication' 30 gh api --hostname github.com --method PATCH "repos/$repository/releases/$draft_id" -F draft=false > "$scratch/published.json"
python3 -I -S -B "$root/tools/github_release.py" published "$draft_id" "$tag" "$scratch/published.json"
printf 'Published https://github.com/%s/releases/tag/%s\n' "$repository" "$tag"
