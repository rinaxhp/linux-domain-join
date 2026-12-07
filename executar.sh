#!/usr/bin/env bash
# Executa o adjoin.py com as informações do arquivo .env.
#
#   ./executar.sh              -> verificar (não altera nada)
#   ./executar.sh verificar    -> verifica pré-requisitos
#   ./executar.sh instalar     -> instala e ingressa no domínio
#   ./executar.sh status       -> mostra o status atual
#   ./executar.sh --simular instalar
#
# Qualquer argumento é repassado ao adjoin.py.

set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ALVO="$DIR/adjoin.py"
ENV_FILE="${ADJOIN_ENV:-$DIR/.env}"

if [[ ! -f "$ENV_FILE" ]]; then
    cat >&2 <<'EOF'
Arquivo .env não encontrado.

Copie o modelo e preencha os dados do seu domínio:

    cp .env.exemplo .env
    chmod 600 .env
    editor .env
EOF
    exit 1
fi

if [[ ! -f "$ALVO" ]]; then
    echo "adjoin.py não encontrado em: $ALVO" >&2
    exit 1
fi

# Sem argumentos: apenas verifica (seguro).
if [[ $# -eq 0 ]]; then
    set -- verificar
fi

comando="${1:-verificar}"
case "$comando" in
    -h|--help|--versao|--version)
        exec python3 "$ALVO" --env "$ENV_FILE" "$@"
        ;;
esac

simulando=nao
for arg in "$@"; do
    [[ "$arg" == "--simular" ]] && simulando=sim
done

# Verificação, status e simulação não precisam de root.
if [[ "$simulando" == "sim" || "$comando" == "verificar" || "$comando" == "status" ]]; then
    exec python3 "$ALVO" --env "$ENV_FILE" "$@"
fi

if [[ "$(id -u)" -eq 0 ]]; then
    exec python3 "$ALVO" --env "$ENV_FILE" "$@"
fi

if ! command -v sudo >/dev/null 2>&1; then
    echo "Este comando precisa de root e o sudo não está disponível." >&2
    exit 1
fi

exec sudo -- python3 "$ALVO" --env "$ENV_FILE" "$@"
