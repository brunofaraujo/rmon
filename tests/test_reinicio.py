"""Servidor fora do NLB travado sem contato (app/reinicio.py).

O caso real e o .222 em 19/10: JobRunner esgotou a memoria as 10:31, o WinRM, o
RPC e o agente do Elastic pararam juntos e o servidor ficou esperando alguem.
"""
from __future__ import annotations

from types import SimpleNamespace

from app import db, incus, notify, reinicio

# O critico sem acao so sai depois de `crit_min` (testes proprios no fim):
# aqui ele vale na hora, para os testes olharem o resto da regra.
CFG = reinicio.settings_for({"reinicio": {"crit_min": 0}})
T0 = 1_760_000_000.0
VM = ("incus", "a VM vm-x pelo Incus")
FISICO = ("", "")


def es_mudo(ultimo=T0 - 30):
    return {"ok": True, "ts": ultimo}


def rodar(st, ciclos, es, via=VM, manut=False, inicio=T0, passo=60):
    """`ciclos` coletas sem contato seguidas; devolve as decisoes."""
    return [reinicio.avaliar("x", False, es if i == 0 else {"ok": True, "ts": None}, st,
                             CFG, inicio + i * passo, via, manut)
            for i in range(ciclos)]


def test_vm_travada_e_reiniciada_na_terceira_coleta():
    d = rodar({}, 3, es_mudo(), passo=120)
    assert d[0] is None and d[1] is None
    assert d[2]["action"] and d[2]["kind"] == "reset_unreachable"
    assert "vm-x pelo Incus" in d[2]["msg"] and "o Windows travou" in d[2]["msg"]


def test_fisico_travado_avisa_uma_vez_por_episodio():
    # o .222: sem canal fora do Windows
    st = {}
    crit = [x for x in rodar(st, 6, es_mudo(), via=FISICO, passo=120) if x]
    assert len(crit) == 1 and crit[0]["kind"] == "unreachable_crit" and not crit[0]["action"]
    assert "servidor físico" in crit[0]["msg"] and "console" in crit[0]["msg"]
    # voltou e travou de novo: novo episodio, novo aviso
    reinicio.avaliar("x", True, None, st, CFG, T0 + 3600, FISICO, False)
    d = rodar(st, 3, es_mudo(T0 + 3600), via=FISICO, inicio=T0 + 3660, passo=120)
    assert [x["kind"] for x in d if x] == ["unreachable_crit"]


def test_so_o_winrm_travado_nao_reinicia():
    st = {}
    for i in range(3):
        d = reinicio.avaliar("x", False, {"ok": True, "ts": T0 + i * 60 - 10}, st, CFG, T0 + i * 60, VM, False)
    assert d["kind"] == "unreachable_alive" and not d["action"]


def test_sem_elastic_nao_faz_nada_alem_do_down():
    st = {}
    for i in range(5):
        d = reinicio.avaliar("x", False, None, st, CFG, T0 + i * 60, VM, False)
    assert d is None


def test_manutencao_e_modo_off_nao_reiniciam():
    assert rodar({}, 4, es_mudo(), manut=True, passo=120)[-1] is None
    cfg = reinicio.settings_for({"reinicio": {"mode": "off"}})
    st = {}
    for i in range(4):
        d = reinicio.avaliar("x", False, es_mudo(), st, cfg, T0 + i * 120, VM, False)
    assert d is None


def test_modo_alerta_so_diz_o_que_faria():
    cfg = reinicio.settings_for({"reinicio": {"mode": "alert"}})
    st = {}
    for i in range(3):
        d = reinicio.avaliar("x", False, es_mudo() if i == 0 else {"ok": True}, st, cfg, T0 + i * 120, VM, False)
    assert d["kind"] == "would_reset" and not d["action"] and "Reiniciaria" in d["msg"]


def test_espera_o_boot_e_para_no_limite_do_dia():
    # reiniciado ha 1 min: espera o boot
    assert rodar({"resets": [T0 - 60]}, 3, es_mudo(T0 - 300))[-1] is None
    d = rodar({"resets": [T0 - 7200, T0 - 5400]}, 3, es_mudo(T0 - 300))[-1]
    assert d["kind"] == "unreachable_crit" and "2x em 24h" in d["msg"]


def test_canal():
    vm = SimpleNamespace(name="a", incus_vm="win2016")
    fisico = SimpleNamespace(name="b", incus_vm="")
    assert reinicio.canal(vm, {"incus_ssh": "rmon-reset@10.10.10.161"})[0] == "incus"
    assert reinicio.canal(vm, {}) == ("", "")
    assert reinicio.canal(fisico, {"incus_ssh": "x@y"}) == ("", "")


def test_run_cycle_reinicia_vm_fora_do_nlb_e_registra(monkeypatch):
    estado, alertas, enviadas, resets = {}, [], [], []
    monkeypatch.setattr(db, "get_config", lambda k, d=None: estado.get(k, d))
    monkeypatch.setattr(db, "set_config", lambda k, v: estado.__setitem__(k, v))
    monkeypatch.setattr(db, "record_alert", lambda *a: alertas.append(a))
    monkeypatch.setattr(db, "audit", lambda *a, **k: None)
    monkeypatch.setattr(notify, "enabled", lambda: True)
    monkeypatch.setattr(notify, "send", lambda t: enviadas.append(t))
    monkeypatch.setattr(incus, "reset", lambda cfg, vm: resets.append(vm) or (True, "ok"))
    vm = SimpleNamespace(name="jobs-vm", host="10.0.0.9", nlb=False, incus_vm="vm-jobs")
    fisico = SimpleNamespace(name="fin-sge-jobs-222", host="10.10.10.222", nlb=False, incus_vm="")
    no = SimpleNamespace(name="fin-sge-app-188", host="10.10.10.188", nlb=True, incus_vm="win2016")
    inv = SimpleNamespace(servers=[vm, fisico, no], winrm=None,
                          defaults={"nlb": {"incus_ssh": "rmon-reset@10.10.10.161"},
                                    "reinicio": {"crit_min": 0}})
    for i in range(3):
        es = {s.name: {"ok": True, "ts": T0 - 30 if i == 0 else None} for s in (vm, fisico)}
        reinicio.run_cycle(inv, {s.name: {"reachable": False} for s in inv.servers}, es, now=T0 + i * 120)
    assert resets == ["vm-jobs"]                   # o no do NLB nao e com este modulo
    por = {a[0]: a for a in alertas}
    assert por["jobs-vm"][1:3] == ("reinicio", "reset_unreachable") and "Reiniciado:" in por["jobs-vm"][3]
    assert por["fin-sge-jobs-222"][2] == "unreachable_crit"
    assert "fin-sge-app-188" not in por
    assert len(enviadas) == 2


# ------------------------------------------------------- dez/2026: menos alarme falso

def test_so_o_winrm_travado_fica_no_painel(monkeypatch):
    """Aviso "nao reiniciado" e informativo: registrado, mas nao vai ao Telegram."""
    estado, alertas, enviadas = {}, [], []
    monkeypatch.setattr(db, "get_config", lambda k, d=None: estado.get(k, d))
    monkeypatch.setattr(db, "set_config", lambda k, v: estado.__setitem__(k, v))
    monkeypatch.setattr(db, "record_alert", lambda *a: alertas.append(a))
    monkeypatch.setattr(db, "audit", lambda *a, **k: None)
    monkeypatch.setattr(notify, "enabled", lambda: True)
    monkeypatch.setattr(notify, "send", lambda t: enviadas.append(t))
    s = SimpleNamespace(name="fin-sge-db-60", host="10.10.10.60", nlb=False, incus_vm="")
    inv = SimpleNamespace(servers=[s], winrm=None, defaults={})
    for i in range(4):
        t = T0 + i * 60
        reinicio.run_cycle(inv, {s.name: {"reachable": False}}, {s.name: {"ok": True, "ts": t - 20}}, now=t)
    assert [a[2] for a in alertas] == ["unreachable_alive"]
    assert enviadas == []


def test_sql_respondendo_prova_que_o_windows_esta_de_pe():
    """O .60 em 12-14/12: Elastic sem dados ha 4 min, SQL Server respondendo: nao e travamento."""
    st = {}
    d = [reinicio.avaliar("x", False, {"ok": True, "ts": T0 - 30} if i == 0 else {"ok": True, "ts": None},
                          st, CFG, T0 + i * 120, FISICO, False, sql_vivo=True)
         for i in range(8)]
    assert [x["kind"] for x in d if x] == ["unreachable_alive"]
    assert "SQL Server" in [x for x in d if x][0]["msg"]
    st = {}
    d = [reinicio.avaliar("x", False, {"ok": True, "ts": T0 - 30} if i == 0 else {"ok": True, "ts": None},
                          st, CFG, T0 + i * 120, VM, False, sql_vivo=True)
         for i in range(8)]
    assert not any(x and x["action"] for x in d)          # nem reinicia


def test_critico_sem_acao_espera_o_reboot_terminar():
    """Reboot do Windows Update leva 2-5 min sem contato e sem Elastic: nao e "reinicie pelo console"."""
    cfg = reinicio.settings_for({})
    assert cfg["crit_min"] == 10
    st = {}
    d = [reinicio.avaliar("x", False, es_mudo() if i == 0 else {"ok": True, "ts": None},
                          st, cfg, T0 + i * 60, FISICO, False) for i in range(10)]
    # 9 min: ainda pode ser o reboot (so o registro "so o WinRM" do inicio)
    assert [x["kind"] for x in d if x] == ["unreachable_alive"]
    d = reinicio.avaliar("x", False, {"ok": True, "ts": None}, st, cfg, T0 + 10 * 60, FISICO, False)
    assert d["kind"] == "unreachable_crit"
    # e uma vez por episodio
    assert reinicio.avaliar("x", False, {"ok": True, "ts": None}, st, cfg, T0 + 11 * 60, FISICO, False) is None


def test_reset_da_vm_nao_espera_o_critico():
    """O reset pelo Incus e acao (provada no .190 em 11/12): continua na 3a coleta."""
    cfg = reinicio.settings_for({})
    st = {}
    d = [reinicio.avaliar("x", False, es_mudo() if i == 0 else {"ok": True, "ts": None},
                          st, cfg, T0 + i * 120, VM, False) for i in range(3)]
    assert d[2]["kind"] == "reset_unreachable" and d[2]["action"]
