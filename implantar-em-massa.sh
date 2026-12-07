#!/usr/bin/env bash
# implantar-em-massa.sh — ingressa várias estações Linux no AD via SSH.
#
# Uso:
#   ./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha
#   ./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha --simular
#   SUDO="sudo" ./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha
#
# Formato do hosts.txt (uma estação por linha):
#   # host              nome_curto (opcional)
#   192.168.0.10        pca-01
#   192.168.0.11        pca-02
#
# Requisitos:
#   - chave SSH instalada nas estações (login sem senha);
#   - sudo remoto sem senha (padrão: "sudo -n") ou um terminal interativo
#     com SUDO="sudo";
#   - adjoin.py e um .env modelo na pasta do projeto.
#
# A senha nunca vai na linha de comando: use -s ARQUIVO (modo 600).

set -uo pipefail
umask 077

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ADJOIN_PY="$DIR/adjoin.py"

USUARIO_REMOTO="${USUARIO_REMOTO:-$(id -un)}"
DESTINO_REMOTO="${DESTINO_REMOTO:-/opt/adjoin}"
SUDO_CMD="${SUDO:-sudo -n}"
LOG_DIR="${LOG_DIR:-$DIR/logs-implantacao}"

ARQUIVO_HOSTS=""
ENV_LOCAL=""
SENHA_LOCAL=""
SIMULAR=0
FORCAR=0
MANTER_SENHA=0
PERMITIR_DUPLICADO=0

info()  { printf '  ℹ %s\n' "$*"; }
ok()    { printf '  ✔ %s\n' "$*"; }
aviso() { printf '  ⚠ %s\n' "$*" >&2; }
erro()  { printf '  ✖ %s\n' "$*" >&2; }

uso() {
    cat <<'EOF'
Uso: ./implantar-em-massa.sh [opções] [hosts.txt]

Opções:
  -f, --hosts ARQUIVO     lista de hosts (padrão: hosts.txt)
  -e, --env ARQUIVO       .env modelo (padrão: adjoin-lote.env ou .env)
  -s, --senha ARQUIVO     arquivo local com a senha do AD (modo 600)
  -u, --usuario USUARIO   usuário SSH (padrão: usuário atual)
      --simular           roda o adjoin em modo simulação (não altera nada)
      --forcar            define AD_FORCAR=sim (sair e ingressar novamente)
      --manter-senha      não apaga a senha após o ingresso
      --permitir-duplicado
                          não aborta quando dois hosts têm o mesmo hostname
  -h, --ajuda             mostra esta ajuda

Variáveis de ambiente:
  SUDO="sudo"             use quando o sudo remoto pede senha
  USUARIO_REMOTO=...      usuário SSH padrão
  DESTINO_REMOTO=...      pasta da ferramenta no host (padrão: /opt/adjoin)
  LOG_DIR=...             pasta dos logs (padrão: ./logs-implantacao)

Formato do hosts.txt:
  # host              nome_curto (opcional)
  192.168.0.10        pca-01
  192.168.0.11        pca-02
EOF
}

# ---------------------------------------------------------------------------
# Argumentos
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
    case "$1" in
        -f|--hosts)   [[ $# -ge 2 ]] || { erro "Falta o valor de $1"; exit 2; }; ARQUIVO_HOSTS="$2"; shift 2 ;;
        -e|--env)     [[ $# -ge 2 ]] || { erro "Falta o valor de $1"; exit 2; }; ENV_LOCAL="$2"; shift 2 ;;
        -s|--senha)   [[ $# -ge 2 ]] || { erro "Falta o valor de $1"; exit 2; }; SENHA_LOCAL="$2"; shift 2 ;;
        -u|--usuario) [[ $# -ge 2 ]] || { erro "Falta o valor de $1"; exit 2; }; USUARIO_REMOTO="$2"; shift 2 ;;
        --simular)    SIMULAR=1; shift ;;
        --forcar)     FORCAR=1; shift ;;
        --manter-senha) MANTER_SENHA=1; shift ;;
        --permitir-duplicado) PERMITIR_DUPLICADO=1; shift ;;
        -h|--ajuda)   uso; exit 0 ;;
        --)           shift; break ;;
        -*)           erro "Opção desconhecida: $1"; uso; exit 2 ;;
        *)            ARQUIVO_HOSTS="$1"; shift ;;
    esac
done

# ---------------------------------------------------------------------------
# Padrões e validações
# ---------------------------------------------------------------------------
if [[ -z "$ARQUIVO_HOSTS" ]]; then
    if [[ -f "$DIR/hosts.txt" ]]; then
        ARQUIVO_HOSTS="$DIR/hosts.txt"
    else
        erro "Lista de hosts não informada e $DIR/hosts.txt não existe."
        uso
        exit 2
    fi
fi

if [[ -z "$ENV_LOCAL" ]]; then
    for candidato in "$DIR/adjoin-lote.env" "$DIR/.env"; do
        if [[ -f "$candidato" ]]; then ENV_LOCAL="$candidato"; break; fi
    done
fi

[[ -n "$ENV_LOCAL" ]] || { erro "Nenhum .env encontrado (use -e ARQUIVO)."; exit 2; }
[[ -f "$ADJOIN_PY" ]] || { erro "adjoin.py não encontrado em $ADJOIN_PY"; exit 2; }
[[ -f "$ARQUIVO_HOSTS" ]] || { erro "Lista de hosts não encontrada: $ARQUIVO_HOSTS"; exit 2; }
[[ -f "$ENV_LOCAL" ]] || { erro ".env não encontrado: $ENV_LOCAL"; exit 2; }
[[ -n "$SUDO_CMD" ]] || { erro "SUDO está vazio."; exit 2; }
command -v ssh >/dev/null 2>&1 || { erro "ssh não instalado."; exit 2; }
command -v scp >/dev/null 2>&1 || { erro "scp não instalado."; exit 2; }

modo_env="$(stat -c '%a' "$ENV_LOCAL" 2>/dev/null || echo '?')"
case "$modo_env" in
    600|400) ;;
    *) aviso "$ENV_LOCAL tem modo $modo_env; o recomendado é 600." ;;
esac

if [[ -n "$SENHA_LOCAL" ]]; then
    [[ -f "$SENHA_LOCAL" ]] || { erro "Arquivo de senha não encontrado: $SENHA_LOCAL"; exit 2; }
    modo_senha="$(stat -c '%a' "$SENHA_LOCAL" 2>/dev/null || echo '?')"
    case "$modo_senha" in
        600|400) ;;
        *) aviso "$SENHA_LOCAL tem modo $modo_senha; o recomendado é 600." ;;
    esac
fi

# ---------------------------------------------------------------------------
# Cópia local do .env, normalizada para o lote
# ---------------------------------------------------------------------------
ENV_TMP="$(mktemp "${TMPDIR:-/tmp}/adjoin-lote.env.XXXXXX")"
trap 'rm -f "$ENV_TMP"' EXIT
cp -- "$ENV_LOCAL" "$ENV_TMP"

definir_env() {
    local chave="$1" valor="$2"
    if grep -q "^${chave}=" "$ENV_TMP"; then
        sed -i "s|^${chave}=.*|${chave}=${valor}|" "$ENV_TMP"
    else
        printf '%s=%s\n' "$chave" "$valor" >> "$ENV_TMP"
    fi
}

definir_env AD_NAO_INTERATIVO sim
[[ "$FORCAR" -eq 1 ]] && definir_env AD_FORCAR sim

if [[ -n "$SENHA_LOCAL" ]]; then
    # A senha vai por arquivo separado no host remoto.
    sed -i '/^AD_SENHA=/d;/^AD_SENHA_ARQUIVO=/d' "$ENV_TMP"
    printf 'AD_SENHA_ARQUIVO=/root/adjoin.senha\n' >> "$ENV_TMP"
elif grep -q '^AD_SENHA_ARQUIVO=' "$ENV_TMP"; then
    erro "O .env usa AD_SENHA_ARQUIVO, que é um caminho do host local."
    info "Use: $0 -s /caminho/da/senha ..."
    exit 2
elif ! grep -q '^AD_SENHA=.' "$ENV_TMP"; then
    erro "Nenhuma senha configurada. Use -s ARQUIVO ou AD_SENHA=... no .env."
    exit 2
fi

chmod 600 "$ENV_TMP"

# ---------------------------------------------------------------------------
# Lista de hosts
# ---------------------------------------------------------------------------
HOSTS=()
NOMES=()

while IFS= read -r linha || [[ -n "$linha" ]]; do
    linha="${linha%%#*}"
    host=""
    nome=""
    read -r host nome _ <<< "$linha"
    [[ -z "${host:-}" ]] && continue
    if [[ -n "${nome:-}" ]] && ! [[ "$nome" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,14}$ ]]; then
        erro "Nome curto inválido para $host: '$nome' (até 15 caracteres: letras, números e hífen)."
        exit 2
    fi
    HOSTS+=("$host")
    NOMES+=("${nome:-}")
done < "$ARQUIVO_HOSTS"

if [[ ${#HOSTS[@]} -eq 0 ]]; then
    erro "Nenhum host em $ARQUIVO_HOSTS."
    exit 2
fi

# ---------------------------------------------------------------------------
# Opções de SSH
# ---------------------------------------------------------------------------
SSH_BASE=(-o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new)
SCP_BASE=(-q -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new)

if [[ "$SUDO_CMD" == *"-n"* ]]; then
    SSH_RUN=("${SSH_BASE[@]}")
else
    SSH_RUN=("${SSH_BASE[@]}" -t)
fi

# ---------------------------------------------------------------------------
# Primeira passagem: SSH e hostname único
# ---------------------------------------------------------------------------
declare -A NOME_USADO=()
declare -A NOME_DO_HOST=()
REACHABLE=()
FALHAS_PRE=()

for i in "${!HOSTS[@]}"; do
    h="${HOSTS[$i]}"
    nome="${NOMES[$i]}"

    info "[$h] verificando SSH..."
    if ! ssh "${SSH_BASE[@]}" "$USUARIO_REMOTO@$h" true 2>/dev/null; then
        erro "[$h] SSH falhou (chave instalada? host acessível?)"
        FALHAS_PRE+=("$h")
        continue
    fi

    if [[ -z "$nome" ]]; then
        nome="$(ssh "${SSH_BASE[@]}" "$USUARIO_REMOTO@$h" 'hostname -s' 2>/dev/null | tr -d '\r\n' || true)"
    fi

    if [[ -z "$nome" ]]; then
        erro "[$h] não foi possível obter o hostname."
        FALHAS_PRE+=("$h")
        continue
    fi

    if [[ -n "${NOME_USADO[$nome]:-}" ]]; then
        if [[ "$PERMITIR_DUPLICADO" -eq 0 ]]; then
            erro "Hostname duplicado '$nome' em $h e ${NOME_USADO[$nome]}."
            erro "Defina nomes únicos na 2ª coluna do hosts.txt ou corrija o hostname."
            exit 2
        fi
        aviso "Hostname duplicado '$nome' permitido por --permitir-duplicado."
    else
        NOME_USADO[$nome]="$h"
    fi

    NOME_DO_HOST[$h]="$nome"
    REACHABLE+=("$h")
done

if [[ ${#REACHABLE[@]} -eq 0 ]]; then
    erro "Nenhum host acessível. Nada foi feito."
    exit 1
fi

# ---------------------------------------------------------------------------
# Segunda passagem: copiar e ingressar
# ---------------------------------------------------------------------------
SUCESSOS=()
FALHAS=()
mkdir -p "$LOG_DIR"

for h in "${REACHABLE[@]}"; do
    nome="${NOME_DO_HOST[$h]}"
    nome_explicito=""
    for i in "${!HOSTS[@]}"; do
        if [[ "${HOSTS[$i]}" == "$h" ]]; then
            nome_explicito="${NOMES[$i]}"
            break
        fi
    done

    tmpdir="/tmp/adjoin-deploy.$$.$RANDOM"
    log="$LOG_DIR/${h//[^A-Za-z0-9._-]/_}.log"
    : > "$log"
    {
        echo "# $h — $(date)"
        echo "# hostname: $nome"
        echo "# modo: $([[ "$SIMULAR" -eq 1 ]] && echo simulação || echo aplicação)"
    } >> "$log"

    # .env específico do host, apenas se o nome foi informado na lista
    env_host="$ENV_TMP"
    if [[ -n "$nome_explicito" ]]; then
        env_host="$(mktemp "${TMPDIR:-/tmp}/adjoin-host.env.XXXXXX")"
        cp -- "$ENV_TMP" "$env_host"
        sed -i '/^AD_NOME_CURTO=/d' "$env_host"
        printf 'AD_NOME_CURTO=%s\n' "$nome_explicito" >> "$env_host"
        chmod 600 "$env_host"
    fi

    info "[$h] copiando arquivos..."
    if ! ssh "${SSH_BASE[@]}" "$USUARIO_REMOTO@$h" "mkdir -p '$tmpdir' && chmod 700 '$tmpdir'" >>"$log" 2>&1; then
        erro "[$h] falha ao criar diretório remoto."
        FALHAS+=("$h")
        [[ "$env_host" != "$ENV_TMP" ]] && rm -f "$env_host"
        continue
    fi

    if ! scp "${SCP_BASE[@]}" "$ADJOIN_PY" "$USUARIO_REMOTO@$h:$tmpdir/adjoin.py" >>"$log" 2>&1; then
        erro "[$h] falha ao copiar adjoin.py."
        FALHAS+=("$h")
        [[ "$env_host" != "$ENV_TMP" ]] && rm -f "$env_host"
        continue
    fi

    if ! scp "${SCP_BASE[@]}" "$env_host" "$USUARIO_REMOTO@$h:$tmpdir/adjoin.env" >>"$log" 2>&1; then
        erro "[$h] falha ao copiar a configuração."
        FALHAS+=("$h")
        [[ "$env_host" != "$ENV_TMP" ]] && rm -f "$env_host"
        continue
    fi

    if [[ -n "$SENHA_LOCAL" ]]; then
        if ! scp "${SCP_BASE[@]}" "$SENHA_LOCAL" "$USUARIO_REMOTO@$h:$tmpdir/adjoin.senha" >>"$log" 2>&1; then
            erro "[$h] falha ao copiar a senha."
            FALHAS+=("$h")
            [[ "$env_host" != "$ENV_TMP" ]] && rm -f "$env_host"
            continue
        fi
    fi

    [[ "$env_host" != "$ENV_TMP" ]] && rm -f "$env_host"

    # Script remoto
    remote="set -e
trap 'rm -rf $tmpdir' EXIT
"
    if [[ "$SIMULAR" -eq 1 ]]; then
        remote+="python3 '$tmpdir/adjoin.py' --env '$tmpdir/adjoin.env' instalar --simular
"
    else
        remote+="$SUDO_CMD install -d -m 755 '$DESTINO_REMOTO'
$SUDO_CMD install -m 755 '$tmpdir/adjoin.py' '$DESTINO_REMOTO/adjoin.py'
$SUDO_CMD install -m 600 '$tmpdir/adjoin.env' '/etc/adjoin.env'
"
        if [[ -n "$SENHA_LOCAL" ]]; then
            remote+="$SUDO_CMD install -m 600 '$tmpdir/adjoin.senha' '/root/adjoin.senha'
"
        fi
        remote+="$SUDO_CMD /usr/bin/python3 '$DESTINO_REMOTO/adjoin.py' --env /etc/adjoin.env instalar
"
        if [[ "$MANTER_SENHA" -eq 0 ]]; then
            remote+="if [ -f /root/adjoin.senha ]; then $SUDO_CMD shred -u /root/adjoin.senha || $SUDO_CMD rm -f /root/adjoin.senha; fi
$SUDO_CMD sed -i '/^AD_SENHA=/d;/^AD_SENHA_ARQUIVO=/d' /etc/adjoin.env
"
        fi
    fi

    info "[$h] executando ($([ "$SIMULAR" -eq 1 ] && echo simulação || echo ingresso))..."
    ssh "${SSH_RUN[@]}" "$USUARIO_REMOTO@$h" "bash -s" <<< "$remote" 2>&1 | tee -a "$log"
    rc=${PIPESTATUS[0]}

    # Limpeza extra caso o trap remoto não tenha rodado
    ssh "${SSH_BASE[@]}" "$USUARIO_REMOTO@$h" "rm -rf '$tmpdir'" >/dev/null 2>&1 || true

    if [[ "$rc" -eq 0 ]]; then
        if [[ "$SIMULAR" -eq 1 ]]; then
            ok "[$h] simulação concluída."
        else
            ok "[$h] ingressado e configurado."
        fi
        SUCESSOS+=("$h")
    else
        erro "[$h] falhou (código $rc). Veja $log"
        FALHAS+=("$h")
    fi
done

# ---------------------------------------------------------------------------
# Resumo
# ---------------------------------------------------------------------------
for h in "${FALHAS_PRE[@]}"; do FALHAS+=("$h"); done

echo
echo "════════ Resumo ════════"
echo "  Sucessos: ${#SUCESSOS[@]}"
for h in "${SUCESSOS[@]}"; do echo "    ✔ $h"; done
echo "  Falhas: ${#FALHAS[@]}"
for h in "${FALHAS[@]}"; do echo "    ✖ $h"; done
echo "  Logs: $LOG_DIR"
echo

if [[ ${#FALHAS[@]} -gt 0 ]]; then
    exit 1
fi
exit 0
