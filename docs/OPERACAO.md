# Operação

Rotina do dia a dia do RMonitor já instalado em `/opt/rmon`.

## Serviço systemd

```bash
systemctl status rmon            # estado atual
sudo systemctl restart rmon      # reiniciar (após editar .env ou servers.yaml)
sudo systemctl stop rmon         # parar
sudo systemctl start rmon        # iniciar
sudo systemctl disable rmon      # não subir no boot
journalctl -u rmon -f            # logs ao vivo
journalctl -u rmon -n 100 --no-pager   # últimas 100 linhas
```

Health check:

```bash
curl -fsS http://127.0.0.1:8080/healthz
```

### Logs

O log é calibrado para que **sucesso seja silencioso e problema seja barulhento**:
em `INFO` (o padrão) o processo escreve ~1.500 linhas por dia, contra ~30 mil se
tudo falasse. O que fica de fora:

| O que é calado | Por quê |
|---|---|
| `apscheduler`, `httpx` e `httpcore` abaixo de `WARNING` | Anunciavam cada disparo e cada requisição HTTP bem-sucedida — ~14 mil linhas/dia que a aplicação já registra por conta própria |
| `coleta <host> -> OK` | Uma linha por servidor por ciclo (~11 mil/dia). A **falha** continua em `WARNING` |
| Acessos 2xx/3xx a `/api/tv`, `/healthz`, `/favicon.ico` e `/static/` | Polling das TVs (~3,5 mil/dia). As navegações de página continuam no log, e **erro em rota de polling também** (só 2xx/3xx são filtrados) |

Nada disso se perde de verdade: `RMON_LOG_LEVEL=DEBUG` no `.env` (seguido de
`sudo systemctl restart rmon`) desliga o corte inteiro e devolve tudo, inclusive
o `coleta -> OK`. Use ao depurar uma coleta específica e volte a `INFO` depois.

A lista de silenciados vive em [`app/logconf.py`](../app/logconf.py).

## Telas do painel

| Rota | Descrição | Acesso |
|---|---|---|
| `/` | Dashboard: resumo (online/offline, serviços parados, alertas) e cartão por servidor | login |
| `/server/{name}` | Detalhe e histórico de um servidor | login |
| `/jobs` | Estatísticas de jobs do RM (pool, por servidor, por solicitante, falhas), jobs presos e histórico dos jobs encerrados pelo RMon | login |
| `/ocorrencias` | Central de ocorrências: problemas abertos agora, linha do tempo do que abriu/resolveu (`alerts_log`) e os erros/críticos do Event Log | login |
| `/pacotes` | Inventário TOTVS por ambiente, em seções (produto, customizações, bibliotecas, instaladores): **Resumo** (uma linha por item, hosts sob demanda) ou **Matriz** (item × host) | login (coletar: admin) |
| `/pacotes/mudancas` | Linha do tempo de instalações, atualizações, regressões e remoções | login |
| `/pacotes/catalogo` | Versões disponíveis: repositório de pacotes baixados do TDN, vínculos e registro manual | admin |
| `/pacotes/tarefas` | Instalações: pré-voo (somente leitura) e, se armada, execução de pacotes nos hosts | admin |
| `/sessions` | Sessões RDP ao vivo (ocioso e logon em colunas separadas); encerrar sessões selecionadas, com barra de progresso host a host. Aceita `?server=` e `?user=` para abrir já filtrada | admin p/ logoff |
| `/bancos` | SQL Server de cada banco: quem bloqueia quem, consultas longas, esperas e latência do último minuto, disco, log, backups e jobs do Agent | admin |
| `/nlb` | NLB dos terminal servers: estado de cada nó, sinais de saúde, o que a automação faria/fez; drenar, reingressar, manutenção ([NLB.md](NLB.md)) | admin |
| `/logs` | Auditoria de ações | admin |
| `/admin` | Limiares de alerta, tema/refresh da UI e resumo de usuários | admin |
| `/admin/usuarios` | Cadastro de usuários: criar, editar, papel, ativar/desativar, senha, excluir | admin |
| `/profile` | Nome, e-mail e troca da própria senha | login |
| `/tv` | Mural em tela cheia para TV (sem rolagem, atualiza sozinho) | login |

Ações sensíveis (restart de serviço, logoff de sessão, mudanças de config) exigem
perfil **admin** e são registradas na auditoria.

## Mural de TV (perfil `viewer`)

Quem entra com papel **`viewer`** cai direto no mural (`/`) e **não** acessa mais
nenhuma tela: as demais rotas redirecionam de volta para o mural e os POSTs/APIs
respondem `403`. É o modo quiosque, pensado para uma TV pendurada na sala.

O que o mural faz:

- **Cabe sempre na tela.** A grade escolhe o arranjo de colunas × linhas que rende a
  **maior letra possível** para a quantidade de servidores, e a densidade do cartão cai
  sozinha (detalhes → só CPU/memória) quando há muitos servidores. Nunca há rolagem.
- **Atualiza sem recarregar a página**: busca `/api/tv` no intervalo configurado e só
  redesenha quando os dados mudam — sem piscar, sem perder posição.
- Semáforo no topo (**TUDO OPERACIONAL** / servidores em atenção / em falha), cinco KPIs,
  cartão por servidor (vermelho pulsante quando crítico) e rodapé que **alterna** entre as
  ocorrências abertas, as mais graves primeiro.
- Conveniências de TV: relógio, barra do próximo refresh, botão de tela cheia, cursor some
  sozinho, `wake lock` para a tela não apagar, leve deslocamento periódico contra *burn-in*
  e aviso visível se o servidor ficar inacessível (com recuo exponencial na retentativa).

Ajustes em **Admin → Interface**: *Mural de TV — atualização (segundos)* (padrão **15 s**,
faixa 5–600). Não adianta ficar abaixo do `poll_interval_seconds` do inventário — o dado só
muda a cada coleta. O tema (escuro/claro) do mural segue o tema padrão do painel.

Para pendurar na TV: crie um usuário `viewer` (ex.: `tv`) em **Usuários**, abra o navegador
da TV em `https://<host>/` (ver [HTTPS](INSTALACAO.md#71-https-nginx--certificado-próprio);
instale a CA `http://<host>/rmon-ca.crt` na TV para não ter aviso), faça o login uma vez (a sessão é um cookie assinado) e
clique em **Tela cheia**. Um admin vê o mesmo mural em `/tv` sem perder o painel completo.

## Usuários do painel

### Pela interface (recomendado)

Logado como **admin**, acesse **Usuários** no menu (ou `/admin/usuarios`). Ali é possível:

- criar contas (login, nome, e-mail, papel e senha inicial);
- editar nome, e-mail, papel e ativar/desativar a conta;
- redefinir a senha de qualquer usuário;
- excluir contas.

Regras aplicadas pelo painel: senha de no mínimo 8 caracteres, login com 3 a 32
caracteres (letras, números, `.`, `-`, `_`), e é proibido rebaixar, desativar ou
excluir o **último administrador ativo**. Toda alteração vai para a auditoria (`/logs`).

Cada usuário troca a própria senha em **Meu perfil** (`/profile`), informando a senha atual.

### Pela CLI (roda dentro do venv, lê o `.env` para o DSN)

Útil para recuperação de acesso, quando não há admin disponível para entrar no painel:

```bash
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/usuarios.py list
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/usuarios.py add joao --role admin
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/usuarios.py passwd joao
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/usuarios.py role joao viewer
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/usuarios.py disable joao
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/usuarios.py enable joao
```

Papéis: **`admin`** (tudo, inclusive ações remotas e config) e **`viewer`** (somente leitura).

## Atualizar segredos

Sempre pelos helpers (gravam no `.env` com perm `600` e reiniciam o serviço):

```bash
sudo deploy/definir-senha-admin.sh     # troca a senha do admin
sudo deploy/definir-winrm.sh <perfil>  # rotaciona a credencial WinRM de um perfil
sudo deploy/definir-sql.sh             # troca o login SQL
sudo deploy/definir-telegram.sh        # (re)configura Telegram
```

## Atualizar a aplicação

Com o novo código presente (ex.: `git pull` no diretório de origem):

```bash
sudo deploy/instalar.sh                # idempotente: re-sincroniza app, deps e serviço
```

O instalador **preserva** o `.env` e o `servers.yaml` existentes — não sobrescreve
segredos nem inventário.

## Banco de dados

O histórico fica no PostgreSQL local (database `rmon`). O `scheduler` roda uma
**limpeza automática** a cada 6h: `checks` acima de 30 dias e `audit_log`/`alerts_log`
acima de 180 dias.

Backup manual (recomendado antes de mudanças grandes):

```bash
sudo runuser -u postgres -- pg_dump rmon | gzip > rmon-$(date +%F).sql.gz
```

Restaurar:

```bash
gunzip -c rmon-AAAA-MM-DD.sql.gz | sudo runuser -u postgres -- psql rmon
```

## Diagnóstico rápido

| Sintoma | Onde olhar |
|---|---|
| Painel não abre | `systemctl status rmon`, `journalctl -u rmon -n 50` |
| Servidor "sem contato" | credencial do perfil (`definir-winrm.sh`), rede/porta WinRM, `descobrir.py` |
| "Sem contato" intermitente (alterna com "resolvido") | host engasgando no WinRM, não queda: ver *Coleta instável* abaixo |
| Jobs vazios | `RMON_SQL_*` configurado? bloco `jobs:` no servidor? login com acesso à base RM? |
| Alerta não chega | canal configurado? `journalctl` mostra "falha Telegram"? |
| Serviço não sobe | `RMON_DB_DSN` válido? PostgreSQL ativo (`systemctl status postgresql`)? |

Descoberta de serviços nos alvos (útil ao ajustar o inventário):

```bash
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/descobrir.py
```

---

## Manutenção, lembretes e resumo diário

### Janela de manutenção

Antes de reiniciar um host, atualizar o RM ou trocar hardware, abra a janela na tela do
servidor (**🔧 Manutenção** → duração e motivo → *Calar alertas*). Durante a janela:

- a coleta continua e tudo vai para o histórico (`alerts_log`), mas **nada deste host
  notifica**, nem os lembretes;
- a automação do NLB trata o nó como em *hold*: não drena nem reingressa;
- o mural mostra o cartão em azul ("EM MANUTENCAO"), fora do vermelho e do letreiro.

Quando a janela acaba, ou quando alguém clica em *Encerrar agora*, a coleta seguinte manda
**uma** mensagem: o que seguiu aberto, ou "voltou limpo". A janela tem teto de 24h e pode
ser estendida pela mesma tela. Abrir, estender e encerrar ficam na auditoria (*Logs*).

### Serviço que não subiu após o reboot

O Windows dá 30 s para um serviço partir. No boot pesado de depois de uma atualização, os
serviços .NET (RM.Host, APIs) e o SQL Server estouram esse tempo e ficam parados — e a
recuperação configurada no serviço ("reiniciar") **não age em falha de partida**, só quando
o serviço trava depois de rodar. Foi o que deixou o `rh-web-248` sem `RM.Host.Service` na
noite de 15/10/2026, depois do reboot do Windows Update às 17:30.

O RMon marca o serviço de início automático que está parado e cujo alerta abriu antes do
boot ou até `boot_janela_min` (30) minutos depois dele. O alerta passa a dizer
"(inicio automatico: nao subiu apos o reboot de 15/10 18:24)", e o serviço ganha a etiqueta
vermelha **nao subiu apos o reboot** no painel e na tela do servidor. Serviço que caiu horas
depois do boot fica sem a marca.

**O RMon sobe esse serviço sozinho — e qualquer outro serviço monitorado, a qualquer hora.**
É o guardião (`scheduler.iniciar_automatico`). Entram os fixos do `servers.yaml`, os
descobertos por padrão (`RM.Host*`) e o `Elastic Agent`: parado depois de reboot, de queda ou
de alguém ter parado sem janela de manutenção, volta. Ficam de fora só o serviço
**Desabilitado** (foi desligado de propósito), o que nem existe no host e o host em manutenção.

- Nada antes de `boot_iniciar_min` minutos de uptime (padrão 10), para o boot assentar.
- **Não desiste.** A 1ª tentativa é na hora; as seguintes esperam 2, 5, 10, 15 min e daí
  `autocorrecao_teto_min` (padrão 30) entre uma e outra, enquanto estiver parado. Host que não
  respondeu ao comando (WinRM engasgado) não conta tentativa: repete no ciclo seguinte.
- Serviço em transição (`StopPending`/`StartPending`) é deixado assentar; preso nisso por 5 min,
  é **reiniciado** (o processo travado é morto). Em 16/10/2026 o `Elastic Agent` do .188 ficou uma hora sem conseguir partir depois do
  reboot (estourava os 30 s do Windows) e liberou sozinho às 11:05; o limite antigo de 3
  tentativas já tinha desistido.
- Sem `Start-Service`: ele espera o serviço chegar a Running sem prazo, e num host lento o
  WinRM estourava antes. O RMon dispara o `sc.exe start` de todos os alvos do host numa chamada
  só, confere por até 25 s e registra o estado de cada um com o motivo do Windows quando não
  subiu (eventos 7000/7009/7023 do SCM).
- Cada tentativa vai para a linha do tempo (tipo `acao`). Para o canal vão as 3 primeiras, as que
  deram certo e uma a cada 6. A conta fica no banco, então um restart do RMon não recomeça do zero.
- `boot_iniciar_min: 0` (em /admin) volta a só avisar.

### Portal com processo antigo (`PORTALVELHO`)

O RM.Host ativa os serviços sob demanda. Reiniciado, o `w3wp` que já estava no ar continua
chamando endereços que o host novo não tem, e as APIs do portal respondem **500**
(`EndpointNotFoundException`) até o pool ser reciclado. A página é estática e segue 200, então
a checagem HTTP não vê. Foi assim em 17/11, 25/11 (quase 2 h) e 30/11/2026.

- Só em servidor com `portal_pools` no `servers.yaml`, e só para esses pools.
- A cada coleta o RMon compara a idade do processo de cada pool com a do RM.Host. Pool de antes
  (ou nascido no primeiro minuto) do RM.Host abre o alerta crítico `PORTALVELHO`, qualquer que
  tenha sido a causa do reinício.
- Na mesma coleta ele **recicla os pools** (`appcmd recycle apppool`) e registra na linha do tempo.
  Com a coleta de 60 s, leva até 2 min depois de o RM.Host subir. Quem está logado no portal pode
  precisar entrar de novo.
- Se falhar, tenta de novo em 2, 5, 10 min e daí `autocorrecao_teto_min`, sem desistir.
- Não age com o RM.Host parado ou subindo, nem com o servidor em manutenção (age quando ela termina).
- `portal_reciclar: 0` (em /admin) volta a só avisar.

### Agente do Elastic

O `Elastic Agent` é vigiado em todo servidor que o tiver instalado (`defaults.agent_patterns`,
padrão `["Elastic Agent"]`; `[]` desliga). Ele é descoberto à parte dos `service_patterns`, para
a pasta dele não entrar na verificação do broker do RM. Parado com início automático, vira o
alerta **âmbar** `agente:Elastic Agent`: o RM segue funcionando, só o histórico do Elastic fica
cego. O guardião o sobe sozinho **a qualquer hora**, sem limite de tentativas (ver acima). No ar,
mas mudo para o Elastic (aviso "Fora do padrao: agente do Elastic"), ele é **reiniciado** do mesmo
jeito; se travar no stop, o RMon mata o processo dele (nunca um `svchost` compartilhado) e sobe de novo.

O `winlogbeat` e o `metricbeat` 8.13.4 que sobraram no .4 e no .248 não entram: apontam para o
Kibana antigo (10.10.10.9) e saem sozinhos segundos depois de subir.

### Bancos de dados: o que cada alerta pede

| Alerta | Canal | O que fazer |
|---|---|---|
| **Bloqueio no banco** (`SQLBLOQ`) | Telegram | A mensagem nomeia quem segura (sessão, usuário, máquina, programa). Sessão "ociosa" com transação aberta = tela/processo travado do lado da aplicação: veja em **Bancos** o último comando e fale com o usuário ou encerre a sessão dele no RM. O RMon não encerra nada no SQL. |
| **SQL Server sem resposta** (`SQL`) | Telegram | O Windows responde mas o SQL não aceita o login do RMon. Veja o serviço no cartão; se estiver de pé, o erro diz o motivo (senha, modo de usuário único, conexões esgotadas). |
| **Disco** (`DISK`) | Telegram | C: em 90% (como nos outros servidores: só o C: alerta). Veja em **Bancos** qual log está cheio e por quê. |
| **Backup do banco do RM** (`SQLBKPRM:`) | Telegram | Último backup completo/diferencial com mais de 30 h: confira o job de backup (Agent ou Veeam). |
| Log do banco, backup de outro banco, consulta longa, disco lento, deadlock, job do Agent, SQL reiniciado | só tela e resumo das 8 h | Âmbar: olhar no dia; não exige ação imediata. |

O guardião **não** sobe o SQL Server nem o Agent dos bancos (`autocorrecao: false`): o
alerta do serviço parado vai ao Telegram, e quem decide subir é a pessoa (pode ser
manutenção). Abra janela de manutenção antes de mexer no banco.

### Lembrete de crítico aberto

Problema vermelho que segue aberto volta ao canal a cada `lembrete_h` horas (padrão 4h),
com o tempo desde que abriu: "⏰ segue aberto ha 8h06: ...". Avisos âmbar não têm lembrete:
eles vão para o resumo diário. O controle de "quando foi o último aviso" fica no banco,
então um restart não dispara o lembrete de novo.

### Resumo diário

Na hora `resumo_hora` (padrão 8h) sai um resumo com os críticos e avisos abertos,
inclusive os que nunca notificam (jobs com erro, SQL fora), quem está em manutenção e o
movimento das últimas 24h. Se o resumo da manhã não chegou, o RMon parou. Os dois valores
ficam em *Admin* → *Limiares de alerta* e mudam sem restart.

### Encerrar um JobRunner que está estourando

**O RMon encerra sozinho** o JobRunner que passa de 4 GB ou que cresce 400 MB/min acima de
768 MB. Ele lê os processos de job a cada 15 s, além da coleta de 60 s. Isso vale desde 19/10, quando o .188 e o .222
travaram minutos depois do aviso. A mensagem no canal diz o job e quem o pediu: avise o
usuário, porque o RM perde aquela execução. Na tela do servidor o processo aparece como
**encerrado pelo RMon**. Limiares e como desligar:
[CONFIGURACAO.md](CONFIGURACAO.md#encerramento-automático).

Para encerrar manualmente: na tela do servidor, cada um dos maiores `RM.Host.JobRunner` (os que a coleta lista) tem um **✕** ao lado. A confirmação
mostra o job e quem o pediu, e exige o PID digitado. Antes de matar, o host confere três
coisas: o processo ainda existe, ainda é um JobRunner e tem a mesma hora de início que a
coleta viu (PID reaproveitado não morre por engano). O RM perde aquela execução. A ação vai
para a auditoria, para a linha do tempo e para o canal. Prefira cancelar o job no RM: o ✕
é para quando não dá tempo.

### Rever um job encerrado

Em **Jobs** (`/jobs`), o bloco *Jobs encerrados pelo RMon* guarda cada encerramento dos
últimos 30 dias, automático ou pelo botão, inclusive os que falharam. É o mesmo evento do
alerta do canal, com o que se soube depois:

- **o relatório** (código e nome no RM, lido do `VALORPARAMETROS`), o número do job e
  **quem pediu**, com o nome completo do cadastro do RM;
- **tempo**: quanto o job rodou até ser encerrado. A conta é feita no relógio do SQL Server,
  que anda ~40 s à frente da VM;
- **motivo** (a regra que disparou, com os números) e **memória**: quanto foi liberado, quanto
  o servidor tinha em uso naquele minuto e a curva do processo até o fim. A curva junta as
  leituras de 15 s do próprio RMon, as coletas e o Elasticsearch;
- **filtro**: o filtro usado, ou o aviso **sem filtro**;
- **no RM**: como o RM fechou a execução (em geral "falha crítica");
- **depois**: se a mesma pessoa pediu o mesmo relatório de novo nas 24 h seguintes, e se deu
  certo. Em 23/10 a maria refez o relatório encerrado e ele concluiu em 14 s. É o sinal de
  que a regra foi dura demais com aquele relatório.

Os encerramentos de antes do bloco existir (20 a 23/10) foram carregados da auditoria. As
leituras das coletas e do Elastic ficam gravadas no registro depois de 3 minutos, porque a
tabela de coletas só guarda 30 dias.

### Job preso: achar qual é e parar

Job **preso** é execução em andamento há mais de `jobs_stuck_min` (30 min), ou com a hora
marcada vencida sem nenhum executor começar (**aguardando**). Job **recorrente** que já
concluiu pelo menos 3 vezes não conta como preso enquanto não passar de 1,5× a mais longa
das suas últimas 10 execuções: a Exportação de Dados das 12:30 leva de 20 a 45 min todo dia e
entrava na fila parada de 13:00 a 13:15. A tela de Jobs mostra quantas rotinas estão nessa
situação. Toda tela diz qual é o job preso:

- **Mural**: o cartão ganha uma linha vermelha com o job mais antigo e quem pediu
  (`PRESO HÁ 3H14 · Gerar Relatório · fulano`, e `+N` para o resto). O letreiro repete com o
  número do job. Para o admin, a linha leva à lista do servidor.
- **Painel** (`/`): a pílula "N job(s) preso(s) · ver e parar" mostra o nome logo abaixo.
- **Jobs** (`/jobs`, todos os servidores) e **tela do servidor** (só os dele): o bloco
  *Jobs presos* lista cada execução com idade, nome, número do job, quem pediu, executor,
  PID e memória do processo. Pedido repetido da mesma pessoa é destacado: em 20/10 a mesma
  usuária gerou o mesmo relatório quatro vezes, em três executores, porque não terminava.

Como parar, em cada linha:

1. **✕ Encerrar job** (admin): fecha o JobRunner daquela execução. Na hora do clique o
   RMon pergunta de novo ao banco do RM se o job segue aberto, naquele servidor e naquele
   PID. O JobRunner é reaproveitado entre jobs, e o PID que a coleta viu minutos antes pode
   já estar rodando o job seguinte. Se o PID não está entre os maiores da coleta, o host só
   encerra processo que já existia quando o job começou. Tudo vai para a auditoria e o canal.
2. **Cancelar pelo RM**: *Gerenciamento de Jobs*, procure o número (o botão *Copiar nº*
   ajuda). É o único caminho para os que estão **aguardando**: ainda não há processo.
3. **Avisar quem pediu**: o nome leva às sessões da pessoa. Relatório sem filtro é a causa
   mais comum.

### Servidor travado sem contato

Sem WinRM e com o Elastic também mudo, o Windows travou, e não só o WinRM. VM é reiniciada
pelo Incus: os nós do NLB pela regra do [NLB.md](NLB.md), os demais pela de
[CONFIGURACAO.md](CONFIGURACAO.md#servidor-travado-sem-contato-defaultsreinicio).
Servidor físico, como o .222, não tem como ser reiniciado pelo RMon: sai o alerta crítico
**"Sem contato e sem como reiniciar"** e o reset é no console. A proteção dele é o
encerramento automático do JobRunner, que não deixa o job esgotar a memória. E, quando
instalado, o [teto de memória no Windows](#teto-de-memória-do-jobrunner-no-windows).

### Teto de memória do JobRunner no Windows

O encerramento automático depende de o RMon **ver** o processo crescer. Em 19/10 o JobRunner
do .188 foi de 0,4 a 4,2 GB entre duas leituras, e um estouro assim dentro de um único
intervalo ainda derruba o servidor. O .222 é físico e não tem como ser reiniciado de fora.
O teto resolve isso no próprio Windows: um serviço do RMon põe cada `RM.Host.JobRunner`
num **Job Object** com limite de memória por processo (`JOB_OBJECT_LIMIT_PROCESS_MEMORY`).
Quando o processo pede memória acima do teto, o Windows nega. O job falha por falta de
memória e o servidor segue de pé, sem depender de coleta, rede ou WinRM.

**Dois modos.** O padrão é `registrar`: nada é bloqueado e um limite só de aviso grava no
Event Log quando o processo passaria do teto. É o modo para calibrar. Em `aplicar` o
Windows nega a memória. O modo muda sem reinstalar e vale em até 2 s.

**O que o RM faz quando o JobRunner fica sem memória.** O RM já passou por isso sem teto.
Em 06/10 às 21:14, o PID 47072 do WIN2016 morreu com `System.OutOfMemoryException`
(eventos 1026 e 1000 no Application). O RM marcou o job 2417813 (`EduGeraHorarioTurmaData`)
como STATUS 7, **"Ocorreu uma falha crítica no processo"**. O RM.Host mantém 16 JobRunners
por instância (`RM.Host.Service` e `RM.Host.Service1`), sempre como filhos dela, e repõe o
que morre. Com o teto em `aplicar` o desfecho para o RM é o mesmo, só que no teto, e não
quando o servidor inteiro já está sem memória.

**Job do próprio RM.** Conferido em 19/10 no .188 e no .222: nenhum dos 32 JobRunners de cada
um, nem os RM.Host, estava em Job Object (`IsProcessInJob` = falso). Se um dia o RM passar a
usar job, o Windows Server 2016 aceita job dentro de job e vale o limite mais apertado.
O serviço registra no evento 1010 quando o processo já estava em outro job ("aninhado").

**Teto padrão:** 6144 MB por processo, sem passar de 40% da RAM do servidor. Nos servidores
de hoje: .248 (8 GB de RAM) fica com 3 GB, .223 (10,5 GB) com 4 GB e os demais com 6 GB. Ele
fica acima do encerramento automático (4 GB): quando o RMon vê o processo crescer, ele
encerra primeiro. O teto é para o estouro que acontece entre duas leituras.

**Instalar** (só com o OK do Bruno; comece pela homologação). Pela VM, sem copiar nada para o
servidor, porque o script leva o `deploy/windows/` pela própria sessão WinRM:

```bash
sudo -u rmon /opt/rmon/.venv/bin/python /opt/rmon/deploy/limite_jobrunner_remoto.py checar
sudo -u rmon /opt/rmon/.venv/bin/python /opt/rmon/deploy/limite_jobrunner_remoto.py instalar homolog-218
sudo -u rmon /opt/rmon/.venv/bin/python /opt/rmon/deploy/limite_jobrunner_remoto.py instalar fin-sge-jobs-222 --teto-mb 6144
```

Ou no servidor, como administrador, com a pasta `deploy\windows` copiada para ele:
`powershell -ExecutionPolicy Bypass -File instalar-limite-jobrunner.ps1 [-Modo aplicar] [-TetoMB 6144]`.
O instalador compila o `RMonLimiteJobRunner.cs` com o `csc.exe` do .NET Framework 4 do próprio
servidor. Nenhum binário é baixado, e o compilador existe nos 8 servidores (conferido em 19/10).
Depois ele cria o serviço `RMonLimiteJobRunner` (LocalSystem, automático, volta sozinho em
1 min se cair) e confere que os JobRunners ficaram sob o teto. Rodar de novo atualiza.

**Trocar o modo:** `limite_jobrunner_remoto.py modo fin-sge-jobs-222 aplicar` (ou `registrar`). No
servidor: `Set-ItemProperty HKLM:\SOFTWARE\RMon\LimiteJobRunner Modo aplicar`. A configuração
toda fica nessa chave (`Modo`, `TetoMB`, `Processo`, `Pais`, `IntervaloMs`) e é relida a cada
varredura.

**Desinstalar:** `limite_jobrunner_remoto.py desinstalar SERVIDOR`, ou no servidor
`desinstalar-limite-jobrunner.ps1`. Ao parar, o serviço tira o teto de todos os JobRunners no
ar, sem reiniciar nada do RM. **Parar o serviço também tira o teto**, e a tela mostra isso em âmbar.

**Calibrar antes de ligar.** Deixe em `registrar` uma ou duas semanas e veja na tela do servidor
(ou no Event Log) quem passaria do teto. O evento 1030 traz o maior consumo de cada JobRunner
que chegou a metade do teto. Ligue `aplicar` quando nenhum job legítimo passar dele. Cuidados:

- o teto conta a memória **privada** (a mesma que esgota a memória reservada do servidor), não
  a RAM em uso;
- o JobRunner é reaproveitado entre jobs: o que um job deixou alocado conta para o seguinte;
- em `aplicar`, falha o job que estiver rodando naquele processo quando o teto bate. Quase
  sempre é o relatório sem filtro, mas não necessariamente.

**Na tela do servidor**, o painel **Teto de memória dos processos de job no Windows** aparece
abaixo dos processos de job. Ele mostra o modo (verde = ligado, azul = só registra, âmbar =
parado ou sem notícia), quantos processos estão sob o teto, o maior agora e os últimos que
passaram do teto. A leitura vem da coleta WinRM, que só lê o arquivo de estado do serviço
(`C:\ProgramData\RMon\LimiteJobRunner\estado.json`).

Eventos no log Application, origem `RMon-LimiteJobRunner`:

| ID | Nível | O que é |
|---|---|---|
| 1000 / 1001 | Informação | serviço iniciou / parou (ao parar: quantos ficaram sem teto) |
| 1002 | Aviso | a configuração mudou (modo ou teto), aplicada a todos |
| 1010 | Informação | JobRunners novos postos sob o teto (PID e pai) |
| 1011 | Informação | JobRunner com outro processo pai: ficou sem teto |
| 1020 | Aviso | `registrar`: o processo passou do teto (nada bloqueado) |
| 1021 | Erro | `aplicar`: bateu no teto e o Windows negou a memória (aparece em *Erros do Windows*) |
| 1030 | Aviso / Informação | JobRunner que passou do teto ou chegou a metade dele terminou: maior consumo e código de saída |
| 1090 / 1091 | Erro | não conseguiu pôr o processo sob o teto / mudar o teto |
| 1096–1099 | Erro | estado, configuração ou falha interna (repetidos no máximo a cada 10 min) |

Teste local, sem instalar nem ser administrador: compile o `.cs` com o `csc.exe` e rode
`RMonLimiteJobRunner.exe -console -processo:NOME -pais:* -teto:300 -modo:aplicar -estado:C:\temp\lj -segundos:60`.
Ele age sobre os processos com aquele nome e escreve os eventos no console.

---

## Fontes de dados e padronização

A faixa abaixo do topo de toda tela diz quantos hosts o **WinRM** alcançou e se o
**Elastic** está respondendo. Quando algum servidor sai do padrão de coleta, ela mostra
em vermelho **"N servidor(es) fora do padrão de coleta"**. Clique na faixa para abrir
`/fontes`:

- **Padronização:** o que está divergente e por quê. Para os nós do NLB, mostra o
  `SecurityLayer` do RDP, a NLA e o último 1149, lado a lado;
- **Quem fornece o quê:** que dado vem do WinRM e qual vem do Elastic;
- **Por servidor:** se o WinRM respondeu, se o agente do Elastic está vivo e de onde
  vieram o JobRunner e as contagens de RDP.

O aviso **Fora do padrão** é âmbar e notifica uma vez. Ele aparece quando:

- um nó do NLB está com `SecurityLayer`/NLA diferente dos pares, ou não grava o 1149. A
  correção está em [NLB.md](NLB.md#padronização-entre-os-nós);
- o agente do Elastic de um servidor está calado enquanto os outros mandam. Reinicie o
  serviço `Elastic Agent` no host.

## Elasticsearch: série do JobRunner e RDP do NLB

Com o Elasticsearch ligado (ver [CONFIGURACAO.md](CONFIGURACAO.md#elasticsearch-opcional-só-leitura)):

- a tela de cada servidor do RM ganha o gráfico **Memória do maior JobRunner** (24h, 7 ou
  30 dias), com as linhas de aviso e crítico. É onde se vê se o estouro de hoje já tinha
  acontecido antes, e quanto tempo o processo levou crescendo;
- host sem WinRM ainda mostra (e alerta) o JobRunner, lido do Elastic. Encerrar exige WinRM:
  nesse caso o ✕ some e o caminho é cancelar o job no RM;
- a tela **NLB** diz de onde veio cada contagem (Elastic, WinRM ou as duas). Passe o mouse
  para ver as duas leituras. Com as duas, vale a mais saudável: o Elastic nunca drena um nó
  que a leitura local não drenaria;
- o **resumo diário** lista os servidores cujo agente do Elastic parou. Agente parado passa
  despercebido, e com ele somem a série e as contagens do Elastic. Reinicie o serviço
  `Elastic Agent` no host.

Se o Elastic sair do ar, o RMon segue pelo WinRM sem perder coleta; o journal registra uma
linha a cada 5 minutos e a tela do servidor mostra o erro.

---

## Coleta instável (alertas DOWN intermitentes)

Sintoma: um servidor alterna "sem contato" e "resolvido" várias vezes por hora,
sempre com `WinRMOperationTimeoutError`, enquanto o serviço segue atendendo os
usuários normalmente.

Não é queda do host. Medindo as fases da chamada WinRM, um servidor saudável
abre shell e devolve a saída em ~0,2s de forma constante; um servidor sobrecarregado
trava esporadicamente de 12s a 115s em qualquer fase (abrir shell, iniciar o comando
ou receber a saída) — e a tentativa imediatamente seguinte responde em menos de 1s.
Estourado o `operation_timeout_sec`, a coleta era marcada como falha e virava alerta.

O RMonitor já absorve isso (repetição da coleta + `down_after`, ver
`docs/CONFIGURACAO.md`). Se ainda assim houver alertas, a causa é do lado do Windows.
Para confirmar e agir:

```bash
# taxa de falha de coleta por servidor nas ultimas 24h
sudo -u postgres psql rmon -c "SELECT server, count(*) total,   count(*) FILTER (WHERE NOT reachable) falhas FROM checks   WHERE ts > now() - interval '24 hours' GROUP BY 1 ORDER BY 2 DESC;"
```

Nos hosts afetados, verificar na aba **Ocorrências** se há `Application Error`/
`Application Hang` do `RM.exe` e quantas sessões RDP estão abertas: travamentos de
WinRM costumam acompanhar sobrecarga do servidor de aplicação. Encerrar sessões
presas (tela **Sessões**) ou reiniciar o host resolve o sintoma.

---

## DLL da pasta Custom bloqueada pelo Windows

Sintoma: um job de customização falha com *"Erro ao carregar dados para execução do job"* e
passa quando o usuário executa de novo (caiu em outro servidor). Aconteceu com o doc.Xpress
no SRV11 de 25 a 30/11/2026: as DLLs novas foram copiadas de uma pasta com a marca de
arquivo baixado da internet, e o .NET se recusa a carregá-las.

O RMon mostra no cartão do servidor, no painel **Customizações do RM** da tela do servidor
(quais DLLs) e em **Jobs** (quais classes não carregaram, onde e desde quando).

Corrigir, no servidor, como administrador, depois de conferir a origem dos arquivos:

```powershell
Get-ChildItem 'C:	otvs\CorporeRM\RM.Net\Custom\*.dll' | Unblock-File
```

Se o job ainda falhar, reinicie os RM.Host daquele servidor. **Não** é preciso apagar o
broker. Para não repetir: rode o `Unblock-File` no pacote antes de copiar as DLLs.

---

## Broker truncado (customizações não carregam)

Sintoma: depois de instalar um pacote TOTVS, apagar o `_BrokerCustom.dat` e reiniciar o
RM Host, o serviço sobe **com sucesso**, mas o arquivo é recriado com uma fração do
tamanho normal (ex.: 50 KB no lugar de 560 KB) e as customizações não carregam para os
usuários daquele servidor.

### Causa confirmada (18/11/2026): a conta que gera

O `RM.Host.Service` na `NetworkService` gera o `_BrokerCustom.dat` **sem a pasta
`Custom`** (55.063 bytes, 8 de 8 tentativas no .190 em 17/11). O mesmo serviço, no
mesmo servidor, rodando com a **conta de administração** gera o arquivo completo:
.188 579.821, .190 580.706, .34 579.821 em 18/11. Não é o executável (serviço x
console): é a conta.

**Não copie o broker de um servidor para outro.** Regere no próprio host com a conta
de administração. Instalação feita pelo RMon com `broker_regen: true` na ação faz
isso sozinha logo depois do instalador (ver `docs/CONFIGURACAO.md`, "Regerar o broker
com a conta de administração"); o resultado aparece na tela de Instalações.

O histórico abaixo (agosto) é de antes dessa descoberta e fica como registro.

### Por que acontece

`_BrokerCustom.dat` é o cache de reflexão sobre as DLLs de customização
(`RM.Net\Custom`, ~65 MB / 237 assemblies neste parque). O `RM.Host` só o gera quando o
arquivo **não existe** — e é isso que torna qualquer geração ruim permanente: como o
arquivo passou a existir, todo start seguinte reusa o cache curto, o serviço sobe "com
sucesso" e as customizações não carregam.

O que o histórico do RMon mostra, com o tamanho de cada geração (parque SGE, onde o
arquivo íntegro tem 571.588 bytes):

| host | 1ª geração | 2ª | 3ª |
|---|---|---|---|
| `.190` 21/08 | 17:26 → **55.061** | 17:28 → **55.061** | 17:30 → 571.588 ✅ |
| `.188` 21/08 | 17:30 → **553.582** | 17:31 → 571.588 ✅ | |
| `.223` 21/08 | 17:36 → **553.582** | 17:37 → 571.588 ✅ | 17:42 → **553.582**, 17:43 → ✅ |
| `.222` 21/08 | 17:31 → 571.588 ✅ | | |
| `.34` 24/08 | 15:53 → **55.061** | 16:00 → **55.061** | (arquivo copiado à mão) |

Três coisas se leem daí:

1. **A primeira geração sai incompleta com frequência, em qualquer host** — não é defeito
   do `.34` nem do `.188`. O `.190`, que servia de "servidor bom" para copiar o arquivo,
   também gerou 55.061 na primeira tentativa.
2. **O tamanho errado é determinístico** (55.061 exato em gerações diferentes, em hosts
   diferentes; 553.582 idem). Não é corte aleatório por falta de recurso: é o broker de um
   **subconjunto estável** de assemblies — o que aquele processo enxergou naquele start.
3. **Uma geração posterior completa o arquivo.** Onde alguém repetiu o ciclo, o tamanho
   subiu para 571.588 e ficou.

Por que exatamente o segundo start enxerga mais que o primeiro ainda **não está
confirmado** — a suspeita é qual processo gera (o serviço `RM.Host` sozinho versus o
conjunto que sobe depois, com `RM.exe` e `JobRunner` já carregando customização). Isso
exige um teste controlado em homologação para afirmar.

**O que já foi descartado com dados:** falta de memória. Em 24/08 no `.34` a geração
truncada aconteceu com a máquina recém-reiniciada, *commit charge* entre 3% e 10% e
87 GB de limite — e sem nenhum erro no Visualizador de Eventos.

#### O erro de commit é outro problema, real, e já corrigido

Em 10/08 e 18/08 o `.34` registrou falhas de start com o pagefile no modo automático:

```
RM.Host.Service — System.IO.FileLoadException: ... O arquivo de paginação é muito
  pequeno para que esta operação seja concluída. (HRESULT: 0x800705AF)
  em RM.Lib.RMSBroker.InternalStartHost()

RM.Host.Service — Erro ao Registrar Servers iniciais (2) - BrokerServer: Erro ao ler
  arquivo ...\_Broker.dat: 'System.OutOfMemoryException'
```

`0x800705AF` é `ERROR_COMMITMENT_LIMIT` — nem RAM livre, nem disco: o limite de commit
(RAM + pagefile). Isso derrubava o start do RM.Host e **pode** deixar um broker parcial
para trás, mas não é o que explica as gerações truncadas acima. O pagefile fixo (passo 1)
resolve essa falha; não resolve o broker incompleto.

### Correção definitiva

1. **Tirar o arquivo de paginação do modo automático** nos hosts do RM. O tamanho fixo
   (inicial = máximo) sai do maior entre: **16 GB**, **1,5× o pico já usado do pagefile**
   e **metade da RAM** — sem passar de 1/4 do espaço livre em `C:`. Hosts de mesmo papel
   ficam iguais, para não virar caso a caso na hora do incidente.

   Aplicado em 21/08/2026 (**efetivo no próximo reboot** de cada host):

   | Host | RAM | pagefile antes (aloc / pico) | limite de commit antes | pagefile fixo | limite depois |
   |---|---|---|---|---|---|
   | `.34` SRV06N | 55,5 GB | 8 / 0,1 GB | 63,5 GB | 32 GB | ~87 GB |
   | `.188` WIN2016 | 32 GB | 25 / **21,3** GB | 56,6 GB | 32 GB | ~64 GB |
   | `.190` WIN2016-2 | 32 GB | 4,9 / 1,2 GB | 36,7 GB | 32 GB | ~64 GB |
   | `.222` SRV11 (jobs) | 15,9 GB | 49 / **48,4** GB | 63,8 GB | 80 GB | ~96 GB |
   | `.223` SRV12 (web) | 4,7 GB | 1,7 / **1,7** GB | **6,4 GB** | 16 GB | ~21 GB |
   | `.218` FIEPSRV-008 (homolog) | 16 GB | 2,4 / 0,5 GB | 18,4 GB | 16 GB | ~32 GB |

   Os três em negrito já vinham batendo no teto: o pico de uso do pagefile encostou no
   que estava alocado, que é o retrato do `ERROR_COMMITMENT_LIMIT` acontecendo.

   ```powershell
   $cs = Get-WmiObject Win32_ComputerSystem
   if ($cs.AutomaticManagedPagefile) { $cs.AutomaticManagedPagefile = $false; [void]$cs.Put() }
   # Sem -Filter: escapar barra invertida em WQL e fonte de "consulta invalida"
   $pf = @(Get-WmiObject Win32_PageFileSetting | Where-Object { $_.Name -like 'C:*' })[0]
   if (-not $pf) { $pf = ([WmiClass]'Win32_PageFileSetting').CreateInstance(); $pf.Name = 'C:\pagefile.sys' }
   $pf.InitialSize = 32768; $pf.MaximumSize = 32768; [void]$pf.Put()
   ```

   Quem manda no próximo boot é o registro — confira ali, não no WMI:

   ```powershell
   (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management').PagingFiles
   ```

   Se a criação da instância falhar depois de desligar o automático, **volte
   `AutomaticManagedPagefile` para `$true`**: ficar sem pagefile nenhum é pior que o
   problema original. E confira que `C:` tem o espaço da diferença, porque o arquivo só
   cresce até o tamanho novo no boot.

   Depois do reboot, `AllocatedBaseSize` tem de vir com o valor fixado:

   ```powershell
   Get-WmiObject Win32_PageFileUsage | Select-Object Name, AllocatedBaseSize, PeakUsage
   ```

2. **Gerar o broker e não aceitar o primeiro resultado.** Este é o passo que resolve o
   sintoma hoje, enquanto o mecanismo não está confirmado. Pare **todos** os `RM.Host*`
   do host, apague o `_BrokerCustom.dat`, suba **um** serviço só, espere o arquivo parar
   de crescer e **confira o tamanho**:

   ```powershell
   (Get-Item 'C:	otvs\CorporeRM\RM.Net\_BrokerCustom.dat').Length
   ```

   Enquanto não bater o tamanho de referência do host (571.588 no SGE), **apague o
   arquivo e repita** — não adianta reiniciar por cima, porque com o arquivo existindo o
   RM não gera de novo. Foi repetindo o ciclo que `.188`, `.190`, `.222` e `.223`
   chegaram ao arquivo íntegro em 21/08.

3. **Só então liberar.** Copiar o arquivo de outro host do mesmo parque continua sendo
   saída válida e imediata — os hosts do SGE têm o arquivo byte a byte igual. Mas copie
   sabendo que é paliativo: o RMon avisa se o host voltar a subir com o broker curto.

### O que o RMonitor faz

A coleta lê tamanho e data de `_BrokerCustom.dat`/`_Broker.dat` em cada host e compara
com o maior tamanho que aquele host já teve; abaixo de `broker_min_pct` (padrão 60%) sai
alerta `broker:_BrokerCustom.dat` no Telegram e uma tarja no card do servidor.

O veredito só é dado quando o arquivo **parou de crescer** — duas coletas seguidas com o
mesmo tamanho e a mesma data. Isso vale um ciclo de espera (~1 min), não uma janela fixa:
no incidente de 24/08 o broker do `.34` ficou truncado por 7 minutos e a janela de 10 que
existia antes engoliu o evento inteiro, sem alertar ninguém.

O `commit charge` também é coletado e alerta em `commit_pct` (padrão 90%) — é o indicador
da falha de start descrita acima, não do broker incompleto. Ver
[CONFIGURACAO.md](CONFIGURACAO.md#broker-do-rm-defaultsbroker).

### O que falta confirmar

Por que o segundo start enxerga mais assemblies que o primeiro. O teste que decide é em
homologação (`.218`), com o arquivo salvo antes: parar os `RM.Host`, apagar o broker,
subir **só o serviço** e medir; depois abrir um `RM.exe` e medir de novo. Se o tamanho só
completar com o cliente no ar, a correção definitiva passa a ser gerar o broker com o
cliente — e não com o serviço — antes de liberar o host.
