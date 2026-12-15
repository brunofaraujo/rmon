"""Aplicacao FastAPI do RMonitor: login, dashboard e historico."""
from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import (__version__, customizacao, db, diagnostico, elastic, encerrados, execution, fontes, incus, inventory,
               jobstats, limite_jr, manutencao, nlb, nomes, notify, packages, portal, scheduler, sqlmon)
from .collector import (jobrunner_alvo, jobrunner_settings, kill_jobrunner, list_sessions,
                        logoff_session, service_action)
from .config import PAPEIS, load_inventory, load_settings
from .logconf import setup_logging
from .scheduler import build_scheduler, poll_all, poll_inventory, scan_packages
from .security import hash_password, verify_password

log = logging.getLogger("rmon")
setup_logging()

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _fmt_dt(ts) -> str:
    """Aceita epoch (o que vem das consultas de historico) ou datetime."""
    import datetime
    if not ts:
        return "-"
    if isinstance(ts, datetime.datetime):
        return ts.strftime("%d/%m %H:%M:%S")
    if isinstance(ts, str):
        # o Windows manda "2026-10-19 09:15:02": na tela, o mesmo formato do resto
        try:
            return datetime.datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S").strftime("%d/%m %H:%M:%S")
        except ValueError:
            return ts
    return datetime.datetime.fromtimestamp(ts).strftime("%d/%m %H:%M:%S")


def _fmt_dur(sec: float | None) -> str:
    if not sec:
        return "-"
    sec = int(sec)
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m"


def _fmt_idle(minutos) -> str:
    """Tempo ocioso do quser em texto. O proprio quser escreve "." para "sem
    tempo ocioso" (sessao em uso agora) e um numero solto para minutos - jogar
    isso na tela e o que produzia a coluna com pontos e numeros perdidos."""
    if minutos is None:
        return "-"
    try:
        m = int(minutos)
    except (TypeError, ValueError):
        return str(minutos)
    if m <= 0:
        return "em uso"
    if m < 60:
        return f"{m} min"
    h, mm = divmod(m, 60)
    if h < 24:
        return f"{h}h{mm:02d}"
    d, hh = divmod(h, 24)
    return f"{d}d {hh}h"


def _fmt_min(minutos) -> str:
    """Idade em minutos para quem le de longe: "3h14", "45 min", "2d 3h"."""
    try:
        if int(minutos) <= 0:
            return "agora"
    except (TypeError, ValueError):
        return "-"
    return _fmt_idle(minutos)


def _fmt_hhmm(quando) -> str:
    """"2026-10-20 08:32[:00]" do SQL -> "08:32" se for hoje, "19/10 23:50" se nao."""
    texto = str(quando or "")
    try:
        d = datetime.strptime(texto[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return texto or "?"
    return d.strftime("%H:%M" if d.date() == datetime.now().date() else "%d/%m %H:%M")


templates.env.filters["dt"] = _fmt_dt
templates.env.filters["minutos"] = _fmt_min
templates.env.filters["hhmm"] = _fmt_hhmm
templates.env.filters["ocioso"] = _fmt_idle
templates.env.filters["dur"] = _fmt_dur
templates.env.filters["duracao"] = encerrados.duracao
templates.env.globals["quando"] = encerrados.quando
templates.env.globals["ui_refresh"] = 60
templates.env.globals["default_theme"] = "dark"
templates.env.globals["tv_refresh"] = 15
# Regra unica de "servico parado" (ver scheduler.service_down): o HTML nao
# pode pintar de vermelho um RM.Host que a coleta nem considera falha.
templates.env.globals["svc_down"] = scheduler.service_down
templates.env.globals["svc_groups"] = scheduler.service_groups
templates.env.globals["svc_status"] = scheduler.status_servico
# Nome legivel dos servicos de infraestrutura. RM.Host* fica como esta: e o
# nome que a equipe do RM conhece e procura no services.msc.
SERVICO_LABEL = {"W3SVC": "IIS", "MSSQLSERVER": "SQL Server", "SQLSERVERAGENT": "SQL Server Agent",
                 "Elastic Agent": "Agente do Elastic"}
templates.env.globals["svc_nome"] = lambda n: SERVICO_LABEL.get(n, n)
# Tipo de inicializacao do servico (StartMode do Win32_Service)
INICIO_LABEL = {"auto": "automático", "manual": "manual", "disabled": "desativado",
                "boot": "no boot", "system": "pelo sistema"}
# Gravidade do evento do Windows (LevelDisplayName vem no idioma do servidor)
NIVEL_LABEL = {"error": "Erro", "critical": "Crítico", "warning": "Aviso", "information": "Informação"}
templates.env.globals["nivel"] = lambda n: NIVEL_LABEL.get(str(n or "").lower(), n or "Erro")
templates.env.globals["svc_inicio"] =lambda m: INICIO_LABEL.get(str(m or "").lower(), str(m or ""))
templates.env.globals["hora"] = manutencao.hora
# Rotulo curto de cada fonte do inventario (produto, customizacao, biblioteca...)
templates.env.globals["fonte_label"] = inventory.FONTE_LABEL
# Rotulo do papel de cada host (aplicacao, job server, camada web...)
templates.env.globals["papel_label"] = PAPEIS
# Nome do servidor na tela: {{ chave | nome }} = label do YAML ou COMPUTERNAME;
# descricao(chave) = papel e ambiente por extenso. A chave segue nas URLs.
templates.env.filters["nome"] = nomes.titulo
templates.env.globals["descricao"] = nomes.descricao
templates.env.globals["computador"] = nomes.computador
templates.env.globals["ip_de"] = nomes.ip


def _thresholds() -> dict:
    """Limiares efetivos de alerta: defaults do codigo < YAML < ajuste no painel."""
    inv = STATE.get("inv")
    yaml_alerts = (inv.defaults.get("alerts") or {}) if inv else {}
    return {**scheduler.DEFAULT_ALERTS, **yaml_alerts, **(db.get_config("alerts", {}) or {})}


def _assets_tag() -> str:
    """Selo de cache dos estaticos: muda a cada deploy, senao a TV fica com o
    CSS/JS antigo em cache ate alguem limpar o navegador na marra."""
    d = BASE_DIR / "static"
    try:
        recente = max((f.stat().st_mtime for f in d.glob("*") if f.is_file()), default=0)
    except OSError:
        recente = 0
    return f"{__version__}-{int(recente)}"


templates.env.globals["assets"] = _assets_tag()


def _fontes_topo() -> dict:
    """Indicador do cabecalho: quantos hosts o WinRM alcancou no ultimo ciclo
    e se o Elasticsearch esta respondendo - lido na hora, sem ir ao banco."""
    inv = STATE.get("inv")
    cfg = elastic.settings_for(inv.defaults if inv else {})
    return fontes.resumo({"ativo": elastic.ativo(cfg), "ok_ts": elastic.saude().get("ok_ts"),
                          "erro": elastic.erro_atual()})


templates.env.globals["fontes_topo"] = _fontes_topo
templates.env.globals["fonte_do_servidor"] = fontes.do_servidor
templates.env.globals["rotulo_fonte"] = fontes.ROTULO


def _apply_ui_globals() -> None:
    ui = db.get_config("ui", {}) or {}
    templates.env.globals["ui_refresh"] = int(ui.get("refresh", 60))
    templates.env.globals["default_theme"] = ui.get("theme", "dark")
    templates.env.globals["tv_refresh"] = int(ui.get("tv_refresh", 15))

# Estado do processo (preenchido no lifespan)
STATE: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    inv = load_inventory(settings.config_path)
    db.init(settings.db_dsn)
    db.init_db()
    # seed do admin inicial (a partir do .env) se ainda nao houver usuarios
    if db.count_users() == 0 and settings.admin_password_hash:
        db.create_user(settings.admin_user, settings.admin_password_hash, role="admin")
        log.info("usuário admin inicial '%s' criado no banco", settings.admin_user)
    STATE.update(settings=settings, inv=inv)
    nomes.configurar(inv)
    _apply_ui_globals()
    presas = db.reset_running_tasks()
    if presas:
        log.warning("%d tarefa(s) de instalação ficaram presas no restart e foram "
                    "marcadas como falha (não serão repetidas)", presas)

    threading.Thread(target=poll_all, args=(inv, settings), daemon=True).start()

    sched = build_scheduler(inv, settings)
    sched.start()
    STATE["scheduler"] = sched
    log.info("RMonitor %s iniciado (%d servidores, intervalo %ds)",
             __version__, len(inv.servers), inv.poll_interval_seconds)
    try:
        yield
    finally:
        sched.shutdown(wait=False)


app = FastAPI(title="RMonitor (RMon)", version=__version__, lifespan=lifespan)

# Perfil sem admin (viewer) e um quiosque: enxerga apenas o painel de TV.
VIEWER_PATHS = frozenset({"/", "/tv", "/api/tv", "/logout", "/login", "/healthz", "/favicon.ico"})


async def _kiosk_guard(request: Request, call_next):
    """Mantem o viewer restrito ao painel de TV.

    Registrado ANTES do SessionMiddleware para ficar por dentro dele na pilha
    (o ultimo middleware adicionado e o mais externo) e ter request.session pronto.
    """
    path = request.url.path
    if (request.session.get("user") and request.session.get("role") != "admin"
            and path not in VIEWER_PATHS and not path.startswith("/static/")):
        if path.startswith("/api/") or request.method != "GET":
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return RedirectResponse("/", status_code=302)
    return await call_next(request)


app.add_middleware(BaseHTTPMiddleware, dispatch=_kiosk_guard)

# SessionMiddleware precisa da secret key no momento de montar o app.
_boot_settings = load_settings()
# Em iframe de outro dominio (central de monitoramento) o cookie "lax" nao viaja:
# o navegador o descarta e o login volta para a tela de login sem erro nenhum.
# Nesse cenario use RMON_COOKIE_SAMESITE=none, que so vale sobre HTTPS (o Secure
# passa a ser obrigatorio). Sem TLS, prefira o token de quiosque do mural (/tv).
_COOKIE_SAMESITE = (_boot_settings.cookie_samesite
                    if _boot_settings.cookie_samesite in {"lax", "strict", "none"} else "lax")
_COOKIE_SECURE = _boot_settings.cookie_secure or _COOKIE_SAMESITE == "none"
app.add_middleware(
    SessionMiddleware,
    secret_key=_boot_settings.secret_key or "dev-inseguro-troque",
    session_cookie="rmon_session",
    https_only=_COOKIE_SECURE,
    same_site=_COOKIE_SAMESITE,
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _settings():
    return STATE["settings"]


def _is_authed(request: Request) -> bool:
    return bool(request.session.get("user"))


def _tv_token_ok(request: Request) -> bool:
    """Mural liberado por token, sem sessao (para embutir em iframe de outro dominio).

    Vale so para /tv e /api/tv, que sao somente leitura. Aceita o token na query
    (?token=) ou no cabecalho X-RMon-Token.
    """
    esperado = (_settings().tv_token or "").strip()
    if not esperado:
        return False
    recebido = (request.query_params.get("token")
                or request.headers.get("x-rmon-token") or "")
    return bool(recebido) and secrets.compare_digest(recebido, esperado)


def _role(request: Request) -> str:
    return request.session.get("role", "viewer")


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@app.get("/healthz")
def healthz():
    # coleta_s: segundos desde o ultimo ciclo de coleta gravado. O vigia externo
    # (deploy/vigia) avisa quando o painel responde mas a coleta parou.
    return {"status": "ok", "version": __version__, "coleta_s": scheduler.idade_coleta()}


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, erro: str | None = None):
    if _is_authed(request):
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "erro": erro})


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    u = db.get_user(username)
    ok = bool(u) and u["active"] and verify_password(password, u["password_hash"])
    if not ok:
        db.audit(username, "login_fail", "usuario/senha invalidos ou inativo", _ip(request))
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "erro": "Usuário ou senha inválidos."},
            status_code=401,
        )
    request.session["user"] = username
    request.session["role"] = u["role"]
    db.touch_login(username)
    db.audit(username, "login", None, _ip(request))
    return RedirectResponse("/", status_code=302)


@app.get("/logout")
def logout(request: Request):
    db.audit(request.session.get("user"), "logout", None, _ip(request))
    request.session.clear()
    return RedirectResponse("/login", status_code=302)


# ---------- painel de TV (mural / perfil viewer) ----------
# Quem pinta o cartao de vermelho e scheduler.critico(): JOBS fica de fora de
# proposito (validacao/regra de negocio), mas fila travada e falha em bloco sao
# vermelhos como qualquer servico parado.
_TV_CACHE_TTL = 3.0
_TV_CACHE: dict = {"ts": 0.0, "data": None}


def _pct(v) -> int | None:
    return None if v is None else int(round(float(v)))


def _tv_thresholds() -> dict:
    inv = STATE["inv"]
    return {**scheduler.DEFAULT_ALERTS, **(inv.defaults.get("alerts") or {}),
            **(db.get_config("alerts", {}) or {})}


def _presos_tv(jobs: dict | None) -> list[dict]:
    """Jobs presos de um servidor no formato curto do mural."""
    itens = ((jobs or {}).get("queue") or {}).get("items") or []
    saida = []
    for it in itens:
        if not isinstance(it, dict):
            continue
        p = {"n": ((it.get("relatorio") or {}).get("codigo") or it.get("nome") or it.get("classe")
                   or f"job {it.get('idjob')}"),
             "u": it.get("usuario"), "j": it.get("idjob"), "t": it.get("tipo"),
             "m": it.get("idade_min") if it.get("tipo") == "presa" else it.get("espera_min")}
        filtro = scheduler.filtro_curto(it)
        if filtro:
            p["f"] = filtro
        saida.append(p)
    return saida


def _presos_texto(presos: list[dict]) -> str:
    p = presos[0]
    estado = "preso" if p.get("t") == "presa" else "aguardando"
    texto = (f"job {estado} há {_fmt_min(p.get('m'))}: {p.get('n')} de {p.get('u') or '?'}"
             f" (nº {p.get('j')})")
    if len(presos) > 1:
        texto += f" e mais {len(presos) - 1}"
    return texto


def _tv_payload() -> dict:
    """Estado completo do mural em JSON. Cache curto: varias TVs nao multiplicam consultas."""
    now = time.time()
    cached = _TV_CACHE["data"]
    if cached and (now - _TV_CACHE["ts"]) < _TV_CACHE_TTL:
        return cached

    inv = STATE["inv"]
    th = _tv_thresholds()
    latest = {r["server"]: r for r in db.latest_per_server()}
    filas = db.fila_hist(max(1, int(th.get("jobs_stuck_checks", 3) or 1)))
    stale_after = max(180, inv.poll_interval_seconds * 3)

    servers: list[dict] = []
    issues: list[dict] = []
    summary = {"total": 0, "online": 0, "offline": 0, "services_down": 0,
               "events": 0, "crit": 0, "warn": 0, "maint": 0}
    em_manut = manutencao.ativas(now)

    for cfg in inv.servers:
        d = latest.get(cfg.name)
        up = bool(d and d["reachable"])
        # Sem contato: so e DOWN depois de `down_after` coletas seguidas falhando.
        # Antes disso o card fica ambar (instavel), nao vermelho.
        streak = db.fail_streak(cfg.name) if (d and not up) else None
        probs = scheduler.problems(
            d or {"reachable": False, "error": "aguardando a primeira coleta"}, th, streak,
            fila_hist=filas.get(cfg.name))
        crit = any(scheduler.critico(k) for k in probs)
        sev = 2 if crit else (1 if (probs or not up) else 0)
        ts = d["ts"] if d else None
        svcs = (d["services"] or []) if d else []
        disks = (d["disks"] or []) if d else []
        events = (d["events"] or []) if d else []
        jobs = d["jobs"] if (d and d.get("jobs")) else None
        manut = em_manut.get(cfg.name)

        summary["total"] += 1
        summary["events"] += sum(int(e.get("count", 1)) for e in events)
        if manut:
            # fora do ar de proposito: nem vermelho, nem letreiro, nem KPI de falha
            sev = 0
            summary["maint"] += 1
            summary["online"] += 1 if up else 0
        else:
            summary["online" if up else "offline"] += 1
            summary["services_down"] += sum(1 for x in svcs if scheduler.service_down(x))
        if sev == 2:
            summary["crit"] += 1
        elif sev == 1:
            summary["warn"] += 1

        presos = _presos_tv(jobs)
        if not manut:
            for key, text in probs.items():
                issues.append({"server": nomes.titulo(cfg.name), "text": text,
                               "sev": 2 if scheduler.critico(key) else 1})
            # com JOBQUEUE aberto o texto do alerta ja nomeia o job
            if presos and "JOBQUEUE" not in probs:
                issues.append({"server": nomes.titulo(cfg.name), "sev": 1,
                               "text": _presos_texto(presos)})
            if not up and "DOWN" not in probs:
                issues.append({"server": nomes.titulo(cfg.name), "sev": 1,
                               "text": f"coleta instável ({streak}x sem resposta do WinRM)"})

        servers.append({
            "name": cfg.name, "host": cfg.host, "up": up, "sev": sev,
            "label": nomes.titulo(cfg.name), "desc": nomes.descricao(cfg.name, curta=True),
            "manut": manutencao.hora(manut["ate"])[-5:] if manut else None,
            # sem contato ainda nao confirmado: mural mostra ambar, nao vermelho
            "unstable": (not up and "DOWN" not in probs),
            "cpu": _pct(d["cpu"]) if d else None,
            "mem": _pct(d["mem_pct"]) if d else None,
            "uptime": (d["uptime_sec"] if d else None),
            "ts": ts,
            "age": int(now - ts) if ts else None,
            "stale": bool(ts and (now - ts) > stale_after),
            "disks": [{"d": x.get("drive"), "p": _pct(x.get("used_pct")) or 0,
                       "free": x.get("free_gb")} for x in disks],
            "svcs": [{"n": SERVICO_LABEL.get(x.get("name"), x.get("name")), "ok": x.get("status") == "Running",
                      "bad": scheduler.service_down(x), "st": x.get("status")} for x in svcs],
            "users": (d.get("users_count") if d else None),
            "app": (d.get("app_ok") if d else None),
            "app_ms": (d.get("app_ms") if d else None),
            "jobs": ({"ok": jobs.get("ok"), "failed": jobs.get("failed"),
                      "win": jobs.get("window_min"), "err": bool(jobs.get("error")),
                      # fila: `qp` e a fila viva (em curso + presa + esperando);
                      # `qs` e so o que denuncia RM parado - execucao presa ou
                      # esperando pickup, ja sem o residuo de host reiniciado.
                      "qp": (jobs.get("queue") or {}).get("pending"),
                      "qs": ((jobs.get("queue") or {}).get("stuck") or 0)
                            + ((jobs.get("queue") or {}).get("waiting") or 0),
                      "qmin": (jobs.get("queue") or {}).get("oldest_min"),
                      # quais: os mais antigos primeiro (o cartao mostra 1, o "+N" o resto)
                      "qj": presos[:3]}
                     if jobs else None),
            "events": len(events),
            "err": (d["error"] if d else "aguardando a primeira coleta") if not up else None,
        })

    issues.sort(key=lambda i: (-i["sev"], i["server"]))
    data = {
        "ts": now,
        "refresh": int(templates.env.globals.get("tv_refresh", 15)),
        "poll": inv.poll_interval_seconds,
        "thresholds": {"mem": th["mem_pct"], "disk": th["disk_pct"], "app_ms": th["app_ms"]},
        "version": __version__,
        "summary": summary, "servers": servers, "issues": issues,
    }
    _TV_CACHE.update(ts=now, data=data)
    return data


def _tv_response(request: Request, token: str | None = None) -> HTMLResponse:
    return templates.TemplateResponse(
        "tv.html", {"request": request, "payload": _tv_payload(),
                    "is_admin": not token and _role(request) == "admin",
                    "version": __version__, "tv_token": token})


@app.get("/tv", response_class=HTMLResponse)
def tv_page(request: Request):
    """Mural em tela cheia: sem rolagem, feito para TV widescreen."""
    if _tv_token_ok(request):
        return _tv_response(request, token=request.query_params.get("token"))
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    return _tv_response(request)


@app.get("/api/tv")
def api_tv(request: Request):
    if not (_tv_token_ok(request) or _is_authed(request)):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(_tv_payload(), headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return _tv_response(request)  # viewer so ve o mural
    inv = STATE["inv"]
    latest = {r["server"]: r for r in db.latest_per_server()}
    rows = [{"cfg": srv, "data": latest.get(srv.name)} for srv in inv.servers]

    summary = {"total": len(rows), "online": 0, "offline": 0, "services_down": 0,
               "alerts": 0, "sessions": 0}
    for r in rows:
        d = r["data"]
        if d and d["reachable"]:
            summary["online"] += 1
            summary["services_down"] += sum(1 for s in (d["services"] or []) if scheduler.service_down(s))
            summary["alerts"] += sum(int(e.get("count", 1)) for e in (d["events"] or []))
            summary["sessions"] += int(d.get("users_count") or 0)
        else:
            summary["offline"] += 1
    # Veredito do broker calculado aqui (uma vez, com os limiares lidos uma vez)
    # e nao no template: e o mesmo criterio do alerta, sem duplicar regra no HTML.
    th = _thresholds()
    ref = scheduler.broker_reference(th.get("broker_history_days"))
    estado = db.broker_estado()
    for r in rows:
        nome = r["cfg"].name
        jobs = (r["data"] or {}).get("jobs")
        r["carga"] = jobs.get("carga") if isinstance(jobs, dict) else None
        r["carga_crit"] = "JOBCARGA" in customizacao.problemas(None, r["carga"], th)
        r["broker"] = scheduler.broker_problems(r["data"] or {}, th, ref.get(nome),
                                                estado.get(nome))
    return templates.TemplateResponse(
        "dashboard.html",
        {"request": request, "rows": rows, "summary": summary, "broker_ref": ref, "th": th,
         "manut": manutencao.ativas(),
         "interval": inv.poll_interval_seconds, "version": __version__},
    )


@app.get("/server/{name}", response_class=HTMLResponse)
def server_detail(request: Request, name: str):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    hist = db.history(name, limit=120)
    manut = manutencao.ativas().get(name)
    flash = request.session.pop("sflash", None)
    if not hist:
        return templates.TemplateResponse(
            "server.html",
            {"request": request, "name": name, "hist": [], "current": None,
             "manut": manut, "flash": flash},
            status_code=404,
        )
    th = _thresholds()
    ref = scheduler.broker_reference(th.get("broker_history_days")).get(name) or {}
    estavel = db.broker_estado().get(name) or {}
    try:
        horas = int(request.query_params.get("jr_h", 24))
    except ValueError:
        horas = 24
    return templates.TemplateResponse(
        "server.html",
        {"request": request, "name": name, "current": hist[0], "hist": hist,
         "broker_ref": ref,
         "broker_alerta": scheduler.broker_problems(hist[0], th, ref, estavel),
         "jr_alerta": scheduler.jobrunner_problems(hist[0].get("jobrunners"), th),
         "jr_aviso_gb": th.get("jobrunner_warn_gb"), "jr_limite_gb": th.get("jobrunner_gb"),
         "jr_kill": {"gb": th.get("jobrunner_kill_gb"), "mb_min": th.get("jobrunner_kill_mb_min"),
                     "min_mb": th.get("jobrunner_kill_min_mb"),
                     "carga_mb": th.get("jobrunner_kill_carga_mb"), "carga_s": th.get("jobrunner_kill_carga_s")},
         "portal_reciclar": th.get("portal_reciclar"),
         "th": th,
         "jr_sonda": _sonda_do_servidor(name),
         "limite_jr": limite_jr.resumo(hist[0].get("limite_jr")),
         "es": _elastic_do_servidor(name, hist[0], th, horas if horas in (24, 168, 720) else 24),
         "presos": _jobs_presos((((hist[0].get("jobs") or {}).get("queue") or {}).get("items"))),
         "is_admin": _role(request) == "admin",
         "manut": manut, "flash": flash},
    )


def _sonda_do_servidor(name: str) -> dict:
    """A sonda de 15 s dos JobRunners neste servidor: intervalo e ultima leitura."""
    from .collector import jobrunner_settings
    seg = int(jobrunner_settings(STATE["inv"].defaults if STATE.get("inv") else {}).get("sonda_seg") or 0)
    ult = scheduler.sonda_ultima.get(name)
    return {"seg": seg, "idade": int(time.time() - ult[0]) if ult else None,
            "ok": bool(ult and ult[1])}


def _elastic_do_servidor(name: str, coleta: dict, th: dict, horas: int) -> dict | None:
    """Painel do Elasticsearch na tela do servidor: a serie de memoria do maior
    JobRunner (historico que o WinRM nao tem) e se o agente do host esta vivo.
    None quando o Elastic nao esta configurado ou o host nao tem nome nele."""
    inv = STATE["inv"]
    cfg = elastic.settings_for(inv.defaults)
    srv = _servidor(name)
    if not (elastic.ativo(cfg) and srv):
        return None
    jr = coleta.get("jobrunners") if isinstance(coleta.get("jobrunners"), dict) else {}
    nome = elastic.nome_es(srv, db.computadores().get(name) or jr.get("computer"))
    if not nome:
        return None
    processo = jobrunner_settings(inv.defaults).get("process") or "RM.Host.JobRunner"
    serie = elastic.jobrunner_serie(cfg, nome, processo, horas)
    visto = elastic.vivos(cfg, [nome], "now-7d").get(nome)
    return {"nome": nome, "horas": horas, "serie": serie,
            "graf": elastic.grafico(serie, th.get("jobrunner_warn_gb") or 0, th.get("jobrunner_gb") or 0),
            "visto": visto, "idade": (time.time() - visto) if visto else None,
            "fresco": bool(visto and time.time() - visto <= float(cfg.get("max_age_sec") or 180)),
            "erro": elastic.erro_atual()}


@app.get("/api/status")
def api_status(request: Request):
    if not _is_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"servers": db.latest_per_server()}


@app.get("/api/series")
def api_series(request: Request, server: str, hours: int = 24):
    if not _is_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"server": server, "series": db.series(server, min(max(hours, 1), 168))}


@app.post("/service/action")
async def service_act(request: Request):
    if not _is_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if _role(request) != "admin":
        return JSONResponse({"ok": False, "msg": "ação requer perfil admin"}, status_code=403)
    form = await request.form()
    server_name, svc, action = form.get("server"), form.get("service"), (form.get("action") or "restart")
    inv = STATE["inv"]
    srv = {s.name: s for s in inv.servers}.get(server_name)
    if not srv:
        return JSONResponse({"ok": False, "msg": "servidor desconhecido"}, status_code=404)
    # servicos descobertos por padrao nao estao no inventario: a ultima coleta
    # daquele servidor e quem diz o que existe hoje no host.
    ultimo = {r["server"]: r for r in db.latest_per_server()}.get(server_name) or {}
    vistos = [x.get("name") for x in (ultimo.get("services") or []) if x.get("name")]
    ok, msg = service_action(srv, inv.winrm, svc, action, allowed=vistos)
    db.audit(request.session.get("user"), f"service_{action}", f"{server_name}/{svc} -> {ok}: {msg}", _ip(request))
    log.info("%s %s/%s por %s -> %s (%s)", action, server_name, svc, request.session.get("user"), ok, msg)
    return JSONResponse({"ok": ok, "msg": msg})


def _servidor(nome: str):
    return {s.name: s for s in STATE["inv"].servers}.get(nome or "")


def _server_redirect(request: Request, nome: str, msg: str) -> RedirectResponse:
    request.session["sflash"] = msg
    return RedirectResponse(f"/server/{quote(nome)}", status_code=303)


@app.post("/manutencao/iniciar")
async def manutencao_iniciar(request: Request):
    """Abre (ou estende) a janela de manutencao de um host: cala as notificacoes
    dele e poe o no em hold no NLB. Os alertas seguem registrados."""
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    srv = _servidor(form.get("server"))
    if not srv:
        return JSONResponse({"error": "servidor desconhecido"}, status_code=404)
    try:
        minutos = int(form.get("minutos") or 60)
    except ValueError:
        minutos = 60
    user = request.session.get("user") or "?"
    j = manutencao.iniciar(srv.name, minutos, form.get("motivo") or "", user)
    texto = (f"manutenção aberta por {user} até {manutencao.hora(j['ate'])}"
             + (f": {j['motivo']}" if j["motivo"] else ""))
    db.record_alert(srv.name, "manutencao", "MANUT", texto)
    db.audit(user, "manutencao_iniciar", f"{srv.name}: {texto}", _ip(request))
    log.warning("%s: %s", srv.name, texto)
    if notify.enabled():
        await run_in_threadpool(notify.send, f"\U0001F527 RMonitor \u2014 {nomes.com_ip(srv.name)}: "
                                              f"{texto}. Alertas deste servidor silenciados até lá; "
                                              "no fim sai um resumo.")
    return _server_redirect(request, srv.name, f"Manutenção até {manutencao.hora(j['ate'])}: "
                                                "alertas silenciados e o balanceamento não mexe "
                                                "neste servidor.")


@app.post("/manutencao/encerrar")
async def manutencao_encerrar(request: Request):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    srv = _servidor(form.get("server"))
    if not srv:
        return JSONResponse({"error": "servidor desconhecido"}, status_code=404)
    user = request.session.get("user") or "?"
    if manutencao.encerrar(srv.name):
        db.audit(user, "manutencao_encerrar", srv.name, _ip(request))
        msg = "Manutenção encerrada: o resumo do que ficou aberto sai na próxima coleta."
    else:
        msg = "Este host não estava em manutenção."
    return _server_redirect(request, srv.name, msg)


def _mais_minutos(quando: str | None, minutos: int) -> str | None:
    try:
        return (datetime.strptime(str(quando), "%Y-%m-%d %H:%M:%S")
                + timedelta(minutes=minutos)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _recusa_job_preso(preso: dict | None, srv, ultimo: dict, pid: str) -> str | None:
    """Motivo para NAO encerrar o processo de um job preso (None = pode)."""
    if preso is None:
        return "não deu para conferir o job no banco do RM agora: nada feito"
    if not preso.get("aberta"):
        return "esse job já terminou no RM: nada a encerrar (recarregue a tela)"
    if str(preso.get("pid") or "") != str(pid).strip():
        return (f"o job agora está no PID {preso.get('pid') or '?'}, não no {pid}: nada feito "
                "(recarregue a tela)")
    computador = ((ultimo.get("jobrunners") or {}).get("computer") or "").upper()
    executor = ((srv.jobs or {}).get("servidor") or "").upper()
    host = (preso.get("host") or "").upper()
    if not host or host not in {computador, executor} - {""}:
        return (f"o job roda em {preso.get('host') or '?'}, não neste servidor: nada feito")
    if not _mais_minutos(preso.get("inicio"), 2) and not jobrunner_alvo(ultimo, pid):
        return "o banco do RM não diz quando o job começou: sem isso não dá para conferir o PID"
    return None


@app.post("/jobrunner/encerrar")
async def jobrunner_encerrar(request: Request):
    """Encerra no host um RM.Host.JobRunner da ultima coleta (admin, auditado).

    E o remedio para o relatorio sem filtro que cresce ate derrubar o host: o
    RM perde aquela execucao e o host recupera a memoria. Exige o PID digitado
    e so aceita um dos JobRunners que a coleta mostrou na tela.
    """
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"ok": False, "msg": "ação requer perfil admin"}, status_code=403)
    form = await request.form()
    srv = _servidor(form.get("server"))
    if not srv:
        return JSONResponse({"ok": False, "msg": "servidor desconhecido"}, status_code=404)
    pid = (form.get("pid") or "").strip()
    if not pid or (form.get("confirm") or "").strip() != pid:
        return JSONResponse({"ok": False, "msg": "para confirmar, digite o PID exatamente: nada feito"},
                            status_code=400)
    ultimo = {r["server"]: r for r in db.latest_per_server()}.get(srv.name) or {}
    if ((ultimo.get("jobrunners") or {}).get("fonte")) == "elastic":
        return JSONResponse({"ok": False, "msg": "a leitura deste host veio do Elasticsearch porque o "
                                                 "WinRM não responde: sem WinRM não há como encerrar"},
                            status_code=409)
    proc = jobrunner_alvo(ultimo, pid)
    idjob = (form.get("idjob") or "").strip()
    antes = None
    preso = None
    if idjob:
        # Pedido a partir de um job preso: o PID vem do banco do RM, e o
        # JobRunner e reaproveitado entre jobs - entao a execucao tem de seguir
        # aberta, NESTE servidor e NESTE PID, agora (nao na coleta de minutos atras).
        preso = await run_in_threadpool(jobstats.execucao_aberta, idjob, form.get("idexec"))
        recusa = _recusa_job_preso(preso, srv, ultimo, pid)
        if recusa:
            return JSONResponse({"ok": False, "msg": recusa}, status_code=409)
        if not proc:
            # fora dos maiores da coleta: so encerra processo que ja existia
            # quando o job comecou (folga de 2 min entre os relogios)
            proc = {"pid": int(pid), "private_mb": None, "start": None}
            antes = _mais_minutos(preso.get("inicio"), 2)
    if not proc:
        return JSONResponse({"ok": False, "msg": "esse PID não está entre os JobRunners da última "
                                                 "coleta: recarregue a tela"}, status_code=409)
    pid_i = int(proc["pid"])
    ex = ((ultimo.get("jobrunners") or {}).get("jobs") or {}).get(str(pid_i)) or {}
    if preso:
        ex = {"idjob": int(idjob), "nome": preso.get("nome") or ex.get("nome"),
              "usuario": preso.get("usuario") or ex.get("usuario")}
    gb = float(proc.get("private_mb") or 0) / 1024
    quem = (f"job {ex.get('idjob')} '{ex.get('nome') or ex.get('classe') or '?'}' de "
            f"{ex.get('usuario') or '?'}" if ex else "job não identificado")
    processo = jobrunner_settings(STATE["inv"].defaults).get("process") or "RM.Host.JobRunner"
    if antes:
        ok, msg = await run_in_threadpool(kill_jobrunner, srv, STATE["inv"].winrm, pid_i,
                                          None, processo, antes)
    else:
        ok, msg = await run_in_threadpool(kill_jobrunner, srv, STATE["inv"].winrm, pid_i,
                                          proc.get("start"), processo)
    user = request.session.get("user") or "?"
    tam = f"{gb:.1f} GB, " if proc.get("private_mb") is not None else ""
    if preso:
        quem += " preso"
    detalhe = f"{srv.name} PID {pid_i} ({tam}{quem})"
    db.audit(user, "jobrunner_kill", f"{detalhe} -> {ok}: {msg}"[:900], _ip(request))
    log.warning("JobRunner %s encerrado por %s -> %s (%s)", detalhe, user, ok, msg)
    if ok or not msg.startswith("o PID"):
        job = {k: v for k, v in (("idjob", ex.get("idjob")), ("nome", ex.get("nome")),
                                 ("classe", ex.get("classe")), ("usuario", ex.get("usuario")),
                                 ("executor", (preso or {}).get("servidor") or ex.get("servidor")),
                                 ("inicio", (preso or {}).get("inicio") or ex.get("inicio")),
                                 ("filtro", ex.get("filtro"))) if v is not None}
        db.record_job_kill(srv.name, pid_i, "manual", user, ok, {
            **job, "regra": "manual", "preso": bool(preso), "retorno": msg,
            "mb": round(float(proc["private_mb"])) if proc.get("private_mb") is not None else None,
            "liberado_mb": scheduler._liberado_mb(msg), "start": proc.get("start"),
            "computer": (ultimo.get("jobrunners") or {}).get("computer")})
    if ok:
        db.record_alert(srv.name, "acao", f"jobrunner-kill:{pid_i}",
                        f"JobRunner PID {pid_i} ({tam}{quem}) encerrado por {user}")
        if notify.enabled():
            await run_in_threadpool(notify.send, f"\U0001F6D1 RMonitor \u2014 {nomes.com_ip(srv.name)}: "
                                                  f"JobRunner PID {pid_i} ({tam}{quem}) "
                                                  f"encerrado por {user}")
    return JSONResponse({"ok": ok, "msg": msg})


def _jobs_presos(itens: list | None, latest: dict | None = None) -> list[dict]:
    """Cada execucao presa com o que a tela precisa para dizer COMO para-la.

    O banco do RM sabe o job, quem pediu, o executor ("srv11:8052") e o PID; a
    coleta sabe se aquele PID esta vivo no Windows e quanto ocupa. Juntando os
    dois, a linha diz se da para encerrar daqui ou, se nao, o motivo e o que
    fazer no lugar. Pedido repetido e destacado: em 20/10 a mesma usuaria gerou
    o mesmo relatorio em tres executores, um atras do outro, porque nao terminava.
    """
    if not itens:
        return []
    inv = STATE["inv"]
    if latest is None:
        latest = {r["server"]: r for r in db.latest_per_server()}
    por_host: dict[str, str] = {}
    for srv in inv.servers:
        for h in ((srv.jobs or {}).get("servidor"),
                  ((latest.get(srv.name) or {}).get("jobrunners") or {}).get("computer")):
            if h:
                por_host.setdefault(str(h).upper(), srv.name)
    pedidos: dict[tuple, int] = {}
    for it in itens:
        chave = (it.get("usuario"), it.get("nome"))
        pedidos[chave] = pedidos.get(chave, 0) + 1
    saida = []
    for it in itens:
        x = dict(it)
        nome = por_host.get(str(it.get("host") or "").upper())
        coleta = latest.get(nome) or {} if nome else {}
        proc = jobrunner_alvo(coleta, it.get("pid")) if it.get("pid") else None
        jr = coleta.get("jobrunners") or {}
        if it.get("tipo") != "presa":
            motivo = "nenhum executor começou: não há processo para encerrar"
        elif not it.get("pid"):
            motivo = "o RM não gravou o processo (PID) desta execução"
        elif not nome:
            motivo = f"o executor {it.get('host') or '?'} não é monitorado pelo RMon"
        elif not coleta.get("reachable") or jr.get("fonte") == "elastic":
            motivo = "o WinRM deste servidor não responde agora"
        else:
            motivo = None
        x.update(server=nome, label=nomes.titulo(nome) if nome else None,
                 mb=(proc or {}).get("private_mb"), encerravel=motivo is None,
                 sem_encerrar=motivo, pedidos=pedidos[(it.get("usuario"), it.get("nome"))],
                 minutos=it.get("idade_min") if it.get("tipo") == "presa" else it.get("espera_min"))
        saida.append(x)
    # o porque: o pedido (filtro), o historico do relatorio ou da rotina e o processo
    diagnostico.anotar(saida, inv)
    return saida


@app.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    try:
        window = min(max(int(request.query_params.get("min", 60)), 5), 1440)
    except ValueError:
        window = 60
    pool = jobstats.pool_summary(window)
    inv = STATE["inv"]
    hostmap = {s.jobs["servidor"].upper(): (s.name, nomes.titulo(s.name))
               for s in inv.servers if s.jobs and s.jobs.get("servidor")}
    if pool and pool.get("by_server"):
        for r in pool["by_server"]:
            nome, rotulo = hostmap.get((r["host"] or "").upper(), (None, None))
            r["server"], r["label"] = nome, rotulo
    # Fila do pool inteiro: e ela, e nao a contagem de erros, que diz se o RM
    # parou de processar. Job que termina com erro nao trava fila nenhuma.
    th = _thresholds()
    fila = jobstats.queue(None, th.get("jobs_stuck_min", 30), th.get("jobs_orphan_min", 360))
    # Jobs que o RM nao conseguiu nem carregar: falha do servidor, por servidor
    carga = jobstats.carga(th.get("jobs_carga_janela_min", 720))
    for host, h in ((carga or {}).get("hosts") or {}).items():
        h["server"], h["label"] = hostmap.get(host, (None, None))
    return templates.TemplateResponse(
        "jobs.html", {"request": request, "pool": pool, "fila": fila, "carga": carga,
                      "presos": _jobs_presos((fila or {}).get("items")),
                      "encerrados": encerrados.historico(inv),
                      "is_admin": _role(request) == "admin",
                      "window": window, "version": __version__})


# Rotulo humano de cada chave de problema, para a tela nao mostrar "svc:RM.Host"
# nem "JOBQUEUE" cru.
PROBLEMA_LABEL = {
    "DOWN": "Sem contato", "APP": "Aplicação RM sem resposta", "APPSLOW": "Aplicação RM lenta",
    "MEM": "Memória", "DISK": "Disco", "COMMIT": "Memória reservada",
    "JOBS": "Jobs com erro", "JOBSQL": "Leitura dos jobs",
    "JOBQUEUE": "Fila de jobs parada", "JOBFAIL": "Jobs falhando em bloco",
    "JOBCARGA": "Jobs que não carregam", "DLLBLOQ": "DLL bloqueada pelo Windows",
    "PORTALVELHO": "Portal com processo antigo",
    "SQL": "SQL Server sem resposta", "SQLBLOQ": "Bloqueio no banco",
    "SQLLONGA": "Consulta longa no banco", "SQLREINICIO": "SQL Server reiniciou",
    "SQLDEAD": "Deadlock no banco",
    # decisoes do NLB (alerts_log.kind = "nlb")
    "drain": "Saiu do balanceamento", "rejoin": "Voltou ao balanceamento",
    "drain_unreachable": "Sem contato: saiu do balanceamento",
    "reset_unreachable": "Sem contato: reiniciado fora do Windows",
    "would_reset": "Reiniciaria a VM (modo alerta)",
    "unreachable_crit": "Sem contato e sem como reiniciar",
    "unreachable_alive": "Só o WinRM travou",
    "would_drain": "Sairia do balanceamento (modo alerta)",
    "would_rejoin": "Voltaria ao balanceamento (modo alerta)",
    "blocked": "Saída do balanceamento bloqueada", "unreachable_sick": "Com problema e sem WinRM",
    "out_unowned": "Fora do balanceamento", "out_blocked": "Fora do balanceamento e não volta",
    "recovered": "Recuperado no balanceamento",
    "nlb_error": "Leitura do balanceamento", "failed": "Ação no balanceamento falhou",
    "MANUT": "Manutenção",
    "reset_failed": "Reinício fora do Windows falhou",
}

# Rotulo de cada tipo de registro na linha do tempo (alerts_log.kind)
KIND_LABEL = {"raised": "abriu", "resolved": "resolvido", "reminder": "lembrete",
              "manutencao": "manutenção", "acao": "ação", "package": "software",
              "nlb": "balanceamento", "reinicio": "reinício"}
templates.env.globals["kind_label"] = KIND_LABEL
templates.env.globals["acao_nlb"] = nlb.ACAO_LABEL
templates.env.globals["cz"] = customizacao
templates.env.globals["portal"] = portal
templates.env.globals["sqlmon"] = sqlmon

# Acao gravada no audit_log -> texto da tela de auditoria (a chave segue no title)
AUDIT_LABEL = {
    "login": "entrou", "login_fail": "senha errada", "logout": "saiu",
    "password_change": "trocou a senha", "password_change_fail": "troca de senha recusada",
    "profile_update": "editou o perfil", "config_update": "mudou as configurações",
    "user_create": "criou usuário", "user_update": "editou usuário", "user_delete": "excluiu usuário",
    "user_password_reset": "redefiniu senha de usuário",
    "service_start": "iniciou serviço", "service_stop": "parou serviço", "service_restart": "reiniciou serviço",
    "logoff": "encerrou sessão", "jobrunner_kill": "encerrou processo de job",
    "jobrunner_kill_auto": "encerrou processo de job (automático)",
    "manutencao_iniciar": "abriu manutenção", "manutencao_encerrar": "encerrou manutenção",
    "inventory_collect": "pediu leitura do inventário", "catalog_add": "registrou versão",
    "catalog_bind": "vinculou pacote", "catalog_delete": "excluiu versão", "catalog_scan": "leu o repositório",
    "install_task": "instalação concluída", "install_task_create": "pediu instalação",
    "install_task_cancel": "cancelou instalação",
    "nlb_drain": "tirou do balanceamento", "nlb_rejoin": "devolveu ao balanceamento",
    "nlb_hold": "balanceamento: manutenção", "nlb_release": "balanceamento: liberou",
    "nlb_drain_recusado": "saída do balanceamento recusada",
    "nlb_incus_ok": "hypervisor respondendo", "nlb_incus_falhou": "hypervisor com falha",
}


def _acao_audit(acao: str) -> str:
    if acao in AUDIT_LABEL:
        return AUDIT_LABEL[acao]
    if acao.startswith("nlb_"):
        return "balanceamento: " + _problema_label(acao[4:]).lower()
    if acao.startswith("reinicio_"):
        return "reinício: " + _problema_label(acao[9:]).lower()
    return acao


templates.env.globals["acao_audit"] = _acao_audit


def _problema_label(chave: str) -> str:
    if chave.startswith("svc:"):
        return "Serviço " + chave[4:]
    if chave.startswith("agente:"):
        return "Agente " + chave[7:]
    if chave.startswith("broker:"):
        return "Broker do RM (" + chave[7:] + ")"
    if chave.startswith("PADRAO:"):
        return "Configuração diferente: " + {
            "security_layer": "segurança do RDP", "nla": "NLA do RDP",
            "1149": "registro de login do RDP", "elastic": "agente do Elastic",
            "rdp_tls": "TLS do RDP", "min_encryption": "criptografia do RDP"}.get(chave[7:], chave[7:])
    for prefixo, rotulo in (("SQLBKPRM:", "Backup do banco do RM "), ("SQLBKP:", "Backup do banco "),
                            ("SQLLOG:", "Log do banco "), ("SQLLAT:", "Disco lento para o banco "),
                            ("SQLAGENT:", "Job do SQL Agent ")):
        if chave.startswith(prefixo):
            return rotulo + chave[len(prefixo):]
    if chave.startswith("jobrunner-kill:"):
        return "Processo de job encerrado (PID " + chave[15:] + ")"
    if chave.startswith("jobrunner-crit:"):
        return "Processo de job estourando a memória (PID " + chave[15:] + ")"
    if chave.startswith("jobrunner:"):
        return "Processo de job crescendo (PID " + chave[10:] + ")"
    return PROBLEMA_LABEL.get(chave, chave)


@app.get("/ocorrencias", response_class=HTMLResponse)
def ocorrencias_page(request: Request):
    """Central de ocorrencias: o que esta aberto agora, o que ja aconteceu e os
    eventos do Windows por tras.

    A tela era so um despejo do log de eventos do Windows - informacao que o
    proprio servidor ja mostra e que ninguem consulta de proposito. O que falta
    responder e "o que esta quebrado agora" e "isso ja tinha acontecido?", e as
    duas respostas estao no alerts_log somado aos problemas da ultima coleta.
    """
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    try:
        horas = min(max(int(request.query_params.get("h", 48)), 1), 720)
    except ValueError:
        horas = 48
    alvo = request.query_params.get("server") or ""

    th = _thresholds()
    ref = scheduler.broker_reference(th.get("broker_history_days"))
    estado = db.broker_estado()
    filas = db.fila_hist(max(1, int(th.get("jobs_stuck_checks", 3) or 1)))
    abertos: list[dict] = []
    eventos: list[dict] = []
    for r in db.latest_per_server():
        nome = r["server"]
        if alvo and nome != alvo:
            continue
        streak = None if r.get("reachable") else db.fail_streak(nome)
        for chave, texto in scheduler.problems(r, th, streak, ref.get(nome),
                                               estado.get(nome), filas.get(nome)).items():
            abertos.append({"server": nome, "key": chave, "label": _problema_label(chave),
                            "text": texto, "crit": scheduler.critico(chave),
                            "notifica": scheduler.notifica(chave), "ts": r.get("ts")})
        for e in (r.get("events") or []):
            eventos.append({"server": nome, **e})
    abertos.sort(key=lambda a: (not a["crit"], a["server"]))

    hist = []
    for a in db.recent_alerts(horas, 500, alvo or None):
        hist.append({**a, "label": _problema_label(a["problem"]),
                     "crit": scheduler.critico(a["problem"])})
    return templates.TemplateResponse(
        "ocorrencias.html",
        {"request": request, "abertos": abertos, "rows": eventos, "hist": hist,
         "horas": horas, "alvo": alvo, "version": __version__},
    )


def _nlb_redirect(request: Request, msg: str) -> RedirectResponse:
    request.session["nflash"] = msg
    return RedirectResponse("/nlb", status_code=303)


@app.get("/fontes", response_class=HTMLResponse)
def fontes_page(request: Request):
    """De onde veio cada dado de cada servidor no ultimo ciclo: WinRM ou Elastic."""
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    inv = STATE["inv"]
    cfg = elastic.settings_for(inv.defaults)
    est = fontes.estado()
    agora = time.time()
    linhas = []
    for srv in inv.servers:
        f = est.get("servidores", {}).get(srv.name) or {}
        visto = f.get("elastic_visto")
        linhas.append({"nome": srv.name, "host": srv.host, "f": f,
                       "es_idade": (agora - visto) if visto else None,
                       "es_fresco": bool(visto and agora - visto <= float(cfg.get("max_age_sec") or 180))})
    # Padronizacao: o que a ultima coleta de cada servidor acusou, e a
    # configuracao de RDP dos nos do NLB lado a lado
    ultimas = {c["server"]: c for c in db.latest_per_server()}
    divergencias = []
    nos_nlb = []
    for srv in inv.servers:
        c = ultimas.get(srv.name) or {}
        for chave, texto in (c.get("padrao") or {}).items():
            divergencias.append({"server": srv.name, "label": _problema_label(chave), "texto": texto})
        if srv.nlb:
            n = c.get("nlb") or {}
            nos_nlb.append({"nome": srv.name, "n": n, "padrao": c.get("padrao") or {},
                            "reachable": bool(c.get("reachable"))})
    return templates.TemplateResponse(
        "fontes.html",
        {"request": request, "linhas": linhas, "ts": est.get("ts"), "topo": _fontes_topo(),
         "divergencias": divergencias, "nos_nlb": nos_nlb,
         "es_ativo": elastic.ativo(cfg), "es_url": cfg.get("url"), "es_erro": elastic.erro_atual(),
         "es_ok_ts": elastic.saude().get("ok_ts"), "es_cfg": cfg, "version": __version__})


@app.get("/bancos", response_class=HTMLResponse)
def bancos_page(request: Request):
    """SQL Server de cada banco do RM (app/sqlmon.py): bloqueios, consultas
    longas, esperas, disco, log, backups e jobs do Agent da ultima coleta."""
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    inv = STATE["inv"]
    latest = {r["server"]: r for r in db.latest_per_server()}
    bancos = []
    for srv in inv.servers:
        if not srv.sql:
            continue
        d = latest.get(srv.name) or {}
        bancos.append({"nome": srv.name, "titulo": nomes.titulo(srv.name),
                       "ambiente": inv.environments.get(srv.env, srv.env) or "banco",
                       "sql": d.get("sql"), "alcancavel": bool(d.get("reachable")) or not d,
                       "erro_winrm": d.get("error")})
    return templates.TemplateResponse(
        "bancos.html", {"request": request, "bancos": bancos, "th": _thresholds(), "version": __version__})


@app.get("/nlb", response_class=HTMLResponse)
def nlb_page(request: Request):
    """Estado de cada no do NLB, o que a automacao enxerga e o que faria."""
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    inv = STATE["inv"]
    cfg = nlb.settings_for(inv.defaults)
    agora = time.time()
    coletas = {r["server"]: r for r in db.latest_per_server()}
    vistas = nlb.views_from(inv, coletas, agora)
    estado_nlb = nlb.load_state() or {}
    estado = estado_nlb.get("nodes", {})
    em_manut = manutencao.ativas(agora)
    nos = []
    for v in vistas:
        st = estado.get(v["name"], {})
        nos.append({
            **v, "st": st,
            "status_label": nlb.status_label(v.get("status")),
            "ativo": v.get("status") in nlb.ATIVOS,
            "fora": v.get("status") in nlb.FORA,
            "sinais": nlb.sick_reasons(v, vistas, cfg, st, agora),
            "hold": bool(st.get("hold")) or v["name"] in cfg["hold"] or v["name"] in em_manut,
            "ts": (coletas.get(v["name"]) or {}).get("ts"),
        })
    hist = [a for a in db.recent_alerts(24 * 7, 300) if a.get("kind") == "nlb"]
    for a in hist:
        a["label"] = _problema_label(a["problem"])
    return templates.TemplateResponse(
        "nlb.html",
        {"request": request, "nos": nos, "cfg": cfg, "hist": hist[:80],
         "incus": estado_nlb.get("incus"), "incus_on": incus.configurado(cfg),
         "flash": request.session.pop("nflash", None), "version": __version__})


@app.post("/nlb/acao")
async def nlb_acao(request: Request):
    """Acao manual num no do NLB (admin, auditada).

    drain/rejoin executam no host e exigem o nome do servidor digitado, como as
    instalacoes; hold/release so ligam e desligam a manutencao no RMon.
    """
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    nome = form.get("server") or ""
    acao = form.get("action") or ""
    if acao in ("drain", "rejoin") and not nomes.confere(form.get("confirm") or "", nome):
        return _nlb_redirect(request, "Para tirar ou devolver ao balanceamento, digite o nome do "
                                      "servidor como aparece na tela. Nada foi feito.")
    coletas = {r["server"]: r for r in db.latest_per_server()}
    ok, msg = await run_in_threadpool(nlb.manual, STATE["inv"], coletas, nome, acao,
                                      request.session.get("user") or "?")
    log.warning("NLB manual %s %s por %s -> %s (%s)", acao, nome,
                request.session.get("user"), ok, msg)
    rotulo = {"drain": "tirar do balanceamento", "rejoin": "devolver ao balanceamento",
              "hold": "manutenção", "release": "liberar para a automação"}.get(acao, acao)
    return _nlb_redirect(request, f"{nomes.titulo(nome)} — {rotulo}: "
                                  f"{'feito' if ok else 'NÃO FEITO'}. {msg}")


@app.get("/profile", response_class=HTMLResponse)
def profile_get(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    u = db.get_user(request.session["user"])
    return templates.TemplateResponse(
        "profile.html",
        {"request": request, "u": u, "ok": request.query_params.get("ok"),
         "erro": request.query_params.get("erro"), "min_senha": MIN_SENHA, "version": __version__})


@app.post("/profile")
async def profile_post(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    form = await request.form()
    db.update_profile(request.session["user"], (form.get("full_name") or "").strip(), (form.get("email") or "").strip())
    db.audit(request.session["user"], "profile_update", None, _ip(request))
    return RedirectResponse("/profile?ok=1", status_code=303)


@app.get("/logs", response_class=HTMLResponse)
def logs_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    return templates.TemplateResponse("logs.html", {"request": request, "audit": db.recent_audit(500), "version": __version__})


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    ui = db.get_config("ui", {}) or {}
    return templates.TemplateResponse(
        "admin.html",
        {"request": request, "users": db.list_users(), "ok": request.query_params.get("ok"),
         "ui": {"refresh": ui.get("refresh", 60), "theme": ui.get("theme", "dark"),
                "tv_refresh": ui.get("tv_refresh", 15)},
         # o formulario mostra o valor EFETIVO (default < YAML < painel), senao
         # salvar sem mexer no campo apagaria o que veio do inventario
         "alerts": _thresholds(),
         "version": __version__},
    )


@app.post("/admin/config")
async def admin_config(request: Request):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()

    def _int(name, dflt, lo, hi):
        try:
            return max(lo, min(hi, int(form.get(name) or dflt)))
        except ValueError:
            return dflt
    theme = form.get("theme", "dark")
    db.set_config("ui", {"refresh": _int("refresh", 60, 10, 3600),
                         "theme": theme if theme in ("dark", "light") else "dark",
                         "tv_refresh": _int("tv_refresh", 15, 5, 600)})
    db.set_config("alerts", {"disk_pct": _int("disk_pct", 90, 1, 100), "mem_pct": _int("mem_pct", 90, 1, 100),
                             "app_ms": _int("app_ms", 3000, 100, 60000),
                             "down_after": _int("down_after", 3, 1, 10),
                             "jobs_failed": _int("jobs_failed", 3, 1, 1000),
                             "jobs_stuck_min": _int("jobs_stuck_min", 30, 5, 1440),
                             "jobs_stuck_jobs": _int("jobs_stuck_jobs", 2, 1, 1000),
                             "jobs_stuck_checks": _int("jobs_stuck_checks", 3, 1, 20),
                             "jobs_orphan_min": _int("jobs_orphan_min", 360, 30, 10080),
                             "jobs_all_failed": _int("jobs_all_failed", 10, 1, 1000),
                             "jobs_carga_min": _int("jobs_carga_min", 2, 0, 1000),
                             "jobs_carga_janela_min": _int("jobs_carga_janela_min", 720, 30, 10080),
                             "jobrunner_warn_gb": _int("jobrunner_warn_gb", 4, 0, 512),
                             "jobrunner_gb": _int("jobrunner_gb", 8, 0, 512),
                             "jobrunner_kill_gb": _int("jobrunner_kill_gb", 4, 0, 512),
                             "jobrunner_kill_mb_min": _int("jobrunner_kill_mb_min", 400, 0, 100000),
                             "jobrunner_kill_min_mb": _int("jobrunner_kill_min_mb", 768, 0, 524288),
                             "jobrunner_kill_carga_mb": _int("jobrunner_kill_carga_mb", 150, 0, 524288),
                             "jobrunner_kill_carga_s": _int("jobrunner_kill_carga_s", 60, 0, 240),
                             "lembrete_h": _int("lembrete_h", 4, 0, 72),
                             "confirma_min": _int("confirma_min", 5, 0, 120),
                             "down_vivo_min": _int("down_vivo_min", 15, 0, 240),
                             "resumo_hora": _int("resumo_hora", 8, -1, 23),
                             "boot_janela_min": _int("boot_janela_min", 30, 5, 240),
                             "boot_iniciar_min": _int("boot_iniciar_min", 10, 0, 240),
                             "autocorrecao_teto_min": _int("autocorrecao_teto_min", 30, 5, 240),
                             "portal_reciclar": _int("portal_reciclar", 1, 0, 1)})
    _apply_ui_globals()
    db.audit(request.session.get("user"), "config_update", None, _ip(request))
    return RedirectResponse("/admin?ok=1", status_code=303)


# ---------- gerenciamento de usuarios (admin) ----------
USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,31}$")
MIN_SENHA = 8


def _flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session["uflash"] = {"kind": kind, "msg": msg}


def _users_redirect(request: Request, msg: str, kind: str = "ok") -> RedirectResponse:
    _flash(request, msg, kind)
    return RedirectResponse("/admin/usuarios", status_code=303)


def _check_password(pw: str, pw2: str) -> str | None:
    """Retorna mensagem de erro ou None."""
    if len(pw) < MIN_SENHA:
        return f"A senha deve ter ao menos {MIN_SENHA} caracteres."
    if pw != pw2:
        return "As senhas não conferem."
    return None


@app.get("/admin/usuarios", response_class=HTMLResponse)
def users_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    return templates.TemplateResponse(
        "users.html",
        {"request": request, "users": db.list_users(), "me": request.session["user"],
         "flash": request.session.pop("uflash", None), "min_senha": MIN_SENHA,
         "version": __version__},
    )


@app.post("/admin/usuarios/criar")
async def users_create(request: Request):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    username = (form.get("username") or "").strip()
    role = form.get("role") if form.get("role") in ("admin", "viewer") else "viewer"
    pw, pw2 = form.get("password") or "", form.get("password2") or ""

    if not USERNAME_RE.match(username):
        return _users_redirect(request, "Login inválido: use 3 a 32 caracteres (letras, números, . _ -).", "err")
    erro = _check_password(pw, pw2)
    if erro:
        return _users_redirect(request, erro, "err")
    criado = db.insert_user(username, hash_password(pw), role,
                            (form.get("full_name") or "").strip(), (form.get("email") or "").strip())
    if not criado:
        return _users_redirect(request, f"Já existe um usuário com o login '{username}'.", "err")
    db.audit(request.session["user"], "user_create", f"{username} ({role})", _ip(request))
    return _users_redirect(request, f"Usuário '{username}' criado.")


@app.post("/admin/usuarios/{username}/editar")
async def users_update(request: Request, username: str):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    alvo = db.get_user(username)
    if not alvo:
        return _users_redirect(request, "Usuário não encontrado.", "err")
    form = await request.form()
    role = form.get("role") if form.get("role") in ("admin", "viewer") else alvo["role"]
    active = form.get("active") == "on"

    # nunca deixar o painel sem nenhum admin ativo
    if (alvo["role"] == "admin" and alvo["active"]) and (role != "admin" or not active) \
            and db.count_active_admins(exclude=username) == 0:
        return _users_redirect(request, "Este é o único administrador ativo: mantenha o papel admin e a conta ativa.", "err")

    db.update_user(username, (form.get("full_name") or "").strip(),
                   (form.get("email") or "").strip(), role, active)
    db.audit(request.session["user"], "user_update",
             f"{username} -> {role}, {'ativo' if active else 'inativo'}", _ip(request))
    if username == request.session["user"]:
        request.session["role"] = role
    return _users_redirect(request, f"Usuário '{username}' atualizado.")


@app.post("/admin/usuarios/{username}/senha")
async def users_password(request: Request, username: str):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    if not db.get_user(username):
        return _users_redirect(request, "Usuário não encontrado.", "err")
    form = await request.form()
    erro = _check_password(form.get("password") or "", form.get("password2") or "")
    if erro:
        return _users_redirect(request, erro, "err")
    db.set_password(username, hash_password(form.get("password")))
    db.audit(request.session["user"], "user_password_reset", username, _ip(request))
    return _users_redirect(request, f"Senha de '{username}' redefinida.")


@app.post("/admin/usuarios/{username}/excluir")
async def users_delete(request: Request, username: str):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    if not db.get_user(username):
        return _users_redirect(request, "Usuário não encontrado.", "err")
    if username == request.session["user"]:
        return _users_redirect(request, "Você não pode excluir a própria conta.", "err")
    if db.count_active_admins(exclude=username) == 0:
        return _users_redirect(request, "Não é possível excluir o único administrador ativo.", "err")
    db.delete_user(username)
    db.audit(request.session["user"], "user_delete", username, _ip(request))
    return _users_redirect(request, f"Usuário '{username}' excluído.")


@app.post("/profile/senha")
async def profile_password(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    username = request.session["user"]
    form = await request.form()
    u = db.get_user(username)
    if not u or not verify_password(form.get("atual") or "", u["password_hash"]):
        db.audit(username, "password_change_fail", "senha atual incorreta", _ip(request))
        return RedirectResponse(f"/profile?erro={quote('A senha atual esta incorreta.')}", status_code=303)
    erro = _check_password(form.get("password") or "", form.get("password2") or "")
    if erro:
        return RedirectResponse(f"/profile?erro={quote(erro)}", status_code=303)
    db.set_password(username, hash_password(form.get("password")))
    db.audit(username, "password_change", None, _ip(request))
    return RedirectResponse("/profile?ok=senha", status_code=303)


@app.get("/sessions", response_class=HTMLResponse)
def sessions_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    inv = STATE["inv"]
    results: dict[str, dict] = {}
    if inv.servers:
        with ThreadPoolExecutor(max_workers=min(8, len(inv.servers))) as pool:
            futs = {pool.submit(list_sessions, s, inv.winrm): s for s in inv.servers}
            for fut, srv in futs.items():
                try:
                    results[srv.name] = fut.result()
                except Exception as exc:  # noqa: BLE001
                    results[srv.name] = {"error": f"{exc}", "sessions": []}
    rows = [{"cfg": s, "res": results.get(s.name, {"error": None, "sessions": []})} for s in inv.servers]
    total = sum(len(r["res"]["sessions"]) for r in rows)
    flash = request.session.pop("flash", None)
    return templates.TemplateResponse(
        "sessions.html",
        # ?server= e ?user= chegam de links de outras telas (cartao do servidor,
        # ranking de solicitantes de job): a tela abre ja filtrada.
        {"request": request, "rows": rows, "total": total, "flash": flash,
         "f_server": request.query_params.get("server") or "",
         "f_user": request.query_params.get("user") or "",
         "pode_encerrar": _role(request) == "admin", "version": __version__},
    )


@app.post("/api/sessions/logoff")
async def api_sessions_logoff(request: Request):
    """Encerra UMA sessao e responde em JSON.

    Uma chamada por sessao (e nao um POST com a lista inteira) porque encerrar
    sessao e lento e pode falhar host a host: assim a tela mostra a barra
    andando e diz exatamente qual falhou, em vez de recarregar em silencio no
    fim de tudo.
    """
    if not _is_authed(request):
        return JSONResponse({"ok": False, "msg": "sessão expirada"}, status_code=401)
    if _role(request) != "admin":
        return JSONResponse({"ok": False, "msg": "ação requer perfil admin"}, status_code=403)
    form = await request.form()
    server_name, _, sid = str(form.get("target") or "").partition("|")
    srv = {s.name: s for s in STATE["inv"].servers}.get(server_name)
    if not srv:
        return JSONResponse({"ok": False, "msg": "servidor desconhecido"}, status_code=404)
    ok, msg = logoff_session(srv, STATE["inv"].winrm, sid)
    db.audit(request.session.get("user"), "logoff",
             f"{server_name}#{sid} -> {'ok' if ok else 'falhou'}: {msg}", _ip(request))
    log.info("logoff %s sessão %s por %s -> %s (%s)", server_name, sid,
             request.session.get("user"), ok, msg)
    return JSONResponse({"ok": ok, "msg": msg, "server": server_name, "id": sid})


@app.post("/sessions/logoff")
async def sessions_logoff(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        request.session["flash"] = "Ação requer perfil admin."
        return RedirectResponse("/sessions", status_code=303)
    form = await request.form()
    targets = form.getlist("target")  # cada item: "server|id"
    inv = STATE["inv"]
    by_name = {s.name: s for s in inv.servers}
    ok_count = 0
    fails: list[str] = []
    for t in targets:
        server_name, _, sid = str(t).partition("|")
        srv = by_name.get(server_name)
        if not srv:
            continue
        success, msg = logoff_session(srv, inv.winrm, sid)
        if success:
            ok_count += 1
            log.info("logoff %s sessão %s por %s", server_name, sid, request.session.get("user"))
        else:
            fails.append(f"{server_name}#{sid}: {msg}")
            log.warning("logoff FALHOU %s sessão %s: %s", server_name, sid, msg)
    parts = []
    if ok_count:
        parts.append(f"{ok_count} sessão(ões) encerrada(s).")
    if fails:
        parts.append("Falhas: " + "; ".join(fails))
    if not targets:
        parts.append("Nenhuma sessão selecionada.")
    db.audit(request.session.get("user"), "logoff", " ".join(parts), _ip(request))
    request.session["flash"] = " ".join(parts)
    return RedirectResponse("/sessions", status_code=303)


# ---------- inventario de software (pacotes/versoes por host) ----------
def _ambiente_escolhido(request: Request) -> tuple[str, list]:
    """Ambiente da tela e os servidores dele.

    O inventario e comparado **dentro** de um ambiente: SGE/Financeiro e RH sao
    instalacoes separadas do RM e misturar as duas so gera divergencia falsa.
    Sem ambiente configurado, cai no comportamento antigo (todos juntos).
    """
    inv = STATE["inv"]
    ambientes = inv.envs()
    validos = {e for e, _ in ambientes}
    pedido = request.query_params.get("ambiente") or ""
    escolhido = pedido if pedido in validos else (ambientes[0][0] if ambientes else "")
    # servidor de banco nao tem RM instalado: fica fora do inventario (poll_inventory)
    return escolhido, [s for s in inv.servers_of(escolhido) if s.role != "db"]


def _catalogo_do_ambiente(catalogo: list[dict], ambiente: str, validos: set[str]) -> list[dict]:
    """Pacotes que valem para este ambiente.

    A subpasta do repositorio serve de marcador: um arquivo em `pacotes/rh/` e
    do RH e nao aparece como disponivel para o Financeiro. Arquivo solto na
    raiz vale para todos.
    """
    return [e for e in catalogo
            if not e.get("pasta") or e["pasta"] not in validos or e["pasta"] == ambiente]


def _agrupar_por_fonte(linhas: list[dict]) -> list[dict]:
    """Quebra a matriz em secoes por fonte (produto, customizacao, biblioteca...).

    Uma lista unica de centenas de itens nao se le: o nome de uma biblioteca e o
    de uma customizacao se parecem, e sem a secao a tela vira um paredao. As
    linhas ja chegam ordenadas por fonte, entao aqui so se corta a fita.
    """
    secoes: list[dict] = []
    for linha in linhas:
        fonte = linha["source"]
        if not secoes or secoes[-1]["fonte"] != fonte:
            secoes.append({"fonte": fonte,
                           "label": inventory.GRUPO_LABEL.get(fonte, fonte),
                           "linhas": []})
        secoes[-1]["linhas"].append(linha)
    for secao in secoes:
        secao["problemas"] = sum(1 for l in secao["linhas"]
                                 if l["drift"] or l["parcial"] or l["atualizavel"])
    return secoes


def _pacotes_ctx(request: Request) -> dict:
    """Contexto comum das telas de inventario: matriz, filtros e ultima coleta."""
    inv = STATE["inv"]
    q = request.query_params
    fonte = q.get("fonte") if q.get("fonte") in inventory.FONTES else "totvs"
    filtros = ("todos", "atualizavel", "drift", "ausentes", "problemas")
    filtro = q.get("filtro") if q.get("filtro") in filtros else "todos"
    busca = (q.get("q") or "").strip()[:80]
    ambiente, srvs = _ambiente_escolhido(request)
    ambientes = inv.envs()
    servidores = [s.name for s in srvs]
    papeis = {s.name: s.role for s in srvs}
    servidor = q.get("servidor") if q.get("servidor") in servidores else ""
    vis = q.get("vis") if q.get("vis") in ("resumo", "matriz") else "resumo"
    catalogo = _catalogo_do_ambiente(db.list_catalog(), ambiente,
                                     {e for e, _ in ambientes})
    linhas = inventory.build_matrix(db.all_packages(), servidores, fonte=fonte,
                                    busca=busca, filtro=filtro, servidor=servidor,
                                    disponivel=packages.available_by_key(catalogo),
                                    papeis=papeis)
    runs = db.inventory_runs()
    return {
        "request": request, "servidores": servidores, "linhas": linhas, "runs": runs,
        "grupos": _agrupar_por_fonte(linhas), "vis": vis,
        "fonte": fonte, "filtro": filtro, "busca": busca, "servidor": servidor,
        "ambiente": ambiente, "ambientes": ambientes, "papeis": papeis,
        "ambiente_hosts": {e: len(inv.servers_of(e)) for e, _ in ambientes},
        "ambiente_label": dict(ambientes).get(ambiente, ambiente),
        "resumo": {
            "pacotes": len(linhas),
            "drift": sum(1 for l in linhas if l["drift"]),
            "parcial": sum(1 for l in linhas if l["parcial"]),
            "sem_coleta": [s for s in servidores if s not in runs],
            "falhas": [s for s, r in runs.items() if not r["ok"]],
            "atualizavel": sum(1 for l in linhas if l["atualizavel"]),
            "catalogo": len(catalogo),
            "sem_vinculo": sum(1 for e in catalogo if not e["pkg_key"]),
        },
        "version": __version__,
    }


@app.get("/pacotes", response_class=HTMLResponse)
def pacotes_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    ctx = _pacotes_ctx(request)
    ctx["flash"] = request.session.pop("pflash", None)
    return templates.TemplateResponse("pacotes.html", ctx)


@app.get("/pacotes.csv")
def pacotes_csv(request: Request):
    """Inventario achatado (um pacote por linha, por servidor) para planilha."""
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    import csv
    import io as _io
    buf = _io.StringIO()
    w = csv.writer(buf, delimiter=";")
    inv = STATE["inv"]
    meta = {s.name: (s.env, s.role) for s in inv.servers}
    w.writerow(["servidor", "ambiente", "papel", "pacote", "versao", "fabricante",
                "arquitetura", "fonte", "instalado_em", "data_estimada", "detalhe"])
    for r in db.all_packages():
        data = r["install_date"] or (r["first_seen"].date() if r.get("first_seen") else None)
        env, papel = meta.get(r["server"], ("", ""))
        w.writerow([r["server"], env, papel, r["name"], r["version"] or "",
                    r["publisher"] or "", r["arch"] or "", r["source"], data or "",
                    "sim" if not r["install_date"] else "nao", r["detail"] or ""])
    from fastapi.responses import Response
    return Response(
        buf.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="rmon-pacotes.csv"'})


@app.get("/pacotes/mudancas", response_class=HTMLResponse)
def pacotes_mudancas(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    inv = STATE["inv"]
    ambiente, srvs = _ambiente_escolhido(request)
    servidores = [s.name for s in srvs]
    q = request.query_params
    servidor = q.get("servidor") if q.get("servidor") in servidores else ""
    try:
        dias = min(max(int(q.get("dias", 90)), 1), 365)
    except ValueError:
        dias = 90
    eventos = [e for e in db.recent_package_events(limit=800, server=servidor or None,
                                                   days=dias)
               if e["server"] in set(servidores)][:500]
    return templates.TemplateResponse(
        "pacotes_mudancas.html",
        {"request": request, "eventos": eventos, "servidores": servidores,
         "servidor": servidor, "dias": dias, "labels": inventory.EVENT_LABEL,
         "ambiente": ambiente, "ambientes": inv.envs(), "version": __version__})


@app.post("/pacotes/coletar")
def pacotes_coletar(request: Request):
    """Forca uma coleta de inventario fora da cadencia (admin).

    Roda em thread: varrer o registro de todos os hosts leva mais tempo do que
    o navegador espera por uma resposta.
    """
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    inv, settings = STATE["inv"], _settings()
    threading.Thread(target=poll_inventory, args=(inv, settings), daemon=True).start()
    db.audit(request.session.get("user"), "inventory_collect", None, _ip(request))
    request.session["pflash"] = ("Coleta de inventário disparada. "
                                "Atualize a página em alguns instantes.")
    return RedirectResponse("/pacotes", status_code=303)


# ---------- catalogo de versoes disponiveis (pacotes baixados do TDN) ----------
def _itens_do_inventario() -> list[dict]:
    """Itens distintos do inventario, para vincular um pacote baixado a um deles."""
    vistos: dict[str, str] = {}
    for r in db.all_packages():
        vistos.setdefault(r["pkg_key"], r["name"])
    return [{"key": k, "name": n} for k, n in sorted(vistos.items(), key=lambda x: x[1].lower())]


@app.get("/pacotes/catalogo", response_class=HTMLResponse)
def catalogo_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    catalogo = db.list_catalog()
    instalado = {}
    for r in db.all_packages():
        atual = instalado.get(r["pkg_key"])
        if atual is None or inventory.compare_versions(r["version"], atual) > 0:
            instalado[r["pkg_key"]] = r["version"]
    return templates.TemplateResponse(
        "catalogo.html",
        {"request": request, "catalogo": catalogo, "itens": _itens_do_inventario(),
         "instalado": instalado, "pasta": _settings().packages_dir,
         "flash": request.session.pop("cflash", None), "version": __version__})


def _catalogo_redirect(request: Request, msg: str) -> RedirectResponse:
    request.session["cflash"] = msg
    return RedirectResponse("/pacotes/catalogo", status_code=303)


@app.post("/pacotes/catalogo/manual")
async def catalogo_manual(request: Request):
    """Registra a mao uma versao disponivel (o que o nome do arquivo nao revela)."""
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    produto = (form.get("produto") or "").strip()[:200]
    versao = (form.get("version") or "").strip()[:80]
    if not produto or not versao:
        return _catalogo_redirect(request, "Informe produto e versão.")
    if not re.fullmatch(r"[0-9][0-9.]{0,78}[0-9]", versao):
        return _catalogo_redirect(request, "Versão inválida: use apenas números e pontos.")

    url = (form.get("url") or "").strip()[:400]
    if url and not url.startswith(("http://", "https://")):
        return _catalogo_redirect(request, "O link deve comecar com http:// ou https://.")
    db.insert_manual_catalog(produto, versao, (form.get("pkg_key") or "").strip() or None,
                             url or None, (form.get("nota") or "").strip()[:300] or None)
    db.audit(request.session["user"], "catalog_add", f"{produto} {versao}", _ip(request))
    return _catalogo_redirect(request, f"Versão {versao} de '{produto}' registrada.")


@app.post("/pacotes/catalogo/{entry_id}/excluir")
def catalogo_delete(request: Request, entry_id: int):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    db.delete_catalog(entry_id)
    db.audit(request.session["user"], "catalog_delete", str(entry_id), _ip(request))
    return _catalogo_redirect(request, "Entrada removida.")


@app.post("/pacotes/catalogo/vincular")
async def catalogo_vincular(request: Request):
    """Diz a que item do inventario um pacote baixado se refere.

    O vinculo e por nome de produto, nao pela linha do catalogo: as entradas do
    repositorio sao reescritas a cada varredura, e o vinculo precisa sobreviver
    a isso (e valer para a proxima versao do mesmo pacote).
    """
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    produto = (form.get("produto") or "").strip()
    pkg_key = (form.get("pkg_key") or "").strip()
    chave = packages.match_key(produto)
    if not chave:
        return _catalogo_redirect(request, "Produto inválido.")
    vinculos = dict(db.get_config("catalog_bind", {}) or {})
    if pkg_key:
        vinculos[chave] = pkg_key
    else:
        vinculos.pop(chave, None)
    db.set_config("catalog_bind", vinculos)
    scan_packages(_settings())
    db.audit(request.session["user"], "catalog_bind", f"{produto} -> {pkg_key or '(nenhum)'}",
             _ip(request))
    return _catalogo_redirect(request, f"Vinculo de '{produto}' atualizado.")


@app.post("/pacotes/catalogo/varrer")
def catalogo_varrer(request: Request):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    n = scan_packages(_settings())
    db.audit(request.session["user"], "catalog_scan", f"{n} arquivo(s)", _ip(request))
    return _catalogo_redirect(request, f"Repositório lido: {n} arquivo(s).")


# ---------- fila de instalacao (F4) ----------
TASK_LABEL = {"pending": "na fila", "running": "executando", "ok": "concluída",
              "failed": "falhou", "blocked": "bloqueada", "canceled": "cancelada"}
templates.env.globals["task_label"] = TASK_LABEL
templates.env.globals["texto_broker"] = execution.texto_broker


def _exec_cfg() -> dict:
    return execution.settings_for(STATE["inv"].defaults)


@app.get("/pacotes/tarefas", response_class=HTMLResponse)
def tarefas_page(request: Request):
    if not _is_authed(request):
        return RedirectResponse("/login", status_code=302)
    if _role(request) != "admin":
        return HTMLResponse("Acesso restrito a administradores.", status_code=403)
    inv = STATE["inv"]
    cfg = _exec_cfg()
    catalogo = [e for e in db.list_catalog() if e["arquivo"]]
    return templates.TemplateResponse(
        "tarefas.html",
        {"request": request, "tarefas": db.list_tasks(60),
         "servidores": [s.name for s in inv.servers], "catalogo": catalogo,
         "acoes": execution.actions_for(inv.defaults),
         "cfg": {"enabled": bool(cfg.get("enabled")), "hosts": list(cfg.get("hosts") or []),
                 "window": cfg.get("window") or "", "max_sessions": cfg.get("max_sessions", 0),
                 "base_url": cfg.get("base_url") or "", "temp_dir": cfg.get("temp_dir")},
         "flash": request.session.pop("tflash", None), "version": __version__})


def _tarefas_redirect(request: Request, msg: str) -> RedirectResponse:
    request.session["tflash"] = msg
    return RedirectResponse("/pacotes/tarefas", status_code=303)


@app.post("/pacotes/tarefas")
async def tarefas_criar(request: Request):
    """Enfileira uma tarefa.

    O modo real so passa com a trava mestra ligada, o host na lista de liberados
    e o nome do host digitado a mao - as tres coisas, sempre. Na duvida, cai
    para o pre-voo, que nao executa nada.
    """
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    form = await request.form()
    inv = STATE["inv"]
    servidor = form.get("server") or ""
    if servidor not in {s.name for s in inv.servers}:
        return _tarefas_redirect(request, "Servidor desconhecido.")
    acao = form.get("action") or ""
    if acao not in execution.actions_for(inv.defaults):
        return _tarefas_redirect(request, "Ação fora do catálogo permitido.")
    try:
        entrada_id = int(form.get("catalog_id") or 0)
    except ValueError:
        entrada_id = 0
    entrada = next((e for e in db.list_catalog() if e["id"] == entrada_id and e["arquivo"]), None)
    if not entrada:
        return _tarefas_redirect(request, "Pacote não encontrado no repositório.")

    modo = "dry_run"
    if form.get("mode") == "real":
        cfg = _exec_cfg()
        if not cfg.get("enabled"):
            return _tarefas_redirect(
                request, "Execução real está desligada (execution.enabled). "
                         "Nada foi enfileirado.")
        if servidor not in (cfg.get("hosts") or []):
            return _tarefas_redirect(
                request, f"{nomes.titulo(servidor)} não está em execution.hosts. Nada foi enfileirado.")
        if not nomes.confere(form.get("confirm") or "", servidor):
            return _tarefas_redirect(
                request, "Para executar de verdade, digite o nome do host exatamente "
                         "como aparece no painel. Nada foi enfileirado.")
        modo = "real"

    task_id = db.create_task(servidor, entrada["produto"], entrada["version"],
                             entrada["arquivo"], entrada["pkg_key"], acao, modo,
                             request.session["user"])
    db.audit(request.session["user"], "install_task_create",
             f"#{task_id} {servidor} {entrada['produto']} {entrada['version']} "
             f"({acao}, {modo})", _ip(request))
    return _tarefas_redirect(
        request, f"Tarefa #{task_id} na fila "
                 f"({'EXECUÇÃO REAL' if modo == 'real' else 'pré-voo, sem executar'}).")


@app.post("/pacotes/tarefas/{task_id}/cancelar")
def tarefas_cancelar(request: Request, task_id: int):
    if not _is_authed(request) or _role(request) != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    if db.cancel_task(task_id):
        db.audit(request.session["user"], "install_task_cancel", str(task_id), _ip(request))
        return _tarefas_redirect(request, f"Tarefa #{task_id} cancelada.")
    return _tarefas_redirect(request, f"Tarefa #{task_id} já saiu da fila.")


@app.get("/pacotes/stage/{task_id}")
def pacote_stage(request: Request, task_id: int, exp: int = 0, sig: str = ""):
    """Entrega o pacote ao host durante a instalacao.

    Sem sessao, porque quem baixa e o servidor Windows. Em compensacao: so
    existe com a execucao habilitada, exige assinatura HMAC com prazo, so serve
    a tarefa daquele id enquanto ela esta viva, e o arquivo tem de estar dentro
    do repositorio de pacotes.
    """
    if not _exec_cfg().get("enabled"):
        return JSONResponse({"error": "not found"}, status_code=404)
    if not execution.stage_token_ok(_settings().secret_key, task_id, exp, sig):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    task = db.get_task(task_id)
    if not task or task["status"] not in ("pending", "running") or task["mode"] != "real":
        return JSONResponse({"error": "not found"}, status_code=404)
    caminho = execution.pacote_local(_settings(), task["arquivo"] or "")
    if not caminho:
        return JSONResponse({"error": "not found"}, status_code=404)
    from fastapi.responses import FileResponse
    log.info("stage: entregando %s para a tarefa %d", caminho.name, task_id)
    return FileResponse(str(caminho), filename=caminho.name,
                        media_type="application/octet-stream")
