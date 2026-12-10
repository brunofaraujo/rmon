"""Vigia externo (deploy/vigia/rmon-vigia.sh) e o coleta_s do /healthz.

O script roda num bash de verdade com curl e ping falsos no PATH: o curl falso
devolve o corpo de FAKE_HEALTH (ou falha, se vazio) e o ping falso responde
conforme FAKE_PING. As mensagens vao para VIGIA_SAIDA em vez do Telegram.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main, scheduler

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "vigia" / "rmon-vigia.sh"
BASH = shutil.which("bash")
sem_bash = pytest.mark.skipif(os.name == "nt" or not BASH, reason="precisa de bash POSIX (roda no CI)")

OK = '{"status":"ok","version":"0.1.0","coleta_s":%d}'
T0 = 1_796_000_000


@pytest.fixture
def vigia(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text('#!/bin/sh\n[ -n "$FAKE_HEALTH" ] || exit 7\nprintf "%s" "$FAKE_HEALTH"\n')
    (bin_ / "ping").write_text('#!/bin/sh\n[ "$FAKE_PING" = 1 ]\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    saida = tmp_path / "saida.txt"

    def rodar(health: str | None, agora: int, ping: bool = False, **extra) -> list[str]:
        antes = saida.read_text(encoding="utf-8") if saida.exists() else ""
        env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}",
               "FAKE_HEALTH": health or "", "FAKE_PING": "1" if ping else "0",
               "VIGIA_ENV": str(tmp_path / "nao-existe.env"), "VIGIA_ESTADO": str(tmp_path / "estado"),
               "VIGIA_SAIDA": str(saida), "VIGIA_AGORA": str(agora), "TZ": "UTC", **extra}
        r = subprocess.run([BASH, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        novo = (saida.read_text(encoding="utf-8") if saida.exists() else "")[len(antes):]
        return [m.strip() for m in novo.split("\n---\n") if m.strip()]

    return rodar


@sem_bash
def test_painel_ok_nao_avisa(vigia):
    assert vigia(OK % 30, T0) == []
    assert vigia(OK % 30, T0 + 120) == []


@sem_bash
def test_uma_falha_e_restart_nao_avisa(vigia):
    assert vigia(None, T0) == []
    assert vigia(OK % 5, T0 + 120) == []
    # a falha isolada foi esquecida: precisa de duas seguidas de novo
    assert vigia(None, T0 + 240) == []


@sem_bash
def test_fora_do_ar_avisa_uma_vez_lembra_e_volta(vigia):
    assert vigia(None, T0) == []
    msgs = vigia(None, T0 + 120)
    assert len(msgs) == 1 and msgs[0].startswith("🔴 RMon fora do ar")
    assert "não responde nem a ping" in msgs[0]
    # sem repetir a cada 2 min
    assert vigia(None, T0 + 240) == []
    assert vigia(None, T0 + 4 * 3600 - 60) == []
    lembrete = vigia(None, T0 + 4 * 3600 + 200)
    assert len(lembrete) == 1 and lembrete[0].startswith("🔴 Lembrete: RMon fora do ar")
    volta = vigia(OK % 10, T0 + 5 * 3600)
    assert len(volta) == 1 and volta[0].startswith("✅ RMon voltou. Ficou fora do ar por 5h00")
    assert vigia(OK % 10, T0 + 5 * 3600 + 120) == []


@sem_bash
def test_hora_no_fuso_de_recife_mesmo_com_a_maquina_em_utc(vigia):
    """O .161 roda em UTC: a mensagem dizia 13:10 para uma queda das 10:10."""
    # T0 = 1_796_000_000 = 2026-11-30 00:53:20 UTC = 21:53 de 29/11 em Recife
    vigia(None, T0)
    msgs = vigia(None, T0 + 120)
    assert "desde 21:53 de 29/11" in msgs[0]


@sem_bash
def test_fuso_configuravel(vigia, tmp_path):
    (tmp_path / "vigia.env").write_text("VIGIA_TZ=UTC\n")
    extra = {"VIGIA_ENV": str(tmp_path / "vigia.env")}
    vigia(None, T0, **extra)
    assert "desde 00:53 de 30/11" in vigia(None, T0 + 120, **extra)[0]


@sem_bash
def test_vm_responde_ping_aponta_o_servico(vigia):
    vigia(None, T0, ping=True)
    msgs = vigia(None, T0 + 120, ping=True)
    assert "o problema é no serviço" in msgs[0]


@sem_bash
def test_coleta_parada_avisa_na_primeira(vigia):
    msgs = vigia(OK % 900, T0)
    assert len(msgs) == 1 and msgs[0].startswith("🔴 RMon sem coletar")
    assert "há 15 min" in msgs[0]
    assert vigia(OK % 1020, T0 + 120) == []
    volta = vigia(OK % 20, T0 + 600)
    assert volta and volta[0].startswith("✅ RMon voltou. Ficou sem coletar por 25 min")


@sem_bash
def test_limiares_do_arquivo_de_configuracao(vigia, tmp_path):
    (tmp_path / "vigia.env").write_text("VIGIA_COLETA_MAX_S=1200\nVIGIA_FALHAS=3\n")
    extra = {"VIGIA_ENV": str(tmp_path / "vigia.env")}
    assert vigia(OK % 900, T0, **extra) == []
    assert vigia(None, T0 + 120, **extra) == []
    assert vigia(None, T0 + 240, **extra) == []
    assert len(vigia(None, T0 + 360, **extra)) == 1


@sem_bash
def test_telegram_sem_configuracao_nao_marca_avisado(vigia, tmp_path):
    """Sem token o envio falha: o estado nao vira 'fora', entao tenta de novo."""
    env = {"VIGIA_SAIDA": ""}
    vigia(None, T0, **env)
    vigia(None, T0 + 120, **env)
    assert "estado=ok" in (tmp_path / "estado").read_text()
    assert vigia(None, T0 + 240)[0].startswith("🔴 RMon fora do ar")


def test_healthz_publica_idade_da_coleta(monkeypatch):
    monkeypatch.setattr(scheduler, "ultimo_ciclo", time.time() - 123)
    r = TestClient(main.app).get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["coleta_s"] in (123, 124)


def test_idade_nunca_negativa():
    assert scheduler.idade_coleta(scheduler.ultimo_ciclo - 50) == 0
