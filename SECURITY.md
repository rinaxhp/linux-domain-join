# Segurança

Este projeto lida com credenciais do Active Directory. Use com cuidado ao
abrir issues, compartilhar logs ou publicar forks.

## Não publique dados reais

Nunca envie para o repositório:

- `.env` ou qualquer arquivo com `AD_SENHA=...` preenchido;
- `adjoin.conf`, `adjoin-lote.env` ou `hosts.txt` com dados da empresa;
- `ansible/vars/vault.yml` sem criptografia;
- arquivos de senha, keytabs, certificados ou logs com domínio/IP interno;
- capturas de tela com usuários, domínio ou controladores de domínio.

O `.gitignore` cobre os nomes padrão, mas confira sempre:

```bash
git status
git diff --cached
```

## Como a senha é tratada

- A senha é lida de arquivo (`AD_SENHA_ARQUIVO` / `--senha-arquivo`) ou de
  `stdin`.
- A senha não é passada por argumento de linha de comando.
- A senha não é gravada no log do `adjoin`.
- Os scripts de lote apagam a senha do host após o ingresso (a menos que
  `--manter-senha` seja usado).

## Relatar vulnerabilidades

Use o recurso **Report a vulnerability** do GitHub
(Security > Advisories) ou abra uma issue **sem** dados sensíveis.
