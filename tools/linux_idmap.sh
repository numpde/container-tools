#!/usr/bin/env bash
# Explicit wheel acquisition, installed tests and committed-source package builds.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
printing=false
if [[ $# -gt 0 && $1 == --print ]]; then printing=true; shift; fi
if [[ $# != 1 ]]; then printf '%s\n' 'Supply one linux-idmap target from make help.' >&2; exit 2; fi
action=$1
case "$action" in download|check|build|package) ;;
    *) printf 'Cannot select linux-idmap operation %q. Use make help.\n' "$action" >&2; exit 2 ;;
esac
source "$root/tools/base_image.sh"
source "$root/tools/wheelhouse_path.sh"
select_wheelhouse
uid=$(id -u)
gid=$(id -g)
if [[ $uid == 0 || $gid == 0 || $root =~ [[:cntrl:],] ]]; then
    printf '%s\n' 'Cannot mount linux-idmap inputs: use a nonzero UID/GID and repository path without control characters or commas.' >&2
    exit 2
fi
if [[ $action != download ]]; then
    require_wheelhouse_pool
elif ! "$printing"; then
    source "$root/tools/acquisition_interface.sh"
    select_acquisition_interface
    mkdir -p -- "$wheelhouse_directory"
fi
case "$action" in
    package)
        if [[ ! -v ARTIFACTS_INPUT_ORIGIN || $ARTIFACTS_INPUT_ORIGIN != 'command line' || ! -v ARTIFACTS_INPUT || -z $ARTIFACTS_INPUT || -L $ARTIFACTS_INPUT ]]; then
            printf '%s\n' 'Cannot qualify release artifacts: select ARTIFACTS as an existing owned directory on the Make command line.' >&2
            exit 2
        fi
        if ! IFS= read -r -d '' artifacts < <(realpath -ze -- "$ARTIFACTS_INPUT"); then
            printf '%s\n' 'Cannot resolve release ARTIFACTS: the selected directory must already exist.' >&2
            exit 2
        fi
        if [[ $artifacts == / || $artifacts =~ [[:cntrl:],] || ! -d $artifacts || $(stat -c %u -- "$artifacts") != "$uid" ]]; then
            printf '%s\n' 'Cannot grant release ARTIFACTS: select a caller-owned directory below the filesystem root without mount delimiters.' >&2
            exit 2
        fi
        if "$printing"; then printf '%s\n' 'Package qualification captures clean committed HEAD before dispatch; use make tests/package WHEELHOUSE=... ARTIFACTS=... .'; exit; fi
        ;;
    build)
        if "$printing"; then printf '%s\n' 'Package build captures clean committed HEAD before dispatch; use make package/build WHEELHOUSE=... .'; exit; fi
        if [[ ! -v OUTPUT_INPUT_ORIGIN || $OUTPUT_INPUT_ORIGIN != 'command line' || ! -v OUTPUT_INPUT || -z $OUTPUT_INPUT || -L $OUTPUT_INPUT ]]; then
            printf '%s\n' 'Cannot build release artifacts: select OUTPUT as an existing empty owned directory on the Make command line.' >&2
            exit 2
        fi
        if ! IFS= read -r -d '' release_output < <(realpath -ze -- "$OUTPUT_INPUT"); then
            printf '%s\n' 'Cannot resolve release OUTPUT: the selected directory must already exist.' >&2
            exit 2
        fi
        if [[ $release_output == / || $release_output =~ [[:cntrl:],] || ! -d $release_output \
            || $(stat -c %u -- "$release_output") != "$uid" || $(stat -c %a -- "$release_output") != 700 \
            || -n $(find "$release_output" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
            printf '%s\n' 'Cannot grant release OUTPUT: select a private empty caller-owned mode 0700 directory below the filesystem root without mount delimiters.' >&2
            exit 2
        fi
        ;;
esac

if [[ $action == build || $action == package ]]; then
    if ! checkout_status=$(git -C "$root" status --porcelain); then
        printf '%s\n' 'Cannot capture release inputs: Git checkout status could not be inspected.' >&2; exit 2
    fi
    if [[ -n $checkout_status ]]; then
        printf '%s\n' 'Cannot capture release inputs: commit or remove pending changes before capturing HEAD.' >&2; exit 2
    fi
    revision=$(git -C "$root" rev-parse HEAD)
fi

source "$root/tools/checker_operation.sh"
if "$printing"; then
    checker_host_uid=$uid checker_host_gid=$gid
else
    checker_begin
    checker_host_identity "$base_image" python3 "$uid" "$gid" || {
        printf '%s\n' 'Cannot map the artifact owner into the selected engine.' >&2; exit 2;
    }
fi
source_root=$root
if [[ $action == build || $action == package ]]; then
    source_root=$operation_directory/source
    mkdir -- "$source_root"
    checker_call 'committed package source capture' 30 stdio git -C "$root" -c tar.umask=0022 archive --format=tar \
        --output="$operation_directory/source.tar" "$revision" packages/linux-idmap requirements tools
    tar --same-permissions -xf "$operation_directory/source.tar" -C "$source_root"
    bash "$root/tools/verify_git_archive.sh" "$root" "$revision" "$source_root" \
        packages/linux-idmap requirements tools
fi

worker=(--pull never --read-only --user "$checker_host_uid:$checker_host_gid" --cap-drop ALL --security-opt no-new-privileges:true
    --cpus 2 --memory 1g --memory-swap 1g --pids-limit 128
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=256m --workdir /workspace
    --env CONTAINER_TOOLS_IN_CONTAINER=1
    --env PYTHONDONTWRITEBYTECODE=1 --env PYTHONPATH=/workspace
    --mount "type=bind,src=$source_root/tools,dst=/workspace/tools,readonly")
if [[ $action != build ]]; then
    worker+=(--mount "type=bind,src=$source_root/requirements/linux-idmap-build.lock,dst=/idmap-build.lock,readonly")
fi
if [[ $action == download ]]; then
    if "$printing"; then
        download=(bash "$root/tools/docker.sh" --print run --proxy-user "$uid:$gid")
    else
        download=(checker_download)
    fi
    "${download[@]}" "${worker[@]}" --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse" \
        --entrypoint python3 "$base_image" -B -m tools.wheelhouse download --pool /wheelhouse --lock /idmap-build.lock
    exit
fi
worker+=(--network none --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly")
if [[ $action == check ]]; then
    worker+=(--entrypoint python3 "$base_image" -B -m tools.wheelhouse check --pool /wheelhouse --lock /idmap-build.lock)
    if "$printing"; then
        if ! docker_client_prepare print; then printf '%s' "$docker_client_diagnostic" >&2; exit 2; fi
        printf '%q ' "${engine[@]}" create --label org.container-tools.operation=PRINT --cidfile /tmp/container-tools.PRINT/container.cid "${worker[@]}"
        printf '\n'
        exit
    fi
    checker_run 60 "${worker[@]}"
    exit
fi

if [[ $action == package ]]; then
    checker_run untimed "${worker[@]}" --init --tmpfs /runtime:rw,nosuid,nodev,exec,size=256m,mode=1777 \
        --mount "type=bind,src=$source_root/packages/linux-idmap,dst=/committed-package,readonly" \
        --mount "type=bind,src=$artifacts,dst=/artifacts,readonly" \
        --entrypoint python3 "$base_image" -B -m tools.package --artifacts /artifacts --revision "$revision" --source /committed-package
else
    checker_run 900 "${worker[@]}" --mount "type=bind,src=$source_root/packages/linux-idmap,dst=/package,readonly" \
        --mount "type=bind,src=$source_root/requirements,dst=/requirements,readonly" \
        --mount "type=bind,src=$release_output,dst=/output" \
        --entrypoint python3 "$base_image" -B -m tools.core_environment --pool /wheelhouse \
        --source /package --build-lock /requirements/linux-idmap-build.lock --output /output --revision "$revision"
fi
if observed=$(git -C "$root" rev-parse HEAD) && checkout_status=$(git -C "$root" status --porcelain); then :; else
    printf '%s\n' 'Cannot confirm release inputs: Git could not inspect the source after the operation.' >&2; exit 2
fi
if [[ $observed != "$revision" || -n $checkout_status ]]; then
    printf '%s\n' 'Cannot confirm release inputs: the source changed during the operation.' >&2; exit 2
fi
