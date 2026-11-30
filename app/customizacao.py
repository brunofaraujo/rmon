"""Customizacao que o servidor nao consegue carregar: DLL bloqueada e job que nem comeca.

Incidente de 25 a 30/11/2026: as DLLs do doc.Xpress foram copiadas para a pasta
Custom do srv11 com a marca de arquivo baixado da internet (Zone.Identifier). O
.NET se recusa a carregar DLL assim (0x80131515), e todo job doc.Xpress que caia
naquele servidor morria com "Erro ao carregar dados para execução do job". O
usuario pedia de novo, o job caia noutro servidor e passava - cinco dias assim.

Aqui ficam a leitura da marca (bloco PowerShell da coleta, SO leitura: o RMon nao
desbloqueia nada) e o texto dos dois problemas, `DLLBLOQ` e `JOBCARGA`. A conta
dos jobs e do jobstats.carga.
"""
from __future__ import annotations

from typing import Any

# Quantas DLLs vao com nome na coleta (o total vai sempre)
MAX_NOMES = 40

# Precisa de $brokerDirs (pastas de instalacao do RM) ja montado pela coleta.
# ZoneId 3 (Internet) e 4 (restrita) sao os que o .NET recusa; 0 a 2 carregam.
PS_BLOCO = r"""
$customizacao = $null
foreach ($d in @($brokerDirs.Keys)) {
    $cp = Join-Path $d 'Custom'
    if (-not (Test-Path -LiteralPath $cp)) { continue }
    if ($null -eq $customizacao) { $customizacao = [ordered]@{ total = 0; n = 0; bloqueadas = @() } }
    $cdlls = @(Get-ChildItem -LiteralPath $cp -Filter '*.dll' -File -ErrorAction SilentlyContinue)
    $customizacao.total += $cdlls.Count
    foreach ($cm in @($cdlls | Get-Item -Stream 'Zone.Identifier' -ErrorAction SilentlyContinue)) {
        $czTxt = "$(Get-Content -LiteralPath $cm.FileName -Stream 'Zone.Identifier' -ErrorAction SilentlyContinue)"
        if ($czTxt -notmatch 'ZoneId\s*=\s*([34])') { continue }
        $customizacao.n += 1
        if ($customizacao.n -le __MAX_NOMES__) {
            $customizacao.bloqueadas += [pscustomobject]@{
                nome = [System.IO.Path]::GetFileName($cm.FileName); pasta = $cp; zona = [int]$matches[1] }
        }
    }
}
if ($customizacao) { $customizacao = [pscustomobject]$customizacao }
""".replace("__MAX_NOMES__", str(MAX_NOMES))


def bloqueadas(c: Any) -> int:
    """Quantas DLLs da pasta Custom o Windows esta bloqueando nesta coleta."""
    return int(c.get("n") or 0) if isinstance(c, dict) else 0


def _conta(n: int, um: str, varios: str) -> str:
    return f"{n} {um if n == 1 else varios}"


def _nomes(itens: list[str], total: int, max_: int = 3) -> str:
    texto = ", ".join(itens[:max_])
    resto = total - len(itens[:max_])
    return texto + (f" e mais {resto}" if resto > 0 else "")


def dlls_texto(n: int) -> str:
    return _conta(n, "DLL bloqueada", "DLLs bloqueadas")


def carga_texto(carga: dict) -> str:
    """'14 jobs não carregaram' (painel e alerta dizem igual)."""
    return _conta(int(carga.get("n") or 0), "job não carregou", "jobs não carregaram")


def _quando(txt: Any) -> str:
    """'2026-11-30 09:56:37' -> '30/11 09:56'."""
    t = str(txt or "")
    return f"{t[8:10]}/{t[5:7]} {t[11:16]}" if len(t) >= 16 else t or "?"


def problemas(c: Any, carga: Any, th: dict) -> dict[str, str]:
    """DLLBLOQ (ambar, notifica) e JOBCARGA (critico) de uma coleta."""
    p: dict[str, str] = {}
    n = bloqueadas(c)
    if n:
        nomes = [str(b.get("nome")) for b in c.get("bloqueadas") or []]
        p["DLLBLOQ"] = (f"{_conta(n, 'DLL', 'DLLs')} da pasta Custom com a marca de arquivo baixado da internet "
                        f"({_nomes(nomes, n)}): o RM não consegue carregar essa customização neste servidor")
    if not isinstance(carga, dict):
        return p
    if carga.get("mantido"):  # sem leitura do banco neste ciclo: o que estava aberto segue
        p["JOBCARGA"] = str(carga["mantido"])
        return p
    try:
        minimo = int(th.get("jobs_carga_min", 2) or 0)
    except (TypeError, ValueError):
        minimo = 2
    total = int(carga.get("n") or 0)
    if not minimo or total < minimo:
        return p
    classes = carga.get("classes") or []
    lista = _nomes([f"{x.get('classe')} ({x.get('n')})" for x in classes], len(classes))
    p["JOBCARGA"] = (f"{carga_texto(carga)} neste servidor desde {_quando(carga.get('primeira'))} "
                     f"({_conta(int(carga.get('usuarios') or 0), 'usuário', 'usuários')}): {lista}. "
                     "É falha do servidor, não validação: o mesmo job pode passar em outro servidor")
    if n:
        p["JOBCARGA"] += (f". Causa provável: {_conta(n, 'DLL', 'DLLs')} da pasta Custom "
                          f"{'bloqueada' if n == 1 else 'bloqueadas'} pelo Windows")
    return p
