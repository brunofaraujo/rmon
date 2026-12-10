"""Camada de dados em PostgreSQL (psycopg3). Conexoes curtas (sem estado compartilhado entre threads)."""
from __future__ import annotations

import re
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

_DSN = ""

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id serial PRIMARY KEY,
        username text UNIQUE NOT NULL,
        password_hash text NOT NULL,
        role text NOT NULL DEFAULT 'viewer',
        active boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(),
        last_login timestamptz
    )""",
    """CREATE TABLE IF NOT EXISTS audit_log (
        id bigserial PRIMARY KEY,
        ts timestamptz NOT NULL DEFAULT now(),
        username text, action text NOT NULL, detail text, ip text
    )""",
    "CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC)",
    """CREATE TABLE IF NOT EXISTS checks (
        id bigserial PRIMARY KEY,
        ts timestamptz NOT NULL DEFAULT now(),
        server text NOT NULL,
        reachable boolean NOT NULL,
        cpu real, mem_pct real, uptime_sec bigint,
        disks jsonb, services jsonb, events jsonb,
        app_ok boolean, app_ms integer, error text
    )""",
    "CREATE INDEX IF NOT EXISTS idx_checks_server_ts ON checks(server, ts DESC)",
    """CREATE TABLE IF NOT EXISTS alerts_log (
        id bigserial PRIMARY KEY,
        ts timestamptz NOT NULL DEFAULT now(),
        server text NOT NULL, kind text NOT NULL, problem text NOT NULL, message text
    )""",
    "CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts_log(ts DESC)",
    """CREATE TABLE IF NOT EXISTS app_config (
        key text PRIMARY KEY, value jsonb, updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS full_name text",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email text",
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS users_count integer",
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS jobs jsonb",
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS broker jsonb",
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS commit_pct real",
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS jobrunners jsonb",
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS nlb jsonb",
    # problemas de padronizacao entre os nos (scheduler.padrao_cluster)
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS padrao jsonb",
    # teto de memoria do JobRunner no Windows (app/limite_jr.py); NULL = nao instalado
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS limite_jr jsonb",
    # DLLs da pasta Custom bloqueadas pelo Windows (app/customizacao.py); NULL = sem pasta
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS customizacao jsonb",
    # idade dos pools do IIS x RM.Host (app/portal.py); NULL = servidor sem portal_pools
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS portal jsonb",
    # SQL Server dos bancos (app/sqlmon.py); NULL = servidor sem bloco `sql`
    "ALTER TABLE checks ADD COLUMN IF NOT EXISTS sql jsonb",
    # --- inventario de software (cadencia propria, nao entra em checks) ---
    """CREATE TABLE IF NOT EXISTS host_packages (
        server text NOT NULL,
        pkg_key text NOT NULL,
        name text NOT NULL,
        version text,
        publisher text,
        install_date date,
        arch text,
        source text NOT NULL DEFAULT 'registry',
        detail text,
        first_seen timestamptz NOT NULL DEFAULT now(),
        last_seen timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (server, pkg_key)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_host_packages_key ON host_packages(pkg_key)",
    """CREATE TABLE IF NOT EXISTS package_events (
        id bigserial PRIMARY KEY,
        ts timestamptz NOT NULL DEFAULT now(),
        server text NOT NULL, pkg_key text NOT NULL, name text NOT NULL,
        kind text NOT NULL, old_version text, new_version text, source text
    )""",
    "CREATE INDEX IF NOT EXISTS idx_package_events_ts ON package_events(ts DESC)",
    """CREATE TABLE IF NOT EXISTS package_catalog (
        id bigserial PRIMARY KEY,
        origin text NOT NULL,
        produto text NOT NULL,
        version text NOT NULL,
        pkg_key text,
        arquivo text, pasta text, tamanho bigint, url text, nota text,
        ts timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_package_catalog_key ON package_catalog(pkg_key)",
    """CREATE TABLE IF NOT EXISTS inventory_runs (
        server text PRIMARY KEY,
        ts timestamptz NOT NULL DEFAULT now(),
        ok boolean NOT NULL, packages integer, error text, duration_ms integer,
        computer text, os text
    )""",
    "ALTER TABLE inventory_runs ADD COLUMN IF NOT EXISTS last_upgrade timestamptz",
    """CREATE TABLE IF NOT EXISTS install_tasks (
        id bigserial PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now(),
        created_by text,
        server text NOT NULL,
        produto text, version text, arquivo text, pkg_key text,
        action text NOT NULL,
        mode text NOT NULL,
        status text NOT NULL DEFAULT 'pending',
        started_at timestamptz, finished_at timestamptz,
        exit_code integer, comando text, output text, error text, checks jsonb
    )""",
    "CREATE INDEX IF NOT EXISTS idx_install_tasks_fila ON install_tasks(status, id)",
    # resultado da regeracao do broker depois do instalador (broker_regen)
    "ALTER TABLE install_tasks ADD COLUMN IF NOT EXISTS broker jsonb",
    # processos de job (RM.Host.JobRunner) que o RMon encerrou: automatico ou
    # pelo botao. O resto (motivo, memoria, job, amostras) fica em `dados`.
    """CREATE TABLE IF NOT EXISTS job_kills (
        id bigserial PRIMARY KEY,
        ts timestamptz NOT NULL DEFAULT now(),
        server text NOT NULL, pid integer, origem text NOT NULL, por text,
        ok boolean NOT NULL, idjob bigint, usuario text, dados jsonb
    )""",
    "CREATE INDEX IF NOT EXISTS idx_job_kills_ts ON job_kills(ts DESC)",
]


def init(dsn: str) -> None:
    global _DSN
    _DSN = dsn


def _conn() -> psycopg.Connection:
    return psycopg.connect(_DSN, row_factory=dict_row, autocommit=True)


# Versao do formato do inventario. Subir este numero faz o inventario ser
# recolhido do zero na proxima coleta.
INVENTORY_SCHEMA = 3


def init_db() -> None:
    with _conn() as c:
        for stmt in _SCHEMA:
            c.execute(stmt)
    _migrar_inventario()
    _carregar_job_kills_antigos()


def _migrar_inventario() -> None:
    """Zera o inventario quando o formato dos itens muda.

    As fontes e as chaves de pacote mudaram (de "todo software instalado" para
    "software TOTVS"). Sem limpar, a coleta seguinte veria as linhas antigas
    como pacotes desinstalados e encheria a linha do tempo de remocoes que nunca
    aconteceram. Zerado, o proximo ciclo semeia de novo - sem gerar eventos.
    """
    try:
        atual = int(get_config("inventory_schema", 0) or 0)
    except (TypeError, ValueError):
        atual = 0
    if atual >= INVENTORY_SCHEMA:
        return
    with _conn() as c:
        c.execute("DELETE FROM host_packages")
        c.execute("DELETE FROM inventory_runs")
    set_config("inventory_schema", INVENTORY_SCHEMA)


def _epoch(rows: list[dict]) -> list[dict]:
    for r in rows:
        if r.get("ts") is not None and not isinstance(r["ts"], (int, float)):
            r["ts"] = r["ts"].timestamp()
    return rows


# ---------- metricas ----------
def insert_check(server: str, result: dict[str, Any]) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO checks (server, reachable, cpu, mem_pct, uptime_sec,
                 disks, services, events, app_ok, app_ms, error, users_count, jobs,
                 broker, commit_pct, jobrunners, nlb, padrao, limite_jr, customizacao, portal, sql)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (server, bool(result.get("reachable")), result.get("cpu"), result.get("mem_pct"),
             result.get("uptime_sec"), Jsonb(result.get("disks") or []),
             Jsonb(result.get("services") or []), Jsonb(result.get("events") or []),
             result.get("app_ok"), result.get("app_ms"), result.get("error"), result.get("users_count"),
             Jsonb(result["jobs"]) if result.get("jobs") else None,
             Jsonb(result.get("broker") or []), result.get("commit_pct"),
             Jsonb(result["jobrunners"]) if result.get("jobrunners") else None,
             Jsonb(result["nlb"]) if result.get("nlb") else None,
             Jsonb(result["padrao"]) if result.get("padrao") else None,
             Jsonb(result["limite_jr"]) if result.get("limite_jr") else None,
             Jsonb(result["customizacao"]) if result.get("customizacao") else None,
             Jsonb(result["portal"]) if result.get("portal") else None,
             Jsonb(result["sql"]) if result.get("sql") else None),
        )


def broker_max(days: int = 30) -> dict[str, dict[str, int]]:
    """Maior tamanho ja visto de cada arquivo de broker, POR HOST.

    A referencia e o passado do proprio host, nao o parque: o mesmo painel
    monitora instalacoes diferentes (o broker do RH tem 33KB e o do SGE 558KB -
    ambos corretos), entao o unico numero que significa alguma coisa e o tamanho
    que aquele host ja teve.
    """
    with _conn() as c:
        rows = c.execute(
            """SELECT server, b->>'name' AS nome, max((b->>'size')::bigint) AS maior
                 FROM checks, LATERAL jsonb_array_elements(broker) b
                WHERE ts > now() - (%s || ' days')::interval
                  AND jsonb_typeof(broker) = 'array' AND (b->>'size') IS NOT NULL
                GROUP BY 1, 2""",
            (str(int(days)),),
        ).fetchall()
    ref: dict[str, dict[str, int]] = {}
    for r in rows:
        ref.setdefault(r["server"], {})[r["nome"]] = int(r["maior"])
    return ref


def broker_estado(days: int = 1) -> dict[str, dict[str, bool]]:
    """Por host e arquivo: o broker esta ESTAVEL entre as duas ultimas coletas?

    Um broker sendo gerado agora cresce de uma coleta para a outra - julgar o
    tamanho no meio da escrita seria alarme falso. Esperar um tempo fixo, por
    outro lado, deixa passar o incidente curto: em 24/08 o arquivo do .34 ficou
    truncado por 7 minutos e ninguem foi avisado, porque a janela era de 10.
    Duas coletas com o mesmo tamanho e a mesma data ja provam que parou de
    crescer, e isso custa um ciclo, nao dez minutos.
    """
    with _conn() as c:
        rows = c.execute(
            """WITH ult AS (
                   SELECT server, broker,
                          row_number() OVER (PARTITION BY server ORDER BY ts DESC) AS rn
                     FROM checks
                    WHERE jsonb_typeof(broker) = 'array' AND broker <> '[]'::jsonb
                      AND ts > now() - (%s || ' days')::interval
               ), item AS (
                   SELECT server, rn, b->>'name' AS nome, b->>'size' AS tam, b->>'mtime' AS mtime
                     FROM ult, LATERAL jsonb_array_elements(broker) b
                    WHERE rn <= 2
               )
               SELECT a.server, a.nome,
                      (a.tam IS NOT DISTINCT FROM p.tam
                       AND a.mtime IS NOT DISTINCT FROM p.mtime) AS estavel
                 FROM item a
                 LEFT JOIN item p ON p.server = a.server AND p.nome = a.nome AND p.rn = 2
                WHERE a.rn = 1""",
            (str(int(days)),),
        ).fetchall()
    estado: dict[str, dict[str, bool]] = {}
    for r in rows:
        estado.setdefault(r["server"], {})[r["nome"]] = bool(r["estavel"])
    return estado


def fila_hist(n: int = 3) -> dict[str, list[dict]]:
    """As ultimas `n` leituras da fila de jobs de cada host, da mais nova para a
    mais velha.

    Existe para o alerta de fila travada exigir confirmacao: uma unica leitura
    dizendo "nada concluiu" pode ser a borda de uma janela ociosa, e era isso que
    fazia o alerta abrir e fechar de tres em tres minutos. Uma consulta so para o
    parque inteiro - a mesma ideia de broker_estado().
    """
    with _conn() as c:
        rows = c.execute(
            """SELECT server, fila FROM (
                   SELECT server, jobs->'queue' AS fila,
                          row_number() OVER (PARTITION BY server ORDER BY ts DESC) AS rn
                     FROM checks
                    WHERE ts > now() - interval '6 hours'
                      AND jsonb_typeof(jobs->'queue') = 'object'
               ) x WHERE rn <= %s ORDER BY server, rn""",
            (max(1, int(n)),),
        ).fetchall()
    hist: dict[str, list[dict]] = {}
    for r in rows:
        hist.setdefault(r["server"], []).append(r["fila"])
    return hist


# Ultima coleta de cada servidor descendo o indice (server, ts DESC): uma busca
# para achar o proximo nome e outra para a linha mais nova dele. O DISTINCT ON
# equivalente ordenava a tabela inteira (com os jsonb) em disco a cada chamada -
# ~600 MB e 4 s com 30 dias de historico; com painel, mural e ciclo chamando
# juntos, o disco saturou em 03/11 e o painel nao abria mais depois do login.
_ULTIMA_COLETA = """
    WITH RECURSIVE s AS (
        (SELECT server FROM checks ORDER BY server LIMIT 1)
        UNION ALL
        SELECT (SELECT c.server FROM checks c WHERE c.server > s.server
                 ORDER BY c.server LIMIT 1)
          FROM s WHERE s.server IS NOT NULL
    )
    SELECT u.* FROM s, LATERAL (
        SELECT * FROM checks c WHERE c.server = s.server ORDER BY c.ts DESC LIMIT 1
    ) u
    WHERE s.server IS NOT NULL
    ORDER BY u.server"""


def latest_per_server() -> list[dict]:
    with _conn() as c:
        rows = c.execute(_ULTIMA_COLETA).fetchall()
    return _epoch(rows)


def computadores() -> dict[str, str]:
    """COMPUTERNAME de cada servidor, como o inventario o coletou: e por ele que
    o servidor e achado no Elasticsearch (host.name), mesmo com o WinRM fora."""
    with _conn() as c:
        rows = c.execute("SELECT server, computer FROM inventory_runs "
                         "WHERE computer IS NOT NULL AND computer <> ''").fetchall()
    return {r["server"]: r["computer"] for r in rows}


def fail_streak(server: str, limit: int = 20) -> int:
    """Quantas coletas consecutivas (a partir da mais recente) falharam.

    Base do antiflapping: uma coleta isolada que estoura o timeout do WinRM nao
    significa servidor fora do ar. Le do banco em vez de guardar em memoria para
    que o valor sobreviva a um restart do RMon e seja igual no alerta e no mural.
    """
    with _conn() as c:
        rows = c.execute(
            "SELECT reachable FROM checks WHERE server=%s ORDER BY ts DESC LIMIT %s",
            (server, limit),
        ).fetchall()
    n = 0
    for r in rows:
        if r["reachable"]:
            break
        n += 1
    return n


def history(server: str, limit: int = 120) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM checks WHERE server=%s ORDER BY ts DESC LIMIT %s", (server, limit)
        ).fetchall()
    return _epoch(rows)


def series(server: str, hours: int = 24) -> list[dict]:
    """Serie temporal p/ graficos futuros."""
    with _conn() as c:
        rows = c.execute(
            """SELECT ts, cpu, mem_pct, app_ms, reachable FROM checks
               WHERE server=%s AND ts > now() - (%s || ' hours')::interval ORDER BY ts""",
            (server, str(hours)),
        ).fetchall()
    return _epoch(rows)


def prune(keep_days: int = 30) -> int:
    with _conn() as c:
        cur = c.execute("DELETE FROM checks WHERE ts < now() - (%s || ' days')::interval", (str(keep_days),))
        c.execute("DELETE FROM audit_log WHERE ts < now() - interval '180 days'")
        # Um problema aberto ha mais de 180 dias (disco cheio que ninguem
        # resolve) guarda o seu 'raised': sem ele, o restart seguinte o daria
        # por novo e notificaria de novo (ver open_alerts).
        c.execute("DELETE FROM alerts_log WHERE ts < now() - interval '180 days'"
                  f" AND id NOT IN (SELECT id FROM ({_ULTIMO_REGISTRO}) u WHERE kind = 'raised')")
        # mudancas de pacote sao raras e valiosas na investigacao: guarda 1 ano
        c.execute("DELETE FROM package_events WHERE ts < now() - interval '365 days'")
        return cur.rowcount


# ---------- usuarios ----------
def count_users() -> int:
    with _conn() as c:
        return c.execute("SELECT count(*) AS n FROM users").fetchone()["n"]


def get_user(username: str) -> dict | None:
    with _conn() as c:
        return c.execute("SELECT * FROM users WHERE username=%s", (username,)).fetchone()


def list_users() -> list[dict]:
    with _conn() as c:
        return c.execute("SELECT id, username, full_name, email, role, active, created_at, last_login FROM users ORDER BY username").fetchall()


def update_profile(username: str, full_name: str, email: str) -> None:
    with _conn() as c:
        c.execute("UPDATE users SET full_name=%s, email=%s WHERE username=%s", (full_name, email, username))


def create_user(username: str, password_hash: str, role: str = "viewer") -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO users (username, password_hash, role) VALUES (%s,%s,%s)
               ON CONFLICT (username) DO UPDATE SET password_hash=EXCLUDED.password_hash, role=EXCLUDED.role, active=true""",
            (username, password_hash, role),
        )


def insert_user(username: str, password_hash: str, role: str = "viewer",
                full_name: str = "", email: str = "") -> bool:
    """Cria usuario novo. Retorna False se o login ja existe."""
    with _conn() as c:
        cur = c.execute(
            """INSERT INTO users (username, password_hash, role, full_name, email)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT (username) DO NOTHING""",
            (username, password_hash, role, full_name or None, email or None),
        )
        return cur.rowcount > 0


def update_user(username: str, full_name: str, email: str, role: str, active: bool) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE users SET full_name=%s, email=%s, role=%s, active=%s WHERE username=%s",
            (full_name or None, email or None, role, active, username),
        )


def delete_user(username: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM users WHERE username=%s", (username,))


def count_active_admins(exclude: str | None = None) -> int:
    with _conn() as c:
        return c.execute(
            "SELECT count(*) AS n FROM users WHERE role='admin' AND active AND username <> %s",
            (exclude or "",),
        ).fetchone()["n"]


def set_password(username: str, password_hash: str) -> None:
    with _conn() as c:
        c.execute("UPDATE users SET password_hash=%s WHERE username=%s", (password_hash, username))


def set_active(username: str, active: bool) -> None:
    with _conn() as c:
        c.execute("UPDATE users SET active=%s WHERE username=%s", (active, username))


def set_role(username: str, role: str) -> None:
    with _conn() as c:
        c.execute("UPDATE users SET role=%s WHERE username=%s", (role, username))


def touch_login(username: str) -> None:
    with _conn() as c:
        c.execute("UPDATE users SET last_login=now() WHERE username=%s", (username,))


# ---------- auditoria / alertas / config ----------
def audit(username: str | None, action: str, detail: str | None = None, ip: str | None = None) -> None:
    try:
        with _conn() as c:
            c.execute("INSERT INTO audit_log (username, action, detail, ip) VALUES (%s,%s,%s,%s)",
                      (username, action, detail, ip))
    except Exception:  # nunca quebra o fluxo por causa de log
        pass


def recent_audit(limit: int = 200) -> list[dict]:
    with _conn() as c:
        return _epoch(c.execute("SELECT * FROM audit_log ORDER BY ts DESC LIMIT %s", (limit,)).fetchall())


def record_alert(server: str, kind: str, problem: str, message: str) -> None:
    try:
        with _conn() as c:
            c.execute("INSERT INTO alerts_log (server, kind, problem, message) VALUES (%s,%s,%s,%s)",
                      (server, kind, problem, message))
    except Exception:
        pass


# O registro mais recente de cada (servidor, problema) entre os levantados e
# resolvidos. Quando ele e um 'raised', o problema segue aberto.
_ULTIMO_REGISTRO = """SELECT DISTINCT ON (server, problem) id, ts, server, problem, kind, message
    FROM alerts_log WHERE kind IN ('raised', 'resolved')
    ORDER BY server, problem, ts DESC, id DESC"""


def open_alerts() -> dict[str, dict[str, str]]:
    """Problemas que o alerts_log da como abertos: {servidor: {chave: texto}}.

    E o estado que o scheduler guarda em memoria para notificar so nas
    transicoes. Sem rele-lo daqui, todo restart do servico (todo deploy) dava
    os problemas ainda abertos por novos - de novo no celular e de novo como
    'raised' na linha do tempo - e o que se resolvia com o RMon parado nunca
    ganhava o seu 'resolved'.
    """
    with _conn() as c:
        rows = c.execute(f"SELECT server, problem, message FROM ({_ULTIMO_REGISTRO}) u "
                         "WHERE kind = 'raised'").fetchall()
    abertos: dict[str, dict[str, str]] = {}
    for r in rows:
        abertos.setdefault(r["server"], {})[r["problem"]] = r["message"] or ""
    return abertos


def open_alerts_tempos() -> dict[str, dict[str, dict[str, float]]]:
    """Para cada problema aberto: desde quando (`desde`, o 'raised') e quando
    foi avisado pela ultima vez (`aviso`: o lembrete mais recente, ou o proprio
    'raised'). E o que faz o lembrete de critico sobreviver a um restart sem
    disparar de novo logo no primeiro ciclo."""
    with _conn() as c:
        rows = c.execute(
            f"""SELECT a.server, a.problem, extract(epoch FROM a.ts) AS desde,
                       extract(epoch FROM coalesce(
                         (SELECT max(r.ts) FROM alerts_log r
                           WHERE r.server = a.server AND r.problem = a.problem
                             AND r.kind = 'reminder' AND r.ts >= a.ts), a.ts)) AS aviso
                  FROM ({_ULTIMO_REGISTRO}) a WHERE a.kind = 'raised'""").fetchall()
    tempos: dict[str, dict[str, dict[str, float]]] = {}
    for r in rows:
        tempos.setdefault(r["server"], {})[r["problem"]] = {
            "desde": float(r["desde"]), "aviso": float(r["aviso"])}
    return tempos


def acoes_desde(server: str, problem: str, desde: float) -> list[float]:
    """Epoch de cada 'acao' registrada para este problema a partir de `desde`,
    da mais velha para a mais nova. E o que faz a partida automatica pos-boot
    contar as tentativas certo depois de um restart do RMon."""
    with _conn() as c:
        rows = c.execute("""SELECT extract(epoch FROM ts) AS ts FROM alerts_log
                             WHERE server = %s AND problem = %s AND kind = 'acao'
                               AND ts >= to_timestamp(%s) ORDER BY ts""",
                         (server, problem, float(desde))).fetchall()
    return [float(r["ts"]) for r in rows]


def recent_alerts(hours: int = 48, limit: int = 500, server: str | None = None) -> list[dict]:
    """Linha do tempo do que o RMon detectou: cada problema aberto e cada
    problema resolvido, com hora. E o registro que responde "isso ja aconteceu
    antes?" - a coleta so guarda o estado de agora."""
    sql = "SELECT * FROM alerts_log WHERE ts >= now() - make_interval(hours => %s)"
    params: list[Any] = [int(hours)]
    if server:
        sql += " AND server = %s"
        params.append(server)
    sql += " ORDER BY ts DESC LIMIT %s"
    params.append(int(limit))
    with _conn() as c:
        return _epoch(c.execute(sql, tuple(params)).fetchall())


# ---------- processos de job encerrados ----------
def record_job_kill(server: str, pid: int | None, origem: str, por: str | None, ok: bool,
                    dados: dict | None = None, ts: float | None = None) -> None:
    """Um encerramento de JobRunner: `origem` 'auto' (regra do RMon) ou 'manual'
    (botao, `por` = quem clicou). Nunca quebra o fluxo de quem encerrou."""
    dados = dict(dados or {})
    try:
        with _conn() as c:
            c.execute("""INSERT INTO job_kills (ts, server, pid, origem, por, ok, idjob, usuario, dados)
                         VALUES (coalesce(to_timestamp(%s), now()), %s, %s, %s, %s, %s, %s, %s, %s)""",
                      (ts, server, pid, origem, por, bool(ok), dados.get("idjob"),
                       dados.get("usuario"), Jsonb(dados)))
    except Exception:
        pass


def recent_job_kills(days: int = 30, limit: int = 100) -> list[dict]:
    with _conn() as c:
        rows = c.execute("""SELECT * FROM job_kills WHERE ts >= now() - make_interval(days => %s)
                             ORDER BY ts DESC LIMIT %s""", (int(days), int(limit))).fetchall()
    return _epoch(rows)


def job_kill_guardar(kill_id: int, extra: dict) -> None:
    """Junta ao `dados` o que foi lido depois (Elastic, coletas): le uma vez so."""
    try:
        with _conn() as c:
            c.execute("UPDATE job_kills SET dados = coalesce(dados, '{}'::jsonb) || %s WHERE id = %s",
                      (Jsonb(extra), int(kill_id)))
    except Exception:
        pass


def jobrunner_nas_coletas(server: str, pid: int, desde: float, ate: float) -> list[dict]:
    """O que as coletas gravaram de um JobRunner e do servidor entre dois instantes:
    [{t, mb (None se o PID nao estava entre os maiores), mem_pct, commit_pct}]."""
    with _conn() as c:
        rows = c.execute(
            """SELECT extract(epoch FROM ts) AS t, mem_pct, commit_pct,
                      (SELECT (p->>'private_mb')::int FROM jsonb_array_elements(
                               CASE WHEN jsonb_typeof(jobrunners->'top') = 'array'
                                    THEN jobrunners->'top' ELSE '[]'::jsonb END) p
                        WHERE p->>'pid' = %s LIMIT 1) AS mb
                 FROM checks WHERE server = %s AND reachable
                  AND ts BETWEEN to_timestamp(%s) AND to_timestamp(%s) ORDER BY ts""",
            (str(int(pid)), server, float(desde), float(ate))).fetchall()
    return [{"t": float(r["t"]), "mb": r["mb"], "mem_pct": r["mem_pct"], "commit_pct": r["commit_pct"]}
            for r in rows]


_KILL_AUTO_RE = re.compile(r"^(?P<server>\S+) PID (?P<pid>\d+) \((?P<quem>.*?); (?P<motivo>.*)\) -> "
                           r"(?P<ok>True|False): (?P<retorno>.*)$", re.S)
_KILL_MANUAL_RE = re.compile(r"^(?P<server>\S+) PID (?P<pid>\d+) \((?:(?P<gb>[\d.]+) GB, )?(?P<quem>.*?)\) -> "
                             r"(?P<ok>True|False): (?P<retorno>.*)$", re.S)
_QUEM_RE = re.compile(r"^job (?P<idjob>\d+) '(?P<nome>.*)' de (?P<usuario>\S+?)(?P<preso> preso)?$")
_RITMO_RE = re.compile(r"cresceu de (\d+) para (\d+) MB em (\d+) min \((\d+) MB/min")
_GB_RE = re.compile(r"^([\d.]+) GB de memória privada")
_LIBERADO_RE = re.compile(r"\((\d+) MB de memória privada liberados\)")


def kill_da_auditoria(acao: str, usuario: str | None, detalhe: str) -> dict | None:
    """Uma linha 'jobrunner_kill[_auto]' do audit_log como registro de job_kills.

    E como os encerramentos de antes da tabela existir (20/10 a 23/10) entram no
    historico. "o PID ... ja tinha terminado" nao foi encerramento: fica de fora.
    """
    auto = acao == "jobrunner_kill_auto"
    m = (_KILL_AUTO_RE if auto else _KILL_MANUAL_RE).match(detalhe or "")
    if not m:
        return None
    ok = m["ok"] == "True"
    retorno = m["retorno"].strip()
    if not ok and retorno.startswith("o PID"):
        return None
    dados: dict[str, Any] = {"retorno": retorno}
    q = _QUEM_RE.match(m["quem"].strip())
    if q:
        dados.update(idjob=int(q["idjob"]), nome=q["nome"], usuario=q["usuario"])
        if q["preso"]:
            dados["preso"] = True
    lib = _LIBERADO_RE.search(retorno)
    if lib:
        dados["liberado_mb"] = int(lib.group(1))
    if auto:
        motivo = m["motivo"].strip()
        dados["motivo"] = motivo
        r = _RITMO_RE.search(motivo)
        g = _GB_RE.match(motivo)
        if r:
            dados.update(regra="ritmo", antes_mb=int(r.group(1)), mb=int(r.group(2)),
                         minutos=int(r.group(3)), mb_min=int(r.group(4)))
        elif g:
            dados.update(regra="memoria", mb=round(float(g.group(1)) * 1024))
    else:
        dados["regra"] = "manual"
        if m["gb"]:
            dados["mb"] = round(float(m["gb"]) * 1024)
    if dados.get("mb") is None and dados.get("liberado_mb"):
        dados["mb"] = dados["liberado_mb"]
    return {"server": m["server"], "pid": int(m["pid"]), "origem": "auto" if auto else "manual",
            "por": "rmon" if auto else usuario, "ok": ok, "dados": dados}


def _carregar_job_kills_antigos() -> None:
    """Uma vez so: os encerramentos gravados so na auditoria viram registros.
    Falhar aqui nao pode impedir o RMon de subir: tenta de novo no proximo start."""
    try:
        _carregar_auditoria()
    except Exception:
        pass


def _carregar_auditoria() -> None:
    if get_config("job_kills_carga"):
        return
    with _conn() as c:
        rows = c.execute("""SELECT extract(epoch FROM ts) AS ts, username, action, detail FROM audit_log
                             WHERE action IN ('jobrunner_kill', 'jobrunner_kill_auto') ORDER BY ts""").fetchall()
        ja = c.execute("SELECT count(*) AS n FROM job_kills").fetchone()["n"]
    if not ja:
        for r in rows:
            k = kill_da_auditoria(r["action"], r["username"], r["detail"] or "")
            if k:
                record_job_kill(k["server"], k["pid"], k["origem"], k["por"], k["ok"], k["dados"],
                                ts=float(r["ts"]))
    set_config("job_kills_carga", 1)


def get_config(key: str, default: Any = None) -> Any:
    with _conn() as c:
        row = c.execute("SELECT value FROM app_config WHERE key=%s", (key,)).fetchone()
    return row["value"] if row else default


def set_config(key: str, value: Any) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO app_config (key, value, updated_at) VALUES (%s,%s,now())
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
            (key, Jsonb(value)),
        )


# ---------- inventario de software ----------
def packages_of(server: str) -> dict[str, dict]:
    """Estado atual do inventario de um servidor, indexado pela chave do pacote."""
    with _conn() as c:
        rows = c.execute("SELECT * FROM host_packages WHERE server=%s", (server,)).fetchall()
    return {r["pkg_key"]: r for r in rows}


def _as_date(value: Any):
    """'yyyy-mm-dd' -> date. Data invalida vira NULL em vez de quebrar a coleta."""
    import datetime
    if not value:
        return None
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def replace_packages(server: str, items: list[dict]) -> None:
    """Grava o inventario do servidor: insere/atualiza o que veio e apaga o
    que nao veio (desinstalado). `first_seen` da linha existente e preservado."""
    chaves = [i["pkg_key"] for i in items]
    with _conn() as c:
        with c.transaction():
            for i in items:
                c.execute(
                    """INSERT INTO host_packages
                         (server, pkg_key, name, version, publisher, install_date,
                          arch, source, detail, first_seen, last_seen)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())
                       ON CONFLICT (server, pkg_key) DO UPDATE SET
                         name=EXCLUDED.name, version=EXCLUDED.version,
                         publisher=EXCLUDED.publisher,
                         install_date=COALESCE(EXCLUDED.install_date, host_packages.install_date),
                         arch=EXCLUDED.arch, source=EXCLUDED.source,
                         detail=EXCLUDED.detail, last_seen=now()""",
                    (server, i["pkg_key"], i["name"], i.get("version"), i.get("publisher"),
                     _as_date(i.get("install_date")), i.get("arch"), i.get("source"),
                     i.get("detail")),
                )
            if chaves:
                c.execute("DELETE FROM host_packages WHERE server=%s AND pkg_key <> ALL(%s)",
                          (server, chaves))
            else:
                c.execute("DELETE FROM host_packages WHERE server=%s", (server,))


def insert_package_events(server: str, events: list[dict]) -> None:
    if not events:
        return
    with _conn() as c:
        with c.transaction():
            for e in events:
                c.execute(
                    """INSERT INTO package_events
                         (server, pkg_key, name, kind, old_version, new_version, source)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (server, e["pkg_key"], e["name"], e["kind"],
                     e.get("old_version"), e.get("new_version"), e.get("source")),
                )


def all_packages() -> list[dict]:
    """Inventario de todos os servidores (base da matriz de comparacao)."""
    with _conn() as c:
        return c.execute(
            "SELECT * FROM host_packages ORDER BY lower(name), server").fetchall()


def recent_package_events(limit: int = 300, server: str | None = None,
                          days: int = 90) -> list[dict]:
    sql = ["SELECT * FROM package_events WHERE ts > now() - (%s || ' days')::interval"]
    params: list[Any] = [str(int(days))]
    if server:
        sql.append("AND server=%s")
        params.append(server)
    sql.append("ORDER BY ts DESC LIMIT %s")
    params.append(int(limit))
    with _conn() as c:
        return _epoch(c.execute(" ".join(sql), params).fetchall())


def record_inventory_run(server: str, ok: bool, packages: int, error: str | None,
                         duration_ms: int, computer: str | None = None,
                         os_name: str | None = None) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO inventory_runs (server, ts, ok, packages, error, duration_ms, computer, os)
               VALUES (%s, now(), %s,%s,%s,%s,%s,%s)
               ON CONFLICT (server) DO UPDATE SET
                 ts=now(), ok=EXCLUDED.ok, packages=EXCLUDED.packages, error=EXCLUDED.error,
                 duration_ms=EXCLUDED.duration_ms,
                 computer=COALESCE(EXCLUDED.computer, inventory_runs.computer),
                 os=COALESCE(EXCLUDED.os, inventory_runs.os)""",
            (server, bool(ok), int(packages), error, int(duration_ms), computer, os_name),
        )


def inventory_runs() -> dict[str, dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM inventory_runs").fetchall()
    return {r["server"]: r for r in _epoch(rows)}


# ---------- catalogo de versoes disponiveis ----------
def replace_repo_catalog(entradas: list[dict]) -> None:
    """Reescreve as entradas vindas do repositorio de pacotes.

    Sao um espelho da pasta: arquivo apagado la some daqui. O cadastro manual
    (origin='manual') nao e tocado.
    """
    with _conn() as c:
        with c.transaction():
            c.execute("DELETE FROM package_catalog WHERE origin='repo'")
            for e in entradas:
                c.execute(
                    """INSERT INTO package_catalog
                         (origin, produto, version, pkg_key, arquivo, pasta, tamanho)
                       VALUES ('repo',%s,%s,%s,%s,%s,%s)""",
                    (e["produto"], e["version"], e.get("pkg_key"), e.get("arquivo"),
                     e.get("pasta"), e.get("tamanho")),
                )


def list_catalog() -> list[dict]:
    with _conn() as c:
        return _epoch(c.execute(
            "SELECT * FROM package_catalog ORDER BY origin, lower(produto), version"
        ).fetchall())


def insert_manual_catalog(produto: str, version: str, pkg_key: str | None,
                          url: str | None, nota: str | None) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO package_catalog (origin, produto, version, pkg_key, url, nota)
               VALUES ('manual',%s,%s,%s,%s,%s)""",
            (produto, version, pkg_key or None, url or None, nota or None),
        )


def delete_catalog(entry_id: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM package_catalog WHERE id=%s AND origin='manual'", (entry_id,))


def _as_ts(value: Any):
    """'yyyy-mm-dd HH:MM:SS' -> datetime. Valor invalido vira NULL."""
    import datetime
    if not value:
        return None
    if isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.datetime.fromisoformat(str(value)[:19])
    except ValueError:
        return None


def set_inventory_upgrade(server: str, quando: Any) -> None:
    """Data da ultima atualizacao aplicada pelo RM.Atualizador naquele host."""
    with _conn() as c:
        c.execute("UPDATE inventory_runs SET last_upgrade=%s WHERE server=%s",
                  (_as_ts(quando), server))


# ---------- fila de tarefas de instalacao ----------
def create_task(server: str, produto: str | None, version: str | None,
                arquivo: str | None, pkg_key: str | None, action: str, mode: str,
                created_by: str) -> int:
    with _conn() as c:
        row = c.execute(
            """INSERT INTO install_tasks
                 (server, produto, version, arquivo, pkg_key, action, mode, created_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (server, produto, version, arquivo, pkg_key, action, mode, created_by),
        ).fetchone()
    return int(row["id"])


def next_pending_task() -> dict | None:
    """Proxima tarefa da fila, pulando hosts que ja tem tarefa rodando.

    `FOR UPDATE SKIP LOCKED` mantem a fila correta mesmo se um dia houver mais
    de um worker; a marcacao para 'running' vai na mesma transacao.
    """
    with _conn() as c:
        with c.transaction():
            row = c.execute(
                """SELECT * FROM install_tasks t
                    WHERE t.status='pending'
                      AND NOT EXISTS (SELECT 1 FROM install_tasks r
                                       WHERE r.status='running' AND r.server=t.server)
                    ORDER BY t.id LIMIT 1 FOR UPDATE SKIP LOCKED"""
            ).fetchone()
            if not row:
                return None
            c.execute("UPDATE install_tasks SET status='running', started_at=now() WHERE id=%s",
                      (row["id"],))
    return row


def finish_task(task_id: int, status: str, *, checks: Any = None, comando: str | None = None,
                exit_code: int | None = None, output: str | None = None,
                error: str | None = None, broker: Any = None) -> None:
    with _conn() as c:
        c.execute(
            """UPDATE install_tasks
                  SET status=%s, finished_at=now(), checks=%s, comando=%s,
                      exit_code=%s, output=%s, error=%s, broker=%s
                WHERE id=%s""",
            (status, Jsonb(checks) if checks is not None else None, comando,
             exit_code, output, error, Jsonb(broker) if broker is not None else None,
             task_id),
        )


def cancel_task(task_id: int) -> bool:
    """So cancela o que ainda nao comecou."""
    with _conn() as c:
        cur = c.execute(
            "UPDATE install_tasks SET status='canceled', finished_at=now() "
            "WHERE id=%s AND status='pending'", (task_id,))
        return cur.rowcount > 0


def list_tasks(limit: int = 100) -> list[dict]:
    with _conn() as c:
        return _epoch(c.execute(
            "SELECT * FROM install_tasks ORDER BY id DESC LIMIT %s", (limit,)).fetchall())


def get_task(task_id: int) -> dict | None:
    with _conn() as c:
        return c.execute("SELECT * FROM install_tasks WHERE id=%s", (task_id,)).fetchone()


def reset_running_tasks() -> int:
    """Tarefa que ficou 'running' num processo que morreu nao volta a rodar.

    Sem isto, um restart no meio de uma instalacao deixaria a tarefa presa para
    sempre - e, pior, poderia executa-la de novo sem ninguem pedir.
    """
    with _conn() as c:
        cur = c.execute(
            "UPDATE install_tasks SET status='failed', finished_at=now(), "
            "error='o RMon foi reiniciado enquanto esta tarefa rodava' "
            "WHERE status='running'")
        return cur.rowcount
