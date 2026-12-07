# Solução de problemas — adjoin / SSSD / Active Directory

Guia prático para diagnosticar o ingresso de estações TUXEDO OS/Ubuntu em um
domínio Active Directory (Windows Server 2012 R2 ou superior).

Antes de tudo, rode:

```bash
sudo adjoin verificar
sudo adjoin diagnosticar
```

O relatório fica em `/var/log/adjoin/diagnostico-*.txt` e contém `realm list`,
`sssctl`, `klist -k`, `journalctl -u sssd` e as últimas linhas do log do SSSD.

---

## 1. Ordem de diagnóstico

Sempre investigue nesta ordem, porque cada etapa depende da anterior:

```text
DNS  →  portas  →  hora  →  credenciais/permissões  →  SSSD  →  PAM/NSS  →  desktop
```

Comandos úteis:

```bash
# DNS e SRV
dig +short SRV _ldap._tcp.dc._msdcs.empresa.local
dig +short SRV _kerberos._tcp.empresa.local
resolvectl status

# Conectividade
for p in 53 88 389 445 3268; do
  timeout 2 bash -c "</dev/tcp/10.0.0.10/$p" && echo "$p ok" || echo "$p FECHADA"
done

# Hora
timedatectl
chronyc tracking 2>/dev/null

# Kerberos / ingresso
klist -k
realm list
sudo sssctl domain-status empresa.local
```

---

## 2. Erros de DNS

### Sintoma

```text
realm: Couldn't find realm
! Couldn't find kerberos realm
```

ou `SRV _ldap._tcp.dc._msdcs...` vazio.

### Causa

A estação está usando o DNS do roteador/DHCP, que não conhece o AD. O
`realmd` depende dos registros SRV publicados pelo DC.

### Correção

```bash
# aponte o DNS para o DC
sudo adjoin preparar --dominio empresa.local --servidor 10.0.0.10

# ou manualmente (systemd-resolved)
sudo mkdir -p /etc/systemd/resolved.conf.d
sudo tee /etc/systemd/resolved.conf.d/60-adjoin.conf >/dev/null <<'EOF'
[Resolve]
DNS=10.0.0.10
Domains=~empresa.local
EOF
sudo systemctl restart systemd-resolved
```

Teste de novo:

```bash
dig +short SRV _ldap._tcp.dc._msdcs.empresa.local
```

> Se o domínio terminar em `.local`, há conflito com mDNS/avahi. O perfil
> padrão do Ubuntu usa `hosts: files mdns4_minimal [NOTFOUND=return] dns`, e o
> mDNS responde antes do DNS — o domínio do AD fica invisível. O `adjoin
> preparar` move o `dns` para antes do mDNS:
>
> ```bash
> grep '^hosts:' /etc/nsswitch.conf
> # esperado: hosts: files dns mdns4_minimal [NOTFOUND=return]
> ```
>
> Se ainda houver falha, desative o `avahi-daemon` ou use outro sufixo no AD.

### "Server not found in Kerberos database"

Se o DNS reverso (PTR) do DC estiver incompleto, o Kerberos pode canonicalizar
o nome errado. Desative a resolução reversa em `/etc/krb5.conf`:

```ini
[libdefaults]
    rdns = false
```

Depois limpe o cache e tente de novo:

```bash
sudo rm -f /tmp/krb5cc_*
sudo systemctl restart sssd
```

---

## 3. Portas bloqueadas

### Sintoma

```text
Cannot contact any KDC
Connection timed out
```

### Correção

Libere no firewall/roteador entre a estação e o DC:

| Porta | Protocolo | Uso |
|---|---|---|
| 53 | TCP/UDP | DNS |
| 88 | TCP/UDP | Kerberos |
| 389 | TCP | LDAP |
| 445 | TCP | SMB (usado pelo adcli/net) |
| 3268 | TCP | Global Catalog (opcional) |
| 123 | UDP | NTP (para conferir a hora) |

Teste:

```bash
nc -vz 10.0.0.10 88
nc -vz 10.0.0.10 389
```

---

## 4. Relógio fora de sincronia

### Sintoma

```text
Clock skew too great
KRB_AP_ERR_SKEW
```

Kerberos rejeita diferenças acima de 5 minutos.

### Correção

```bash
sudo adjoin preparar --sincronizar-hora
# ou
sudo apt install chrony
echo -e "server 10.0.0.10 iburst\nmakestep 1.0 3" | \
  sudo tee /etc/chrony/conf.d/adjoin.conf
sudo systemctl restart chrony
sudo chronyc makestep
```

Confira: `chronyc tracking` deve mostrar o DC como fonte.

---

## 5. Credenciais

### Sintoma

```text
Invalid credentials
Pre-authentication failed
```

### Correção

- Confirme o usuário: `Administrador` ou `EMPRESA\Administrador` ou
  `Administrador@empresa.local`.
- Confirme a senha (cuidado com caracteres especiais e acentos).
- Se a conta estiver bloqueada ou expirada, o ingresso falha mesmo com a senha
  correta.
- Contas com MFA/condicional podem não servir para ingresso; use uma conta de
  serviço.

A senha vai por `stdin`, então não há problema com `!`, `$`, aspas etc.:

```bash
printf '%s\n' 'senha#com$especiais' | sudo realm join --unattended -U Administrador empresa.local
```

---

## 6. Permissão na OU / cota de computadores

### Sintoma

```text
Insufficient access
Constraint violation
```

### Causa

- A conta não tem permissão para criar objetos de computador na OU informada.
- A cota padrão `ms-DS-MachineAccountQuota` (10 por usuário) foi atingida.

### Correção

- Use uma OU onde a conta tenha delegação (peça ao TI o direito
  **Join a computer to the domain**).
- Ou pré-crie a conta de computador no AD e use `--one-time-password`
  (não implementado no assistente; use `realm join` diretamente).
- Confirme o DN da OU:

```bash
sudo adjoin instalar --ou "OU=Estacoes,OU=Matriz,DC=empresa,DC=local"
```

O formato é sempre `OU=...,DC=...,DC=...`, sem o sufixo do rootDSE.

---

## 7. SSSD não inicia ou não resolve usuários

### Sintomas

```bash
getent passwd joao      # vazio, mesmo com o SSSD ativo
sudo sssctl domain-status empresa.local
# Online status: Online
```

### Verificações

```bash
sudo systemctl status sssd
sudo systemctl status sssd-nss.socket sssd-pam.socket
sudo journalctl -u sssd -n 100 --no-pager
sudo tail -n 80 /var/log/sssd/sssd_empresa.local.log
sudo sssd --version
```

### Causas comuns

- `sssd.conf` com domínio errado ou permissão diferente de `600`:
  ```bash
  sudo chmod 600 /etc/sssd/sssd.conf
  sudo chown root:root /etc/sssd/sssd.conf
  ```
- `nsswitch.conf` sem `sss`:
  ```bash
  grep -E '^(passwd|group|shadow):' /etc/nsswitch.conf
  # esperado: compat sss (ou files sss)
  ```
- `winbind` ativo ao mesmo tempo:
  ```bash
  sudo systemctl disable --now winbind
  ```
- **SSSD 2.9+ (Ubuntu 24.04) com socket activation**: se o `sssd.conf` lista
  `services = nss, pam`, os sockets do NSS/PAM falham com
  `Misconfiguration found for the nss responder` e o `getent` não enxerga o AD,
  mesmo com o domínio “Online”. Remova a linha `services`:
  ```bash
  sudo sed -i '/^services =/d' /etc/sssd/sssd.conf
  sudo systemctl restart sssd
  sudo systemctl reset-failed sssd-nss.socket sssd-pam.socket
  sudo systemctl start sssd-nss.socket sssd-pam.socket
  ```
  O `sudo adjoin configurar` já grava o `sssd.conf` no formato correto.
- Cache antigo:
  ```bash
  sudo systemctl stop sssd
  sudo rm -rf /var/lib/sss/db/*
  sudo systemctl start sssd
  ```

Reaplique a configuração:

```bash
sudo adjoin configurar
```

### Nomes localizados (AD em português)

Em domínios instalados em português, os nomes de usuários e grupos são
traduzidos. O `getent` só encontra o nome real:

```bash
getent passwd Administrador          # funciona
getent passwd Administrator          # vazio
getent group  "Admins. do domínio"   # funciona  (equivale a Domain Admins)
getent group  "Usuários do domínio"  # funciona  (equivale a Domain Users)
```

Se `getent passwd <usuario>` funciona mas o login/sudo falha, confira o nome
real no AD e ajuste `AD_GRUPOS_SUDO` no `.env`. Para descobrir os nomes:

```bash
getent group | grep -i -E "admin|domínio|dominio"
```

---

## 8. Login negado mesmo com senha correta

### Sintoma

O `kinit` funciona, mas o login no console/SDDM é recusado.

### Causas

- Política de acesso do AD (`ad_gpo_access_control`). O `adjoin` já grava
  `ad_gpo_access_control = permissive`, que registra mas não bloqueia.
- Restrição por grupo (`permitir_grupos`). Confira:
  ```bash
  sudo grep -E 'access_provider|simple_allow_groups' /etc/sssd/sssd.conf
  ```
- Usuário sem shell válido. O `adjoin` define `default_shell = /bin/bash`;
  confira:
  ```bash
  getent passwd joao
  ```
- Home sem permissão:
  ```bash
  ls -ld /home/joao
  ```

Para liberar todos os usuários do domínio, remova `--permitir-grupos` e
reaplique com `sudo adjoin configurar`.

---

## 9. Home não é criado no primeiro login

Confira se o PAM está configurado:

```bash
grep pam_mkhomedir /etc/pam.d/common-session
```

Se não aparecer:

```bash
sudo adjoin configurar
# ou
sudo pam-auth-update --enable mkhomedir
```

Teste sem deslogar:

```bash
sudo -u joao -i pwd
```

---

## 10. KDE / SDDM

- O SDDM pode não listar usuários do AD (o `enumerate` fica desligado). Digite
  o nome curto do usuário e a senha.
- Se o login autenticar mas a sessão cair, verifique:
  ```bash
  journalctl -b -u sddm --no-pager
  journalctl -b -u sssd --no-pager
  ```
- KWallet pode pedir para criar uma carteira nova no primeiro login — é normal.
- Para liberar ações administrativas no KDE (Discover, rede etc.), o usuário
  precisa estar em um grupo que o Polkit reconheça. O `adjoin` libera `sudo`
  via `sudoers`; para Polkit, crie uma regra local se a empresa exigir.

---

## 11. Sair e ingressar de novo

```bash
# remove do domínio (mantém contas locais)
sudo adjoin sair

# reingressa do zero
sudo adjoin instalar --forcar
```

Se quiser limpar o cache do SSSD antes:

```bash
sudo systemctl stop sssd
sudo rm -rf /var/lib/sss/db/* /var/lib/sss/mc/*
sudo systemctl start sssd
```

---

## 12. Coleta manual para abrir chamado no TI

```bash
{
  echo "== hostname =="; hostname -f
  echo "== os =="; cat /etc/os-release
  echo "== resolv =="; resolvectl status 2>/dev/null || cat /etc/resolv.conf
  echo "== srv =="; dig +short SRV _ldap._tcp.dc._msdcs.empresa.local
  echo "== realm =="; realm list
  echo "== sssd =="; systemctl status sssd --no-pager -l
  echo "== sssctl =="; sssctl domain-status empresa.local
  echo "== keytab =="; klist -k
  echo "== logs =="; journalctl -u sssd -n 120 --no-pager
} > /tmp/ad-relatorio.txt 2>&1
```

Anexe `/tmp/ad-relatorio.txt` ao chamado (revise antes: pode conter nomes de
usuários e hosts).

---

## 13. Observações específicas do Windows Server 2012 R2

- Funciona com `adcli` + SSSD; **não** é preciso habilitar SMB1.
- O DC precisa ter os registros SRV no DNS e o serviço de hora saudável.
- O ingresso usa LDAP (389) + Kerberos (88); LDAPS (636) só é necessário se o
  TI bloquear a 389.
- Se o TI exigir LDAP signing/channel binding, o `adcli` atual já negocia
  GSS-SPNEGO; em último caso, use `--use-ldaps` no `realm join` (não exposto no
  assistente, mas você pode rodar o comando manualmente).
- O domínio pode ter functional level 2008 R2/2012 R2; isso não impede o
  ingresso de clientes Linux.

---

## 14. Comandos manuais equivalentes (para entender o que a ferramenta faz)

```bash
# 1. pacotes
sudo apt install realmd sssd sssd-tools libnss-sss libpam-sss adcli \
  samba-common-bin oddjob oddjob-mkhomedir packagekit dnsutils krb5-user

# 2. hostname e hosts
sudo hostnamectl set-hostname estacao01
echo "127.0.1.1 estacao01.empresa.local estacao01" | sudo tee -a /etc/hosts

# 3. DNS (systemd-resolved)
sudo mkdir -p /etc/systemd/resolved.conf.d
printf '[Resolve]\nDNS=10.0.0.10\nDomains=~empresa.local\n' | \
  sudo tee /etc/systemd/resolved.conf.d/60-adjoin.conf
sudo systemctl restart systemd-resolved

# 4. descoberta e ingresso
sudo realm discover empresa.local
sudo realm join --unattended --user=Administrador \
  --computer-ou="OU=Estacoes,DC=empresa,DC=local" empresa.local

# 5. home automático
sudo pam-auth-update --enable mkhomedir

# 6. validação
realm list
sudo sssctl domain-status empresa.local
id joao
```

O `adjoin` faz exatamente isso, com backup, validações e configuração de
desktop (nomes curtos, shell, sudo, GPO permissivo, DNS dinâmico desligado).
