"""Pools do IIS mais antigos que o RM.Host (app/portal.py).

O RM.Host ativa os servicos sob demanda. Reiniciado o RM.Host do servidor web,
os w3wp que ja estavam no ar continuam chamando direto enderecos que o host novo
ainda nao ativou: as APIs do portal respondem 500 (EndpointNotFoundException) ate
alguem reciclar os pools. A pagina do portal e estatica e segue 200, entao o
RMon nao via nada. Aconteceu em 17/11, em 25/11 (quase 2 h) e em 30/11/2026.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import collector, config, portal, scheduler
from app.config import ServerConfig, WinRMConfig
from tests.test_estado_alertas import ambiente, kinds, ok  # noqa: F401  (fixture)
from tests.test_rotas import app_falso, coleta  # noqa: F401  (fixture)

TH = dict(scheduler.DEFAULT_ALERTS)
SRV = ServerConfig(name="web-223", host="10.0.0.223", portal_pools=["FrameHTML", "EducaMobile"])


def leitura(host_s=70, frame_s=43000, educa_s=15000):
    """O srv12 em 30/11 as 15:57: RM.Host de 1 min, pools da madrugada."""
    return {"host_s": host_s, "pools": [
        {"nome": "FrameHTML", "pid": 11516, "idade_s": frame_s, "inicio": "2026-11-30 03:48:25"},
        {"nome": "EducaMobile", "pid": 33364, "idade_s": educa_s, "inicio": "2026-11-30 11:37:34"}]}


NO_AR = [{"name": "RM.Host.Service", "status": "Running", "src": "auto", "start": "Auto"}]


# ------------------------------------------------------------ quem esta velho

def test_pool_de_antes_do_rm_host_esta_velho():
    assert portal.velhos(leitura()) == ["FrameHTML", "EducaMobile"]


def test_pool_de_depois_do_rm_host_esta_bom():
    assert portal.velhos(leitura(host_s=3600, frame_s=3000, educa_s=3000)) == []
    assert portal.velhos(leitura(host_s=3600, frame_s=3000)) == ["EducaMobile"]


def test_pool_que_nasceu_durante_a_partida_do_rm_host_esta_velho():
    # o RM.Host leva ~50 s para subir: pool nascido nesse meio chamou host sem servico
    assert portal.velhos(leitura(host_s=600, frame_s=570, educa_s=100)) == ["FrameHTML"]


def test_rm_host_que_acabou_de_subir_ainda_nao_conta():
    assert portal.velhos(leitura(host_s=59)) == []
    assert portal.velhos(leitura(host_s=60)) == ["FrameHTML", "EducaMobile"]


def test_pool_reciclado_agora_nao_volta_a_ser_velho():
    # sem laco: o minimo para reciclar e tambem a folga da comparacao
    assert portal.velhos(leitura(host_s=61, frame_s=0, educa_s=0)) == []


def test_no_meio_da_troca_vale_o_processo_mais_novo():
    # na reciclagem o processo antigo ainda atende o que estava em curso
    l = leitura(host_s=600, educa_s=10)
    l["pools"].append({"nome": "FrameHTML", "pid": 45260, "idade_s": 10, "inicio": "2026-11-30 16:05:32"})
    assert portal.velhos(l) == []


@pytest.mark.parametrize("l", [None, {}, {"host_s": None, "pools": [{"nome": "A", "idade_s": 9}]},
                               {"host_s": 600, "pools": []}, "x"])
def test_sem_leitura_nao_ha_pool_velho(l):
    assert portal.velhos(l) == []


# ------------------------------------------------------------ alerta

def base(**kw):
    return {"reachable": True, "services": list(NO_AR), "disks": [], "events": [], "uptime_sec": 86400, **kw}


def test_pool_velho_e_critico_e_notifica():
    p = scheduler.problems(base(portal=leitura()), TH)
    assert set(p) == {"PORTALVELHO"}
    assert scheduler.critico("PORTALVELHO") and scheduler.notifica("PORTALVELHO")
    assert "FrameHTML" in p["PORTALVELHO"] and "EducaMobile" in p["PORTALVELHO"]


def test_rm_host_parado_o_alerta_e_do_servico():
    p = scheduler.problems(base(portal=leitura(), services=[{**NO_AR[0], "status": "Stopped"}]), TH)
    assert "PORTALVELHO" not in p


# ------------------------------------------------------------ coleta

def test_script_so_le_os_pools_declarados():
    s = collector._build_script(SRV, {"service_patterns": ["RM.Host*"]})
    assert "@('FrameHTML','EducaMobile')" in s and "portal = $portal" in s
    assert "recycle" not in s            # a coleta nao muda nada no servidor


def test_servidor_sem_pools_nao_tem_o_bloco():
    s = collector._build_script(ServerConfig(name="x", host="h"), {})
    assert "w3wp" not in s and "portal = $portal" in s and "__PORTAL" not in s


def test_coleta_com_um_unico_pool(monkeypatch):
    # ConvertTo-Json do PowerShell 5.1 serializa colecao de 1 elemento como objeto
    dados = {"cpu": 1, "portal": {"host_s": 90, "pools": {"nome": "FrameHTML", "pid": 1, "idade_s": 500}}}
    monkeypatch.setattr(collector, "credential_for", lambda p: ("u", "s"))
    monkeypatch.setattr(collector, "_run_ps_resilient", lambda *a, **k: SimpleNamespace(
        status_code=0, std_out=json.dumps(dados).encode(), std_err=b""))
    r = collector.collect_server(SRV, WinRMConfig(), {})
    assert portal.velhos(r["portal"]) == ["FrameHTML"]


def test_inventario_le_os_pools(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("servers:\n  - {name: a, host: h, portal_pools: [FrameHTML, EducaMobile]}\n  - {name: b, host: h}\n",
                 encoding="utf-8")
    a, b = config.load_inventory(str(f)).servers
    assert a.portal_pools == ["FrameHTML", "EducaMobile"] and b.portal_pools == []


# ------------------------------------------------------------ o comando

@pytest.fixture
def winrm(monkeypatch):
    feito = SimpleNamespace(scripts=[], saida=[{"nome": "FrameHTML", "ok": True, "texto": "reciclado"}], erro=None)

    def rodar(host, wc, u, p, script, **k):
        feito.scripts.append(script)
        if feito.erro:
            raise feito.erro
        return SimpleNamespace(status_code=0, std_out=json.dumps(feito.saida).encode(), std_err=b"")
    monkeypatch.setattr(collector, "credential_for", lambda p: ("u", "s"))
    monkeypatch.setattr(collector, "_run_ps_resilient", rodar)
    return feito


def test_recicla_so_pool_declarado(winrm):
    r = collector.reciclar_pools(SRV, WinRMConfig(), ["FrameHTML", "DefaultAppPool"])
    assert r["FrameHTML"] == (True, "reciclado")
    assert r["DefaultAppPool"][0] is False and "DefaultAppPool" not in winrm.scripts[0]


def test_nome_de_pool_suspeito_nao_vai_para_o_servidor(winrm):
    srv = ServerConfig(name="x", host="h", portal_pools=["a'; Stop-Computer; '"])
    assert collector.reciclar_pools(srv, WinRMConfig(), srv.portal_pools)[srv.portal_pools[0]][0] is False
    assert winrm.scripts == []


def test_o_servidor_confere_de_novo_antes_de_reciclar(winrm):
    # o script pode rodar 2x (WinRM que engasga): na segunda o pool ja e novo
    collector.reciclar_pools(SRV, WinRMConfig(), ["FrameHTML"])
    s = winrm.scripts[0]
    assert s.isascii() and "recycle" in s and s.index("$velho") < s.index("recycle apppool")


def test_winrm_sem_resposta(winrm):
    winrm.erro = TimeoutError("read timeout")
    ok_, texto = collector.reciclar_pools(SRV, WinRMConfig(), ["FrameHTML"])["FrameHTML"]
    assert not ok_ and texto.startswith(collector.SEM_RESPOSTA)


# ------------------------------------------------------------ correcao automatica

@pytest.fixture
def reciclagens(monkeypatch):
    estado = SimpleNamespace(chamadas=[], resposta=(True, "reciclado"))

    def falso(server, wc, pools):
        estado.chamadas.append(list(pools))
        return {p: estado.resposta for p in pools}
    monkeypatch.setattr(scheduler, "reciclar_pools", falso)
    return estado


def test_recicla_sozinho_na_mesma_coleta(ambiente, reciclagens):
    msgs = ambiente.ciclo(**ok(uptime_sec=86400, services=list(NO_AR), portal=leitura()))
    assert reciclagens.chamadas == [["FrameHTML", "EducaMobile"]]
    assert "reciclou" in msgs[0] and "FrameHTML" in msgs[0]
    assert ("acao", "PORTALVELHO") in kinds(ambiente.banco)
    ambiente.passar(1 / 60)
    msgs = ambiente.ciclo(**ok(uptime_sec=86460, services=list(NO_AR), portal=leitura(130, 60, 60)))
    assert "resolvido" in msgs[0] and len(reciclagens.chamadas) == 1


def test_falhou_tenta_de_novo_sem_desistir_e_sem_insistir_a_cada_minuto(ambiente, reciclagens):
    reciclagens.resposta = (False, "acesso negado")
    for i in range(20):
        ambiente.ciclo(**ok(uptime_sec=86400 + 60 * i, services=list(NO_AR), portal=leitura(70 + 60 * i, 50000, 50000)))
        ambiente.passar(1 / 60)
    assert 3 <= len(reciclagens.chamadas) <= 5         # 1a na hora, depois 2, 5 e 10 min


def test_sem_resposta_do_host_repete_no_ciclo_seguinte(ambiente, reciclagens):
    reciclagens.resposta = (False, collector.SEM_RESPOSTA + "ReadTimeout")
    ambiente.ciclo(**ok(uptime_sec=86400, services=list(NO_AR), portal=leitura()))
    assert ("acao", "PORTALVELHO") not in kinds(ambiente.banco)
    ambiente.passar(1 / 60)
    ambiente.ciclo(**ok(uptime_sec=86460, services=list(NO_AR), portal=leitura(130, 43060, 15060)))
    assert len(reciclagens.chamadas) == 2


def test_segundo_reinicio_e_outro_episodio(ambiente, reciclagens):
    for uptime, l in ((86400, leitura()), (86460, leitura(130, 60, 60)), (90000, leitura(70, 3600, 3600))):
        ambiente.ciclo(**ok(uptime_sec=uptime, services=list(NO_AR), portal=l))
        ambiente.passar(0.5)
    assert len(reciclagens.chamadas) == 2


def test_desligado_so_avisa(ambiente, reciclagens, monkeypatch):
    monkeypatch.setitem(scheduler.DEFAULT_ALERTS, "portal_reciclar", 0)
    msgs = ambiente.ciclo(**ok(uptime_sec=86400, services=list(NO_AR), portal=leitura()))
    assert reciclagens.chamadas == [] and "FrameHTML" in msgs[0]


# ------------------------------------------------------------ telas

def test_tela_do_servidor_mostra_os_pools(app_falso):
    app_falso.estado.coletas[0] = coleta(portal=leitura())
    app_falso.entrar()
    html = app_falso.c.get("/server/app-34").text
    assert "Processos do portal" in html and "FrameHTML" in html
    assert "mais antigo que o RM.Host" in html


def test_tela_do_servidor_com_pools_em_dia(app_falso):
    app_falso.estado.coletas[0] = coleta(portal=leitura(3600, 3000, 3000))
    app_falso.entrar()
    html = app_falso.c.get("/server/app-34").text
    assert "Processos do portal" in html and "mais antigo que o RM.Host" not in html


def test_servidor_sem_portal_nao_tem_o_painel(app_falso):
    app_falso.entrar()
    assert "Processos do portal" not in app_falso.c.get("/server/app-34").text


def test_painel_e_ocorrencias_mostram(app_falso):
    app_falso.estado.coletas[0] = coleta(portal=leitura(), services=list(NO_AR))
    app_falso.entrar()
    assert "Portal com processo antigo" in app_falso.c.get("/").text
    assert "Portal com processo antigo" in app_falso.c.get("/ocorrencias").text


def test_admin_liga_e_desliga(app_falso):
    app_falso.entrar()
    assert 'name="portal_reciclar"' in app_falso.c.get("/admin").text
