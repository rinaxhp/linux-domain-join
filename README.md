# adjoin — ingressar estações TUXEDO OS / Ubuntu no Active Directory

Ferramenta de linha de comando (Python 3, sem dependências externas) para
ingressar estações Linux em um domínio **Active Directory do Windows Server
2012 R2** (ou superior), de forma repetível em várias máquinas.

O método usado é o recomendado para Debian/Ubuntu:

| Camada | Software | Papel |
|---|---|---|
| Descoberta/ingresso | `realmd` + `adcli` | Descobre o domínio, cria a conta de computador e o keytab |
| Identidade/autenticação | `SSSD` (`sssd-ad`) | Resolve usuários/grupos do AD e autentica via Kerberos |
| Integração com o sistema | `libnss-sss`, `libpam-sss`, `pam_mkhomedir` | Login no sistema, criação do home, senha |
| Desktop | KDE/SDDM | Usa o NSS/PAM do sistema; o usuário digita `usuario` e a senha do AD |

> **Não é necessário SMB1.** O ingresso usa LDAP + Kerberos; o Samba 4.19 do
> Ubuntu 24.04 funciona normalmente com o Server 2012 R2.

---

## 1. Requisitos

### No Active Directory (Server 2012 R2)

- Domínio com DNS ativo e os registros SRV publicados
  (`_ldap._tcp.dc._msdcs.<dominio>`, `_kerberos._tcp.<dominio>`).
- Uma conta com permissão para criar computadores no domínio, por exemplo
  `Administrador` ou uma conta de serviço com o direito **Join a computer to
  the domain** delegado na OU desejada.
- Relógio do DC correto (Kerberos tolera no máximo 5 minutos de diferença).
- Portas liberadas entre a estação e o DC:
  `53/tcp+udp`, `88/tcp+udp`, `389/tcp`, `445/tcp` (e `3268/tcp` opcional).

### Na estação

- TUXEDO OS 24.04 (ou Ubuntu 22.04+/Debian 12+).
- Acesso root (`sudo`).
- Conexão com os repositórios (para instalar os pacotes) e com o DC.
- Nome de máquina único, com até 15 caracteres (limite do NetBIOS/AD).

---

## 2. Uso rápido

### 2.1. Preenchendo o `.env` (recomendado)

O programa lê automaticamente o arquivo `.env` do diretório atual (ou do
diretório onde está o `adjoin.py`). Ele é o jeito mais simples: você preenche
uma vez e não precisa repetir os dados na linha de comando.

```bash
cp .env.exemplo .env
chmod 600 .env
editor .env        # preencha AD_DOMINIO, AD_SERVIDOR, AD_ADMIN e AD_SENHA
```

Campos obrigatórios:

```dotenv
AD_DOMINIO=empresa.local
AD_SERVIDOR=10.0.0.10
AD_ADMIN=Administrador
AD_SENHA=senha-do-administrador
```

Opcionais mais usados:

```dotenv
AD_OU=OU=Estacoes,OU=Matriz,DC=empresa,DC=local
AD_GRUPOS_SUDO=Domain Admins
AD_DEFINIR_DNS=sim
AD_NAO_INTERATIVO=nao
```

> Em AD instalado em português, use o nome localizado do grupo. Por exemplo,
> `Domain Admins` aparece como `Admins. do domínio`. Confira com
> `getent group | grep -i -E "admin|domínio"`.

> O `.env` pode conter a senha. Ele está no `.gitignore` e deve ter permissão
> `600`. Se preferir não guardar a senha nele, use `AD_SENHA_ARQUIVO` apontando
> para um arquivo separado (também `600`).

Depois de preencher:

```bash
./executar.sh              # equivale a "verificar"; não altera nada
./executar.sh instalar     # instala, configura e ingressa
./executar.sh status       # confere o resultado
```

O `executar.sh` usa o `.env` e chama `sudo` somente nos comandos que precisam.
Qualquer argumento extra é repassado ao `adjoin.py`:

```bash
./executar.sh --simular instalar     # ensaio, sem alterar nada
./executar.sh verificar --verbose    # mostra cada comando executado
ADJOIN_ENV=/outro/.env ./executar.sh # usa outro arquivo
```

### 2.2. Linha de comando (sem `.env`)

```bash
chmod +x adjoin.py

# 1) Só verifica (não altera nada)
sudo ./adjoin.py verificar --dominio empresa.local --servidor 10.0.0.10

# 2) Instala, configura e ingressa
sudo ./adjoin.py instalar \
  --dominio empresa.local \
  --servidor 10.0.0.10 \
  --admin Administrador \
  --ou "OU=Estacoes,OU=Matriz,DC=empresa,DC=local"

# 3) Confere o resultado
sudo ./adjoin.py status
```

Sem argumentos, abre um **assistente interativo**:

```bash
sudo ./adjoin.py
```

O assistente pergunta domínio, DC, usuário administrador, OU, grupos com
`sudo`, DNS e sincronização de hora. Valores já presentes no `.env` entram como
padrão.

### O que o comando `instalar` faz

1. Cria um backup em `/var/backups/adjoin/`.
2. Instala `realmd`, `sssd`, `sssd-tools`, `adcli`, `libnss-sss`,
   `libpam-sss`, `oddjob`, `oddjob-mkhomedir`, `krb5-user`, `dnsutils` etc.
3. Ajusta o hostname e a entrada `127.0.1.1 <fqdn> <curto>` em `/etc/hosts`.
4. Aponta o DNS da estação para o DC (via `systemd-resolved`).
   Se o domínio terminar em `.local`, coloca o `dns` antes do mDNS no
   `nsswitch.conf` (o perfil padrão do Ubuntu faria o mDNS responder antes e
   esconderia o domínio do AD).
5. Opcionalmente instala o `chrony` e sincroniza a hora com o DC.
6. Desativa o `winbind` se estiver ativo (conflita com o SSSD).
7. Executa `realm discover` e `realm join`.
8. Grava um `/etc/sssd/sssd.conf` ajustado para desktop:
   nomes curtos, home automático, shell `/bin/bash`, GPO em modo permissivo.
9. Habilita `pam_mkhomedir` e libera `sudo` para os grupos informados.
10. Reinicia o SSSD e valida o ingresso.

> **DNS:** a estação passa a usar o DC como DNS. O DC precisa encaminhar
> consultas externas (o normal em empresas) para a estação continuar com
> internet. Se isso não acontecer, use `--dns-secundario 1.1.1.1` ciente de que
> um DNS público pode responder `NXDOMAIN` para o domínio interno.

---

## 3. Comandos

| Comando | O que faz |
|---|---|
| `verificar` | Checa DNS/SRV, portas, hora, hostname e estado do SSSD. Não altera nada. |
| `preparar` | Instala pacotes, ajusta hostname, DNS e hora. |
| `ingressar` | Faz o `realm join` e aplica a configuração do SSSD. |
| `instalar` | `preparar` + `ingressar`. |
| `configurar` | Reaplica `sssd.conf`, `nsswitch`, home e sudo sem reingressar. |
| `status` | Mostra realm, DC, SSSD e keytab. |
| `diagnosticar` | Coleta um relatório em `/var/log/adjoin/diagnostico-*.txt`. |
| `sair` | Remove a estação do domínio. Contas locais continuam válidas. |

Opções úteis:

```text
--config ARQ         arquivo de configuração (alternativa ao .env)
--env ARQ            arquivo .env (padrão: ./.env ou o do diretório do script)
--simular            mostra o que seria feito, sem alterar nada
--nao-interativo     não faz perguntas (para automação)
--senha-arquivo ARQ  lê a senha de um arquivo (use chmod 600)
--forcar             sai e ingressa novamente
--no-dns             não mexe no DNS da estação
--sincronizar-hora   instala/configura chrony apontando para o DC
--usuario-teste U    valida o login de um usuário do AD no final
--permitir-grupos G  restringe o login a grupos do AD (separados por vírgula)
```

A senha também pode vir da variável `AD_SENHA` (ou `ADJOIN_SENHA`) no `.env`.
Evite digitá-la na linha de comando para não deixá-la no histórico do shell. O
programa **nunca** coloca a senha na linha de comando: ela é enviada ao `realm`
por `stdin`.

---

## 4. Implantação em massa (outras estações)

### 4.1. Instalar o comando no sistema

```bash
sudo ./instalar.sh
```

Isso copia o programa para `/usr/local/sbin/adjoin` e cria
`/etc/adjoin/adjoin.conf` a partir do exemplo.

### 4.2. Preencher a configuração uma vez

```bash
sudo nano /etc/adjoin/adjoin.conf
```

Exemplo:

```ini
[dominio]
dominio = empresa.local
realm = EMPRESA.LOCAL
servidor = 10.0.0.10
usuario_admin = Administrador
ou_computador = OU=Estacoes,OU=Matriz,DC=empresa,DC=local
grupos_sudo = Domain Admins, TI
definir_dns = sim
dns_secundario =
sincronizar_hora = nao
```

### 4.3. Rodar sem interação em cada estação

```bash
# senha em arquivo protegido (não fica no histórico)
printf '%s\n' 'SENHA_DO_ADMIN' | sudo tee /root/adjoin.pass >/dev/null
sudo chmod 600 /root/adjoin.pass

sudo adjoin instalar --config /etc/adjoin/adjoin.conf \
  --senha-arquivo /root/adjoin.pass --nao-interativo

sudo shred -u /root/adjoin.pass   # apague depois
```

Se preferir o modelo do `.env`, copie `adjoin.py`, `executar.sh` e
`.env.exemplo` para a estação, crie o `.env`, preencha e rode:

```bash
chmod 600 .env
sudo ./executar.sh instalar
```

Com `AD_NAO_INTERATIVO=sim` no `.env`, nada é perguntado. Use
`AD_NOME_CURTO` apenas se o hostname da máquina não servir como nome no AD.

Para um lote de máquinas, copie `adjoin.py` (ou instale o comando) e o
`adjoin.conf`, garantindo que **cada estação tenha um hostname único**.
O hostname atual é usado automaticamente; se precisar, use `--nome-curto`.

### 4.4. Testar antes de aplicar

```bash
sudo adjoin --simular instalar --config /etc/adjoin/adjoin.conf --nao-interativo
```

O modo simulação imprime todos os passos sem tocar no sistema.

### 4.5. Automatizar um lote (SSH ou Ansible)

Para muitas estações, use os exemplos prontos:

- `implantar-em-massa.sh` — percorre um `hosts.txt` via SSH, copia o
  `adjoin.py`, instala `/etc/adjoin.env`, roda o ingresso e apaga a senha.
- `ansible/ingressar-ad.yml` — playbook com `become`, `no_log` na senha e
  limpeza garantida com `block`/`always`.

Guia completo, incluindo conta de serviço, OU, hostname único e validação:
**[docs/implantacao-em-massa.md](docs/implantacao-em-massa.md)**.

```bash
# SSH em lote (simule primeiro)
./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha --simular
./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha
```

> Use uma conta de serviço (ex.: `svc-join`) com a permissão
> “Join a computer to the domain” na OU. Não use o Administrator no lote.

---

## 5. O que é alterado na estação

| Caminho | Alteração |
|---|---|
| `/etc/sssd/sssd.conf` | Configuração do SSSD (modo 600) |
| `/etc/nsswitch.conf` | Adiciona `sss` em `passwd`, `group`, `shadow` |
| `/etc/pam.d/common-session` | `pam_mkhomedir` para criar o home no 1º login |
| `/etc/sudoers.d/90-adjoin` | `sudo` para os grupos do AD informados |
| `/etc/hosts` | Entrada `127.0.1.1 <fqdn> <curto>` |
| `/etc/hostname` | Nome curto da estação |
| `/etc/systemd/resolved.conf.d/60-adjoin.conf` | DNS do DC e domínio de busca |
| `/etc/chrony/conf.d/adjoin.conf` | (opcional) NTP apontando para o DC |
| `/etc/krb5.keytab` | Keytab da conta de computador (criado pelo `realm join`) |

Antes de qualquer alteração é criado um tar em
`/var/backups/adjoin/adjoin-AAAAMMDD-HHMMSS.tar.gz`. Além disso, cada arquivo
editado ganha uma cópia `.bak-adjoin`.

### Rollback

```bash
# remove do domínio (mantém contas locais)
sudo adjoin sair

# restaurar arquivos, se necessário
sudo tar -xzf /var/backups/adjoin/adjoin-AAAAMMDD-HHMMSS.tar.gz -C /
```

---

## 6. Como testar o login

```bash
# o usuário do AD é resolvido?
getent passwd joao
id joao

# o domínio está online para o SSSD?
sudo sssctl domain-status empresa.local

# o ingresso está válido?
realm list

# sudo para o grupo do AD
sudo -l -U joao
```

No KDE/SDDM, digite o **nome curto** do usuário (`joao`) e a senha do AD.
O primeiro login cria `/home/joao` automaticamente.

> O SDDM pode não listar os usuários do AD na tela de seleção (isso é normal,
> pois o `enumerate` fica desligado por desempenho). Basta digitar o nome.

---

## 7. Problemas comuns

| Sintoma | Causa provável | Solução |
|---|---|---|
| `Necessary packages are not installed` | Falta `sssd-tools`/`packagekit` | Rode `sudo adjoin preparar` |
| `Invalid credentials` | Usuário/senha errados ou formato | Use `DOMINIO\\usuario` ou o UPN `usuario@empresa.local` |
| `Clock skew too great` | Relógio fora de 5 min | `sudo adjoin preparar --sincronizar-hora` |
| `Cannot contact any KDC` | DNS não aponta para o DC | `sudo adjoin verificar` e corrija o DNS |
| `Server not found in Kerberos database` | DNS reverso (PTR) incompleto | Adicione `rdns = false` em `[libdefaults]` do `/etc/krb5.conf` |
| `No such realm` / SRV não encontrado | DNS/DHCP não entrega o DNS do DC | Configure o DNS para o IP do DC |
| `Insufficient access` | Sem permissão na OU ou cota de máquinas | Use outra OU/conta ou peça ao TI |
| Login negado mesmo com senha certa | GPO de acesso | Já usamos `ad_gpo_access_control = permissive`; veja `journalctl -u sssd` |
| Home não é criado | `pam_mkhomedir` ausente | `sudo adjoin configurar` |
| Usuário não encontrado | SSSD parado ou cache | `sudo systemctl restart sssd` e `sudo adjoin diagnosticar` |
| SSSD “Online”, mas `getent` vazio | `services = nss, pam` com socket activation (SSSD 2.9+) | `sudo adjoin configurar` (remove a linha e reativa os sockets) |
| Domínio `.local` | Conflito com mDNS/avahi | A ferramenta põe o DNS antes do mDNS no `nsswitch.conf`; se persistir, desative o `avahi-daemon` |

Relatório completo:

```bash
sudo adjoin diagnosticar
# gera /var/log/adjoin/diagnostico-*.txt
```

Mais detalhes em [`docs/solucao-de-problemas.md`](docs/solucao-de-problemas.md).

---

## 8. Segurança

- Prefira uma **conta de serviço** com permissão apenas para ingressar
  computadores na OU correta, em vez de `Administrador`.
- Não coloque a senha no `adjoin.conf`. Use `--senha-arquivo` com modo `600`,
  `ADJOIN_SENHA` ou o prompt interativo.
- A senha é passada ao `realm` por `stdin`; não aparece em `ps` nem nos logs.
- O `sssd.conf` é gravado com modo `600` e dono `root`.
- Depois do ingresso, revogue/rotacione a senha da conta de serviço se ela
  tiver sido compartilhada.
- **Nunca faça commit** de `.env`, `adjoin.conf`, `adjoin-lote.env`, `hosts.txt`,
  `ansible/vars/vault.yml` ou arquivos de senha. O `.gitignore` cobre esses
  nomes; confira `git status` antes de publicar. Veja [`SECURITY.md`](SECURITY.md).

---

## 9. Limitações

- O foco é **SSSD**; o modo `winbind` não é configurado por esta ferramenta.
- Não faz _autoenroll_ de certificados, BitLocker, LAPS nem políticas GPO
  avançadas — apenas autenticação, identidade, home e sudo.
- Não configura VPN, proxy nem firewall corporativo.
- Testado com Windows Server 2012 R2; deve funcionar com 2016/2019/2022.

---

## 10. Estrutura do projeto

```text
.
├── adjoin.py                 # ferramenta principal (CLI)
├── adjoin.conf.exemplo       # modelo de configuração INI
├── .env.exemplo              # modelo de configuração via .env
├── adjoin-lote.env.exemplo   # modelo de configuração para lote (sem senha)
├── hosts.exemplo.txt         # modelo de lista de estações
├── executar.sh               # atalho que carrega o .env
├── instalar.sh               # instala o comando em /usr/local/sbin
├── implantar-em-massa.sh     # lote via SSH
├── ansible/                  # playbook e modelos para lote
├── .github/workflows/ci.yml  # validação automática no GitHub
├── README.md
├── SECURITY.md               # cuidados com credenciais e dados reais
├── LICENSE                   # MIT
└── docs/
    ├── solucao-de-problemas.md
    └── implantacao-em-massa.md
```

Licença: [MIT](LICENSE).
