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
import tempfile
import threading
import time

from selenium import webdriver
from selenium.webdriver.edge.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

import pin_certificado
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
    ("DECLARACAO DE HIPOSSUFICIENCIA", "Justiça Gratuita"),
    ("AUTORIZACAO DE QUEBRA DE SIGILO BANCARIO", "Documentos Pessoais"),
    ("EXTRATOS BANCARIOS", "Documentos Sigilosos"),
    ("COMPROVANTE DE RESIDENCIA", "Comprovante de Residência"),
    # Confirmado pelo usuario em 2026-08-02 (cliente José Carlos Duarte
    # Aureliano): pega arquivos como 'Documento Pessoal.pdf' (singular, nao
    # bate com 'DOCUMENTOS PESSOAIS' acima) e 'Documentos de Apoio.pdf'.
    ("DOCUMENTO", "Documento 1"),
    ("PRINT", "Captura de Tela - Print"),
]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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
        if _RE_EMOJI_MARCADOR_ARQUIVO.search(nome):
            novo_nome = re.sub(r"\s{2,}", " ", _RE_EMOJI_MARCADOR_ARQUIVO.sub("", nome)).strip(" -")
            novo_caminho = os.path.join(dir_temp, novo_nome)
            shutil.copy2(caminho, novo_caminho)
            log(f"   '{nome}' tem emoji de marcador no nome - copia sanitizada: '{novo_nome}'")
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


def definir_como_peticao(driver, nome_arquivo, log=print, timeout=15):
    """Clica 'Definir como peticao' pro documento 'nome_arquivo' (normalmente a MINUTA)."""
    xpath = f"//button[contains(@title, 'Define arquivo') and contains(@title, \"{nome_arquivo}\")]"
    botao = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((By.XPATH, xpath)))
    botao.click()
    log(f"  OK: '{nome_arquivo}' definido como peticao.")


def classificar_documento_esaj(driver, nome_arquivo, tipo_documento, log=print, timeout=15):
    """
    Define o 'Tipo do documento' (ui-select da AngularJS, nao e um <select>
    nativo) do card de 'nome_arquivo' para 'tipo_documento' (texto exato de
    uma das opcoes). Escopado pelo <li> do proprio documento pra nao arriscar
    mexer em outro ui-select da mesma pagina.
    """
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            # Reacha o card inteiro: o Angular substitui o <li> depois de
            # cada classificacao e qualquer referencia anterior fica stale.
            li = _li_do_documento_esaj(driver, nome_arquivo, timeout=timeout)
            texto_card = verificar_minuta._sem_acento(li.text).upper()
            if verificar_minuta._sem_acento(tipo_documento).upper() in texto_card:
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
            log(f"  OK: '{nome_arquivo}' classificado como '{tipo_documento}'.")
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: classificacao de '{nome_arquivo}' falhou na tentativa "
                f"{tentativa}/3: {e} - vou reler o card e tentar outra estrategia."
            )
            time.sleep(1.5 * tentativa)

    log(f"  AVISO: opcao '{tipo_documento}' nao aplicada a '{nome_arquivo}' apos 3 tentativas: {ultimo_erro}")
    return False


def _tipo_documento_padrao_esaj(nome_arquivo):
    """Tipo do documento e-SAJ pro nome de arquivo padrao da pasta do cliente, ou None se nao reconhecido."""
    nome_normalizado = verificar_minuta._sem_acento(nome_arquivo).upper()
    for chave, tipo in CLASSIFICACAO_DOCUMENTOS_ESAJ:
        if chave in nome_normalizado:
            return tipo
    return None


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

    enviar_documentos(driver, caminhos, log=log)
    time.sleep(2)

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
        tipo = _tipo_documento_padrao_esaj(nome)
        if tipo:
            classificar_documento_esaj(driver, nome, tipo, log=log)
        else:
            log(f"  AVISO: '{nome}' nao bate com nenhum padrao conhecido - Tipo do documento nao foi definido.")


# ---------------------------------------------------------------------
# Dados do processo (Foro/Competencia/Classe/Assunto) - e-SAJ TJSP
# ---------------------------------------------------------------------
# Tudo confirmado ao vivo em 2026-08-02 (cliente José Carlos Duarte
# Aureliano, e-SAJ-TJSP) contra o formulario NOVO de Peticao Inicial
# (URL /petpg/peticoes/inicial/..., diferente da tela mais simples so-de-
# documentos validada em 2026-07-26 com a Elisa Fernandes) - esse formulario
# novo TAMBEM exige preencher Foro/Competencia/Classe/Assunto e as Partes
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
    campo = WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, id_campo)))
    container = campo.find_element(By.XPATH, "ancestor::div[contains(@class,'ui-select-container')]")
    match = container.find_element(By.CSS_SELECTOR, ".ui-select-match")

    if (match.get_attribute("disabled") or "").strip():
        raise RuntimeError(
            f"PAROU: campo '{id_campo}' esta desabilitado - depende de um campo anterior da cascata "
            "Foro -> Competencia -> Classe -> Assunto ainda nao preenchido."
        )

    match.click()
    campo.clear()
    campo.send_keys(texto_busca)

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
    alvo_norm = verificar_minuta._sem_acento(texto_busca).strip().upper()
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

    escolhida.click()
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


CLASSE_ESAJ_PADRAO = "Procedimento Comum Civel"

# Assunto pras nossas acoes de Ludopatia (restituicao de valores C/C
# indenizacao por danos morais) - confirmado ao vivo em 2026-08-02: a
# arvore de assuntos do e-SAJ NAO tem 'Dano material' nem 'Jogo' (termos
# usados no eproc - ver eproc_peticionar.TEXTO_ASSUNTO/TEXTO_ASSUNTO_FALLBACK,
# convencao DIFERENTE, nao reaproveitar aqui), mas tem exatamente
# 'Indenização por Dano Moral' (899-DIREITO CIVIL / 10433), que bate bem
# com o titulo da acao na minuta ("AÇÃO DE RESTITUIÇÃO DE VALORES C/C
# INDENIZAÇÃO POR DANOS MORAIS").
ASSUNTO_ESAJ_PADRAO = "Indenização por Dano Moral"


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

    PENDENCIA CONHECIDA, NAO RESOLVIDA (confirmado ao vivo em 2026-08-02,
    testado em 2 Foros diferentes - Foro Central Civel E Foro Regional II
    - Santo Amaro): o campo 'Competencia' NUNCA tem uma opcao generica de
    'Civel comum' pras nossas acoes - so unidades ESPECIALIZADAS (Familia
    e Sucessoes, Infancia e Juventude, Criminal, Juizados Criminais,
    Corregedoria etc.), mesmo a acao sendo Procedimento Comum Civel
    "normal". Classe/Assunto continuam preenchiveis normalmente com os
    valores certos (CLASSE_ESAJ_PADRAO/ASSUNTO_ESAJ_PADRAO) TALVEZ
    independente de qual Competencia foi escolhida (a IA sugeriu 'Familia
    e Sucessoes' e ainda assim deixou escolher Classe='Procedimento Comum
    Civel' livremente) - mas NENHUMA das opcoes disponiveis e
    semanticamente correta pro nosso caso, e nao ha uma que "nao se
    aplica"/deixar em branco (o campo bloqueia Classe/Assunto ate ser
    preenchido). Por isso 'competencia_esaj' PRECISA vir de fora (ver
    parametro abaixo) - essa funcao NUNCA adivinha qual Competencia usar
    sozinha. Revisar com um advogado/suporte do e-SAJ qual e a Competencia
    certa antes de confiar nisso em producao.
    """
    botao_informar = driver.find_elements(By.CSS_SELECTOR, "button.botao-editar-dados-basicos")
    if botao_informar:
        botao_informar[0].click()
        time.sleep(1)

    foro = determinar_foro_esaj_sp(driver, dados.get("cep_autor"), dados.get("valor_causa"), log=log)
    if not foro:
        raise RuntimeError("PAROU: nao consegui determinar o Foro (ver determinar_foro_esaj_sp) - preencher Dados do Processo manualmente.")
    if not _selecionar_ui_select_esaj(driver, "selectLocalidade", foro, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar o Foro '{foro}' no e-SAJ - preencher manualmente.")

    competencia_esaj = dados.get("competencia_esaj")
    if not competencia_esaj:
        raise RuntimeError(
            "PAROU: 'Competencia' do e-SAJ nao tem opcao generica de Civel comum (ver PENDENCIA CONHECIDA no "
            "docstring de preencher_dados_processo_esaj) - dados['competencia_esaj'] precisa vir preenchido "
            "por quem chama (decisao humana), essa funcao nunca adivinha. Preencher Dados do Processo manualmente."
        )
    if not _selecionar_ui_select_esaj(driver, "selectCompetencia", competencia_esaj, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar a Competencia '{competencia_esaj}' - preencher manualmente.")

    if not _selecionar_ui_select_esaj(driver, "selectClasse", CLASSE_ESAJ_PADRAO, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar a Classe '{CLASSE_ESAJ_PADRAO}' - preencher manualmente.")

    if not _selecionar_ui_select_esaj(driver, "selectAssuntoPrincipal", ASSUNTO_ESAJ_PADRAO, log=log):
        raise RuntimeError(f"PAROU: nao consegui selecionar o Assunto '{ASSUNTO_ESAJ_PADRAO}' - preencher manualmente.")

    _preencher_valor_acao_esaj(driver, dados.get("valor_causa"), log=log)

    log("   OK: Foro/Competencia/Classe/Assunto/Valor da acao preenchidos.")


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
# Partes (Polo Ativo/Passivo) - e-SAJ TJSP
# ---------------------------------------------------------------------

def _clicar_adicionar_parte(driver, id_botao, texto_participacao, log=print, timeout=15):
    """
    Clica no botao 'Adicionar parte' (dropdown-toggle) do Polo Ativo
    (id='adicionar-poloativo') ou Passivo (id='adicionar-polopassivo') e
    escolhe o tipo de participacao no menu que abre (Polo Ativo: 'Herdeiro'/
    'Requerente'/'Advogado' - usamos sempre 'Requerente'; Polo Passivo: so
    'Requerido') - confirmado ao vivo em 2026-08-02. O menu e um <ul
    id='menu-adicionar-{poloativo|polopassivo}'> com <button aria-label=
    'Adicionar parte {participacao}'> dentro de cada <li>.
    """
    botao = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((By.ID, id_botao)))
    botao.click()
    time.sleep(0.8)

    id_menu = f"menu-{id_botao}"
    menu = WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, id_menu)))
    item = menu.find_element(By.XPATH, f".//button[contains(@aria-label, 'Adicionar parte {texto_participacao}')]")
    item.click()
    time.sleep(1)
    log(f"   OK: '{texto_participacao}' adicionado - formulario de dados aberto.")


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

    campo_cep = WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.ID, "cep")))
    campo_cep.click()
    campo_cep.send_keys(re.sub(r"\D", "", cep))
    campo_cep.send_keys(Keys.TAB)
    time.sleep(2)

    numero = (dados_endereco or {}).get("numero_endereco")
    if numero:
        try:
            campo_num = driver.find_element(By.ID, "inputNumeroLogradouro")
            campo_num.send_keys(str(numero))
        except Exception as e:
            log(f"   AVISO: nao consegui preencher o Numero pra {log_prefixo}: {_mensagem_curta_generica(e)}")

    log(f"   OK: endereco de {log_prefixo} preenchido a partir do CEP {cep}.")


def _mensagem_curta_generica(excecao):
    """Mesma logica de eproc_peticionar._mensagem_curta, duplicada aqui pra nao importar o modulo inteiro so por isso."""
    return str(excecao).split("Stacktrace:")[0].strip()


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

    NAO preenche Genero (Masc./Fem./Idoso) - sem dado confiavel na minuta
    pra decidir sozinho (nome proprio nao e garantia de genero) - fica
    pro advogado completar manualmente antes de protocolar (ver AVISO no
    log).
    """
    _clicar_adicionar_parte(driver, "adicionar-poloativo", "Requerente", log=log)

    from selenium.webdriver.common.keys import Keys

    campo_cpf = WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.ID, "campoCpf")))
    campo_cpf.click()
    campo_cpf.send_keys(re.sub(r"\D", "", dados["cpf_autor"]))
    campo_cpf.send_keys(Keys.TAB)
    time.sleep(2)
    log(f"   OK: CPF do autor preenchido - integracao automatica preencheu Nome/Estado civil/Nacionalidade/Profissao.")

    if not dados.get("rg_numero_autor"):
        raise RuntimeError(
            "PAROU: minuta nao trouxe RG do autor (dados['rg_numero_autor']) e o e-SAJ exige esse campo pra "
            "Pessoa Fisica - preencher RG/Orgao emissor manualmente antes de continuar."
        )
    driver.find_element(By.ID, "campoRg").send_keys(dados["rg_numero_autor"])
    if dados.get("rg_orgao_autor"):
        driver.find_element(By.ID, "campoOrgaoEmissor").send_keys(dados["rg_orgao_autor"])
    else:
        log("   AVISO: minuta trouxe numero do RG mas nao o orgao emissor - 'Órgão emissor' fica sem preencher.")
    log(f"   OK: RG do autor = '{dados['rg_numero_autor']}' {dados.get('rg_orgao_autor') or ''}.")

    _preencher_endereco_parte_esaj(
        driver,
        {"cep": dados.get("cep_autor"), "numero_endereco": dados.get("numero_endereco_autor")},
        log=log,
        log_prefixo="Autor",
    )

    log("   AVISO: Genero (Masc./Fem./Idoso) do autor NAO e preenchido automaticamente - completar manualmente antes de protocolar.")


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
    dados_reus = dados.get("dados_reus", {})
    for cnpj in dados.get("cnpjs_reus", []):
        dr = dados_reus.get(cnpj) or {}
        if not dr.get("razao_social") or not dr.get("cep"):
            log(f"   AVISO: reu {cnpj} sem razao_social/cep extraido da minuta - pulando, "
                "incluir manualmente (ver Polo Passivo).")
            continue

        _clicar_adicionar_parte(driver, "adicionar-polopassivo", "Requerido", log=log)

        labels_pj = [l for l in driver.find_elements(By.TAG_NAME, "label") if l.is_displayed() and l.text.strip() == "Jurídica"]
        if not labels_pj:
            log(f"   AVISO: nao achei o radio 'Jurídica' pro reu {cnpj} - pulando.")
            continue
        labels_pj[-1].click()
        time.sleep(0.8)

        campo_cnpj = WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.ID, "inputCnpj")))
        campo_cnpj.click()
        campo_cnpj.send_keys(re.sub(r"\D", "", cnpj))

        campo_razao = driver.find_element(By.ID, "inputRazaoSocial")
        campo_razao.send_keys(dr["razao_social"])

        _preencher_endereco_parte_esaj(
            driver,
            {"cep": dr.get("cep"), "numero_endereco": dr.get("numero_endereco")},
            log=log,
            log_prefixo=f"Reu {cnpj}",
        )
        log(f"   OK: reu {cnpj} ({dr['razao_social']}) preenchido.")


# ---------------------------------------------------------------------
# Protocolar (IRREVERSIVEL) - e-SAJ TJSP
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
    for texto_label in ("Sorteio", "Há pedido de justiça gratuita"):
        labels = [
            l for l in driver.find_elements(By.TAG_NAME, "label")
            if l.is_displayed() and l.text.strip() == texto_label
        ]
        if not labels:
            log(f"   AVISO: radio '{texto_label}' (Distribuição/Despesas Processuais) nao encontrado nesta tela.")
            continue
        labels[0].click()
        log(f"   OK: '{texto_label}' selecionado.")


def clicar_protocolar_esaj(driver, log=print, timeout=15):
    """
    Clica no botao 'Protocolar' (barra de acoes no rodape da Peticao
    Inicial) - o PRIMEIRO dos dois cliques que protocolam a peticao de
    verdade (ver confirmar_envio_peticao_esaj pro segundo). So achado por
    texto (nao foi confirmado nenhum id/class fixo pra esse botao
    especifico) - se o e-SAJ tiver mais de um botao com 'Protocolar' no
    texto na mesma tela, pega o primeiro clicavel.
    """
    botao = WebDriverWait(driver, timeout).until(
        EC.element_to_be_clickable((By.XPATH, "//button[contains(., 'Protocolar')]"))
    )
    log("Clicando em 'Protocolar' - INICIANDO O ENVIO DA PETICAO...")
    botao.click()


def confirmar_envio_peticao_esaj(driver, log=print, timeout=15):
    """
    Clica 'SIM' na caixinha de confirmacao 'Confirma o envio da petição?'
    (confirmado pelo usuario em 2026-08-02, class='btn btn-block
    confirm-button btn-success') que aparece depois de clicar 'Protocolar'
    (ver clicar_protocolar_esaj). ESSE CLIQUE E O PONTO SEM VOLTA - depois
    dele a peticao esta protocolada de verdade, nao ha como desfazer.
    """
    botao = WebDriverWait(driver, timeout).until(
        EC.element_to_be_clickable((By.CSS_SELECTOR, "button.confirm-button.btn-success"))
    )
    log("Clicando em 'SIM' - PETICAO SENDO PROTOCOLADA...")
    try:
        botao.click()
    except Exception as e:
        log(f"   Clique normal falhou ({_mensagem_curta_generica(e)}) - tentando clique via JavaScript.")
        driver.execute_script("arguments[0].click();", botao)

    time.sleep(2)
    log("=" * 70)
    log(f"PETICAO PROTOCOLADA. URL final: {driver.current_url}")
    log(f"Titulo da pagina: {driver.title}")
    log("=" * 70)


# ---------------------------------------------------------------------
# Tela 'Consulta de Peticoes' (.../petpg/peticoes/consulta) - e-SAJ TJSP
# ---------------------------------------------------------------------

URL_CONSULTA_PETICOES_ESAJ = "https://esaj.tjsp.jus.br/petpg/peticoes/consulta"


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
    Na tela 'Consulta de Petições' do e-SAJ (URL_CONSULTA_PETICOES_ESAJ),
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
        driver.get(URL_CONSULTA_PETICOES_ESAJ)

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
