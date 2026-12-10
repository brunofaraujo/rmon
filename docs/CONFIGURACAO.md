# Configuração

A configuração do RMonitor está em **dois lugares**:

- **`config/servers.yaml`** — inventário (o *que* monitorar). Versionável apenas como `.example`.
- **`.env`** — segredos (chaves, senhas, credenciais). **Nunca** versionado.

---

## Inventário (`config/servers.yaml`)

Copiado de `config/servers.example.yaml`. Estrutura completa:

```yaml
poll_interval_seconds: 60          # intervalo do polling (segundos)
# defaults.coleta_espera_s (opcional): quanto o ciclo espera as coletas (padrão: o
# intervalo - 15 s). Coleta normal leva 2,5 a 5 s; quem passa disso conta como "sem
# resposta" no ciclo e não atrasa os outros servidores.

winrm:
  scheme: https                    # https (5986, recomendado) ou http (5985)
  port: 5986
  transport: ntlm                  # ntlm | kerberos | credssp
  server_cert_validation: ignore   # ignore (self-signed) | validate
  read_timeout_sec: 30
  operation_timeout_sec: 25

defaults:                          # aplicados a todos os servidores (sobrescrevíveis)
  alerts:
    disk_pct: 90                   # alerta se disco principal (C:) >= 90%
    mem_pct: 90                    # alerta se memória >= 90%
    app_ms: 3000                   # app_health respondendo, porém > 3000ms = "lento"
    jobs_failed: 3                 # AVISO (só na tela) se >= N jobs terminaram com erro na janela
    jobs_all_failed: 10            # ALERTA: N+ execuções na janela e nenhuma com sucesso
    jobs_carga_min: 2              # ALERTA: N+ jobs que o servidor não conseguiu nem carregar (0 desliga)
    jobs_carga_janela_min: 720     # por quanto tempo uma dessas falhas conta
    jobs_stuck_min: 30             # janela da fila: minutos sem NENHUMA conclusão e idade
                                   # a partir da qual a execução em andamento conta como presa
    jobs_stuck_jobs: 2             # quantas execuções presas (ou esperando pickup) para alertar
    jobs_stuck_checks: 3           # coletas seguidas vendo a fila parada antes de alertar
    jobs_orphan_min: 360           # acima disso a execução sem conclusão é resíduo, não fila
    down_after: 3                  # coletas seguidas sem contato antes de alertar DOWN
    jobrunner_warn_gb: 4           # ALERTA (âmbar): um RM.Host.JobRunner com 4+ GB de memória privada
    jobrunner_gb: 8                # ALERTA (vermelho): 8+ GB — o commit do host esgota em minutos
    jobrunner_kill_gb: 4           # o RMon ENCERRA sozinho o JobRunner com 4+ GB (0 desliga)
    jobrunner_kill_mb_min: 400     # ... ou que cresce 400+ MB/min entre duas coletas (0 desliga)
    jobrunner_kill_min_mb: 768     # ... já acima de 768 MB (abaixo disso é carga inicial)
    jobrunner_kill_carga_mb: 150   # ... e em carga (acima de 150 MB)
    jobrunner_kill_carga_s: 60     # ... há 60+ s (0 em qualquer um desliga a condição)
    lembrete_h: 4                  # crítico (vermelho) ainda aberto é notificado de novo a cada 4h (0 desliga)
    confirma_min: 5                # só manda ao Telegram o que segue aberto há 5 min; o que pisca fica só no painel (0 = na hora)
    resumo_hora: 8                 # hora do resumo diário no Telegram (-1 desliga)
    boot_janela_min: 30            # serviço automático parado cujo alerta abriu até 30 min após o boot = "não subiu após o reboot"
    boot_iniciar_min: 10           # guardião: serviço monitorado parado volta sozinho a qualquer hora, a partir de 10 min de uptime (0 desliga: só avisa)
    portal_reciclar: 1             # pool do IIS mais antigo que o RM.Host é reciclado sozinho (0 = só avisa)
    autocorrecao_teto_min: 30      # guardião nunca desiste: espera 2, 5, 10, 15 e daí 30 min entre tentativas (teto)
  jobrunner:                       # medição dos processos que executam os jobs do RM
    enabled: true
    process: RM.Host.JobRunner     # nome do processo (sem .exe)
    top: 5                         # quantos dos maiores vão para o payload
    sonda_seg: 15                  # sonda leve (só os JobRunners) entre as coletas, para o encerramento automático (0 desliga)
  services: []                     # lista padrão de serviços fixos (se um servidor não definir a sua)
  service_patterns: ["RM.Host*"]
  agent_patterns: ["Elastic Agent"]   # agentes de coleta: âmbar quando parados, o RMon sobe sozinho ([] desliga)   # descoberta automática (curinga) — ver abaixo
  service_exclude: ["RM.Host.Clean*"]   # casam no curinga, mas ficam fora do monitor
  eventlog:
    logs: [System, Application]
    lookback_hours: 24             # janela de ocorrências do Event Log
    noise_ids: [10016, 1058, 1030, 1502, 1500, 7000, 7009]   # IDs ignorados (ruído)
    providers_regex: '\b(RM|TOTVS|SGE|MSSQL|SQL|IIS|W3SVC|WAS|DBAccess|WER)|\.NET Runtime|ASP\.NET|Application Error|Application Hang'
  inventory:                       # inventário do software TOTVS (tela /pacotes)
    enabled: true
    interval_hours: 6              # cadência da coleta (horas)
    only_totvs: true               # ignora software que não é da TOTVS
    totvs_regex: "TOTVS|RM Sistemas|Microsiga|Corpore"
    watch: ["RM.Cst.*", "RM.Lib.*", "*Customizacao*", "*Customizada*", "RM*.exe"]
    custom_folders: ["Custom", "Scripts Especificos"]   # customizações do cliente
    custom_prefix: "RM.*"          # nessas pastas, só os arquivos da TOTVS/RM
    hotfixes: false                # KBs do Windows: é SO, não TOTVS
```

### Campos por servidor

| Campo | Obrigatório | Descrição |
|---|---|---|
| `name` | ✅ | Chave interna do servidor (URLs, banco, histórico). Não aparece como título na tela |
| `label` | — | Nome mostrado no painel, no mural e nas mensagens. Se omitido, vale o nome do computador (COMPUTERNAME) que o inventário coletou, ex.: `SRV06N` |
| `host` | ✅ | IP ou hostname do alvo (destino do WinRM) |
| `cred` | — | Perfil de credencial (mapeia para `RMON_CRED_<PERFIL>_*` no `.env`). Padrão `default` |
| `services` | — | Serviços Windows fixos a checar. Se omitido, usa `defaults.services` |
| `service_patterns` | — | Curingas descobertos no próprio host a cada coleta. Se omitido, usa `defaults.service_patterns` |
| `service_exclude` | — | Curingas que a descoberta deixa de fora. Se omitido, usa `defaults.service_exclude` (padrão `["RM.Host.Clean*"]`) |
| `app_health` | — | `url`, `expect_status`, `timeout_sec` — checagem HTTP independente do WinRM |
| `jobs` | — | `window_min`, `servidor`, `success_status`, `failed_status` — requer login SQL configurado |
| `nlb` | — | `true` = nó de cluster NLB de terminal server: coleta o estado do NLB e os logons RDP e entra na drenagem/reingresso automático (ver [NLB.md](NLB.md)) |
| `elastic_host` | — | `host.name` do servidor no Elasticsearch, quando não for o COMPUTERNAME (ver [Elasticsearch](#elasticsearch-opcional-só-leitura)) |
| `portal_pools` | — | Pools do IIS que falam com o RM.Host deste servidor (ex.: `[FrameHTML, EducaMobile, Corpore.Net]`): reciclados sozinhos quando ficam mais antigos que ele (ver [OPERACAO.md](OPERACAO.md#portal-com-processo-antigo-portalvelho)). Omitido = nada |
| `incus_vm` | — | Instância desta VM no Incus. Servidor travado sem contato é reiniciado por ela (nó do NLB: [NLB.md](NLB.md); fora do NLB: [Servidor travado](#servidor-travado-sem-contato-defaultsreinicio)) |

### Serviços fixos x descobertos (`service_patterns`)

Instâncias de RM.Host nascem e morrem: o time instala uma nova ou desinstala
duas, e o inventário fica desatualizado — foi o que aconteceu no
`fin-sge-app-34`, onde dois RM.Host desinstalados continuavam listados e o
monitor acusava dois serviços em falha.

Com `service_patterns`, o monitor pergunta ao próprio host, a cada coleta,
quais serviços casam com o curinga (compara **nome** e **nome de exibição**,
ex.: `RM.Host*`). O que sobra vira a lista real de RM.Hosts instalados, cada um
com sua própria pílula no painel.

O curinga serve para **descobrir**, não para agrupar: dois serviços que casam
no mesmo padrão com nomes diferentes são serviços diferentes, com funções
diferentes, e o painel nunca os soma numa contagem só. O resumo
`RM.Host.Service · 3/4 instâncias em execução` só aparece para instâncias da
**mesma** aplicação — nomes que diferem apenas pelo número no fim
(`RM.Host.Service`, `RM.Host.Service02`).

Nem tudo que casa no curinga interessa. `service_exclude` lista curingas
(nome **ou** nome de exibição, como na descoberta) que ficam de fora: o serviço
não aparece no painel, não alerta, não entra nas ações e não conta como dono da
pasta para o broker nem para o inventário. O padrão, quando a chave é omitida, é
`["RM.Host.Clean*"]` — o `RM.Host.Cleanner` é uma ferramenta de limpeza
dispensável, que nem precisaria estar ativa; parado ou no ar, não diz nada sobre a
saúde do RM. Declarar `service_exclude: []` desliga a exclusão. Serviço fixo
(`services`) nunca é excluído: se foi nomeado, é para ser vigiado.

A diferença de tratamento entre os dois:

| Situação | Fixo (`services`) | Descoberto (`service_patterns`) |
|---|---|---|
| Serviço não existe no host | 🔴 falha (`NOT_FOUND`) | não aparece — desinstalar não gera alerta |
| Instalado, início `Auto`, parado | 🔴 falha | 🔴 falha |
| Instalado, início `Manual`/`Disabled`, parado | 🔴 falha | 🟡 âmbar (parado de propósito) |

Use `services` para o que **tem** que existir (`W3SVC`, `MSSQLSERVER`) e
`service_patterns` para o que varia com a instalação (os RM.Host). Os dois
podem conviver no mesmo servidor; um serviço que casa nos dois é contado uma
vez só, como fixo. Ações `start`/`stop`/`restart` funcionam também nos
descobertos (limitadas ao que apareceu na última coleta daquele servidor).

> A regra `providers_regex` usa `\b` (fronteira de palavra) para evitar falsos
> positivos (ex.: `FilterManager` casando `rm`). Ajuste conforme seu ambiente.

---

## Ambientes e papéis

Cada servidor declara a que **ambiente** pertence e qual **papel** cumpre:

```yaml
environments:
  fin: "SGE/Financeiro"
  rh: "RH"

servers:
  - name: fin-sge-app-34
    env: fin
    role: app        # app | jobs | web | db | homolog
```

Isso decide o que é comparado com o quê, e é o que impede a tela de misturar
coisas que não têm relação:

- **Ambiente** é o escopo da comparação. SGE/Financeiro e RH são instalações
  separadas do RM, com pacotes, customizações e bases próprias — a tela mostra
  um ambiente de cada vez, e a referência de "atualizado" é a maior versão
  **daquele** ambiente. Um estar em `12.1.2602` e o outro em `12.1.2606` não é
  divergência: é a realidade de duas instalações distintas.
- **Papel** decide o que conta como **falta**. Um servidor da camada web tem um
  conjunto de pacotes um pouco diferente do de aplicação; um item presente nos
  três servidores de aplicação e ausente no web não está "faltando" — é outro
  software. Já divergência de **versão** vale entre quaisquer hosts do ambiente
  que tenham o mesmo item.

Sem `env` e `role` declarados, tudo cai num grupo só — o comportamento anterior.
Se **parte** dos servidores tem `env` e parte não, os que ficaram sem aparecem num
ambiente próprio chamado **Sem ambiente**: host esquecido no YAML fica visível na
tela em vez de sumir do inventário.

A tela abre em **Resumo** — uma linha por item, com a versão instalada (e o
intervalo `menor → maior` quando os hosts divergem), quantos hosts têm o item e o
detalhe host a host só quando você expande. Os itens vêm separados em seções por
fonte (produto, customizações, bibliotecas, instaladores), que é o que impede
`RM.Cst.X.dll` da pasta `Custom` de parecer duplicata do arquivo de mesmo nome na
raiz da instalação — são dois itens de verdade. A visão **Matriz** (item × host,
uma coluna por servidor) continua a um clique, para comparar coluna a coluna.

## Inventário do software TOTVS (`defaults.inventory`)

A tela `/pacotes` compara o software **TOTVS** instalado entre os hosts. O que
não é da TOTVS fica de fora de propósito: navegador, antivírus e runtime não
dizem nada sobre o estado do parque RM. Para inventariar tudo, use
`only_totvs: false`.

A coleta é separada do ciclo de métricas (padrão: a cada 6 h, ~10 s por host) e
produz cinco fontes:

| Fonte | O que é | Exemplo real |
|---|---|---|
| `rm` | **Versão base do produto**: a versão mais frequente entre os assemblies da TOTVS na pasta de instalação | `12.1.2602.1` (2.950 dos 4.200 assemblies) |
| `assembly` | Arquivos rastreados um a um (`watch`): bibliotecas `RM.Lib.*`, interfaces de customização e executáveis, cada um com seu nível de patch | `RM.exe` em `12.1.2602.198` |
| `custom` | A pasta `Custom` da instalação — onde ficam as customizações do cliente | `RM.Cst.CNI_DN.PortalSESI.Form.dll` |
| `registry` | Chaves de desinstalação, filtradas pela TOTVS | `BibliotecaRM`, `TOTVS_CES_RM_Office365_CNI` |
| `hotfix` | `Get-HotFix` (KBs do Windows) — **desligado** por padrão | `KB5034441` |

A pasta de instalação não é configurada: sai do caminho dos serviços já
descobertos por `service_patterns` (`RM.Host*`). Use `paths` só se houver uma
instalação sem serviço associado.

> **`Win32_Product` não é usado.** Consultar aquela classe WMI dispara a
> auto-reparação do MSI em cada pacote, leva minutos e é conhecida por quebrar
> instalação em produção. As chaves de desinstalação dão a mesma informação em
> ~1 s.

**Versão base e resíduo.** Numa instalação do RM a maioria dos assemblies fica
na versão do produto e um punhado sobe de patch pelo RM.Atualizador — isso é
normal e esperado. O que chama atenção é o contrário: arquivo **da mesma linha
de release** que ficou para trás da base, resto de uma atualização que não
trocou tudo. Esse caso vira uma linha própria (`RM - assemblies abaixo da versao
base`), comparável entre hosts.

A ressalva da "mesma linha" importa: a pasta do RM mistura assemblies que seguem
a versão do produto (`12.1.xxxx`) com bibliotecas que a TOTVS assina mas
versiona por conta própria (`1.0.0.0`, `6.0.290.0`). Sem separar as duas coisas,
o resíduo apontaria sempre para um `1.0.0.0` que nunca fez parte da linha do
produto.

**Referência de comparação:** a maior versão encontrada no parque. Não existe
catálogo público consultável do TOTVS RM, então "estar atualizado" só pode
significar "estar no mesmo nível do host mais novo".

**Data de instalação:** para arquivos é a data do próprio arquivo; para o
registro, o `InstallDate` — que vem vazio na maior parte dos pacotes. Quando
falta, o painel mostra a data da primeira coleta que viu aquele item, marcada
com `*`. A linha do tempo confiável é a de `/pacotes/mudancas`, montada pelo
diff entre coletas: instalação, atualização, **regressão** de versão e remoção,
com data e hora.

Mudança de item gera registro em `alerts_log` e notificação (Telegram),
quando configurada. Não é alerta de falha: é rastreabilidade — software que muda
sem ninguém ter mexido é a primeira coisa que se procura quando o servidor passa
a se comportar diferente.

> Mudar o formato do inventário (fontes, chaves) faz o RMon **recolher tudo do
> zero** na próxima coleta, via `db.INVENTORY_SCHEMA`. Isso evita que as linhas
> antigas sejam lidas como desinstalação e encham a linha do tempo de remoções
> que nunca aconteceram.

## Versões disponíveis (repositório de pacotes)

A tela `/pacotes` mostra uma coluna **Disponível** ao lado dos hosts: a maior
versão de cada item que **já foi baixada do TDN**.

> **O RMon não acessa o TDN.** Automatizar login no portal com a credencial de
> alguém seria frágil (o Confluence muda, o SSO expira, um bloqueio derruba a
> coleta em silêncio) e exigiria guardar essa senha no servidor. O caminho aqui
> é outro: **baixar o pacote já é a declaração de que aquela versão existe**.

Duas formas de alimentar o catálogo:

**1. Repositório de pacotes** (`RMON_PACKAGES_DIR`, padrão `./pacotes` — na VM,
`/opt/rmon/pacotes`). Coloque ali os arquivos baixados do TDN. O RMon só **lê**
a pasta: nunca escreve, nunca apaga, nunca executa nada. A cada coleta de
inventário (e no botão *Ler repositório*) ele varre a pasta e tira produto e
versão do nome do arquivo:

```
pacotes/
├── TOTVS_CES_RM_Office365_CNI_12.1.2602.002.exe   → produto ...CNI, versão 12.1.2602.002
├── BibliotecaRM_12.1.2606.120.exe                 → BibliotecaRM 12.1.2606.120
└── customizacoes/RM.Cst.CNI.Lib.Api_12.1.2602.003.dll
```

A versão é o último número de 3 ou 4 componentes no nome; o que vem antes é o
produto. Separador não importa (`_`, `-`, espaço). Extensões reconhecidas:
`.exe`, `.msi`, `.zip`, `.rar`, `.7z`, `.cab`, `.dll`. Subpastas viram rótulo de
agrupamento (até 3 níveis, no máximo 2.000 arquivos).

**2. Registro manual** (`/pacotes/catalogo`, admin). Para o que o nome do arquivo
não revela, ou para marcar uma versão como alvo antes de baixar: produto,
versão, link do TDN e observação.

### Como o pacote encontra o item instalado

O nome do arquivo é comparado com o nome do item do inventário descartando tudo
que não é letra ou número — `TOTVS-CES-RM-Office365-CNI` casa com
`TOTVS_CES_RM_Office365_CNI` do registro. Pacotes do próprio produto (`RM`,
`CorporeRM`) são ligados por apelido ao item `RM - versao base`.

Sem casamento automático, a entrada aparece em `/pacotes/catalogo` esperando que
alguém diga a que ela pertence — melhor do que adivinhar errado e anunciar
"atualização disponível" para o item errado. O vínculo é **por produto**, não
por arquivo: sobrevive à próxima varredura e vale para a próxima versão do mesmo
pacote.

### Última atualização aplicada

O `RM.Atualizador` deixa um log por execução na pasta `Atualizador` da
instalação. O RMon lê a data do mais recente e mostra no cabeçalho de cada host
(`↻ dd/mm/aaaa`) — dá para ver, por exemplo, que um pacote foi baixado em agosto
e o host ainda está com a atualização de julho.

## Instalar e atualizar nos hosts (`defaults.execution`)

A tela `/pacotes/tarefas` enfileira tarefas de instalação. Ela nasce
**desarmada** e a maior parte do valor está no modo que não instala nada.

### Pré-voo (o padrão)

Com `execution.enabled: false`, toda tarefa é um **pré-voo**: o RMon faz
checagens **somente-leitura** no host e mostra o comando exato que seria
executado. Nada é baixado, copiado ou iniciado.

O que ele confere:

| Checagem | Pergunta |
|---|---|
| `acao` | a ação existe no catálogo permitido? |
| `habilitado` / `host_liberado` | a execução real está armada para este host? |
| `janela` | estamos na janela de manutenção? |
| `sessoes` | quantas sessões RDP ativas há agora? |
| `disco` | há espaço livre suficiente (mínimo, ou o dobro do pacote)? |
| `destino` | a pasta de destino existe? |
| `servicos` | os serviços exigidos estão parados? |
| `pacote` | o arquivo existe no repositório? qual o SHA-256? |
| `versao` | o host está mesmo atrás da versão do pacote? |
| `alcance` | o host consegue chegar no RMon para baixar o pacote? |

Uma checagem **dura** reprovada bloqueia a tarefa: ela não "tenta assim mesmo".

### Armar a execução real

Três coisas, todas obrigatórias, nenhuma delas por acidente:

1. `execution.enabled: true` no `servers.yaml`;
2. o host listado em `execution.hosts` (a lista vazia, que é o padrão, não
   libera ninguém);
3. na tela, digitar o nome do host exatamente como ele aparece no painel.

Além disso o pré-voo roda de novo antes de agir, e a trava mestra é conferida
mais uma vez no momento da execução — entre enfileirar e executar, alguém pode
ter desarmado, e quem manda é a configuração na hora de agir.

### Ações: não existe comando livre

O que roda sai de `execution.actions`. O executável é **sempre** o pacote que o
próprio RMon colocou no host, e os argumentos são texto fixo do YAML. Nada
digitado na tela entra numa linha de comando. Uma ação é descartada (com aviso
no log) se o `id` tiver formato estranho, se `dest` não for uma subpasta
simples, ou se `args` contiver `;`, `&`, `|`, `<`, `>`, `` ` `` ou `$`.

### Parar serviços antes do instalador (`stop_services`)

O instalador dos pacotes TOTVS para o RM.Host sozinho, mas **não espera os
processos saírem**: no .223 em 17/11/2026 a cópia começou 3 s depois de parar o
`RM.Host.Cleanner`, achou uma DLL de customização em uso e, em modo silencioso
(sem a janela de "Repetir"), abortou e desfez a instalação — deixando o Cleanner
parado. Para pacotes que mexem na pasta do RM, declare na ação:

```yaml
- id: inno-silencioso
  label: "Instalador TOTVS (Inno Setup) silencioso"
  args: "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /LOG"
  extensions: [".exe"]
  timeout_sec: 900
  stop_services: ["RM.Host*"]   # padrões de nome de serviço
  stop_wait_sec: 180            # padrão 180, máximo 900
```

Com isso, **depois** de baixar e conferir o pacote, o RMon:

1. para os serviços que casam com o padrão e estão rodando;
2. espera até não restar **nenhum processo rodando da pasta deles** (no RM, a
   `RM.Net`: JobRunners, Cleanner, o próprio host). A espera é por pasta, não
   por nome, porque são esses processos que seguram as DLLs;
3. se o prazo vencer, **não roda o instalador** e diz quem ficou;
4. roda o instalador;
5. **religa o que estava rodando antes**, tenha dado certo ou não.

O pré-voo mostra a checagem `parada`: o que seria parado, a pasta e quantos
processos rodam dela agora. O comando previsto aparece como
`parar RM.Host* e esperar os processos saírem (até 180 s) → ... → religar o que estava rodando`.

### Regerar o broker com a conta de administração (`broker_regen`)

O instalador apaga o `_BrokerCustom.dat`, e o `RM.Host.Service` rodando com a
`NetworkService` o gera **sem a pasta `Custom`** (55.063 bytes no lugar de ~580 KB:
as customizações não carregam). Gerado com a conta de administração, o arquivo sai
completo — confirmado no .188, .190 e .34 em 18/11/2026. É a **conta**, não o
executável. Declare na ação (exige `stop_services`):

```yaml
- id: inno-silencioso
  ...
  stop_services: ["RM.Host*"]
  broker_regen: true                   # regera depois de instalar
  broker_service: "RM.Host.Service"    # padrão; nome exato, sem curinga
  broker_file: "_BrokerCustom.dat"     # padrão
  broker_wait_sec: 300                 # espera máxima pelo arquivo (60-900)
  broker_cred: ""                      # perfil de credencial; vazio = o do WinRM do host
```

Depois de uma instalação **bem-sucedida**, ainda dentro da janela de manutenção
da tarefa, o RMon:

1. concede à conta o direito **"Fazer logon como serviço"** no host, se ela não
   tiver (o mesmo que o `services.msc` faz ao trocar a conta pela tela; sem isso o
   Windows recusa a partida com o evento 7041);
2. para os serviços de `stop_services` e espera os processos da pasta saírem;
3. guarda o broker atual como `_BrokerCustom.dat.antes-regen-<data>` (ficam os 3
   mais recentes);
4. troca a conta do `broker_service` para a conta de administração, sobe o serviço
   e espera o arquivo parar de crescer por 60 s;
5. **sempre**, dê certo ou não: para o serviço, **devolve a conta original** e
   religa o que estava rodando. Sem arquivo novo, devolve o anterior.

Só serviço que roda com conta embutida do Windows (`NetworkService`,
`LocalService`, `LocalSystem`) tem a conta trocada: de usuário de verdade não há
senha a devolver depois.

**A senha não vai no texto do script.** O log de script do PowerShell (evento
4104, ligado por GPO nos servidores) grava o texto inteiro do que roda; a senha
chega ao host por variável de ambiente do shell remoto e a troca usa o método WMI
direto, não um cmdlet com a senha nos parâmetros.

O resultado é medido contra o maior `_BrokerCustom.dat` que o host já teve
(`alerts.broker_history_days` e `alerts.broker_min_pct`, os mesmos do alerta de
broker incompleto) e aparece na tela de **Instalações** (selo "broker completo" /
"broker incompleto" / "broker não regerado"), na saída da tarefa e no Telegram.
Falha na regeração **não** desfaz a instalação: a tarefa segue "concluída", com o
selo vermelho.

### Manutenção durante a instalação

Toda tarefa **real** abre uma janela de manutenção no host enquanto roda (motivo
`instalação #N: ...`, aberta por `RMon`). Com ela o guardião não religa o RM.Host
no meio da cópia, o NLB fica em hold e os serviços parados não viram mensagem.
Terminada a instalação, a janela fica aberta mais 3 minutos para o RM.Host
assentar; no fim sai a mensagem de sempre ("voltou limpo" ou o que seguiu
aberto). Janela já aberta por alguém no painel é respeitada como está.

### Só instalador, e só o que se desinstala

O RMon **não copia arquivo solto** para dentro da instalação do RM. Uma DLL
copiada à mão não aparece em "Programas e Recursos", não tem versão registrada e
não há como desfazer — e a regra da casa é que toda instalação feita pelo painel
seja reversível pelo Painel de Controle do Windows.

Por isso só `.exe` e `.msi` são aceitos, e uma ação com `dest` é descartada na
carga com aviso no log. Pacote `.msi` é executado por `msiexec /i`, que é o que
o registra para desinstalação.

Depois de executar, o RMon compara as chaves de desinstalação **antes e depois**
e guarda o que apareceu, com o `UninstallString`:

```
instalado: TOTVS_CES_RM_Office365_CNI 12.1.2602.010 | desinstalar com: MsiExec.exe /X{...}
```

Se o instalador terminar com sucesso mas **nada** aparecer ali, a tarefa é dada
como **falha** — não porque a instalação não rodou, mas porque o resultado não
seria reversível, e isso não conta como sucesso.

### Como o pacote chega ao host

O RMon serve o arquivo em `/pacotes/stage/{id}`, com assinatura HMAC e prazo,
válido só enquanto aquela tarefa está viva e só com a execução habilitada. O
host baixa, **confere o SHA-256 antes de executar** e apaga o arquivo
temporário no fim.

Isso exige que o host alcance o RMon na porta do painel — é o que a checagem
`alcance` responde. Se o firewall da VM não liberar a faixa dos servidores RM, a
execução real fica bloqueada (o pré-voo continua funcionando normalmente).

### Depois de um restart

Tarefa que ficou `running` quando o processo morreu é marcada como falha e
**não** é repetida: repetir uma instalação sozinho, sem ninguém pedir, é pior do
que exigir um clique novo.

## Variáveis de ambiente (`.env`)

Modelo completo em [`.env.example`](../.env.example). A aplicação lê o `.env` com um
parser Python próprio (o `systemd` **não** usa `EnvironmentFile` — ver
[ARQUITETURA.md](ARQUITETURA.md#por-que-não-environmentfile-no-systemd)).

| Variável | Uso |
|---|---|
| `RMON_SECRET_KEY` | Chave para assinar o cookie de sessão. Gere com `openssl rand -hex 32` |
| `RMON_ADMIN_USER` | Login do admin semeado no 1º start |
| `RMON_ADMIN_PASSWORD_HASH` | Hash pbkdf2 da senha do admin (gerado pelos helpers) |
| `RMON_DB_DSN` | **Obrigatório.** DSN do PostgreSQL: `postgresql://user:senha@host:porta/banco` |
| `RMON_CRED_<PERFIL>_USER` / `_PASSWORD` | Credencial WinRM do perfil (ex.: `RMON_CRED_FIN_USER`). Usuário no formato `DOMINIO\usuario` |
| `RMON_WINRM_USER` / `_PASSWORD` | Par legado, usado por servidores **sem** `cred` |
| `RMON_SQL_HOST`/`_PORT`/`_DB`/`_USER`/`_PASSWORD` | Login (somente-leitura) do SQL Server p/ estatísticas de jobs |
| `RMON_TELEGRAM_TOKEN` / `RMON_TELEGRAM_CHAT_ID` | Alerta via Telegram |
| `RMON_ES_URL` / `RMON_ES_API_KEY` | Elasticsearch opcional, só leitura (ver [Elasticsearch](#elasticsearch-opcional-só-leitura)). Vazio = tudo pelo WinRM |
| `RMON_ES_CA` | PEM da CA do Elasticsearch (`off` desliga a verificação de TLS, não recomendado) |
| `RMON_CONFIG` | Caminho do `servers.yaml` (padrão `/opt/rmon/config/servers.yaml`) |
| `RMON_HOST` / `RMON_PORT` | Bind do servidor (em prod o systemd fixa `0.0.0.0:8080`) |
| `RMON_TV_TOKEN` | Token do mural em quiosque: libera `/tv?token=...` sem login (ver abaixo) |
| `RMON_COOKIE_SAMESITE` | `lax` (padrão), `strict` ou `none`. Use `none` só com HTTPS |
| `RMON_COOKIE_SECURE` | `1` marca o cookie de sessão como `Secure` (exige HTTPS) |
| `RMON_LOG_LEVEL` | Verbosidade do log (padrão `INFO`). `DEBUG` devolve o que é calado por padrão — ver [OPERACAO.md](OPERACAO.md#logs) |

Prefira sempre os **helpers** de `deploy/` para gravar segredos — eles preservam a
permissão `600` e não deixam a senha no histórico:

```bash
sudo deploy/definir-senha-admin.sh
sudo deploy/definir-winrm.sh <perfil>
sudo deploy/definir-sql.sh
sudo deploy/definir-telegram.sh
sudo deploy/definir-elastic.sh
```

### Credenciais multidomínio (perfis)

Cada servidor referencia um perfil via `cred:`. A resolução procura
`RMON_CRED_<PERFIL>_USER/PASSWORD`; se não existir, cai no par legado
`RMON_WINRM_USER/PASSWORD`. Assim você mantém uma credencial por domínio/conta sem
repeti-la em cada host. Ações remotas (restart/logoff) exigem que a conta seja
**administradora** no alvo.

---

## WinRM nos servidores Windows

Os alvos precisam ter o WinRM habilitado e acessível pela VM. Numa sessão
PowerShell **como administrador** no servidor Windows:

```powershell
# Habilita o WinRM (cria listener HTTP 5985 e regra de firewall)
Enable-PSRemoting -Force

# (Recomendado) listener HTTPS 5986 com certificado — troque o thumbprint
New-Item -Path WSMan:\localhost\Listener -Transport HTTPS -Address * `
  -CertificateThumbPrint <THUMBPRINT> -Force
New-NetFirewallRule -DisplayName "WinRM HTTPS 5986" -Protocol TCP -LocalPort 5986 -Action Allow

# Garanta que o listener aceita NTLM (padrão em domínio)
```

- **HTTP (5985)**: o transporte NTLM cifra a *mensagem*, mas não o canal. Aceitável em rede confiável.
- **HTTPS (5986)**: cifra o transporte. Preferível; ajuste `scheme: https` e `port: 5986` no `servers.yaml`.
- **Conta**: use uma conta de serviço do domínio. Para **restart de serviços** e **logoff de sessões**, ela precisa ser **administradora local** no alvo.

Teste rápido a partir da VM (dentro do venv):

```bash
sudo /opt/rmon/.venv/bin/python /opt/rmon/deploy/descobrir.py
```

Isso lista, por servidor, o SO, serviços RM/SQL/IIS, serviços auto-start parados e
portas em escuta — útil para montar a lista `services:` do inventário.

---

## Estatísticas de jobs (SQL Server)

Se você preencher `RMON_SQL_*` e adicionar o bloco `jobs:` nos servidores, o RMonitor
consulta a tabela `dbo.GJOBXEXECUCAO` da base RM e mostra, na tela **Jobs**, sucesso ×
falha por job server e por solicitante, além das falhas recentes.

- Use um login **somente-leitura** dedicado.
- `servidor:` filtra pelo executor (coluna `SERVIDOR`, formato `NOME:porta`) — assim cada host contabiliza só os jobs que ele processou.
- `success_status` / `failed_status` mapeiam os códigos de `STATUS` (padrão: `2` = sucesso; `5`/`7` = falha).
- Além do placar sucesso × erro, o RMon lê a **fila** e a separa em quatro números, em vez
  de somar tudo em "pendentes":

  | Campo | O que é |
  |---|---|
  | `running` | em andamento há menos de `jobs_stuck_min` — fila normal |
  | `stuck` | em andamento há **mais** de `jobs_stuck_min` — candidata real a travamento |
  | `waiting` | hora programada já venceu e **ninguém começou** — pool que parou de puxar |
  | `orphans` | sem conclusão há mais de `jobs_orphan_min`, ou já abortada pelo RM — resíduo |

  Mais `done_recent` (quantas concluíram na janela) e `since_last_min` (há quanto tempo foi
  a última conclusão). A coluna de início varia entre versões do RM, então ela é descoberta
  no `INFORMATION_SCHEMA` — não há nome de coluna chutado na consulta; o mesmo vale para
  `EMCANCELAMENTO`/`STATUS`, cuja ausência apenas desliga o filtro de execução viva.
- A separação existe porque somar tudo produzia alerta falso. Execução que ficou com
  `DATAFIMEXEC` nulo para sempre (job abortado, restart do `RM.Host` no meio) aparece ~1,5
  vez por dia no parque e, contada como fila, garantia a primeira metade da condição 24h
  por dia; a outra metade ("nada concluído há 30min") é o normal de um executor fora do
  horário comercial. Resultado: 50 alertas de fila travada em 14 dias, nenhum real. Hoje o
  resíduo é classificado como `orphans` e fica fora de qualquer alerta — continua visível
  na tela **Jobs**, que é onde ele interessa.

## Bancos de dados (SQL Server dos ambientes)

O servidor de banco entra no inventário como qualquer outro (o WinRM vigia o SQL Server e o
Agent, os discos, a memória e o log de eventos) e ganha o bloco `sql`, que liga a leitura
direta do SQL Server (`app/sqlmon.py`, página **Bancos**):

```yaml
  - name: fin-sge-db-60
    host: 10.10.10.60
    env: fin
    role: db                 # fora do inventario TOTVS
    cred: fin                # perfil WinRM
    autocorrecao: false      # o guardiao NAO sobe o SQL sozinho: SQL parado e manutencao
    services: [MSSQLSERVER, SQLSERVERAGENT]
    sql:
      bancos_rm: [CorporeRM_SGE]          # backup atrasado destes vai ao Telegram
      ignorar_backup: [CorporeRM_1120]    # copia antiga, fora da cobranca
      # porta: 1433
      # cred: rh             # RMON_SQL_RH_USER/_PASSWORD; sem isso, RMON_SQL_USER/_PASSWORD
```

**Permissões** (uma vez por servidor, no SSMS como sysadmin):
[`deploy/sql/permissoes-monitoramento.sql`](../deploy/sql/permissoes-monitoramento.sql).
Dá ao login somente-leitura `VIEW SERVER STATE` e `SELECT` no histórico de backup e de jobs
do `msdb`; nenhum acesso a dado de negócio. Nos dois bancos de produção o login é o mesmo
`rm_readonly` do `RMON_SQL_*` (mesma senha); trocar a senha = `ALTER LOGIN` nos dois e
`sudo bash /opt/rmon/deploy/definir-sql.sh` na VM, em sequência.

O que é lido a cada coleta (uma conexão, ~1 s; prazo de 8 s para entrar e 15 s por consulta):
cadeias de bloqueio, consultas em curso há mais de 1 min, esperas, latência de leitura e
gravação por banco e deadlocks do intervalo, espaço dos volumes com arquivo de banco, uso do
log de cada banco e o motivo de não esvaziar, memória. Backups e jobs do Agent, a cada 10 min.

Limiares (em `defaults.alerts`): `sql_bloqueio_s` (60), `sql_log_pct` (90), `sql_backup_h`
(30), `sql_longa_min` (15), `sql_lat_ms` (100), `sql_lat_coletas` (5). O disco segue a
regra de todos os servidores: só o C: alerta (`disk_pct`); os outros volumes aparecem na tela.

---

## Alertas

Disparados pelo `scheduler` **apenas nas transições** de estado (problema levantou ou
resolveu), evitando repetição. Condições avaliadas a cada ciclo: servidor sem contato,
serviço fora de `Running`, `app_health` falhando ou lento, disco/memória acima do
limiar, broker truncado e problemas de jobs. Configure os limiares em `defaults.alerts`
(inventário) ou na tela **Admin**; o canal (Telegram) via helper. Se ele não
estiver configurado, o envio é inerte (sem erro).

### Aviso × alerta (o que vai para o Telegram)

Nem todo problema merece notificação. Um job do RM que termina com erro quase sempre é
**validação ou regra de negócio da aplicação** (dado errado no cadastro, competência
fechada) — quem resolve é quem pediu o job, no horário dele. Notificar isso só ensina o
time a ignorar o canal.

| Chave | Natureza | Telegram | Cor |
|---|---|---|---|
| `JOBS` | jobs terminaram com erro na janela | **não** | âmbar |
| `JOBSQL` | o RMon não conseguiu ler os jobs no SQL | **não** | âmbar |
| `MEM` | memória física ≥ `mem_pct` (oscila; no banco o SQL ocupa de propósito) | **não** | âmbar |
| `JOBQUEUE` | fila travada: trabalho preso **e** nada concluindo (ver abaixo) | sim | vermelho |
| `JOBFAIL` | a janela inteira falhou, nenhum sucesso | sim | vermelho |
| `JOBCARGA` | jobs que o servidor não conseguiu nem **carregar** (ver abaixo) | sim | vermelho |
| `DLLBLOQ` | DLL da pasta `Custom` bloqueada pelo Windows | sim | âmbar |
| `DOWN`, `APP`, `svc:*` | servidor/serviço/aplicação fora | sim | vermelho |
| demais (`DISK`, `COMMIT`, `broker:*`, `APPSLOW`) | capacidade e integridade | sim | âmbar |

Os avisos continuam **registrados** no `alerts_log` e visíveis em `/ocorrencias` — o que
muda é só o empurrão no celular.

**Confirmação antes de avisar (`confirma_min`, padrão 5).** Todo problema aparece no painel
na coleta em que surge, mas só vira mensagem se continuar aberto por `confirma_min` minutos;
a mensagem sai com o tempo ("(há 5min)"). O que fecha antes disso não manda nada — nem o
alerta nem o "resolvido" — e só o que foi avisado ganha "resolvido" e lembrete. `DOWN`,
`JOBQUEUE`, `SQL` e `SQLBLOQ` já chegam confirmados por várias coletas e avisam na hora.
Medido em 30 dias antes da mudança: 9 de cada 10 alertas abriam e fechavam em menos de 15 min
(mediana de 2 a 3 min). Servidor de banco (bloco `sql`) não avalia `MEM`: o SQL Server
ocupa a memória de propósito. A lista está em `scheduler.AVISOS`/`scheduler.CRITICOS`.

### Job que não carrega (`JOBCARGA`) e DLL bloqueada (`DLLBLOQ`)

Dois textos do RM são falha do **servidor**, não validação: *"Erro ao carregar dados para
execução do job"* e *"Não foi possivel criar a classe de processo"*. O job nem começa,
porque a customização não carrega ali. O RM encerra essas execuções **sem**
`DATAINIEXEC` e **sem** `DATAFIMEXEC`, então a contagem de `JOBS` (pela data de fim) não as
enxerga: `jobstats.carga()` conta pela data de criação, por servidor.

- Alerta com `jobs_carga_min` falhas em `jobs_carga_janela_min`.
- A falha sai da conta quando um job da mesma classe **começa** na mesma instância
  (`SERVIDOR`, com a porta) depois dela: o alerta se resolve sozinho com a correção provada.
- Banco fora no ciclo não resolve o alerta aberto.

`DLLBLOQ` vem da coleta WinRM: DLLs de `<instalação do RM>\Custom` com `Zone.Identifier` de
zona 3 ou 4, que o .NET recusa (`0x80131515`). Só leitura: o RMon não desbloqueia nada. O
que fazer está em [OPERACAO.md](OPERACAO.md#dll-da-pasta-custom-bloqueada-pelo-windows).

### Fila travada (`JOBQUEUE`) — o que precisa ser verdade

Fila **quieta** não é fila **travada**. O alerta só sai quando as três condições valem ao
mesmo tempo (`scheduler.fila_parada`):

1. **nenhuma conclusão na janela** (`done_recent == 0` em `jobs_stuck_min`). Se o executor
   concluiu qualquer coisa, ele não está travado — por mais velha que seja a execução mais
   antiga que ele carrega;
2. **trabalho preso**: pelo menos `jobs_stuck_jobs` execuções ou em andamento há mais de
   `jobs_stuck_min` (`stuck`), ou com a hora programada vencida sem ninguém iniciar
   (`waiting`). O resíduo (`orphans`) não conta;
3. **confirmação**: a mesma leitura em `jobs_stuck_checks` coletas seguidas — o
   antiflapping equivalente ao `down_after` do `DOWN`.

E o alerta é **suprimido** quando o host já está `DOWN` ou com `RM.Host*` parado: é o mesmo
incidente, e a mensagem de serviço já saiu.

Os padrões vêm do comportamento medido no parque: em 7 dias, 17.723 execuções com média de
4s de duração e **nenhuma** esperando mais de 5min entre a hora programada e o início; em 90
dias, no máximo 2 execuções vencidas sem iniciar num mesmo dia. Já o incidente real de
18/08 (executor que travou com 8 execuções em andamento e zero conclusões) é detectado
55min antes de o serviço cair e virar alerta de serviço parado.

### Broker do RM (`defaults.broker`)

O `RM.Host` só gera `_BrokerCustom.dat` — o cache das customizações da pasta `Custom` —
quando o arquivo **não existe**. Se a geração aborta no meio (falta de *commit*, ver
abaixo), sobra um arquivo curto, e a partir daí todo start reaproveita esse cache: o
serviço sobe "com sucesso" e as customizações não carregam.

O veredito só sai quando o arquivo **parou de crescer** — duas coletas seguidas com o
mesmo tamanho e a mesma data (`db.broker_estado`). Um broker sendo escrito agora não é
julgado, e um incidente curto não escapa: esperar um tempo fixo deixou passar o caso de
24/08, em que o arquivo ficou truncado por 7 minutos. O `broker_settle_min` fica só como
rede para host sem coleta anterior.

A **ausência** do arquivo só vira alerta se um serviço **daquela pasta** que gera broker
estiver no ar — quem teria de tê-lo criado. Um serviço auxiliar rodando ao lado não conta
(não gera broker), nem um `RM.Host` de outra instalação. Quem gera sai de
`defaults.broker.generators` (curingas, padrão `RM.Host.Service*`); pasta em que nenhum
serviço casa com a lista volta ao critério antigo — qualquer serviço dela no ar vale —,
para que uma instalação com nome fora do padrão não fique sem vigilância.

A coleta lê o tamanho e a data desses arquivos na pasta de instalação (descoberta pelo
caminho dos serviços de `service_patterns`) e compara com o **histórico do próprio
host** — o maior tamanho que ele já teve. Não é comparação entre hosts de propósito: o
mesmo painel enxerga instalações diferentes (o broker do RH tem ~33 KB e o do SGE
~560 KB, os dois corretos), e o que caracteriza a falha é a **queda** — o arquivo era
grande e voltou pequeno, e assim fica.

| Chave | Padrão | Para que serve |
|---|---|---|
| `broker.enabled` | `true` | Liga a verificação |
| `broker.files` | `["_BrokerCustom.dat", "_Broker.dat"]` | Arquivos verificados na pasta do RM |
| `broker.generators` | `["RM.Host.Service*"]` | Serviços que geram o broker: só eles, no ar, tornam a ausência um alerta |
| `alerts.broker_min_pct` | `60` | Alerta abaixo desse % do maior tamanho já visto no host |
| `alerts.broker_min_kb` | `0` | Piso absoluto em KB (0 = só a regra relativa) |
| `alerts.broker_settle_min` | `10` | Rede para quem não tem coleta anterior: idade mínima antes de julgar |
| `alerts.broker_history_days` | `30` | Janela do histórico que serve de referência |
| `alerts.commit_pct` | `90` | Alerta de *commit charge* (RAM + pagefile reservados) |

O `commit_pct` é a causa raiz, não um extra: é o limite de *commit* — e não a RAM livre —
que estoura com `ERROR_COMMITMENT_LIMIT (0x800705AF)` e derruba a geração do broker.
Procedimento de recuperação em [OPERACAO.md](OPERACAO.md#broker-truncado-customizações-não-carregam).

### JobRunner estourando a memória

Cada job do RM roda num processo `RM.Host.JobRunner` próprio. O coletor mede a memória
**privada** (é ela que conta no *commit*) dos maiores, e o alerta é por processo, em dois
níveis com chaves separadas — a escalada notifica de novo e o aviso não "resolve" quando o
crítico acende:

| Chave | Padrão | Problema | Cor |
|---|---|---|---|
| `alerts.jobrunner_warn_gb` | `4` | `jobrunner:<pid>` | âmbar, notifica |
| `alerts.jobrunner_gb` | `8` | `jobrunner-crit:<pid>` | vermelho, notifica |

`0` desliga o nível. Quando algum processo passa do limiar, a coleta consulta a
`GJOBXEXECUCAO` pelo `PROCESSID` + `SERVIDOR` do host e o alerta já sai com **job,
usuário, início, progresso e o filtro** usado (recortado do `VALORPARAMETROS`).

Por que dois níveis: nos quatro estouros de 06 e 13/10 (06/10 no srv11 e no .188, 13/10 no
.34 e no .190 — todos o mesmo relatório gerado só com `STURMADISC.CODCOLIGADA = '3'`, sem
turma), o processo cresceu devagar por horas até ~7 GB e explodiu para 25–80 GB em
minutos. O cruzamento de **8 GB** aconteceu a 1 minuto da explosão (o host caiu 10–30 min
depois); o de **4 GB**, de 3,5 a 6 h antes — tempo de cancelar o job. Nenhum JobRunner
passou de 1 GB fora desses incidentes nos 14 dias medidos.

#### Encerramento automático

Em 19/10 o mesmo relatório derrubou o .222 e o .188 **sem** as horas de crescimento lento:
o PID 7760 foi de 373 MB a 4,2 GB entre duas coletas e o .188 parou de responder na
seguinte; o 2172 passou de 340 a 854 MB em um minuto e o .222 travou logo depois. O aviso
de 4 GB chegou, mas ninguém teria tempo de agir, e sem WinRM o botão ✕ some.

Por isso o RMon **encerra sozinho** o JobRunner, logo depois de cada leitura do servidor,
quando:

| Chave | Padrão | Regra |
|---|---|---|
| `alerts.jobrunner_kill_gb` | `4` | memória privada a partir disso |
| `alerts.jobrunner_kill_mb_min` | `400` | cresceu isso por minuto em relação à leitura de 45 s a 5 min atrás (mesmo PID e hora de início)... |
| `alerts.jobrunner_kill_min_mb` | `768` | ...e já passa disso... |
| `alerts.jobrunner_kill_carga_mb` / `alerts.jobrunner_kill_carga_s` | `150` / `60` | ...e está acima de 150 MB há pelo menos 60 s (`0` em qualquer um desliga só esta condição; até 240 s) |

`0` desliga cada regra; as três também ficam em *Admin* → *Limiares de alerta*. Nos 5 dias
anteriores, o maior salto normal foi de 441 MB/min, sempre parando abaixo de 500 MB
(carga inicial do job): só os dois casos de 19/10 cresceram assim acima de 800 MB.

**Tempo em carga (desde 23/10).** O crescimento rápido sozinho encerrou relatórios normais:
em 20/10 o SENAI005 (66 → 1053 MB em 1 min) e em 23/10 o SENAI-EP.002 (64 → 777 MB), que
refeitos concluíram em 8 s e 14 s. O processo que travou o .222 cresceu **mais devagar**
(517 MB/min) e com **menos** memória (854 MB) que eles, então nenhum ajuste de ritmo ou de
mínimo separa os casos. O que separa é o tempo: ele estava acima de 190 MB havia 5 min
quando acelerou; os relatórios normais saem do processo parado (63 a 80 MB) e terminam em
segundos. Simulado nos 110 dias do Elastic (115 processos acima de 500 MB) e nas coletas,
150 MB por 60 s só muda esses três falsos positivos (o terceiro, de 14/08, foi a 902 MB e
sumiu no minuto seguinte); os demais encerramentos saem iguais, no mesmo instante. Os
estouros grandes (60 a 82 GB) crescem devagar no começo e ficam com a regra dos 4 GB. Um
processo que dispare a partir do parado espera até 60 s a mais, coberto pelos 4 GB, pela
sonda de 15 s e, no .222, pelo teto do Windows.

As leituras vêm de dois lugares, cada uma sem esperar as dos outros servidores:

- a **coleta** completa, a cada `poll_interval_seconds` (60 s);
- a **sonda** dos JobRunners, a cada `jobrunner.sonda_seg` (15 s, `0` desliga): só um
  `Get-Process`, uma tentativa e prazo de 20 s. Ela lê os servidores cuja última coleta
  respondeu e tem JobRunner. Sonda que ainda não voltou não ganha outra por cima. A tela
  do servidor mostra o intervalo e quando foi a última leitura.

O ritmo é medido contra a leitura de 45 s a 5 min atrás, e não contra a anterior, para
que um salto de poucos segundos (carga do job) não vire MB/min inflado com a sonda de 15 s.

O encerramento usa o mesmo caminho do ✕ (confere PID, nome e hora de início no host),
vai para a linha do tempo, a auditoria (`rmon`) e o canal com o job e quem o pediu. O
processo aparece na tela do servidor como **encerrado pelo RMon** e não abre o alerta de
4/8 GB. Host em janela de manutenção fica de fora. O RM perde aquela execução.

### Antiflapping do alerta DOWN

Uma coleta isolada que estoura o timeout do WinRM **não** é servidor fora do ar:
servidores de aplicação com muitas sessões travam esporadicamente por dezenas de
segundos, e a tentativa seguinte responde em menos de um segundo. Por isso:

- o coletor **repete a coleta uma vez** quando a falha é de timeout;
- o alerta `DOWN` só sai depois de `down_after` coletas seguidas sem contato
  (padrão 3, ajustável em `defaults.alerts` ou na tela **Admin**);
- enquanto não confirma, o mural mostra o card em **âmbar** ("coleta instável"),
  não em vermelho.

Para voltar ao comportamento antigo (alertar na primeira falha), use `down_after: 1`.

---

## Elasticsearch (opcional, só leitura)

Se o parque já manda dados para um Elasticsearch (Elastic Agent/Fleet com as integrações
**System** e **Windows**), o RMon pode lê-lo ao lado do WinRM. Não grava nada lá: só
`_search`. Sem as variáveis abaixo, tudo segue pelo WinRM, como sempre.

| O quê | Índice | Como o RMon usa |
|---|---|---|
| Memória dos `RM.Host.JobRunner` | `metrics-system.process-*` | Gráfico da **série histórica** na tela do servidor (24h/7/30 dias). Quando o WinRM do host não responde, a leitura atual do JobRunner vem daqui e os alertas de 4/8 GB continuam valendo |
| Eventos 1149 / 21 / 25 (RDP) | `logs-winlog.rdp_*` | Contagens do NLB (autenticou × abriu sessão). O que só uma fonte sabe, vale ela. Com as duas, vale a leitura **mais saudável** (menos autenticações, mais sessões): atraso de ingestão não pode drenar nó saudável |
| Batimento do agente | `metrics-system.cpu-*` | Dado só vale se o host mandou métrica há menos de `max_age_sec`. Agente parado vira "não sei", nunca "zero" |

O `system.process` do Elastic guarda só os processos **do topo** de memória/CPU de cada
host. Um JobRunner pequeno não aparece, mas um que dispara aparece: é justamente o caso
que interessa. No incidente de 13/10, a escalada inteira até 80 GB está lá, um ponto por
minuto.

### Ligar

1. No Kibana (**Dev Tools**), crie uma API key que **só lê** esses índices:

   ```
   POST /_security/api_key
   {
     "name": "rmon-leitura",
     "role_descriptors": {
       "rmon_leitura": {
         "indices": [{
           "names": ["metrics-system.process-*", "metrics-system.cpu-*", "logs-winlog.rdp_*"],
           "privileges": ["read"]
         }]
       }
     }
   }
   ```

   Guarde o campo `encoded` da resposta.
2. Na VM: `sudo bash /opt/rmon/deploy/definir-elastic.sh`. O script pede a URL e a chave,
   grava a CA que o Elastic apresenta (e mostra a impressão digital SHA-256 para você
   conferir), testa a chave com uma busca e reinicia o serviço.

### Ajustes (`defaults.elastic`, todos opcionais)

```yaml
defaults:
  elastic:
    enabled: true            # false desliga sem apagar a chave do .env
    timeout_sec: 5           # cada consulta; estourou = segue pelo WinRM
    max_age_sec: 180         # host sem métrica há mais que isso = agente parado
    rdp: true                # contagens 1149/21/25 do NLB pelo Elastic
    jobrunner: true          # série e leitura do JobRunner sem WinRM
    process_index: "metrics-system.process-*"
    rdp_index: "logs-winlog.rdp_*"
    alive_index: "metrics-system.cpu-*"
```

O servidor é achado no Elastic pelo `host.name`. O padrão é o COMPUTERNAME que o
inventário já coletou, em minúsculas: `SRV06N` casa `srv06n` e `srv06n.dominio.local`.
Se o nome no Elastic for outro, use `elastic_host` no servidor.

## NLB dos terminal servers (`defaults.nlb`)

Drenagem e reingresso automáticos dos nós do cluster NLB pela saúde de aplicação.
**Modo `alert` por padrão** (avisa e audita o que faria, sem tocar no NLB). Desenho,
sinais, travas de segurança e como ativar o modo `auto`: [NLB.md](NLB.md).

## Servidor travado sem contato (`defaults.reinicio`)

Servidor **fora do NLB** que trava (o .222 em 19/10: WinRM, RPC e agente do Elastic parados
juntos) entra na mesma regra que reinicia os nós do NLB:

- sem contato (WinRM) há `ciclos` coletas seguidas (padrão 3);
- o Elastic confirma que o Windows parou: a consulta respondeu, o host mandava dados quando
  o contato caiu e nada chega há `elastic_mudo_sec` (padrão 180). Elastic ainda recebendo
  dados = só o WinRM travou: aviso âmbar, sem reinício;
- fora de janela de manutenção, no máximo `max_dia` reinícios em 24h (padrão 2) e um a
  cada `intervalo_min` (padrão 30).

Se for VM (`incus_vm`), é reiniciado pelo Incus, com o mesmo comando forçado do NLB (ver
[NLB.md](NLB.md)). Servidor físico, como o .222, não tem canal fora do Windows: o RMon não
consegue reiniciá-lo, e a proteção dele é não deixar travar (o
[encerramento automático](#encerramento-automático) do JobRunner). Travado mesmo assim,
ou passado o limite de reinícios, sai um alerta **crítico** uma vez por episódio dizendo
que o Windows parou (não só o WinRM) e que o reset é no console. Sem Elastic não há
confirmação e nada acontece além do alerta de sem contato.

```yaml
defaults:
  reinicio:
    mode: auto          # auto | alert (só diz o que faria) | off
    ciclos: 3
    elastic_mudo_sec: 180
    max_dia: 2
    intervalo_min: 30
```

## Embutir o mural (`/tv`) em outro painel via iframe

Numa central de monitoramento que carrega o RMonitor dentro de um `<iframe>` de
**outro domínio/porta**, o login pela tela normal *não funciona*: o cookie de
sessão é `SameSite=Lax` e o navegador simplesmente o descarta em contexto de
terceiros — a página volta para o login sem mensagem de erro nenhuma.

**Solução recomendada (funciona em HTTP puro): token de quiosque.**

O mural é somente leitura, então ele pode ser liberado por um token fixo, sem
sessão e sem cookie:

```bash
# na VM: gera o token e grava no .env
TOKEN=$(openssl rand -hex 24)
printf 'RMON_TV_TOKEN=%s
' "$TOKEN" | sudo tee -a /opt/rmon/.env >/dev/null
sudo systemctl restart rmon
echo "$TOKEN"
```

Na central, aponte o iframe para:

```
https://<host-do-rmon>/tv?token=<TOKEN>     # com HTTPS (deploy/definir-https.sh)
http://<host-do-rmon>:8080/tv?token=<TOKEN>  # sem HTTPS
```

O token vale **apenas** para `/tv` e `/api/tv` (leitura). Todo o resto continua
exigindo login. Ele também é aceito no cabeçalho `X-RMon-Token`. Sem
`RMON_TV_TOKEN` no `.env`, o modo quiosque fica desligado.

> Quem tiver o link tem o mural. Trate a URL como segredo e troque o token
> (novo valor no `.env` + `systemctl restart rmon`) se ela vazar.

**Alternativa (exige HTTPS): cookie cross-site.** Se o RMonitor estiver atrás de
um reverse-proxy TLS (`deploy/definir-https.sh`), dá para manter o login normal dentro do iframe:

```
RMON_COOKIE_SAMESITE=none
```

`SameSite=None` implica `Secure`, então o RMonitor liga o `Secure` sozinho — e o
cookie *não* será aceito em HTTP puro. Não adianta usar essa opção sem TLS.

> Um host que **nunca** teve o broker íntegro sob monitoramento não tem referência e não
> alerta pela regra relativa — para esse caso, use `broker_min_kb`.
