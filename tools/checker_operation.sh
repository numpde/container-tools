#!/usr/bin/env bash
# One private engine operation owns its mounts, client, and labeled containers.
# Cleanup ordering follows dapp32 tools/compose_cleanup.sh at 911d45d:
# retire owned resources, verify absence, then release mounted host inputs.

source "$root/tools/docker_context.sh"
source "$root/tools/inference_native.sh"

checker_begin() {
    operation_directory=$(umask 077; mktemp -d /tmp/container-tools.XXXXXXXX) || return "$?"
    operation_label="org.container-tools.operation=${operation_directory##*/}"
    docker_client_directory=
    inference_retirement_confirmed=true
    create_pending=false
    retain_operation=false
    checker_containers=()
    operation_container=
    operation_diagnostic=
    operation_success=
    trap checker_finish EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    if docker_client_prepare run; then :; else
        operation_diagnostic+=$docker_client_diagnostic
        return 2
    fi
}

checker_call() {
    local status=0
    if ! "$inference_retirement_confirmed"; then
        retain_operation=true
        operation_diagnostic+=$'Cannot dispatch another checker client: previous local process retirement is unconfirmed.\n'
        return 2
    fi
    if inference_native "$@"; then :; else status=$?; fi
    operation_diagnostic+=$inference_diagnostic
    if ! "$inference_retirement_confirmed"; then retain_operation=true; fi
    if [[ $inference_cancellation_status != 0 ]]; then return "$inference_cancellation_status"; fi
    return "$status"
}

# The transport owns its proxy and worker. Forward cancellation and wait for
# both to retire before releasing the identity probe and the client.
checker_download() {
    local status=0
    controller_native 'dependency acquisition' untimed stdio bash "$root/tools/docker.sh" run \
        --proxy-user "$checker_user" "$@" || status=$?
    operation_diagnostic+=$inference_diagnostic
    if [[ $status != 0 ]]; then return "$status"; fi
    "$inference_retirement_confirmed" || return 2
}

checker_metadata() {
    local receipt=$1 status=0
    shift
    checker_call 'checker metadata' 30 stdio bash -eu -c '
        receipt=$1; shift
        umask 077
        ulimit -f 4
        exec "$@" > "$receipt" 2> "$receipt.stderr"
    ' bash "$receipt" "${engine[@]}" "$@" || status=$?
    if [[ $status != 0 ]] || ! operation_private_receipt "$receipt" || ! operation_private_receipt "$receipt.stderr"; then
        retain_operation=true
        printf -v operation_diagnostic '%sCannot confirm checker %s (status %s). Inspect %q and its .stderr if present, each capped at 4096 bytes.\n' \
            "$operation_diagnostic" "$1" "$status" "$receipt"
        if [[ $status == 0 ]]; then return 2; fi
        return "$status"
    fi
}

checker_create() {
    local identifier receipt cid status=0 sequence=$((${#checker_containers[@]} + 1))
    operation_container=
    receipt=$operation_directory/create-$sequence
    cid=$operation_directory/container-$sequence.cid
    create_pending=true
    checker_metadata "$receipt" create --label "$operation_label" --cidfile "$cid" "$@" || status=$?
    # A failed create may still have published an exact identity. That pair
    # authorizes cleanup alone. Unjoined clients may still be writing.
    if ! "$inference_retirement_confirmed"; then return "$status"; fi
    if ! operation_private_receipt "$receipt" || ! IFS= read -r identifier < "$receipt" \
        || ! operation_container_receipt "$identifier" "$cid" \
        || ! cmp -s "$receipt" <(printf '%s\n' "$identifier"); then
        printf -v operation_diagnostic '%sCannot confirm checker create output and private CID receipt at %q (status %s).\n' "$operation_diagnostic" "$operation_directory" "$status"
        if [[ $status == 0 ]]; then return 2; fi
        return "$status"
    fi
    if [[ " ${checker_containers[*]} " == *" $identifier "* ]]; then
        operation_diagnostic+=$'Checker create repeated an admitted container ID.\n'
        return 2
    fi
    checker_containers+=("$identifier")
    if [[ $status != 0 ]]; then return "$status"; fi
    create_pending=false
    operation_container=$identifier
}

checker_run() {
    local budget=$1
    shift
    checker_create "$@" || return "$?"
    checker_call 'checker container attachment' "$budget" stdio "${engine[@]}" start --attach "$operation_container"
}

# Find the container identity that writes as the calling host user. The probe
# uses the same selected engine as the worker and carries no host mounts.
checker_begin_with_identity() {
    checker_begin || return "$?"
    local image=$1 host_uid=$2 host_gid=$3 pid receipt=$operation_directory/identity-pid
    checker_create --pull never --network none --read-only --user 0:0 --cap-drop ALL \
        --security-opt no-new-privileges:true --cpus 1 --memory 64m --memory-swap 64m --pids-limit 16 \
        --entrypoint python3 "$image" -I -B -c 'import time; time.sleep(30)' || return "$?"
    checker_metadata "$operation_directory/identity-start" start "$operation_container" || return "$?"
    checker_metadata "$receipt" inspect --format '{{.Id}} {{.State.Pid}} {{.State.Running}}' "$operation_container" || return "$?"
    if ! read -r _ pid _ < "$receipt" || [[ ! $pid =~ ^[1-9][0-9]*$ ]] || ! cmp -s "$receipt" - <<< "$operation_container $pid true"; then
        operation_diagnostic+=$'Expected one running identity probe with its original container ID and a positive PID.\n'
        return 2
    fi
    # Stay in one proc directory so PID reuse cannot mix two processes' maps.
    checker_user=$(
        cd -- "/proc/$pid" || exit 2
        awk -v uid="$host_uid" -v gid="$host_gid" '
            FNR == 1 { id = FILENAME == "uid_map" ? uid : gid }
            $2 <= id && id < $2 + $3 { mapped[FILENAME] = $1 + id - $2 }
            END {
                if (!("uid_map" in mapped && "gid_map" in mapped)) exit 1
                printf "%.0f:%.0f\n", mapped["uid_map"], mapped["gid_map"]
            }' uid_map gid_map
    ) || {
        printf -v operation_diagnostic '%sCannot map host user %s:%s through the running checker probe %s.\n' "$operation_diagnostic" "$host_uid" "$host_gid" "$operation_container"
        return 2
    }
}

checker_require_absence() {
    local receipt=$operation_directory/$1
    shift
    checker_metadata "$receipt" ps --all --quiet --no-trunc "$@" || return "$?"
    if [[ -s $receipt ]]; then
        printf -v operation_diagnostic '%sDocker still lists checker containers after removal. Inspect %q.\n' "$operation_diagnostic" "$receipt"
        return 2
    fi
}

checker_retire() {
    local -n removal_status=$1
    local index identifier owners=$operation_directory/owners
    local -a expected=() id_filters=()
    if (( ${#checker_containers[@]} == 0 )); then return 0; fi

    # Check every grant before the one batch mutation. A matching label on
    # another container can block release, but never authorizes its removal.
    for index in "${!checker_containers[@]}"; do
        identifier=${checker_containers[index]}
        if ! operation_container_receipt "$identifier" "$operation_directory/container-$((index + 1)).cid"; then
            operation_diagnostic+=$'Cannot remove checker containers: a private CID receipt no longer matches its admitted create.\n'
            return 2
        fi
        expected+=("$identifier ${operation_label#*=}")
        id_filters+=(--filter "id=$identifier")
    done
    checker_metadata "$owners" inspect --format '{{.Id}} {{index .Config.Labels "org.container-tools.operation"}}' \
        "${checker_containers[@]}" || return "$?"
    if ! cmp -s "$owners" <(printf '%s\n' "${expected[@]}"); then
        operation_diagnostic+=$'Cannot remove checker containers: Docker did not confirm every original ID and owner label.\n'
        return 2
    fi
    checker_call 'checker container removal' 30 discard "${engine[@]}" rm --force --volumes "${checker_containers[@]}" || removal_status=$?
    "$inference_retirement_confirmed" || return 2
    # The label can expose an extra borrower or omit an admitted ID. Check both
    # inventories even on success. Never retry a removal after a lost reply.
    checker_require_absence residue --filter "label=$operation_label" || return "$?"
    checker_require_absence by-id "${id_filters[@]}" || return "$?"
    if [[ $removal_status != 0 ]]; then
        operation_diagnostic+=$'Checker removal returned an error, container absence confirmed.\n'
    fi
}

checker_finish() {
    local status=$? engine_removal_status=0
    trap - EXIT
    trap '' HUP INT TERM
    if ! "$inference_retirement_confirmed" || ! checker_retire engine_removal_status || "$create_pending" || "$retain_operation"; then
        printf 'Checker cleanup could not release all inputs safely. Retained operation %q and client %q; inspect owned containers with label %q.\n' \
            "$operation_directory" "$docker_client_directory" "$operation_label" >&2
        if [[ $status == 0 ]]; then status=2; fi
    else
        if rm -rf -- "$operation_directory" && docker_client_cleanup; then :; else
            if [[ $status == 0 ]]; then status=2; fi
        fi
    fi
    if [[ $status == 0 && $engine_removal_status != 0 ]]; then status=2; fi
    if [[ -n $operation_diagnostic ]]; then printf '%s' "$operation_diagnostic" >&2; fi
    if [[ $status == 0 && -n $operation_success ]]; then printf '%s' "$operation_success"; fi
    exit "$status"
}
