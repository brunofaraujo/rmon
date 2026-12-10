"""Carregamento de configuracao: variaveis de ambiente + inventario YAML."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def load_dotenv(path: str = ".env") -> None:
    """Carrega um .env simples para os.environ (para dev; em prod usa-se o systemd).

    Nao sobrescreve variaveis ja definidas no ambiente.
    """
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass
class WinRMConfig:
    scheme: str = "https"
    port: int = 5986
    transport: str = "ntlm"
    server_cert_validation: str = "ignore"
    read_timeout_sec: int = 30
    operation_timeout_sec: int = 25


# Id do balde dos hosts sem `env` declarado, quando o YAML ja usa ambientes.
# Nao pode ser "" - string vazia significa "todos os servidores" em servers_of().
SEM_AMBIENTE = "-"

# Papeis conhecidos, na ordem em que fazem sentido numa lista. O rotulo aparece
# ao lado do nome de cada host; o curto, onde falta espaco (mural, tabelas).
PAPEIS = {
    "app": "Servidor de aplicação",
    "jobs": "Servidor de jobs",
    "web": "Servidor web",
    "db": "Banco de dados",
    "homolog": "Homologação",
}
PAPEIS_CURTO = {
    "app": "Aplicação",
    "jobs": "Jobs",
    "web": "Web",
    "db": "Banco",
    "homolog": "Homologação",
}


@dataclass
class ServerConfig:
    name: str
    host: str
    # Nome para a tela. Vazio = o COMPUTERNAME coletado (app/nomes.py); o `name`
    # segue como chave interna (URL, banco, historico).
    label: str = ""
    # Ambiente: o escopo em que faz sentido comparar versoes. SGE/Financeiro e
    # RH sao instalacoes separadas do RM, com pacotes, customizacoes e bases
    # proprias - comparar uma com a outra so produz divergencia falsa.
    env: str = ""
    # Papel do host dentro do ambiente (app, jobs, web, homolog...). Um servidor
    # da camada web tem um conjunto de pacotes um pouco diferente do de
    # aplicacao, entao "faltando neste host" so vale entre hosts do mesmo papel.
    role: str = ""
    services: list[str] = field(default_factory=list)
    # Padroes (curinga) expandidos no proprio host a cada coleta: o que casar
    # esta instalado, o que sumiu foi desinstalado e simplesmente nao aparece.
    service_patterns: list[str] = field(default_factory=list)
    # Curingas que a descoberta deixa de fora, ainda que casem em
    # service_patterns: servico que nao interessa ao monitor nem aparece.
    service_exclude: list[str] = field(default_factory=list)
    app_health: dict[str, Any] | None = None
    cred: str = "default"
    jobs: dict[str, Any] | None = None
    # No de cluster NLB de terminal server: coleta o estado do NLB e os logons
    # RDP, e entra na drenagem/reingresso automatico (ver app/nlb.py).
    nlb: bool = False
    # host.name deste servidor no Elasticsearch. Vazio = o COMPUTERNAME que o
    # inventario ja coletou, em minusculas (casa "srv06n" e "srv06n.dominio").
    elastic_host: str = ""
    # Instancia deste no no Incus (VM). No do NLB que trava sem contato e
    # reiniciado por ela (app/incus.py); vazio = fisico, so alerta critico.
    incus_vm: str = ""
    # Pools do IIS que falam com o RM.Host deste servidor: reciclados sozinhos
    # quando ficam mais antigos que ele (app/portal.py). Vazio = nada.
    portal_pools: list[str] = field(default_factory=list)
    # Servidor de banco: bloco `sql` liga a coleta direta no SQL Server
    # (app/sqlmon.py) - porta, cred, bancos_rm, ignorar_backup. None = sem SQL.
    sql: dict[str, Any] | None = None
    # Guardiao (scheduler.iniciar_automatico) neste host. Nos bancos fica
    # desligado: SQL parado quase sempre e manutencao, e subir no meio dela
    # (modo de usuario unico, copia de arquivo) faz estrago.
    autocorrecao: bool = True


def credential_for(profile: str) -> tuple[str, str]:
    """Resolve (usuario, senha) WinRM para um perfil, lendo do ambiente.

    Procura RMON_CRED_<PERFIL>_USER / _PASSWORD. Se nao houver, cai no par
    legado RMON_WINRM_USER / RMON_WINRM_PASSWORD (perfil 'default').
    Nunca registra os valores.
    """
    prof = (profile or "default").strip().upper()
    user = os.environ.get(f"RMON_CRED_{prof}_USER")
    pw = os.environ.get(f"RMON_CRED_{prof}_PASSWORD")
    if user and pw:
        return user, pw
    return os.environ.get("RMON_WINRM_USER", ""), os.environ.get("RMON_WINRM_PASSWORD", "")


@dataclass
class Settings:
    secret_key: str
    admin_user: str
    admin_password_hash: str
    winrm_user: str
    winrm_password: str
    config_path: str
    packages_dir: str
    db_path: str
    db_dsn: str
    host: str
    port: int
    tv_token: str
    cookie_samesite: str
    cookie_secure: bool


def load_settings() -> Settings:
    load_dotenv(os.environ.get("RMON_DOTENV", ".env"))
    return Settings(
        secret_key=os.environ.get("RMON_SECRET_KEY", ""),
        admin_user=os.environ.get("RMON_ADMIN_USER", "admin"),
        admin_password_hash=os.environ.get("RMON_ADMIN_PASSWORD_HASH", ""),
        winrm_user=os.environ.get("RMON_WINRM_USER", ""),
        winrm_password=os.environ.get("RMON_WINRM_PASSWORD", ""),
        config_path=os.environ.get("RMON_CONFIG", "./config/servers.yaml"),
        packages_dir=os.environ.get("RMON_PACKAGES_DIR", "./pacotes"),
        db_path=os.environ.get("RMON_DB_PATH", "./data/rmon.db"),
        db_dsn=os.environ.get("RMON_DB_DSN", ""),
        host=os.environ.get("RMON_HOST", "127.0.0.1"),
        port=int(os.environ.get("RMON_PORT", "8080")),
        tv_token=os.environ.get("RMON_TV_TOKEN", "").strip(),
        cookie_samesite=(os.environ.get("RMON_COOKIE_SAMESITE", "lax").strip().lower() or "lax"),
        cookie_secure=(os.environ.get("RMON_COOKIE_SECURE", "").strip().lower()
                       in {"1", "true", "yes", "on"}),
    )


@dataclass
class Inventory:
    poll_interval_seconds: int
    winrm: WinRMConfig
    defaults: dict[str, Any]
    servers: list[ServerConfig]
    # id do ambiente -> rotulo para a tela (ex.: {"fin": "SGE/Financeiro"})
    environments: dict[str, str] = field(default_factory=dict)

    def envs(self) -> list[tuple[str, str]]:
        """Ambientes existentes, na ordem em que aparecem no inventario.

        Quando ha ambiente declarado, os hosts que ficaram **sem** `env` ganham
        um balde proprio no fim da lista: sem ele, um servidor esquecido no YAML
        nao apareceria em ambiente nenhum e sumiria da tela de inventario.
        """
        vistos: list[str] = []
        orfaos = False
        for s in self.servers:
            if not s.env:
                orfaos = True
            elif s.env not in vistos:
                vistos.append(s.env)
        saida = [(e, self.environments.get(e, e)) for e in vistos]
        if vistos and orfaos:
            saida.append((SEM_AMBIENTE, "Sem ambiente"))
        return saida

    def servers_of(self, env: str) -> list[ServerConfig]:
        if env == SEM_AMBIENTE:
            return [s for s in self.servers if not s.env]
        return [s for s in self.servers if not env or s.env == env]


# O que `RM.Host*` traz junto e nao e o RM rodando: o RM.Host.Cleanner e uma
# ferramenta de limpeza, dispensavel, que nem precisaria estar ativa - parado ou
# no ar, nao diz nada sobre a saude da instalacao. As duas grafias (o servico
# vem com "Cleanner" no parque) ficam cobertas pelo curinga.
SERVICE_EXCLUDE_DEFAULT = ["RM.Host.Clean*"]


def _exclude(raw: dict, defaults: dict) -> list[str]:
    """Exclusoes efetivas: do servidor, senao de defaults, senao as nossas.

    Lista vazia declarada e respeitada ([] = nao excluir nada), por isso a
    presenca da chave conta, e nao a lista ser vazia.
    """
    for fonte in (raw, defaults):
        if "service_exclude" in fonte:
            return [str(x) for x in (fonte.get("service_exclude") or [])]
    return list(SERVICE_EXCLUDE_DEFAULT)


def load_inventory(path: str) -> Inventory:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    winrm = WinRMConfig(**(data.get("winrm") or {}))
    defaults = data.get("defaults") or {}
    default_services = list((defaults.get("services") or []))
    default_patterns = list((defaults.get("service_patterns") or []))
    servers: list[ServerConfig] = []
    for raw in data.get("servers") or []:
        servers.append(
            ServerConfig(
                name=raw["name"],
                host=raw["host"],
                label=str(raw.get("label") or "").strip(),
                env=str(raw.get("env") or "").strip(),
                role=str(raw.get("role") or "").strip(),
                services=list(raw.get("services") or default_services),
                service_patterns=list(raw.get("service_patterns") or default_patterns),
                service_exclude=_exclude(raw, defaults),
                app_health=raw.get("app_health"),
                cred=raw.get("cred", "default"),
                jobs=raw.get("jobs"),
                nlb=bool(raw.get("nlb", False)),
                elastic_host=str(raw.get("elastic_host") or "").strip(),
                incus_vm=str(raw.get("incus_vm") or "").strip(),
                portal_pools=[str(p).strip() for p in raw.get("portal_pools") or [] if str(p).strip()],
                sql=dict(raw["sql"]) if isinstance(raw.get("sql"), dict) else None,
                autocorrecao=bool(raw.get("autocorrecao", True)),
            )
        )
    ambientes = {str(k): str(v) for k, v in (data.get("environments") or {}).items()}
    return Inventory(
        poll_interval_seconds=int(data.get("poll_interval_seconds", 60)),
        winrm=winrm,
        defaults=defaults,
        servers=servers,
        environments=ambientes,
    )
