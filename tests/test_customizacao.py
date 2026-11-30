"""Customizacao que nao carrega num servidor (DLL bloqueada, classe de job ausente).

De 25 a 30/11/2026 TODOS os jobs doc.Xpress que caiam no srv11 morriam com "Erro
ao carregar dados para execução do job": as DLLs da pasta Custom estavam com a
marca de arquivo baixado da internet (Zone.Identifier) e o .NET as recusava. O
usuario pedia de novo, o job caia noutro servidor e passava. Foram 150 falhas e
o RMon nao viu nenhuma: o RM nao grava DATAFIMEXEC nessas execucoes, e a
contagem de erros filtra por ela.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import collector, customizacao, jobstats, main, scheduler
from app.config import ServerConfig, WinRMConfig
from tests.test_rotas import app_falso, coleta  # noqa: F401  (fixture)

TH = dict(scheduler.DEFAULT_ALERTS)
CLASSE = "CstdocXpressIncluirProcServer"
COLUNAS = ["IDJOB", "IDEXECUCAO", "SERVIDOR", "DATAINIEXEC", "DATAFIMEXEC", "STATUS",
           "TEXTOSTATUS", "RECCREATEDBY", "RECCREATEDON"]

# (SERVIDOR, classe, usuario, quando), como o banco devolve: mais novo primeiro
FALHAS = [
    ("srv11:8050", CLASSE, "usuario.a", "2026-11-30 11:32:16"),
    ("srv11:8052", CLASSE, "usuario.a", "2026-11-30 11:25:12"),
    ("srv11:8050", "CstDocXpressGerarRelProcServer", "usuario.b", "2026-11-30 10:29:59"),
    ("srv11:8052", CLASSE, "usuario.c", "2026-11-30 09:56:37"),
]


# ------------------------------------------------------------ leitura no banco do RM

class Banco:
    def __init__(self, falhas=FALHAS, partidas=(), colunas=COLUNAS, quebra=False):
        self.falhas, self.partidas, self.colunas = list(falhas), list(partidas), colunas
        self.quebra, self.sqls, self.fechado = quebra, [], False

    def cursor(self):
        return self

    def close(self):
        self.fechado = True

    def execute(self, sql, params=()):
        self.sqls.append((sql, params))
        if "INFORMATION_SCHEMA" in sql:
            self._r = [(c,) for c in self.colunas]
        elif self.quebra:
            raise RuntimeError("timeout")
        elif "MAX(E.DATAINIEXEC)" in sql:
            self._r = self.partidas
        else:
            self._r = self.falhas

    def fetchall(self):
        return list(self._r)


@pytest.fixture
def banco(monkeypatch):
    def usar(**kw):
        b = Banco(**kw)
        monkeypatch.setattr(jobstats, "_colunas", None)
        monkeypatch.setattr(jobstats, "_col_inicio", None)
        monkeypatch.setattr(jobstats, "_connect", lambda timeout=10: b)
        return b
    return usar


def test_junta_as_falhas_por_servidor(banco):
    banco()
    c = jobstats.carga(720)
    assert c["error"] is None and set(c["hosts"]) == {"SRV11"}
    h = c["hosts"]["SRV11"]
    assert h["n"] == 4 and h["usuarios"] == 3
    assert h["classes"] == [{"classe": CLASSE, "n": 3},
                            {"classe": "CstDocXpressGerarRelProcServer", "n": 1}]
    assert h["primeira"] == "2026-11-30 09:56:37" and h["ultima"] == "2026-11-30 11:32:16"


def test_consulta_nao_depende_da_data_de_fim(banco):
    # o RM nao grava DATAFIMEXEC nessas falhas: filtrar por ela e o que as escondia
    b = banco()
    jobstats.carga(720)
    sql = next(s for s, _ in b.sqls if "TEXTOSTATUS LIKE" in s)
    assert "DATAFIMEXEC" not in sql and "E.RECCREATEDON >= DATEADD(minute, -720" in sql


def test_classe_que_voltou_a_iniciar_na_mesma_instancia_sai_da_conta(banco):
    banco(partidas=[("srv11:8050", CLASSE, "2026-11-30 11:40:00")])
    h = jobstats.carga(720)["hosts"]["SRV11"]
    # so a 8050 provou que carrega; as duas falhas da 8052 e o relatorio seguem
    assert h["n"] == 3 and h["ultima"] == "2026-11-30 11:25:12"


def test_partida_anterior_a_falha_nao_prova_nada(banco):
    banco(partidas=[("srv11:8050", CLASSE, "2026-11-30 09:00:00")])
    assert jobstats.carga(720)["hosts"]["SRV11"]["n"] == 4


def test_tudo_voltou_o_servidor_sai_da_lista(banco):
    banco(falhas=FALHAS[:1], partidas=[("SRV11:8050", CLASSE.upper(), "2026-11-30 11:40:00")])
    assert jobstats.carga(720)["hosts"] == {}


def test_banco_fora_e_erro_nao_lista_vazia(banco):
    b = banco(quebra=True)
    c = jobstats.carga(720)
    assert "timeout" in c["error"] and c["hosts"] == {} and b.fechado


def test_sem_sql_configurado(monkeypatch):
    monkeypatch.setattr(jobstats, "_connect", lambda timeout=10: None)
    assert jobstats.carga(720) is None


def test_versao_do_rm_sem_as_colunas(banco):
    banco(colunas=["IDJOB", "STATUS"])
    assert "coluna" in jobstats.carga(720)["error"]


# ------------------------------------------------------------ alertas

DLLS = {"total": 238, "n": 7, "bloqueadas": [
    {"nome": f"RM.Cst.docXpress.{x}.dll", "pasta": "C:\\totvs\\CorporeRM\\RM.Net\\Custom", "zona": 3}
    for x in ("Data", "Form", "Intf", "A", "B", "C", "D")]}
CARGA = {"n": 14, "usuarios": 4, "classes": [{"classe": CLASSE, "n": 13}, {"classe": "Outra", "n": 1}],
         "primeira": "2026-11-30 09:56:37", "ultima": "2026-11-30 11:32:16", "window_min": 720}


def base(**kw):
    r = {"reachable": True, "mem_pct": 40, "commit_pct": 30, "disks": [], "services": [],
         "app_ok": True, "app_ms": 200}
    r.update(kw)
    return r


def test_jobs_que_nao_carregam_sao_criticos_e_notificam():
    p = scheduler.problems(base(jobs={"ok": 40, "failed": 0, "window_min": 15, "carga": CARGA}), TH)
    assert set(p) == {"JOBCARGA"}
    assert scheduler.critico("JOBCARGA") and scheduler.notifica("JOBCARGA")
    assert "14 jobs" in p["JOBCARGA"] and "30/11 09:56" in p["JOBCARGA"]
    assert f"{CLASSE} (13)" in p["JOBCARGA"] and "não validação" in p["JOBCARGA"]


def test_uma_falha_isolada_nao_alerta():
    assert scheduler.problems(base(jobs={"carga": {**CARGA, "n": 1}}), TH) == {}
    assert "JOBCARGA" in scheduler.problems(base(jobs={"carga": {**CARGA, "n": 2}}), TH)


def test_limiar_zero_desliga():
    assert scheduler.problems(base(jobs={"carga": CARGA}), {**TH, "jobs_carga_min": 0}) == {}


def test_erro_comum_de_job_continua_so_aviso():
    p = scheduler.problems(base(jobs={"ok": 40, "failed": 5, "window_min": 15}), TH)
    assert set(p) == {"JOBS"} and not scheduler.notifica("JOBS")


def test_dll_bloqueada_avisa_em_ambar():
    p = scheduler.problems(base(customizacao=DLLS), TH)
    assert set(p) == {"DLLBLOQ"}
    assert scheduler.notifica("DLLBLOQ") and not scheduler.critico("DLLBLOQ")
    assert "7 DLLs" in p["DLLBLOQ"] and "RM.Cst.docXpress.Data.dll" in p["DLLBLOQ"]
    assert "e mais 4" in p["DLLBLOQ"]


def test_job_que_nao_carrega_aponta_a_dll_bloqueada():
    p = scheduler.problems(base(customizacao=DLLS, jobs={"carga": CARGA}), TH)
    assert set(p) == {"DLLBLOQ", "JOBCARGA"}
    assert "Causa provável: 7 DLLs" in p["JOBCARGA"]


@pytest.mark.parametrize("c", [None, {}, {"total": 238, "n": 0, "bloqueadas": []}, {"erro": "acesso negado"}])
def test_sem_dll_bloqueada_nao_ha_alerta(c):
    assert scheduler.problems(base(customizacao=c), TH) == {}


# ------------------------------------------------------------ ciclo de coleta

SRV = ServerConfig(name="jobs-222", host="10.0.0.222", jobs={"servidor": "SRV11"})


def test_ciclo_anexa_a_carga_do_executor():
    r = {"jobs": {"ok": 1}}
    scheduler.anexar_carga(SRV, r, {"hosts": {"SRV11": CARGA}, "error": None}, {})
    assert r["jobs"]["carga"]["n"] == 14
    r = {"jobs": {"ok": 1}}
    scheduler.anexar_carga(SRV, r, {"hosts": {}, "error": None}, {})
    assert r["jobs"]["carga"] is None


def test_banco_fora_nao_resolve_o_alerta_aberto():
    fora = {"hosts": {}, "error": "timeout"}
    r = base(jobs={"error": "timeout"})
    scheduler.anexar_carga(SRV, r, fora, {"JOBCARGA": "14 jobs não carregaram"})
    assert scheduler.problems(r, TH)["JOBCARGA"] == "14 jobs não carregaram"
    r = base(jobs={"error": "timeout"})
    scheduler.anexar_carga(SRV, r, fora, {})
    assert "JOBCARGA" not in scheduler.problems(r, TH)


def test_sem_bloco_de_jobs_nao_quebra():
    for jobs in (None, {"ok": 1}):
        r = {"jobs": jobs}
        scheduler.anexar_carga(SRV, r, None, {})
        assert r["jobs"] == jobs


# ------------------------------------------------------------ coleta WinRM

def test_script_le_a_marca_da_internet():
    s = collector._build_script(SRV, {"service_patterns": ["RM.Host*"]})
    assert "Zone.Identifier" in s and "customizacao = $customizacao" in s
    # so leitura: o RMon nao tira a marca sozinho
    assert "Unblock-File" not in s


def test_script_le_as_pastas_mesmo_com_o_broker_desligado():
    s = collector._build_script(SRV, {"service_patterns": ["RM.Host*"], "broker": {"enabled": False}})
    assert s.index("$brokerDirs = @{}") < s.index("if ($brokerFiles.Count -gt 0)")


def _coletar(monkeypatch, dados):
    monkeypatch.setattr(collector, "credential_for", lambda p: ("u", "s"))
    monkeypatch.setattr(collector, "_run_ps_resilient", lambda *a, **k: SimpleNamespace(
        status_code=0, std_out=json.dumps(dados).encode(), std_err=b""))
    return collector.collect_server(SRV, WinRMConfig(), {})


def test_coleta_com_uma_unica_dll(monkeypatch):
    # ConvertTo-Json do PowerShell 5.1 serializa colecao de 1 elemento como objeto
    r = _coletar(monkeypatch, {"cpu": 1, "customizacao": {
        "total": 238, "n": 1, "bloqueadas": {"nome": "A.dll", "pasta": "C:\\x", "zona": 3}}})
    assert r["customizacao"]["bloqueadas"] == [{"nome": "A.dll", "pasta": "C:\\x", "zona": 3}]


def test_coleta_sem_pasta_custom(monkeypatch):
    assert _coletar(monkeypatch, {"cpu": 1})["customizacao"] is None


# ------------------------------------------------------------ telas

def test_tela_do_servidor_mostra_as_dlls(app_falso):
    app_falso.estado.coletas[0] = coleta(customizacao=DLLS)
    app_falso.entrar()
    html = app_falso.c.get("/server/app-34").text
    assert "Customizações do RM" in html and "7 de 238 DLLs bloqueadas" in html
    assert "RM.Cst.docXpress.Intf.dll" in html and "Unblock-File" in html


def test_tela_do_servidor_sem_bloqueio_diz_que_esta_ok(app_falso):
    app_falso.estado.coletas[0] = coleta(customizacao={"total": 238, "n": 0, "bloqueadas": []})
    app_falso.entrar()
    assert "238 DLLs, nenhuma bloqueada" in app_falso.c.get("/server/app-34").text


def test_tela_do_servidor_sem_pasta_custom_nao_tem_o_painel(app_falso):
    app_falso.entrar()
    assert "Customizações do RM" not in app_falso.c.get("/server/app-34").text


def test_painel_e_ocorrencias_mostram(app_falso):
    app_falso.estado.coletas[0] = coleta(customizacao=DLLS, jobs={
        "ok": 10, "failed": 0, "window_min": 15, "error": None, "carga": CARGA})
    app_falso.entrar()
    html = app_falso.c.get("/").text
    assert "14 jobs não carregaram" in html and "7 DLLs bloqueadas" in html
    html = app_falso.c.get("/ocorrencias").text
    assert "Jobs que não carregam" in html and "DLL bloqueada pelo Windows" in html


def test_tela_de_jobs_mostra_por_servidor(app_falso, monkeypatch):
    main.STATE["inv"].servers[0].jobs = {"servidor": "SRV11"}
    monkeypatch.setattr(jobstats, "pool_summary", lambda w: {
        "ok": 1, "failed": 0, "total": 1, "requesters": 1, "by_server": [], "top_requesters": [],
        "recent_failures": [], "window_min": 60, "error": None})
    monkeypatch.setattr(jobstats, "queue", lambda *a, **k: None)
    monkeypatch.setattr(jobstats, "carga", lambda m: {"hosts": {"SRV11": CARGA}, "error": None, "window_min": 720})
    app_falso.entrar()
    html = app_falso.c.get("/jobs").text
    assert "Jobs que não carregaram" in html and CLASSE in html and "/server/app-34" in html


def test_admin_tem_os_limiares(app_falso):
    app_falso.entrar()
    html = app_falso.c.get("/admin").text
    assert 'name="jobs_carga_min"' in html and 'name="jobs_carga_janela_min"' in html


def test_conta_as_bloqueadas():
    assert customizacao.bloqueadas(DLLS) == 7
    assert customizacao.bloqueadas(None) == 0


def test_falha_isolada_nao_pinta_o_painel_de_vermelho(app_falso):
    def painel(n):
        app_falso.estado.coletas[0] = coleta(services=[], jobs={
            "ok": 10, "failed": 0, "window_min": 15, "error": None, "carga": {**CARGA, "n": n}})
        html = app_falso.c.get("/").text
        return next(x for x in html.split("<span ") if "job" in x and "carreg" in x and "não" in x)
    app_falso.entrar()
    assert 'class="pill amber' in painel(1) and "1 job não carregou" in painel(1)
    assert 'class="pill red' in painel(2)
