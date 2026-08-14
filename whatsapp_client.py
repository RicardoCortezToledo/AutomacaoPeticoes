"""
API simples de envio de mensagens de texto via WhatsApp, usada para
notificar automaticamente um numero (bot) quando uma peticao e
protocolada com sucesso (ver eproc_peticionar.py,
notificar_protocolo_via_whatsapp).

Nao existe nenhuma API oficial do WhatsApp (Business API/token) configurada
neste projeto - por isso o envio usa Selenium contra o WhatsApp Web, mesma
tecnica ja usada pelo projeto irmao WebWhatsApp. Roda numa sessao/perfil de
Chrome DEDICADO (chrome_profile_whatsapp, porta de depuracao propria) -
NUNCA o mesmo perfil/porta usado pro e-SAJ/eproc (chrome_profile, porta
9222), que fica autenticado com o certificado digital do advogado.

Na primeira execucao, abre o WhatsApp Web e ESPERA (sem timeout curto) o
usuario escanear o QR code com o celular - depois disso a sessao fica
salva no perfil dedicado e as proximas chamadas nao pedem o QR code de novo.

IMPORTANTE: fluxo ainda NAO validado ao vivo (sem ambiente disponivel para
testar contra o WhatsApp Web real nesta sessao) - primeira execucao real
deve ser acompanhada pelo usuario.
"""
import os
import re
import socket
import subprocess
import sys
import time

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
PROFILE_DIR = os.path.join(BASE_DIR, "chrome_profile_whatsapp")
DEBUG_PORT = "9230"

XPATH_CAIXA_TEXTO = "//footer//div[@contenteditable='true'][@data-tab]"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] [WhatsApp] {msg}", flush=True)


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


def _porta_escutando(porta, timeout=1):
    """
    Checagem RAPIDA (so socket, sem Selenium) se ja tem algo escutando na
    porta de depuracao - conectar via webdriver.Chrome(options) numa porta
    sem NADA escutando pode demorar dezenas de segundos pra falhar (o
    chromedriver fica tentando o handshake HTTP ate estourar o timeout
    interno dele, bem maior que o necessario aqui) - confirmado ao vivo em
    2026-07-30: o botao 'Abrir WhatsApp' da GUI levou mais de 1 minuto pra
    abrir o Chrome por causa disso. Mesma tecnica ja usada em
    eproc_peticionar.conectar_aba_eproc.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", int(porta))) == 0


def _conectar_ou_abrir_whatsapp_web(log_fn):
    """
    Conecta num Chrome ja aberto com depuracao remota na porta dedicada do
    WhatsApp (DEBUG_PORT) ou abre um novo (perfil PROFILE_DIR, proprio -
    nunca o mesmo perfil do e-SAJ/eproc) direto em web.whatsapp.com.
    Retorna (driver, recem_aberto).
    """
    options = Options()
    options.add_experimental_option("debuggerAddress", f"127.0.0.1:{DEBUG_PORT}")

    if _porta_escutando(DEBUG_PORT):
        try:
            driver = webdriver.Chrome(options=options)
            log_fn("Conectado a um Chrome do WhatsApp Web ja aberto.")
            return driver, False
        except Exception:
            pass

    log_fn("Nenhum Chrome do WhatsApp Web ativo - abrindo um novo (perfil dedicado)...")
    subprocess.Popen([
        _localizar_chrome_exe(),
        f"--remote-debugging-port={DEBUG_PORT}",
        f"--user-data-dir={PROFILE_DIR}",
        "--disable-blink-features=AutomationControlled",
        "https://web.whatsapp.com/",
    ])

    # Poll rapido (em vez de um sleep fixo) ate a porta de depuracao do
    # Chrome recem-aberto responder - evita tanto esperar mais do que o
    # necessario quanto tentar attachar cedo demais.
    fim = time.time() + 20
    while time.time() < fim and not _porta_escutando(DEBUG_PORT, timeout=0.5):
        time.sleep(0.3)

    driver = webdriver.Chrome(options=options)
    return driver, True


def _garantir_logado(driver, recem_aberto, log_fn):
    """
    Confirma que o WhatsApp Web ja esta logado (painel de conversas
    presente). Se acabou de abrir e ainda nao tem sessao salva no perfil
    dedicado, ESPERA (ate 5 min) o usuario escanear o QR code manualmente.
    """
    try:
        WebDriverWait(driver, 5).until(
            EC.presence_of_element_located((By.ID, "side"))
        )
        return
    except Exception:
        pass

    if recem_aberto:
        log_fn("=" * 70)
        log_fn("AGUARDANDO LOGIN: escaneie o QR code do WhatsApp Web com o celular")
        log_fn("(WhatsApp > Configuracoes > Aparelhos conectados > Conectar aparelho).")
        log_fn("So precisa ser feito uma vez - a sessao fica salva no perfil dedicado.")
        log_fn("=" * 70)

    WebDriverWait(driver, 300).until(
        EC.presence_of_element_located((By.ID, "side"))
    )
    log_fn("OK: WhatsApp Web logado.")


def abrir_e_aguardar_login(log_fn=log):
    """
    Abre (ou conecta n)o Chrome dedicado do WhatsApp Web e espera o login
    ficar pronto (QR code, se for a primeira vez) - usado pelo botao
    'Abrir WhatsApp' da GUI (AutomacaoPeticoesGoogleDrive.py) pra deixar a
    sessao logada com antecedencia, antes de qualquer notificacao de
    protocolo precisar ser enviada (ver enviar_whatsapp). Retorna o driver
    conectado.
    """
    driver, recem_aberto = _conectar_ou_abrir_whatsapp_web(log_fn)
    _garantir_logado(driver, recem_aberto, log_fn)
    return driver


def _copiar_para_area_transferencia(texto):
    """
    Copia 'texto' para a area de transferencia do Windows (mesma tecnica do
    projeto WebWhatsApp) - digitar direto com send_keys quebra acentos
    (ç, ã, é, ú) no meio de palavras; colar via Ctrl+V e atomico.
    """
    import tkinter as tk

    r = tk.Tk()
    r.withdraw()
    r.clipboard_clear()
    r.clipboard_append(texto)
    r.update()
    r.destroy()


def enviar_whatsapp(numero, mensagem, log_fn=log):
    """
    Envia 'mensagem' (pode ter varias linhas) para o numero de WhatsApp
    'numero' (aceita com ou sem formatacao, ex.: '+55 11 97852-2651' ou
    '5511978522651'). Abre a conversa direto via deep-link do WhatsApp Web
    (web.whatsapp.com/send?phone=...), sem precisar buscar pelo nome/
    numero na lista de conversas. NUNCA levanta excecao silenciosamente
    sem logar - quem chamar decide se trata a falha como fatal ou nao.
    """
    numero_limpo = re.sub(r"\D", "", numero)
    if not numero_limpo.startswith("55"):
        numero_limpo = f"55{numero_limpo}"

    driver, recem_aberto = _conectar_ou_abrir_whatsapp_web(log_fn)
    _garantir_logado(driver, recem_aberto, log_fn)

    url_chat = f"https://web.whatsapp.com/send/?phone={numero_limpo}&type=phone_number&app_absent=0"
    driver.get(url_chat)

    # Numeros fora dos contatos salvos as vezes mostram um botao
    # intermediario ("Continuar para o Chat") antes de abrir a conversa -
    # nao confirmado ao vivo se aparece pra este numero especifico, mas o
    # clique e inofensivo se o botao nao existir (so passa direto pro
    # except).
    try:
        botao_continuar = WebDriverWait(driver, 6).until(
            EC.element_to_be_clickable((
                By.XPATH,
                "//a[contains(@href,'send') and contains(., 'Continuar')] | //button[contains(., 'Continuar')]",
            ))
        )
        botao_continuar.click()
        log_fn("Botao intermediario 'Continuar para o Chat' clicado.")
    except Exception:
        pass

    caixa_texto = WebDriverWait(driver, 30).until(
        EC.presence_of_element_located((By.XPATH, XPATH_CAIXA_TEXTO))
    )
    # Clique nativo pode ser interceptado por overlays transitorios do
    # proprio WhatsApp Web (ex.: popup de sugestao de emoji, confirmado ao
    # vivo em 2026-08-01 - ElementClickInterceptedException com um <div
    # aria-owns="emoji-suggestion"> recebendo o clique) - clique via JS
    # ignora qualquer sobreposicao visual, mesma tecnica ja usada em outros
    # pontos do projeto (eproc_peticionar.py/tj_browser.py).
    try:
        caixa_texto.click()
    except Exception as e:
        log_fn(f"Clique normal na caixa de texto falhou ({e.__class__.__name__}) - tentando via JavaScript.")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'}); arguments[0].click();", caixa_texto)

    _copiar_para_area_transferencia(mensagem)
    caixa_texto.send_keys(Keys.CONTROL, "v")
    time.sleep(0.5)
    caixa_texto.send_keys(Keys.ENTER)

    # BUG REAL confirmado ao vivo 2026-08-14 (notificacao do cliente Adriano
    # Farias Souza Cavalcante, PJe-TJDFT): esta funcao SEMPRE reportava
    # sucesso so por ter conseguido colar+Enter, sem NUNCA confirmar que a
    # mensagem realmente apareceu enviada na conversa certa - a mensagem do
    # Adriano simplesmente sumiu (nao apareceu nem no chat certo nem em
    # nenhum outro chat aberto), e o robo reportou "OK" mesmo assim. Agora
    # confirma de verdade: relê a ULTIMA bolha de mensagem ENVIADA (mesmo
    # chat, atributo 'tail-out' do WhatsApp Web) e verifica que o texto bate
    # com o comeco da mensagem que mandamos - se nao aparecer em ate 10s,
    # levanta excecao (aciona o retry/fallback pro Telegram em vez de
    # mentir sucesso).
    primeira_linha = (mensagem.splitlines() or [mensagem])[0].strip()
    try:
        WebDriverWait(driver, 10).until(
            lambda d: _ultima_mensagem_enviada_contem(d, primeira_linha)
        )
    except Exception:
        raise RuntimeError(
            f"a mensagem foi colada e Enter foi pressionado, mas ela NAO apareceu como enviada "
            f"na conversa em ate 10s (comeco esperado: '{primeira_linha}') - envio nao confirmado."
        )

    log_fn(f"Mensagem enviada e CONFIRMADA na conversa para {numero} via WhatsApp Web.")


def _ultima_mensagem_enviada_contem(driver, trecho_esperado):
    """True se a ultima bolha de mensagem ENVIADA (nao recebida) visivel na conversa atual contiver 'trecho_esperado'."""
    containers = driver.find_elements(By.CSS_SELECTOR, '[data-testid="msg-container"]')
    for container in reversed(containers):
        if container.find_elements(By.CSS_SELECTOR, '[data-testid="tail-out"]'):
            return trecho_esperado in container.text
        if container.find_elements(By.CSS_SELECTOR, '[data-testid="tail-in"]'):
            return False  # bolha mais recente e uma mensagem RECEBIDA - a nossa nao apareceu ainda
    return False


def _mensagem_curta(excecao):
    """Corta o Stacktrace nativo do chromedriver da mensagem de erro - mesma logica de eproc_peticionar._mensagem_curta, duplicada aqui pra nao criar dependencia cruzada entre os modulos."""
    return str(excecao).split("Stacktrace:")[0].strip()


def enviar_whatsapp_com_retentativas(numero, mensagem, log_fn=log, tentativas=3):
    """
    Mesma coisa que enviar_whatsapp, mas NUNCA desiste na primeira falha -
    pedido explicito do usuario em 2026-08-01 depois de uma notificacao de
    protocolo real ter falhado (ElementClickInterceptedException) sem
    nenhuma tentativa de recuperacao: essa mensagem aciona outro robo do
    outro lado do fluxo, entao uma falha silenciosa aqui e inaceitavel.

    Tenta ate 'tentativas' vezes - a CADA nova tentativa (menos a
    primeira), abre uma ABA NOVA antes de tentar de novo (pedido explicito
    do usuario: "abra outra aba, dê um jeito de mandar pelo zap tb"), pra
    dar uma chance de recomecar do zero se a aba anterior ficou num estado
    ruim (ex.: overlay preso, chat carregado pela metade). Loga cada
    tentativa que falhar. Retorna True se alguma tentativa deu certo,
    False se todas as 'tentativas' falharem (quem chama decide o fallback,
    ver eproc_peticionar.notificar_protocolo_via_whatsapp).
    """
    driver = None
    for tentativa in range(1, tentativas + 1):
        try:
            if tentativa > 1:
                if driver is not None:
                    try:
                        driver.switch_to.new_window("tab")
                    except Exception:
                        driver = None  # driver antigo pode ter morrido - forca reconectar do zero
                log_fn(f"Tentativa {tentativa}/{tentativas} de envio via WhatsApp (aba nova)...")
            enviar_whatsapp(numero, mensagem, log_fn=log_fn)
            return True
        except Exception as e:
            log_fn(f"AVISO: tentativa {tentativa}/{tentativas} de envio via WhatsApp falhou: {_mensagem_curta(e)}")
            if driver is None:
                driver, _ = _conectar_ou_abrir_whatsapp_web(log_fn)

    log_fn(f"AVISO: todas as {tentativas} tentativas de envio via WhatsApp falharam.")
    return False
