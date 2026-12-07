#!/usr/bin/env bash
# Instala o adjoin em /usr/local/sbin e cria /etc/adjoin/adjoin.conf.
set -euo pipefail

ORIGEM="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESTINO="/usr/local/sbin/adjoin"

if [ "$(id -u)" -ne 0 ]; then
    echo "Execute com sudo: sudo ./instalar.sh" >&2
    exit 1
fi

install -m 0755 "$ORIGEM/adjoin.py" "$DESTINO"
install -d -m 0755 /etc/adjoin

if [ ! -f /etc/adjoin/adjoin.conf ]; then
    install -m 0600 "$ORIGEM/adjoin.conf.exemplo" /etc/adjoin/adjoin.conf
    echo "Configuração criada em /etc/adjoin/adjoin.conf (edite antes de usar)."
else
    echo "Configuração existente preservada em /etc/adjoin/adjoin.conf."
fi

echo
echo "Instalado: $DESTINO"
echo "Próximos passos:"
echo "  1) sudo nano /etc/adjoin/adjoin.conf"
echo "  2) sudo adjoin verificar"
echo "  3) sudo adjoin instalar --nao-interativo --senha-arquivo /root/adjoin.pass"
