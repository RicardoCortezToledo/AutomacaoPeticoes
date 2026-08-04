# Conhecimento consolidado — AutomacaoPeticoes / VitorBOT

> Gerado em 2026-08-03 a partir de todas as memórias acumuladas em múltiplas janelas de contexto do Claude Code trabalhando neste projeto. Objetivo: dar a um Claude Code novo (outro laptop) o conhecimento tácito que não está óbvio só lendo o código — decisões de negócio, armadilhas técnicas já resolvidas, e o "porquê" por trás de cada padrão. O código-fonte em si está no GitHub: `https://github.com/RicardoCortezToledo/AutomacaoPeticoes` (sem as pastas de cliente do Google Drive, sem `.claude/`, sem `credentials/`).
>
> **Como usar este arquivo:** cole o conteúdo inteiro (ou as seções relevantes) no início de uma sessão nova do Claude Code, ou referencie o arquivo diretamente. Ele é ponto-no-tempo (2026-08-03) — sempre validar contra o código/tela real antes de confiar cegamente numa afirmação daqui, especialmente ids de elementos HTML e caminhos de arquivo.

---

## 1. O que é o projeto (visão geral)

Automação ponta a ponta de um escritório de advocacia brasileiro (Torres & Viana) especializado em ações de **ludopatia** (jogo/aposta compulsivo, ação contra casas de apostas/bets): do WhatsApp do cliente até o processo distribuído na Justiça.

Pipeline completo (conceito original, nem tudo implementado ainda):
1. Baixar conversas do WhatsApp do cliente (texto, imagem, PDF, áudio) por contato.
2. Quando a pasta do contato estiver completa, um agente de IA rascunha a petição inicial.
3. Depois de revisão humana, a petição fica pronta pra protocolar.
4. O programa loga no portal do tribunal certo (com certificado digital/token do advogado) e faz o peticionamento.
5. Notifica um grupo/número de WhatsApp quando o processo é distribuído com sucesso.

**Duas fases/dois projetos irmãos, por causa de uma limitação real do WhatsApp Business:**
- `C:\desenv\AutomacaoPeticoes\WebWhatsApp\` — **Parte 2**, já existia antes deste projeto (feito em parte no Codex). Faz o download das conversas do WhatsApp Web. Como a conta é WhatsApp Business e o usuário vai ser o último a logar nesse número, não dá pra puxar histórico anterior ao login via WA Web — só captura daqui pra frente.
- `C:\desenv\AutomacaoPeticoes\GoogleDrive\` (**este projeto, "Parte 1"**) — extrai o backlog histórico (petições já homologadas/prontas) direto do **Google Drive** do escritório, e depois assume o fluxo de peticionamento nos portais dos tribunais (essa é a parte que mais evoluiu e é o foco de quase todo o aprendizado abaixo).

As duas fases precisam produzir estrutura de pasta/arquivo **compatível** (nome de pasta por cliente, `conversas.txt`, marcadores de subpasta tipo "Download OK") porque as etapas seguintes (IA rascunha, revisão humana, upload no portal) precisam funcionar igual não importa qual fase populou a pasta.

---

## 2. Arquitetura e mapa de arquivos (pasta `GoogleDrive`)

**Autenticação Google Drive:** OAuth Desktop (Drive API v3) — não Service Account, não Selenium na UI do Drive. `credentials/client_secret.json` (baixado do Google Cloud Console) + `credentials/token.json` (gerado no 1º login). Escopo é `drive` completo (não só `readonly`) desde que o passo 6 passou a criar subpastas no Drive. **Nunca** colocar senha da conta Google em texto puro em código.

### Módulos principais

| Arquivo | Papel |
|---|---|
| `main.py` | Orquestrador da Parte 1: autentica no Drive → baixa `Pipeline Ludopatia.pdf` → localiza `Torres & Viana/Clientes` → baixa pastas `CONFERIDO...` pendentes → lê PDF de cada cliente → extrai endereço/UF → mapeia UF→TJ (`tj_catalog.json`) → abre navegador e processa a fila (eproc/PJe/e-SAJ/outros) |
| `AutomacaoPeticoesGoogleDrive.py` | GUI customtkinter (tema escuro) que roda `main.py` inteiro e mostra log colorido. Sem botão "Iniciar" — já abre rodando. Tem a tela de "Configurações" embutida (painel, não popup) |
| `drive_client.py` | Autenticação OAuth + list/download/rename recursivo via API do Drive |
| `extrair_endereco.py` | Extrai cidade/UF/CEP/valor da causa/foro/dados de autor e réus via regex sobre o texto da minuta (DOCX ou PDF). Também guarda os writers de `tj_catalog.json` (`salvar_catalogo_tj`, `trocar_principal_fallback`) |
| `verificar_pdf.py` | Extração de texto de PDF (`pypdf`), detecção de colchete pendente `[...]` (heurística de "inconsistência") |
| `verificar_minuta.py` | Limpeza do nome do cliente (`nome_cliente_limpo`), detecção de texto vermelho/"gerado por IA" no DOCX |
| `tj_catalog.json` | Catálogo das 27 UFs → sistema de peticionamento (PJe/e-SAJ/eproc/Projudi) + URL de login + confiança + fallback |
| `tj_browser.py` | Automação Selenium do **e-SAJ** (TJSP validado ponta a ponta; TJAL em progresso) — login por certificado, PIN automático, criar petição inicial, preencher dados do processo, adicionar partes, enviar/classificar documentos |
| `eproc_peticionar.py` | Automação Selenium do **eproc** (TJSP validado ponta a ponta com Elisa Fernandes; TJPR só até onde o sistema permite — Cível não migrou lá) — as 5 etapas do wizard, notificação WhatsApp de protocolo |
| `pje_peticionar.py` | Automação Selenium do **PJe** (TJBA piloto, depois TJPB/TJRN) — wizard de 6 abas |
| `orquestrador_eproc.py` | Despachante entre eproc/PJe/e-SAJ/outros dentro da fila principal, decide qual UF/sistema roda automático vs. cai no fluxo manual genérico |
| `pin_certificado.py` | Observa e preenche a janela nativa do Windows de PIN do certificado digital (pywinauto) |
| `whatsapp_client.py` | Envia mensagens via WhatsApp Web com um Chrome **dedicado** (`chrome_profile_whatsapp`, porta 9230) — nunca o mesmo perfil/porta do e-SAJ/eproc/PJe (`chrome_profile`, porta 9222) |
| `telegram_alertas.py` | Alerta no grupo Telegram "Torres & Viana Messages" quando detecta inconsistência |
| `configuracoes.py` | Persiste `credentials/configuracoes.json` (contato WhatsApp do bot, ordem de execução da fila, principal/fallback por UF) |
| `gerar_imagem_pendencias.py` | Gera uma imagem PNG única reunindo as pendências de todos os clientes |

### Estrutura de pastas de cliente (Google Drive)

`Meu Drive > Torres & Viana > Clientes > <status emoji> <STATUS> — <Nome> [marcadores]`. Emojis de status são **parte literal do nome**, não decoração da UI (ex.: `🔵 CONFERIDO — Nome`, `🔴 A CONFERIR — Nome`, `🩷` = já distribuído). Marcadores extras entre parênteses/colchetes: `(FALTA: apoio)` (pendência), `[REG]` (bet regulamentada — ver seção de governança).

Dentro da pasta do cliente: PDFs na raiz (a minuta `CONFERIDO*.pdf` já renomeada é a fonte de verdade pra extração de endereço/UF, não mais o DOCX), subpasta `Pasta de Segurança`, subpasta `Assinados gov.br (...)`. O download é **seletivo** (só essas 3 categorias, não a pasta inteira — evita baixar Áudios/Anexos WhatsApp/versões antigas que não são necessários).

**Filtro anti-duplicata:** pastas com "distribu" no nome são excluídas do processamento mesmo que ainda tenham bola azul + "CONFERIDO" (processo externo às vezes cria pasta nova em vez de renomear a antiga).

### GUI e agendamento

`AutomacaoPeticoesGoogleDrive.py` roda via **Agendador de Tarefas do Windows** (`pythonw.exe`, `LogonType Interactive` — só roda com o usuário logado, porque abre navegador). Decisão consciente: **não** usar agente de IA autônomo nem compilar pra EXE — o job é mecânico/determinístico, um agente custaria tokens à toa e seria menos previsível. Log de cada execução em `log.txt` (sempre sobrescrito).

Tela de **Configurações** (painel embutido, não popup, alternável com `pack()`/`pack_forget()`): (1) contato WhatsApp que recebe "processo distribuído"; (2) Treeview de Principal/Fallback por UF com botão de troca; (3) lista reordenável da ordem de execução por sistema (PJe/e-SAJ/Projudi/eProc), ou "Nenhuma" pra ordenar só por valor da causa.

---

## 3. Regras de governança (SEMPRE aplicam, qualquer tribunal/sistema)

Estas são decisões de negócio confirmadas explicitamente pelo usuário/advogados — não são heurísticas técnicas, são regras jurídicas/operacionais que valem em QUALQUER sistema de peticionamento novo que for automatizado.

1. **A automação NUNCA clica em "Protocolar"/"Assinar" sozinha, por padrão.** Só avança até deixar a petição pronta pra revisão humana. A ÚNICA exceção documentada até agora foi uma autorização explícita e escopada do usuário pra um cliente específico ("pode seguir o fluxo por vc mesmo até o fim, protocolando esse cliente e mandando o zap") — nunca generalizar essa autorização pra outros clientes sem pedido novo e explícito.
2. **Justiça Gratuita = Sim é universal** pros casos de ludopatia (todo cliente assina "Declaração de Hipossuficiência").
3. **Segredo de Justiça = Sim é universal.** Motivo do sigilo: **nunca adivinhar o inciso legal — ler o texto literal da minuta** (ela já cita o artigo/inciso certo, ex. CPC art. 189 III = dado de saúde/intimidade). O rol de motivos disponíveis **varia por tribunal** (TJBA usa CPC/2015 art.189, 4 incisos incl. "intimidade"; TJPB/TJRN usam a redação antiga CPC/1973 art.155, só 2 opções, sem "intimidade" — sempre selecionar por TEXTO com fallback, nunca por índice fixo).
4. **Tutela de urgência/liminar NÃO é universal** — depende do caso. Aproximação usada na fila automática: inferir `True` se a pasta do cliente tem o marcador `[REG]` (ver regra 5), mas isso é só aproximação — sempre reconferir contra o texto da minuta antes de assinar/protocolar.
5. **Marcador `[REG]` no nome da pasta = bet regulamentada → tentar acordo/conciliação.** Se a tela daquele sistema tiver checkbox "aceita acordo"/"aceita conciliação"/"interesse em conciliar", marcar. **Inverte** a regra padrão (que é RECUSAR conciliação — ex. `chkManifestaDesinteresse334` no eproc-TJSP, "Manifesto que NÃO tenho interesse em conciliar", marcado por padrão pra clientes SEM `[REG]`). Ainda não mapeado em todos os sistemas — mapear ao vivo quando aparecer um caso `[REG]` num sistema novo.
6. **Ao preencher foro/vara/valor/competência: sempre extrair o dado literal já decidido no texto da minuta, nunca recalcular/inferir.** Validado explicitamente com foro Regional vs. Central de SP (uma regra por teto de valor foi testada e REJEITADA porque um caso real contrariou — a advogada já decide considerando fatores que uma regra simples não captura). Esse princípio vale pra qualquer novo TJ/sistema.
7. **Assunto/matéria "Jogo e Aposta" como fallback universal** quando a árvore de assuntos do sistema não tem folha específica pra ludopatia/dano moral-material sob apostas. Testado e confirmado em PJe-TJBA/TJPB/TJRN e eproc-TJSP.
8. **Nomes de arquivo com parênteses ou outros caracteres especiais quebram o upload em alguns sistemas** (eproc rejeita, "Nome do documento inválido"). Nunca renomear o arquivo original do cliente — criar cópia temporária sanitizada só pro upload.
9. **Ordem de upload dos documentos** (confirmada pelos próprios advogados, não é escolha da IA): Petição Inicial (minuta) sempre primeiro, depois Documentos Pessoais/Comprovantes, Procuração, Declaração de Hipossuficiência, Autorização de Quebra de Sigilo Bancário, por último Extratos Bancários. **Nunca ordem alfabética** (`sorted(os.listdir(...))` é o bug clássico a evitar).

---

## 4. Certificado digital e PIN — regras de segurança CRÍTICAS

- Certificado padrão atual: **VITOR ANDRE VIANA**, token **físico** (não mais nuvem, não mais Bruna Alice de Oliveira Torres). PIN: `1234`.
- **Se a lista de certificados tiver mais de uma entrada com esse nome, usar sempre a ÚLTIMA ocorrência** (é o token físico mais recente; entradas anteriores podem ser certificado antigo/nuvem/inválido). Confirmado assim tanto no e-SAJ quanto no eproc.
- **PIN NUNCA é lido "adivinhando" pela janela que aparece.** `pin_certificado.observar_e_preencher_pin(pin, ...)` recebe o PIN como parâmetro explícito, resolvido via `pin_certificado.obter_pin_por_certificado(nome_certificado)` contra `credentials/tokens_certificados.json` (dict nome→PIN). O texto que aparece dentro da janela nativa ("Para efetuar logon em 'Certisign'") **não identifica o certificado** — é o nome genérico da certificadora, se repete entre certificados diferentes. **Motivo histórico:** quase bloqueou um certificado real (usuário errou PIN 4x numa janela que era de OUTRO certificado, sobrou 1 tentativa). Se um PIN for digitado errado em qualquer contexto: **parar imediatamente, não tentar de novo sem confirmar o PIN certo com o usuário** — bloqueio de certificado é caro/demorado de resolver.
- **Diálogo nativo de PIN tem 2 variantes distintas de UI**, dependendo do sistema:
  - **e-SAJ / extensão Lacuna Web PKI:** janela top-level de verdade do Windows (`pywinauto Desktop().windows()` pega direto). Título contém "PIN".
  - **eProc (certificado TLS nativo do Chrome):** diálogo "Selecione um certificado" e "Introduzir PIN" são renderizados **dentro** da própria janela do Chrome (elemento aninhado `control_type="Window"`, não top-level). Para achar: pegar o handle da janela do Chrome (`Desktop(backend="uia")`, classe `Chrome_WidgetWin_1`) e procurar `.descendants(control_type="Window")` dentro dela.
  - **PJe Office (assinatura, não login):** janela nativa própria, título "PJe - Informe a senha", mostra `Token:`/`Fabricante:`/`Número de série:` — layout diferente dos outros dois. **Nunca automatizado ainda** — sempre manual até hoje.
- **Clicar o botão de certificado via Selenium TRAVA a thread por até 120s** (o diálogo nativo bloqueia o carregamento da página, e o ChromeDriver espera). Solução: rodar o clique em thread separada (fire-and-forget, sem `.join()`), e resolver o diálogo nativo só com pywinauto, nunca misturando com chamadas Selenium subsequentes na mesma aba até o diálogo ser fechado.
- eproc pode pedir 2FA (app autenticador) **só na primeira vez** naquele navegador/perfil, se marcar "não usar 2FA neste dispositivo" — depois fica confiável. O cache de desbloqueio do token parece ser por navegador/perfil, não global (sempre iniciar o watcher de PIN em thread ANTES de clicar OK no certificado, mesmo que "pareça" já desbloqueado).

---

## 5. Perfis de Chrome — nunca misturar

Dois perfis Selenium **dedicados e separados**, cada um com sua porta de debug:
- `chrome_profile/` (porta **9222**) — usado por `tj_browser.py` (e-SAJ) e `eproc_peticionar.py`/`pje_peticionar.py` (eproc/PJe). Sessões de certificado/login dos tribunais.
- `chrome_profile_whatsapp/` (porta **9230**) — usado só por `whatsapp_client.py`. Sessão do WhatsApp Web logada. **NUNCA misturar** os dois — WhatsApp Web derruba sessão se o mesmo perfil for usado em contexto duplo, e confundir sessões de certificado entre tribunais é arriscado.
- Ambos são criados com `--user-data-dir=<pasta>` + `--remote-debugging-port=<porta>` + `--disable-blink-features=AutomationControlled`. Se o certificado parar de validar / cookies corromperem, apagar a pasta do perfil correspondente resolve (Chrome recria do zero na próxima abertura) — mas NUNCA apagar `chrome_profile_whatsapp` sem necessidade (perde sessão do WhatsApp, exige novo QR code).
- Ambos estão no `.gitignore` (contêm sessão autenticada real).

---

## 6. Metodologia de debugging que funcionou bem (aplicar em qualquer sistema novo)

1. **Conectar ao vivo via CDP** (`webdriver.Chrome(options={'debuggerAddress': '127.0.0.1:9222'})`, mesma porta usada por `tj_browser.conectar_chrome()`) numa aba que o usuário deixou aberta/travada — inspecionar o DOM real em vez de adivinhar. Isso resolveu bugs que 3 tentativas de heurística "por leitura de código" não resolveram (ex.: bug do combo Cidade no eproc, 4 iterações — só a última, com acesso ao DOM ao vivo, resolveu de vez).
2. **Pedir pro usuário deixar o Chrome aberto na tela travada** em vez de fechar — é o recurso mais valioso disponível quando um seletor falha. Funciona só enquanto aquela sessão de Chrome específica continuar aberta.
3. **Nunca usar `select_by_value` (número) — sempre texto normalizado** (exato primeiro, substring só se sobrar única opção). O `value` numérico de cada `<option>` MUDA entre sessões/tribunais (confirmado repetidas vezes: mesmo campo, valores diferentes em cargas diferentes da mesma página). O TEXTO das tabelas nacionais (CNJ/Matéria/Classe/Assunto) é o que deve ser estável.
4. **`WebDriverWait` de verdade em TUDO, nunca `time.sleep()` fixo isolado**, especialmente entre ações que disparam AJAX em sequência rápida. Sleep fixo eventualmente falha sob variação de carga/latência do servidor — foi a causa-raiz de praticamente TODOS os bugs de "elemento não encontrado"/"corrida" documentados neste projeto, em TODOS os tribunais.
5. **"Não levantou exceção" ≠ "funcionou".** Sempre conferir o resultado de fato (`is_selected()`, texto renderizado, classe CSS mudou) depois de cliques/seleções críticas — houve pelo menos um bug de checkbox que "clicava sem erro" mas não mudava de estado, silenciosamente.
6. **Nunca reprocessar uma etapa já concluída na mesma sessão de página sem recarregar do zero** — reclassificar um documento já classificado corrompeu o ViewState de um processo real no PJe uma vez.
7. **Sempre verificar visualmente o resultado final** (ex.: Polo Ativo/Passivo antes de protocolar) — um bug real fez o autor sumir silenciosamente do Polo Ativo porque uma exceção interrompeu o fluxo ANTES do clique final de "vincular parte ao processo", sem nenhuma mensagem de erro visível na tela principal.
8. **Sintoma de "poucas opções"/"só placeholder" num combo quase sempre é falta de espera (pacing), não um widget diferente.** Antes de escrever código novo pra um "widget diferente", inspecionar o DOM ao vivo pra confirmar que não é o mesmo `<select>` de sempre, só carregando devagar.
9. **Digitar campos com máscara (CPF/CNPJ/CEP/valor) devagar, char a char com `sleep(0.15-0.25s)` entre cada um**, nunca `send_keys` de uma vez — máscaras JS embaralham dígitos digitados rápido demais.

---

## 7. Achados por sistema de peticionamento

### 7.1 e-SAJ (Softplan) — TJSP validado ponta a ponta, TJAL em progresso

Usado por: SP (piloto/referência), AC, AL (rito ordinário — eproc ainda não migrou lá), AM, MS.

**Login/certificado (TJSP, `tj_browser.py`):**
- `https://esaj.tjsp.jus.br/sajcas/login?...#aba-certificado` → `<select id="certificados">` (populado assíncrono pela extensão Lacuna Web PKI — esperar `len(options) > 0`) + `<input id="submitCertificado" value="Entrar">`.
- Depois do login: `/petpg/peticoes/consulta` → `#dropdownCriarPeticaoInicial` → `#botaoCriarPeticaoInicialPG` (1º Grau; existe `...SG`=2º Grau, `...CR`=Colégio Recursal, não usados).
- **Se já houver sessão autenticada no mesmo perfil/navegador, abrir a URL de login pula direto pra tela de Peticionamento** sem mostrar `<select>` de certificado — `tj_browser._sessao_ja_autenticada()` detecta isso.

**Dados para o Processo (só TJSP tem essa lógica específica):**
- Foro Regional vs Central de SP Capital: extrair **literal do texto da minuta** (`extrair_endereco.extrair_foro_sp_capital`), nunca calcular por valor/teto de salário mínimo (regra testada e rejeitada — ver Governança #6).
- Valor da causa: `extrair_endereco.extrair_valor_causa` — regex por proximidade de "à causa"/"o valor de" (até 80 chars), bateu 12/12 minutas reais.

**Classificação de documentos (`Tipo do documento`, ui-select AngularJS, 129 opções fixas no TJSP):**

| Arquivo padrão | Tipo no e-SAJ |
|---|---|
| MINUTA INICIAL | **Petição** (botão "Definir como petição", não é Tipo do documento) |
| Procuração | Procuração |
| Documentos Pessoais e Comprovantes | Documentos Pessoais |
| Declaração de Hipossuficiência | Justiça Gratuita |
| Autorização de Quebra de Sigilo Bancário | Documentos Pessoais |
| Extratos Bancários | Documentos Sigilosos |

Se aparecer nome de arquivo fora desses 6 padrões: **não adivinhar, perguntar**.

**Ordem de upload:** minuta → Documentos Pessoais e Comprovantes → Procuração → Declaração de Hipossuficiência → Autorização de Quebra de Sigilo Bancário → Extratos Bancários (mesma regra da Governança #9 — o e-SAJ tinha o mesmo bug de ordem alfabética, corrigido).

**"Adicionar parte" no TJSP:** popup menu com botões `aria-label="Adicionar parte {tipo}"`. `_clicar_adicionar_parte` usa esse padrão — **confirmado que NÃO funciona no TJAL** (ver 7.1.1).

#### 7.1.1 TJAL — em progresso, navegação de portal diferente do TJSP

Confirmado por pesquisa web + navegação manual do usuário: **eproc-TJAL ainda não migrou a competência Cível ordinária pra Maceió** (só Juizados Especiais migraram) — usar **e-SAJ diretamente** pra casos de rito ordinário em Maceió/AL (`tj_catalog.json` já reflete isso: `"sistema": "e-SAJ"`, `"sistema_fallback": "eproc"`).

**Navegação até a tela real do e-SAJ é DIFERENTE do TJSP** (TJAL tem um portal novo por cima do e-SAJ clássico) — passo a passo confirmado pelo usuário ao vivo:
1. Depois do certificado, aparece tela de confirmação de dados (CNA) — clicar botão OK, `id="confirmarDados"`.
2. Aparece painel "Peticionamento Eletrônico" (`div.text-xs.text-neutral-400`) — clicar.
3. Aparece painel "Peticionamento Eletrônico de 1º grau" (mesma classe CSS) — clicar.
4. Aparece card "Peticionamento Eletrônico de 1º grau" NOVAMENTE (`h3.card-title`) — clicar de novo.
5. Só então chega na tela real do e-SAJ (igual ao TJSP).

Implementado em `tj_browser.criar_peticao_inicial_1_grau`: tenta primeiro o dropdown direto do TJSP (timeout curto, 6s), se não aparecer cai no fluxo de 3 cliques do TJAL. Novos helpers: `_confirmar_dados_cna_se_aparecer`, `_clicar_por_texto` (clica pelo TEXTO exato porque a mesma classe CSS se repete em vários níveis de menu/card).

**"Adicionar parte" no TJAL é ESTRUTURALMENTE diferente do TJSP:** clicar `#adicionar-poloativo` abre um **formulário inline direto** (Participação/Pessoa Física-Jurídica/CPF/Nome/RG/endereço tudo junto), não o popup-menu com `aria-label` do TJSP. `_clicar_adicionar_parte` (TJSP) **não serve aqui** — precisa de função nova, ainda não escrita até o momento da última sessão de trabalho.

**Bug identificado (não confirmado a causa exata):** o combo "Participação" (`#selectTipoParte_3`, AngularJS `ng-options="tp as tp.deComptipoparte for tp in getTiposParte(true)..."`) ficou preso sem popular opções. Investigação revelou que a seção "DADOS PARA O PROCESSO" (Foro/Competência/Classe/Assunto/Valor) tinha sido **resetada** silenciosamente (dados que o usuário preencheu manualmente sumiram) — hipótese não confirmada de que `getTiposParte(true)` depende desse estado. **Causa raiz da própria reset ainda não entendida** — pode ter sido efeito colateral de scripts de diagnóstico anteriores. Se reaparecer: reconferir se "Dados para o Processo" está preenchido ANTES de mexer em Partes, e considerar re-submeter esses dados antes de prosseguir.

**Caso de teste em progresso (Rogério Francisco Barbosa de Lins, Maceió/AL):** Foro de Maceió, Competência Cível, Classe 7-Procedimento Comum Cível, Assunto 11866-Jogos/Sorteios/Promoções comerciais, Justiça gratuita, valor R$1.138.810,20, 16 réus, CPF autor 071.855.354-33, RG 30.961.840/SEDS-AL, CEP 57.082-030 nº335. Dados de extração (RG parenteses, réu "com sede em", numeração de réus) já corrigidos em `extrair_endereco.py` e validados — 16/16 réus limpos.

### 7.2 eProc (CNJ, usado por RS/SC/SE/TO + emergente em outros) — TJSP validado ponta a ponta

**Login:** certificado renderizado DENTRO da janela do Chrome, não top-level (ver seção 4). Diálogos "Selecione um certificado"/"Introduzir PIN" via UI Automation (`control_type="Window"` aninhado). Duplicata de "VITOR ANDRE VIANA" na lista — usar sempre a última.

**Formulário "Peticionamento Eletrônico (1 de 5) - Informações do processo" (ids fixos, mesmo software CNJ entre tribunais mas confirmar ao vivo antes de assumir):**

| Campo | id | Observação |
|---|---|---|
| Localidade | `selLocalidadeJudicial` | Selecionar por TEXTO/substring (Capital aparece com nome de Foro anexado, ex. "São Paulo - Central Cível") |
| Rito | `selRitoProcesso` | **`select_by_value`, não texto** — acento quebra o match. `2`=Ordinário |
| Área | `selIdGrupoCompetencia` | TJSP: `0`=Cível |
| Classe | `selIdClasseJudicial` | TJSP: `0000000029`=Procedimento Comum Cível (cuidado com "LIQUIDAÇÃO DE SENTENÇA..." parecido) |
| Sigilo | `selIdSigilo` | `1`=Segredo de Justiça (sempre) |
| Tipo Justiça (só TJSP) | `selTipoJustica` | `1`=1º Grau |
| Valor da causa | `txtValorCausa` | Digitar sem pontos de milhar ("330000,00"), máscara formata sozinha |

**Etapa 2/5 Assuntos:** busca por texto (`#txtFiltroPesquisa` + `#btnFiltrar`) numa TreeView jstree. **Clicar sempre no ícone de "Incluir assunto" ao lado do nó** (`<img onclick="incluirAssunto('<codigo>')">`), nunca no texto do nó (isso só destaca, não inclui). Depois aparece campo obrigatório `#selNumCodCompetencia` — usar sempre "Cível" (`114` no TJSP).

**Etapas 3/4 Partes/Réus:** `#selTipoPessoa` + `#txtCpfCnpj` + `#btnConsultar` → tabela de resultado com `#selPrincipal0` (Sim) + `#btnIncluir`. Endereço: `selTipoEnd`/`txtCep`/`txtEndLog`/`txtEndNum`/`txtEndComp`/`txtBairro`/`selPais`/`selUf`/`selLocalidade`/`btnIncEnd` (ids **fixos e simples**, mesmos em Pessoa Física e Jurídica). **`selLocalidade` (Cidade) é cascata — só popula depois de `selUf` ser definido primeiro**, espera 1.5s, `is_displayed()` pode retornar `False` mesmo funcionando (não confiar nesse atributo aqui). Se `buscarCEP()` não resolver (CEP rural/pequeno), preencher Logradouro/Bairro manualmente a partir do texto da minuta (campo `logradouro` existe em `extrair_dados_reus`/`extrair_endereco_e_uf_de_texto`).

**Etapa 5/5 Documentos:** checkboxes `#chkCautAntecTutela`/`#chkJuizoDigital`/`#chkManifestaDesinteresse334` (recusa conciliação — inverter se `[REG]`, ver Governança #5). Tipo de documento via `#txtTipo_N` + link "Listar todos" (`#lblListarTipo_N`) — **sempre filtrar por `is_displayed()`** (listas antigas ficam escondidas no DOM, não removidas). Comparar texto sem acento.

| Arquivo padrão | Tipo no eproc-TJSP |
|---|---|
| MINUTA INICIAL | PETIÇÃO INICIAL |
| Procuração | PROCURAÇÃO |
| Declaração de Hipossuficiência | DECLARAÇÃO DE HIPOSSUFICIÊNCIA/POBREZA |
| Extratos Bancários | Extrato Bancário |
| Documentos Pessoais e Comprovantes | COMPROVANTES |
| Autorização de Quebra de Sigilo Bancário | DECLARAÇÃO |

Botão final é **"Confirmar seleção de documentos"** (não protocola/finaliza ainda — "Finalizar" é botão separado, nunca clicado sozinho pela automação).

**TJPR: Área Cível NUNCA populou em nenhuma comarca testada** (só Juizado Especial/Fazenda Pública migraram) — usar Projudi (fallback) pra TJPR até o TJPR completar a migração.

### 7.3 PJe (CNJ, usado por ~17 estados + DF) — TJBA piloto, depois TJPB/TJRN

Wizard de **6 abas clicáveis em qualquer ordem** (RichFaces `rich:tabPanel`, diferente do eproc que é sequencial): DADOS INICIAIS, ASSUNTOS, PARTES, CARACTERÍSTICAS, INCLUIR PETIÇÕES E DOCUMENTOS, PROTOCOLAR INICIAL. `Processo/cadastrar.seam?newInstance=true` abre em nova aba.

**DADOS INICIAIS:** Matéria (`select[id$=':areaDireitoCombo']`, "DIREITO CIVIL > RESPONSABILIDADE CIVIL" pro padrão ludopatia — decisão jurídica confirmada, não adivinhar), Jurisdição (`select[id$=':jurisdicaoCombo']`, comarca da minuta — **usar tabela oficial de município→comarca quando a cidade crua não bater**, ver `comarcas_pje/<UF>.json`, só BA tem hoje, 418 municípios), Classe (`select[id$=':classeJudicialCombo']`, "PROCEDIMENTO COMUM CÍVEL"). Botão `processoTrfForm:incluiProcessoButton`.

**ASSUNTOS:** mesma armadilha de árvore do eproc (só folhas são inclúiveis). Tabela de resultado **precisa de escopo por id** (`#r_processoAssuntoListList tbody tr.rich-table-row`) — seletor genérico `table tbody tr` bate em modais escondidos irrelevantes primeiro. "Jogo e Aposta" como assunto padrão (ver Governança #7).

**PARTES:** botões `addParteA`/`addRepresentanteA`/`addParteP`/`addRepresentanteP`/`addParticipanteP` (ids fixos e previsíveis) abrem modal "Associar parte ao processo" em 2 passos: Tipo de Vinculação (AUTOR/REU) → Pré-cadastro (CPF/CNPJ + Pesquisar, integração automática de nome). **Digitar CPF/CNPJ/CEP devagar** (bug de máscara confirmado 2x). Sub-abas do 2º passo por id `formInserirParteProcesso:<campo>_lbl`. Endereço por CEP usa RichFaces Suggestion — **tem que CLICAR na sugestão**, TAB não funciona aqui (diferente do e-SAJ). Botão final **"Vincular parte ao processo"** (`btnInserirParteProcesso`) é o que efetivamente grava — **sempre conferir visualmente que a parte apareceu na tela principal antes de protocolar** (bug real: autor sumiu do Polo Ativo porque uma exceção interrompeu o fluxo antes desse clique).

**CARACTERÍSTICAS:** Justiça Gratuita=Sim sempre. Juízo 100% digital=**Não por padrão** (marcar Sim abre modal bloqueante exigindo e-mail/telefone de todas as partes, que não coletamos da minuta — confirmado que essa exigência parece ser específica do TJBA, não universal, mas manter Não até confirmar caso a caso). Segredo de Justiça com Motivo — texto com fallback, varia por tribunal (Governança #3). Campo "Juízo 100% digital" no TJPB aparece em outro lugar (aba PROTOCOLAR INICIAL, não Características).

**INCLUIR PETIÇÕES E DOCUMENTOS:** tipo de documento é lista de ~50 peças processuais (não fixa entre carregamentos — sempre reconferir ao vivo). Mapeamento confirmado: Procuração→Procuração, Documento Pessoal→Documento de Identificação, Comprovante de Residência/Extratos/Prints→Documento de Comprovação, Declaração de Hipossuficiência/Autorização Sigilo→Outros documentos. **BUG GRAVE: corrida de AJAX corrompe o ViewState** se ações forem disparadas rápido demais em sequência (select→checkbox→select→checkbox intercalado) — processar TODOS os selects primeiro, um de cada vez com espera real, SÓ DEPOIS todos os checkboxes. **"Mistério" resolvido:** não era bug de código — era a AUSÊNCIA de pausas humanas naturais entre abas do wizard. Uma sequência rápida e ininterrupta ao longo de 5-6 abas deixa o servidor do PJe-TJBA instável mesmo com todos os `WebDriverWait` pontuais corretos. Considerar pausa deliberada (20-30s) entre CARACTERÍSTICAS e DOCUMENTOS se isso for rodar sem humano por perto.

**Assinatura via PJe Office:** app desktop separado, precisa estar ABERTO antes de clicar "Assinar documento(s)" (`btn-assinador`). Nunca automatizado via Selenium com sucesso até agora — sempre manual.

**PROTOCOLAR INICIAL:** tela de resumo, pode ter conflito de competência (`<select>` sem id fixo conhecido, opções tipo Cível/Relações de Consumo/Plantão Unificado) — decisão humana explícita, nunca adivinhar.

**Padrão de clique em abas RichFaces (`_clicar_aba_processo`):** o texto visível fica num `<span>` aninhado (não texto direto do `<a>`) e o `onclick` real fica num ancestral `<table onclick=...>` bem acima do label — clicar sempre no elemento com o handler (`.closest('[onclick]')` via JS), nunca no label/ancestral sem handler, e **confirmar** que funcionou verificando se a classe deixou de conter `"inactive"` (rebuscar sempre do zero via JS, o elemento fica `stale` após o clique).

**Processos reais protocolados via esse fluxo:** Gilson Coelho Nery dos Santos (TJBA, 8006531-08.2026.8.05.0141), Valnei Silva Santa Barbara (TJBA, 8001883-90.2026.8.05.0106), Izaque Ferreira Costa Dohler (TJPB, 0800750-50.2026.8.15.0911, 15 réus). Severino Francisco dos Santos Júnior (TJRN, idProcesso=4387549) ficou pronto pra assinar/protocolar.

**Despacho no orquestrador:** `sistema == "pje"` roda pra QUALQUER UF (não só BA) — a aposta arquitetural é que texto-normalizado (não value) generaliza; pior caso de falha é cair no mesmo comportamento seguro de sempre (log de aviso + página aberta pra conclusão manual, nunca protocolo indevido).

**Notificação WhatsApp:** `notificar_protocolo_via_whatsapp` hoje só existe dentro de `eproc_peticionar.py` — pro PJe é montada manualmente reaproveitando o mesmo template. Se for automatizar de ponta a ponta, extrair versão genérica que aceite `numero_processo`/`juizo` como parâmetros prontos.

Template da mensagem de protocolo:
```
Processo distribuído
<nome_cliente>
Processo número: <numero_processo>
<juizo/órgão julgador>
Cpf <cpf_digitos>, Valor da causa: R$ <valor_causa>
```
Número atual do bot: `+55 11 93800-2251` (Fernando Camargo — o número antigo `+55 11 97852-2651` foi banido pela Meta). Configurável em `credentials/configuracoes.json` via a tela de Configurações, não mais constante fixa no código.

---

## 8. Estado do catálogo de tribunais (`tj_catalog.json`)

27 UFs mapeadas. **24 com confiança alta** (URL de peticionamento de 1º grau confirmada por deep-link real, não só busca): AC, AL, AM, AP, BA, CE, DF, ES, MA, MG, MT, PA, PB, PE, PI, PR, RJ, RN, RO, RR, RS, SC, SE, SP.

**Precisam verificação humana antes de produção:**
- **GO**: em transição Projudi legado → PJD-TJGO novo, confirmar qual é o vigente.
- **MS**: e-SAJ inferido por padrão regional, URL de 1º grau não confirmada literalmente.
- **TO**: eproc, mas domínios testados deram 404/DNS falho — TJTO migrou login pra Gov.br, precisa navegação manual pra achar link atual.

**e-SAJ:** AC/AL/AM/MS/SP (mesma plataforma Softplan, domínio `esaj.<uf>.jus.br`). **PJe:** ~17 estados + DF (CNJ, mas instância própria por tribunal, não generalizável sem validar). **eproc:** RS/SC/SE/TO oficialmente + migração emergente confirmada por pesquisa (não testada ao vivo) em AC/MG/RJ/MS/AL. **Sistema próprio:** PR/GO (Projudi/PJD), MG (PJe + Themis 2ª instância), SE (portal próprio).

Regra geral pra decidir eproc vs. sistema residual quando ambos aparecem no catálogo pra uma UF: **tentar eproc primeiro; se o formulário não carregar dados reais (combo vazio, tipicamente "Área"), é sinal de que aquela competência ainda não migrou — usar o fallback** (confirmado em TJPR e TJAL).

---

## 9. Extração de dados da minuta (`extrair_endereco.py`)

Fonte de verdade: o PDF `CONFERIDO*.pdf` já renomeado na raiz da pasta do cliente (não mais o DOCX — mudança de arquitetura em 2026-07-24, pra evitar depender de 2 arquivos sincronizados). Extração via regex heurística, não uma gramática fechada — sempre esperar mais variações conforme mais documentos reais forem processados.

**Campos extraídos:** cidade/UF, CEP, valor da causa, foro (só SP Capital — Regional vs Central), logradouro/bairro/número, RG+órgão emissor do autor, CPF, e dados completos de cada réu (razão social, CNPJ, endereço) — inclusive minutas com **múltiplos réus numerados** (regex `RE_REU_PJ_NUMERADO`, ancorada em `\d{1,3}[.\)]` no início de linha, evita "vazamento" de texto de letterhead/rodapé pra dentro do nome capturado via `re.IGNORECASE` sem âncora).

**Armadilhas de regex já corrigidas (aplicar o mesmo cuidado em novas minutas):**
- RG pode vir com "(RG)" entre parênteses — regex precisa aceitar opcionalmente.
- Endereço de réu PJ pode vir como "com sede EM" (não só "na"/"no").
- Texto de letterhead do escritório (nome, OAB, número de página) pode vazar pra dentro de campos de bairro/logradouro se a regex não tiver filtro defensivo — filtrar segmentos que contenham `ADVOGADOS ASSOCIADOS|OAB[/ ]|PÁG\.\s*\d`.
- "por seus procuradores" E "por seus advogados" — ambos marcam fim do trecho de endereço do autor.
- "—" (em-dash) além de hífen/barra como separador cidade/UF.

**Princípio geral:** se uma minuta nova não bater com nenhuma regex existente, **não adivinhar** — reportar e ajustar a regex testando contra as minutas reais (nunca só um caso sintético).

---

## 10. Coisas que já quebraram uma vez — não repetir

- **Deletar/reescrever arquivo sem backup antes de confirmar que a mudança é aditiva.** Um incidente de exclusão acidental de `extrair_endereco.py`/`eproc_peticionar.py`/`gerar_imagem_pendencias.py` exigiu recuperação via backup de outra máquina + verificação byte-a-byte contra disassembly do bytecode `.pyc` cacheado. Sempre que possível, preferir edição incremental (Edit) a reescrita total (Write) em arquivos grandes e já testados.
- **`git add -A`** — nunca usar. Sempre staging explícito por arquivo, pra garantir que pastas de cliente (PII real: CPF, endereço, valor da causa) e `credentials/` nunca vazem pro repositório público. `.gitignore` cobre: `credentials/`, `*CONFERIDO*/`, `*DISTRIBU*/`, `*INCONSISTENCIA*/`, `*.docx`, `*.pdf`, `chrome_profile/`, `chrome_profile_whatsapp/`, `log.txt`, `__pycache__/`, `*.pyc`.
- **Console do Windows (cp1252) quebra em texto acentuado.** Scripts que imprimem português com acento/emoji precisam de `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` no início — e ainda assim, rodar via arquivo `.py` (nunca heredoc/`python -c` inline) quando o texto tiver acento.
- **`pythonw.exe` (sem console) deixa `sys.stdout`/`stderr` como `None`** — qualquer `reconfigure()` precisa estar atrás de `if sys.stdout is not None:`.
- **Caminhos de arquivo do Windows > 260 caracteres** quebram download/upload — usar prefixo `\\?\` quando o caminho absoluto passar de ~240 chars, e sanitizar caracteres proibidos (`:` etc.) em nomes vindos do Drive.

---

## 11. O que NÃO existe ainda / nunca foi automatizado

- Clique em "Protocolar" e "Assinar documento(s)" via Selenium sem humano por perto — só funcionou manual até hoje (exceto a autorização pontual já mencionada).
- `notificar_protocolo_via_whatsapp` genérica reaproveitável entre eproc/PJe/e-SAJ (hoje só existe acoplada ao eproc).
- Automação do PIN do PJe Office (layout "PJe - Informe a senha" nunca mapeado em pywinauto).
- Extração de e-mail/telefone das partes da minuta (bloqueio do "Juízo 100% digital=Sim" no PJe).
- `comarcas_pje/<UF>.json` só existe pra BA — TJPB/TJRN/TJMA/TJPA e demais UFs do PJe ainda caem no comportamento padrão (falha segura + conclusão manual) se a cidade crua não bater no combo de Jurisdição.
- SALVAR COMPROVANTE / DOWNLOAD DE DOCUMENTOS EM PDF (pós-protocolo, PJe) — nunca clicados.

---

## 12. Como pedir ajuda ao usuário (padrão de trabalho estabelecido)

O usuário é sócio/advogado do escritório (Torres & Viana), trabalha em português, descreve requisitos de forma conversacional/narrativa. Prefere despejar contexto grande primeiro ("apenas leia tudo e memorize") e só depois mandar instruções concretas de build — **não pular pra código a partir só de uma mensagem de contexto**, esperar instrução explícita.

Quando o usuário deixa uma aba de navegador aberta e travada num erro, isso é sinal pra conectar via CDP e inspecionar o DOM ao vivo, não adivinhar pelo código. Quando o usuário diz algo como "tome suas próprias decisões pra chegar até o fim" pra um cliente específico, é autorização escopada só pra aquele cliente/tarefa — não generalizar.

Referências de nomenclatura: o usuário às vezes usa termos de Clipper/xBase/FoxPro (ex. "ALLTRIM") pra descrever manipulação de string — traduzir direto pro equivalente Python (`.strip()`) sem perguntar o que significa.
