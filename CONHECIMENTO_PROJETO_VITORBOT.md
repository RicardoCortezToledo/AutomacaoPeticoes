# Conhecimento consolidado — AutomacaoPeticoes / VitorBOT

> Gerado em 2026-08-03 e atualizado até 2026-08-08 a partir das memórias acumuladas em múltiplas janelas de contexto do Claude Code/Codex trabalhando neste projeto. Objetivo: dar a um agente novo (outro laptop) o conhecimento tácito que não está óbvio só lendo o código — decisões de negócio, armadilhas técnicas já resolvidas, e o "porquê" por trás de cada padrão. O código-fonte em si está no GitHub: `https://github.com/RicardoCortezToledo/AutomacaoPeticoes` (sem as pastas de cliente do Google Drive, sem `.claude/`, sem `credentials/`).
>
> **Como usar este arquivo:** cole o conteúdo inteiro (ou as seções relevantes) no início de uma sessão nova do Claude Code, ou referencie o arquivo diretamente. Ele é ponto-no-tempo (2026-08-08) — sempre validar contra o código/tela real antes de confiar cegamente numa afirmação daqui, especialmente ids de elementos HTML e caminhos de arquivo.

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
| `projudi_peticionar.py` | Automação Selenium state-aware do **Projudi-TJPR**, mapeada ponta a ponta do painel até o protocolo (etapas 1–9); `continuar_ate_protocolo` está ligada ao orquestrador desde 06/08/2026 — protocola sozinho igual ao e-SAJ, só parando pro PIN nativo do token na assinatura de documentos |
| `orquestrador_eproc.py` | Despachante entre eproc/PJe/e-SAJ/outros dentro da fila principal, decide qual UF/sistema roda automático vs. cai no fluxo manual genérico |
| `pin_certificado.py` | Observa/preenche a janela nativa de PIN do certificado (pywinauto), cobrindo tanto janelas top-level (e-SAJ) quanto aninhadas dentro do navegador (eProc). Tem também `selecionar_certificado_nativo` (escolhe o certificado certo no diálogo nativo TLS do Chromium) — testada e usada brevemente no Projudi em 2026-08-06, **removida de lá a pedido do usuário** (dialogo demorava mais que a folga dada, caía no manual mesmo assim); função continua disponível se algum dia fizer sentido retomar |
| `controle_execucao.py` | Pausa/continua a automação (`threading.Event` compartilhado) — botão "\|\| Pausar"/"> Continuar" na GUI troca de lugar com "Iniciar"; `verificar_pausa()` é chamada dentro dos loops de espera já existentes de cada automação (nunca no meio de uma ação atômica do Selenium) |
| `whatsapp_client.py` | Envia mensagens via WhatsApp Web com um Chrome **dedicado** (`chrome_profile_whatsapp`, porta 9230) — nunca o mesmo perfil/porta do e-SAJ/eproc/PJe (`chrome_profile`, porta 9222) |
| `telegram_alertas.py` | Alerta no grupo Telegram "Torres & Viana Messages" quando detecta inconsistência |
| `configuracoes.py` | Persiste `credentials/configuracoes.json` (contato WhatsApp do bot que recebe "processo distribuído"; contato — só cadastro, sem canal de envio ainda — pra "clientes com pendências"; ordem de execução da fila; principal/fallback por UF) |
| `gerar_imagem_pendencias.py` | Gera uma imagem PNG única reunindo as pendências de todos os clientes |
| `erros_detalhados.log` | Arquivo **separado** de `log.txt` (modo append, nunca sobrescrito, nunca passa pelo Memo da GUI) — traceback completo de qualquer exceção do Projudi capturada pelo orquestrador, pra diagnosticar sem precisar reconectar ao vivo via CDP toda vez (ver `orquestrador_eproc._registrar_traceback_completo`) |

### Estrutura de pastas de cliente (Google Drive)

`Meu Drive > Torres & Viana > Clientes > <status emoji> <STATUS> — <Nome> [marcadores]`. Emojis de status são **parte literal do nome**, não decoração da UI (ex.: `🔵 CONFERIDO — Nome`, `🔴 A CONFERIR — Nome`, `🩷` = já distribuído). Marcadores extras entre parênteses/colchetes: `(FALTA: apoio)` (pendência), `[REG]` (bet regulamentada — ver seção de governança). Uma pasta está conferida quando contém simultaneamente a bola `🔵` e a palavra inteira `CONFERIDO`, em qualquer posição e mesmo separadas (`🔵 CONFERIDO - Nome`, `🔵 Nome — CONFERIDO` e `Nome CONFERIDO 🔵` são equivalentes). Só um dos marcadores não basta.

**Pendências que NÃO bloqueiam o download (`main.ITENS_PENDENCIA_PERMITIDOS`):** `apoio` (Documentos de Apoio não é obrigatório), `extratos` (aceito entrar mesmo faltando, revisão fica pra depois) e, desde 2026-08-07, `prints` (Prints das Plataformas, mesmo tratamento — pode vir junto ou separado de apoio/extratos). Uma pasta `CONFERIDO (FALTA: apoio, prints)` baixa normalmente; qualquer outro item faltando (procuração, hipossuficiência, sigilo bancário etc.) continua bloqueando o download.

Dentro da pasta do cliente: PDFs na raiz (a minuta oficial `🔵 CONFERIDO ... MINUTA.pdf`, com o nome preservado, é a fonte de verdade para extração de endereço/UF, não mais o DOCX), subpasta `Pasta de Segurança`, subpasta `Assinados gov.br (...)`. O download é **seletivo** (só essas 3 categorias, não a pasta inteira — evita baixar Áudios/Anexos WhatsApp/versões antigas que não são necessários).

**Fonte de verdade da minuta:** quando existem `🔵 CONFERIDO - MINUTA...pdf` e `MINUTA...pdf` na raiz, a azul é sempre a oficial baixada do Drive; a sem marcador é rascunho local obsoleto e deve ser apagada. Nunca renomear a oficial na pasta local nem no Drive. Só no momento do upload se cria uma cópia temporária cujo nome perde `🔵 CONFERIDO -` e fica `MINUTA...pdf`. Essa regra vale para eProc, e-SAJ, PJe e Projudi.

**Ter o PDF na RAIZ é o único requisito (pedido explícito do usuário, 2026-08-08) — não há mais fallback pra 'Pasta de Segurança':** antes, quando nenhum PDF de minuta existia na raiz, `passo6_vetting_e_coleta_dados` (main.py) verificava um DOCX de minuta dentro de `Pasta de Segurança` como alternativa (`verificar_minuta.processar_pasta_cliente`/`encontrar_minuta_inicial`). Essa verificação foi removida — se não há PDF na raiz, o cliente é simplesmente pulado (log de aviso, sem marcar inconsistência) até a minuta ser promovida a PDF na raiz. `verificar_minuta.processar_pasta_cliente` continua existindo no código mas não é mais chamada de lugar nenhum.

**Remoção de pasta local com retentativa (`main._remover_arvore_local`, 2026-08-08):** `shutil.rmtree` sozinho estourou `OSError: [WinError 145] The directory is not empty` ao vivo (indexação do Windows/antivírus/sincronização segurando um arquivo por uma fração de segundo bem na hora da remoção) e derrubou o pipeline inteiro sem tratamento. Corrigido: tenta remover até 3x com pausa crescente, limpando o atributo somente-leitura de qualquer arquivo remanescente entre tentativas, e NUNCA propaga exceção — se falhar as 3 vezes, só loga AVISO e segue (a pasta órfã fica pra próxima execução tentar de novo). Usado nos 4 pontos do arquivo que antes chamavam `shutil.rmtree` direto.

**Filtro anti-duplicata:** pastas com a palavra completa `DISTRIBUÍDO` no nome são excluídas do processamento mesmo que ainda tenham bola azul + `CONFERIDO` (processo externo às vezes cria pasta nova em vez de renomear a antiga). `[REG]` não participa da identidade usada para comparar o cliente local com o Drive.

### GUI e agendamento

`AutomacaoPeticoesGoogleDrive.py` roda via **Agendador de Tarefas do Windows** (`pythonw.exe`, `LogonType Interactive` — só roda com o usuário logado, porque abre navegador). Decisão consciente: **não** usar agente de IA autônomo nem compilar pra EXE — o job é mecânico/determinístico, um agente custaria tokens à toa e seria menos previsível. Log de cada execução em `log.txt` (sempre sobrescrito).

Tela de **Configurações** (painel embutido, não popup, alternável com `pack()`/`pack_forget()`): (1) contato WhatsApp que recebe "processo distribuído" + (na mesma DIV/card, pedido 2026-08-05) contato — nome/telefone, só cadastro por enquanto, sem canal de envio automático ligado ainda — pra "clientes com pendências"; (2) Treeview de Principal/Fallback por UF com botão de troca; (3) lista reordenável da ordem de execução por sistema (PJe/e-SAJ/Projudi/eProc), ou "Nenhuma" pra ordenar só por valor da causa.

**Armadilha do customtkinter (2026-08-05):** `CTkEntry.insert()` desativa o placeholder **incondicionalmente**, mesmo inserindo string vazia (`ctk_entry.py`: `insert()` sempre chama `_deactivate_placeholder()`) — se o código sempre chama `.insert(0, valor)` ao recarregar a tela (mesmo com `valor=""`), o placeholder nunca mais aparece. Corrigido só chamando `.insert()` quando há valor de verdade; `.delete()` sozinho já reativa o placeholder quando o campo fica vazio.

**Botão "Iniciar" vira "\|\| Pausar"/"> Continuar"** enquanto a automação roda (pedido 2026-08-05, ver `controle_execucao.py` na tabela de módulos acima) — clique pausa o mais rápido possível dentro do próximo loop de espera de qualquer automação, escreve "Pausado" no status; clique de novo retoma exatamente de onde parou.

---

## 3. Regras de governança (SEMPRE aplicam, qualquer tribunal/sistema)

Estas são decisões de negócio confirmadas explicitamente pelo usuário/advogados — não são heurísticas técnicas, são regras jurídicas/operacionais que valem em QUALQUER sistema de peticionamento novo que for automatizado.

1. **A automação clica em "Protocolar"/"Assinar" sozinha, sem pausa humana, em TODOS os fluxos treinados hoje: eProc, e-SAJ, Projudi e PJe** (PJe foi o último a virar automático, em 2026-08-07 — antes só e-SAJ/Projudi/eProc). Em qualquer um deles, se algo falhar de verdade (ou, no PJe, se o PIN do certificado não for digitado a tempo), a MessageBox de decisão aparece (Resolver Manualmente/Tentar Novamente/Próximo Cliente/Sair) — mas com sucesso completo (protocolo + WhatsApp + `PROTOCOLADO.txt` confirmados), NENHUM dos quatro pergunta nada, avança sozinho pro próximo cliente da fila. A única pausa manual que resta em qualquer um dos quatro é digitar o PIN na janela nativa do certificado/token/PJe Office (nunca automatizada, ver seção 4). Qualquer NOVO sistema automatizado deve nascer no modo seguro (parar antes de protocolar) até o usuário autorizar explicitamente o contrário, igual já aconteceu com os quatro atuais.
2. **Justiça Gratuita = Sim é universal** pros casos de ludopatia (todo cliente assina "Declaração de Hipossuficiência").
3. **Segredo de Justiça = Sim é universal.** Motivo do sigilo: **nunca adivinhar o inciso legal — ler o texto literal da minuta** (ela já cita o artigo/inciso certo, ex. CPC art. 189 III = dado de saúde/intimidade). O rol de motivos disponíveis **varia por tribunal** (TJBA usa CPC/2015 art.189, 4 incisos incl. "intimidade"; TJPB/TJRN usam a redação antiga CPC/1973 art.155, só 2 opções, sem "intimidade" — sempre selecionar por TEXTO com fallback, nunca por índice fixo).
4. **Tutela de urgência/liminar NÃO é universal** — depende do caso. Aproximação usada na fila automática: inferir `True` se a pasta do cliente tem o marcador `[REG]` (ver regra 5), mas isso é só aproximação — sempre reconferir contra o texto da minuta antes de assinar/protocolar.
5. **Marcador `[REG]` no nome da pasta = bet regulamentada → tentar acordo/conciliação.** Se a tela daquele sistema tiver checkbox "aceita acordo"/"aceita conciliação"/"interesse em conciliar", marcar. **Inverte** a regra padrão (que é RECUSAR conciliação — ex. `chkManifestaDesinteresse334` no eproc-TJSP, "Manifesto que NÃO tenho interesse em conciliar", marcado por padrão pra clientes SEM `[REG]`). Ainda não mapeado em todos os sistemas — mapear ao vivo quando aparecer um caso `[REG]` num sistema novo.
6. **Ao preencher foro/vara/valor/competência: sempre extrair o dado literal já decidido no texto da minuta, nunca recalcular/inferir.** Validado explicitamente com foro Regional vs. Central de SP (uma regra por teto de valor foi testada e REJEITADA porque um caso real contrariou — a advogada já decide considerando fatores que uma regra simples não captura). Esse princípio vale pra qualquer novo TJ/sistema.
7. **Prioridade universal de Assunto: Jogo/Jogo e Aposta PRIMEIRO; Dano material somente como fallback.** Vale para eProc, PJe, e-SAJ e qualquer novo executor de tribunal. Assim que Jogo for incluído e confirmado na tabela/campo real, avançar; não pesquisar nem substituir por Dano material. Se nenhum dos dois existir, parar — nunca escolher “qualquer assunto de Direito Civil”. Incidente que consolidou a regra: eProc-TJRJ encaminhou Dano Material à competência de Família, enquanto Jogo e Aposta seguiu corretamente à Vara Cível.
8. **Nomes de arquivo com parênteses ou outros caracteres especiais quebram o upload em alguns sistemas** (eproc rejeita, "Nome do documento inválido"). Nunca renomear o arquivo original do cliente — criar cópia temporária sanitizada só pro upload.
9. **Ordem de upload dos documentos** (confirmada pelos próprios advogados, não é escolha da IA): Petição Inicial (minuta) sempre primeiro, depois Documentos Pessoais/Comprovantes, Procuração, Declaração de Hipossuficiência, Autorização de Quebra de Sigilo Bancário, por último Extratos Bancários. **Nunca ordem alfabética** (`sorted(os.listdir(...))` é o bug clássico a evitar).
10. **Só “Próximo Cliente” autoriza avançar a fila.** “Resolver Manualmente”, “Voltar para o Robô” e “Tentar Novamente” mantêm o cliente atual e obrigam o observador a reler URL, conteúdo, frames e etapa que existem naquele instante. Nunca repetir cegamente o passo que falhou: o usuário pode ter avançado manualmente para outra aba/etapa enquanto a MessageBox estava aberta.
11. **Cor verde não significa “pulou” nem “formulário preenchido”.** A linha só fica verde depois de protocolo efetivamente confirmado, mensagem de WhatsApp enviada ao BOT e existência de `PROTOCOLADO.txt` na pasta do cliente. “Próximo Cliente” mantém a cor anterior quando esses comprovantes não existem.
12. **Identidade de parte é CPF/CNPJ exato, nunca posição de linha/card.** Antes e depois de editar/incluir autor ou réu, conferir novamente documento e razão social. A regra nasceu de um incidente grave no e-SAJ em que dados de empresas diferentes foram misturados e também é obrigatória no Projudi/PJe/eProc.
13. **O WhatsApp de "Processo distribuído" pós-protocolo é CRÍTICO e NUNCA pode falhar em silêncio, em NENHUM tribunal.** Regra explícita do usuário em 2026-08-07, depois de um caso real (cliente Lilian Vilas Boas Vieira, eproc-TJMG) onde o protocolo aconteceu de verdade mas o Zap não saiu e não havia NENHUM sinal disso — nem exceção, nem linha em `erros_detalhados.log`. Causa raiz: a função de detecção da tela de confirmação exigia um marcador de TEXTO específico ("Processo distribuído" etc.) além do número do processo, e a redação varia por tribunal. Corrigido em `eproc_peticionar._extrair_texto_confirmacao` (reaproveitada pelo e-SAJ) e replicado em `projudi_peticionar.notificar_protocolo_via_whatsapp`: agora só exigem o NÚMERO do processo (regex CNJ) — a detecção de "protocolo aconteceu" já é responsabilidade de quem chama (`clicar_finalizar`/`confirmar_envio_peticao_esaj`/etc.), não desta função. Se mesmo assim a extração falhar, agora dispara um alerta de **Telegram imediato** (`ignorar_toggle=True`) com cliente/motivo/URL, em vez de só logar um AVISO que podia passar despercebido até o resumo final da fila. Qualquer nova função de "detectar protocolo concluído" em qualquer tribunal novo deve seguir o mesmo princípio: nunca travar a detecção num texto exato de UM tribunal, e nunca desistir sem alertar.

---

## 4. Certificado digital e PIN — regras de segurança CRÍTICAS

- Certificado padrão atual: **VITOR ANDRE VIANA**, token **físico** (não mais nuvem, não mais Bruna Alice de Oliveira Torres). PIN: `1234`. O duplicado antigo (emitido por videoconferência/nuvem, validade 22/01/2029, thumbprint `9EF8758F...832C2`) foi **excluído** do repositório `Cert:\CurrentUser\My` do Windows em 2026-08-05 (confirmado com o usuário antes, ação irreversível) — hoje só sobra 1 entrada "VITOR ANDRE VIANA" (presencial, validade 01/08/2027) na lista de certificados.
- **Se a lista de certificados tiver mais de uma entrada com esse nome, usar sempre a ÚLTIMA ocorrência** (é o token físico mais recente; entradas anteriores podem ser certificado antigo/nuvem/inválido) — regra ainda vale como princípio geral (ex.: se a Bruna ou um novo duplicado aparecer), mesmo com só 1 Vitor na lista hoje.
- **PIN NUNCA é lido "adivinhando" pela janela que aparece.** `pin_certificado.observar_e_preencher_pin(pin, ...)` recebe o PIN como parâmetro explícito, resolvido via `pin_certificado.obter_pin_por_certificado(nome_certificado)` contra `credentials/tokens_certificados.json` (dict nome→PIN). O texto que aparece dentro da janela nativa ("Para efetuar logon em 'Certisign'") **não identifica o certificado** — é o nome genérico da certificadora, se repete entre certificados diferentes. **Motivo histórico:** quase bloqueou um certificado real (usuário errou PIN 4x numa janela que era de OUTRO certificado, sobrou 1 tentativa). Se um PIN for digitado errado em qualquer contexto: **parar imediatamente, não tentar de novo sem confirmar o PIN certo com o usuário** — bloqueio de certificado é caro/demorado de resolver.
- **`type_keys()`/`campo.type_keys(pin)` do pywinauto ACRESCENTA, nunca substitui o conteúdo do campo** (confirmado ao vivo 2026-08-06, Projudi/TJPR: o campo "Introduzir PIN" às vezes já vem com um caractere residual, tipo `*`, antes de qualquer preenchimento automático — digitar o PIN por cima resultaria em algo tipo `*1234`, PIN errado, consumindo uma tentativa real do token físico). `observar_e_preencher_pin` agora sempre limpa o campo com `{BACKSPACE 15}` antes de digitar (Ctrl+A não é confiável num campo nativo mascarado, onde não dá pra conferir visualmente o resultado).
- **Diálogo nativo de PIN/seleção de certificado tem 2 variantes distintas de UI**, dependendo do sistema:
  - **e-SAJ / extensão Lacuna Web PKI:** janela top-level de verdade do Windows (`pywinauto Desktop().windows()` pega direto). Título contém "PIN".
  - **eProc e Projudi (certificado TLS nativo do Chromium):** diálogo "Select a certificate for authentication"/"Selecione um certificado" e "Introduzir PIN" são renderizados **dentro** da própria janela do navegador (elemento aninhado `control_type="Window"`, não top-level) — confirmado ao vivo pro Projudi em 2026-08-06 (antes só estava confirmado/documentado pro eProc). `pin_certificado._janelas_candidatas()` (generalizada nessa data) busca as DUAS formas: top-level normal (`Desktop(backend="uia").windows()`) e, pra qualquer janela de classe `Chrome_WidgetWin_1`, também `.descendants(control_type="Window")` dentro dela. **Cuidado de segurança:** a própria janela do navegador NUNCA deve entrar como candidata top-level nessa busca — `descendants()` dela inclui recursivamente os campos do diálogo aninhado lá dentro, então ela "bate" no filtro de PIN por coincidência (contém o campo certo em algum lugar da árvore), mas o código pegaria `edits[0]` (ex.: a barra de endereço), não necessariamente o campo que causou o match — risco real de digitar no campo errado da página.
  - Cada certificado no diálogo "Select a certificate" aparece como um controle `List` **próprio** (não itens dentro de uma lista única), com nome completo tipo `"VITOR ANDRE VIANA, AC OAB G3, VITOR ANDRE VIANA (01/08/2024 ~ 01/08/2027), , 8/1/2024"` — `pin_certificado.selecionar_certificado_nativo` (adicionada 2026-08-06) compara por "nome começa com" (nunca igualdade exata, por causa do sufixo de validade) e pega a ÚLTIMA entrada em caso de duplicata, mesma regra do item acima. **Testada e usada brevemente no Projudi, removida no mesmo dia** a pedido do usuário: o diálogo real demorou mais que a folga dada (15s) pra aparecer — mesmo padrão de "primeira coisa da sessão é lenta" que afeta os diálogos internos do Projudi (ver seção 7.4) — e caiu no fallback manual mesmo assim, sem ganho líquido. `entrar_por_certificado_e_aguardar` no Projudi voltou a ser 100% manual (usuário seleciona certificado e digita PIN); a função em si continua disponível em `pin_certificado.py` se algum dia valer a pena retomar com mais folga de timeout.
  - **PJe Office (assinatura, não login):** janela nativa própria, título "PJe - Informe a senha", mostra `Token:`/`Fabricante:`/`Número de série:` — layout diferente dos outros dois. **Nunca automatizado ainda** — sempre manual até hoje.
- **Clicar o botão de certificado via Selenium TRAVA a thread por até 120s** (o diálogo nativo bloqueia o carregamento da página, e o ChromeDriver espera). Solução: rodar o clique em thread separada (fire-and-forget, sem `.join()`), e resolver o diálogo nativo só com pywinauto, nunca misturando com chamadas Selenium subsequentes na mesma aba até o diálogo ser fechado.
- eproc pode pedir 2FA (app autenticador) **só na primeira vez** naquele navegador/perfil, se marcar "não usar 2FA neste dispositivo" — depois fica confiável. O cache de desbloqueio do token parece ser por navegador/perfil, não global (sempre iniciar o watcher de PIN em thread ANTES de clicar OK no certificado, mesmo que "pareça" já desbloqueado).
- **e-SAJ (`confirmar_envio_peticao_esaj`):** o watcher de PIN antes só cobria o LOGIN — se o token pedisse PIN de novo na hora de ASSINAR/protocolar (clique em "SIM" da confirmação de envio), ninguém preenchia sozinho. Corrigido 2026-08-05: sobe um watcher novo, dedicado, imediatamente antes do clique em "SIM".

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

### 7.1 e-SAJ (Softplan) — um único motor para todos os tribunais

**Regra arquitetural confirmada pelo usuário em 2026-08-04:** e-SAJ é uma
plataforma única. Navegação, leitura do DOM, documentos, Dados para o Processo,
partes e retomada devem usar o mesmo motor em qualquer UF. É proibido criar
fluxos `if TJSP`/`if TJAL` para etapas do formulário. Portais externos podem
exibir telas intermediárias diferentes; elas são tratadas por detecção dos
elementos presentes, nunca pelo nome do tribunal. Comarca/foro e textos dos
combos são dados do processo, não uma automação nova por site.

Usado por: SP (piloto/referência), AC, AL (rito ordinário — eproc ainda não migrou lá), AM, MS.

**Assunto:** tentar nesta ordem em todos os e-SAJ: `Jogos/Sorteios/Promoções comerciais`, `Jogo e Aposta`, `Indenização por Dano Material`, `Dano material`. As duas primeiras são a prioridade Jogo; as duas últimas são fallback material. `Indenização por Dano Moral` foi removido da automação.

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
| Documento Pessoal | Documentos Pessoais |
| Extratos Bancários | Documentos Pessoais |
| Prints das Plataformas | Documentação |
| Comprovante de Residência | Comprovante de Residência; se a primeira busca não encontrar, Documentos Pessoais |

Se aparecer nome de arquivo fora desses 6 padrões: **não adivinhar, perguntar**.

**Ordem de upload:** minuta → Documentos Pessoais e Comprovantes → Procuração → Declaração de Hipossuficiência → Autorização de Quebra de Sigilo Bancário → Extratos Bancários (mesma regra da Governança #9 — o e-SAJ tinha o mesmo bug de ordem alfabética, corrigido).

**"Adicionar parte":** o motor deve observar o formulário que apareceu após o clique e continuar pelos elementos presentes, sem selecionar uma implementação pela UF.

#### 7.1.1 Exemplo de portal intermediário antes do mesmo e-SAJ (TJAL)

Confirmado por pesquisa web + navegação manual do usuário: **eproc-TJAL ainda não migrou a competência Cível ordinária pra Maceió** (só Juizados Especiais migraram) — usar **e-SAJ diretamente** pra casos de rito ordinário em Maceió/AL (`tj_catalog.json` já reflete isso: `"sistema": "e-SAJ"`, `"sistema_fallback": "eproc"`).

**Navegação até a tela real do e-SAJ é DIFERENTE do TJSP** (TJAL tem um portal novo por cima do e-SAJ clássico) — passo a passo confirmado pelo usuário ao vivo:
1. Depois do certificado, aparece tela de confirmação de dados (CNA) — clicar botão OK, `id="confirmarDados"`.
2. Aparece painel "Peticionamento Eletrônico" (`div.text-xs.text-neutral-400`) — clicar.
3. Aparece painel "Peticionamento Eletrônico de 1º grau" (mesma classe CSS) — clicar.
4. Aparece card "Peticionamento Eletrônico de 1º grau" NOVAMENTE (`h3.card-title`) — clicar de novo.
5. Só então chega na tela real do e-SAJ (igual ao TJSP).

Implementado em `tj_browser.criar_peticao_inicial_1_grau`: tenta primeiro o dropdown direto do TJSP (timeout curto, 6s), se não aparecer cai no fluxo de 3 cliques do TJAL. Novos helpers: `_confirmar_dados_cna_se_aparecer`, `_clicar_por_texto` (clica pelo TEXTO exato porque a mesma classe CSS se repete em vários níveis de menu/card).

Depois dessas telas intermediárias, o formulário é tratado pelo mesmo motor e-SAJ. Qualquer variante observada depois de um clique deve ser reconhecida pelo conteúdo do DOM e não pela UF.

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

**Barreira de competência/localidade (incidente real TJRJ, 2026-08-04):** Samuel Werick de Azevedo foi distribuído indevidamente à 1ª Vara de Família de Resende. O log antigo registrava somente `value=399`, portanto não preservou o rótulo da opção e não permite distinguir retrospectivamente se o robô selecionou uma Localidade de Família ou se o distribuidor do TJRJ a atribuiu depois. A causa de software comprovada é que o algoritmo pegava a primeira opção contendo `Resende` e não filtrava `FAMÍLIA`. Agora toda Localidade especializada (Família, Criminal, Juizado, Órfãos/Sucessões, Infância/Juventude, Fazenda, Empresarial etc.) é excluída; a cidade prefere correspondência genérica exata (`Resende`/`Vara de Resende`), ambiguidades bloqueiam o fluxo, o texto completo escolhido é relido e registrado, e uma segunda barreira imediatamente antes de `Finalizar` impede protocolo sem a auditoria da etapa 1.

**Etapa 2/5 Assuntos:** ordem obrigatória `Jogo` → `Dano material`; nunca mais há terceiro fallback genérico em `Direito Civil`. Busca por texto (`#txtFiltroPesquisa` + `#btnFiltrar`) numa TreeView jstree. **Clicar sempre no ícone de "Incluir assunto" ao lado do nó** (`<img onclick="incluirAssunto('<codigo>')">`), nunca no texto do nó. Só avançar depois que o código incluído aparecer na tabela de assuntos e a Competência selecionada for explicitamente Civil/Cível; Família, Órfãos/Sucessões, Infância e Juizado bloqueiam o fluxo.

**Etapas 3/4 Partes/Réus:** `#selTipoPessoa` + `#txtCpfCnpj` + `#btnConsultar` → tabela de resultado com `#selPrincipal0` (Sim) + `#btnIncluir`. Endereço: `selTipoEnd`/`txtCep`/`txtEndLog`/`txtEndNum`/`txtEndComp`/`txtBairro`/`selPais`/`selUf`/`selLocalidade`/`btnIncEnd` (ids **fixos e simples**, mesmos em Pessoa Física e Jurídica). **`selLocalidade` (Cidade) é cascata — só popula depois de `selUf` ser definido primeiro**, espera 1.5s, `is_displayed()` pode retornar `False` mesmo funcionando (não confiar nesse atributo aqui). Se `buscarCEP()` não resolver (CEP rural/pequeno), preencher Logradouro/Bairro manualmente a partir do texto da minuta (campo `logradouro` existe em `extrair_dados_reus`/`extrair_endereco_e_uf_de_texto`).

**Alert nativo "CPF inválido." mesmo com dígitos verificadores matematicamente corretos (confirmado ao vivo 2026-08-08, cliente Fabricio Schmidt da Silva, eproc-TJSC):** bug/particularidade do próprio site, não erro de digitação — a consulta por CPF nesse caso NUNCA funciona. Orientação explícita do usuário: marcar o checkbox **"Sem CPF"** (achado pelo texto do `<label>`, sem id fixo confirmado) e pesquisar pelo **NOME** no campo "Pesquisar pelo nome" em vez do documento — `eproc_peticionar._consultar_parte_sem_cpf`. A pessoa provavelmente ainda não está cadastrada (a consulta normal só funciona por CPF/CNPJ), cai na tela de Cadastro normalmente, mas SEM o CPF ter sido usado na busca — loga AVISO explícito pra conferir manualmente depois se o CPF real precisa ser associado à parte. O flag `usar_sem_cpf` persiste pelo resto da chamada, porque depois de salvar o cadastro o eproc volta pra tela de busca e reconsulta automaticamente — reconsultar por CPF aí bateria no MESMO alerta de novo, então repete a busca por nome em vez de CPF.

**Campo Número do endereço é obrigatório E só aceita dígitos (confirmado ao vivo 2026-08-07, cliente Lilian Vilas Boas Vieira, endereço rural "área rural do Município de Andradas" sem número):** deixar `txtEndNum` vazio dispara o alert nativo "Informe o número do endereço."; preencher com `"S/N"` (a convenção normal de endereço sem numeração) é REJEITADO com outro alert nativo "Campo Número permite apenas números." A correção usa `"0"` como valor pra quando a minuta não trouxer número — é o único valor que passa nas duas validações.

**Campo Nome (civil) do Autor pode ficar vazio mesmo com a integração automática por CPF (confirmado ao vivo 2026-08-07, mesma cliente Lilian, CPF novo no eproc):** o código sempre presumiu que Nome/Sexo/Estado Civil/etc. vinham pré-preenchidos pela integração — quando não vêm, o `Salvar` da tela de Cadastro de Pessoa Física entra em loop infinito com o alert "Informe o Nome." repetido, sem nunca progredir. Corrigido: `orquestrador_eproc.processar_um_cliente_eproc` agora faz `dados.setdefault("nome_autor", nome_cliente)` (só existia antes no fluxo e-SAJ) e `_preencher_cadastro_pessoa_fisica` preenche o campo Nome (id `txtNome`, com fallback por `<label>Nome:</label>`) quando estiver vazio.

**Erro nativo do backend "A combinação entre LOCALIDADE, CLASSE, ASSUNTO e COMPETÊNCIA não pode resultar em mais do que uma ocorrência" — CAUSA RAIZ REAL confirmada ao vivo 2026-08-08 (cliente Fabricio Schmidt da Silva — [REG], eproc-TJSC):** o texto do erro sugere ambiguidade de Competência, mas a causa raiz real descoberta foi **duplicidade do ASSUNTO**, não da Competência. Esse erro pode não aparecer logo ao clicar "Próxima" na etapa 2 — pode só surgir depois, na 1ª consulta de CPF do Autor na etapa 3 (validação "preguiçosa"/lazy do backend). Uma primeira tentativa de correção (2026-08-07) tratou isso como ambiguidade de Competência de verdade: `preencher_etapa2` monta uma lista de Competências cíveis candidatas e, ao detectar o erro, usava `driver.back()` pra voltar à etapa 2/5 e tentar outra Competência. **Isso causou um bug pior**: `driver.back()` às vezes serve uma cópia em cache da etapa 2 que NÃO reflete o Assunto já incluído no servidor — `preencher_etapa2` então não reconhecia o Assunto como já incluído e o reincluía de NOVO, criando uma SEGUNDA entrada "Jogo e aposta" duplicada no lado do SERVIDOR (invisível no HTML renderizado). Com o Assunto duplicado, **qualquer** Competência escolhida depois falha identicamente (confirmado ao vivo: as duas únicas opções do TJSC pra esse Assunto/Localidade falharam igual) — o usuário só resolveu manualmente ao navegar pelo LINK do breadcrumb "Assuntos" (não `back()` do navegador) e clicar Próxima direto, sem reincluir nada.

Correção definitiva: `eproc_peticionar.voltar_para_etapa2_via_link(driver)` clica no link real do breadcrumb "Assuntos" (navegação de verdade, reflete o estado real do servidor) em vez de `driver.back()`, usado nos dois pontos de recuperação em `orquestrador_eproc.py` (recuperação automática e "Tentar Novamente" manual). `preencher_etapa2` também ganhou uma checagem de idempotência pro Assunto (guarda o código realmente incluído em `driver._vitorbot_assunto_codigo_incluido` — **nunca** a constante `CODIGO_ASSUNTO`, que é sempre `None` pro assunto "Jogo": código real varia por árvore/tribunal; um bug real fez `None in texto` levantar `TypeError` e quebrar a etapa 2 inteira antes até de buscar o assunto) e pra Competência (`driver._vitorbot_competencia_valor_usada`, com `competencias_excluidas` pra nunca repetir uma Competência já marcada como falha — mecanismo mantido como rede de segurança extra, mesmo a causa raiz real sendo o Assunto). O combo `selNumCodCompetencia` também ganhou retry de 3x (AJAX pode demorar mais que 10s a aparecer depois da confirmação do Assunto).

**Etapa 5/5 Documentos:** checkboxes `#chkCautAntecTutela`/`#chkJuizoDigital`/`#chkManifestaDesinteresse334` (recusa conciliação — inverter se `[REG]`, ver Governança #5). Tipo de documento via `#txtTipo_N` + link "Listar todos" (`#lblListarTipo_N`) — **sempre filtrar por `is_displayed()`** (listas antigas ficam escondidas no DOM, não removidas). Comparar texto sem acento. A barra fixa `#navbar-accessibility` pode interceptar o clique quando o WebDriver leva o campo para o topo (`y≈15`): centralizar com `scrollIntoView({block:'center'})`, focar via JavaScript e digitar sem `campo.click()` nativo. Para comprovante, pesquisar somente **"Comprovante de"** e aceitar o resultado real **COMPROVANTE DE RESIDÊNCIA** ou **COMPROVANTE DE ENDEREÇO**, confirmando o valor aplicado antes de avançar.

**Fallback universal de Tipo:** se o arquivo não tiver mapeamento ou o Tipo específico não existir/não confirmar no catálogo local, pesquisar apenas **`OUTROS`**. Preferir a opção exata `OUTROS` (TJRJ) e aceitar `OUTROS DOCUMENTOS` (TJSP). Depois localizar o campo de Observação dentro do `fieldset` do próprio documento e preenchê-lo com o nome do arquivo sem a extensão; nunca usar um campo global ou de outro card.

| Arquivo padrão | Tipo no eproc-TJSP |
|---|---|
| MINUTA INICIAL | PETIÇÃO INICIAL |
| Procuração | PROCURAÇÃO |
| Declaração de Hipossuficiência | DECLARAÇÃO DE HIPOSSUFICIÊNCIA/POBREZA |
| Extratos Bancários | Extrato Bancário |
| Comprovante de Residência/Endereço | COMPROVANTE DE RESIDÊNCIA ou COMPROVANTE DE ENDEREÇO |
| Documentos Pessoais e Comprovantes | COMPROVANTES |
| Autorização de Quebra de Sigilo Bancário | DECLARAÇÃO |

Botão final é **"Confirmar seleção de documentos"** (não protocola/finaliza ainda — "Finalizar" é botão separado, nunca clicado sozinho pela automação).

**TJPR: Área Cível NUNCA populou em nenhuma comarca testada** (só Juizado Especial/Fazenda Pública migraram) — usar Projudi (fallback) pra TJPR até o TJPR completar a migração.

### 7.3 PJe (CNJ, usado por ~17 estados + DF) — TJBA piloto, depois TJPB/TJRN

Wizard de **6 abas clicáveis em qualquer ordem** (RichFaces `rich:tabPanel`, diferente do eproc que é sequencial): DADOS INICIAIS, ASSUNTOS, PARTES, CARACTERÍSTICAS, INCLUIR PETIÇÕES E DOCUMENTOS, PROTOCOLAR INICIAL. `Processo/cadastrar.seam?newInstance=true` abre em nova aba.

**Entrada específica observada no PJe-TJMA:** depois do certificado pode aparecer `Quadro de avisos`. Fechar o aviso “Certificado próximo de expirar” pelo elemento `.icon-fechar`; em seguida clicar no `<input type="submit" value="Painel do usuário">` (o `name="j_id..."` é dinâmico e não deve ser fixado). No Painel do Advogado, `NOVO PROCESSO` é `td#tabNovoProcesso_lbl`. Antes de cada tentativa, detectar se a tela ainda é aviso, painel ou cadastro; se o usuário clicou manualmente e avançou, não continuar procurando o botão da tela anterior. Davinópolis/MA foi atendida pela jurisdição/comarca de Imperatriz no caso mapeado.

**DADOS INICIAIS:** Matéria (`select[id$=':areaDireitoCombo']`, "DIREITO CIVIL > RESPONSABILIDADE CIVIL" pro padrão ludopatia — decisão jurídica confirmada, não adivinhar), Jurisdição (`select[id$=':jurisdicaoCombo']`, comarca da minuta — **usar tabela oficial de município→comarca quando a cidade crua não bater**, ver `comarcas_pje/<UF>.json`, só BA tem hoje, 418 municípios), Classe (`select[id$=':classeJudicialCombo']`, "PROCEDIMENTO COMUM CÍVEL"). Botão `processoTrfForm:incluiProcessoButton`.

**ASSUNTOS:** mesma armadilha de árvore do eproc (só folhas são inclúiveis). Tabela de resultado **precisa de escopo por id** (`#r_processoAssuntoListList tbody tr.rich-table-row`) — seletor genérico `table tbody tr` bate em modais escondidos irrelevantes primeiro. Ordem: `Jogo e aposta`, depois `Jogo`; apenas se ambos falharem, `Dano material`. A linha precisa conter JOGO/APOSTA nas duas primeiras buscas ou DANO MATERIAL no fallback, e a inclusão precisa aparecer na tabela de associados antes de abrir PARTES.

**PARTES:** botões `addParteA`/`addRepresentanteA`/`addParteP`/`addRepresentanteP`/`addParticipanteP` (ids fixos e previsíveis) abrem modal "Associar parte ao processo" em 2 passos: Tipo de Vinculação (AUTOR/REU) → Pré-cadastro (CPF/CNPJ + Pesquisar, integração automática de nome). **Digitar CPF/CNPJ/CEP devagar** (bug de máscara confirmado 2x). Sub-abas do 2º passo por id `formInserirParteProcesso:<campo>_lbl`. Endereço por CEP usa RichFaces Suggestion — **tem que CLICAR na sugestão**, TAB não funciona aqui (diferente do e-SAJ). Botão final **"Vincular parte ao processo"** (`btnInserirParteProcesso`) é o que efetivamente grava — **sempre conferir visualmente que a parte apareceu na tela principal antes de protocolar** (bug real: autor sumiu do Polo Ativo porque uma exceção interrompeu o fluxo antes desse clique).

**CARACTERÍSTICAS:** Justiça Gratuita=Sim sempre. Juízo 100% digital=**Não por padrão** (marcar Sim abre modal bloqueante exigindo e-mail/telefone de todas as partes, que não coletamos da minuta — confirmado que essa exigência parece ser específica do TJBA, não universal, mas manter Não até confirmar caso a caso). Segredo de Justiça com Motivo — texto com fallback, varia por tribunal (Governança #3). Campo "Juízo 100% digital" no TJPB aparece em outro lugar (aba PROTOCOLAR INICIAL, não Características).

**INCLUIR PETIÇÕES E DOCUMENTOS:** tipo de documento é lista de ~50 peças processuais (não fixa entre carregamentos — sempre reconferir ao vivo). Mapeamento confirmado: Procuração→Procuração, Documento Pessoal→Documento de Identificação, Comprovante de Residência/Extratos/Prints→Documento de Comprovação, Declaração de Hipossuficiência/Autorização Sigilo→Outros documentos. **BUG GRAVE: corrida de AJAX corrompe o ViewState** se ações forem disparadas rápido demais em sequência (select→checkbox→select→checkbox intercalado) — processar TODOS os selects primeiro, um de cada vez com espera real, SÓ DEPOIS todos os checkboxes. **"Mistério" resolvido:** não era bug de código — era a AUSÊNCIA de pausas humanas naturais entre abas do wizard. Uma sequência rápida e ininterrupta ao longo de 5-6 abas deixa o servidor do PJe-TJBA instável mesmo com todos os `WebDriverWait` pontuais corretos. Considerar pausa deliberada (20-30s) entre CARACTERÍSTICAS e DOCUMENTOS se isso for rodar sem humano por perto.

**Assinatura via PJe Office:** app desktop separado, precisa estar ABERTO antes de clicar "Assinar documento(s)" (`btn-assinador`). O CLIQUE em si é automatizado; o PIN na janela nativa "PJe - Informe a senha" continua manual (nunca mapeada em pywinauto, layout diferente do e-SAJ/eproc/Projudi — ver seção 4). `pje_peticionar.documentos_ja_assinados(driver)` detecta a mensagem "Documento(s) assinado(s) com sucesso." e `aguardar_documentos_assinados(driver, timeout=180)` espera até 3 minutos SEM mostrar MessageBox (o usuário digita o PIN nesse intervalo) — só estourando esse timeout é que a MessageBox aparece como rede de segurança.

**BUG REAL corrigido em 2026-08-07 (cliente Ramilton Martins Baião, PJe-TJBA):** antes, a MessageBox de decisão aparecia LOGO APÓS o clique em "Assinar Documentos" (junto com a janela nativa de PIN ainda aberta — parecia uma pane do sistema), e clicar "Tentar Novamente" nela enquanto o PIN ainda estava sendo digitado fazia a retomada RECLASSIFICAR os anexos do zero (perdendo os checkboxes "Sigiloso" — a reclassificação recarrega a aba). Corrigido: a retomada agora checa `documentos_ja_assinados` ANTES de tocar em qualquer anexo; se já assinado, só avança pra aba de protocolo.

**PROTOCOLAR INICIAL — protocolo automático desde 2026-08-07 (pedido explícito do usuário):** assim que a assinatura é confirmada, a automação clica sozinha na aba "PROTOCOLAR INICIAL", resolve o conflito de competência (`<select>` sem id fixo conhecido, opções tipo Cível/Relações de Consumo/Plantão Unificado) escolhendo **sempre "Cível"** (decisão de negócio fixada, mesma regra do eproc — nunca Juizado Especial/vara especializada) via `pje_peticionar.resolver_conflito_competencia`, e clica no botão `formBotoesAcao:btnProtocolar` via `pje_peticionar.protocolar_e_confirmar` — ação irreversível, sem MessageBox nenhuma. Confirmado ao vivo: o PJe-TJBA abriu uma **aba/janela NOVA** do navegador com o texto "Processo distribuído com o número `<CNJ>` para o órgão `<vara>`." — `protocolar_e_confirmar` procura essa confirmação em QUALQUER aba/janela aberta desde o clique (não só a atual) e é IDEMPOTENTE (numa retomada, se a tela já mostrar a confirmação de um protocolo anterior, só extrai sem clicar de novo — nunca protocola duas vezes).

**Notificação WhatsApp automática (`pje_peticionar.notificar_protocolo_via_whatsapp`, 2026-08-07):** mesmo padrão de `eproc_peticionar`/`projudi_peticionar` (mensagem sempre logada primeiro, 3 tentativas de WhatsApp, fallback Telegram). `orquestrador_eproc._concluir_pje_com_sucesso` manda o Zap e cria `PROTOCOLADO.txt` assim que `protocolar_e_confirmar` retorna sucesso — com isso confirmado, `abrir_outros_tribunais` avança sozinho pro próximo cliente (fecha a aba, sem perguntar), igual e-SAJ/Projudi. Processo real testado nesse fluxo: Ramilton Martins Baião, TJBA, 8000661-41.2026.8.05.0089 (V Vara Cível/Criminal de Guaratinga).

**Padrão de clique em abas RichFaces (`_clicar_aba_processo`):** o texto visível fica num `<span>` aninhado (não texto direto do `<a>`) e o `onclick` real fica num ancestral `<table onclick=...>` bem acima do label — clicar sempre no elemento com o handler (`.closest('[onclick]')` via JS), nunca no label/ancestral sem handler, e **confirmar** que funcionou verificando se a classe deixou de conter `"inactive"` (rebuscar sempre do zero via JS, o elemento fica `stale` após o clique).

**Processos reais protocolados via esse fluxo:** Gilson Coelho Nery dos Santos (TJBA, 8006531-08.2026.8.05.0141), Valnei Silva Santa Barbara (TJBA, 8001883-90.2026.8.05.0106), Izaque Ferreira Costa Dohler (TJPB, 0800750-50.2026.8.15.0911, 15 réus), Ramilton Martins Baião (TJBA, 8000661-41.2026.8.05.0089 — primeiro protocolo 100% automático via `protocolar_e_confirmar`, 2026-08-07). Severino Francisco dos Santos Júnior (TJRN, idProcesso=4387549) ficou pronto pra assinar/protocolar.

**Despacho no orquestrador:** `sistema == "pje"` roda pra QUALQUER UF (não só BA) — a aposta arquitetural é que texto-normalizado (não value) generaliza; pior caso de falha é cair no mesmo comportamento seguro de sempre (log de aviso + página aberta pra conclusão manual, nunca protocolo indevido).

Template da mensagem de protocolo (mesmo formato usado por `eproc_peticionar`/`pje_peticionar`/`projudi_peticionar`, cada um com sua própria implementação de `notificar_protocolo_via_whatsapp` — ainda não extraída pra um módulo neutro compartilhado):
```
Processo distribuído
<nome_cliente>
Processo número: <numero_processo>
<juizo/órgão julgador>
Cpf <cpf_digitos>, Valor da causa: R$ <valor_causa>
```
Número atual do bot: `+55 11 93800-2251` (Fernando Camargo — o número antigo `+55 11 97852-2651` foi banido pela Meta). Configurável em `credentials/configuracoes.json` via a tela de Configurações, não mais constante fixa no código.

### 7.4 Projudi-TJPR — mapeado ponta a ponta até o protocolo (etapas 1–9)

Mapeamento ao vivo iniciado em 05/08/2026 no perfil do cliente Rafaele. O executor fica em `projudi_peticionar.py` e é despachado por `orquestrador_eproc.py`. Ele é **state-aware**: antes de cada ação volta à raiz e entra em `frame#mainFrame` → `iframe[name='userMainFrame']`, classifica a etapa atual pela `.currentStep` e nunca presume que ainda está na tela anterior.

**Login:** assim que abrir a página pública, o robô entra no `mainFrame`, localiza diretamente `span.tipoAcesso` cujo texto exato é `Certificado Digital` e clica no primeiro ancestral com `onclick` (o `<li class="certificado">`). Não usar simplesmente o primeiro `.tipoAcesso`: a página possui três e o primeiro é `Magistrados, Servidores`. O clique tem três tentativas e relê todos os frames. Depois espera sem timeout o usuário concluir token/PIN/assinador. Só libera o preenchimento quando detectar `userMainFrame` e a Mesa do Advogado (ou uma etapa já aberta). O Projudi usa páginas antigas com `frameset`; procurar apenas `iframe` na raiz dá falso negativo. O conteúdo autenticado está em `mainFrame/userMainFrame`.

**Abertura:** no painel autenticado, reconhecer a Mesa também pela URL interna `mesaAdvogado`, mesmo que o submenu oculto não apareça em `body.text`. O robô procura a barra nos contextos raiz, `topFrame`, `mainFrame` e `mainFrame/userMainFrame`, e clica sozinho em `Ações 1º Grau` → `Cadastrar Nova Ação` (aceitando também o rótulo `Novo Processo`). O cadastro possui nove etapas sequenciais:

1. Informações Iniciais
2. Tramitação do Processo
3. Informações Processuais
4. Partes do Processo
5. Representantes
6. Advogados
7. Informações Adicionais
8. Juntada de Documentos
9. Características do Processo

Todas as 9 etapas estão automatizadas/validadas (mapeamento ao vivo concluído em 06/08/2026, protocolo real do cliente Rafaele, número `181160656320260806222715`). **Ligada ao orquestrador no mesmo dia** (pedido explícito do usuário, depois de ver o Projudi parar sozinho na etapa 4 pro cliente Guido Ricardo Moro dos Santos): os 3 pontos de `orquestrador_eproc.py` que chamavam só `preencher_ate_final_da_etapa_4` agora chamam `continuar_ate_protocolo` em seguida — Projudi protocola sozinho até o fim (etapas 5–9 + notificação de WhatsApp), igual ao e-SAJ (governança mudou: antes só e-SAJ protocolava sozinho). Continua parando pro PIN nativo do token na assinatura de documentos (etapa 8, ver `_aguardar_assinatura_pin`) — usuário precisa estar por perto nesse ponto de qualquer forma. Em todos os casos, uma MessageBox ainda bloqueia o avanço pro próximo cliente até "Próximo Cliente" explícito.

**Etapa 5 (Representantes) e 6 (Advogados):** ambas dispensáveis — o próprio Projudi avisa "não é uma informação obrigatória" (nenhuma parte do escritório é incapaz/menor) e já vincula sozinho o advogado logado (certificado de Vitor André Viana) como procurador do autor assim que a etapa 6 abre. `pular_representantes`/`pular_advogados` só clicam `#nextButton`.

**Etapa 7 (Informações Adicionais):** único campo obrigatório é "Valor da Causa" (`#valorAcao`), com máscara JS própria (`onkeyup="formataValor(this)"`) que só aceita dígitos e formata sozinha (`330000` → `330.000,00`) — preenchida digitando só os dígitos um a um, mesmo padrão já usado no PJe (`_digitar_valor_mascarado`).

**Etapa 8 (Juntada de Documentos):** clicar `#addButton` abre o diálogo "Inserir Arquivo" com `input#conteudo[type=file][multiple]` — aceita vários caminhos de uma vez via `send_keys` separados por `\n`. Cada arquivo vira uma linha com seu próprio `<select name="tipos" id="tipoN">`; o Projudi tenta **auto-classificar pelo nome do arquivo** (confirmado: acerta sozinho Procuração, Comprovante de Residência, Declaração de Hipossuficiência, Laudo Médico Oficial e Petição Inicial mesmo com prefixo emoji/CONFERIDO no nome). A lista fixa do Projudi tem só 30 categorias (bem menor que o e-SAJ) e não tem opção própria pra "Documentos Pessoais", "Extratos Bancários/Autorização de Quebra de Sigilo Bancário" nem "Prints das Plataformas" — mapeamento fixo `CLASSIFICACAO_DOCUMENTOS_PROJUDI` em `projudi_peticionar.py`, **confirmado pelo usuário em 06/08/2026**: Documentos Pessoais→`CPF`, Extratos Bancários/Autorização de Sigilo→`Comprovante de Pagamento`, Prints das Plataformas→`Outros` (com descrição livre no campo `#descricoesN`, que só aparece via AJAX depois do select mudar pra "Outros"). Depois de classificar tudo, `#assinarButton` ("Assinar Arquivos") assina os PDFs com o certificado já autenticado na sessão **sem pedir PIN de novo** e troca pra `#closeButton` ("Confirmar Inclusão"), que junta os documentos ao processo.

**Etapa 9 (Características, última etapa):** único campo é o rádio obrigatório "Pedido de Urgência" (`#pedidoUrgenciaSim`/`#pedidoUrgenciaNao` — tutela/liminar/arresto). Decidido pela extração literal `extrair_endereco.extrair_pedido_urgencia` (procura a palavra "liminar" no texto inteiro da minuta) em vez da aproximação usada no PJe (marcador `[REG]` na pasta) — os casos de ludopatia do escritório costumam pedir liminarmente bloqueio SISBAJUD e autoexclusão centralizada mesmo sem ser `[REG]`. O botão `#saveButton` ("Salvar") desta etapa **é o que efetivamente protocola o processo** — confirmado ao vivo pela tela de confirmação com número de protocolo exibido depois do clique.

**Notificação de WhatsApp (`projudi_peticionar.notificar_protocolo_via_whatsapp`, 2026-08-06):** mesmo papel de `eproc_peticionar.notificar_protocolo_via_whatsapp`, mas o Projudi **não gera o número único do processo (CNJ) no momento do protocolo** — só depois da distribuição assíncrona ("Número único será gerado no momento da distribuição do processo", texto literal visto ao vivo). Por isso a mensagem usa "Protocolo da petição: `<numero>`" (extraído de `#includeContent` por regex) em vez de "Processo número", pra não fingir que já existe número de processo distribuído. Testada ao vivo com sucesso (cliente Rafaele, contato "Torres e Viana BOT 2").

**LACUNA CONHECIDA — Segredo de Justiça não encontrado no fluxo do advogado (2026-08-06):** mapeamento ao vivo completo (etapas 1–9 + tela de confirmação + tela do processo já protocolado, abas "Informações Gerais"/"Informações Adicionais") não encontrou NENHUM checkbox editável de Segredo de Justiça — nem solto na página, nem por documento no diálogo de upload (etapa 8, que só tem 4 colunas: Nome/Tipo do Arquivo/Tamanho/Assinado). A tela final mostra "Juízo Segredo de Justiça: Não" e a tela do processo mostra "Nível de Sigilo: Público", ambos **somente leitura**. Existem campos ocultos no HTML que sugerem o conceito existe internamente (`input hidden name="segredoJustica" value="false"` na etapa 7; `input hidden id="idNivelSigilo"` no diálogo de upload da etapa 8), mas sem controle visível pra marcar. Decisão do usuário: deixar como está por enquanto (processo da Rafaele ficou público) — no próximo cliente Projudi, PARAR antes de clicar `#saveButton` na etapa 9 pra investigar ao vivo com o usuário onde esse controle pode estar (petição separada de sigilo? tela/menu que ainda não foi visitado?). `preencher_caracteristicas_e_protocolar`/`continuar_ate_protocolo` ainda NÃO marcam Segredo de Justiça em lugar nenhum. **ATENÇÃO (06/08/2026, depois de `continuar_ate_protocolo` ter sido ligada ao orquestrador):** como o Projudi agora protocola SOZINHO pra todo cliente, essa lacuna passa a valer automaticamente pra todo processo novo (não só Rafaele) até ser resolvida — todo processo Projudi sai público por padrão.

**Etapa 1:** processo dependente=`Não`; selecionar comarca por texto exato e aguardar o AJAX recriar/popular `#codAreaDeVaras`. Para Rafaele: `Maringá` + `Vara Cível de Maringá`. Existe trava absoluta que rejeita qualquer opção contendo `Família`, mesmo que o site a sugira.

**Etapa 2:** Juízo 100% Digital=`Não` quando telefone não estiver disponível nos documentos; preencher a justificativa literal de ausência de telefone. Nunca marcar `Sim` inventando contato.

**Etapa 3:** Processo de Execução=`Não`; Classe Processual exata `7 - Procedimento Comum Cível`; Assunto Principal exato `9605 - Jogo e Aposta`. Mantém a regra universal Jogo primeiro e Dano Material somente como fallback.

**Etapa 4 — ciclo de cada parte:** tela `Partes do Processo` → `#addButton` → selecionar `Autor (Polo Ativo)` ou `Réu (Polo Passivo)` em `#tipoParte` → lupa `title='Seleção de Parte'` → diálogo → `Pessoa Física/Jurídica` (`#filtroIdTipoParte0`) → CPF/CNPJ sem máscara em `#filtroCpfCnpj` → `#searchButton` → localizar resultado pelo documento exato em `input[name='codParte']` → `#selectButton` → tela `Confirmação da Parte` → confirmar → tela de endereços → confirmar endereço → voltar ao Cadastro de Parte → Salvar (`#nextButton`) → aguardar e validar que o mesmo documento apareceu novamente na tabela da etapa 4. Nunca identificar resultado pela ordem da linha.

**Endereço de parte:** com várias linhas, comparar o núcleo do logradouro da minuta com o texto de cada `<tr>` (`Rua Júlia Wanderley` também casa com `Júlia Wanderley`). Número e CEP servem para desempatar ruas repetidas. Só trocar o rádio quando restar exatamente uma correspondência; os nomes observados são `idSelEndereco` e `rdButton`. Se houver uma única linha já marcada, apenas confirmar. Se a tabela estiver ausente/vazia, `Confirmar Seleção` pode remover/recriar o iframe e abrir automaticamente outra DIV com o título `Endereço -`; isso é uma nova etapa (`cadastro_endereco`), não o retorno à ficha da parte. Aguardar obrigatoriamente `input[name="enderecoForm.filtroCep"]` (os controles do Projudi legado podem ter apenas `name`, sem `id`), preencher o CEP sem máscara e clicar em `Pesquisar`. Depois repor os campos da minuta, salvar a DIV e só então salvar a parte. Com várias linhas sem correspondência única, parar — nunca escolher o endereço principal ou a primeira linha arbitrariamente.

Se a parte não existir, o módulo pode cadastrar PJ nova por CNPJ/razão social e criar endereço com dados da minuta. CEP é digitado com oito dígitos; se não resolver, tentar `xxxxx000`. Depois do AJAX, repor logradouro, número, complemento e bairro da minuta. Se a DIV permanecer aberta com erro obrigatório, reler e repor os campos até três vezes. Se o Projudi informar que já existe endereço similar porém inativo, parar para reativação manual; não escolher endereço diferente.

**Integridade dos 15 réus de Rafaele:** `extrair_cnpjs_reus` usa somente o primeiro CNPJ de cada bloco numerado `Nº RÉU`; CNPJs de filiais, empresas relacionadas ou inclusão futura citados no meio do texto não viram partes. O executor pula CPF/CNPJ que já esteja confirmado na tabela, permitindo retomar depois de intervenção manual sem duplicar. Ao terminar, exige os 15 CNPJs presentes e permanece na etapa 4.

**Resolvido automaticamente (2026-08-06) o bloqueio "endereço similar/inativo"** que antes exigia reativação manual (ex.: OMS TECNOLOGIA `46.558.143/0001-14`): quando o Projudi acusa "já existe um endereço similar", `_resolver_endereco_similar_inativo` clica em "Lista de Endereços" (mesmo botão `selectButton`, que troca de rótulo pra "Lista de Endereços" nessa tela de erro específica) e `_procurar_endereco_em_todas_paginas` procura o endereço exato da minuta em **todas as páginas** da listagem geral da parte (paginação de 5 em 5 — confirmado ao vivo: o endereço certo da OMS só aparecia na página 2 de 2; sem paginar, o código concluiria "não encontrado" e criaria um endereço duplicado à toa). Se achar, seleciona e confirma; só se não achar em NENHUMA página é que clica "Novo Endereço" (`editButton`) e cadastra do zero com os dados da minuta.

**Tabela de endereços genuinamente vazia (0 registros, ex.: FIVE-TECH GAMES LTDA, 2026-08-06):** antes o código clicava "Confirmar Seleção" sem nada selecionado, esperando que o Projudi abrisse o cadastro automaticamente — às vezes isso só reexibe a mesma lista vazia com erro "Endereço é uma informação obrigatória!", travando até estourar o timeout. Corrigido: quando a tabela vem vazia, vai direto no botão "Novo Endereço" (mesmo fluxo de `_criar_endereco_da_minuta`), sem tentar "Confirmar Seleção" primeiro.

**Condição de corrida no salvamento do endereço (2026-08-05/06, confirmada ao vivo repetidas vezes):** depois de clicar "Salvar" no formulário "Endereço -", o código faz polling lendo o texto da tela; se acha "erros encontrados"/"informação obrigatória", tenta corrigir e reenviar. Só que entre ler esse aviso e agir sobre ele, o Projudi (assíncrono) pode já ter fechado a DIV sozinho porque o endereço **já tinha sido salvo com sucesso** — o aviso lido era uma leitura desatualizada. Tentar escrever num campo que já sumiu/ficou não-editável derrubava o cliente inteiro com `InvalidElementStateException`. Corrigido: essa tentativa de correção agora está em try/except para `InvalidElementStateException`/`ElementNotInteractableException` — se acontecer, só loga um aviso e deixa a PRÓXIMA iteração do loop reler o estado real (frames vazios = sucesso, "ENDERECOS" = seleção, etc.), em vez de propagar a exceção.

**Primeira parte da sessão é sistematicamente mais lenta (carregamento frio) — confirmado ao vivo 2026-08-06 em TRÊS pontos diferentes do código** (o formulário "Endereço -", o popup de busca "Seleção de Parte", e a transição pós-confirmação dentro de `_selecionar_resultado_documento_exato`). `_entrar_dialogo`/`_entrar_dialogo_com_elemento` compartilham a flag global `_PRIMEIRA_ABERTURA_DIALOGO`: 8s de folga antes de procurar o iframe na 1ª abertura da sessão inteira, 1.5s nas seguintes. `_entrar_dialogo_com_elemento` também exige `is_displayed()+is_enabled()` (não só presente no DOM) antes de liberar o preenchimento.

**Suspeita de causa raiz (não é só impaciência do código) — DevTools do próprio usuário, 2026-08-06:** o console do Projudi mostra uma rajada de ~16s de `"[Seipp NNN] core.d_end SEI/SUPER não encontrado"` (verificação de integração do próprio portal, repetida dezenas de vezes) mais um `Uncaught TypeError: Cannot set properties of null (setting 'disabled')`, ambos logo após o login. Aumentar o timeout dessas esperas pra `TIMEOUT*2` (90s) NÃO resolveu — ainda estourava. Hipótese mais forte: a aba do navegador controlada pela automação fica em SEGUNDO PLANO (sem foco do Windows) durante a execução, e o Chromium desacelera de propósito os timers JS (`setTimeout`/`setInterval`) de abas sem foco - explicaria o polling lento do Projudi e por que o atraso acumulado aparece em pontos diferentes a cada execução. Ainda não testado/confirmado (pedido ao usuário: manter a janela em primeiro plano num próximo teste).

**Decisão de produto confirmada 2026-08-06 (substitui a tentativa de "esperar mais"):** já que a caixa de decisão (MessageBox) vai aparecer de qualquer jeito na primeira parte lenta, e "Tentar Novamente" sempre resolveu na prática (a essa altura o Projudi já terminou de inicializar), as DUAS esperas de conteúdo dentro de `_selecionar_resultado_documento_exato` foram reduzidas pra **8 segundos fixos** (não `TIMEOUT`, não `TIMEOUT*2`) - falha rápido, deixa a caixa aparecer logo, e o usuário clica "Tentar Novamente" sem esperar 90s à toa sabendo que provavelmente vai falhar mesmo. **Se aparecer um QUARTO ponto de travamento "só na primeira vez", aplicar o MESMO timeout curto (8s) ali também, não aumentar - o padrão de produto agora é "falhar rápido, deixar o humano confirmar", não "esperar o suficiente pra nunca precisar do humano".**

**Vinculação de réu na retomada tolerante a nome divergente (2026-08-06):** `_parte_em_andamento` tentava casar o nome exibido na ficha aberta do Projudi com a razão social da minuta por igualdade EXATA normalizada — falhava quando o nome oficial diverge levemente (ex.: minuta "ON-LINE GAMES DIVERSÕES E ENTRETENIMENTO LTDA" vs. Projudi "ONLINE GAMES DIVERSOES E ENTRETENIMENTOS LTDA" — hífen e "S" final diferentes), travando a retomada num loop sem nunca reconectar ao CNPJ certo. Fallback adicionado: `_normalizar_razao_social_flexivel` remove hífen (nunca vira espaço — "ON-LINE" precisa colar em "ONLINE") e remove um "S" final de cada palavra antes de comparar; só usado se a comparação exata não render candidato único, e só aceita se render EXATAMENTE UM candidato (nunca adivinha entre 2+, mesma regra de identidade por CNPJ exato de sempre).

**Login por certificado + PIN: tentativa de automação revertida (2026-08-06).** `entrar_por_certificado_e_aguardar` chegou a selecionar "VITOR ANDRE VIANA" sozinho no diálogo nativo "Select a certificate for authentication" e preencher o PIN (mesmo padrão do e-SAJ, ver seção 4), mas foi **revertido no mesmo dia a pedido do usuário**: o diálogo, sendo a primeira coisa da sessão a aparecer, sofre do mesmo carregamento frio documentado acima — 15s de folga não foram suficientes, caiu no fallback manual mesmo assim, sem ganho líquido. Login no Projudi voltou a ser 100% manual (usuário seleciona certificado e digita PIN); `pin_certificado.selecionar_certificado_nativo` continua disponível se algum dia valer a pena retomar com mais folga.

**Retomada no VitorBOT:** o observador universal reconhece Projudi pela URL/conteúdo e chama `preencher_ate_final_da_etapa_4`. A detecção inspeciona primeiro a DIV visível, acima da `.currentStep` da tela de trás, e distingue `selecao_endereco`, `cadastro_endereco` e `cadastro_parte`. `Tentar Novamente` identifica a ficha atual por Autor/Réu + nome e a vincula ao CPF/CNPJ exato da minuta; retoma o endereço aberto, salva somente essa ficha, confirma o mesmo documento na tabela e continua sem duplicar. Ao final ou erro abre MessageBox mantendo o mesmo cliente; não marca verde e não abre o próximo sozinho.

**Diagnóstico de falhas (2026-08-05/06):** qualquer exceção capturada pelo orquestrador na primeira tentativa OU na retomada do Projudi agora grava o traceback completo em `erros_detalhados.log` (arquivo separado, modo append, nunca sobrescrito, nunca passa pelo Memo da GUI — ver tabela de módulos na seção 2) antes de mostrar a mensagem curta na caixa de decisão. Sem isso, a mensagem "Message:." (exceção Selenium sem texto customizado) não dava pra diagnosticar sem reconectar ao vivo via CDP toda vez.

**Pausar/Continuar (ver `controle_execucao.py`, seção 2):** `verificar_pausa()` está inserida nos loops de espera já existentes de `projudi_peticionar.py` (entre réus, entre etapas do wizard, dentro de `_entrar_dialogo`/`_entrar_dialogo_com_elemento`/`_preencher_formulario_endereco_aberto`) — pausa responde em frações de segundo, nunca no meio de uma ação atômica única do Selenium.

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

Fonte de verdade: o PDF oficial `🔵 CONFERIDO ... MINUTA*.pdf` na raiz da pasta do cliente (não mais o DOCX — mudança de arquitetura em 2026-07-24, pra evitar depender de 2 arquivos sincronizados). Ele permanece com esse nome localmente e no Drive; só a cópia temporária de upload perde o marcador. Se também existir `MINUTA*.pdf` sem `🔵 CONFERIDO`, esse segundo arquivo é rascunho obsoleto e é removido localmente antes da análise. Extração via regex heurística, não uma gramática fechada — sempre esperar mais variações conforme mais documentos reais forem processados.

**Campos extraídos:** cidade/UF, CEP, valor da causa, foro (só SP Capital — Regional vs Central), logradouro/bairro/número/complemento, RG+órgão emissor do autor, CPF, e dados completos de cada réu (razão social, CNPJ, endereço) — inclusive minutas com **múltiplos réus numerados**. Quando há blocos `1º RÉU`, `2º RÉU` etc., somente o primeiro CNPJ de cada bloco é parte; CNPJs incidentais no corpo (filial, grupo econômico ou inclusão futura) são ignorados. Isso evita transformar simples menção em réu e evita associar endereço/razão social de uma empresa a outra.

**Armadilhas de regex já corrigidas (aplicar o mesmo cuidado em novas minutas):**
- RG pode vir com "(RG)" entre parênteses — regex precisa aceitar opcionalmente.
- Endereço de réu PJ pode vir como "com sede EM" (não só "na"/"no").
- Texto de letterhead do escritório (nome, OAB, número de página) pode vazar pra dentro de campos de bairro/logradouro se a regex não tiver filtro defensivo — filtrar segmentos que contenham `ADVOGADOS ASSOCIADOS|OAB[/ ]|PÁG\.\s*\d`.
- "por seus procuradores" E "por seus advogados" — ambos marcam fim do trecho de endereço do autor.
- "—" (em-dash) além de hífen/barra como separador cidade/UF.

**Princípio geral:** se uma minuta nova não bater com nenhuma regex existente, **não adivinhar** — reportar e ajustar a regex testando contra as minutas reais (nunca só um caso sintético).

**Qualificação obrigatória do autor no e-SAJ (2026-08-04):** profissão pode
vir depois da data de nascimento, não necessariamente logo após
"brasileiro". Extrair separadamente Profissão, Nacionalidade, Estado civil e
Gênero (este último apenas pela concordância expressa
"brasileiro/brasileira"). Para **Estado civil ausente**, procurar uma opção
neutra no combo/ui-select/rádio do portal ("Não declarado", "Não informado",
"Ignorado", "Desconhecido", "Não especificado", "Sem informação" e variações).
Se nenhuma existir, a regra operacional atual do escritório autoriza selecionar
"Solteiro" para satisfazer o campo obrigatório; registrar essa decisão como
`AVISO` no Memo.

**Cards de partes do e-SAJ:** CPF/CNPJ aparecer no resumo não significa que a
parte foi aceita. O portal também cria o card inválido com o rótulo "Erros de
preenchimento". Só considerar concluído quando o documento estiver no card **e**
não houver validação vermelha. Em CEP não encontrado, o Angular pode apagar o
CEP após o aviso; preencher manualmente logradouro/bairro/UF/cidade/número,
recolocar o CEP por último e validar novamente antes de seguir.

**Retomada/edição de parte no e-SAJ (2026-08-04):** o lápis do card existe no
DOM, mas o tema o esconde até hover; `is_displayed()` não pode ser condição para
localizá-lo — o clique JavaScript no botão `aria-label="Editar parte"` é o
fallback correto. Antes de procurar o lápis, sempre verificar CPF/CNPJ e o
`selectTipoParte_*` do formulário já aberto. Ao salvar, aguardar o formulário
recolher ou a mensagem vermelha aparecer; a mera existência anterior do card
não confirma o novo salvamento. O ui-select de Estado civil pode manter o input
de pesquisa não-interagível: abrir a lista e clicar diretamente na opção exata
(inclusive `Solteiro`) antes de tentar digitar.

**Integridade dos múltiplos réus no e-SAJ (regra crítica, 2026-08-04):** nunca
reutilizar um formulário apenas porque ele é do tipo `Réu`. O formulário pode
continuar aberto dentro do card da empresa anterior; isso já misturou Ganhebet
com Recreio, Probet com Ganha Sorte e Ganha Sorte com Pagfast. Antes de escrever
qualquer campo, conferir o CNPJ do cabeçalho/card e o CNPJ interno contra o CNPJ
da iteração atual. Card de outro CNPJ deve ter a edição cancelada, nunca
sobrescrita. Cards existentes são reabertos e auditados. Só liberar o próximo
réu depois que o formulário recolher e o mesmo card confirmar simultaneamente
CNPJ + razão social esperados. A barreira pré-protocolo também exige exatamente
um card por CPF/CNPJ, rejeita documentos extras e compara a razão social de
cada card com o mapa extraído da minuta.

**Modais de CEP do e-SAJ:** não remover `.modal`/`.modal-backdrop` diretamente
do HTML. Isso deixa o `$uibModalStack` ativo e a camada volta interceptando os
campos. Fechar pelo botão/ESC e, se necessário, por
`$uibModalStack.dismissAll()`, confirmando que nenhuma modal visível permanece.
Depois de mudar a UF, disparar `change`, aguardar o AJAX e aceitar Cidade apenas
quando as opções exibirem o prefixo da UF esperada.

**Fallback universal de CEP (eProc/PJe/e-SAJ, 2026-08-04):** quando o portal
informar que o CEP completo não foi encontrado, consultar novamente substituindo
os três últimos dígitos por `000` (ex.: `65050-866` → `65050-000`). Só depois
partir para o preenchimento manual/erro. Preservar os demais dados de endereço
da minuta.

**Protocolo e-SAJ:** "Assinando N arquivos da sua petição" é estado de
processamento, não falha nem confirmação. Aguardar até 300 segundos por número
do processo/resultado. Se aparecer "Existem campos vazios ou com erros de
preenchimento no cadastro de partes", clicar na sobreposição para voltar ao
cadastro, corrigir os cards e repetir o protocolo (máximo 3 ciclos).

**Fluxo de correção de erro no card de parte (confirmado ao vivo 2026-08-05,
resolução manual TJAL/Rogério Francisco Barbosa de Lins):** depois que o e-SAJ
mostra um erro tipo "O campo Logradouro deve ser preenchido", **corrigir o
campo e sair dele NÃO faz a mensagem de erro sumir sozinha** - o texto
permanece visível mesmo com o campo já corrigido, e reabrir/preencher de novo
2-3x não resolve nada. O e-SAJ só reavalia o card quando se clica em
"Protocolar" de novo (e confirma "Sim" no diálogo seguinte) - é nesse
re-clique que ele varre os cards outra vez; se ainda faltar algo, mostra o
erro atualizado (clicar em qualquer lugar da tela pra fazer o aviso aparecer/
localizar qual campo é). Se pedir PIN do token físico nessa hora, é a janela
nativa de sempre (PIN `1234`, ver seção 4) - digitar e aguardar, sem fechar.

**BUG REAL causando o Logradouro vazio acima (achado e corrigido em
2026-08-06, réus PROBET TECNOLOGIA e HKP PAY PAGAMENTOS, mesmo cliente
Rogério):** não era bug de extração — "Rua F" e "Avenida Cel. Colares
Moreira" batiam exatamente com o texto da minuta. O bug era em
`_preencher_endereco_parte_esaj` (`tj_browser.py`): Logradouro/Bairro/
Complemento eram preenchidos **antes** de trocar o `<select>` de Estado, e
essa troca dispara um evento `change` que o Angular do e-SAJ usa pra
resetar o campo Logradouro (Bairro/Número/Cidade sobrevivem à troca, só
Logradouro é limpo). Corrigido movendo o preenchimento de Logradouro/
Bairro/Complemento pra **depois** de Estado e Cidade já estarem definidos
- mesmo padrão defensivo que o código já usava pro campo CEP (reaplicar
depois de qualquer reset assíncrono do Angular).

---

## 10. Coisas que já quebraram uma vez — não repetir

- **Deletar/reescrever arquivo sem backup antes de confirmar que a mudança é aditiva.** Um incidente de exclusão acidental de `extrair_endereco.py`/`eproc_peticionar.py`/`gerar_imagem_pendencias.py` exigiu recuperação via backup de outra máquina + verificação byte-a-byte contra disassembly do bytecode `.pyc` cacheado. Sempre que possível, preferir edição incremental (Edit) a reescrita total (Write) em arquivos grandes e já testados.
- **`git add -A`** — nunca usar. Sempre staging explícito por arquivo, pra garantir que pastas de cliente (PII real: CPF, endereço, valor da causa) e `credentials/` nunca vazem pro repositório público. `.gitignore` cobre: `credentials/`, `*CONFERIDO*/`, `*DISTRIBU*/`, `*INCONSISTENCIA*/`, `*.docx`, `*.pdf`, `chrome_profile/`, `chrome_profile_whatsapp/`, `log.txt`, `__pycache__/`, `*.pyc`.
- **Console do Windows (cp1252) quebra em texto acentuado.** Scripts que imprimem português com acento/emoji precisam de `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` no início — e ainda assim, rodar via arquivo `.py` (nunca heredoc/`python -c` inline) quando o texto tiver acento.
- **`pythonw.exe` (sem console) deixa `sys.stdout`/`stderr` como `None`** — qualquer `reconfigure()` precisa estar atrás de `if sys.stdout is not None:`.
- **Caminhos de arquivo do Windows > 260 caracteres** quebram download/upload — usar prefixo `\\?\` quando o caminho absoluto passar de ~240 chars, e sanitizar caracteres proibidos (`:` etc.) em nomes vindos do Drive.

---

## 11. O que NÃO existe ainda / nunca foi automatizado

- Projudi-TJPR depois da etapa 4 **foi mapeado, validado e ligado ao orquestrador em 06/08/2026** (ver seção 7.4, `continuar_ate_protocolo`) — protocola sozinho igual ao e-SAJ, não exige mais autorização explícita por cliente (mudança de governança pedida pelo usuário no mesmo dia, depois de ver o Projudi parar sozinho na etapa 4 pro cliente Guido Ricardo Moro dos Santos).
- Clique em "Protocolar" via Selenium sem humano por perto — **eProc, e-SAJ, Projudi e PJe fazem isso sozinhos hoje** (PJe desde 07/08/2026, ver seção 7.3, `protocolar_e_confirmar`). "Assinar documento(s)" no Projudi e no PJe PEDE PIN do token/PJe Office via janela NATIVA (fora do DOM) a cada lote de documentos — a automação espera o usuário digitar (sem MessageBox no meio do caminho), exatamente como o login inicial por certificado.
- `pin_certificado.selecionar_certificado_nativo` (nova em 2026-08-06) não está ligada em NENHUM lugar hoje — foi testada e usada brevemente no Projudi, revertida no mesmo dia (diálogo demorava mais que a folga dada). eProc tem o MESMO tipo de diálogo nativo TLS (documentado desde antes) e também nunca usou essa função. Login por certificado no Projudi e no eProc continua 100% manual (usuário seleciona certificado e digita PIN).
- `notificar_protocolo_via_whatsapp` genérica reaproveitável entre eproc/PJe/e-SAJ/Projudi: cada módulo tem sua própria implementação (mesmo template de mensagem, mesma cadeia de segurança 3x WhatsApp + fallback Telegram), ainda não extraída pra um módulo neutro compartilhado.
- Automação do PIN do PJe Office (layout "PJe - Informe a senha" nunca mapeado em pywinauto) — única pausa manual que resta no fluxo PJe, que desde 07/08/2026 é automático em tudo mais (assinatura → protocolo → WhatsApp → `PROTOCOLADO.txt`).
- Extração de e-mail/telefone das partes da minuta (bloqueio do "Juízo 100% digital=Sim" no PJe).
- `comarcas_pje/<UF>.json` só existe pra BA — TJPB/TJRN/TJMA/TJPA e demais UFs do PJe ainda caem no comportamento padrão (falha segura + conclusão manual) se a cidade crua não bater no combo de Jurisdição.
- SALVAR COMPROVANTE / DOWNLOAD DE DOCUMENTOS EM PDF (pós-protocolo, PJe) — nunca clicados.

---

## 12. Como pedir ajuda ao usuário (padrão de trabalho estabelecido)

O usuário é sócio/advogado do escritório (Torres & Viana), trabalha em português, descreve requisitos de forma conversacional/narrativa. Prefere despejar contexto grande primeiro ("apenas leia tudo e memorize") e só depois mandar instruções concretas de build — **não pular pra código a partir só de uma mensagem de contexto**, esperar instrução explícita.

Quando o usuário deixa uma aba de navegador aberta e travada num erro, isso é sinal pra conectar via CDP e inspecionar o DOM ao vivo, não adivinhar pelo código. Quando o usuário diz algo como "tome suas próprias decisões pra chegar até o fim" pra um cliente específico, é autorização escopada só pra aquele cliente/tarefa — não generalizar.

Referências de nomenclatura: o usuário às vezes usa termos de Clipper/xBase/FoxPro (ex. "ALLTRIM") pra descrever manipulação de string — traduzir direto pro equivalente Python (`.strip()`) sem perguntar o que significa.
