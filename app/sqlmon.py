"""SQL Server dos bancos do RM: o que so da para ver de dentro do SQL.

O WinRM ja mostra se o servico esta de pe, o disco e a memoria do Windows. O que
explica "o RM esta lento" fica dentro do SQL: quem esta bloqueando quem, a
consulta que nao termina, a espera que dominou o ultimo minuto, o disco lento
para um banco, o log que nao esvazia, o backup que nao rodou. Em 10/12/2026 o
Bruno incluiu os bancos do SGE (.60) e do RH (.7) no RMon por causa disso.

Acesso: login SQL `rm_readonly` com VIEW SERVER STATE e leitura no msdb
(deploy/sql/permissoes-monitoramento.sql). So leitura: nada aqui escreve, encerra
sessao ou muda configuracao.

Divisao:
* `ler(conn)`: as consultas, cruas, uma conexao por ciclo;
* `montar(...)`: funcao pura - deltas desde a coleta anterior (esperas, deadlocks,
  latencia de E/S sao contadores cumulativos), sequencias de coletas para os
  alertas que precisam se confirmar, marcacao dos backups;
* `problemas(bloco, th)`: funcao pura do bloco gravado, para painel, mural e
  alerta chegarem ao mesmo veredito;
* `coletar(server, th)`: orquestra e nunca levanta excecao.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

log = logging.getLogger("rmon.sqlmon")

COMANDO_MAX = 300
# Backup e job do Agent mudam devagar: relidos a cada tanto, repetidos no meio.
PESADO_S = 600
# Latencia so conta com leituras suficientes no intervalo: 2 leituras lentas
# num banco parado nao dizem nada sobre o disco.
LAT_MIN_LEITURAS = 20
TOP = 10

# Ultimo bloco de cada servidor, com os contadores cumulativos (`_cum`), que nao
# vao para o banco. Perdido no reinicio do RMon: a 1a coleta fica sem delta.
_ultimo: dict[str, dict] = {}

# Esperas que so dizem que o SQL estava ocioso (fila vazia, timers internos).
_ESPERAS_OCIOSAS = (
    "BROKER_EVENTHANDLER", "BROKER_RECEIVE_WAITFOR", "BROKER_TASK_STOP", "BROKER_TO_FLUSH",
    "BROKER_TRANSMITTER", "CHECKPOINT_QUEUE", "CHKPT", "CLR_AUTO_EVENT", "CLR_MANUAL_EVENT",
    "CLR_SEMAPHORE", "CXCONSUMER", "DBMIRROR_DBM_EVENT", "DBMIRROR_EVENTS_QUEUE",
    "DBMIRROR_WORKER_QUEUE", "DBMIRRORING_CMD", "DIRTY_PAGE_POLL", "DISPATCHER_QUEUE_SEMAPHORE",
    "EXECSYNC", "FSAGENT", "FT_IFTS_SCHEDULER_IDLE_WAIT", "FT_IFTSHC_MUTEX", "KSOURCE_WAKEUP",
    "LAZYWRITER_SLEEP", "LOGMGR_QUEUE", "MEMORY_ALLOCATION_EXT", "ONDEMAND_TASK_QUEUE",
    "PARALLEL_REDO_DRAIN_WORKER", "PARALLEL_REDO_LOG_CACHE", "PARALLEL_REDO_TRAN_LIST",
    "PARALLEL_REDO_WORKER_SYNC", "PARALLEL_REDO_WORKER_WAIT_WORK", "PREEMPTIVE_XE_GETTARGETSTATE",
    "PWAIT_ALL_COMPONENTS_INITIALIZED", "PWAIT_DIRECTLOGCONSUMER_GETNEXT",
    "PWAIT_EXTENSIBILITY_CLEANUP_TASK", "QDS_ASYNC_QUEUE", "QDS_CLEANUP_STALE_QUERIES_TASK_MAIN_LOOP_SLEEP",
    "QDS_PERSIST_TASK_MAIN_LOOP_SLEEP", "QDS_SHUTDOWN_QUEUE", "REDO_THREAD_PENDING_WORK",
    "REQUEST_FOR_DEADLOCK_SEARCH", "RESOURCE_QUEUE", "SERVER_IDLE_CHECK", "SLEEP_BPOOL_FLUSH",
    "SLEEP_DBSTARTUP", "SLEEP_DCOMSTARTUP", "SLEEP_MASTERDBREADY", "SLEEP_MASTERMDREADY",
    "SLEEP_MASTERUPGRADED", "SLEEP_MSDBSTARTUP", "SLEEP_SYSTEMTASK", "SLEEP_TASK",
    "SLEEP_TEMPDBSTARTUP", "SNI_HTTP_ACCEPT", "SOS_WORK_DISPATCHER", "SP_SERVER_DIAGNOSTICS_SLEEP",
    "SQLTRACE_BUFFER_FLUSH", "SQLTRACE_INCREMENTAL_FLUSH_SLEEP", "SQLTRACE_WAIT_ENTRIES",
    "UCS_SESSION_REGISTRATION", "VDI_CLIENT_OTHER", "WAIT_FOR_RESULTS", "WAITFOR",
    "WAITFOR_TASKSHUTDOWN", "WAIT_XTP_RECOVERY", "WAIT_XTP_HOST_WAIT", "WAIT_XTP_OFFLINE_CKPT_NEW_LOG",
    "WAIT_XTP_CKPT_CLOSE", "XE_DISPATCHER_JOIN", "XE_DISPATCHER_WAIT", "XE_LIVE_TARGET_TVF",
    "XE_TIMER_EVENT", "HADR_FILESTREAM_IOMGR_IOCOMPLETION", "HADR_WORK_QUEUE",
    "HADR_CLUSAPI_CALL", "HADR_LOGCAPTURE_WAIT", "HADR_NOTIFICATION_DEQUEUE",
    "HADR_TIMER_TASK", "SOS_SCHEDULER_YIELD_IDLE",
)

# Motivo de o log nao esvaziar, em portugues (sys.databases.log_reuse_wait_desc)
MOTIVO_LOG = {
    "LOG_BACKUP": "aguardando backup do log",
    "ACTIVE_TRANSACTION": "transação aberta segurando o log",
    "REPLICATION": "replicação atrasada",
    "ACTIVE_BACKUP_OR_RESTORE": "backup ou restauração em andamento",
    "CHECKPOINT": "aguardando checkpoint",
    "DATABASE_MIRRORING": "espelhamento atrasado",
    "AVAILABILITY_REPLICA": "réplica atrasada",
    "OLDEST_PAGE": "aguardando checkpoint",
    "XTP_CHECKPOINT": "aguardando checkpoint",
}


# O que cada espera quer dizer, para a tela (o codigo vai junto, menor).
_ESPERA_PREFIXO = (
    ("LCK_M_", "esperando outra sessão liberar um bloqueio"),
    ("PAGEIOLATCH_", "lendo do disco"),
    ("PAGELATCH_", "disputa por página em memória (muito comum no tempdb)"),
    ("WRITELOG", "gravando o arquivo de log"),
    ("CXPACKET", "consulta em paralelo esperando as partes"),
    ("CXSYNC", "consulta em paralelo esperando as partes"),
    ("ASYNC_NETWORK_IO", "aplicação demorando a ler o resultado"),
    ("SOS_SCHEDULER_YIELD", "disputa por processador"),
    ("RESOURCE_SEMAPHORE", "consulta esperando memória para rodar"),
    ("THREADPOOL", "sem threads livres no SQL"),
    ("IO_COMPLETION", "operação de disco"),
    ("BACKUP", "backup"),
    ("PREEMPTIVE_", "chamada ao Windows"),
    ("LATCH_", "disputa interna do SQL"),
)


def espera_texto(tipo: str) -> str:
    for prefixo, texto in _ESPERA_PREFIXO:
        if str(tipo or "").startswith(prefixo):
            return texto
    return "outra espera"


def data_curta(v) -> str:
    """'2026-12-10 01:34' -> '10/12 01:34' (o que o SQL devolve, sem fuso a converter)."""
    s = str(v or "")
    return f"{s[8:10]}/{s[5:7]} {s[11:16]}" if len(s) >= 16 else (s or "—")


def motivo_log(reuso: str | None) -> str:
    r = reuso or "NOTHING"
    return "pode esvaziar" if r == "NOTHING" else MOTIVO_LOG.get(r, r.lower())


# --------------------------------------------------------------------------
# Consultas (so leitura)
# --------------------------------------------------------------------------

def _lista_sql(nomes) -> str:
    return ",".join("'" + n.replace("'", "''") + "'" for n in nomes)


SQL_INICIO = ("SELECT CONVERT(varchar(19), sqlserver_start_time, 120), "
              "DATEDIFF(second, sqlserver_start_time, GETDATE()) FROM sys.dm_os_sys_info")

SQL_SESSOES = """
SELECT (SELECT COUNT(*) FROM sys.dm_exec_sessions WHERE is_user_process = 1),
       COUNT(r.session_id),
       SUM(CASE WHEN r.wait_type IS NOT NULL THEN 1 ELSE 0 END)
FROM sys.dm_exec_requests r
JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
WHERE s.is_user_process = 1 AND r.session_id <> @@SPID
"""

# Cabecas de cadeia: quem bloqueia e nao esta bloqueado. Conta todos os que
# esperam por ela, direta ou indiretamente; o comando e o da cabeca (em curso,
# senao o ultimo que ela mandou - a transacao aberta e esquecida e o caso classico).
SQL_BLOQUEIOS = f"""
WITH b AS (
    SELECT session_id, blocking_session_id, wait_time
    FROM sys.dm_exec_requests
    WHERE blocking_session_id <> 0 AND blocking_session_id <> session_id
), cad AS (
    SELECT b.session_id, b.blocking_session_id AS cabeca, b.wait_time, 0 AS n
    FROM b WHERE b.blocking_session_id NOT IN (SELECT session_id FROM b)
    UNION ALL
    SELECT b.session_id, cad.cabeca, b.wait_time, cad.n + 1
    FROM b JOIN cad ON b.blocking_session_id = cad.session_id WHERE cad.n < 50
)
SELECT TOP {TOP} c.cabeca, COUNT(*), MAX(c.wait_time) / 1000,
       s.login_name, s.host_name, s.program_name,
       DB_NAME(COALESCE(hr.database_id, s.database_id)), s.status,
       LEFT(COALESCE(t.text, ''), {COMANDO_MAX})
FROM cad c
JOIN sys.dm_exec_sessions s ON s.session_id = c.cabeca
LEFT JOIN sys.dm_exec_requests hr ON hr.session_id = c.cabeca
LEFT JOIN sys.dm_exec_connections ec ON ec.session_id = c.cabeca
OUTER APPLY sys.dm_exec_sql_text(COALESCE(hr.sql_handle, ec.most_recent_sql_handle)) t
GROUP BY c.cabeca, s.login_name, s.host_name, s.program_name,
         COALESCE(hr.database_id, s.database_id), s.status, LEFT(COALESCE(t.text, ''), {COMANDO_MAX})
ORDER BY MAX(c.wait_time) DESC
OPTION (MAXRECURSION 60)
"""

# Consultas em curso ha mais de 1 min (o limiar do alerta filtra depois). Fora
# backup, DBCC, WAITFOR, SQL Agent e os agentes de replicacao, que vivem rodando.
SQL_LONGAS = f"""
SELECT TOP {TOP} r.session_id, s.login_name, s.host_name, s.program_name, DB_NAME(r.database_id),
       LEFT(COALESCE(t.text, ''), {COMANDO_MAX}), DATEDIFF(second, r.start_time, GETDATE()), r.wait_type
FROM sys.dm_exec_requests r
JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t
WHERE s.is_user_process = 1 AND r.session_id <> @@SPID
  AND DATEDIFF(second, r.start_time, GETDATE()) >= 60
  AND r.command NOT LIKE 'BACKUP%' AND r.command NOT LIKE 'RESTORE%' AND r.command NOT LIKE 'DBCC%'
  AND COALESCE(r.wait_type, '') NOT IN ('WAITFOR', 'BROKER_RECEIVE_WAITFOR', 'TRACEWRITE')
  AND COALESCE(s.program_name, '') NOT LIKE 'SQLAgent%'
  AND COALESCE(s.program_name, '') NOT LIKE '%Replica%'
  AND COALESCE(s.program_name, '') NOT LIKE 'Repl-%'
ORDER BY r.start_time
"""

SQL_ESPERAS = f"""
SELECT wait_type, wait_time_ms FROM sys.dm_os_wait_stats
WHERE wait_time_ms > 0 AND wait_type NOT IN ({_lista_sql(_ESPERAS_OCIOSAS)})
  AND wait_type NOT LIKE 'SLEEP[_]%' AND wait_type NOT LIKE '%[_]SLEEP'
"""

SQL_DEADLOCKS = ("SELECT cntr_value FROM sys.dm_os_performance_counters "
                 "WHERE counter_name LIKE 'Number of Deadlocks/sec%' AND instance_name = '_Total'")

SQL_IO = ("SELECT DB_NAME(database_id), file_id, num_of_reads, io_stall_read_ms, "
          "num_of_writes, io_stall_write_ms FROM sys.dm_io_virtual_file_stats(NULL, NULL)")

SQL_VOLUMES = """
SELECT DISTINCT vs.volume_mount_point, CAST(vs.total_bytes / 1073741824.0 AS decimal(12,1)),
       CAST(vs.available_bytes / 1073741824.0 AS decimal(12,1))
FROM sys.dm_io_virtual_file_stats(NULL, NULL) f
CROSS APPLY sys.dm_os_volume_stats(f.database_id, f.file_id) vs
"""

SQL_LOG = """
SELECT d.name, u.cntr_value, s.cntr_value / 1024, d.log_reuse_wait_desc
FROM sys.databases d
JOIN sys.dm_os_performance_counters u
  ON RTRIM(u.instance_name) = d.name AND u.counter_name LIKE 'Percent Log Used%'
JOIN sys.dm_os_performance_counters s
  ON RTRIM(s.instance_name) = d.name AND s.counter_name LIKE 'Log File(s) Size (KB)%'
  AND s.object_name = u.object_name
ORDER BY u.cntr_value DESC
"""

# Historico de 90 dias: o backupset do msdb guarda anos de backup de log e a
# varredura inteira a cada leitura nao se paga.
SQL_BACKUPS = """
SELECT d.name, d.state_desc, d.recovery_model_desc,
       CONVERT(varchar(16), MAX(CASE WHEN b.type = 'D' THEN b.backup_finish_date END), 120),
       CONVERT(varchar(16), MAX(CASE WHEN b.type = 'I' THEN b.backup_finish_date END), 120),
       CONVERT(varchar(16), MAX(CASE WHEN b.type = 'L' THEN b.backup_finish_date END), 120),
       DATEDIFF(hour, MAX(CASE WHEN b.type IN ('D', 'I') THEN b.backup_finish_date END), GETDATE())
FROM sys.databases d
LEFT JOIN msdb.dbo.backupset b
  ON b.database_name = d.name AND b.backup_finish_date > DATEADD(day, -90, GETDATE())
WHERE d.database_id <> 2 AND d.source_database_id IS NULL
GROUP BY d.name, d.state_desc, d.recovery_model_desc
"""

# Jobs do Agent que falharam nas ultimas 24 h E cuja ultima execucao foi falha:
# o que ja voltou a rodar bem sai da lista. run_date/run_time sao inteiros
# (msdb.dbo.agent_datetime pede EXECUTE, que o login nao tem).
SQL_AGENT = """
WITH h AS (
    SELECT job_id, run_status,
           DATEADD(second, (run_time / 10000) * 3600 + (run_time / 100 % 100) * 60 + run_time % 100,
                   CONVERT(datetime, CONVERT(char(8), run_date))) AS quando
    FROM msdb.dbo.sysjobhistory
    WHERE step_id = 0 AND run_date >= CONVERT(int, CONVERT(char(8), DATEADD(day, -2, GETDATE()), 112))
)
SELECT j.name, SUM(CASE WHEN h.run_status = 0 THEN 1 ELSE 0 END),
       CONVERT(varchar(16), MAX(CASE WHEN h.run_status = 0 THEN h.quando END), 120)
FROM h JOIN msdb.dbo.sysjobs j ON j.job_id = h.job_id
WHERE h.quando > DATEADD(hour, -24, GETDATE())
GROUP BY j.job_id, j.name
HAVING SUM(CASE WHEN h.run_status = 0 THEN 1 ELSE 0 END) > 0
   AND (SELECT TOP 1 h2.run_status FROM h h2 WHERE h2.job_id = j.job_id ORDER BY h2.quando DESC) = 0
"""

SQL_MEMORIA = """
SELECT CAST(m.physical_memory_in_use_kb / 1048576.0 AS decimal(8,1)),
       (SELECT TOP 1 cntr_value FROM sys.dm_os_performance_counters
        WHERE counter_name LIKE 'Page life expectancy%' AND object_name LIKE '%Buffer Manager%')
FROM sys.dm_os_process_memory m
"""


def _txt(v) -> str:
    return "" if v is None else str(v).strip()


def _int(v) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def _num(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def ler(conn, pesado: bool = True) -> dict[str, Any]:
    """As consultas cruas. Uma consulta que falha (permissao, timeout) nao leva
    as outras junto: vai para `avisos` e o bloco dela fica vazio."""
    cur = conn.cursor()
    avisos: list[str] = []

    def q(nome: str, sql: str) -> list[tuple]:
        try:
            cur.execute(sql)
            return cur.fetchall()
        except Exception as exc:  # noqa: BLE001
            avisos.append(f"{nome}: {mensagem(exc)}")
            return []

    b: dict[str, Any] = {}
    r = q("inicio", SQL_INICIO)
    b["inicio"], b["ligado_s"] = (_txt(r[0][0]), _int(r[0][1])) if r else (None, None)
    r = q("sessoes", SQL_SESSOES)
    b["sessoes"] = ({"usuario": _int(r[0][0]) or 0, "ativas": _int(r[0][1]) or 0,
                     "esperando": _int(r[0][2]) or 0} if r else None)
    b["bloqueios"] = [{"sessao": _int(x[0]), "bloqueados": _int(x[1]) or 0, "espera_max_s": _int(x[2]) or 0,
                       "login": x[3], "maquina": x[4], "programa": x[5], "banco": x[6], "status": x[7],
                       "comando": x[8]} for x in q("bloqueios", SQL_BLOQUEIOS)]
    b["longas"] = [{"sessao": _int(x[0]), "login": x[1], "maquina": x[2], "programa": x[3], "banco": x[4],
                    "comando": x[5], "duracao_s": _int(x[6]) or 0, "espera": x[7]}
                   for x in q("longas", SQL_LONGAS)]
    b["esperas_cum"] = {_txt(x[0]): _int(x[1]) or 0 for x in q("esperas", SQL_ESPERAS)}
    r = q("deadlocks", SQL_DEADLOCKS)
    b["deadlocks_cum"] = _int(r[0][0]) if r else None
    b["io_cum"] = [{"banco": _txt(x[0]), "arquivo": _int(x[1]), "leituras": _int(x[2]) or 0,
                    "ms_leitura": _int(x[3]) or 0, "escritas": _int(x[4]) or 0, "ms_escrita": _int(x[5]) or 0}
                   for x in q("io", SQL_IO)]
    b["volumes"] = [{"volume": _txt(x[0]), "total_gb": _num(x[1]), "livre_gb": _num(x[2])}
                    for x in q("volumes", SQL_VOLUMES)]
    b["log"] = [{"banco": _txt(x[0]), "usado_pct": _int(x[1]), "tamanho_mb": _int(x[2]), "reuso": _txt(x[3])}
                for x in q("log", SQL_LOG)]
    r = q("memoria", SQL_MEMORIA)
    b["memoria"] = {"em_uso_gb": _num(r[0][0]), "ple": _int(r[0][1])} if r else None
    if pesado:
        b["backups"] = [{"banco": _txt(x[0]), "estado": _txt(x[1]), "modelo": _txt(x[2]), "full": x[3],
                         "diff": x[4], "log": x[5], "idade_h": _int(x[6])} for x in q("backups", SQL_BACKUPS)]
        b["agent"] = [{"job": _txt(x[0]), "falhas": _int(x[1]) or 0, "ultima": x[2]}
                      for x in q("agent", SQL_AGENT)]
    b["avisos"] = avisos
    return b


# --------------------------------------------------------------------------
# Montagem (pura)
# --------------------------------------------------------------------------

def _pessoa(d: dict) -> dict:
    """Normaliza uma linha de sessao: texto vazio no lugar de None, comando cortado."""
    out = dict(d)
    for k in ("login", "maquina", "programa", "banco", "status", "espera"):
        if k in out:
            out[k] = _txt(out.get(k))
    out["comando"] = " ".join(_txt(out.get("comando")).split())[:COMANDO_MAX]
    return out


def _io_mapa(io: list[dict] | None) -> dict[str, list[int]]:
    return {f"{x.get('banco')}|{x.get('arquivo')}": [int(x.get("leituras") or 0), int(x.get("ms_leitura") or 0),
                                                     int(x.get("escritas") or 0), int(x.get("ms_escrita") or 0)]
            for x in io or []}


def _io_delta(atual: dict[str, list[int]], antes: dict[str, list[int]]) -> list[dict]:
    por_banco: dict[str, list[int]] = {}
    for chave, v in atual.items():
        a = antes.get(chave)
        if a is None:
            continue
        d = [v[i] - a[i] for i in range(4)]
        if any(x < 0 for x in d):
            continue
        acc = por_banco.setdefault(chave.split("|", 1)[0], [0, 0, 0, 0])
        for i in range(4):
            acc[i] += d[i]
    saida = []
    for banco, (lei, ms_l, esc, ms_e) in por_banco.items():
        saida.append({"banco": banco, "leituras": lei, "escritas": esc,
                      "leitura_ms": round(ms_l / lei) if lei else None,
                      "escrita_ms": round(ms_e / esc) if esc else None})
    saida.sort(key=lambda x: (x["leitura_ms"] is None, -(x["leitura_ms"] or 0)))
    return saida


def montar(bruto: dict, anterior: dict | None, cfg: dict, th: dict, agora: float) -> dict:
    """Bloco final de uma coleta: deltas, sequencias e marcacoes. Nao altera a entrada."""
    cfg = cfg or {}
    ant = anterior or {}
    cum_ant = ant.get("_cum") or {}
    inicio = bruto.get("inicio")
    mesmo_sql = bool(cum_ant) and inicio is not None and cum_ant.get("inicio") == inicio

    esperas = deadlocks = io = None
    if mesmo_sql:
        antes = cum_ant.get("esperas") or {}
        deltas = [(t, v - antes.get(t, 0)) for t, v in (bruto.get("esperas_cum") or {}).items()]
        esperas = [{"tipo": t, "ms": d} for t, d in sorted(deltas, key=lambda x: -x[1]) if d > 0][:5]
        dl, dl_ant = bruto.get("deadlocks_cum"), cum_ant.get("deadlocks")
        if dl is not None and dl_ant is not None and dl >= dl_ant:
            deadlocks = dl - dl_ant
        io = _io_delta(_io_mapa(bruto.get("io_cum")), cum_ant.get("io") or {})[:TOP]

    bloqueios = [_pessoa(x) for x in bruto.get("bloqueios") or []]
    lim_bloq = float(th.get("sql_bloqueio_s", 60) or 60)
    bloq_seq = (int(ant.get("bloq_seq") or 0) + 1) if any(
        (x.get("espera_max_s") or 0) >= lim_bloq for x in bloqueios) else 0

    lat_seq: dict[str, int] = {}
    if io:
        lim_lat = float(th.get("sql_lat_ms", 100) or 100)
        seq_ant = ant.get("lat_seq") or {}
        for x in io:
            if (x["leituras"] or 0) >= LAT_MIN_LEITURAS and (x["leitura_ms"] or 0) >= lim_lat:
                lat_seq[x["banco"]] = int(seq_ant.get(x["banco"]) or 0) + 1

    rm = set(cfg.get("bancos_rm") or [])
    ignorar = set(cfg.get("ignorar_backup") or [])
    backups = [dict(x, rm=x.get("banco") in rm, ignorar=x.get("banco") in ignorar)
               for x in bruto.get("backups") or []]
    logs = sorted((dict(x) for x in bruto.get("log") or []), key=lambda x: -(x.get("usado_pct") or 0))[:15]

    return {
        "ts": agora, "erro": None, "falhas_seq": 0, "avisos": list(bruto.get("avisos") or []),
        "inicio": inicio, "ligado_s": bruto.get("ligado_s"),
        "sessoes": bruto.get("sessoes"), "memoria": bruto.get("memoria"),
        "bloqueios": bloqueios, "bloq_seq": bloq_seq,
        "longas": [_pessoa(x) for x in bruto.get("longas") or []],
        "esperas": esperas, "deadlocks": deadlocks, "io": io, "lat_seq": lat_seq,
        "volumes": list(bruto.get("volumes") or []), "log": logs,
        "backups": backups, "agent": list(bruto.get("agent") or []),
        "pesado_ts": bruto.get("pesado_ts"),
        "_cum": {"inicio": inicio, "esperas": dict(bruto.get("esperas_cum") or {}),
                 "deadlocks": bruto.get("deadlocks_cum"), "io": _io_mapa(bruto.get("io_cum"))},
    }


def falha(anterior: dict | None, erro: str) -> dict:
    """Bloco de uma coleta sem SQL. Guarda os contadores da ultima boa: quando o
    SQL voltar (sem reiniciar), o delta cobre o intervalo inteiro."""
    ant = anterior or {}
    return {"ts": time.time(), "erro": erro, "falhas_seq": int(ant.get("falhas_seq") or 0) + 1,
            "_cum": ant.get("_cum")}


# --------------------------------------------------------------------------
# Alertas (puros)
# --------------------------------------------------------------------------

def duracao(seg) -> str:
    s = int(seg or 0)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def critico(chave: str) -> bool:
    return chave in ("SQL", "SQLBLOQ") or chave.startswith("SQLBKPRM:")


def aviso(chave: str) -> bool:
    """Problema do SQL que fica na tela e no resumo, sem ir para o canal."""
    return chave.startswith("SQL") and not critico(chave)


def _quem(x: dict) -> str:
    partes = [p for p in (x.get("login"), ("em " + x["maquina"]) if x.get("maquina") else "") if p]
    txt = " ".join(partes)
    if x.get("programa"):
        txt = f"{txt}, {x['programa']}" if txt else x["programa"]
    return txt or "origem desconhecida"


def respondeu(sql: dict | None, agora: float, janela_s: float = 180) -> bool:
    """O SQL Server respondeu ao RMon agora ha pouco? Prova de que o Windows do
    banco esta de pe mesmo com o WinRM mudo (.60 em 12-14/12/2026: o WinRM
    engasgou 12 vezes e o SQL respondeu em todas)."""
    if not isinstance(sql, dict) or sql.get("erro") or not sql.get("ts"):
        return False
    try:
        return agora - float(sql["ts"]) < janela_s
    except (TypeError, ValueError):
        return False


def problemas(sql: dict | None, th: dict) -> dict[str, str]:
    if not sql:
        return {}
    p: dict[str, str] = {}
    if sql.get("erro"):
        n = int(sql.get("falhas_seq") or 0)
        if n >= max(1, int(th.get("down_after", 3) or 1)):
            p["SQL"] = f"SQL Server não respondeu à consulta do RMon em {n} coletas seguidas: {str(sql['erro'])[:120]}"
        return p

    if int(sql.get("bloq_seq") or 0) >= 2 and sql.get("bloqueios"):
        x = max(sql["bloqueios"], key=lambda b: b.get("espera_max_s") or 0)
        n = int(x.get("bloqueados") or 0)
        p["SQLBLOQ"] = (f"{n} {'sessão esperando' if n == 1 else 'sessões esperando'} há "
                        f"{duracao(x.get('espera_max_s'))} por um bloqueio: quem segura é a sessão "
                        f"{x.get('sessao')} ({_quem(x)}) no banco {x.get('banco') or '?'}")

    lim_longa = float(th.get("sql_longa_min", 15) or 15) * 60
    longas = [x for x in sql.get("longas") or [] if (x.get("duracao_s") or 0) >= lim_longa]
    if longas:
        x = max(longas, key=lambda c: c.get("duracao_s") or 0)
        mais = f" e mais {len(longas) - 1}" if len(longas) > 1 else ""
        p["SQLLONGA"] = (f"consulta rodando há {duracao(x.get('duracao_s'))} no banco {x.get('banco') or '?'} "
                         f"(sessão {x.get('sessao')}, {_quem(x)}){mais}")

    lim_log = float(th.get("sql_log_pct", 90) or 90)
    for x in sql.get("log") or []:
        reuso = x.get("reuso") or "NOTHING"
        if (x.get("usado_pct") or 0) >= lim_log and reuso != "NOTHING":
            p[f"SQLLOG:{x['banco']}"] = (f"arquivo de log do banco {x['banco']} {x.get('usado_pct')}% usado e "
                                         f"sem poder esvaziar ({MOTIVO_LOG.get(reuso, reuso.lower())})")

    lim_bkp = float(th.get("sql_backup_h", 30) or 30)
    for x in sql.get("backups") or []:
        banco = x.get("banco")
        if x.get("ignorar") or banco == "tempdb" or (x.get("estado") or "ONLINE") != "ONLINE":
            continue
        idade = x.get("idade_h")
        if idade is not None and idade <= lim_bkp:
            continue
        chave = ("SQLBKPRM:" if x.get("rm") else "SQLBKP:") + str(banco)
        p[chave] = (f"banco {banco} nunca teve backup completo registrado (últimos 90 dias)" if idade is None
                    else f"último backup do banco {banco} há {idade} h")

    ligado = sql.get("ligado_s")
    if ligado is not None and ligado < 1800:
        p["SQLREINICIO"] = f"SQL Server reiniciou há {duracao(ligado)}"

    lim_seq = max(1, int(th.get("sql_lat_coletas", 5) or 5))
    io = {x["banco"]: x for x in sql.get("io") or []}
    for banco, n in (sql.get("lat_seq") or {}).items():
        if n >= lim_seq:
            ms = (io.get(banco) or {}).get("leitura_ms")
            p[f"SQLLAT:{banco}"] = (f"disco lento para o banco {banco}: leitura média de {ms} ms "
                                    f"em {n} coletas seguidas")

    dl = sql.get("deadlocks")
    if dl:
        p["SQLDEAD"] = f"{dl} {'deadlock' if dl == 1 else 'deadlocks'} no último intervalo (uma das sessões foi derrubada com erro)"

    for x in sql.get("agent") or []:
        p[f"SQLAGENT:{x['job']}"] = f"job do SQL Agent \"{x['job']}\" falhou {x.get('falhas')}x nas últimas 24 h"
    return p


# --------------------------------------------------------------------------
# Coleta
# --------------------------------------------------------------------------

def credencial(perfil: str | None) -> tuple[str, str]:
    """RMON_SQL_<PERFIL>_USER/_PASSWORD, senao o par global RMON_SQL_USER/_PASSWORD."""
    if perfil:
        p = str(perfil).strip().upper()
        u, s = os.environ.get(f"RMON_SQL_{p}_USER"), os.environ.get(f"RMON_SQL_{p}_PASSWORD")
        if u and s:
            return u, s
    return os.environ.get("RMON_SQL_USER", ""), os.environ.get("RMON_SQL_PASSWORD", "")


def mensagem(exc: Exception) -> str:
    """Primeira linha legivel de um erro do pymssql (vem como (codigo, bytes))."""
    a = getattr(exc, "args", None) or ()
    if a and isinstance(a[0], tuple) and len(a[0]) >= 2:
        msg = a[0][1]
        msg = msg.decode("utf-8", "replace") if isinstance(msg, bytes) else str(msg)
        return f"{a[0][0]}: {msg.split('DB-Lib')[0].strip()}"[:200]
    return f"{type(exc).__name__}: {exc}".splitlines()[0][:200]


def coletar(server, th: dict, agora: float | None = None) -> dict:
    """Bloco SQL de um servidor com `sql` no inventario. Nunca levanta excecao."""
    agora = time.time() if agora is None else agora
    cfg = getattr(server, "sql", None) or {}
    ant = _ultimo.get(server.name)
    user, pw = credencial(cfg.get("cred"))
    if not user or not pw:
        bloco = falha(ant, "sem credencial SQL (defina RMON_SQL_USER/RMON_SQL_PASSWORD)")
    else:
        try:
            import pymssql
            conn = pymssql.connect(server=server.host, port=int(cfg.get("porta") or 1433), user=user,
                                   password=pw, database="master", login_timeout=8, timeout=15,
                                   appname="RMon")
            try:
                pesado = not ant or not ant.get("pesado_ts") or agora - float(ant["pesado_ts"]) >= PESADO_S
                bruto = ler(conn, pesado=pesado)
            finally:
                conn.close()
            if pesado:
                bruto["pesado_ts"] = agora
            else:
                bruto.update(backups=ant.get("backups") or [], agent=ant.get("agent") or [],
                             pesado_ts=ant.get("pesado_ts"))
            bloco = montar(bruto, ant, cfg, th, agora)
        except Exception as exc:  # noqa: BLE001 - coleta nunca derruba o ciclo
            log.warning("SQL %s (%s): %s", server.name, server.host, mensagem(exc))
            bloco = falha(ant, mensagem(exc))
    _ultimo[server.name] = bloco
    return {k: v for k, v in bloco.items() if k != "_cum"}
