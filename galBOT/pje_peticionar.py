"""
Automacao do PJe (sistema usado por ~17 estados + DF, ver tj_catalog.json) -
fluxo de Peticao Inicial, no mesmo padrao de eproc_peticionar.py/tj_browser.py
(e-SAJ). Mapeamento sendo feito ao vivo contra o PJe-TJBA (piloto), tela por
tela, com o usuario logado manualmente (certificado fisico) enquanto eu
inspeciono o DOM real - nao adivinhar campos sem confirmacao ao vivo.

PRE-REQUISITO: login por certificado ja feito manualmente (igual eproc) - o
navegador precisa estar na tela 'Painel do Advogado' do PJe (ou em qualquer
tela do wizard 'Cadastro de processo') antes de chamar essas funcoes.

Confirmado ao vivo em 2026-08-02 SO contra o PJe-TJBA (cliente Gilson Coelho
Nery dos Santos, comarca Jequie/BA). Os IDS de campo (formInserirParteProcesso,
addParteA/addParteP, processoTrfForm etc.) sao do software PJe (CNJ) em si,
entao a expectativa e que se repitam em outros tribunais - mas os VALORES
especificos (codigo de Materia/Classe/Assunto, nome das comarcas) so valem
pro TJBA ate serem confirmados ao vivo em outro tribunal.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlparse

import configuracoes
import controle_execucao
import eproc_peticionar
import extrair_endereco
import telegram_alertas
import verificar_minuta
import whatsapp_client
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    NoSuchElementException,
    StaleElementReferenceException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait


def url_novo_processo(url_login_advogado):
    """
    Deriva a URL de 'Cadastro de processo' a partir da URL de login do
    catalogo (tj_catalog.json, campo 'url_login_advogado', ex.:
    'https://pje.tjba.jus.br/pje/login.seam') - troca so o ultimo segmento
    'login.seam' por 'Processo/cadastrar.seam?newInstance=true'.

    Confirmado ao vivo em 2026-08-02 contra o PJe-TJBA: essa URL e acessivel
    por navegacao direta (driver.get), sem precisar clicar no menu
    hamburguer ("Processo" > "Novo processo", que abre em NOVA ABA) nem na
    aba "NOVO PROCESSO" do painel (essa aba e um tab RichFaces via AJAX que
    NAO mudou de estado com .click() do Selenium).
    """
    base = url_login_advogado.rsplit("/", 1)[0]
    return f"{base}/Processo/cadastrar.seam?newInstance=true"


def _clicar_resiliente_por_xpath(driver, xpath, descricao, log, timeout=15):
    """Clica relocalizando o elemento e alternando clique nativo/JS."""
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            elemento = WebDriverWait(driver, timeout).until(
                EC.element_to_be_clickable((By.XPATH, xpath))
            )
            try:
                elemento.click()
            except Exception:
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'}); arguments[0].click();",
                    elemento,
                )
            log(f"  OK: {descricao}.")
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: nao consegui {descricao} (tentativa {tentativa}/3): "
                f"{eproc_peticionar._mensagem_curta(e)}"
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        f"PAROU: falha ao {descricao} apos 3 tentativas: "
        f"{eproc_peticionar._mensagem_curta(ultimo_erro)}"
    )


def _preparar_tjma_e_abrir_novo_processo(
    driver, url_login_advogado=None, log=print, timeout=20,
):
    """Abre Novo Processo no TJMA observando a tela antes de cada acao.

    O fluxo nao presume mais que a pagina continua no passo anterior. Se o
    usuario clicar manualmente enquanto o robo espera, a proxima observacao
    reconhece imediatamente Quadro de avisos, Painel do Advogado ou Cadastro
    de processo e continua a partir dali.
    """
    seletor_materia = "select[id$=':areaDireitoCombo']"
    xpath_painel = (
        # HTML real confirmado no TJMA em 2026-08-03:
        # <input type="submit" value="Painel do usuário"
        #        name="j_id213:j_id214">. O name e dinamico (JSF), portanto
        # o seletor principal usa type+value e normaliza maiusculas/minusculas.
        "//input[@type='submit' and "
        "contains(translate(@value,'abcdefghijklmnopqrstuvwxyzáéíóúãõç','ABCDEFGHIJKLMNOPQRSTUVWXYZÁÉÍÓÚÃÕÇ'),'PAINEL DO USUÁRIO')]"
        " | //*[@name='j_id213:j_id214']"
        " | //button[contains(normalize-space(.),'PAINEL DO USUÁRIO')]"
        " | //a[contains(normalize-space(.),'PAINEL DO USUÁRIO')]"
        " | //input[contains(@value,'PAINEL DO USUÁRIO')]"
        " | //button[contains(normalize-space(.),'PAINEL DO ADVOGADO')]"
        " | //a[contains(normalize-space(.),'PAINEL DO ADVOGADO')]"
        " | //input[contains(@value,'PAINEL DO ADVOGADO')]"
        " | //button[contains(normalize-space(.),'PAINEL DO CLIENTE')]"
        " | //a[contains(normalize-space(.),'PAINEL DO CLIENTE')]"
        " | //input[contains(@value,'PAINEL DO CLIENTE')]"
    )
    xpath_novo = (
        "//*[@id='tabNovoProcesso_lbl']"
        " | //*[substring(@id, string-length(@id) - string-length('tabNovoProcesso_lbl') + 1) = 'tabNovoProcesso_lbl']"
        " | //a[contains(translate(normalize-space(.),'abcdefghijklmnopqrstuvwxyz','ABCDEFGHIJKLMNOPQRSTUVWXYZ'),'NOVO PROCESSO')]"
        " | //button[contains(translate(normalize-space(.),'abcdefghijklmnopqrstuvwxyz','ABCDEFGHIJKLMNOPQRSTUVWXYZ'),'NOVO PROCESSO')]"
    )
    handles_conhecidos = set(driver.window_handles)

    def _visiveis(by, seletor):
        try:
            return [e for e in driver.find_elements(by, seletor) if e.is_displayed()]
        except Exception:
            return []

    def _trocar_para_nova_aba():
        novos = list(set(driver.window_handles) - handles_conhecidos)
        if novos:
            driver.switch_to.window(novos[-1])
            handles_conhecidos.update(novos)
            return True
        return False

    def _estado_atual():
        _trocar_para_nova_aba()
        if _visiveis(By.CSS_SELECTOR, seletor_materia):
            return "cadastro"
        # O ID informado pelo usuario e o indicador mais forte do Painel.
        # Ele vem antes da URL do Quadro para reconhecer imediatamente uma
        # navegacao manual ocorrida enquanto uma tentativa anterior esperava.
        if _visiveis(By.ID, "tabNovoProcesso_lbl") or _visiveis(By.XPATH, xpath_novo):
            return "painel"
        try:
            url = driver.current_url.lower()
            titulo = driver.title.lower()
        except Exception:
            return "carregando"
        if "processo/cadastrar.seam" in url:
            return "cadastro_carregando"
        if "painel_usuario/advogado.seam" in url:
            return "painel"
        if "quadroaviso/" in url or "quadro de avisos" in titulo or _visiveis(By.XPATH, xpath_painel):
            return "quadro_avisos"
        return "carregando"

    def _aguardar_novo_estado(estado_anterior, segundos=6):
        fim = time.time() + segundos
        while time.time() < fim:
            controle_execucao.verificar_pausa()
            estado = _estado_atual()
            if estado != estado_anterior:
                return estado
            time.sleep(0.25)
        return _estado_atual()

    tentativas = {"aviso": 0, "painel": 0, "novo": 0, "carregando": 0}
    ultimo_estado_logado = None

    # Limite alto apenas evita loop infinito em pagina realmente desconhecida;
    # cada acao individual continua limitada a no minimo 3 tentativas.
    for _ in range(40):
        estado = _estado_atual()
        if estado != ultimo_estado_logado:
            log(f"  TJMA: tela observada antes da acao: {estado}.")
            ultimo_estado_logado = estado

        if estado == "cadastro":
            log("  OK: TJMA ja esta no Cadastro de processo; nao repetindo cliques anteriores.")
            return

        if estado == "cadastro_carregando":
            try:
                WebDriverWait(driver, timeout).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, seletor_materia))
                )
                log("  OK: Cadastro de processo do TJMA terminou de carregar.")
                return
            except Exception:
                tentativas["carregando"] += 1
                if tentativas["carregando"] >= 3:
                    raise RuntimeError("PAROU: Cadastro de processo do TJMA abriu, mas o campo Materia nao carregou apos 3 esperas.")
                continue

        if estado == "quadro_avisos":
            controles_x = _visiveis(By.CSS_SELECTOR, ".icon-fechar")
            if controles_x:
                tentativas["aviso"] += 1
                try:
                    ActionChains(driver).move_to_element(controles_x[0]).pause(0.3).click().perform()
                    log("  OK: X do aviso do TJMA clicado pela classe icon-fechar.")
                except Exception as e:
                    log(
                        f"  AVISO: X do aviso do TJMA nao fechou (tentativa {tentativas['aviso']}/3): "
                        f"{eproc_peticionar._mensagem_curta(e)}"
                    )
                _aguardar_novo_estado("quadro_avisos", 1.5)
                if tentativas["aviso"] >= 3 and _visiveis(By.CSS_SELECTOR, ".icon-fechar"):
                    raise RuntimeError("PAROU: nao consegui fechar o aviso de certificado do PJe-TJMA apos 3 tentativas.")
                continue

            # Aviso ja fechou: busca o botao do painel uma vez. Antes de
            # repetir, volta ao topo e relê a pagina inteira.
            botoes_painel = _visiveis(By.XPATH, xpath_painel)
            if not botoes_painel:
                tentativas["painel"] += 1
                novo_estado = _aguardar_novo_estado("quadro_avisos", 2)
                if novo_estado != "quadro_avisos":
                    continue
                if tentativas["painel"] >= 3:
                    raise RuntimeError("PAROU: Quadro de avisos do TJMA sem botao de Painel apos 3 leituras da tela.")
                continue
            tentativas["painel"] += 1
            try:
                ActionChains(driver).move_to_element(botoes_painel[0]).pause(0.3).click().perform()
                log("  OK: botao Painel do Usuario/Advogado clicado no TJMA.")
            except Exception as e:
                log(
                    f"  AVISO: clique no Painel do TJMA falhou (tentativa {tentativas['painel']}/3): "
                    f"{eproc_peticionar._mensagem_curta(e)}"
                )
            novo_estado = _aguardar_novo_estado("quadro_avisos", 6)
            if novo_estado != "quadro_avisos":
                continue
            if tentativas["painel"] >= 3:
                raise RuntimeError("PAROU: botao do Painel do TJMA permaneceu na tela apos 3 tentativas.")
            continue

        if estado == "painel":
            tentativas["novo"] += 1
            abas_novo = _visiveis(By.ID, "tabNovoProcesso_lbl") or _visiveis(By.XPATH, xpath_novo)
            if abas_novo:
                try:
                    # ActionChains reproduz o clique fisico que funcionou
                    # manualmente. Nao usa element.click()/JS, que no RichFaces
                    # do TJMA gerou "this.each is not a function".
                    ActionChains(driver).move_to_element(abas_novo[0]).pause(0.4).click().perform()
                    log("  OK: clique fisico no td#tabNovoProcesso_lbl (NOVO PROCESSO) executado.")
                except Exception as e:
                    log(
                        f"  AVISO: clique fisico em NOVO PROCESSO falhou (tentativa {tentativas['novo']}/3): "
                        f"{eproc_peticionar._mensagem_curta(e)}"
                    )
                novo_estado = _aguardar_novo_estado("painel", 8)
                if novo_estado != "painel":
                    continue
            else:
                log(f"  AVISO: td#tabNovoProcesso_lbl nao apareceu na leitura {tentativas['novo']}/3 do Painel.")

            if tentativas["novo"] < 3:
                continue

            # Ultima alternativa segura: a sessao ja esta autenticada e ainda
            # nao existe processo; abre diretamente a mesma tela que o tab abre.
            if url_login_advogado:
                destino = url_novo_processo(url_login_advogado)
                log(f"  RECUPERACAO: 3 cliques no tab falharam; abrindo Cadastro de processo diretamente: {destino}")
                driver.get(destino)
                WebDriverWait(driver, timeout).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, seletor_materia))
                )
                log("  OK: Cadastro de processo do TJMA aberto pela recuperacao direta.")
                return
            raise RuntimeError("PAROU: falha ao abrir NOVO PROCESSO no Painel do TJMA apos 3 tentativas.")

        tentativas["carregando"] += 1
        time.sleep(1)
        if tentativas["carregando"] >= 3:
            raise RuntimeError(
                f"PAROU: tela do PJe-TJMA nao identificada apos 3 leituras (URL: {driver.current_url})."
            )

    raise RuntimeError("PAROU: fluxo inicial do PJe-TJMA excedeu o limite de observacoes sem abrir o Cadastro de processo.")


def abrir_novo_processo(driver, url_login_advogado, uf=None, log=print, timeout=20):
    """
    A partir de uma sessao do PJe ja autenticada (advogado logado no Painel
    do Advogado), navega direto para a tela "Cadastro de processo" e espera
    o campo 'Materia' (primeiro da cascata Materia -> Jurisdicao -> Classe
    judicial) aparecer, confirmando que a tela carregou.
    """
    if (uf or "").upper() == "MA":
        _preparar_tjma_e_abrir_novo_processo(
            driver,
            url_login_advogado=url_login_advogado,
            log=log,
            timeout=timeout,
        )
    else:
        driver.get(url_novo_processo(url_login_advogado))

    WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "select[id$=':areaDireitoCombo']"))
    )
    log(f"  OK: 'Cadastro de processo' aberto - {driver.current_url}")


# Ids de <td>_lbl confirmados ao vivo (nunca inventados) pro ROTULO de
# cada aba do wizard 'Cadastro de processo' - ver ESTRUTURA REAL no
# docstring de _clicar_aba_processo. Diferente dos ids de linha tipo
# 'j_id688:N:tipoDoc' (dinamicos, mudam a cada carregamento - ver
# classificar_anexos), esses vem do id ESTATICO do componente JSF
# (<rich:tab id="tabPartes">) definido na propria pagina do wizard - a
# expectativa e que sejam OS MESMOS em qualquer tribunal do PJe (mesmo
# software CNJ, mesma pagina). 'PARTES' confirmado 2x ao vivo em
# 2026-08-02 (TJBA, dump de DOM via CDP + confirmacao independente do
# usuario inspecionando a tela). Chave: texto normalizado (sem acento/
# maiuscula) do label visivel - so adicionar aqui uma aba depois de
# confirmar o id ao vivo, nunca adivinhar pra uma aba nova sem checar.
IDS_LBL_ABA_PROCESSO = {
    "DADOS INICIAIS": "form_lbl",
    "ASSUNTOS": "assunto_lbl",
    "PARTES": "tabPartes_lbl",
    "CARACTERISTICAS": "processoPrioridadeProcesso_lbl",
    "INCLUIR PETICOES E DOCUMENTOS": "novoAnexo_lbl",
    "PROTOCOLAR INICIAL": "informativo_lbl",
}


ETAPAS_PJE_POR_TAB = {
    "form": "dados_iniciais",
    "assunto": "assuntos",
    "tabpartes": "partes",
    "partes": "partes",
    "processoprioridadeprocesso": "caracteristicas",
    "caracteristicas": "caracteristicas",
    "novoanexo": "documentos",
    "documentos": "documentos",
    "informativo": "protocolar",
    "protocolar": "protocolar",
}


def detectar_etapa_processo(driver):
    """Le a etapa REAL do wizard PJe sem clicar nem presumir o passo anterior.

    A aba ``rich-tab-active`` tem prioridade: o RichFaces troca o conteudo por
    AJAX mas frequentemente deixa a URL parada em ``tab=assunto`` mesmo quando
    o usuario ja esta em Partes/Caracteristicas/Documentos. A query ``tab=`` e
    apenas fallback durante uma reconstrução momentanea do DOM. Esta funcao e
    deliberadamente somente-leitura.
    """
    url = driver.current_url or ""
    url_lower = url.lower()
    if "processo/cadastrar.seam" in url_lower and "processo/update.seam" not in url_lower:
        return "dados_iniciais"

    if "processo/update.seam" in url_lower:
        # O id e a classe destes rotulos foram lidos no DOM real do
        # PJe-TJMA. Nao usa is_displayed() nem XPath generico aqui.
        for rotulo in driver.find_elements(By.CSS_SELECTOR, ".rich-tab-header.rich-tab-active"):
            rotulo_id = (rotulo.get_attribute("id") or "").lower()
            texto = verificar_minuta._sem_acento(rotulo.text or "").strip().upper()
            if rotulo_id == "assunto_lbl" or texto == "ASSUNTOS":
                return "assuntos"
            if rotulo_id == "tabpartes_lbl" or texto == "PARTES":
                return "partes"
            if rotulo_id == "processoprioridadeprocesso_lbl" or texto == "CARACTERISTICAS":
                return "caracteristicas"
            if rotulo_id == "novoanexo_lbl" or texto == "INCLUIR PETICOES E DOCUMENTOS":
                return "documentos"
            if rotulo_id == "informativo_lbl" or texto == "PROTOCOLAR INICIAL":
                return "protocolar"
            if rotulo_id == "form_lbl" or texto == "DADOS INICIAIS":
                return "dados_iniciais"

        tab = (parse_qs(urlparse(url).query).get("tab") or [""])[0].strip().lower()
        if tab in ETAPAS_PJE_POR_TAB:
            return ETAPAS_PJE_POR_TAB[tab]

        marcadores = (
            ("assuntos", "input[id$=':assuntoCompleto']"),
            ("partes", "#addParteA, #addParteP"),
            ("caracteristicas", "#formAdicionarCaracteristicasProcesso\\:valorCausa\\:valorCausaDecoration\\:valorCausa"),
            ("documentos", "#raTipoDocPrincipal\\:0, input.dz-hidden-input, #btn-assinador"),
        )
        for etapa, seletor in marcadores:
            if driver.find_elements(By.CSS_SELECTOR, seletor):
                return etapa
        return "wizard_desconhecido"

    if "quadroaviso/" in url_lower:
        return "quadro_avisos"
    if "painel_usuario/advogado.seam" in url_lower:
        return "painel"
    return "fora_wizard"


def _clicar_aba_processo(driver, texto_aba, log=print, timeout=15):
    """
    Clica numa das abas de nivel superior do wizard 'Cadastro de processo'
    (DADOS INICIAIS/ASSUNTOS/PARTES/CARACTERÍSTICAS/INCLUIR PETIÇÕES E
    DOCUMENTOS/PROTOCOLAR INICIAL) pelo TEXTO visivel - sao abas RichFaces
    (rich:tabPanel), e o conteudo de cada uma (botoes/campos) so existe de
    fato no DOM depois que a aba e ativada.

    Se 'texto_aba' tiver um id confirmado em IDS_LBL_ABA_PROCESSO, usa
    'driver.find_element(By.ID, ...)' direto (mais rapido, sem varrer a
    pagina inteira). Senao, cai na busca generica por texto (ver "ESTRUTURA
    REAL" abaixo) - sempre funciona, so um pouco mais lenta.

    BUG CONFIRMADO AO VIVO 2026-08-02 no PJe-TJPB (1a execucao totalmente
    desacompanhada, cliente Izaque Ferreira Costa Dohler): sem esse clique,
    _abrir_modal_associar_parte tentava achar 'addParteA' e batia em
    "no such element" - o botao so existe depois de entrar na aba PARTES.
    Passou despercebido no mapeamento original do PJe-TJBA porque o
    usuario ja estava navegando manualmente entre as abas enquanto eu
    inspecionava o DOM ao vivo.

    Nunca usa id fixo (as abas nao tiveram id confirmado ao vivo em mais
    de um tribunal, e ids de componente RichFaces ja se mostraram
    instaveis entre sessoes/tribunais - ver classificar_anexos) - busca
    por texto, que e estavel entre tribunais (mesmo software CNJ).
    Comparacao normalizada (sem acento/maiuscula, mesma logica de
    _selecionar_texto_normalizado) pra tolerar pequenas diferencas de
    capitalizacao entre tribunais, ja que isso ainda nao foi confirmado
    ao vivo fora do TJBA/TJPB. Chamar de novo numa aba ja ativa e
    inofensivo (so um clique/espera a mais).

    BUG CONFIRMADO AO VIVO 2026-08-02 (2a tentativa, PJe-TJBA): a 1a
    versao filtrava o XPath com 'normalize-space(text())!=""', mas
    text() em XPath so pega os NOS DE TEXTO DIRETOS do elemento - o
    label da aba do RichFaces fica dentro de um <span> aninhado dentro
    do <a> (ex.: '<a><span>PARTES</span></a>'), entao o <a> nao tem
    texto direto nenhum e era descartado ANTES mesmo de chegar no loop
    Python, fazendo o WebDriverWait sempre estourar timeout (exception
    com Message vazia).

    BUG CONFIRMADO AO VIVO 2026-08-02 (3a tentativa, PJe-TJBA): a 2a
    versao trocou o filtro por 'driver.find_elements(By.XPATH, "//a")' +
    checagem de '.text' em Python, mas bateu no MESMO timeout (Message
    vazia) - forte indicio de que a aba de nivel superior do wizard
    'Cadastro de processo' NAO e um <a> de verdade.

    ESTRUTURA REAL CONFIRMADA AO VIVO 2026-08-02 (inspecao direta do DOM
    via CDP, conectando num Chrome ja aberto travado nessa tela): o PJe
    monta cada aba com TABELAS (nada de <a>). O texto visivel ("Partes")
    fica no <td id="tabPartes_lbl" class="rich-tab-header rich-tab-
    inactive">, mas o onclick que realmente dispara
    'RichFaces.onTabChange'+'A4J.AJAX.Submit' fica varios niveis ACIMA,
    num <table id="tabPartes_shifted" onclick="...">, que por sua vez
    esta DENTRO de outro <td id="tabPartes_cell"> sem onclick nenhum. A
    4a tentativa (JS buscando a/span/li/div/td/button e clicando no
    PRIMEIRO match em ordem de documento) sempre pegava esse <td> mais
    externo (tabPartes_cell) - clique num elemento so dispara onclick de
    si mesmo ou dos ANCESTRAIS (bubbling), nunca de um descendente, entao
    o clique nunca alcancava o onclick real (que fica no meio da arvore).

    CORRIGIDO: acha TODOS os elementos com o texto exato, pega o mais
    ESPECIFICO (menos filhos - o rotulo-folha de verdade) e sobe pelos
    ancestrais com '.closest("[onclick]")' ate achar quem realmente tem
    o handler - clica NELE, nao no rotulo. Depois do clique, CONFIRMA que
    funcionou de verdade checando se a classe do rotulo deixou de conter
    "inactive" (convencao RichFaces confirmada nesse mesmo dump) -
    tenta de novo ate 3x, e desiste com RuntimeError explicito (nunca
    mais um erro generico rio abaixo tipo 'addParteA nao encontrado').

    NUNCA guarda o WebElement do rotulo entre tentativas - o clique
    dispara AJAX que RE-RENDERIZA a barra de abas (confirmado ao vivo:
    'stale element reference' ao tentar reler a classe do rotulo achado
    antes do clique), entao tanto o elemento clicavel quanto a checagem
    de classe sao re-buscados do zero (JS puro, sem WebElement do
    Selenium) a cada tentativa.
    """
    texto_norm = verificar_minuta._sem_acento(texto_aba).strip().upper()

    # Trecho JS compartilhado - NAO tem 'return' proprio de proposito, so
    # deixa 'candidatos' pronto (ordenado do mais especifico/menos filhos
    # pro mais generico) pra quem concatenar decidir o que retornar.
    js_achar_candidatos = """
        const alvo = arguments[0];
        function semAcentoNorm(s) {
            return (s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '')
                .replace(/\\s+/g, ' ').trim().toUpperCase();
        }
        const candidatos = Array.from(document.querySelectorAll('td, span, a, li, div, button'))
            .filter(el => semAcentoNorm(el.textContent) === alvo);
        candidatos.sort((a, b) => a.children.length - b.children.length);
    """

    def _rotulo_por_id_confirmado():
        """Fast-path: retorna o rotulo via id confirmado, ou None (id desconhecido/nao achado - SEMPRE re-busca do zero, nunca cacheia, pra nunca reusar referencia stale)."""
        id_confirmado = IDS_LBL_ABA_PROCESSO.get(texto_norm)
        if not id_confirmado:
            return None
        try:
            return driver.find_element(By.ID, id_confirmado)
        except Exception:
            return None

    def _achar_clicavel(d):
        rotulo = _rotulo_por_id_confirmado()
        if rotulo is not None:
            # O clique JavaScript no RichFaces do TJMA dispara
            # ``this.each is not a function``. O elemento *_shifted e o
            # dono real do onclick; retorna-o sem executar JS da pagina.
            id_rotulo = rotulo.get_attribute("id") or ""
            id_clicavel = id_rotulo[:-4] + "_shifted" if id_rotulo.endswith("_lbl") else ""
            if id_clicavel:
                encontrados = d.find_elements(By.ID, id_clicavel)
                if encontrados:
                    return encontrados[0]
            return rotulo
        return d.execute_script(
            js_achar_candidatos + """
            if (candidatos.length === 0) return null;
            const rotulo = candidatos[0];
            const clicavel = rotulo.closest('[onclick]') || rotulo;
            return (clicavel.offsetParent !== null) ? clicavel : null;
            """,
            texto_norm,
        )

    def _classe_rotulo_atual():
        rotulo = _rotulo_por_id_confirmado()
        if rotulo is not None:
            try:
                return rotulo.get_attribute("class") or ""
            except Exception:
                pass  # ficou stale entre achar e ler - cai pra busca generica abaixo
        resultado = driver.execute_script(
            js_achar_candidatos + "return candidatos.length ? (candidatos[0].className || '') : null;",
            texto_norm,
        )
        return resultado or ""

    classe = ""
    for tentativa in range(1, 4):
        elemento_clicavel = WebDriverWait(driver, timeout).until(_achar_clicavel)
        # Clique fisico, com contexto de evento real. No TJMA, chamar
        # element.click() por JavaScript no componente RichFaces quebra o
        # handler interno com ``this.each is not a function``.
        ActionChains(driver).move_to_element(elemento_clicavel).pause(0.2).click().perform()
        time.sleep(2)
        classe = _classe_rotulo_atual().lower()
        if "inactive" not in classe:
            return
        log(f"  AVISO: clique na aba '{texto_aba}' nao ativou de primeira (tentativa {tentativa}/3) - tentando de novo.")

    raise RuntimeError(
        f"PAROU: cliquei na aba '{texto_aba}' 3x mas ela continua marcada como inativa "
        f"(class='{classe}') - preencher manualmente."
    )


def _preparar_arquivos_upload_pje(caminhos_originais):
    """
    Copia TODOS os arquivos de 'caminhos_originais' (sempre, sem excecao)
    pra um diretorio temporario com nome sanitizado - NUNCA mexe no
    arquivo original do cliente.

    BUG CONFIRMADO AO VIVO 2026-08-02 (cliente Valnei): reaproveitar
    eproc_peticionar._preparar_arquivos_upload direto (que so copia um
    arquivo se o NOME DELE tiver caracter invalido) nao bastou pro PJe -
    a PASTA do cliente em si tem emoji ('🔵') e travessao ('—') no nome,
    entao arquivos com nome de arquivo "limpo" (sem parenteses/acento,
    ex. 'Documento Pessoal - ...pdf') ficavam com o CAMINHO COMPLETO
    ainda apontando pra essa pasta com caracteres especiais. Upload em
    lote de varios arquivos de uma vez (rich:fileUpload de Anexos)
    misturando caminhos de pastas diferentes (uns ja copiados pra um dir
    temporario limpo, outros ainda na pasta original) quebrou o
    send_keys do Selenium com excecao vazia do chromedriver. Esta versao
    SEMPRE copia, sem condicional, garantindo que todo o lote fique no
    mesmo diretorio limpo.
    """
    dir_temp = tempfile.mkdtemp(prefix="pje_upload_")
    caminhos_finais = []
    for caminho in caminhos_originais:
        nome_sanitizado = eproc_peticionar._nome_sanitizado(os.path.basename(caminho))
        novo_caminho = os.path.join(dir_temp, nome_sanitizado)
        shutil.copy2(caminho, novo_caminho)
        caminhos_finais.append(novo_caminho)
    return caminhos_finais


def _digitar_com_mascara(campo, texto, log=print, delay=0.2):
    """
    Digita 'texto' caractere por caractere num campo com mascara JS
    (CPF/CNPJ/CEP do PJe) - BUG CONFIRMADO AO VIVO 2x em 2026-08-02: usar
    send_keys(texto) de uma vez so EMBARALHA os digitos na mascara (ex.:
    '47123407000170' virou '__.___.___/____-47', so os 2 ultimos digitos
    ficaram) porque a mascara nao acompanha a velocidade do Selenium.
    Limpa o campo antes (Ctrl+A + Backspace) - campos ja preenchidos de uma
    tentativa anterior tambem sofrem o mesmo problema se so acrescentar.
    """
    campo.click()
    campo.send_keys(Keys.CONTROL, "a")
    campo.send_keys(Keys.BACK_SPACE)
    time.sleep(0.3)
    for ch in texto:
        campo.send_keys(ch)
        time.sleep(delay)


# ---------------------------------------------------------------------
# Aba "DADOS INICIAIS"
# ---------------------------------------------------------------------

# Valores de TEXTO (nao 'value' numerico) confirmados ao vivo em
# 2026-08-02 pro PJe-TJBA, caso padrao de Ludopatia - reaproveitaveis por
# TEXTO em outros tribunais PJe, ja que Materia/Classe/Assunto sao tabelas
# nacionais do CNJ (diferente do 'value' numerico de cada <option>, que
# MUDA por tribunal e ate por sessao - ver classificar_anexos). Materia
# 'DIREITO CIVIL > RESPONSABILIDADE CIVIL' e uma decisao JURIDICA
# confirmada com o usuario, nao adivinhada - conferir de novo se o caso
# nao for de Ludopatia/dano moral. CONFIRMAR sempre ao vivo em cada novo
# tribunal antes de assumir que os mesmos textos existem.
MATERIA_PADRAO_LUDOPATIA = "DIREITO CIVIL > RESPONSABILIDADE CIVIL"
CLASSE_PADRAO_LUDOPATIA = "PROCEDIMENTO COMUM CÍVEL"
TEXTO_ASSUNTO_PADRAO_LUDOPATIA = "Jogo e Aposta"
CODIGO_ASSUNTO_PADRAO_LUDOPATIA = "9605"


def _selecionar_texto_normalizado(select_el, texto, log, nome_campo):
    """
    Seleciona a opcao de 'select_el' cujo texto bata com 'texto' (exato
    primeiro, cai pra substring so se sobrar uma unica opcao - mesma logica
    ja usada em tj_browser._selecionar_ui_select_esaj e
    eproc_peticionar._selecionar_uf_e_cidade_endereco). Usado em vez de
    'value' numerico porque o 'value' de cada <option> MUDA por tribunal/
    sessao (confirmado ao vivo: 'Procuração' foi value=375 numa leitura e
    value=43 noutra, mesma tela) - o TEXTO e o que se mantem estavel.
    Retorna True se selecionou, False se nao bateu exato nem unico (loga
    AVISO com as opcoes vistas, nunca adivinha).
    """
    texto_norm = verificar_minuta._sem_acento(texto).strip().upper()
    opcoes = [(o.get_attribute("value"), o.text) for o in Select(select_el).options]
    exato = next((v for v, t in opcoes if verificar_minuta._sem_acento(t).strip().upper() == texto_norm), None)
    if exato:
        Select(select_el).select_by_value(exato)
        return True

    substrings = [v for v, t in opcoes if texto_norm in verificar_minuta._sem_acento(t).upper()]
    if len(substrings) == 1:
        Select(select_el).select_by_value(substrings[0])
        return True

    log(f"  AVISO: '{texto}' nao bateu exato nem unico nas opcoes de '{nome_campo}' - "
        f"{len(opcoes)} opcoes vistas: {[t for _, t in opcoes][:30]}")
    return False


def _aguardar_select_populado(driver, css_selector, log, nome_campo, timeout=15, min_opcoes=2):
    """
    Espera um <select> alimentado via AJAX (cascata Materia -> Jurisdicao ->
    Classe judicial da aba DADOS INICIAIS, por ex.) ter pelo menos
    'min_opcoes' <option>s antes de devolver o elemento.

    BUG CONFIRMADO AO VIVO 2026-08-03 (PJe-TJRN, cliente Severino Francisco
    dos Santos Junior): um 'time.sleep' fixo (2s) nao foi suficiente pra
    esse tribunal - o codigo leu o combo de Jurisdicao ainda so com a opcao
    placeholder 'Selecione' (AJAX do servidor mais lento que o esperado
    nessa UF) e falhou a selecao por FALTA DE OPCOES, nao por erro de
    texto/comarca invalida (confirmado inspecionando a mesma aba ao vivo
    depois: o combo tinha 71 opcoes de verdade, incluindo a comarca certa).
    Mesma familia de bug ja visto no PJe-TJBA/TJPB (ver memoria
    'pje_tjba_aprendizado') - pacing de AJAX varia de tribunal pra
    tribunal, nunca confiar num sleep fixo pra combos em cascata.

    Re-busca o elemento a CADA poll (em vez de guardar so uma referencia
    antes de esperar) porque a propria re-renderizacao via AJAX pode trocar
    o elemento de verdade (staleness) - assim tanto faz se o <select>
    original ja estava no DOM (so vazio) ou se e recriado do zero.
    """
    def _pronto(d):
        try:
            el = d.find_element(By.CSS_SELECTOR, css_selector)
        except Exception:
            return False
        return el if len(Select(el).options) >= min_opcoes else False

    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            return WebDriverWait(driver, timeout + (tentativa - 1) * 5).until(_pronto)
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: combo '{nome_campo}' ainda nao populou "
                f"(tentativa {tentativa}/3) - aguardando o AJAX e relendo o elemento."
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        f"PAROU: combo '{nome_campo}' nao populou opcoes apos 3 observacoes "
        f"(ficou so com o placeholder 'Selecione'): {eproc_peticionar._mensagem_curta(ultimo_erro)}"
    )


def _selecionar_select_css_resiliente(
    driver, css_selector, texto, log, nome_campo, timeout=15, min_opcoes=2
):
    """Relocaliza e seleciona um combo PJe ate 3 vezes.

    Alguns tribunais (TJMA confirmado em 2026-08-03) substituem o proprio
    ``<select>`` durante o AJAX. A referencia pode ficar stale entre o fim
    da espera e ``select_by_value``; por isso cada tentativa nasce do DOM.
    """
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            if min_opcoes > 1:
                elemento = _aguardar_select_populado(
                    driver, css_selector, log, nome_campo, timeout=timeout, min_opcoes=min_opcoes
                )
            else:
                elemento = WebDriverWait(driver, timeout).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, css_selector))
                )
            if _selecionar_texto_normalizado(elemento, texto, log, nome_campo):
                return True
            return False
        except StaleElementReferenceException as e:
            ultimo_erro = e
            log(
                f"  AVISO: combo '{nome_campo}' foi recriado pelo AJAX "
                f"(tentativa {tentativa}/3) - relendo o DOM."
            )
            time.sleep(1.5 * tentativa)
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: falha transitória no combo '{nome_campo}' "
                f"(tentativa {tentativa}/3): {eproc_peticionar._mensagem_curta(e)}"
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        f"PAROU: combo '{nome_campo}' falhou apos 3 releituras: "
        f"{eproc_peticionar._mensagem_curta(ultimo_erro)}"
    )


_CACHE_COMARCAS_PJE = {}

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)


def _carregar_comarcas_pje(uf):
    """
    Carrega o mapeamento oficial MUNICIPIO -> COMARCA de
    comarcas_pje/<UF>.json (transcrito da propria pagina/PDF oficial do
    TJ - ex.: comarcas_pje/BA.json veio de
    tjba.jus.br/.../Relacao-Municipios-Comarca.pdf, ver memoria de projeto
    'pje_tjba_aprendizado'). Usado como fallback quando a cidade extraida
    da minuta nao bate direto com nenhuma opcao do combo Jurisdicao -
    municipios pequenos costumam nao ter comarca propria, ficam vinculados
    a comarca-sede de uma regiao (ex.: 'Baixa Grande' -> comarca 'Ipira').

    Retorna {} se ainda nao existir pesquisa feita pra essa UF (a maioria
    dos ~17 estados do PJe ainda nao tem esse arquivo) - nesse caso o
    comportamento e o de sempre, sem fallback (falha pra conclusao
    manual). NUNCA inventa uma comarca que nao esteja nessa fonte oficial.
    """
    uf = (uf or "").strip().upper()
    if uf not in _CACHE_COMARCAS_PJE:
        caminho = os.path.join(BASE_DIR, "comarcas_pje", f"{uf}.json")
        if os.path.exists(caminho):
            with open(caminho, "r", encoding="utf-8") as f:
                dados = json.load(f)
            _CACHE_COMARCAS_PJE[uf] = {k: v for k, v in dados.items() if not k.startswith("_")}
        else:
            _CACHE_COMARCAS_PJE[uf] = {}
    return _CACHE_COMARCAS_PJE[uf]


def _jurisdicao_oficial_por_municipio(uf, municipio):
    """Consulta municipio sem depender de acento, caixa ou pontuacao."""
    municipio_norm = verificar_minuta._sem_acento(municipio or "").strip().upper()
    municipio_norm = municipio_norm.replace("'", "").replace("’", "")
    municipio_norm = re.sub(r"[^A-Z0-9]+", " ", municipio_norm).strip()
    for nome_mapa, jurisdicao in _carregar_comarcas_pje(uf).items():
        nome_norm = verificar_minuta._sem_acento(nome_mapa).strip().upper()
        nome_norm = nome_norm.replace("'", "").replace("’", "")
        nome_norm = re.sub(r"[^A-Z0-9]+", " ", nome_norm).strip()
        if nome_norm == municipio_norm:
            return jurisdicao
    return None


def _validar_forum_justica_comum_tjma(jurisdicao):
    """Impede que o fallback territorial do TJMA escolha JEC/CEJUSC."""
    texto = verificar_minuta._sem_acento(jurisdicao or "").strip().upper()
    if not texto.startswith("FORUM "):
        raise RuntimeError(
            f"PAROU: jurisdicao mapeada para o TJMA nao e um Forum da Justica Comum: '{jurisdicao}'."
        )
    if "JUIZADO" in texto or "CEJUSC" in texto:
        raise RuntimeError(
            f"PAROU: jurisdicao proibida para o rito ordinario no TJMA: '{jurisdicao}'."
        )
    return jurisdicao


def preencher_dados_iniciais(driver, materia_texto, jurisdicao_texto, classe_texto, uf=None, cep=None, log=print, timeout=20):
    """
    Preenche a cascata Materia -> Jurisdicao -> Classe judicial da aba
    "DADOS INICIAIS" e clica em "Incluir", criando o processo (a URL muda
    pra 'Processo/update.seam?idProcesso=<N>&...&tab=assunto').

    Os 3 parametros principais sao o TEXTO visivel da opcao (nao o 'value'
    numerico - ver _selecionar_texto_normalizado). 'jurisdicao_texto'
    normalmente e a cidade do cliente (dados['cidade']) - pra comarcas com
    nome unico isso basta; comarcas com nomenclatura composta (ex.:
    capital com Foro/Regional anexado, como no e-SAJ/eproc-TJSP) podem
    precisar de ajuste fino, ainda nao confirmado ao vivo fora de
    Jequié/BA.

    'uf', se fornecido, habilita um 2o fallback pra Jurisdicao ANTES de
    desistir: se a cidade crua nao bater em nenhuma opcao (municipio sem
    comarca propria), consulta comarcas_pje/<UF>.json (ver
    _carregar_comarcas_pje) pela comarca oficial que atende aquele
    municipio e tenta de novo com esse nome - nunca inventa, so usa dado
    de fonte oficial ja pesquisado.

    'cep', se fornecido, habilita um 3o fallback (mesmo padrao usado em
    eproc_peticionar.preencher_etapa1 e
    projudi_go_peticionar.selecionar_comarca_projudi_go - pedido do
    usuario 2026-08-12 apos falha real no PJe-TJPE, cliente de
    'Dormentes'/PE): resolve o MUNICIPIO OFICIAL do CEP via ViaCEP
    (extrair_endereco.resolver_municipio_por_cep) e tenta de novo tanto o
    nome oficial cru (cobre minuta com nome mal escrito/informal) quanto,
    se ainda nao bater, o mapa comarcas_pje/<UF>.json PARA ESSE nome
    oficial (cobre municipio pequeno sem comarca propria cujo nome na
    minuta nao e identico ao nome oficial do IBGE que o mapa usa como
    chave). So entra em acao se as tentativas com jurisdicao_texto cru
    (com ou sem o mapa oficial) ja tiverem falhado.

    Levanta RuntimeError com mensagem clara se nada bater - nunca segue
    com um valor errado/adivinhado.
    """
    if not _selecionar_select_css_resiliente(
        driver, "select[id$=':areaDireitoCombo']", materia_texto, log, "Materia", timeout, min_opcoes=1
    ):
        raise RuntimeError(f"PAROU: nao consegui selecionar Materia '{materia_texto}' - preencher manualmente.")
    log(f"  OK: Materia = '{materia_texto}'.")

    uf_norm = (uf or "").strip().upper()
    jurisdicao_oficial = _jurisdicao_oficial_por_municipio(uf_norm, jurisdicao_texto)

    # No TJMA a combo de Jurisdicao mistura 112 Foruns com Juizados e
    # CEJUSCs (177 opcoes observadas ao vivo em 03/08/2026). Por isso nao
    # tenta a cidade por substring: resolve antes MUNICIPIO -> FORUM e exige
    # o texto exato da opcao de Justica Comum.
    if uf_norm == "MA" and jurisdicao_oficial:
        jurisdicao_usada = _validar_forum_justica_comum_tjma(jurisdicao_oficial)
        if not _selecionar_select_css_resiliente(
            driver, "select[id$=':jurisdicaoCombo']", jurisdicao_usada, log, "Jurisdicao", timeout
        ):
            raise RuntimeError(
                f"PAROU: o Forum oficial de '{jurisdicao_texto}' ('{jurisdicao_usada}') "
                "nao apareceu entre as opcoes atuais do PJe-TJMA."
            )
        log(
            f"  OK: municipio '{jurisdicao_texto}' -> Jurisdicao '{jurisdicao_usada}' "
            "(mapa oficial TJMA + comparacao com a combo real)."
        )
    else:
        jurisdicao_usada = jurisdicao_texto
        if not _selecionar_select_css_resiliente(
            driver, "select[id$=':jurisdicaoCombo']", jurisdicao_texto, log, "Jurisdicao", timeout
        ):
            jurisdicao_usada = None
            if jurisdicao_oficial and jurisdicao_oficial != jurisdicao_texto and _selecionar_select_css_resiliente(
                driver, "select[id$=':jurisdicaoCombo']", jurisdicao_oficial, log, "Jurisdicao", timeout
            ):
                jurisdicao_usada = jurisdicao_oficial
                log(f"  OK: '{jurisdicao_texto}' nao tem comarca propria - usada a comarca oficial "
                    f"'{jurisdicao_oficial}' (comarcas_pje/{uf_norm}.json).")

            # 3o fallback (ver docstring): municipio oficial do CEP via
            # ViaCEP - so tenta se ainda nao achou nada acima.
            if not jurisdicao_usada and cep:
                municipio_cep = extrair_endereco.resolver_municipio_por_cep(cep, log=log)
                if municipio_cep and verificar_minuta._sem_acento(municipio_cep).upper() != verificar_minuta._sem_acento(jurisdicao_texto).upper():
                    if _selecionar_select_css_resiliente(
                        driver, "select[id$=':jurisdicaoCombo']", municipio_cep, log, "Jurisdicao", timeout
                    ):
                        jurisdicao_usada = municipio_cep
                        log(f"  OK: Jurisdicao casada pelo municipio oficial do CEP {cep} (ViaCEP): "
                            f"'{municipio_cep}' (minuta descrevia a cidade como '{jurisdicao_texto}').")
                    else:
                        jurisdicao_oficial_cep = _jurisdicao_oficial_por_municipio(uf_norm, municipio_cep)
                        if jurisdicao_oficial_cep and _selecionar_select_css_resiliente(
                            driver, "select[id$=':jurisdicaoCombo']", jurisdicao_oficial_cep, log, "Jurisdicao", timeout
                        ):
                            jurisdicao_usada = jurisdicao_oficial_cep
                            log(f"  OK: municipio oficial do CEP {cep} ('{municipio_cep}') nao tem comarca "
                                f"propria - usada a comarca oficial '{jurisdicao_oficial_cep}' "
                                f"(comarcas_pje/{uf_norm}.json).")

            if not jurisdicao_usada:
                raise RuntimeError(f"PAROU: nao consegui selecionar Jurisdicao '{jurisdicao_texto}' - preencher manualmente.")
        else:
            log(f"  OK: Jurisdicao = '{jurisdicao_usada}'.")

    if not _selecionar_select_css_resiliente(
        driver, "select[id$=':classeJudicialCombo']", classe_texto, log, "Classe judicial", timeout
    ):
        raise RuntimeError(f"PAROU: nao consegui selecionar Classe judicial '{classe_texto}' - preencher manualmente.")
    log(f"  OK: Classe judicial = '{classe_texto}'.")
    # Faltava esse sleep (so os 2 selects anteriores tinham) - confirmado ao
    # vivo 2026-08-02 no PJe-TJPB: clicar Incluir logo em seguida bateu em
    # "element click intercepted" (rich-mp-container ainda cobrindo a tela,
    # AJAX da selecao de Classe ainda em andamento) - mesma causa raiz do
    # "BUG GRAVE" de corrida de AJAX ja documentado nos Anexos (ver
    # memoria 'pje_tjba_aprendizado').
    time.sleep(2)

    ultimo_erro = None
    for tentativa in range(1, 4):
        # Se o clique anterior funcionou mas apenas a espera falhou, nao
        # clica de novo: reconhece a URL de edicao e segue em seguranca.
        if "Processo/update.seam" in driver.current_url:
            log(f"  OK: processo criado - {driver.current_url}")
            return
        try:
            botao = WebDriverWait(driver, timeout).until(
                EC.element_to_be_clickable((By.ID, "processoTrfForm:incluiProcessoButton"))
            )
            try:
                botao.click()
            except (ElementClickInterceptedException, ElementNotInteractableException):
                driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].click();", botao)
            WebDriverWait(driver, timeout).until(lambda d: "Processo/update.seam" in d.current_url)
            log(f"  OK: processo criado - {driver.current_url}")
            return
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: botao Incluir nao confirmou a criacao "
                f"(tentativa {tentativa}/3): {eproc_peticionar._mensagem_curta(e)}"
            )
            time.sleep(1.5 * tentativa)
    raise RuntimeError(
        "PAROU: PJe nao confirmou a criacao do processo apos 3 tentativas: "
        f"{eproc_peticionar._mensagem_curta(ultimo_erro)}"
    )


# ---------------------------------------------------------------------
# Aba "ASSUNTOS"
# ---------------------------------------------------------------------

# Id nacional (RichFaces) da TABELA DE RESULTADOS da busca de Assuntos -
# confirmado ao vivo 2026-08-03 (PJe-TJRN): usar um seletor generico demais
# ('table tbody tr', sem escopo) batia PRIMEIRO numa <tr> vazia de um modal
# de status escondido (existe na pagina o tempo todo, antes de qualquer
# busca), fazendo o WebDriverWait "achar" resultado instantaneamente sem
# nunca ter esperado a tabela de verdade renderizar - e o scan por
# palavra-chave perdia tempo varrendo dezenas de <tr> de layout
# irrelevantes (abas ocultas, sliders, outros modais). Escopar em
# '#r_processoAssuntoListList' (o mesmo prefixo do formulario de busca,
# 'r_processoAssuntoListSearchForm' - ambos parte do mesmo componente
# padrao nacional do PJe) resolve os dois problemas de uma vez.
ID_TABELA_RESULTADO_ASSUNTO = "r_processoAssuntoListList"


def _linhas_dados_resultado_assunto(driver, timeout=15):
    """Espera a tabela de resultados de Assuntos aparecer e devolve so as <tr> de DADOS (exclui cabecalho/rodape)."""
    WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, f"#{ID_TABELA_RESULTADO_ASSUNTO} tbody tr.rich-table-row"))
    )
    return driver.find_elements(By.CSS_SELECTOR, f"#{ID_TABELA_RESULTADO_ASSUNTO} tbody tr.rich-table-row")


def _linha_resultado_assunto_por_codigo(driver, codigo, timeout=15):
    """Acha a <tr> de dados da tabela de resultados de Assuntos cujo Cod. seja exatamente 'codigo'."""
    linhas = _linhas_dados_resultado_assunto(driver, timeout=timeout)
    for tr in linhas:
        # A 1a <td> e o icone de acao (celula vazia, ver
        # buscar_e_incluir_assunto_ludopatia), nao o codigo - pega a 1a
        # celula com texto de verdade em vez de assumir indice fixo.
        codigo_linha = next((c.text.strip() for c in tr.find_elements(By.TAG_NAME, "td") if c.text.strip()), None)
        if codigo_linha == str(codigo):
            return tr
    raise NoSuchElementException(f"codigo '{codigo}' nao encontrado nos resultados de Assuntos")


def buscar_e_incluir_assunto(driver, texto_busca, codigo_esperado, log=print, timeout=15):
    """
    Busca 'texto_busca' no campo Assunto da aba ASSUNTOS, e inclui o
    resultado cujo codigo seja 'codigo_esperado' (clicando no link
    <a title="Adicionar"> daquela linha - NAO clicar no texto do assunto,
    isso nao faz nada).

    MESMA ARMADILHA do eproc (ver eproc_peticionar.TEXTO_ASSUNTO): nos
    "pasta" da arvore de assuntos (ex. 'Indenizacao por Dano Moral (10433)')
    NAO sao inclutiveis - so os filhos-folha aparecem nos resultados de
    busca. Por isso 'codigo_esperado' deve ser sempre o codigo de uma
    FOLHA, nunca de uma pasta (confirmar buscando o codigo isolado no campo
    'Codigo' antes de assumir - 0 resultados = e pasta, nao folha).

    Retorna True se incluiu, False se o codigo nao apareceu nos resultados
    (nunca inclui o primeiro resultado "no chute").
    """
    # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB): 'no such
    # element' pro campo de busca logo apos 'processo criado' - a aba
    # ASSUNTOS as vezes ainda nao tinha terminado de renderizar (mesma
    # causa raiz de pacing de sempre). Corrigido pra esperar de verdade
    # (WebDriverWait) em vez de find_element direto.
    campo = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "input[id$=':assuntoCompleto']"))
    )
    campo.clear()
    campo.send_keys(texto_busca)

    form = campo.find_element(By.XPATH, "ancestor::form[1]")
    form.find_element(By.XPATH, ".//input[@value='Pesquisar']").click()
    time.sleep(1.5)

    try:
        tr = _linha_resultado_assunto_por_codigo(driver, codigo_esperado, timeout=timeout)
    except Exception:
        log(f"  AVISO: codigo de assunto '{codigo_esperado}' nao encontrado buscando '{texto_busca}' "
            "(pode ser um no-pasta, nao uma folha - conferir arvore manualmente).")
        return False

    tr.find_element(By.CSS_SELECTOR, "a[title='Adicionar']").click()
    time.sleep(1.5)
    log(f"  OK: assunto '{texto_busca}' (codigo {codigo_esperado}) incluido como Assunto Principal.")
    return True


def _linha_resultado_assunto_por_palavra_chave(driver, palavras_chave, timeout=15):
    """
    Acha a primeira <tr> da tabela de resultados de Assuntos cujo texto
    contenha QUALQUER uma das 'palavras_chave' (comparacao normalizada,
    sem acento/maiuscula) - fallback generico pra quando nao se sabe de
    antemao o codigo exato da folha certa (a arvore de Assuntos varia por
    tribunal - ver buscar_e_incluir_assunto_ludopatia). Espera pelo menos
    a tabela de resultados aparecer antes de escanear. Retorna None
    (nunca levanta excecao) se nao achar nenhuma linha ou nenhum match.
    """
    try:
        linhas = _linhas_dados_resultado_assunto(driver, timeout=timeout)
    except Exception:
        return None
    palavras_norm = [verificar_minuta._sem_acento(p).upper() for p in palavras_chave]
    for tr in linhas:
        texto_norm = verificar_minuta._sem_acento(tr.text).upper()
        if any(p in texto_norm for p in palavras_norm):
            return tr
    return None


# Ordem universal de assunto dos casos de Ludopatia (todos os PJes): Jogo
# primeiro; Dano material somente como fallback. Cada termo traz tambem as
# palavras que DEVEM existir na linha escolhida, para nunca clicar no
# primeiro resultado da tabela sem validar seu conteudo.
BUSCAS_ASSUNTO_LUDOPATIA = (
    ("Jogo e aposta", ("JOGO", "APOSTA")),
    ("Jogo", ("JOGO", "APOSTA")),
    ("Dano material", ("DANO MATERIAL",)),
)
TERMOS_BUSCA_ASSUNTO_LUDOPATIA = [termo for termo, _ in BUSCAS_ASSUNTO_LUDOPATIA]


def buscar_e_incluir_assunto_ludopatia(driver, log=print, timeout=15):
    """
    Inclui Jogo/Aposta como prioridade. Somente se as buscas de Jogo nao
    encontrarem uma folha incluitivel, tenta Dano material. Nunca clica o
    primeiro resultado as cegas: a linha deve conter as palavras esperadas
    para a etapa atual.

    Retorna True se incluiu, False se NENHUM dos termos trouxe resultado
    utilizavel (preencher manualmente - nunca insiste infinitamente).
    """
    for termo, palavras_esperadas in BUSCAS_ASSUNTO_LUDOPATIA:
        campo = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "input[id$=':assuntoCompleto']"))
        )
        campo.clear()
        campo.send_keys(termo)
        form = campo.find_element(By.XPATH, "ancestor::form[1]")
        form.find_element(By.XPATH, ".//input[@value='Pesquisar']").click()
        time.sleep(1.5)

        tr = _linha_resultado_assunto_por_palavra_chave(
            driver, palavras_esperadas, timeout=timeout
        )
        if tr is None:
            log(
                f"  AVISO: busca por '{termo}' nao trouxe resultado com "
                f"{list(palavras_esperadas)} no texto - tentando o proximo termo."
            )
            continue

        # CONFIRMADO AO VIVO 2026-08-03 (PJe-TJRN): a 1a <td> da linha e o
        # icone de acao (celula vazia), nao o codigo - pega a 1a celula com
        # texto de verdade em vez de assumir indice fixo (mais robusto se
        # a ordem das colunas variar entre tribunais).
        celulas = tr.find_elements(By.TAG_NAME, "td")
        codigo_incluido = next((c.text.strip() for c in celulas if c.text.strip()), "?")
        texto_assunto_incluido = " ".join(tr.text.split())
        tr.find_element(By.CSS_SELECTOR, "a[title='Adicionar']").click()
        WebDriverWait(driver, timeout).until(
            lambda d: assunto_associado_ja_existe(d)
        )
        log(
            f"  OK: assunto confirmado na tabela de associados antes de avancar: "
            f"codigo {codigo_incluido}, busca '{termo}', linha "
            f"'{texto_assunto_incluido}'."
        )
        return True

    log(
        "  AVISO: nao encontrei Jogo/Aposta e o fallback Dano material "
        "tambem nao existe - preencher manualmente."
    )
    return False


def assunto_associado_ja_existe(driver):
    """Confirma se a tabela ESQUERDA de assuntos associados ja tem dados.

    Em uma retomada, qualquer assunto que o usuario tenha associado
    manualmente deve ser respeitado. Cabecalho/rodape nao contam como dado.
    """
    return bool(
        driver.find_elements(
            By.CSS_SELECTOR,
            "#l_processoAssuntoListList\\:tb > tr.rich-table-row",
        )
    )


# ---------------------------------------------------------------------
# Aba "PARTES"
# ---------------------------------------------------------------------

# Nomenclatura CNJ classica (CPC) - texto das opcoes de "Tipo da Parte" que
# apareceram no PJe-TJBA pra Procedimento Comum Civel. Selecionadas por
# TEXTO (nao 'value', que muda por tribunal/sessao - ver
# _selecionar_texto_normalizado). Podem nao existir em outra Classe
# Judicial (ver pje_tjba_aprendizado: a lista varia por polo/classe) -
# confirmar ao vivo antes de assumir.
TIPO_PARTE_AUTOR_PADRAO = "AUTOR"
TIPO_PARTE_REU_PADRAO = "REU"


def _abrir_modal_associar_parte(driver, id_botao_polo, tipo_parte_texto, log=print, timeout=15):
    """
    Clica no botao '+ Parte' do polo (id_botao_polo: 'addParteA'=Polo Ativo,
    'addParteP'=Polo Passivo) e seleciona 'Tipo da Parte' (por TEXTO, ver
    _selecionar_texto_normalizado) no select que aparece no modal "Associar
    parte ao processo" (1 Passo -> Tipo de Vinculacao). O select do modal
    nao tem id fixo previsivel - pega o ULTIMO select dentro de
    'div.rich-mpnl-content' (o modal mais recentemente aberto).

    Clique via JS (nao .click() do Selenium) - BUG CONFIRMADO AO VIVO
    2026-08-02: um aviso 'alert-warning' deixado na tela por uma etapa
    anterior que falhou silenciosamente (endereco sem Bairro/Logradouro -
    ver adicionar_endereco_por_cep) sobrepos o botao 'addParteP' e o
    clique nativo bateu em "element click intercepted". O clique via JS
    dispara o evento direto no elemento, sem depender de coordenadas de
    tela nem de nada sobreposto por cima estar fora do caminho.
    """
    _clicar_aba_processo(driver, "PARTES", log=log, timeout=timeout)
    botao = driver.find_element(By.ID, id_botao_polo)
    driver.execute_script("arguments[0].click();", botao)
    time.sleep(2)

    sel_el = WebDriverWait(driver, timeout).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, "div.rich-mpnl-content select")[-1]
    )
    if not _selecionar_texto_normalizado(sel_el, tipo_parte_texto, log, "Tipo da Parte"):
        raise RuntimeError(f"PAROU: nao consegui selecionar Tipo da Parte '{tipo_parte_texto}' - preencher manualmente.")
    time.sleep(2)


def adicionar_autor_pessoa_fisica(driver, tipo_parte_texto, cpf, log=print, timeout=15):
    """
    Adiciona uma parte Pessoa Fisica (ex.: TIPO_PARTE_AUTOR_PADRAO no Polo
    Ativo) via CPF. Pessoa Fisica ja vem selecionada por padrao no modal
    (radio 'Fisica').

    A integracao automatica da base nacional do PJe preenche 'Nome civil'
    sozinha ao pesquisar o CPF - nunca sobrescrever isso (mesma filosofia
    do e-SAJ/eproc). Clica 'Confirmar' ao final, deixando o driver na tela
    "2o Passo - Complementacao do cadastro" (endereco/documentos ainda
    precisam ser preenchidos por quem chama, ver
    adicionar_endereco_por_cep/incluir_documento_identificacao_rg, ou usar
    adicionar_autor_completo que ja faz tudo isso).
    """
    _abrir_modal_associar_parte(driver, "addParteA", tipo_parte_texto, log=log, timeout=timeout)

    # Id real confirmado ao vivo: 'preCadastroPessoaFisicaForm:preCadastroPessoaFisica_nrCPFDecoration:
    # preCadastroPessoaFisica_nrCPF' - usa sufixo '_nrCPF' (mesmo padrao do campo CNPJ, que termina em
    # '_nrCPJ' - ver adicionar_reu_pessoa_juridica) em vez do prefixo completo, que pode variar por tribunal.
    campo_cpf = driver.find_element(By.CSS_SELECTOR, "input[id$='_nrCPF']")
    _digitar_com_mascara(campo_cpf, re.sub(r"\D", "", cpf), log=log)
    time.sleep(0.5)

    form = campo_cpf.find_element(By.XPATH, "ancestor::form[1]")
    form.find_element(By.XPATH, ".//input[@value='Pesquisar']").click()
    time.sleep(2)
    log(f"  OK: CPF {cpf} pesquisado - integracao automatica preencheu o Nome civil.")

    driver.find_element(By.XPATH, "//input[@value='Confirmar']").click()
    # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB): mesmo com o
    # WebDriverWait(15s) que adicionar_autor_completo ja usa antes de
    # clicar na sub-aba seguinte (Documentos de Identificacao/Enderecos),
    # o id (confirmado correto, o mesmo em TJBA e TJPB) ainda nao existia
    # apos 15s - a tela "2o Passo - Complementacao do cadastro" as vezes
    # demora mais que isso pra terminar de renderizar depois do Confirmar
    # (mesma causa raiz do "MISTERIO RESOLVIDO" de ontem - servidor do
    # PJe fica instavel/lento sob AJAX em sequencia rapida). Aumentado
    # esse sleep de 2s pra 6s como buffer extra antes mesmo do
    # WebDriverWait começar.
    time.sleep(6)
    log("  OK: cadastro confirmado - na tela de Complementacao do cadastro.")


def incluir_documento_identificacao_rg(driver, nome_completo, numero_rg, uf_emissora, log=print, timeout=15):
    """
    Na sub-aba "DOCUMENTOS DE IDENTIFICACAO" (2o Passo do modal de Parte),
    inclui um RG como documento principal. Precisa estar nessa sub-aba
    (clicar em '...pessoaDocumentoIdentificacaoRichTab_lbl' antes, se
    ainda nao estiver).

    BUG CONFIRMADO AO VIVO 2026-08-03: usava 'select_by_value("289")'
    fixo pro 'RG' - exatamente o mesmo tipo de erro ja corrigido noutros
    combos hoje (o 'value' numerico muda por sessao/tribunal, so o TEXTO
    e estavel). Bateu "Cannot locate option with value: 289" ao tentar
    readicionar o autor do Valnei apos o protocolo ter sido rejeitado (ver
    memoria de projeto 'pje_tjba_aprendizado') - passou despercebido ate
    agora porque as tentativas anteriores nunca precisaram READICIONAR um
    autor na mesma sessao. Corrigido pra selecionar por texto ('RG'),
    mesmo padrao de _selecionar_texto_normalizado usado em todo o resto.
    """
    driver.find_element(By.ID, "formInserirParteProcesso:formPessoaDocumento:nome:nomeDecoration:nome").send_keys(nome_completo)

    sel_tipo_doc = driver.find_element(
        By.ID, "formInserirParteProcesso:formPessoaDocumento:tipoDocumento:tipoDocumentoDecoration:tipoDocumento"
    )
    if not _selecionar_texto_normalizado(sel_tipo_doc, "RG", log, "Tipo do documento"):
        raise RuntimeError("PAROU: nao consegui selecionar 'RG' no Tipo de documento - preencher manualmente.")
    time.sleep(1)

    campo_numero = driver.find_element(
        By.ID,
        "formInserirParteProcesso:formPessoaDocumento:tipoDocumento:tipoDocumentomascaraNumeroDocumento:tipoDocumentonumeroDocumento",
    )
    campo_numero.send_keys(numero_rg)

    sel_estado = Select(driver.find_element(
        By.ID, "formInserirParteProcesso:formPessoaDocumento:tipoDocumento:tipoDocumentoestadoDecoration:tipoDocumentoestado"
    ))
    encontrado = False
    for o in sel_estado.options:
        if uf_emissora.upper() in o.text.upper():
            sel_estado.select_by_value(o.get_attribute("value"))
            encontrado = True
            break
    if not encontrado:
        log(f"  AVISO: UF emissora '{uf_emissora}' nao encontrada no combo Estado - RG fica sem Estado definido.")

    chk_principal = driver.find_element(
        By.ID, "formInserirParteProcesso:formPessoaDocumento:documentoPrincipal:documentoPrincipalDecoration:documentoPrincipal"
    )
    driver.execute_script("arguments[0].click();", chk_principal)
    time.sleep(0.5)

    driver.find_element(By.XPATH, "//div[contains(@id,'formPessoaDocumento')]//input[@value='Incluir']").click()
    time.sleep(2)
    log(f"  OK: RG {numero_rg} ({uf_emissora}) incluido como documento principal.")


def adicionar_endereco_por_cep(driver, cep, numero, bairro=None, logradouro=None, log=print, timeout=15):
    """
    Na sub-aba "ENDERECOS" (2o Passo do modal de Parte), preenche o CEP e
    seleciona a sugestao do RichFaces Suggestion (minChars=9) que aparece
    depois de ~1-2s - CONFIRMADO AO VIVO: digitar+TAB NAO funciona aqui (o
    onchange do campo so dispara AJAX quando o campo fica vazio, logica
    invertida) - e obrigatorio clicar na sugestao pra Estado/Cidade/Bairro/
    Logradouro serem preenchidos. Depois preenche 'Numero' (nao vem do
    CEP) e clica Incluir.

    'bairro'/'logradouro' (extraidos da minuta - ver
    extrair_endereco.extrair_endereco_e_uf_de_texto) sao usados como
    FALLBACK MANUAL: CEPs genericos de cidade inteira (municipios
    pequenos sem CEP por rua) deixam os campos Bairro*/Logradouro*
    (obrigatorios) vazios mesmo depois de clicar a sugestao - confirmado
    ao vivo 2026-08-02, ids reais via inspecao direta do DOM (CDP):
    'input[id$=":cadastroPartePessoaEndereconomeBairro"]' e
    '...Logradouro'. Mesma logica ja usada no eproc pro mesmo tipo de CEP
    (ver eproc_peticionar._incluir_endereco_pessoa) - NUNCA inventa, so
    usa dado real ja extraido do texto da propria minuta; se nao vier
    nenhum dos dois, os campos ficam vazios mesmo (a verificacao final
    abaixo pega isso e retorna False).

    BUG CONFIRMADO AO VIVO 2026-08-02 (cliente Valnei, CEP generico
    44620-000 de Baixa Grande/BA): clicar direto na
    'colunaSugestaoEnderecoLogradouro' bateu em "element not
    interactable" - a coluna Logradouro fica VAZIA nesse tipo de CEP (so
    aparece "BAIXA GRANDE - BA" na sugestao, sem rua/bairro), entao a
    span fica com largura/altura zero (sem texto) e nao e clicavel, mesmo
    a LINHA inteira da sugestao estando visivel e clicavel normalmente.
    Corrigido: acha QUALQUER coluna da sugestao (Logradouro, Bairro ou
    Municipio - contanto que tenha texto) e clica no CONTAINER da linha
    inteira ('tr' mais proximo, ou a propria span se nao achar 'tr'), via
    JS - nunca na coluna especifica, que pode estar vazia dependendo do
    CEP.

    BUG GRAVE CONFIRMADO AO VIVO 2026-08-02 (mesma sessao, MESMO cliente):
    antes desta correcao, clicar 'Incluir' com Bairro/Logradouro vazios
    NAO incluia o endereco de verdade (a funcao reportava 'OK' mesmo
    assim - nunca verificava) - ficava o aviso 'Selecione ao menos um
    endereço para utilizar no processo.' preso na tela (0 resultados na
    tabela de Enderecos), que depois ATRAPALHOU o proximo clique
    ('+Parte' do Polo Passivo, addParteP) por sobrepor o botao
    ('element click intercepted'). Corrigido com o fallback manual acima
    + verificacao real apos o Incluir (ver abaixo) - nunca mais reporta
    OK sem confirmar que o aviso sumiu.
    """
    try:
        campo_cep = WebDriverWait(driver, 5).until(
            EC.presence_of_element_located((By.XPATH, "//input[contains(@id,'CEP') or contains(@id,'cep')]"))
        )
    except Exception:
        # CONFIRMADO AO VIVO 2026-08-03 (PJe-TJPA, cliente Lueryson Cardoso
        # da Cunha): esse tribunal nao tem NENHUM campo de CEP inline na
        # aba ENDERECOS - so um botao 'PESQUISAR CEP' que abre um modal
        # separado ('PESQUISAR ENDEREÇO'). Delega pro fluxo alternativo em
        # vez de falhar (ver _adicionar_endereco_via_modal_pesquisa).
        log("  AVISO: campo de CEP inline nao existe nesta tela - usando o fluxo alternativo via modal 'PESQUISAR ENDEREÇO' (padrao visto no TJPA).")
        return _adicionar_endereco_via_modal_pesquisa(driver, cep, numero, bairro, logradouro, log, timeout)

    def _buscar_sugestao(cep_tentativa):
        _digitar_com_mascara(
            campo_cep, re.sub(r"\D", "", cep_tentativa), log=log, delay=0.2
        )
        time.sleep(2.5)
        sugestoes = driver.find_elements(
            By.XPATH,
            "//span[contains(@id,'colunaSugestaoEndereco') and normalize-space(text())!='']",
        )
        return sugestoes[0] if sugestoes else None

    cep_usado = cep
    sugestao = _buscar_sugestao(cep_usado)
    if sugestao is None:
        cep_000 = extrair_endereco.cep_com_final_000(cep)
        if cep_000:
            log(
                f"  AVISO: nenhuma sugestão para o CEP {cep}; "
                f"tentando CEP-base {cep_000}."
            )
            cep_usado = cep_000
            sugestao = _buscar_sugestao(cep_usado)
    if sugestao is None:
        log(
            f"  AVISO: nenhuma sugestao de endereco apareceu nem para '{cep}' "
            f"nem para '{cep_usado}' - preencher manualmente."
        )
        return False
    linha_sugestao = driver.execute_script(
        "return arguments[0].closest('tr') || arguments[0];", sugestao
    )
    driver.execute_script("arguments[0].click();", linha_sugestao)
    time.sleep(1.5)

    # O clique na seta dispara AJAX e os campos aparecem antes de ficarem
    # realmente interagiveis (TJPA: ElementNotInteractableException ao
    # digitar imediatamente). Relocaliza e espera existir no DOM primeiro
    # (presence, nao clickable - ver bug abaixo) antes de decidir se
    # precisa digitar algo.
    #
    # BUG REAL confirmado ao vivo 2026-08-14 (PJe-TJDFT, cliente Adriano
    # Farias Souza Cavalcante): quando a sugestao do CEP preenche
    # Bairro/Logradouro sozinha, esse tribunal deixa os 2 campos
    # "disabled" (confirmado via inspecao direta do DOM). Um campo
    # disabled NUNCA fica "clickable" pro Selenium - esperar
    # element_to_be_clickable aqui incondicionalmente travava os 15s
    # inteiros ate estourar TimeoutException (sem mensagem nenhuma - daí
    # o "Message: " vazio no log/MessageBox, nada a ver com o bug do
    # botao Vincular corrigido antes). Agora so espera "clickable" se o
    # campo realmente estiver vazio (precisa digitar) - se ja veio
    # preenchido (mesmo disabled), pula direto.
    campo_bairro = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconomeBairro']"))
    )
    if not campo_bairro.get_attribute("value") and bairro:
        campo_bairro = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconomeBairro']"))
        )
        campo_bairro.send_keys(bairro)
        log(f"  AVISO: CEP {cep_usado} nao trouxe Bairro (comum em CEP generico de cidade pequena) - "
            f"preenchido manualmente com '{bairro}' (extraido da minuta).")

    campo_logradouro = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconomeLogradouro']"))
    )
    if not campo_logradouro.get_attribute("value") and logradouro:
        campo_logradouro = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconomeLogradouro']"))
        )
        campo_logradouro.send_keys(logradouro)
        log(f"  AVISO: CEP {cep_usado} nao trouxe Logradouro - preenchido manualmente com "
            f"'{logradouro}' (extraido da minuta).")

    if numero:
        campo_numero = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconumeroEndereco']"))
        )
        campo_numero.send_keys(str(numero))

    driver.find_element(By.XPATH, "//input[@value='Incluir']").click()
    time.sleep(2)

    # BUG CONFIRMADO AO VIVO 2026-08-02: se o CPF/CNPJ dessa parte ja tiver
    # um endereco cadastrado com o MESMO CEP (base NACIONAL do PJe - pode
    # vir de um caso anterior desse mesmo cliente em qualquer tribunal),
    # aparece um modal de confirmacao "Já existe um endereço com o mesmo
    # CEP cadastrado para este CPF/CNPJ... Confirmar?" (ids confirmados
    # via CDP: 'confirmForm:yesCommandButton'/'confirmForm:noCommandButton')
    # que PRECISA ser resolvido antes de continuar - senao a mascara do
    # modal fica sobrepondo a tela e intercepta o PROXIMO clique (ex.:
    # 'Vincular parte ao processo', "element click intercepted"). Clica
    # 'Sim' (confirma usar esse endereco mesmo sendo duplicado - e o
    # endereco certo, extraido da minuta, so ja existe de outra vez).
    try:
        botao_sim = WebDriverWait(driver, 3).until(
            EC.visibility_of_element_located((By.ID, "confirmForm:yesCommandButton"))
        )
        log(f"  AVISO: CEP {cep_usado} ja tinha um endereco cadastrado pra esse CPF/CNPJ (base nacional do PJe) - "
            "confirmando duplicata (clicando 'Sim').")
        driver.execute_script("arguments[0].click();", botao_sim)
        time.sleep(1.5)
    except Exception:
        pass  # nao apareceu confirmacao de duplicata - segue normal

    aviso_bloqueado = driver.execute_script(
        "return Array.from(document.querySelectorAll('dt')).some("
        "el => el.textContent.includes('Selecione ao menos um endereço'));"
    )
    if aviso_bloqueado:
        log(f"  AVISO: endereco do CEP {cep_usado} NAO foi incluido de verdade (aviso 'Selecione ao menos um "
            "endereço' continua na tela, provavelmente Bairro/Logradouro obrigatorios ainda vazios) - "
            "preencher manualmente.")
        return False

    log(f"  OK: endereco do CEP {cep_usado} incluido.")
    return True


def _adicionar_endereco_via_modal_pesquisa(driver, cep, numero, bairro, logradouro, log, timeout=15):
    """
    Fluxo ALTERNATIVO de endereco via o botao 'PESQUISAR CEP' - usado
    quando a tela nao tem nenhum campo de CEP inline (ver
    adicionar_endereco_por_cep). CONFIRMADO AO VIVO 2026-08-03 (PJe-TJPA,
    cliente Lueryson Cardoso da Cunha, Tailandia/PA): esse botao abre um
    modal 'PESQUISAR ENDEREÇO' com UM UNICO campo de busca livre (aceita
    CEP, logradouro OU bairro) + tabela de resultados com um link
    'Adicionar' por linha.

    A BUSCA E SEMPRE FEITA PELO CEP (numerico), NUNCA por texto
    (logradouro/bairro) - confirmado ao vivo que buscar por texto NAO fica
    restrito a cidade do cliente: pesquisar 'Jatoba' pra um cliente de
    Tailandia/PA trouxe bairros 'Jatobá' de Vitoria da Conquista/BA,
    Petrolina/PE e Londrina/PR (busca NACIONAL por nome, nada a ver com o
    cliente) - clicar em qualquer um desses resultados por engano botaria
    um endereço errado, de outro estado, no processo. O CEP pelo menos fica
    escopado a cidade certa, mesmo quando generico (CEP de cidade inteira,
    sem rua especifica - comum em municipios pequenos, mesmo padrao ja
    visto no eproc/TJBA/TJPB/TJRN).

    Depois de clicar 'Adicionar' na 1a linha de resultado (pra um CEP
    generico de cidade, todas as linhas sao identicas/vazias - tanto faz
    qual), Estado/Cidade vem preenchidos (desabilitados, nao precisam de
    edicao) e Bairro/Logradouro/Numero/Complemento passam de DESABILITADOS
    pra HABILITADOS mas VAZIOS - preenchidos manualmente com os dados da
    minuta, mesmo fallback ja usado no fluxo de CEP inline.
    """
    campos_modal_aberto = driver.find_elements(
        By.XPATH, "//div[contains(@id,'mpSelecionadorFrom')]//input[@type='text']"
    )
    campos_modal_aberto = [c for c in campos_modal_aberto if c.is_displayed()]
    if campos_modal_aberto:
        campo_busca = campos_modal_aberto[0]
        log("  OK: modal 'PESQUISAR ENDEREÇO' ja estava aberto - retomando sem abrir outro.")
    else:
        btn_pesquisar_cep = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((
                By.XPATH,
                "//a[contains(normalize-space(.),'PESQUISAR CEP')] | //button[contains(normalize-space(.),'PESQUISAR CEP')]",
            ))
        )
        driver.execute_script("arguments[0].click();", btn_pesquisar_cep)
        campo_busca = WebDriverWait(driver, timeout).until(
            EC.visibility_of_element_located((By.XPATH, "//div[contains(@id,'mpSelecionadorFrom')]//input[@type='text']"))
        )
    # TJPA: o modal RichFaces e anexado fora do <form> do wizard; portanto
    # o input nao possui ancestor::form (erro real de 2026-08-03). Escopa o
    # clique pelo container do proprio modal, que existe nos dois layouts.
    modal = campo_busca.find_element(
        By.XPATH,
        "ancestor::div[contains(@id,'mpSelecionadorFrom') or contains(@class,'rich-modalpanel')][1]",
    )
    def _pesquisar_cep_modal(cep_tentativa):
        campo_busca.clear()
        campo_busca.send_keys(re.sub(r"\D", "", cep_tentativa))
        ultimo_erro = None
        for tentativa in range(1, 4):
            try:
                botao_pesquisar = modal.find_element(
                    By.XPATH,
                    ".//input[@value='Pesquisar'] | .//button[contains(normalize-space(.),'PESQUISAR')]",
                )
                try:
                    botao_pesquisar.click()
                except Exception:
                    driver.execute_script("arguments[0].click();", botao_pesquisar)
                WebDriverWait(driver, timeout).until(
                    lambda d: len(d.find_elements(By.CSS_SELECTOR, "a[id$=':Add']")) > 0
                )
                return True, None
            except Exception as e:
                ultimo_erro = e
                log(
                    f"  AVISO: pesquisa do CEP {cep_tentativa} no modal falhou "
                    f"(tentativa {tentativa}/3) - relendo botao/resultados."
                )
                time.sleep(1.5 * tentativa)
        return False, ultimo_erro

    cep_usado = cep
    encontrou, ultimo_erro_pesquisa = _pesquisar_cep_modal(cep_usado)
    if not encontrou:
        cep_000 = extrair_endereco.cep_com_final_000(cep)
        if cep_000:
            log(
                f"  AVISO: modal não encontrou o CEP {cep}; "
                f"tentando CEP-base {cep_000}."
            )
            cep_usado = cep_000
            encontrou, ultimo_erro_pesquisa = _pesquisar_cep_modal(cep_usado)
    if not encontrou:
        raise RuntimeError(
            "PAROU: modal PESQUISAR ENDEREÇO nao retornou resultados para o CEP original "
            "nem para o CEP-base após 3 tentativas cada: "
            f"{eproc_peticionar._mensagem_curta(ultimo_erro_pesquisa)}"
        )

    links_add = driver.find_elements(By.CSS_SELECTOR, "a[id$=':Add']")
    if not links_add:
        log(f"  AVISO: nenhum resultado de endereco encontrado pro CEP '{cep_usado}' (modal 'PESQUISAR ENDEREÇO') - preencher manualmente.")
        return False
    driver.execute_script("arguments[0].click();", links_add[0])
    time.sleep(2)

    campo_bairro = driver.find_element(By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconomeBairro']")
    if not campo_bairro.get_attribute("value") and bairro:
        campo_bairro.send_keys(bairro)
        log(f"  AVISO: CEP {cep_usado} nao trouxe Bairro (CEP generico de cidade) - preenchido manualmente com '{bairro}' (extraido da minuta).")

    campo_logradouro = driver.find_element(By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconomeLogradouro']")
    if not campo_logradouro.get_attribute("value") and logradouro:
        campo_logradouro.send_keys(logradouro)
        log(f"  AVISO: CEP {cep_usado} nao trouxe Logradouro - preenchido manualmente com '{logradouro}' (extraido da minuta).")

    if numero:
        campo_numero = driver.find_element(By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEndereconumeroEndereco']")
        campo_numero.send_keys(str(numero))

    driver.find_element(By.CSS_SELECTOR, "input[id$=':cadastroPartePessoaEnderecobtnGravarEndereco']").click()
    time.sleep(2)

    # Mesma logica de confirmacao de CEP duplicado e verificacao de bloqueio
    # ja usada no fluxo inline (ver adicionar_endereco_por_cep) - componente
    # nacional do PJe, mesmo comportamento independente do fluxo de busca.
    try:
        botao_sim = WebDriverWait(driver, 3).until(
            EC.visibility_of_element_located((By.ID, "confirmForm:yesCommandButton"))
        )
        log(f"  AVISO: CEP {cep_usado} ja tinha um endereco cadastrado pra esse CPF/CNPJ (base nacional do PJe) - "
            "confirmando duplicata (clicando 'Sim').")
        driver.execute_script("arguments[0].click();", botao_sim)
        time.sleep(1.5)
    except Exception:
        pass

    aviso_bloqueado = driver.execute_script(
        "return Array.from(document.querySelectorAll('dt')).some("
        "el => el.textContent.includes('Selecione ao menos um endereço'));"
    )
    if aviso_bloqueado:
        log(f"  AVISO: endereco do CEP {cep_usado} NAO foi incluido de verdade (aviso 'Selecione ao menos um "
            "endereço' continua na tela) - preencher manualmente.")
        return False

    log(f"  OK: endereco do CEP {cep_usado} incluido (via modal 'PESQUISAR ENDEREÇO').")
    return True


def adicionar_autor_completo(driver, dados, log=print, timeout=15):
    """
    Fluxo completo do Autor (Pessoa Fisica) no Polo Ativo - encadeia o que
    ate 2026-08-02 exigia varios passos manuais (abrir modal, CPF, clicar
    na sub-aba certa, RG, clicar noutra sub-aba, CEP/endereco, finalizar):

    1. adicionar_autor_pessoa_fisica (CPF, integracao automatica do Nome civil)
    2. Clica na sub-aba "DOCUMENTOS DE IDENTIFICACAO" e inclui o RG (se a
       minuta trouxer - ver extrair_endereco.extrair_rg_autor)
    3. Clica na sub-aba "ENDERECOS" e inclui o endereco a partir do CEP
       (se a minuta trouxer - ver extrair_endereco_e_uf_de_texto)
    4. finalizar_cadastro_parte (Vincular parte ao processo)

    'dados' no formato de eproc_peticionar.coletar_dados_cliente (usa
    cpf_autor, rg_numero_autor, rg_orgao_autor, uf, cep_autor,
    numero_endereco_autor, pasta_cliente).

    UF emissora do RG: usa 'dados["uf"]' (estado de residencia do cliente)
    como aproximacao - a minuta normalmente so traz o ORGAO emissor (ex.
    'SSP/BA'), nao um campo separado de UF emissora; assume-se o mesmo
    estado de residencia (verdadeiro no unico caso testado ao vivo,
    Gilson/BA, mas nao necessariamente universal - RG pode ter sido
    emitido noutro estado). Se 'dados["uf"]' nao bater com nenhuma opcao
    do combo 'Estado', incluir_documento_identificacao_rg loga AVISO e
    segue sem selecionar (nunca trava por isso).
    """
    nome_cliente = verificar_minuta.nome_cliente_limpo(os.path.basename(dados["pasta_cliente"].rstrip("/\\")))

    adicionar_autor_pessoa_fisica(driver, TIPO_PARTE_AUTOR_PADRAO, dados["cpf_autor"], log=log, timeout=timeout)

    # BUG CONFIRMADO AO VIVO 2026-08-02 (cliente Izaque/TJPB, minuta SEM RG -
    # entao o click abaixo era o PRIMEIRO depois da confirmacao do CPF, sem
    # nenhum sleep prévio): "no such element" pro sub-aba 'enderecoUsuario_lbl'
    # - mesmo padrao de sempre hoje, a barra de sub-abas do modal de
    # Complementacao ainda nao tinha terminado de renderizar logo apos o AJAX
    # de confirmar o CPF. Corrigido: WebDriverWait de verdade nos 2 cliques de
    # sub-aba, nunca driver.find_element(...).click() direto.
    if dados.get("rg_numero_autor"):
        aba_doc = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "formInserirParteProcesso:pessoaDocumentoIdentificacaoRichTab_lbl"))
        )
        driver.execute_script("arguments[0].click();", aba_doc)
        time.sleep(2)
        incluir_documento_identificacao_rg(
            driver, nome_cliente, dados["rg_numero_autor"], dados.get("uf") or "", log=log, timeout=timeout
        )
    else:
        log("  AVISO: minuta nao trouxe RG do autor - documento de identificacao NAO incluido (preencher manualmente).")

    if dados.get("cep_autor"):
        aba_endereco = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "formInserirParteProcesso:enderecoUsuario_lbl"))
        )
        driver.execute_script("arguments[0].click();", aba_endereco)
        time.sleep(2)
        adicionar_endereco_por_cep(
            driver, dados["cep_autor"], dados.get("numero_endereco_autor"),
            bairro=dados.get("bairro"), logradouro=dados.get("logradouro"), log=log, timeout=timeout,
        )
    else:
        log("  AVISO: minuta nao trouxe CEP do autor - endereco NAO incluido (preencher manualmente).")

    finalizar_cadastro_parte(driver, log=log)


def documento_ja_vinculado_nas_partes(driver, documento):
    """Le a aba Partes e procura CPF/CNPJ ja vinculado, sem abrir modal.

    A comparacao ignora pontuacao. E usada somente depois de a aba PARTES
    estar ativa, evitando duplicar autor/reu ao retomar uma falha no meio
    dessa etapa.
    """
    esperado = re.sub(r"\D", "", documento or "")
    if not esperado:
        return False
    html_sem_pontuacao = re.sub(r"\D", "", driver.page_source or "")
    return esperado in html_sem_pontuacao


def modal_pesquisa_endereco_aberto(driver):
    """Detecta o modal alternativo de endereco sem usar XPath amplo."""
    return bool(
        driver.find_elements(
            By.CSS_SELECTOR,
            "div[id*='mpSelecionadorFrom'] input[type='text']",
        )
    )


# ---------------------------------------------------------------------
# Aba "CARACTERISTICAS"
# ---------------------------------------------------------------------

# Motivo do sigilo confirmado ao vivo em 2026-08-02 (cliente Gilson Coelho
# Nery dos Santos): a minuta cita explicitamente "CPC, art. 189, III" (dado
# pessoal sensivel de saude - ludopatia/CID-10 F63.0 - direito
# constitucional a intimidade), NUNCA o inciso II (que e sobre
# casamento/filiacao/guarda, nao se aplica aos nossos casos).
#
# CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB): a lista de motivos
# NAO e nacionalmente padronizada - o TJPB usa a redacao do CPC/1973 art.
# 155 (que so tem I-interesse publico e II-casamento/filiacao, SEM opcao
# de "intimidade"), enquanto o TJBA usa a redacao do CPC/2015 art. 189 (que
# tem 4 incisos, incluindo III-intimidade). Por isso a selecao tem que ser
# por TEXTO/palavra-chave (nunca por indice fixo), com fallback: procura
# primeiro "intimidade"; se esse tribunal nao tiver essa opcao, cai pro
# motivo generico "interesse publico" (unico que sobra depois de excluir o
# II, que e sobre casamento/filiacao e nao se aplica).
TERMOS_MOTIVO_SIGILO_PRIORITARIOS = ["intimidade"]
TERMOS_MOTIVO_SIGILO_FALLBACK = ["interesse publico", "interesse público"]


def _digitar_valor_mascarado(campo, valor_str, log=print, delay=0.08):
    """Mesma logica de _digitar_com_mascara, mas so digitos (campo de valor monetario, sem letras/barras)."""
    campo.click()
    campo.send_keys(Keys.CONTROL, "a")
    campo.send_keys(Keys.BACK_SPACE)
    time.sleep(0.3)
    for ch in re.sub(r"\D", "", valor_str):
        campo.send_keys(ch)
        time.sleep(delay)


def preencher_caracteristicas(driver, valor_causa_str, tutela_liminar, juizo_digital=False,
                               justica_gratuita=True, log=print, timeout=15):
    """
    Preenche a aba CARACTERISTICAS: Juizo 100% digital, Justica Gratuita,
    Pedido de liminar/antecipacao de tutela e Valor da causa (botao
    SALVAR), depois marca Segredo de Justica = Sim com o motivo Art. 189,
    III do CPC e grava (botao GRAVAR SIGILO, formulario separado).

    'juizo_digital' default False: CONFIRMADO AO VIVO em 2026-08-02 que
    marcar 'Sim' abre um aviso obrigando e-mail e telefone de TODAS as
    partes (o PJe bloqueia via modal informativo) - so marcar True se
    esses dados ja tiverem sido cadastrados nas Partes, senao decisao
    tomada foi manter 'Nao' (nunca assumir Sim sem confirmar que os
    contatos existem).

    'justica_gratuita' default True porque todo cliente do escritorio tem
    'Declaracao de Hipossuficiencia' assinada como documento padrao (ver
    main.py / pasta do cliente) - pedido de gratuidade e universal nesses
    casos, nao e uma decisao caso a caso.

    Nao mexe em 'Prioridade de processo' (sem base juridica generica pra
    decidir isso sozinho - fica pro advogado avaliar caso a caso).
    """
    _clicar_aba_processo(driver, "CARACTERÍSTICAS", log=log, timeout=timeout)

    def _marcar(id_base, marcar_sim, obrigatorio=True):
        # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB): "no such
        # element"/timeout pro radio de Juizo 100% digital - NAO era
        # pacing dessa vez, o TJPB simplesmente NAO TEM esse campo na aba
        # CARACTERISTICAS (so o TJBA tem). Por isso 'obrigatorio=False'
        # pra esse campo especifico: espera um tempo bem mais curto e,
        # se nao achar, loga e SEGUE em frente (nunca trava a funcao
        # inteira por um campo que pode nem existir nesse tribunal).
        # Continua usando WebDriverWait de verdade (nao find_element
        # direto) pros campos que SAO obrigatorios, porque esses ainda
        # sofrem do problema de pacing de sempre.
        #
        # 'id_base' pode ser uma lista de candidatos (nao so uma string) -
        # CONFIRMADO AO VIVO 2026-08-03 (PJe-TJPA, cliente Lueryson Cardoso
        # da Cunha): o campo 'Justica Gratuita' mudou de id inteiro nesse
        # tribunal (foi pra 'documentoCusta:justicaGratuitaSelectOneRadio'
        # em vez de 'justicaGratuita:justicaGratuitaDecoration:
        # justicaGratuitaSelectOneRadio' usado em TJBA/TJPB/TJRN) porque o
        # TJPA acrescentou um campo extra ("Numero do documento Custa") que
        # reestruturou esse trecho da tela. Tenta cada candidato em
        # sequencia (espera curta por candidato) antes de desistir - nunca
        # trava so porque esse tribunal especifico usa um id diferente.
        candidatos = [id_base] if isinstance(id_base, str) else list(id_base)
        timeout_por_candidato = (timeout if obrigatorio else 3) if len(candidatos) == 1 else 4
        el = None
        for candidato in candidatos:
            try:
                el = WebDriverWait(driver, timeout_por_candidato).until(
                    EC.presence_of_element_located((By.ID, f"{candidato}:{0 if marcar_sim else 1}"))
                )
                break
            except Exception:
                continue
        if el is None:
            if obrigatorio:
                raise RuntimeError(
                    f"PAROU: nenhum dos ids candidatos encontrado pra esse campo: {candidatos}"
                )
            log(f"  AVISO: campo '{candidatos[0]}' nao encontrado (provavelmente esse tribunal nao tem esse campo na aba CARACTERISTICAS) - pulando.")
            return
        driver.execute_script("arguments[0].click();", el)
        time.sleep(1)

    _marcar(
        "formAdicionarCaracteristicasProcesso:solicitadoJuizo100PorCentoDigital:"
        "solicitadoJuizo100PorCentoDigitalDecoration:solicitadoJuizo100PorCentoDigitalSelectOneRadio",
        juizo_digital,
        obrigatorio=False,
    )
    if juizo_digital:
        # Fecha o modal de aviso obrigatoriedade de e-mail/telefone, se aparecer.
        try:
            driver.find_element(By.XPATH, "//input[@value='Fechar'] | //button[normalize-space(text())='FECHAR']").click()
            time.sleep(1)
        except Exception:
            pass

    _marcar(
        [
            "formAdicionarCaracteristicasProcesso:justicaGratuita:justicaGratuitaDecoration:justicaGratuitaSelectOneRadio",
            "formAdicionarCaracteristicasProcesso:documentoCusta:justicaGratuitaSelectOneRadio",
        ],
        justica_gratuita,
    )
    _marcar(
        "formAdicionarCaracteristicasProcesso:tutelaLiminar:tutelaLiminarDecoration:tutelaLiminarSelectOneRadio",
        tutela_liminar,
    )

    campo_valor = driver.find_element(
        By.ID, "formAdicionarCaracteristicasProcesso:valorCausa:valorCausaDecoration:valorCausa"
    )
    _digitar_valor_mascarado(campo_valor, valor_causa_str, log=log)
    time.sleep(0.5)

    driver.find_element(By.XPATH, "//input[@value='Salvar']").click()
    time.sleep(2)
    log(f"  OK: caracteristicas salvas (Juizo digital={juizo_digital}, Justica gratuita={justica_gratuita}, "
        f"Tutela liminar={tutela_liminar}, Valor da causa={valor_causa_str}).")

    el_sim = driver.find_element(By.ID, "frmSegredoSig:selectOneRadio:0")
    driver.execute_script("arguments[0].click();", el_sim)
    time.sleep(1)

    # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB): "list index
    # out of range" - find_elements (plural) NUNCA levanta excecao mesmo
    # se a lista vier vazia, so retorna []; sem esperar o AJAX do clique
    # em "Sim" terminar de revelar os radios de Motivo, a lista as vezes
    # vinha vazia e o indice [2] estourava. Corrigido pra esperar de
    # verdade (WebDriverWait) a lista ter pelo menos um item antes de
    # indexar, e confere o tamanho antes de acessar o indice esperado.
    radios_motivo = WebDriverWait(driver, timeout).until(
        lambda d: d.find_elements(By.XPATH, "//label[contains(text(),'Motivo')]/following::input[@type='radio']")
    )
    if not radios_motivo:
        raise RuntimeError("PAROU: nao encontrei nenhum radio de 'Motivo' do sigilo - conferir manualmente.")

    def _label_do_radio(radio):
        rid = radio.get_attribute("id")
        if not rid:
            return radio.get_attribute("value") or ""
        try:
            texto = driver.execute_script(
                "var l = document.querySelector(\"label[for='\" + arguments[0] + \"']\"); "
                "return l ? l.textContent.trim() : '';",
                rid,
            )
        except Exception:
            texto = ""
        return texto or (radio.get_attribute("value") or "")

    def _achar_radio_por_palavras(palavras_chave):
        for radio in radios_motivo:
            texto_norm = verificar_minuta._sem_acento(_label_do_radio(radio)).upper()
            for palavra in palavras_chave:
                if verificar_minuta._sem_acento(palavra).upper() in texto_norm:
                    return radio, texto_norm
        return None, None

    radio_escolhido, texto_escolhido = _achar_radio_por_palavras(TERMOS_MOTIVO_SIGILO_PRIORITARIOS)
    if radio_escolhido is None:
        radio_escolhido, texto_escolhido = _achar_radio_por_palavras(TERMOS_MOTIVO_SIGILO_FALLBACK)
    if radio_escolhido is None:
        raise RuntimeError(
            "PAROU: nenhum motivo de sigilo com termo 'intimidade' ou 'interesse publico' encontrado "
            f"entre as {len(radios_motivo)} opcoes - conferir manualmente (lista de motivos desse tribunal pode ser diferente)."
        )
    driver.execute_script("arguments[0].click();", radio_escolhido)
    time.sleep(1)

    driver.find_element(By.ID, "frmSegredoSig:grvSegredo").click()
    time.sleep(2)
    log(f"  OK: Segredo de Justica = Sim, motivo '{texto_escolhido.title()}' selecionado por texto, gravado.")


# ---------------------------------------------------------------------
# Aba "INCLUIR PETICOES E DOCUMENTOS"
# ---------------------------------------------------------------------

# Mapeamento de Tipo de documento pros anexos do PJe - CONFIRMADO AO VIVO em
# 2026-08-02 (cliente Gilson Coelho Nery dos Santos, PJe-TJBA): essa lista de
# "Tipo de documento" dos ANEXOS e bem mais enxuta que a do e-SAJ/eproc (so
# ~50 opcoes, a maioria PECAS PROCESSUAIS - Contestacao, Replica, Embargos
# etc.) e os VALUES numericos mudam a cada carregamento da tela (ex.:
# 'Procuracao' foi value=375 numa sessao e value=43 em outra) - por isso
# SEMPRE selecionar por TEXTO visivel (select_by_visible_text), nunca por
# value. So existem 3 categorias genericas realmente uteis pros nossos
# documentos padrao: 'Procuração' (match exato), 'Documento de Identificação'
# (RG/CPF do cliente) e 'Documento de Comprovação' (extratos, comprovante de
# residencia, prints de apostas). Documentos sem nenhuma correspondencia
# clara (declaracoes, autorizacoes) caem em 'Outros documentos'.
# ORDEM IMPORTA (mesma logica de CLASSIFICACAO_DOCUMENTOS_ESAJ em
# tj_browser.py): a PRIMEIRA chave que bater como substring (sem acento,
# maiuscula) no nome do arquivo decide o tipo.
CLASSIFICACAO_ANEXOS_PJE = [
    ("PROCURACAO", "Procuração"),
    # CONFIRMADO AO VIVO 2026-08-03 (PJe-TJRN, cliente Severino Francisco
    # dos Santos Junior): essa pasta de cliente tem so 4 arquivos (nao os 6
    # "padrao" documentados em e-SAJ_classificacao_documentos), com
    # "Documento Pessoal" + "Comprovante de Residencia" MESCLADOS num unico
    # PDF chamado "Documentos Pessoais e Comprovantes" (plural, nao bate
    # com a chave singular abaixo) - precisa de entrada propria, senao cai
    # em "Outros documentos" por engano.
    ("DOCUMENTOS PESSOAIS E COMPROVANTES", "Documento de Identificação"),
    # Tipos confirmados visualmente no PJe-TJMA em 2026-08-03.
    ("DOCUMENTO PESSOAL", "Documento Diverso"),
    ("COMPROVANTE DE RESIDENCIA", "Comprovante de endereço"),
    ("EXTRATOS BANCARIOS", "Documento de Comprovação"),
    ("PRINTS DAS PLATAFORMAS", "Documento Diverso"),
    ("DECLARACAO DE HIPOSSUFICIENCIA", "Outros documentos"),
    ("AUTORIZACAO DE QUEBRA DE SIGILO BANCARIO", "Outros documentos"),
]

# A lista de opcoes REAL do combo "Tipo de documento" varia por tribunal -
# CONFIRMADO AO VIVO 2026-08-03 (PJe-TJPA, cliente Lueryson Cardoso da
# Cunha): "Procuração" nao existe la (a opcao equivalente e "Instrumento de
# Procuração"), e a lista inteira e bem menor/focada em pecas recursais
# (Agravo, Apelação, Contrarrazões etc.) - NAO TEM NENHUMA opcao "Outros
# documentos". Por isso a resolucao do tipo (ver _resolver_tipo_documento)
# tenta, em ordem: texto exato -> sinonimo conhecido -> 1o fallback
# generico que exista NESSE combo especifico - nunca assume que o texto
# de CLASSIFICACAO_ANEXOS_PJE vai bater literal em todo tribunal.
SINONIMOS_TIPO_DOCUMENTO_PJE = {
    "Procuração": ["Instrumento de Procuração"],
}
TIPOS_FALLBACK_GENERICO_PJE = ["Outros documentos", "Petição"]


def _resolver_tipo_documento(opcoes_texto, tipo_desejado, log):
    """
    Decide qual TEXTO de verdade selecionar no combo 'Tipo de documento' a
    partir da lista real 'opcoes_texto' (options ja populadas desse
    tribunal especifico): (1) o texto exato pedido; (2) um sinonimo
    conhecido (ver SINONIMOS_TIPO_DOCUMENTO_PJE); (3) o primeiro fallback
    generico (ver TIPOS_FALLBACK_GENERICO_PJE) que exista nesse combo.
    Retorna None so se nada bater (nem o generico) - nesse caso quem
    chama levanta RuntimeError com a lista de opcoes vistas, pra conferir
    manualmente em vez de travar com uma excecao cega do Selenium.
    """
    def _norm(t):
        return verificar_minuta._sem_acento(t).strip().upper()

    opcoes_norm = {_norm(o): o for o in opcoes_texto}

    if _norm(tipo_desejado) in opcoes_norm:
        return opcoes_norm[_norm(tipo_desejado)]

    for sinonimo in SINONIMOS_TIPO_DOCUMENTO_PJE.get(tipo_desejado, []):
        if _norm(sinonimo) in opcoes_norm:
            log(f"  AVISO: '{tipo_desejado}' nao existe no combo 'Tipo de documento' desse tribunal - usado o sinonimo '{sinonimo}'.")
            return opcoes_norm[_norm(sinonimo)]

    for generico in TIPOS_FALLBACK_GENERICO_PJE:
        if _norm(generico) in opcoes_norm:
            log(f"  AVISO: '{tipo_desejado}' nao existe (nem sinonimo conhecido) no combo 'Tipo de documento' desse "
                f"tribunal - usado o fallback generico '{generico}' (CONFERIR MANUALMENTE antes de protocolar).")
            return opcoes_norm[_norm(generico)]

    return None


def _tipo_documento_padrao_pje(nome_arquivo):
    """Tipo de documento do anexo PJe pro nome de arquivo padrao da pasta do cliente, ou 'Outros documentos' se nao reconhecido."""
    nome_normalizado = verificar_minuta._sem_acento(nome_arquivo).upper()
    for chave, tipo in CLASSIFICACAO_ANEXOS_PJE:
        if chave in nome_normalizado:
            return tipo
    return "Outros documentos"


def incluir_peticao_inicial_pdf(driver, caminho_pdf, sigiloso=True, log=print, timeout=15):
    """
    Na aba INCLUIR PETICOES E DOCUMENTOS, troca 'Sua peticao' pra Arquivo PDF
    (radio 'raTipoDocPrincipal:0'), marca Sigiloso (checkbox
    'sigDPCBDecoration:sigDPCB') se pedido, e sobe 'caminho_pdf' (a minuta)
    via o <input type=file> escondido atras do botao ADICIONAR.

    CAUSA RAIZ REAL DO "Unhandled or Wrapper Exception" NOS ANEXOS/PETICAO
    CONFIRMADA AO VIVO 2026-08-02: nunca foi timing - e o mesmo problema JA
    RESOLVIDO faz dias no eproc (`eproc_peticionar._preparar_arquivos_upload`)
    e no e-SAJ (`tj_browser._preparar_arquivos_upload_esaj`), so que nunca
    tinha sido aplicado aqui no PJe. O nome do arquivo da minuta tem emoji
    ('🔵') E parenteses ('(PREMIUM)') - subir esse arquivo direto pro
    'rich:fileUpload' do PJe (component RichFaces, nao um <input> comum -
    o onchange chama '.component.add(this)') CRASHA o proprio servidor,
    reproduzido ao vivo isolando so esse send_keys (a pagina virou
    errorUnexpected.seam na hora). Corrigido: reaproveita
    eproc_peticionar._preparar_arquivos_upload (copia sanitizada em dir
    temporario, nunca mexe no arquivo original do cliente) antes de
    qualquer send_keys - mesma func ja confirmada segura no eproc.
    """
    caminho_pdf = _preparar_arquivos_upload_pje([caminho_pdf])[0]

    _clicar_aba_processo(driver, "INCLUIR PETIÇÕES E DOCUMENTOS", log=log, timeout=timeout)

    el = driver.find_element(By.ID, "raTipoDocPrincipal:0")
    driver.execute_script("arguments[0].click();", el)

    # Espera de verdade o campo de arquivo aparecer (a troca do radio pra
    # "Arquivo PDF" dispara AJAX que revela o upload/checkbox - so existem
    # DEPOIS desse AJAX terminar, mesmo padrao ja corrigido noutros pontos
    # hoje) - nunca sleep cego + find direto.
    campo_file = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.ID, "uploadDocumentoPrincipalDecoration:uploadDocumentoPrincipal:file"))
    )

    if sigiloso:
        chk = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "sigDPCBDecoration:sigDPCB"))
        )
        driver.execute_script("arguments[0].click();", chk)
        time.sleep(2)

    campo_file.send_keys(caminho_pdf)
    # Upload de arquivo real (nao so um clique/select) - sleep BEM mais
    # generoso que os outros campos da tela. BUG CONFIRMADO AO VIVO
    # 2026-08-02 (2x): mesmo com 5s aqui, o proximo passo (dropzone de
    # Anexos, ja com WebDriverWait de 15s pra achar o campo) ainda dava
    # timeout com a tela mostrando o erro do proprio servidor do PJe,
    # "Unhandled or Wrapper Exception" - indicando que o SERVIDOR mesmo
    # demora mais que isso pra terminar de processar/registrar um PDF
    # real (a minuta pode ter varias paginas). Aumentado pra 10s aqui +
    # timeout de incluir_anexos tambem aumentado (ver la) - se ainda
    # falhar, o proximo passo e aumentar mais ou achar um indicador real
    # de "upload concluido" pra esperar em vez de tempo fixo.
    time.sleep(10)

    # BUG GRAVE CONFIRMADO AO VIVO 2026-08-03: esta funcao SEMPRE logava
    # "OK" aqui, sem nunca checar se a pagina de fato sobreviveu - achamos
    # (via reconstrucao completa numa maquina/Chrome/dia limpos, sem
    # arquivo duplicado, sem sessao antiga) que a pagina as vezes JA
    # VIROU 'errorUnexpected.seam' bem aqui, logo apos o upload da Peticao
    # Inicial - o "OK" mentia, e o erro so aparecia mais tarde, na proxima
    # funcao (incluir_anexos), fazendo parecer que o bug era la. Ponto de
    # falha muda de execucao pra execucao (as vezes aqui, as vezes nos
    # Anexos, as vezes so na classificacao) mesmo com ambiente idêntico -
    # forte indicio de INSTABILIDADE DO PROPRIO SERVIDOR do PJe-TJBA sob
    # uso automatizado rapido (o caso manual do Gilson, feito no ritmo de
    # um humano, nunca bateu nisso). Agora verifica de verdade antes de
    # declarar sucesso.
    if "errorUnexpected" in driver.current_url or "/error.seam" in driver.current_url:
        raise RuntimeError(
            f"PAROU: a pagina virou '{driver.current_url}' logo apos enviar a Peticao Inicial - "
            "o servidor do PJe quebrou nesse ponto (nao e mais recuperavel nesta aba)."
        )

    log(f"  OK: '{caminho_pdf}' enviado como Petição Inicial (Sigiloso={sigiloso}).")


def incluir_anexos(driver, caminhos_pdfs, log=print, timeout=30):
    """
    Sobe todos os 'caminhos_pdfs' de uma vez no dropzone de Anexos
    (<input type=file multiple class="dz-hidden-input">) - mantem a ORDEM
    passada (confirmado ao vivo: a numeracao 1..N na tela bate com a ordem
    da lista). Retorna o numero de anexos enviados.

    BUG CONFIRMADO AO VIVO 2026-08-02 (cliente Valnei, execucao real pelo
    orquestrador): 'no such element: input.dz-hidden-input' logo depois
    de 'OK: ... enviado como Peticao Inicial' - o parametro 'timeout'
    existia na assinatura mas NUNCA era usado; a funcao ia direto num
    find_element sem esperar nada. Corrigido pra usar WebDriverWait de
    verdade, mas mesmo assim bateu de novo com a propria tela do PJe
    mostrando "Falha na transacao... Unhandled or Wrapper Exception" - a
    CAUSA RAIZ REAL (ver incluir_peticao_inicial_pdf) era nome de arquivo
    com emoji/parenteses/pasta com caracteres especiais quebrando o
    rich:fileUpload do servidor - corrigido com _preparar_arquivos_upload_pje.

    2026-08-02 (mesma noite) tambem tentei enviar um arquivo de cada vez
    em vez de todos juntos, mas bateu na MESMA excecao de baixo nivel do
    chromedriver de qualquer jeito - ou seja, NAO era o batching. Revertido
    pra enviar todos de uma vez (send_keys com os caminhos separados por
    '\n' numa unica chamada), que e o metodo CONFIRMADO funcionando ao
    vivo pro caso original do Gilson (7 anexos, mesmo mecanismo, sem
    sanitizacao nenhuma) - ver secao "Anexos (upload em lote)" na memoria
    de projeto 'pje_tjba_aprendizado'. Se o Gilson passou por aqui com
    arquivos NAO sanitizados e o Valnei nao passa nem sanitizado, o
    diferencial provavel nao e o codigo em si, e sim quantidade de
    rascunhos de processo criados em sequencia rapida na mesma sessao
    (~9 idProcesso diferentes numa unica noite pro mesmo CPF) - possivel
    limitacao/instabilidade do lado do servidor sob uso muito repetido,
    nao confirmada com certeza ainda.
    """
    caminhos_pdfs = _preparar_arquivos_upload_pje(caminhos_pdfs)

    campo_dz = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "input.dz-hidden-input"))
    )
    campo_dz.send_keys("\n".join(caminhos_pdfs))
    time.sleep(4)
    log(f"  OK: {len(caminhos_pdfs)} anexo(s) enviado(s).")
    return len(caminhos_pdfs)


def classificar_anexos(driver, nomes_arquivos_em_ordem, log=print, timeout=15):
    """
    Para cada anexo ja enviado (na mesma ordem de 'nomes_arquivos_em_ordem',
    lista de nomes de arquivo SEM caminho, so pra decidir o tipo por
    palavra-chave via _tipo_documento_padrao_pje), seleciona o 'Tipo de
    documento' certo e marca 'Sigiloso'.

    CRITICO - BUG GRAVE CONFIRMADO AO VIVO (ver pje_tjba_aprendizado):
    disparar a proxima acao (select ou checkbox) ANTES da anterior
    completar o proprio AJAX quebra o ViewState do JSF inteiro ("Erro
    inesperado... Unhandled or Wrapper Exception"), perdendo TODO o
    progresso da aba (minuta + anexos, precisa subir tudo de novo). Por
    isso essa funcao faz TODOS os selects de Tipo de documento primeiro
    (um de cada vez, com sleep generoso), e SO DEPOIS todos os checkboxes
    de Sigiloso (um de cada vez) - nunca intercalar. Os ids dos campos
    (base 'j_id493' ou similar) MUDAM a cada carregamento da pagina -
    sempre descobrir os ids reais ao vivo (nao cachear de uma sessao
    anterior), usando os selects com id terminando em ':tipoDoc' e os
    checkboxes com id contendo 'sigCB', na ordem em que aparecem no DOM
    (mesma ordem de 'nomes_arquivos_em_ordem').

    BUG CONFIRMADO AO VIVO 2026-08-02 (cliente Valnei, 8 anexos reais):
    classificar o anexo 1 funcionou, mas o anexo 2 bateu em "stale
    element reference" - a lista de <select>/<input> pega UMA VEZ so no
    inicio da funcao fica invalida assim que o PRIMEIRO select dispara
    AJAX (a tabela inteira de anexos e re-renderizada, nao so a linha
    mexida - mesma causa raiz ja vista em _clicar_aba_processo).
    Corrigido: rebusca a lista do zero a CADA iteracao do loop (selects e
    depois checkboxes), nunca reaproveitando elemento capturado antes de
    qualquer AJAX anterior ter rodado.

    BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB): esse
    tribunal renderiza o combo 'Tipo de documento' com o widget select2
    (o <select> real fica com 'select2-hidden-accessible',
    clip:rect(0 0 0 0), praticamente invisivel pro Selenium). O clique
    nativo falha de 2 formas DIFERENTES dependendo do timing do AJAX de
    re-render da linha: as vezes "element click intercepted" (o clique
    landa num <td> da tabela por baixo), as vezes "element not
    interactable" (o elemento esta temporariamente sem tamanho/visivel).
    Corrigido com fallback: tenta o clique nativo primeiro (funciona no
    TJBA), se vier qualquer uma das 2 excecoes usa JS pra setar o value
    da <option> certa direto e disparar 'change' manualmente (dispara o
    mesmo A4J.AJAX.Submit do onchange, sem precisar clicar em nada
    visualmente).
    """
    selects_iniciais = driver.find_elements(By.XPATH, "//select[contains(@id,':tipoDoc')]")
    if len(selects_iniciais) != len(nomes_arquivos_em_ordem):
        raise RuntimeError(
            f"PAROU: {len(selects_iniciais)} selects de Tipo de documento encontrados, mas "
            f"{len(nomes_arquivos_em_ordem)} nomes de arquivo esperados - conferir manualmente "
            "antes de classificar (a ordem pode ter mudado)."
        )

    def _opcoes_populadas_de(sel_id):
        """Garante que as <option> de verdade ja tem texto (dispara atribuirValorPadrao se ainda vier vazio - select2/TJPB) e devolve o <select> fresco + a lista de textos."""
        def _tem_texto(d):
            try:
                el = d.find_element(By.ID, sel_id)
                return any(o.text.strip() for o in Select(el).options[1:])
            except StaleElementReferenceException:
                return False

        sel_el = driver.find_element(By.ID, sel_id)
        if all(not o.text.strip() for o in Select(sel_el).options[1:]):
            # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB, anexo
            # 3): as <option> desse <select> vem com texto VAZIO ate o
            # clique/foco real disparar 'atribuirValorPadrao(this)' (funcao
            # JS global que busca a lista via AJAX). Chama essa mesma
            # funcao via JS e espera de verdade (poll, rebuscando o
            # elemento a cada tentativa - o AJAX re-renderiza a tabela
            # inteira de anexos, deixando a referencia antiga stale).
            driver.execute_script(
                "var el = document.getElementById(arguments[0]);"
                "if (el && typeof atribuirValorPadrao === 'function') { atribuirValorPadrao(el); }",
                sel_id,
            )
            WebDriverWait(driver, timeout).until(_tem_texto)
            sel_el = driver.find_element(By.ID, sel_id)
        return sel_el, [o.text.strip() for o in Select(sel_el).options]

    def _selecionar_tipo_doc(sel_el, tipo):
        sel_id = sel_el.get_attribute("id")
        sel_el, opcoes_texto = _opcoes_populadas_de(sel_id)

        tipo_resolvido = _resolver_tipo_documento(opcoes_texto, tipo, log)
        if tipo_resolvido is None:
            raise RuntimeError(
                f"PAROU: nem '{tipo}' nem nenhum sinonimo/fallback generico conhecido "
                f"encontrado no combo 'Tipo de documento' - opcoes vistas: {opcoes_texto} - conferir manualmente."
            )

        try:
            sel_el.click()
            time.sleep(1.5)
            Select(sel_el).select_by_visible_text(tipo_resolvido)
            return
        except (ElementClickInterceptedException, ElementNotInteractableException, NoSuchElementException):
            pass

        # Fallback pro caso select2 (clique interceptado/elemento nao
        # interativo) - seta o value via JS e dispara 'change' manualmente
        # (mesmo A4J.AJAX.Submit do onchange), sem precisar clicar em nada
        # visualmente. Rebusca o elemento fresco (nunca reaproveita a
        # referencia que pode ter ficado stale no meio do caminho acima).
        sel_el = driver.find_element(By.ID, sel_id)
        valor_opcao = next(
            (o.get_attribute("value") for o in Select(sel_el).options if o.text.strip() == tipo_resolvido),
            None,
        )
        if valor_opcao is None:
            raise RuntimeError(f"PAROU: opcao '{tipo_resolvido}' nao encontrada no combo 'Tipo de documento' (select2).")
        driver.execute_script(
            "arguments[0].value = arguments[1];"
            "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));",
            sel_el, valor_opcao,
        )

    for i, nome_arquivo in enumerate(nomes_arquivos_em_ordem):
        controle_execucao.verificar_pausa()
        tipo = _tipo_documento_padrao_pje(nome_arquivo)
        # CONFIRMADO AO VIVO 2026-08-03 (PJe-TJPA, cliente Lueryson Cardoso
        # da Cunha, anexo 4 de 8): "stale element reference" logo no inicio
        # da iteracao - o AJAX de re-renderizar a tabela inteira (disparado
        # pela classificacao do anexo ANTERIOR) as vezes ainda nao tinha
        # terminado quando o proximo `driver.find_elements(...)[i]` capturou
        # a referencia, mesmo com o sleep(2.5) entre iteracoes. Mesma
        # familia de corrida de AJAX de sempre - corrigido com retry
        # (rebusca a lista do zero a cada tentativa, nunca reaproveita).
        for tentativa in range(3):
            try:
                sel_el = driver.find_elements(By.XPATH, "//select[contains(@id,':tipoDoc')]")[i]
                _selecionar_tipo_doc(sel_el, tipo)
                break
            except StaleElementReferenceException:
                if tentativa == 2:
                    raise
                log(f"  AVISO: select de Tipo de documento do anexo {i + 1} ficou stale (tentativa {tentativa + 1}/3) - tentando de novo.")
                time.sleep(1.5)
        time.sleep(2.5)
        log(f"  OK: anexo {i + 1} ('{nome_arquivo}') classificado como '{tipo}'.")

    # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB, anexo 2 de
    # 5): o clique no checkbox as vezes nao "pega" (fica desmarcado mesmo
    # depois do click(), sem levantar nenhuma excecao - falha silenciosa,
    # bem mais perigosa que uma excecao porque nao para o fluxo). Corrigido:
    # confere de verdade o estado (is_selected) depois do clique e tenta de
    # novo (ate 3x) antes de desistir - nunca mais confia cegamente que um
    # click() sem excecao significa que o estado mudou.
    for i in range(len(nomes_arquivos_em_ordem)):
        for tentativa in range(3):
            chk = driver.find_elements(By.XPATH, "//input[@type='checkbox' and contains(@id,'sigCB')]")[i]
            if chk.is_selected():
                break
            driver.execute_script("arguments[0].click();", chk)
            time.sleep(2.5)
        else:
            raise RuntimeError(f"PAROU: nao consegui marcar o anexo {i + 1} como Sigiloso apos 3 tentativas.")
        log(f"  OK: anexo {i + 1} marcado como Sigiloso.")


# ---------------------------------------------------------------------
# Assinatura (PJe Office) e aba "PROTOCOLAR INICIAL"
# ---------------------------------------------------------------------

def garantir_todos_documentos_sigiloso(driver, log=print, timeout=15):
    """Marca e CONFIRMA o sigilo da peticao principal e de todos os anexos."""
    seletor = (
        "#sigDPCBDecoration\\:sigDPCB, "
        "input[type='checkbox'][id*='sigCB']"
    )
    checkboxes = driver.find_elements(By.CSS_SELECTOR, seletor)
    if not checkboxes:
        raise RuntimeError("PAROU: nenhum checkbox de Sigiloso foi encontrado na tela de Documentos.")

    for indice in range(len(checkboxes)):
        for tentativa in range(1, 4):
            atuais = driver.find_elements(By.CSS_SELECTOR, seletor)
            if indice >= len(atuais):
                time.sleep(1)
                continue
            checkbox = atuais[indice]
            if checkbox.is_selected():
                break
            try:
                ActionChains(driver).move_to_element(checkbox).pause(0.2).click().perform()
            except Exception:
                checkbox.click()
            time.sleep(1.5)
        else:
            raise RuntimeError(
                f"PAROU: documento {indice + 1} continuou sem Sigiloso apos 3 tentativas."
            )

    WebDriverWait(driver, timeout).until(
        lambda d: all(
            e.is_selected()
            for e in d.find_elements(By.CSS_SELECTOR, seletor)
        )
    )
    log(f"  OK: sigilo confirmado em todos os {len(checkboxes)} documento(s) visiveis.")


def assinar_documentos(driver, log=print, timeout=20):
    """
    Clica em 'Assinar documento(s)' (id='btn-assinador') na aba INCLUIR
    PETICOES E DOCUMENTOS. CONFIRMADO AO VIVO em 2026-08-02: esse botao NAO
    e um submit comum - ele invoca o **PJe Office** (aplicativo desktop
    LOCAL de assinatura digital, function JS 'PJeOfficeAssinador', analogo
    ao Lacuna Web PKI do e-SAJ mas especifico do PJe/CNJ).

    PRE-REQUISITO CRITICO: o PJe Office (app 'PJeOffice Pro') precisa estar
    AABERTO/RODANDO na maquina antes de clicar - sem isso, o clique quebra
    com 'Erro inesperado... Unhandled or Wrapper Exception' (confirmado ao
    vivo: 1a tentativa sem o PJe Office rodando falhou assim). Com o PJe
    Office rodando, o clique abre uma janela NATIVA DIFERENTE da do e-SAJ/
    Lacuna - titulo 'PJe - Informe a senha', mostra Token/Modelo/Fabricante/
    Numero de serie e campo 'Senha/PIN' + botoes OK/Cancelar. Essa janela
    ainda NAO foi automatizada (usuario preencheu manualmente no teste) -
    se for automatizar, `pin_certificado.py` precisa de um seletor
    especifico pra esse layout (diferente do e-SAJ), nao reaproveitar cego.

    Apos assinar com sucesso, a mensagem "Documento(s) assinado(s) com
    sucesso. Proceda agora com o protocolo na proxima aba." aparece na
    propria aba de documentos.

    ARMADILHA: um reload da aba (ex.: apos um erro) FAZ PERDER as marcacoes
    de 'Sigiloso' de cada documento (checkboxes voltam desmarcados), mas
    MANTEM o 'Tipo de documento' selecionado (esse e gravado via AJAX
    onchange imediato, sigiloso aparentemente so e commitado no clique de
    Assinar). Sempre reconferir os checkboxes Sigiloso depois de qualquer
    reload, antes de assinar.

    NAO TOTALMENTE VALIDADA VIA AUTOMACAO: no teste de 2026-08-02, o clique
    via Selenium neste botao SO foi tentado uma vez, SEM o PJe Office
    rodando, e falhou (Unhandled Exception). A assinatura que de fato deu
    certo foi feita pelo USUARIO clicando manualmente no navegador (com o
    PJe Office ja aberto) e preenchendo a janela nativa de PIN a mao -
    o clique via Selenium com o PJe Office rodando NUNCA foi confirmado
    funcionando de ponta a ponta. Antes de confiar nesta funcao sozinha
    (sem humano por perto), validar ao vivo se '.click()' aqui realmente
    dispara o PJeOfficeAssinador do mesmo jeito que o clique manual, e
    mapear/automatizar a janela nativa 'PJe - Informe a senha' (hoje sem
    suporte em pin_certificado.py).
    """
    garantir_todos_documentos_sigiloso(driver, log=log, timeout=timeout)

    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            # O botao fica com texto "AGUARDANDO A CLASSIFICACAO..." e
            # desabilitado enquanto algum Tipo de documento esta vazio.
            # Nunca clica antes de conferir os combos reais.
            def _pronto(d):
                selects = d.find_elements(By.CSS_SELECTOR, "select[id$=':tipoDoc']")
                for select_el in selects:
                    escolhido = Select(select_el).first_selected_option.text.strip()
                    if not escolhido or "SELECIONE" in verificar_minuta._sem_acento(escolhido).upper():
                        return False
                botoes = d.find_elements(By.ID, "btn-assinador")
                if not botoes:
                    return False
                botao = botoes[0]
                return botao if botao.is_enabled() and botao.is_displayed() else False

            btn = WebDriverWait(driver, timeout).until(_pronto)
            ActionChains(driver).move_to_element(btn).pause(0.3).click().perform()
            log(
                "  OK: botao 'ASSINAR DOCUMENTO(S)' clicado - aguardando a janela nativa do PJe Office/PIN."
            )
            time.sleep(2)
            return True
        except Exception as e:
            ultimo_erro = e
            log(
                f"  AVISO: botao ASSINAR DOCUMENTO(S) ainda nao ficou pronto/clicavel "
                f"(tentativa {tentativa}/3): {eproc_peticionar._mensagem_curta(e)}"
            )
            time.sleep(1.5 * tentativa)

    raise RuntimeError(
        "PAROU: nao consegui clicar em ASSINAR DOCUMENTO(S) apos confirmar tipos e sigilo: "
        f"{eproc_peticionar._mensagem_curta(ultimo_erro)}"
    )


def resolver_conflito_competencia(driver, texto_competencia, log=print, timeout=15):
    """
    Na aba PROTOCOLAR INICIAL, resolve o aviso "Há mais de uma competência
    possível na jurisdição referente à classe, assuntos ou partes
    selecionadas" - SO aparece quando a combinacao de Classe/Assunto/Partes
    permite mais de uma vara. Combo sem id fixo conhecido ainda (achar por
    ser o unico <select> na tela antes da secao 'Dados do processo').

    'texto_competencia' e sempre 'Cível' na pratica (ver
    protocolar_e_confirmar) - decisao de negocio do escritorio, mesma
    regra ja usada no eproc (nunca Juizado Especial/vara especializada,
    ver eproc_peticionar.preencher_etapa2) - continua parametro explicito
    aqui pra deixar a decisao visivel no chamador, nao escondida dentro
    desta funcao.
    """
    sels = driver.find_elements(By.TAG_NAME, "select")
    if not sels:
        log("  Nenhum combo de competência encontrado - conflito não apareceu para este processo.")
        return False
    sel_el = sels[0]
    sel_el.click()
    time.sleep(1.5)
    Select(sel_el).select_by_visible_text(texto_competencia)
    time.sleep(2.5)
    log(f"  OK: competência '{texto_competencia}' selecionada.")
    return True


_RE_CONFIRMACAO_PROTOCOLO_PJE = re.compile(
    r"distribu[íi]do\s+com\s+o\s+n[uú]mero\s+(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})\s+"
    r"para\s+o\s+[oó]rg[ãa]o\s+(.+?)\.",
    re.IGNORECASE,
)

# Fallback pros campos estruturados "Número Processo"/"Órgão Julgador" da
# propria tela de confirmacao (rotulo numa linha, valor na linha seguinte -
# formato visto em todos os tribunais ja confirmados ao vivo: TJBA, TJCE,
# TJDFT). BUG REAL confirmado ao vivo 2026-08-14 (PJe-TJDFT, cliente
# Adriano Farias Souza Cavalcante): esse tribunal, quando o processo cai no
# plantao judiciario (fora do horario normal), usa a frase "Processo
# protocolizado com o número X e encaminhado ao plantão judiciário." - SEM
# "para o órgão" nenhum, entao _RE_CONFIRMACAO_PROTOCOLO_PJE nunca bate e o
# orgao nem aparece nessa frase. So exige o numero aqui - o orgao,
# nesse caso, vem do campo estruturado "Órgão Julgador" (pode legitimamente
# nao vir preenchido ainda em processos de plantao recem-protocolados, por
# isso e OPCIONAL - "orgao": None e um resultado valido, nunca inventado).
_RE_PROTOCOLIZADO_PLANTAO_PJE = re.compile(
    r"protocoliz[ao]do\s+com\s+o\s+n[uú]mero\s+(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})",
    re.IGNORECASE,
)
_RE_NUMERO_PROCESSO_LABEL_PJE = re.compile(
    r"N[uú]mero\s+Processo\s*\n\s*(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})", re.IGNORECASE
)
_RE_ORGAO_JULGADOR_LABEL_PJE = re.compile(
    r"[OÓ]rg[ãa]o\s+Julgador\s*\n\s*(.+)", re.IGNORECASE
)


def _extrair_confirmacao_protocolo_pje(texto):
    """
    Extrai {'numero_processo', 'orgao'} de uma tela de confirmacao de
    protocolo do PJe, tentando nessa ordem: 1) frase "distribuído ... para
    o órgão X." (formato mais comum, ja confirmado em varios tribunais);
    2) frase "protocolizado ... encaminhado ao plantão judiciário" (sem
    orgao na frase) + campo estruturado "Órgão Julgador" da mesma tela, se
    presente. Retorna None se nao achar nem numero nenhum (nunca inventa).
    """
    m = _RE_CONFIRMACAO_PROTOCOLO_PJE.search(texto)
    if m:
        return {"numero_processo": m.group(1), "orgao": re.sub(r"\s+", " ", m.group(2)).strip()}

    m = _RE_PROTOCOLIZADO_PLANTAO_PJE.search(texto) or _RE_NUMERO_PROCESSO_LABEL_PJE.search(texto)
    if not m:
        return None
    m_orgao = _RE_ORGAO_JULGADOR_LABEL_PJE.search(texto)
    orgao = re.sub(r"\s+", " ", m_orgao.group(1)).strip() if m_orgao else None
    return {"numero_processo": m.group(1), "orgao": orgao}


def documentos_ja_assinados(driver):
    """
    True se a mensagem "Documento(s) assinado(s) com sucesso. Proceda
    agora com o protocolo na próxima aba." ja apareceu na aba INCLUIR
    PETIÇÕES E DOCUMENTOS (depois de assinar_documentos + PIN informado
    na janela nativa do PJe Office).

    Usado tanto pra decidir se pode avancar direto pra PROTOCOLAR INICIAL
    sem clicar em Assinar de novo, quanto (retomada) pra NUNCA
    reclassificar/reenviar os anexos - BUG REAL confirmado ao vivo
    2026-08-07 (cliente Ramilton Martins Baião, PJe-TJBA): clicar 'Tentar
    Novamente' na MessageBox enquanto o PIN ainda estava sendo digitado
    manualmente fazia a retomada cair de novo no bloco de classificar
    anexos, que RECARREGA a aba e perde as marcações de Sigiloso (ver
    ARMADILHA no docstring de assinar_documentos).
    """
    try:
        texto = verificar_minuta._sem_acento(driver.find_element(By.TAG_NAME, "body").text or "").upper()
    except Exception:
        return False
    return "ASSINADO" in texto and "SUCESSO" in texto


def aguardar_documentos_assinados(driver, log=print, timeout=600):
    """
    Espera ate 'timeout' segundos a confirmacao de assinatura aparecer
    (ver documentos_ja_assinados) depois de assinar_documentos ja ter
    clicado em ASSINAR DOCUMENTO(S). A assinatura depende do PIN ser
    digitado manualmente pelo usuario na janela nativa do PJe Office
    (ainda sem preenchimento automatico - ver docstring de
    assinar_documentos), entao o timeout default e generoso.

    180s (valor original) se mostrou curto demais ao vivo em 2026-08-12
    (cliente Valter de Macedo Ribeiro, PJe-TJPE): o PIN do advogado as
    vezes precisa ser obtido por telefone antes de digitar, o que sozinho
    ja pode passar de 3 minutos. Subido pra 600s (10min) - se documentos_
    ja_assinados ja detectar sucesso antes disso o retorno e imediato
    (nao espera o timeout inteiro), entao um valor maior aqui nao atrasa
    o caso comum, so da mais folga pro caso raro.

    Retorna True/False, NUNCA levanta excecao - quem chama decide o que
    fazer se estourar (ex.: bloquear com a MessageBox de decisao em vez
    de seguir sozinho pro protocolo, que ja e resolvida no proximo
    'Tentar Novamente': etapa=='documentos' detecta que a assinatura ja
    aconteceu e avanca direto pra PROTOCOLAR INICIAL sem reclassificar
    nada).
    """
    try:
        WebDriverWait(driver, timeout).until(lambda d: documentos_ja_assinados(d))
        log("  OK: 'Documento(s) assinado(s) com sucesso' detectado.")
        return True
    except Exception:
        log(f"  AVISO: nao vi a confirmacao de assinatura em {timeout}s (PIN ainda pendente?).")
        return False


def protocolar_e_confirmar(driver, log=print, timeout_protocolo=90):
    """
    Automatiza o restante da aba PROTOCOLAR INICIAL - SO deve ser chamada
    depois que a tela ja mostrou "Documento(s) assinado(s) com sucesso"
    (ver documentos_ja_assinados/aguardar_documentos_assinados). Resolve
    o conflito de competência escolhendo SEMPRE 'Cível' quando o combo
    aparecer (decisão de negócio confirmada pelo usuário 2026-08-07 -
    mesma regra do eproc: nunca Juizado Especial/vara especializada) e
    clica no botão 'PROTOCOLAR' (id normalmente 'formBotoesAcao:btnProtocolar',
    mas ver IDS_BTN_PROTOCOLAR pra variantes por tribunal) -
    AÇÃO IRREVERSÍVEL, distribui o processo de verdade no tribunal.

    Confirmado ao vivo em 2026-08-07 (cliente Ramilton Martins Baião,
    PJe-TJBA): depois do clique, o PJe abriu uma ABA/JANELA NOVA do
    navegador com "Processo distribuído com o número <CNJ> para o órgão
    <vara>." - por isso verifica a confirmação em QUALQUER aba/janela
    aberta desde o clique, e também na aba atual (alguns tribunais podem
    mostrar isso sem abrir uma janela nova). Termina com o foco do driver
    na aba/janela onde a confirmação apareceu.

    IDEMPOTENTE: se a tela atual JA mostrar a confirmação (retomada depois
    de um protocolo que já tinha acontecido), extrai e retorna sem clicar
    de novo - nunca protocola duas vezes o mesmo processo. Se não houver
    confirmação nem o botão PROTOCOLAR na tela, levanta RuntimeError (não
    finge sucesso nem adivinha).

    Retorna dict {'numero_processo', 'orgao', 'texto'}.
    """
    texto_atual = driver.find_element(By.TAG_NAME, "body").text or ""
    confirmacao = _extrair_confirmacao_protocolo_pje(texto_atual)
    if confirmacao:
        log(f"  OK: tela ja mostrava o protocolo confirmado (retomada) - numero {confirmacao['numero_processo']}.")
        return {**confirmacao, "texto": texto_atual}

    # BUG REAL confirmado ao vivo 2026-08-17 (PJe-TJBA, cliente Edney do
    # Carmo Santos): o botao PROTOCOLAR SO aparece DEPOIS do conflito de
    # competencia ser resolvido - quando o combo "Ha mais de uma
    # competencia possivel..." esta em 'Selecione' (nada escolhido), o
    # botao nem existe no DOM ainda. A ordem antiga (checar o botao ANTES
    # de tentar resolver_conflito_competencia) levantava RuntimeError
    # nesse caso mesmo sendo so o combo pendente - resolvido pelo usuario
    # na mao (selecionou 'Cível') e 'Tentar Novamente' protocolou normal.
    # Resolve o combo PRIMEIRO, so depois procura o botao.
    try:
        resolver_conflito_competencia(driver, "Cível", log=log)
    except Exception as e:
        log(f"  AVISO: tentativa de resolver conflito de competência falhou "
            f"({eproc_peticionar._mensagem_curta(e)}) - seguindo mesmo assim (pode nao haver conflito nesse processo).")

    # BUG REAL confirmado ao vivo 2026-08-14 (PJe-TJDFT, cliente Adriano
    # Farias Souza Cavalcante): o id do botao NAO e sempre
    # 'formBotoesAcao:btnProtocolar' - no TJDFT e
    # 'formBotoesAcao:btnProtocolarPlantao' (mesmo com o processo NAO
    # sendo de plantao - so a convencao de nome do botao nesse tribunal).
    # Tenta os 2 ids conhecidos em vez de um so fixo.
    seletor_btn_protocolar = (
        "#formBotoesAcao\\:btnProtocolar, #formBotoesAcao\\:btnProtocolarPlantao"
    )
    botoes = driver.find_elements(By.CSS_SELECTOR, seletor_btn_protocolar)
    if not botoes:
        raise RuntimeError(
            "PAROU: aba 'Protocolar Inicial' sem o botao PROTOCOLAR e sem confirmacao de protocolo "
            "ja visivel - revisar manualmente antes de tentar de novo."
        )

    handles_antes = set(driver.window_handles)
    log("  Clicando em PROTOCOLAR - PETICAO SENDO PROTOCOLADA (acao irreversivel)...")
    driver.find_elements(By.CSS_SELECTOR, seletor_btn_protocolar)[0].click()

    def _confirmacao_em_alguma_aba(d):
        candidatos = list(set(d.window_handles) - handles_antes) + [d.current_window_handle]
        for handle in candidatos:
            try:
                d.switch_to.window(handle)
                texto = d.find_element(By.TAG_NAME, "body").text or ""
            except Exception:
                continue
            achou = _extrair_confirmacao_protocolo_pje(texto)
            if achou:
                return handle, texto, achou
        return False

    resultado = WebDriverWait(driver, timeout_protocolo).until(_confirmacao_em_alguma_aba)
    handle_confirmado, texto_confirmacao, confirmacao = resultado
    driver.switch_to.window(handle_confirmado)

    log(f"  PROTOCOLO CONFIRMADO. Numero: {confirmacao['numero_processo']}. Orgao: {confirmacao['orgao']}.")
    return {**confirmacao, "texto": texto_confirmacao}


def notificar_protocolo_via_whatsapp(driver, dados, numero_processo, orgao, log=print):
    """
    Mesmo papel de eproc_peticionar.notificar_protocolo_via_whatsapp/
    projudi_peticionar.notificar_protocolo_via_whatsapp, pro PJe: recebe o
    numero do processo e o orgao ja extraidos por protocolar_e_confirmar
    (o PJe pode mostrar a confirmacao numa aba/janela separada, entao a
    extracao acontece la, nao aqui) e manda a notificacao pro contato
    configurado em configuracoes.carregar_configuracoes()["whatsapp_numero"].

    Mesma cadeia de seguranca dos outros dois: mensagem sempre logada
    primeiro, ate 3 tentativas de WhatsApp, fallback pro Telegram se todas
    falharem, NUNCA levanta excecao pra fora (o protocolo real ja
    aconteceu antes desta chamada) - regra explicita do usuario
    (2026-08-07): o Zap final NUNCA pode falhar em silencio, pra QUALQUER
    TJ.

    Retorna whatsapp_ok (bool).
    """
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
    cpf_digitos = re.sub(r"\D", "", dados.get("cpf_autor") or "")

    linhas_mensagem = ["Processo distribuído", nome_cliente, f"Processo número: {numero_processo}"]
    if orgao:
        linhas_mensagem.append(orgao)
    linhas_mensagem.append(f"Cpf {cpf_digitos}, Valor da causa: R$ {dados['valor_causa']}")
    mensagem = "\n".join(linhas_mensagem)

    log("=" * 70)
    log("MENSAGEM A SER ENVIADA (PJe - Processo distribuído):")
    log(mensagem)
    log("=" * 70)

    numero_destino = configuracoes.carregar_configuracoes()["whatsapp_numero"]
    log(f"Enviando notificacao via WhatsApp para {numero_destino} (ate 3 tentativas)...")
    whatsapp_ok = whatsapp_client.enviar_whatsapp_com_retentativas(
        numero_destino, mensagem, log_fn=log, tentativas=3
    )

    if whatsapp_ok:
        log("  OK: notificacao de WhatsApp enviada.")
    else:
        log("  AVISO: as 3 tentativas de WhatsApp falharam - acionando fallback pelo Telegram.", "ERROR")
        telegram_ok = telegram_alertas.enviar_alerta(mensagem, log=log, ignorar_toggle=True)
        if telegram_ok:
            log(f"  AVISO PARA O USUARIO: WhatsApp falhou pra '{nome_cliente}' - notificacao enviada pelo TELEGRAM como fallback.", "ERROR")
        else:
            log(f"  ERRO CRITICO: WhatsApp E Telegram falharam pra '{nome_cliente}' - mensagem acima precisa ser encaminhada MANUALMENTE.", "ERROR")

    return whatsapp_ok


def finalizar_cadastro_parte(driver, log=print, timeout=15):
    """
    Clica no botao final do modal inteiro "Vincular parte ao processo"
    (id fixo 'formInserirParteProcesso:btnInserirParteProcesso'), fechando
    o modal e adicionando a parte na tabela do polo correspondente.

    BUG CONFIRMADO AO VIVO 2026-08-02: se uma etapa anterior (ex.:
    adicionar_endereco_por_cep) deixar um modal de confirmacao/mascara
    ainda fechando na tela (transitorio, alguns ms), o clique NATIVO do
    Selenium nesse botao pode bater em "element click intercepted"
    (mascara do modal, mesmo com z-index baixo, ainda captura o clique
    naquele instante exato). Espera a mascara generica de modal do
    RichFaces ('.rich-mpnl-mask-div') sumir de vista antes de clicar, e
    usa clique via JS (nao depende de coordenadas de tela).

    BUG REAL confirmado ao vivo 2x (2026-08-13, PJe-TJCE, cliente Carlos
    Henrique Alves Araújo; 2026-08-14, PJe-TJDFT, cliente Adriano Farias
    Souza Cavalcante): "no such element" bem neste botao, sempre logo
    apos adicionar_endereco_por_cep - o AJAX do "INCLUIR" do endereco
    ainda estava re-renderizando o modal inteiro (mesma familia de
    corrida ja documentada pra CNPJ/Nome em adicionar_reu_pessoa_juridica)
    e o find_element direto (sem esperar nada) batia nele nesse instante
    exato, antes do botao voltar a existir no DOM. Trocado por
    WebDriverWait real (presence_of_element_located) em vez de
    find_element cego.
    """
    try:
        WebDriverWait(driver, timeout).until_not(
            EC.visibility_of_element_located((By.CSS_SELECTOR, ".rich-mpnl-mask-div"))
        )
    except Exception:
        pass  # sem mascara visivel (ou o seletor nao bateu) - segue normal
    botao = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.ID, "formInserirParteProcesso:btnInserirParteProcesso"))
    )
    driver.execute_script("arguments[0].click();", botao)
    time.sleep(2)
    log("  OK: parte vinculada ao processo.")


def adicionar_reu_pessoa_juridica(driver, tipo_parte_texto, cnpj, log=print, timeout=15):
    """
    Adiciona uma parte Pessoa Juridica (ex.: TIPO_PARTE_REU_PADRAO no Polo
    Passivo) via CNPJ. Marca o radio 'Juridica' (Fisica vem selecionado
    por padrao), preenche o CNPJ com mascara segura, pesquisa (integracao
    automatica preenche a Razao social), confirma, seleciona a Razao
    social no combo da tela de Complementacao (unica opcao real
    disponivel) e vincula ao processo - fluxo completo, ja que reu PJ nao
    precisou de endereco/documento nos testes ao vivo (fica so com o
    alerta visual de 'sem endereco' na tabela de Partes, nao bloqueia).

    BUG CONFIRMADO AO VIVO 2026-08-02 (cliente Valnei, 2o reu de 2): o 1o
    reu passou liso, mas o 2o bateu em "no such element" no campo 'Nome'
    - o campo CNPJ apareceu VAZIO no print (a integracao nunca rodou de
    verdade). Causa provavel: o modal do 2o reu abre logo em seguida do
    'Vincular parte ao processo' do 1o reu, cujo proprio AJAX de
    re-renderizar a tabela do Polo Passivo pode ainda estar em andamento
    no servidor (fila 'OneAtATimeQueue' do RichFaces) quando o codigo ja
    tenta digitar o CNPJ/clicar Pesquisar do 2o - os sleeps fixos (2s)
    nao davam conta dessa fila. Corrigido: WebDriverWait de verdade nos 2
    pontos criticos (campo CNPJ aparecer depois de marcar 'Juridica', e
    campo 'Nome' aparecer depois de Pesquisar) em vez de sleep cego.
    """
    _abrir_modal_associar_parte(driver, "addParteP", tipo_parte_texto, log=log, timeout=timeout)

    # BUG CONFIRMADO AO VIVO 2026-08-03 (cliente Izaque/TJPB, 10o reu de
    # 15): "no such element" nesse radio - os 9 reus anteriores passaram
    # liso com find_element direto, mas a tabela do Polo Passivo cresce a
    # cada reu adicionado, e o AJAX que reabre esse modal fica mais lento
    # conforme a tabela fica maior (mesma familia do bug ja documentado
    # abaixo pro CNPJ/Nome). Trocado pra WebDriverWait de verdade.
    radio_juridica = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.ID, "preCadastroPessoaFisicaForm:tipoPessoaDecoration:tipoPessoa:1"))
    )
    driver.execute_script("arguments[0].click();", radio_juridica)

    # BUG CONFIRMADO AO VIVO 2026-08-03 (PJe-TJPA, cliente Lueryson Cardoso
    # da Cunha, 2o reu de 5): "stale element reference" bem no campo_cnpj -
    # o WebDriverWait achou o elemento "presente", mas o proprio AJAX de
    # marcar 'Juridica' ainda estava re-renderizando esse trecho da tela
    # quando o codigo tentou USAR o elemento (campo.click() dentro de
    # _digitar_com_mascara), invalidando a referencia entre o "achei" e o
    # "usei" - mesma familia de corrida de AJAX ja documentada varias vezes
    # nesta sessao, so que dessa vez pegando o campo_cnpj especificamente.
    # Corrigido com retry: rebusca o elemento do zero (nunca reaproveita a
    # referencia antiga) se a digitacao esbarrar em staleness.
    for tentativa in range(3):
        try:
            campo_cnpj = WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((
                    By.ID,
                    "preCadastroPessoaFisicaForm:preCadastroPessoaFisica_nrCPJDecoration:preCadastroPessoaFisica_nrCPJ",
                ))
            )
            _digitar_com_mascara(campo_cnpj, re.sub(r"\D", "", cnpj), log=log)
            break
        except StaleElementReferenceException:
            if tentativa == 2:
                raise
            log(f"  AVISO: campo CNPJ ficou stale (tentativa {tentativa + 1}/3) - tentando de novo.")
            time.sleep(1)
    time.sleep(0.5)

    form = campo_cnpj.find_element(By.XPATH, "ancestor::form[1]")
    form.find_element(By.XPATH, ".//input[@value='Pesquisar']").click()

    nome_encontrado = WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located(
            (By.XPATH, "//label[normalize-space(text())='Nome']/../../div[contains(@class,'value')]//input")
        )
    ).get_attribute("value")
    log(f"  OK: CNPJ {cnpj} -> '{nome_encontrado}'.")

    driver.find_element(By.XPATH, "//input[@value='Confirmar']").click()
    time.sleep(2)

    sel_razao_el = _achar_select_razao_social(driver, nome_encontrado, log, timeout)
    if not _selecionar_texto_normalizado(sel_razao_el, nome_encontrado, log, "Razao social"):
        # Texto pode nao bater 100% (truncamento/espacos) - a unica opcao
        # REAL alem do placeholder "Selecione" e sempre a razao social
        # encontrada, entao o indice 1 e um fallback seguro aqui (nao e
        # "adivinhar", e a mesma info que ja veio da consulta de CNPJ).
        Select(sel_razao_el).select_by_index(1)
        log(f"  AVISO: texto '{nome_encontrado}' nao bateu exato no combo Razao social - usado o indice 1 (unica opcao real).")
    time.sleep(1)

    finalizar_cadastro_parte(driver, log=log)


def _achar_select_razao_social(driver, nome_encontrado, log, timeout=15):
    """
    Acha o <select> "Razao social da parte no processo" na tela de
    Complementacao do cadastro (reu PJ) - tenta 3 estrategias diferentes
    em sequencia antes de desistir (pedido explicito do usuario
    2026-08-03: nunca travar na 1a tentativa):

    1. Id confirmado ao vivo no PJe-TJPB (sufixo ':nomeParte' - id
       estatico do componente JSF, mesmo padrao de estabilidade ja visto
       em 'tabPartes_lbl' etc): 'select[id$=":nomeParte"]'.
    2. XPath baseado no label "Razao social"/"Razão social" (formato
       usado originalmente, confirmado ao vivo no PJe-TJBA - pode ser a
       estrutura certa noutro tribunal onde a estrategia 1 nao bater).
    3. Fallback mais generico: varre TODOS os <select> visiveis da tela
       procurando um cuja lista de opcoes contenha o texto de
       'nome_encontrado' (a razao social ja capturada da consulta de
       CNPJ) - funciona independente de id/label, e o ultimo recurso.
    """
    try:
        return WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "select[id$=':nomeParte']"))
        )
    except Exception:
        log("  AVISO: select 'nomeParte' nao encontrado por id - tentando pelo label 'Razao social'.")

    try:
        return WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((
                By.XPATH,
                "//label[contains(text(),'Razao social') or contains(text(),'Razão social')]/../../div[contains(@class,'value')]//select",
            ))
        )
    except Exception:
        log("  AVISO: label 'Razao social' tambem nao encontrado - varrendo todos os selects visiveis da tela.")

    nome_norm = verificar_minuta._sem_acento(nome_encontrado or "").strip().upper()
    fim = time.time() + timeout
    while time.time() < fim:
        controle_execucao.verificar_pausa()
        for sel in driver.find_elements(By.TAG_NAME, "select"):
            if not sel.is_displayed():
                continue
            textos = [verificar_minuta._sem_acento(o.text).strip().upper() for o in Select(sel).options]
            if any(nome_norm and nome_norm in t for t in textos):
                return sel
        time.sleep(0.5)

    raise RuntimeError(
        f"PAROU: nao consegui achar o combo 'Razao social' com a opcao '{nome_encontrado}' - preencher manualmente."
    )
