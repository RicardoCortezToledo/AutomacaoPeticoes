"""
Automacao do peticionamento eletronico no eProc, do clique em 'Peticao
Inicial' ate o fim do passo 5/5 (Documentos) - serve pra QUALQUER tribunal
que use eproc (TJSP, TJPR, TJRS, TJSC, TJMG, TJRJ, TJAC, TJAL, TJMS, TJTO
etc.), ja que todos rodam o mesmo software (eproc do TRF4/CNJ, cedido aos
tribunais) com a mesma estrutura de tela e os mesmos ids de campo.

PRE-REQUISITO: o login por certificado digital (selecao do certificado +
PIN) deve ja ter sido feito MANUALMENTE antes de rodar este script - o
dialogo nativo do Windows pra isso se mostrou pouco confiavel via
automacao (pywinauto) nos testes ao vivo de 2026-07-28. O script espera
encontrar o navegador ja na tela 'Painel do Advogado' do eproc (logado),
com uma aba aberta em qualquer dominio que contenha 'eproc' na URL.

Uso:
    python eproc_peticionar.py "<trecho do nome da pasta do cliente>"

Ex.: python eproc_peticionar.py "Edson Osvaldo da Silva"

O script NUNCA clica em 'Finalizar'/'Protocolar' - para no fim do passo 5
(documentos confirmados, mas nao enviados), para revisao humana antes do
protocolo real.

Regras/aprendizados incorporados (sessao 2026-07-28, cliente Edson Osvaldo
da Silva/Cajamar-SP no eproc-TJSP, e sessao anterior com Elisa Fernandes/SP
Capital):
  - Localidade: busca por substring no combo (cidade pode nao ser SP
    Capital - nesse caso usa o proprio nome da cidade extraido da minuta).
  - Area (Civel) pode nao estar disponivel em todas as comarcas (mesmo
    problema ja visto no eproc-TJPR) - se so aparecer o placeholder, o
    script PARA e avisa, nunca decide sozinho ir para um sistema
    alternativo (e-SAJ/PJe/Projudi).
  - Sigilo do processo (Segredo de Justica) e resetado para 'Sem Sigilo'
    quando Area/Classe sao selecionados - por isso e definido por ULTIMO,
    logo antes de clicar 'Proxima'.
  - Assuntos: o icone de 'incluir' de cada no da arvore so fica visivel no
    hover (CSS), entao clicar via Selenium falha - a inclusao e feita
    chamando a funcao JS 'incluirAssunto(codigo)' diretamente.
  - Ordem de upload dos documentos: SEMPRE a MINUTA (peticao) primeiro,
    nunca ordem alfabetica (feedback dos advogados em 2026-07-28).
  - Nomes de arquivo com parenteses (ex.: '(PREMIUM)') quebram o upload -
    sobe uma copia temporaria com nome sanitizado, sem alterar o original.

IMPORTANTE - o que e generico vs. o que so foi confirmado pro TJSP: os
IDS DOS CAMPOS (selLocalidadeJudicial, selRitoProcesso, txtCpfCnpj,
btnConsultar, txtTipo_N etc.) sao do software eproc em si, entao devem
valer pra qualquer tribunal. Ja os VALORES especificos abaixo (codigo do
assunto 'Indenizacao por dano material', codigo da Classe 'PROCEDIMENTO
COMUM CIVEL', mapeamento de Tipo de documento) foram confirmados ao vivo
SO no eproc-TJSP - o CNJ padroniza essas tabelas nacionalmente, entao a
expectativa e que sejam iguais em outros tribunais, mas ISSO AINDA NAO FOI
TESTADO ao vivo fora do TJSP. Se rodar contra outro tribunal e algo nao
bater (ex.: codigo de assunto diferente), o script para com erro claro em
vez de adivinhar.
"""
import os
import re
import shutil
import sys
import tempfile
import time

import configuracoes
import controle_execucao
import extrair_endereco
import telegram_alertas
import tj_browser
import verificar_minuta
import verificar_pdf
import whatsapp_client
from selenium.common.exceptions import UnexpectedAlertPresentException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)

# Numero PADRAO que recebe a notificacao automatica de protocolo concluido
# - esse Zap aciona as proximas acoes do fluxo (ver
# notificar_protocolo_via_whatsapp). So usado se a tela de Configuracoes da
# GUI (configuracoes.py/credentials/configuracoes.json) ainda nao tiver
# sido salva nenhuma vez - depois disso, notificar_protocolo_via_whatsapp
# sempre le o numero/nome atuais de configuracoes.carregar_configuracoes(),
# nunca esta constante congelada. Trocado em 2026-08-03: o numero antigo
# (+55 11 97852-2651, "Torres & Viana BOT") era um numero de bot e foi
# derrubado pela Meta. Novo destinatario padrao: Fernando Camargo (Juiz),
# numero pessoal, nao mais um bot.
NUMERO_WHATSAPP_BOT = configuracoes.WHATSAPP_NUMERO_PADRAO

# Mesmo nome/convencao do marcador de controle usado pelo main.py
# (NOME_ARQUIVO_PROTOCOLADO): se esse arquivo existir na pasta local do
# cliente, o main.py NUNCA mais baixa/reprocessa esse cliente
# automaticamente. Duplicado aqui (em vez de importar main.py) pra nao
# acoplar este script aos efeitos colaterais de import do main.py
# (Google Drive, Telegram etc.) - so precisamos do nome do arquivo.
NOME_ARQUIVO_PROTOCOLADO = "PROTOCOLADO.txt"

# Regra universal dos casos de Ludopatia (alterada em 2026-08-04 depois de
# distribuicao indevida no TJRJ): procurar/incluir JOGO primeiro. Somente
# se nenhuma folha de Jogo/Aposta existir, tentar Dano material.
#
# O codigo de Jogo varia entre tribunais (TJRJ retornou 010301), portanto a
# busca principal e textual. Para Dano material, tenta primeiro a folha
# exata 02200208 conhecida no TJSP e so depois a folha incluitivel filtrada.
# Nunca cai em "qualquer assunto de Direito Civil": isso ja chegou a expor
# "Bem de Familia Legal" e pode alterar a competencia da distribuicao.
TEXTO_ASSUNTO = "Jogo"
CODIGO_ASSUNTO = None
TEXTO_ASSUNTO_FALLBACK = "Dano material"
CODIGO_ASSUNTO_FALLBACK = "02200208"

VALOR_RITO_ORDINARIO = "2"
VALOR_CLASSE_PROCEDIMENTO_COMUM_CIVEL = "0000000029"
VALOR_SIGILO_SEGREDO_JUSTICA = "1"

# Checkboxes padrao confirmados pelo usuario pros casos de Ludopatia
# (sessao com a Elisa Fernandes, 2026-07-28).
CHECKBOXES_PADRAO = ("chkCautAntecTutela", "chkJuizoDigital", "chkManifestaDesinteresse334")

# Ordem de prioridade pra upload (palavra-chave no nome do arquivo, sem
# acento/maiuscula) - a MINUTA sempre primeiro. Feedback dos advogados
# Vitor/Ricardo em 2026-07-28: "os documentos nao podem estar antes da
# inicial" (a automacao usava ordem alfabetica antes, estava errado).
ORDEM_PRIORIDADE_UPLOAD = (
    "MINUTA",
    "DOCUMENTOS PESSOAIS",
    "PROCURACAO",
    "DECLARACAO DE HIPOSSUFICIENCIA",
    "AUTORIZACAO DE QUEBRA DE SIGILO BANCARIO",
    "EXTRATOS BANCARIOS",
)

# Tipo do documento no eproc-TJSP (autocomplete #txtTipo_N) por palavra-
# chave no nome do arquivo padrao da pasta do cliente - confirmado pelo
# usuario (mapeamento DIFERENTE do e-SAJ, que tem opcoes mais genericas).
CLASSIFICACAO_DOCUMENTOS_EPROC = (
    ("MINUTA", "PETIÇÃO INICIAL"),
    ("PROCURACAO", "PROCURAÇÃO"),
    ("DECLARACAO DE HIPOSSUFICIENCIA", "DECLARAÇÃO DE HIPOSSUFICIÊNCIA/POBREZA"),
    # Confirmado ao vivo em 2026-07-31 (inspecao do DOM real): o catalogo
    # do eproc-TJRJ tem so "EXTRATO", nao "Extrato Bancário" - o texto
    # completo nao batia com nada no autocomplete e forcava o fallback
    # pesado "Listar todos" (248 opcoes, risco de travar o JS do site).
    ("EXTRATOS BANCARIOS", "EXTRATO"),
    # O autocomplete dos eProcs encontra este tipo de forma mais confiavel
    # quando recebe apenas o prefixo "Comprovante de". O texto final varia
    # entre os catalogos dos tribunais ("Comprovante de Residencia" no
    # TJRJ; alguns exibem "Comprovante de Endereco"), por isso a pesquisa e
    # os resultados aceitos sao tratados separadamente mais abaixo.
    ("COMPROVANTE DE RESIDENCIA", "COMPROVANTE DE RESIDÊNCIA"),
    ("COMPROVANTE DE ENDERECO", "COMPROVANTE DE RESIDÊNCIA"),
    ("DOCUMENTOS PESSOAIS", "COMPROVANTES"),
    ("AUTORIZACAO DE QUEBRA DE SIGILO BANCARIO", "DECLARAÇÃO"),
    # Confirmado pelo usuario 2026-07-31.
    ("LAUDO MEDICO", "EXAME MÉDICO"),
)

RE_CPF_AUTOR = re.compile(r"CPF[^\d]{0,20}(\d{3}\.\d{3}\.\d{3}-\d{2})")
RE_CNPJ = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")
RE_CARACTER_INVALIDO_ARQUIVO = re.compile(r"[^A-Za-z0-9 _\-.]")

# Documentos que passam do limite de tamanho do eproc (11MB) sao divididos
# manualmente pelo escritorio em pedacos numerados, ex.: "Extratos
# Bancarios - Fulano (parte 2 de 4).pdf" (confirmado pelo usuario
# 2026-07-31). Casa " (parte N de M)" (com ou sem espaco antes do
# parenteses, N/M com 1+ digitos) - usado tanto pra achar o nome BASE
# (sem a parte) quanto pra extrair o numero da parte pra ordenar o upload.
RE_NOME_ARQUIVO_PARTE = re.compile(r"\s*\(parte\s+(\d+)\s+de\s+\d+\)", re.IGNORECASE)

# Mesma coisa que RE_NOME_ARQUIVO_PARTE, mas tambem captura o TOTAL de partes
# (grupo 2) - usado por _excluir_esquemas_de_parte_antigos pra distinguir
# "(parte 1 de 2)" de "(parte 1 de 4)" como dois PARCELAMENTOS diferentes do
# mesmo documento base, nao a mesma parte.
RE_NOME_ARQUIVO_PARTE_TOTAL = re.compile(r"\(parte\s+(\d+)\s+de\s+(\d+)\)", re.IGNORECASE)


def _numero_parte_arquivo(nome):
    """Numero da parte em 'Nome (parte N de M).pdf' (int), ou 0 se o arquivo nao for dividido em partes."""
    m = RE_NOME_ARQUIVO_PARTE.search(nome)
    return int(m.group(1)) if m else 0


def _excluir_esquemas_de_parte_antigos(todos_pdfs, pasta_cliente):
    """
    Quando o escritorio reparcela um documento (ex.: 'Prints das
    Plataformas' de 2 partes de ~6MB pra 4 partes de ~3MB, porque 6MB
    estourava o limite de 4MB do Projudi - confirmado ao vivo 2026-08-07,
    cliente Guido Ricardo Moro dos Santos), a pasta local acumula os
    arquivos do parcelamento ANTIGO junto com os do NOVO, porque o sync do
    Drive so baixa/atualiza (nunca apaga arquivo local removido no Drive -
    ver drive_client.baixar_pasta_recursiva). Sem este filtro,
    'nomes_com_partes_existentes' (mais abaixo) so exclui o arquivo
    ORIGINAL nao dividido pelo nome base exato - "(parte 1 de 2)" e
    "(parte 1 de 4)" tem nomes DIFERENTES entre si, entao os DOIS
    parcelamentos passavam e todas as 6 partes eram enviadas juntas,
    reproduzindo o mesmo erro "Tamanho maximo de arquivo excedido" do
    parcelamento antigo que deveria ter sido substituido.

    Agrupa os arquivos por (nome base sem o sufixo de parte, total M) e,
    quando um mesmo nome base tem MAIS DE UM valor de M presente, mantem
    só o esquema mais RECENTE (maior mtime local - que reflete o
    'modifiedTime' do Drive desde a mudanca de 2026-08-07 em
    drive_client.baixar_arquivo) e descarta os arquivos dos demais
    esquemas por completo (nem viram 'nomes_com_partes_existentes', nem
    'nomes_pdf_upload' - agem como se nao existissem na pasta).
    """
    esquemas_por_base = {}
    for nome in todos_pdfs:
        m = RE_NOME_ARQUIVO_PARTE_TOTAL.search(nome)
        if not m:
            continue
        total = int(m.group(2))
        base = RE_NOME_ARQUIVO_PARTE.sub("", nome)
        esquemas_por_base.setdefault(base, {}).setdefault(total, []).append(nome)

    excluidos = set()
    for base, esquemas in esquemas_por_base.items():
        if len(esquemas) <= 1:
            continue
        mtime_por_esquema = {
            total: max(os.path.getmtime(os.path.join(pasta_cliente, n)) for n in nomes)
            for total, nomes in esquemas.items()
        }
        total_mais_recente = max(mtime_por_esquema, key=mtime_por_esquema.get)
        for total, nomes in esquemas.items():
            if total != total_mais_recente:
                excluidos.update(nomes)
        log(
            f"   AVISO: '{base.strip()}' tem mais de um parcelamento em disco "
            f"({sorted(esquemas)} partes) - mantendo só o esquema de {total_mais_recente} "
            f"parte(s) (mais recente); ignorando {sorted(n for t in esquemas if t != total_mais_recente for n in esquemas[t])}.",
            "WARNING",
        )

    return [n for n in todos_pdfs if n not in excluidos]

# Numero de processo no padrao CNJ (NNNNNNN-DD.AAAA.J.TR.OOOO), usado pra
# extrair o numero da tela de confirmacao pos-protocolo.
RE_NUMERO_PROCESSO = re.compile(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}")


def log(msg, level=None):
    """'level' e ignorado no console (compativel com o log(msg, level) da GUI, que sobrescreve esta funcao)."""
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class ProcessamentoInterrompido(Exception):
    """
    Levantada quando o usuario escolhe 'Sair' no unico dialogo de decisao
    do app (ver orquestrador_eproc._pedir_decisao) - interrompe TODO o
    processamento da fila (nao so pula pro proximo cliente). Definida aqui
    (nao em orquestrador_eproc.py) porque orquestrador_eproc.py ja importa
    eproc_peticionar (nao o contrario) - manter a excecao aqui evita
    import circular.
    """


def aguardar_retomada_manual(log_fn, permitir_proximo=False):
    """
    Bloqueia ate o advogado sinalizar que terminou de completar manualmente
    a etapa travada (escolheu "Resolver Manualmente" no unico dialogo de
    decisao do app - ver orquestrador_eproc._pedir_decisao) - por padrao
    (console) so espera um ENTER. A GUI substitui por uma espera real
    (thread.Event) ligada ao botao 'Voltar para o Robo', que so aparece na
    tela nesse momento.
    """
    if permitir_proximo:
        resposta = input("ENTER=retomar cliente atual / P=proximo cliente: ").strip().upper()
        return "proximo" if resposta == "P" else "retomar"
    input("Pressione ENTER quando quiser retomar o robo... ")
    return "retomar"


def detectar_etapa_atual(driver):
    """
    Descobre em qual etapa (1 a 5) do eproc o navegador esta agora, pelo
    titulo da pagina (formato ':: eproc - - Peticionamento Eletrônico (N
    de 5) - <nome da etapa> ::', ja usado em todo WebDriverWait deste
    arquivo). Usado pra retomar a automacao no ponto certo depois que o
    advogado completa manualmente uma etapa que travou (ver
    aguardar_retomada_manual). Retorna None se nao reconhecer a tela atual.
    """
    # BUG REAL confirmado ao vivo em 2026-08-07 (eproc-TJSP, cliente
    # Christian mota Garcia, duas ocorrencias distintas no mesmo dia -
    # "Não existe registro de pessoa com o CPF informado" e depois
    # "Tamanho do campo excedido (máximo 50 caracteres)"): esta funcao e
    # chamada pelo orquestrador logo apos qualquer falha, como parte da
    # RECUPERACAO/diagnostico do cliente - se um alert() JS nativo ficou
    # aberto na pagina, 'driver.title' levanta
    # UnexpectedAlertPresentException, transformando uma falha
    # RECUPERAVEL de um unico cliente em um crash do pipeline inteiro (a
    # excecao nao tratada subia ate executar_pipeline).
    #
    # UMA unica tentativa de fechar o alerta NAO bastou na pratica (2a
    # ocorrencia real: o dismiss rodou, mas 'driver.title' logo em
    # seguida ainda pegou UnexpectedAlertPresentException - ou um segundo
    # alerta em fila, ou uma race condition no proprio driver). Pedido
    # explicito do usuario 2026-08-07: minimo de 3 tentativas antes de
    # desistir. Cada tentativa fecha qualquer alerta pendente E so
    # considera sucesso quando 'driver.title' realmente retornar sem
    # levantar excecao.
    titulo = None
    ultimo_erro_titulo = None
    for tentativa in range(1, 4):
        try:
            alerta = driver.switch_to.alert
            texto_alerta = alerta.text
            alerta.accept()
            log(f"   AVISO: alerta JS deixado aberto foi fechado antes de detectar a etapa (tentativa {tentativa}/3): '{texto_alerta}'")
            time.sleep(0.3)
        except Exception:
            pass
        try:
            titulo = driver.title
            break
        except Exception as e:
            ultimo_erro_titulo = e
            log(f"   AVISO: tentativa {tentativa}/3 de ler o titulo da pagina falhou: {_mensagem_curta(e)}")
            time.sleep(0.5)

    if titulo is None:
        log(f"   AVISO: nao consegui ler o titulo da pagina apos 3 tentativas: {_mensagem_curta(ultimo_erro_titulo)}")
        return None

    for numero in (1, 2, 3, 4, 5):
        if f"{numero} de 5" in titulo:
            return numero
    # Subpagina aberta a partir da etapa 3 quando o CPF/CNPJ ainda nao
    # existe na base. Continua sendo parte da etapa 3, embora o titulo nao
    # contenha "3 de 5" (confirmado no eProc-TJMG em 2026-08-03).
    if (
        "acao=pessoa_cadastrar" in driver.current_url.lower()
        or "cadastro de pessoa" in driver.title.lower()
    ):
        return 3
    return None


def _mensagem_curta(excecao):
    """
    O __str__() das excecoes do Selenium (NoSuchElementException,
    TimeoutException, WebDriverException etc.) vem com um "Stacktrace:"
    nativo do chromedriver (dezenas de linhas de enderecos de memoria em
    C++, sem nenhum valor pra depurar o codigo Python) - poluia o Memo da
    GUI a cada erro esperado/tratado (ex.: no da arvore de assuntos nao
    encontrado). Corta tudo a partir de "Stacktrace:", mantendo so a
    mensagem real.
    """
    return str(excecao).split("Stacktrace:")[0].strip()


def _com_retry_stale(driver, descricao, funcao, tentativas=4, espera=1.0):
    """
    Reexecuta 'funcao' (que deve fazer find_element + interagir, tudo de
    novo a cada chamada - NUNCA reusar um elemento ja localizado antes) se
    der StaleElementReferenceException - algumas tabelas desta pagina se
    re-renderizam logo depois de aparecer (ex.: resultado da consulta de
    Partes), invalidando referencias pegas um instante antes.

    Tambem engole UnexpectedAlertPresentException: um alert() de
    confirmacao (ex.: "X salvo com sucesso" apos cadastrar uma pessoa
    juridica nova) as vezes demora mais que o timeout esperado pra
    aparecer, ou aparece um segundo alerta logo em seguida - se ficar
    aberto, QUALQUER comando Selenium seguinte falha com esse erro. Fecha
    o alerta (aceitando) e tenta de novo, em vez de travar o script.

    Tambem engole o erro generico "aborted by navigation: Not attached to
    an active page" (WebDriverException) - acontece quando a pagina ainda
    esta navegando/recarregando sozinha (ex.: logo apos 'Salvar' cadastrar
    uma pessoa nova e voltar pra tela de busca) e o proximo comando chega
    cedo demais - so espera um pouco e tenta de novo.
    """
    from selenium.common.exceptions import (
        ElementClickInterceptedException,
        ElementNotInteractableException,
        NoSuchElementException,
        StaleElementReferenceException,
        TimeoutException,
        UnexpectedAlertPresentException,
        WebDriverException,
    )

    ultimo_erro = None
    for tentativa in range(1, max(3, tentativas) + 1):
        try:
            return funcao()
        except (StaleElementReferenceException, NoSuchElementException,
                ElementClickInterceptedException, ElementNotInteractableException,
                TimeoutException) as e:
            ultimo_erro = e
            log(
                f"   AVISO: '{descricao}' ainda nao ficou interagivel "
                f"(tentativa {tentativa}/{max(3, tentativas)}): {_mensagem_curta(e)}"
            )
            # Nao reutiliza WebElement: a proxima chamada de funcao deve
            # localizar tudo novamente. Espera crescente imita o ritmo
            # humano e da tempo para AJAX, overlays e re-renderizacoes.
            time.sleep(espera * tentativa)
        except UnexpectedAlertPresentException as e:
            ultimo_erro = e
            try:
                alerta = driver.switch_to.alert
                log(f"   Alerta JS inesperado durante '{descricao}': '{alerta.text}' - fechado.")
                alerta.accept()
            except Exception:
                pass
            time.sleep(espera)
        except WebDriverException as e:
            ultimo_erro = e
            log(
                f"   AVISO: navegador recusou temporariamente '{descricao}' "
                f"(tentativa {tentativa}/{max(3, tentativas)}): {_mensagem_curta(e)}"
            )
            time.sleep(espera * tentativa)
    raise RuntimeError(
        f"PAROU: '{descricao}' falhou apos {max(3, tentativas)} tentativas conscientes: "
        f"{_mensagem_curta(ultimo_erro)}"
    )


def _esperar_select_populado(driver, select_id, timeout=15):
    """
    Varios combos desta pagina sao preenchidos via AJAX depois que o
    combo anterior muda (ex.: escolher Localidade dispara uma chamada que
    preenche Rito; escolher Rito preenche Area; etc). Um 'time.sleep' fixo
    e arriscado - se o AJAX demorar mais que o esperado (ou a automacao
    rodar mais rapido que um clique manual), o proximo passo acha o combo
    ainda com so o placeholder. Espera ativamente ate ter mais de 1 opcao
    (index 0 e sempre o placeholder tipo '-- Selecione --').
    """
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            WebDriverWait(driver, timeout + (tentativa - 1) * 5).until(
                lambda d: len(Select(d.find_element(By.ID, select_id)).options) > 1
            )
            # Relocaliza depois da espera: o AJAX pode ter substituido o
            # <select> que satisfez o ultimo poll.
            return Select(driver.find_element(By.ID, select_id))
        except Exception as e:
            ultimo_erro = e
            log(
                f"   AVISO: combo '{select_id}' ainda vazio/instavel "
                f"(tentativa {tentativa}/3) - aguardando a cascata AJAX."
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        f"PAROU: combo '{select_id}' nao populou apos 3 tentativas: {_mensagem_curta(ultimo_erro)}"
    )


# ---------------------------------------------------------------------
# Coleta de dados do cliente
# ---------------------------------------------------------------------

def localizar_pasta_cliente(trecho_nome):
    candidatos = [
        n for n in os.listdir(BASE_DIR)
        if trecho_nome.lower() in n.lower() and os.path.isdir(os.path.join(BASE_DIR, n))
    ]
    if not candidatos:
        raise RuntimeError(f"Nenhuma pasta de cliente contendo '{trecho_nome}' encontrada em {BASE_DIR}.")
    if len(candidatos) > 1:
        raise RuntimeError(f"Mais de uma pasta bate com '{trecho_nome}': {candidatos}. Seja mais especifico.")
    return os.path.join(BASE_DIR, candidatos[0])


def localizar_pdf_minuta(pasta_cliente):
    """
    Acha o PDF da minuta na raiz da pasta do cliente. CORRECAO CRITICA em
    2026-07-31 (o usuario comparou as duas versoes lado a lado): quando
    existe tanto 'Minuta ...pdf' quanto '🔵 CONFERIDO - Minuta ...pdf', NAO
    sao a mesma coisa - "🔵 CONFERIDO" e o marcador de "revisado/pronto"
    usado em TODO o projeto (ver main.py PREFIXO_CONFERIDO/EMOJI_CONFERIDO_OK
    - o mesmo criterio usado pra escolher pasta de cliente pronta pra
    processar). A versao SEM esse prefixo e um RASCUNHO ANTIGO, com
    conteudo DIFERENTE e desatualizado (confirmado ao vivo: a minuta do
    cliente Samuel tinha 'Fórum Regional do Méier' na versao CONFERIDO, e
    so 'Comarca do Rio de Janeiro' - sem Foro/Regional nenhum - na versao
    rascunho, causando falha no Passo 1). Por isso SEMPRE prefere a
    variante com "🔵" quando ela existir - so cai pra outra variante se
    nao houver nenhuma "🔵 CONFERIDO" (nunca falha por excesso de cautela).
    """
    candidatos = [
        nome for nome in os.listdir(pasta_cliente)
        if nome.lower().endswith(".pdf") and "MINUTA" in verificar_minuta._sem_acento(nome)
    ]
    com_prefixo_conferido = [n for n in candidatos if n.startswith("🔵")]
    escolhidos = com_prefixo_conferido or candidatos
    if not escolhidos:
        raise RuntimeError(f"Nenhum PDF de minuta encontrado em '{pasta_cliente}'.")
    return os.path.join(pasta_cliente, escolhidos[0])


def coletar_dados_cliente(pasta_cliente):
    caminho_pdf = localizar_pdf_minuta(pasta_cliente)
    texto = verificar_pdf.extrair_texto(caminho_pdf)

    info_endereco = extrair_endereco.extrair_endereco_e_uf_de_texto(texto)
    valor_causa = extrair_endereco.extrair_valor_causa(texto)
    foro_regional = extrair_endereco.extrair_foro_regional(texto)
    pedido_urgencia = extrair_endereco.extrair_pedido_urgencia(texto)
    profissao_autor = extrair_endereco.extrair_profissao_autor(texto)
    nacionalidade_autor = extrair_endereco.extrair_nacionalidade_autor(texto)
    estado_civil_autor = extrair_endereco.extrair_estado_civil_autor(texto)
    rg_numero_autor, rg_orgao_autor = extrair_endereco.extrair_rg_autor(texto)
    sexo_autor = extrair_endereco.extrair_sexo_autor(texto)

    m_cpf = RE_CPF_AUTOR.search(texto)
    cpf_autor = m_cpf.group(1) if m_cpf else None

    # Nao use todos os CNPJs citados no documento como partes. Minutas com
    # muitos reus tambem mencionam filiais, empresas do mesmo grupo e
    # litisconsortes expressamente reservados para inclusao futura. Quando
    # existem blocos ``Nº RÉU``, extrair_cnpjs_reus usa somente o primeiro
    # CNPJ de cada bloco numerado; modelos antigos mantem o fallback.
    cnpjs_reus = extrair_endereco.extrair_cnpjs_reus(texto)
    dados_reus = extrair_endereco.extrair_dados_reus(texto, cnpjs_reus)

    if not valor_causa:
        raise RuntimeError("Nao consegui extrair o valor da causa da minuta.")
    if not cpf_autor:
        raise RuntimeError("Nao consegui extrair o CPF do autor da minuta.")
    if not cnpjs_reus:
        raise RuntimeError("Nenhum CNPJ de reu encontrado na minuta.")

    # "🔴" = pasta/documento com inconsistencia sinalizada (nunca deveria
    # ter chegado ate aqui, mas por seguranca fica de fora do upload de
    # qualquer forma). Quando existem DUAS versoes da minuta ('Minuta
    # ...pdf' e '🔵 CONFERIDO - Minuta ...pdf'), NAO sao a mesma coisa - a
    # "🔵 CONFERIDO" e a versao revisada/correta (ver localizar_pdf_minuta);
    # a variante SEM esse prefixo e um rascunho antigo com conteudo
    # DESATUALIZADO que nunca deveria ser protocolado. Por isso exclui essa
    # variante antiga quando a "🔵 CONFERIDO" tambem existir - nunca o
    # contrario. O nome com o emoji "🔵" em si NAO impede o upload: ja e
    # sanitizado (removido) por _preparar_arquivos_upload antes de enviar,
    # igual acontece com parenteses/outros caracteres invalidos.
    todos_pdfs = [n for n in os.listdir(pasta_cliente) if n.lower().endswith(".pdf")]
    todos_pdfs = _excluir_esquemas_de_parte_antigos(todos_pdfs, pasta_cliente)
    tem_minuta_conferida = any(
        "MINUTA" in verificar_minuta._sem_acento(n) and n.startswith("🔵") for n in todos_pdfs
    )

    # Documentos acima do limite de tamanho do eproc (11MB) sao divididos
    # manualmente pelo escritorio em pedacos - "Nome (parte 1 de 6).pdf",
    # "Nome (parte 2 de 6).pdf" etc (confirmado pelo usuario 2026-07-31,
    # cliente Samuel: 'Documentos Pessoais e Comprovantes' em 6 partes,
    # 'Extratos Bancarios' em 4). TODAS as partes precisam ser enviadas -
    # so o arquivo ORIGINAL (nao dividido, com o MESMO nome base) fica de
    # fora quando as partes dele existirem, ja que ele sozinho e grande
    # demais pra subir e as partes ja cobrem o conteudo inteiro.
    nomes_com_partes_existentes = {
        RE_NOME_ARQUIVO_PARTE.sub("", n) for n in todos_pdfs if RE_NOME_ARQUIVO_PARTE.search(n)
    }

    nomes_pdf_upload = sorted(
        (
            n for n in todos_pdfs
            if not n.startswith("🔴")
            and not (not n.startswith("🔵") and "MINUTA" in verificar_minuta._sem_acento(n) and tem_minuta_conferida)
            and n not in nomes_com_partes_existentes
        ),
        # Ordena numericamente pelo numero da parte (1, 2, ..., 10, 11...) -
        # uma ordenacao alfabetica pura colocaria "parte 10" antes de
        # "parte 2". Arquivo sem "(parte N de M)" usa 0, fica antes.
        key=lambda n: (RE_NOME_ARQUIVO_PARTE.sub("", n), _numero_parte_arquivo(n)),
    )

    def prioridade(nome):
        nome_norm = verificar_minuta._sem_acento(nome)
        for idx, chave in enumerate(ORDEM_PRIORIDADE_UPLOAD):
            if chave in nome_norm:
                return idx
        return len(ORDEM_PRIORIDADE_UPLOAD)

    nomes_pdf_upload.sort(key=prioridade)

    dados = {
        "pasta_cliente": pasta_cliente,
        "cidade": info_endereco["cidade"],
        "uf": info_endereco["uf"],
        "bairro": info_endereco["bairro"],
        "logradouro": info_endereco["logradouro"],
        "foro_regional": foro_regional,
        "valor_causa": valor_causa,
        "pedido_urgencia": pedido_urgencia,
        "cpf_autor": cpf_autor,
        "profissao_autor": profissao_autor,
        "nacionalidade_autor": nacionalidade_autor,
        "estado_civil_autor": estado_civil_autor,
        "rg_numero_autor": rg_numero_autor,
        "rg_orgao_autor": rg_orgao_autor,
        "sexo_autor": sexo_autor,
        "cep_autor": info_endereco["cep"],
        "numero_endereco_autor": info_endereco["numero"],
        "complemento_endereco_autor": info_endereco.get("complemento"),
        "cnpjs_reus": cnpjs_reus,
        "dados_reus": dados_reus,
        "arquivos_upload": [os.path.join(pasta_cliente, n) for n in nomes_pdf_upload],
    }

    log("Dados extraidos da minuta:")
    log(f"   cidade={dados['cidade']} uf={dados['uf']} bairro={dados['bairro']} foro_regional={dados['foro_regional']}")
    log(f"   valor_causa=R$ {dados['valor_causa']} pedido_urgencia={dados['pedido_urgencia']}")
    log(f"   cpf_autor={dados['cpf_autor']} profissao_autor={dados['profissao_autor']} "
        f"nacionalidade={dados['nacionalidade_autor']} estado_civil={dados['estado_civil_autor']} "
        f"rg_autor={dados['rg_numero_autor']} {dados['rg_orgao_autor'] or ''}")
    log(f"   {len(dados['cnpjs_reus'])} reu(s): {dados['cnpjs_reus']}")
    for cnpj, dr in dados_reus.items():
        if dr["razao_social"] or dr["cep"]:
            log(f"      {cnpj}: razao_social={dr['razao_social']} cep={dr['cep']} numero={dr['numero_endereco']} "
                f"bairro={dr['bairro']} cidade={dr['cidade']} uf={dr['uf']}")
    log(f"   {len(dados['arquivos_upload'])} arquivo(s) pra upload (ordem definida): "
        f"{[os.path.basename(a) for a in dados['arquivos_upload']]}")

    return dados


def _url_eproc_esperada(uf):
    """
    Consulta tj_catalog.json e retorna a URL de login do eproc esperada
    pra essa UF, ou None se esse tribunal ainda nao tem eproc catalogado
    (nesse caso nao ha o que abrir - ver regra em main() de avisar e sair,
    nunca decidir ir pro fallback tipo e-SAJ/PJe/Projudi sozinho).
    """
    catalogo = extrair_endereco.carregar_catalogo_tj()
    tj = catalogo.get(uf) if catalogo else None
    if not tj:
        return None

    if tj.get("sistema") == "eproc":
        return tj.get("url_login_advogado")
    return None


def _dominio_eproc_esperado(uf):
    """Dominio (host) da URL de _url_eproc_esperada(uf), ou None."""
    from urllib.parse import urlparse

    url_eproc = _url_eproc_esperada(uf)
    return urlparse(url_eproc).netloc.lower() if url_eproc else None


# ---------------------------------------------------------------------
# Navegacao / conexao
# ---------------------------------------------------------------------

PORTAS_CANDIDATAS = ("9222", "9223", "9224")


CHROME_PROFILE_DIR = os.path.join(BASE_DIR, "chrome_profile")
CHROME_DEBUG_PORT_PADRAO = "9222"


def _localizar_chrome_exe():
    candidatos = (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expanduser(r"~\AppData\Local\Google\Chrome\Application\chrome.exe"),
    )
    for caminho in candidatos:
        if os.path.exists(caminho):
            return caminho
    return "chrome.exe"


def _abrir_chrome_e_esperar_login(url_para_abrir):
    """
    Abre um Chrome novo com depuracao remota (perfil dedicado
    'chrome_profile', mesmo usado pelo resto do projeto) direto na URL do
    eProc do estado do cliente, e ESPERA (sem timeout curto) o usuario
    fazer o login manual (certificado digital + PIN + 2FA, se pedir) - so
    devolve o controle quando o botao 'Peticao Inicial' aparecer na tela
    (sinal inequivoco de que o login terminou e chegou no Painel do
    Advogado). O dialogo nativo de certificado/PIN se mostrou pouco
    confiavel via automacao (pywinauto, testado ao vivo em 2026-07-28) -
    por isso essa parte continua manual, so a espera e automatica.
    """
    import subprocess
    import time as _time

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    log("=" * 70)
    log(f"Nenhum Chrome com depuracao remota ativo - abrindo um novo direto em: {url_para_abrir}")
    subprocess.Popen([
        _localizar_chrome_exe(),
        f"--remote-debugging-port={CHROME_DEBUG_PORT_PADRAO}",
        f"--user-data-dir={CHROME_PROFILE_DIR}",
        "--disable-blink-features=AutomationControlled",
        url_para_abrir,
    ])
    _time.sleep(4)

    options = Options()
    options.add_experimental_option("debuggerAddress", f"127.0.0.1:{CHROME_DEBUG_PORT_PADRAO}")
    driver = webdriver.Chrome(options=options)

    log("=" * 70)
    log("AGUARDANDO LOGIN MANUAL: selecione o certificado, digite o PIN do token fisico e,")
    log("se pedir verificacao em duas etapas (2FA), complete tambem.")
    log("O script vai continuar sozinho assim que detectar a tela 'Painel do Advogado' (botao 'Peticao Inicial').")
    log("=" * 70)

    WebDriverWait(driver, 1800).until(
        EC.presence_of_element_located((By.XPATH, "//a[@aria-label='Petição Inicial']"))
    )
    log("OK: login detectado - botao 'Peticao Inicial' encontrado. Continuando...")
    return driver


def conectar_aba_eproc(dominio_esperado=None, url_para_abrir=None):
    """
    Tenta se CONECTAR em cada porta candidata, procurando uma aba ja em
    algum dominio de eproc (qualquer tribunal - "eproc" aparece na URL de
    todos: eproc1g.tjsp.jus.br, eproc1g.tjpr.jus.br,
    portal-eproc.tjac.jus.br, eproc1.tjto.jus.br etc.).

    dominio_esperado: se informado (host do eproc catalogado pra UF do
    cliente, ex.: 'eproc1g.tjsc.jus.br'), SO aceita abas cuja URL contenha
    esse dominio - ignora qualquer outra aba de eproc de outro tribunal
    que por acaso esteja aberta (bug real 2026-07-28: uma aba antiga do
    eproc-TJSP esquecida aberta fez o script abrir 'Peticao Inicial' no
    tribunal errado enquanto o usuario tinha acabado de logar no eproc-
    TJSC). Se None, aceita qualquer aba de eproc (uso sem checagem de UF).

    url_para_abrir: se NENHUMA porta candidata tiver um Chrome com
    depuracao remota ativo (nenhuma janela de automacao aberta - nao
    confundir com "aba errada aberta", ver abaixo), abre um Chrome novo
    (perfil dedicado 'chrome_profile') direto nessa URL, mostra uma
    mensagem pedindo pro usuario logar manualmente (certificado + PIN,
    2FA se pedir) e ESPERA (sem timeout curto) ate o botao 'Peticao
    Inicial' aparecer na tela antes de devolver o driver - so entao o
    login foi validado como concluido. Se ALGUMA porta ja tiver um Chrome
    de automacao rodando mas so sem a aba certa aberta, NAO abre um Chrome
    novo (arriscaria duas instancias brigando pelo mesmo perfil) - cai no
    erro pedindo pra abrir manualmente nessa janela ja existente.
    """
    import socket

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    nenhuma_porta_respondeu = True

    for porta in PORTAS_CANDIDATAS:
        # Pre-checagem rapida via socket (1s) antes de tentar o attach via
        # Selenium - conectar numa porta sem nada escutando pode demorar
        # dezenas de segundos pra falhar (observado ao vivo 2026-07-28),
        # entao pula rapido pras proximas portas candidatas.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", int(porta))) != 0:
                log(f"   porta {porta}: nada escutando, pulando.")
                continue

        nenhuma_porta_respondeu = False

        options = Options()
        options.add_experimental_option("debuggerAddress", f"127.0.0.1:{porta}")
        try:
            driver = webdriver.Chrome(options=options)
        except Exception as e:
            log(f"   porta {porta}: falhou ao conectar via Selenium ({_mensagem_curta(e)}).")
            continue

        # Junta TODAS as abas que tem 'eproc' na URL (pode haver mais de
        # uma - ex.: uma aba antiga de teste de outro tribunal esquecida
        # aberta) - NUNCA pega so a primeira que achar. Bug real 2026-07-28:
        # com uma aba velha do eproc-TJSP ainda aberta de um teste anterior,
        # o script conectou nela em vez da aba nova do eproc-TJSC que o
        # usuario tinha acabado de logar, e abriu 'Peticao Inicial' no
        # tribunal errado.
        candidatas_eproc = []
        candidatas_dominio = []
        for h in driver.window_handles:
            driver.switch_to.window(h)
            url_lower = driver.current_url.lower()
            if "eproc" not in url_lower:
                continue
            # 'document.visibilityState' NAO e confiavel quando conectado
            # via CDP a um Chrome ja existente - trocar de aba com
            # switch_to.window() nao necessariamente muda o foco visual de
            # verdade, entao mais de uma aba pode reportar 'visible' ao
            # mesmo tempo (bug real 2026-07-28: 2 abas do eproc-TJSC
            # abertas, uma travada numa tela de erro de reenvio de
            # formulario de um teste anterior, ambas marcadas como
            # "ativa"). Em vez disso, checa DIRETO se a aba ja tem o botao
            # 'Peticao Inicial' presente - e o unico sinal que realmente
            # importa (esta no Painel do Advogado, pronta pra usar).
            tem_peticao_inicial = bool(driver.find_elements(By.XPATH, "//a[@aria-label='Petição Inicial']"))
            item = {"handle": h, "url": driver.current_url, "titulo": driver.title, "pronta": tem_peticao_inicial}
            candidatas_eproc.append(item)
            if not dominio_esperado or dominio_esperado in url_lower:
                candidatas_dominio.append(item)

        if not candidatas_eproc:
            continue

        if dominio_esperado and not candidatas_dominio:
            log(f"   AVISO: {len(candidatas_eproc)} aba(s) de eproc abertas na porta {porta}, mas NENHUMA no "
                f"dominio esperado '{dominio_esperado}':")
            for c in candidatas_eproc:
                log(f"      {c['url']}")
            continue

        candidatas = candidatas_dominio
        if len(candidatas) > 1:
            log(f"   AVISO: {len(candidatas)} abas de eproc abertas na porta {porta} - escolhendo a que ja esta no Painel do Advogado:")
            for c in candidatas:
                log(f"      {'>> PRONTA >>' if c['pronta'] else '            '} {c['url']}")

        prontas = [c for c in candidatas if c["pronta"]]
        if not prontas:
            log(f"   AVISO: nenhuma das {len(candidatas)} aba(s) no dominio esperado ja esta no Painel do Advogado "
                "(botao 'Peticao Inicial' nao encontrado em nenhuma) - provavelmente uma aba travada/no meio de "
                "outro fluxo. Feche essa(s) aba(s) e deixe so a tela 'Painel do Advogado' aberta antes de rodar de novo.")
            continue

        escolhida = prontas[0]
        driver.switch_to.window(escolhida["handle"])
        log(f"Conectado na porta {porta} - aba do eproc escolhida (Painel do Advogado confirmado): {escolhida['url']}")
        return driver

    if nenhuma_porta_respondeu and url_para_abrir:
        return _abrir_chrome_e_esperar_login(url_para_abrir)

    if dominio_esperado:
        raise RuntimeError(
            f"Nao encontrei nenhuma aba do eproc no dominio esperado '{dominio_esperado}' aberta nas portas "
            f"{PORTAS_CANDIDATAS}. Abra e faca o login manual (certificado + PIN) no eProc do estado correto "
            "pra esse cliente antes de rodar este script."
        )
    raise RuntimeError(
        f"Nao encontrei nenhuma aba com 'eproc' na URL aberta nas portas {PORTAS_CANDIDATAS}. "
        "Faca o login manual (certificado + PIN) e deixe a tela 'Painel do Advogado' aberta antes de rodar este script "
        "(e confirme em qual porta o Chrome foi aberto, se usou --remote-debugging-port diferente do padrao)."
    )


def clicar_peticao_inicial(driver):
    link = WebDriverWait(driver, 15).until(
        EC.element_to_be_clickable((By.XPATH, "//a[@aria-label='Petição Inicial']"))
    )
    link.click()
    log("'Peticao Inicial' clicado.")
    WebDriverWait(driver, 15).until(EC.title_contains("1 de 5"))
    log(f"OK: chegou na etapa 1/5. Titulo: {driver.title}")


# ---------------------------------------------------------------------
# Etapa 1/5 - Informacoes do processo
# ---------------------------------------------------------------------

def _determinar_termo_localidade_sp(driver, dados, log):
    """
    So pra clientes de Sao Paulo (dados['uf'] == 'SP'): determina o termo
    de busca certo pro combo 'Localidade Judicial' do eproc-TJSP USANDO A
    REGRA OFICIAL da Comarca da Capital (Resolucao no 2/1976-TJSP - ver
    tj_catalog.json/SP/regra_foro_capital), em vez do Foro/Regional citado
    no cabecalho da minuta (o que preencher_etapa1 usa pra TODOS os outros
    tribunais).

    CONFIRMADO AO VIVO em 2026-08-02 (cliente Jose Carlos Duarte Aureliano)
    que, especificamente pra SP, confiar no cabecalho da minuta e ERRADO:
    a minuta citava 'CENTRAL', mas o combo 'Localidade Judicial' do
    eproc-TJSP tem VARIAS entradas com 'Central' no nome (ex.: 'São Paulo
    - Central Cível', 'São Paulo - Foro Central Criminal Barra Funda',
    'São Paulo - JEC Central - Vergueiro', 'Foro Central - Fazenda
    Pública/Acidentes') - um match por substring solto em 'CENTRAL' (o
    mecanismo generico de preencher_etapa1) acabou selecionando a ERRADA
    (Fazenda Pública/Acidentes), quando o valor da causa (R$88.003,31,
    entre 40 e 500 salarios minimos) e o CEP do autor mandavam pro Foro
    REGIONAL de Santo Amaro - nem Central nenhum.

    Reusa tj_browser.consultar_foro_regional_por_cep_tjsp (mesma
    ferramenta oficial do TJSP ja usada pro e-SAJ) - abre e fecha uma aba
    nova, nao mexe na aba do eproc que estiver em andamento. Retorna 'Central
    Civel' (acima de 500 SM) ou o nome do Foro Regional (ex.: 'Santo
    Amaro', consultado pelo CEP do autor) - None se nao conseguir
    determinar (sem CEP, ou consulta falhou), pra preencher_etapa1 cair no
    fallback generico (Foro/Regional da minuta, depois cidade).
    """
    valor_causa_float = tj_browser._valor_causa_para_float(dados["valor_causa"])
    limite_central = tj_browser.LIMITE_SM_FORO_CENTRAL * tj_browser.SALARIO_MINIMO_NACIONAL_2026

    if valor_causa_float > limite_central:
        log(f"   SP: valor da causa R$ {valor_causa_float:,.2f} > {tj_browser.LIMITE_SM_FORO_CENTRAL} salarios "
            f"minimos (R$ {limite_central:,.2f}) - Foro Central Civel.")
        return "Central Civel"

    cep_autor = dados.get("cep_autor")
    if not cep_autor:
        log("   AVISO: SP sem CEP do autor extraido da minuta - nao da pra aplicar a regra oficial de Foro "
            "Central/Regional, caindo pro fallback generico.")
        return None

    return tj_browser.consultar_foro_regional_por_cep_tjsp(driver, cep_autor, log=log)


def _candidatos_termo_localidade(foro_regional):
    """
    A partir do Foro/Regional extraido do cabecalho da minuta (ex.:
    'CENTRAL', 'REGIONAL IX — VILA PRUDENTE' em SP, 'REGIONAL DO MÉIER' no
    RJ), gera candidatos de termo de busca pra combo 'Localidade Judicial',
    do mais pro menos especifico - o texto exato da opcao no combo varia
    por tribunal (SP historicamente usa o numero romano do Foro Regional;
    RJ usa o nome do bairro), entao tenta varios formatos em vez de um so:
      1. O foro_regional inteiro, como veio.
      2. Se vier no formato SP 'REGIONAL <numero romano> — <bairro>', o
         numero romano sozinho (ex.: 'IX') e o nome do bairro sozinho
         (ex.: 'VILA PRUDENTE').
      3. Se vier no formato 'REGIONAL DO/DA/DE <bairro>' (sem numero
         romano, ex.: RJ), so o nome do bairro (ex.: 'MÉIER').
    """
    candidatos = [foro_regional]

    m_regional = re.match(r"REGIONAL\s+(.+)", foro_regional, re.IGNORECASE)
    if m_regional:
        resto = m_regional.group(1).strip()

        # So trata como "numero romano" se vier seguido de travessao/hifen -
        # formato historico de SP ('IX — VILA PRUDENTE'). Sem essa exigencia,
        # a letra 'D' de 'DO/DA' (formato do RJ) seria confundida com o
        # numeral romano 500.
        m_romano = re.match(r"^([IVXLCDM]+)\s*[—\-]\s*(.+)$", resto, re.IGNORECASE)
        if m_romano:
            candidatos.append(m_romano.group(1))
            candidatos.append(m_romano.group(2).strip())
        else:
            nome_bairro = re.sub(r"^D[AEO]\s+", "", resto, flags=re.IGNORECASE).strip()
            if nome_bairro:
                candidatos.append(nome_bairro)

    vistos = set()
    unicos = []
    for c in candidatos:
        c_norm = verificar_minuta._sem_acento(c).upper().strip()
        if c_norm and c_norm not in vistos:
            vistos.add(c_norm)
            unicos.append(c)
    return unicos


# Localidades judiciais especializadas que jamais podem receber uma acao
# civel comum de Ludopatia. Em 2026-08-04, Samuel Werick de Azevedo foi
# distribuido para a 1a Vara de Familia de Resende. O log antigo guardou
# apenas value=399, mas o algoritmo aceitava qualquer primeira opcao que
# contivesse "Resende", inclusive Familia.
TERMOS_PROIBIDOS_LOCALIDADE_EPROC = (
    "GARANTIA",
    "CRIMINAL",
    "PENAL",
    "JUIZADO",
    "JEC",
    "FAMILIA",
    "ORFAOS",
    "SUCESSOES",
    "INFANCIA",
    "JUVENTUDE",
    "IDOSO",
    "FAZENDA PUBLICA",
    "EMPRESARIAL",
    "REGISTRO PUBLICO",
    "ACIDENTE DO TRABALHO",
    "VIOLENCIA DOMESTICA",
)


def _localidade_eproc_proibida(texto):
    texto_norm = verificar_minuta._sem_acento(texto).upper()
    return next(
        (termo for termo in TERMOS_PROIBIDOS_LOCALIDADE_EPROC if termo in texto_norm),
        None,
    )


def _filtrar_localidades_eproc_seguras(opcoes):
    return [(valor, texto) for valor, texto in opcoes if not _localidade_eproc_proibida(texto)]


def _proibir_localidade_eproc_especializada(texto):
    termo = _localidade_eproc_proibida(texto)
    if termo:
        raise RuntimeError(
            "BLOQUEIO DE SEGURANCA: Localidade Judicial especializada "
            f"proibida para esta acao ('{texto}', termo detectado: '{termo}'). "
            "O processo NAO pode avancar nem ser protocolado."
        )


def _escolher_localidade_eproc_por_cidade(opcoes_seguras, cidade):
    """
    Prefere o nome generico exato da cidade/vara; nunca pega simplesmente
    a primeira substring quando mais de uma opcao segura ainda coincide.
    """
    cidade_norm = verificar_minuta._sem_acento(cidade).strip().upper()
    candidatos = [
        (valor, texto)
        for valor, texto in opcoes_seguras
        if cidade_norm in verificar_minuta._sem_acento(texto).upper()
    ]
    preferencias_exatas = {
        cidade_norm,
        f"VARA DE {cidade_norm}",
        f"COMARCA DE {cidade_norm}",
    }
    exatos = [
        (valor, texto)
        for valor, texto in candidatos
        if verificar_minuta._sem_acento(texto).strip().upper() in preferencias_exatas
    ]
    if len(exatos) == 1:
        return exatos[0][0]
    if len(candidatos) == 1:
        return candidatos[0][0]
    if len(candidatos) > 1:
        raise RuntimeError(
            f"BLOQUEIO DE SEGURANCA: cidade '{cidade}' corresponde a varias "
            f"Localidades Judiciais seguras: {[texto for _, texto in candidatos]}. "
            "Nao vou escolher a primeira opcao nem protocolar no escuro."
        )
    return None


def preencher_etapa1(driver, dados):
    log("=" * 70)
    log("ETAPA 1/5 - Informacoes do processo")

    # Valor da Causa e preenchido PRIMEIRO (pedido do usuario 2026-07-30) -
    # antes o preenchimento das combos vinha primeiro; o campo de texto em
    # si nao depende de nenhuma combo ja estar selecionada.
    campo_valor = driver.find_element(By.ID, "txtValorCausa")
    campo_valor.clear()
    campo_valor.send_keys(dados["valor_causa"].replace(".", ""))
    log(f"Valor da causa preenchido: {dados['valor_causa']} (1o campo preenchido).")

    sel_local = Select(driver.find_element(By.ID, "selLocalidadeJudicial"))
    opcoes_local_todas = [(o.get_attribute("value"), o.text) for o in sel_local.options]

    # Varas/regionais ESPECIALIZADAS (nao servem pra uma acao civil comum
    # tipo Ludopatia) que aparecem misturadas na mesma combo de Localidade
    # Judicial em alguns tribunais - ex.: eproc-TJSC lista 'Regional de
    # Garantias - Florianópolis' (vara CRIMINAL/inquéritos) ANTES da
    # comarca civel comum 'Florianópolis' na mesma combo, e um match por
    # substring pegava a errada por vir primeiro na lista (confirmado ao
    # vivo pelo usuario 2026-07-31 - "esquece das garantias"). Filtra ESSAS
    # opcoes fora ANTES de qualquer uma das 3 tentativas de match abaixo,
    # pra nunca selecionar uma vara especializada por engano.
    #
    # 'JUIZADO' adicionado em 2026-08-02 apos ERRO REAL JA PROTOCOLADO
    # (eproc-TJSP, cliente José Carlos Duarte Aureliano, processo
    # 4063455-54.2026.8.26.0002): a busca SP por 'SANTO AMARO' (ver
    # _determinar_termo_localidade_sp) bateu com 'São Paulo - Regional II
    # - Santo Amaro - Juizado Especial Cível' (que TAMBEM contem 'Santo
    # Amaro' no texto) em vez da vara Civel comum, mandando um caso de
    # R$88.003,31 (bem acima do teto de 40 salarios minimos do JEC) pro
    # Juizado Especial por engano - JEC e SEMPRE uma OPCAO do autor,
    # NUNCA o default automatico (Lei 9.099/95 - ver
    # tj_catalog.json/SP/regra_foro_capital/ate_40_sm).
    opcoes_local = _filtrar_localidades_eproc_seguras(opcoes_local_todas)
    opcoes_rejeitadas = [
        texto for _, texto in opcoes_local_todas if _localidade_eproc_proibida(texto)
    ]
    if opcoes_rejeitadas:
        log(
            "Localidades especializadas removidas da selecao automatica: "
            f"{opcoes_rejeitadas}."
        )

    # Regra de negocio do escritorio (confirmada 2026-07-31): a peticao
    # SEMPRE vai pra mesma regional/foro que consta na minuta - nunca
    # redirecionar pra outra regional (ex.: foro central da capital) so
    # porque a arvore de assuntos dessa regional nao tem 'Dano material'/
    # 'Jogo'. Pra esse caso, preencher_etapa2 cai num 3o fallback generico
    # dentro de 'Direito Civil' na MESMA regional, em vez de trocar de foro.
    alvo_local = None

    # SP e um caso especial (ver _determinar_termo_localidade_sp): a regra
    # de negocio "sempre confiar no Foro/Regional da minuta" abaixo NAO
    # vale pra Comarca da Capital de SP, ja que essa comarca tem uma regra
    # OFICIAL propria (valor da causa + endereco do autor, nao a escolha
    # de quem redigiu a minuta) e o combo tem varias entradas ambiguas com
    # 'Central' no nome. Roda ANTES do resto da cascata - se determinar um
    # termo e achar no combo, pula toda a logica generica abaixo.
    if dados.get("uf") == "SP":
        termo_sp = _determinar_termo_localidade_sp(driver, dados, log)
        if termo_sp:
            termo_norm = verificar_minuta._sem_acento(termo_sp).upper()
            alvo_local = next(
                (v for v, t in opcoes_local if termo_norm in verificar_minuta._sem_acento(t).upper()), None
            )
            if alvo_local:
                log(f"Localidade (SP) casada pela regra oficial de Foro Central/Regional: '{termo_sp}'.")
            else:
                log(f"   AVISO: regra oficial de SP determinou '{termo_sp}' mas essa opcao nao apareceu no "
                    "combo - caindo pro fallback generico (Foro/Regional da minuta, depois cidade).")

    if not alvo_local and dados["foro_regional"]:
        for termo in _candidatos_termo_localidade(dados["foro_regional"]):
            termo_norm = verificar_minuta._sem_acento(termo).upper()
            alvo_local = next(
                (v for v, t in opcoes_local if termo_norm in verificar_minuta._sem_acento(t).upper()), None
            )
            if alvo_local:
                log(f"Localidade casada pelo Foro/Regional '{dados['foro_regional']}' (termo de busca: '{termo}').")
                break

    # Fallback pelo BAIRRO do endereco do cliente (ex.: 'Cachambi'), so
    # quando a minuta NAO menciona Foro/Regional nenhum no cabecalho (visto
    # ao vivo: TJRJ, cliente Samuel Santos de Oliveira - o cabecalho so diz
    # 'COMARCA DO RIO DE JANEIRO', sem citar Foro/Regional, e a cidade
    # sozinha 'Rio de Janeiro' nao bate com NENHUMA opcao do combo, ja que
    # a Comarca da Capital do RJ so lista Foruns Regionais por bairro).
    # NAO e uma troca arbitraria de regional (a regra do escritorio de
    # 2026-07-31 continua valendo) - o bairro e parte do MESMO endereco
    # que ja consta na minuta, e e exatamente o dado que determina qual
    # Foro Regional realmente cobre aquele cliente.
    if not alvo_local and dados.get("bairro"):
        bairro_norm = verificar_minuta._sem_acento(dados["bairro"]).upper()
        alvo_local = next(
            (v for v, t in opcoes_local if bairro_norm in verificar_minuta._sem_acento(t).upper()), None
        )
        if alvo_local:
            log(f"Localidade casada pelo BAIRRO do endereco '{dados['bairro']}' (minuta nao citava Foro/Regional no cabecalho).")

    if not alvo_local and dados["cidade"]:
        alvo_local = _escolher_localidade_eproc_por_cidade(
            opcoes_local, dados["cidade"]
        )

    # Fallback pelo MUNICIPIO OFICIAL do CEP (ViaCEP), quando a cidade
    # extraida da minuta nao bate com nenhuma opcao do combo. Pedido
    # explicito do usuario 2026-08-07, depois de um caso real (cliente
    # Lilian Vilas Boas Vieira): a minuta descreve o endereco como "área
    # rural do Município de Andradas" (frase legitima e completa, mas bem
    # mais longa que o nome limpo "Andradas" listado no combo) - nenhuma
    # substring bate. Em vez de mapear comarca por comarca na mao, resolve
    # o nome OFICIAL do municipio pelo CEP (fonte generica, vale pra
    # qualquer UF) e tenta o mesmo casamento de novo com esse nome limpo.
    if not alvo_local and dados.get("cep_autor"):
        municipio_cep = extrair_endereco.resolver_municipio_por_cep(dados["cep_autor"], log=log)
        if municipio_cep and verificar_minuta._sem_acento(municipio_cep).upper() != verificar_minuta._sem_acento(dados["cidade"] or "").upper():
            alvo_local = _escolher_localidade_eproc_por_cidade(opcoes_local, municipio_cep)
            if alvo_local:
                log(f"Localidade casada pelo municipio oficial do CEP {dados['cep_autor']} (ViaCEP): '{municipio_cep}' "
                    f"(minuta descrevia a cidade como '{dados['cidade']}').")

    if not alvo_local:
        raise RuntimeError(
            f"Nao encontrei a Localidade Judicial para cidade='{dados['cidade']}' "
            f"foro_regional='{dados['foro_regional']}' entre as opcoes do combo."
        )

    texto_localidade_escolhida = next(t for v, t in opcoes_local_todas if v == alvo_local)
    _proibir_localidade_eproc_especializada(texto_localidade_escolhida)
    verificar_minuta.proibir_juizado_especial(texto_localidade_escolhida, log=log)

    sel_local.select_by_value(alvo_local)
    # Relê a selecao real depois do evento do portal. Nunca confia somente
    # no value solicitado: AJAX ou valores duplicados podem trocar o item.
    texto_localidade_confirmada = sel_local.first_selected_option.text
    valor_localidade_confirmada = sel_local.first_selected_option.get_attribute("value")
    _proibir_localidade_eproc_especializada(texto_localidade_confirmada)
    if valor_localidade_confirmada != alvo_local:
        raise RuntimeError(
            "BLOQUEIO DE SEGURANCA: o eProc nao manteve a Localidade Judicial "
            f"solicitada (pedido value={alvo_local}; confirmado "
            f"value={valor_localidade_confirmada}, texto='{texto_localidade_confirmada}')."
        )
    log(
        "Localidade Judicial selecionada e confirmada: "
        f"'{texto_localidade_confirmada}' (value={valor_localidade_confirmada})."
    )
    driver._vitorbot_localidade_judicial_confirmada = texto_localidade_confirmada

    sel_rito = _esperar_select_populado(driver, "selRitoProcesso")
    sel_rito.select_by_value(VALOR_RITO_ORDINARIO)
    log("Rito = RITO ORDINARIO (COMUM).")

    sel_area = _esperar_select_populado(driver, "selIdGrupoCompetencia")
    opcoes_area = [(o.get_attribute("value"), o.text) for o in sel_area.options]
    # Casa pelo TEXTO da opcao ("Civel"), nunca por um VALUE fixo - o value
    # do placeholder ("-- Selecione uma area --") varia por tribunal (ex.:
    # "-1" no eproc-TJSP/TJSC, mas confirmado ao vivo em 2026-07-30 que o
    # eproc-TJRJ usa outro value pro placeholder) e um value fixo errado
    # nao da erro nenhum, so deixa a combo sem selecionar nada (bug real:
    # Area ficou vazia no eproc-TJRJ, cliente Samuel Santos de Oliveira).
    alvo_norm = verificar_minuta._sem_acento("Cível")
    valor_area = next((v for v, t in opcoes_area if verificar_minuta._sem_acento(t) == alvo_norm), None)
    if not valor_area:
        candidatos = [(v, t) for v, t in opcoes_area if t.strip() and alvo_norm in verificar_minuta._sem_acento(t)]
        if candidatos:
            valor_area = candidatos[0][0]
    if not valor_area:
        raise RuntimeError(
            "PAROU: a Area 'Civel' nao esta disponivel pra essa comarca "
            "(mesmo problema ja visto no eproc-TJPR - competencia ainda nao migrada). "
            "NAO decidi ir para outro sistema (e-SAJ/PJe/Projudi) sozinho - "
            f"avise o usuario. Opcoes de Area encontradas: {opcoes_area}"
        )
    sel_area.select_by_value(valor_area)
    log(f"Area = Civel (value='{valor_area}').")

    sel_classe = _esperar_select_populado(driver, "selIdClasseJudicial")
    opcoes_classe = [o.get_attribute("value") for o in sel_classe.options]
    if VALOR_CLASSE_PROCEDIMENTO_COMUM_CIVEL not in opcoes_classe:
        raise RuntimeError(
            f"PAROU: opcao de Classe '{VALOR_CLASSE_PROCEDIMENTO_COMUM_CIVEL}' "
            f"(PROCEDIMENTO COMUM CIVEL) nao encontrada. Opcoes disponiveis: {opcoes_classe}"
        )
    sel_classe.select_by_value(VALOR_CLASSE_PROCEDIMENTO_COMUM_CIVEL)
    log("Classe = PROCEDIMENTO COMUM CIVEL.")
    # Selecionar a Classe dispara carregaTipoAcao() (AJAX) - sem um
    # elemento novo obvio pra esperar aqui, mantem uma pausa curta de
    # seguranca antes de seguir pro Sigilo.
    time.sleep(1.5)

    # IMPORTANTE: selecionar Area/Classe reseta o Sigilo pra 'Sem Sigilo' -
    # por isso o Sigilo e definido por ULTIMO, logo antes de 'Proxima'.
    sel_sigilo = Select(driver.find_element(By.ID, "selIdSigilo"))
    sel_sigilo.select_by_value(VALOR_SIGILO_SEGREDO_JUSTICA)
    log("Sigilo = Segredo de Justica (definido por ultimo, depois de Area/Classe).")

    botao = driver.find_element(By.ID, "btnSalvar")
    if not botao.is_enabled():
        raise RuntimeError("Botao 'Proxima' da etapa 1 esta desabilitado - algum campo obrigatorio deve estar faltando.")
    botao.click()
    log("'Proxima >' (etapa 1) clicado.")

    WebDriverWait(driver, 15).until(EC.title_contains("2 de 5"))
    log(f"OK: chegou na etapa 2/5. Titulo: {driver.title}")


# ---------------------------------------------------------------------
# Etapa 2/5 - Assuntos
# ---------------------------------------------------------------------

def _buscar_e_incluir_assunto(driver, texto_assunto, codigo_esperado, log, timeout_exato=5, timeout_generico=8):
    """
    Filtra a arvore de assuntos por 'texto_assunto' e inclui o PRIMEIRO
    assunto disponivel pra incluir (elemento id="imgIncluirNNN" presente
    na arvore filtrada, mesmo que so visivel no hover). Se
    'codigo_esperado' for informado, tenta achar ESSE codigo especifico
    primeiro (rapido - 'timeout_exato' segundos - ha irmaos homonimos na
    arvore do eproc-TJSP com o mesmo texto e codigos diferentes, NUNCA
    usar so o texto pra desambiguar), so caindo pro "primeiro que
    aparecer" (generico - 'timeout_generico' segundos) se esse codigo
    especifico nao existir nessa arvore/tribunal.

    Atualizado em 2026-07-31 (pedido do usuario apos testar ao vivo pela
    manha): removida a expansao manual da arvore pasta-por-pasta (caminho
    fixo tipo "Direito Civil > Responsabilidade civil > (022002)") - esse
    caminho varia (e as vezes nem existe, ex.: "Obrigacoes" nao era uma
    folha de verdade no eproc-TJRJ) por tribunal e ate por horario do dia
    (o proprio usuario notou que o site fica instavel em certos horarios).
    Falha RAPIDO agora e deixa quem chama (preencher_etapa2) decidir o
    proximo passo, em vez de insistir por dezenas de segundos.

    Retorna o CODIGO (str) do assunto incluido se conseguiu, None se nada
    apareceu a tempo - o codigo (truthy) e usado por preencher_etapa2 tanto
    como sinal de sucesso (o antigo True/False) quanto pra confirmar
    depois que o codigo realmente apareceu na tabela de "Assuntos
    selecionados" (fecha uma race condition - ver preencher_etapa2).
    """
    # Pedido explicito do usuario 2026-08-07: minimo de 3 tentativas de
    # formas diferentes antes de desistir - nunca so uma unica passada de
    # filtro/leitura da arvore. Cada tentativa refaz o filtro do zero
    # (nao reusa referencias de elemento antigas, que podem ter ficado
    # stale se o jstree recriou o DOM entre tentativas) e da uma folga
    # crescente pro AJAX/jstree carregar.
    candidatos = None
    ultimo_erro_filtro = None
    for tentativa_filtro in range(1, 4):
        try:
            campo = driver.find_element(By.ID, "txtFiltroPesquisa")
            campo.clear()
            campo.send_keys(texto_assunto)
            driver.find_element(By.ID, "btnFiltrar").click()
            log(f"Busca por assunto '{texto_assunto}' filtrada (tentativa {tentativa_filtro}/3) - aguardando a arvore (jstree) carregar...")
            if tentativa_filtro > 1:
                time.sleep(1.0 * tentativa_filtro)  # folga crescente pra AJAX lento
            break
        except Exception as e:
            ultimo_erro_filtro = e
            log(f"   AVISO: tentativa {tentativa_filtro}/3 de filtrar assunto '{texto_assunto}' falhou: {_mensagem_curta(e)}")
            time.sleep(0.5)
    else:
        log(f"   AVISO: nao consegui nem filtrar a arvore de assuntos por '{texto_assunto}' apos 3 tentativas: {_mensagem_curta(ultimo_erro_filtro)}")
        return None

    codigo = None

    if codigo_esperado:
        try:
            WebDriverWait(driver, timeout_exato).until(
                lambda d: d.execute_script(
                    "return document.getElementById(arguments[0]) !== null;", f"imgIncluir{codigo_esperado}"
                )
            )
            codigo = codigo_esperado
        except Exception:
            pass

    if not codigo:
        # JS coleta TODOS os "imgIncluirNNN" visiveis apos o filtro, com o
        # caminho completo da arvore (li > a de cada ancestral) e se o
        # proprio no e um MATCH real da busca (classe 'jstree-search',
        # convencao padrao do plugin de busca do jstree) ou so uma pasta
        # ancestral mostrada pra dar contexto ao resultado.
        #
        # BUG REAL confirmado ao vivo em 2026-08-07 (cliente Andreza Souza
        # Rocha, eproc-TJMG): a versao anterior pegava cegamente o
        # PRIMEIRO "[id^='imgIncluir']" em ordem de DOM - como pastas
        # ancestrais (ex.: "Licenças", categoria pai) tambem tem esse
        # icone disponivel e aparecem ANTES de seus filhos no DOM, a busca
        # por "Jogo" as vezes incluia a pasta "Licenças, Atos
        # Administrativos, Direito Administrativo..." em vez da folha real
        # "Jogo e Aposta" (Direito Civil) - GOL, mas o assunto errado,
        # levando a competencia pra um ramo nao-civel e travando a
        # validacao de Competencia logo em seguida. Agora so considera
        # candidatos que sao MATCH de verdade da busca (nao ancestral de
        # contexto); entre eles, prefere o que tem "CIVIL" no caminho
        # completo (regra universal do projeto: Jogo/Jogo e Aposta sempre
        # vai pra Vara Civel) - so cai pro primeiro match generico se
        # nenhum caminho "civil" existir.
        js_candidatos = """
            var els = Array.from(document.querySelectorAll("[id^='imgIncluir']"));
            return els.map(function(el) {
                var codigo = el.id.substring('imgIncluir'.length);
                var li = el.closest('li');
                var eMatch = false;
                var partes = [];
                var atual = li;
                while (atual) {
                    var a = atual.querySelector(':scope > a, :scope > .jstree-anchor');
                    if (a) {
                        if (a.className && a.className.indexOf('jstree-search') !== -1) { eMatch = true; }
                        partes.unshift(a.textContent.trim());
                    }
                    var pai = atual.parentElement;
                    atual = pai ? pai.closest('li') : null;
                }
                return {codigo: codigo, match: eMatch, caminho: partes.join(' > ')};
            });
        """

        def _candidatos_disponiveis(d):
            resultado = d.execute_script(js_candidatos)
            return resultado if resultado else None

        # Minimo de 3 tentativas (pedido explicito do usuario 2026-08-07):
        # cada uma reexecuta o WebDriverWait do zero, cobrindo tanto o
        # jstree ainda renderizando quanto qualquer StaleElementReference/
        # alerta pontual que derrube a tentativa anterior.
        candidatos = None
        ultimo_erro_candidatos = None
        for tentativa_busca in range(1, 4):
            try:
                candidatos = WebDriverWait(driver, timeout_generico).until(_candidatos_disponiveis)
                break
            except Exception as e:
                ultimo_erro_candidatos = e
                log(f"   AVISO: tentativa {tentativa_busca}/3 de achar assunto disponivel pra '{texto_assunto}' falhou: {_mensagem_curta(e)}")
        if candidatos is None:
            log(f"   AVISO: nenhum assunto disponivel pra incluir apareceu pra '{texto_assunto}' apos 3 tentativas.")
            return None

        matches_reais = [c for c in candidatos if c.get("match")] or candidatos
        escolhido = next(
            (c for c in matches_reais if "CIVIL" in verificar_minuta._sem_acento(c.get("caminho", "")).upper()),
            matches_reais[0],
        )
        codigo = escolhido["codigo"]
        log(f"   Assunto candidato escolhido pra '{texto_assunto}': '{escolhido.get('caminho')}' (codigo={codigo}).")

    # O icone de incluir so fica visivel no hover (CSS) - clicar via
    # Selenium falha ("Escolha um assunto"); chamar a funcao JS direto
    # e o jeito confiavel (confirmado ao vivo 2026-07-28).
    driver.execute_script(f"incluirAssunto('{codigo}')")
    log(f"Assunto incluido via JS: incluirAssunto('{codigo}') (busca: '{texto_assunto}').")
    return codigo


def _confirmar_inclusao_assunto_se_necessario(driver, log, timeout=3):
    """
    Alguns tribunais (confirmado ao vivo no TJRJ) exigem uma confirmacao
    EXTRA depois de selecionar o assunto na arvore: um painel lateral
    mostra o assunto escolhido, um campo 'Glossário:' e um botao 'Incluir'
    (id=btnIncluirAssunto) que precisa ser clicado pra realmente adicionar
    o assunto na lista de "Assuntos incluidos" antes de avancar pra
    'Proxima'. Outros tribunais (ex.: TJSP) nao tem essa etapa extra - o
    incluirAssunto(codigo) via JS ja basta. Detecta pela PRESENCA do botao
    (timeout curto, e so uma checagem local de DOM) e clica se existir; se
    nao aparecer a tempo, segue sem fazer nada (fluxo tipo TJSP).
    """
    try:
        botao = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.ID, "btnIncluirAssunto"))
        )
        botao.click()
        log("OK: botao 'Incluir' (confirmacao extra do assunto, ex.: TJRJ) clicado.")
    except Exception:
        log("OK: nenhuma confirmacao extra de assunto necessaria (ex.: TJSP) - seguindo direto pra 'Proxima'.")


def _fechar_alerta_assunto_ja_cadastrado(driver, log, timeout=3):
    """
    Fecha e RECONHECE COMO SUCESSO o alerta nativo "O Assunto já está
    cadastrado. Verifique a lista abaixo." - BUG REAL confirmado ao vivo
    2026-08-18 (eproc-TJMG, cliente Caique Lucas Campos De Miranda): esse
    alerta aparece quando incluirAssunto() e chamado de novo pra um codigo
    que JA esta na tabela (ex.: uma retomada automatica que nao reconheceu
    o assunto ja incluido em body.text - ver codigo_assunto_ja_usado em
    preencher_etapa2). Antes disso o alerta ficava aberto e bloqueava
    QUALQUER find_element seguinte com UnexpectedAlertPresentException,
    que virava o erro generico e ENGANOSO "codigo nao apareceu na tabela
    de Assuntos selecionados" - escondendo que na verdade o assunto ja
    estava la (nao era falha nenhuma, so uma tentativa redundante).
    Retorna True se o alerta apareceu e confirmava duplicidade (assunto
    CONFIRMADO presente), False se nenhum alerta apareceu (fluxo normal).
    """
    try:
        alerta = WebDriverWait(driver, timeout).until(EC.alert_is_present())
        texto = alerta.text
        alerta.accept()
    except Exception:
        return False
    texto_norm = verificar_minuta._sem_acento(texto or "").upper()
    if "JA ESTA CADASTRADO" in texto_norm or "JA CADASTRADO" in texto_norm:
        log(f"OK: alerta nativo confirmou que o assunto ja estava cadastrado: '{texto}' - aceito, considerado sucesso.")
        return True
    log(f"   AVISO: alerta JS inesperado apos incluir assunto: '{texto}' - aceito, mas nao reconheco como confirmacao de sucesso.")
    return False


def _pagina_tem_erro_duplicidade_eproc(driver):
    """
    True se a pagina atual e a tela de erro NATIVA do eProc "A combinacao
    entre LOCALIDADE, CLASSE, ASSUNTO e COMPETENCIA nao pode resultar em
    mais do que uma ocorrencia" (visto ao vivo 2026-08-07, eproc-TJMG,
    cliente Lilian Vilas Boas Vieira) - um bloqueio do BACKEND quando ha
    mais de um registro de roteamento pra essa combinacao na comarca, nao
    um erro de preenchimento que a automacao possa corrigir preenchendo
    algo diferente no formulario.
    """
    try:
        texto = verificar_minuta._sem_acento(driver.find_element(By.TAG_NAME, "body").text).lower()
    except Exception:
        return False
    return "nao pode resultar em mais do que uma ocorrencia" in texto


def voltar_para_etapa2_via_link(driver, timeout=10):
    """
    Navega de volta pra etapa 2/5 (Assuntos) clicando no LINK do
    breadcrumb 'Assuntos' (ex.: 'Informações do processo >> Assuntos >>
    Partes Autoras >> Partes Rés >> Documentos', visivel no topo do
    wizard) - NUNCA usa driver.back() pra essa retomada especifica.

    BUG REAL confirmado ao vivo 2026-08-08 (eproc-TJSC, cliente Fabricio
    Schmidt da Silva — [REG]): depois do erro nativo de duplicidade
    aparecer DEPOIS da etapa 2 (na 1a consulta de Autor da etapa 3),
    driver.back() as vezes devolve uma copia da etapa 2 que NAO reflete o
    assunto ja incluido server-side (parece servir uma versao em cache de
    ANTES da inclusao via AJAX) - preencher_etapa2 entao nao reconhecia o
    assunto como ja incluido e reincluia ele de NOVO, criando uma SEGUNDA
    entrada "Jogo e aposta" duplicada no lado do SERVIDOR (mesmo sem
    aparecer duplicada no HTML renderizado). Essa duplicidade de ASSUNTO
    (nao de Competencia, como a mensagem de erro sugere) e a causa raiz
    real do erro "a combinacao ... nao pode resultar em mais do que uma
    ocorrencia" se repetindo com QUALQUER Competencia escolhida depois -
    confirmado ao vivo: as DUAS unicas opcoes de Competencia do TJSC pra
    esse Assunto falharam identicamente, ate o usuario testar manualmente
    e descobrir que reincluir o assunto (em vez de so avancar) era o
    problema. Clicar no link do breadcrumb (navegacao de verdade, nao
    cache do historico do navegador) reflete o estado REAL do servidor -
    o mesmo caminho que o usuario confirmou funcionar manualmente.

    Retorna True se confirmou a etapa 2/5 pelo titulo, False se nao achou
    o link ou nao confirmou a tempo (quem chama decide o que fazer -
    nunca finge sucesso).
    """
    candidatos = driver.find_elements(
        By.XPATH,
        "//a[normalize-space(translate(., "
        "'ÁÀÃÂÉÈÊÍÓÔÕÚÇ', 'AAAAEEEIOOOUC'))='Assuntos']",
    )
    if not candidatos:
        log("   AVISO: nao achei o link do breadcrumb 'Assuntos' pra voltar - a etapa 2/5 nao foi recarregada.")
        return False
    try:
        candidatos[0].click()
    except Exception:
        driver.execute_script("arguments[0].click();", candidatos[0])
    try:
        WebDriverWait(driver, timeout).until(EC.title_contains("2 de 5"))
        return True
    except Exception:
        log("   AVISO: cliquei no link 'Assuntos' mas a etapa 2/5 nao confirmou a tempo.")
        return False


def preencher_etapa2(driver, competencias_excluidas=None):
    """
    Retorna True se incluiu Jogo/Aposta ou, se indisponivel, Dano material
    e avancou pra etapa 3/5; False se nenhum dos dois existir. Nunca inclui
    um terceiro assunto generico.
    conseguiu. NUNCA mostra dialogo nem pergunta nada sozinha - quem chama
    (orquestrador_eproc.processar_um_cliente_eproc) e quem decide o que
    fazer com uma falha (pedir ajuda ao advogado, abrir fallback de
    tribunal, pular o cliente ou parar tudo - ver
    orquestrador_eproc._pedir_decisao), unificado num UNICO dialogo pro
    app inteiro.

    IMPORTANTE: a peticao SEMPRE fica na mesma regional/foro da minuta e
    so existem os dois niveis Jogo -> Dano material nessa regional.

    'competencias_excluidas' (set de VALUES, opcional): usado quando esta
    funcao e chamada de NOVO pro mesmo cliente depois de um
    driver.back() vindo do erro de duplicidade detectado DEPOIS da etapa 2
    (ver _consultar_e_incluir_parte/orquestrador_eproc - confirmado ao
    vivo 2026-08-08 que esse erro pode so aparecer na 1a consulta de Autor
    da etapa 3, nao imediatamente ao clicar 'Proxima' aqui) - nunca tenta
    de novo uma Competencia ja comprovadamente ruim pra essa
    Localidade+Classe+Assunto.
    """
    log("=" * 70)
    log("ETAPA 2/5 - Assuntos")

    # Idempotente: se esta funcao ja rodou uma vez pra este cliente e um
    # driver.back() trouxe de volta pra esta mesma tela (assunto ja
    # incluido e salvo server-side na tabela "Assuntos selecionados"),
    # buscar e clicar 'incluirAssunto' de novo arriscaria duplicar a linha
    # - nunca confirmado se isso e inofensivo ou se e a PROPRIA causa do
    # erro "mais do que uma ocorrencia". So pula a busca se o codigo
    # principal ou o de fallback ja estiver visivel na pagina.
    # BUG REAL confirmado ao vivo 2026-08-08 (eproc-TJSC, mesma sessao do
    # cliente Fabricio Schmidt da Silva): CODIGO_ASSUNTO (pro texto
    # "Jogo") e sempre None - o codigo REAL varia por arvore/tribunal e so
    # e conhecido depois de _buscar_e_incluir_assunto resolver
    # dinamicamente (ver docstring dessa funcao). "None in texto" levanta
    # TypeError ("'in <string>' requires string as left operand, not
    # NoneType"), quebrando a etapa 2 inteira ja na 1a chamada, antes
    # mesmo de tentar buscar o assunto. Por isso a checagem de idempotencia
    # usa o codigo REALMENTE incluido, guardado no proprio driver da vez
    # anterior (mesmo padrao de driver._vitorbot_competencia_valor_usada),
    # nunca a constante fixa (que pro assunto principal e sempre None).
    termo_incluido = TEXTO_ASSUNTO
    codigo_assunto_ja_usado = getattr(driver, "_vitorbot_assunto_codigo_incluido", None)
    if codigo_assunto_ja_usado and codigo_assunto_ja_usado in driver.find_element(By.TAG_NAME, "body").text:
        incluido = codigo_assunto_ja_usado
        termo_incluido = getattr(driver, "_vitorbot_assunto_termo_incluido", TEXTO_ASSUNTO)
        log(f"OK: assunto '{termo_incluido}' (codigo {incluido}) ja estava incluido na tabela - nao mexendo.")
    else:
        incluido = _buscar_e_incluir_assunto(
            driver, TEXTO_ASSUNTO, CODIGO_ASSUNTO, log
        )

        if not incluido:
            log(
                f"AVISO: assunto principal '{TEXTO_ASSUNTO}' nao encontrado nesta "
                f"arvore - somente agora tentando o fallback "
                f"'{TEXTO_ASSUNTO_FALLBACK}'."
            )
            incluido = _buscar_e_incluir_assunto(
                driver,
                TEXTO_ASSUNTO_FALLBACK,
                CODIGO_ASSUNTO_FALLBACK,
                log,
            )
            if incluido:
                termo_incluido = TEXTO_ASSUNTO_FALLBACK

        if not incluido:
            log(
                f"AVISO: nem o assunto principal '{TEXTO_ASSUNTO}' nem o fallback "
                f"'{TEXTO_ASSUNTO_FALLBACK}' foram encontrados. Nao vou escolher "
                "outro assunto nem avancar.",
                "ERROR",
            )
            return False

        _confirmar_inclusao_assunto_se_necessario(driver, log)

    # Checa PRIMEIRO se o eProc respondeu com o alerta nativo "O Assunto
    # ja esta cadastrado" (ver _fechar_alerta_assunto_ja_cadastrado) -
    # confirmacao direta de que o assunto ja esta na tabela, sem precisar
    # (nem poder, com o alerta bloqueando find_element) checar o body.text.
    ja_confirmado_por_alerta = _fechar_alerta_assunto_ja_cadastrado(driver, log)

    # 'incluido' guarda o CODIGO do assunto (nao so True/False) - confirma
    # que ele REALMENTE aparece na tabela de "Assuntos selecionados" antes
    # de seguir. Em tribunais sem o botao extra de confirmacao (ex.:
    # TJSP), o codigo ja deveria estar la desde o incluirAssunto() (AJAX
    # ja teve tempo de terminar); em tribunais com o botao (ex.: TJRJ), so
    # aparece de verdade DEPOIS desse clique. Sem essa espera aqui,
    # clicar 'Proxima' logo em seguida podia cair no alert() nativo
    # "Escolha um assunto." mesmo com o assunto certo ja escolhido (visto
    # ao vivo de novo em 2026-07-31) - race condition entre o AJAX de
    # inclusao e o proximo clique, nao falta de assunto de verdade.
    if not ja_confirmado_por_alerta:
        try:
            WebDriverWait(driver, 10).until(lambda d: incluido in d.find_element(By.TAG_NAME, "body").text)
        except Exception:
            log(
                f"AVISO: o codigo '{incluido}' nao apareceu na tabela de Assuntos "
                "selecionados. Nao vou avancar para Partes.",
                "ERROR",
            )
            return False

    log(
        f"OK: assunto confirmado na tabela antes de avancar: busca "
        f"'{termo_incluido}', codigo incluido={incluido}."
    )
    # Guardado no driver pra a checagem de idempotencia no topo desta
    # funcao (ver 'codigo_assunto_ja_usado' acima) reconhecer que o
    # assunto ja foi incluido numa chamada anterior desta MESMA sessao
    # (ex.: depois de um driver.back() por erro de duplicidade de
    # Competencia), sem depender de CODIGO_ASSUNTO (sempre None pro
    # assunto principal "Jogo").
    driver._vitorbot_assunto_codigo_incluido = incluido
    driver._vitorbot_assunto_termo_incluido = termo_incluido

    # BUG REAL confirmado ao vivo em 2026-08-02 (eproc-TJMG, cliente
    # Andreza Souza Rocha): "Cível" sem acento vira "CIVEL" (com E), NAO
    # "CIVIL" (com I) - sao palavras portuguesas DIFERENTES ("cível" =
    # relativo a causas civeis; "civil" = adjetivo generico, so aparece em
    # frases como "Direito Civil"/"Responsabilidade Civil"). Aceita as
    # duas grafias, e rejeita qualquer especializacao proibida.
    termos_competencia_proibidos = (
        "FAMILIA", "ORFAOS", "SUCESSOES", "INFANCIA", "JUIZADO"
    )

    def _competencia_e_civel(texto):
        norm = verificar_minuta._sem_acento(texto or "").upper()
        return ("CIVIL" in norm or "CIVEL" in norm) and not any(
            termo in norm for termo in termos_competencia_proibidos
        )

    # Pedido explicito do usuario (Retry Minimo 3x): o combo de
    # Competencia so aparece/popula por AJAX depois da inclusao do
    # assunto ser confirmada - em momentos de servidor lento isso pode
    # levar mais que 10s, e sem retry aqui a excecao propagava CRUA pra
    # fora de preencher_etapa2 (nunca chegando a tentar selecionar nada),
    # deixando a pagina parada com o assunto ja incluido mas a
    # Competencia intocada.
    sel_comp = None
    ultimo_erro_combo = None
    for tentativa_combo in range(1, 4):
        try:
            sel_comp = Select(WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.ID, "selNumCodCompetencia"))
            ))
            break
        except Exception as e:
            ultimo_erro_combo = e
            log(f"   AVISO: combo de Competencia ainda nao apareceu (tentativa {tentativa_combo}/3): {_mensagem_curta(e)}")
            time.sleep(1.5 * tentativa_combo)
    if sel_comp is None:
        # CONFIRMADO AO VIVO 2026-08-17 (eproc-TJMS, cliente Edvaldo Coelho
        # de Souza): nem todo eProc mostra o combo de Competencia nesta
        # tela (Assuntos, etapa 2/5) - o TJMS simplesmente nao tem esse
        # campo aqui (so arvore de Assuntos + tabela de selecionados),
        # entao esperar por ele so desperdicava 3 tentativas (~45s) antes
        # de desistir. Em vez de tratar como falha, clica 'Proxima'
        # direto - se ALGUM tribunal realmente precisar da Competencia e
        # ela nunca apareceu por erro de verdade, o proprio eProc barra o
        # avanco (fica na etapa 2/5 ou mostra erro nativo), capturado pelo
        # WebDriverWait abaixo igual ao fluxo normal.
        log(
            f"AVISO: combo de Competencia (selNumCodCompetencia) nunca apareceu apos 3 tentativas "
            f"({_mensagem_curta(ultimo_erro_combo)}) - este eProc pode nao ter esse campo nesta tela "
            "(confirmado no TJMS). Avancando direto sem selecionar Competencia."
        )
        driver.find_element(By.ID, "sbmProcessoEtapa2").click()
        log("'Proxima >' (etapa 2, sem Competencia nesta tela) clicado.")

        try:
            WebDriverWait(driver, 15).until(
                lambda d: "3 de 5" in d.title or _pagina_tem_erro_duplicidade_eproc(d)
            )
        except Exception:
            log(
                "AVISO: cliquei em 'Proxima' na etapa 2/5 (Assuntos, sem Competencia nesta tela), mas a "
                "pagina nao avancou pra etapa 3/5 - pode ser lentidao do eproc ou algo na tela que a "
                "automacao nao reconhece.",
                "ERROR",
            )
            return False

        if "3 de 5" in driver.title:
            log(f"OK: chegou na etapa 3/5. Titulo: {driver.title}")
            driver._vitorbot_competencia_valor_usada = None
            return True

        log(
            "AVISO: 'Proxima' na etapa 2/5 (sem Competencia nesta tela) caiu no erro nativo de duplicidade "
            "do eProc - sem combo de Competencia pra trocar, nao ha como tentar outra. Revisar manualmente.",
            "ERROR",
        )
        return False
    opcoes_comp_todas = [(o.get_attribute("value"), o.text) for o in sel_comp.options]
    opcoes_comp = [
        (valor, texto)
        for valor, texto in opcoes_comp_todas
        if valor and texto.strip() and not any(
            termo in verificar_minuta._sem_acento(texto).upper()
            for termo in termos_competencia_proibidos
        )
    ]

    # Monta a lista de candidatos de Competencia em ORDEM de preferencia:
    # 1) a que o proprio eProc ja tiver auto-selecionado a partir do
    #    assunto (se for civel valida) - isso nao e sempre confiavel (um
    #    fallback antigo chegou a produzir "Orfaos e Sucessoes"), so entra
    #    na lista se passar em '_competencia_e_civel'.
    # 2) demais opcoes civeis seguras, na mesma ordem de termos usada
    #    antes ("Cível" forma padrao > "Responsabilidade Civil", visto ao
    #    vivo no eproc-TJSC pro assunto 'Indenizacao por dano material' >
    #    "Civil" generico, ultimo recurso).
    # Guarda TODAS como fallback: o erro nativo do eProc "a combinacao
    # entre Localidade, Classe, Assunto e Competencia nao pode resultar em
    # mais do que uma ocorrencia" (visto ao vivo 2026-08-07, cliente
    # Lilian Vilas Boas Vieira) e um bloqueio do BACKEND quando a
    # Competencia escolhida tem mais de um registro de roteamento pra essa
    # Localidade+Classe+Assunto - trocar pra outra Competencia civel e a
    # unica correcao possivel pela tela.
    candidatos_valor_comp = []
    selecionada = sel_comp.first_selected_option
    valor_atual = selecionada.get_attribute("value")
    ja_preenchida = bool(valor_atual) and valor_atual not in ("-1", "0") and not selecionada.text.strip().lower().startswith("selecione")
    if ja_preenchida and _competencia_e_civel(selecionada.text):
        candidatos_valor_comp.append(valor_atual)
        log(f"Competencia auto-selecionada pelo eProc foi validada como civel: '{selecionada.text}'.")

    for termo in ("Cível", "Responsabilidade Civil", "Civil"):
        alvo_norm = verificar_minuta._sem_acento(termo)
        valor_comp = next((v for v, t in opcoes_comp if verificar_minuta._sem_acento(t) == alvo_norm), None)
        if not valor_comp:
            achados = [v for v, t in opcoes_comp if alvo_norm in verificar_minuta._sem_acento(t)]
            valor_comp = achados[0] if achados else None
        if valor_comp and valor_comp not in candidatos_valor_comp:
            candidatos_valor_comp.append(valor_comp)
    for valor, _texto in opcoes_comp:
        if valor not in candidatos_valor_comp:
            candidatos_valor_comp.append(valor)

    if competencias_excluidas:
        excluidos_desta_lista = [v for v in candidatos_valor_comp if v in competencias_excluidas]
        candidatos_valor_comp = [v for v in candidatos_valor_comp if v not in competencias_excluidas]
        if excluidos_desta_lista:
            log(
                f"Competencia(s) ja testada(s) e recusada(s) pelo eProc com erro de duplicidade nesta "
                f"mesma sessao do cliente, pulando: {excluidos_desta_lista}."
            )

    if not candidatos_valor_comp:
        log(f"AVISO: nenhuma opcao de Competencia civel encontrada (fora as ja excluidas por duplicidade). "
            f"Opcoes seguras: {opcoes_comp}", "ERROR")
        return False

    max_tentativas = min(3, len(candidatos_valor_comp))
    for tentativa, valor_comp in enumerate(candidatos_valor_comp[:max_tentativas], start=1):
        sel_comp = Select(WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.ID, "selNumCodCompetencia"))
        ))
        if sel_comp.first_selected_option.get_attribute("value") != valor_comp:
            sel_comp.select_by_value(valor_comp)
        texto_comp = sel_comp.first_selected_option.text
        if not _competencia_e_civel(texto_comp):
            log(f"AVISO: Competencia '{texto_comp}' nao e civel comum - pulando esse candidato.", "ERROR")
            continue
        log(
            f"Competencia civel selecionada e confirmada (tentativa {tentativa}/{max_tentativas}): "
            f"'{texto_comp}' (value='{valor_comp}')."
        )

        driver.find_element(By.ID, "sbmProcessoEtapa2").click()
        log("'Proxima >' (etapa 2) clicado.")

        try:
            WebDriverWait(driver, 15).until(
                lambda d: "3 de 5" in d.title or _pagina_tem_erro_duplicidade_eproc(d)
            )
        except Exception:
            log(
                "AVISO: cliquei em 'Proxima' na etapa 2/5 (Assuntos), mas a pagina nao avancou pra etapa 3/5 - "
                "pode ser lentidao do eproc ou algo na tela que a automacao nao reconhece.",
                "ERROR",
            )
            return False

        if "3 de 5" in driver.title:
            log(f"OK: chegou na etapa 3/5. Titulo: {driver.title}")
            # BUG REAL confirmado ao vivo 2026-08-08 (eproc-TJSC, cliente
            # Fabricio Schmidt da Silva — [REG]): o erro nativo de
            # duplicidade pode NAO aparecer aqui - so mais tarde, na 1a
            # consulta de Autor da etapa 3 (a validacao do backend parece
            # ser lazy). Guarda o value da Competencia usada no proprio
            # driver (mesmo padrao de _vitorbot_localidade_judicial_
            # confirmada) pra quem chamar (orquestrador_eproc) poder
            # excluir esse value e tentar outra Competencia se o erro so
            # aparecer depois.
            driver._vitorbot_competencia_valor_usada = valor_comp
            return True

        if _pagina_tem_erro_duplicidade_eproc(driver):
            log(
                f"AVISO: o eProc recusou a Competencia '{texto_comp}' com o erro nativo de duplicidade "
                "('a combinacao entre Localidade, Classe, Assunto e Competencia nao pode resultar em mais "
                f"do que uma ocorrencia') - voltando pra etapa 2/5 pra tentar outra Competencia "
                f"(tentativa {tentativa}/{max_tentativas})."
            )
            driver.back()
            try:
                WebDriverWait(driver, 15).until(EC.title_contains("2 de 5"))
            except Exception:
                log("AVISO: voltar da tela de erro nao recarregou a etapa 2/5 a tempo - abortando.", "ERROR")
                return False
            continue

        log("AVISO: 'Proxima' na etapa 2/5 nao avancou e a tela nao e o erro de duplicidade conhecido.", "ERROR")
        return False

    log(
        f"AVISO: nenhuma das {max_tentativas} Competencia(s) civel(is) testada(s) evitou o erro de duplicidade "
        "do eProc (Localidade/Classe/Assunto/Competencia). Revisar manualmente.",
        "ERROR",
    )
    return False


# ---------------------------------------------------------------------
# Etapas 3 e 4 - Partes (autores/reus) - mesmo mecanismo de consulta+incluir
# ---------------------------------------------------------------------

# Orientacao confirmada pela Rayane (estagiaria do Vitor, conversa via
# WhatsApp em 2026-07-31): campos de autodeclaracao (Raca/Etnia,
# Orientacao Sexual, Identidade de Genero etc.) NUNCA aparecem na minuta -
# a pratica do escritorio e sempre marcar "Nao Declarado" (nunca adivinhar
# uma etnia/orientacao especifica so pra passar da validacao do eproc).
# Inclui a flexao FEMININA ('nao declarada'/'nao informada', adicionado em
# 2026-08-02) - 'Raça/Etnia' e substantivo feminino, entao a opcao real do
# combo concorda em genero ('Não Declarada'), o que a lista so-masculina
# original NUNCA batia - o combo ficava sem selecionar nada, um campo
# obrigatorio vazio, mesmo essa funcao ja rodando normalmente.
_TERMOS_NAO_DECLARADO = {
    "nao declarado", "nao declarada", "nao informado", "nao informada",
    "nao especificado", "nao especificada", "nao identificado",
    "nao identificada", "nao consta", "sem informacao", "ignorado",
    "ignorada", "desconhecido", "desconhecida", "nao definido",
    "nao definida", "indefinido", "indefinida", "nao cadastrado",
    "nao cadastrada", "sem declaracao", "sem dados", "n i",
}


def _eh_opcao_nao_identificada(texto):
    normalizado = verificar_minuta._sem_acento(texto or "").strip().lower()
    normalizado = re.sub(r"[\s:;,./()\[\]{}_-]+", " ", normalizado).strip()
    return normalizado in _TERMOS_NAO_DECLARADO


def _valor_select_vazio(valor):
    """
    True se 'valor' (atributo value de um <select>) representa a opcao
    'nada selecionado'/placeholder - o eproc usa varios sentinelas
    diferentes pra isso ('', 'null', '-1', 'x') dependendo do combo, NUNCA
    so string vazia.

    BUG REAL confirmado ao vivo em 2026-08-02 (eproc-TJMG, cliente
    Darmiton Rogerio Almeida Conrado): o combo de Cidade do Endereco usa o
    sentinela 'null' (nao vazio!) - o codigo antigo so testava string
    vazia com .strip(), entao achava que a Cidade ja estava preenchida
    (pulava a selecao) mesmo com 'Nada selecionado' visivel na tela, e o
    clique em 'Incluir' travava com o alert() nativo 'Informe a cidade do
    endereço' (UnexpectedAlertPresentException, acionava o dialogo de
    decisao 'Falha no preenchimento do eProc').
    """
    return (valor or "").strip().lower() in ("", "null", "-1", "x")


def _preencher_combos_nao_declarados(driver, log, log_prefixo=""):
    """
    Varre TODOS os <select> (nao-multiplos) da pagina de Cadastro de
    Pessoa e, pra qualquer um que ainda estiver na opcao vazia/placeholder
    (nunca sobrescreve um combo que ja tem valor - seja pre-preenchido
    pelo eproc ou pela minuta), procura uma opcao de texto "Nao
    Declarado"/"Nao Informado" e seleciona. Generico de proposito (nao
    hardcoda ids especificos como selTipoEtnia/selOrientacaoSexual) - a
    propria presenca dessa opcao no combo ja filtra naturalmente pra
    campos de autodeclaracao; combos que exigem um valor REAL (Localidade,
    UF, Pais, Tipo de Identidade) simplesmente nao tem essa opcao e ficam
    intocados.
    """
    for sel_el in driver.find_elements(By.TAG_NAME, "select"):
        try:
            if (sel_el.get_attribute("multiple") or "").strip():
                continue  # selects multiplos (ex.: Tipo de deficiencia) - regra nao se aplica

            if not _valor_select_vazio(sel_el.get_attribute("value")):
                continue  # ja tem algum valor selecionado - nunca sobrescreve

            opcoes = [(o.get_attribute("value"), o.text) for o in Select(sel_el).options]
            alvo = next(
                (v for v, t in opcoes if _eh_opcao_nao_identificada(t)),
                None,
            )
            if alvo is not None:
                Select(sel_el).select_by_value(alvo)
                nome_campo = sel_el.get_attribute("id") or sel_el.get_attribute("name") or "(sem id)"
                log(f"{log_prefixo}: combo '{nome_campo}' marcado como 'Nao Declarado' (nao consta na minuta).")
        except Exception:
            continue

    # Algumas versões/tribunais exibem autodeclarações como rádio em vez
    # de combo. Só escolhe "Não Declarado" quando NENHUM rádio daquele
    # grupo já está marcado; nunca sobrescreve dado vindo da integração.
    radios_por_nome = {}
    for radio in driver.find_elements(By.CSS_SELECTOR, "input[type='radio']"):
        try:
            # O input real costuma ficar oculto por CSS e o label é o
            # controle visível; por isso não usa radio.is_displayed().
            radios_por_nome.setdefault(
                radio.get_attribute("name") or radio.get_attribute("id"), []
            ).append(radio)
        except Exception:
            continue
    for nome_grupo, radios in radios_por_nome.items():
        try:
            if any(r.is_selected() for r in radios):
                continue
            for radio in radios:
                id_radio = radio.get_attribute("id")
                labels = driver.find_elements(By.CSS_SELECTOR, f"label[for='{id_radio}']") if id_radio else []
                texto = " ".join(label.text for label in labels)
                if (
                    labels
                    and labels[0].is_displayed()
                    and _eh_opcao_nao_identificada(texto)
                ):
                    driver.execute_script("arguments[0].click();", labels[0] if labels else radio)
                    log(f"{log_prefixo}: rádio '{nome_grupo}' marcado como 'Nao Declarado' (nao consta na minuta).")
                    break
        except Exception:
            continue


def _preencher_cadastro_pessoa_fisica(driver, dados_pessoa, log_prefixo):
    """
    Preenche os campos que ficam VAZIOS na tela de Cadastro de Pessoa
    Fisica do eproc mesmo depois da integracao automatica por CPF ja ter
    pre-preenchido Nome/Sexo/Estado Civil/Data de Nascimento/
    Nacionalidade/Endereco (confirmado ao vivo no TJRJ, cliente Samuel
    Santos de Oliveira, 2026-07-31) - com dados ja extraidos da minuta
    (profissao, RG, cidade). NUNCA inventa dado que a minuta nao tem: cada
    campo so e preenchido se 'dados_pessoa' realmente trouxer valor E o
    campo do eproc ainda estiver vazio (nunca sobrescreve o que a
    integracao automatica ja preencheu sozinha).
    """
    if dados_pessoa.get("nome"):
        try:
            try:
                campo_nome = driver.find_element(By.ID, "txtNome")
            except Exception:
                # Fallback: alguns eProcs (visto ao vivo 2026-08-07,
                # eproc-TJMG, cliente Lilian Vilas Boas Vieira - CPF novo,
                # integracao automatica NAO preencheu o Nome) usam outro id
                # pro campo Nome - localiza pelo <label>Nome:</label> em vez
                # de assumir um id fixo.
                campo_nome = driver.find_element(
                    By.XPATH,
                    "//label[normalize-space(text())='Nome:']/following::input[1]",
                )
            if not (campo_nome.get_attribute("value") or "").strip():
                campo_nome.clear()
                campo_nome.send_keys(dados_pessoa["nome"])
                log(f"{log_prefixo}: Nome preenchido a partir da minuta (integracao automatica nao preencheu): "
                    f"'{dados_pessoa['nome']}'.")
        except Exception as e:
            log(f"   AVISO: nao consegui preencher o Nome na tela de cadastro ({log_prefixo}): {_mensagem_curta(e)}")

    if dados_pessoa.get("profissao"):
        try:
            campo = driver.find_element(By.ID, "txtProfissao")
            if not (campo.get_attribute("value") or "").strip():
                # eProc-TJSP rejeita (alert JS "Tamanho do campo excedido") valor
                # com mais de 30 caracteres em txtProfissao - visto ao vivo
                # 2026-08-17, cliente Eder Ferraz de Carvalho, profissao extraida
                # com 2+ segmentos da minuta ("X, Y") passando de 30 chars.
                # send_keys nao respeita maxlength de campos com validacao via
                # JS (so bloqueia maxlength nativo do HTML) - corta aqui antes.
                profissao = dados_pessoa["profissao"][:30].strip(" ,")
                campo.clear()
                campo.send_keys(profissao)
                log(f"{log_prefixo}: Profissao preenchida a partir da minuta: '{profissao}'.")
        except Exception:
            log(f"   AVISO: campo de Profissao nao encontrado na tela de cadastro ({log_prefixo}).")

    if dados_pessoa.get("rg_numero"):
        try:
            sel_tipo_ident = Select(driver.find_element(By.ID, "selTipoIdent"))
            if (sel_tipo_ident.first_selected_option.get_attribute("value") or "X") in ("X", ""):
                sel_tipo_ident.select_by_value("RG")
            campo_ident = driver.find_element(By.ID, "txtIdentPrinc")
            if not (campo_ident.get_attribute("value") or "").strip():
                campo_ident.send_keys(dados_pessoa["rg_numero"])
            if dados_pessoa.get("rg_orgao"):
                campos_compl = driver.find_elements(By.ID, "txtIdentCompl1")
                if campos_compl and not (campos_compl[0].get_attribute("value") or "").strip():
                    campos_compl[0].send_keys(dados_pessoa["rg_orgao"])
            log(f"{log_prefixo}: RG preenchido a partir da minuta: {dados_pessoa['rg_numero']} {dados_pessoa.get('rg_orgao') or ''}.")
        except Exception as e:
            log(f"   AVISO: nao consegui preencher o RG na tela de cadastro ({log_prefixo}): {_mensagem_curta(e)}")

    if dados_pessoa.get("sexo"):
        # BUG REAL confirmado ao vivo 2026-08-18 (eproc-TJMG, cliente
        # Caique Lucas Campos De Miranda): 'selSexo' pode existir no DOM
        # mas ainda NAO estar visivel (ElementNotInteractableException)
        # bem no instante em que esta funcao roda logo apos uma retomada
        # da subpagina de Cadastro de Pessoa Fisica - a subpagina ainda
        # esta terminando de recarregar. Pedido explicito do usuario: dar
        # mais tempo pro campo aparecer, com retry, em vez de so logar
        # AVISO e desistir na primeira tentativa.
        ultimo_erro_sexo = None
        for tentativa_sexo in range(1, 4):
            try:
                sel_sexo = WebDriverWait(driver, 5).until(
                    EC.visibility_of_element_located((By.ID, "selSexo"))
                )
                sel_sexo = Select(sel_sexo)
                if _valor_select_vazio(sel_sexo.first_selected_option.get_attribute("value")):
                    sel_sexo.select_by_value(dados_pessoa["sexo"])
                    log(f"{log_prefixo}: Sexo preenchido a partir da concordancia da minuta ('brasileiro/a'): '{dados_pessoa['sexo']}'.")
                ultimo_erro_sexo = None
                break
            except Exception as e:
                ultimo_erro_sexo = e
                if tentativa_sexo < 3:
                    time.sleep(1.5 * tentativa_sexo)
        if ultimo_erro_sexo:
            log(f"   AVISO: nao consegui preencher o Sexo na tela de cadastro ({log_prefixo}) apos 3 tentativas: "
                f"{_mensagem_curta(ultimo_erro_sexo)}")

    # NAO tenta mais selecionar 'selLocalidade' aqui diretamente - BUG REAL
    # confirmado ao vivo em 2026-08-02 (eproc-TJSP, reu PJ 'IDEALIZE
    # MATERIAIS PARA CONSTRUCAO LTDA'): esse id NAO e um campo generico de
    # "Localidade" da pessoa, e sim o MESMO combo de Cidade do bloco de
    # Endereco - e uma combo em CASCATA que so fica com opcoes reais/
    # interativa DEPOIS de 'selUf' ser definido. Tentar usa-lo aqui, antes
    # do UF existir, sempre falhava com ElementNotInteractableException
    # (silenciosamente capturado, so virava um AVISO no log). A selecao de
    # Cidade agora acontece so dentro de _incluir_endereco_pessoa (via
    # _selecionar_uf_e_cidade_endereco), na ordem certa (UF primeiro).
    _incluir_endereco_pessoa(driver, dados_pessoa, log_prefixo)


def _concluir_cadastro_pessoa_aberto(driver, dados_pessoa, log_prefixo, tentativas=3):
    """Conclui a subpagina ``pessoa_cadastrar`` e confirma a saida real.

    No TJMG, clicar Salvar com alguma validacao ainda pendente conserva a
    mesma pagina, sem necessariamente gerar alert. Antes o codigo confundia
    a ausencia de ``selTipoPessoa`` nessa subpagina com avancar da etapa 3.
    Esta funcao repassa os campos, tenta salvar tres vezes e so retorna
    depois que a URL/tela realmente deixou o cadastro.
    """
    ultimo_diagnostico = ""
    for tentativa in range(1, max(3, tentativas) + 1):
        _preencher_cadastro_pessoa_fisica(driver, dados_pessoa, log_prefixo)
        _preencher_combos_nao_declarados(driver, log, log_prefixo)

        botoes = driver.find_elements(By.ID, "btnSalvar") or driver.find_elements(By.NAME, "sbmSalvarPessoa")
        if not botoes:
            raise RuntimeError("PAROU: tela de Cadastro de Pessoa sem botao Salvar conhecido.")

        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", botoes[0]
        )

        try:
            alerta = WebDriverWait(driver, 4).until(EC.alert_is_present())
            texto = alerta.text
            alerta.accept()
            log(f"{log_prefixo}: alerta apos Salvar (tentativa {tentativa}/3): '{texto}' - aceito.")
        except Exception:
            pass

        try:
            WebDriverWait(driver, 12).until(
                lambda d: "acao=pessoa_cadastrar" not in d.current_url.lower()
                and "cadastro de pessoa" not in d.title.lower()
            )
            log(f"{log_prefixo}: Cadastro de Pessoa salvo; retorno ao fluxo da etapa 3 confirmado.")
            return True
        except Exception:
            # Captura mensagens que o eproc deixou na propria pagina. O
            # texto vai para o log e ajuda a mapear outra exigencia do TJ,
            # sem despejar o HTML inteiro nem dados pessoais.
            mensagens = driver.execute_script(
                """
                const sels = ['.alert-danger','.alert-warning','.erro','.error',
                              '.invalid-feedback','.help-block'];
                return [...document.querySelectorAll(sels.join(','))]
                    .filter(e => e.offsetParent !== null && (e.innerText || '').trim())
                    .map(e => e.innerText.trim()).slice(0, 8);
                """
            ) or []
            ultimo_diagnostico = " | ".join(dict.fromkeys(mensagens)) or "nenhuma mensagem de validacao visivel"
            log(
                f"   AVISO: TJ manteve o Cadastro de Pessoa aberto apos Salvar "
                f"(tentativa {tentativa}/3): {ultimo_diagnostico}"
            )
            time.sleep(1.5 * tentativa)

    raise RuntimeError(
        "PAROU: Cadastro de Pessoa Fisica continuou aberto apos 3 tentativas de Salvar. "
        f"Validacao observada: {ultimo_diagnostico}"
    )


def _selecionar_uf_e_cidade_endereco(driver, uf, cidade, log, log_prefixo):
    """
    Seleciona UF (id 'selUf') e Cidade (id 'selLocalidade') do bloco de
    Endereco (Cadastro de Pessoa Fisica/Juridica), quando buscarCEP() NAO
    consegue resolver eles sozinha (comum em cidades pequenas/rurais, cujo
    CEP nao esta na base do webservice usado pelo eproc).

    HISTORICO (3 tentativas anteriores de correcao, todas baseadas em
    heuristica porque o usuario fechava o Chrome antes de eu conseguir
    inspecionar a tela ao vivo): tentaram achar o campo por <label>'Cidade'
    (for=), depois por ancestral-que-contem-'Bairro' (escopo grande
    demais, pegou outras secoes da tela), depois por busca posicional
    'following::select' a partir do input de Bairro. NENHUMA dessas
    chegou a rodar de verdade - o proprio log da 3a tentativa revelou a
    causa raiz completa antes de precisar de uma 4a heuristica.

    CAUSA RAIZ CONFIRMADA AO VIVO em 2026-08-02 (eproc-TJSP, reu PJ
    'IDEALIZE MATERIAIS PARA CONSTRUCAO LTDA', CEP 85930-000/Nova Santa
    Rosa-PR, inspecionado DIRETO no navegador que o usuario deixou
    aberto): os ids REAIS do bloco de Endereco sao fixos e previsiveis -
    selTipoEnd, txtCep, txtEndLog (Logradouro), txtEndNum, txtEndComp,
    txtBairro, selPais, selUf, selLocalidade (Cidade), btnIncEnd. Nenhuma
    heuristica de busca por label/ancestral/posicao era necessaria.

    'selLocalidade' (Cidade) e uma combo em CASCATA que só popula opções
    REAIS depois de 'selUf' ser definido - antes disso ela reporta
    `is_displayed()=False` e Selenium recusa qualquer interacao direta
    (ElementNotInteractableException, era exatamente o erro que aparecia
    quando codigo antigo em _preencher_cadastro_pessoa_fisica tentava
    mexer nela ANTES do UF existir). Depois de selecionar UF, a combo
    populou (confirmado: 400 opcoes de cidades do Parana) e a selecao via
    Select().select_by_value() funcionou normalmente - mesmo com
    is_displayed() ainda reportando False (nao confiar nesse atributo
    pra decidir se pode interagir com esse combo especifico).

    So mexe em cada combo (UF/Cidade) se ainda estiver vazio (nunca
    sobrescreve o que buscarCEP ja tiver preenchido sozinho). Comparacao
    de texto da Cidade e EXATO primeiro (cai pra substring so se sobrar
    uma unica opcao) - mesma logica ja usada em
    tj_browser._selecionar_ui_select_esaj - pra evitar risco de bater
    'SÃO PAULO' com 'SÃO PAULO DO POTENGI'/'DE OLIVENÇA' etc.
    """
    # Pedido explicito do usuario 2026-08-07: NENHUMA interacao com o site
    # do tribunal pode desistir na primeira excecao - minimo de 3
    # tentativas, cada uma com uma estrategia diferente (nunca so repetir
    # cegamente a mesma acao), antes de propagar falha pra quem chama.
    # BUG REAL que motivou isso (eproc-TJSP, cliente Christian mota
    # Garcia): um alert() nativo ("Não existe registro de pessoa com o
    # CPF informado...") apareceu de forma ATRASADA (nao no instante
    # esperado logo apos o Consultar, ja tratado em
    # _consultar_e_incluir_parte, e sim durante a resolucao assincrona do
    # CEP) bem no meio desta funcao - qualquer find_element() seguinte
    # com o alerta aberto quebrava de formas imprevisiveis (chegou a
    # propagar como AttributeError "'NoneType' object has no attribute
    # 'get_attribute'" em vez de UnexpectedAlertPresentException direto).
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            if tentativa == 2:
                # Estrategia 2: fecha qualquer alerta pendente antes de
                # tentar de novo - cobre o caso confirmado ao vivo.
                try:
                    texto_alerta = driver.switch_to.alert.text
                    driver.switch_to.alert.accept()
                    log(f"   AVISO: alerta JS pendente fechado antes da tentativa 2 de UF/Cidade ({log_prefixo}): '{texto_alerta}'.")
                except Exception:
                    pass
            elif tentativa == 3:
                # Estrategia 3: da uma folga maior (2s) pra qualquer AJAX
                # em andamento (buscarCEP/cascata UF->Cidade) terminar de
                # verdade antes de reler os campos do zero.
                time.sleep(2)
            return _selecionar_uf_e_cidade_endereco_impl(driver, uf, cidade, log, log_prefixo)
        except Exception as e:
            ultimo_erro = e
            log(f"   AVISO: tentativa {tentativa}/3 de selecionar UF/Cidade falhou ({log_prefixo}): {_mensagem_curta(e)}")

    log(f"   AVISO: UF/Cidade nao resolvidas apos 3 tentativas ({log_prefixo}): {_mensagem_curta(ultimo_erro)}")
    return False


def _selecionar_uf_e_cidade_endereco_impl(driver, uf, cidade, log, log_prefixo):
    sel_uf_el = driver.find_element(By.ID, "selUf")
    if _valor_select_vazio(sel_uf_el.get_attribute("value")):
        if not uf:
            log(f"   AVISO: UF vazia e minuta nao trouxe UF pra selecionar ({log_prefixo}) - "
                "Cidade nao vai ficar disponivel, Incluir pode travar.")
            return False
        try:
            Select(sel_uf_el).select_by_value(uf.upper())
            log(f"{log_prefixo}: UF do endereço selecionada a partir da minuta: '{uf}'.")
            time.sleep(1.5)  # cascata - Cidade so popula as opcoes reais depois disso
        except Exception as e:
            log(f"   AVISO: nao consegui selecionar a UF '{uf}' no combo 'selUf' ({log_prefixo}): {_mensagem_curta(e)}")
            return False

    sel_cidade_el = driver.find_element(By.ID, "selLocalidade")
    if not _valor_select_vazio(sel_cidade_el.get_attribute("value")):
        return True  # ja preenchida (por buscarCEP ou por uma selecao anterior) - nunca sobrescreve

    if not cidade:
        log(f"   AVISO: minuta nao trouxe Cidade pra selecionar ({log_prefixo}) - Incluir vai travar se for obrigatoria.")
        return False

    cidade_norm = verificar_minuta._sem_acento(cidade).strip().upper()
    opcoes = [(o.get_attribute("value"), o.text) for o in Select(sel_cidade_el).options]
    exato = next((v for v, t in opcoes if verificar_minuta._sem_acento(t).strip().upper() == cidade_norm), None)
    if exato:
        alvo = exato
    else:
        substrings = [v for v, t in opcoes if cidade_norm in verificar_minuta._sem_acento(t).upper()]
        alvo = substrings[0] if len(substrings) == 1 else None

    if not alvo:
        log(f"   AVISO: cidade '{cidade}' nao bateu exato nem unico nas {len(opcoes)} opcoes de 'selLocalidade' "
            f"({log_prefixo}).")
        return False

    Select(sel_cidade_el).select_by_value(alvo)
    log(f"{log_prefixo}: Cidade do endereço selecionada: '{cidade}'.")
    return True


def _incluir_endereco_pessoa(driver, dados_pessoa, log_prefixo):
    """
    Preenche o CEP (aciona a busca automatica do proprio eproc via JS
    buscarCEP(), que normalmente preenche Logradouro/Bairro/UF/Cidade
    sozinho) + Numero, com FALLBACK MANUAL pros campos que buscarCEP nao
    resolver, e clica 'Incluir' (id=btnIncEnd, funcao JS salvarEndereco())
    pra REALMENTE adicionar o endereco na lista da pessoa.

    Compartilhada entre a tela de Cadastro de Pessoa Fisica (autor) e a de
    Cadastro de Pessoa Juridica (reu) - os ids txtCep/txtEndLog/txtEndNum/
    txtBairro/selUf/selLocalidade/btnIncEnd sao do mesmo widget de
    endereco do eproc, reusado (e CONFIRMADO ao vivo) nas duas telas.

    FALLBACK MANUAL adicionado em 2026-08-02 depois de um BUG REAL ao vivo
    (eproc-TJSP, reu 'IDEALIZE MATERIAIS PARA CONSTRUCAO LTDA', CEP
    85930-000/Nova Santa Rosa-PR - cidade pequena/rural): buscarCEP() NAO
    resolveu NADA (Logradouro/Bairro/UF/Cidade ficaram todos vazios,
    "Nada selecionado"), travando com o alert() nativo "Informe o
    logradouro do endereço". A suposicao antiga era que buscarCEP()
    sempre resolvia Logradouro/Bairro/Cidade sozinho - agora, depois de
    esperar a resposta de buscarCEP, se 'txtEndLog' (Logradouro) continuar
    vazio, preenche manualmente com 'dados_pessoa["logradouro"]' (extraido
    da minuta - ver extrair_endereco.extrair_dados_reus/
    extrair_endereco_e_uf_de_texto) e o mesmo pra 'txtBairro' (Bairro) com
    'dados_pessoa["bairro"]'. UF/Cidade sao tratados por
    _selecionar_uf_e_cidade_endereco (cascata UF->Cidade).

    CRITICO (confirmado ao vivo em 2026-08-01, TJSC, cliente Maykson
    Willams - testado diretamente no navegador aberto pelo usuario): so
    preencher os campos de endereco (CEP/Logradouro/Numero/Bairro/Cidade)
    NAO E SUFICIENTE - sem clicar 'Incluir', o clique em 'Salvar' da
    pessoa nao fazia NADA (nem alerta, nem navegava pra frente), porque o
    endereco nunca foi de fato adicionado a lista da pessoa. Esse
    formulario "trava silenciosamente" (Salvar nao clicavel/nao reage) ate
    ter pelo menos um endereco na lista - era a causa raiz do erro
    "no such element: btnProxima" visto depois (o robo achava que tinha
    salvo e saido da tela do cadastro, mas na pratica continuava preso
    ali, sem nunca ter conseguido sair).

    So mexe se 'dados_pessoa' trouxer CEP (sem CEP nao da pra usar a
    busca automatica com confianca) E se NENHUM endereco ja estiver na
    lista da pessoa (nunca duplica, seja de uma tentativa anterior ou de
    integracao automatica que ja trouxe endereco pronto).
    """
    cep = dados_pessoa.get("cep") if dados_pessoa else None
    if not cep:
        return

    try:
        ja_tem_endereco = driver.execute_script(
            r"""
            var linhas = document.querySelectorAll('table tr');
            for (var i = 0; i < linhas.length; i++) {
                var t = linhas[i].innerText || '';
                if ((t.indexOf('Residencial') !== -1 || t.indexOf('Comercial') !== -1) && t.trim().length > 20) {
                    return true;
                }
            }
            return false;
            """
        )
        if ja_tem_endereco:
            log(f"{log_prefixo}: ja existe um endereco incluido na lista - nao mexe.")
            return

        def _consultar_cep_eproc(cep_tentativa):
            campo = driver.find_element(By.ID, "txtCep")
            campo.clear()
            campo.send_keys(cep_tentativa)
            driver.execute_script(
                "buscarCEP(document.getElementById('txtCep').value);"
            )
            limite = time.time() + 8
            while time.time() < limite:
                controle_execucao.verificar_pausa()
                try:
                    alerta = driver.switch_to.alert
                    texto_alerta = alerta.text or ""
                    alerta.accept()
                    texto_norm = verificar_minuta._sem_acento(texto_alerta).upper()
                    if "CEP" in texto_norm and any(
                        termo in texto_norm
                        for termo in ("NAO ENCONTRADO", "INEXISTENTE", "INVALIDO")
                    ):
                        return "nao_encontrado"
                except Exception:
                    pass

                logradouro_atual = (
                    driver.find_element(By.ID, "txtEndLog").get_attribute("value") or ""
                ).strip()
                bairro_atual = (
                    driver.find_element(By.ID, "txtBairro").get_attribute("value") or ""
                ).strip()
                uf_atual = driver.find_element(By.ID, "selUf").get_attribute("value") or ""
                if logradouro_atual or bairro_atual or not _valor_select_vazio(uf_atual):
                    return "resolvido"

                texto_pagina = verificar_minuta._sem_acento(
                    driver.find_element(By.TAG_NAME, "body").text or ""
                ).upper()
                if "CEP" in texto_pagina and any(
                    termo in texto_pagina
                    for termo in ("NAO ENCONTRADO", "INEXISTENTE", "INVALIDO")
                ):
                    return "nao_encontrado"
                time.sleep(0.35)
            return "sem_resultado"

        cep_usado = cep
        resultado_cep = _consultar_cep_eproc(cep_usado)
        if resultado_cep != "resolvido":
            cep_000 = extrair_endereco.cep_com_final_000(cep)
            if cep_000:
                log(
                    f"{log_prefixo}: CEP {cep} não foi encontrado; "
                    f"tentando CEP-base {cep_000}."
                )
                cep_usado = cep_000
                resultado_cep = _consultar_cep_eproc(cep_usado)

        # Trunca pra 50 caracteres (limite REAL confirmado ao vivo em
        # 2026-08-07, eproc-TJSP, cliente Christian mota Garcia): o
        # campo Logradouro tem validacao JS propria do eproc que abre um
        # alert() nativo "Tamanho do campo excedido" INTERROMPENDO o
        # send_keys no meio da digitacao (mid-typing) quando o texto
        # extraido da minuta passa do limite - o alerta fica aberto
        # bloqueando qualquer comando Selenium seguinte, derrubando o
        # cadastro inteiro. O limite REAL observado ao vivo variou entre
        # clientes/campos (50 caracteres pro cliente Christian mota
        # Garcia, 25 pra Viviane Souza Vilas Boas - mesmo tribunal
        # TJSP) - usa o menor dos dois (25) como corte de seguranca
        # universal pra logradouro/numero/bairro, nunca estoura o limite
        # real de nenhum dos dois casos observados.
        LIMITE_CAMPO_ENDERECO = 25

        campo_log = driver.find_element(By.ID, "txtEndLog")
        if not (campo_log.get_attribute("value") or "").strip():
            if dados_pessoa.get("logradouro"):
                logradouro = dados_pessoa["logradouro"]
                if len(logradouro) > LIMITE_CAMPO_ENDERECO:
                    log(f"   AVISO: logradouro '{logradouro}' tem {len(logradouro)} caracteres - truncando pra "
                        f"{LIMITE_CAMPO_ENDERECO} (limite do campo do eproc).")
                    logradouro = logradouro[:LIMITE_CAMPO_ENDERECO]
                campo_log.clear()
                campo_log.send_keys(logradouro)
                log(f"{log_prefixo}: Logradouro preenchido a partir da minuta (buscarCEP não resolveu o CEP "
                    f"'{cep_usado}'): '{logradouro}'.")
            else:
                log(f"   AVISO: Logradouro vazio (buscarCEP nao resolveu) e a minuta nao trouxe logradouro pra "
                    f"preencher manualmente ({log_prefixo}) - Incluir vai travar.")

        campo_num = driver.find_element(By.ID, "txtEndNum")
        if not (campo_num.get_attribute("value") or "").strip():
            # O eproc exige o campo Numero preenchido pra aceitar o
            # 'Incluir' (senao dispara um alert() nativo "Informe o
            # numero do endereco" que trava a pagina - visto ao vivo
            # 2026-08-07, eproc-TJMG, cliente Lilian Vilas Boas Vieira,
            # endereco rural sem numero). O campo tem validacao JS que
            # SO aceita digitos ("Campo Numero permite apenas numeros" -
            # visto ao vivo na mesma sessao, 'S/N' foi rejeitado), entao
            # quando a minuta nao trouxe numero usa '0' (convencao do
            # proprio eproc pra enderecos sem numeracao).
            numero = str(dados_pessoa.get("numero_endereco") or "0")
            campo_num.send_keys(numero[:LIMITE_CAMPO_ENDERECO])

        if dados_pessoa.get("bairro"):
            campo_bairro = driver.find_element(By.ID, "txtBairro")
            if not (campo_bairro.get_attribute("value") or "").strip():
                campo_bairro.send_keys(dados_pessoa["bairro"][:LIMITE_CAMPO_ENDERECO])

        _selecionar_uf_e_cidade_endereco(driver, dados_pessoa.get("uf"), dados_pessoa.get("cidade"), log, log_prefixo)

        def _endereco_apareceu_na_lista(d):
            return d.execute_script(
                r"""
                var linhas = document.querySelectorAll('table tr');
                for (var i = 0; i < linhas.length; i++) {
                    var t = linhas[i].innerText || '';
                    if ((t.indexOf('Residencial') !== -1 || t.indexOf('Comercial') !== -1) && t.trim().length > 20) {
                        return true;
                    }
                }
                return false;
                """
            )

        ultimo_erro_incluir = None
        for tentativa in range(1, 4):
            try:
                botao_incluir_end = WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.ID, "btnIncEnd"))
                )
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'}); arguments[0].click();",
                    botao_incluir_end,
                )
                WebDriverWait(driver, 10).until(_endereco_apareceu_na_lista)
                log(
                    f"{log_prefixo}: endereco incluido e confirmado na lista "
                    f"a partir do CEP consultado ({cep_usado})."
                )
                return
            except Exception as e:
                ultimo_erro_incluir = e
                try:
                    alerta = driver.switch_to.alert
                    texto_alerta = alerta.text
                    alerta.accept()
                    log(
                        f"   Validacao ao incluir endereco ({log_prefixo}, tentativa "
                        f"{tentativa}/3): '{texto_alerta}'."
                    )
                except Exception:
                    pass
                log(
                    f"   AVISO: clique em Incluir endereco nao criou uma linha "
                    f"(tentativa {tentativa}/3) - relendo campos e tentando novamente."
                )
                time.sleep(1.5 * tentativa)

        raise RuntimeError(
            "o endereco foi preenchido, mas nao apareceu na lista apos 3 tentativas de Incluir: "
            f"{_mensagem_curta(ultimo_erro_incluir)}"
        )
    except Exception as e:
        log(f"   AVISO: nao consegui incluir o endereco na tela de cadastro ({log_prefixo}): {_mensagem_curta(e)}")
        raise RuntimeError(
            f"PAROU: endereco obrigatorio de {log_prefixo} nao foi incluido/confirmado: {_mensagem_curta(e)}"
        ) from e


def _consultar_parte_sem_cpf(driver, dados_pessoa, log_prefixo):
    """
    Fallback pro alert nativo "CPF inválido." que o eproc as vezes dispara
    mesmo pra um CPF com digitos verificadores matematicamente corretos
    (confirmado ao vivo 2026-08-08, eproc-TJSC, cliente Fabricio Schmidt
    da Silva — [REG]: bug/particularidade do proprio site, nao erro de
    digitacao - orientacao explicita do usuario). A consulta por CPF nesse
    caso NUNCA vai funcionar - marca o checkbox 'Sem CPF' (sem id fixo
    confirmado, achado pelo texto do <label>) e pesquisa pelo NOME da
    pessoa em 'Pesquisar pelo nome' em vez do documento.

    A pessoa provavelmente ainda nao esta cadastrada no eproc (a consulta
    normal so funciona por CPF/CNPJ) - cai na tela de Cadastro igual ao
    fluxo normal (ver _preencher_cadastro_pessoa_fisica), so que SEM o CPF
    ter sido usado na busca - o AVISO de conferir manualmente se o CPF
    real precisa ser associado ja e logado por quem chama esta funcao.

    Levanta RuntimeError se o checkbox/campo de nome nao forem encontrados
    na tela, ou se 'dados_pessoa' nao tiver o nome da pessoa - nunca clica
    Consultar as cegas sem nada pra pesquisar. Retorna 'incluir' ou
    'cadastrar', mesmo contrato de _achou_resultado_ou_cadastro.
    """
    nome_pessoa = (dados_pessoa or {}).get("nome")
    if not nome_pessoa:
        raise RuntimeError(
            "eproc recusou o CPF como invalido e nao ha nome da pessoa disponivel pra "
            "pesquisar via 'Sem CPF' - revisar manualmente."
        )

    labels_sem_cpf = driver.find_elements(
        By.XPATH,
        "//label[contains(translate(normalize-space(.), "
        "'ÁÀÃÂÉÈÊÍÓÔÕÚÇ', 'AAAAEEEIOOOUC'), 'Sem CPF')]",
    )
    if not labels_sem_cpf:
        raise RuntimeError(
            "PAROU: nao achei o checkbox 'Sem CPF' na tela de consulta de partes - revisar manualmente."
        )
    label_checkbox = labels_sem_cpf[0]
    for_id = label_checkbox.get_attribute("for")
    if for_id:
        campo_checkbox = driver.find_element(By.ID, for_id)
    else:
        campo_checkbox = label_checkbox.find_element(
            By.XPATH, "preceding-sibling::input[@type='checkbox'][1]"
        )
    if not campo_checkbox.is_selected():
        driver.execute_script("arguments[0].click();", campo_checkbox)
    log(f"{log_prefixo}: checkbox 'Sem CPF' marcado - pesquisando por nome ('{nome_pessoa}') em vez de CPF.")

    campos_nome = driver.find_elements(
        By.XPATH,
        "//label[contains(translate(normalize-space(.), "
        "'ÁÀÃÂÉÈÊÍÓÔÕÚÇ', 'AAAAEEEIOOOUC'), 'Pesquisar pelo nome')]/following::input[1]",
    )
    if not campos_nome:
        raise RuntimeError(
            "PAROU: nao achei o campo 'Pesquisar pelo nome' na tela de consulta de partes - revisar manualmente."
        )
    campo_nome = campos_nome[0]
    campo_nome.clear()
    campo_nome.send_keys(nome_pessoa)

    driver.find_element(By.ID, "btnConsultar").click()
    log(f"{log_prefixo}: consultado por nome ('{nome_pessoa}', 'Sem CPF' marcado).")

    def _achou(d):
        try:
            alerta = d.switch_to.alert
            texto = alerta.text
            alerta.accept()
            log(f"   Alerta JS detectado e fechado (consulta por nome): '{texto}'")
        except Exception:
            pass
        if d.find_elements(By.ID, "btnIncluir"):
            return "incluir"
        if d.find_elements(By.ID, "btnVoltar"):
            return "cadastrar"
        return False

    try:
        return WebDriverWait(driver, 12).until(_achou)
    except Exception:
        raise RuntimeError(
            f"PAROU: consulta por nome ('Sem CPF') tambem nao encontrou resultado nem tela de "
            f"cadastro pra {log_prefixo}."
        ) from None


def _consultar_e_incluir_parte(driver, tipo_pessoa, documento, log_prefixo, marcar_principal_sim, dados_pessoa=None):
    """
    marcar_principal_sim: SO se aplica ao autor (marcado como parte
    principal = Sim). Pros reus, a memoria da sessao anterior (Elisa
    Fernandes) NUNCA mencionou marcar Principal - so Consultar + Incluir;
    a tela de reus tem uma coluna extra 'Qualificacao' (ja vem 'REU' por
    padrao) e o combo Principal ja vem 'Nao' - forcar 'Sim' ali e
    semanticamente errado (nao faz sentido 15 reus todos 'principais') e
    na pratica quebrou com ElementNotInteractableException.

    'dados_pessoa' (dict, todos os campos opcionais): pro autor (pessoa
    fisica) traz 'profissao'/'rg_numero'/'rg_orgao'/'cidade' + 'cep'/
    'numero_endereco', usados se a consulta cair na tela de Cadastro de
    Pessoa Fisica (CPF ainda nao registrado no eproc) pra preencher os
    campos que a integracao automatica por CPF deixa vazios (ver
    _preencher_cadastro_pessoa_fisica). Pro reu (pessoa juridica) traz so
    'cep'/'numero_endereco' (extraidos da minuta - ver
    extrair_endereco.extrair_dados_reus), usados se a consulta cair na tela
    de Cadastro de Pessoa Juridica (CNPJ ainda nao registrado no eproc) -
    ver mais abaixo, "resultado == 'cadastrar'". A maioria dos reus
    recorrentes (grandes operadoras) ja esta cadastrada e nunca passa por
    essa tela.
    """
    # A tabela/formulario as vezes ainda esta se reajustando um instante
    # depois do 'Incluir' do reu anterior (mesmo apos o campo de CPF/CNPJ
    # ja ter voltado a ficar vazio) - por isso TODAS as interacoes aqui
    # localizam o elemento de novo dentro de _com_retry_stale, nunca
    # reusando uma referencia pega antes.
    _com_retry_stale(
        driver,
        f"selecionar Tipo Pessoa ({log_prefixo})",
        lambda: Select(driver.find_element(By.ID, "selTipoPessoa")).select_by_value(tipo_pessoa),
    )
    time.sleep(0.5)

    # O campo tem mascara de digitacao (JS formata CPF/CNPJ enquanto
    # digita) - mandar o valor ja formatado com pontos/traco faz a mascara
    # duplicar a pontuacao (ex.: "289.827.378-39" virou "289..82.7.3-78...").
    # Manda so os digitos, deixando a mascara formatar sozinha.
    apenas_digitos = re.sub(r"\D", "", documento)

    def _preencher_documento():
        campo_doc = driver.find_element(By.ID, "txtCpfCnpj")
        campo_doc.clear()
        campo_doc.send_keys(apenas_digitos)

    _com_retry_stale(driver, f"preencher CPF/CNPJ ({log_prefixo})", _preencher_documento)

    _com_retry_stale(
        driver,
        f"clicar Consultar ({log_prefixo})",
        lambda: driver.find_element(By.ID, "btnConsultar").click(),
    )
    log(f"{log_prefixo}: consultado {documento} (digitado como {apenas_digitos}).")

    # Se o CPF/CNPJ nao existe ainda na base do eproc, antes da tela de
    # cadastro aparece um alert() nativo do JS ("empresa nao encontrada")
    # que trava a pagina ate ser fechado - se nao for tratado, qualquer
    # comando Selenium seguinte falha (UnexpectedAlertPresentException) ou
    # o alerta acaba sendo descartado sozinho num estado imprevisivel.
    # Fecha esse alerta (se existir) a cada poll, antes de checar qual
    # tela apareceu: resultado normal ('btnIncluir') ou tela de cadastro
    # ('btnVoltar'). Guarda o texto do ultimo alerta visto (fora da
    # closure) pra diagnosticar se o timeout foi causado por um alerta
    # especifico (ver 'CPF invalido' abaixo).
    ultimo_alerta = {"texto": None}

    def _achou_resultado_ou_cadastro(d):
        try:
            alerta = d.switch_to.alert
            texto = alerta.text
            ultimo_alerta["texto"] = texto
            alerta.accept()
            log(f"   Alerta JS detectado e fechado: '{texto}'")
        except Exception:
            pass
        if d.find_elements(By.ID, "btnIncluir"):
            return "incluir"
        if d.find_elements(By.ID, "btnVoltar"):
            return "cadastrar"
        return False

    # BUG REAL confirmado ao vivo 2026-08-08 (eproc-TJSC, cliente Fabricio
    # Schmidt da Silva — [REG]): o eproc as vezes recusa um CPF com o
    # alert() nativo "CPF inválido." mesmo com digitos verificadores
    # matematicamente corretos (bug/particularidade do proprio site, nao
    # erro de digitacao - confirmado pelo usuario). Nesse caso especifico
    # (so faz sentido pra Pessoa Fisica), a consulta por CPF nunca vai
    # funcionar - orientacao explicita do usuario: marcar o checkbox 'Sem
    # CPF' e pesquisar pelo NOME em vez do documento (ver
    # _consultar_parte_sem_cpf). 'usar_sem_cpf' fica True pelo resto desta
    # chamada pra tambem usar esse caminho na segunda consulta (depois de
    # cadastrar a pessoa - ver mais abaixo), que senao repetiria o mesmo
    # erro usando o CPF de novo.
    usar_sem_cpf = False
    try:
        resultado = WebDriverWait(driver, 12).until(_achou_resultado_ou_cadastro)
    except Exception:
        # BUG REAL confirmado ao vivo 2026-08-08 (eproc-TJSC, cliente
        # Fabricio Schmidt da Silva — [REG]): o erro nativo de duplicidade
        # "a combinacao entre Localidade, Classe, Assunto e Competencia
        # nao pode resultar em mais do que uma ocorrencia" (mesmo bloqueio
        # ja tratado em preencher_etapa2) as vezes so aparece AQUI, na 1a
        # consulta de Autor da etapa 3 - nao imediatamente ao avancar da
        # etapa 2 (validacao lazy do backend). Detecta especificamente
        # esse caso (marcador 'DUPLICIDADE_COMPETENCIA:' no inicio da
        # mensagem) pra orquestrador_eproc saber que precisa voltar pra
        # etapa 2 e tentar outra Competencia, em vez de so re-tentar a
        # mesma consulta numa pagina de erro morta.
        if _pagina_tem_erro_duplicidade_eproc(driver):
            raise RuntimeError(
                "DUPLICIDADE_COMPETENCIA: o eProc bloqueou com 'a combinacao entre Localidade, Classe, "
                "Assunto e Competencia nao pode resultar em mais do que uma ocorrencia' ao consultar "
                f"{log_prefixo} ({documento}) - a Competencia escolhida na etapa 2 nao e segura pra essa "
                "Localidade/Assunto."
            ) from None

        texto_alerta_norm = verificar_minuta._sem_acento(ultimo_alerta["texto"] or "").upper()
        if tipo_pessoa == "PF" and "CPF" in texto_alerta_norm and "INVALID" in texto_alerta_norm:
            log(
                f"   AVISO: eproc recusou {documento} com o alert nativo 'CPF inválido' mesmo com "
                "digitos verificadores matematicamente corretos - marcando 'Sem CPF' e pesquisando "
                "por nome, conforme orientacao do usuario (2026-08-08). CONFERIR MANUALMENTE depois "
                "se o CPF real precisa ser associado a essa parte no eproc."
            )
            resultado = _consultar_parte_sem_cpf(driver, dados_pessoa, log_prefixo)
            usar_sem_cpf = True
        else:
            raise RuntimeError(
                f"PAROU: nao achei o resultado da consulta pra {log_prefixo} ({documento}) - "
                "nem tabela de resultado nem tela de cadastro apareceram."
            ) from None

    if resultado == "cadastrar":
        # CPF/CNPJ ainda nao cadastrado no eproc - em vez de 'Voltar' (que
        # so pula sem incluir), clica 'Salvar' pra cadastrar a pessoa
        # fisica/juridica na base do eproc (confirmado no eproc-TJSP: isso
        # salva, volta pra pagina anterior sozinho e mostra um alert() de
        # confirmacao - aceitar o alerta ja e suficiente, a parte fica
        # incluida no processo junto com as demais). Nao confirmado ainda
        # se 'btnSalvar' e o mesmo id em outros tribunais - se nao achar,
        # loga os botoes disponiveis (pra ajustar depois) e cai no
        # fallback seguro de 'Voltar' (so pula esse CNPJ/CPF) em vez de
        # travar o script inteiro.
        log(f"{log_prefixo}: {documento} NAO cadastrado no eproc - tentando 'Salvar' pra cadastrar.")

        # Se cair na tela COMPLETA de Cadastro de Pessoa Fisica (tem campo
        # de Profissao - confirmado ao vivo no TJRJ, diferente do alert()
        # simples visto no eproc-TJSP), preenche o que a minuta trouxer
        # ANTES de clicar Salvar.
        if dados_pessoa and driver.find_elements(By.ID, "txtProfissao"):
            _preencher_cadastro_pessoa_fisica(driver, dados_pessoa, log_prefixo)
        # Senao, se cair na tela de Cadastro de Pessoa Juridica (reu com
        # CNPJ ainda nao registrado no eproc - nao tem Profissao, mas
        # compartilha o mesmo widget de endereco txtCep/txtEndNum/btnIncEnd
        # da tela de PF - ver _incluir_endereco_pessoa), inclui so o
        # endereco (CEP/numero extraidos da minuta pelo reu - ver
        # extrair_endereco.extrair_dados_reus). AINDA NAO validado ao vivo
        # (nenhum reu processado ate 2026-08-01 caiu nessa tela - os CNPJs
        # ja estavam cadastrados) - se os ids nao baterem, so loga AVISO
        # (ver _incluir_endereco_pessoa) em vez de travar o script.
        elif dados_pessoa and driver.find_elements(By.ID, "txtCep"):
            _incluir_endereco_pessoa(driver, dados_pessoa, log_prefixo)

        # Campos de autodeclaracao (Raca/Etnia, Orientacao Sexual etc.) que
        # a minuta NUNCA traz - marca "Nao Declarado" onde estiver vazio
        # (ver _preencher_combos_nao_declarados). Roda sempre (nao so pro
        # autor) - pra PJ/reu simplesmente nao acha nenhum combo desse tipo
        # e nao faz nada.
        _preencher_combos_nao_declarados(driver, log, log_prefixo)

        # O botao de Salvar nao tem id fixo em todos os tribunais - no
        # eproc-TJSP tinha id='btnSalvar', no eproc-TJSC e um <button
        # name='sbmSalvarPessoa'> sem id. Tenta os dois seletores
        # conhecidos antes de cair no diagnostico.
        botoes_salvar = driver.find_elements(By.ID, "btnSalvar") or driver.find_elements(By.NAME, "sbmSalvarPessoa")

        if not botoes_salvar:
            # Um alert() de validacao pode reaparecer bem nesse instante
            # (visto ao vivo no eproc-TJSC) - fecha antes de tentar
            # enumerar os botoes, senao get_attribute() quebra com
            # UnexpectedAlertPresentException.
            try:
                alerta = driver.switch_to.alert
                log(f"   Alerta JS inesperado antes do diagnostico: '{alerta.text}' - fechado.")
                alerta.accept()
            except Exception:
                pass

            botoes_disponiveis = [
                {"id": b.get_attribute("id"), "name": b.get_attribute("name"), "texto": b.text or b.get_attribute("value")}
                for b in driver.find_elements(By.CSS_SELECTOR, "button, input[type=submit], input[type=button]")
                if b.is_displayed()
            ]
            log(f"   AVISO: botao de Salvar nao encontrado (nem id='btnSalvar' nem name='sbmSalvarPessoa') nesta tela de cadastro. "
                f"Botoes visiveis: {botoes_disponiveis}")
            log(f"   Caindo no fallback: clicando 'Voltar' e PULANDO {documento} ({log_prefixo}) - revisar/incluir manualmente depois.")
            driver.find_element(By.ID, "btnVoltar").click()
            raise RuntimeError(
                f"{documento} nao esta cadastrado no eproc e a tela de cadastro deste tribunal nao tem botao de Salvar conhecido "
                f"(botoes vistos: {botoes_disponiveis}) - pulado, precisa ser cadastrado/incluido manualmente."
            )

        # Clique via JS (nao nativo) - confirmado ao vivo em 2026-08-01
        # (TJSC): o clique nativo era interceptado pela navbar fixa no
        # topo da pagina (ElementClickInterceptedException), mesmo com o
        # botao 'Salvar' corretamente encontrado.
        driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", botoes_salvar[0]
        )

        try:
            alerta = WebDriverWait(driver, 15).until(EC.alert_is_present())
            texto_alerta = alerta.text
            alerta.accept()
            log(f"{log_prefixo}: alerta apos Salvar: '{texto_alerta}' - aceito.")
        except Exception:
            log(f"   AVISO: nenhum alerta apareceu apos clicar 'Salvar' ({log_prefixo}) - seguindo mesmo assim.")

        # Depois de aceitar o alerta, a pagina pode fazer DUAS coisas
        # diferentes (confirmado ao vivo no TJRJ, pedido explicito do
        # usuario pra tratar as duas): (a) avancar sozinha pra proxima
        # etapa (autor cadastrado E ja incluido no processo - eproc-TJSP);
        # ou (b) voltar pra tela de BUSCA desta MESMA etapa (o cadastro so
        # criou a pessoa na base do eproc, ainda precisa Consultar+Incluir
        # de novo - eproc-TJRJ). Espera qualquer uma das duas sinalizacoes
        # (nunca um 'time.sleep' fixo).
        try:
            WebDriverWait(driver, 15).until(
                lambda d: d.find_elements(By.ID, "selTipoPessoa") or d.find_elements(By.ID, "btnIncluir")
            )
        except Exception:
            log(f"   AVISO: pagina nao estabilizou em 15s apos Salvar ({log_prefixo}) - seguindo mesmo assim.")

        if not driver.find_elements(By.ID, "selTipoPessoa"):
            # Ausencia de selTipoPessoa NAO prova que avancou: esse campo
            # tambem nao existe na propria subpagina pessoa_cadastrar. So
            # aceita inclusao quando saiu positivamente dessa subpagina.
            ainda_no_cadastro = (
                "acao=pessoa_cadastrar" in driver.current_url.lower()
                or "cadastro de pessoa" in driver.title.lower()
            )
            if ainda_no_cadastro:
                # BUG REAL confirmado ao vivo 2026-08-18 (eproc-TJMG,
                # cliente Caique Lucas Campos, reu 'STORE PAY LTDA' CNPJ
                # 66.870.385/0001-56): levantar o erro AQUI sem clicar
                # 'Voltar' antes deixava o navegador PRESO nesta mesma
                # tela de Cadastro de Pessoa Juridica pro resto da
                # execucao - preencher_etapa4_reus so loga e passa pro
                # proximo CNPJ (nunca reseta a pagina), entao TODO reu
                # seguinte tentava 'selecionar Tipo Pessoa' nesta MESMA
                # pagina morta e falhava identico, em cascata ate o fim da
                # lista (parecia loop infinito, mas era so N falhas
                # identicas em sequencia). Mesmo fallback ja usado no
                # branch irmao "sem botao de Salvar conhecido" (ver acima)
                # - clica 'Voltar' ANTES de propagar o erro, pra devolver
                # a pagina pro estado de busca antes do proximo reu comecar.
                try:
                    driver.find_element(By.ID, "btnVoltar").click()
                    log(f"   OK: 'Voltar' clicado depois da falha de {log_prefixo} - pagina liberada pro proximo reu.")
                except Exception as e:
                    log(f"   AVISO: nao consegui clicar 'Voltar' pra liberar a pagina apos falha de {log_prefixo}: "
                        f"{_mensagem_curta(e)} - proximo reu pode herdar a tela travada.")
                raise RuntimeError(
                    f"Cadastro de Pessoa de {log_prefixo} permaneceu aberto depois de Salvar; "
                    "nao vou considerar a parte incluida sem confirmacao."
                )
            log(f"{log_prefixo}: apos 'Salvar', a pagina saiu do cadastro (titulo: '{driver.title}') - considerado incluido.")
            return

        log(f"{log_prefixo}: apos 'Salvar', voltou pra tela de busca desta etapa - refazendo Consultar (agora {documento} ja esta cadastrado).")
        if usar_sem_cpf:
            # Mesmo motivo da primeira consulta: reconsultar por CPF aqui
            # bateria no MESMO alert 'CPF invalido' de novo. Repete o
            # caminho 'Sem CPF' + nome.
            resultado_retry = _consultar_parte_sem_cpf(driver, dados_pessoa, log_prefixo)
            if resultado_retry != "incluir":
                raise RuntimeError(
                    f"PAROU: depois de cadastrar {documento} ({log_prefixo}) e pesquisar de novo por "
                    "nome ('Sem CPF'), 'Incluir' nao apareceu - revisar manualmente."
                )
        else:
            _com_retry_stale(
                driver,
                f"selecionar Tipo Pessoa de novo ({log_prefixo})",
                lambda: Select(driver.find_element(By.ID, "selTipoPessoa")).select_by_value(tipo_pessoa),
            )
            time.sleep(0.5)
            _com_retry_stale(driver, f"preencher CPF/CNPJ de novo ({log_prefixo})", _preencher_documento)
            _com_retry_stale(
                driver,
                f"clicar Consultar de novo ({log_prefixo})",
                lambda: driver.find_element(By.ID, "btnConsultar").click(),
            )
            try:
                WebDriverWait(driver, 12).until(lambda d: d.find_elements(By.ID, "btnIncluir"))
            except Exception:
                raise RuntimeError(
                    f"PAROU: depois de cadastrar {documento} ({log_prefixo}) e consultar de novo, "
                    "'Incluir' nao apareceu - revisar manualmente."
                )
        # cai pro fluxo normal abaixo (marcar Principal se aplicavel + clicar Incluir)

    if marcar_principal_sim:
        # A tabela de resultado se re-renderiza logo depois de aparecer (a
        # referencia pega pelo WebDriverWait acima fica obsoleta) - por
        # isso localiza de novo, do zero, dentro do retry.
        _com_retry_stale(
            driver,
            f"selecionar Principal=Sim ({log_prefixo})",
            lambda: Select(driver.find_element(By.XPATH, "//select[starts-with(@id,'selPrincipal')]"))
            .select_by_visible_text("Sim"),
        )
        log(f"{log_prefixo}: marcado como parte principal (Sim).")

    _com_retry_stale(
        driver,
        f"clicar Incluir ({log_prefixo})",
        lambda: driver.find_element(By.ID, "btnIncluir").click(),
    )
    log(f"{log_prefixo}: 'Incluir' clicado.")

    # Espera o campo de CPF/CNPJ voltar a ficar vazio (sinal de que o
    # formulario resetou pra proxima consulta) antes de seguir - evita
    # comecar a proxima consulta antes do 'Incluir' terminar de processar.
    try:
        WebDriverWait(driver, 10).until(
            lambda d: d.find_element(By.ID, "txtCpfCnpj").get_attribute("value") in ("", None)
        )
    except Exception:
        log(f"   AVISO: campo de CPF/CNPJ nao resetou em 10s apos Incluir ({log_prefixo}) - seguindo mesmo assim.")


def preencher_etapa3_autor(driver, dados):
    log("=" * 70)
    log("ETAPA 3/5 - Partes (autores)")

    dados_pessoa_autor = {
        "nome": dados.get("nome_autor"),
        "profissao": dados.get("profissao_autor"),
        "rg_numero": dados.get("rg_numero_autor"),
        "rg_orgao": dados.get("rg_orgao_autor"),
        "logradouro": dados.get("logradouro"),
        "bairro": dados.get("bairro"),
        "cidade": dados.get("cidade"),
        "uf": dados.get("uf"),
        "cep": dados.get("cep_autor"),
        "numero_endereco": dados.get("numero_endereco_autor"),
        "sexo": dados.get("sexo_autor"),
    }
    # Recuperacao especifica do TJMG: se uma tentativa anterior ficou na
    # subpagina de Cadastro de Pessoa Fisica, termina essa tela primeiro em
    # vez de procurar campos da etapa 1 ou reiniciar a consulta do autor.
    em_cadastro = (
        "acao=pessoa_cadastrar" in driver.current_url.lower()
        or "cadastro de pessoa" in driver.title.lower()
    )
    if em_cadastro:
        log("Autor: retomando a subpagina de Cadastro de Pessoa Fisica que permaneceu aberta.")
        _concluir_cadastro_pessoa_aberto(driver, dados_pessoa_autor, "Autor")
        etapa_apos_cadastro = detectar_etapa_atual(driver)
        if etapa_apos_cadastro and etapa_apos_cadastro >= 4:
            log(
                f"Autor: o eproc avancou automaticamente para a etapa {etapa_apos_cadastro}/5 "
                "depois do cadastro; nao clicarei em Proxima novamente."
            )
            return

    # Alguns eProcs voltam para a busca depois de cadastrar; outros ja
    # incluem a pessoa e deixam a etapa 3 pronta. Consulta novamente apenas
    # quando o formulario de busca realmente estiver presente.
    if not em_cadastro or driver.find_elements(By.ID, "selTipoPessoa"):
        _consultar_e_incluir_parte(
            driver, "PF", dados["cpf_autor"], "Autor", marcar_principal_sim=True, dados_pessoa=dados_pessoa_autor
        )

    try:
        sel_justica = WebDriverWait(driver, 8).until(
            EC.presence_of_element_located((By.XPATH, "//select[starts-with(@id,'selJusticaAutor')]"))
        )
        Select(sel_justica).select_by_visible_text("Requerida")
        log("Justica Gratuita = Requerida (autor).")
    except Exception:
        log("AVISO: nao achei o combo de Justica Gratuita do autor - segue sem marcar (revisar manualmente).")

    driver.find_element(By.ID, "btnProxima").click()
    log("'Proxima >' (etapa 3) clicado.")

    WebDriverWait(driver, 15).until(EC.title_contains("4 de 5"))
    log(f"OK: chegou na etapa 4/5. Titulo: {driver.title}")


def preencher_etapa4_reus(driver, dados):
    log("=" * 70)
    log(f"ETAPA 4/5 - Partes (reus) - {len(dados['cnpjs_reus'])} CNPJ(s)")

    # BUG REAL confirmado ao vivo 2026-08-18 (eproc-TJMG, cliente Caique
    # Lucas Campos De Miranda, 15 reus): cada vez que a RECUPERACAO
    # AUTOMATICA do orquestrador reabre a etapa 3/4 (apos uma falha em
    # qualquer reu), esta funcao era chamada de novo do ZERO e reincluia
    # TODOS os reus desde o Reu 1 - mesmo os que ja tinham sido incluidos
    # com sucesso nas tentativas anteriores (risco real de duplicar parte
    # no processo de verdade, alem de desperdicar minutos reprocessando).
    # Pedido explicito do usuario: nunca reiniciar os reus ja incluidos.
    # Guarda o progresso (quais CNPJs desta MESMA lista ja foram incluidos
    # sem excecao) num atributo do proprio driver - sobrevive a chamadas
    # repetidas desta funcao NO MESMO driver/aba (exatamente o caso da
    # retomada), mas e re-inicializado sozinho se a lista de CNPJs for de
    # OUTRO cliente (chave = tupla dos CNPJs desta chamada).
    chave_lista_reus = tuple(dados["cnpjs_reus"])
    progresso = getattr(driver, "_vitorbot_reus_progresso", None)
    if progresso and progresso[0] == chave_lista_reus:
        cnpjs_ja_incluidos = progresso[1]
    else:
        cnpjs_ja_incluidos = set()
    driver._vitorbot_reus_progresso = (chave_lista_reus, cnpjs_ja_incluidos)

    for idx, cnpj in enumerate(dados["cnpjs_reus"], 1):
        controle_execucao.verificar_pausa()
        if cnpj in cnpjs_ja_incluidos:
            log(f"Reu {idx}/{len(dados['cnpjs_reus'])}: {cnpj} ja foi incluido numa tentativa anterior desta "
                "mesma retomada - pulando pra nao duplicar parte no processo.")
            continue
        dados_reu = dados.get("dados_reus", {}).get(cnpj) or {}
        dados_pessoa_reu = {
            "cep": dados_reu.get("cep"),
            "numero_endereco": dados_reu.get("numero_endereco"),
            "logradouro": dados_reu.get("logradouro"),
            "bairro": dados_reu.get("bairro"),
            "cidade": dados_reu.get("cidade"),
            "uf": dados_reu.get("uf"),
        }
        try:
            _consultar_e_incluir_parte(
                driver, "PJ", cnpj, f"Reu {idx}/{len(dados['cnpjs_reus'])}",
                marcar_principal_sim=False, dados_pessoa=dados_pessoa_reu,
            )
            cnpjs_ja_incluidos.add(cnpj)
        except RuntimeError as e:
            log(f"AVISO: {e} - pulando esse CNPJ e seguindo pros proximos.")
            # DEFESA EM PROFUNDIDADE (2026-08-18, ver BUG REAL no branch
            # "ainda_no_cadastro" de _consultar_e_incluir_parte): qualquer
            # falha (conhecida ou nao) pode deixar a pagina presa numa
            # subpagina de cadastro (acao=pessoa_cadastrar), fazendo TODO
            # reu seguinte falhar identico em cascata. Antes de passar pro
            # proximo CNPJ, confere se ainda esta preso la e tenta 'Voltar'
            # de novo - nunca deixa a cascata acontecer so porque a causa
            # especifica nao clicou 'Voltar' por algum motivo novo.
            if "acao=pessoa_cadastrar" in driver.current_url.lower():
                try:
                    driver.find_element(By.ID, "btnVoltar").click()
                    log("   OK: pagina ainda presa em Cadastro de Pessoa - 'Voltar' clicado de novo antes do proximo reu.")
                except Exception as e2:
                    log(f"   ERRO: pagina presa em Cadastro de Pessoa e 'Voltar' tambem falhou ({_mensagem_curta(e2)}) - "
                        "os proximos reus provavelmente vao falhar em cascata, revisar manualmente.", "ERROR")
            continue

    driver.find_element(By.ID, "btnProxima").click()
    log("'Proxima >' (etapa 4) clicado.")

    WebDriverWait(driver, 15).until(EC.title_contains("5 de 5"))
    log(f"OK: chegou na etapa 5/5. Titulo: {driver.title}")


# ---------------------------------------------------------------------
# Etapa 5/5 - Documentos
# ---------------------------------------------------------------------

def _nome_sanitizado(nome_original):
    sem_ext, ext = os.path.splitext(nome_original)
    # A minuta oficial permanece com "🔵 CONFERIDO" na pasta local. Esse
    # marcador de controle nunca deve aparecer no documento enviado ao TJ;
    # ele é retirado apenas desta cópia temporária de upload.
    sem_ext = re.sub(
        r"^[^A-Za-z0-9]*CONFERIDO[\s\-–—:]*",
        "",
        sem_ext,
        count=1,
        flags=re.IGNORECASE,
    )
    limpo = RE_CARACTER_INVALIDO_ARQUIVO.sub("", sem_ext)
    limpo = re.sub(r"\s{2,}", " ", limpo).strip()
    return f"{limpo}{ext}"


def _preparar_arquivos_upload(caminhos_originais):
    """
    O eproc-TJSP rejeita nome de arquivo com parenteses (e outros
    caracteres alem de letra/numero/espaco/_/-) so na hora de confirmar a
    selecao de documentos. Copia pra um dir temporario com nome
    sanitizado quando necessario - NUNCA renomeia o arquivo original do
    cliente.
    """
    dir_temp = tempfile.mkdtemp(prefix="eproc_upload_")
    caminhos_finais = []
    for caminho in caminhos_originais:
        nome = os.path.basename(caminho)
        if RE_CARACTER_INVALIDO_ARQUIVO.search(os.path.splitext(nome)[0]):
            novo_nome = _nome_sanitizado(nome)
            novo_caminho = os.path.join(dir_temp, novo_nome)
            shutil.copy2(caminho, novo_caminho)
            log(f"   '{nome}' tem caracter invalido - copia sanitizada: '{novo_nome}'")
            caminhos_finais.append(novo_caminho)
        else:
            caminhos_finais.append(caminho)
    return caminhos_finais


def _tipo_documento_para_arquivo(nome_arquivo):
    nome_norm = verificar_minuta._sem_acento(nome_arquivo)
    for chave, tipo in CLASSIFICACAO_DOCUMENTOS_EPROC:
        if chave in nome_norm:
            return tipo
    return None


def _parametros_pesquisa_tipo_documento(tipo_texto):
    """Retorna (texto_digitado, textos_aceitos) para o autocomplete."""
    tipo_norm = verificar_minuta._sem_acento(tipo_texto)
    if tipo_norm in {"OUTROS", "OUTROS DOCUMENTOS"}:
        # TJRJ: opcao exata "OUTROS"; TJSP: "OUTROS DOCUMENTOS".
        # Digitar apenas o prefixo atende os dois catalogos sem if por TJ.
        return "OUTROS", ("OUTROS", "OUTROS DOCUMENTOS")
    if tipo_norm in {"COMPROVANTE DE RESIDENCIA", "COMPROVANTE DE ENDERECO"}:
        return (
            "Comprovante de",
            ("COMPROVANTE DE RESIDÊNCIA", "COMPROVANTE DE ENDEREÇO"),
        )
    return tipo_texto, (tipo_texto,)


# Widgets de autocomplete (jQuery UI e afins) tipicamente selecionam a
# opcao no 'mousedown' do <li>, NAO no 'click' - de proposito, pra disparar
# ANTES do 'blur' do campo de texto esconder a lista. Um clique sintetico
# via JS chamando so 'arguments[0].click()' dispara apenas o evento
# 'click' (nao 'mousedown'), entao a logica real de selecao do eproc
# nunca era acionada: o campo 'Tipo' ficava vazio e a lista NUNCA fechava
# (confirmado ao vivo em 2026-07-31 - Documento 1 sem Tipo, listas dos
# Documentos 2/3 abertas pra sempre, DOM acumulando ate travar la pelo
# Documento 16 com ElementNotInteractableException). Disparar
# mousedown+mouseup+click em sequencia cobre os dois padroes de widget.
_JS_CLIQUE_COMPLETO = """
var el = arguments[0];
['mousedown', 'mouseup', 'click'].forEach(function(tipo) {
    el.dispatchEvent(new MouseEvent(tipo, {bubbles: true, cancelable: true, view: window}));
});
"""


def _confirmar_lista_fechou(driver, opcao_clicada, indice, tipo_texto, log, timeout=3):
    """
    Depois de clicar numa opcao de 'Tipo do documento', confirma que a
    lista REALMENTE fechou (sinal de que a selecao foi de fato aplicada
    pelo JS da pagina, nao so um clique sintetico que nao teve efeito
    nenhum - ver _JS_CLIQUE_COMPLETO). Um StaleElementReferenceException
    ao checar is_displayed() TAMBEM conta como "fechou" - varios desses
    widgets removem o <li> do DOM inteiramente em vez de so escondê-lo.
    So loga um aviso (nao muda o retorno de _definir_tipo_documento) -
    serve pra diagnosticar se a selecao realmente colou.
    """
    def _lista_fechou(d):
        try:
            return not opcao_clicada.is_displayed()
        except Exception:
            return True

    try:
        WebDriverWait(driver, timeout).until(_lista_fechou)
    except Exception:
        log(
            f"   AVISO: a lista de Tipo do documento {indice} pode NAO ter fechado apos selecionar "
            f"'{tipo_texto}' - selecao pode nao ter sido aplicada de verdade, revisar manualmente."
        )


def _escolher_opcao_lista(driver, alvos_norm, tipo_texto, indice, timeout):
    """
    Dado que uma lista <ul><li> de sugestoes esta (ou deveria estar)
    visivel na pagina, espera ela aparecer e tenta achar a opcao certa:
    match EXATO primeiro (texto sem acento igual); se nao achar, tenta por
    SUBSTRING nos dois sentidos (o texto real da opcao pode vir com
    sufixo/prefixo a mais do que o texto 'oficial' documentado, ex.:
    espacos, sigla, nivel) - se mais de uma opcao bater por substring, usa
    a de tamanho mais proximo do alvo (mais especifica). Nunca considera
    opcao de texto vazio (decorativa/invisivel) - 't' vazio e "substring"
    de qualquer coisa em Python, o que fazia uma opcao vazia "ganhar" por
    engano (bug real 2026-07-28). Retorna o elemento escolhido ou None.

    CORRECAO CRITICA 2026-07-31 (inspecao ao vivo do DOM, cliente Samuel):
    cada campo 'Tipo do documento' tem sua PROPRIA lista de sugestoes
    escopada dentro de um container 'divInfraAjaxtxtTipo_{indice}' (um por
    documento) - a busca anterior ("ul li" na pagina INTEIRA, sem escopo)
    misturava opcoes de listas de OUTROS documentos que ficaram
    visivelmente abertas ao mesmo tempo, causando contaminacao cruzada
    real (ex.: Documento 1 recebendo 'COMPROVANTES' - da lista de
    Documentos Pessoais - em vez de 'PETIÇÃO INICIAL'; Extratos Bancarios
    recebendo texto lixo tipo 'rio' de uma lista errada). Escopar a busca
    ao container do PROPRIO indice elimina essa contaminacao de vez.
    """
    def _opcoes_visiveis(d):
        return [
            li for li in d.find_elements(By.CSS_SELECTOR, f"#divInfraAjaxtxtTipo_{indice} li")
            if li.is_displayed()
        ]

    try:
        WebDriverWait(driver, timeout).until(lambda d: len(_opcoes_visiveis(d)) > 0)
    except Exception:
        return None, []

    visiveis = _opcoes_visiveis(driver)
    pares = [(li, verificar_minuta._sem_acento(li.text)) for li in visiveis]

    # Respeita a ordem dos aliases: para comprovante, por exemplo, prefere
    # "Residencia" e aceita "Endereco" quando esse for o nome do catalogo
    # local. Isso permite digitar o prefixo curto sem escolher uma sugestao
    # arbitraria caso o portal ofereca mais de uma.
    correspondente = None
    for alvo_norm in alvos_norm:
        correspondente = next((li for li, t in pares if t == alvo_norm), None)
        if correspondente:
            break

    if not correspondente:
        candidatos = []
        for li, texto_norm in pares:
            if texto_norm and any(
                alvo_norm in texto_norm or texto_norm in alvo_norm
                for alvo_norm in alvos_norm
            ):
                candidatos.append(li)
        if len(candidatos) == 1:
            correspondente = candidatos[0]
        elif len(candidatos) > 1:
            candidatos.sort(
                key=lambda li: min(
                    abs(len(verificar_minuta._sem_acento(li.text)) - len(alvo_norm))
                    for alvo_norm in alvos_norm
                )
            )
            correspondente = candidatos[0]
            log(f"   AVISO: '{tipo_texto}' bateu por substring em {len(candidatos)} opcoes (documento {indice}): "
                f"{[c.text for c in candidatos]} - usando a mais proxima: '{correspondente.text}'.")

    return correspondente, visiveis


def _focar_campo_tipo_sem_interceptacao(driver, campo):
    """
    Centraliza e foca o autocomplete sem clique fisico.

    A barra #navbar-accessibility dos eProcs fica fixa sobre o topo. Um
    campo levado automaticamente para y~15 pelo WebDriver recebe o clique
    nessa barra, nao no input (bug reproduzido no TJRJ em 2026-08-04).
    """
    driver.execute_script(
        """
        arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});
        arguments[0].focus({preventScroll: true});
        """,
        campo,
    )


def _tipo_documento_foi_aplicado(driver, indice, alvos_norm, timeout=4):
    def _confirmado(d):
        campos = d.find_elements(By.ID, f"txtTipo_{indice}")
        if not campos:
            return False
        valor_norm = verificar_minuta._sem_acento(
            (campos[0].get_attribute("value") or "").strip()
        )
        return bool(valor_norm) and any(
            valor_norm == alvo_norm or alvo_norm in valor_norm
            for alvo_norm in alvos_norm
        )

    try:
        WebDriverWait(driver, timeout).until(_confirmado)
        return True
    except Exception:
        return False


def _definir_tipo_documento(driver, indice, tipo_texto, timeout=15):
    """
    Tenta achar e selecionar a opcao certa de 'Tipo do documento' de duas
    formas, na ordem:
    1. Digitando o texto direto no campo autocomplete (#txtTipo_N) - e o
       jeito que funcionou ao vivo no eproc-TJSC (confirmado pelo usuario
       em 2026-07-28, print mostrando 'PETIÇÃO INICIAL' digitado e aceito
       no campo). PACIENTE de proposito (timeout_exato mais alto - ver
       abaixo): pedido explicito do usuario em 2026-07-31 depois de ver ao
       vivo que abrir a lista 'Listar todos' (248 opcoes) de vez em quando
       "trava" o JS do site (combo fica aberta pra sempre, pagina
       "tilta"). Dar mais tempo pro autocomplete (digitar + esperar a
       sugestao filtrada aparecer, igual o advogado faz na mao) evita
       cair nesse fallback pesado na maioria dos casos.
    2. Se digitar mesmo assim nao trouxer nenhuma sugestao, cai no link
       'Listar todos' (#lblListarTipo_N -> listarTipos(N)) como ULTIMO
       recurso - jeito que funcionou no eproc-TJSP, mas abre a lista
       COMPLETA de tipos (arriscado, ver acima).
    Em ambos os casos, SEMPRE filtra por is_displayed() antes de comparar,
    e SEMPRE escopado ao container do PROPRIO indice (ver
    _escolher_opcao_lista) - nunca mistura com a lista de outro documento.
    Depois de clicar, envia TAB (mesma tecnica manual do usuario: "vai
    dando TAB ate chegar no proximo documento") - move o foco pra frente
    e ajuda o navegador a fechar a lista de vez, em vez de so confiar no
    clique sozinho.
    """
    texto_pesquisa, tipos_aceitos = _parametros_pesquisa_tipo_documento(tipo_texto)
    alvos_norm = tuple(verificar_minuta._sem_acento(t) for t in tipos_aceitos)

    # Tres tentativas locais, sempre relendo o campo e a lista do documento
    # atual. Assim uma interceptacao/DOM recriado nao reinicia toda a etapa
    # de upload nem repete cegamente o mesmo clique defeituoso.
    for tentativa in range(1, 4):
        campos_txt_tipo = driver.find_elements(By.ID, f"txtTipo_{indice}")
        if not campos_txt_tipo:
            break
        campo = campos_txt_tipo[0]
        try:
            _focar_campo_tipo_sem_interceptacao(driver, campo)
            campo.send_keys(Keys.CONTROL, "a")
            campo.send_keys(Keys.DELETE)
            campo.send_keys(texto_pesquisa)
            correspondente, _ = _escolher_opcao_lista(
                driver, alvos_norm, tipo_texto, indice, timeout=12
            )
            if correspondente:
                texto_real = correspondente.text
                # Clique sintetico completo: alem de ignorar a navbar fixa,
                # preserva o mousedown exigido pelo autocomplete do eProc.
                driver.execute_script(_JS_CLIQUE_COMPLETO, correspondente)
                _confirmar_lista_fechou(
                    driver, correspondente, indice, tipo_texto, log
                )
                campos_pos = driver.find_elements(By.ID, f"txtTipo_{indice}")
                if campos_pos:
                    campos_pos[0].send_keys(Keys.TAB)
                if _tipo_documento_foi_aplicado(driver, indice, alvos_norm):
                    log(
                        f"   Documento {indice}: Tipo = '{texto_real}' "
                        f"(pesquisa '{texto_pesquisa}', tentativa {tentativa}/3)."
                    )
                    return True
                log(
                    f"   AVISO: opcao '{texto_real}' foi acionada no documento {indice}, "
                    f"mas o campo nao confirmou a selecao (tentativa {tentativa}/3)."
                )
            else:
                log(
                    f"   AVISO: pesquisa '{texto_pesquisa}' nao trouxe um dos tipos "
                    f"aceitos {list(tipos_aceitos)} no documento {indice} "
                    f"(tentativa {tentativa}/3)."
                )
        except Exception as e:
            log(
                f"   AVISO: falha ao pesquisar Tipo do documento {indice} "
                f"(tentativa {tentativa}/3): {_mensagem_curta(e)}"
            )
        try:
            campo.send_keys(Keys.ESCAPE)
        except Exception:
            pass

    log(
        f"   Digitar '{texto_pesquisa}' no autocomplete nao confirmou o Tipo "
        "apos 3 tentativas - tentando 'Listar todos'."
    )

    driver.execute_script(f"listarTipos({indice})")
    correspondente, visiveis = _escolher_opcao_lista(
        driver, alvos_norm, tipo_texto, indice, timeout=timeout
    )

    if not correspondente:
        opcoes_disponiveis = [li.text for li in visiveis]
        log(f"   AVISO: Tipo do documento '{tipo_texto}' nao encontrado (documento {indice}) - fica sem classificar. "
            f"Opcoes visiveis no momento: {opcoes_disponiveis}")
        return False

    texto_real = correspondente.text
    driver.execute_script(_JS_CLIQUE_COMPLETO, correspondente)
    _confirmar_lista_fechou(driver, correspondente, indice, tipo_texto, log)
    campos_txt_tipo_pos = driver.find_elements(By.ID, f"txtTipo_{indice}")
    if campos_txt_tipo_pos:
        campos_txt_tipo_pos[0].send_keys(Keys.TAB)
    if not _tipo_documento_foi_aplicado(driver, indice, alvos_norm):
        log(
            f"   AVISO: a opcao '{texto_real}' foi clicada em 'Listar todos', "
            f"mas o Tipo do documento {indice} nao confirmou o valor."
        )
        return False
    log(f"   Documento {indice}: Tipo = '{tipo_texto}' ('Listar todos', opcao clicada: '{texto_real}').")
    return True


TIPO_OUTROS_DOCUMENTOS = "OUTROS"


def _definir_tipo_outros_documentos(driver, indice, nome_arquivo):
    """
    Fallback pra documento sem Tipo especifico conhecido no mapeamento:
    pesquisa 'OUTROS' e aceita tanto 'OUTROS' (TJRJ) quanto 'Outros
    Documentos' (TJSP; orientacao confirmada pela Rayane,
    estagiaria do Vitor, via WhatsApp em 2026-07-28 - ex.: 'Prints das
    Plataformas') e preenche a caixa de observacao que aparece com o nome
    do arquivo SEM a extensao.
    """
    antes = {
        i.get_attribute("id")
        for i in driver.find_elements(By.CSS_SELECTOR, "input[type=text], textarea")
        if i.is_displayed()
    }

    if not _definir_tipo_documento(driver, indice, TIPO_OUTROS_DOCUMENTOS):
        return False

    nome_sem_extensao = os.path.splitext(nome_arquivo)[0]

    # ids candidatos (nao confirmados ao vivo - a convencao dos outros
    # campos por documento e '<nome>_<indice>', ex.: txtTipo_N,
    # selIdSigilo_N) - se nenhum bater, cai no fallback de detectar por
    # diferenca (campo novo que nao existia antes de selecionar o Tipo).
    candidatos_id = (
        f"txtObservacao_{indice}",
        f"txtObservacoes_{indice}",
        f"txtObs_{indice}",
        f"txtDescricaoOutros_{indice}",
        f"txtDescricao_{indice}",
    )
    campo_obs = None
    for cid in candidatos_id:
        elementos = driver.find_elements(By.ID, cid)
        if elementos:
            campo_obs = elementos[0]
            break

    # Fallback estrutural mais seguro: o eProc agrupa cada documento num
    # <fieldset>. O campo que nasce logo abaixo de Tipo e antes de Sigilo e
    # a Observacao, mesmo quando o tribunal muda ou omite seu id.
    if not campo_obs:
        campos_tipo = driver.find_elements(By.ID, f"txtTipo_{indice}")
        if campos_tipo:
            try:
                bloco_documento = campos_tipo[0].find_element(
                    By.XPATH, "./ancestor::fieldset[1]"
                )
                candidatos_bloco = bloco_documento.find_elements(
                    By.CSS_SELECTOR, "input[type=text], textarea"
                )
                campo_obs = next(
                    (
                        campo
                        for campo in candidatos_bloco
                        if campo.is_displayed()
                        and campo.get_attribute("id") != f"txtTipo_{indice}"
                    ),
                    None,
                )
            except Exception:
                pass

    if not campo_obs:
        try:
            WebDriverWait(driver, 5).until(
                lambda d: any(
                    i.get_attribute("id") not in antes and i.is_displayed()
                    for i in d.find_elements(By.CSS_SELECTOR, "input[type=text], textarea")
                )
            )
        except Exception:
            pass
        depois = [i for i in driver.find_elements(By.CSS_SELECTOR, "input[type=text], textarea") if i.is_displayed()]
        novos = [
            i
            for i in depois
            if i.get_attribute("id") not in antes
            and i.get_attribute("id") != f"txtTipo_{indice}"
        ]
        if novos:
            campo_obs = novos[0]

    if not campo_obs:
        log(f"   AVISO: Tipo 'OUTROS' selecionado (documento {indice}), mas nao achei o campo de observacao - "
            f"PREENCHER MANUALMENTE com: '{nome_sem_extensao}'.")
        return True  # Tipo foi definido - so a observacao ficou pendente

    driver.execute_script(
        """
        arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});
        arguments[0].focus({preventScroll: true});
        """,
        campo_obs,
    )
    campo_obs.send_keys(Keys.CONTROL, "a")
    campo_obs.send_keys(Keys.DELETE)
    campo_obs.send_keys(nome_sem_extensao)
    valor_observacao = (campo_obs.get_attribute("value") or "").strip()
    if valor_observacao != nome_sem_extensao:
        log(
            f"   AVISO: Tipo 'OUTROS' aplicado ao documento {indice}, mas a Observacao "
            f"nao confirmou o nome '{nome_sem_extensao}'."
        )
        return False
    log(f"   Documento {indice}: Tipo 'OUTROS' + observacao = '{nome_sem_extensao}'.")
    return True


def _aguardar_upload_processado_tratando_alertas(driver, log, timeout=30):
    """
    Espera o campo de Tipo do 1o documento aparecer (sinal de que o upload
    foi processado e a lista de documentos foi renderizada), tratando
    alertas nativos que o eproc pode disparar no meio do caminho - ex.:
    'Tamanho do arquivo não permitido para este tipo de documento [limite
    11 MB]' (visto ao vivo no TJRJ, cliente Samuel Santos de Oliveira,
    2026-07-31). Pedido explicito do usuario: NUNCA travar o
    processamento por causa disso - aceita cada alerta que aparecer e
    continua esperando, em vez de deixar a UnexpectedAlertPresentException
    propagar e acionar o dialogo de decisao manual.
    """
    from selenium.common.exceptions import TimeoutException, UnexpectedAlertPresentException

    fim = time.time() + timeout
    while True:
        controle_execucao.verificar_pausa()
        try:
            WebDriverWait(driver, 2).until(EC.presence_of_element_located((By.ID, "txtTipo_1")))
            return
        except UnexpectedAlertPresentException:
            try:
                alerta = driver.switch_to.alert
                texto_alerta = alerta.text
                alerta.accept()
                log(
                    f"AVISO: eproc rejeitou um arquivo durante o upload ('{texto_alerta}') - "
                    "esse documento sera removido da selecao, seguindo com os demais.",
                    "ERROR",
                )
            except Exception:
                pass
        except TimeoutException:
            pass
        if time.time() > fim:
            raise TimeoutException(f"upload nao foi processado (txtTipo_1 nao apareceu) em {timeout}s")


def _remover_documentos_com_falha_no_envio(driver, log):
    """
    Depois do upload processado, remove qualquer documento cujo card ficou
    marcado com 'Falha no Envio' (nunca ganha campo de Tipo/Sigilo -
    normalmente por exceder o limite de tamanho pro tipo de documento, ver
    _aguardar_upload_processado_tratando_alertas) via hideInput(indice) - o
    mesmo link "[-]Documento N" que a propria interface do eproc usa.
    Identifica o indice de cada documento separando o texto da pagina
    pelo marcador literal '[-]Documento ' (confirmado ao vivo no TJRJ) em
    vez de depender de um id de container especifico, que pode variar por
    tribunal.

    Retorna o conjunto (set) dos indices removidos - quem chama (
    preencher_etapa5_documentos) pula a classificacao desses indices e NAO
    conta como falha de classificacao (foram removidos de proposito).
    """
    from selenium.common.exceptions import UnexpectedAlertPresentException

    script_busca = r"""
        var partes = document.body.innerText.split('[-]Documento ');
        var indices = [];
        for (var i = 1; i < partes.length; i++) {
            var m = partes[i].match(/^(\d+)/);
            if (!m) continue;
            if (partes[i].substring(0, 500).indexOf('Falha no Envio') !== -1) {
                indices.push(parseInt(m[1], 10));
            }
        }
        return indices;
        """
    try:
        indices_com_falha = driver.execute_script(script_busca)
    except UnexpectedAlertPresentException:
        # a varredura em si pode cair bem no instante em que outro alerta
        # de tamanho aparece - aceita e tenta a varredura mais uma vez.
        try:
            alerta = driver.switch_to.alert
            log(f"   Alerta JS detectado durante a varredura de 'Falha no Envio': '{alerta.text}' - fechado.")
            alerta.accept()
        except Exception:
            pass
        indices_com_falha = driver.execute_script(script_busca)
    for indice in indices_com_falha:
        try:
            driver.execute_script(f"hideInput({indice})")
            log(f"   Documento {indice} removido da selecao ('Falha no Envio' - provavelmente tamanho acima do limite pro tipo).")
        except Exception as e:
            log(f"   AVISO: nao consegui remover automaticamente o documento {indice} com falha: {_mensagem_curta(e)}")
    return set(indices_com_falha)


def _definir_sigilo_documento(driver, indice, log, tentativas=3):
    """
    Define o Sigilo (selIdSigilo_{indice}) de um documento como Segredo de
    Justica e CONFIRMA que realmente aplicou, relendo o valor selecionado
    depois - nunca so confia que 'select_by_value' funcionou.

    BUG REAL confirmado ao vivo em 2026-08-02 (eproc-TJSP, cliente José
    Carlos Duarte Aureliano - print de tela do usuario): dois problemas
    diferentes faziam documentos ficarem 'Sem Sigilo (Nível 0)' na pratica,
    mesmo o processo ja tendo sido protocolado assim:
      1. Documentos classificados pelo fallback 'Outros Documentos' (ver
         preencher_etapa5_documentos) tinham um 'continue' logo depois que
         PULAVA esse bloco de sigilo inteiro - nunca era nem tentado.
      2. Mesmo documentos com Tipo mapeado (ex.: 'Autorização de Quebra de
         Sigilo Bancário' -> Tipo 'DECLARAÇÃO') as vezes ficavam sem
         sigilo mesmo assim - suspeita de RACE CONDITION: o Angular
         provavelmente re-renderiza o combo de Sigilo logo depois do Tipo
         ser definido (mesmo padrao ja visto noutros combos deste
         formulario), e chamar find_element+select_by_value IMEDIATAMENTE
         depois pode pegar uma referencia que fica obsoleta um instante
         depois sem lançar StaleElementReferenceException a tempo. Por
         isso agora ESPERA um instante, define, RELÊ o valor selecionado
         pra confirmar, e tenta de novo (recomeçando do find_element) se
         nao colou - ate 'tentativas' vezes.
    """
    for tentativa in range(tentativas):
        try:
            time.sleep(0.4)
            sel_sigilo_doc = driver.find_element(By.ID, f"selIdSigilo_{indice}")
            Select(sel_sigilo_doc).select_by_value(VALOR_SIGILO_SEGREDO_JUSTICA)
            time.sleep(0.2)
            sel_sigilo_doc = driver.find_element(By.ID, f"selIdSigilo_{indice}")
            valor_atual = Select(sel_sigilo_doc).first_selected_option.get_attribute("value")
            if valor_atual == VALOR_SIGILO_SEGREDO_JUSTICA:
                log(f"   Documento {indice}: Sigilo = Segredo de Justica.")
                return True
            log(f"   AVISO: Sigilo do documento {indice} nao aplicou de primeira (ficou '{valor_atual}') - tentativa {tentativa + 1}/{tentativas}.")
        except Exception as e:
            log(f"   AVISO: erro ao definir Sigilo do documento {indice} (tentativa {tentativa + 1}/{tentativas}): {_mensagem_curta(e)}")

    log(f"   AVISO: nao consegui confirmar Sigilo = Segredo de Justica pro documento {indice} apos {tentativas} tentativas - revisar manualmente.")
    return False


def preencher_etapa5_documentos(driver, dados):
    log("=" * 70)
    log("ETAPA 5/5 - Documentos")

    for chk_id in CHECKBOXES_PADRAO:
        try:
            chk = driver.find_element(By.ID, chk_id)
            if not chk.is_selected():
                chk.click()
            log(f"Checkbox '{chk_id}' marcado.")
        except Exception:
            log(f"AVISO: checkbox '{chk_id}' nao encontrado - pulando.")

    caminhos_upload = _preparar_arquivos_upload(dados["arquivos_upload"])
    campo_upload = WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "input[type=file][name=file]"))
    )
    campo_upload.send_keys("\n".join(caminhos_upload))
    log(f"{len(caminhos_upload)} arquivo(s) enviados para upload - aguardando o eproc processa-los...")

    # Espera o campo de Tipo do PRIMEIRO documento aparecer (sinal de que o
    # upload foi processado e a lista de documentos foi renderizada) antes
    # de comecar a classificar - trata alertas de arquivo rejeitado (ex.:
    # tamanho acima do limite) no meio do caminho, em vez de travar.
    _aguardar_upload_processado_tratando_alertas(driver, log)
    log("Upload processado - lista de documentos renderizada.")

    indices_removidos_por_falha = _remover_documentos_com_falha_no_envio(driver, log)

    # A validacao de tamanho de arquivos grandes (ex.: 33MB) e ASSINCRONA no
    # eproc - um arquivo bem maior que os outros pode so disparar o alert()
    # de "Tamanho do arquivo nao permitido" alguns segundos DEPOIS da
    # classificacao de documentos menores ja ter comecado (confirmado ao
    # vivo no TJRJ: os documentos 1 e 2 ja apareciam classificados quando o
    # alerta do documento 3, de 33.8MB, finalmente apareceu). Por isso o
    # loop abaixo trata UnexpectedAlertPresentException em CADA iteracao,
    # nao so antes de comecar - se aparecer no meio da classificacao de
    # qualquer documento, aceita o alerta, refaz a varredura de 'Falha no
    # Envio' (pode ter mais de um) e continua com os demais, em vez de
    # deixar a excecao subir e travar tudo.
    from selenium.common.exceptions import UnexpectedAlertPresentException

    falhas_classificacao = []
    for idx, caminho in enumerate(dados["arquivos_upload"], 1):
        controle_execucao.verificar_pausa()
        if idx in indices_removidos_por_falha:
            log(f"   Documento {idx} ('{os.path.basename(caminho)}') foi removido por falha no envio - pulando classificacao, seguindo pro proximo.")
            continue
        nome_original = os.path.basename(caminho)
        try:
            tipo = _tipo_documento_para_arquivo(nome_original)
            if not tipo:
                log(f"'{nome_original}' sem mapeamento conhecido (documento {idx}) - usando fallback 'OUTROS' + observacao.")
                if not _definir_tipo_outros_documentos(driver, idx, nome_original):
                    falhas_classificacao.append((idx, nome_original, "fallback 'OUTROS' tambem falhou"))
                _definir_sigilo_documento(driver, idx, log=log)
                continue
            if not _definir_tipo_documento(driver, idx, tipo):
                log(
                    f"   AVISO: Tipo especifico '{tipo}' nao existe/nao confirmou para "
                    f"'{nome_original}' - usando imediatamente o fallback 'OUTROS'."
                )
                if not _definir_tipo_outros_documentos(driver, idx, nome_original):
                    falhas_classificacao.append(
                        (
                            idx,
                            nome_original,
                            f"Tipo '{tipo}' indisponivel e fallback 'OUTROS' tambem falhou",
                        )
                    )

            _definir_sigilo_documento(driver, idx, log=log)
        except UnexpectedAlertPresentException:
            try:
                alerta = driver.switch_to.alert
                texto_alerta = alerta.text
                alerta.accept()
                log(
                    f"AVISO: eproc rejeitou o documento {idx} ('{nome_original}') durante a classificacao "
                    f"('{texto_alerta}') - removendo da selecao, seguindo com os demais.",
                    "ERROR",
                )
            except Exception:
                pass
            indices_removidos_por_falha |= _remover_documentos_com_falha_no_envio(driver, log)
            if idx not in indices_removidos_por_falha:
                # a varredura por texto pode nao ter pego este indice especifico
                # (ex.: o card ainda nao atualizou o texto pra 'Falha no Envio')
                # - remove explicitamente pelo indice que estava sendo processado.
                try:
                    driver.execute_script(f"hideInput({idx})")
                    indices_removidos_por_falha.add(idx)
                except Exception:
                    pass
            continue

    # Varredura FINAL de seguranca antes de confirmar: um documento pode
    # classificar com sucesso (ganha Tipo/Sigilo normalmente) e SO DEPOIS
    # ficar marcado 'Falha no Envio' (visto ao vivo: Documento 7,
    # 'Extratos Bancarios', 30.5MB, ja tinha Tipo='EXTRATO' preenchido
    # quando o envio falhou) - sem levantar excecao alguma durante o loop
    # de classificacao acima (o alerta pode nem ter chegado a aparecer
    # nesse momento), entao o catch de UnexpectedAlertPresentException do
    # loop nunca dispara pra esse caso. Por isso, IMEDIATAMENTE antes de
    # clicar 'Confirmar selecao de documentos', refaz a varredura de
    # 'Falha no Envio' em TODOS os documentos mais uma vez e remove
    # qualquer um encontrado (mesmo link "[-]Documento N" / hideInput(N)).
    indices_removidos_por_falha |= _remover_documentos_com_falha_no_envio(driver, log)

    # O botao real e <button name="btnEnviarArquivos"> (confirmado pelo
    # usuario em 2026-07-28) - usa o name como seletor primario (mais
    # confiavel que texto com acento) e cai pro texto como fallback.
    try:
        botao_confirmar = WebDriverWait(driver, 15).until(
            EC.element_to_be_clickable((By.NAME, "btnEnviarArquivos"))
        )
    except Exception:
        botao_confirmar = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable((By.XPATH, "//button[contains(text(), 'Confirmar sele')]"))
        )
    botao_confirmar.click()
    log("'Confirmar selecao de documentos' (btnEnviarArquivos) clicado.")

    # O eproc valida no clique e pode recusar com um alert() nativo (ex.:
    # "Documento N: favor informar o tipo de documento") se algum
    # documento ficou sem Tipo - sem checar isso, o script declararia
    # sucesso mesmo com a confirmacao rejeitada.
    try:
        alerta = WebDriverWait(driver, 5).until(EC.alert_is_present())
        texto_alerta = alerta.text
        alerta.accept()
        log("=" * 70)
        log(f"AVISO: a confirmacao foi REJEITADA pelo eproc: '{texto_alerta}'")
        if falhas_classificacao:
            log("Documento(s) que provavelmente causaram isso (ficaram sem Tipo definido):")
            for idx, nome, motivo in falhas_classificacao:
                log(f"   Documento {idx} ('{nome}'): {motivo}")
        log("PARE E REVISE MANUALMENTE o Tipo do(s) documento(s) acima (campo #txtTipo_N) antes de tentar "
            "'Confirmar selecao de documentos' de novo.")
        return False
    except Exception:
        pass  # nenhum alerta apareceu - confirmacao foi aceita normalmente

    log("=" * 70)
    if falhas_classificacao:
        log("CONCLUIDO O PASSO 5/5, mas os seguintes documentos ficaram SEM Tipo definido (revisar manualmente):")
        for idx, nome, motivo in falhas_classificacao:
            log(f"   Documento {idx} ('{nome}'): {motivo}")
        log("NAO vou perguntar sobre Finalizar/Protocolar enquanto houver documento sem Tipo definido.")
        return False

    log("CONCLUIDO O PASSO 5/5 - todos os documentos classificados e selecao confirmada.")
    return True


def _nome_cliente_da_pasta(pasta_cliente):
    """
    Deriva o nome 'limpo' do cliente a partir do nome da pasta (ex.:
    '🔵 Mariana Serafim da Costa — CONFERIDO (FALTA- apoio)' vira 'Mariana
    Serafim da Costa'). Delega pra verificar_minuta.nome_cliente_limpo -
    implementacao centralizada la pra ficar identica em main.py e
    orquestrador_eproc.py (o nome usado como iid da linha na Treeview da
    GUI precisa bater exatamente com o nome usado aqui ao marcar o cliente
    em foco).
    """
    nome_pasta = os.path.basename(pasta_cliente.rstrip("/\\"))
    return verificar_minuta.nome_cliente_limpo(nome_pasta)


def _extrair_texto_confirmacao(driver, timeout=60):
    """
    Espera a tela de confirmacao do protocolo aparecer - reconhecida pelas
    expressoes literais 'Processo distribu' (cobre 'Processo distribuído.')
    e 'Processo:' (do rotulo 'Nº Processo:') vistas ao vivo na tela
    pos-protocolo - e retorna o texto visivel inteiro da pagina (inclui o
    que estiver dentro de um modal sobreposto, ex.: 'Custas Processuais'),
    pra extrair numero do processo e Juizo por regex.

    BUG REAL confirmado ao vivo em 2026-08-01 (eproc-TJSC, cliente Maykson
    Willams dos Santos de Oliveira): a versao anterior checava o literal
    'N° Processo' usando o simbolo de GRAU (° - U+00B0), mas o rotulo real
    da pagina e 'Nº Processo' com o INDICADOR ORDINAL MASCULINO (º -
    U+00BA) - visualmente quase identicos, mas caracteres Unicode
    diferentes, entao a comparacao de string NUNCA batia. O script ficava
    esperando os 60s inteiros do timeout e desistia da notificacao de
    WhatsApp mesmo com a tela de confirmacao (com o numero do processo)
    ja visivel na tela desde o primeiro instante. Por isso a checagem
    agora usa 'Processo:' (presente em ambos os casos, sem depender de
    acertar o caracter certo do 'Nº').
    """
    # BUG REAL confirmado ao vivo em 2026-08-07 (eproc-TJMG, cliente Lilian
    # Vilas Boas Vieira): a versao anterior exigia tambem um marcador de
    # TEXTO ("Processo distribuído"/"Processo:"/etc) alem do numero, e a
    # redacao exata da tela de confirmacao varia por tribunal - nenhum dos
    # marcadores bateu, mesmo com o protocolo ja tendo acontecido de
    # verdade (URL ja tinha avancado pra 'acao=processo_finalizado', ja
    # logado como 'PROTOCOLO CONCLUIDO' por clicar_finalizar/
    # confirmar_envio_peticao_esaj ANTES desta funcao ser chamada). A
    # espera aqui estourava os 60s inteiros e desistia da notificacao de
    # WhatsApp em SILENCIO (sem excecao, sem nada em erros_detalhados.log)
    # - regra explicita do usuario (2026-08-07): o Zap final NUNCA pode
    # deixar de ser mandado, pra QUALQUER TJ (eproc/e-SAJ/PJe/Projudi).
    #
    # Por isso agora so exige o NUMERO do processo (regex CNJ) - essa
    # funcao so e chamada DEPOIS que quem chama (clicar_finalizar,
    # confirmar_envio_peticao_esaj etc.) ja confirmou por conta propria
    # que o protocolo realmente aconteceu; exigir tambem um texto/URL
    # especifico de UM tribunal so tornava a deteccao fragil pros outros
    # tribunais que reaproveitam esta mesma funcao (ex.: e-SAJ via
    # orquestrador_eproc._registrar_conclusao_esaj).
    def _achou(d):
        texto = d.find_element(By.TAG_NAME, "body").text
        return bool(RE_NUMERO_PROCESSO.search(texto))

    WebDriverWait(driver, timeout).until(_achou)
    return driver.find_element(By.TAG_NAME, "body").text


def _extrair_numero_processo_e_juizo(texto_pagina):
    """
    Extrai o numero do processo (regex CNJ) e o Juizo (linha logo apos o
    rotulo 'Magistrado', no formato 'NOME DO MAGISTRADO - Juízo ...' visto
    ao vivo - pega so o trecho depois do primeiro ' - ') do texto completo
    da tela de confirmacao. Retorna (numero_processo, juizo), qualquer um
    podendo vir None se nao encontrado.
    """
    m_num = RE_NUMERO_PROCESSO.search(texto_pagina)
    numero_processo = m_num.group(0) if m_num else None

    juizo = None
    linhas = [l.strip() for l in texto_pagina.splitlines()]
    if "Magistrado" in linhas:
        idx = linhas.index("Magistrado")
        for linha in linhas[idx + 1:]:
            if linha:
                juizo = linha.split(" - ", 1)[-1].strip()
                break

    return numero_processo, juizo


def notificar_protocolo_via_whatsapp(driver, dados):
    """
    Espera a tela de confirmacao do protocolo ('Processo distribuído.' /
    'N° Processo:'), extrai numero do processo e Juizo dela, e manda uma
    mensagem de WhatsApp pro contato configurado na tela de Configuracoes
    da GUI (configuracoes.carregar_configuracoes()["whatsapp_numero"])
    juntando nome do cliente, CPF e valor da causa (ja conhecidos de
    'dados', coletados da minuta no inicio do script - o CPF nao aparece
    na tela de confirmacao). Esse Zap aciona outro robo do outro lado que
    faz as proximas acoes do fluxo - por isso essa notificacao e CRITICA,
    NUNCA pode falhar em silencio (regra explicita do usuario em
    2026-08-01, depois de uma falha real de clique que travou o envio sem
    nenhuma recuperacao).

    Cadeia de seguranca (nessa ordem), NENHUMA delas levanta excecao pra
    fora desta funcao - o protocolo real ja aconteceu antes desta chamada,
    entao uma falha aqui NUNCA deve fazer parecer que a peticao em si
    falhou, e NUNCA deve travar o processamento do proximo cliente:
      1. A mensagem completa e SEMPRE colada no log/Memo (ver log() logo
         abaixo), nao importa o que acontecer depois - pior caso, fica
         registrada pro advogado copiar/colar manualmente.
      2. Tenta o WhatsApp ate 3x (whatsapp_client.enviar_whatsapp_com_retentativas
         - cada nova tentativa abre uma aba nova, tenta se recuperar
         sozinho).
      3. Se as 3 tentativas de WhatsApp falharem, manda a MESMA mensagem
         pelo Telegram como fallback (ignorar_toggle=True - ignora o
         interruptor geral TELEGRAM_ATIVO=False, que continua valendo pra
         alertas rotineiros, so nao pra esse) e avisa claramente no log
         que o WhatsApp falhou mas o Telegram foi enviado.
      4. Segue pro proximo cliente de qualquer forma - nunca trava o
         pipeline por causa de um canal de notificacao.

    Retorna ``(mensagem, whatsapp_ok)`` em caso de sucesso na deteccao da
    tela de confirmacao, ou None
    se nao foi possivel nem detectar a tela de confirmacao / extrair o
    numero do processo - quem chama (ex.: orquestrador_eproc.py) usa esse
    retorno pra tambem encaminhar a mesma mensagem por outro canal.
    """
    log("=" * 70)
    log("Aguardando a tela de confirmacao do protocolo ('Processo distribuído.' / 'Nº Processo:')...")

    nome_cliente_fallback = _nome_cliente_da_pasta(dados["pasta_cliente"])

    def _alertar_falha_critica_notificacao(motivo):
        # Regra explicita do usuario (2026-08-07, depois do Zap da Lilian
        # Vilas Boas Vieira nao ter saido em silencio): se nem o numero do
        # processo puder ser extraido da tela, o WhatsApp de verdade nem
        # sera tentado - sem isso, a UNICA pista ficava perdida no meio do
        # log ate o resumo final da fila. Dispara um alerta de Telegram
        # IMEDIATO (ignorar_toggle=True) com o que se sabe (protocolo ja
        # aconteceu, cliente, URL atual) pra um humano ser avisado na hora,
        # nao so no fim da fila inteira.
        mensagem_alerta = (
            "ALERTA CRITICO: protocolo pode ter sido concluido, mas a notificacao "
            f"automatica FALHOU ao identificar a tela de confirmacao.\n"
            f"Cliente: {nome_cliente_fallback}\n"
            f"Motivo: {motivo}\n"
            f"URL atual: {driver.current_url}\n"
            "Confira manualmente e avise o cliente/proximo robo pelo WhatsApp."
        )
        log(mensagem_alerta, "ERROR")
        telegram_alertas.enviar_alerta(mensagem_alerta, log=log, ignorar_toggle=True)

    try:
        texto_pagina = _extrair_texto_confirmacao(driver)
    except Exception as e:
        motivo = f"tela de confirmacao do protocolo nao apareceu a tempo ({_mensagem_curta(e)})"
        log(f"AVISO: {motivo} - notificacao de WhatsApp NAO enviada.")
        _alertar_falha_critica_notificacao(motivo)
        return None

    numero_processo, juizo = _extrair_numero_processo_e_juizo(texto_pagina)
    if not numero_processo:
        motivo = "nao consegui extrair o numero do processo da tela de confirmacao"
        log(f"AVISO: {motivo} - notificacao de WhatsApp NAO enviada.")
        _alertar_falha_critica_notificacao(motivo)
        return None
    if not juizo:
        log("AVISO: nao consegui extrair o Juizo da tela de confirmacao - a mensagem vai seguir sem essa linha.")

    nome_cliente = _nome_cliente_da_pasta(dados["pasta_cliente"])
    cpf_digitos = re.sub(r"\D", "", dados["cpf_autor"])

    linhas_mensagem = ["Processo distribuído", nome_cliente, f"Processo número: {numero_processo}"]
    if juizo:
        linhas_mensagem.append(juizo)
    linhas_mensagem.append(f"Cpf {cpf_digitos}, Valor da causa: R$ {dados['valor_causa']}")
    mensagem = "\n".join(linhas_mensagem)

    log(f"Numero do processo: {numero_processo}")
    log(f"Juizo: {juizo}")
    # Colada no log/Memo ANTES de tentar qualquer envio - ver item 1 da
    # cadeia de seguranca no docstring acima (nunca depende de nenhum
    # canal de envio ter dado certo pra ficar registrada).
    log("=" * 70)
    log("MENSAGEM A SER ENVIADA (Processo distribuído):")
    log(mensagem)
    log("=" * 70)

    # Le o contato configurado NA HORA do envio (nunca usa o valor
    # congelado de NUMERO_WHATSAPP_BOT direto) - permite trocar o contato
    # pela tela de Configuracoes da GUI sem precisar reiniciar o processo.
    numero_destino = configuracoes.carregar_configuracoes()["whatsapp_numero"]
    log(f"Enviando notificacao via WhatsApp para {numero_destino} (ate 3 tentativas)...")
    whatsapp_ok = whatsapp_client.enviar_whatsapp_com_retentativas(
        numero_destino, mensagem, log_fn=log, tentativas=3
    )

    if whatsapp_ok:
        log("OK: notificacao de WhatsApp enviada.")
    else:
        log(
            "AVISO: as 3 tentativas de envio via WhatsApp falharam - "
            "acionando fallback pelo Telegram (mesma mensagem).",
            "ERROR",
        )
        telegram_ok = telegram_alertas.enviar_alerta(mensagem, log=log, ignorar_toggle=True)
        if telegram_ok:
            log(
                f"AVISO PARA O USUARIO: WhatsApp falhou pra '{nome_cliente}' apos 3 tentativas - "
                "notificacao ja foi enviada pelo TELEGRAM como fallback. Seguindo pro proximo cliente.",
                "ERROR",
            )
        else:
            log(
                f"ERRO CRITICO: WhatsApp E Telegram falharam pra '{nome_cliente}' - NENHUM canal confirmou "
                "o envio. A mensagem completa acima ('MENSAGEM A SER ENVIADA') precisa ser encaminhada "
                "MANUALMENTE. Seguindo pro proximo cliente mesmo assim (nunca trava o pipeline por isso).",
                "ERROR",
            )

    return mensagem, whatsapp_ok


def _confirmar_ajuizamento_se_necessario(driver, timeout=10):
    """
    Depois de clicar em 'Finalizar' (Protocolar), a funcao JS da propria
    pagina do eproc (confirmacaoParaFinalizarProcesso) abre um IFRAME
    (id='ifrSubFrm', injetado via exibirSubFrm()) com o resumo
    'Peticionamento Eletrônico' - "Resumo das Informações" (Rito, Assunto
    Principal, Partes etc.) - e um botao AZUL 'Confirmar ajuizamento'
    (id='sbmConfirmar') ANTES da tela final 'Processo distribuído.'.
    Confirmado ao vivo no eProc-TJSC em 2026-08-01 (cliente Maykson
    Willams dos Santos de Oliveira, processo 5041968-02.2026.8.24.0023).

    CORRECAO CRITICA (mesma sessao, 2026-08-01): a versao anterior desta
    funcao procurava por QUALQUER <button> visivel no DOCUMENTO PRINCIPAL
    cujo texto contivesse 'CONFIRMAR' - bug real, nao so teorico: ao vivo,
    o resumo abre DENTRO DE UM IFRAME, entao essa busca NUNCA encontrava o
    botao certo - em vez disso casava por engano com 'Confirmar seleção de
    documentos' (btnEnviarArquivos), que continua visivel na tela de
    Documentos por baixo do iframe, e clicava nele de novo (sem efeito
    nenhum, os documentos ja estavam confirmados). O script entao logava
    'PROTOCOLO CONCLUIDO' e seguia pra notificar o WhatsApp, mas o processo
    NUNCA tinha sido protocolado de verdade - o iframe com 'Confirmar
    ajuizamento' ficava aberto, esperando um clique que nunca vinha. So foi
    percebido porque o usuario estava acompanhando a tela ao vivo.

    Por isso agora troca EXPLICITAMENTE pro iframe #ifrSubFrm antes de
    procurar o botao (por id 'sbmConfirmar' primeiro, texto 'CONFIRMAR'
    como fallback) - se o iframe nao aparecer em 'timeout' segundos, assume
    que este eProc pulou direto pra tela final (nem todos mostram essa
    etapa extra) e volta sem erro. SEMPRE volta pro default_content antes
    de retornar (ache o botao ou nao), pra nao deixar quem chama preso
    dentro do iframe.
    """
    try:
        iframe = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "ifrSubFrm"))
        )
    except Exception:
        log("   Nenhuma tela de resumo extra ('Peticionamento Eletrônico') apareceu apos o protocolo - seguindo direto.")
        return False

    driver.switch_to.frame(iframe)
    try:
        botoes_id = driver.find_elements(By.ID, "sbmConfirmar")
        if botoes_id:
            botao = botoes_id[0]
        else:
            candidatos = [
                b for b in driver.find_elements(By.TAG_NAME, "button")
                if b.is_displayed() and "CONFIRMAR" in (b.text or "").upper()
            ]
            if not candidatos:
                log("   AVISO: iframe de resumo ('Peticionamento Eletrônico') apareceu, mas nao achei o botao "
                    "'Confirmar ajuizamento' (nem id='sbmConfirmar' nem texto 'Confirmar') - revisar manualmente.")
                return False
            botao = candidatos[0]

        log(f"   Tela de resumo ('Peticionamento Eletrônico', dentro do iframe #ifrSubFrm) detectada - "
            f"clicando em '{botao.text}'.")
        try:
            botao.click()
        except Exception:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", botao)
            driver.execute_script("arguments[0].click();", botao)
        return True
    finally:
        driver.switch_to.default_content()


def clicar_finalizar(driver):
    """
    Clica no botao que realmente PROTOCOLA a peticao - o unico ponto de
    todo o script que faz algo irreversivel. So deve ser chamado depois de
    confirmacao explicita do usuario (ver prompt 'PROTOCOLAR (S/N)?' em
    main()). Tenta id='btnSalvar' (visto ao vivo no eproc-TJSC),
    name='sbmProcessoEtapa4' e por fim o texto visivel 'Finalizar', nessa
    ordem - nao confirmado se o id/name se repete em outros tribunais.
    """
    botao = None
    for by, valor in ((By.ID, "btnSalvar"), (By.NAME, "sbmProcessoEtapa4")):
        elementos = driver.find_elements(by, valor)
        if elementos:
            botao = elementos[0]
            break

    if not botao:
        try:
            botao = WebDriverWait(driver, 10).until(
                EC.element_to_be_clickable((By.XPATH, "//button[contains(text(), 'Finalizar')]"))
            )
        except Exception:
            raise RuntimeError("PAROU: nao achei o botao 'Finalizar' (nem id='btnSalvar', nem name='sbmProcessoEtapa4', nem texto 'Finalizar').")

    # Ultima barreira imediatamente antes da acao irreversivel. Se o fluxo
    # foi retomado/reiniciado no meio e perdeu a auditoria da Localidade,
    # nao protocola no escuro: exige que a etapa 1 tenha sido observada e
    # confirmada por esta mesma execucao.
    localidade_auditada = getattr(
        driver, "_vitorbot_localidade_judicial_confirmada", None
    )
    if not localidade_auditada:
        raise RuntimeError(
            "BLOQUEIO DE SEGURANCA: Localidade Judicial nao foi auditada nesta "
            "execucao. Nao vou protocolar sem reler e confirmar a etapa 1."
        )
    _proibir_localidade_eproc_especializada(localidade_auditada)
    log(
        "BARREIRA PRE-PROTOCOLO: Localidade Judicial reconfirmada como segura: "
        f"'{localidade_auditada}'."
    )

    log("Clicando em 'Finalizar' - PROTOCOLANDO A PETICAO...")
    try:
        botao.click()
    except Exception as e:
        # Elemento existe e foi achado certo, mas algo sobreposto na tela
        # (ex.: barra de aviso fixa no topo) pode bloquear o clique fisico
        # (ElementClickInterceptedException) - clique via JS ignora
        # sobreposicao visual, dispara o mesmo evento de clique do botao.
        log(f"   Clique normal falhou ({_mensagem_curta(e)}) - tentando clique via JavaScript.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", botao)
        driver.execute_script("arguments[0].click();", botao)

    # Pode aparecer uma segunda confirmacao nativa ("tem certeza?") - o
    # usuario ja deu consentimento explicito no prompt S/N antes de
    # chegar aqui, entao aceitar essa segunda confirmacao so completa o
    # que ja foi autorizado, nao e uma nova decisao.
    try:
        alerta = WebDriverWait(driver, 5).until(EC.alert_is_present())
        texto_alerta = alerta.text
        alerta.accept()
        log(f"Alerta de confirmacao apos Finalizar: '{texto_alerta}' - aceito.")
    except Exception:
        pass

    # Alguns eProcs mostram uma tela/DIV extra de resumo ('Peticionamento
    # Eletrônico') com um botao 'Confirmar Ajuizamento' antes da tela final
    # 'Processo distribuído.' - ver _confirmar_ajuizamento_se_necessario.
    _confirmar_ajuizamento_se_necessario(driver)

    time.sleep(2)
    log("=" * 70)
    log(f"PROTOCOLO CONCLUIDO. URL final: {driver.current_url}")
    log(f"Titulo da pagina: {driver.title}")
    log("=" * 70)


# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------

def main():
    if len(sys.argv) < 2:
        print('Uso: python eproc_peticionar.py "<trecho do nome da pasta do cliente>"')
        sys.exit(1)

    trecho_nome = sys.argv[1]
    pasta_cliente = localizar_pasta_cliente(trecho_nome)
    log(f"Pasta do cliente: {pasta_cliente}")

    dados = coletar_dados_cliente(pasta_cliente)

    uf = dados.get("uf")
    if not uf:
        log("AVISO: nao consegui identificar a UF do cliente na minuta - nao ha como verificar qual eProc abrir. Saindo.")
        sys.exit(1)

    url_esperada = _url_eproc_esperada(uf)
    if not url_esperada:
        log(f"AVISO: nao ha eProc catalogado pra UF={uf} (tj_catalog.json) - nao decidi ir pra outro sistema "
            "(e-SAJ/PJe/Projudi) sozinho. Saindo.")
        sys.exit(1)
    dominio_esperado = _dominio_eproc_esperado(uf)
    log(f"UF do cliente: {uf} - eProc esperado em: {url_esperada}")

    try:
        driver = conectar_aba_eproc(dominio_esperado=dominio_esperado, url_para_abrir=url_esperada)
    except RuntimeError as e:
        log(f"AVISO: {e}")
        sys.exit(1)

    clicar_peticao_inicial(driver)
    preencher_etapa1(driver, dados)
    preencher_etapa2(driver)
    preencher_etapa3_autor(driver, dados)
    preencher_etapa4_reus(driver, dados)
    documentos_ok = preencher_etapa5_documentos(driver, dados)

    if not documentos_ok:
        log("Documentos nao confirmados sem pendencia - NAO vou perguntar sobre protocolar. Revisar manualmente.")
        return

    log("=" * 70)
    resposta = input("PROTOCOLAR (S/N)? ").strip().upper()
    if resposta != "S":
        log(f"Resposta '{resposta}' - NAO protocolando. Peticao fica pronta na tela pra revisao/protocolo manual.")
        return

    clicar_finalizar(driver)
    notificar_protocolo_via_whatsapp(driver, dados)


if __name__ == "__main__":
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stderr is not None:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    main()
