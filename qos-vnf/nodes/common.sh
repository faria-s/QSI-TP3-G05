# shellcheck shell=bash
# Common functions for all scripts
NODES_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$NODES_DIR/../config/qos.env"

[ -x "$PY" ] || { echo "venv não encontrado ($PY). Corre 'make deps' no terminal da VM (fora do CORE)." >&2; exit 1; }

expect_node() {  # aviso (não bloqueia) se o terminal não parecer ser o do nó certo
  local h; h="$(hostname)"
  [ "$h" = "$1" ] || echo "AVISO: hostname '$h' != '$1'. Tens a certeza que estás no terminal do nó $1? (Ctrl+C para cancelar)" >&2
}
route_add() { ip route replace "$@" && echo "[rota] $*"; }
gw_check()  { ping -c1 -W1 "$1" >/dev/null 2>&1 && echo "[ok] gateway $1 responde" || echo "AVISO: gateway $1 não responde (VNF seguinte ainda não configurada?)"; }
