# Bancos de dados no RMon — plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** o RMon vigia os SQL Server do SGE (.60) e do RH (.7): serviços, bloqueios, consultas longas, esperas, latência, deadlocks, volumes, log, backups e jobs do Agent, com alertas e a página `/bancos`.

**Architecture:** os bancos entram no `servers.yaml` com `role: db` e um bloco `sql`. Um módulo novo `app/sqlmon.py` lê as DMVs por `pymssql` dentro de `scheduler._coletar` (mesmo pool paralelo do WinRM) e devolve um bloco JSON já com deltas e sequências calculados; `sqlmon.problemas()` é função pura desse bloco, então painel, mural e alerta veem o mesmo veredito. O bloco vai na coluna nova `checks.sql`.

**Tech Stack:** Python 3.11+, FastAPI/Jinja2, pymssql 2.3, PostgreSQL (psycopg 3), pytest.

**Spec:** `docs/superpowers/specs/2026-12-10-bancos-de-dados-design.md`

## Global Constraints

- Só leitura no SQL: nenhuma escrita, nenhum `KILL`; `login_timeout=8`, `timeout=15`; listas `TOP 10`.
- Coleta SQL nunca levanta exceção: erro vira `sql["erro"]`.
- Credencial: `RMON_SQL_<PERFIL>_USER/_PASSWORD` se `sql.cred` definido e presente; senão `RMON_SQL_USER/_PASSWORD`. Nunca logar valores.
- Limiares (padrão em `DEFAULT_ALERTS`): `sql_bloqueio_s: 60`, `sql_log_pct: 90`, `sql_backup_h: 30`, `sql_longa_min: 15`, `sql_lat_ms: 100`, `sql_lat_coletas: 5`; bloqueio exige 2 coletas seguidas; `SQL` sem login exige `down_after` coletas.
- Vermelho + Telegram: `svc:*`, `SQL`, `SQLBLOQ`, `DISK:<letra>` (host com bloco sql), `SQLBKPRM:<banco>`. Âmbar só tela: `SQLLOG:`, `SQLBKP:`, `SQLREINICIO`, `SQLLONGA`, `SQLLAT:`, `SQLDEAD`, `SQLAGENT:`.
- `autocorrecao: false` no servidor desliga o guardião nele (padrão `true`).
- Texto de tela em português claro, sem nome de DMV.

## Review Focus

1. SQL fora (login recusado/timeout) com WinRM de pé → `sql.erro`, sem deltas, `SQL` só após `down_after` coletas — teste em Task 2.
2. Primeira coleta ou SQL reiniciado (contadores menores que os anteriores) → deltas `None`, nunca negativos — teste em Task 1.
3. Banco offline/restaurando/`tempdb`/em `ignorar_backup` → nunca cobrado de backup — teste em Task 1.
4. Comando SQL enorme ou `None` na cabeça do bloqueio → texto cortado em 300 chars, sem quebrar — teste em Task 1.
5. Servidor com `sql` mas sem resposta do WinRM → coleta SQL roda assim mesmo — teste em Task 2.

---

### Task 1: `app/sqlmon.py` — montagem pura e problemas

**Files:** Create `app/sqlmon.py`, `tests/test_sqlmon.py`

**Interfaces — Produces:**
- `montar(bruto: dict, anterior: dict | None, cfg: dict, th: dict, agora: float) -> dict` — `bruto` tem as chaves cruas `inicio, sessoes, bloqueios, longas, esperas_cum{tipo: ms}, deadlocks_cum, io_cum[{banco, arquivo, leituras, ms_leitura, escritas, ms_escrita}], volumes, log, backups, agent, memoria`; devolve o bloco final com `esperas` (top 5 do delta), `deadlocks` (delta ou None), `io` (latência média por banco do delta), `bloq_seq`, `lat_seq{banco: n}`, `falhas_seq: 0`, backups marcados `rm`/`ignorar`, e guarda os cumulativos em `_cum` para a próxima.
- `problemas(sql: dict | None, th: dict) -> dict[str, str]`
- `falha(anterior: dict | None, erro: str) -> dict` — bloco de erro com `falhas_seq` incrementado.

- [ ] Testes: `test_primeira_coleta_sem_delta`, `test_delta_esperas_e_deadlocks`, `test_sql_reiniciado_zera_delta` (inicio mudou → deltas None), `test_bloqueio_precisa_de_duas_coletas`, `test_backup_banco_rm_vermelho_outros_ambar_ignorados_nada` (offline e tempdb fora), `test_log_so_com_reuse_wait`, `test_latencia_sustentada`, `test_comando_cortado_300`, `test_falha_conta_sequencia` (`SQL` só com `falhas_seq >= down_after`).
- [ ] Implementar; rodar `pytest tests/test_sqlmon.py -q` → PASS.

### Task 2: leitura no SQL e encaixe na coleta

**Files:** Modify `app/sqlmon.py` (`ler(conn) -> dict`, `credencial(perfil) -> tuple[str,str]`, `coletar(server, th, agora=None) -> dict` com estado `_ultimo: dict[str, dict]`), `app/config.py` (`ServerConfig.sql: dict | None = None`, `autocorrecao: bool = True`), `app/scheduler.py` (`_coletar` anexa `r["sql"]`; `DEFAULT_ALERTS`; `problems()` chama `sqlmon.problemas` e, se `r.get("sql")`, cobra todo volume como `DISK:<letra>`; `notifica`/`critico` por prefixo; `iniciar_automatico` respeita `server.autocorrecao`; `poll_inventory` pula `role == "db"`), `app/db.py` (coluna `sql jsonb` + insert). Tests: `tests/test_sqlmon.py`, `tests/test_alertas.py`.

- [ ] Testes: `test_coletar_sem_credencial_vira_erro`, `test_coletar_excecao_vira_erro` (monkeypatch `pymssql.connect` levantando), `test_config_le_sql_e_autocorrecao`, `test_disco_todos_volumes_no_banco`, `test_avisos_sql_nao_notificam`, `test_guardiao_respeita_autocorrecao_false`.
- [ ] Implementar; `pytest -q` inteiro → PASS. Prova real na VM: `sqlmon.coletar` contra .60 e .7 imprime bloco sem erro.

### Task 3: tela

**Files:** Create `app/templates/bancos.html`, `app/templates/_sql_bloco.html`; Modify `app/main.py` (rota `GET /bancos` admin, rótulos em `_problema_label`, link no menu), `app/templates/base.html`, `app/templates/dashboard.html` (pílulas do banco no cartão), `app/templates/server.html` (inclui `_sql_bloco.html` em `id="sql"`), `app/static/style.css`, `docs/CONFIGURACAO.md`, `docs/OPERACAO.md`. Test: `tests/test_rotas.py`.

- [ ] Teste: `test_bancos_exige_login` e `test_bancos_renderiza_bloco` (coleta falsa com bloqueio aparece "esperando outra sessão").
- [ ] Implementar; `pytest -q` → PASS; conferir visualmente com dados reais.

### Task 4: entrega

- [ ] Commit por task, PR, revisão do branch inteiro, CI verde, merge.
- [ ] Deploy na VM (`rmon-deploy-procedimento`), acrescentar `fin-sge-db-60` e `rh-db-7` ao `servers.yaml` da VM, reiniciar.
- [ ] Conferir no painel e em `/bancos` com dados reais; registrar na memória.
