#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$DIR")"

VERSION="9.2.1"

CONTAINER="qos-core"
BASE_IMAGE="core-emane:$VERSION"
IMAGE="qos-core:$VERSION"

CORE_REPO="https://github.com/coreemu/core.git"
CORE_REF="release-$VERSION"

UPSTREAM="$DIR/core"
DOCKERFILES="$UPSTREAM/dockerfiles"
TOPOLOGY="topology/topologia_qos.xml"   # relativo à raiz do repositório


docker() {
    # run docker with sudo
    sudo docker "$@"
}

fetch_core() {
    # Makes sure the CORE sources are in docker/core: nothing to do if already there,
    # a submodule update if this is a git repo with submodules, a plain clone otherwise.

    [[ -f "$DOCKERFILES/Dockerfile.ubuntu" ]] && return 0

    if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1 &&
       [[ -f "$ROOT/.gitmodules" ]]; then
        git -C "$ROOT" submodule update --init --recursive
    else
        echo "==> Cloning CORE $CORE_REF into $UPSTREAM..."
        rm -rf "$UPSTREAM"
        git clone --depth 1 --branch "$CORE_REF" "$CORE_REPO" "$UPSTREAM"
    fi

    [[ -f "$DOCKERFILES/Dockerfile.ubuntu" ]] || {
        echo "CORE sources not found in $UPSTREAM" >&2
        return 1
    }
}

build_base() {
    # Fetches the CORE sources and builds the base EMANE and CORE Docker images.

    fetch_core

    echo "==> Building EMANE Python bindings..."
    docker build \
        -t emane-python \
        -f "$DOCKERFILES/Dockerfile.emane-python" \
        "$UPSTREAM"

    echo "==> Building CORE base image..."
    docker build \
        --build-arg CORE_VERSION="$VERSION" \
        -t "$BASE_IMAGE" \
        -f "$DOCKERFILES/Dockerfile.ubuntu" \
        "$UPSTREAM"
}

build() {
    # Builds the QoS image (CORE + VNF dependencies), rebuilding the base images
    # first if requested or missing.

    if [[ "${1:-}" == "--base" ]] ||
       ! docker image inspect "$BASE_IMAGE" >/dev/null 2>&1; then
            build_base
    fi

    echo "==> Building QoS CORE image..."
    docker build \
        --build-arg CORE_VERSION="$VERSION" \
        -t "$IMAGE" \
        -f "$DIR/Dockerfile" \
        "$ROOT"
}

start() {
    # Configures X11 access, then starts the container in detached mode
    # with the repository mounted at /workspace.

    mkdir -p "$DIR/state/gui"

    # core.conf próprio (opcional): se existir docker/config/core.conf é montado por cima do da imagem
    local -a conf=()
    if [[ -f "$DIR/config/core.conf" ]]; then
        conf+=(--mount "type=bind,source=$DIR/config/core.conf,target=/opt/core/etc/core.conf,readonly")
    fi

    xhost +si:localuser:root
    if [[ -f "$HOME/.Xresources" ]]; then
        xrdb -merge "$HOME/.Xresources"
    fi

    docker run -itd \
        --name "$CONTAINER" \
        --privileged \
        --init \
        --rm \
        -e DISPLAY="$DISPLAY" \
        -v /tmp/.X11-unix:/tmp/.X11-unix:rw \
        --mount "type=bind,source=$ROOT,target=/workspace" \
        --mount "type=bind,source=$DIR/state/gui,target=/root/.coregui" \
        "${conf[@]}" \
        "$IMAGE"
}

gui() {
    # Launches the CORE GUI inside the Docker container. With no arguments it loads
    # the project topology; an *.xml argument (host path) loads that file instead.

    local xml=""
    if [[ $# -eq 0 ]]; then
        xml="$ROOT/$TOPOLOGY"
    elif [[ "$1" == *.xml ]]; then
        xml="$(realpath "$1")"
    fi

    if [[ -n "$xml" ]]; then
        [[ "$xml" == "$ROOT"/* ]] || { echo "O XML tem de estar dentro de $ROOT (montado em /workspace)" >&2; return 1; }
        local session_id
        session_id=$(
            docker exec "$CONTAINER" core-cli xml -f "/workspace/${xml#"$ROOT"/}" |
                grep -oE '[0-9]+' | head -n1
        )
        docker exec -it "$CONTAINER" core-gui -s "$session_id"
    else
        docker exec -it "$CONTAINER" core-gui "$@"
    fi
}

check() {
    # Preflight: confirms the kernel/tools can run the VNFs (tc, nftables, iptables, NFQUEUE).
    docker exec -it "$CONTAINER" bash /workspace/scripts/check_env.sh
}

stop() {
    # Stops the container and revokes X11 access.
    docker stop "$CONTAINER"
    xhost -si:localuser:root
}

usage() {
    # Displays CLI usage information.
    cat <<EOT
Usage: ${0##*/} <command>

    --build [--base]  Build image (optionally with CORE and EMANE)
    --start           Start CORE daemon
    --stop            Stop CORE container
    --restart         Restart CORE container
    --gui [x.xml]     Launch CORE GUI (default: $TOPOLOGY)
    --check           Verify kernel/tools support for the VNFs
    --shell           Enter container shell
    --logs            Follow daemon logs
    --status          Show container status
    --help            Show this message

Inside the container the repository is at /workspace, e.g. /workspace/nodes/s_voip.sh
EOT
}

# Parses CLI options and executes the corresponding command.
case "${1:---help}" in
      --build)  build "${2:-}" ;;
      --start)  start ;;
       --stop)  stop ;;
    --restart)  stop; start ;;
        --gui)  shift; gui "$@" ;;
      --check)  check ;;
      --shell)  docker exec -it "$CONTAINER" bash ;;
       --logs)  docker logs -f "$CONTAINER" ;;
     --status)  docker ps -a --filter "name=^/${CONTAINER}$" ;;
       --help)  usage ;;
            *)  usage >&2; exit 1 ;;
esac