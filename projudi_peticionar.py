"""Automacao state-aware do cadastro de acao no Projudi.

Mapeado ao vivo no Projudi/TJPR em 05/08/2026. A funcao publica nunca
presume que a tela permaneceu no passo anterior: antes de cada acao entra
novamente nos frames e classifica o conteudo atual. Identidades de partes
sao travadas pelo CPF/CNPJ exato; posicao de linha ou ordem de resultados
nunca e usada como identidade.

Passos 5 a 9 mapeados e validados ao vivo em 2026-08-06 (protocolo real do
cliente Rafaele Cristina Rodrigues Piloto, numero 181160656320260806222715)
- ver 'continuar_ate_protocolo', ligada ao orquestrador no mesmo dia
(pedido explicito do usuario): Projudi agora protocola sozinho ate o fim,
igual ao e-SAJ. Continua parando pro PIN nativo do token na assinatura de
documentos (etapa 8) - o usuario precisa estar por perto nesse ponto de
qualquer forma.
"""
import os
import re
import time
import unicodedata

import configuracoes
import controle_execucao
import login_tribunal
import telegram_alertas
import verificar_minuta
import whatsapp_client
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    InvalidElementStateException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait


# Mapeamento fixo confirmado pelo usuario em 2026-08-06 (cliente Rafaele
# Cristina Rodrigues Piloto, mapeamento ao vivo da etapa 8 "Juntada de
# Documentos"): o Projudi tenta classificar automaticamente o "Tipo do
# Arquivo" pelo nome do arquivo (bate direto pra Procuração, Comprovante de
# Residência, Declaração de Hipossuficiência, Laudo Médico Oficial e Petição
# Inicial), mas a lista fixa do Projudi e MUITO mais curta que a do e-SAJ
# (30 opcoes) e nao tem categoria propria pra "Documentos Pessoais",
# "Extratos Bancarios"/"Autorizacao de Quebra de Sigilo Bancario" nem
# "Prints das Plataformas" - essas foram decididas manualmente com o usuario
# e ficam fixas pra qualquer cliente/tribunal Projudi, igual a
# CLASSIFICACAO_DOCUMENTOS_ESAJ em tj_browser.py. ORDEM IMPORTA (primeira
# substring que bater vence).
CLASSIFICACAO_DOCUMENTOS_PROJUDI = [
    ("PROCURACAO", "Procuração"),
    ("AUTORIZACAO DE QUEBRA DE SIGILO BANCARIO", "Comprovante de Pagamento"),
    ("EXTRATOS BANCARIOS", "Comprovante de Pagamento"),
    ("COMPROVANTE DE RESIDENCIA", "Comprovante de Residência"),
    ("DECLARACAO DE HIPOSSUFICIENCIA", "Declaração de Hipossuficiência"),
    ("DOCUMENTOS PESSOAIS", "CPF"),
    ("DOCUMENTO PESSOAL", "CPF"),
    ("LAUDO MEDICO", "Laudo Médico Oficial"),
    ("PRINTS DAS PLATAFORMAS", "Outros"),
    ("MINUTA", "Petição Inicial"),
]

# So usado quando o tipo escolhido acima for "Outros": preenche o campo
# "Outros (Descrição)" que o Projudi exige nesse caso (ver spanDescricaoN,
# habilitado via AJAX quando o select muda pra Outros).
DESCRICAO_OUTROS_PROJUDI = [
    ("PRINTS DAS PLATAFORMAS", "Prints das Plataformas"),
]

# Projudi-TJAM (diferente do TJPR, mapeado ao vivo em 2026-08-14): a barra de
# menu superior (biblioteca DHTML "stm31.js") escreve os rotulos com &nbsp;
# no lugar do espaco normal (ex.: "Ações&nbsp;1º&nbsp;Grau"), entao
# normalize-space() do XPath (que so entende espaco/tab/quebra de linha ASCII,
# NAO nbsp) nunca casava com o texto literal "Ações 1" usado nos XPaths
# abaixo - o menu era encontrado por Python (.text normaliza nbsp sozinho),
# mas nunca pelo XPath. `_xnorm` troca qualquer nbsp por espaco comum ANTES
# do normalize-space, então funciona tanto no TJPR (sem nbsp) quanto no TJAM.
_NBSP = " "


def _xnorm(expressao="."):
    return f"normalize-space(translate({expressao}, '{_NBSP}', ' '))"


TENTATIVAS = 3
# O Projudi faz varias navegacoes completas dentro do mesmo iframe. Em
# producao, a passagem Confirmacao da Parte -> Enderecos ja levou pouco
# mais de 25 s. Esperar 45 s evita declarar erro enquanto o servidor ainda
# esta respondendo; cada espera continua condicionada ao estado da tela.
TIMEOUT = 45

# A PRIMEIRA vez que QUALQUER dialogo flutuante (div.dialog iframe) abre
# numa sessao de navegador e visivelmente mais lenta (JS/CSS/AJAX ainda sem
# cache) do que as demais - confirmado ao vivo em 2026-08-06 em DOIS
# dialogos diferentes: 'Endereco -' (_entrar_dialogo_com_elemento) e,
# depois, o popup de busca 'Selecao de Parte' (_entrar_dialogo) - o
# PRIMEIRO dialogo de qualquer tipo aberto na sessao inteira (autor da
# Rafaele, antes mesmo de qualquer endereco) travou os 45s inteiros do
# MESMO jeito, so que numa funcao que ainda nao tinha a folga. Por isso a
# flag e generica (qualquer dialogo, nao so endereco) - com uma folga curta
# (1.5s) antes de procurar o iframe, a partir da 2a abertura o Projudi
# respondia rapido, mas a 1a abertura da sessao continuava estourando os
# 45s (precisava 'Tentar Novamente'). Flag global (nao por driver/sessao:
# cada execucao do programa abre um Chrome/Edge novo, entao "processo novo"
# e "sessao de navegador nova" coincidem aqui).
_PRIMEIRA_ABERTURA_DIALOGO = True


class ProjudiParou(RuntimeError):
    """Interrompe o cliente atual sem abrir nem alterar o seguinte."""


def _sem_acento(valor):
    return "".join(
        c for c in unicodedata.normalize("NFKD", str(valor or ""))
        if not unicodedata.combining(c)
    )


def _normalizar(valor):
    return re.sub(r"\s+", " ", _sem_acento(valor).upper()).strip()


def _digitos(valor):
    return re.sub(r"\D", "", str(valor or ""))


def _log(log, mensagem, nivel=None):
    try:
        log(mensagem, nivel) if nivel else log(mensagem)
    except TypeError:
        log(mensagem)


def entrar_conteudo(driver):
    """Entra em mainFrame/userMainFrame e retorna o driver nesse contexto."""
    driver.switch_to.default_content()
    espera = WebDriverWait(driver, TIMEOUT)
    espera.until(EC.frame_to_be_available_and_switch_to_it((By.ID, "mainFrame")))
    espera.until(EC.frame_to_be_available_and_switch_to_it((By.NAME, "userMainFrame")))
    return driver


def _autenticado(driver):
    """Consulta rápida, sem o timeout longo de ``entrar_conteudo``."""
    try:
        driver.switch_to.default_content()
        principais = driver.find_elements(By.ID, "mainFrame")
        if not principais:
            return False
        driver.switch_to.frame(principais[0])
        usuarios = driver.find_elements(By.NAME, "userMainFrame")
        if not usuarios:
            return False
        driver.switch_to.frame(usuarios[0])
        corpo = _normalizar(driver.find_element(By.TAG_NAME, "body").text)
        return bool(
            driver.find_elements(By.CSS_SELECTOR, ".currentStep")
            or "MESA DO(A) ADVOGADO" in corpo
            or "MESA DO ADVOGADO" in corpo
            or "CADASTRO DE PROCESSO" in corpo
        )
    except Exception:
        return False
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass


def _entrar_contexto(driver, caminho):
    driver.switch_to.default_content()
    for by, seletor in caminho:
        frame = driver.find_element(by, seletor)
        driver.switch_to.frame(frame)


def _localizar_visivel_nos_contextos(driver, by, seletor):
    """Procura na raiz, topFrame, mainFrame e userMainFrame atual."""
    contextos = [
        [],
        [(By.ID, "topFrame")],
        [(By.ID, "mainFrame")],
        [(By.ID, "mainFrame"), (By.NAME, "userMainFrame")],
    ]
    for caminho in contextos:
        try:
            _entrar_contexto(driver, caminho)
            elemento = next(
                (e for e in driver.find_elements(by, seletor) if e.is_displayed() and e.is_enabled()),
                None,
            )
            if elemento is not None:
                return elemento
        except Exception:
            continue
    driver.switch_to.default_content()
    return None


def entrar_por_certificado_e_aguardar(driver, log=print, intervalo=4):
    """
    Clica Certificado Digital e espera indefinidamente o login humano
    (selecao do certificado na lista nativa + PIN + assinador).

    A selecao automatica do certificado (pin_certificado.selecionar_certificado_nativo)
    e o watcher de PIN foram tentados aqui em 2026-08-06 e depois REMOVIDOS
    a pedido explicito do usuario: o dialogo nativo de selecao e, na
    pratica, a PRIMEIRA coisa da sessao a aparecer, e sofre do mesmo
    "carregamento frio" que afeta os dialogos internos do Projudi (ver
    _PRIMEIRA_ABERTURA_DIALOGO) - um teste ao vivo deu timeout com 15s de
    folga sem achar o dialogo a tempo, caindo no fallback manual mesmo
    assim. Preferencia confirmada: manter 100% manual aqui (selecionar
    certificado + digitar PIN) em vez de arriscar mais tempo perdido
    tentando acertar o timing - as funcoes ainda existem em
    pin_certificado.py se algum dia fizer sentido retomar isso.
    """
    if _autenticado(driver):
        _log(log, "  OK: sessao do Projudi ja estava autenticada.")
        return True

    clicado = False
    ultimo_erro = None
    xpath_certificado = (
        "//span[contains(concat(' ',normalize-space(@class),' '),' tipoAcesso ') "
        "and normalize-space(.)='Certificado Digital']"
    )
    for tentativa in range(1, TENTATIVAS + 1):
        limite = time.time() + 7
        while time.time() < limite and not clicado:
            alvo = _localizar_visivel_nos_contextos(driver, By.XPATH, xpath_certificado)
            if alvo is None:
                time.sleep(0.4)
                continue
            try:
                acionador = alvo.find_element(By.XPATH, "ancestor::*[@onclick][1]")
                driver.execute_script("arguments[0].click();", acionador)
            except Exception as exc:
                ultimo_erro = exc
                try:
                    driver.execute_script(
                        "const a=arguments[0].closest('a,button,[onclick]'); (a||arguments[0]).click();",
                        alvo,
                    )
                except Exception as fallback_exc:
                    ultimo_erro = fallback_exc
                    time.sleep(0.4)
                    continue
            clicado = True
            _log(log, "  OK: Projudi > 'Certificado Digital' clicado; aguardando token/PIN/assinador.")
            break
        if not clicado:
            _log(
                log,
                f"  AVISO: card exato 'Certificado Digital' nao localizado no Projudi "
                f"(tentativa {tentativa}/{TENTATIVAS}); relendo todos os frames.",
                "WARNING",
            )
    if not clicado:
        raise ProjudiParou(
            "link 'Certificado Digital' nao foi encontrado na pagina publica do Projudi "
            f"apos {TENTATIVAS} tentativas: {ultimo_erro or ''}"
        )

    inicio = time.time()
    proximo_aviso = 0
    while not _autenticado(driver):
        controle_execucao.verificar_pausa()
        decorrido = int(time.time() - inicio)
        if decorrido >= proximo_aviso:
            _log(log, "  Aguardando usuario concluir Token, PIN e Assinador do Projudi...", "WARNING")
            proximo_aviso = decorrido + intervalo
        time.sleep(0.75)
    _log(log, f"  OK: login do Projudi autenticado apos {int(time.time() - inicio)}s; Mesa do Advogado detectada.")
    return True


def entrar_por_cpf_senha_e_aguardar(driver, login_cpf, senha, log=print, tentativas=TENTATIVAS):
    """
    Login direto por CPF/CNPJ+senha na pagina publica do Projudi.

    Mapeado ao vivo no TJAM em 2026-08-14: diferente do TJPR/TJGO (onde o
    advogado clica um card "Certificado Digital" e o resto acontece fora do
    Selenium - ver entrar_por_certificado_e_aguardar), o TJAM aceita entrar
    direto com login/senha no formulario publico (campos #login e #senha,
    botao #btEntrar) - NAO exige nem oferece certificado digital pra
    peticao inicial. Retry automatico (3x por padrao do projeto - ver
    memoria 'Retry Minimo 3x'): a 1a tentativa automatizada travou ao vivo
    com "Usuario ou senha invalidos!" mesmo com credenciais corretas
    (confirmadas por reenvio manual do usuario logo em seguida) - suspeita
    de deteccao de digitacao rapida demais pelo WAF do TJAM (script
    "/TSPD/?type=18" presente na pagina, tipico de Imperva/Akamai
    bot-detection); por isso digita char a char com pequena folga em vez de
    send_keys de uma vez so.
    """
    if _autenticado(driver):
        _log(log, "  OK: sessao do Projudi ja estava autenticada.")
        return True

    ultimo_erro = None
    for tentativa in range(1, tentativas + 1):
        try:
            driver.switch_to.default_content()
            campo_login = WebDriverWait(driver, TIMEOUT).until(
                EC.presence_of_element_located((By.ID, "login"))
            )
            campo_senha = driver.find_element(By.ID, "senha")
            campo_login.clear()
            for ch in login_cpf:
                campo_login.send_keys(ch)
                time.sleep(0.05)
            campo_senha.clear()
            for ch in senha:
                campo_senha.send_keys(ch)
                time.sleep(0.05)
            time.sleep(0.3)
            driver.find_element(By.ID, "btEntrar").click()
            WebDriverWait(driver, TIMEOUT).until(
                lambda d: _autenticado(d) or "INVALID" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
                or "INVALIDOS" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
            )
            if _autenticado(driver):
                _log(log, f"  OK: login do Projudi (CPF/senha) autenticado na tentativa {tentativa}/{tentativas}.")
                return True
            _log(log, f"  AVISO: Projudi rejeitou login/senha (tentativa {tentativa}/{tentativas}); tentando de novo.", "WARNING")
        except (TimeoutException, StaleElementReferenceException) as exc:
            ultimo_erro = exc
            _log(log, f"  AVISO: login do Projudi nao respondeu (tentativa {tentativa}/{tentativas}): {exc}", "WARNING")
        driver.get(driver.current_url)
        time.sleep(1)
    raise ProjudiParou(
        f"login por CPF/senha no Projudi falhou apos {tentativas} tentativas: {ultimo_erro or 'credenciais rejeitadas'}"
    )


def entrar_no_projudi(driver, uf, log=print):
    """
    Ponto unico de entrada pro login do Projudi: usa CPF/senha quando ha um
    login cadastrado em credentials/logins_tribunais.json pra essa UF (ver
    login_tribunal.obter_login), senao cai no fluxo padrao de certificado
    digital (entrar_por_certificado_e_aguardar - TJPR, TJGO e demais).
    """
    login = login_tribunal.obter_login(uf, "Projudi") if uf else None
    if login:
        return entrar_por_cpf_senha_e_aguardar(driver, login["cpf"], login["senha"], log)
    return entrar_por_certificado_e_aguardar(driver, log)


def _url_interna(driver):
    try:
        return driver.execute_script("return location.href") or ""
    except Exception:
        return ""


def _detectar_dialogo_aberto(driver):
    """Classifica a DIV modal visivel sem deixar o Selenium dentro dela."""
    etapa = None
    for frame in reversed(driver.find_elements(By.CSS_SELECTOR, "div.dialog iframe")):
        try:
            if not frame.is_displayed():
                continue
            driver.switch_to.frame(frame)
            corpo = _normalizar(driver.find_element(By.TAG_NAME, "body").text)
            if _elementos_por_id_ou_nome(driver, "enderecoForm.filtroCep"):
                etapa = "cadastro_endereco"
            elif "ENDERECOS" in corpo:
                etapa = "selecao_endereco"
            elif "SELECAO DE PARTE" in corpo or driver.find_elements(By.ID, "filtroCpfCnpj"):
                etapa = "selecao_parte"
            driver.switch_to.parent_frame()
            if etapa:
                return etapa
        except (StaleElementReferenceException, TimeoutException):
            try:
                driver.switch_to.parent_frame()
            except Exception:
                pass
    return None


def detectar_etapa(driver):
    """Classifica a tela que existe agora, sem executar nenhuma acao."""
    try:
        entrar_conteudo(driver)
    except Exception:
        return "fora_conteudo"

    # A DIV pertence ao conteudo da etapa, mas tem seu proprio iframe. Ela
    # prevalece sobre a etapa exibida atras: foi assim que o formulario de
    # endereco aberto automaticamente era confundido com Cadastro de Parte.
    dialogo = _detectar_dialogo_aberto(driver)
    if dialogo:
        return dialogo

    atuais = driver.find_elements(By.CSS_SELECTOR, ".currentStep")
    atual = _normalizar(atuais[0].text) if atuais else ""
    # O TJPR numera "2 - Tramitação do Processo" como etapa propria; o TJAM
    # (mapeado ao vivo em 2026-08-14) NAO TEM essa etapa - o wizard la tem 8
    # passos, nao 9, e cada numero a partir do 2 fica deslocado em -1 em
    # relacao ao TJPR. Por isso a classificacao ignora o numero da etapa
    # (so usa o ROTULO em texto) - funciona nos dois tribunais sem
    # depender de qual numero cada um usa.
    atual_sem_numero = re.sub(r"^\d+\s*-\s*", "", atual)
    corpo = _normalizar(driver.find_element(By.TAG_NAME, "body").text)
    url = _url_interna(driver).lower()

    if "CADASTRO DE PARTE" in atual:
        return "cadastro_parte"
    if atual_sem_numero.startswith("INFORMACOES INICIAIS"):
        return "informacoes_iniciais"
    if atual_sem_numero.startswith("TRAMITACAO DO PROCESSO"):
        return "tramitacao"
    if atual_sem_numero.startswith("INFORMACOES PROCESSUAIS"):
        return "informacoes_processuais"
    if atual_sem_numero.startswith("PARTES DO PROCESSO"):
        return "partes"
    if atual_sem_numero.startswith("REPRESENTANTES"):
        return "representantes"
    if atual_sem_numero.startswith("ADVOGADOS"):
        return "advogados"
    if atual_sem_numero.startswith("INFORMACOES ADICIONAIS"):
        return "informacoes_adicionais"
    if atual_sem_numero.startswith("JUNTADA DE DOCUMENTOS"):
        return "documentos"
    if atual_sem_numero.startswith("CARACTERISTICAS DO PROCESSO"):
        return "caracteristicas"
    if (
        "MESA DO(A) ADVOGADO" in corpo
        or "MESA DO ADVOGADO" in corpo
        or "mesaadvogado" in url
        or ("ACOES 1" in corpo and "CADASTRAR NOVA ACAO" in corpo)
    ):
        return "painel"
    if "CADASTRO DE PROCESSO" in corpo or "AUTUACAOPROCESSO" in url:
        return "wizard_desconhecido"
    return "desconhecida"


def _esperar_etapa(driver, esperada, timeout=TIMEOUT):
    WebDriverWait(driver, timeout).until(lambda d: detectar_etapa(d) == esperada)
    entrar_conteudo(driver)


def _clicar(driver, by, seletor, descricao, log=print, tentativas=TENTATIVAS):
    ultimo = None
    for tentativa in range(1, tentativas + 1):
        try:
            elemento = WebDriverWait(driver, TIMEOUT).until(
                EC.element_to_be_clickable((by, seletor))
            )
            driver.execute_script(
                "arguments[0].scrollIntoView({block:'center', inline:'nearest'});", elemento
            )
            time.sleep(0.35)
            elemento.click()
            return
        except (ElementClickInterceptedException, StaleElementReferenceException, TimeoutException) as exc:
            ultimo = exc
            _log(log, f"  AVISO: {descricao} nao respondeu (tentativa {tentativa}/{tentativas}); relendo a tela.")
            time.sleep(tentativa)
    raise ProjudiParou(f"nao consegui {descricao} apos {tentativas} tentativas: {ultimo}")


def abrir_nova_acao(driver, log=print):
    etapa = detectar_etapa(driver)
    _log(log, f"  PROJUDI: tela observada antes da acao: {etapa} ({_url_interna(driver)}).")
    if etapa != "painel":
        return etapa
    menu = _localizar_visivel_nos_contextos(
        driver,
        By.XPATH,
        f"//*[self::a or self::span][contains({_xnorm()},'Ações 1') and contains({_xnorm()},'Grau')]",
    )
    if menu is None:
        raise ProjudiParou("menu 'Acoes 1o Grau' nao encontrado na Mesa do Advogado")
    try:
        menu.click()
    except Exception:
        driver.execute_script(
            "const a=arguments[0].closest('a,button,[onclick]'); (a||arguments[0]).click();",
            menu,
        )

    submenu = WebDriverWait(driver, TIMEOUT).until(
        lambda d: _localizar_visivel_nos_contextos(
            d,
            By.XPATH,
            f"//*[self::a or self::span][{_xnorm()}='Cadastrar Nova Ação' "
            f"or {_xnorm()}='Cadastrar Nova Acao' or {_xnorm()}='Novo Processo']",
        )
    )
    try:
        submenu.click()
    except Exception:
        driver.execute_script(
            "const a=arguments[0].closest('a,button,[onclick]'); (a||arguments[0]).click();",
            submenu,
        )
    _esperar_etapa(driver, "informacoes_iniciais")
    _log(log, "  OK: Projudi abriu o Cadastro de Processo no passo 1.")
    return "informacoes_iniciais"


def _radio_por_name_valor(driver, name, valor):
    """
    Localiza um <input type=radio> por name+value em vez de id.

    Padrao confirmado ao vivo no TJAM em 2026-08-14 (etapas 1 e 2 do
    wizard): so o radio "Sim" ganha um id proprio (ex.:
    "flagProcessoDependente", "flagProcessoExecucao") - o radio "Não"
    correspondente existe no DOM SEM NENHUM id, so com o mesmo name. O TJPR
    tem id nos dois ("...Nao"), mas buscar por name+value funciona nos dois
    tribunais.
    """
    return driver.find_element(By.XPATH, f"//input[@name='{name}' and @value='{valor}']")


def _selecionar_texto_exato(select_el, texto, descricao):
    alvo = _normalizar(texto)
    opcoes = [o for o in Select(select_el).options if _normalizar(o.text) == alvo]
    if len(opcoes) != 1:
        vistos = [o.text.strip() for o in Select(select_el).options]
        raise ProjudiParou(f"{descricao} '{texto}' nao e opcao exata e unica: {vistos[:30]}")
    Select(select_el).select_by_value(opcoes[0].get_attribute("value"))
    return opcoes[0].text.strip()


def preencher_informacoes_iniciais(driver, dados, log=print):
    if detectar_etapa(driver) != "informacoes_iniciais":
        return False
    entrar_conteudo(driver)
    nao = _radio_por_name_valor(driver, "flagProcessoDependente", "false")
    if not nao.is_selected():
        nao.click()
    cidade = dados.get("cidade")
    if not cidade:
        raise ProjudiParou("cidade da autora ausente na minuta")
    escolhido = _selecionar_texto_exato(driver.find_element(By.ID, "codComarca"), cidade, "Comarca")
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: len(Select(d.find_element(By.ID, "codAreaDeVaras")).options) > 1
    )
    # "Vara Cível de {cidade}" (singular) e o padrao confirmado no TJPR, mas
    # o TJAM (mapeado ao vivo em 2026-08-14, comarca de Manaus) usa o PLURAL
    # "Varas Cíveis de {cidade}" - capitais com mais de uma vara civel
    # parecem usar plural, comarcas menores usam singular. Tenta singular
    # primeiro (compatibilidade com o que ja esta validado no TJPR) e cai
    # pro plural so se o singular nao existir.
    try:
        area = _selecionar_texto_exato(
            driver.find_element(By.ID, "codAreaDeVaras"), f"Vara Cível de {cidade}", "Competencia"
        )
    except ProjudiParou:
        area = _selecionar_texto_exato(
            driver.find_element(By.ID, "codAreaDeVaras"), f"Varas Cíveis de {cidade}", "Competencia"
        )
    if "FAMILIA" in _normalizar(area):
        raise ProjudiParou(f"TRAVA DE SEGURANCA: competencia de Familia rejeitada: {area}")
    _log(log, f"  OK: Comarca='{escolhido}', competencia='{area}'.")
    driver.find_element(By.ID, "nextButton").click()
    # O TJPR tem uma etapa "2 - Tramitação do Processo" (Juízo 100% Digital)
    # entre Informações Iniciais e Informações Processuais; o TJAM (mapeado
    # ao vivo em 2026-08-14) NAO tem essa etapa - o wizard vai direto pra
    # Informações Processuais. Espera por qualquer uma das duas (quem chama,
    # preencher_ate_final_da_etapa_4, ja trata "informacoes_processuais"
    # como etapa valida e so chama preencher_tramitacao se ela realmente
    # aparecer).
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: detectar_etapa(d) in ("tramitacao", "informacoes_processuais")
    )
    entrar_conteudo(driver)
    return True


def preencher_tramitacao(driver, telefone_autor=None, log=print):
    if detectar_etapa(driver) != "tramitacao":
        return False
    entrar_conteudo(driver)
    if telefone_autor:
        alvo = driver.find_element(By.ID, "cemPorcentoDigitalSim")
    else:
        alvo = driver.find_element(By.ID, "cemPorcentoDigitalNao")
    if not alvo.is_selected():
        alvo.click()
    if not telefone_autor:
        motivo = driver.find_element(By.ID, "motivoNegacaoCemPorcentoDigital")
        motivo.clear()
        motivo.send_keys("Parte autora não possui telefone informado nos documentos fornecidos.")
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "informacoes_processuais")
    _log(log, f"  OK: Juizo 100% Digital={'Sim' if telefone_autor else 'Nao (telefone nao informado)' }.")
    return True


def _autocomplete(driver, campo_id, oculto_id, texto, texto_exato, log=print):
    campo = driver.find_element(By.ID, campo_id)
    campo.clear()
    campo.send_keys(texto)
    alvo = _normalizar(texto_exato)
    sugestoes = WebDriverWait(driver, TIMEOUT).until(
        lambda d: [e for e in d.find_elements(By.CSS_SELECTOR, "li") if e.is_displayed() and _normalizar(e.text) == alvo]
    )
    if len(sugestoes) != 1:
        raise ProjudiParou(f"autocomplete '{texto_exato}' nao retornou opcao exata e unica")
    sugestoes[0].click()
    WebDriverWait(driver, TIMEOUT).until(lambda d: _digitos(d.find_element(By.ID, oculto_id).get_attribute("value")))
    valor = driver.find_element(By.ID, oculto_id).get_attribute("value")
    _log(log, f"  OK: '{texto_exato}' selecionado (codigo {valor}).")
    return valor


def preencher_informacoes_processuais(driver, log=print):
    if detectar_etapa(driver) != "informacoes_processuais":
        return False
    entrar_conteudo(driver)
    nao = _radio_por_name_valor(driver, "flagProcessoExecucao", "false")
    if not nao.is_selected():
        nao.click()
    _autocomplete(driver, "descricaoClasseProcessual", "idClasseProcessual", "Procedimento Comum Cível", "7 - Procedimento Comum Cível", log)
    # Regra universal do projeto: Jogo primeiro; Dano Material somente se
    # nao existir. No Projudi/TJPR o assunto exato observado foi codigo 9605.
    try:
        _autocomplete(driver, "descricaoAssuntoPrincipal", "idAssuntoPrincipal", "Jogo", "9605 - Jogo e Aposta", log)
    except ProjudiParou:
        _autocomplete(driver, "descricaoAssuntoPrincipal", "idAssuntoPrincipal", "Dano material", "Dano Material", log)
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "partes")
    return True


def _linhas_partes(driver):
    return [tr for tr in driver.find_elements(By.CSS_SELECTOR, "table.resultTable tr") if tr.text.strip()]


def parte_ja_incluida(driver, documento):
    entrar_conteudo(driver)
    esperado = _digitos(documento)
    return any(esperado and esperado in _digitos(tr.text) for tr in _linhas_partes(driver))


def _entrar_dialogo(driver, url_contem=None):
    """
    Troca pro iframe do dialogo flutuante atualmente visivel (ex.: popup
    'Selecao de Parte').

    Pedido explicito do usuario 2026-08-06: o PRIMEIRO dialogo aberto na
    sessao inteira (popup 'Selecao de Parte' da autora, antes de qualquer
    formulario de endereco) travou os 45s inteiros do WebDriverWait abaixo
    (sem mensagem customizada -> 'Message:.' vazio na caixa de decisao) -
    mesmo sintoma ja corrigido em _entrar_dialogo_com_elemento, so que essa
    funcao ainda nao tinha a folga. Reusa a mesma flag/logica: folga bem
    maior (8s) na 1a abertura de QUALQUER dialogo na sessao, 1.5s da 2a em
    diante.
    """
    global _PRIMEIRA_ABERTURA_DIALOGO
    if _PRIMEIRA_ABERTURA_DIALOGO:
        time.sleep(8)
        _PRIMEIRA_ABERTURA_DIALOGO = False
    else:
        time.sleep(1.5)

    def _iframe_atual(d):
        for frame in reversed(d.find_elements(By.CSS_SELECTOR, "div.dialog iframe")):
            try:
                src = frame.get_attribute("src") or ""
                if frame.is_displayed() and (not url_contem or url_contem in src):
                    return frame
            except StaleElementReferenceException:
                continue
        return False

    iframe = WebDriverWait(driver, TIMEOUT).until(_iframe_atual)
    driver.switch_to.frame(iframe)


def _entrar_dialogo_com_elemento(driver, elemento_id):
    """
    Rele o iframe substituido ate o novo formulario realmente existir E
    estar pronto pra interagir (displayed+enabled), nao so presente no DOM.

    Confirmado ao vivo em 2026-08-05 (Rafaele Cristina Rodrigues Piloto,
    primeira abertura do formulario 'Endereco -' do autor na sessao): a
    checagem antiga so olhava se o elemento EXISTIA no DOM
    (_elementos_por_id_ou_nome) e retornava na hora - na primeira vez que
    esse dialogo especifico abre na sessao (carregamento mais lento, ainda
    sem cache), o elemento ja existia mas o Projudi ainda estava
    finalizando o layout/JS do dialogo; o codigo seguia rapido demais,
    tentava preencher, e algum WebDriverWait mais a frente (sem mensagem
    customizada) estourava os 45s inteiros - exibindo 'Message:.' vazio na
    caixa de decisao. Clicar 'Tentar Novamente' logo em seguida sempre
    funcionava, porque a essa altura o dialogo ja estava 100% carregado.
    Por isso agora exige is_displayed()+is_enabled() do elemento real (nao
    so presenca), com uma pequena folga extra depois de achar.

    Pedido explicito do usuario 2026-08-06: mesmo com a checagem acima,
    ainda ficava esperando os 45s inteiros na PRIMEIRA abertura do painel
    (precisava clicar 'Tentar Novamente' pra funcionar). Motivo adicional:
    o clique que abre o painel (editButton/addButton no chamador) acontece
    e a funcao ja comeca a PROCURAR o iframe imediatamente - no primeiro
    carregamento (sem cache), o <iframe> de div.dialog pode nem existir
    ainda no DOM nos primeiros ciclos de poll, e o Projudi tambem costuma
    RECRIAR esse iframe uma ou mais vezes durante a abertura (comentario
    ja existente em varios pontos deste arquivo) - cada recriacao pode
    invalidar uma referencia que o poll tinha acabado de pegar. Uma folga
    fixa ANTES de comecar a procurar, dando tempo do primeiro
    carregamento/recriacao assentar, evita a maior parte dessas voltas.

    Pedido explicito do usuario 2026-08-06 (segunda rodada): 1.5s ja bastava
    a partir da 2a abertura do dialogo na mesma sessao (~5s de espera total,
    dentro do esperado), mas a 1a abertura da sessao ainda estourava os 45s
    completos. Por isso a folga inicial e bem maior (8s) SO na 1a abertura
    de QUALQUER dialogo no processo (flag compartilhada com _entrar_dialogo,
    ver _PRIMEIRA_ABERTURA_DIALOGO - o mesmo carregamento frio afeta os dois);
    da 2a chamada em diante volta pra 1.5s, pra nao deixar o fluxo lento a
    toa quando o carregamento ja esta com cache quente.
    """
    global _PRIMEIRA_ABERTURA_DIALOGO
    if _PRIMEIRA_ABERTURA_DIALOGO:
        time.sleep(8)
        _PRIMEIRA_ABERTURA_DIALOGO = False
    else:
        time.sleep(1.5)
    limite = time.time() + TIMEOUT
    while time.time() < limite:
        controle_execucao.verificar_pausa()
        for frame in reversed(driver.find_elements(By.CSS_SELECTOR, "div.dialog iframe")):
            try:
                if not frame.is_displayed():
                    continue
                driver.switch_to.frame(frame)
                elementos = _elementos_por_id_ou_nome(driver, elemento_id)
                pronto = next((e for e in elementos if e.is_displayed() and e.is_enabled()), None)
                if pronto is not None:
                    # Folga curta pra deixar o Projudi terminar qualquer
                    # inicializacao de JS/CSS restante do dialogo (ex.:
                    # combos de Pais/UF/Cidade sendo montados) antes do
                    # chamador comecar a digitar/clicar.
                    time.sleep(0.8)
                    return
                if elementos:
                    driver.switch_to.parent_frame()
                    time.sleep(0.4)
                    continue
                driver.switch_to.parent_frame()
            except (StaleElementReferenceException, TimeoutException):
                try:
                    driver.switch_to.parent_frame()
                except Exception:
                    pass
        time.sleep(0.4)
    raise ProjudiParou(f"dialogo atual nao exibiu o campo '{elemento_id}' pronto pra interagir apos {TIMEOUT}s")


def _elementos_por_id_ou_nome(driver, chave):
    """Projudi legado varia entre ``id`` e somente ``name`` nos forms."""
    return driver.find_elements(
        By.XPATH,
        f"//*[@id={chave!r} or @name={chave!r}]",
    )


def _campo(driver, chave):
    elementos = _elementos_por_id_ou_nome(driver, chave)
    if not elementos:
        raise ProjudiParou(f"campo '{chave}' nao encontrado por id nem por name")
    return next((e for e in elementos if e.is_displayed()), elementos[0])


def _botao_pesquisar_endereco(driver):
    try:
        return _campo(driver, "vincButton")
    except ProjudiParou:
        botoes = driver.find_elements(
            By.XPATH,
            "//input[(@type='button' or @type='submit') and normalize-space(@value)='Pesquisar']"
            " | //button[normalize-space(.)='Pesquisar']",
        )
        botao = next((b for b in botoes if b.is_displayed() and b.is_enabled()), None)
        if botao is None:
            raise ProjudiParou("botao 'Pesquisar' do formulario de endereco nao encontrado")
        return botao


def _confirmar_pesquisa_cep_endereco(driver, log=print):
    """
    Confirma a busca do CEP recem-digitado no campo 'enderecoForm.filtroCep'.

    O TJPR tem um botao explicito "Pesquisar" (id vincButton) - ver
    _botao_pesquisar_endereco. O TJAM (mapeado ao vivo em 2026-08-14) NAO
    tem esse botao: assim que o CEP e digitado, o Projudi mostra uma
    sugestao de autocomplete (div#ajaxAuto_enderecoForm.filtroCep > ul > li,
    ex.: "69096145 - Rua Cananélia - Cidade Nova - Manaus/AM") e clicar
    NELA e o que dispara o mesmo preenchimento automatico de
    logradouro/bairro/UF/cidade que o botao Pesquisar faz no TJPR. Tenta a
    sugestao primeiro (mais especifica pro TJAM); cai pro botao Pesquisar
    se ela nao aparecer (TJPR).
    """
    try:
        sugestao = WebDriverWait(driver, 5).until(
            lambda d: next(
                (
                    li for li in d.find_elements(
                        By.XPATH, "//div[@id=\"ajaxAuto_enderecoForm.filtroCep\"]//li"
                    ) if li.is_displayed()
                ),
                False,
            )
        )
        sugestao.click()
        _log(log, "  OK: sugestao de CEP (autocomplete) clicada.")
        return
    except TimeoutException:
        pass
    _botao_pesquisar_endereco(driver).click()
    _log(log, "  OK: botao 'Pesquisar' do endereco clicado; aguardando retorno do Projudi.")


def _selecionar_resultado_documento_exato(driver, documento, nome_esperado, log=print):
    esperado = _digitos(documento)
    candidatos = []
    for radio in driver.find_elements(By.CSS_SELECTOR, "input[name='codParte']"):
        linha = radio.find_element(By.XPATH, "ancestor::tr")
        if esperado and esperado in _digitos(linha.text):
            candidatos.append((radio, linha.text.strip()))
    if len(candidatos) != 1:
        raise ProjudiParou(
            f"pesquisa de {documento} retornou {len(candidatos)} resultados exatos; nada foi selecionado"
        )
    texto_linha = candidatos[0][1]
    if nome_esperado and _normalizar(nome_esperado) not in _normalizar(texto_linha):
        _log(log, f"  AVISO: CNPJ exato {documento}, mas razao social do Projudi diverge da minuta: '{texto_linha}'.")
    candidatos[0][0].click()
    driver.find_element(By.ID, "selectButton").click()
    # O Projudi substitui o elemento iframe inteiro entre a lista, a
    # confirmacao e os enderecos. Permanecer no browsing context antigo
    # faz o Selenium esperar ate timeout apesar da nova tela ja estar
    # visivel. Volta ao pai e localiza o iframe que existe AGORA.
    driver.switch_to.parent_frame()
    _entrar_dialogo(driver)
    # Pedido explicito do usuario 2026-08-06: NAO adianta esperar mais aqui
    # - quando o Projudi esta lento/travado na primeira parte da sessao
    # (suspeita: aba em segundo plano, Chrome/Edge desacelera os timers JS
    # de abas sem foco - ver polling 'SEI/SUPER nao encontrado' no console
    # do proprio Projudi), nem 90s bastam, e a caixa de decisao vai aparecer
    # de qualquer jeito. Preferencia confirmada: falhar RAPIDO (8s, nao
    # TIMEOUT nem TIMEOUT*2) pra caixa de decisao aparecer logo - "Tentar
    # Novamente" ja se mostrou sempre suficiente pra destravar (a essa
    # altura o Projudi ja terminou de inicializar).
    estado = WebDriverWait(driver, 8).until(
        lambda d: next(
            (
                nome for nome in ("confirmacao", "enderecos")
                if (
                    nome == "confirmacao"
                    and "CONFIRMACAO DA PARTE" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
                ) or (
                    nome == "enderecos"
                    and "ENDERECOS" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
                )
            ),
            False,
        )
    )
    corpo = driver.find_element(By.TAG_NAME, "body").text
    if esperado not in _digitos(corpo):
        raise ProjudiParou(f"tela de confirmacao mudou a identidade de {documento}")
    # No TJPR, "Confirmação da Parte" e "Endereços" sao DUAS telas/dialogos
    # separados (precisa clicar em "selectButton" de novo pra navegar da
    # 1a pra 2a). No TJAM (mapeado ao vivo em 2026-08-14), as duas secoes
    # vem JUNTAS na MESMA tela/dialogo - o texto "ENDERECOS" ja aparece no
    # corpo mesmo antes de qualquer novo clique. Se a secao de enderecos ja
    # esta presente, nao ha nova navegacao pra esperar: fica no mesmo
    # contexto de iframe e deixa quem chama (_selecionar_ou_criar_endereco)
    # continuar direto.
    if estado == "confirmacao" and "ENDERECOS" not in _normalizar(corpo):
        driver.find_element(By.ID, "selectButton").click()
        driver.switch_to.parent_frame()
        _entrar_dialogo(driver, "enderecoSelecao")
        WebDriverWait(driver, 8).until(
            lambda d: "ENDERECOS" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
        )


def _cadastrar_pessoa_juridica_nova(driver, cnpj, dados_reu, log=print):
    """Cadastra PJ ausente e seu endereco, mantendo CNPJ como trava."""
    razao = dados_reu.get("razao_social")
    if not razao:
        raise ProjudiParou(f"razao social de {cnpj} ausente na minuta")
    driver.find_element(By.ID, "addButton").click()
    driver.switch_to.parent_frame()
    _entrar_dialogo_com_elemento(driver, "tipoParte2")
    pj = driver.find_element(By.ID, "tipoParte2")
    if not pj.is_selected():
        pj.click()
        WebDriverWait(driver, TIMEOUT).until(
            EC.presence_of_element_located((By.ID, "nomeFantasia"))
        )
    _preencher_input(driver, "nome", razao)
    _preencher_input(driver, "cpfCnpj", _digitos(cnpj))
    pais = Select(driver.find_element(By.ID, "idPais")).first_selected_option.text.strip()
    if _normalizar(pais) != "BRASIL":
        _selecionar_texto_exato(driver.find_element(By.ID, "idPais"), "Brasil", "Nacionalidade da PJ")
    if _digitos(driver.find_element(By.ID, "cpfCnpj").get_attribute("value")) != _digitos(cnpj):
        raise ProjudiParou(f"CNPJ mudou antes de salvar a nova PJ {razao}")
    driver.find_element(By.ID, "saveButton").click()
    driver.switch_to.parent_frame()

    # Aguarda e entra especificamente na confirmacao nova, nao no iframe
    # antigo do formulario de cadastro.
    limite = time.time() + TIMEOUT
    confirmado = False
    while time.time() < limite and not confirmado:
        controle_execucao.verificar_pausa()
        for frame in reversed(driver.find_elements(By.CSS_SELECTOR, "div.dialog iframe")):
            try:
                if not frame.is_displayed():
                    continue
                driver.switch_to.frame(frame)
                corpo = driver.find_element(By.TAG_NAME, "body").text
                if "CONFIRMACAO DA PARTE" in _normalizar(corpo) and _digitos(cnpj) in _digitos(corpo):
                    confirmado = True
                    break
                driver.switch_to.parent_frame()
            except StaleElementReferenceException:
                try:
                    driver.switch_to.parent_frame()
                except Exception:
                    pass
        if not confirmado:
            time.sleep(0.4)
    if not confirmado:
        raise ProjudiParou(f"Projudi nao confirmou o cadastro da nova PJ {razao} ({cnpj})")
    driver.find_element(By.ID, "selectButton").click()
    driver.switch_to.parent_frame()
    _entrar_dialogo(driver, "enderecoSelecao")
    corpo = driver.find_element(By.TAG_NAME, "body").text
    if _digitos(cnpj) not in _digitos(corpo):
        raise ProjudiParou(f"CNPJ mudou ao abrir enderecos da nova PJ {razao}")
    _selecionar_ou_criar_endereco(driver, dados_reu, log)
    _log(log, f"  OK: nova pessoa juridica '{razao}' ({cnpj}) cadastrada com dados da minuta.")


_TERMOS_NAO_DECLARADO = {"nao declarado", "nao informado", "nao informada"}


def _opcao_nao_declarada(select_el):
    """
    Valor de uma opcao "Não Declarado"/"Não Informado" num <select>, ou
    None se essa opcao nao existir. Mesmo criterio generico ja usado em
    eproc_peticionar._eh_opcao_nao_identificada - nao hardcoda ids
    especificos, so filtra pela PRESENCA dessa opcao no combo (campos que
    exigem um valor real, tipo UF, simplesmente nao tem essa opcao).
    """
    for o in Select(select_el).options:
        normalizado = re.sub(r"[\s:;,./()\[\]{}_-]+", " ", _normalizar(o.text)).strip()
        if normalizado in {t.upper() for t in _TERMOS_NAO_DECLARADO}:
            return o.get_attribute("value")
    return None


def _cadastrar_pessoa_fisica_nova(driver, cpf, dados, log=print):
    """
    Cadastra autor (Pessoa Fisica) ausente do Projudi, com os dados ja
    extraidos da minuta - espelha _cadastrar_pessoa_juridica_nova (reu),
    mapeado ao vivo em 2026-08-07 (cliente Leonardo de Carvalho, CPF nunca
    usado antes no Projudi-TJPR).

    So preenche o que a minuta realmente trouxe (profissao NAO existe
    campo proprio nesta tela; RG/orgao/estado civil/sexo sao OPCIONAIS -
    pulados com aviso se o dado nao existir ou nao bater com uma opcao
    exata do combo, nunca adivinha). O UNICO campo obrigatorio sem fonte
    na minuta e "Raça" ('Gênero/Raça', marcado com *) - Projudi tem opcao
    literal "Não Declarado" pra isso (mesma logica generica de
    eproc_peticionar._preencher_combos_nao_declarados: nunca inventa uma
    raca, so usa a opcao de autodeclaracao ausente que o proprio combo
    oferece).
    """
    nome_cliente = verificar_minuta.nome_cliente_limpo(
        os.path.basename(dados["pasta_cliente"].rstrip("/\\"))
    )
    driver.find_element(By.ID, "addButton").click()
    driver.switch_to.parent_frame()
    _entrar_dialogo_com_elemento(driver, "nome")

    _preencher_input(driver, "nome", nome_cliente)
    _preencher_input(driver, "cpfCnpj", _digitos(cpf))

    rg_numero = dados.get("rg_numero_autor")
    if rg_numero:
        _preencher_input(driver, "rg", rg_numero)
    rg_orgao = dados.get("rg_orgao_autor")
    if rg_orgao:
        try:
            _selecionar_texto_exato(_campo(driver, "orgaoRG"), rg_orgao.split("/")[0].strip(), "Orgao do RG")
        except ProjudiParou as e:
            _log(log, f"  AVISO: orgao do RG '{rg_orgao}' nao e opcao exata no Projudi - deixando em branco: {e}", "WARNING")

    estado_civil = dados.get("estado_civil_autor")
    if estado_civil:
        try:
            _selecionar_texto_exato(_campo(driver, "idEstadoCivil"), estado_civil, "Estado Civil")
        except ProjudiParou as e:
            _log(log, f"  AVISO: estado civil '{estado_civil}' nao e opcao exata no Projudi - deixando 'Não Informado': {e}", "WARNING")

    sexo = dados.get("sexo_autor")
    if sexo in ("M", "F"):
        campo_sexo = driver.find_element(By.ID, "sexo1" if sexo == "M" else "sexo2")
        if not campo_sexo.is_selected():
            campo_sexo.click()

    valor_nao_declarado = _opcao_nao_declarada(_campo(driver, "idRaca"))
    if valor_nao_declarado is None:
        raise ProjudiParou("campo obrigatorio 'Raça' sem opcao 'Não Declarado' - Projudi mudou o combo")
    Select(_campo(driver, "idRaca")).select_by_value(valor_nao_declarado)

    if _digitos(driver.find_element(By.ID, "cpfCnpj").get_attribute("value")) != _digitos(cpf):
        raise ProjudiParou(f"CPF mudou antes de salvar a nova PF {nome_cliente}")
    driver.find_element(By.ID, "saveButton").click()
    driver.switch_to.parent_frame()

    limite = time.time() + TIMEOUT
    confirmado = False
    while time.time() < limite and not confirmado:
        controle_execucao.verificar_pausa()
        for frame in reversed(driver.find_elements(By.CSS_SELECTOR, "div.dialog iframe")):
            try:
                if not frame.is_displayed():
                    continue
                driver.switch_to.frame(frame)
                corpo = driver.find_element(By.TAG_NAME, "body").text
                if "CONFIRMACAO DA PARTE" in _normalizar(corpo) and _digitos(cpf) in _digitos(corpo):
                    confirmado = True
                    break
                driver.switch_to.parent_frame()
            except StaleElementReferenceException:
                try:
                    driver.switch_to.parent_frame()
                except Exception:
                    pass
        if not confirmado:
            time.sleep(0.4)
    if not confirmado:
        raise ProjudiParou(f"Projudi nao confirmou o cadastro da nova PF {nome_cliente} ({cpf})")
    driver.find_element(By.ID, "selectButton").click()
    driver.switch_to.parent_frame()
    _entrar_dialogo(driver, "enderecoSelecao")
    corpo = driver.find_element(By.TAG_NAME, "body").text
    if _digitos(cpf) not in _digitos(corpo):
        raise ProjudiParou(f"CPF mudou ao abrir enderecos da nova PF {nome_cliente}")
    _selecionar_ou_criar_endereco(driver, _dados_endereco_autor(dados), log)
    _log(log, f"  OK: nova pessoa fisica (autor) '{nome_cliente}' ({cpf}) cadastrada com dados da minuta.")


def _radios_endereco(driver):
    """Retorna somente rádios pertencentes às linhas da tabela de endereços."""
    radios = []
    for radio in driver.find_elements(
        By.CSS_SELECTOR,
        "table input[type='radio'][name='idSelEndereco'], "
        "table input[type='radio'][name='rdButton']",
    ):
        try:
            if radio.is_displayed():
                radios.append(radio)
        except StaleElementReferenceException:
            pass
    return radios


def _confirmar_selecao_endereco(driver):
    botoes = driver.find_elements(By.ID, "selectButton")
    if not botoes:
        botoes = driver.find_elements(
            By.XPATH,
            "//input[@type='submit' or @type='button'][contains(@value,'Confirmar Seleção') or contains(@value,'Confirmar Selecao')]"
            " | //button[contains(normalize-space(.),'Confirmar Seleção') or contains(normalize-space(.),'Confirmar Selecao')]",
        )
    botao = next((b for b in botoes if b.is_displayed() and b.is_enabled()), None)
    if botao is None:
        raise ProjudiParou("botao 'Confirmar Selecao' nao encontrado na tela de enderecos")
    botao.click()


def _nucleo_logradouro(valor):
    return re.sub(
        r"^(RUA|R\.?|AVENIDA|AV\.?|ALAMEDA|RODOVIA|ROD\.?|PRACA|TRAVESSA|TV\.?)\s+",
        "",
        _normalizar(valor),
    ).strip()


def _candidatos_endereco_exato(driver, dados_endereco):
    cep = _digitos(dados_endereco.get("cep"))
    numero = _digitos(dados_endereco.get("numero_endereco"))
    logradouro = _normalizar(dados_endereco.get("logradouro"))
    cidade = _normalizar(dados_endereco.get("cidade"))
    candidatos = []
    for radio in _radios_endereco(driver):
        linha = radio.find_element(By.XPATH, "ancestor::tr").text.strip()
        if not cep:
            # Caso confirmado da matriz ON-LINE GAMES: a minuta informa
            # somente Campinas/SP e separa expressamente a filial (outro
            # CNPJ). Aceita apenas UM endereco, marcado Principal=Sim, na
            # mesma cidade/UF. Nunca usa esta regra quando ha CEP completo.
            uf = _normalizar(dados_endereco.get("uf"))
            norm_linha = _normalizar(linha)
            if (
                cidade and uf
                and cidade in norm_linha
                and re.search(rf"{re.escape(cidade)}\s*/\s*{re.escape(uf)}", norm_linha)
                and norm_linha.startswith("SIM ")
            ):
                candidatos.append((radio, linha))
            continue
        if cep not in _digitos(linha):
            continue
        if numero and not re.search(rf"(?<!\d){re.escape(numero)}(?!\d)", _digitos_com_separadores(linha)):
            continue
        if cidade and cidade not in _normalizar(linha):
            continue
        # Alguns cadastros suprimem apenas o prefixo do logradouro (a
        # minuta diz "Rua Júlia Wanderley" e o Projudi mostra "Júlia
        # Wanderley"). CEP + numero + cidade continuam sendo uma chave
        # suficientemente estrita; compara o nucleo do nome para evitar
        # rejeitar essa variacao meramente editorial.
        nucleo_logradouro = _nucleo_logradouro(logradouro)
        if nucleo_logradouro and nucleo_logradouro not in _normalizar(linha):
            continue
        candidatos.append((radio, linha))
    return candidatos


def _candidatos_endereco_por_logradouro(driver, dados_endereco):
    """Compara a rua da minuta; número/CEP apenas desempatarão ruas repetidas."""
    nucleo = _nucleo_logradouro(dados_endereco.get("logradouro"))
    if not nucleo:
        return []
    candidatos = []
    for radio in _radios_endereco(driver):
        linha = radio.find_element(By.XPATH, "ancestor::tr").text.strip()
        if nucleo in _normalizar(linha):
            candidatos.append((radio, linha))

    if len(candidatos) <= 1:
        return candidatos

    numero = _digitos(dados_endereco.get("numero_endereco"))
    if numero:
        por_numero = [
            item for item in candidatos
            if re.search(
                rf"(?<!\d){re.escape(numero)}(?!\d)",
                _digitos_com_separadores(item[1]),
            )
        ]
        if por_numero:
            candidatos = por_numero

    cep = _digitos(dados_endereco.get("cep"))
    if len(candidatos) > 1 and cep:
        por_cep = [item for item in candidatos if cep in _digitos(item[1])]
        if por_cep:
            candidatos = por_cep
    return candidatos


def _selecionar_endereco_exato(driver, dados_endereco, log=print):
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: "ENDERECOS" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
        or "enderecoSelecao" in (d.execute_script("return location.href") or "")
    )
    radios = _radios_endereco(driver)
    if not radios:
        # Pedido explicito do usuario 2026-08-05 (FIVE-TECH GAMES LTDA,
        # TJPR/Rafaele): quando a parte NAO tem nenhum endereco cadastrado
        # (tabela com "0 registro(s) encontrado(s)"), clicar 'Confirmar
        # Selecao' sem nada selecionado as vezes so reexibe a MESMA lista
        # vazia com o erro "Endereco e uma informacao obrigatoria!" (em vez
        # de abrir o cadastro automaticamente, como acontecia antes com
        # outras empresas) - _entrar_dialogo_com_elemento ficaria esperando
        # o campo de CEP aparecer ate estourar o timeout. Ir direto no
        # 'Novo Endereco' (editButton, mesmo botao/fluxo de
        # _criar_endereco_da_minuta) e deterministico e evita essa
        # ambiguidade por completo.
        _log(log, "  AVISO: tabela de enderecos vazia (nenhum endereco cadastrado pra esta parte) - clicando 'Novo Endereco' direto.")
        return _criar_endereco_da_minuta(driver, dados_endereco, log)
    if len(radios) == 1 and radios[0].is_selected():
        linha = radios[0].find_element(By.XPATH, "ancestor::tr").text.strip()
        _log(log, f"  OK: unico endereco ja estava marcado: {linha}.")
        _confirmar_selecao_endereco(driver)
        return

    candidatos = _candidatos_endereco_exato(driver, dados_endereco)
    if len(candidatos) != 1:
        # O cadastro da empresa pode ter CEP/complemento atualizado, mas
        # a rua informada na minuta continua sendo a chave solicitada pelo
        # usuário. Se a rua se repetir, número e CEP servem de desempate.
        candidatos = _candidatos_endereco_por_logradouro(driver, dados_endereco)
    if len(candidatos) != 1:
        raise ProjudiParou(
            f"logradouro da minuta '{dados_endereco.get('logradouro')}' nao foi encontrado de forma unica; "
            "nenhum endereco principal/arbitrario foi escolhido"
        )
    if not candidatos[0][0].is_selected():
        candidatos[0][0].click()
    _log(log, f"  OK: endereco coincidente selecionado: {candidatos[0][1]}.")
    _confirmar_selecao_endereco(driver)


def _preencher_input(driver, campo_id, valor):
    campo = _campo(driver, campo_id)
    campo.clear()
    if valor is not None:
        campo.send_keys(str(valor))


def _preencher_campos_endereco_da_minuta(driver, dados_endereco):
    """Repõe os campos do endereço após a consulta de CEP/AJAX.

    O Projudi pode recriar ou limpar controles quando a pesquisa do CEP
    termina. Por isso os dados da minuta são aplicados *depois* da
    pesquisa e novamente quando a validação do próprio site mantiver a
    DIV aberta. CEP e número são enviados sem máscara.
    """
    cep = _digitos(dados_endereco.get("cep"))
    numero_informado = str(dados_endereco.get("numero_endereco") or "").strip()
    numero = _digitos(numero_informado) or "S/N"

    _preencher_input(driver, "enderecoForm.logradouro", dados_endereco.get("logradouro") or "")
    _preencher_input(driver, "enderecoForm.logradouroNumero", numero)
    _preencher_input(
        driver,
        "enderecoForm.logradouroComplemento",
        dados_endereco.get("complemento") or "",
    )
    _preencher_input(driver, "enderecoForm.bairro", dados_endereco.get("bairro") or "")

    # "*Zona: Urbana/Rural" - obrigatorio no TJAM (mapeado ao vivo em
    # 2026-08-14: "Zona é uma informação obrigatória!" travava o cadastro),
    # mas o campo NAO existe em todo formulario do TJPR - so preenche se o
    # radio realmente existir. Todos os enderecos das minutas do escritorio
    # sao urbanos (nunca houve caso de zona rural); marca "Urbana" (value=1)
    # sempre que o campo aparecer e ainda nao estiver marcado.
    zonas = _elementos_por_id_ou_nome(driver, "enderecoForm.zona")
    if zonas:
        urbana = next(
            (z for z in zonas if z.is_displayed() and z.get_attribute("value") == "1"), None
        )
        if urbana and not urbana.is_selected():
            urbana.click()

    # O CEP de confirmação também deve permanecer sem pontuação. Alguns
    # formulários o deixam editável; outros o tornam readonly.
    campos_cep = _elementos_por_id_ou_nome(driver, "enderecoForm.cep")
    if campos_cep and campos_cep[0].is_enabled() and not campos_cep[0].get_attribute("readonly"):
        _preencher_input(driver, "enderecoForm.cep", cep)

    preenchidos = {
        "logradouro": _campo(driver, "enderecoForm.logradouro").get_attribute("value").strip(),
        "numero": _campo(driver, "enderecoForm.logradouroNumero").get_attribute("value").strip(),
        "bairro": _campo(driver, "enderecoForm.bairro").get_attribute("value").strip(),
    }
    faltantes = [nome for nome, valor in preenchidos.items() if not valor]
    if faltantes:
        raise ProjudiParou(
            "campos obrigatorios do endereco continuaram vazios apos preencher pela minuta: "
            + ", ".join(faltantes)
        )

    return numero


def _validar_dados_para_novo_endereco(dados_endereco):
    obrigatorios = ("cep", "logradouro", "bairro", "cidade", "uf")
    faltantes = [k for k in obrigatorios if not dados_endereco.get(k)]
    if faltantes:
        raise ProjudiParou(
            f"nao posso criar endereco: minuta nao forneceu {', '.join(faltantes)}"
        )


def _ir_para_proxima_pagina_enderecos(driver, pagina_atual):
    """Clica no link numerado (pagina_atual + 1) da lista de enderecos, se existir. Retorna True se avancou."""
    proxima = pagina_atual + 1
    links = driver.find_elements(By.XPATH, f"//a[normalize-space(text())='{proxima}']")
    link = next((a for a in links if a.is_displayed()), None)
    if link is None:
        return False
    link.click()
    time.sleep(0.8)
    return True


def _procurar_endereco_em_todas_paginas(driver, dados_endereco, log=print, max_paginas=6):
    """
    Percorre a lista de enderecos (com paginacao, ate max_paginas) procurando
    o endereco exato da minuta - o Projudi as vezes lista o mesmo endereco
    numa pagina alem da primeira (confirmado ao vivo em 2026-08-05, empresa
    OMS TECNOLOGIA LTDA: 8 enderecos cadastrados, 5 por pagina, o endereco
    exato da minuta - Rua Frei Caneca, 179, Consolacao, SP - so aparecia na
    pagina 2 de 2). Sem isso, o codigo concluiria "nao encontrado" e criaria
    um endereco duplicado a toa via 'Novo Endereco'.

    Retorna o candidato (radio, linha) encontrado, ou None se nao achar em
    nenhuma pagina.
    """
    pagina = 1
    while pagina <= max_paginas:
        candidatos = _candidatos_endereco_exato(driver, dados_endereco)
        if len(candidatos) != 1:
            candidatos = _candidatos_endereco_por_logradouro(driver, dados_endereco)
        if len(candidatos) == 1:
            _log(log, f"  OK: endereco da minuta encontrado na pagina {pagina} da lista: {candidatos[0][1]}.")
            return candidatos[0]
        if not _ir_para_proxima_pagina_enderecos(driver, pagina):
            break
        pagina += 1
    return None


def _resolver_endereco_similar_inativo(driver, dados_endereco, log=print):
    """
    Trata o erro 'Operacao nao permitida: ja existe um endereco similar' -
    pedido explicito do usuario 2026-08-05, reproduzido e mapeado ao vivo
    (empresa OMS TECNOLOGIA LTDA, TJPR/Rafaele Cristina Rodrigues Piloto).

    Antes disso o codigo so parava (ProjudiParou) e exigia intervencao
    manual. Fluxo confirmado ao vivo:
      1. Nesta mesma tela de erro ('Endereco - <nome>'), o botao
         'selectButton' esta rotulado 'Lista de Enderecos' - clicar leva
         para a listagem geral de enderecos da parte (form
         enderecoSelecaoForm, radios name='idSelEndereco', mesma estrutura
         de _radios_endereco/_candidatos_endereco_*).
      2. Procurar o endereco exato da minuta em TODAS as paginas da lista
         (ver _procurar_endereco_em_todas_paginas).
      3. Se achar: selecionar o radio e clicar 'selectButton' de novo (o
         MESMO id, mas agora rotulado 'Confirmar Selecao' - via
         _confirmar_selecao_endereco).
      4. Se nao achar em nenhuma pagina: clicar 'editButton' (rotulado
         'Novo Endereco') e cadastrar do zero com os dados da minuta
         (mesma logica de _preencher_formulario_endereco_aberto).
    """
    _log(log, "  AVISO: Projudi acusou endereco similar/inativo - indo para a lista de enderecos da parte.")
    _campo(driver, "selectButton").click()
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: "ENDERECOS" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
    )
    encontrado = _procurar_endereco_em_todas_paginas(driver, dados_endereco, log)
    if encontrado:
        radio, linha = encontrado
        if not radio.is_selected():
            radio.click()
        _log(log, f"  OK: endereco coincidente selecionado na lista geral: {linha}.")
        _confirmar_selecao_endereco(driver)
        return
    _log(
        log,
        "  AVISO: endereco da minuta nao apareceu em nenhuma pagina da lista geral; "
        "cadastrando um novo endereco com os dados da minuta.",
    )
    _campo(driver, "editButton").click()
    driver.switch_to.parent_frame()
    _entrar_dialogo_com_elemento(driver, "enderecoForm.filtroCep")
    _preencher_formulario_endereco_aberto(driver, dados_endereco, log)


def _preencher_formulario_endereco_aberto(driver, dados_endereco, log=print):
    """Preenche e salva a DIV de endereco na qual o driver ja se encontra."""
    _validar_dados_para_novo_endereco(dados_endereco)
    cep_original = _digitos(dados_endereco["cep"])
    tentativas_cep = [cep_original]
    if len(cep_original) == 8 and not cep_original.endswith("000"):
        tentativas_cep.append(cep_original[:5] + "000")
    encontrado = False
    for indice, cep in enumerate(tentativas_cep, 1):
        _preencher_input(driver, "enderecoForm.filtroCep", cep)
        digitado = _digitos(_campo(driver, "enderecoForm.filtroCep").get_attribute("value"))
        if digitado != cep:
            raise ProjudiParou(
                f"CEP digitado no formulario mudou: esperado {cep}, encontrado {digitado}"
            )
        _log(log, f"  OK: CEP {cep} digitado sem mascara no formulario 'Endereco -'.")
        _confirmar_pesquisa_cep_endereco(driver, log)
        try:
            WebDriverWait(driver, 15).until(
                lambda d: _digitos(_campo(d, "enderecoForm.cep").get_attribute("value"))
                or "NAO ENCONTRADO" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
            )
        except TimeoutException:
            pass
        valor_cep = _digitos(_campo(driver, "enderecoForm.cep").get_attribute("value"))
        if valor_cep:
            encontrado = True
            if indice == 2:
                _log(log, f"  AVISO: CEP {cep_original} nao resolvido; aplicado fallback {cep}.")
            break
    if not encontrado:
        raise ProjudiParou(
            f"Projudi nao encontrou o CEP {dados_endereco['cep']} nem o fallback final 000"
        )

    numero = _preencher_campos_endereco_da_minuta(driver, dados_endereco)
    # A busca do CEP deve confirmar UF/cidade. Se divergir, nao sobrescreve
    # combos silenciosamente nem salva em municipio errado.
    uf_tela = Select(_campo(driver, "enderecoForm.estado")).first_selected_option.text.strip()
    cidade_tela = Select(_campo(driver, "enderecoForm.codCidade")).first_selected_option.text.strip()
    if _normalizar(uf_tela) != _normalizar(dados_endereco["uf"]) or _normalizar(cidade_tela) != _normalizar(dados_endereco["cidade"]):
        raise ProjudiParou(
            f"CEP resolveu para {cidade_tela}/{uf_tela}, mas a minuta informa "
            f"{dados_endereco['cidade']}/{dados_endereco['uf']}"
        )
    _campo(driver, "saveButton").click()
    driver.switch_to.parent_frame()
    limite = time.time() + TIMEOUT
    correcoes_validacao = 0
    while time.time() < limite:
        controle_execucao.verificar_pausa()
        frames = []
        for frame in driver.find_elements(By.CSS_SELECTOR, "div.dialog iframe"):
            try:
                if frame.is_displayed():
                    frames.append(frame)
            except StaleElementReferenceException:
                pass
        if not frames:
            # Fluxo confirmado ao vivo com FIVE-TECH: endereco novo salvo e
            # o dialogo fecha diretamente, voltando a ficha da parte.
            _log(log, "  OK: novo endereco salvo; dialogo fechado pelo Projudi.")
            return
        frame = frames[-1]
        try:
            driver.switch_to.frame(frame)
            corpo = driver.find_element(By.TAG_NAME, "body").text
            norm = _normalizar(corpo)
            if "JA EXISTE UM ENDERECO SIMILAR" in norm or "ENDERECO SIMILAR" in norm:
                _resolver_endereco_similar_inativo(driver, dados_endereco, log)
                return
            # TJAM (mapeado ao vivo em 2026-08-14): depois de "Salvar", o
            # endereco novo E salvo com sucesso (campo oculto "enderecoId"
            # deixa de ser "0"), mas o dialogo NAO fecha sozinho nem mostra
            # "ENDERECOS" - fica parado numa tela de revisao "Endereço
            # Principal - Parte X" (botoes Alterar/Remover/Voltar, sem
            # Salvar/OK). O TJPR nunca mostra essa tela (fecha o dialogo
            # direto). Clicar "Voltar" retorna pra lista de enderecos da
            # parte, onde o endereco recem-criado ja aparece - so entao
            # tenta selecionar o candidato exato da minuta (que agora deve
            # bater, unico recem-criado com o texto exato da minuta).
            if not _elementos_por_id_ou_nome(driver, "enderecoForm.filtroCep"):
                id_endereco = _elementos_por_id_ou_nome(driver, "enderecoId")
                valor_id = id_endereco[0].get_attribute("value") if id_endereco else ""
                botao_voltar = _elementos_por_id_ou_nome(driver, "backButton")
                if valor_id and valor_id != "0" and botao_voltar:
                    _log(log, "  OK: novo endereco salvo (TJAM); voltando pra lista pra selecionar o recem-criado.")
                    botao_voltar[0].click()
                    WebDriverWait(driver, TIMEOUT).until(
                        lambda d: "ENDERECOS" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
                    )
                    _selecionar_endereco_exato(driver, dados_endereco, log)
                    return
            if _elementos_por_id_ou_nome(driver, "enderecoForm.filtroCep") and (
                "ALGUNS ERROS FORAM ENCONTRADOS" in norm
                or "INFORMACAO OBRIGATORIA" in norm
                or "INFORMACOES OBRIGATORIAS" in norm
            ):
                correcoes_validacao += 1
                if correcoes_validacao > TENTATIVAS:
                    raise ProjudiParou(
                        "o Projudi continuou rejeitando os campos obrigatorios do endereco "
                        f"apos {TENTATIVAS} correcoes com os dados da minuta"
                    )
                _log(
                    log,
                    "  AVISO: validacao do endereco manteve a DIV aberta; "
                    f"repondo CEP/logradouro/numero/complemento/bairro da minuta "
                    f"(tentativa {correcoes_validacao}/{TENTATIVAS}).",
                )
                try:
                    _preencher_input(driver, "enderecoForm.filtroCep", cep_original)
                    _preencher_campos_endereco_da_minuta(driver, dados_endereco)
                    _campo(driver, "saveButton").click()
                except (InvalidElementStateException, ElementNotInteractableException):
                    # CONDICAO DE CORRIDA confirmada ao vivo em 2026-08-05
                    # (Rafaele Cristina Rodrigues Piloto, TJPR): o aviso de
                    # erro lido acima pode ser uma leitura ja desatualizada -
                    # entre o find_element(body).text e esta tentativa de
                    # correcao, o Projudi (assincrono) pode ter fechado a DIV
                    # sozinho porque o endereco JA tinha sido salvo com
                    # sucesso. Tentar escrever num campo que sumiu/ficou
                    # nao-editavel derruba o cliente inteiro sem necessidade -
                    # em vez de propagar, volta pro frame pai e deixa a
                    # PROXIMA iteracao do loop reler o estado real (frames
                    # vazios = sucesso, "ENDERECOS" = selecao, etc.).
                    _log(
                        log,
                        "  AVISO: o formulario de endereco mudou de estado sozinho durante a "
                        "correcao (provavelmente o Projudi ja tinha salvo apesar do aviso de "
                        "erro); relendo a tela antes de decidir.",
                    )
                driver.switch_to.parent_frame()
                time.sleep(0.75)
                continue
            if "ENDERECOS" in norm and not _elementos_por_id_ou_nome(driver, "enderecoForm.filtroCep"):
                _selecionar_endereco_exato(driver, dados_endereco, log)
                return
            driver.switch_to.parent_frame()
        except StaleElementReferenceException:
            try:
                driver.switch_to.parent_frame()
            except Exception:
                pass
        time.sleep(0.5)
    raise ProjudiParou("Projudi nao confirmou o salvamento do novo endereco")


def _criar_endereco_da_minuta(driver, dados_endereco, log=print):
    """Abre a DIV de novo endereco e a preenche somente com a minuta."""
    _validar_dados_para_novo_endereco(dados_endereco)
    _campo(driver, "editButton").click()
    driver.switch_to.parent_frame()
    _entrar_dialogo_com_elemento(driver, "enderecoForm.filtroCep")
    return _preencher_formulario_endereco_aberto(driver, dados_endereco, log)


def _selecionar_ou_criar_endereco(driver, dados_endereco, log=print):
    try:
        return _selecionar_endereco_exato(driver, dados_endereco, log)
    except ProjudiParou as exc:
        if "nao foi encontrado de forma unica" not in str(exc):
            raise
        _log(log, "  AVISO: endereco exato nao esta ativo na lista; tentando cadastra-lo com os dados da minuta.")
        return _criar_endereco_da_minuta(driver, dados_endereco, log)


def _digitos_com_separadores(valor):
    # Preserva espacos como limites para conferir o numero do imovel sem
    # confundi-lo com um trecho do CEP.
    return re.sub(r"[^0-9]+", " ", str(valor or ""))


def adicionar_reu(driver, cnpj, dados_reu, log=print):
    """Inclui um reu existente ou cadastra PJ nova, sempre pelo CNPJ."""
    etapa = detectar_etapa(driver)
    if etapa != "partes":
        raise ProjudiParou(f"esperava Partes, mas a tela atual e '{etapa}'")
    if parte_ja_incluida(driver, cnpj):
        _log(log, f"  OK: reu {cnpj} ja consta na lista; nao vou duplicar.")
        return True
    entrar_conteudo(driver)
    driver.find_element(By.ID, "addButton").click()
    _esperar_etapa(driver, "cadastro_parte")
    entrar_conteudo(driver)
    _selecionar_texto_exato(driver.find_element(By.ID, "tipoParte"), "Réu (Polo Passivo)", "Tipo da Parte")
    driver.find_element(By.XPATH, "//a[@title='Seleção de Parte']").click()
    _entrar_dialogo(driver)
    # Pessoa Fisica/Juridica e a opcao id=0. Nao selecionar por indice:
    # id=1 e Orgao Publico e esconde o campo de CNPJ.
    pf_pj = driver.find_element(By.ID, "filtroIdTipoParte0")
    if not pf_pj.is_selected():
        pf_pj.click()
    campo = WebDriverWait(driver, TIMEOUT).until(
        lambda d: next((e for e in d.find_elements(By.ID, "filtroCpfCnpj") if e.is_displayed()), False)
    )
    campo.clear()
    campo.send_keys(_digitos(cnpj))
    driver.find_element(By.ID, "searchButton").click()
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: _digitos(cnpj) in _digitos(d.find_element(By.TAG_NAME, "body").text)
        or "NENHUM" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
    )
    exatos = []
    for radio in driver.find_elements(By.CSS_SELECTOR, "input[name='codParte']"):
        if _digitos(cnpj) in _digitos(radio.find_element(By.XPATH, "ancestor::tr").text):
            exatos.append(radio)
    if not exatos:
        _log(log, f"  AVISO: CNPJ {cnpj} nao existe no Projudi; cadastrando a PJ com os dados da minuta.")
        _cadastrar_pessoa_juridica_nova(driver, cnpj, dados_reu, log)
    else:
        _selecionar_resultado_documento_exato(
            driver, cnpj, dados_reu.get("razao_social"), log
        )
        # A confirmacao navega o mesmo iframe para a selecao de endereco.
        _selecionar_ou_criar_endereco(driver, dados_reu, log)
    # Fechar o dialogo tambem recarrega userMainFrame. Reentrar pela raiz
    # evita usar botoes/inputs obsoletos do documento anterior.
    entrar_conteudo(driver)
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: _digitos(d.find_element(By.ID, "codParte").get_attribute("value"))
        and d.find_element(By.ID, "codParte").get_attribute("value") != "-1"
    )
    nome_tela = driver.find_element(By.ID, "nomeParte").get_attribute("value")
    if not nome_tela:
        raise ProjudiParou(f"Projudi perdeu a parte {cnpj} antes de Salvar")
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "partes")
    if not parte_ja_incluida(driver, cnpj):
        raise ProjudiParou(f"Projudi nao confirmou o reu {cnpj} apos Salvar")
    _log(log, f"  OK: reu {nome_tela} ({cnpj}) salvo e validado na lista.")
    return True


def _dados_endereco_autor(dados):
    return {
        "cep": dados.get("cep_autor"),
        "numero_endereco": dados.get("numero_endereco_autor"),
        "logradouro": dados.get("logradouro"),
        "complemento": dados.get("complemento_endereco_autor"),
        "bairro": dados.get("bairro"),
        "cidade": dados.get("cidade"),
        "uf": dados.get("uf"),
    }


def _normalizar_razao_social_flexivel(texto):
    """
    Normalizacao TOLERANTE de razao social, usada so como FALLBACK em
    _parte_em_andamento quando a comparacao exata (_normalizar) nao bate -
    confirmado ao vivo em 2026-08-06 (reu ON-LINE GAMES DIVERSOES E
    ENTRETENIMENTO LTDA / CNPJ 40.061.393/0001-68): o nome que a minuta usa
    ('ON-LINE ... ENTRETENIMENTO') diverge do nome oficial que o Projudi
    mostra na ficha ja aberta ('ONLINE ... ENTRETENIMENTOS' - sem hifen, com
    'S' no final) o suficiente pra travar a retomada num loop sem nunca
    reconectar a ficha ao CNPJ certo. Remove hifen (nunca vira espaco -
    'ON-LINE' precisa colar em 'ONLINE', nao virar 'ON LINE') e remove um
    'S' final de cada palavra (singular/plural) antes de comparar. So serve
    de fallback - a comparacao exata continua sendo tentada primeiro, e so
    aceita o resultado se render EXATAMENTE UM candidato (nunca adivinha
    entre 2+, mesma regra de identidade por CNPJ exato de sempre).
    """
    base = _normalizar(texto).replace("-", "")
    base = re.sub(r"\s+", " ", base).strip()
    palavras = [p[:-1] if len(p) > 3 and p.endswith("S") else p for p in base.split(" ")]
    return " ".join(palavras)


def _parte_em_andamento(driver, dados):
    """Identifica a ficha aberta sem inferir o reu pela ordem da fila."""
    entrar_conteudo(driver)
    tipo = _normalizar(Select(driver.find_element(By.ID, "tipoParte")).first_selected_option.text)
    nome = driver.find_element(By.ID, "nomeParte").get_attribute("value").strip()
    if "AUTOR" in tipo:
        documento = dados.get("cpf_autor")
        if not documento:
            raise ProjudiParou("Cadastro de Parte e do autor, mas o CPF nao consta na minuta")
        return documento, _dados_endereco_autor(dados), nome, "autor"

    if "REU" in tipo:
        todos_reus = (dados.get("dados_reus") or {}).items()
        candidatos = [
            (cnpj, dados_reu) for cnpj, dados_reu in todos_reus
            if nome and _normalizar(dados_reu.get("razao_social") or "") == _normalizar(nome)
        ]
        if len(candidatos) != 1:
            # Fallback tolerante a hifen/pontuacao/singular-plural - ver
            # _normalizar_razao_social_flexivel. So usado quando a
            # comparacao exata nao rendeu candidato unico.
            candidatos = [
                (cnpj, dados_reu) for cnpj, dados_reu in todos_reus
                if nome and _normalizar_razao_social_flexivel(dados_reu.get("razao_social") or "")
                == _normalizar_razao_social_flexivel(nome)
            ]
        if len(candidatos) != 1:
            raise ProjudiParou(
                f"nao consegui vincular com seguranca a ficha aberta '{nome}' a um unico CNPJ da minuta"
            )
        return candidatos[0][0], candidatos[0][1], nome, "reu"

    raise ProjudiParou(f"tipo da parte aberta nao reconhecido: '{tipo}'")


def _salvar_parte_em_andamento(driver, documento, nome, papel, log=print):
    """Salva a ficha aberta e confirma a identidade na tabela da etapa 4."""
    entrar_conteudo(driver)
    # Confirmado ao vivo no TJAM em 2026-08-14: assim que o dialogo de
    # endereco fecha, o campo "codParte" da ficha por tras (Cadastro de
    # Parte) pode levar um instante pra ser preenchido via AJAX - ler
    # imediato as vezes pega o valor ainda vazio/"-1", mesmo com a parte
    # corretamente selecionada (confirmado relendo a tela alguns segundos
    # depois: codParte ja estava populado). Por isso espera curta com
    # polling antes de declarar erro, em vez de falhar na 1a leitura.
    def _codigo_pronto(d):
        codigos = d.find_elements(By.ID, "codParte")
        codigo = codigos[0].get_attribute("value").strip() if codigos else ""
        return codigo if codigo and codigo != "-1" and _digitos(codigo) else False

    try:
        codigo = WebDriverWait(driver, 8).until(_codigo_pronto)
    except TimeoutException:
        codigo = False
    if not codigo:
        raise ProjudiParou(f"a ficha do {papel} '{nome}' ainda nao possui uma parte selecionada")
    nome_atual = driver.find_element(By.ID, "nomeParte").get_attribute("value").strip()
    if not nome_atual or (nome and _normalizar(nome_atual) != _normalizar(nome)):
        raise ProjudiParou(
            f"identidade da ficha mudou antes de salvar: esperado '{nome}', encontrado '{nome_atual}'"
        )
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "partes")
    if not parte_ja_incluida(driver, documento):
        raise ProjudiParou(f"Projudi nao confirmou o {papel} {documento} apos Salvar")
    _log(log, f"  OK: {papel} {nome_atual} ({documento}) salvo e validado na lista.")
    return True


def _retomar_endereco_da_parte_atual(driver, dados, etapa, log=print):
    """Retoma uma seleção/cadastro de endereço que já está aberto na DIV."""
    documento, endereco, nome, papel = _parte_em_andamento(driver, dados)
    entrar_conteudo(driver)
    if etapa == "cadastro_endereco":
        _entrar_dialogo_com_elemento(driver, "enderecoForm.filtroCep")
        _log(log, f"  PROJUDI: retomando o formulario de endereco aberto para {papel} '{nome}'.")
        _preencher_formulario_endereco_aberto(driver, endereco, log)
    elif etapa == "selecao_endereco":
        # Sem filtro de URL: no TJPR o dialogo de selecao de endereco tem
        # URL propria ("enderecoSelecao"), mas no TJAM (mapeado ao vivo em
        # 2026-08-14) a selecao de endereco fica na MESMA URL/dialogo da
        # Confirmacao da Parte (parteSelecao.do) - o filtro por substring
        # nunca bate la. detectar_etapa ja confirmou que o dialogo visivel
        # agora E de selecao de endereco (por conteudo, nao por URL), entao
        # basta entrar no dialogo visivel atual.
        _entrar_dialogo(driver)
        _log(log, f"  PROJUDI: retomando a selecao de endereco aberta para {papel} '{nome}'.")
        _selecionar_ou_criar_endereco(driver, endereco, log)
    else:
        raise ProjudiParou(f"retomada de endereco recebeu etapa inesperada '{etapa}'")
    return _salvar_parte_em_andamento(driver, documento, nome, papel, log)


def adicionar_autor_existente(driver, dados, log=print):
    """Inclui o autor já cadastrado, sempre travado pelo CPF exato."""
    cpf = dados.get("cpf_autor")
    if not cpf:
        raise ProjudiParou("CPF do autor ausente na minuta")
    if detectar_etapa(driver) != "partes":
        raise ProjudiParou("autor só pode ser incluído na etapa 4 - Partes")
    if parte_ja_incluida(driver, cpf):
        _log(log, f"  OK: autor {cpf} ja consta na lista; nao vou duplicar.")
        return True

    entrar_conteudo(driver)
    driver.find_element(By.ID, "addButton").click()
    _esperar_etapa(driver, "cadastro_parte")
    entrar_conteudo(driver)
    _selecionar_texto_exato(
        driver.find_element(By.ID, "tipoParte"), "Autor (Polo Ativo)", "Tipo da Parte"
    )
    driver.find_element(By.XPATH, "//a[@title='Seleção de Parte']").click()
    _entrar_dialogo(driver)
    pf_pj = driver.find_element(By.ID, "filtroIdTipoParte0")
    if not pf_pj.is_selected():
        pf_pj.click()
    campo = WebDriverWait(driver, TIMEOUT).until(
        lambda d: next((e for e in d.find_elements(By.ID, "filtroCpfCnpj") if e.is_displayed()), False)
    )
    campo.clear()
    campo.send_keys(_digitos(cpf))
    driver.find_element(By.ID, "searchButton").click()
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: _digitos(cpf) in _digitos(d.find_element(By.TAG_NAME, "body").text)
        or "NENHUM" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
    )
    if not any(
        _digitos(cpf) in _digitos(r.find_element(By.XPATH, "ancestor::tr").text)
        for r in driver.find_elements(By.CSS_SELECTOR, "input[name='codParte']")
    ):
        _log(log, f"  AVISO: CPF {cpf} nao existe no Projudi; cadastrando a PF (autor) com os dados da minuta.")
        _cadastrar_pessoa_fisica_nova(driver, cpf, dados, log)
    else:
        _selecionar_resultado_documento_exato(driver, cpf, None, log)
        _selecionar_ou_criar_endereco(driver, _dados_endereco_autor(dados), log)

    entrar_conteudo(driver)
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: _digitos(d.find_element(By.ID, "codParte").get_attribute("value"))
        and d.find_element(By.ID, "codParte").get_attribute("value") != "-1"
    )
    nome_tela = driver.find_element(By.ID, "nomeParte").get_attribute("value")
    if not nome_tela:
        raise ProjudiParou(f"Projudi perdeu o autor {cpf} antes de Salvar")
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "partes")
    if not parte_ja_incluida(driver, cpf):
        raise ProjudiParou(f"Projudi nao confirmou o autor {cpf} apos Salvar")
    _log(log, f"  OK: autor {nome_tela} ({cpf}) salvo e validado na lista.")
    return True


# Compatibilidade com chamadas feitas durante o mapeamento inicial.
adicionar_reu_existente = adicionar_reu


def adicionar_reus_existentes(driver, dados, log=print):
    """Inclui sequencialmente os reus; para no primeiro dado inseguro."""
    for indice, cnpj in enumerate(dados.get("cnpjs_reus") or [], 1):
        controle_execucao.verificar_pausa()
        _log(log, f"  PROJUDI: reu {indice}/{len(dados['cnpjs_reus'])}: {cnpj}.")
        adicionar_reu(driver, cnpj, (dados.get("dados_reus") or {}).get(cnpj) or {}, log)
    entrar_conteudo(driver)
    faltantes = [
        cnpj for cnpj in (dados.get("cnpjs_reus") or [])
        if not parte_ja_incluida(driver, cnpj)
    ]
    if faltantes:
        raise ProjudiParou(f"faltaram reus na etapa 4: {faltantes}")
    if detectar_etapa(driver) != "partes":
        raise ProjudiParou("a tela saiu da etapa 4 depois de cadastrar os reus")
    _log(log, f"  OK: todos os {len(dados.get('cnpjs_reus') or [])} reus foram validados na etapa 4.")
    return True


def preencher_ate_final_da_etapa_4(driver, dados, log=print):
    """Retoma pela tela real e para com autor/réus preenchidos na etapa 4."""
    for _ in range(8):
        controle_execucao.verificar_pausa()
        etapa = detectar_etapa(driver)
        _log(log, f"  PROJUDI: tela observada antes da acao: {etapa} ({_url_interna(driver)}).")
        if etapa == "painel":
            abrir_nova_acao(driver, log)
            continue
        if etapa == "informacoes_iniciais":
            preencher_informacoes_iniciais(driver, dados, log)
            continue
        if etapa == "tramitacao":
            preencher_tramitacao(driver, telefone_autor=dados.get("telefone_autor"), log=log)
            continue
        if etapa == "informacoes_processuais":
            preencher_informacoes_processuais(driver, log)
            continue
        if etapa == "partes":
            adicionar_autor_existente(driver, dados, log)
            adicionar_reus_existentes(driver, dados, log)
            entrar_conteudo(driver)
            if detectar_etapa(driver) != "partes":
                raise ProjudiParou("trava final: Projudi nao permaneceu na etapa 4")
            return True
        if etapa in ("cadastro_endereco", "selecao_endereco"):
            _retomar_endereco_da_parte_atual(driver, dados, etapa, log)
            continue
        if etapa == "cadastro_parte":
            documento, _endereco, nome, papel = _parte_em_andamento(driver, dados)
            _log(log, f"  PROJUDI: ficha aberta de {papel} '{nome}' relida; tentando apenas concluir esta parte.")
            _salvar_parte_em_andamento(driver, documento, nome, papel, log)
            continue
        raise ProjudiParou(f"tela '{etapa}' ainda nao e uma retomada segura do Projudi")
    raise ProjudiParou("Projudi mudou de tela vezes demais antes de concluir a etapa 4")


def pular_representantes(driver, log=print):
    """
    Etapa 5 - Representantes: mapeada ao vivo em 2026-08-06 (cliente Rafaele)
    e confirmada como "nao e uma informacao obrigatoria" pelo proprio
    Projudi (nenhuma das partes dos casos do escritorio e incapaz/menor, que
    e o unico cenario onde um representante legal seria necessario). Sempre
    pula direto pro Proximo Passo.
    """
    if detectar_etapa(driver) != "representantes":
        return False
    entrar_conteudo(driver)
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "advogados")
    _log(log, "  OK: Representantes pulado (nao obrigatorio; nenhuma parte incapaz).")
    return True


def pular_advogados(driver, log=print):
    """
    Etapa 6 - Advogados: mapeada ao vivo em 2026-08-06. O Projudi ja vincula
    sozinho o advogado logado (certificado de VITOR ANDRE VIANA) como
    procurador da parte autora assim que a tela abre - nao ha nada a
    preencher, so avancar.
    """
    if detectar_etapa(driver) != "advogados":
        return False
    entrar_conteudo(driver)
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "informacoes_adicionais")
    _log(log, "  OK: Advogados pulado (Projudi ja vinculou o advogado logado automaticamente).")
    return True


def preencher_informacoes_adicionais(driver, dados, log=print):
    """
    Etapa 7 - Informacoes Adicionais: unico campo obrigatorio observado ao
    vivo em 2026-08-06 e "Valor da Causa" (#valorAcao). O campo tem mascara
    JS propria (onkeyup="formataValor(this)") que so aceita digitos e
    formata sozinha - por isso digita so os digitos, um de cada vez, igual
    ao padrao ja usado pro PJe (_digitar_valor_mascarado).
    """
    if detectar_etapa(driver) != "informacoes_adicionais":
        return False
    entrar_conteudo(driver)
    valor_causa = dados.get("valor_causa")
    if not valor_causa:
        raise ProjudiParou("valor da causa ausente na minuta")
    campo = driver.find_element(By.ID, "valorAcao")
    campo.click()
    for ch in re.sub(r"\D", "", valor_causa):
        campo.send_keys(ch)
        time.sleep(0.08)
    time.sleep(0.3)
    _log(log, f"  OK: Valor da causa preenchido: R$ {valor_causa}.")
    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "documentos")
    return True


def _tipo_documento_padrao_projudi(nome_arquivo):
    nome_normalizado = _normalizar(nome_arquivo)
    for chave, tipo in CLASSIFICACAO_DOCUMENTOS_PROJUDI:
        if chave in nome_normalizado:
            return tipo
    return None


def _descricao_outros_projudi(nome_arquivo):
    """
    Descricao pro campo '#descricoesN' quando o tipo selecionado e
    'Outros'. Usa o mapeamento fixo se existir; caso contrario (documento
    sem nome padronizado, ex.: 'Documentos de Apoio' - pedido explicito do
    usuario 2026-08-07 pra nunca mais travar so por isso) cai no proprio
    nome do arquivo sem extensao, truncado pro limite de 200 caracteres do
    campo (maxlength='200', confirmado ao vivo).
    """
    nome_normalizado = _normalizar(nome_arquivo)
    for chave, descricao in DESCRICAO_OUTROS_PROJUDI:
        if chave in nome_normalizado:
            return descricao
    return os.path.splitext(nome_arquivo)[0][:200]


def _aguardar_assinatura_pin(driver, log=print, intervalo=4):
    """
    Espera indefinidamente o dialogo NATIVO de PIN do token (fora do DOM,
    Selenium nao enxerga) que o Projudi abre depois de '#assinarButton'.
    Mesmo padrao de 'entrar_por_certificado_e_aguardar' pro login inicial -
    confirmado ao vivo 2026-08-06 que o Projudi pede o PIN de novo pra cada
    lote de assinatura de documentos, nao reaproveita a sessao autenticada.
    Nunca usa WebDriverWait com TIMEOUT fixo aqui: um timeout curto faria o
    orquestrador declarar erro (MessageBox) enquanto o usuario ainda esta
    digitando o PIN na janela nativa do assinador.
    """
    inicio = time.time()
    proximo_aviso = 0
    while True:
        controle_execucao.verificar_pausa()
        try:
            botoes = driver.find_elements(By.ID, "closeButton")
            if botoes and botoes[0].is_displayed():
                return
        except (StaleElementReferenceException, InvalidElementStateException):
            # O iframe do dialogo pode ser recriado depois do PIN - relocaliza
            # (sem a folga de _PRIMEIRA_ABERTURA_DIALOGO, ja consumida antes).
            entrar_conteudo(driver)
            try:
                _entrar_dialogo(driver)
            except Exception:
                pass
        decorrido = int(time.time() - inicio)
        if decorrido >= proximo_aviso:
            _log(log, "  Aguardando usuario concluir o PIN do token na janela nativa de assinatura...", "WARNING")
            proximo_aviso = decorrido + intervalo
        time.sleep(0.75)


def _preencher_senha_assinatura_se_possivel(driver, uf, log=print):
    """
    TJAM (mapeado ao vivo em 2026-08-14, confirmado com protocolo real do
    cliente Deybson Araújo Pontes): "Assinar Arquivos" NAO abre o dialogo
    NATIVO de PIN do token fisico (fluxo do TJPR/e-SAJ, ver
    _aguardar_assinatura_pin) - a assinatura e feita direto na pagina com o
    campo '#senhaCertificado', usando a MESMA senha do login (credentials/
    logins_tribunais.json). Sem preencher esse campo, o Projudi recusa com
    "Campo senha não preenchido." e o clique em Assinar fica em loop.

    IMPORTANTE (pedido explicito do usuario 2026-08-14): a 1a tentativa
    automatizada de LOGIN com essa mesma senha tinha travado com "Usuario
    ou senha invalidos!" (ver entrar_por_cpf_senha_e_aguardar) - o usuario
    reconferiu ao vivo, reenviou a MESMA senha manualmente e funcionou, e
    essa MESMA senha tambem assinou os documentos com sucesso aqui. Ou
    seja, a senha cadastrada esta CORRETA; a falha do login foi um lapso
    pontual (suspeita de bot-detection/digitacao rapida demais, ja mitigada
    com retry + digitacao char-a-char em entrar_por_cpf_senha_e_aguardar) -
    NUNCA motivo pra desconfiar da senha salva ou pedir uma nova.

    Retorna True se preencheu (campo existia e havia login cadastrado),
    False caso contrario (TJPR sem esse campo, ou UF sem login salvo - cai
    no fluxo nativo de PIN de token normalmente).
    """
    campos_senha = _elementos_por_id_ou_nome(driver, "senhaCertificado")
    if not campos_senha or not campos_senha[0].is_displayed():
        return False
    login = login_tribunal.obter_login(uf, "Projudi") if uf else None
    if not login:
        _log(
            log,
            "  AVISO: esta tela pede senha pra assinar (#senhaCertificado), mas nao ha login "
            f"cadastrado pra UF={uf} em credentials/logins_tribunais.json - deixando em branco "
            "pro usuario preencher manualmente.",
            "WARNING",
        )
        return False
    campo = campos_senha[0]
    campo.clear()
    for ch in login["senha"]:
        campo.send_keys(ch)
        time.sleep(0.03)
    _log(log, "  OK: campo de senha de assinatura (#senhaCertificado) preenchido.")
    return True


def _assinar_documentos(driver, uf, log=print):
    """
    Clica "Assinar Arquivos" e resolve os dois fluxos possiveis de
    assinatura do Projudi, ligados na 1a tentativa: se o campo de senha
    web (#senhaCertificado, TJAM) ja estiver visivel ANTES do clique,
    preenche antes de clicar (evita a viagem de ida-e-volta pelo erro
    "Campo senha não preenchido."); se so aparecer DEPOIS do primeiro
    clique (nao confirmado ainda em qual ordem exata o TJAM mostra o
    campo), reclica uma vez apos preencher. Em qualquer outro tribunal
    (TJPR/e-SAJ, sem esse campo), o comportamento e identico ao de antes:
    so clica e espera o PIN nativo do token.
    """
    _preencher_senha_assinatura_se_possivel(driver, uf, log)
    driver.find_element(By.ID, "assinarButton").click()
    try:
        WebDriverWait(driver, 6).until(
            lambda d: d.find_elements(By.ID, "closeButton")
            or "CAMPO SENHA" in _normalizar(d.find_element(By.TAG_NAME, "body").text)
        )
    except TimeoutException:
        pass
    if not driver.find_elements(By.ID, "closeButton"):
        if _preencher_senha_assinatura_se_possivel(driver, uf, log):
            driver.find_element(By.ID, "assinarButton").click()
    _aguardar_assinatura_pin(driver, log)


def enviar_e_classificar_documentos(driver, dados, log=print):
    """
    Etapa 8 - Juntada de Documentos: mapeada e validada ao vivo em
    2026-08-06 (protocolo real do cliente Rafaele Cristina Rodrigues Piloto,
    numero 181160656320260806222715).

    Reusa 'dados["arquivos_upload"]' (ja filtrado/ordenado por
    coletar_dados_cliente em eproc_peticionar.py - exclui 🔴, minuta antiga
    duplicada, junta partes divididas) em vez de relistar a pasta do zero,
    pra nao duplicar essas regras de exclusao aqui.

    Fluxo confirmado: clicar "Adicionar" abre um dialogo "Inserir Arquivo"
    com um campo de arquivo <input type=file multiple> que aceita varios
    caminhos de uma vez (um por linha via send_keys). Cada arquivo vira uma
    linha numa tabela com seu proprio <select name="tipos" id="tipoN"> - o
    Projudi tenta identificar o tipo sozinho pelo nome do arquivo
    ("O sistema tentara identificar o Tipo do Arquivo a partir do nome");
    quando acerta (Procuracao, Comprovante de Residencia, Declaracao de
    Hipossuficiencia, Laudo Medico Oficial, Peticao Inicial - confirmados ao
    vivo) nao mexe; quando erra ou deixa em branco, forca pelo mapeamento
    fixo CLASSIFICACAO_DOCUMENTOS_PROJUDI. "Outros" exige o campo
    #descricoesN (span#spanDescricaoN, so aparece via AJAX depois do
    select mudar). Depois de classificar tudo, "Assinar Arquivos"
    (#assinarButton) abre o dialogo NATIVO (fora do DOM/Selenium) de PIN do
    token - CORRIGIDO 2026-08-06 depois de observar ao vivo com o usuario
    (cliente Rafaele): a hipotese inicial de "assina sozinho com o
    certificado ja autenticado" estava ERRADA, o Projudi pede o PIN de novo
    pra cada lote de assinatura de documentos, igual ao login inicial (ver
    entrar_por_certificado_e_aguardar). Por isso a espera abaixo e
    INDEFINIDA (sem TIMEOUT fixo) - um timeout curto aqui faria o
    orquestrador achar que travou/deu erro e abrir a MessageBox enquanto o
    usuario ainda esta digitando o PIN na janela nativa. Depois do OK do
    PIN, o botao vira "Confirmar Inclusao" (#closeButton), que fecha o
    dialogo e junta os documentos ao processo.
    """
    if detectar_etapa(driver) != "documentos":
        return False
    entrar_conteudo(driver)

    caminhos_arquivos = dados.get("arquivos_upload") or []
    if not caminhos_arquivos:
        raise ProjudiParou("nenhum arquivo em dados['arquivos_upload'] para enviar")
    nomes_pdf = [os.path.basename(c) for c in caminhos_arquivos]

    driver.find_element(By.ID, "addButton").click()
    _entrar_dialogo_com_elemento(driver, "conteudo")

    caminhos = "\n".join(os.path.abspath(c) for c in caminhos_arquivos)
    driver.find_element(By.ID, "conteudo").send_keys(caminhos)

    selects_tipo = WebDriverWait(driver, TIMEOUT).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, "select[name='tipos']") or False
    )
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: len(d.find_elements(By.CSS_SELECTOR, "select[name='tipos']")) == len(nomes_pdf)
    )

    for indice, nome_arquivo in enumerate(nomes_pdf):
        select_el = driver.find_element(By.ID, f"tipo{indice}")
        sel = Select(select_el)
        ja_detectado = sel.first_selected_option.get_attribute("value")
        tipo_esperado = _tipo_documento_padrao_projudi(nome_arquivo)
        # So confia na auto-classificacao do proprio Projudi se ela BATER
        # com o mapeamento fixo (quando existe um), ou se nao houver
        # mapeamento fixo pra esse arquivo. Confirmado ao vivo no TJAM em
        # 2026-08-14: a lista de "Tipo do Arquivo" la e bem curta e voltada
        # pra processo criminal (sem "Comprovante de Pagamento" etc - ver
        # aviso abaixo), e o heuristico do Projudi por nome de arquivo
        # "adivinhou" "Extratos Bancários...pdf" como "Mandados Extra
        # Central de Mandados" (categoria sem NENHUMA relacao) - o TJPR
        # nunca mostrou esse problema (a lista dele tem categoria propria
        # pra cada caso), entao confiar cegamente so funcionava la.
        if ja_detectado and ja_detectado != "0" and (
            not tipo_esperado or _normalizar(sel.first_selected_option.text) == _normalizar(tipo_esperado)
        ):
            _log(log, f"  OK: '{nome_arquivo}' auto-classificado pelo Projudi como '{sel.first_selected_option.text}'.")
            continue
        if not tipo_esperado:
            # Pedido explicito do usuario 2026-08-07: documento sem
            # mapeamento fixo NAO trava mais o cliente inteiro (antes
            # levantava ProjudiParou, abrindo a MessageBox de erro pro
            # advogado resolver manualmente so por causa de um nome de
            # arquivo fora do padrao, ex.: "Documentos de Apoio"). Cai em
            # "Outros" - unico tipo generico que sempre existe na lista
            # fixa do Projudi - com o nome do arquivo como descricao.
            tipo_esperado = "Outros"
            _log(
                log,
                f"  AVISO: '{nome_arquivo}' nao foi auto-classificado pelo Projudi e nao tem mapeamento fixo "
                "conhecido - usando 'Outros'.",
                "WARNING",
            )
        opcoes = [o for o in sel.options if _normalizar(o.text) == _normalizar(tipo_esperado)]
        if len(opcoes) != 1 and _normalizar(tipo_esperado) != "OUTROS":
            # CLASSIFICACAO_DOCUMENTOS_PROJUDI foi mapeado ao vivo no TJPR;
            # confirmado ao vivo no TJAM em 2026-08-14 que a lista de "Tipo
            # do Arquivo" la e MUITO mais curta e nao tem varias categorias
            # do TJPR (ex.: sem "Comprovante de Pagamento", "Comprovante de
            # Residência", "CPF", "Laudo Médico Oficial") - mesma regra do
            # "sem mapeamento fixo conhecido" acima: cai em "Outros" em vez
            # de travar o cliente inteiro so porque a categoria esperada nao
            # existe NESTE tribunal.
            _log(
                log,
                f"  AVISO: tipo '{tipo_esperado}' nao existe (ou nao e unico) na lista deste tribunal "
                f"pra '{nome_arquivo}' - usando 'Outros'.",
                "WARNING",
            )
            tipo_esperado = "Outros"
            opcoes = [o for o in sel.options if _normalizar(o.text) == "OUTROS"]
        if len(opcoes) != 1:
            raise ProjudiParou(f"tipo '{tipo_esperado}' nao e opcao exata e unica pra '{nome_arquivo}'")
        sel.select_by_value(opcoes[0].get_attribute("value"))
        time.sleep(1)
        if _normalizar(tipo_esperado) == "OUTROS":
            descricao = _descricao_outros_projudi(nome_arquivo)
            campo_descricao = driver.find_element(By.ID, f"descricoes{indice}")
            campo_descricao.clear()
            campo_descricao.send_keys(descricao)
            time.sleep(0.5)
        _log(log, f"  OK: '{nome_arquivo}' classificado manualmente como '{tipo_esperado}'.")

    _assinar_documentos(driver, dados.get("uf"), log)
    _log(log, "  OK: documentos assinados.")
    driver.find_element(By.ID, "closeButton").click()

    entrar_conteudo(driver)
    WebDriverWait(driver, TIMEOUT).until(
        lambda d: len(_linhas_documentos_projudi(d)) >= len(nomes_pdf)
    )
    _log(log, f"  OK: {len(nomes_pdf)} documento(s) anexado(s) ao processo.")

    driver.find_element(By.ID, "nextButton").click()
    _esperar_etapa(driver, "caracteristicas")
    return True


def _linhas_documentos_projudi(driver):
    return [tr for tr in driver.find_elements(By.CSS_SELECTOR, "table.resultTable tr") if tr.text.strip()]


def preencher_caracteristicas_e_protocolar(driver, dados, log=print):
    """
    Etapa 9 - Caracteristicas do Processo (ultima etapa): mapeada e validada
    ao vivo em 2026-08-06. Unico campo observado foi o radio obrigatorio
    "Pedido de Urgencia" (#pedidoUrgenciaSim/#pedidoUrgenciaNao) - envolve
    tutela/liminar/arresto. Decidido pela presenca da palavra "liminar" no
    corpo da minuta (extrair_endereco.ler_paragrafos ja da acesso ao texto
    completo) em vez de assumir sempre Nao, porque os casos de ludopatia do
    escritorio costumam pedir liminar de bloqueio SISBAJUD e autoexclusao
    centralizada.

    O botao "Salvar" (#saveButton) desta etapa e o que efetivamente
    PROTOCOLA o processo (confirmado ao vivo: cliente Rafaele Cristina
    Rodrigues Piloto, protocolo 181160656320260806222715) - acao
    irreversivel, so deve ser chamada depois de confirmacao explicita do
    usuario no fluxo que invoca esta funcao.
    """
    if detectar_etapa(driver) != "caracteristicas":
        return False
    entrar_conteudo(driver)
    pede_urgencia = bool(dados.get("pedido_urgencia"))
    # TJPR usa ids proprios pro "Sim"/"Nao" (pedidoUrgenciaSim/Nao); TJAM
    # (mapeado ao vivo em 2026-08-14) so o "Sim" tem id (mesmo padrao ja
    # visto nas etapas 1/2) - busca por name+value cobre os dois.
    _radio_por_name_valor(driver, "pedidoUrgencia", "true" if pede_urgencia else "false").click()
    _log(log, f"  OK: Pedido de Urgencia={'Sim' if pede_urgencia else 'Nao'}.")
    driver.find_element(By.ID, "saveButton").click()
    time.sleep(3)
    entrar_conteudo(driver)
    corpo = _normalizar(driver.find_element(By.TAG_NAME, "body").text)
    if "PROTOCOLO DA PETICAO" not in corpo:
        raise ProjudiParou("Salvar nao levou a tela de confirmacao de protocolo esperada")
    _log(log, "  OK: processo protocolado no Projudi.")
    return True


_RE_PROTOCOLO_PETICAO = re.compile(r"Protocolo da peti[cç][aã]o\s*(\d+)", re.IGNORECASE)
_RE_COMPETENCIA = re.compile(r"Compet[eê]ncia\s+(.+?)\s+Protocolo da peti[cç][aã]o", re.IGNORECASE)


def _extrair_protocolo_e_juizo(texto_pagina):
    """
    Extrai o numero do protocolo da peticao e o Juizo/Competencia da tela
    de confirmacao pos-Salvar (id='includeContent', ver
    preencher_caracteristicas_e_protocolar). Diferente do eproc/PJe, o
    Projudi NAO gera o numero unico do processo (CNJ) nesse momento - so
    depois da distribuicao assincrona ("Numero unico sera gerado no
    momento da distribuicao do processo", texto literal visto ao vivo) -
    entao a notificacao usa o numero de PROTOCOLO da peticao, nao um
    numero de processo distribuido.
    """
    m_protocolo = _RE_PROTOCOLO_PETICAO.search(texto_pagina)
    protocolo = m_protocolo.group(1) if m_protocolo else None
    m_juizo = _RE_COMPETENCIA.search(texto_pagina)
    juizo = re.sub(r"\s+", " ", m_juizo.group(1)).strip() if m_juizo else None
    return protocolo, juizo


def notificar_protocolo_via_whatsapp(driver, dados, log=print):
    """
    Mesmo papel de eproc_peticionar.notificar_protocolo_via_whatsapp, so que
    pro Projudi: le a tela de confirmacao que 'preencher_caracteristicas_e_protocolar'
    ja deixou aberta, extrai o numero do PROTOCOLO da peticao e o Juizo, e
    manda a notificacao pro contato configurado em
    configuracoes.carregar_configuracoes()["whatsapp_numero"].

    IMPORTANTE (diferenca do eproc/PJe): o Projudi ainda nao gerou o numero
    unico do processo (CNJ) nesse momento - so na distribuicao assincrona,
    que pode levar minutos/horas. A mensagem usa 'Protocolo da peticao'
    explicitamente no lugar de 'Processo numero', pra nao fingir que ja
    existe um numero de processo distribuido quando na verdade so existe
    protocolo de peticao inicial.

    Mesma cadeia de seguranca do eproc: mensagem sempre logada primeiro,
    ate 3 tentativas de WhatsApp, fallback pro Telegram se todas falharem,
    NUNCA levanta excecao pra fora (o protocolo real ja aconteceu antes
    desta chamada).
    """
    nome_pasta = os.path.basename(dados["pasta_cliente"].rstrip("/\\"))
    nome_cliente = verificar_minuta.nome_cliente_limpo(nome_pasta)

    entrar_conteudo(driver)
    texto_pagina = driver.find_element(By.TAG_NAME, "body").text
    protocolo, juizo = _extrair_protocolo_e_juizo(texto_pagina)
    if not protocolo:
        # Regra explicita do usuario (2026-08-07, mesma causa raiz do bug
        # corrigido em eproc_peticionar.notificar_protocolo_via_whatsapp): o
        # Zap final NUNCA pode falhar em silencio, pra QUALQUER TJ. Se nem o
        # numero do protocolo puder ser extraido, dispara um alerta de
        # Telegram IMEDIATO em vez de so logar e sumir ate o resumo final.
        mensagem_alerta = (
            "ALERTA CRITICO: protocolo (Projudi) pode ter sido concluido, mas a "
            "notificacao automatica FALHOU ao extrair o numero do protocolo.\n"
            f"Cliente: {nome_cliente}\n"
            f"URL atual: {driver.current_url}\n"
            "Confira manualmente e avise o cliente/proximo robo pelo WhatsApp."
        )
        _log(log, mensagem_alerta, "ERROR")
        telegram_alertas.enviar_alerta(mensagem_alerta, log=log, ignorar_toggle=True)
        return None
    cpf_digitos = _digitos(dados.get("cpf_autor"))

    linhas_mensagem = ["Processo protocolado (Projudi)", nome_cliente, f"Protocolo da peticao: {protocolo}"]
    if juizo:
        linhas_mensagem.append(juizo)
    linhas_mensagem.append(f"Cpf {cpf_digitos}, Valor da causa: R$ {dados['valor_causa']}")
    mensagem = "\n".join(linhas_mensagem)

    _log(log, "=" * 70)
    _log(log, "MENSAGEM A SER ENVIADA (Projudi - protocolo):")
    _log(log, mensagem)
    _log(log, "=" * 70)

    numero_destino = configuracoes.carregar_configuracoes()["whatsapp_numero"]
    _log(log, f"Enviando notificacao via WhatsApp para {numero_destino} (ate 3 tentativas)...")
    whatsapp_ok = whatsapp_client.enviar_whatsapp_com_retentativas(
        numero_destino, mensagem, log_fn=log, tentativas=3
    )

    if whatsapp_ok:
        _log(log, "  OK: notificacao de WhatsApp enviada.")
    else:
        _log(log, "  AVISO: as 3 tentativas de WhatsApp falharam - acionando fallback pelo Telegram.", "ERROR")
        telegram_ok = telegram_alertas.enviar_alerta(mensagem, log=log, ignorar_toggle=True)
        if telegram_ok:
            _log(log, f"  AVISO PARA O USUARIO: WhatsApp falhou pra '{nome_cliente}' - notificacao enviada pelo TELEGRAM como fallback.", "ERROR")
        else:
            _log(log, f"  ERRO CRITICO: WhatsApp E Telegram falharam pra '{nome_cliente}' - mensagem acima precisa ser encaminhada MANUALMENTE.", "ERROR")

    return mensagem, whatsapp_ok


def continuar_ate_protocolo(driver, dados, log=print):
    """
    Encadeia as etapas 5 a 9 a partir de onde 'preencher_ate_final_da_etapa_4'
    parou (etapa 4 "partes", autor e reus prontos, tela ainda NAO avancou
    pro "Proximo Passo"), ate o protocolo final do processo, e dispara a
    notificacao de WhatsApp em seguida.

    Mapeada e validada ao vivo em 2026-08-06 (cliente Rafaele Cristina
    Rodrigues Piloto, protocolo 181160656320260806222715). Ligada ao
    orquestrador em 2026-08-06 (pedido explicito do usuario, depois de ver
    o Projudi parar sozinho na etapa 4 pro cliente Guido Ricardo Moro dos
    Santos) - Projudi agora protocola sozinho ate o fim, igual ao e-SAJ
    (unico outro sistema com essa governanca ate entao). Continua parando
    de qualquer forma pro PIN nativo do token na assinatura de documentos
    (ver _aguardar_assinatura_pin) - o usuario precisa estar por perto de
    qualquer jeito nesse ponto.
    """
    for _ in range(7):
        controle_execucao.verificar_pausa()
        etapa = detectar_etapa(driver)
        _log(log, f"  PROJUDI: tela observada antes da acao: {etapa} ({_url_interna(driver)}).")
        if etapa == "partes":
            entrar_conteudo(driver)
            driver.find_element(By.ID, "nextButton").click()
            _esperar_etapa(driver, "representantes")
            continue
        if etapa == "representantes":
            pular_representantes(driver, log)
            continue
        if etapa == "advogados":
            pular_advogados(driver, log)
            continue
        if etapa == "informacoes_adicionais":
            preencher_informacoes_adicionais(driver, dados, log)
            continue
        if etapa == "documentos":
            enviar_e_classificar_documentos(driver, dados, log)
            continue
        if etapa == "caracteristicas":
            preencher_caracteristicas_e_protocolar(driver, dados, log)
            notificar_protocolo_via_whatsapp(driver, dados, log)
            return True
        raise ProjudiParou(f"tela '{etapa}' inesperada entre a etapa 4 e o protocolo")
    raise ProjudiParou("Projudi mudou de tela vezes demais antes de protocolar")
