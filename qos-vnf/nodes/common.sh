# shellcheck shell=bash
# Common functions for all node scripts
NODES_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$NODES_DIR/../config/qos.env"

command -v "$PY" >/dev/null || { echo "Python não encontrado ($PY). Corre dentro do container (docker/core.bash --shell)." >&2; exit 1; }

expect_node() {  # warning (does not block) if the terminal does not look like the right node's
  local h; h="$(hostname)"
  [ "$h" = "$1" ] || echo "AVISO: hostname '$h' != '$1'. Tens a certeza que estás no terminal do nó $1? (Ctrl+C para cancelar)" >&2
}
route_add() { ip route replace "$@" && echo "[rota] $*"; }
gw_check()  { ping -c1 -W1 "$1" >/dev/null 2>&1 && echo "[ok] gateway $1 responde" || echo "AVISO: gateway $1 não responde (VNF seguinte ainda não configurada?)"; }
