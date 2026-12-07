# Implantação em massa — ingressar vários PCs Linux no AD

Este guia mostra como levar a ferramenta `adjoin` para várias estações Linux
(TUXEDO OS / Ubuntu / Debian) e ingressar todas no Active Directory sem fazer
tudo à mão, uma por uma.

> Regra de ouro: **teste primeiro em uma estação piloto**. Só depois rode no
> lote. Um hostname repetido ou uma OU sem permissão pode fazer o lote inteiro
> falhar.

---

## 1. O que precisa estar igual em todas as estações

| Item | Como conferir |
|---|---|
| Rede da empresa e DNS apontando para o DC | `resolvectl status` / `cat /etc/resolv.conf` |
| Portas 53, 88, 389, 445, 464 e 636 abertas até o DC | `nc -vz 10.0.0.10 445` |
| Relógio com no máximo 5 minutos de diferença | `timedatectl` |
| Hostname **único**, até 15 caracteres, sem acento/espaço | `hostname -s` |
| FQDN correto em `/etc/hosts` | `hostname -f` |
| Acesso a root (`sudo`) | `sudo -n true` (para automação) |

### Hostname único é obrigatório

Cada conta de computador no AD é identificada pelo hostname. Se você clonou uma
imagem e todas as máquinas subiram como `tuxedo` ou `localhost`, o segundo
ingresso vai conflitar com o primeiro.

Antes de rodar o lote:

```bash
sudo hostnamectl set-hostname pca-01
```

O próprio `adjoin` também ajusta o hostname com base em `AD_NOME_CURTO` e
corrige a linha `127.0.1.1` do `/etc/hosts`.

---

## 2. Segurança: não use a conta Administrator no lote

Use uma conta de serviço só para ingresso, por exemplo `svc-join`, com senha
longa e sem privilégios de Domain Admin.

No Windows Server (ADUC ou PowerShell):

1. Crie o usuário `svc-join`.
2. Na OU onde as estações serão criadas, clique com o botão direito →
   **Delegate Control** → adicione `svc-join` → marque
   **Join a computer to the domain**.
3. Se a OU não for informada, a conta cai no container padrão `CN=Computers`.
   Para redirecionar o padrão para uma OU (feito uma vez, como Domain Admin):

   ```powershell
   redircmp "OU=Estacoes,OU=Matriz,DC=empresa,DC=local"
   ```

4. Se a política `ms-DS-MachineAccountQuota` estiver em `0`, a delegação acima
   é obrigatória.

> A senha nunca deve ir na linha de comando. O `adjoin` a recebe por arquivo
> (`AD_SENHA_ARQUIVO` / `--senha-arquivo`) ou por `stdin`, e não a grava em log.

---

## 3. Configuração comum do lote (`/etc/adjoin.env`)

Crie **um** arquivo de modelo, sem senha, e copie para todas as estações:

```bash
cp adjoin-lote.env.exemplo adjoin-lote.env
chmod 600 adjoin-lote.env
editor adjoin-lote.env
```

```dotenv
# /etc/adjoin.env — modo 600, root:root
AD_DOMINIO=empresa.local
AD_SERVIDOR=10.0.0.10
AD_ADMIN=svc-join

# A senha fica em um arquivo separado, só durante o ingresso
AD_SENHA_ARQUIVO=/root/adjoin.senha

AD_OU=OU=Estacoes,OU=Matriz,DC=empresa,DC=local
AD_GRUPOS_SUDO=Domain Admins, TI

AD_DEFINIR_DNS=sim
AD_SINCRONIZAR_HORA=sim
AD_USUARIO_TESTE=
AD_NAO_INTERATIVO=sim
AD_FORCAR=nao
```

Observações:

- `AD_GRUPOS_SUDO` usa o **nome localizado** do grupo. Em AD em português,
  `Domain Admins` costuma aparecer como `Admins. do domínio`.
- Deixe `AD_USUARIO_TESTE` vazio no lote; preencha só na estação piloto para
  validar a resolução.
- `AD_FORCAR=nao` evita sair/ingressar de novo em máquina já configurada; o
  comando apenas reaplica o SSSD.
- O hostname não precisa ir no arquivo: o `adjoin` usa o hostname atual. Use
  `AD_NOME_CURTO` apenas quando o hostname da máquina não servir.

Arquivos com senha precisam de permissão restrita:

```bash
sudo install -m 600 /caminho/adjoin.env /etc/adjoin.env
sudo install -m 600 /caminho/adjoin.senha /root/adjoin.senha
```

Ao final do ingresso, apague a senha:

```bash
sudo shred -u /root/adjoin.senha
sudo sed -i '/^AD_SENHA=/d;/^AD_SENHA_ARQUIVO=/d' /etc/adjoin.env
```

---

## 4. Método A — manual, uma estação por vez

Bom para poucas máquinas ou para a estação piloto.

```bash
# 1) Leve a pasta do projeto para a estação (pendrive, share, scp...)
cd adjoin

# 2) Instale o comando e a configuração
sudo ./instalar.sh
sudo install -m 600 .env /etc/adjoin.env

# 3) Se a senha estiver em arquivo separado
sudo install -m 600 /caminho/adjoin.senha /root/adjoin.senha

# 4) Ingresse
sudo adjoin --env /etc/adjoin.env instalar

# 5) Valide
sudo adjoin --env /etc/adjoin.env verificar
getent passwd Administrador
sudo sssctl user-checks Administrador -a auth
```

Se preferir sem instalar o comando:

```bash
sudo python3 /caminho/adjoin.py --env /etc/adjoin.env instalar
```

---

## 5. Método B — SSH em lote (script `implantar-em-massa.sh`)

O script incluído no projeto percorre uma lista de hosts, copia o `adjoin.py`,
instala a configuração e roda o ingresso via SSH.

### Requisitos

- Chave SSH do seu usuário instalada nas estações (login sem senha).
- `sudo` remoto sem senha **ou** um terminal interativo para digitar a senha
  de sudo em cada host.

### Lista de hosts

Crie `hosts.txt`:

```bash
cp hosts.exemplo.txt hosts.txt
editor hosts.txt
```

```text
# host              nome_curto (opcional)
192.168.0.10        pca-01
192.168.0.11        pca-02
192.168.0.12        pca-03
```

Se o nome curto for omitido, o script lê o hostname atual da máquina e avisa
se houver nome repetido.

### Execução

```bash
chmod +x implantar-em-massa.sh

# 1) Simular primeiro (não altera nada, não precisa de sudo)
./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha --simular

# 2) Aplicar de verdade (sudo sem senha)
./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha

# 3) Se o sudo pedir senha, use um terminal interativo
SUDO="sudo" ./implantar-em-massa.sh -f hosts.txt -e adjoin-lote.env -s /root/adjoin.senha
```

O script:

1. Confere SSH e o hostname de cada máquina.
2. Aborta se encontrar hostname duplicado (a menos que use
   `--permitir-duplicado`).
3. Copia o `adjoin.py` e a configuração para um diretório temporário.
4. Instala `/etc/adjoin.env` (600) e, se usou `-s`, `/root/adjoin.senha` (600).
5. Roda `instalar` com `AD_NAO_INTERATIVO=sim`.
6. Em caso de sucesso, apaga a senha do disco e do `/etc/adjoin.env`.
7. Grava um log por host em `logs-implantacao/`.

Depois do lote, a ferramenta fica em `/opt/adjoin/adjoin.py` e a configuração
em `/etc/adjoin.env`. Para consultar depois:

```bash
sudo python3 /opt/adjoin/adjoin.py --env /etc/adjoin.env verificar
sudo python3 /opt/adjoin/adjoin.py --env /etc/adjoin.env status
```

Opções úteis:

| Opção | Efeito |
|---|---|
| `-f, --hosts ARQ` | lista de hosts (padrão: `hosts.txt`) |
| `-e, --env ARQ` | `.env` modelo (padrão: `adjoin-lote.env` ou `.env`) |
| `-s, --senha ARQ` | arquivo local com a senha (recomendado) |
| `-u, --usuario USU` | usuário SSH (padrão: o seu) |
| `--simular` | roda o `adjoin` em modo simulação |
| `--forcar` | define `AD_FORCAR=sim` (sair e ingressar de novo) |
| `--manter-senha` | não apaga a senha após o ingresso |
| `--permitir-duplicado` | não aborta com hostname repetido |

---

## 6. Método C — Ansible (recomendado para muitos PCs)

Exemplos prontos estão em `ansible/`. O playbook usa `become: true` e roda o
mesmo `instalar` do método manual.

```bash
cd ansible
cp inventory.exemplo.ini inventory.ini
# edite inventory.ini com os hosts reais

# crie e criptografe a senha
cp vars/vault.exemplo.yml vars/vault.yml
ansible-vault encrypt vars/vault.yml

ansible-playbook -i inventory.ini ingressar-ad.yml --ask-become-pass --ask-vault-pass
```

O playbook:

1. Copia `adjoin.py` para `/opt/adjoin`.
2. Grava a senha em `/root/adjoin.senha` (modo 600, com `no_log`).
3. Gera `/etc/adjoin.env` a partir do template.
4. Executa `instalar`.
5. Remove a senha do disco mesmo se o ingresso falhar (`block` + `always`).
6. Valida a resolução de um usuário, se `ad_usuario_teste` for informado.

Para simular sem alterar nada:

```bash
ansible-playbook -i inventory.ini ingressar-ad.yml --check
```

> O `--check` do Ansible pode não simular bem comandos que instalam pacotes.
> Para uma prévia fiel, use o modo simulação do próprio `adjoin`:
> `command: ... instalar --simular`.

---

## 7. Método D — imagem, preseed ou primeiro boot

Se você reinstala muitas máquinas, vale montar uma imagem padrão:

1. Instale os pacotes no sistema base:
   `realmd adcli sssd sssd-tools krb5-user`.
2. **Não** deixe na imagem: `/etc/krb5.keytab`, `/etc/sssd/sssd.conf`,
   `/var/lib/sss/db/*` e a conta de computador no AD.
3. Coloque `/opt/adjoin/adjoin.py` e `/etc/adjoin.env` (sem senha).
4. Crie um serviço `systemd` de primeiro boot que só roda se a máquina ainda
   não estiver no domínio:

```ini
# /etc/systemd/system/adjoin-primeiro-boot.service
[Unit]
Description=Ingresso no Active Directory (primeiro boot)
Wants=network-online.target
After=network-online.target
ConditionPathExists=!/etc/krb5.keytab

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/adjoin/adjoin.py --env /etc/adjoin.env instalar
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
```

5. A senha não deve ficar na imagem. Opções:
   - buscar de um cofre de segredos no primeiro boot;
   - usar uma conta de serviço com senha rotacionada e arquivo entregue por
     `cloud-init`/GPO;
   - pré-criar a conta de computador e usar `adcli preset-computer`.
6. Garanta hostname único antes do serviço: DHCP, número de série ou
   `systemd-firstboot`.

---

## 8. Validação do lote

Em cada estação, o mínimo:

```bash
sudo python3 /opt/adjoin/adjoin.py --env /etc/adjoin.env verificar
realm list
sudo systemctl is-active sssd sssd-nss.socket sssd-pam.socket
sudo sssctl domain-status empresa.local
getent passwd Administrador
id Administrador
sudo sssctl user-checks Administrador -a auth
```

Para validar todas de uma vez via SSH:

```bash
USUARIO=suporte
while read -r host _; do
  [[ -z "$host" || "$host" == \#* ]] && continue
  echo "== $host =="
  ssh "$USUARIO@$host" 'realm list | head -3; getent passwd Administrador | cut -d: -f1,3'
done < hosts.txt
```

Teste final: saia da sessão e entre no KDE com um usuário comum do domínio. O
home deve ser criado em `/home/<usuario>`.

---

## 9. Problemas comuns no lote

| Sintoma | Causa provável | Correção |
|---|---|---|
| `Already joined` / conta existe | Hostname repetido ou conta antiga no AD | Use hostname único; apague a conta antiga ou rode com `--forcar` |
| `Insufficient access` | Sem permissão na OU | Delegue “Join a computer to the domain” para `svc-join` |
| `Cannot contact any KDC` | DNS/DHCP entregando outro DNS | `AD_DEFINIR_DNS=sim` e confira `resolvectl status` |
| `Clock skew too great` | Relógio fora de sincronia | `AD_SINCRONIZAR_HORA=sim` ou ajuste o NTP |
| `getent` vazio com SSSD online | `services = nss, pam` no SSSD 2.9+ | Rode `sudo adjoin configurar` (versão atual já corrige) |
| Login negado com senha certa | GPO, conta desabilitada ou nome localizado | Veja `journalctl -u sssd`; confira o nome real no AD |
| `apt-get` falha | Sem internet/repositório | Use espelho local ou instale os pacotes na imagem |

---

## 10. Checklist final

- [ ] Conta de serviço criada e delegada na OU
- [ ] OU definida em `AD_OU` (ou container padrão redirecionado)
- [ ] `adjoin-lote.env` sem senha, modo 600
- [ ] Senha em arquivo separado, modo 600, apagada após o ingresso
- [ ] Hostnames únicos e com no máximo 15 caracteres
- [ ] Estação piloto ingressada e login testado
- [ ] Lote simulado com `--simular`
- [ ] Lote aplicado e validado com `realm list` + `getent`
- [ ] Senha removida das estações
- [ ] Contas de computador antigas limpas no AD
