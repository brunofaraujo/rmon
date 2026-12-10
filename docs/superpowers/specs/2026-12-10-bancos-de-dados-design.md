# Bancos de dados no RMon — design

Data: 10/12/2026 · Pedido do Bruno · Abordagem escolhida: **opção 1** (bancos como servidores do
RMon + coleta SQL própria).

## Por quê

Incidentes recentes com reclamação de **lentidão**, **serviços fora do ar**, **erros estranhos na
aplicação** e **disco cheio**. Os bancos são parte crítica do RM e hoje o RMon não os vê: só lê a
fila de jobs dentro do `CorporeRM_SGE`. O objetivo é o time ver no painel — e receber no Telegram
quando exigir ação — o que está acontecendo dentro dos dois SQL Server, antes de o usuário reclamar.

## Os dois servidores

| | SGE/Financeiro | RH |
|---|---|---|
| IP | 10.10.10.60 | 10.10.10.7 |
| Windows | SRV02N (sistemafiep.local), 64 GB | FIEPBSRV-015N (fiep.local), 96 GB |
| SQL | 2017 Standard, instância padrão | 2017, instância padrão |
| Banco do RM | `CorporeRM_SGE` | `CorporeRM_1120` (249 GB) |
| Divide o servidor com | Dynamics (IntegracaoRMDynamics, db_oDataDynamics365), GestaoAtivos | ServiceDesk, TAF/TAFRM, Orquestra, Zeus, `distribution` (replicação) e outros |
| WinRM | perfil `fin` entra | perfil `rh` entra |

Acesso SQL já liberado e provado em 10/12: login `rm_readonly` (mesma senha nos dois, a do
`RMON_SQL_*` do `.env`) com `VIEW SERVER STATE` e `SELECT` em `msdb` (backupset,
backupmediafamily, sysjobs, sysjobhistory, sysjobactivity, syssessions). Script:
`deploy/sql/permissoes-monitoramento.sql`. Nenhuma leitura de dado de negócio.

## Objetivos

1. **Serviço fora do ar** — SQL Server e SQL Server Agent vigiados como os RM.Host: parado = vermelho
   e Telegram. SQL que não aceita login (com o Windows de pé) também.
2. **Lentidão** — mostrar, a cada coleta, quem bloqueia quem, há quanto tempo, de que máquina /
   programa / login e com qual comando; consultas longas; esperas e latência de disco do intervalo.
   Bloqueio que persiste vira alerta com o nome do culpado.
3. **Erros estranhos** — deadlocks do intervalo, erros do SQL no log de eventos (o RMon já coleta
   o Application com `MSSQL|SQL`), jobs do Agent que falharam, SQL que reiniciou.
4. **Disco cheio** — espaço livre de **todos** os volumes do servidor de banco (não só o C:), uso
   do log de transação de cada banco e o motivo de ele não esvaziar (`log_reuse_wait_desc`),
   idade do último backup.
5. Sinal visível no painel no mesmo dia do deploy (regra: melhoria tem de aparecer na tela).

## Fora do escopo (agora)

- Ler qualquer dado de negócio, encerrar sessão (`KILL`), mexer em configuração do SQL.
- Elastic: resultado do Veeam e histórico longo ficam para depois (acréscimo pequeno; exige
  ampliar a key `rmon-leitura`).
- Detalhe do deadlock (grafo do `system_health`) — v1 só conta; o detalhe é próximo passo.
- Correlacionar sozinho "RM lento" com "banco bloqueado" — v1 põe os dois lado a lado no painel.
- Outros SQL Server do parque (homolog .218 etc.).

## O que não pode acontecer (anti-objetivos)

- **O RMon subir o SQL Server sozinho.** SQL parado costuma ser manutenção (patch, cópia de
  arquivo, modo de usuário único — já houve no .7). Nos bancos o guardião **só avisa**; ver
  "Decisões".
- **Pesar no banco.** Só DMVs leves, `TOP N`, timeout curto; nada de varrer tabela de usuário,
  nada de `sys.dm_db_index_physical_stats`, nada de Query Store.
- **Banco lento atrasar o ciclo** e, com ele, o encerramento automático do JobRunner.
- **Encher o Telegram.** Consulta longa, latência, deadlock e job do Agent com falha são âmbar
  (tela + resumo diário); só vai para o canal o que exige ação agora.
- Acusar a cópia velha `CorporeRM_1120` do .60 de "sem backup" todo dia.

## Abordagens consideradas

1. **Bancos como servidores do RMon + coleta SQL própria (escolhida).** O que o RMon já faz pelo
   WinRM (serviços, discos, CPU/memória, log de eventos, Elastic Agent) passa a valer para os
   bancos só com o `servers.yaml`; um módulo novo lê as DMVs com `pymssql` (que o RMon já usa).
   Ao vivo, sem depender de ingestão, e cobre o que só existe dentro do SQL (bloqueio).
2. **Ler tudo do Elastic.** Exigiria ampliar a key e instalar a integração SQL Server no Fleet
   dos dois agentes; ganha histórico e Kibana, mas com atraso e sem a cadeia de bloqueio ao vivo.
3. **1 + Elastic como complemento** (Veeam, histórico). Fica como próximo passo.

O Bruno escolheu a 1.

## Como funciona

### Inventário (`servers.yaml` da VM)

```yaml
  - name: fin-sge-db-60
    host: 10.10.10.60
    env: fin
    role: db
    cred: fin
    services: [MSSQLSERVER, SQLSERVERAGENT]
    sql:
      bancos_rm: [CorporeRM_SGE]          # backup atrasado destes = vermelho
      ignorar_backup: [CorporeRM_1120]    # copia antiga, sem backup desde 02/2025

  - name: rh-db-7
    host: 10.10.10.7
    env: rh
    role: db
    cred: rh
    services: [MSSQLSERVER, SQLSERVERAGENT]
    sql:
      bancos_rm: [CorporeRM_1120]
```

- Papel `db` já existe em `config.PAPEIS` ("Banco de dados"). O servidor aparece no ambiente dele
  (SGE/Financeiro, RH), com o hostname pela regra de `app/nomes.py`.
- Bloco `sql` opcional; presença dele liga a coleta SQL. Campos (todos opcionais):
  `porta` (1433), `cred` (perfil SQL: lê `RMON_SQL_<PERFIL>_USER/_PASSWORD`, senão o
  `RMON_SQL_USER/_PASSWORD` global — hoje basta o global), `bancos_rm`, `ignorar_backup`.
- A descoberta `RM.Host*` não casa nada nesses hosts (sem broker, sem JobRunner) — ok.

### Coleta SQL (`app/sqlmon.py`, novo)

Roda por servidor com bloco `sql`, **no mesmo pool paralelo da coleta WinRM** (em `_coletar`,
depois do `collect_server`), com `login_timeout=8` s e `timeout=15` s, uma conexão por ciclo.
Erro de conexão nunca derruba a coleta: vira `sql.erro`.

Resultado vai em `result["sql"]` e numa coluna nova `checks.sql jsonb` (mesmo padrão de
`jobs`, `portal`…). Conteúdo, com listas sempre limitadas:

| Bloco | Fonte | Observação |
|---|---|---|
| `inicio` | `sys.dm_os_sys_info.sqlserver_start_time` | SQL reiniciou = mudou |
| `sessoes` | `sys.dm_exec_sessions/requests` | usuário, ativas, esperando |
| `bloqueios` | `dm_exec_requests` + `dm_exec_sessions` + `dm_exec_sql_text` | cadeia: cabeça (sessão, login, host, programa, banco, status, comando 300 chars, há quanto tempo), nº de bloqueados, maior espera. Até 10 cadeias. |
| `longas` | `dm_exec_requests` | acima de `sql_longa_min`, fora backup/Agent/sistema; até 10 |
| `esperas` | `dm_os_wait_stats` | **delta** desde a coleta anterior, top 5, filtrando esperas benignas |
| `memoria` | `dm_os_process_memory`, contador Page life expectancy | GB em uso, PLE |
| `deadlocks` | contador "Number of Deadlocks/sec" (_Total, cumulativo) | **delta** do intervalo |
| `io` | `dm_io_virtual_file_stats` | latência média de leitura/escrita do intervalo (delta), pior arquivo por banco |
| `volumes` | `dm_os_volume_stats` sobre os arquivos | livre/total de cada volume com arquivo de banco |
| `log` | contadores "Percent Log Used", "Log File(s) Size" + `sys.databases.log_reuse_wait_desc` | por banco |
| `backups` | `msdb.dbo.backupset` × `sys.databases` | último full/diff/log por banco online (exceto tempdb), modelo de recuperação |
| `agent` | `msdb.dbo.sysjobhistory/sysjobs` (step 0, falha) | falhas das últimas 24 h por job; filtrar `run_date` como int (`agent_datetime` não tem EXECUTE) |

Deltas (esperas, deadlocks, IO) usam a amostra anterior guardada em memória por servidor; na
primeira coleta após o RMon subir, ou se `inicio` mudou (SQL reiniciou), mostram "—" e recomeçam.

Backups e Agent mudam devagar: podem ser lidos a cada 10 min e repetidos nas coletas
intermediárias (decisão do construtor).

### Alertas

Limiar novo em `DEFAULT_ALERTS`, editável no `servers.yaml` como os demais:

| Chave | Quando | Cor / canal |
|---|---|---|
| `svc:MSSQLSERVER`, `svc:SQLSERVERAGENT` | serviço parado (mecanismo existente) | vermelho, Telegram |
| `SQL` | WinRM responde mas o SQL não aceita login/consulta em `down_after` coletas seguidas | vermelho, Telegram |
| `SQLBLOQ` | alguma sessão bloqueada há ≥ `sql_bloqueio_s` (60) em 2 coletas seguidas | vermelho, Telegram; mensagem nomeia a cabeça (login, máquina, programa, banco, desde quando) |
| `DISK:<letra>` | **cada** volume do host `db` com uso ≥ `disk_pct` | vermelho, Telegram (nos outros papéis segue só o C:) |
| `SQLLOG:<banco>` | log ≥ `sql_log_pct` (90) **e** `log_reuse_wait_desc` ≠ NOTHING | âmbar |
| `SQLBKP:<banco>` | último backup full (ou diff) mais velho que `sql_backup_h` (30) | vermelho + Telegram se o banco está em `bancos_rm`; âmbar nos demais; nada se em `ignorar_backup` ou offline |
| `SQLREINICIO` | `inicio` mais novo que 30 min | âmbar (some sozinho) |
| `SQLLONGA` | consulta acima de `sql_longa_min` (15) | âmbar |
| `SQLLAT` | latência média de leitura de um banco ≥ `sql_lat_ms` (100) em 5 coletas seguidas | âmbar |
| `SQLDEAD` | deadlock no intervalo | âmbar (fecha quando um intervalo passa sem nenhum) |
| `SQLAGENT:<job>` | job do Agent falhou nas últimas 24 h | âmbar |

Âmbar = `AVISOS` (fica na tela e no resumo diário das 8 h, não vai para o canal). Vermelho entra
em `critico()`. Janela de manutenção, lembrete de 4 h e resumo diário valem como para os outros.

### Tela

- **Painel e mural**: os bancos aparecem como cartões no ambiente deles, com o rótulo "Banco"; a
  linha do cartão mostra o que importa ao bater o olho: sessões bloqueadas, livre do pior volume,
  backup do banco do RM, memória.
- **Página `/bancos`** (nova, no menu): um bloco por servidor, nesta ordem — bloqueios agora
  (cadeias), consultas longas, esperas do último intervalo, volumes e log por banco, backups (o
  atrasado em destaque), jobs do Agent com falha, deadlocks, SQL ligado desde.
- **`/server/<nome>`** do banco ganha o mesmo bloco SQL do servidor.
- Tudo em português claro, sem nome de DMV na tela ("esperando outra sessão", "arquivo de log",
  "último backup completo").
- `app/fontes.py` passa a citar a origem "SQL Server (consulta direta)".

## Decisões

Tomadas pelo Bruno: incluir os dois bancos; abordagem 1; mesma senha do `rm_readonly` no .60 e no
.7 (gravada pelo `definir-sql.sh` em 10/12).

Chamadas minhas (corrija na aprovação se discordar):

1. **Guardião não sobe SQL Server nem Agent** nos hosts `db`: só alerta. Nova opção por servidor
   `autocorrecao: false` (padrão `true`, para não mudar nada nos outros), usada nos dois bancos.
   Motivo: SQL parado é quase sempre manutenção, e subir no meio de um modo de usuário único ou de
   uma cópia de arquivo faz estrago. A regra "autocorreção ligada por padrão" continua valendo
   para o resto do parque. O Elastic Agent desses hosts também fica sem autocorreção por essa
   opção — aceitável.
2. Bloqueio vira Telegram com **60 s** sustentado em 2 coletas: o RM segura transação curta; um
   bloqueio de minuto já é o usuário reclamando.
3. Backup: **30 h** (cobre o full diário com folga: em 10/12 o .60 fez full às 23:05 e o .7 às
   00:01, com log em seguida); vermelho só para o banco do RM.
4. ~~Disco: no host `db` todos os volumes contam~~ — **revisto pelo Bruno no mesmo dia**: só o
   C: alerta, como em todos os servidores (os arquivos dos dois bancos estão no C:).
5. Hosts `db` ficam fora do inventário de pacotes TOTVS (`poll_inventory` pula `role: db`; hoje
   não há opção por servidor). A padronização entre nós (`padrao_cluster`) já só compara nós do
   NLB; o aviso de Elastic Agent mudo continua valendo para os bancos.
6. Coluna `checks.sql` com o JSON limitado; a limpeza de `checks` existente já cuida da retenção.

## Deixado ao construtor

- Texto exato das consultas e a lista de esperas benignas (partir das usadas na prova de 10/12).
- Cadência de backups/Agent (cada ciclo ou a cada 10 min).
- Layout fino da página `/bancos`, seguindo `style.css` e os blocos já existentes de `/jobs`.
- Testes: `pytest` com SQL simulado (o CI não tem SQL Server); cobrir deltas, reinício do SQL,
  regras de alerta e `autocorrecao: false`.
- Documentação: `docs/CONFIGURACAO.md` (bloco `sql`, permissões, script) e `docs/OPERACAO.md`
  (o que cada alerta significa e o que fazer).

## Entrega

Até o deploy, como de costume: PR, revisão, merge, publicação na VM (`rmon-deploy-procedimento`),
os dois hosts acrescentados no `servers.yaml` da VM, e conferência visual em produção — painel com
os dois bancos e `/bancos` mostrando dados reais.
