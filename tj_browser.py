"""
Abre, via Selenium (mesma convencao de CDP na porta 9222 usada pelo projeto
irmao WebWhatsApp), o portal do TJ correspondente ao cliente e tenta focar
automaticamente o campo de token do certificado digital em nuvem, deixando o
cursor pronto para o advogado digitar o codigo manualmente.
"""
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.webdriver.edge.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

import controle_execucao
import pin_certificado
import extrair_endereco
import verificar_minuta

DEBUG_PORT = "9222"

# Mapeamento fixo confirmado pelo usuario em 2026-07-26 (ver memoria de projeto
# 'esaj-classificacao-documentos'): nao existe opcao de "Tipo do documento" no
# e-SAJ especifica pra bancario/sigilo bancario, entao esses valores foram
# escolhidos manualmente e devem ser reaproveitados sem perguntar de novo pros
# proximos clientes. Chave = substring (sem acento, maiuscula) do nome do
# arquivo padrao da pasta do cliente; valor = texto exato da opcao no e-SAJ.
# ORDEM IMPORTA: _tipo_documento_padrao_esaj usa a PRIMEIRA chave que bater
# como substring - por isso 'DOCUMENTO' (generico, adicionado em 2026-08-02)
# fica DEPOIS de 'DOCUMENTOS PESSOAIS' nesta lista: 'DOCUMENTOS' ja contem
# 'DOCUMENTO' como substring, entao se 'DOCUMENTO' viesse antes ela roubaria
# o match de qualquer arquivo 'Documentos Pessoais.pdf' (que deve continuar
# caindo no Tipo mais especifico 'Documentos Pessoais', nao no generico
# 'Documento 1').
CLASSIFICACAO_DOCUMENTOS_ESAJ = [
    ("PROCURACAO", "Procuração"),
    ("DOCUMENTOS PESSOAIS", "Documentos Pessoais"),
    ("DOCUMENTO PESSOAL", "Documentos Pessoais"),
    ("DECLARACAO DE HIPOSSUFICIENCIA", "Justiça Gratuita"),
    ("AUTORIZACAO DE QUEBRA DE SIGILO BANCARIO", "Documentos Pessoais"),
    ("EXTRATOS BANCARIOS", "Documentos Pessoais"),
    ("COMPROVANTE DE RESIDENCIA", "Comprovante de Residência"),
    ("PRINTS DAS PLATAFORMAS", "Documentação"),
    # Confirmado pelo usuario em 2026-08-02 (cliente José Carlos Duarte
    # Aureliano): pega arquivos como 'Documento Pessoal.pdf' (singular, nao
    # bate com 'DOCUMENTOS PESSOAIS' acima) e 'Documentos de Apoio.pdf'.
    ("DOCUMENTO", "Documento 1"),
    ("PRINT", "Captura de Tela - Print"),
]

# O combo e-SAJ nem sempre oferece "Comprovante de Residencia". A regra e
# da plataforma, nao de um tribunal especifico: se a primeira pesquisa
# voltar vazia, usa imediatamente o tipo amplo confirmado pelo usuario.
# Se a pesquisa da primeira tentativa voltar vazia, usa imediatamente o tipo
# amplo confirmado pelo usuario, sem repetir a busca que acabou de falhar.
CLASSIFICACAO_DOCUMENTOS_ESAJ_FALLBACK = [
    ("COMPROVANTE DE RESIDENCIA", "Documentos Pessoais"),
]
BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
PROFILE_DIR = os.path.join(BASE_DIR, "edge_profile")

# Certificado padrao pro login automatico no e-SAJ (ver memoria de projeto
# 'pin-certificado-automatico', atualizacao de 2026-07-27): sempre o TOKEN
# FISICO de VITOR ANDRE VIANA (selecionar_certificado_e_entrar ja pega a
# ULTIMA ocorrencia desse nome na lista, que e o token fisico). PIN
# cadastrado em credentials/tokens_certificados.json.
NOME_CERTIFICADO_PADRAO = "VITOR ANDRE VIANA"

_MAIUSCULAS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MINUSCULAS = "abcdefghijklmnopqrstuvwxyz"

# Qualquer input cujo id/name/placeholder/aria-label contenha "token" - heuristica
# generica, pois o campo exato varia por provedor de certificado em nuvem
# (Safeweb, Certisign, BRy, etc). Se nao encontrar, so deixa a pagina aberta
# para o advogado localizar/preencher manualmente.
XPATH_CAMPO_TOKEN = (
    "//input[contains(translate(@id,'{maiusc}','{minusc}'),'token') "
    "or contains(translate(@name,'{maiusc}','{minusc}'),'token') "
    "or contains(translate(@placeholder,'{maiusc}','{minusc}'),'token') "
    "or contains(translate(@aria-label,'{maiusc}','{minusc}'),'token')]"
).format(maiusc=_MAIUSCULAS, minusc=_MINUSCULAS)


def get_chrome_path():
    """Localiza o Microsoft Edge usado pelos portais judiciais.

    O nome da funcao foi preservado por compatibilidade interna. O Chrome
    continua reservado ao WhatsApp (porta 9230); o navegador judicial usa
    Edge porque o eProc-TJMG validou o certificado do Vitor nele e rejeitou
    o mesmo token no Chrome.
    """
    caminhos = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expanduser(r"~\AppData\Local\Microsoft\Edge\Application\msedge.exe"),
    ]
    for caminho in caminhos:
        if os.path.exists(caminho):
            return caminho
    return "msedge.exe"


def conectar_chrome(log=print):
    """
    Conecta via CDP ao Edge judicial aberto na porta 9222 ou abre um novo.

    O Chrome recem-aberto usa '--disable-blink-features=AutomationControlled'
    (aprendido ao vivo em 2026-07-27 contra o eProc TJPR: a sessao caiu duas
    vezes seguidas exatamente quando o Selenium clicou num link sensivel
    "Peticao Inicial", enquanto a navegacao manual do usuario nunca caiu -
    indicio de deteccao de automacao via 'navigator.webdriver'. Essa flag
    reduz esse sinal). So se aplica a um Chrome NOVO - se ja tiver um Chrome
    rodando na porta 9222 sem essa flag (aberto antes desta mudanca), fechar
    e deixar essa funcao abrir um novo.
    """
    options = Options()
    options.add_experimental_option("debuggerAddress", f"127.0.0.1:{DEBUG_PORT}")

    # Checagem RAPIDA via socket (so 1s) antes de tentar o attach via
    # Selenium - conectar webdriver.Chrome(options) numa porta sem NADA
    # escutando pode demorar dezenas de segundos pra falhar (confirmado ao
    # vivo em 2026-07-30: o botao 'Abrir WhatsApp' da GUI, que tinha o
    # mesmo padrao sem essa checagem, levou mais de 1 minuto pra abrir o
    # Chrome por causa disso).
    porta_ja_escutando = False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        porta_ja_escutando = s.connect_ex(("127.0.0.1", int(DEBUG_PORT))) == 0

    if porta_ja_escutando:
        try:
            driver = webdriver.Edge(options=options)
            log("[EDGE] Conectado ao Microsoft Edge judicial ja em execucao.")
            return driver
        except Exception:
            pass

    log("[EDGE] Nenhum Edge judicial com depuracao remota ativo; abrindo um novo...")
    subprocess.Popen(
        [
            get_chrome_path(),
            f"--remote-debugging-port={DEBUG_PORT}",
            f"--user-data-dir={PROFILE_DIR}",
            "--disable-blink-features=AutomationControlled",
        ]
    )

    # Poll rapido ate a porta de depuracao do Chrome recem-aberto responder,
    # em vez de um sleep fixo (que ou espera mais do que precisa, ou nao
    # espera o suficiente numa maquina mais lenta).
    fim = time.time() + 20
    while time.time() < fim:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", int(DEBUG_PORT))) == 0:
                break
        time.sleep(0.3)

    driver = webdriver.Edge(options=options)
    log("[EDGE] Conectado ao Microsoft Edge judicial recem-aberto.")
    return driver


def abrir_e_focar_token(driver, url, log=print, timeout=20):
    """
    Abre 'url' em uma nova aba, espera o campo de token aparecer e foca nele
    (sem digitar nada, sem enviar o formulario) para o advogado completar
    manualmente a autenticacao com o certificado em nuvem.
    Retorna True se achou e focou o campo, False se so abriu a pagina.
    """
    driver.switch_to.new_window("tab")
    driver.get(url)

    try:
        campo = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.XPATH, XPATH_CAMPO_TOKEN))
        )
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", campo)
        driver.execute_script("arguments[0].focus();", campo)
        log(f"  OK: campo de token encontrado e focado em {url}")
        return True
    except Exception:
        log(
            f"  AVISO: nao achei automaticamente um campo de token em {url} - "
            "pagina aberta para preenchimento manual."
        )
        return False


def selecionar_certificado_e_entrar(driver, nome_certificado, log=print, timeout=20):
    """
    Especifico do e-SAJ (validado ao vivo em 2026-07-26 contra o TJSP): espera
    a extensao do certificado (Lacuna) popular o <select id="certificados">,
    seleciona a opcao cujo texto contenha 'nome_certificado' e clica em
    'Entrar' (#submitCertificado). Retorna a URL de antes do clique (usada
    por quem chama para saber quando o login realmente aconteceu). Nao mexe
    na janela nativa do PIN que aparece em seguida - isso e responsabilidade
    de pin_certificado.observar_e_preencher_pin, que deve estar rodando em
    thread separada ANTES de chamar essa funcao (o clique em Entrar e o que
    dispara a janela do PIN).

    Se houver MAIS de uma opcao com o mesmo nome (confirmado em 2026-07-27:
    a lista pode trazer o mesmo advogado duas vezes - um certificado em nuvem
    e um token fisico - com o token fisico aparecendo por ULTIMO), seleciona
    a ULTIMA ocorrencia, nao a primeira.

    BUG REAL confirmado ao vivo em 2026-08-02 (varias tentativas seguidas,
    cliente José Carlos Duarte Aureliano): a extensao popula o <select> de
    forma ASSINCRONA/incremental - a 1a opcao pode aparecer (satisfazendo
    "len(options) > 0") ANTES do certificado certo ter sido adicionado a
    lista, fazendo o codigo falhar com "nao encontrado" mesmo o certificado
    aparecendo la corretamente 1-2s depois (confirmado inspecionando o
    <select> manualmente logo apos a excecao). Por isso agora espera
    especificamente por uma opcao cujo texto contenha 'nome_certificado'
    (nao so "qualquer opcao existir") - sinal de conclusao muito mais forte,
    ainda dentro do mesmo 'timeout'.
    """
    try:
        WebDriverWait(driver, timeout).until(
            lambda d: any(
                nome_certificado.upper() in o.text.upper()
                for o in Select(d.find_element(By.ID, "certificados")).options
            )
        )
    except Exception:
        pass  # cai no diagnostico abaixo (lista de opcoes vistas na mensagem de erro), nao trava aqui
    select = Select(driver.find_element(By.ID, "certificados"))

    opcoes_correspondentes = [o for o in select.options if nome_certificado.upper() in o.text.upper()]
    if not opcoes_correspondentes:
        opcoes_vistas = [o.text for o in select.options]
        raise RuntimeError(
            f"Certificado contendo '{nome_certificado}' nao encontrado na lista do e-SAJ apos {timeout}s "
            f"(opcoes vistas: {opcoes_vistas})."
        )

    opcao_escolhida = opcoes_correspondentes[-1]
    select.select_by_visible_text(opcao_escolhida.text)
    log(f"  OK: certificado selecionado: {opcao_escolhida.text}")

    url_antes = driver.current_url
    driver.find_element(By.ID, "submitCertificado").click()
    log("  OK: cliquei em 'Entrar' com o certificado selecionado.")
    return url_antes


def _confirmar_dados_cna_se_aparecer(driver, log=print, timeout=5):
    """
    Depois do login por certificado, ALGUNS tribunais e-SAJ mostram uma
    tela extra 'Cadastro de Usuario' ("Seus dados no portal e-SAJ foram
    atualizados com base no Cadastro Nacional dos Advogados (CNA). Confira
    abaixo:") com um botao 'OK' (id='confirmarDados') antes de seguir pro
    portal de verdade - CONFIRMADO AO VIVO 2026-08-03 (e-SAJ-TJAL, cliente
    Rogerio Francisco Barbosa de Lins). Clica se aparecer; nunca trava se
    nao aparecer (a maioria dos tribunais - ex. TJSP - nao tem essa tela).
    """
    try:
        botao = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((By.ID, "confirmarDados")))
        botao.click()
        log("  OK: tela de confirmacao de dados (CNA) apareceu - 'OK' clicado.")
        time.sleep(1)
    except Exception:
        pass  # tela nao apareceu - segue normal


def _clicar_por_texto(driver, texto, seletor_css, timeout=15):
    """
    Espera e clica no primeiro elemento que bate 'seletor_css' cujo texto
    visivel seja EXATAMENTE 'texto' (apos strip) - usado pro portal novo
    do e-SAJ (ver criar_peticao_inicial_1_grau), onde varios niveis de
    menu/cards reusam a MESMA classe CSS pra textos diferentes (nao da pra
    confiar so na classe, precisa casar o texto tambem, nunca por indice).
    """
    def _achar(d):
        for el in d.find_elements(By.CSS_SELECTOR, seletor_css):
            if el.text.strip() == texto:
                return el
        return False

    el = WebDriverWait(driver, timeout).until(_achar)
    driver.execute_script("arguments[0].click();", el)
    return el


def criar_peticao_inicial_1_grau(driver, log=print, timeout=20):
    """
    Especifico do e-SAJ: na tela de Peticionamento pos-login, chega no
    formulario de Peticao Inicial de 1o Grau, deixando-o aberto para o
    advogado anexar os documentos e revisar. A automacao NUNCA clica em
    'Protocolar' - isso continua sendo decisao humana.

    2 fluxos DIFERENTES confirmados ao vivo (mesmo software e-SAJ, portais
    de tela diferentes por tribunal):

    1. TJSP (validado 2026-07-26) - a tela pos-login ja tem o botao
       'Criar Peticao Inicial' (dropdown, id='dropdownCriarPeticaoInicial')
       direto: clica ele + 'Peticionamento Inicial de 1o Grau'
       (id='botaoCriarPeticaoInicialPG') e pronto.

    2. TJAL (confirmado ao vivo 2026-08-03, cliente Rogerio Francisco
       Barbosa de Lins - roteiro passo a passo ensinado pelo usuario
       direto da tela real) - portal mais novo, SEM esse dropdown:
       a. Pode aparecer uma tela extra de confirmar dados do CNA antes
          (ver _confirmar_dados_cna_se_aparecer) - sempre tentada primeiro.
       b. Cai na home do 'Portal de Servicos' - clica no item de menu
          lateral 'Peticionamento Eletrônico'.
       c. Abre uma tela com 3 cards ('Peticionamento Eletrônico de 1º
          Grau'/'de 2º Grau'/'Turmas Recursais...') - clica no de 1º Grau.
       d. Abre OUTRA tela, agora com 3 cards ('Peticionamento Inicial de
          1º Grau'/'Peticionamento Intermediário...'/'Consulta de
          Petições...') - clica no 'Peticionamento Inicial de 1º Grau'.
       e. Ai sim abre o formulario real da peticao (mesma estrutura do
          TJSP: Foro/Competencia/Classe/Assunto/Partes/Certificado).

    Tenta o fluxo 1 (TJSP) primeiro com timeout curto; se o dropdown nao
    aparecer, cai pro fluxo 2 (portal novo) - generaliza pra qualquer
    tribunal com esse portal, nao fica hardcoded so pro TJAL.
    """
    _confirmar_dados_cna_se_aparecer(driver, log=log)

    try:
        botao_dropdown = WebDriverWait(driver, 6).until(
            EC.element_to_be_clickable((By.ID, "dropdownCriarPeticaoInicial"))
        )
        botao_dropdown.click()
        log("  OK: 'Criar Peticao Inicial' clicado (dropdown aberto) - portal classico (TJSP).")

        link_1grau = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.ID, "botaoCriarPeticaoInicialPG"))
        )
        link_1grau.click()
        log("  OK: 'Criar Peticao Inicial de 1o Grau' clicado.")
        return
    except Exception:
        log("  AVISO: dropdown classico de 'Criar Peticao Inicial' nao apareceu - tentando o portal novo (fluxo TJAL).")

    _clicar_por_texto(driver, "Peticionamento Eletrônico", "div.text-xs.text-neutral-400", timeout=timeout)
    log("  OK: menu lateral 'Peticionamento Eletrônico' clicado.")
    time.sleep(1.5)

    _clicar_por_texto(driver, "Peticionamento Eletrônico de 1º Grau", "div.text-xs.text-neutral-400", timeout=timeout)
    log("  OK: card 'Peticionamento Eletrônico de 1º Grau' clicado.")
    time.sleep(1.5)

    _clicar_por_texto(driver, "Peticionamento Inicial de 1º Grau", "h3.card-title", timeout=timeout)
    log("  OK: card 'Peticionamento Inicial de 1º Grau' clicado - formulario da peticao deve estar aberto.")
    time.sleep(1.5)


def _sessao_ja_autenticada(driver, timeout=10):
    """
    Depois de abrir a URL de login, o e-SAJ pode pular direto pra tela de
    Peticionamento (sem mostrar o <select> de certificado de novo) se a
    sessao do navegador ja estiver autenticada - confirmado ao vivo: a
    partir do 2o cliente processado no mesmo Chrome (mesma sessao/cookies),
    a tela de certificado nao aparece mais. Retorna True nesse caso, False
    se a tela de selecionar certificado apareceu normalmente.
    """
    fim = time.time() + timeout
    while time.time() < fim:
        controle_execucao.verificar_pausa()
        if driver.find_elements(By.ID, "certificados"):
            return False
        if driver.find_elements(By.ID, "dropdownCriarPeticaoInicial"):
            return True
        time.sleep(0.5)
    return False


def logar_e_criar_peticao_inicial_esaj(driver, url_login, nome_certificado, log=print):
    """
    Fluxo completo do e-SAJ, validado ao vivo em 2026-07-26/27 contra o TJSP:
    abre 'url_login' em nova aba e, se a sessao do navegador ainda nao
    estiver autenticada, seleciona o certificado configurado, clica
    'Entrar' e deixa o PIN nativo ser preenchido e confirmado sozinho
    (pin_certificado, em thread separada). Se a sessao ja estiver
    autenticada (cliente seguinte no mesmo Chrome), pula direto essa parte.
    Em seguida abre o formulario de Peticao Inicial de 1o Grau. Nao preenche
    nem protocola a peticao - para nesse ponto para o advogado continuar
    manualmente.

    O PIN usado e o cadastrado para 'nome_certificado' em
    credentials/tokens_certificados.json - NUNCA lido
    da propria janela nativa (o texto dela, ex: "Certisign", e o nome
    generico da certificadora, nao identifica de forma unica qual certificado
    e - ver aviso em pin_certificado.py). Se nao houver PIN cadastrado pra
    esse nome, o PIN fica sem preenchimento automatico (nao adivinha).

    So validado para o e-SAJ (ids desta funcao sao especificos desse
    sistema) - nao usar para TJs com outro sistema de peticionamento
    (PJe, Eproc, Projudi etc.) sem antes validar contra o site real deles.
    """
    driver.switch_to.new_window("tab")
    driver.get(url_login)

    if _sessao_ja_autenticada(driver):
        log("  OK: sessao do e-SAJ ja estava autenticada neste navegador - pulei certificado/PIN.")
    else:
        pin = pin_certificado.obter_pin_por_certificado(nome_certificado)
        if not pin:
            log(f"  AVISO: nenhum PIN cadastrado para '{nome_certificado}' - PIN nao sera preenchido automaticamente.")
        # O timeout do WebDriverWait abaixo (espera o login/URL mudar)
        # PRECISA ser >= o timeout do observador de PIN em thread separada
        # (pin_certificado.observar_e_preencher_pin, default 180s) - bug
        # real confirmado ao vivo em 2026-07-31: com o WebDriverWait
        # fixado em so 90s, o fluxo principal desistia (TimeoutException,
        # engolida pelo try/except de quem chama) ANTES do observador
        # sequer ter chance de achar a janela do PIN, deixando a thread do
        # PIN "orfa" rodando sozinha em segundo plano ate seus proprios
        # 180s (log aparecendo minutos DEPOIS do pipeline ja ter anunciado
        # "PROCESSO CONCLUIDO") - e o fluxo principal nunca chegava a
        # clicar 'Criar Peticao Inicial'.
        timeout_observador_pin = 180
        pin_thread = threading.Thread(
            target=pin_certificado.observar_e_preencher_pin,
            args=(pin,),
            kwargs={"log": log, "timeout": timeout_observador_pin},
            daemon=True,
        )
        pin_thread.start()

        url_antes = selecionar_certificado_e_entrar(driver, nome_certificado, log=log)
        WebDriverWait(driver, timeout_observador_pin + 10).until(lambda d: d.current_url != url_antes)
        pin_thread.join(timeout=5)
        log(f"  OK: login efetuado - {driver.current_url}")

    criar_peticao_inicial_1_grau(driver, log=log)


def enviar_documentos(driver, caminhos_arquivos, log=print, timeout=15):
    """
    Envia 'caminhos_arquivos' (lista de caminhos absolutos locais) pro
    formulario de Peticao Inicial aberto do e-SAJ, via o <input type="file"
    multiple> que fica escondido dentro do botao #botaoAdicionarDocumento.
    Validado ao vivo em 2026-07-26 (cliente Elisa Fernandes) - clicar o botao
    via Selenium NAO abre o dialogo nativo do Windows de forma confiavel
    (timing inconsistente); 'send_keys' direto no input escondido e o jeito
    robusto, sem depender de dialogo nenhum.
    """
    campo = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "#botaoAdicionarDocumento input[type=file]"))
    )
    campo.send_keys("\n".join(caminhos_arquivos))
    log(f"  OK: {len(caminhos_arquivos)} documento(s) enviado(s) para upload.")


# Emojis usados pelo projeto como marcador de status no nome do arquivo
# (🔵 CONFERIDO, 🔴 inconsistencia - ver main.py PREFIXO_CONFERIDO/
# EMOJI_CONFERIDO_OK) - confirmado ao vivo em 2026-08-01 (e-SAJ-TJSP,
# cliente José Carlos Duarte Aureliano): o upload de um arquivo com '🔵' no
# nome foi REJEITADO pelo e-SAJ com o alerta "O nome do documento possui
# caracteres inválidos", abrindo um modal (uib-modal-window) que trava
# qualquer clique seguinte na pagina ate ser fechado (ESC fecha). Letras
# acentuadas (é/ã/ç etc.) e parenteses passaram sem problema no mesmo
# teste - por isso a sanitizacao aqui e BEM MAIS ESTREITA que a do eproc
# (_preparar_arquivos_upload, que remove tambem acentos/parenteses): so
# remove os emojis de marcador conhecidos, preservando o resto do nome
# como esta.
_RE_EMOJI_MARCADOR_ARQUIVO = re.compile("[\U0001F300-\U0001FAFF]")


def _hash_arquivo(caminho):
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _remover_duplicatas_por_conteudo(caminhos, log=print):
    """
    Remove da lista qualquer arquivo com o MESMO CONTEUDO (hash SHA256) de
    um arquivo anterior - confirmado ao vivo em 2026-08-01 (mesmo cliente/
    caso acima): a pasta tinha 'Minuta ...pdf' e '🔵 CONFERIDO - Minuta
    ...pdf' AO MESMO TEMPO, byte a byte identicos (sobra de uma renomeacao
    anterior que nao apagou a copia com o nome antigo - ver
    eproc_peticionar.localizar_pdf_minuta, que ja trata esse mesmo caso pro
    eproc). Sem essa checagem, o mesmo documento seria enviado 2x pro
    e-SAJ como peticoes/anexos separados. 'caminhos' ja deve estar
    ordenado com o nome preferido primeiro (enviar_e_classificar_documentos_esaj
    ordena por nome, e '🔵' tem codigo Unicode mais alto que qualquer letra
    latina, entao a copia SEM o prefixo sempre aparece primeiro e e a
    mantida).
    """
    hashes_vistos = {}
    resultado = []
    for caminho in caminhos:
        h = _hash_arquivo(caminho)
        if h in hashes_vistos:
            log(f"   '{os.path.basename(caminho)}' tem o MESMO CONTEUDO de "
                f"'{os.path.basename(hashes_vistos[h])}' - pulando upload duplicado.")
            continue
        hashes_vistos[h] = caminho
        resultado.append(caminho)
    return resultado


def _preparar_arquivos_upload_esaj(caminhos_originais, log=print):
    """
    Copia pra um dir temporario, com o(s) emoji(s) de marcador removido(s)
    do nome (ver _RE_EMOJI_MARCADOR_ARQUIVO), qualquer arquivo cujo nome
    tenha um - NUNCA renomeia o arquivo original do cliente. Arquivo sem
    emoji no nome passa direto, mesmo caminho original.
    """
    dir_temp = tempfile.mkdtemp(prefix="esaj_upload_")
    caminhos_finais = []
    for caminho in caminhos_originais:
        nome = os.path.basename(caminho)
        nome_sem_marcador = re.sub(
            r"^[^A-Za-z0-9]*CONFERIDO[\s\-–—:]*",
            "",
            nome,
            count=1,
            flags=re.IGNORECASE,
        )
        if nome_sem_marcador != nome or _RE_EMOJI_MARCADOR_ARQUIVO.search(nome):
            novo_nome = re.sub(
                r"\s{2,}", " ", _RE_EMOJI_MARCADOR_ARQUIVO.sub("", nome_sem_marcador)
            ).strip(" -")
            novo_caminho = os.path.join(dir_temp, novo_nome)
            shutil.copy2(caminho, novo_caminho)
            log(f"   '{nome}' tem marcador de controle no nome - copia de upload: '{novo_nome}'")
            caminhos_finais.append(novo_caminho)
        else:
            caminhos_finais.append(caminho)
    return caminhos_finais


def _li_do_documento_esaj(driver, nome_arquivo, timeout=15):
    """Acha o <li> do card de um documento ja enviado, pelo nome (via aria-label do link de download)."""
    xpath = (
        f"//a[contains(@aria-label, 'Baixar arquivo') and contains(@aria-label, \"{nome_arquivo}\")]"
        "/ancestor::li[contains(@class,'card-doc__list__item')]"
    )
    return WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.XPATH, xpath)))


def _documento_principal_esaj(driver, nome_arquivo=None):
    """Retorna True se ja existe Peticao principal (e, opcionalmente, se e o arquivo esperado)."""
    links = driver.find_elements(
        By.CSS_SELECTOR,
        ".documentos-digitais__list__item__principal a[aria-label^='Baixar arquivo']",
    )
    if not links:
        return False
    if not nome_arquivo:
        return True
    esperado = verificar_minuta._sem_acento(nome_arquivo).strip().upper()
    return any(
        esperado in verificar_minuta._sem_acento(link.get_attribute("aria-label") or "").upper()
        for link in links
    )


def _li_documento_esaj_se_existir(driver, nome_arquivo):
    xpath = (
        f"//a[contains(@aria-label, 'Baixar arquivo') and contains(@aria-label, \"{nome_arquivo}\")]"
        "/ancestor::li[contains(@class,'card-doc__list__item')]"
    )
    elementos = driver.find_elements(By.XPATH, xpath)
    return elementos[0] if elementos else None


def peticao_esaj_aberta_corresponde_a_pasta(driver, pasta_cliente):
    """Confirma pelo nome dos PDFs que a peticao aberta e do cliente atual."""
    if "/petpg/peticoes/inicial/" not in (driver.current_url or "").lower():
        return False
    nomes_tela = {
        verificar_minuta._sem_acento(
            (link.get_attribute("aria-label") or "").removeprefix("Baixar arquivo ")
        ).strip().upper()
        for link in driver.find_elements(By.CSS_SELECTOR, "a[aria-label^='Baixar arquivo']")
    }
    nomes_pasta = {
        verificar_minuta._sem_acento(
            re.sub(r"\s{2,}", " ", _RE_EMOJI_MARCADOR_ARQUIVO.sub("", nome)).strip(" -")
        ).strip().upper()
        for nome in os.listdir(pasta_cliente)
        if nome.lower().endswith(".pdf")
    }
    # A Minuta e a identidade mais forte. Exige tambem um segundo PDF para
    # nao confundir duas peticoes vazias/antigas do mesmo navegador.
    intersecao = nomes_tela & nomes_pasta
    return len(intersecao) >= 2 and any("MINUTA" in nome for nome in intersecao)


def _controle_definir_como_peticao(li):
    """Acha o controle laranja pelo title antigo OU pelo span/texto visto no TJAL."""
    candidatos = li.find_elements(By.CSS_SELECTOR, "button, a, span")
    for elemento in candidatos:
        texto = verificar_minuta._sem_acento(elemento.text or "").strip().upper()
        titulo = verificar_minuta._sem_acento(elemento.get_attribute("title") or "").strip().upper()
        classe = verificar_minuta._sem_acento(elemento.get_attribute("class") or "").strip().upper()
        if (
            "DEFINIR COMO PETICAO" in texto
            or "DEFINE ARQUIVO" in titulo
            or "DEFINIR-COMO-PETICAO" in classe
        ):
            if elemento.tag_name.lower() == "span":
                ancestrais = elemento.find_elements(By.XPATH, "ancestor::button[1] | ancestor::a[1]")
                if ancestrais:
                    return ancestrais[0]
            return elemento
    return None


def aguardar_uploads_esaj_concluidos(driver, nomes_arquivos, log=print, timeout_por_tentativa=45):
    """Espera os cards e os controles 'Definir como peticao' de verdade.

    O send_keys apenas inicia os uploads. Para nove PDFs no TJAL, os cards
    terminaram de montar depois do antigo timeout de 15s. Agora sao feitas
    tres esperas longas, sempre relendo o DOM do Angular.
    """
    ultimo_estado = ""

    def _pronto(d):
        nonlocal ultimo_estado
        principal_ja_definida = _documento_principal_esaj(d)
        encontrados = 0
        controles = 0
        faltantes = []
        for nome in nomes_arquivos:
            if _documento_principal_esaj(d, nome):
                encontrados += 1
                continue
            li = _li_documento_esaj_se_existir(d, nome)
            if li is None:
                faltantes.append(nome)
                continue
            encontrados += 1
            if _controle_definir_como_peticao(li) is not None:
                controles += 1
        ultimo_estado = (
            f"{encontrados}/{len(nomes_arquivos)} arquivos visiveis; "
            f"{controles} controles 'Definir como peticao'; faltantes={faltantes[:3]}"
        )
        # Antes de definir a minuta, o TJAL mostra o controle em TODOS os
        # cards. Depois que uma peticao ja foi definida, os controles somem;
        # nesse caso basta confirmar que todos os arquivos estao presentes.
        if encontrados != len(nomes_arquivos):
            return False
        if principal_ja_definida:
            return True
        return controles == len(nomes_arquivos)

    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            WebDriverWait(driver, timeout_por_tentativa).until(_pronto)
            log(f"  OK: uploads do e-SAJ concluidos e DOM pronto ({ultimo_estado}).")
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: uploads do e-SAJ ainda processando (espera {tentativa}/3): "
                f"{ultimo_estado}. Vou aguardar mais."
            )
            time.sleep(2 * tentativa)
    raise RuntimeError(
        "uploads do e-SAJ nao ficaram prontos apos 3 esperas: "
        f"{ultimo_estado}; {ultimo_erro}"
    )


def definir_como_peticao(driver, nome_arquivo, log=print, timeout=30):
    """Clica 'Definir como peticao' pro documento 'nome_arquivo' (normalmente a MINUTA)."""
    if _documento_principal_esaj(driver, nome_arquivo):
        log(f"  OK: '{nome_arquivo}' ja esta definido como peticao; nao vou repetir o clique.")
        return True

    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            li = _li_do_documento_esaj(driver, nome_arquivo, timeout=timeout)
            controle = WebDriverWait(driver, timeout).until(
                lambda _d: _controle_definir_como_peticao(li)
            )
            controle.click()
            WebDriverWait(driver, timeout).until(
                lambda d: _documento_principal_esaj(d, nome_arquivo)
            )
            log(f"  OK: '{nome_arquivo}' definido como peticao.")
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: 'Definir como peticao' ainda nao confirmou para '{nome_arquivo}' "
                f"(tentativa {tentativa}/3): {e}"
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        f"nao consegui definir '{nome_arquivo}' como peticao apos 3 tentativas: {ultimo_erro}"
    )


def classificar_documento_esaj(
    driver,
    nome_arquivo,
    tipo_documento,
    log=print,
    timeout=15,
    max_tentativas=3,
):
    """
    Define o 'Tipo do documento' (ui-select da AngularJS, nao e um <select>
    nativo) do card de 'nome_arquivo' para 'tipo_documento' (texto exato de
    uma das opcoes). Escopado pelo <li> do proprio documento pra nao arriscar
    mexer em outro ui-select da mesma pagina.
    """
    def _tipo_atual(li_atual):
        """Le SOMENTE o combo; nunca o nome/texto inteiro do card."""
        try:
            toggle_atual = li_atual.find_element(By.CSS_SELECTOR, ".ui-select-toggle")
            texto = re.sub(r"\s+", " ", toggle_atual.text or "").strip()
        except Exception:
            return None
        normalizado = verificar_minuta._sem_acento(texto).strip().upper()
        if not normalizado or normalizado == "TIPO DO DOCUMENTO":
            return None
        return texto

    ultimo_erro = None
    max_tentativas = max(1, int(max_tentativas))
    for tentativa in range(1, max_tentativas + 1):
        try:
            # Reacha o card inteiro: o Angular substitui o <li> depois de
            # cada classificacao e qualquer referencia anterior fica stale.
            li = _li_do_documento_esaj(driver, nome_arquivo, timeout=timeout)
            tipo_atual = _tipo_atual(li)
            if (
                tipo_atual
                and verificar_minuta._sem_acento(tipo_atual).strip().upper()
                == verificar_minuta._sem_acento(tipo_documento).strip().upper()
            ):
                log(f"  OK: '{nome_arquivo}' ja estava classificado como '{tipo_documento}'.")
                return True

            toggle = WebDriverWait(li, timeout).until(
                lambda raiz: raiz.find_element(By.CSS_SELECTOR, ".ui-select-toggle")
            )
            try:
                toggle.click()
            except Exception:
                driver.execute_script("arguments[0].click();", toggle)

            campo = WebDriverWait(li, timeout).until(
                lambda raiz: raiz.find_element(By.CSS_SELECTOR, "input[type=search]")
            )
            campo.clear()
            campo.send_keys(tipo_documento)
            opcoes = WebDriverWait(li, timeout).until(
                lambda raiz: [o for o in raiz.find_elements(By.CSS_SELECTOR, ".ui-select-choices-row") if o.is_displayed()]
            )
            opcao = next((o for o in opcoes if o.text.strip() == tipo_documento), None)
            if not opcao:
                raise RuntimeError(f"opcao '{tipo_documento}' nao apareceu na lista")
            try:
                opcao.click()
            except Exception:
                driver.execute_script("arguments[0].click();", opcao)

            # O clique sem excecao nao basta: espera o Angular substituir o
            # placeholder pelo valor escolhido e relê o card do zero.
            confirmado = WebDriverWait(driver, timeout).until(
                lambda d: (
                    lambda atual: atual
                    and verificar_minuta._sem_acento(atual).strip().upper()
                    == verificar_minuta._sem_acento(tipo_documento).strip().upper()
                )(_tipo_atual(_li_do_documento_esaj(d, nome_arquivo, timeout=2)))
            )
            if not confirmado:
                raise RuntimeError(f"combo continuou sem confirmar '{tipo_documento}'")
            log(f"  OK: '{nome_arquivo}' classificado como '{tipo_documento}'.")
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: classificacao de '{nome_arquivo}' falhou na tentativa "
                f"{tentativa}/{max_tentativas}: {e}."
            )
            if tentativa < max_tentativas:
                log("  Vou reler o card e tentar outra estrategia.")
                time.sleep(1.5 * tentativa)

    log(
        f"  AVISO: opcao '{tipo_documento}' nao aplicada a '{nome_arquivo}' "
        f"apos {max_tentativas} tentativa(s): {ultimo_erro}"
    )
    return False


def validar_classificacao_documentos_esaj(driver, nomes_arquivos):
    """Impede sucesso falso se algum combo conhecido continuar no placeholder."""
    pendentes = []
    for nome in nomes_arquivos:
        tipos_aceitos = _tipos_documento_esaj(nome)
        if not tipos_aceitos:
            continue
        li = _li_documento_esaj_se_existir(driver, nome)
        if li is None:
            pendentes.append(f"{nome}: card nao encontrado")
            continue
        try:
            texto_combo = re.sub(
                r"\s+", " ", li.find_element(By.CSS_SELECTOR, ".ui-select-toggle").text or ""
            ).strip()
        except Exception:
            texto_combo = ""
        atual_normalizado = verificar_minuta._sem_acento(texto_combo).strip().upper()
        aceitos_normalizados = {
            verificar_minuta._sem_acento(tipo).strip().upper()
            for tipo in tipos_aceitos
        }
        if atual_normalizado not in aceitos_normalizados:
            pendentes.append(
                f"{nome}: atual='{texto_combo or 'Tipo do documento'}', "
                f"esperado um de {tipos_aceitos}"
            )
    if pendentes:
        raise RuntimeError(
            "classificacao do e-SAJ ainda incompleta: " + "; ".join(pendentes)
        )
    return True


def _tipo_documento_padrao_esaj(nome_arquivo):
    """Tipo e-SAJ por nome de arquivo, igual para qualquer tribunal e-SAJ."""
    nome_normalizado = verificar_minuta._sem_acento(nome_arquivo).upper()
    for chave, tipo in CLASSIFICACAO_DOCUMENTOS_ESAJ:
        if chave in nome_normalizado:
            return tipo
    return None


def _tipos_documento_esaj(nome_arquivo):
    """Retorna o tipo principal e os fallbacks da plataforma e-SAJ."""
    principal = _tipo_documento_padrao_esaj(nome_arquivo)
    if not principal:
        return []
    tipos = [principal]
    nome_normalizado = verificar_minuta._sem_acento(nome_arquivo).upper()
    for chave, fallback in CLASSIFICACAO_DOCUMENTOS_ESAJ_FALLBACK:
        if chave in nome_normalizado and fallback not in tipos:
            tipos.append(fallback)
    return tipos


def enviar_e_classificar_documentos_esaj(driver, pasta_cliente, log=print):
    """
    Envia todos os PDFs da raiz de 'pasta_cliente' pro formulario de Peticao
    Inicial aberto, define o arquivo com 'MINUTA' no nome como a peticao
    principal, e classifica os demais documentos usando o mapeamento fixo
    confirmado pelo usuario em 2026-07-26 (CLASSIFICACAO_DOCUMENTOS_ESAJ).
    Documento com nome fora do padrao conhecido fica sem 'Tipo do documento'
    definido - loga aviso, nao adivinha (fica pro advogado completar manualmente).
    """
    nomes_pdf = sorted(nome for nome in os.listdir(pasta_cliente) if nome.lower().endswith(".pdf"))
    if not nomes_pdf:
        log("  AVISO: nenhum PDF na raiz da pasta do cliente para enviar.")
        return

    caminhos = [os.path.join(pasta_cliente, nome) for nome in nomes_pdf]
    caminhos = _remover_duplicatas_por_conteudo(caminhos, log=log)
    caminhos = _preparar_arquivos_upload_esaj(caminhos, log=log)
    nomes_pdf = [os.path.basename(c) for c in caminhos]

    # Retomada idempotente: se a MessageBox apareceu depois do upload, nao
    # envia os mesmos PDFs de novo. Envia somente arquivos que realmente
    # ainda nao aparecem nem nos cards nem como Peticao principal.
    faltantes = [
        caminho for caminho in caminhos
        if not _documento_principal_esaj(driver, os.path.basename(caminho))
        and _li_documento_esaj_se_existir(driver, os.path.basename(caminho)) is None
    ]
    if faltantes:
        enviar_documentos(driver, faltantes, log=log)
    else:
        log("  OK: todos os documentos ja estao na tela do e-SAJ; retomando sem reenviar arquivos.")

    aguardar_uploads_esaj_concluidos(driver, nomes_pdf, log=log)

    nome_minuta = next(
        (n for n in nomes_pdf if "MINUTA" in verificar_minuta._sem_acento(n).upper()), None
    )
    if nome_minuta:
        definir_como_peticao(driver, nome_minuta, log=log)
    else:
        log("  AVISO: nenhum arquivo com 'MINUTA' no nome - nao defini nenhum documento como peticao.")

    for nome in nomes_pdf:
        if nome == nome_minuta:
            continue
        tipos = _tipos_documento_esaj(nome)
        if tipos:
            aplicado = False
            for indice, tipo in enumerate(tipos):
                # Havendo fallback confirmado, a opcao principal recebe uma
                # unica tentativa curta. Se falhar, passa direto ao fallback.
                tem_fallback = len(tipos) > 1
                aplicado = classificar_documento_esaj(
                    driver,
                    nome,
                    tipo,
                    log=log,
                    timeout=5 if tem_fallback and indice == 0 else 15,
                    max_tentativas=1 if tem_fallback else 3,
                )
                if aplicado:
                    break
                if indice + 1 < len(tipos):
                    log(
                        f"  AVISO: '{tipo}' nao existe/nao confirmou para '{nome}'; "
                        f"usando imediatamente o fallback '{tipos[indice + 1]}'."
                    )
        else:
            # Pedido explicito do usuario 2026-08-07: documento sem
            # mapeamento fixo NAO fica mais sem 'Tipo do documento' (antes
            # so logava aviso e seguia sem classificar) - tenta 'Outros'
            # como fallback generico, igual ja acontece no eproc
            # (TIPO_OUTROS_DOCUMENTOS) e no Projudi (CLASSIFICACAO_DOCUMENTOS_PROJUDI).
            # classificar_documento_esaj ja falha graciosamente (so loga
            # AVISO, nunca levanta excecao) se 'Outros' nao existir/nao
            # bater no catalogo deste tribunal e-SAJ especifico.
            log(f"  AVISO: '{nome}' nao bate com nenhum padrao conhecido - tentando fallback 'Outros'.")
            if not classificar_documento_esaj(driver, nome, "Outros", log=log, timeout=8, max_tentativas=1):
                log(f"  AVISO: fallback 'Outros' tambem nao confirmou para '{nome}' - Tipo do documento nao foi definido.")

    validar_classificacao_documentos_esaj(
        driver,
        [nome for nome in nomes_pdf if nome != nome_minuta],
    )
    log("  OK: validacao final confirmou todos os Tipos do documento conhecidos no combo real.")


# ---------------------------------------------------------------------
# Dados do processo (Foro/Competencia/Classe/Assunto) - motor e-SAJ
# ---------------------------------------------------------------------
# Tudo confirmado ao vivo em 2026-08-02 (cliente José Carlos Duarte
# Aureliano, e-SAJ-TJSP) contra o formulario NOVO de Peticao Inicial
# (URL /petpg/peticoes/inicial/..., diferente da tela mais simples so-de-
# documentos validada em 2026-07-26 com a Elisa Fernandes) - esse formulario
# e-SAJ exige preencher Foro/Competencia/Classe/Assunto e as Partes
# (Polo Ativo/Passivo) na mesma tela, o que enviar_e_classificar_documentos_esaj
# (fluxo antigo) nunca precisou fazer.

def desativar_sugestoes_preenchimento_esaj(driver, log=print):
    """
    Desliga o toggle 'Sugestões de preenchimento' (id
    usuarioPermiteClassificacaoIaInicial) da Peticao Inicial do e-SAJ - uma
    IA de classificacao automatica que vem LIGADA por padrao.

    CRITICO, confirmado ao vivo em 2026-08-02 (mesmo cliente): com a IA
    ligada, ela pode preencher Foro/Competencia/Assunto SOZINHA com
    valores COMPLETAMENTE ERRADOS pro caso (ex.: sugeriu Foro 'Regional IV
    - Lapa' + Competencia 'Familia e Sucessoes' + Assunto 'Familia' pra uma
    acao de indenizacao por Ludopatia/Direito do Consumidor) - sem avisar,
    sem pedir confirmacao, aparentemente depois do upload dos documentos.
    Por isso essa funcao deve ser chamada LOGO no inicio do preenchimento
    (antes de preencher_dados_processo_esaj), e preencher_dados_processo_esaj
    NUNCA confia em nada que ja estiver preenchido nesses campos - sempre
    define os 4 explicitamente.

    O checkbox real fica visualmente escondido atras de um switch
    estilizado - clique nativo da ElementNotInteractableException, usa
    clique via JS. Idempotente (nao faz nada se ja estiver desativado).
    """
    els = driver.find_elements(By.ID, "usuarioPermiteClassificacaoIaInicial")
    if not els:
        log("   AVISO: toggle 'Sugestões de preenchimento' nao encontrado nesta tela - seguindo sem mexer.")
        return
    chk = els[0]
    if not chk.is_selected():
        log("   OK: 'Sugestões de preenchimento' ja estava desativado.")
        return
    driver.execute_script("arguments[0].click();", chk)
    time.sleep(0.5)
    log("   OK: 'Sugestões de preenchimento' (IA) desativado.")


def _selecionar_ui_select_esaj(driver, id_campo, texto_busca, log=print, timeout=15):
    """
    Seleciona uma opcao num ui-select (AngularJS) da secao 'Dados para o
    Processo' do e-SAJ - Foro (id='selectLocalidade'), Competencia
    ('selectCompetencia'), Classe ('selectClasse') e Assunto principal
    ('selectAssuntoPrincipal') usam TODOS o mesmo widget e mecanismo,
    confirmado ao vivo em 2026-08-02. Sao em CASCATA (cada campo só fica
    habilitado depois do anterior estar preenchido, nessa ordem) - se o
    campo estiver desabilitado, levanta RuntimeError.

    Abre o dropdown clicando '.ui-select-match' (ancestral do <input
    id=id_campo>), digita 'texto_busca' no proprio campo (autocomplete
    filtra em tempo real) e escolhe a opcao: bate EXATO primeiro (sem
    acento/maiuscula); se nao houver exato mas sobrar SO UMA opcao depois
    do filtro, usa essa (a pesquisa e livre-texto, pode nao bater literal
    mesmo sendo a unica candidata - ex.: buscar 'Santo Amaro' devolve so
    'Foro Regional II - Santo Amaro'). Se sobrar mais de uma ou nenhuma,
    NAO ADIVINHA - loga as opcoes vistas e retorna False.
    """
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            resultado = _selecionar_ui_select_esaj_uma_vez(
                driver, id_campo, texto_busca, log=log, timeout=timeout
            )
            if resultado:
                return True
            ultimo_erro = RuntimeError("nenhuma opcao exata ou unica encontrada")
        except Exception as e:
            ultimo_erro = e
        log(
            f"   AVISO: campo '{id_campo}' nao foi resolvido "
            f"(tentativa {tentativa}/3): {ultimo_erro}"
        )
        time.sleep(1.5 * tentativa)
    log(f"   AVISO: desisti de '{id_campo}' somente apos 3 tentativas: {ultimo_erro}")
    return False


def _selecionar_ui_select_esaj_uma_vez(driver, id_campo, texto_busca, log=print, timeout=15):
    """Uma tentativa completa; sempre relocaliza o ui-select Angular."""
    def _elemento_e_container(d):
        # Há dois formatos no MESMO e-SAJ:
        # - Estado civil: o id fica no div.ui-select-container visível;
        # - Foro/Competência/Classe/Assunto: o id fica no input de pesquisa,
        #   que permanece oculto enquanto o combo está fechado.
        # A visibilidade relevante é a do contêiner, nunca a do elemento que
        # por acaso recebeu o id.
        for elemento_candidato in d.find_elements(By.ID, id_campo):
            classes_candidato = (
                elemento_candidato.get_attribute("class") or ""
            ).split()
            try:
                container_candidato = (
                    elemento_candidato
                    if "ui-select-container" in classes_candidato
                    else elemento_candidato.find_element(
                        By.XPATH,
                        "ancestor::div[contains(@class,'ui-select-container')][1]",
                    )
                )
            except Exception:
                continue
            if container_candidato.is_displayed():
                return elemento_candidato, container_candidato
        return False

    elemento, container = WebDriverWait(driver, timeout).until(
        _elemento_e_container
    )
    match = container.find_element(By.CSS_SELECTOR, ".ui-select-match")

    if (match.get_attribute("disabled") or "").strip():
        raise RuntimeError(
            f"PAROU: campo '{id_campo}' esta desabilitado - depende de um campo anterior da cascata "
            "Foro -> Competencia -> Classe -> Assunto ainda nao preenchido."
        )

    alvo_norm = verificar_minuta._sem_acento(texto_busca).strip().upper()

    def _valor_confirmado(texto_visivel, texto_opcao=None):
        """Aceita os rótulos resumidos que o ui-select mostra após o clique.

        Exemplo real: a opção da Classe contém toda a árvore processual, mas
        o campo fechado exibe somente ``7 - Procedimento Comum Cível``. A
        seleção está correta quando o alvo aparece no rótulo visível ou
        quando o rótulo visível é a parte final da opção efetivamente clicada.
        """
        visivel_norm = verificar_minuta._sem_acento(
            texto_visivel or ""
        ).strip().upper()
        if not visivel_norm:
            return False
        if alvo_norm == visivel_norm or alvo_norm in visivel_norm:
            return True
        if texto_opcao:
            opcao_norm = verificar_minuta._sem_acento(
                texto_opcao
            ).strip().upper()
            return bool(
                opcao_norm
                and (
                    visivel_norm == opcao_norm
                    or visivel_norm in opcao_norm
                    or opcao_norm in visivel_norm
                )
            )
        return False

    texto_atual = verificar_minuta._sem_acento(match.text or "").strip().upper()
    if _valor_confirmado(texto_atual):
        log(f"   OK: campo '{id_campo}' já estava em '{match.text.strip()}'.")
        return True

    # Alguns ui-select do cadastro de partes (especialmente Estado civil)
    # exibem todas as opções, mas mantêm o input de pesquisa tecnicamente
    # presente e não-interagível. Primeiro abre e procura a opção diretamente
    # nas linhas; só usa o input se o alvo exato não estiver renderizado.
    try:
        match.click()
    except Exception:
        driver.execute_script("arguments[0].click();", match)

    def _todas_opcoes(raiz):
        return raiz.find_elements(By.CSS_SELECTOR, ".ui-select-choices-row")

    try:
        WebDriverWait(driver, min(timeout, 0.8)).until(
            lambda _d: len(_todas_opcoes(container)) > 0
        )
    except Exception:
        pass

    opcoes_renderizadas = _todas_opcoes(container)
    exata_renderizada = next(
        (
            opcao
            for opcao in opcoes_renderizadas
            if verificar_minuta._sem_acento(opcao.text).strip().upper() == alvo_norm
        ),
        None,
    )
    if exata_renderizada is not None:
        texto_escolhido = exata_renderizada.text.strip()
        verificar_minuta.proibir_juizado_especial(texto_escolhido, log=log)
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'nearest'}); arguments[0].click();",
            exata_renderizada,
        )
        WebDriverWait(driver, timeout).until(
            lambda _d: _valor_confirmado(
                container.find_element(By.CSS_SELECTOR, ".ui-select-match").text,
                texto_escolhido,
            )
        )
        log(f"   OK: campo '{id_campo}' = '{texto_escolhido}'.")
        return True

    campo = WebDriverWait(container, timeout).until(
        lambda raiz: next(
            (
                e for e in raiz.find_elements(By.CSS_SELECTOR, "input[type='search']")
                if e.is_displayed() and e.is_enabled()
            ),
            False,
        )
    )
    try:
        campo.clear()
        campo.send_keys(texto_busca)
    except Exception:
        # Dispara os eventos que o AngularJS escuta sem depender de clear(),
        # que lança ElementNotInteractable em alguns temas e-SAJ.
        driver.execute_script(
            """
            const campo = arguments[0], valor = arguments[1];
            campo.focus();
            const setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value'
            ).set;
            setter.call(campo, valor);
            campo.dispatchEvent(new Event('input', {bubbles:true}));
            campo.dispatchEvent(new Event('change', {bubbles:true}));
            """,
            campo,
            texto_busca,
        )

    def _opcoes_visiveis(d):
        return [li for li in container.find_elements(By.CSS_SELECTOR, ".ui-select-choices-row") if li.is_displayed()]

    try:
        WebDriverWait(driver, timeout).until(lambda d: len(_opcoes_visiveis(d)) > 0)
    except Exception:
        log(f"   AVISO: nenhuma opcao apareceu pra '{texto_busca}' no campo '{id_campo}'.")
        return False

    # REGRA ABSOLUTA do escritorio (ver verificar_minuta.proibir_juizado_especial):
    # NUNCA selecionar Juizado Especial - filtra essas opcoes fora ANTES do
    # match exato/unico abaixo, pra nunca serem escolhidas por serem a
    # unica opcao restante depois do filtro de texto.
    opcoes = [
        o for o in _opcoes_visiveis(driver)
        if not any(t in verificar_minuta._sem_acento(o.text).upper() for t in verificar_minuta.TERMOS_JUIZADO_ESPECIAL_PROIBIDOS)
    ]
    exato = next((o for o in opcoes if verificar_minuta._sem_acento(o.text).strip().upper() == alvo_norm), None)

    if exato:
        escolhida = exato
    elif len(opcoes) == 1:
        escolhida = opcoes[0]
    else:
        log(f"   AVISO: '{texto_busca}' nao bateu exato no campo '{id_campo}' - "
            f"opcoes vistas: {[o.text for o in opcoes]}")
        return False

    # Checagem final (defesa em profundidade, ver docstring de
    # proibir_juizado_especial) - mesmo com o filtro acima, nunca clica sem
    # essa ultima confirmacao.
    texto_escolhido = escolhida.text
    verificar_minuta.proibir_juizado_especial(texto_escolhido, log=log)

    try:
        escolhida.click()
    except Exception:
        driver.execute_script("arguments[0].click();", escolhida)
    WebDriverWait(driver, timeout).until(
        lambda _d: _valor_confirmado(
            container.find_element(By.CSS_SELECTOR, ".ui-select-match").text,
            texto_escolhido,
        )
    )
    log(f"   OK: campo '{id_campo}' = '{texto_escolhido}'.")
    return True


# Regra de Foro Central x Regional na Comarca da Capital de Sao Paulo
# (Resolucao no 2, de 21/12/1976, TJSP - competencia funcional/absoluta) -
# pesquisado na web em 2026-08-02, ver tj_catalog.json/SP/regra_foro_capital
# pro detalhamento completo das fontes. Usa o salario minimo NACIONAL
# (confirmado por jurisprudencia do TJSP), nao o piso estadual de SP.
SALARIO_MINIMO_NACIONAL_2026 = 1621.00  # Decreto no 12.797/2025, vigente desde 01/01/2026 - ATUALIZAR todo ano
LIMITE_SM_FORO_CENTRAL = 500
LIMITE_SM_JEC = 40  # Juizado Especial Civel fica disponivel, mas e OPCAO do autor, nunca obrigatorio

URL_COMPETENCIA_TERRITORIAL_TJSP = "https://www.tjsp.jus.br/app/CompetenciaTerritorial"


def consultar_foro_regional_por_cep_tjsp(driver, cep, log=print, timeout=15):
    """
    Consulta a ferramenta OFICIAL do TJSP (URL_COMPETENCIA_TERRITORIAL_TJSP)
    pelo Foro Regional correspondente a um CEP da Comarca da Capital -
    confirmado ao vivo em 2026-08-01/02 (CEP 05847-620, Jardim Brasilia ->
    'SANTO AMARO'). Abre numa aba NOVA (nunca mexe na aba da peticao em
    andamento) e fecha ao final, mesmo se falhar.

    So retorna o nome do Foro (ex.: 'SANTO AMARO') - a decisao de USAR
    esse Foro Regional (contra o Foro Central, se o valor da causa for >
    500 salarios minimos) e de quem chama (ver determinar_foro_esaj_sp).
    Retorna None se a consulta nao trouxer exatamente 1 resultado (CEP
    invalido/nao encontrado, ou mais de uma linha - nunca adivinha qual).
    """
    aba_original = driver.current_window_handle
    driver.switch_to.new_window("tab")
    try:
        driver.get(URL_COMPETENCIA_TERRITORIAL_TJSP)
        Select(WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "optionsPesquisa"))
        )).select_by_value("1")  # 1 = Cep, 0 = Logradouro

        campo = driver.find_element(By.ID, "inputPesquisa")
        campo.click()
        campo.send_keys(re.sub(r"\D", "", cep))
        driver.find_element(By.ID, "BuscarButton").click()

        try:
            WebDriverWait(driver, timeout).until(
                lambda d: len(d.find_elements(By.CSS_SELECTOR, "table tbody tr")) > 0
            )
        except Exception:
            log(f"   AVISO: consulta de Foro por CEP '{cep}' nao trouxe nenhum resultado - revisar manualmente.")
            return None

        linhas = driver.find_elements(By.CSS_SELECTOR, "table tbody tr")
        if len(linhas) != 1:
            log(f"   AVISO: consulta de Foro por CEP '{cep}' trouxe {len(linhas)} resultados (esperado 1) - "
                "revisar manualmente.")
            return None

        celulas = linhas[0].find_elements(By.TAG_NAME, "td")
        foro = celulas[-1].text.strip()
        log(f"   OK: CEP {cep} -> Foro Regional '{foro}' (ferramenta oficial do TJSP).")
        return foro or None
    finally:
        driver.close()
        driver.switch_to.window(aba_original)


def _valor_causa_para_float(valor_causa_str):
    """Converte '88.003,31' (formato BR) pra float. 0.0 se nao conseguir - mesma logica de main.py._valor_causa_para_float."""
    if not valor_causa_str:
        return 0.0
    try:
        return float(valor_causa_str.replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def determinar_foro_esaj_sp(driver, cep_autor, valor_causa_str, log=print):
    """
    Decide qual Foro buscar no campo 'Foro' (selectLocalidade) da Peticao
    Inicial do e-SAJ pra Comarca da Capital de Sao Paulo - ver regra em
    SALARIO_MINIMO_NACIONAL_2026/LIMITE_SM_FORO_CENTRAL acima: acima de
    500 salarios minimos vai pro Foro Central (SEMPRE, nao importa o
    bairro); ate 500 SM vai pro Foro Regional do ENDERECO DO AUTOR (nunca
    do reu - fundamento CDC art. 101, I, pras nossas acoes de relacao de
    consumo), consultado ao vivo pela ferramenta oficial do TJSP.

    Retorna o texto a buscar no campo 'Foro' (ex.: 'Foro Central Civel' ou
    'Santo Amaro') via _selecionar_ui_select_esaj - None se nao conseguir
    determinar (sem CEP, ou consulta ao TJSP falhou), nunca inventa.
    """
    valor_causa_float = _valor_causa_para_float(valor_causa_str)
    limite_central = LIMITE_SM_FORO_CENTRAL * SALARIO_MINIMO_NACIONAL_2026

    if valor_causa_float > limite_central:
        log(f"   Valor da causa R$ {valor_causa_float:,.2f} > {LIMITE_SM_FORO_CENTRAL} salarios minimos "
            f"(R$ {limite_central:,.2f}) - Foro Central Civel.")
        return "Foro Central Civel"

    if not cep_autor:
        log("   AVISO: sem CEP do autor extraido da minuta - nao da pra determinar o Foro Regional.")
        return None

    return consultar_foro_regional_por_cep_tjsp(driver, cep_autor, log=log)


COMPETENCIA_ESAJ_PADRAO = "Cível"
CLASSE_ESAJ_PADRAO = "Procedimento Comum Cível"

# Ordem universal dos assuntos de Ludopatia para todos os e-SAJ: qualquer
# variacao de Jogo primeiro; Dano material somente como fallback. Nao usar
# mais Dano Moral nem permitir que uma sugestao automatica do portal mude
# essa prioridade.
ASSUNTOS_ESAJ_LUDOPATIA = (
    "Jogos/Sorteios/Promoções comerciais",
    "Jogo e Aposta",
    "Indenização por Dano Material",
    "Dano material",
)


def _abrir_secao_dados_processo_esaj(driver, log=print, timeout=15):
    """Abre 'DADOS PARA O PROCESSO > Informar' e confirma o formulario."""
    if any(
        elemento.is_displayed()
        for elemento in driver.find_elements(By.ID, "selectLocalidade")
    ):
        log("   OK: formulario 'Dados para o Processo' ja esta aberto.")
        return True

    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            botoes = [
                botao
                for botao in driver.find_elements(
                    By.CSS_SELECTOR, "button.botao-editar-dados-basicos"
                )
                if botao.is_displayed()
            ]
            if not botoes:
                botoes = [
                    botao
                    for botao in driver.find_elements(
                        By.XPATH,
                        "//button[normalize-space(.)='Informar' or contains(normalize-space(.), 'Informar')]",
                    )
                    if botao.is_displayed()
                ]
            if not botoes:
                raise RuntimeError("botao 'Informar' nao encontrado")

            botao = botoes[0]
            driver.execute_script(
                "arguments[0].scrollIntoView({block:'center'});", botao
            )
            try:
                botao.click()
            except Exception:
                driver.execute_script("arguments[0].click();", botao)

            WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((By.ID, "selectLocalidade"))
            )
            log("   OK: 'DADOS PARA O PROCESSO > Informar' clicado; formulario aberto.")
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"   AVISO: nao consegui abrir 'Dados para o Processo' "
                f"(tentativa {tentativa}/3): {_mensagem_curta_generica(e)}"
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        "PAROU: falha ao clicar em 'DADOS PARA O PROCESSO > Informar' "
        f"apos 3 tentativas: {_mensagem_curta_generica(ultimo_erro)}"
    )


def dados_processo_esaj_ja_preenchidos(driver, dados):
    """Reconhece o resumo salvo para não reabrir/resetar Dados do Processo."""
    botoes = driver.find_elements(
        By.CSS_SELECTOR, "button[aria-label='Informar Dados para o processo']"
    )
    if not botoes:
        return False
    try:
        painel = botoes[0].find_element(
            By.XPATH, "ancestor::div[contains(@class,'panel-cadastro-peticionamento')][1]"
        )
        texto = verificar_minuta._sem_acento(painel.text or "").upper()
    except Exception:
        return False
    cidade = verificar_minuta._sem_acento(dados.get("cidade") or "").upper()
    valor = re.sub(r"\D", "", dados.get("valor_causa") or "")
    texto_digitos = re.sub(r"\D", "", texto)
    return bool(
        cidade
        and cidade in texto
        and "CIVEL" in texto
        and "PROCEDIMENTO COMUM CIVEL" in texto
        and ("JOGOS" in texto or "INDENIZACAO POR DANO MORAL" in texto)
        and (not valor or valor in texto_digitos)
    )


def _determinar_foro_esaj(driver, dados, log=print):
    """Determina o foro pelos dados do caso, sem ramificar pelo tribunal.

    A interface Selenium permanece a mesma em todo e-SAJ. A única regra
    especial aqui é territorial: a cidade de São Paulo possui Foros
    Regionais e regra de valor/CEP, independentemente de qual sistema
    eletrônico esteja sendo usado. As demais cidades usam a comarca
    extraída da minuta.
    """
    cidade = (dados.get("cidade") or "").strip()
    cidade_normalizada = verificar_minuta._sem_acento(cidade).upper()
    if cidade_normalizada == "SAO PAULO":
        return determinar_foro_esaj_sp(
            driver, dados.get("cep_autor"), dados.get("valor_causa"), log=log
        )
    return cidade or None


def _selecionar_primeiro_tipo_disponivel_esaj(
    driver, id_campo, candidatos, log=print
):
    """Tenta textos padronizados na mesma interface, sem testar UF/site."""
    for candidato in candidatos:
        if _selecionar_ui_select_esaj(
            driver, id_campo, candidato, log=log, timeout=6
        ):
            return candidato
        log(
            f"   AVISO: '{candidato}' nao apareceu em '{id_campo}'; "
            "tentando o proximo texto padrao do e-SAJ."
        )
    return None


def _salvar_painel_aberto_esaj(
    driver,
    log=print,
    timeout=20,
    documento_parte=None,
):
    """Salva o painel e só confirma parte sem validação vermelha.

    Antes, bastava o CPF/CNPJ aparecer no resumo. O e-SAJ também cria esse
    resumo quando o formulário permanece inválido e acrescenta nele "Erros
    de preenchimento"; isso produzia falso positivo e liberava o protocolo.
    """
    botoes = [
        botao
        for botao in driver.find_elements(
            By.CSS_SELECTOR,
            "button[aria-label='Salvar edições e recolher painel']",
        )
        if botao.is_displayed()
    ]
    if not botoes:
        if documento_parte and _parte_esaj_ja_adicionada(driver, documento_parte):
            if _parte_esaj_tem_erros(driver, documento_parte):
                raise RuntimeError(
                    f"parte {documento_parte} continua com 'Erros de preenchimento' e o painel não está aberto"
                )
            return True
        raise RuntimeError("botao 'Salvar edições e recolher painel' não encontrado")

    botao = botoes[-1]
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", botao)
    try:
        botao.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao)

    if documento_parte:
        time.sleep(0.35)
        # Não basta o documento já existir: na edição ele já estava no card
        # antes do clique. Aguarda o formulário realmente recolher OU uma
        # validação vermelha aparecer. Isso elimina o falso "parte salva".
        def _resultado_salvamento(d):
            botoes_abertos = [
                e for e in d.find_elements(
                    By.CSS_SELECTOR,
                    "button[aria-label='Salvar edições e recolher painel']",
                ) if e.is_displayed()
            ]
            formularios_partes_abertos = [
                e for e in d.find_elements(
                    By.CSS_SELECTOR, "select[id^='selectTipoParte_']"
                ) if e.is_displayed()
            ]
            if botoes_abertos or formularios_partes_abertos:
                try:
                    ancora_painel = (
                        botoes_abertos[-1]
                        if botoes_abertos
                        else formularios_partes_abertos[-1]
                    )
                    painel_atual = ancora_painel.find_element(
                        By.XPATH,
                        "ancestor::*[contains(@class,'polo__person__list__item')][1]",
                    )
                except Exception:
                    painel_atual = d
                erros_abertos = _textos_erros_visiveis_esaj(d, raiz=painel_atual)
                if erros_abertos:
                    return ("erro", erros_abertos)
                return False
            if _parte_esaj_ja_adicionada(d, documento_parte):
                return ("card", [])
            return False

        resultado = WebDriverWait(driver, timeout).until(_resultado_salvamento)
        if resultado[0] == "erro":
            raise RuntimeError(
                f"parte {documento_parte} rejeitada pelo e-SAJ: "
                + "; ".join(resultado[1])
            )
        time.sleep(0.6)  # deixa o Angular terminar de atualizar panel-error
        card = _card_parte_esaj(driver, documento_parte)
        erros = _textos_erros_visiveis_esaj(driver, raiz=card) if card else []
        if _parte_esaj_tem_erros(driver, documento_parte) and not erros:
            erros = ["Erros de preenchimento"]
        if erros:
            detalhe = "; ".join(erros)
            raise RuntimeError(
                f"parte {documento_parte} ainda contém validação do e-SAJ: {detalhe}"
            )
        log(f"   OK: parte {documento_parte} salva e confirmada no resumo.")
    else:
        def _dados_processo_recolhidos(d):
            for elemento in d.find_elements(By.ID, "selectLocalidade"):
                classes = (elemento.get_attribute("class") or "").split()
                try:
                    container_localidade = (
                        elemento
                        if "ui-select-container" in classes
                        else elemento.find_element(
                            By.XPATH,
                            "ancestor::div[contains(@class,'ui-select-container')][1]",
                        )
                    )
                except Exception:
                    continue
                if container_localidade.is_displayed():
                    return False
            return True

        WebDriverWait(driver, timeout).until(
            _dados_processo_recolhidos
        )
        log("   OK: Dados para o Processo salvos e painel recolhido.")
    return True


def preencher_dados_processo_esaj(driver, dados, log=print):
    """
    Preenche a secao 'DADOS PARA O PROCESSO' (Foro/Competencia/Classe/
    Assunto principal) da Peticao Inicial do e-SAJ - clica em 'Informar'
    pra abrir a secao (so aparece se ainda nao foi aberta - ver
    button.botao-editar-dados-basicos) e segue a cascata Foro ->
    Competencia -> Classe -> Assunto.

    CHAMAR desativar_sugestoes_preenchimento_esaj ANTES desta funcao (ver
    docstring de la) - essa funcao NUNCA confia em nada pre-preenchido,
    sempre define os 4 campos explicitamente.

    O motor e unico para todos os tribunais e-SAJ. Textos de negocio podem
    vir em 'dados' quando houver uma decisao juridica especifica; na falta,
    usa os padroes da acao de ludopatia e procura as opcoes no DOM atual.
    """
    _abrir_secao_dados_processo_esaj(driver, log=log)

    foro = _determinar_foro_esaj(driver, dados, log=log)
    if not foro:
        raise RuntimeError(
            "PAROU: nao consegui determinar o Foro/cidade da minuta - "
            "preencher Dados do Processo manualmente."
        )
    if not _selecionar_ui_select_esaj(driver, "selectLocalidade", foro, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar o Foro '{foro}' no e-SAJ - preencher manualmente.")

    competencia_esaj = dados.get("competencia_esaj") or COMPETENCIA_ESAJ_PADRAO
    if not _selecionar_ui_select_esaj(driver, "selectCompetencia", competencia_esaj, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar a Competencia '{competencia_esaj}' - preencher manualmente.")

    classe_esaj = dados.get("classe_esaj") or CLASSE_ESAJ_PADRAO
    if not _selecionar_ui_select_esaj(driver, "selectClasse", classe_esaj, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar a Classe '{classe_esaj}' - preencher manualmente.")

    assuntos = tuple(
        candidato
        for candidato in (
            *ASSUNTOS_ESAJ_LUDOPATIA,
            # Campo customizado continua aceito, mas nunca passa na frente
            # das tentativas universais de Jogo -> Dano material.
            dados.get("assunto_esaj"),
        )
        if candidato
    )
    assunto_esaj = _selecionar_primeiro_tipo_disponivel_esaj(
        driver, "selectAssuntoPrincipal", assuntos, log=log
    )
    if not assunto_esaj:
        raise RuntimeError(
            f"PAROU: nao consegui selecionar nenhum Assunto padrao {assuntos} - preencher manualmente."
        )
    log(
        f"   OK: Assunto principal do e-SAJ confirmado antes de continuar: "
        f"'{assunto_esaj}'."
    )

    _preencher_valor_acao_esaj(driver, dados.get("valor_causa"), log=log)

    confirmar_distribuicao_e_justica_gratuita_esaj(driver, log=log)
    _salvar_painel_aberto_esaj(driver, log=log)

    log("   OK: Foro/Competencia/Classe/Assunto/Valor da acao preenchidos.")


def garantir_distribuicao_custas_esaj(driver, log=print):
    """Reabre apenas Dados do Processo, garante radios e salva sem resetar combos."""
    _abrir_secao_dados_processo_esaj(driver, log=log)
    confirmar_distribuicao_e_justica_gratuita_esaj(driver, log=log)
    _salvar_painel_aberto_esaj(driver, log=log)


def _preencher_valor_acao_esaj(driver, valor_causa_str, log=print):
    """
    Preenche 'Valor da ação' (id='inputValorAcao', mesma DIV 'Dados para o
    Processo' de Foro/Competencia/Classe/Assunto) - confirmado ao vivo em
    2026-08-02 (apontado pelo usuario, que tinha preenchido manualmente):
    e um campo com mascara de moeda que so aceita DIGITOS (sem ponto/
    virgula) - digitar '8800331' vira sozinho 'R$ 88.003,31' (os 2
    ultimos digitos sao sempre os centavos). Por sorte 'valor_causa_str'
    (formato BR extraido da minuta, ex.: '88.003,31') so precisa ter o
    ponto/virgula removidos pra virar exatamente a sequencia de digitos
    que a mascara espera - nao precisa reformatar nada.
    """
    if not valor_causa_str:
        log("   AVISO: sem valor da causa extraido da minuta - 'Valor da ação' fica sem preencher.")
        return

    campo = WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.ID, "inputValorAcao")))
    from selenium.webdriver.common.keys import Keys

    campo.click()
    campo.send_keys(Keys.CONTROL, "a")
    campo.send_keys(Keys.BACK_SPACE)
    campo.send_keys(re.sub(r"\D", "", valor_causa_str))
    log(f"   OK: Valor da ação = '{campo.get_attribute('value')}'.")


# ---------------------------------------------------------------------
# Partes (Polo Ativo/Passivo) - motor e-SAJ
# ---------------------------------------------------------------------

def _aguardar_desbloqueio_esaj(driver, log=print, segundos_por_tentativa=20):
    """Não procura campos/cards enquanto o e-SAJ está Carregando/Assinando."""
    def _livre(d):
        return not any(
            e.is_displayed() for e in d.find_elements(By.ID, "loadFeedback")
        )

    if _livre(driver):
        return True
    for tentativa in range(1, 4):
        try:
            WebDriverWait(driver, segundos_por_tentativa).until(_livre)
            log(f"   OK: bloqueio Carregando/Assinando do e-SAJ terminou na espera {tentativa}/3.")
            return True
        except Exception:
            log(
                f"   AVISO: e-SAJ ainda está Carregando/Assinando "
                f"(espera {tentativa}/3); não vou procurar campos atrás do spinner."
            )
    raise RuntimeError(
        "e-SAJ permaneceu Carregando/Assinando após 3 esperas; "
        "a aba foi mantida e nenhum campo/card foi considerado ausente"
    )


def _parte_esaj_ja_adicionada(driver, documento):
    """Confirma CPF/CNPJ somente nos cards já gravados dos polos."""
    alvo = re.sub(r"\D", "", documento or "")
    if not alvo:
        return False
    elementos = driver.find_elements(
        By.CSS_SELECTOR, ".polo__person__list__item .documento-parte"
    )
    elementos.sort(key=lambda e: not e.is_displayed())
    for elemento in elementos:
        if alvo == re.sub(r"\D", "", elemento.text or ""):
            return True
    return False


def _card_parte_esaj(driver, documento):
    """Localiza o card gravado pelo CPF/CNPJ, sem depender do tribunal."""
    alvo = re.sub(r"\D", "", documento or "")
    if not alvo:
        return None
    elementos = driver.find_elements(
        By.CSS_SELECTOR, ".polo__person__list__item .documento-parte"
    )
    elementos.sort(key=lambda e: not e.is_displayed())
    for elemento in elementos:
        if alvo != re.sub(r"\D", "", elemento.text or ""):
            continue
        try:
            return elemento.find_element(
                By.XPATH, "ancestor::*[contains(@class,'polo__person__list__item')][1]"
            )
        except Exception:
            return None
    return None


def _textos_erros_visiveis_esaj(driver, raiz=None):
    """Lê as validações vermelhas renderizadas pelo Angular/e-SAJ."""
    raiz = raiz or driver
    candidatos = []
    for seletor in (
        ".alert-danger",
        ".text-danger",
        ".help-block",
        ".alerta-mensagem",
        ".alerta-tipo-danger",
        "[class*='mensagem-erro']",
        "[class*='validation-error']",
    ):
        candidatos.extend(raiz.find_elements(By.CSS_SELECTOR, seletor))
    candidatos.extend(
        raiz.find_elements(
            By.XPATH,
            ".//*[contains(normalize-space(.), 'deve ser preenchido') or "
            "contains(normalize-space(.), 'Erros de preenchimento')]",
        )
    )
    textos = []
    for elemento in candidatos:
        try:
            texto = re.sub(r"\s+", " ", elemento.text or "").strip()
            if elemento.is_displayed() and texto and len(texto) <= 500:
                textos.append(texto)
        except Exception:
            continue
    textos = list(dict.fromkeys(textos))
    # Prefere as mensagens-folha. Ancestrais grandes repetem a tela inteira
    # e escondiam justamente "O campo ... deve ser preenchido".
    folhas = [
        texto for texto in textos
        if "DEVE SER PREENCHIDO" in verificar_minuta._sem_acento(texto).upper()
        or "ERROS DE PREENCHIMENTO" in verificar_minuta._sem_acento(texto).upper()
    ]
    if folhas:
        menor_por_conteudo = []
        for texto in sorted(folhas, key=len):
            if not any(existente in texto for existente in menor_por_conteudo):
                menor_por_conteudo.append(texto)
        return menor_por_conteudo
    return textos


def _parte_esaj_tem_erros(driver, documento):
    card = _card_parte_esaj(driver, documento)
    if card is None:
        return False
    texto = verificar_minuta._sem_acento(card.text or "").upper()
    return "ERROS DE PREENCHIMENTO" in texto or "DEVE SER PREENCHIDO" in texto


def _abrir_edicao_parte_esaj(driver, documento, log=print, timeout=15):
    """Abre o lápis de um card inválido ou reutiliza seu formulário aberto."""
    _aguardar_desbloqueio_esaj(driver, log=log)
    alvo = re.sub(r"\D", "", documento or "")
    participacoes = ("Autor", "Requerente") if len(alvo) == 11 else ("Réu", "Requerido")
    ids_documento = ("campoCpf", "inputCpf") if len(alvo) == 11 else ("inputCnpj", "campoCnpj")

    contexto_aberto = _contexto_formulario_parte_esaj(driver, participacoes)
    if contexto_aberto is not None:
        documento_card = contexto_aberto["documento_card"]
        documento_form = contexto_aberto["documento_form"]
        if documento_card and documento_card != alvo:
            raise ErroIntegridadeParteEsaj(
                f"TRAVA DE INTEGRIDADE: formulário aberto pertence ao card "
                f"{documento_card}, não à parte solicitada {alvo}; não vou sobrescrever"
            )
        if documento_card == alvo or documento_form == alvo:
            log(
                f"   OK: formulário da parte {documento} já estava aberto; "
                "identidade do card conferida antes de retomar."
            )
            return True

    for id_campo in ids_documento:
        for campo in driver.find_elements(By.ID, id_campo):
            if campo.is_displayed() and alvo == re.sub(
                r"\D", "", campo.get_attribute("value") or ""
            ):
                log(f"   OK: formulário da parte {documento} já estava aberto; retomando a tela atual.")
                return True

    # Versões novas podem trocar o id, mas mantêm ng-model com cpf/cnpj.
    for campo in driver.find_elements(
        By.CSS_SELECTOR, "input[ng-model*='cpf'], input[ng-model*='cnpj']"
    ):
        if campo.is_displayed() and alvo == re.sub(
            r"\D", "", campo.get_attribute("value") or ""
        ):
            log(f"   OK: formulário da parte {documento} já estava aberto; retomando a tela atual.")
            return True

    card = _card_parte_esaj(driver, documento)
    if card is None:
        raise RuntimeError(f"card da parte {documento} não encontrado para correção")

    # Os ícones de ação só aparecem depois que o card recebe foco/hover em
    # algumas versões do tema e-SAJ.
    try:
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'}); arguments[0].click();",
            card,
        )
        time.sleep(0.3)
    except Exception:
        pass

    candidatos = []
    for seletor in (
        "button[aria-label*='Editar']",
        "a[aria-label*='Editar']",
        "button[title*='Editar']",
        "a[title*='Editar']",
        "[ng-click*='editar']",
    ):
        candidatos.extend(card.find_elements(By.CSS_SELECTOR, seletor))
    candidatos.extend(
        card.find_elements(
            By.XPATH,
            ".//*[contains(@class,'pencil') or contains(@class,'edit') or contains(@class,'editar')]"
            "/ancestor::*[self::button or self::a][1]",
        )
    )
    # O e-SAJ esconde visualmente o lápis até hover. is_displayed() retorna
    # False nesse estado, embora o botão exista e seu ng-click esteja ativo.
    botao = next((e for e in candidatos if e.is_displayed()), None)
    botao = botao or next((e for e in candidatos if e.is_enabled()), None)
    botao = botao or (candidatos[0] if candidatos else None)
    if botao is None:
        raise RuntimeError(f"lápis/Editar da parte {documento} não encontrado")
    driver.execute_script("arguments[0].click();", botao)
    WebDriverWait(driver, timeout).until(
        lambda d: _formulario_parte_esaj_aberto(d, participacoes)
        or any(
            e.is_displayed()
            for id_campo in ids_documento
            for e in d.find_elements(By.ID, id_campo)
        )
    )
    log(f"   OK: parte {documento} reaberta para corrigir validações.")
    return True


def _formulario_parte_esaj_aberto(driver, participacoes):
    alvos = {
        verificar_minuta._sem_acento(texto).strip().upper()
        for texto in participacoes
    }
    for seletor in driver.find_elements(By.CSS_SELECTOR, "select[id^='selectTipoParte_']"):
        if not seletor.is_displayed():
            continue
        opcoes = {
            verificar_minuta._sem_acento(opcao.text).strip().upper()
            for opcao in Select(seletor).options
        }
        if alvos & opcoes:
            return seletor
    return None


class ErroIntegridadeParteEsaj(RuntimeError):
    """Impede que os dados de uma parte sejam escritos no card de outra."""


def _contexto_formulario_parte_esaj(driver, participacoes):
    """Retorna seletor/card/documentos do único formulário de parte aberto."""
    if isinstance(participacoes, str):
        participacoes = (participacoes,)
    seletor = _formulario_parte_esaj_aberto(driver, tuple(participacoes))
    if seletor is None:
        return None
    try:
        card = seletor.find_element(
            By.XPATH,
            "ancestor::*[contains(@class,'polo__person__list__item')][1]",
        )
    except Exception:
        card = None

    documento_card = ""
    if card is not None:
        for elemento in card.find_elements(By.CSS_SELECTOR, ".documento-parte"):
            digitos = re.sub(r"\D", "", elemento.text or "")
            if digitos:
                documento_card = digitos
                break

    campo_documento = None
    for id_campo in ("campoCpf", "inputCpf", "inputCnpj", "campoCnpj"):
        campos = [
            e for e in driver.find_elements(By.ID, id_campo)
            if e.is_displayed()
        ]
        if campos:
            campo_documento = campos[-1]
            break
    documento_form = re.sub(
        r"\D", "", campo_documento.get_attribute("value") or ""
    ) if campo_documento is not None else ""
    return {
        "seletor": seletor,
        "card": card,
        "documento_card": documento_card,
        "campo_documento": campo_documento,
        "documento_form": documento_form,
    }


def _cancelar_formulario_parte_estranho_esaj(
    driver, documento_esperado, participacoes, log=print, timeout=15
):
    """Descarta somente edição aberta que comprovadamente pertence a outro card."""
    contexto = _contexto_formulario_parte_esaj(driver, participacoes)
    if contexto is None:
        return False
    esperado = re.sub(r"\D", "", documento_esperado or "")
    documento_card = contexto["documento_card"]
    documento_form = contexto["documento_form"]
    pertence_ao_esperado = (
        documento_card == esperado
        or (not documento_card and documento_form in ("", esperado))
    )
    if pertence_ao_esperado:
        return False

    identificacao_aberta = documento_card or documento_form or "sem documento"
    _log_erro_esaj(
        log,
        f"   TRAVA DE INTEGRIDADE: havia formulário da parte {identificacao_aberta} "
        f"aberto ao iniciar {esperado}. Vou cancelar essa edição; nenhum dado de "
        "uma empresa será digitado no card de outra.",
    )
    raiz = contexto["card"] or driver
    candidatos = [
        e for e in raiz.find_elements(
            By.XPATH,
            ".//*[self::button or self::a][contains(normalize-space(.),'Cancelar')]",
        ) if e.is_displayed()
    ]
    if not candidatos:
        raise ErroIntegridadeParteEsaj(
            f"formulário da parte {identificacao_aberta} está aberto, mas o botão Cancelar não foi encontrado"
        )
    driver.execute_script("arguments[0].click();", candidatos[-1])
    WebDriverWait(driver, timeout).until(
        lambda d: _contexto_formulario_parte_esaj(d, participacoes) is None
    )
    return True


def _clicar_adicionar_parte(
    driver,
    id_botao,
    participacoes,
    log=print,
    timeout=15,
    documento_esperado=None,
):
    """
    Abre o formulário de parte pelo conteúdo real do menu. Aceita sinônimos
    históricos ('Autor'/'Requerente', 'Réu'/'Requerido'), sem testar UF.
    Se uma retomada já encontrou o formulário correto aberto, reutiliza-o.
    """
    if isinstance(participacoes, str):
        participacoes = (participacoes,)
    participacoes = tuple(participacoes)

    seletor_aberto = _formulario_parte_esaj_aberto(driver, participacoes)
    if seletor_aberto is not None:
        if documento_esperado:
            contexto = _contexto_formulario_parte_esaj(driver, participacoes)
            esperado = re.sub(r"\D", "", documento_esperado or "")
            documento_card = contexto["documento_card"]
            documento_form = contexto["documento_form"]
            if documento_card and documento_card != esperado:
                raise ErroIntegridadeParteEsaj(
                    f"TRAVA DE INTEGRIDADE: tentei abrir {esperado}, mas o formulário "
                    f"ativo pertence ao card {documento_card}"
                )
            if not documento_card and documento_form not in ("", esperado):
                raise ErroIntegridadeParteEsaj(
                    f"TRAVA DE INTEGRIDADE: formulário novo contém {documento_form}; "
                    f"não vou substituí-lo por {esperado}"
                )
        log(f"   OK: formulário de parte já aberto para {participacoes}; retomando.")
        return seletor_aberto

    botao = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((By.ID, id_botao)))
    try:
        botao.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao)
    time.sleep(0.8)

    item = None
    for participacao in participacoes:
        candidatos = [
            elemento
            for elemento in driver.find_elements(
                By.CSS_SELECTOR,
                f"button[aria-label='Adicionar parte {participacao}']",
            )
            if elemento.is_displayed()
        ]
        if candidatos:
            item = candidatos[0]
            break
    if item is not None:
        driver.execute_script("arguments[0].click();", item)

    seletor = WebDriverWait(driver, timeout).until(
        lambda d: _formulario_parte_esaj_aberto(d, participacoes)
    )
    log(f"   OK: formulário de parte aberto para {participacoes}.")
    return seletor


def _substituir_campo_esaj(campo, valor, devagar=False):
    from selenium.webdriver.common.keys import Keys

    campo.click()
    campo.send_keys(Keys.CONTROL, "a")
    campo.send_keys(Keys.BACK_SPACE)
    texto = str(valor or "")
    if devagar:
        for caractere in texto:
            campo.send_keys(caractere)
            time.sleep(0.04)
    else:
        campo.send_keys(texto)


def _fechar_modais_informativos_esaj(driver, log=print, timeout=5):
    """Fecha avisos Angular (ex.: 'CEP não encontrado') antes de retomar."""
    modais = [
        modal
        for modal in driver.find_elements(
            By.CSS_SELECTOR, "div[uib-modal-window].in, .modal.in"
        )
        if modal.is_displayed()
    ]
    if not modais:
        return False
    textos = [re.sub(r"\s+", " ", modal.text or "").strip() for modal in modais]
    from selenium.webdriver.common.keys import Keys
    for _tentativa in range(3):
        atuais = [
            modal for modal in driver.find_elements(
                By.CSS_SELECTOR, "div[uib-modal-window].in, .modal.in"
            ) if modal.is_displayed()
        ]
        if not atuais:
            break
        for modal in reversed(atuais):
            botoes = [
                e for e in modal.find_elements(
                    By.CSS_SELECTOR,
                    "button.close, button[aria-label='Close'], button[aria-label='Fechar'], .modal-footer button",
                ) if e.is_displayed()
            ]
            if botoes:
                driver.execute_script("arguments[0].click();", botoes[-1])
        try:
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
        except Exception:
            pass
        # Fecha pelo serviço Angular, mantendo o estado interno consistente.
        # Remover apenas o HTML deixava $uibModalStack ativo e o backdrop
        # voltava, interceptando Logradouro/Número na tentativa seguinte.
        try:
            driver.execute_script(
                """
                if (window.angular) {
                  const injector = angular.element(document.body).injector();
                  if (injector) injector.get('$uibModalStack').dismissAll('vitorbot');
                }
                """
            )
        except Exception:
            pass
        try:
            WebDriverWait(driver, max(1, timeout / 3)).until(
                lambda d: not any(
                    e.is_displayed() for e in d.find_elements(
                        By.CSS_SELECTOR, "div[uib-modal-window].in, .modal.in"
                    )
                )
            )
            break
        except Exception:
            continue
    if any(
        e.is_displayed() for e in driver.find_elements(
            By.CSS_SELECTOR, "div[uib-modal-window].in, .modal.in"
        )
    ):
        raise RuntimeError("modal informativo do e-SAJ permaneceu aberto após 3 tentativas")
    log(f"   AVISO e-SAJ fechado para continuar: {textos}")
    return True


def _selecionar_cidade_parte_esaj(driver, cidade, uf=None, timeout=15):
    container = WebDriverWait(driver, timeout).until(
        lambda d: next(
            (
                e for e in d.find_elements(
                    By.CSS_SELECTOR, ".ui-select-container[name='cidade']"
                ) if e.is_displayed()
            ),
            False,
        )
    )
    atual = verificar_minuta._sem_acento(container.text or "").strip().upper()
    alvo = verificar_minuta._sem_acento(cidade).strip().upper()
    if atual == alvo:
        return True
    try:
        container.find_element(By.CSS_SELECTOR, ".ui-select-match").click()
    except Exception:
        driver.execute_script(
            "arguments[0].click();",
            container.find_element(By.CSS_SELECTOR, ".ui-select-match"),
        )
    campo = WebDriverWait(container, timeout).until(
        lambda raiz: next(
            (e for e in raiz.find_elements(By.CSS_SELECTOR, "input[type=search]") if e.is_displayed()),
            False,
        )
    )
    try:
        campo.clear()
        campo.send_keys(cidade)
    except Exception:
        driver.execute_script(
            """
            const e=arguments[0], v=arguments[1]; e.focus();
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e,v);
            e.dispatchEvent(new Event('input',{bubbles:true}));
            """,
            campo,
            cidade,
        )
    opcoes = WebDriverWait(container, timeout).until(
        lambda raiz: [
            e for e in raiz.find_elements(By.CSS_SELECTOR, ".ui-select-choices-row")
            if e.is_displayed()
        ] or False
    )
    if uf:
        prefixo_uf = f"({verificar_minuta._sem_acento(uf).strip().upper()}) -"
        opcoes_uf = [
            e for e in opcoes
            if verificar_minuta._sem_acento(e.text).strip().upper().startswith(prefixo_uf)
        ]
        if opcoes_uf:
            opcoes = opcoes_uf
        elif any(
            re.match(r"^\([A-Z]{2}\)\s*-", verificar_minuta._sem_acento(e.text).strip().upper())
            for e in opcoes
        ):
            raise RuntimeError(
                f"lista de Cidade ainda pertence a outra UF; esperado {uf}, "
                f"opções vistas: {[e.text for e in opcoes]}"
            )
    exata = next(
        (e for e in opcoes if verificar_minuta._sem_acento(e.text).strip().upper() == alvo),
        None,
    )
    compostas = [
        e for e in opcoes
        if verificar_minuta._sem_acento(e.text).strip().upper().endswith(f" - {alvo}")
    ]
    escolhida = exata or (compostas[0] if len(compostas) == 1 else None)
    escolhida = escolhida or (opcoes[0] if len(opcoes) == 1 else None)
    if escolhida is None:
        raise RuntimeError(
            f"cidade '{cidade}' não bateu exatamente nem de forma única; "
            f"opções vistas: {[e.text for e in opcoes]}"
        )
    driver.execute_script("arguments[0].click();", escolhida)
    return True


def _preencher_endereco_parte_esaj(driver, dados_endereco, log=print, log_prefixo=""):
    """
    Preenche CEP (aciona a busca automatica do proprio e-SAJ, que preenche
    Logradouro/Bairro/Cidade/Estado sozinho - confirmado ao vivo em
    2026-08-02, MESMO comportamento pra pessoa fisica e juridica) + Numero
    (a busca por CEP NUNCA traz o numero do imovel) na tela de Adicionar
    Parte (Polo Ativo ou Passivo) que estiver aberta no momento. 'dados_endereco'
    e um dict com 'cep'/'numero_endereco' (mesmas chaves usadas em
    extrair_endereco.extrair_endereco_e_uf_de_texto/extrair_dados_reus) -
    so mexe se tiver CEP, nunca inventa. NAO mexe em Logradouro/Bairro/
    Estado/Cidade (a busca por CEP ja cuida disso).
    """
    cep = (dados_endereco or {}).get("cep")
    if not cep:
        log(f"   AVISO: sem CEP pra {log_prefixo} - endereco fica sem preencher (revisar manualmente).")
        return

    from selenium.webdriver.common.keys import Keys

    def _resultado_cep(d):
        if (d.find_element(By.ID, "logradouro").get_attribute("value") or "").strip():
            return "endereco"
        if any(
            modal.is_displayed()
            for modal in d.find_elements(
                By.CSS_SELECTOR, "div[uib-modal-window].in, .modal.in"
            )
        ):
            return "modal"
        texto = verificar_minuta._sem_acento(
            d.find_element(By.TAG_NAME, "body").text or ""
        ).upper()
        if "CEP NAO ENCONTRADO" in texto:
            return "nao_encontrado"
        return False

    def _consultar_cep(cep_tentativa):
        campo = WebDriverWait(driver, 15).until(
            EC.visibility_of_element_located((By.ID, "cep"))
        )
        _substituir_campo_esaj(
            campo, re.sub(r"\D", "", cep_tentativa), devagar=True
        )
        campo.send_keys(Keys.TAB)
        try:
            return WebDriverWait(driver, 8).until(_resultado_cep)
        except Exception:
            return None

    cep_usado = cep
    resultado_cep = _consultar_cep(cep_usado)
    if resultado_cep != "endereco":
        _fechar_modais_informativos_esaj(driver, log=log)
        cep_000 = extrair_endereco.cep_com_final_000(cep)
        if cep_000:
            log(
                f"   AVISO: CEP {cep} não foi encontrado pelo e-SAJ; "
                f"tentando o CEP-base {cep_000}."
            )
            cep_usado = cep_000
            resultado_cep = _consultar_cep(cep_usado)
        if resultado_cep != "endereco":
            if cep_000:
                detalhe_cep = f"nem o CEP original {cep} nem o CEP-base {cep_usado}"
            else:
                detalhe_cep = f"o CEP {cep} (que já termina em 000)"
            log(
                f"   AVISO: {detalhe_cep} não completou o endereço; "
                "aplicando dados extraídos da minuta."
            )

    _fechar_modais_informativos_esaj(driver, log=log)

    numero = (dados_endereco or {}).get("numero_endereco") or "S/N"
    _fechar_modais_informativos_esaj(driver, log=log)
    _substituir_campo_esaj(
        driver.find_element(By.ID, "inputNumeroLogradouro"), numero
    )

    uf = (dados_endereco or {}).get("uf")
    estado = driver.find_element(By.ID, "selectEstadoPessoa")
    if uf:
        seletor_estado = Select(estado)
        atual_uf = (
            seletor_estado.first_selected_option.text.strip()
            if seletor_estado.options else ""
        )
        if atual_uf != uf:
            seletor_estado.select_by_visible_text(uf)
            driver.execute_script(
                "arguments[0].dispatchEvent(new Event('change',{bubbles:true}));",
                estado,
            )
            WebDriverWait(driver, 8).until(
                lambda _d: Select(estado).first_selected_option.text.strip() == uf
            )
            time.sleep(2.0)

    cidade = (dados_endereco or {}).get("cidade")
    if cidade:
        containers = [
            e for e in driver.find_elements(
                By.CSS_SELECTOR, ".ui-select-container[name='cidade']"
            ) if e.is_displayed()
        ]
        atual = verificar_minuta._sem_acento(containers[0].text if containers else "").strip().upper()
        if atual != verificar_minuta._sem_acento(cidade).strip().upper():
            _selecionar_cidade_parte_esaj(driver, cidade, uf=uf)

    # Preenchido só AGORA (depois de Estado/Cidade definidos), de proposito -
    # BUG REAL confirmado ao vivo em 2026-08-05 (e-SAJ/TJAL, réus PROBET
    # TECNOLOGIA e HKP PAY PAGAMENTOS, cliente Rogério Francisco Barbosa de
    # Lins): preencher Logradouro ANTES de trocar o <select> de Estado (que
    # dispara 'change', ver acima) fazia o Angular do e-SAJ resetar o campo
    # Logradouro pra vazio - Bairro/Número/Cidade/Estado sobreviviam
    # (não são resetados pela troca de Estado), só Logradouro sumia,
    # travando "O campo Logradouro deve ser preenchido" no card. Reaplicar
    # aqui, depois de qualquer reset assíncrono do Angular, resolve.
    for id_campo, chave in (
        ("logradouro", "logradouro"),
        ("inputBairro", "bairro"),
        ("inputComplemento", "complemento"),
    ):
        valor = (dados_endereco or {}).get(chave)
        if valor:
            _fechar_modais_informativos_esaj(driver, log=log)
            _substituir_campo_esaj(driver.find_element(By.ID, id_campo), valor)

    # Quando a consulta do próprio e-SAJ responde "CEP não encontrado", o
    # Angular apaga o campo CEP depois de abrir o aviso. Os demais dados
    # manuais ficavam preenchidos, mas o card era salvo com a validação
    # "O campo CEP deve ser preenchido". Recoloca o CEP por último, sem novo
    # TAB, para preservar no ngModel o valor que consta expressamente na
    # minuta. A validação pós-save confirmará se o portal realmente aceitou.
    if resultado_cep != "endereco":
        campo_cep = driver.find_element(By.ID, "cep")
        if re.sub(r"\D", "", campo_cep.get_attribute("value") or "") != re.sub(
            r"\D", "", cep_usado
        ):
            _substituir_campo_esaj(
                campo_cep, re.sub(r"\D", "", cep_usado), devagar=True
            )

    log(f"   OK: endereco de {log_prefixo} preenchido a partir do CEP {cep_usado}.")


def _mensagem_curta_generica(excecao):
    """Mesma logica de eproc_peticionar._mensagem_curta, duplicada aqui pra nao importar o modulo inteiro so por isso."""
    return str(excecao).split("Stacktrace:")[0].strip()


def _log_erro_esaj(log, mensagem):
    """Pinta pendência real de vermelho no Memo, mantendo compatibilidade com print."""
    try:
        log(mensagem, "ERROR")
    except TypeError:
        log(mensagem)


def _selecionar_genero_autor_esaj(driver, sexo, log=print):
    """Seleciona Masc./Fem. somente pela concordância expressa da minuta."""
    if sexo not in {"M", "F"}:
        return False
    textos = {"M": {"MASC.", "MASC", "MASCULINO"}, "F": {"FEM.", "FEM", "FEMININO"}}
    for label in driver.find_elements(By.TAG_NAME, "label"):
        try:
            texto = verificar_minuta._sem_acento(label.text or "").strip().upper()
            if label.is_displayed() and texto in textos[sexo]:
                driver.execute_script("arguments[0].click();", label)
                log(f"   OK: Gênero do autor = '{label.text.strip()}' conforme 'brasileiro/brasileira' da minuta.")
                return True
        except Exception:
            continue
    raise RuntimeError("campo obrigatório Gênero (Masc./Fem.) não encontrado no formulário do autor")


_ESTADOS_CIVIS_NEUTROS = {
    "NAO DECLARADO", "NAO DECLARADA", "NAO INFORMADO", "NAO INFORMADA",
    "NAO ESPECIFICADO", "NAO ESPECIFICADA", "NAO IDENTIFICADO",
    "NAO IDENTIFICADA", "NAO CONSTA", "SEM INFORMACAO", "IGNORADO",
    "IGNORADA", "DESCONHECIDO", "DESCONHECIDA", "NAO DEFINIDO",
    "NAO DEFINIDA", "INDEFINIDO", "INDEFINIDA", "NAO CADASTRADO",
    "NAO CADASTRADA", "SEM DECLARACAO", "SEM DADOS", "N I",
}


def _eh_estado_civil_neutro(texto):
    normalizado = verificar_minuta._sem_acento(texto or "").strip().upper()
    normalizado = re.sub(r"[\s:;,./()\[\]{}_-]+", " ", normalizado).strip()
    return normalizado in _ESTADOS_CIVIS_NEUTROS


def _selecionar_nao_declarado_esaj(
    driver, id_campo="selectEstadoCivil", rotulo="Estado civil", log=print
):
    """Seleciona qualquer opção neutra de Estado civil sem inventar valor."""
    elementos = driver.find_elements(By.ID, id_campo)
    elementos.sort(key=lambda e: not e.is_displayed())

    # select nativo, quando a versão do portal não usa o ui-select Angular.
    for elemento in elementos:
        try:
            if elemento.tag_name.lower() != "select":
                continue
            for opcao in Select(elemento).options:
                if _eh_estado_civil_neutro(opcao.text):
                    Select(elemento).select_by_value(opcao.get_attribute("value"))
                    log(f"   OK: {rotulo} = '{opcao.text.strip()}' (dado ausente na minuta).")
                    return True
        except Exception:
            continue

    # Mesmo componente ui-select usado nos demais campos da interface e-SAJ.
    # Estado civil costuma desabilitar a pesquisa: abre a lista inteira e
    # examina diretamente as opções, sem clear()/send_keys no input oculto.
    if elementos:
        try:
            elemento = elementos[0]
            classes = (elemento.get_attribute("class") or "").split()
            container = elemento if "ui-select-container" in classes else elemento.find_element(
                By.XPATH, "ancestor::div[contains(@class,'ui-select-container')][1]"
            )
            match = container.find_element(By.CSS_SELECTOR, ".ui-select-match")
            driver.execute_script("arguments[0].click();", match)
            WebDriverWait(driver, 4).until(
                lambda _d: container.find_elements(By.CSS_SELECTOR, ".ui-select-choices-row")
                or False
            )
            opcoes = container.find_elements(By.CSS_SELECTOR, ".ui-select-choices-row")
            escolhida = next((e for e in opcoes if _eh_estado_civil_neutro(e.text)), None)
            if escolhida is not None:
                texto_escolhido = escolhida.text.strip()
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'nearest'}); arguments[0].click();",
                    escolhida,
                )
                log(f"   OK: {rotulo} = '{texto_escolhido}' (dado ausente na minuta).")
                return True
        except Exception:
            pass
        try:
            from selenium.webdriver.common.keys import Keys
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
        except Exception:
            pass

    # Fallback para versões que renderizam Estado civil como grupo de rádio.
    escopos = []
    for elemento in elementos:
        try:
            escopos.append(
                elemento.find_element(
                    By.XPATH,
                    "ancestor::div[contains(@class,'form-group') or "
                    "contains(@class,'campo') or contains(@class,'row')][1]",
                )
            )
        except Exception:
            continue
    if not escopos:
        for label_campo in driver.find_elements(
            By.XPATH,
            "//label[contains(translate(normalize-space(.), "
            "'ESTADOCIVL', 'estadocivl'), 'estado civil')]",
        ):
            try:
                escopos.append(
                    label_campo.find_element(
                        By.XPATH,
                        "ancestor::div[contains(@class,'form-group') or "
                        "contains(@class,'campo') or contains(@class,'row')][1]",
                    )
                )
            except Exception:
                continue

    for escopo in escopos:
        for label in escopo.find_elements(By.TAG_NAME, "label"):
            try:
                if label.is_displayed() and _eh_estado_civil_neutro(label.text):
                    driver.execute_script("arguments[0].click();", label)
                    log(f"   OK: {rotulo} = '{label.text.strip()}' no rádio (dado ausente na minuta).")
                    return True
            except Exception:
                continue
    return False


def _preencher_qualificacao_autor_esaj(driver, dados, log=print):
    """Preenche os combos obrigatórios e devolve dados realmente ausentes."""
    pendencias = []
    estado_civil = dados.get("estado_civil_autor")
    if estado_civil:
        if not _selecionar_ui_select_esaj(
            driver, "selectEstadoCivil", estado_civil, log=log, timeout=8
        ):
            raise RuntimeError(
                f"a minuta contém Estado civil='{estado_civil}', mas a opção não foi aplicada no e-SAJ"
            )
    elif not _selecionar_nao_declarado_esaj(driver, log=log):
        # Regra operacional do escritório: se a minuta não informa e o
        # portal não oferece nenhuma opção neutra, usar Solteiro para não
        # deixar o cadastro obrigatório bloqueado.
        if _selecionar_ui_select_esaj(
            driver, "selectEstadoCivil", "Solteiro", log=log, timeout=8
        ):
            log(
                "   AVISO: minuta sem Estado civil e portal sem opção neutra; "
                "selecionado 'Solteiro' conforme regra de fallback do escritório."
            )
        else:
            pendencias.append("Estado civil")

    campos = (
        ("selectNacionalidade", "Nacionalidade", dados.get("nacionalidade_autor")),
        ("selectProfissao", "Profissão", dados.get("profissao_autor")),
    )
    for id_campo, rotulo, valor in campos:
        if not valor:
            pendencias.append(rotulo)
            continue
        if not _selecionar_ui_select_esaj(
            driver, id_campo, valor, log=log, timeout=8
        ):
            raise RuntimeError(
                f"a minuta contém {rotulo}='{valor}', mas a opção não foi aplicada no e-SAJ"
            )

    sexo = dados.get("sexo_autor")
    if sexo:
        _selecionar_genero_autor_esaj(driver, sexo, log=log)
    else:
        pendencias.append("Gênero")

    if pendencias:
        _log_erro_esaj(
            log,
            "   PENDÊNCIA REAL NA MINUTA: campo(s) obrigatório(s) do Polo Ativo sem dado "
            f"expresso: {', '.join(pendencias)}. O cliente continuará VERMELHO e não será protocolado.",
        )
    return pendencias


def adicionar_autor_esaj(driver, dados, log=print):
    """
    Adiciona o autor (Polo Ativo, 'Requerente', sempre Pessoa Fisica) na
    Peticao Inicial do e-SAJ - confirmado ao vivo em 2026-08-02. Digita o
    CPF + TAB no campo 'campoCpf': isso aciona uma integracao automatica
    (provavelmente Receita Federal) que preenche sozinha Nome/Estado
    civil/Nacionalidade/Profissao - NUNCA sobrescreve o que essa
    integracao ja preencheu (mesma filosofia do eproc - ver
    eproc_peticionar._preencher_cadastro_pessoa_fisica). Depois preenche
    o endereco a partir do CEP da minuta (ver _preencher_endereco_parte_esaj).

    Preenche RG/Orgao emissor (campoRg/campoOrgaoEmissor) SE a minuta tiver
    (dados['rg_numero_autor']/['rg_orgao_autor'] - ver
    extrair_endereco.extrair_rg_autor) - confirmado ao vivo em 2026-08-02
    (cliente Jose Carlos Duarte Aureliano: RG 43.873.450 SSP/SP) que o
    e-SAJ EXIGE esses 2 campos pra Pessoa Fisica (rejeita com 'O campo RG
    deve ser preenchido'/'O campo Órgão emissor deve ser preenchido' se
    ficarem vazios) - por isso, se a minuta NAO trouxer RG, essa funcao
    PARA com erro claro em vez de deixar a peticao com um erro de
    validacao escondido (nunca marca a checkbox 'Declara que a parte nao
    possui RG' sozinha - seria falso, a pessoa tem RG na vida real, so a
    minuta que as vezes nao cita).

    Estado civil, Nacionalidade e Profissao são lidos da qualificação da
    minuta. Gênero só usa a concordância textual "brasileiro/brasileira",
    nunca o nome próprio. Dado obrigatório realmente ausente permanece
    vermelho e bloqueia o protocolo, com aviso vermelho no Memo.
    """
    _aguardar_desbloqueio_esaj(driver, log=log)
    cpf = dados["cpf_autor"]
    _cancelar_formulario_parte_estranho_esaj(
        driver, cpf, ("Autor", "Requerente"), log=log
    )
    if _parte_esaj_ja_adicionada(driver, cpf) and not _parte_esaj_tem_erros(driver, cpf):
        log(f"   OK: autor CPF {cpf} já consta no Polo Ativo; não vou duplicar.")
        return True
    if _parte_esaj_tem_erros(driver, cpf):
        log(f"   AVISO: autor CPF {cpf} existe, mas tem erros; vou reabrir e corrigir.")
        _abrir_edicao_parte_esaj(driver, cpf, log=log)

    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            _fechar_modais_informativos_esaj(driver, log=log)
            _clicar_adicionar_parte(
                driver,
                "adicionar-poloativo",
                ("Autor", "Requerente"),
                log=log,
                documento_esperado=cpf,
            )

            from selenium.webdriver.common.keys import Keys

            campo_cpf = WebDriverWait(driver, 15).until(
                EC.visibility_of_element_located((By.ID, "campoCpf"))
            )
            _substituir_campo_esaj(
                campo_cpf, re.sub(r"\D", "", cpf), devagar=True
            )
            campo_cpf.send_keys(Keys.TAB)

            campo_nome = driver.find_element(By.ID, "campoNome")
            try:
                WebDriverWait(driver, 12).until(
                    lambda d: (d.find_element(By.ID, "campoNome").get_attribute("value") or "").strip()
                )
            except Exception:
                nome_autor = dados.get("nome_autor")
                if not nome_autor and dados.get("pasta_cliente"):
                    nome_autor = verificar_minuta.nome_cliente_limpo(
                        os.path.basename(dados["pasta_cliente"].rstrip("/\\"))
                    )
                if not nome_autor:
                    raise RuntimeError("consulta do CPF não preencheu Nome e não há nome extraído")
                _substituir_campo_esaj(campo_nome, nome_autor)

            if not dados.get("rg_numero_autor") or not dados.get("rg_orgao_autor"):
                raise RuntimeError("minuta não trouxe RG e Órgão emissor obrigatórios do autor")
            _substituir_campo_esaj(
                driver.find_element(By.ID, "campoRg"), dados["rg_numero_autor"]
            )
            _substituir_campo_esaj(
                driver.find_element(By.ID, "campoOrgaoEmissor"),
                dados["rg_orgao_autor"],
            )

            pendencias = _preencher_qualificacao_autor_esaj(
                driver, dados, log=log
            )

            _preencher_endereco_parte_esaj(
                driver,
                {
                    "cep": dados.get("cep_autor"),
                    "numero_endereco": dados.get("numero_endereco_autor"),
                    "logradouro": dados.get("logradouro"),
                    "bairro": dados.get("bairro"),
                    "cidade": dados.get("cidade"),
                    "uf": dados.get("uf"),
                },
                log=log,
                log_prefixo="Autor",
            )
            if pendencias:
                raise RuntimeError(
                    "campos obrigatórios sem valor aplicável: " + ", ".join(pendencias)
                )
            salvo_sem_erros = _salvar_painel_aberto_esaj(
                driver,
                log=log,
                documento_parte=cpf,
            )
            return salvo_sem_erros
        except Exception as e:
            ultimo_erro = e
            log(
                f"   AVISO: Polo Ativo não confirmou (tentativa {tentativa}/3): "
                f"{_mensagem_curta_generica(e)}"
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        f"Polo Ativo não foi salvo após 3 tentativas: {_mensagem_curta_generica(ultimo_erro)}"
    )


def _nome_parte_esaj_normalizado(texto):
    texto = verificar_minuta._sem_acento(texto or "").upper()
    return re.sub(r"[^A-Z0-9]+", " ", texto).strip()


def _preencher_identidade_reu_esaj(driver, cnpj, razao_social, log=print):
    """Preenche CNPJ/razão somente após provar a identidade do card aberto."""
    esperado = re.sub(r"\D", "", cnpj or "")
    contexto = _contexto_formulario_parte_esaj(driver, ("Réu", "Requerido"))
    if contexto is None:
        raise ErroIntegridadeParteEsaj(
            f"TRAVA DE INTEGRIDADE: não há formulário de Réu aberto para {esperado}"
        )
    documento_card = contexto["documento_card"]
    documento_form = contexto["documento_form"]
    if documento_card and documento_card != esperado:
        raise ErroIntegridadeParteEsaj(
            f"TRAVA DE INTEGRIDADE: card {documento_card} aberto ao preencher {esperado}"
        )
    if not documento_card and documento_form not in ("", esperado):
        raise ErroIntegridadeParteEsaj(
            f"TRAVA DE INTEGRIDADE: formulário sem card contém {documento_form}; "
            f"não vou sobrescrever com {esperado}"
        )

    campo_cnpj = WebDriverWait(driver, 15).until(
        EC.visibility_of_element_located((By.ID, "inputCnpj"))
    )
    if documento_card == esperado and documento_form != esperado:
        _log_erro_esaj(
            log,
            f"   CORREÇÃO DE INTEGRIDADE: card {esperado} continha CNPJ interno "
            f"{documento_form or 'vazio'}; restaurando o CNPJ do próprio card.",
        )
    _substituir_campo_esaj(campo_cnpj, esperado, devagar=True)
    if re.sub(r"\D", "", campo_cnpj.get_attribute("value") or "") != esperado:
        raise ErroIntegridadeParteEsaj(
            f"CNPJ do formulário não confirmou {esperado} após o preenchimento"
        )

    campo_razao = driver.find_element(By.ID, "inputRazaoSocial")
    atual_razao = (campo_razao.get_attribute("value") or "").strip()
    if (
        documento_card == esperado
        and atual_razao
        and _nome_parte_esaj_normalizado(atual_razao)
        != _nome_parte_esaj_normalizado(razao_social)
    ):
        _log_erro_esaj(
            log,
            f"   CORREÇÃO DE INTEGRIDADE: card {esperado} tinha razão social "
            f"'{atual_razao}'; restaurando '{razao_social}'.",
        )
    _substituir_campo_esaj(campo_razao, razao_social)
    if _nome_parte_esaj_normalizado(campo_razao.get_attribute("value")) != (
        _nome_parte_esaj_normalizado(razao_social)
    ):
        raise ErroIntegridadeParteEsaj(
            f"Razão social do formulário não confirmou '{razao_social}' para {esperado}"
        )


def _validar_identidade_card_reu_esaj(
    driver, cnpj, razao_social, timeout=15
):
    """Só libera o próximo Réu após CNPJ e nome coincidirem no mesmo card."""
    esperado = re.sub(r"\D", "", cnpj or "")
    nome_esperado = _nome_parte_esaj_normalizado(razao_social)

    def _identidade_confirmada(d):
        card = _card_parte_esaj(d, esperado)
        if card is None:
            return False
        documentos = {
            re.sub(r"\D", "", e.text or "")
            for e in card.find_elements(By.CSS_SELECTOR, ".documento-parte")
        }
        nomes = {
            _nome_parte_esaj_normalizado(e.text)
            for e in card.find_elements(By.CSS_SELECTOR, ".parte-nome")
        }
        if esperado not in documentos or nome_esperado not in nomes:
            return False
        if _parte_esaj_tem_erros(d, esperado):
            return False
        return True

    try:
        WebDriverWait(driver, timeout).until(_identidade_confirmada)
    except Exception as e:
        card = _card_parte_esaj(driver, esperado)
        texto_card = re.sub(r"\s+", " ", card.text or "").strip() if card else "card ausente"
        raise ErroIntegridadeParteEsaj(
            f"TRAVA DE INTEGRIDADE: card final de {esperado} não confirmou a razão "
            f"social '{razao_social}'. Card observado: {texto_card}"
        ) from e
    if _formulario_parte_esaj_aberto(driver, ("Réu", "Requerido")) is not None:
        raise ErroIntegridadeParteEsaj(
            f"TRAVA DE INTEGRIDADE: formulário de Réu permaneceu aberto após salvar {esperado}"
        )
    return True


def adicionar_reus_esaj(driver, dados, log=print):
    """
    Adiciona todos os reus (Polo Passivo, 'Requerido', sempre Pessoa
    Juridica) na Peticao Inicial do e-SAJ - confirmado ao vivo em
    2026-08-02 (reu unico, Kaizen Gaming Brasil Ltda./Betano). Preenche
    CNPJ + Razao Social + endereco a partir de dados['dados_reus'] (ver
    extrair_endereco.extrair_dados_reus) - DIFERENTE do autor, o CNPJ NAO
    aciona nenhuma integracao automatica (testado ao vivo: TAB depois do
    CNPJ nao preenche nada sozinho), entao a Razao Social precisa vir da
    minuta. Reu sem razao_social/cep extraido da minuta fica com AVISO no
    log e e pulado (nunca inventa nome de empresa nem endereco).

    So testado ao vivo com 1 reu - pra mais de um reu, cada CNPJ abre um
    novo bloco de Polo Passivo clicando 'Adicionar parte' de novo (mesmo
    botao id='adicionar-polopassivo'), AINDA NAO CONFIRMADO ao vivo com 2+
    reus (pode precisar fechar/salvar o bloco anterior antes).
    """
    _aguardar_desbloqueio_esaj(driver, log=log)
    dados_reus = dados.get("dados_reus", {})
    for cnpj in dados.get("cnpjs_reus", []):
        controle_execucao.verificar_pausa()
        dr = dados_reus.get(cnpj) or {}
        if not dr.get("razao_social") or not dr.get("cep"):
            raise RuntimeError(
                f"réu {cnpj} sem razão social/CEP extraído da minuta; não vou protocolar com réu faltando"
            )

        ultimo_erro = None
        for tentativa in range(1, 4):
            try:
                _fechar_modais_informativos_esaj(driver, log=log)
                _cancelar_formulario_parte_estranho_esaj(
                    driver, cnpj, ("Réu", "Requerido"), log=log
                )
                if _parte_esaj_ja_adicionada(driver, cnpj):
                    log(
                        f"   AUDITORIA: reabrindo o card {cnpj} para conferir "
                        "CNPJ + razão social antes de continuar."
                    )
                    _abrir_edicao_parte_esaj(driver, cnpj, log=log)
                _clicar_adicionar_parte(
                    driver,
                    "adicionar-polopassivo",
                    ("Réu", "Requerido"),
                    log=log,
                    documento_esperado=cnpj,
                )

                if not any(
                    e.is_displayed() for e in driver.find_elements(By.ID, "inputCnpj")
                ):
                    labels_pj = [
                        label
                        for label in driver.find_elements(
                            By.CSS_SELECTOR, "label[for='p-juridica']"
                        )
                        if label.is_displayed()
                    ]
                    if not labels_pj:
                        raise RuntimeError("radio 'Jurídica' não encontrado")
                    driver.execute_script("arguments[0].click();", labels_pj[-1])

                _preencher_identidade_reu_esaj(
                    driver, cnpj, dr["razao_social"], log=log
                )

                _preencher_endereco_parte_esaj(
                    driver,
                    {
                        "cep": dr.get("cep"),
                        "numero_endereco": dr.get("numero_endereco"),
                        "logradouro": dr.get("logradouro"),
                        "bairro": dr.get("bairro"),
                        "cidade": dr.get("cidade"),
                        "uf": dr.get("uf"),
                    },
                    log=log,
                    log_prefixo=f"Réu {cnpj}",
                )
                _salvar_painel_aberto_esaj(
                    driver, log=log, documento_parte=cnpj
                )
                _validar_identidade_card_reu_esaj(
                    driver, cnpj, dr["razao_social"]
                )
                log(
                    f"   OK INTEGRIDADE: card {cnpj} pertence a "
                    f"'{dr['razao_social']}'. Próximo réu liberado."
                )
                break
            except Exception as e:
                ultimo_erro = e
                log(
                    f"   AVISO: réu {cnpj} não confirmou (tentativa {tentativa}/3): "
                    f"{_mensagem_curta_generica(e)}"
                )
                time.sleep(1.5 * tentativa)
        else:
            raise RuntimeError(
                f"réu {cnpj} não foi salvo após 3 tentativas: "
                f"{_mensagem_curta_generica(ultimo_erro)}"
            )
    return True


def validar_partes_esaj_sem_erros(driver, dados, log=print):
    """Barreira final: jamais habilita Protocolo com polo ausente/inválido."""
    _aguardar_desbloqueio_esaj(driver, log=log)
    pendencias = []
    documentos = [("Polo Ativo", dados.get("cpf_autor"))]
    documentos.extend(("Polo Passivo", cnpj) for cnpj in dados.get("cnpjs_reus", []))

    documentos_observados = [
        re.sub(r"\D", "", elemento.text or "")
        for elemento in driver.find_elements(
            By.CSS_SELECTOR, ".polo__person__list__item .documento-parte"
        )
        if re.sub(r"\D", "", elemento.text or "")
    ]
    documentos_esperados = {
        re.sub(r"\D", "", documento or "")
        for _polo, documento in documentos
        if documento
    }
    extras = sorted(set(documentos_observados) - documentos_esperados)
    if extras:
        pendencias.append(
            "Polo contém CPF/CNPJ que não pertence à minuta: " + ", ".join(extras)
        )

    for polo, documento in documentos:
        documento_norm = re.sub(r"\D", "", documento or "")
        if not documento:
            pendencias.append(f"{polo}: documento não extraído da minuta")
        elif documentos_observados.count(documento_norm) != 1:
            pendencias.append(
                f"{polo}: documento {documento} aparece "
                f"{documentos_observados.count(documento_norm)} vezes; esperado exatamente 1"
            )
        elif not _parte_esaj_ja_adicionada(driver, documento):
            pendencias.append(f"{polo}: parte {documento} não foi gravada")
        elif _parte_esaj_tem_erros(driver, documento):
            card = _card_parte_esaj(driver, documento)
            erros = _textos_erros_visiveis_esaj(driver, raiz=card) if card else []
            detalhe = "; ".join(erros) if erros else "Erros de preenchimento"
            pendencias.append(f"{polo} {documento}: {detalhe}")
        elif polo == "Polo Passivo":
            dr = (dados.get("dados_reus") or {}).get(documento) or {}
            nome_esperado = _nome_parte_esaj_normalizado(dr.get("razao_social"))
            card = _card_parte_esaj(driver, documento)
            nomes_card = {
                _nome_parte_esaj_normalizado(e.text)
                for e in card.find_elements(By.CSS_SELECTOR, ".parte-nome")
            } if card is not None else set()
            if not nome_esperado or nome_esperado not in nomes_card:
                pendencias.append(
                    f"Polo Passivo {documento}: razão social do card não corresponde "
                    f"à minuta ('{dr.get('razao_social') or 'ausente'}')"
                )

    formularios_abertos = [
        e for e in driver.find_elements(
            By.CSS_SELECTOR, "select[id^='selectTipoParte_']"
        ) if e.is_displayed()
    ]
    if formularios_abertos:
        pendencias.append(
            "Há formulário de parte ainda aberto; o próximo Réu não foi liberado com segurança"
        )

    # Captura também formulário inválido que ficou expandido e ainda não
    # virou um card estável (caso típico do Estado civil ausente).
    for erro in _textos_erros_visiveis_esaj(driver):
        if erro not in " | ".join(pendencias):
            pendencias.append(erro)

    # Defesa adicional contra atraso do Angular na classe panel-error.
    # O texto do card é a fonte da verdade e não depende do seletor CSS.
    corpo_norm = _texto_pagina_esaj_normalizado(driver)
    if "ERROS DE PREENCHIMENTO" in corpo_norm and not any(
        "Erros de preenchimento" in item for item in pendencias
    ):
        pendencias.append("Há card de parte marcado com Erros de preenchimento")

    if pendencias:
        mensagem = (
            "PENDÊNCIAS OBRIGATÓRIAS NO e-SAJ: "
            + " | ".join(pendencias)
            + ". Cliente mantido VERMELHO; protocolo bloqueado."
        )
        _log_erro_esaj(log, mensagem)
        raise RuntimeError(mensagem)
    log("   OK: Polo Ativo e todos os réus estão gravados sem 'Erros de preenchimento'.")
    return True


# ---------------------------------------------------------------------
# Protocolar (IRREVERSIVEL) - motor e-SAJ
# ---------------------------------------------------------------------
# Confirmado pelo usuario em 2026-08-02 (print de tela, cliente José Carlos
# Duarte Aureliano): protocolar no e-SAJ e um clique DUPLO - primeiro
# 'Protocolar' (barra de acoes no rodape da peticao), depois uma caixinha
# flutuante de confirmacao 'Confirma o envio da petição?' com botoes SIM/
# NAO - so o SIM confirma de verdade. As DUAS funcoes abaixo, IGUAL o
# eproc (ver eproc_peticionar.clicar_finalizar), SO devem ser chamadas
# depois de confirmacao EXPLICITA do usuario (nunca a partir de um fluxo
# automatico sozinho) - ate aqui, TODO o resto deste arquivo (login,
# documentos, Dados do Processo, Partes) foi desenhado de proposito pra
# PARAR antes deste ponto (ver docstring de logar_e_criar_peticao_inicial_esaj:
# "Não preenche nem protocola a petição - para nesse ponto para o
# advogado continuar manualmente").


def confirmar_distribuicao_e_justica_gratuita_esaj(driver, log=print, timeout=15):
    """
    Garante as 2 opcoes fixas pedidas pelo usuario em 2026-08-02 (print de
    tela) numa secao 'Distribuição'/'Despesas Processuais' que aparece na
    Peticao Inicial do e-SAJ (posicao exata na tela AINDA NAO CONFIRMADA -
    nao apareceu no corpo principal da pagina nos testes desta sessao,
    pode ser parte de uma etapa/secao que so renderiza mais pra frente no
    fluxo, ex.: perto do botao 'Protocolar' ou dentro do resumo final -
    mesmo padrao ja visto no eproc-TJSC, onde o resumo pre-protocolo abre
    dentro de um IFRAME - ver eproc_peticionar._confirmar_ajuizamento_se_necessario):
      - Distribuição: sempre 'Sorteio' (nunca 'Dependência').
      - Despesas Processuais: sempre 'Há pedido de justiça gratuita'
        (nunca 'Não há recolhimento/Dispensa legal' nem 'Guia de custas
        emitida') - bate com a Declaração de Hipossuficiência sempre
        anexada nos nossos casos.

    Os 2 radios ja vem SELECIONADOS por padrao no e-SAJ (confirmado pelo
    print) - essa funcao e so uma GARANTIA explicita (idempotente, clicar
    num radio ja selecionado nao faz nada de errado), pra nao depender do
    default do site nunca mudar sozinho. So loga AVISO e segue (nao
    levanta excecao) se nao achar as labels - nem toda tela do fluxo tem
    essa secao.
    """
    for rotulo, textos_aceitos in (
        ("Sorteio", ("Sorteio",)),
        ("Justiça gratuita", ("Justiça gratuita", "Há pedido de justiça gratuita")),
    ):
        alvos = {
            verificar_minuta._sem_acento(texto).strip().upper()
            for texto in textos_aceitos
        }
        labels = [
            label for label in driver.find_elements(By.TAG_NAME, "label")
            if label.is_displayed()
            and verificar_minuta._sem_acento(label.text).strip().upper() in alvos
        ]
        if not labels:
            raise RuntimeError(
                f"rádio obrigatório '{rotulo}' não encontrado em Dados para o Processo"
            )
        label = labels[0]
        id_radio = label.get_attribute("for")
        radio = driver.find_element(By.ID, id_radio) if id_radio else None
        if radio is None or not radio.is_selected():
            driver.execute_script("arguments[0].click();", label)
        if radio is not None:
            WebDriverWait(driver, timeout).until(lambda _d: radio.is_selected())
        log(f"   OK: '{rotulo}' selecionado.")


MENSAGEM_ERRO_PARTES_ESAJ = (
    "EXISTEM CAMPOS VAZIOS OU COM ERROS DE PREENCHIMENTO NO CADASTRO DE PARTES"
)


class ErroCadastroPartesEsaj(RuntimeError):
    """O portal recusou Protocolar porque algum card de parte está inválido."""


def _texto_pagina_esaj_normalizado(driver):
    try:
        return verificar_minuta._sem_acento(
            driver.find_element(By.TAG_NAME, "body").text or ""
        ).upper()
    except Exception:
        return ""


def _fechar_aviso_erro_partes_esaj(driver, log=print, timeout=15):
    """Clica na sobreposição de erro para devolver o e-SAJ ao cadastro."""
    avisos = [
        e for e in driver.find_elements(
            By.XPATH,
            "//*[contains(normalize-space(.), "
            "'Existem campos vazios ou com erros de preenchimento no cadastro de partes')]",
        )
        if e.is_displayed()
    ]
    try:
        from selenium.webdriver.common.action_chains import ActionChains
        alvo = min(avisos, key=lambda e: len(e.text or "")) if avisos else driver.find_element(By.TAG_NAME, "body")
        ActionChains(driver).move_to_element(alvo).click().perform()
    except Exception:
        driver.execute_script(
            "const e=document.elementFromPoint(Math.floor(innerWidth/2),Math.floor(innerHeight/3));"
            "if(e){e.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,view:window}));}"
        )
    try:
        WebDriverWait(driver, timeout).until(
            lambda d: MENSAGEM_ERRO_PARTES_ESAJ not in _texto_pagina_esaj_normalizado(d)
        )
    except Exception:
        # Segunda tentativa no fundo da página, como o comportamento manual
        # confirmado pelo usuário.
        driver.execute_script(
            "document.body.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,view:window}));"
        )
    try:
        WebDriverWait(driver, 30).until(
            lambda d: not (
                "ASSINANDO" in _texto_pagina_esaj_normalizado(d)
                and "ARQUIV" in _texto_pagina_esaj_normalizado(d)
            )
        )
    except Exception:
        # Depois de uma recusa, algumas versões deixam `preparandoEnvio`
        # preso e o spinner bloqueia os lápis. Recarregar o rascunho limpa
        # apenas o estado visual; as partes/documentos já estão salvos.
        log("   AVISO: spinner de assinatura ficou preso após a recusa; recarregando o rascunho.")
        driver.refresh()
        WebDriverWait(driver, 30).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
        )
        _aguardar_desbloqueio_esaj(driver, log=log)
    log("   OK: aviso de campos inválidos fechado; retorno ao cadastro de partes.")


def clicar_protocolar_esaj(driver, log=print, timeout=15):
    """
    Clica no botao 'Protocolar' (barra de acoes no rodape da Peticao
    Inicial) - o PRIMEIRO dos dois cliques que protocolam a peticao de
    verdade (ver confirmar_envio_peticao_esaj pro segundo). So achado por
    texto (nao foi confirmado nenhum id/class fixo pra esse botao
    especifico) - se o e-SAJ tiver mais de um botao com 'Protocolar' no
    texto na mesma tela, pega o primeiro clicavel.
    """
    def _link_habilitado(d):
        candidatos = d.find_elements(By.ID, "botaoProtocolar")
        if not candidatos:
            candidatos = d.find_elements(
                By.XPATH, "//button[contains(normalize-space(.), 'Protocolar')]"
            )
        for candidato in candidatos:
            if not candidato.is_displayed():
                continue
            try:
                item = candidato.find_element(By.XPATH, "ancestor::li[1]")
                if "disabled" in (item.get_attribute("class") or "").split():
                    continue
            except Exception:
                pass
            return candidato
        return False

    botao = WebDriverWait(driver, timeout).until(_link_habilitado)
    log("Clicando em 'Protocolar' - INICIANDO O ENVIO DA PETICAO...")
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", botao)
    try:
        botao.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao)
    WebDriverWait(driver, timeout).until(
        EC.visibility_of_element_located(
            (By.CSS_SELECTOR, "button.confirm-button.btn-success")
        )
    )


def confirmar_envio_peticao_esaj(driver, log=print, timeout=15, nome_certificado=NOME_CERTIFICADO_PADRAO):
    """
    Clica 'SIM' na caixinha de confirmacao 'Confirma o envio da petição?'
    (confirmado pelo usuario em 2026-08-02, class='btn btn-block
    confirm-button btn-success') que aparece depois de clicar 'Protocolar'
    (ver clicar_protocolar_esaj). ESSE CLIQUE E O PONTO SEM VOLTA - depois
    dele a peticao esta protocolada de verdade, nao ha como desfazer.

    Relato do usuario 2026-08-05 (resolucao manual TJAL/Rogerio Francisco
    Barbosa de Lins): depois do clique em 'SIM', enquanto o e-SAJ assina os
    arquivos (spinner), o token FISICO pode pedir o PIN de novo - operacao
    de assinatura separada do login. Ate aqui esse watcher so rodava
    durante o LOGIN (ver entrar_por_certificado_e_aguardar) e ja tinha
    terminado (thread.join) bem antes de chegar neste ponto do fluxo, entao
    uma eventual janela de PIN aqui ficava sem preenchimento automatico.
    Sobe um watcher novo, dedicado a esta etapa, ANTES do clique em 'SIM'.
    """
    botao = WebDriverWait(driver, timeout).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, "button.confirm-button.btn-success"))
    )

    pin = pin_certificado.obter_pin_por_certificado(nome_certificado)
    if not pin:
        log(f"   AVISO: nenhum PIN cadastrado para '{nome_certificado}' - se o token pedir PIN na assinatura, não será preenchido automaticamente.")
    timeout_observador_pin = 180
    pin_thread = threading.Thread(
        target=pin_certificado.observar_e_preencher_pin,
        args=(pin,),
        kwargs={"log": log, "timeout": timeout_observador_pin},
        daemon=True,
    )
    pin_thread.start()

    log("Clicando em 'SIM' - PETICAO SENDO PROTOCOLADA...")
    try:
        botao.click()
    except Exception as e:
        log(f"   Clique normal falhou ({_mensagem_curta_generica(e)}) - tentando clique via JavaScript.")
        driver.execute_script("arguments[0].click();", botao)

    WebDriverWait(driver, 60).until(
        lambda d: (
            MENSAGEM_ERRO_PARTES_ESAJ in _texto_pagina_esaj_normalizado(d)
            or not any(
                e.is_displayed()
                for e in d.find_elements(
                    By.CSS_SELECTOR, "button.confirm-button.btn-success"
                )
            )
        )
    )

    def _estado_final(d):
        texto = _texto_pagina_esaj_normalizado(d)
        if MENSAGEM_ERRO_PARTES_ESAJ in texto:
            return "erro_partes"
        if protocolo_esaj_confirmado(d):
            return "protocolado"
        # Enquanto existir "Assinando N arquivos...", o envio AINDA está
        # em processamento e não pode ser reportado como não reconhecido.
        return False

    try:
        estado = WebDriverWait(driver, max(300, timeout)).until(_estado_final)
    except Exception as e:
        texto = _texto_pagina_esaj_normalizado(driver)
        if "ASSINANDO" in texto and "ARQUIV" in texto:
            raise RuntimeError(
                "e-SAJ continua assinando os arquivos após 300s; a aba foi mantida e o protocolo não foi dado como concluído"
            ) from e
        raise RuntimeError(
            "e-SAJ terminou a confirmação, mas não exibiu nem número de processo nem erro identificável após 300s"
        ) from e

    if estado == "erro_partes":
        _fechar_aviso_erro_partes_esaj(driver, log=log)
        raise ErroCadastroPartesEsaj(
            "Existem campos vazios ou com erros de preenchimento no cadastro de partes"
        )

    log("=" * 70)
    log(f"PROTOCOLO e-SAJ CONFIRMADO APÓS A ASSINATURA. URL atual: {driver.current_url}")
    log(f"Titulo da pagina: {driver.title}")
    log("=" * 70)


def protocolo_esaj_confirmado(driver):
    """Detecta resultado pós-protocolo sem depender de domínio/tribunal."""
    try:
        texto = driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception:
        return False
    tem_numero_cnj = bool(
        re.search(r"\b\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}\b", texto)
    )
    texto_norm = verificar_minuta._sem_acento(texto).upper()
    tem_confirmacao = any(
        marcador in texto_norm
        for marcador in (
            "PROCESSO DISTRIBUIDO",
            "PETICAO PROTOCOLADA",
            "PROTOCOLADO COM SUCESSO",
            "PROTOCOLO REALIZADO",
        )
    )
    saiu_do_formulario = "/petpg/peticoes/inicial/" not in (
        driver.current_url or ""
    ).lower()
    return tem_numero_cnj and (tem_confirmacao or saiu_do_formulario)


# ---------------------------------------------------------------------
# Tela 'Consulta de Peticoes' (.../petpg/peticoes/consulta) - motor e-SAJ
# ---------------------------------------------------------------------

CAMINHO_CONSULTA_PETICOES_ESAJ = "/petpg/peticoes/consulta"


def _url_consulta_peticoes_esaj(driver):
    """Monta a consulta no mesmo host e-SAJ da aba, sem domínio de TJ fixo."""
    partes = urlsplit(driver.current_url or "")
    if not partes.scheme or not partes.netloc:
        raise RuntimeError("nao consegui identificar o host do e-SAJ na URL atual")
    return f"{partes.scheme}://{partes.netloc}{CAMINHO_CONSULTA_PETICOES_ESAJ}"


def _esta_na_tela_consulta_peticoes_esaj(driver):
    """True se a aba atual esta na tela 'Consulta de Petições' do e-SAJ."""
    return "/petpg/peticoes/consulta" in driver.current_url


def _linha_da_peticao_esaj(botao_continuar):
    """
    Sobe no DOM a partir do botao 'continuar' de uma linha ate achar o
    container da linha INTEIRA (Classe/Assunto/nome das partes/'Última
    alteração'/numero do processo) - identificado por conter o texto
    'Última alteração', presente em toda linha da tabela (confirmado pelo
    print de tela em 2026-08-02, colunas: Tipo+Situação / Classe+Assunto /
    Partes / Última alteração+nº processo / continuar+excluir). Sobe no
    maximo 6 niveis (nao trava num loop infinito se a estrutura mudar).
    """
    elemento = botao_continuar
    for _ in range(6):
        elemento = elemento.find_element(By.XPATH, "..")
        if "ltima altera" in verificar_minuta._sem_acento(elemento.text).lower():
            return elemento
    raise RuntimeError("PAROU: nao consegui achar o container da linha da peticao subindo do botao 'continuar'.")


def continuar_peticao_em_cadastramento_esaj(driver, texto_busca_cliente, log=print, timeout=15):
    """
    Na tela 'Consulta de Petições' do mesmo host e-SAJ da aba atual,
    acha a linha da tabela cujo texto contenha 'texto_busca_cliente' (ex.:
    nome do autor ou do reu) e clica no botao 'continuar' (confirmado pelo
    usuario em 2026-08-02, class='btn btn-secondary btn-sm
    botao-continuar-editar-peticao') pra RETOMAR aquela peticao 'Em
    cadastramento', em vez de comecar uma peticao nova do zero.

    IMPORTANTE (relato do usuario, 2026-08-02): essa tela tambem aparece
    como uma etapa INTERMEDIARIA/inesperada durante o preenchimento (ex.:
    depois de alguma acao na peticao que nao ficou 100% clara qual foi -
    possivelmente uma tentativa de salvar/protocolar com algum campo
    obrigatorio faltando) - o e-SAJ, em vez de mostrar um erro claro na
    propria tela da peticao, as vezes so salva o rascunho e VOLTA sozinho
    pra essa lista de consulta. Ainda NAO confirmado ao vivo o que
    especificamente dispara isso. Por isso, qualquer funcao que espera
    estar numa tela de peticao (preencher_dados_processo_esaj,
    adicionar_autor_esaj, adicionar_reus_esaj etc.) e se depara com
    _esta_na_tela_consulta_peticoes_esaj(driver) == True no meio do
    caminho deve chamar essa funcao pra voltar pra peticao certa, em vez
    de tratar como erro fatal ou (pior) clicar 'Criar Petição Inicial' e
    comecar um rascunho NOVO/duplicado (confirmado ao vivo: cada clique em
    'Criar Peticao Inicial' > '1o Grau' sempre abre um rascunho novo,
    mesmo ja existindo um em andamento pro mesmo cliente - varios rascunhos
    vazios 'Inicial de 1º Grau' sem cliente nenhum se acumularam durante os
    testes ao vivo desta sessao por causa disso).

    Retorna True se achou e clicou 'continuar'; False se nenhuma linha
    bateu com 'texto_busca_cliente' (nunca clica em qualquer coisa por
    adivinhacao).
    """
    if not _esta_na_tela_consulta_peticoes_esaj(driver):
        driver.get(_url_consulta_peticoes_esaj(driver))

    botoes = WebDriverWait(driver, timeout).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, "button.botao-continuar-editar-peticao") or None
    )

    alvo_norm = verificar_minuta._sem_acento(texto_busca_cliente).upper()
    for botao in botoes:
        linha = _linha_da_peticao_esaj(botao)
        if alvo_norm in verificar_minuta._sem_acento(linha.text).upper():
            botao.click()
            log(f"   OK: retomando peticao 'Em cadastramento' encontrada pra '{texto_busca_cliente}'.")
            return True

    log(f"   AVISO: nenhuma peticao 'Em cadastramento' encontrada pra '{texto_busca_cliente}' na tela de "
        "Consulta de Petições - nenhum botao 'continuar' clicado.")
    return False
