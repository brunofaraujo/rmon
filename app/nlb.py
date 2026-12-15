"""Retirada e reingresso automaticos de nos do NLB (Network Load Balancing).

O NLB do Windows so enxerga a placa de rede: um terminal server que autentica o
RDP mas nao consegue criar a sessao (commit esgotado, RM.Host caido...) continua
"convergido" e segue recebendo usuarios, que tomam o erro do RemoteApp. Este
modulo olha a saude de APLICACAO de cada no, a partir da coleta normal do RMon,
e drena (`nlb.exe drainstop`) o no doente / reingressa (`nlb.exe start`) o no
recuperado.

Separacao de responsabilidades, para que a decisao seja testavel sem rede:

- `view()` resume uma coleta no que interessa ao NLB;
- `evaluate()` e PURA: recebe as vistas, o estado anterior e a configuracao e
  devolve as decisoes e o estado novo;
- `run_cycle()` e o adaptador: le/grava o estado no banco, executa a acao no host
  (so no modo `auto`), audita e notifica.

Ver docs/NLB.md.
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from typing import Any, Iterable

from . import incus

log =logging.getLogger("rmon.nlb")

# StatusCode da classe WMI MicrosoftNLB_Node (wlbsctrl.h).
STATUS = {
    1005: "parado",
    1006: "entrando no balanceamento",
    1007: "no balanceamento",
    1008: "no balanceamento",
    1009: "saindo (não aceita novos acessos)",
    1013: "suspenso",
}
# Recebendo (ou prestes a receber) trafego novo.
ATIVOS = frozenset({1006, 1007, 1008})
# Fora do balanceamento: nao recebe conexao nova.
FORA = frozenset({1005, 1009, 1013})

MODOS = ("off", "alert", "auto")

DEFAULTS: dict[str, Any] = {
    # off = nem avalia; alert = avalia, avisa e audita o que FARIA (padrao);
    # auto = drena e reingressa de verdade.
    "mode": "alert",
    # janela dos eventos de RDP contados no proprio host (1149 x 21/25)
    "window_min": 15,
    # Sinal 1 - autentica mas nao cria sessao: pelo menos `auth_min` logons RDP
    # autenticados (1149) e sessoes criadas/reconectadas (21/25) abaixo de
    # `session_ratio` x autenticacoes. Saudavel fica perto de 1:1.
    "auth_min": 5,
    "session_ratio": 0.4,
    # Sinal 2 - ninguem entra aqui enquanto os outros recebem gente: zero
    # sessoes no no, os pares com media >= `peer_users_min` usuarios e pelo
    # menos `peer_sess_min` sessoes novas na janela. Serve para o no que nao
    # registra o 1149.
    "peer_users_min": 3,
    "peer_sess_min": 8,
    # Sinal 3 - commit charge (RAM + pagefile) no teto.
    "commit_drain_pct": 95,
    # Sinal 4 (opcional, 0 = desligado) - drenar preventivamente quando um
    # RM.Host.JobRunner passar deste tamanho (GB de memoria privada).
    "drain_jobrunner_gb": 0,
    # Histerese: o no tem de estar doente sem interrupcao por este tempo antes
    # de ser drenado...
    "bad_after_min": 15,
    # ...e apto sem interrupcao por este tempo antes de reingressar.
    "rejoin_after_min": 10,
    # Depois de reiniciar ou reingressar, o no leva um tempo ate receber gente:
    # o sinal 2 (comparacao com os pares) fica desligado nesse intervalo.
    "grace_min": 30,
    # Reingresso: commit abaixo disto e Windows no ar ha pelo menos `min_uptime_min`.
    "commit_ok_pct": 85,
    "min_uptime_min": 10,
    # Seguranca. Restam, DEPOIS da drenagem, pelo menos `min_healthy_remaining`
    # nos ativos e saudaveis (piso absoluto 1) e `min_active_remaining` nos
    # ativos, saudaveis ou nao.
    "min_healthy_remaining": 1,
    "min_active_remaining": 2,
    # Uma drenagem automatica por cluster a cada `cooldown_min`.
    "cooldown_min": 30,
    # Mais que isso por no em 24 h e flapping: passa a so avisar.
    "max_drains_day": 2,
    # Acao que falhou (WinRM engasgado) so e repetida depois deste intervalo.
    "retry_min": 5,
    # No fora do NLB que nao volta sozinho (falta alguma condicao do
    # reingresso) por este tempo vira mensagem, uma por episodio. O .34 ficou
    # fora de 09/12 23:12 a 10/12 10:33 esperando o RM.Host.Service1 sem
    # ninguem saber. 0 = desligado.
    "out_blocked_min": 15,
    # No fora do NLB que o RMon NAO drenou (manutencao manual, reboot com
    # atualizacao...): reingressar sozinho quando estiver apto?
    "rejoin_unowned": False,
    # Nos que o RMon nunca toca (manutencao). Tambem pode ser ligado na tela.
    "hold": [],
    # No ATIVO no NLB que fica sem contato (WinRM) por `unreachable_cycles`
    # coletas seguidas e TAMBEM sem dados no Elastic ha `reset_elastic_mudo_sec`
    # (o Windows travou, nao so o WinRM) sai do NLB pelo hypervisor: a VM
    # (`incus_vm` no inventario) e reiniciada pelo Incus (app/incus.py), volta
    # fora do NLB (ClusterModeOnStart=0) e o reingresso normal a devolve.
    # Incidente do .188 em 16/10. Um vizinho do cluster NAO consegue drenar o
    # no no Server 2016 (docs/NLB.md). Sem VM (fisico), sem confirmacao do
    # Elastic ou passado `reset_max_day`: alerta critico, sem acao. Nao passa
    # pelo cooldown nem pelo flapping da drenagem, so pelo piso do cluster.
    "unreachable_drain": True,
    "unreachable_cycles": 3,
    "reset_elastic_mudo_sec": 180,
    "reset_max_day": 2,
    # Critico SEM acao (fisico, sem Elastic, limite de resets) so depois de
    # tantos min sem contato: o reboot do Windows Update leva 2-5 min sem WinRM
    # nem Elastic e nao e "reinicie pelo console" (.34 em 11-14/12/2026). O
    # reset pelo Incus nao espera. 0 = na hora.
    "crit_unreachable_min": 10,
    # Canal SSH para o comando forcado do hypervisor (usuario@host).
    # Vazio = sem reset, so o alerta.
    "incus_ssh": "",
    "incus_key": "/opt/rmon/config/incus-reset/id_ed25519",
    "incus_known_hosts": "/opt/rmon/config/incus-reset/known_hosts",
}

# Uma avaliacao por vez: o ciclo de coleta e os botoes da tela mexem no mesmo estado.
_LOCK = threading.Lock()
STATE_KEY = "nlb_state"


def settings_for(defaults: dict[str, Any] | None) -> dict[str, Any]:
    """Config efetiva (defaults.nlb do servers.yaml sobre DEFAULTS), saneada."""
    cfg = {**DEFAULTS, **(((defaults or {}).get("nlb")) or {})}
    if cfg.get("mode") not in MODOS:
        cfg["mode"] = "alert"
    # nunca deixar o cluster sem nenhum no saudavel, nem por configuracao
    cfg["min_healthy_remaining"] = max(1, int(cfg.get("min_healthy_remaining") or 1))
    cfg["min_active_remaining"] = max(1, int(cfg.get("min_active_remaining") or 1))
    cfg["unreachable_cycles"] = max(1, int(cfg.get("unreachable_cycles") or 1))
    cfg["reset_elastic_mudo_sec"] = max(60, int(cfg.get("reset_elastic_mudo_sec") or 60))
    cfg["reset_max_day"] = max(0, int(cfg.get("reset_max_day") or 0))
    try:
        cfg["crit_unreachable_min"] = max(0.0, float(cfg.get("crit_unreachable_min") or 0))
    except (TypeError, ValueError):
        cfg["crit_unreachable_min"] = float(DEFAULTS["crit_unreachable_min"])
    cfg["hold"] = [str(x) for x in (cfg.get("hold") or [])]
    return cfg


def status_label(code: Any) -> str:
    if code is None:
        return "desconhecido"
    return STATUS.get(int(code), f"código {code}")


# ---------------------------------------------------------------- vistas

def _rm_ok(services: Iterable[dict] | None, generators: Iterable[str]) -> tuple[bool, list[str]]:
    """Todos os RM.Host.Service* (os que atendem o RM.exe) estao Running?"""
    import fnmatch
    gens = list(generators) or ["RM.Host.Service*"]
    alvo = [s for s in (services or [])
            if any(fnmatch.fnmatch(str(s.get("name") or ""), g) for g in gens)]
    parados = [str(s.get("name")) for s in alvo if (s.get("status") or "") != "Running"]
    return (bool(alvo) and not parados), parados


def _maior_jobrunner(jr: Any) -> dict[str, Any]:
    """Maior JobRunner da medicao `jobrunners` da coleta ({"gb", "pid"} ou {})."""
    top = jr.get("top") if isinstance(jr, dict) else None
    procs = top if isinstance(top, list) else [top] if isinstance(top, dict) else []
    melhor: dict[str, Any] = {}
    for p in procs:
        if not isinstance(p, dict) or p.get("private_mb") is None:
            continue
        try:
            gb = round(float(p["private_mb"]) / 1024, 2)
        except (TypeError, ValueError):
            continue
        if gb > melhor.get("gb", -1):
            melhor = {"gb": gb, "pid": p.get("pid")}
    return melhor


def view(name: str, host: str, r: dict, now: float,
         generators: Iterable[str] = ("RM.Host.Service*",), incus_vm: str = "",
         es: dict | None = None) -> dict[str, Any]:
    """O que uma coleta diz sobre o no, do ponto de vista do NLB.

    `es`: o batimento do no no Elastic neste ciclo, {"ok": a consulta
    respondeu, "ts": ultima metrica (epoch) ou None se nada em 15 min}; None
    quando o Elastic esta desligado.
    """
    n = r.get("nlb") if isinstance(r.get("nlb"), dict) else {}
    maior = _maior_jobrunner(r.get("jobrunners"))
    ok, parados = _rm_ok(r.get("services"), generators)
    uptime = r.get("uptime_sec")
    return {
        "name": name,
        "host": host,
        "reachable": bool(r.get("reachable")),
        "error": (r.get("error") or "")[:160],
        "status": n.get("status"),
        "cluster": n.get("cluster"),
        "host_id": n.get("host_id"),
        "nlb_error": n.get("error"),
        "auth": n.get("auth"),
        "sess": n.get("sess"),
        # de onde veio cada contagem e as duas leituras, quando o Elastic
        # esta ligado (scheduler.aplicar_rdp)
        "fonte": n.get("fonte") if isinstance(n.get("fonte"), dict) else {},
        "auth_winrm": n.get("auth_winrm"),
        "sess_winrm": n.get("sess_winrm"),
        "auth_elastic": n.get("auth_elastic"),
        "sess_elastic": n.get("sess_elastic"),
        "users": r.get("users_count"),
        "commit": r.get("commit_pct"),
        "rm_ok": ok,
        "rm_down": parados,
        "uptime_min": (float(uptime) / 60) if uptime is not None else None,
        "boot_ts": (now - float(uptime)) if uptime is not None else None,
        "jobrunner_gb": maior.get("gb"),
        "jobrunner_pid": maior.get("pid"),
        "incus_vm": incus_vm,
        "es": es,
    }


# ---------------------------------------------------------------- sinais

def _peers(v: dict, vistas: list[dict]) -> list[dict]:
    """Os outros nos do mesmo cluster, alcancaveis e ativos no NLB."""
    return [p for p in vistas if p is not v and p["name"] != v["name"]
            and p.get("cluster") == v.get("cluster")
            and p["reachable"] and p.get("status") in ATIVOS]


def sick_reasons(v: dict, vistas: list[dict], cfg: dict, st: dict | None = None,
                 now: float | None = None) -> list[str]:
    """Motivos pelos quais o no, ativo no NLB, nao deveria receber usuario AGORA.

    So julga no alcancavel e ativo: no fora do NLB naturalmente nao cria sessao,
    e no sem WinRM nao tem leitura nenhuma para julgar.
    """
    if not v["reachable"] or v.get("status") not in ATIVOS:
        return []
    motivos: list[str] = []
    jan = cfg["window_min"]
    auth, sess = v.get("auth"), v.get("sess")
    if auth is not None and sess is not None and auth >= cfg["auth_min"] \
            and sess < auth * float(cfg["session_ratio"]):
        motivos.append(f"aceita o login mas não abre a sessão: {auth} login(s) aceito(s) e só "
                       f"{sess} sessão(ões) aberta(s) em {jan} min")

    # Sinal 2: comparacao com os pares, fora da caréncia de quem acabou de entrar.
    carencia = cfg["grace_min"] * 60
    recem = False
    if v.get("uptime_min") is not None and v["uptime_min"] * 60 < carencia:
        recem = True
    if st and st.get("joined_at") and now is not None and now - st["joined_at"] < carencia:
        recem = True
    pares = _peers(v, vistas)
    if not recem and pares and v.get("users") == 0 and (sess or 0) == 0:
        media = sum((p.get("users") or 0) for p in pares) / len(pares)
        novas = sum((p.get("sess") or 0) for p in pares)
        if media >= cfg["peer_users_min"] and novas >= cfg["peer_sess_min"]:
            motivos.append(f"nenhum usuário aqui, enquanto os outros servidores têm em média "
                           f"{media:.0f} usuário(s) e abriram {novas} sessão(ões) em {jan} min")

    if not v["rm_ok"]:
        motivos.append("RM.Host fora do ar: " + (", ".join(v["rm_down"]) or "nenhum encontrado"))
    commit = v.get("commit")
    if commit is not None and commit >= cfg["commit_drain_pct"]:
        motivos.append(f"memória reservada em {commit}% do limite (RAM + arquivo de paginação)")
    gb = float(cfg.get("drain_jobrunner_gb") or 0)
    if gb and (v.get("jobrunner_gb") or 0) >= gb:
        motivos.append(f"RM.Host.JobRunner (PID {v.get('jobrunner_pid')}) com "
                       f"{v['jobrunner_gb']} GB")
    return motivos


def rejoin_gaps(v: dict, st: dict, cfg: dict, cluster_vazio: bool = False) -> list[str]:
    """O que ainda falta para o no fora do NLB voltar (lista vazia = apto).

    `cluster_vazio`: nenhum no do cluster esta ativo (queda de energia, os tres
    subiram parados). Ai esperar o Windows assentar deixa o servico inteiro
    fora do ar: basta o RM.Host no ar e o commit normal.
    """
    falta: list[str] = []
    if not v["reachable"]:
        return ["sem contato (WinRM)"]
    if not v["rm_ok"]:
        falta.append("RM.Host fora do ar: " + (", ".join(v["rm_down"]) or "nenhum encontrado"))
    commit = v.get("commit")
    if commit is None or commit >= cfg["commit_ok_pct"]:
        falta.append(f"memória reservada em {commit}% (precisa ficar abaixo de {cfg['commit_ok_pct']}%)")
    up = v.get("uptime_min")
    if not cluster_vazio and (up is None or up < cfg["min_uptime_min"]):
        falta.append(f"ligado há menos de {cfg['min_uptime_min']} min")
    # Quem o RMon drenou por DOENCA tem de PROVAR que mudou: ou reiniciou
    # depois da drenagem, ou criou sessao de novo (RDP direto pelo IP, de
    # teste). Sem isso, o no que nao criava sessao voltaria ao balanceamento
    # igual. Quem saiu por falta de contato (reset pelo hypervisor) prova o
    # bastante voltando a responder com o RM.Host no ar.
    if st.get("owned") and st.get("drained_at") and st.get("drain_reason") not in ("unreachable", "reset"):
        reiniciou = v.get("boot_ts") is not None and v["boot_ts"] > st["drained_at"]
        if not reiniciou and not (v.get("sess") or 0):
            falta.append("não reiniciou nem abriu sessão nova desde que saiu do balanceamento")
    return falta


# ---------------------------------------------------------------- decisao

def _duracao(seg: float) -> str:
    m = int(seg // 60)
    return f"{m} min" if m < 60 else f"{m // 60}h{m % 60:02d}"


def _note(st: dict, cat: str, val: str) -> bool:
    """Marca a situacao corrente do no numa categoria; True se ela e NOVA.

    As categorias sao independentes ("sick", "out", "rejoin", "nlb", "fail")
    para que duas situacoes simultaneas nao se revezem na mesma marca - o que
    faria cada uma parecer nova a cada ciclo e repetir a mensagem.
    """
    notas = st.setdefault("notes", {})
    if notas.get(cat) == val:
        return False
    notas[cat] = val
    return True


def _clear(st: dict, *cats: str) -> None:
    notas = st.setdefault("notes", {})
    for c in cats:
        notas.pop(c, None)


def _decision(v: dict, kind: str, msg: str, action: str | None = None,
              new: bool = True) -> dict:
    return {"server": v["name"], "host": v["host"], "cluster": v.get("cluster"),
            "kind": kind, "action": action, "msg": msg, "notify": new}


def _floor(v: dict, vistas: list[dict], saude: dict[str, bool],
           retirados: set[str]) -> tuple[list[dict], list[dict]]:
    """(ativos, saudaveis) que SOBRAM no cluster de `v` se ele sair."""
    cl = v.get("cluster")
    ativos = [p for p in vistas if p["name"] != v["name"] and p.get("cluster") == cl
              and p["name"] not in retirados and p["reachable"] and p.get("status") in ATIVOS]
    return ativos, [p for p in ativos if saude.get(p["name"])]


# Folga entre a ultima metrica do Elastic e a 1a coleta sem contato: o WinRM pode
# ter morrido um ciclo antes de o RMon perceber, e o agente manda a cada ~10 s.
ES_FOLGA_S = 600


def elastic_confirma(v: dict, st: dict, cfg: dict, now: float) -> tuple[str, str]:
    """O Elastic confirma que o Windows do no mudo parou? ("mudo"|"vivo"|"sem_leitura", texto).

    So "mudo" autoriza o reset: consulta respondida, o host ja mandou dados
    antes (nome certo no Elastic, agente instalado) e nada chega ha
    `reset_elastic_mudo_sec`. Relogio do host adiantado conta como vivo.
    """
    es = v.get("es") or {}
    if not es.get("ok"):
        return "sem_leitura", "Elastic desligado ou sem resposta"
    ultimo = es.get("ts") or st.get("es_last")
    if not ultimo:
        return "sem_leitura", "o Elastic nunca recebeu dados deste host"
    # o agente tem de estar mandando dados quando o WinRM caiu: agente parado ha
    # dias nao prova que o Windows travou agora
    desde = st.get("mudo_desde")
    if desde and float(ultimo) < float(desde) - ES_FOLGA_S:
        return "sem_leitura", (f"o Elastic já não recebia dados deste host "
                               f"{int((float(desde) - float(ultimo)) // 60)}min antes da falta de contato")
    idade = now - float(ultimo)
    if idade < cfg["reset_elastic_mudo_sec"]:
        return "vivo", f"último dado há {max(0, int(idade))}s"
    return "mudo", f"nada há {int(idade // 60)}min"


def evaluate(vistas: list[dict], state: dict, cfg: dict, now: float,
             hold: Iterable[str] = ()) -> tuple[list[dict], dict]:
    """Decide o que fazer com cada no. Funcao pura.

    Devolve (decisoes, estado_novo). Decisao com `action` ("drain"/"rejoin") e
    para executar - so aparece no modo auto; no modo alert a mesma situacao vira
    `kind` "would_drain"/"would_rejoin", sem acao. `notify` diz se a situacao e
    nova (transicao) e merece mensagem; as repetidas so atualizam o estado.
    """
    st_all = copy.deepcopy(state or {})
    nodes: dict = st_all.setdefault("nodes", {})
    clusters: dict = st_all.setdefault("clusters", {})
    if cfg.get("mode") == "off":
        return [], st_all
    hold_cfg = set(hold) | set(cfg.get("hold") or [])
    auto = cfg.get("mode") == "auto"
    bad_after = cfg["bad_after_min"] * 60
    rejoin_after = cfg["rejoin_after_min"] * 60
    retry = cfg["retry_min"] * 60
    decisoes: list[dict] = []

    doentes: list[tuple[dict, list[str]]] = []
    mudos: list[dict] = []
    aptos: list[dict] = []
    saude: dict[str, bool] = {}
    # clusters com algum no ativo e alcancavel: sem nenhum, o reingresso nao espera
    com_ativo = {v.get("cluster") for v in vistas
                 if v["reachable"] and v.get("status") in ATIVOS}

    def em_hold(nome: str) -> bool:
        return bool(nodes[nome].get("hold")) or nome in hold_cfg

    for v in vistas:
        st = nodes.setdefault(v["name"], {})
        st["drains"] = [t for t in (st.get("drains") or []) if now - t < 86400]
        if v.get("status") is not None:
            st["last_status"] = v["status"]
        if v.get("cluster"):
            st["cluster"] = v["cluster"]
        if v.get("host_id") is not None:
            st["host_id"] = v["host_id"]
        es = v.get("es") or {}
        if es.get("ts"):
            st["es_last"] = max(float(es["ts"]), float(st.get("es_last") or 0))

        if not v["reachable"]:
            st["good_since"] = None
            st["unreach"] = int(st.get("unreach") or 0) + 1
            if st["unreach"] == 1:
                st["mudo_desde"] = now
            if cfg.get("unreachable_drain"):
                # ainda no NLB (pelo que se sabia) e mudo ha coletas suficientes
                if st["unreach"] >= cfg["unreachable_cycles"] and st.get("last_status") in ATIVOS:
                    mudos.append(v)
                continue
            if st.get("bad_since") and st.get("last_status") in ATIVOS:
                # Doente e agora sem WinRM: e o pior caso (commit esgotado) e o
                # RMon nao tem como drenar. Mantem bad_since: quando o WinRM
                # voltar e ele ainda estiver doente, a drenagem sai na hora.
                if _note(st, "sick", "unreachable"):
                    decisoes.append(_decision(
                        v, "unreachable_sick",
                        "servidor com problema e sem contato (WinRM): o RMon não consegue tirá-lo do "
                        "balanceamento. Tire pelo console (nlb.exe drainstop) ou reinicie o servidor."))
            continue
        st["unreach"] = 0
        _clear(st, "unreach")

        status = v.get("status")
        if status is None:
            if v.get("nlb_error") and _note(st, "nlb", "error"):
                decisoes.append(_decision(v, "nlb_error",
                                          f"não deu para ler o estado do NLB: {v['nlb_error']}"))
            continue
        _clear(st, "nlb")

        if status in ATIVOS:
            st["good_since"] = None
            st["rejoin_gaps"] = []
            st["fora_desde"] = None
            _clear(st, "out", "rejoin", "preso")
            if st.get("owned"):
                # voltou ao NLB por fora (alguem deu start na mao)
                st["owned"] = False
                st["drained_at"] = None
                st["drain_reason"] = None
            motivos = sick_reasons(v, vistas, cfg, st, now)
            saude[v["name"]] = not motivos
            if motivos:
                st["bad_since"] = st.get("bad_since") or now
                st["bad_reasons"] = motivos
                if now - st["bad_since"] >= bad_after:
                    doentes.append((v, motivos))
            else:
                if (st.get("notes") or {}).get("sick") not in (None, "drained"):
                    decisoes.append(_decision(v, "recovered",
                                              "voltou a ficar saudável sem sair do NLB"))
                st["bad_since"] = None
                st["bad_reasons"] = []
                _clear(st, "sick")
            continue

        # fora do balanceamento (parado, drenando, suspenso)
        st["bad_since"] = None
        st["bad_reasons"] = []
        saude[v["name"]] = False
        if em_hold(v["name"]):
            st["good_since"] = None
            st["fora_desde"] = None      # em manutencao, fora e de proposito
            continue
        vazio = v.get("cluster") not in com_ativo
        falta = rejoin_gaps(v, st, cfg, cluster_vazio=vazio)
        st["rejoin_gaps"] = falta
        st["fora_desde"] = st.get("fora_desde") or now
        preso_s = float(cfg.get("out_blocked_min") or 0) * 60
        if falta and preso_s and now - st["fora_desde"] >= preso_s and _note(st, "preso", "sim"):
            decisoes.append(_decision(
                v, "out_blocked",
                f"fora do balanceamento ({status_label(status)}) há {_duracao(now - st['fora_desde'])} "
                "e não volta sozinho. Falta: " + "; ".join(falta)))
        dono = bool(st.get("owned"))
        if not dono and not cfg.get("rejoin_unowned") and _note(st, "out", "unowned"):
            decisoes.append(_decision(
                v, "out_unowned",
                f"fora do balanceamento ({status_label(status)}) sem ter sido retirado pelo RMon: "
                "devolva pela tela Balanceamento ou no console (nlb.exe start)"
                + ("" if falta else ". Ele já está pronto para voltar")))
        if falta:
            st["good_since"] = None
            _clear(st, "rejoin")
            continue
        st["good_since"] = st.get("good_since") or now
        if (now - st["good_since"] >= rejoin_after or vazio) and (dono or cfg.get("rejoin_unowned")):
            aptos.append(v)

    retirados: set[str] = set()
    agiu: set[str] = set()

    # ---- sem contato: a VM e reiniciada pelo hypervisor, o mudo mais antigo
    # primeiro. So com o Elastic confirmando que o Windows parou (o WinRM
    # sozinho engasga) e respeitando o piso do cluster: no sem contato nao
    # conta como ativo, entao com dois mudos ao mesmo tempo nenhum e tocado
    # (pode ser a rede do proprio RMon).
    mudos.sort(key=lambda x: -nodes[x["name"]]["unreach"])
    for v in mudos:
        st = nodes[v["name"]]
        if em_hold(v["name"]):
            continue
        vv = {**v, "cluster": st.get("cluster")}
        cl = vv["cluster"] or "-"
        resumo = f"sem contato (WinRM) há {st['unreach']} coletas seguidas e ainda no balanceamento"
        ativos, saudaveis = _floor(vv, vistas, saude, retirados)
        if len(saudaveis) < cfg["min_healthy_remaining"] or len(ativos) < cfg["min_active_remaining"]:
            if _note(st, "unreach", f"floor:{len(ativos)}:{len(saudaveis)}"):
                decisoes.append(_decision(
                    vv, "blocked",
                    f"{resumo}, mas tirá-lo deixaria só {len(ativos)} servidor(es) no balanceamento, "
                    f"{len(saudaveis)} saudável(is) (mínimo: {cfg['min_active_remaining']} e "
                    f"{cfg['min_healthy_remaining']}): continua no balanceamento"))
            continue
        es, es_txt = elastic_confirma(v, st, cfg, now)
        if es == "vivo":
            # o Windows segue mandando metricas: e o WinRM que travou. Fica no
            # painel e nas ocorrencias; o "sem contato" do scheduler e a mensagem.
            if _note(st, "unreach", "vivo"):
                decisoes.append(_decision(
                    vv, "unreachable_alive",
                    f"{resumo}, mas o Elastic ainda recebe dados dele ({es_txt}): o Windows "
                    "está de pé e só o WinRM travou. Não reiniciado; se os usuários reclamarem, "
                    "reinicie pelo console", new=False))
            continue
        st["resets"] = [t for t in (st.get("resets") or []) if now - t < 86400]
        vm = v.get("incus_vm") or ""
        impede = None
        if es != "mudo":
            impede = ("sem_es", f"sem a confirmação do Elastic ({es_txt}) o RMon não reinicia")
        elif not vm or not incus.configurado(cfg):
            impede = ("sem_vm", f"Elastic também sem dados ({es_txt}) e o RMon não tem como "
                                "reiniciá-lo (servidor físico, sem hypervisor configurado)")
        elif len(st["resets"]) >= cfg["reset_max_day"]:
            impede = ("flapping", f"Elastic sem dados ({es_txt}), mas o RMon já reiniciou a VM "
                                  f"{len(st['resets'])}x em 24h: só aviso")
        if impede:
            if now - float(st.get("mudo_desde") or now) < cfg["crit_unreachable_min"] * 60:
                continue          # ainda pode ser o reboot do Windows Update
            if _note(st, "unreach", "crit:" + impede[0]):
                decisoes.append(_decision(
                    vv, "unreachable_crit",
                    f"{resumo}: {impede[1]}. Reinicie pelo console/iLO/hypervisor - ele segue "
                    "recebendo usuários"))
            continue
        retirados.add(v["name"])
        msg = (f"{resumo}; Elastic sem dados ({es_txt}): reinicia a VM {vm} pelo Incus. "
               "Ela volta fora do balanceamento e o RMon a devolve quando estiver pronta")
        if auto:
            agiu.add(cl)
            if st.get("last_try") and now - st["last_try"] < retry:
                continue
            decisoes.append({**_decision(vv, "reset_unreachable", msg, action="reset",
                                         new=_note(st, "unreach", "resetting")), "vm": vm})
        elif _note(st, "unreach", "would"):
            decisoes.append(_decision(vv, "would_reset", "[modo alerta] " + msg.replace(
                "reinicia a VM", "reiniciaria a VM")))

    # ---- drenagem: o doente mais antigo primeiro. No modo auto sai no maximo
    # uma por cluster por ciclo; no modo alerta a simulacao continua, contando
    # os ja "drenados" para mostrar o que o piso faria com o segundo doente.
    doentes.sort(key=lambda x: nodes[x[0]["name"]]["bad_since"])
    for v, motivos in doentes:
        st = nodes[v["name"]]
        cl = v.get("cluster") or "-"
        cst = clusters.setdefault(cl, {})
        resumo = "; ".join(motivos)
        if em_hold(v["name"]):
            if _note(st, "sick", "hold"):
                decisoes.append(_decision(v, "blocked", f"com problema, mas em manutenção: {resumo}"))
            continue
        if auto and cl in agiu:
            continue
        if len(st["drains"]) >= cfg["max_drains_day"]:
            if _note(st, "sick", "flapping"):
                decisoes.append(_decision(
                    v, "blocked",
                    f"com problema, mas já saiu do balanceamento {len(st['drains'])}x em 24h "
                    f"(instável): só aviso. Motivo: {resumo}"))
            continue
        ativos, saudaveis = _floor(v, vistas, saude, retirados)
        if len(saudaveis) < cfg["min_healthy_remaining"] or len(ativos) < cfg["min_active_remaining"]:
            if _note(st, "sick", f"floor:{len(ativos)}:{len(saudaveis)}"):
                decisoes.append(_decision(
                    v, "blocked",
                    f"com problema, mas tirá-lo deixaria só {len(ativos)} servidor(es) no "
                    f"balanceamento, {len(saudaveis)} saudável(is) (mínimo: {cfg['min_active_remaining']} e "
                    f"{cfg['min_healthy_remaining']}): continua. Motivo: {resumo}"))
            continue
        if auto:
            ultimo = cst.get("last_auto") or 0
            if now - ultimo < cfg["cooldown_min"] * 60:
                if _note(st, "sick", "cooldown"):
                    decisoes.append(_decision(
                        v, "blocked",
                        f"com problema, mas outro servidor deste grupo saiu do balanceamento há "
                        f"{int((now - ultimo) / 60)} min (intervalo mínimo: {cfg['cooldown_min']} min). "
                        f"Motivo: {resumo}"))
                continue
            agiu.add(cl)
            if st.get("last_try") and now - st["last_try"] < retry:
                continue
            retirados.add(v["name"])
            decisoes.append(_decision(v, "drain", resumo, action="drain",
                                      new=_note(st, "sick", "draining")))
        else:
            retirados.add(v["name"])
            if _note(st, "sick", "would_drain"):
                decisoes.append(_decision(
                    v, "would_drain",
                    f"[modo alerta] tiraria do balanceamento agora (sobram {len(ativos)} servidor(es), "
                    f"{len(saudaveis)} saudável(is)): {resumo}"))

    # ---- reingresso: um por cluster por ciclo
    voltando: set[str] = set()
    for v in aptos:
        st = nodes[v["name"]]
        cl = v.get("cluster") or "-"
        if cl in voltando:
            continue
        voltando.add(cl)
        if auto:
            if st.get("last_try") and now - st["last_try"] < retry:
                continue
            decisoes.append(_decision(v, "rejoin", "RM.Host no ar e memória normal",
                                      action="rejoin", new=_note(st, "rejoin", "rejoining")))
        elif _note(st, "rejoin", "would"):
            decisoes.append(_decision(
                v, "would_rejoin",
                "[modo alerta] devolveria ao balanceamento agora: RM.Host no ar, memória normal, "
                f"pronto há {int((now - st['good_since']) / 60)} min"))
    return decisoes, st_all


def apply_result(state: dict, d: dict, ok: bool, now: float,
                 detail: str = "") -> tuple[dict, bool]:
    """Registra no estado o resultado de uma acao executada.

    Devolve (estado, falha_nova): a falha so e notificada na primeira vez - a
    acao e repetida a cada `retry_min` enquanto o no seguir doente, e o canal
    nao precisa de uma mensagem igual a cada tentativa.
    """
    st_all = copy.deepcopy(state)
    st = st_all.setdefault("nodes", {}).setdefault(d["server"], {})
    st["last_action"] = {"action": d["action"], "ok": ok, "ts": now, "detail": detail[:300],
                         "by": d.get("by") or "rmon"}
    if not ok:
        st["last_try"] = now
        return st_all, _note(st, "fail", d["action"])
    st["last_try"] = None
    _clear(st, "fail")
    if d["action"] == "drain":
        st["owned"] = True
        st["drained_at"] = now
        st["drain_reason"] = "sick"
        st["drains"] = (st.get("drains") or []) + [now]
        _note(st, "sick", "drained")
        if d.get("cluster") and not d.get("by"):
            st_all.setdefault("clusters", {}).setdefault(d["cluster"], {})["last_auto"] = now
    elif d["action"] == "reset":
        # nao entra na conta do flapping nem do cooldown da drenagem: tem o
        # proprio limite (reset_max_day). A VM sobe parada (ClusterModeOnStart=0)
        # e o RMon e dono da volta.
        st["owned"] = True
        st["drained_at"] = now
        st["drain_reason"] = "reset"
        st["resets"] = (st.get("resets") or []) + [now]
        st["last_status"] = 1005     # o proprio no nao e lido ate voltar do boot
        _note(st, "unreach", "reset")
    elif d["action"] == "rejoin":
        st["owned"] = False
        st["drained_at"] = None
        st["drain_reason"] = None
        st["good_since"] = None
        st["joined_at"] = now
        _clear(st, "out", "rejoin", "sick")
    return st_all, False


def floor_ok(vistas: list[dict], alvo: str, cfg: dict) -> tuple[bool, str]:
    """A drenagem MANUAL de `alvo` respeita o piso? (mesma regra da automatica)"""
    v = next((x for x in vistas if x["name"] == alvo), None)
    if v is None:
        return False, "servidor desconhecido"
    cl = v.get("cluster")
    ativos = [p for p in vistas if p["name"] != alvo and p.get("cluster") == cl
              and p["reachable"] and p.get("status") in ATIVOS]
    saudaveis = [p for p in ativos if not sick_reasons(p, vistas, cfg)]
    if len(saudaveis) < cfg["min_healthy_remaining"] or len(ativos) < cfg["min_active_remaining"]:
        return False, (f"sobrariam só {len(ativos)} servidor(es) no balanceamento e "
                       f"{len(saudaveis)} saudável(is) (mínimo: {cfg['min_active_remaining']} e "
                       f"{cfg['min_healthy_remaining']})")
    return True, ""


# ---------------------------------------------------------------- adaptador

ICON = {"drain": "\U0001F500", "reset_unreachable": "\U0001F504", "rejoin": "✅",
        "would_drain": "\U0001F7E0", "would_reset": "\U0001F7E0",
        "unreachable_crit": "\U0001F534", "unreachable_alive": "⚠️",
        "would_rejoin": "\U0001F7E2", "blocked": "⛔", "unreachable_sick": "\U0001F534",
        "out_unowned": "⚠️", "out_blocked": "\U0001F534", "recovered": "\U0001F7E2", "nlb_error": "⚠️",
        "failed": "❌"}


# Nome de cada acao do NLB na tela e nas mensagens
ACAO_LABEL = {"drain": "retirada do balanceamento", "rejoin": "volta ao balanceamento",
              "reset": "reinício da VM"}


def _message(d: dict) -> str:
    from . import nomes
    cl = f" [{d['cluster']}]" if d.get("cluster") else ""
    return (f"{ICON.get(d['kind'], '')} Balanceamento{cl} — {nomes.titulo(d['server'])} "
            f"({d['host']}): {d['msg']}")


def load_state() -> dict:
    from . import db
    return db.get_config(STATE_KEY, {}) or {}


def save_state(state: dict) -> None:
    from . import db
    db.set_config(STATE_KEY, state)


def nlb_servers(inv) -> list:
    return [s for s in inv.servers if getattr(s, "nlb", False)]


def views_from(inv, coletas: dict[str, dict], now: float,
               es: dict[str, dict] | None = None) -> list[dict]:
    from .collector import broker_settings
    gens = broker_settings(inv.defaults).get("generators") or ["RM.Host.Service*"]
    return [view(s.name, s.host, coletas.get(s.name) or {"reachable": False}, now, gens,
                 getattr(s, "incus_vm", "") or "", (es or {}).get(s.name))
            for s in nlb_servers(inv)]


def _record(d: dict, ok: bool | None = None) -> None:
    """Alerta + auditoria + mensagem de uma decisao."""
    from . import db, notify
    kind = d["kind"] if ok is not False else "failed"
    db.record_alert(d["server"], "nlb", kind, d["msg"])
    db.audit(d.get("by") or "rmon-nlb", f"nlb_{kind}", f"{d['server']}: {d['msg']}"[:900])
    if d.get("notify") and notify.enabled():
        notify.send(_message({**d, "kind": kind}))


def execute(server, wc, action: str) -> tuple[bool, str]:
    from .collector import nlb_action
    return nlb_action(server, wc, action)


def checar_incus(inv, cfg: dict, state: dict, now: float) -> None:
    """Confere de hora em hora (10 min se falhou) o canal com o hypervisor.

    So leitura (`listar`); o resultado vai para state["incus"] e a tela /nlb.
    A primeira falha e a volta viram mensagem: canal quebrado tem de aparecer
    antes do dia em que o reset for preciso.
    """
    vms = {s.name: s.incus_vm for s in nlb_servers(inv) if getattr(s, "incus_vm", "")}
    if not incus.configurado(cfg) or not vms:
        state.pop("incus", None)
        return
    antes = state.get("incus") or {}
    if not incus.devido(antes, now):
        return
    r = incus.checar(cfg, vms)
    state["incus"] = {**r, "ts": now, "destino": cfg["incus_ssh"]}
    if bool(antes.get("ok")) != r["ok"]:
        from . import db, notify
        txt = ("canal com o hypervisor OK: " if r["ok"] else
               "canal com o hypervisor FALHOU (servidor travado sem contato não será reiniciado): ")
        db.audit("rmon-nlb", "nlb_incus_" + ("ok" if r["ok"] else "falhou"),
                 (txt + r["detail"])[:900])
        if notify.enabled():
            notify.send(("\U0001F7E2 " if r["ok"] else "⚠️ ") + "Balanceamento — " + txt + r["detail"][:300])


def run_cycle(inv, coletas: dict[str, dict], now: float | None = None,
              hold: Iterable[str] = (), es: dict[str, dict] | None = None) -> list[dict]:
    """Chamado ao fim de cada poll_all, com as coletas que acabaram de chegar.

    `hold` sao os hosts em janela de manutencao (app/manutencao.py): quem esta
    mexendo no servidor nao quer a automacao drenando ou reingressando o no.
    `es`: batimento de cada no no Elastic ({servidor: {"ok", "ts"}}), a
    confirmacao exigida para reiniciar no sem contato.
    """
    cfg = settings_for(inv.defaults)
    servidores = {s.name: s for s in nlb_servers(inv)}
    if cfg["mode"] == "off" or not servidores:
        return []
    now = time.time() if now is None else now
    with _LOCK:
        state = load_state()
        vistas = views_from(inv, coletas, now, es)
        decisoes, state = evaluate(vistas, state, cfg, now, hold)
        for d in decisoes:
            if d.get("action"):
                if d["action"] == "reset":
                    ok, detalhe = incus.reset(cfg, d["vm"])
                else:
                    ok, detalhe = execute(servidores[d["server"]], inv.winrm, d["action"])
                state, falha_nova = apply_result(state, d, ok, now, detalhe)
                if not ok:
                    d = {**d, "msg": f"{ACAO_LABEL.get(d['action'], d['action'])} FALHOU: {detalhe[:200]}"}
                elif d["action"] == "reset":
                    d = {**d, "msg": d["msg"].replace("reinicia a VM", "VM reiniciada")
                         + (f" ({detalhe[:120]})" if detalhe else "")}
                elif d["action"] == "drain":
                    d = {**d, "msg": "retirado do balanceamento (nlb.exe drainstop): "
                         + d["msg"].split(": ", 1)[-1]}
                else:
                    d = {**d, "msg": "devolvido ao balanceamento (nlb.exe start)"}
                d["notify"] = ok or falha_nova
                _record(d, ok)
                log.warning("NLB %s %s -> %s (%s)", d["server"], d["action"], ok, detalhe[:200])
            else:
                _record(d)
                log.info("NLB %s %s: %s", d["server"], d["kind"], d["msg"])
        try:
            checar_incus(inv, cfg, state, now)
        except Exception:  # noqa: BLE001
            log.exception("NLB: falha ao conferir o canal com o hypervisor")
        save_state(state)
    return decisoes


def manual(inv, coletas: dict[str, dict], nome: str, acao: str, user: str) -> tuple[bool, str]:
    """Acao da tela (/nlb), sempre auditada. Drenar respeita o mesmo piso da automatica.

    `hold`/`release` so mexem no estado do RMon (manutencao); `drain`/`rejoin`
    executam no host. Drenagem manual liga o hold - quem drenou na mao esta
    fazendo manutencao e nao quer o RMon devolvendo o no ao NLB.
    """
    from . import db
    cfg = settings_for(inv.defaults)
    servidores = {s.name: s for s in nlb_servers(inv)}
    if nome not in servidores:
        return False, "servidor fora do balanceamento monitorado"
    now = time.time()
    with _LOCK:
        state = load_state()
        st = state.setdefault("nodes", {}).setdefault(nome, {})
        if acao in ("hold", "release"):
            st["hold"] = acao == "hold"
            _clear(st, "sick", "out", "rejoin")
            save_state(state)
            db.audit(user, f"nlb_{acao}", nome)
            return True, ("em manutenção: o RMon não tira nem devolve este servidor ao balanceamento"
                          if acao == "hold" else "liberado para a automação")
        if acao not in ("drain", "rejoin"):
            return False, "ação inválida"
        vistas = views_from(inv, coletas, now)
        if acao == "drain":
            ok, motivo = floor_ok(vistas, nome, cfg)
            if not ok:
                db.audit(user, "nlb_drain_recusado", f"{nome}: {motivo}")
                return False, f"recusado: {motivo}"
        ok, detalhe = execute(servidores[nome], inv.winrm, acao)
        d = {"server": nome, "host": servidores[nome].host, "cluster": st.get("cluster"),
             "action": acao, "kind": acao, "by": user, "notify": True,
             "msg": (f"{'retirado do' if acao == 'drain' else 'devolvido ao'} balanceamento "
                     f"manualmente por {user}")}
        state, _ = apply_result(state, d, ok, now, detalhe)
        st = state["nodes"][nome]
        st["hold"] = acao == "drain" if ok else st.get("hold")
        if ok and acao == "drain":
            st["owned"] = False      # manutencao: nao e drenagem do RMon
        save_state(state)
        if not ok:
            d["msg"] = f"{ACAO_LABEL.get(acao, acao)} manual por {user} FALHOU: {detalhe[:200]}"

        _record(d, ok)
        return ok, detalhe or ("ok" if ok else "falhou")
