#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
adjoin — ingresso assistido de estações Linux (TUXEDO OS / Ubuntu) em Active Directory.

Usa realmd + SSSD + adcli, que é o método recomendado em distribuições
Debian/Ubuntu e funciona com Windows Server 2012 R2 e superiores.

Autor: projeto interno
Licença: MIT
"""

from __future__ import annotations

import argparse
import configparser
import dataclasses
import datetime as dt
import getpass
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from dataclasses import field
from pathlib import Path
from typing import Optional

__version__ = "1.0.0"

CONF_PADRAO = Path("/etc/adjoin/adjoin.conf")
BACKUP_DIR = Path("/var/backups/adjoin")
SUDOERS_FILE = Path("/etc/sudoers.d/90-adjoin")
SSSD_CONF = Path("/etc/sssd/sssd.conf")
RESOLVED_DROPIN = Path("/etc/systemd/resolved.conf.d/60-adjoin.conf")

PACOTES = [
    "realmd",
    "sssd",
    "sssd-tools",
    "libnss-sss",
    "libpam-sss",
    "adcli",
    "samba-common-bin",
    "oddjob",
    "oddjob-mkhomedir",
    "packagekit",
    "dnsutils",
    "krb5-user",
    "libpam-modules",
]

# ---------------------------------------------------------------------------
# Saída no terminal
# ---------------------------------------------------------------------------


class C:
    VERDE = "\033[32m"
    AMARELO = "\033[33m"
    VERMELHO = "\033[31m"
    AZUL = "\033[36m"
    NEG = "\033[1m"
    FIM = "\033[0m"

    @classmethod
    def ativar(cls, ativo: bool) -> None:
        if not ativo:
            for nome in ("VERDE", "AMARELO", "VERMELHO", "AZUL", "NEG", "FIM"):
                setattr(cls, nome, "")


SIMULAR = False
VERBOSE = False
_arquivo_log: Optional[Path] = None


class ErroAdjoin(Exception):
    """Erro tratado, exibido de forma amigável."""


def registrar(msg: str, nivel: str = "info") -> None:
    linha = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} [{nivel}] {msg}"
    if VERBOSE:
        print(f"{C.AZUL}[{nivel}]{C.FIM} {msg}")
    if _arquivo_log is None:
        return
    try:
        _arquivo_log.parent.mkdir(parents=True, exist_ok=True)
        with _arquivo_log.open("a", encoding="utf-8") as fh:
            fh.write(linha + "\n")
    except OSError:
        pass


def titulo(texto: str) -> None:
    print(f"\n{C.NEG}{C.AZUL}══ {texto} ══{C.FIM}")


def passo(texto: str) -> None:
    print(f"\n{C.NEG}▶ {texto}{C.FIM}")


def ok(texto: str) -> None:
    print(f"  {C.VERDE}✔{C.FIM} {texto}")


def aviso(texto: str) -> None:
    print(f"  {C.AMARELO}⚠{C.FIM} {texto}")


def falha(texto: str) -> None:
    print(f"  {C.VERMELHO}✖{C.FIM} {texto}")


def info(texto: str) -> None:
    print(f"  {C.AZUL}ℹ{C.FIM} {texto}")


def detalhe(texto: str) -> None:
    print(f"    {texto}")


# ---------------------------------------------------------------------------
# Execução de comandos
# ---------------------------------------------------------------------------


def executar(
    cmd,
    *,
    mutante: bool = False,
    entrada: Optional[str] = None,
    capturar: bool = True,
    env: Optional[dict] = None,
    timeout: Optional[float] = None,
):
    """Executa um comando. Em modo simulação, comandos mutantes não rodam."""
    cmd = [str(parte) for parte in cmd]
    if mutante and SIMULAR:
        registrar(f"[SIMULAÇÃO] {' '.join(cmd)}")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    registrar("$ " + " ".join(cmd))
    ambiente = os.environ.copy()
    if env:
        ambiente.update(env)
    try:
        proc = subprocess.run(
            cmd,
            input=entrada,
            text=True,
            capture_output=capturar,
            env=ambiente,
            timeout=timeout,
        )
    except FileNotFoundError:
        proc = subprocess.CompletedProcess(cmd, 127, "", f"comando não encontrado: {cmd[0]}")
    except subprocess.TimeoutExpired:
        proc = subprocess.CompletedProcess(cmd, 124, "", "tempo esgotado")
    except OSError as exc:
        proc = subprocess.CompletedProcess(cmd, 126, "", str(exc))
    if VERBOSE and capturar:
        if proc.stdout:
            print(proc.stdout.rstrip())
        if proc.stderr:
            print(proc.stderr.rstrip(), file=sys.stderr)
    return proc


def saida(cmd) -> str:
    return (executar(cmd, capturar=True).stdout or "").strip()


def comando_existe(nome: str) -> bool:
    return shutil.which(nome) is not None


def precisa_root() -> None:
    if SIMULAR:
        return
    if os.geteuid() != 0:
        raise ErroAdjoin(
            "Este comando precisa de root.\n"
            "Execute novamente com: sudo adjoin ..."
        )


def systemctl_ativo(servico: str) -> bool:
    proc = executar(["systemctl", "is-active", servico], capturar=True)
    return (proc.stdout or "").strip() == "active"


def dividir_lista(valor: str) -> list[str]:
    if not valor:
        return []
    return [item.strip() for item in re.split(r"[,;\n]", valor) if item.strip()]


def ler_booleano(valor, padrao: bool) -> bool:
    """Aceita sim/não, s/n, yes/no, true/false, 1/0."""
    if valor is None:
        return padrao
    v = str(valor).strip().lower()
    if v in ("sim", "s", "yes", "y", "true", "1", "on"):
        return True
    if v in ("nao", "não", "n", "no", "false", "0", "off"):
        return False
    return padrao


def escrever_arquivo(caminho, conteudo: str, modo: int = 0o644, backup: bool = True) -> None:
    p = Path(caminho)
    if SIMULAR:
        registrar(f"[SIMULAÇÃO] escreveria {p} ({len(conteudo)} bytes, modo {oct(modo)})")
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    if backup and p.exists():
        try:
            shutil.copy2(p, p.with_name(p.name + ".bak-adjoin"))
        except OSError:
            pass
    p.write_text(conteudo, encoding="utf-8")
    os.chmod(p, modo)
    try:
        os.chown(p, 0, 0)
    except (PermissionError, OSError):
        pass


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Config:
    dominio: str = ""
    realm: str = ""
    servidor: str = ""
    ou: str = ""
    admin: str = "Administrador"
    senha: str = ""
    senha_arquivo: str = ""
    nome_curto: str = ""
    definir_dns: bool = True
    dns_primario: str = ""
    dns_secundario: str = ""
    sincronizar_hora: bool = False
    grupos_sudo: list[str] = field(default_factory=lambda: ["Domain Admins"])
    permitir_grupos: list[str] = field(default_factory=list)
    usuario_teste: str = ""
    forcar: bool = False
    nao_interativo: bool = False

    def normalizar(self) -> None:
        self.dominio = (self.dominio or "").strip().lower().strip(".")
        if not self.realm:
            self.realm = self.dominio.upper()
        self.realm = (self.realm or "").strip().upper().strip(".")
        self.servidor = (self.servidor or "").strip()
        self.admin = (self.admin or "Administrador").strip()
        self.nome_curto = (self.nome_curto or "").strip()
        self.grupos_sudo = [
            g for g in (self._limpar_grupo(x) for x in (self.grupos_sudo or [])) if g
        ]
        self.permitir_grupos = [
            g for g in (self._limpar_grupo(x) for x in (self.permitir_grupos or [])) if g
        ]

    @staticmethod
    def _limpar_grupo(valor: str) -> str:
        """Aceita 'Domain Admins', 'EMPRESA\\Domain Admins' ou 'grupo@dominio'."""
        grupo = (valor or "").strip()
        if "\\" in grupo:
            grupo = grupo.split("\\")[-1].strip()
        if "@" in grupo:
            grupo = grupo.split("@")[0].strip()
        return grupo

    def validar(self) -> None:
        if not self.dominio:
            raise ErroAdjoin(
                "Domínio não informado. Use --dominio empresa.local "
                "ou preencha /etc/adjoin/adjoin.conf."
            )
        if "." not in self.dominio:
            aviso(
                f"O domínio '{self.dominio}' não tem ponto no nome. "
                "Domínios AD normalmente usam algo como empresa.local."
            )


def carregar_config(caminho) -> Config:
    cfg = Config()
    p = Path(caminho)
    if not p.exists():
        return cfg
    cp = configparser.ConfigParser()
    try:
        cp.read(p, encoding="utf-8")
    except configparser.Error as exc:
        raise ErroAdjoin(f"Arquivo de configuração inválido ({p}): {exc}") from exc
    if not cp.has_section("dominio"):
        return cfg
    s = cp["dominio"]

    def texto(chave, padrao=""):
        return s.get(chave, padrao).strip()

    cfg.dominio = texto("dominio", cfg.dominio)
    cfg.realm = texto("realm", cfg.realm)
    cfg.servidor = texto("servidor", cfg.servidor)
    cfg.ou = texto("ou_computador", cfg.ou)
    cfg.admin = texto("usuario_admin", cfg.admin)
    cfg.senha_arquivo = texto("senha_arquivo", cfg.senha_arquivo)
    cfg.usuario_teste = texto("usuario_teste", cfg.usuario_teste)
    cfg.nome_curto = texto("nome_curto", cfg.nome_curto)
    cfg.dns_primario = texto("dns_primario", cfg.dns_primario)
    cfg.dns_secundario = texto("dns_secundario", cfg.dns_secundario)
    cfg.grupos_sudo = dividir_lista(s.get("grupos_sudo", ",".join(cfg.grupos_sudo)))
    cfg.permitir_grupos = dividir_lista(s.get("permitir_grupos", ""))
    cfg.definir_dns = ler_booleano(s.get("definir_dns"), cfg.definir_dns)
    cfg.sincronizar_hora = ler_booleano(s.get("sincronizar_hora"), cfg.sincronizar_hora)
    return cfg


def aplicar_cli(cfg: Config, args: argparse.Namespace) -> None:
    for attr in (
        "dominio",
        "realm",
        "servidor",
        "ou",
        "admin",
        "senha_arquivo",
        "nome_curto",
        "dns_primario",
        "dns_secundario",
    ):
        valor = getattr(args, attr, None)
        if valor is not None:
            setattr(cfg, attr, valor)
    if getattr(args, "definir_dns", None) is not None:
        cfg.definir_dns = args.definir_dns
    if getattr(args, "sincronizar_hora", None) is not None:
        cfg.sincronizar_hora = args.sincronizar_hora
    if getattr(args, "forcar", False):
        cfg.forcar = True
    if getattr(args, "nao_interativo", False):
        cfg.nao_interativo = True
    if getattr(args, "sudo_grupos", None):
        cfg.grupos_sudo = dividir_lista(args.sudo_grupos)
    if getattr(args, "permitir_grupos", None) is not None:
        cfg.permitir_grupos = dividir_lista(args.permitir_grupos)
    if getattr(args, "usuario_teste", None):
        cfg.usuario_teste = args.usuario_teste


def carregar_dotenv(caminho) -> dict[str, str]:
    """Lê um arquivo .env simples (CHAVE=VALOR), sem expandir variáveis."""
    valores: dict[str, str] = {}
    p = Path(caminho)
    try:
        texto = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return valores
    for linha in texto.splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        if linha.startswith("export "):
            linha = linha[7:].strip()
        if "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        chave = chave.strip()
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in ("'", '"'):
            valor = valor[1:-1]
        if chave:
            valores[chave] = valor
    return valores


def aplicar_env(cfg: Config) -> None:
    """Aplica variáveis AD_* do ambiente (inclusive as carregadas do .env)."""

    def texto(nome: str) -> Optional[str]:
        valor = os.environ.get(nome, "").strip()
        return valor or None

    for nome, attr in (
        ("AD_DOMINIO", "dominio"),
        ("AD_REALM", "realm"),
        ("AD_SERVIDOR", "servidor"),
        ("AD_OU", "ou"),
        ("AD_ADMIN", "admin"),
        ("AD_SENHA_ARQUIVO", "senha_arquivo"),
        ("AD_NOME_CURTO", "nome_curto"),
        ("AD_DNS_PRIMARIO", "dns_primario"),
        ("AD_DNS_SECUNDARIO", "dns_secundario"),
        ("AD_USUARIO_TESTE", "usuario_teste"),
    ):
        valor = texto(nome)
        if valor is not None:
            setattr(cfg, attr, valor)

    # Senha: não remove espaços (pode fazer parte da senha).
    senha = os.environ.get("AD_SENHA")
    if senha:
        cfg.senha = senha

    for nome, attr in (
        ("AD_DEFINIR_DNS", "definir_dns"),
        ("AD_SINCRONIZAR_HORA", "sincronizar_hora"),
        ("AD_NAO_INTERATIVO", "nao_interativo"),
        ("AD_FORCAR", "forcar"),
    ):
        valor = os.environ.get(nome, "").strip()
        if valor:
            setattr(cfg, attr, ler_booleano(valor, getattr(cfg, attr)))

    grupos = os.environ.get("AD_GRUPOS_SUDO")
    if grupos is not None and grupos.strip():
        cfg.grupos_sudo = dividir_lista(grupos)

    permitidos = os.environ.get("AD_PERMITIR_GRUPOS")
    if permitidos is not None:
        cfg.permitir_grupos = dividir_lista(permitidos)


def obter_senha(cfg: Config) -> str:
    if cfg.senha:
        return cfg.senha
    if cfg.senha_arquivo:
        caminho = Path(cfg.senha_arquivo)
        if not caminho.exists():
            raise ErroAdjoin(f"Arquivo de senha não encontrado: {caminho}")
        conteudo = caminho.read_text(encoding="utf-8").splitlines()
        if not conteudo:
            raise ErroAdjoin(f"Arquivo de senha vazio: {caminho}")
        return conteudo[0]
    senha_env = os.environ.get("ADJOIN_SENHA", "")
    if senha_env:
        return senha_env
    if cfg.nao_interativo or not sys.stdin.isatty():
        raise ErroAdjoin(
            "Senha do administrador não informada.\n"
            "Preencha AD_SENHA (ou AD_SENHA_ARQUIVO) no .env, use "
            "--senha-arquivo /caminho/arquivo (modo 600) ou rode interativamente."
        )
    return getpass.getpass(f"Senha de {cfg.admin}@{cfg.realm}: ")


# ---------------------------------------------------------------------------
# Detecção do sistema e da rede
# ---------------------------------------------------------------------------


def detectar_distro() -> dict:
    dados: dict[str, str] = {}
    arquivo = Path("/etc/os-release")
    if arquivo.exists():
        for linha in arquivo.read_text(encoding="utf-8").splitlines():
            if "=" in linha:
                chave, valor = linha.split("=", 1)
                dados[chave] = valor.strip().strip('"')
    bruto = f"{dados.get('ID', '')} {dados.get('ID_LIKE', '')}".lower().split()
    suportada = any(x in bruto for x in ("ubuntu", "debian", "tuxedo", "linuxmint", "pop"))
    return {
        "id": dados.get("ID", "desconhecido"),
        "nome": dados.get("PRETTY_NAME", "Sistema desconhecido"),
        "suportada": suportada,
    }


def ip_do_nome(nome: str) -> Optional[str]:
    try:
        return socket.gethostbyname(nome)
    except OSError:
        return None


def consultar_srv(nome: str, servidor: Optional[str] = None) -> list[str]:
    """Retorna os alvos (FQDN) de registros SRV, ordenados por prioridade."""
    alvos: list[tuple[int, str]] = []
    if comando_existe("dig"):
        cmd = ["dig", "+short", "+time=2", "+tries=1"]
        if servidor:
            cmd.append(f"@{servidor}")
        cmd += ["SRV", nome]
        proc = executar(cmd, capturar=True)
        for linha in (proc.stdout or "").splitlines():
            partes = linha.split()
            if len(partes) >= 4 and partes[-1].endswith("."):
                try:
                    alvos.append((int(partes[2]), partes[3].rstrip(".")))
                except ValueError:
                    pass
    if not alvos and comando_existe("host"):
        proc = executar(["host", "-t", "SRV", nome], capturar=True)
        for linha in (proc.stdout or "").splitlines():
            m = re.search(r"SRV record\s+(\d+)\s+\d+\s+\d+\s+(\S+)", linha)
            if m:
                alvos.append((int(m.group(1)), m.group(2).rstrip(".")))
    alvos.sort()
    vistos: list[str] = []
    for _, alvo in alvos:
        if alvo not in vistos:
            vistos.append(alvo)
    return vistos


def resolver_dc(cfg: Config) -> Optional[str]:
    if cfg.servidor:
        return cfg.servidor
    if not cfg.dominio:
        return None
    for sufixo in (f"_ldap._tcp.dc._msdcs.{cfg.dominio}", f"_kerberos._tcp.{cfg.dominio}"):
        alvos = consultar_srv(sufixo)
        if alvos:
            return alvos[0]
    return None


def porta_aberta(host: str, porta: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, porta), timeout=timeout):
            return True
    except OSError:
        return False


def offset_ntp(host: str, timeout: float = 3.0) -> Optional[float]:
    """Consulta SNTP simples e retorna o offset (servidor - local) em segundos."""
    pacote = b"\x1b" + 47 * b"\x00"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            t1 = time.time()
            sock.sendto(pacote, (host, 123))
            dados, _ = sock.recvfrom(48)
            t4 = time.time()
    except OSError:
        return None
    if len(dados) < 48:
        return None
    campos = struct.unpack("!12I", dados[:48])
    t2 = campos[8] + campos[9] / 2**32 - 2208988800
    t3 = campos[10] + campos[11] / 2**32 - 2208988800
    return ((t2 - t1) + (t3 - t4)) / 2


def realm_ingressado(dominio: str) -> bool:
    if not comando_existe("realm"):
        return False
    proc = executar(["realm", "list"], capturar=True, timeout=20)
    return dominio.lower() in (proc.stdout or "").lower()


# ---------------------------------------------------------------------------
# Verificações
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Resultado:
    status: str  # ok | aviso | falha | info
    titulo: str
    detalhe: str = ""


def imprimir_resultados(resultados: list[Resultado]) -> int:
    simbolos = {
        "ok": (C.VERDE, "✔"),
        "aviso": (C.AMARELO, "⚠"),
        "falha": (C.VERMELHO, "✖"),
        "info": (C.AZUL, "ℹ"),
    }
    for r in resultados:
        cor, simbolo = simbolos.get(r.status, ("", "•"))
        print(f"  {cor}{simbolo}{C.FIM} {r.titulo}")
        if r.detalhe:
            for linha in str(r.detalhe).splitlines():
                print(f"      {linha}")
    total_falhas = sum(1 for r in resultados if r.status == "falha")
    total_avisos = sum(1 for r in resultados if r.status == "aviso")
    print()
    if total_falhas:
        falha(f"{total_falhas} problema(s) crítico(s), {total_avisos} aviso(s).")
    elif total_avisos:
        aviso(f"Nenhum problema crítico, {total_avisos} aviso(s).")
    else:
        ok("Tudo certo.")
    return total_falhas


def executar_verificacoes(cfg: Config, *, completo: bool = True) -> list[Resultado]:
    res: list[Resultado] = []

    distro = detectar_distro()
    if distro["suportada"]:
        res.append(Resultado("ok", f"Sistema suportado: {distro['nome']}"))
    else:
        res.append(
            Resultado(
                "aviso",
                f"Sistema não testado: {distro['nome']}",
                "A ferramenta foi feita para Ubuntu/Debian (TUXEDO OS incluído).",
            )
        )

    if os.geteuid() == 0:
        res.append(Resultado("ok", "Executando como root"))
    else:
        res.append(
            Resultado("info", "Executando sem root", "Instalação e ingresso exigirão sudo.")
        )

    if not cfg.dominio:
        res.append(
            Resultado(
                "falha",
                "Domínio não informado",
                "Use --dominio empresa.local ou o arquivo /etc/adjoin/adjoin.conf.",
            )
        )
        return res

    res.append(Resultado("info", f"Domínio: {cfg.dominio}  (realm {cfg.realm})"))

    # Hostname / FQDN
    curto = cfg.nome_curto or socket.gethostname().split(".")[0]
    fqdn = f"{curto}.{cfg.dominio}"
    try:
        hosts_txt = Path("/etc/hosts").read_text(encoding="utf-8", errors="replace")
    except OSError:
        hosts_txt = ""
    if re.search(rf"(^|\s){re.escape(fqdn)}(\s|$)", hosts_txt, re.MULTILINE):
        res.append(Resultado("ok", f"/etc/hosts contém {fqdn}"))
    else:
        res.append(
            Resultado(
                "aviso",
                f"/etc/hosts não contém {fqdn}",
                "A ferramenta adiciona a entrada 127.0.1.1 durante a preparação.",
            )
        )

    # DNS / SRV
    if not comando_existe("dig") and not comando_existe("host"):
        res.append(
            Resultado(
                "aviso",
                "Ferramentas de DNS ausentes (dig/host)",
                "Instale dnsutils para validar os registros SRV do domínio.",
            )
        )
    else:
        registro = f"_ldap._tcp.dc._msdcs.{cfg.dominio}"
        alvos = consultar_srv(registro)
        if alvos:
            res.append(Resultado("ok", f"SRV {registro} encontrado: {', '.join(alvos)}"))
        else:
            diretos = consultar_srv(registro, cfg.servidor) if cfg.servidor else []
            if diretos:
                res.append(
                    Resultado(
                        "falha",
                        "SRV existe no DC, mas o DNS da estação não o enxerga",
                        f"Consulta direta em {cfg.servidor}: {', '.join(diretos)}.\n"
                        f"Aponte o DNS da estação para {cfg.servidor}.",
                    )
                )
            else:
                res.append(
                    Resultado(
                        "falha",
                        f"SRV {registro} não encontrado",
                        "O DNS desta estação não aponta para o controlador de domínio.\n"
                        "Configure o DNS para o IP do DC ou use --servidor.",
                    )
                )
        kdcs = consultar_srv(f"_kerberos._tcp.{cfg.dominio}")
        if kdcs:
            res.append(Resultado("ok", f"SRV _kerberos._tcp encontrado: {', '.join(kdcs)}"))

    if cfg.dominio.endswith(".local"):
        res.append(
            Resultado(
                "aviso",
                "Domínio com sufixo .local",
                "Isso conflita com mDNS/avahi. A ferramenta coloca o DNS antes "
                "do mDNS no nsswitch.conf; se ainda houver falha, desative o "
                "avahi-daemon ou use outro sufixo no AD.",
            )
        )

    dc = resolver_dc(cfg)
    if not dc:
        res.append(
            Resultado(
                "falha",
                "Controlador de domínio não resolvido",
                "Informe --servidor <IP-do-DC> ou corrija o DNS.",
            )
        )
    else:
        res.append(Resultado("ok", f"Controlador de domínio: {dc}"))
        portas = [
            (53, "DNS"),
            (88, "Kerberos"),
            (389, "LDAP"),
            (445, "SMB"),
        ]
        fechadas = []
        for porta, nome in portas:
            if not porta_aberta(dc, porta):
                fechadas.append(f"{porta}/{nome}")
        if fechadas:
            res.append(
                Resultado(
                    "falha",
                    f"Portas fechadas em {dc}: {', '.join(fechadas)}",
                    "Verifique firewall/roteamento entre a estação e o DC.",
                )
            )
        else:
            res.append(Resultado("ok", f"Portas essenciais abertas em {dc}"))
        if not porta_aberta(dc, 3268, timeout=2.0):
            res.append(
                Resultado(
                    "info",
                    "Porta 3268 (Global Catalog) fechada",
                    "Normalmente opcional; o ingresso funciona sem ela.",
                )
            )

        # Hora
        deslocamento = offset_ntp(dc)
        if deslocamento is None:
            res.append(
                Resultado(
                    "aviso",
                    "Não foi possível consultar a hora do DC (NTP/UDP 123)",
                    "A porta pode estar bloqueada. O Kerberos exige diferença menor que 5 min.",
                )
            )
        elif abs(deslocamento) <= 120:
            res.append(Resultado("ok", f"Relógio alinhado com o DC ({deslocamento:+.1f}s)"))
        elif abs(deslocamento) <= 300:
            res.append(
                Resultado(
                    "aviso",
                    f"Relógio com diferença de {deslocamento:+.1f}s",
                    "Perto do limite do Kerberos (5 min). Sincronize a hora.",
                )
            )
        else:
            res.append(
                Resultado(
                    "falha",
                    f"Relógio fora de sincronia ({deslocamento:+.1f}s)",
                    "O Kerberos rejeita diferenças acima de 5 min. "
                    "Rode 'adjoin preparar --sincronizar-hora'.",
                )
            )

    if systemctl_ativo("winbind"):
        res.append(
            Resultado(
                "aviso",
                "winbind está ativo",
                "winbind e SSSD podem conflitar. A preparação desativa o winbind.",
            )
        )

    if comando_existe("realm"):
        res.append(Resultado("ok", "realmd instalado"))
    else:
        res.append(
            Resultado(
                "info",
                "realmd não instalado",
                "Será instalado por 'adjoin preparar'.",
            )
        )

    ingressado = realm_ingressado(cfg.dominio)
    if ingressado:
        res.append(Resultado("ok", "Estação já consta em 'realm list'"))
    else:
        res.append(Resultado("info", "Estação ainda não ingressada no domínio"))

    if comando_existe("sssctl"):
        res.append(
            Resultado(
                "ok" if systemctl_ativo("sssd") else "falha",
                "Serviço SSSD " + ("ativo" if systemctl_ativo("sssd") else "inativo"),
            )
        )

    if completo and ingressado and not SIMULAR:
        res.extend(verificar_ingresso(cfg))

    return res


def comando_verificar(cfg: Config) -> int:
    titulo("Verificação da estação")
    if not cfg.dominio:
        if cfg.nao_interativo or not sys.stdin.isatty():
            raise ErroAdjoin("Informe o domínio com --dominio.")
        cfg.dominio = perguntar("Domínio AD (ex.: empresa.local)", "", obrigatorio=True)
        cfg.normalizar()
    resultados = executar_verificacoes(cfg)
    falhas = imprimir_resultados(resultados)
    return 1 if falhas else 0


# ---------------------------------------------------------------------------
# Preparação
# ---------------------------------------------------------------------------


def pacote_instalado(nome: str) -> bool:
    proc = executar(["dpkg-query", "-W", "-f=${Status}", nome], capturar=True)
    return proc.returncode == 0 and (proc.stdout or "").strip() == "install ok installed"


def fazer_backup() -> Optional[Path]:
    itens = [
        "/etc/sssd",
        "/etc/krb5.conf",
        "/etc/nsswitch.conf",
        "/etc/pam.d",
        "/etc/sudoers",
        "/etc/sudoers.d",
        "/etc/hosts",
        "/etc/hostname",
        "/etc/resolv.conf",
        "/etc/systemd/resolved.conf",
        "/etc/systemd/resolved.conf.d",
    ]
    existentes = [i for i in itens if Path(i).exists()]
    if not existentes:
        return None
    if SIMULAR:
        info("[SIMULAÇÃO] criaria backup em /var/backups/adjoin/")
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    destino = BACKUP_DIR / f"adjoin-{dt.datetime.now():%Y%m%d-%H%M%S}.tar.gz"
    proc = executar(
        ["tar", "--ignore-failed-read", "-czf", str(destino), *existentes],
        mutante=True,
        capturar=True,
    )
    if proc.returncode == 0 and destino.exists():
        ok(f"Backup criado: {destino}")
        return destino
    aviso("Não foi possível criar o backup automático.")
    return None


def preseed_krb5(cfg: Config) -> None:
    servidor = cfg.servidor or cfg.dominio
    selecoes = (
        f"krb5-config krb5-config/default_realm string {cfg.realm}\n"
        f"krb5-config krb5-config/kerberos_servers string {servidor}\n"
        f"krb5-config krb5-config/admin_server string {servidor}\n"
    )
    executar(["debconf-set-selections"], entrada=selecoes, mutante=True, capturar=True)


def instalar_pacotes(cfg: Config) -> None:
    passo("Instalando pacotes necessários")
    faltantes = [p for p in PACOTES if not pacote_instalado(p)]
    if not faltantes:
        ok("Todos os pacotes já estão instalados.")
        return
    info("Pacotes ausentes: " + ", ".join(faltantes))
    if SIMULAR:
        info(f"[SIMULAÇÃO] apt-get install {' '.join(faltantes)}")
        return
    preseed_krb5(cfg)
    env = {"DEBIAN_FRONTEND": "noninteractive"}
    proc = executar(["apt-get", "update"], mutante=True, capturar=True, env=env)
    if proc.returncode != 0:
        aviso("apt-get update falhou; tentando instalar mesmo assim.")
    proc = executar(
        ["apt-get", "install", "-y", *faltantes],
        mutante=True,
        capturar=False,
        env=env,
    )
    if proc.returncode != 0:
        raise ErroAdjoin(
            "Falha ao instalar pacotes. Verifique a conexão com a internet/repositórios "
            "e rode novamente."
        )
    ok("Pacotes instalados.")


def garantir_hosts(fqdn: str, curto: str) -> None:
    caminho = Path("/etc/hosts")
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        linhas = []
    if any(re.search(rf"(^|\s){re.escape(fqdn)}(\s|$)", linha) for linha in linhas):
        return
    alterado = False
    for i, linha in enumerate(linhas):
        if linha.strip().startswith("127.0.1.1"):
            linhas[i] = f"127.0.1.1\t{fqdn}\t{curto}"
            alterado = True
            break
    if not alterado:
        linhas.append(f"127.0.1.1\t{fqdn}\t{curto}")
    if SIMULAR:
        info(f"[SIMULAÇÃO] adicionaria {fqdn} em /etc/hosts")
        return
    escrever_arquivo("/etc/hosts", "\n".join(linhas) + "\n")
    ok(f"/etc/hosts atualizado com {fqdn}")


def configurar_hostname(cfg: Config) -> None:
    passo("Ajustando nome da estação")
    curto = cfg.nome_curto or socket.gethostname().split(".")[0]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,14}", curto):
        aviso(
            f"O nome '{curto}' pode ser inválido para o AD "
            "(use até 15 caracteres: letras, números e hífen)."
        )
    if SIMULAR:
        info(f"[SIMULAÇÃO] hostnamectl set-hostname {curto}")
    elif socket.gethostname() != curto:
        executar(["hostnamectl", "set-hostname", curto], mutante=True)
        ok(f"Hostname definido como {curto}")
    else:
        ok(f"Hostname atual: {curto}")
    garantir_hosts(f"{curto}.{cfg.dominio}", curto)


def interface_padrao() -> Optional[str]:
    if not comando_existe("ip"):
        return None
    proc = executar(["ip", "route", "show", "default"], capturar=True)
    m = re.search(r"\bdev\s+(\S+)", proc.stdout or "")
    return m.group(1) if m else None


def configurar_dns(cfg: Config) -> None:
    passo("Configurando DNS da estação")
    dc = cfg.dns_primario or cfg.servidor or resolver_dc(cfg)
    if not dc:
        aviso("DC não resolvido; DNS não foi alterado. Use --servidor.")
        return
    ip_dc = ip_do_nome(dc) or dc
    servidores = [ip_dc]
    if cfg.dns_secundario:
        servidores.append(cfg.dns_secundario)
        aviso(
            "DNS secundário configurado. Se ele não conhecer o domínio AD, pode "
            "responder NXDOMAIN e atrapalhar a resolução interna."
        )
    if SIMULAR:
        info(f"[SIMULAÇÃO] DNS: {', '.join(servidores)} (domínio {cfg.dominio})")
        return

    iface = interface_padrao()

    # 1) NetworkManager: persiste a configuração na conexão ativa.
    if comando_existe("nmcli") and iface:
        proc = executar(
            ["nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active"],
            capturar=True,
        )
        nome_conexao = None
        for linha in (proc.stdout or "").splitlines():
            partes = linha.split(":")
            if len(partes) >= 2 and partes[-1] == iface:
                nome_conexao = ":".join(partes[:-1])
                break
        if nome_conexao:
            proc = executar(
                [
                    "nmcli",
                    "connection",
                    "modify",
                    nome_conexao,
                    "ipv4.dns",
                    " ".join(servidores),
                    "ipv4.ignore-auto-dns",
                    "yes",
                    "ipv4.dns-search",
                    cfg.dominio,
                ],
                mutante=True,
                capturar=True,
            )
            if proc.returncode == 0:
                ok(
                    f"NetworkManager: conexão '{nome_conexao}' usará "
                    f"{', '.join(servidores)} (aplica no próximo boot)"
                )
            else:
                aviso("Não foi possível alterar a conexão no NetworkManager.")

    # 2) systemd-resolved: aplica agora, sem reiniciar a rede.
    if systemctl_ativo("systemd-resolved") and comando_existe("resolvectl"):
        if iface:
            executar(
                ["resolvectl", "dns", iface, *servidores], mutante=True, capturar=True
            )
            executar(
                ["resolvectl", "domain", iface, f"~{cfg.dominio}"],
                mutante=True,
                capturar=True,
            )
            ok(f"systemd-resolved: {iface} -> {', '.join(servidores)}")
        else:
            aviso("Interface padrão não identificada; DNS aplicado só globalmente.")

    # 3) Configuração persistente/fallback.
    if systemctl_ativo("systemd-resolved"):
        conteudo = (
            "[Resolve]\n"
            f"DNS={' '.join(servidores)}\n"
            f"Domains=~{cfg.dominio}\n"
        )
        escrever_arquivo(RESOLVED_DROPIN, conteudo, modo=0o644)
        executar(["resolvectl", "flush-caches"], mutante=True, capturar=True)
    else:
        conteudo = f"search {cfg.dominio}\n" + "".join(
            f"nameserver {s}\n" for s in servidores
        )
        escrever_arquivo("/etc/resolv.conf", conteudo, modo=0o644)
        ok("/etc/resolv.conf atualizado")
        aviso("Se o NetworkManager gerencia a rede, ele pode sobrescrever este arquivo.")


def configurar_hora(cfg: Config) -> None:
    passo("Sincronizando relógio com o controlador de domínio")
    dc = cfg.servidor or resolver_dc(cfg)
    if not dc:
        aviso("DC não resolvido; não foi possível configurar a hora.")
        return
    if SIMULAR:
        info(f"[SIMULAÇÃO] configuraria chrony para usar {dc}")
        return
    if not comando_existe("chronyc"):
        proc = executar(
            ["apt-get", "install", "-y", "chrony"],
            mutante=True,
            capturar=True,
            env={"DEBIAN_FRONTEND": "noninteractive"},
        )
        if proc.returncode != 0:
            aviso("Não foi possível instalar o chrony.")
            return
    escrever_arquivo(
        "/etc/chrony/conf.d/adjoin.conf",
        f"server {dc} iburst\nmakestep 1.0 3\n",
        modo=0o644,
    )
    executar(["systemctl", "enable", "--now", "chrony"], mutante=True)
    executar(["systemctl", "restart", "chrony"], mutante=True)
    time.sleep(3)
    executar(["chronyc", "makestep"], mutante=True, capturar=True)
    ok("Chrony configurado para sincronizar com o DC.")


def parar_winbind() -> None:
    if systemctl_ativo("winbind"):
        aviso("winbind ativo — desativando para evitar conflito com o SSSD.")
        executar(["systemctl", "disable", "--now", "winbind"], mutante=True)


def comando_preparar(cfg: Config, *, avisar_proximo: bool = True) -> int:
    precisa_root()
    cfg.validar()
    titulo("Preparando a estação")
    distro = detectar_distro()
    if not distro["suportada"]:
        aviso(f"Distribuição não testada: {distro['nome']}")
    fazer_backup()
    instalar_pacotes(cfg)
    configurar_hostname(cfg)
    if cfg.definir_dns:
        configurar_dns(cfg)
    else:
        info("Configuração de DNS ignorada (--no-dns).")
    ajustar_mdns(cfg)
    if cfg.sincronizar_hora:
        configurar_hora(cfg)
    parar_winbind()
    titulo("Preparação concluída")
    if avisar_proximo:
        info("Próximo passo: sudo adjoin ingressar")
    return 0


# ---------------------------------------------------------------------------
# Ingresso no domínio e configuração do SSSD
# ---------------------------------------------------------------------------


def descobrir_realm(cfg: Config) -> None:
    passo(f"Descobrindo o domínio {cfg.dominio}")
    if SIMULAR:
        info(f"[SIMULAÇÃO] realm discover --verbose {cfg.dominio}")
        return
    cmd = ["realm", "discover", "--verbose", cfg.dominio]
    proc = executar(cmd, capturar=True, timeout=60)
    if proc.returncode != 0:
        texto = ((proc.stdout or "") + (proc.stderr or "")).strip()
        raise ErroAdjoin(
            "Não foi possível descobrir o domínio.\n" + texto + "\n\n"
            "Verifique:\n"
            "- o DNS aponta para o DC? (adjoin verificar)\n"
            "- a estação alcança o DC nas portas 53, 88, 389 e 445?\n"
            "- o domínio está escrito corretamente? (ex.: empresa.local)"
        )
    texto = proc.stdout or ""
    if "active-directory" not in texto.lower():
        aviso("O domínio respondeu, mas não parece ser Active Directory.")
    ok("Domínio descoberto.")
    for linha in texto.splitlines():
        if any(
            chave in linha
            for chave in ("realm-name", "domain-name", "server-software", "client-software")
        ):
            detalhe(linha.strip())


def interpretar_erro_join(texto: str) -> str:
    t = texto.lower()
    dicas: list[str] = []
    if "invalid credentials" in t or "pre-authentication" in t or "incorrect password" in t:
        dicas.append("Usuário ou senha incorretos. Se necessário, use DOMINIO\\usuario.")
    if "clock skew" in t or "time skew" in t:
        dicas.append("Relógio fora de sincronia (limite de 5 min). Sincronize com o DC.")
    if "cannot contact any kdc" in t or "no such realm" in t or "couldn't find" in t:
        dicas.append("DNS não aponta para o DC ou registro SRV ausente. Rode 'adjoin verificar'.")
    if "insufficient access" in t or "constraint violation" in t or "quota" in t:
        dicas.append(
            "Sem permissão para criar a conta na OU informada, ou cota de máquinas esgotada."
        )
    if "already" in t and "join" in t:
        dicas.append("A estação já está ingressada. Use --forcar ou 'adjoin sair'.")
    if "ldap" in t and ("sign" in t or "strong" in t):
        dicas.append("O DC exige LDAP signing. Atualize o adcli ou use LDAPS.")
    if "dns" in t and "update" in t:
        dicas.append("Falha de atualização dinâmica de DNS; normalmente não impede o ingresso.")
    msg = "Falha no ingresso:\n" + texto.strip()
    if dicas:
        msg += "\n\nPossíveis causas:\n- " + "\n- ".join(dicas)
    return msg


def ingressar_realm(cfg: Config) -> None:
    curto = cfg.nome_curto or socket.gethostname().split(".")[0]
    passo(f"Ingressando a estação como {curto}.{cfg.dominio}")
    if SIMULAR:
        info(f"[SIMULAÇÃO] realm join --user {cfg.admin} {cfg.dominio}")
        return
    senha = obter_senha(cfg)
    cmd = [
        "realm",
        "join",
        "--unattended",
        "--verbose",
        "--user",
        cfg.admin,
        "--membership-software=adcli",
        "--client-software=sssd",
    ]
    if cfg.ou:
        cmd += ["--computer-ou", cfg.ou]
    nome_ad = re.sub(r"[^A-Za-z0-9-]", "", curto)[:15]
    if nome_ad and nome_ad != curto:
        cmd += ["--computer-name", nome_ad]
        aviso(f"Nome do computador no AD será '{nome_ad}' (limite de 15 caracteres).")
    cmd.append(cfg.dominio)
    proc = executar(
        cmd, entrada=senha + "\n", capturar=True, mutante=True, timeout=180
    )
    if proc.returncode != 0:
        raise ErroAdjoin(interpretar_erro_join((proc.stdout or "") + (proc.stderr or "")))
    ok("Estação ingressada no domínio.")


def sssd_usa_sockets() -> bool:
    """SSSD 2.9+ no Ubuntu/Debian ativa nss/pam por socket do systemd."""
    bases = ("/usr/lib/systemd/system", "/lib/systemd/system", "/etc/systemd/system")
    return any(Path(base, "sssd-nss.socket").exists() for base in bases)


def conteudo_sssd(cfg: Config) -> str:
    acesso = "ad"
    extra = ""
    if cfg.permitir_grupos:
        acesso = "simple"
        extra = "simple_allow_groups = " + ", ".join(cfg.permitir_grupos) + "\n"
    cabecalho = "[sssd]\nconfig_file_version = 2\n"
    # Com socket activation, listar nss/pam em 'services' faz o SSSD recusar
    # os sockets ("Misconfiguration found for the nss responder").
    if not sssd_usa_sockets():
        cabecalho += "services = nss, pam\n"
    cabecalho += f"domains = {cfg.dominio}\n"
    return (
        cabecalho
        + "\n"
        "[nss]\n"
        "filter_groups = root\n"
        "filter_users = root\n"
        "\n"
        "[pam]\n"
        "offline_credentials_expiration = 2\n"
        "\n"
        f"[domain/{cfg.dominio}]\n"
        "id_provider = ad\n"
        "auth_provider = ad\n"
        f"access_provider = {acesso}\n"
        "chpass_provider = ad\n"
        f"ad_domain = {cfg.dominio}\n"
        f"krb5_realm = {cfg.realm}\n"
        "realmd_tags = manages-system joined-with-adcli\n"
        "cache_credentials = True\n"
        "krb5_store_password_if_offline = True\n"
        f"default_domain_suffix = {cfg.dominio}\n"
        "use_fully_qualified_names = False\n"
        "fallback_homedir = /home/%u\n"
        "default_shell = /bin/bash\n"
        "ldap_id_mapping = True\n"
        "enumerate = False\n"
        "ad_gpo_access_control = permissive\n"
        "dyndns_update = false\n"
        "ldap_sasl_mech = GSSAPI\n"
        + extra
    )


def escrever_sssd(cfg: Config) -> None:
    passo("Escrevendo /etc/sssd/sssd.conf")
    if SIMULAR:
        info("[SIMULAÇÃO] escreveria /etc/sssd/sssd.conf")
        return
    escrever_arquivo(SSSD_CONF, conteudo_sssd(cfg), modo=0o600)
    ok("Configuração do SSSD gravada.")


def ajustar_mdns(cfg: Config, caminho: Optional[Path] = None) -> None:
    """Com domínio .local, consulta o DNS antes do mDNS.

    O perfil padrão do Ubuntu usa:
        hosts: files mdns4_minimal [NOTFOUND=return] dns
    Para nomes .local, o mDNS responde primeiro e o DNS nunca é consultado,
    quebrando a resolução do domínio AD. Esta função move o 'dns' para antes
    dos provedores mdns, mantendo o mDNS como fallback.
    """
    if not cfg.dominio.lower().endswith(".local"):
        return
    caminho = caminho or Path("/etc/nsswitch.conf")
    if not caminho.exists():
        return
    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    novas: list[str] = []
    alterou = False
    for linha in linhas:
        m = re.match(r"^(hosts:\s*)(.*)$", linha)
        if not m:
            novas.append(linha)
            continue
        campos = m.group(2).split()
        pos_mdns = next(
            (i for i, c in enumerate(campos) if c.startswith("mdns")), None
        )
        if pos_mdns is None or "dns" not in campos:
            novas.append(linha)
            continue
        if campos.index("dns") < pos_mdns:
            novas.append(linha)
            continue
        sem_dns = [c for c in campos if c != "dns"]
        pos = next(
            (i for i, c in enumerate(sem_dns) if c.startswith("mdns")), len(sem_dns)
        )
        sem_dns.insert(pos, "dns")
        novas.append(m.group(1) + " ".join(sem_dns))
        alterou = True
    if not alterou:
        return
    if SIMULAR:
        info("[SIMULAÇÃO] colocaria 'dns' antes do mDNS em /etc/nsswitch.conf")
        return
    escrever_arquivo(caminho, "\n".join(novas) + "\n")
    ok("/etc/nsswitch.conf: DNS consultado antes do mDNS (domínio .local).")


def garantir_nsswitch() -> None:
    caminho = Path("/etc/nsswitch.conf")
    if not caminho.exists():
        aviso("/etc/nsswitch.conf não encontrado.")
        return
    if SIMULAR:
        info("[SIMULAÇÃO] garantiria 'sss' em passwd/group/shadow")
        return
    linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    alvos = {"passwd", "group", "shadow"}
    alterou = False
    novas: list[str] = []
    for linha in linhas:
        m = re.match(r"^(\w+):\s*(.*)$", linha)
        if m and m.group(1) in alvos:
            campos = m.group(2).split()
            if "sss" not in campos:
                if "compat" in campos:
                    campos.insert(campos.index("compat") + 1, "sss")
                elif "files" in campos:
                    campos.insert(campos.index("files") + 1, "sss")
                else:
                    campos.append("sss")
                linha = f"{m.group(1)}: {' '.join(campos)}"
                alterou = True
        novas.append(linha)
    if alterou:
        escrever_arquivo("/etc/nsswitch.conf", "\n".join(novas) + "\n")
        ok("nsswitch.conf atualizado (sss adicionado).")
    else:
        ok("nsswitch.conf já contém sss.")


def habilitar_mkhomedir() -> None:
    passo("Habilitando criação automática de home")
    if SIMULAR:
        info("[SIMULAÇÃO] pam-auth-update --enable mkhomedir")
        return
    executar(
        ["pam-auth-update", "--enable", "mkhomedir"],
        mutante=True,
        capturar=True,
        env={"DEBIAN_FRONTEND": "noninteractive"},
    )
    comum = Path("/etc/pam.d/common-session")
    try:
        texto = comum.read_text(encoding="utf-8", errors="replace")
    except OSError:
        texto = ""
    if "pam_mkhomedir" not in texto:
        texto = texto.rstrip("\n") + (
            "\nsession optional pam_mkhomedir.so skel=/etc/skel umask=0022\n"
        )
        escrever_arquivo(comum, texto)
    ok("pam_mkhomedir configurado.")


def configurar_sudo(cfg: Config) -> None:
    if not cfg.grupos_sudo:
        return
    passo("Liberando sudo para grupos do AD")
    linhas = [
        "# Gerado por adjoin — grupos do Active Directory com sudo",
        f"# Domínio: {cfg.dominio}",
    ]
    for grupo in cfg.grupos_sudo:
        grupo = grupo.strip()
        if not grupo:
            continue
        escapado = grupo.replace(" ", r"\ ")
        linhas.append(f"%{escapado} ALL=(ALL:ALL) ALL")
    conteudo = "\n".join(linhas) + "\n"
    if SIMULAR:
        info(f"[SIMULAÇÃO] escreveria {SUDOERS_FILE}")
        return
    temporario = Path("/tmp/adjoin-sudoers.tmp")
    temporario.write_text(conteudo, encoding="utf-8")
    proc = executar(["visudo", "-cf", str(temporario)], capturar=True)
    if proc.returncode != 0:
        aviso("Sintaxe do sudoers inválida; regra de sudo não aplicada.")
        detalhe((proc.stderr or proc.stdout or "").strip())
        return
    escrever_arquivo(SUDOERS_FILE, conteudo, modo=0o440)
    temporario.unlink(missing_ok=True)
    ok("Regras de sudo aplicadas: " + ", ".join(cfg.grupos_sudo))


def sockets_sssd() -> list[str]:
    nomes = ["sssd-nss.socket", "sssd-pam.socket", "sssd-pac.socket"]
    return [
        nome
        for nome in nomes
        if any(
            Path(base, nome).exists()
            for base in ("/usr/lib/systemd/system", "/lib/systemd/system", "/etc/systemd/system")
        )
    ]


def reiniciar_sssd() -> None:
    passo("Reiniciando o SSSD")
    sockets = sockets_sssd()
    if SIMULAR:
        info("[SIMULAÇÃO] systemctl restart sssd")
        if sockets:
            info("[SIMULAÇÃO] systemctl reset-failed/start " + " ".join(sockets))
        return
    executar(["systemctl", "enable", "sssd"], mutante=True, capturar=True)
    executar(["systemctl", "restart", "sssd"], mutante=True)
    if sockets:
        executar(["systemctl", "reset-failed", *sockets], mutante=True, capturar=True)
        executar(["systemctl", "enable", *sockets], mutante=True, capturar=True)
        executar(["systemctl", "start", *sockets], mutante=True, capturar=True)
    time.sleep(2)
    if systemctl_ativo("sssd"):
        ok("SSSD ativo.")
    else:
        aviso("SSSD não ficou ativo. Rode 'adjoin diagnosticar'.")


def configurar_pos_ingresso(cfg: Config) -> None:
    escrever_sssd(cfg)
    garantir_nsswitch()
    ajustar_mdns(cfg)
    habilitar_mkhomedir()
    configurar_sudo(cfg)
    reiniciar_sssd()


def principal_maquina(cfg: Config) -> str:
    curto = (cfg.nome_curto or socket.gethostname()).split(".")[0]
    return f"{curto.upper()}$@{cfg.realm}"


def verificar_ingresso(cfg: Config) -> list[Resultado]:
    if SIMULAR:
        return []
    res: list[Resultado] = []
    proc = executar(["realm", "list"], capturar=True, timeout=20)
    if cfg.dominio.lower() in (proc.stdout or "").lower():
        res.append(Resultado("ok", "Estação consta como ingressada em 'realm list'"))
    else:
        res.append(Resultado("falha", "Estação NÃO consta em 'realm list'"))

    if Path("/etc/krb5.keytab").exists():
        if os.geteuid() != 0:
            res.append(
                Resultado(
                    "info",
                    "Keytab da máquina presente",
                    "A leitura do keytab exige root; rode 'sudo adjoin verificar'.",
                )
            )
        else:
            proc = executar(["klist", "-k", "/etc/krb5.keytab"], capturar=True, timeout=20)
            if proc.returncode == 0 and (proc.stdout or "").strip():
                res.append(Resultado("ok", "Keytab da máquina presente e legível"))
            else:
                res.append(Resultado("falha", "Keytab presente, mas ilegível ou vazio"))
    else:
        res.append(Resultado("falha", "Keytab da máquina ausente (/etc/krb5.keytab)"))

    if os.geteuid() != 0:
        res.append(
            Resultado(
                "info",
                "kinit não testado",
                "A validação da conta de máquina via keytab exige root.",
            )
        )
    else:
        principal = principal_maquina(cfg)
        ccache = "/tmp/adjoin-krb5cc-verificar"
        proc = executar(
            ["kinit", "-k", "-t", "/etc/krb5.keytab", principal],
            capturar=True,
            timeout=30,
            env={"KRB5CCNAME": f"FILE:{ccache}"},
        )
        if proc.returncode == 0:
            res.append(Resultado("ok", f"Conta de máquina autentica ({principal})"))
        else:
            res.append(
                Resultado(
                    "falha",
                    f"Falha ao autenticar a conta de máquina ({principal})",
                    ((proc.stdout or "") + (proc.stderr or "")).strip(),
                )
            )
        executar(
            ["kdestroy", "-c", f"FILE:{ccache}"], capturar=True, env={"KRB5CCNAME": f"FILE:{ccache}"}
        )

    proc = executar(["net", "ads", "testjoin"], capturar=True, timeout=30)
    if proc.returncode == 0:
        res.append(Resultado("ok", "net ads testjoin: ingresso válido"))
    else:
        res.append(
            Resultado(
                "info",
                "net ads testjoin não aplicável",
                "Clientes SSSD/adcli não usam secrets.tdb do Samba; ignore este item.",
            )
        )

    if systemctl_ativo("sssd"):
        res.append(Resultado("ok", "Serviço SSSD ativo"))
    else:
        res.append(Resultado("falha", "Serviço SSSD inativo"))

    if sssd_usa_sockets():
        for socket in ("sssd-nss.socket", "sssd-pam.socket"):
            if systemctl_ativo(socket):
                res.append(Resultado("ok", f"Responder {socket} ativo"))
            else:
                res.append(
                    Resultado(
                        "falha",
                        f"Responder {socket} inativo",
                        "Verifique se 'services = nss, pam' não está no sssd.conf "
                        "quando o SSSD usa socket activation. Rode 'sudo adjoin configurar'.",
                    )
                )

    if comando_existe("sssctl"):
        proc = executar(["sssctl", "domain-status", cfg.dominio], capturar=True, timeout=30)
        texto = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if "online" in texto.lower():
            res.append(Resultado("ok", "SSSD reporta o domínio online"))
        elif "must be run as root" in texto.lower() or "operation not permitted" in texto.lower():
            res.append(
                Resultado(
                    "info",
                    "Status do domínio não verificado",
                    "O 'sssctl domain-status' exige root; rode 'sudo adjoin verificar'.",
                )
            )
        else:
            res.append(Resultado("aviso", "SSSD não reporta domínio online", texto))

    if cfg.usuario_teste:
        proc = executar(["id", cfg.usuario_teste], capturar=True, timeout=30)
        if proc.returncode == 0:
            res.append(
                Resultado("ok", f"Usuário de teste resolvido: {(proc.stdout or '').strip()}")
            )
        else:
            res.append(
                Resultado(
                    "falha",
                    f"Não foi possível resolver o usuário {cfg.usuario_teste}",
                    (proc.stderr or "").strip(),
                )
            )
    return res


def comando_ingressar(cfg: Config, *, verificar_depois: bool = True) -> int:
    precisa_root()
    cfg.validar()
    if not comando_existe("realm") and not SIMULAR:
        raise ErroAdjoin("realmd não está instalado. Rode primeiro: sudo adjoin preparar")
    titulo("Ingresso no domínio")

    ja = realm_ingressado(cfg.dominio)
    if ja and not cfg.forcar:
        aviso("Esta estação já consta como ingressada.")
        if cfg.nao_interativo:
            info("Continuando para reaplicar a configuração do SSSD.")
        elif not confirmar("Reaplicar a configuração do SSSD e continuar?", True):
            return 0
    else:
        if ja and cfg.forcar:
            comando_sair(cfg, pedir_confirmacao=False)
        descobrir_realm(cfg)
        ingressar_realm(cfg)

    configurar_pos_ingresso(cfg)

    if verificar_depois:
        if SIMULAR:
            info("[SIMULAÇÃO] validação final não executada (nada foi alterado).")
        else:
            titulo("Validação final")
            resultados = executar_verificacoes(cfg, completo=True)
            falhas = imprimir_resultados(resultados)
            if falhas:
                return 1
    return 0


def comando_configurar(cfg: Config) -> int:
    precisa_root()
    cfg.validar()
    if not SSSD_CONF.exists() and not SIMULAR:
        raise ErroAdjoin("A estação ainda não foi ingressada. Rode: sudo adjoin ingressar")
    titulo("Reaplicando configuração")
    configurar_pos_ingresso(cfg)
    return 0


def comando_instalar(cfg: Config) -> int:
    comando_preparar(cfg, avisar_proximo=False)
    return comando_ingressar(cfg)


# ---------------------------------------------------------------------------
# Status, diagnóstico e saída
# ---------------------------------------------------------------------------


def comando_status(cfg: Config) -> int:
    titulo("Status da estação")
    print(f"  Hostname : {socket.gethostname()}")
    print(f"  FQDN     : {socket.getfqdn()}")
    print(f"  Domínio  : {cfg.dominio or '(não configurado)'}")
    print(f"  Realm    : {cfg.realm or '(não configurado)'}")
    dc = resolver_dc(cfg) if cfg.dominio else None
    print(f"  DC       : {dc or '(não resolvido)'}")
    print(f"  SSSD     : {'ativo' if systemctl_ativo('sssd') else 'inativo'}")
    print(f"  Ingressado: {'sim' if cfg.dominio and realm_ingressado(cfg.dominio) else 'não'}")

    if comando_existe("realm"):
        proc = executar(["realm", "list"], capturar=True, timeout=20)
        if (proc.stdout or "").strip():
            print("\n  realm list:")
            for linha in (proc.stdout or "").strip().splitlines():
                print(f"    {linha}")

    if comando_existe("sssctl") and cfg.dominio:
        proc = executar(["sssctl", "domain-status", cfg.dominio], capturar=True, timeout=30)
        texto = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if texto:
            print("\n  sssctl domain-status:")
            for linha in texto.splitlines():
                print(f"    {linha}")

    if Path("/etc/krb5.keytab").exists():
        proc = executar(["klist", "-k"], capturar=True)
        if (proc.stdout or "").strip():
            print("\n  Contas no keytab:")
            for linha in (proc.stdout or "").strip().splitlines():
                print(f"    {linha}")

    return 0


def comando_diagnosticar(cfg: Config) -> int:
    titulo("Diagnóstico")
    resultados = executar_verificacoes(cfg)
    imprimir_resultados(resultados)

    secoes: list[tuple[str, list[str]]] = [
        ("realm list", ["realm", "list"]),
        ("net ads testjoin", ["net", "ads", "testjoin"]),
        ("klist -k", ["klist", "-k"]),
        ("systemctl status sssd", ["systemctl", "status", "sssd", "--no-pager", "-l"]),
        ("journalctl sssd", ["journalctl", "-u", "sssd", "-n", "80", "--no-pager"]),
    ]
    if cfg.dominio and comando_existe("sssctl"):
        secoes.insert(1, ("sssctl domain-status", ["sssctl", "domain-status", cfg.dominio]))

    partes = [
        f"Diagnóstico adjoin {__version__} — {dt.datetime.now():%Y-%m-%d %H:%M:%S}",
        f"Host: {socket.gethostname()}  Domínio: {cfg.dominio}  DC: {resolver_dc(cfg)}",
        "",
        "== Verificações ==",
    ]
    for r in resultados:
        partes.append(f"[{r.status}] {r.titulo}")
        if r.detalhe:
            partes.extend("    " + linha for linha in str(r.detalhe).splitlines())

    for nome, cmd in secoes:
        if not comando_existe(cmd[0]):
            continue
        proc = executar(cmd, capturar=True, timeout=45)
        partes.append(f"\n== {nome} (rc={proc.returncode}) ==")
        partes.append(((proc.stdout or "") + (proc.stderr or "")).strip())

    if cfg.dominio:
        log_dominio = Path(f"/var/log/sssd/sssd_{cfg.dominio}.log")
        if log_dominio.exists():
            try:
                linhas = log_dominio.read_text(encoding="utf-8", errors="replace").splitlines()
                partes.append(f"\n== últimas 60 linhas de {log_dominio} ==")
                partes.extend(linhas[-60:])
            except OSError:
                pass

    if os.geteuid() == 0:
        destino = Path("/var/log/adjoin") / f"diagnostico-{dt.datetime.now():%Y%m%d-%H%M%S}.txt"
    else:
        destino = Path("/tmp") / f"adjoin-diagnostico-{dt.datetime.now():%Y%m%d-%H%M%S}.txt"
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text("\n".join(partes) + "\n", encoding="utf-8")
        print()
        ok(f"Relatório salvo em {destino}")
    except OSError as exc:
        aviso(f"Não foi possível salvar o relatório: {exc}")

    return 1 if any(r.status == "falha" for r in resultados) else 0


def comando_sair(cfg: Config, *, pedir_confirmacao: bool = True) -> int:
    precisa_root()
    cfg.validar()
    if not realm_ingressado(cfg.dominio):
        aviso("Esta estação não está ingressada no domínio.")
        return 0
    if pedir_confirmacao and not cfg.nao_interativo:
        if not confirmar(
            f"Sair do domínio {cfg.dominio}? Contas locais continuarão funcionando.", False
        ):
            return 0
    titulo("Saindo do domínio")
    if SIMULAR:
        info(f"[SIMULAÇÃO] realm leave --user {cfg.admin} {cfg.dominio}")
        return 0
    senha = obter_senha(cfg)
    cmd = ["realm", "leave", "--unattended", "--user", cfg.admin, cfg.dominio]
    proc = executar(
        cmd, entrada=senha + "\n", capturar=True, mutante=True, timeout=120
    )
    if proc.returncode != 0:
        raise ErroAdjoin(
            "Falha ao sair do domínio:\n"
            + ((proc.stdout or "") + (proc.stderr or "")).strip()
        )
    if SUDOERS_FILE.exists() and not SIMULAR:
        SUDOERS_FILE.unlink()
        ok("Regra de sudo removida.")
    if comando_existe("systemctl") and not SIMULAR:
        executar(["systemctl", "restart", "sssd"], mutante=True, capturar=True)
    ok("Estação removida do domínio.")
    info("Contas locais e o login de emergência continuam válidos.")
    return 0


# ---------------------------------------------------------------------------
# Assistente interativo
# ---------------------------------------------------------------------------


def perguntar(rotulo: str, padrao: str = "", obrigatorio: bool = False) -> str:
    sufixo = f" [{padrao}]" if padrao else ""
    while True:
        try:
            valor = input(f"{rotulo}{sufixo}: ").strip()
        except EOFError:
            raise ErroAdjoin(
                "Entrada encerrada. Use as opções de linha de comando "
                "com --nao-interativo em vez do assistente."
            )
        if not valor:
            valor = padrao
        if valor or not obrigatorio:
            return valor
        aviso("Campo obrigatório.")


def confirmar(rotulo: str, padrao: bool = True) -> bool:
    opcoes = "S/n" if padrao else "s/N"
    while True:
        try:
            valor = input(f"{rotulo} [{opcoes}]: ").strip().lower()
        except EOFError:
            return padrao
        if not valor:
            return padrao
        if valor in ("s", "sim", "y", "yes"):
            return True
        if valor in ("n", "nao", "não", "no"):
            return False


def assistente(cfg: Config) -> int:
    if cfg.nao_interativo:
        raise ErroAdjoin(
            "O assistente é interativo. Use 'adjoin instalar --nao-interativo' "
            "com as opções ou o arquivo de configuração."
        )
    titulo("adjoin — ingresso em Active Directory")
    print(
        "  Este assistente instala realmd/SSSD, configura DNS e ingressa\n"
        "  a estação no domínio. É preciso ter a senha de um administrador\n"
        "  do domínio (ou de uma conta com permissão para criar computadores).\n"
    )
    if not cfg.dominio:
        cfg.dominio = perguntar(
            "Domínio AD (ex.: empresa.local)", cfg.dominio, obrigatorio=True
        )
    cfg.normalizar()
    cfg.servidor = perguntar(
        "IP ou nome do controlador de domínio (vazio = descobrir via DNS)", cfg.servidor
    )
    cfg.admin = perguntar("Usuário administrador do domínio", cfg.admin)
    cfg.ou = perguntar("OU onde criar o computador (vazio = padrão do AD)", cfg.ou)
    grupos = perguntar(
        "Grupos do AD com sudo (separados por vírgula)",
        ", ".join(cfg.grupos_sudo) or "Domain Admins",
    )
    cfg.grupos_sudo = dividir_lista(grupos)
    cfg.definir_dns = confirmar(
        "Configurar o DNS desta estação para usar o DC?", cfg.definir_dns
    )
    cfg.sincronizar_hora = confirmar(
        "Sincronizar o relógio com o DC (instala chrony)?", cfg.sincronizar_hora
    )
    cfg.nome_curto = perguntar(
        "Nome curto da estação (até 15 caracteres)",
        cfg.nome_curto or socket.gethostname().split(".")[0],
    )

    print()
    print(f"  Domínio : {cfg.dominio}")
    print(f"  Realm   : {cfg.realm}")
    print(f"  DC      : {cfg.servidor or '(automático)'}")
    print(f"  Admin   : {cfg.admin}")
    print(f"  OU      : {cfg.ou or '(padrão)'}")
    print(f"  Sudo    : {', '.join(cfg.grupos_sudo) or '(nenhum)'}")
    print(f"  DNS     : {'sim' if cfg.definir_dns else 'não'}")
    print(f"  Host    : {cfg.nome_curto}")
    print()
    if not confirmar("Prosseguir com a instalação e o ingresso?", True):
        return 0
    return comando_instalar(cfg)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def construir_parser() -> argparse.ArgumentParser:
    comum = argparse.ArgumentParser(add_help=False)
    # Repetidos no subcomando para aceitar "adjoin instalar --config ...".
    # SUPPRESS evita que o subparser sobrescreva valores passados antes dele.
    comum.add_argument("--config", default=argparse.SUPPRESS, help="Arquivo de configuração")
    comum.add_argument("--env", default=argparse.SUPPRESS, help="Arquivo .env")
    comum.add_argument(
        "--simular",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Mostra o que seria feito, sem alterar o sistema",
    )
    comum.add_argument(
        "--verbose",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Mostra os comandos executados",
    )
    comum.add_argument("--log", default=argparse.SUPPRESS, help="Arquivo de log")
    comum.add_argument("--dominio", help="Domínio AD (ex.: empresa.local)")
    comum.add_argument("--realm", help="Realm Kerberos (padrão: domínio em maiúsculas)")
    comum.add_argument(
        "--servidor",
        help="IP ou FQDN do controlador de domínio (usado no DNS e nas verificações)",
    )
    comum.add_argument("--ou", help="OU onde criar a conta do computador")
    comum.add_argument("--admin", help="Usuário administrador do domínio")
    comum.add_argument("--senha-arquivo", help="Arquivo (modo 600) com a senha do admin")
    comum.add_argument("--nome-curto", help="Nome curto da estação (até 15 caracteres)")
    comum.add_argument(
        "--dns",
        dest="definir_dns",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Configurar o DNS da estação para usar o DC",
    )
    comum.add_argument("--dns-primario", help="DNS primário (padrão: o DC)")
    comum.add_argument("--dns-secundario", help="DNS secundário/fallback")
    comum.add_argument(
        "--sincronizar-hora",
        dest="sincronizar_hora",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Instalar/configurar chrony apontando para o DC",
    )
    comum.add_argument(
        "--sudo-grupos",
        help="Grupos do AD que terão sudo (separados por vírgula)",
    )
    comum.add_argument(
        "--permitir-grupos",
        help="Restringir login a estes grupos do AD (separados por vírgula)",
    )
    comum.add_argument("--usuario-teste", help="Usuário do AD para validar após o ingresso")
    comum.add_argument("--forcar", action="store_true", help="Sair e ingressar novamente")
    comum.add_argument(
        "--nao-interativo",
        action="store_true",
        help="Não fazer perguntas (exige todos os dados via opções/config)",
    )

    parser = argparse.ArgumentParser(
        prog="adjoin",
        description=(
            "Ingresso assistido de estações Linux (TUXEDO OS/Ubuntu) em "
            "Active Directory usando realmd + SSSD."
        ),
        epilog=(
            "Exemplos:\n"
            "  sudo adjoin verificar --dominio empresa.local\n"
            "  sudo adjoin preparar  --dominio empresa.local --servidor 10.0.0.10\n"
            "  sudo adjoin ingressar --dominio empresa.local --admin Administrador\n"
            "  sudo adjoin instalar  --config /etc/adjoin/adjoin.conf --nao-interativo\n"
            "  sudo adjoin diagnosticar\n"
            "  sudo adjoin sair\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", help="Arquivo de configuração (padrão: /etc/adjoin/adjoin.conf)")
    parser.add_argument("--env", help="Arquivo .env (padrão: ./.env)")
    parser.add_argument(
        "--simular",
        action="store_true",
        help="Mostra o que seria feito, sem alterar o sistema",
    )
    parser.add_argument("--verbose", action="store_true", help="Mostra os comandos executados")
    parser.add_argument("--log", help="Arquivo de log")
    parser.add_argument("--versao", action="store_true", help="Mostra a versão e sai")

    sub = parser.add_subparsers(dest="comando")

    sub.add_parser("verificar", parents=[comum], help="Verifica pré-requisitos (não altera nada)")
    sub.add_parser("preparar", parents=[comum], help="Instala pacotes e configura DNS/hostname")
    sub.add_parser("ingressar", parents=[comum], help="Ingressa no domínio e configura o SSSD")
    sub.add_parser("instalar", parents=[comum], help="Preparar + ingressar")
    sub.add_parser("configurar", parents=[comum], help="Reaplica a configuração do SSSD")
    sub.add_parser("status", parents=[comum], help="Mostra o status atual")
    sub.add_parser("diagnosticar", parents=[comum], help="Coleta um relatório de diagnóstico")
    sub.add_parser("sair", parents=[comum], help="Remove a estação do domínio")
    sub.add_parser("assistente", parents=[comum], help="Assistente interativo")
    return parser


def caminho_log_padrao() -> Path:
    if os.geteuid() == 0:
        return Path("/var/log/adjoin.log")
    return Path.home() / ".local/state/adjoin/adjoin.log"


def escolher_config(explicito: Optional[str]) -> str:
    if explicito:
        return explicito
    if CONF_PADRAO.exists():
        return str(CONF_PADRAO)
    local = Path("adjoin.conf")
    if local.exists():
        return str(local)
    return str(CONF_PADRAO)


def main(argv: Optional[list[str]] = None) -> int:
    global SIMULAR, VERBOSE, _arquivo_log
    parser = construir_parser()
    args = parser.parse_args(argv)
    if args.versao:
        print(f"adjoin {__version__}")
        return 0

    SIMULAR = bool(args.simular)
    VERBOSE = bool(args.verbose)
    C.ativar(sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
    _arquivo_log = Path(args.log) if args.log else caminho_log_padrao()

    env_explicito = getattr(args, "env", None)
    if env_explicito:
        env_path = Path(env_explicito)
        if not env_path.exists():
            falha(f"Arquivo .env não encontrado: {env_path}")
            return 1
    else:
        candidatos = [
            Path.cwd() / ".env",
            Path(__file__).resolve().parent / ".env",
        ]
        env_path = next((p for p in candidatos if p.exists()), candidatos[0])
    valores_env = carregar_dotenv(env_path)
    if valores_env:
        for chave, valor in valores_env.items():
            os.environ.setdefault(chave, valor)
        info(f"Configuração carregada de {env_path}")

    cfg = carregar_config(escolher_config(args.config))
    aplicar_env(cfg)
    aplicar_cli(cfg, args)
    cfg.normalizar()

    comandos = {
        "verificar": comando_verificar,
        "preparar": comando_preparar,
        "ingressar": comando_ingressar,
        "instalar": comando_instalar,
        "configurar": comando_configurar,
        "status": comando_status,
        "diagnosticar": comando_diagnosticar,
        "sair": comando_sair,
        "assistente": assistente,
    }
    comando = args.comando or "assistente"
    try:
        if SIMULAR:
            info("Modo simulação: nenhuma alteração será feita no sistema.")
        return comandos[comando](cfg)
    except ErroAdjoin as exc:
        print()
        falha(str(exc))
        return 1
    except OSError as exc:
        print()
        falha(f"Erro de sistema: {exc}")
        return 1
    except KeyboardInterrupt:
        print()
        aviso("Interrompido pelo usuário.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
