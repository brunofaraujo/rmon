"""Monitoramento do SQL Server (app/sqlmon.py): montagem do bloco e alertas."""
from __future__ import annotations

import copy

import pytest

from app import sqlmon

TH = {"down_after": 3, "sql_bloqueio_s": 60, "sql_log_pct": 90, "sql_backup_h": 30,
      "sql_longa_min": 15, "sql_lat_ms": 100, "sql_lat_coletas": 5}
CFG = {"bancos_rm": ["CorporeRM_SGE"], "ignorar_backup": ["CorporeRM_1120"]}


def bruto(**kw):
    b = {
        "inicio": "2026-12-09 05:00:00", "ligado_s": 100000,
        "sessoes": {"usuario": 40, "ativas": 3, "esperando": 0},
        "bloqueios": [], "longas": [],
        "esperas_cum": {"CXPACKET": 1000, "PAGEIOLATCH_SH": 500},
        "deadlocks_cum": 7,
        "io_cum": [{"banco": "CorporeRM_SGE", "arquivo": 1, "leituras": 100, "ms_leitura": 1000,
                    "escritas": 10, "ms_escrita": 20}],
        "volumes": [{"volume": "C:\\", "total_gb": 2233, "livre_gb": 1347}],
        "log": [{"banco": "CorporeRM_SGE", "usado_pct": 28, "tamanho_mb": 5000, "reuso": "NOTHING"}],
        "backups": [{"banco": "CorporeRM_SGE", "estado": "ONLINE", "modelo": "FULL",
                     "full": "2026-12-09 23:05", "diff": None, "log": "2026-12-09 23:41", "idade_h": 15}],
        "agent": [], "memoria": {"em_uso_gb": 41.7, "ple": 91000},
    }
    b.update(kw)
    return b


def test_primeira_coleta_sem_delta():
    s = sqlmon.montar(bruto(), None, CFG, TH, 1000.0)
    assert s["esperas"] is None and s["deadlocks"] is None and s["io"] is None
    assert s["bloq_seq"] == 0 and s["falhas_seq"] == 0
    assert "_cum" in s
    assert sqlmon.problemas(s, TH) == {}


def test_delta_esperas_e_deadlocks():
    a = sqlmon.montar(bruto(), None, CFG, TH, 1000.0)
    b2 = bruto(esperas_cum={"CXPACKET": 1600, "PAGEIOLATCH_SH": 500, "LCK_M_X": 900}, deadlocks_cum=9,
               io_cum=[{"banco": "CorporeRM_SGE", "arquivo": 1, "leituras": 110, "ms_leitura": 3000,
                        "escritas": 10, "ms_escrita": 20}])
    s = sqlmon.montar(b2, a, CFG, TH, 1060.0)
    assert s["esperas"][0] == {"tipo": "LCK_M_X", "ms": 900}
    assert {"tipo": "CXPACKET", "ms": 600} in s["esperas"]
    assert all(e["ms"] > 0 for e in s["esperas"])
    assert s["deadlocks"] == 2
    assert s["io"][0]["banco"] == "CorporeRM_SGE" and s["io"][0]["leitura_ms"] == 200
    assert sqlmon.problemas(s, TH)["SQLDEAD"].startswith("2 deadlocks")


def test_sql_reiniciado_zera_delta():
    a = sqlmon.montar(bruto(), None, CFG, TH, 1000.0)
    b2 = bruto(inicio="2026-12-10 10:00:00", ligado_s=120, esperas_cum={"CXPACKET": 10}, deadlocks_cum=0)
    s = sqlmon.montar(b2, a, CFG, TH, 1060.0)
    assert s["esperas"] is None and s["deadlocks"] is None and s["io"] is None
    assert "SQLREINICIO" in sqlmon.problemas(s, TH)


def test_contador_menor_sem_reinicio_nao_da_negativo():
    a = sqlmon.montar(bruto(), None, CFG, TH, 1000.0)
    s = sqlmon.montar(bruto(deadlocks_cum=3, esperas_cum={"CXPACKET": 10}), a, CFG, TH, 1060.0)
    assert s["deadlocks"] is None
    assert s["esperas"] == []


BLOQ = {"sessao": 77, "login": "rm", "maquina": "SRV06N", "programa": "RM.Host", "banco": "CorporeRM_SGE",
        "status": "sleeping", "comando": "UPDATE FLAN SET X=1", "bloqueados": 4, "espera_max_s": 95}


def test_bloqueio_precisa_de_duas_coletas():
    a = sqlmon.montar(bruto(bloqueios=[BLOQ]), None, CFG, TH, 1000.0)
    assert a["bloq_seq"] == 1
    assert "SQLBLOQ" not in sqlmon.problemas(a, TH)
    s = sqlmon.montar(bruto(bloqueios=[BLOQ]), a, CFG, TH, 1060.0)
    assert s["bloq_seq"] == 2
    txt = sqlmon.problemas(s, TH)["SQLBLOQ"]
    assert "4 sessões" in txt and "sessão 77" in txt and "SRV06N" in txt and "CorporeRM_SGE" in txt
    curto = dict(BLOQ, espera_max_s=20)
    s2 = sqlmon.montar(bruto(bloqueios=[curto]), s, CFG, TH, 1120.0)
    assert s2["bloq_seq"] == 0


def test_comando_cortado_300():
    grande = dict(BLOQ, comando="SELECT " + "x" * 5000, login=None, programa=None)
    s = sqlmon.montar(bruto(bloqueios=[grande], longas=[{"sessao": 9, "comando": None, "duracao_s": 10}]),
                      None, CFG, TH, 1000.0)
    assert len(s["bloqueios"][0]["comando"]) <= 300
    assert s["longas"][0]["comando"] == ""
    s = sqlmon.montar(bruto(bloqueios=[grande]), s, CFG, TH, 1060.0)
    assert "SQLBLOQ" in sqlmon.problemas(s, TH)


def test_backup_banco_rm_vermelho_outros_ambar_ignorados_nada():
    backups = [
        {"banco": "CorporeRM_SGE", "estado": "ONLINE", "modelo": "FULL", "full": "x", "diff": None,
         "log": None, "idade_h": 40},
        {"banco": "GestaoAtivos", "estado": "ONLINE", "modelo": "SIMPLE", "full": None, "diff": None,
         "log": None, "idade_h": None},
        {"banco": "CorporeRM_1120", "estado": "ONLINE", "modelo": "FULL", "full": "x", "diff": None,
         "log": None, "idade_h": 16000},
        {"banco": "Velho", "estado": "OFFLINE", "modelo": "FULL", "full": None, "diff": None,
         "log": None, "idade_h": None},
        {"banco": "tempdb", "estado": "ONLINE", "modelo": "SIMPLE", "full": None, "diff": None,
         "log": None, "idade_h": None},
        {"banco": "master", "estado": "ONLINE", "modelo": "SIMPLE", "full": "x", "diff": None,
         "log": None, "idade_h": 10},
    ]
    s = sqlmon.montar(bruto(backups=backups), None, CFG, TH, 1000.0)
    p = sqlmon.problemas(s, TH)
    assert "SQLBKPRM:CorporeRM_SGE" in p and "40 h" in p["SQLBKPRM:CorporeRM_SGE"]
    assert "nunca" in p["SQLBKP:GestaoAtivos"]
    assert not any(k.endswith(("CorporeRM_1120", "Velho", "tempdb", "master")) for k in p)
    marcados = {b["banco"]: b for b in s["backups"]}
    assert marcados["CorporeRM_SGE"]["rm"] and marcados["CorporeRM_1120"]["ignorar"]


def test_log_so_com_reuse_wait():
    log = [{"banco": "ServiceDesk", "usado_pct": 97, "tamanho_mb": 684, "reuso": "LOG_BACKUP"},
           {"banco": "Cheio", "usado_pct": 95, "tamanho_mb": 10, "reuso": "NOTHING"}]
    p = sqlmon.problemas(sqlmon.montar(bruto(log=log), None, CFG, TH, 1000.0), TH)
    assert "SQLLOG:ServiceDesk" in p and "Cheio" not in " ".join(p)


def test_latencia_sustentada():
    s = None
    for i in range(6):
        io = [{"banco": "TAF", "arquivo": 1, "leituras": 100 * (i + 1), "ms_leitura": 150 * 100 * (i + 1),
               "escritas": 0, "ms_escrita": 0}]
        s = sqlmon.montar(bruto(io_cum=io), s, CFG, TH, 1000.0 + 60 * i)
        if i < 5:
            assert "SQLLAT:TAF" not in sqlmon.problemas(s, TH)
    assert s["lat_seq"]["TAF"] == 5
    assert "SQLLAT:TAF" in sqlmon.problemas(s, TH)


def test_longa_e_agent():
    longas = [{"sessao": 5, "login": "u", "maquina": "m", "programa": "p", "banco": "TAF",
               "comando": "SELECT 1", "duracao_s": 16 * 60, "espera": None},
              {"sessao": 6, "comando": "x", "duracao_s": 60}]
    agent = [{"job": "Limpeza da distribuição: distribution", "falhas": 47, "ultima": "2026-12-10 13:00"}]
    p = sqlmon.problemas(sqlmon.montar(bruto(longas=longas, agent=agent), None, CFG, TH, 1000.0), TH)
    assert "SQLLONGA" in p and "16 min" in p["SQLLONGA"]
    assert "SQLAGENT:Limpeza da distribuição: distribution" in p


def test_falha_conta_sequencia():
    a = sqlmon.montar(bruto(), None, CFG, TH, 1000.0)
    f1 = sqlmon.falha(a, "Falha de logon")
    f2 = sqlmon.falha(f1, "Falha de logon")
    assert f2["falhas_seq"] == 2 and f2["erro"] == "Falha de logon"
    assert sqlmon.problemas(f2, TH) == {}
    f3 = sqlmon.falha(f2, "Falha de logon")
    assert "SQL" in sqlmon.problemas(f3, TH)
    # a amostra cumulativa anterior sobrevive a falha: volta sem perder o delta
    assert f3["_cum"] == a["_cum"]


def test_problemas_sem_bloco():
    assert sqlmon.problemas(None, TH) == {}
    assert sqlmon.problemas({}, TH) == {}


def test_montar_nao_altera_entrada():
    b = bruto(bloqueios=[BLOQ])
    original = copy.deepcopy(b)
    sqlmon.montar(b, None, CFG, TH, 1000.0)
    assert b == original


@pytest.mark.parametrize("chave,critico", [("SQL", True), ("SQLBLOQ", True), ("SQLBKPRM:X", True),
                                            ("SQLBKP:X", False), ("SQLLOG:X", False), ("SQLDEAD", False),
                                            ("SQLLAT:X", False), ("SQLAGENT:j", False), ("SQLLONGA", False),
                                            ("SQLREINICIO", False)])
def test_classificacao(chave, critico):
    assert sqlmon.critico(chave) is critico
    assert sqlmon.aviso(chave) is (not critico)


# ------------------------------------------------------------ encaixe no RMon

from types import SimpleNamespace  # noqa: E402

from app import config, scheduler  # noqa: E402

SRV = SimpleNamespace(name="db-x", host="10.0.0.9", sql={"bancos_rm": ["RM"]})


@pytest.fixture(autouse=True)
def _limpa_estado(monkeypatch):
    monkeypatch.setattr(sqlmon, "_ultimo", {})


def test_coletar_sem_credencial_vira_erro(monkeypatch):
    for k in ("RMON_SQL_USER", "RMON_SQL_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    b = sqlmon.coletar(SRV, TH, 1000.0)
    assert b["erro"].startswith("sem credencial") and b["falhas_seq"] == 1
    assert "_cum" not in b


def test_coletar_excecao_vira_erro_e_conta(monkeypatch):
    import pymssql
    monkeypatch.setenv("RMON_SQL_USER", "u")
    monkeypatch.setenv("RMON_SQL_PASSWORD", "p")

    def recusa(**kw):
        assert kw["login_timeout"] == 8 and kw["timeout"] == 15 and kw["server"] == "10.0.0.9"
        raise pymssql.OperationalError((18456, b"Falha de logon do usuario 'rm_readonly'.DB-Lib error message 20018"))
    monkeypatch.setattr(pymssql, "connect", recusa)
    for _ in range(3):
        b = sqlmon.coletar(SRV, TH, 1000.0)
    assert b["falhas_seq"] == 3 and b["erro"] == "18456: Falha de logon do usuario 'rm_readonly'."
    assert "SQL" in sqlmon.problemas(b, TH)


def test_coletar_le_pesado_a_cada_10_min(monkeypatch):
    import pymssql
    monkeypatch.setenv("RMON_SQL_USER", "u")
    monkeypatch.setenv("RMON_SQL_PASSWORD", "p")
    monkeypatch.setattr(pymssql, "connect", lambda **kw: SimpleNamespace(close=lambda: None))
    pesados = []

    def ler(conn, pesado=True):
        pesados.append(pesado)
        b = bruto()
        if not pesado:
            b.pop("backups"), b.pop("agent")
        return b
    monkeypatch.setattr(sqlmon, "ler", ler)
    sqlmon.coletar(SRV, TH, 1000.0)
    b = sqlmon.coletar(SRV, TH, 1060.0)
    sqlmon.coletar(SRV, TH, 1000.0 + sqlmon.PESADO_S)
    assert pesados == [True, False, True]
    assert b["backups"] and b["backups"][0]["rm"] is False      # repetido da leitura anterior


def test_config_le_sql_e_autocorrecao(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("servers:\n  - {name: a, host: h, role: db, autocorrecao: false, "
                 "sql: {bancos_rm: [CorporeRM_SGE]}}\n  - {name: b, host: h}\n", encoding="utf-8")
    a, b = config.load_inventory(str(f)).servers
    assert a.sql == {"bancos_rm": ["CorporeRM_SGE"]} and a.autocorrecao is False and a.role == "db"
    assert b.sql is None and b.autocorrecao is True


def _th():
    return dict(scheduler.DEFAULT_ALERTS)


@pytest.mark.parametrize("sql", [None, {"erro": None}])
def test_disco_so_o_c_inclusive_nos_bancos(sql):
    cheio_fora_do_c = [{"drive": "C:", "used_pct": 40, "free_gb": 1000}, {"drive": "E:", "used_pct": 95, "free_gb": 50}]
    p = scheduler.problems({"reachable": True, "disks": cheio_fora_do_c, "services": [], "sql": sql}, _th())
    assert not any(k.startswith("DISK") for k in p)
    c_cheio = [{"drive": "C:", "used_pct": 93, "free_gb": 10}, {"drive": "E:", "used_pct": 10, "free_gb": 900}]
    p = scheduler.problems({"reachable": True, "disks": c_cheio, "services": [], "sql": sql}, _th())
    assert p["DISK"] == "disco C: em 93%" and scheduler.notifica("DISK")


def test_sql_avaliado_mesmo_sem_winrm():
    s = sqlmon.falha(sqlmon.falha(sqlmon.falha(None, "x"), "x"), "x")
    p = scheduler.problems({"reachable": False, "error": "WinRM", "sql": s}, _th(), fail_streak=1)
    assert "SQL" in p and "DOWN" not in p
    ok = sqlmon.montar(bruto(bloqueios=[BLOQ]), sqlmon.montar(bruto(bloqueios=[BLOQ]), None, CFG, TH, 1.0),
                       CFG, TH, 2.0)
    assert "SQLBLOQ" in scheduler.problems({"reachable": False, "sql": ok}, _th(), fail_streak=1)


def test_avisos_sql_nao_notificam():
    for k in ("SQLLOG:x", "SQLBKP:x", "SQLDEAD", "SQLLAT:x", "SQLAGENT:j", "SQLLONGA", "SQLREINICIO"):
        assert not scheduler.notifica(k) and not scheduler.critico(k)
    for k in ("SQL", "SQLBLOQ", "SQLBKPRM:x"):
        assert scheduler.notifica(k) and scheduler.critico(k)


@pytest.mark.parametrize("autocorrecao,sobe", [(True, True), (False, False)])
def test_guardiao_respeita_autocorrecao(monkeypatch, autocorrecao, sobe):
    from collections import defaultdict
    chamadas = []
    monkeypatch.setattr(scheduler, "subir_servicos",
                        lambda *a, **k: chamadas.append(a) or {"MSSQLSERVER": (True, "subiu")})
    monkeypatch.setattr(scheduler, "_tentado", defaultdict(list))
    monkeypatch.setattr(scheduler.db, "acoes_desde", lambda *a: [])
    monkeypatch.setattr(scheduler.db, "record_alert", lambda *a, **k: None)
    r = {"reachable": True, "uptime_sec": 10 ** 6,
         "services": [{"name": "MSSQLSERVER", "status": "Stopped", "start": "Auto"}]}
    inv = SimpleNamespace(winrm=None, defaults={})
    srv = config.ServerConfig(name="db", host="h", services=["MSSQLSERVER"], autocorrecao=autocorrecao)
    msgs = scheduler.iniciar_automatico(srv, inv, r, 60, 10.0 ** 6)
    assert bool(chamadas) is sobe and bool(msgs) is sobe
