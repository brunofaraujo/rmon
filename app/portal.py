"""Portal com processo antigo: pool do IIS de antes do ultimo inicio do RM.Host.

O RM.Host ativa os servicos sob demanda. Quando ele reinicia, o w3wp que ja
estava no ar continua chamando direto os enderecos que tinha ativado, e o host
novo nao os tem: as APIs do portal respondem 500 (EndpointNotFoundException em
net.tcp://...) ate o pool ser reciclado. A pagina e estatica e segue 200. Em
17/11, 25/11 e 30/11/2026 foi assim no servidor web, e em 25/11 durou quase 2 h,
ate a reciclagem por limite do proprio IIS.

Aqui ficam a leitura das idades (bloco PowerShell da coleta, SO leitura), a conta
de quem esta velho e o texto do alerta `PORTALVELHO`. Quem recicla e o
scheduler.reciclar_portal, e so os pools declarados em `portal_pools`: a regra
compara idades, entao vale para qualquer causa do reinicio (painel, instalacao,
guardiao, alguem no servidor).
"""
from __future__ import annotations

import re
from typing import Any

# Idade minima do RM.Host para agir (ele leva ~50 s para subir) e, ao mesmo
# tempo, a folga da comparacao: pool nascido enquanto o host subia tambem chamou
# host sem servico. Ser o MESMO numero e o que impede laco: o pool reciclado
# nasce sempre depois da folga.
ASSENTA_S = 60

NOME_OK = re.compile(r"[A-Za-z0-9 ._-]{1,64}")

# Precisa de $brokerDirs (servicos do RM por pasta). Idades em segundos, medidas
# no proprio servidor: o relogio do RMon nao entra na conta.
PS_BLOCO = r"""
$portal = $null
$portalPools = __PORTAL_POOLS__
if ($portalPools.Count -gt 0) {
    try {
        $pAgora = Get-Date
        $pDonos = @($brokerDirs.Values | ForEach-Object { $_ } | ForEach-Object { $_.name })
        $pPids = @(Get-CimInstance Win32_Service | Where-Object { $_.ProcessId -and $pDonos -contains $_.Name } | ForEach-Object { $_.ProcessId })
        $pProcs = @(Get-CimInstance Win32_Process -Filter "Name='w3wp.exe'")
        $pHost = $null
        foreach ($pp in $pPids) {
            $px = Get-CimInstance Win32_Process -Filter "ProcessId=$pp"
            if ($px -and ($null -eq $pHost -or $px.CreationDate -gt $pHost)) { $pHost = $px.CreationDate }
        }
        $pLista = New-Object System.Collections.ArrayList
        foreach ($pw in $pProcs) {
            if ("$($pw.CommandLine)" -notmatch '-ap "([^"]+)"') { continue }
            $pNome = $matches[1]
            if ($portalPools -notcontains $pNome) { continue }
            [void]$pLista.Add([pscustomobject]@{ nome = $pNome; pid = $pw.ProcessId
                idade_s = [int]($pAgora - $pw.CreationDate).TotalSeconds
                inicio = $pw.CreationDate.ToString('yyyy-MM-dd HH:mm:ss') })
        }
        $portal = [pscustomobject]@{
            host_s = if ($pHost) { [int]($pAgora - $pHost).TotalSeconds } else { $null }
            host_inicio = if ($pHost) { $pHost.ToString('yyyy-MM-dd HH:mm:ss') } else { $null }
            pools = @($pLista) }
    } catch { }
}
"""

# So ASCII: o texto volta na codificacao do console do servidor.
# Confere de novo no servidor antes de cada reciclagem: o WinRM pode rodar o
# script duas vezes, e na segunda o pool ja e novo.
PS_RECICLAR = r"""
$appcmd = "$env:windir\System32\inetsrv\appcmd.exe"
$hostIni = $null
foreach ($s in @(Get-CimInstance Win32_Service | Where-Object { $_.ProcessId -and $_.Name -like 'RM.Host.Service*' })) {
    $x = Get-CimInstance Win32_Process -Filter "ProcessId=$($s.ProcessId)"
    if ($x -and ($null -eq $hostIni -or $x.CreationDate -gt $hostIni)) { $hostIni = $x.CreationDate }
}
$out = New-Object System.Collections.ArrayList
foreach ($n in @(__POOLS__)) {
    $w = @(Get-CimInstance Win32_Process -Filter "Name='w3wp.exe'" | Where-Object { "$($_.CommandLine)" -match '-ap "([^"]+)"' -and $matches[1] -eq $n } | Sort-Object CreationDate -Descending)
    $velho = ($null -ne $hostIni -and $w.Count -gt 0 -and $w[0].CreationDate -lt $hostIni.AddSeconds(__ASSENTA__))
    if (-not $velho) { [void]$out.Add([pscustomobject]@{ nome = $n; ok = $true; texto = 'em dia' }); continue }
    $r = & $appcmd recycle apppool "/apppool.name:$n"
    $ok = ($LASTEXITCODE -eq 0)
    [void]$out.Add([pscustomobject]@{ nome = $n; ok = $ok; texto = $(if ($ok) { 'reciclado' } else { "$r".Trim() }) })
}
ConvertTo-Json -InputObject @($out) -Compress
"""


def _pools(leitura: Any) -> list[dict]:
    if not isinstance(leitura, dict):
        return []
    return [p for p in leitura.get("pools") or [] if isinstance(p, dict) and p.get("nome")]


def velhos(leitura: Any) -> list[str]:
    """Pools cujo processo mais novo e de antes do (ou nasceu junto com o) RM.Host."""
    pools = _pools(leitura)
    host_s = leitura.get("host_s") if pools else None
    if host_s is None or host_s < ASSENTA_S:
        return []
    idade: dict[str, float] = {}
    for p in pools:
        if p.get("idade_s") is not None:
            idade[p["nome"]] = min(float(p["idade_s"]), idade.get(p["nome"], float("inf")))
    return [n for n, s in idade.items() if s > float(host_s) - ASSENTA_S]


def estado(leitura: Any) -> list[dict]:
    """Uma linha por pool para a tela: o processo mais novo e se esta velho."""
    ruins = set(velhos(leitura))
    novo: dict[str, dict] = {}
    for p in _pools(leitura):
        atual = novo.get(p["nome"])
        if atual is None or (p.get("idade_s") or 0) < (atual.get("idade_s") or 0):
            novo[p["nome"]] = p
    return [{**p, "velho": n in ruins} for n, p in sorted(novo.items())]


def problemas(leitura: Any, servicos: Any) -> dict[str, str]:
    """PORTALVELHO (critico). RM.Host parado ou subindo e assunto do alerta do servico."""
    hosts = [str(s.get("status") or "") for s in servicos or [] if str(s.get("name") or "").startswith("RM.Host")]
    if "Running" not in hosts or any("Pending" in st for st in hosts):
        return {}
    ruins = velhos(leitura)
    if not ruins:
        return {}
    um = len(ruins) == 1
    return {"PORTALVELHO": (f"portal com processo antigo: {' e '.join(ruins) if len(ruins) < 3 else ', '.join(ruins)} "
                            f"{'é mais antigo' if um else 'são mais antigos'} que o RM.Host, reiniciado depois. "
                            "As APIs do portal podem responder 500 até "
                            f"{'esse pool ser reciclado' if um else 'esses pools serem reciclados'}")}
