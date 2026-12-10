/*
  Permissoes de LEITURA para o RMon monitorar o SQL Server.
  Rodar no SSMS, conectado como sysadmin, em CADA servidor de banco:
    10.10.10.60  (SRV02N / FIEPBSRV-019 - CorporeRM_SGE)  -> o login rm_readonly ja existe
    10.10.10.7   (FIEPBSRV-015N - RH)                     -> o login e criado aqui
  Pode rodar mais de uma vez (cada passo confere antes).

  O que NAO da: nao le dado de nenhum banco de negocio (RH, SGE, ServiceDesk...),
  nao altera nada, nao encerra sessao, nao le o errorlog (isso ja chega pelo Elastic).
*/

USE master;
GO

-- So faz algo no .7, onde o login nao existe. TROQUE A SENHA antes de rodar.
-- Se for a mesma do rm_readonly do .60, o RMon ja entra sem configurar nada novo.
IF SUSER_ID(N'rm_readonly') IS NULL
    CREATE LOGIN rm_readonly
        WITH PASSWORD = N'<<TROQUE-PELA-SENHA>>',
             CHECK_POLICY = ON, CHECK_EXPIRATION = OFF,
             DEFAULT_DATABASE = master;
GO

-- Sessoes, bloqueios, esperas, consultas pesadas, memoria, contadores
-- (tamanho e uso do log de cada banco), latencia de E/S e espaco livre dos volumes.
GRANT VIEW SERVER STATE TO rm_readonly;
GO

-- Historico de backup e dos jobs do SQL Agent (msdb), somente leitura.
USE msdb;
GO
IF USER_ID(N'rm_readonly') IS NULL
    CREATE USER rm_readonly FOR LOGIN rm_readonly;
GO
GRANT SELECT ON dbo.backupset         TO rm_readonly;
GRANT SELECT ON dbo.backupmediafamily TO rm_readonly;
GRANT SELECT ON dbo.sysjobs           TO rm_readonly;
GRANT SELECT ON dbo.sysjobhistory     TO rm_readonly;
GRANT SELECT ON dbo.sysjobactivity    TO rm_readonly;
GRANT SELECT ON dbo.syssessions       TO rm_readonly;
GO

-- Conferencia (deve dar 1 em tudo):
EXECUTE AS LOGIN = N'rm_readonly';
SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE')            AS view_server_state,
       HAS_PERMS_BY_NAME('msdb.dbo.backupset', 'OBJECT', 'SELECT')    AS backup_hist,
       HAS_PERMS_BY_NAME('msdb.dbo.sysjobhistory', 'OBJECT', 'SELECT') AS agent_hist;
REVERT;
GO
