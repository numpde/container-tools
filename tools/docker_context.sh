#!/usr/bin/env bash
# Keep the selected endpoint and private directory prefix local to this caller.
source "$(dirname -- "${BASH_SOURCE[0]}")/docker_client.sh"

select_docker_context() {
    docker_select_endpoint CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT || return "$?"
    export CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT
}

docker_client_prepare() {
    docker_prepare_local_client CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT /tmp/container-tools-docker-client "$@" || return "$?"
    export CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    [[ $# == 1 && $1 == --endpoint ]] || exit 2
    select_docker_context
    printf '%s\n' "$CONTAINER_TOOLS_SELECTED_DOCKER_ENDPOINT"
fi
