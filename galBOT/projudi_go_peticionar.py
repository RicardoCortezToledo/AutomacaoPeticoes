"""
Automacao do Projudi-TJGO (https://projudi.tjgo.jus.br/).

IMPORTANTE: NAO e o mesmo software/versao do Projudi-TJPR (ver
projudi_peticionar.py, baseado em framesets legados mainFrame/
userMainFrame, ids proprios do TJPR) - o Projudi-TJGO e uma versao mais
nova, com URLs/ids proprios. Nunca reaproveitar funcoes de
projudi_peticionar.py aqui sem confirmar ao vivo que o seletor bate.

CORRECAO (2026-08-09, confirmado ao vivo via teste automatizado): apesar
do paragrafo acima, a 'Area do Advogado' do Projudi-TJGO TAMBEM usa um
iframe chamado 'userMainFrame' (`<iframe name="userMainFrame" id="Principal">`)
pra renderizar o conteudo das telas internas (ex.: Cadastro de Processo
Comum) - so o menu superior fica fora do iframe. Confirmado inspecionando
o DOM ao vivo: o link 'Cadastrar Processos' tem `target="userMainFrame"`,
e apos o clique os campos do Passo 1 (grauProcesso1 etc.) só existem
DENTRO desse iframe, nunca no documento principal. Por isso toda funcao
que mexe em campos de tela (depois do menu) precisa
driver.switch_to.frame(...) pro iframe 'userMainFrame' antes de procurar
elementos - _entrar_no_iframe_principal centraliza isso.

CONTEXTO (2026-08-09, confirmado ao vivo pelo usuario): TJGO estava
catalogado com o PJD-TJGO (https://pjd.tjgo.jus.br/) como sistema
principal, mas o cadastro de peticionamento la esta DESABILITADO - o
proprio PJD orienta usar o Projudi-TJGO como alternativa. Por isso
tj_catalog.json foi atualizado: Projudi-TJGO agora e o sistema PRINCIPAL
pra GO ('sistema': 'projudi-tjgo'), PJD vira fallback.

Mapeamento sendo feito ao vivo, tela por tela, com o usuario logado
manualmente (certificado fisico) enquanto ele descreve os elementos -
nunca adivinhar campos sem confirmacao ao vivo. Ainda NAO ligado ao
orquestrador (orquestrador_eproc.py) - o valor 'projudi-tjgo' do catalogo
e proposital, NAO cai no roteamento generico 'projudi'/'pjd' (que rodaria
a logica do TJPR, incompativel), entao por enquanto cai no fluxo manual
seguro (_resolver_sistema_nao_treinado) ate o mapeamento terminar.
"""
import json
import os
import re
import time

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

import configuracoes
import eproc_peticionar
import extrair_endereco
import telegram_alertas
import whatsapp_client
import verificar_minuta

XPATH_BOTAO_ACESSAR_CERTIFICADO = (
    "//input[@type='submit' and @value='Acessar com Certificado Digital']"
)


def clicar_certificado_digital(driver, log=print, timeout=15):
    """
    Clica no botao 'Acessar com Certificado Digital' da tela inicial do
    Projudi-TJGO. Existe um botao PARECIDO na mesma tela ('Cadastro com
    Certificado Digital', pra quem ainda nao tem cadastro no sistema) -
    por isso usa o texto EXATO do @value (nunca substring/contains), pra
    nunca clicar no botao errado.
    """
    try:
        botao = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.XPATH, XPATH_BOTAO_ACESSAR_CERTIFICADO))
        )
    except Exception as e:
        log(
            "AVISO: nao achei o botao 'Acessar com Certificado Digital' em "
            f"{timeout}s: {eproc_peticionar._mensagem_curta(e)}"
        )
        return False

    try:
        botao.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao)
    log("OK: 'Acessar com Certificado Digital' clicado.")
    return True


def aguardar_login_advogado(driver, log=print, intervalo_aviso=4):
    """
    Espera SEM LIMITE DE TEMPO o advogado completar o login (selecionar
    token/certificado + digitar PIN) - mesma regra do resto do projeto
    (eproc/e-SAJ/PJe/Projudi-TJPR): a automacao NUNCA desiste sozinha por
    demora de login, so decisao explicita do usuario move a fila adiante.

    Detecta o fim do login pela presenca do link de menu 'Processos'
    (`<a class="menuA">Processos</a>`, visivel na 'Area do Advogado' logo
    apos autenticar).
    """
    inicio = time.time()
    proximo_aviso = 0.0
    while True:
        decorrido = time.time() - inicio
        if driver.find_elements(By.XPATH, "//a[contains(@class,'menuA') and normalize-space(text())='Processos']"):
            log(f"OK: 'Area do Advogado' detectada apos {decorrido:.0f}s (login concluido).")
            return
        if decorrido >= proximo_aviso:
            log(f"Aguardando usuario completar login (token/PIN/certificado)... ({decorrido:.0f}s)")
            proximo_aviso = decorrido + intervalo_aviso
        time.sleep(0.5)


def _entrar_no_iframe_principal(driver, log=print, timeout=15):
    """
    Volta pro documento principal e troca o contexto do Selenium pro
    iframe 'userMainFrame' (`<iframe name="userMainFrame" id="Principal">`),
    onde o Projudi-TJGO renderiza o conteudo das telas internas (ver nota
    no topo do arquivo). Precisa ser chamado antes de procurar qualquer
    campo de uma tela interna (ex.: Cadastro de Processo Comum).
    """
    driver.switch_to.default_content()
    try:
        iframe = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.NAME, "userMainFrame"))
        )
    except Exception as e:
        log(f"AVISO: nao achei o iframe 'userMainFrame' em {timeout}s: {eproc_peticionar._mensagem_curta(e)}")
        return False
    driver.switch_to.frame(iframe)
    return True


def abrir_cadastro_processo(driver, log=print, timeout=15):
    """
    Abre a tela 'Cadastro de Processo Comum' a partir da 'Area do
    Advogado': menu 'Processos' > submenu 'Cadastrar Processos'
    (`<a href="ProcessoCivel?PaginaAtual=4&dependente=false&fisico=false"
    target="userMainFrame">Cadastrar Processos</a>`).

    O link fica no documento principal (fora do iframe), mas o
    `target="userMainFrame"` faz o clique navegar DENTRO do iframe
    'userMainFrame' - por isso troca pro iframe (_entrar_no_iframe_principal)
    depois de clicar, antes de procurar o Passo 1.

    O submenu so fica visivel via HOVER no menu 'Processos' - em vez de
    simular o hover (fragil no Selenium), acha o link 'Cadastrar
    Processos' direto no DOM (ele existe mesmo escondido) e clica via JS,
    mesmo padrao ja usado noutros portais deste projeto pra itens
    escondidos ate hover (ex.: 'Editar parte' do e-SAJ).
    """
    driver.switch_to.default_content()
    try:
        link = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located(
                (By.XPATH, "//a[contains(@href, 'ProcessoCivel') and normalize-space(text())='Cadastrar Processos']")
            )
        )
    except Exception as e:
        log(f"AVISO: nao achei o link 'Cadastrar Processos' em {timeout}s: {eproc_peticionar._mensagem_curta(e)}")
        return False

    driver.execute_script("arguments[0].click();", link)

    if not _entrar_no_iframe_principal(driver, log=log, timeout=timeout):
        return False

    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "grauProcesso1"))
        )
    except Exception as e:
        log(f"AVISO: cliquei em 'Cadastrar Processos' mas a tela do Passo 1 nao apareceu a tempo: "
            f"{eproc_peticionar._mensagem_curta(e)}")
        return False

    log("OK: tela 'Cadastro de Processo Comum' (Passo 1) aberta.")
    return True


def _sugestoes_comarca_projudi_go(driver, texto, log=print, timeout=6):
    """
    Digita 'texto' no campo Comarca (id='Comarca') e devolve a lista de
    elementos <a> de sugestao do autocomplete proprio do Projudi-TJGO -
    NAO e jQuery UI (`ui-autocomplete`), e um `<ul class="UlAutoComplet"
    id="listaComarca">` populado via AJAX, confirmado ao vivo em
    2026-08-09: cada `<li class="listaAutoComplet"><a data_id1="<id
    interno>" ...>NOME DA COMARCA</a></li>`. Lista vazia se nada aparecer
    ate 'timeout'.
    """
    def _sugestoes_com_data_id(d):
        return [a for a in d.find_elements(By.CSS_SELECTOR, "#listaComarca a") if a.get_attribute("data_id1")]

    # Descarta sugestoes SEM 'data_id1' - elementos transitorios de um
    # re-render AJAX ainda incompleto (mesmo bug ja corrigido em
    # _selecionar_autocomplete_exato_ou_unico_projudi_go pros demais
    # campos - faltava aplicar aqui tambem). BUG REAL confirmado ao vivo
    # 2026-08-17 (Projudi-TJGO, cliente Weder Carlos Leal Bernardo,
    # Vicentinopolis/GO): sem esse filtro, a sugestao unica de
    # 'Vicentinopolis' as vezes vinha sem 'data_id1' ainda populado -
    # data_id_escolhido virava None e o clique falhava sempre (o seletor
    # 'a[data_id1='None']' nunca bate em nada de verdade). PIOR: a
    # unica sugestao de 'Vicentinopolis' as vezes NUNCA ganha 'data_id1'
    # dentro de uma UNICA rodada de digitacao (nao e so um instante
    # transitorio) - por isso reteta a digitacao INTEIRA do zero (campo
    # limpo, texto redigitado, nova chamada AJAX) ate 3x antes de desistir,
    # em vez de so esperar mais na mesma lista.
    for tentativa in range(1, 4):
        campo = driver.find_element(By.ID, "Comarca")
        campo.click()
        campo.clear()
        # Mesma cautela ja usada em campos com autocomplete/mascara no
        # resto do projeto - digitar devagar da tempo do JS de sugestao
        # reagir.
        for caractere in texto:
            campo.send_keys(caractere)
            time.sleep(0.05)

        try:
            WebDriverWait(driver, timeout).until(_sugestoes_com_data_id)
            return _sugestoes_com_data_id(driver)
        except Exception:
            if tentativa < 3:
                log(f"   AVISO: sugestao de Comarca pra '{texto}' ainda sem 'data_id1' valido "
                    f"(tentativa {tentativa}/3) - redigitando do zero...")
                time.sleep(0.5 * tentativa)
    return []


def _clicar_sugestao_por_data_id_projudi_go(driver, id_lista, data_id1, log=print, timeout=6):
    """
    Clica a sugestao de autocomplete cujo atributo `data_id1` == 'data_id1'
    DENTRO de '<ul id="id_lista">', relocalizando o elemento do ZERO a
    cada tentativa (nunca reusa uma referencia antiga).

    Confirmado ao vivo em 2026-08-09: cada tecla digitada no campo de
    busca dispara uma nova chamada AJAX (`BuscaPadraoCombo`) que
    RECRIA os <li>/<a> da lista - se o codigo guarda a referencia do
    elemento encontrada num instante e tenta clicar um pouco depois (ex.:
    depois de normalizar/comparar texto), o proprio parse assincrono da
    resposta seguinte pode ja ter substituido o DOM nesse meio-tempo,
    estourando StaleElementReferenceException (visto tanto aqui quanto
    nos radios do Passo 1 - ver preencher_tipo_processo_e_comarca). Por
    isso quem chama deve guardar so o 'data_id1' (string/numero estavel),
    nunca o WebElement, e usar esta funcao pra achar+clicar no ultimo
    instante.
    """
    ultimo_erro = None
    seletor = f"#{id_lista} a[data_id1='{data_id1}']"
    for tentativa in range(1, 4):
        try:
            elemento = WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, seletor))
            )
            try:
                elemento.click()
            except Exception:
                driver.execute_script("arguments[0].click();", elemento)
            return True
        except Exception as e:
            ultimo_erro = e
            time.sleep(0.5 * tentativa)
    log(f"AVISO: nao consegui clicar na sugestao (data_id1={data_id1!r}) de '{id_lista}' apos 3 tentativas: "
        f"{eproc_peticionar._mensagem_curta(ultimo_erro)}")
    return False


_MAPA_COMARCAS_TJGO = None


def _carregar_mapa_comarcas_tjgo():
    """
    Le mapa_comarcas_tjgo.json (municipio -> comarca responsavel, extraido
    do Anexo I da Lei de Organizacao Judiciaria de Goias) uma unica vez por
    execucao - varios municipios de GO nao tem comarca propria (ex.:
    Vicentinopolis e jurisdicionado pela comarca de Pontalina, confirmado
    ao vivo 2026-08-17) e o autocomplete de Comarca do Projudi-TJGO so
    aceita o nome da COMARCA, nunca o do municipio satelite. {} (nunca
    None) se o arquivo nao existir/estiver corrompido - nunca trava o
    pipeline por causa desse catalogo auxiliar.
    """
    global _MAPA_COMARCAS_TJGO
    if _MAPA_COMARCAS_TJGO is not None:
        return _MAPA_COMARCAS_TJGO
    caminho = os.path.join(extrair_endereco.BASE_DIR, "mapa_comarcas_tjgo.json")
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            bruto = json.load(f)
    except Exception:
        _MAPA_COMARCAS_TJGO = {}
        return _MAPA_COMARCAS_TJGO
    _MAPA_COMARCAS_TJGO = {
        verificar_minuta._sem_acento(k).strip().upper(): v
        for k, v in bruto.items()
        if not k.startswith("_")
    }
    return _MAPA_COMARCAS_TJGO


def _resolver_comarca_por_mapa(cidade_texto):
    """Municipio (normalizado) -> nome oficial da comarca, ou None se nao estiver no mapa (ver _carregar_mapa_comarcas_tjgo)."""
    if not cidade_texto:
        return None
    mapa = _carregar_mapa_comarcas_tjgo()
    return mapa.get(verificar_minuta._sem_acento(cidade_texto).strip().upper())


def selecionar_comarca_projudi_go(driver, cidade_texto, cep=None, log=print, timeout=6):
    """
    Resolve e seleciona a Comarca do Passo 1 (Cadastro de Processo Comum)
    a partir da cidade do cliente extraida da minuta - mesmo padrao ja
    usado no eproc/PJe (ver eproc_peticionar.preencher_etapa1 e
    pje_peticionar.preencher_dados_iniciais). Ordem de tentativas:
    1) o nome da cidade como veio da minuta; 2) se nao achar, a COMARCA
    oficial responsavel por essa cidade via mapa_comarcas_tjgo.json (ver
    _resolver_comarca_por_mapa - cobre cidades sem comarca propria, ex.:
    Vicentinopolis -> Pontalina); 3) se ainda nao achar e 'cep' for
    informado, resolve o MUNICIPIO OFICIAL do CEP via ViaCEP
    (extrair_endereco.resolver_municipio_por_cep) e tenta de novo (cobre
    o caso do endereco na minuta vir com uma frase mais longa/informal
    que nao bate como substring de nenhuma opcao).

    Confirmado ao vivo em 2026-08-09 (cliente Gilker Evangelista Duarte,
    Catalao/GO): o campo Comarca so mostra sugestao(oes) DEPOIS que o
    autocomplete AJAX povoa `<ul id="listaComarca">`; clicar o <a> da
    sugestao preenche tanto o campo visivel 'Comarca' quanto o campo
    oculto 'Id_Comarca' (o ID interno que o Projudi-TJGO realmente usa).

    Se sobrar mais de uma sugestao, tenta bater o texto EXATO (sem acento/
    maiuscula) primeiro; se nao houver exata e sobrar mais de uma, NAO
    ADIVINHA - loga as opcoes vistas e retorna False (mesma regra do
    resto do projeto: nunca escolher as cegas entre varias opcoes
    parecidas).
    """
    sugestoes = _sugestoes_comarca_projudi_go(driver, cidade_texto, log=log, timeout=timeout)

    comarca_mapeada = None
    if not sugestoes:
        comarca_mapeada = _resolver_comarca_por_mapa(cidade_texto)
        if comarca_mapeada and verificar_minuta._sem_acento(comarca_mapeada).upper() != verificar_minuta._sem_acento(cidade_texto or "").upper():
            log(f"AVISO: '{cidade_texto}' nao trouxe sugestao de Comarca - tentando a comarca oficial "
                f"(Anexo I do TJGO): '{comarca_mapeada}'.")
            sugestoes = _sugestoes_comarca_projudi_go(driver, comarca_mapeada, log=log, timeout=timeout)
        else:
            comarca_mapeada = None

    municipio_cep = None
    if not sugestoes and cep:
        municipio_cep = extrair_endereco.resolver_municipio_por_cep(cep, log=log)
        if municipio_cep and verificar_minuta._sem_acento(municipio_cep).upper() != verificar_minuta._sem_acento(cidade_texto or "").upper():
            log(f"AVISO: '{cidade_texto}' nao trouxe sugestao de Comarca - tentando o municipio oficial do CEP "
                f"{cep} (ViaCEP): '{municipio_cep}'.")
            sugestoes = _sugestoes_comarca_projudi_go(driver, municipio_cep, log=log, timeout=timeout)

    if not sugestoes:
        complemento = f" nem para '{municipio_cep}' (CEP {cep})" if municipio_cep else ""
        log(f"AVISO: nenhuma sugestao de Comarca apareceu pra '{cidade_texto}'{complemento} - preencher manualmente.")
        return False

    alvo_norm = verificar_minuta._sem_acento(municipio_cep or comarca_mapeada or cidade_texto).strip().upper()
    escolhida = next(
        (s for s in sugestoes if verificar_minuta._sem_acento(s.text).strip().upper() == alvo_norm),
        None,
    )
    if escolhida is None:
        if len(sugestoes) == 1:
            escolhida = sugestoes[0]
        else:
            vistas = [s.text for s in sugestoes]
            log(f"AVISO: {len(sugestoes)} sugestoes de Comarca pra '{cidade_texto}', nenhuma exata - "
                f"nao vou adivinhar (opcoes vistas: {vistas}).")
            return False

    # Guarda so o texto e o data_id1 (estaveis) - NUNCA reusa o WebElement
    # pra clicar, ver _clicar_sugestao_por_data_id_projudi_go.
    texto_escolhido = escolhida.text
    data_id_escolhido = escolhida.get_attribute("data_id1")
    if not _clicar_sugestao_por_data_id_projudi_go(driver, "listaComarca", data_id_escolhido, log=log, timeout=timeout):
        return False

    try:
        WebDriverWait(driver, timeout).until(
            lambda d: (d.find_element(By.ID, "Id_Comarca").get_attribute("value") or "").strip()
        )
    except Exception as e:
        log(f"AVISO: cliquei na sugestao '{texto_escolhido}' mas o campo oculto Id_Comarca nao confirmou: "
            f"{eproc_peticionar._mensagem_curta(e)}")
        return False

    log(f"OK: Comarca selecionada = '{texto_escolhido}' (Id_Comarca={driver.find_element(By.ID, 'Id_Comarca').get_attribute('value')}).")
    # Guardado no driver pra selecionar_area_distribuicao_projudi_go usar
    # como termo de busca (nao 'cidade_texto') - BUG REAL confirmado ao
    # vivo 2026-08-17 (cliente Weder Carlos Leal Bernardo, Vicentinopolis/
    # GO): quando a Comarca selecionada veio do mapa_comarcas_tjgo.json
    # (cidade sem comarca propria, ver _resolver_comarca_por_mapa), as
    # opcoes de Area de Distribuicao vem prefixadas com o nome da COMARCA
    # ('Pontalina - Cível'), nunca com o da cidade original
    # ('Vicentinópolis - Cível') - buscar pela cidade nunca bate.
    driver._vitorbot_comarca_selecionada = texto_escolhido
    return True


def _sugestoes_autocomplete_projudi_go(driver, id_campo, id_lista, texto, log=print, timeout=6):
    """
    Versao generica de _sugestoes_comarca_projudi_go pros demais campos com
    o MESMO widget de autocomplete proprio do Projudi-TJGO (confirmado ao
    vivo em 2026-08-09 tambem em 'AreaDistribuicao'/'listaAreaDistribuicao'
    e 'ProcessoTipo'/'listaProcessoTipo' - mesma estrutura
    `<ul id="lista<Campo>" class="UlAutoComplet"><li><a data_id1=... data_desc1="...">`,
    so muda o id do campo/da lista). Digita 'texto' em 'id_campo' e devolve
    os elementos <a> de sugestao ('data_desc1' tem o texto limpo, sem os
    codigos numericos que aparecem no texto visivel do <a>).

    BUG REAL confirmado ao vivo em 2026-08-10 (fluxo completo via
    orquestrador, logo apos selecionar Area de Distribuicao): o campo
    seguinte da cascata (aqui, Classe) pode estourar
    StaleElementReferenceException bem no INICIO (campo.click()/clear())
    se o campo anterior ainda estiver disparando seu proprio re-render
    assincrono (mesma causa-raiz ja documentada nos radios/Comarca - ver
    preencher_tipo_processo_e_comarca) - ali a chamada tinha retry, mas
    esta funcao (usada por Area de Distribuicao/Classe direto, sem
    _selecionar_autocomplete_exato_ou_unico_projudi_go no meio) nao tinha.
    Reteta a interacao inteira do zero (nunca reusa 'campo' de uma
    tentativa anterior).
    """
    ultimo_erro = None
    for _tentativa in range(1, 4):
        try:
            campo = driver.find_element(By.ID, id_campo)
            campo.click()
            campo.clear()
            for caractere in texto:
                campo.send_keys(caractere)
                time.sleep(0.05)
            try:
                WebDriverWait(driver, timeout).until(
                    lambda d: d.find_elements(By.CSS_SELECTOR, f"#{id_lista} a")
                )
            except Exception:
                return []
            return driver.find_elements(By.CSS_SELECTOR, f"#{id_lista} a")
        except Exception as e:
            ultimo_erro = e
            time.sleep(0.5)
    log(f"AVISO: campo '{id_campo}' ficou instavel (re-render) apos 3 tentativas: {eproc_peticionar._mensagem_curta(ultimo_erro)}")
    return []


def selecionar_area_distribuicao_projudi_go(driver, cidade_texto, competencia="Cível", log=print, timeout=6):
    """
    Passo 1 - campo 'Area de Distribuicao' (id='AreaDistribuicao',
    autocomplete populado em `<ul id="listaAreaDistribuicao">`), so
    habilitado depois da Comarca ja selecionada (ver o parametro em
    cascata 'Id_Comarca' no atributo onkeyup do proprio campo).

    Confirmado ao vivo em 2026-08-09 (Catalao/GO): buscar so a cidade
    (ex.: 'Civel') devolve VARIAS opcoes pra mesma Comarca, uma por
    competencia/vara (ex.: 'Catalao - Civel', 'Catalao - Infancia e
    Juventude Civel', 'Catalao - Juizado Especial Civel') - cada
    'data_desc1' e "<Cidade> - <Competencia>". Por isso exige bater
    EXATAMENTE o texto depois do ' - ' com 'competencia' (normalizado sem
    acento/maiuscula), nunca so uma substring - senao 'Civel' bateria
    tambem em 'Juizado Especial Civel'/'Infancia e Juventude Civel'.

    Bloqueio adicional (regra absoluta do escritorio - ver
    verificar_minuta.proibir_juizado_especial): mesmo que o match exato
    par acima nunca devesse deixar passar Juizado Especial, chama a
    validacao explicitamente antes de clicar, por seguranca.
    """
    sugestoes = _sugestoes_autocomplete_projudi_go(
        driver, "AreaDistribuicao", "listaAreaDistribuicao", competencia, log=log, timeout=timeout
    )
    if not sugestoes:
        log(f"AVISO: nenhuma sugestao de Area de Distribuicao apareceu buscando '{competencia}' - preencher manualmente.")
        return False

    competencia_norm = verificar_minuta._sem_acento(competencia).strip().upper()
    candidatas = []
    for s in sugestoes:
        desc = (s.get_attribute("data_desc1") or s.text or "").strip()
        data_id = s.get_attribute("data_id1")
        partes = [p.strip() for p in desc.split(" - ")]
        if len(partes) >= 2 and verificar_minuta._sem_acento(partes[-1]).upper() == competencia_norm:
            candidatas.append((data_id, desc, partes[0]))

    cidade_norm = verificar_minuta._sem_acento(cidade_texto or "").strip().upper()
    escolhida_tupla = next((c for c in candidatas if verificar_minuta._sem_acento(c[2]).upper() == cidade_norm), None)
    if escolhida_tupla is None and len(candidatas) == 1:
        escolhida_tupla = candidatas[0]

    if escolhida_tupla is None:
        vistas = [s.get_attribute("data_desc1") or s.text for s in sugestoes]
        log(f"AVISO: nao achei '{cidade_texto} - {competencia}' exato entre as sugestoes de Area de Distribuicao "
            f"(opcoes vistas: {vistas}) - nao vou adivinhar.")
        return False

    # Guarda so o data_id1 (estavel) - NUNCA reusa o WebElement pra clicar,
    # ver _clicar_sugestao_por_data_id_projudi_go.
    data_id_escolhido, desc_escolhida, _ = escolhida_tupla
    verificar_minuta.proibir_juizado_especial(desc_escolhida, log=log)

    if not _clicar_sugestao_por_data_id_projudi_go(driver, "listaAreaDistribuicao", data_id_escolhido, log=log, timeout=timeout):
        return False

    try:
        WebDriverWait(driver, timeout).until(
            lambda d: (d.find_element(By.ID, "Id_AreaDistribuicao").get_attribute("value") or "").strip()
        )
    except Exception as e:
        log(f"AVISO: cliquei em '{desc_escolhida}' mas o campo oculto Id_AreaDistribuicao nao confirmou: "
            f"{eproc_peticionar._mensagem_curta(e)}")
        return False

    log(f"OK: Area de Distribuicao selecionada = '{desc_escolhida}'.")
    return True


def selecionar_classe_projudi_go(driver, texto_busca="Procedimento Comum", texto_alvo="Procedimento Comum Cível", log=print, timeout=6):
    """
    Passo 1 - campo 'Classe' (id='ProcessoTipo', autocomplete em
    `<ul id="listaProcessoTipo">`), habilitado depois da Area de
    Distribuicao. Confirmado ao vivo em 2026-08-09: buscar 'Procedimento
    Comum' traz varias opcoes da mesma arvore CNJ (ex.: 'Procedimento
    Comum Civel', 'Liquidacao de Sentenca pelo Procedimento Comum',
    'Liquidacao Provisoria de Sentenca pelo Procedimento Comum') - por
    isso exige que a opcao TERMINE (suffix exato, sem acento/maiuscula)
    com 'texto_alvo', nunca so contains - as opcoes de liquidacao tambem
    contem a substring 'Procedimento Comum'.
    """
    sugestoes = _sugestoes_autocomplete_projudi_go(
        driver, "ProcessoTipo", "listaProcessoTipo", texto_busca, log=log, timeout=timeout
    )
    if not sugestoes:
        log(f"AVISO: nenhuma sugestao de Classe apareceu buscando '{texto_busca}' - preencher manualmente.")
        return False

    alvo_norm = verificar_minuta._sem_acento(texto_alvo).strip().upper()
    escolhida = next(
        (
            s for s in sugestoes
            if verificar_minuta._sem_acento((s.get_attribute("data_desc1") or s.text or "")).strip().upper().endswith(alvo_norm)
        ),
        None,
    )
    if escolhida is None:
        vistas = [s.get_attribute("data_desc1") or s.text for s in sugestoes]
        log(f"AVISO: nenhuma opcao de Classe termina em '{texto_alvo}' (opcoes vistas: {vistas}) - nao vou adivinhar.")
        return False

    # Guarda so o data_id1 (estavel) - NUNCA reusa o WebElement pra clicar,
    # ver _clicar_sugestao_por_data_id_projudi_go.
    desc_escolhida = escolhida.get_attribute("data_desc1") or escolhida.text
    data_id_escolhido = escolhida.get_attribute("data_id1")
    if not _clicar_sugestao_por_data_id_projudi_go(driver, "listaProcessoTipo", data_id_escolhido, log=log, timeout=timeout):
        return False

    try:
        WebDriverWait(driver, timeout).until(
            lambda d: (d.find_element(By.ID, "Id_ProcessoTipo").get_attribute("value") or "").strip()
        )
    except Exception as e:
        log(f"AVISO: cliquei em '{desc_escolhida}' mas o campo oculto Id_ProcessoTipo nao confirmou: "
            f"{eproc_peticionar._mensagem_curta(e)}")
        return False

    log(f"OK: Classe selecionada = '{desc_escolhida}'.")
    return True


def selecionar_assunto_projudi_go(driver, texto_busca="Jogo", texto_alvo="Jogo e Aposta", log=print, timeout=15):
    """
    Passo 1 - secao 'ASSUNTO(S)': diferente de Comarca/Area/Classe, NAO e
    um autocomplete inline - o botao lupa (id='imaLocalizarAssunto') abre
    uma tela de busca DENTRO do mesmo iframe (URL muda pra
    '/ProcessoCivel' sem querystring), com campo 'nomeBusca1' (Assunto) e
    botao 'formLocalizarBotao' (Localizar). Confirmado ao vivo em
    2026-08-09.

    Regra universal dos casos de Ludopatia (MESMA do eproc - ver
    eproc_peticionar.TEXTO_ASSUNTO/CODIGO_ASSUNTO_FALLBACK - alterada em
    2026-08-04 depois de distribuicao indevida no TJRJ): busca primeiro
    'Jogo' e exige a folha EXATA cujo caminho termina em 'Jogo e Aposta'
    (Direito Civil -> Obrigacoes -> Especies de Contratos -> Jogo e
    Aposta, codigo CNJ 9605 no TJGO) - nunca cai em "qualquer assunto de
    Direito Civil"/"Jogos de Bingo"/"Jogos-Sorteios-Promocoes comerciais"
    so por conterem a palavra. Fallback 'Dano material' (usado no eproc
    quando nao ha folha de Jogo/Aposta) AINDA NAO mapeado aqui - se essa
    folha nao existir num tribunal futuro, a funcao para e avisa, nao
    adivinha.

    A cada assunto incluido, o Projudi-TJGO volta sozinho pra tela do
    Passo 1 (a lista de campos - Comarca/Area/Classe/Prioridade/Valor -
    permanece preenchida) e adiciona uma linha na tabela 'ASSUNTO(S)'.
    """
    try:
        botao_lupa = driver.find_element(By.ID, "imaLocalizarAssunto")
    except Exception as e:
        log(f"AVISO: botao de busca de Assunto (id=imaLocalizarAssunto) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False
    try:
        botao_lupa.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_lupa)

    try:
        campo_busca = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "nomeBusca1"))
        )
    except Exception as e:
        log(f"AVISO: tela de busca de Assunto nao abriu a tempo: {eproc_peticionar._mensagem_curta(e)}")
        return False

    campo_busca.click()
    campo_busca.clear()
    campo_busca.send_keys(texto_busca)
    driver.find_element(By.ID, "formLocalizarBotao").click()

    alvo_norm = verificar_minuta._sem_acento(texto_alvo).strip().upper()
    try:
        botao_selecionar = WebDriverWait(driver, timeout).until(
            lambda d: next(
                (
                    b for b in d.find_elements(By.CSS_SELECTOR, "button[name='formLocalizarimgEditar']")
                    if verificar_minuta._sem_acento(b.get_attribute("data_desc1") or "").strip().upper().endswith(alvo_norm)
                ),
                False,
            )
        )
    except Exception:
        try:
            linhas = driver.find_elements(By.CSS_SELECTOR, "#CorpoTabela button[name='formLocalizarimgEditar']")
            vistas = [b.get_attribute("data_desc1") for b in linhas]
        except Exception:
            vistas = []
        log(f"AVISO: nenhuma folha de Assunto pra '{texto_busca}' termina em '{texto_alvo}' "
            f"(opcoes vistas: {vistas}) - nao vou adivinhar. Preencher manualmente.")
        return False

    desc_escolhida = botao_selecionar.get_attribute("data_desc1")
    verificar_minuta.proibir_juizado_especial(desc_escolhida, log=log)
    try:
        botao_selecionar.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_selecionar)

    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "grauProcesso1"))
        )
    except Exception as e:
        log(f"AVISO: assunto '{desc_escolhida}' selecionado, mas nao voltou pra tela do Passo 1 a tempo: "
            f"{eproc_peticionar._mensagem_curta(e)}")
        return False

    log(f"OK: Assunto incluido = '{desc_escolhida}'.")
    return True


def preencher_valor_causa_projudi_go(driver, valor_texto, log=print, timeout=10):
    """
    Passo 1 - campo 'Valor' (id='Valor'): mascara de moeda propria do
    Projudi-TJGO (`onkeyup="MascaraValor(this)"`) - digitando so os
    DIGITOS (sem pontuacao) ela formata sozinha como 'R$ 0,00'. Confirmado
    ao vivo em 2026-08-09: digitar os digitos de '55.000,00' (ou seja,
    '5500000') resulta no campo mostrando '55.000,00'.

    'valor_texto' e o mesmo formato ja usado no resto do projeto (ex.:
    saida de extrair_endereco.extrair_valor_causa, tipo '55.000,00') -
    essa funcao extrai so os digitos, ignorando pontos/virgula/R$.
    """
    digitos = "".join(c for c in (valor_texto or "") if c.isdigit())
    if not digitos:
        log(f"AVISO: valor da causa '{valor_texto}' nao tem nenhum digito - campo 'Valor' nao sera preenchido.")
        return False

    try:
        campo = driver.find_element(By.ID, "Valor")
    except Exception as e:
        log(f"AVISO: campo 'Valor' (id=Valor) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False

    campo.click()
    campo.clear()
    for caractere in digitos:
        campo.send_keys(caractere)
        time.sleep(0.05)

    try:
        WebDriverWait(driver, timeout).until(
            lambda d: (d.find_element(By.ID, "Valor").get_attribute("value") or "").strip()
        )
    except Exception as e:
        log(f"AVISO: digitei o Valor mas o campo nao confirmou nenhum texto: {eproc_peticionar._mensagem_curta(e)}")
        return False

    valor_confirmado = driver.find_element(By.ID, "Valor").get_attribute("value")
    log(f"OK: Valor da causa preenchido = '{valor_confirmado}' (a partir de '{valor_texto}').")
    return True


def preencher_tipo_processo_e_comarca(driver, comarca_texto, cep=None, log=print):
    """
    Passo 1 do Cadastro de Processo Comum (Projudi-TJGO) - confirmado ao
    vivo ate agora (2026-08-09): os 4 radios de Tipo do Processo e a
    resolucao+selecao da Comarca (ver selecionar_comarca_projudi_go). O
    resto do Passo 1 (Area de Distribuicao/Classe/Assunto(s)/Prioridade/
    Valor/Partes) AINDA NAO foi mapeado - fica pra continuar quando o
    usuario mandar os proximos prints.

    'cep', se fornecido (ex.: dados['cep'] extraido da minuta via
    extrair_endereco), habilita o fallback de Comarca por municipio
    oficial do CEP quando 'comarca_texto' (normalmente a cidade da
    minuta) nao bater com nenhuma sugestao do autocomplete.

    Radios (ids fixos, confirmados ao vivo):
      - grauProcesso1     -> '1º Grau'
      - tipoProcessoCivel -> 'Cível'
      - comAssistencia    -> 'Com Gratuidade da Justiça'
      - semDependencia    -> 'Sem Dependência'

    Cada clique e conferido com is_selected() antes de seguir pro
    proximo - "nao levantou excecao" nao prova que o radio realmente
    marcou (principio ja estabelecido no projeto).

    Entra no iframe 'userMainFrame' (_entrar_no_iframe_principal) antes de
    procurar qualquer campo - ver nota no topo do arquivo. Seguro chamar
    de novo mesmo se abrir_cadastro_processo ja tiver deixado o driver
    dentro do iframe.
    """
    if not _entrar_no_iframe_principal(driver, log=log):
        return False

    radios_em_ordem = (
        ("grauProcesso1", "1º Grau"),
        ("tipoProcessoCivel", "Cível"),
        ("comAssistencia", "Com Gratuidade da Justiça"),
        ("semDependencia", "Sem Dependência"),
    )
    for id_radio, rotulo in radios_em_ordem:
        try:
            radio = driver.find_element(By.ID, id_radio)
        except Exception as e:
            log(f"AVISO: radio '{rotulo}' (id={id_radio}) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
            return False
        if not radio.is_selected():
            try:
                radio.click()
            except Exception:
                driver.execute_script("arguments[0].click();", radio)
            # Confirmado ao vivo em 2026-08-09: marcar um radio dispara um
            # re-render assincrono do formulario (revela os proximos campos
            # da cascata, ex.: Comarca so aparece depois dos 4 radios) - ler
            # 'radio.is_selected()' na MESMA referencia logo em seguida pode
            # estourar StaleElementReferenceException nesse meio-tempo, por
            # isso reacha o elemento do zero antes de conferir.
            time.sleep(0.5)
            try:
                radio = driver.find_element(By.ID, id_radio)
            except Exception as e:
                log(f"AVISO: radio '{rotulo}' (id={id_radio}) sumiu do DOM apos o clique: {eproc_peticionar._mensagem_curta(e)}")
                return False
        if not radio.is_selected():
            log(f"AVISO: cliquei no radio '{rotulo}' (id={id_radio}) mas ele nao ficou marcado - parando.")
            return False
        log(f"OK: radio '{rotulo}' marcado.")

    if not comarca_texto:
        log("AVISO: minuta nao trouxe Comarca - campo 'Comarca' nao sera preenchido.")
        return False

    return selecionar_comarca_projudi_go(driver, comarca_texto, cep=cep, log=log)


# ---------------------------------------------------------------------
# Partes (Polo Ativo/Passivo) - Passo 1, mapeado ao vivo em 2026-08-09
# (cliente Gilker Evangelista Duarte, Catalao/GO, contra SORTENABET
# GAMING BRASIL S.A e ESPORTES GAMING BRASIL LTDA)
# ---------------------------------------------------------------------

ID_BOTAO_LOCALIZAR_PROMOVENTE = "imaLocalizarPartePromovente"  # Polo Ativo
ID_BOTAO_LOCALIZAR_PROMOVIDO = "imaLocalizarPartePromovido"  # Polo Passivo


def _preencher_campo_simples_projudi_go(driver, id_campo, texto, log=print):
    """
    Preenche um <input> comum (sem mascara/autocomplete) do Cadastro de
    Parte - Logradouro/Numero/Complemento/Nome em alguns casos. Faz
    scrollIntoView antes de clicar: confirmado ao vivo em 2026-08-09 que
    um <label> flutuante as vezes intercepta o clique num campo fora da
    area visivel da janela (ElementClickInterceptedException).
    """
    campo = driver.find_element(By.ID, id_campo)
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", campo)
    try:
        campo.click()
    except Exception:
        driver.execute_script("arguments[0].click();", campo)
    campo.clear()
    campo.send_keys(texto)


def _preencher_cep_projudi_go(driver, id_campo, cep_texto, log=print, timeout=6):
    """
    Preenche um campo de CEP mascarado (`MascaraCEP`/`DigitarCEP`, mesmo
    padrao usado em varias telas do Projudi-TJGO). BUG REAL confirmado ao
    vivo em 2026-08-09 (varias tentativas ate isolar): chamar
    `campo.clear()` ANTES de digitar corrompe o valor final (ex.: vira
    '000000007' em vez de '75701-480') - a mascara reage ao evento de
    foco/blur que o .clear() do Selenium dispara internamente de um jeito
    que o JS do site nao espera. A correcao e NUNCA usar .clear() nesse
    campo especifico: zera o value direto via JS e digita os digitos numa
    unica chamada de send_keys (nao em loop char a char).
    """
    digitos = "".join(c for c in (cep_texto or "") if c.isdigit())
    if not digitos:
        log(f"AVISO: CEP '{cep_texto}' nao tem nenhum digito - campo '{id_campo}' nao sera preenchido.")
        return False
    campo = driver.find_element(By.ID, id_campo)
    driver.execute_script("arguments[0].scrollIntoView({block:'center'}); arguments[0].value = '';", campo)
    try:
        campo.click()
    except Exception:
        driver.execute_script("arguments[0].click();", campo)
    campo.send_keys(digitos)
    time.sleep(0.5)
    return True


def _selecionar_autocomplete_exato_ou_unico_projudi_go(
    driver, id_campo, id_lista, id_hidden, textos_busca, log=print, timeout=6
):
    """
    Versao mais simples dos seletores de Comarca/Area/Classe: tenta cada
    texto de 'textos_busca' (nessa ordem, primeiro que der resultado
    ganha) e aceita a sugestao cujo 'data_desc1' bate EXATO (sem acento/
    maiuscula); se nao houver exata mas sobrar so UMA sugestao distinta
    (por data_id1), usa essa. Usado pelos campos mais simples do Cadastro
    de Parte (Estado/Cidade/EstadoCivil/Profissao/Bairro) que nao tem a
    logica extra de competencia/Juizado Especial da Area de Distribuicao.
    'textos_busca' pode ser uma string unica ou uma lista/tupla de
    tentativas (ex.: bairro cru da minuta, depois so o primeiro token) -
    nunca adivinha entre 2+ opcoes ambiguas, so tenta o proximo texto.
    Retorna (True, descricao_escolhida) ou (False, ultimas_opcoes_vistas).
    """
    if isinstance(textos_busca, str):
        textos_busca = [textos_busca]

    ultimas_vistas = []
    for texto in textos_busca:
        texto = (texto or "").strip()
        if not texto:
            continue

        # Textos longos (ex.: profissao "empregado com carteira assinada")
        # disparam VARIAS chamadas AJAX seguidas (uma por tecla) que
        # recriam a lista de sugestoes - lendo atributos dos elementos
        # capturados um instante antes pode estourar
        # StaleElementReferenceException nesse meio-tempo (mesma causa-raiz
        # dos radios/Comarca). Reteta com uma nova busca do zero.
        resultado_texto = None
        for _tentativa in range(3):
            try:
                sugestoes = _sugestoes_autocomplete_projudi_go(driver, id_campo, id_lista, texto, log=log, timeout=timeout)
                if not sugestoes:
                    resultado_texto = "sem_sugestao"
                    break

                alvo_norm = verificar_minuta._sem_acento(texto).strip().upper()
                # Descarta sugestoes SEM 'data_id1' - elementos transitorios
                # de um re-render AJAX ainda incompleto (confirmado ao vivo
                # em 2026-08-09: as vezes uma <a> chega sem esse atributo
                # por um instante), nunca clicaveis de verdade.
                sugestoes_validas = [s for s in sugestoes if s.get_attribute("data_id1")]
                escolhida = next(
                    (s for s in sugestoes_validas if verificar_minuta._sem_acento(s.get_attribute("data_desc1") or s.text or "").strip().upper() == alvo_norm),
                    None,
                )
                candidatos_unicos = {
                    (s.get_attribute("data_id1"), (s.get_attribute("data_desc1") or s.text or "").strip())
                    for s in sugestoes_validas
                }
                ultimas_vistas = [desc for _, desc in candidatos_unicos]

                if not candidatos_unicos:
                    resultado_texto = "sem_sugestao"
                    break

                if escolhida is not None:
                    data_id = escolhida.get_attribute("data_id1")
                    desc = escolhida.get_attribute("data_desc1") or escolhida.text
                elif len(candidatos_unicos) == 1:
                    data_id, desc = next(iter(candidatos_unicos))
                else:
                    resultado_texto = "ambiguo"
                    break
                resultado_texto = (data_id, desc)
                break
            except Exception:
                time.sleep(0.5)
                continue

        if resultado_texto in (None, "sem_sugestao", "ambiguo"):
            continue  # nada/ambiguo pra esse texto - tenta o proximo da lista
        data_id, desc = resultado_texto

        if not _clicar_sugestao_por_data_id_projudi_go(driver, id_lista, data_id, log=log, timeout=timeout):
            return False, ultimas_vistas
        if id_hidden:
            try:
                WebDriverWait(driver, timeout).until(
                    lambda d: (d.find_element(By.ID, id_hidden).get_attribute("value") or "").strip()
                )
            except Exception:
                pass
        log(f"OK: '{id_campo}' selecionado = '{desc}' (buscado por '{texto}').")
        return True, desc

    log(f"AVISO: nenhuma sugestao exata/unica de '{id_campo}' pra {textos_busca} "
        f"(ultimas opcoes vistas: {ultimas_vistas}) - nao vou adivinhar.")
    return False, ultimas_vistas


def _pedacos_bairro_projudi_go(bairro_texto):
    """
    Pedacos alternativos pra tentar no autocomplete de Bairro - ver
    preencher_endereco_cadastro_parte_projudi_go. Primeiro os trechos
    separados por '/' ou ',' (ex.: 'Dezoito do Forte Empresarial/
    Alphaville' -> 2 trechos), depois cada PALAVRA individual (ex.:
    'Dezoito' sozinho) - confirmado ao vivo em 2026-08-09 que o catalogo
    de bairros do Projudi-TJGO as vezes usa uma ORDEM DIFERENTE de
    palavras da minuta ('Empresarial Dezoito do Forte' no catalogo vs
    'Dezoito do Forte Empresarial' na minuta), entao a frase inteira
    nunca bate como substring, mas uma palavra rara isolada (ex.
    'Dezoito') acha a unica opcao certa. Nunca adivinha: cada tentativa
    so e aceita se exata ou UNICA candidata (ver
    _selecionar_autocomplete_exato_ou_unico_projudi_go).
    """
    trechos = [p.strip() for p in (bairro_texto or "").replace("/", ",").split(",")]
    trechos = [p for p in trechos if p]
    palavras = [p for p in (bairro_texto or "").split() if len(p) > 3]
    vistos = set()
    resultado = []
    for candidato in trechos + palavras:
        if candidato not in vistos:
            vistos.add(candidato)
            resultado.append(candidato)
    return resultado


def preencher_endereco_cadastro_parte_projudi_go(driver, uf, cidade, bairro, logradouro, numero, complemento, cep, log=print, timeout=6):
    """
    Preenche a secao ENDERECO do Cadastro de Parte (Pessoa Fisica ou
    Juridica) do Projudi-TJGO - mesma tela usada tanto pro Polo Ativo
    quanto pro Polo Passivo. Cascata confirmada ao vivo em 2026-08-09:

      1. Estado (autocomplete, ex.: 'Goias') -> preenche sozinho o campo
         'UF' (readonly, so-leitura - nunca digitar direto nele).
      2. Cidade/'BairroCidade' (autocomplete, habilitado depois do
         Estado) -> cascade por 'Id_Estado'.
      3. Bairro (autocomplete TAMBEM, nao e texto livre - confirmado ao
         vivo: digitar um bairro fora do catalogo sem selecionar a
         sugestao deixa o campo oculto 'Id_Bairro' vazio e a inclusao
         falha com "Bairro e campo requerido" mesmo com o texto visivel
         preenchido). Bairros extraidos da minuta as vezes vem com nomes
         compostos/ambiguos (ex.: 'Dezoito do Forte Empresarial/
         Alphaville') - tenta o texto completo, depois cada pedaco
         separado por '/', nunca adivinha se sobrar mais de uma opcao.
      4. Logradouro/Numero/Complemento: texto livre comum.
      5. Cep: campo mascarado - ver _preencher_cep_projudi_go (NUNCA
         .clear() nele).

    Alguns campos podem ja vir PRE-PREENCHIDOS automaticamente (ex.: Polo
    Passivo por CNPJ busca os dados oficiais da Receita Federal sozinho -
    ver incluir_reu_pessoa_juridica_projudi_go) - por isso cada peca so e
    preenchida se ainda estiver vazia, nunca sobrescreve um valor que o
    proprio Projudi-TJGO ja trouxe de uma fonte oficial.
    """
    uf_atual = (driver.find_element(By.ID, "UF").get_attribute("value") or "").strip()
    if not uf_atual and uf:
        ok, _ = _selecionar_autocomplete_exato_ou_unico_projudi_go(
            driver, "Estado", "listaEstado", "Id_Estado", uf, log=log, timeout=timeout
        )
        if not ok:
            return False

    cidade_atual = (driver.find_element(By.ID, "BairroCidade").get_attribute("value") or "").strip()
    if not cidade_atual and cidade:
        ok, _ = _selecionar_autocomplete_exato_ou_unico_projudi_go(
            driver, "BairroCidade", "listaBairroCidade", "Id_BairroCidade", cidade, log=log, timeout=timeout
        )
        if not ok:
            return False

    bairro_atual = (driver.find_element(By.ID, "Bairro").get_attribute("value") or "").strip()
    if not bairro_atual and bairro:
        tentativas_bairro = [bairro] + _pedacos_bairro_projudi_go(bairro)
        ok, _ = _selecionar_autocomplete_exato_ou_unico_projudi_go(
            driver, "Bairro", "listaBairro", "Id_Bairro", tentativas_bairro, log=log, timeout=timeout
        )
        if not ok:
            log(f"AVISO: Bairro '{bairro}' nao foi selecionado do catalogo - Cadastro de Parte "
                "provavelmente vai falhar com 'Bairro e campo requerido'. Preencher manualmente.")

    if logradouro and not (driver.find_element(By.ID, "Logradouro").get_attribute("value") or "").strip():
        _preencher_campo_simples_projudi_go(driver, "Logradouro", logradouro, log=log)
    if numero and not (driver.find_element(By.ID, "Numero").get_attribute("value") or "").strip():
        _preencher_campo_simples_projudi_go(driver, "Numero", numero, log=log)
    if complemento and not (driver.find_element(By.ID, "Complemento").get_attribute("value") or "").strip():
        _preencher_campo_simples_projudi_go(driver, "Complemento", complemento, log=log)
    if cep and not (driver.find_element(By.ID, "Cep").get_attribute("value") or "").strip():
        _preencher_cep_projudi_go(driver, "Cep", cep, log=log, timeout=timeout)

    return True


def _desmarcar_juizo_100_digital_projudi_go(driver, log=print):
    """
    Desliga o checkbox 'Deseja aderir ao Juizo 100% Digital?' (id=
    'digital100'), que vem MARCADO por padrao no Cadastro de Parte.
    BLOQUEIO REAL confirmado ao vivo em 2026-08-09: com ele marcado, o
    Projudi-TJGO recusa 'Inserir' pro Polo Ativo com "Para processos 100%
    Digitais o Email/Telefone dos Polos ATIVOS devem estar preenchidos" -
    dados que normalmente nao temos da minuta. Adesao ao Juizo 100%
    Digital e decisao do cliente/advogado, nao algo pra automacao marcar
    por padrao - por isso desmarca sempre. Idempotente (nao faz nada se
    o campo nao existir nessa tela ou ja estiver desmarcado).
    """
    els = driver.find_elements(By.ID, "digital100")
    if not els:
        return
    if els[0].is_selected():
        try:
            els[0].click()
        except Exception:
            driver.execute_script("arguments[0].click();", els[0])
        log("OK: 'Juizo 100% Digital' desmarcado (evita exigir Email/Telefone do Polo Ativo).")


def _fechar_modal_aviso_projudi_go(driver, log=print, timeout=3):
    """Fecha o dialog jQuery UI de aviso (ex.: 'Bairro e campo requerido') se aparecer, sem travar se nao aparecer."""
    try:
        botao = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "button.ui-dialog-titlebar-close"))
        )
        driver.execute_script("arguments[0].click();", botao)
        time.sleep(0.5)
        return True
    except Exception:
        return False


def _iniciar_busca_parte_projudi_go(driver, botao_localizar_id, documento, tipo, log=print, timeout=15):
    """
    Abre a tela 'Busca de Partes' (botao lupa do Polo Ativo/Passivo -
    ver ID_BOTAO_LOCALIZAR_PROMOVENTE/ID_BOTAO_LOCALIZAR_PROMOVIDO),
    escolhe o filtro CPF ou CNPJ e submete a busca. 'tipo' e 'cpf' ou
    'cnpj'. Confirmado ao vivo em 2026-08-09: o campo de digitacao MUDA
    de id conforme o filtro - 'CpfId' (name='cpf') pro filtro CPF,
    'CnpjId' (name='cnpj') pro filtro CNPJ - digitar no campo errado
    (escondido, `style="display:none"`) da ElementNotInteractableException.
    """
    try:
        botao = driver.find_element(By.ID, botao_localizar_id)
    except Exception as e:
        log(f"AVISO: botao de localizar parte (id={botao_localizar_id}) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False
    try:
        botao.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao)

    try:
        WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, "filtroCpf")))
    except Exception as e:
        log(f"AVISO: tela 'Busca de Partes' nao abriu a tempo: {eproc_peticionar._mensagem_curta(e)}")
        return False

    digitos = "".join(c for c in (documento or "") if c.isdigit())
    if tipo == "cnpj":
        radio = driver.find_element(By.ID, "filtroCnpj")
        id_campo_doc = "CnpjId"
    else:
        radio = driver.find_element(By.ID, "filtroCpf")
        id_campo_doc = "CpfId"
    if not radio.is_selected():
        try:
            radio.click()
        except Exception:
            driver.execute_script("arguments[0].click();", radio)
        time.sleep(0.3)

    campo_doc = WebDriverWait(driver, timeout).until(
        lambda d: next((e for e in d.find_elements(By.ID, id_campo_doc) if e.is_displayed()), False)
    )
    driver.execute_script("arguments[0].value = '';", campo_doc)
    campo_doc.click()
    campo_doc.send_keys(digitos)

    botao_buscar = driver.find_element(By.CSS_SELECTOR, "input[name='imgSubmeter']")
    try:
        botao_buscar.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_buscar)
    time.sleep(1.5)
    return True


def _confirmar_voltou_pro_passo1_projudi_go(driver, log=print, timeout=15):
    try:
        WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, "grauProcesso1")))
        return True
    except Exception as e:
        log(f"AVISO: nao voltou pra tela do Passo 1 a tempo apos 'Inserir': {eproc_peticionar._mensagem_curta(e)}")
        return False


def incluir_parte_pessoa_fisica_projudi_go(driver, botao_localizar_id, cpf, dados_pessoa, log=print, timeout=15):
    """
    Inclui uma pessoa fisica num polo (Ativo/Passivo/etc - 'botao_localizar_id'
    decide qual). Busca por CPF; se o Projudi-TJGO nao encontrar cadastro
    existente, cai direto na tela 'Cadastro de Parte'.

    Confirmado ao vivo em 2026-08-09 (cliente Gilker Evangelista Duarte):
    a busca por CPF dispara uma consulta ASSINCRONA a uma base oficial
    (Nome/Data de Nascimento/Nome da Mae voltam preenchidos e TRAVADOS -
    `readonly` - com `title="origem: base oficial/consulta CNPJ"`) que
    pode terminar alguns segundos DEPOIS da tela abrir - por isso espera
    um pouco e SO digita o Nome manualmente se o campo continuar vazio E
    editavel (nunca sobrescreve um Nome que a base oficial ja confirmou).

    'dados_pessoa' aceita: nome, sexo ('M'/'F'), estado_civil, profissao,
    uf, cidade, bairro, logradouro, numero, complemento, cep - todos
    opcionais, mas o Projudi-TJGO exige pelo menos Nome/UF/Cidade/Bairro/
    Logradouro/CEP pra aceitar 'Inserir' (campos com *).

    Se a busca por CPF trouxer uma tela de RESULTADOS (parte ja
    cadastrada em outro processo) em vez do Cadastro de Parte direto,
    esse fluxo AINDA NAO foi mapeado - loga AVISO e para (nunca adivinha
    qual resultado usar).
    """
    if not _iniciar_busca_parte_projudi_go(driver, botao_localizar_id, cpf, "cpf", log=log, timeout=timeout):
        return False

    try:
        WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, "Nome")))
    except Exception as e:
        log(f"AVISO: apos buscar CPF {cpf}, a tela 'Cadastro de Parte' nao apareceu (talvez tenha achado "
            f"resultado(s) existente(s) - fluxo ainda nao mapeado): {eproc_peticionar._mensagem_curta(e)}")
        return False

    time.sleep(2)  # da tempo da consulta assincrona a base oficial terminar (ver docstring)
    campo_nome = driver.find_element(By.ID, "Nome")
    nome_atual = (campo_nome.get_attribute("value") or "").strip()
    if not nome_atual:
        if not dados_pessoa.get("nome"):
            log(f"AVISO: CPF {cpf} nao foi encontrado na base oficial e 'dados_pessoa' nao trouxe 'nome' - "
                "nao vou preencher as cegas.")
            return False
        _preencher_campo_simples_projudi_go(driver, "Nome", dados_pessoa["nome"], log=log)
        log(f"OK: Nome '{dados_pessoa['nome']}' digitado manualmente (CPF nao encontrado na base oficial).")
    else:
        log(f"OK: Nome confirmado pela base oficial = '{nome_atual}'.")

    sexo = dados_pessoa.get("sexo")
    if sexo:
        sel_sexo = driver.find_elements(By.CSS_SELECTOR, "select[name='Sexo']")
        if sel_sexo and not (sel_sexo[0].get_attribute("value") or "").strip():
            Select(sel_sexo[0]).select_by_value(sexo)

    if dados_pessoa.get("estado_civil") and not (driver.find_element(By.ID, "EstadoCivil").get_attribute("value") or "").strip():
        _selecionar_autocomplete_exato_ou_unico_projudi_go(
            driver, "EstadoCivil", "listaEstadoCivil", "Id_EstadoCivil", dados_pessoa["estado_civil"], log=log
        )
    if dados_pessoa.get("profissao") and not (driver.find_element(By.ID, "Profissao").get_attribute("value") or "").strip():
        _selecionar_autocomplete_exato_ou_unico_projudi_go(
            driver, "Profissao", "listaProfissao", "Id_Profissao", dados_pessoa["profissao"], log=log
        )

    preencher_endereco_cadastro_parte_projudi_go(
        driver,
        dados_pessoa.get("uf"), dados_pessoa.get("cidade"), dados_pessoa.get("bairro"),
        dados_pessoa.get("logradouro"), dados_pessoa.get("numero"), dados_pessoa.get("complemento"),
        dados_pessoa.get("cep"), log=log,
    )

    _desmarcar_juizo_100_digital_projudi_go(driver, log=log)

    botao_inserir = driver.find_element(By.CSS_SELECTOR, "input[name='imgInserir'][value='Inserir']")
    try:
        botao_inserir.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_inserir)
    time.sleep(1.5)

    if _fechar_modal_aviso_projudi_go(driver, log=log):
        log("AVISO: 'Inserir' abriu um aviso de validacao (ex.: campo obrigatorio faltando) - "
            "revisar manualmente os dados da parte.")
        return False

    if not _confirmar_voltou_pro_passo1_projudi_go(driver, log=log, timeout=timeout):
        return False

    log(f"OK: parte pessoa fisica incluida (CPF {cpf}).")
    return True


def incluir_reu_pessoa_juridica_projudi_go(driver, cnpj, dados_reu, log=print, timeout=15):
    """
    Inclui uma pessoa juridica no Polo Passivo (ID_BOTAO_LOCALIZAR_PROMOVIDO)
    a partir do CNPJ. DOIS caminhos confirmados ao vivo em 2026-08-09
    (reu SORTENABET GAMING BRASIL S.A):

      1. CNPJ nunca visto pelo Projudi-TJGO: a busca volta pra MESMA tela
         com um botao extra 'Cadastrar Parte' (name='imgJustificar') -
         precisa clicar nele pra abrir o Cadastro de Parte.
      2. CNPJ ja cadastrado alguma vez (ex.: mesma empresa re/inclusa num
         processo anterior - o cadastro de partes do Projudi-TJGO e
         compartilhado entre processos, nao por processo): a busca cai
         DIRETO na tela 'Cadastro de Parte' (igual ao fluxo de pessoa
         fisica), sem passar pelo botao 'Cadastrar Parte'.

    Nos dois casos, uma vez no Cadastro de Parte, o Projudi-TJGO busca os
    dados OFICIAIS da Receita Federal sozinho (Nome/Telefone/E-mail/
    Logradouro/Numero/Complemento/UF/Cidade/CEP chegam TODOS
    pre-preenchidos) - so o Bairro tende a ficar vazio (precisa ser
    resolvido do catalogo de autocomplete, ver
    preencher_endereco_cadastro_parte_projudi_go). 'dados_reu' (formato
    de extrair_endereco.extrair_dados_reus) so serve de FALLBACK pros
    campos que a consulta oficial deixar vazios - nunca sobrescreve o que
    ja veio preenchido.

    Se nenhum dos dois (nem botao 'Cadastrar Parte', nem campo 'Nome')
    aparecer - ex.: uma tela de RESULTADOS com mais de uma parte
    encontrada - esse fluxo AINDA NAO foi mapeado, loga AVISO e para.
    """
    if not _iniciar_busca_parte_projudi_go(driver, ID_BOTAO_LOCALIZAR_PROMOVIDO, cnpj, "cnpj", log=log, timeout=timeout):
        return False

    try:
        elemento = WebDriverWait(driver, timeout).until(
            lambda d: (
                next((e for e in d.find_elements(By.CSS_SELECTOR, "input[name='imgJustificar']") if e.is_displayed()), None)
                or next((e for e in d.find_elements(By.ID, "Nome") if e.is_displayed()), None)
            )
        )
    except Exception as e:
        log(f"AVISO: apos buscar CNPJ {cnpj}, nem o botao 'Cadastrar Parte' nem a tela 'Cadastro de Parte' "
            f"apareceram (talvez uma tela de RESULTADOS com mais de uma parte - fluxo ainda nao mapeado): "
            f"{eproc_peticionar._mensagem_curta(e)}")
        return False

    if elemento.get_attribute("name") == "imgJustificar":
        log(f"OK: CNPJ {cnpj} nao cadastrado ainda - clicando 'Cadastrar Parte'.")
        try:
            elemento.click()
        except Exception:
            driver.execute_script("arguments[0].click();", elemento)
        try:
            WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, "Nome")))
        except Exception as e:
            log(f"AVISO: tela 'Cadastro de Parte' (pessoa juridica) nao abriu a tempo: {eproc_peticionar._mensagem_curta(e)}")
            return False
    else:
        log(f"OK: CNPJ {cnpj} ja estava cadastrado no Projudi-TJGO - foi direto pro Cadastro de Parte.")
    time.sleep(1)  # da tempo da consulta oficial (Receita Federal) preencher os campos sozinha

    nome_oficial = (driver.find_element(By.ID, "Nome").get_attribute("value") or "").strip()
    if nome_oficial:
        log(f"OK: dados da Receita Federal encontrados para o CNPJ {cnpj}: '{nome_oficial}'.")
    else:
        log(f"AVISO: CNPJ {cnpj} nao trouxe Nome da consulta oficial - conferir manualmente.")

    preencher_endereco_cadastro_parte_projudi_go(
        driver,
        dados_reu.get("uf"), dados_reu.get("cidade"), dados_reu.get("bairro"),
        dados_reu.get("logradouro"), dados_reu.get("numero_endereco"), dados_reu.get("complemento"),
        dados_reu.get("cep"), log=log,
    )

    botao_inserir = driver.find_element(By.CSS_SELECTOR, "input[name='imgInserir'][value='Inserir']")
    try:
        botao_inserir.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_inserir)
    time.sleep(1.5)

    if _fechar_modal_aviso_projudi_go(driver, log=log):
        log("AVISO: 'Inserir' abriu um aviso de validacao (ex.: Bairro nao selecionado do catalogo) - "
            "revisar manualmente os dados do reu.")
        return False

    if not _confirmar_voltou_pro_passo1_projudi_go(driver, log=log, timeout=timeout):
        return False

    log(f"OK: reu pessoa juridica incluido (CNPJ {cnpj}).")
    return True


def incluir_reus_projudi_go(driver, dados_reus, log=print):
    """
    Inclui TODOS os reus de 'dados_reus' (dict CNPJ -> dados, formato de
    extrair_endereco.extrair_dados_reus) no Polo Passivo, um de cada vez,
    chamando incluir_reu_pessoa_juridica_projudi_go. Para no primeiro reu
    que falhar (nunca segue incluindo os demais com o formulario num
    estado desconhecido) e retorna False; True se todos entrarem.
    """
    for cnpj, dados_reu in dados_reus.items():
        if not incluir_reu_pessoa_juridica_projudi_go(driver, cnpj, dados_reu, log=log):
            log(f"AVISO: falha ao incluir o reu CNPJ {cnpj} - parando (nao vou incluir os demais reus "
                "com o formulario num estado incerto).")
            return False
    return True


# ---------------------------------------------------------------------
# Passo 2 - Upload de Arquivos - assinatura externa obrigatoria
# ---------------------------------------------------------------------
# Confirmado ao vivo em 2026-08-10: diferente de e-SAJ/eproc/PJe (que
# assinam o PDF puro no MOMENTO do protocolo, com o certificado ja logado
# no navegador), o Passo 2 do Projudi-TJGO SO aceita arquivo JA ASSINADO
# (.p7s) - o proprio input de upload tem `accept=".p7s"` e o servidor
# rejeita qualquer outra extensao com um alert() JS, mesmo enviando o PDF
# puro direto pro <input type=file> via Selenium (contornando o filtro do
# seletor nativo do SO). O advogado assina cada PDF num app Java DESKTOP
# separado ("Servico de Assinatura Digital", baixado como sai.jar pelo
# link "Assinador Externo" da propria tela,
# https://acessopublico.s3.tjgo.jus.br/jar/sai.jar) - fora do navegador,
# fora do alcance do Selenium. Essa automacao NAO tem ferramenta de UI
# Automation generica pra apps Windows arbitrarios (so pywinauto pontual
# pra janela do PIN, ver pin_certificado.py) - por isso esse passo
# continua manual: a automacao so ORIENTA o advogado (janela com
# instrucao + botao ROXO "Voltar para o Robo") e CONFERE se os .p7s
# realmente apareceram na pasta certa antes de seguir, repetindo a
# orientacao ate estar correto. Cor ROXA (nao o verde tradicional do
# "Voltar para o Robo" generico do resto do projeto - ver
# AutomacaoPeticoesGoogleDrive.COLOR_GREEN) pedido explicito do usuario
# 2026-08-10, pra deixar claro visualmente que essa pausa e ESPECIFICA de
# assinatura externa, nao uma pane generica do pipeline.

XPATH_LINK_ASSINADOR_EXTERNO = "//a[contains(text(), 'Assinador Externo')]"

# Mesmo roxo ja usado em AutomacaoPeticoesGoogleDrive.py pro botao "Abrir
# fallback" (#7c3aed/#6d28d9) - reaproveitado aqui por consistencia visual
# com o resto do app, nao duplicado por acaso. Nao importa o modulo da GUI
# direto (evita acoplar este script aos efeitos colaterais de import de
# AutomacaoPeticoesGoogleDrive.py - mesmo principio ja usado noutras
# duplicacoes de constante no projeto, ver NOME_ARQUIVO_PROTOCOLADO em
# eproc_peticionar.py).
COR_ROXO_ASSINATURA = "#7c3aed"
COR_ROXO_ASSINATURA_HOVER = "#6d28d9"
COR_FUNDO_DIALOGO_ASSINATURA = "#463F3F"
COR_TEXTO_DIALOGO_ASSINATURA = "#F8FAFC"


def abrir_assinador_externo_projudi_go(driver, log=print, timeout=15):
    """
    Clica no link 'Assinador Externo' do Passo 2 (Upload de Arquivos), que
    baixa/abre o app Java de assinatura (sai.jar). O Edge pode mostrar uma
    barra de download nativa perguntando 'O que deseja fazer com
    sai.jar?' (Abrir/Salvar) - isso fica FORA do DOM da pagina, o Selenium
    nao enxerga nem clica nela; a janela de instrucao mostrada em seguida
    (ver aguardar_assinatura_externa_projudi_go) ja avisa o advogado pra
    clicar em 'Abrir' se isso aparecer.
    """
    try:
        link = WebDriverWait(driver, timeout).until(
            EC.element_to_be_clickable((By.XPATH, XPATH_LINK_ASSINADOR_EXTERNO))
        )
    except Exception as e:
        log(f"AVISO: link 'Assinador Externo' nao encontrado em {timeout}s: {eproc_peticionar._mensagem_curta(e)}")
        return False
    try:
        link.click()
    except Exception:
        driver.execute_script("arguments[0].click();", link)
    log("OK: 'Assinador Externo' clicado - sai.jar deve comecar a baixar/abrir.")
    return True


def pasta_assinados_projudi_go(pasta_cliente):
    """
    Subpasta 'Assinados' dentro da pasta do cliente - convencao pedida
    pelo usuario 2026-08-10: SEMPRE esse nome, sempre dentro da pasta do
    cliente, especificamente pro Projudi-TJGO (os outros portais nao
    precisam de arquivo pre-assinado). Cria se nao existir.
    """
    pasta = os.path.join(pasta_cliente, "Assinados")
    os.makedirs(pasta, exist_ok=True)
    return pasta


def _nome_normalizado_para_comparar_p7s(nome_arquivo):
    """
    Remove extensao(oes)/espacos/acentos/pontuacao pra comparar o nome de
    um PDF original (ex.: 'Procuração - Fulano [REG].pdf') com o .p7s
    gerado pelo assinador externo - confirmado ao vivo que o app Java as
    vezes lista/salva os nomes SEM espaco entre as palavras.
    """
    base = nome_arquivo
    while True:
        raiz, ext = os.path.splitext(base)
        if ext.lower() in (".pdf", ".p7s"):
            base = raiz
            continue
        break
    base = verificar_minuta._sem_acento(base).upper()
    return re.sub(r"[^A-Z0-9]+", "", base)


def arquivos_assinados_faltando_projudi_go(pasta_assinados, nomes_pdfs_originais):
    """
    Confere se ha um .p7s correspondente (por nome normalizado - ver
    _nome_normalizado_para_comparar_p7s) pra CADA nome em
    'nomes_pdfs_originais'. Retorna a lista dos que ainda faltam (vazia =
    tudo certo). Nunca confia so na CONTAGEM de arquivos na pasta - um
    .p7s duplicado/de outro documento mascararia um arquivo real faltando.
    """
    if not os.path.isdir(pasta_assinados):
        return list(nomes_pdfs_originais)
    p7s_existentes = [n for n in os.listdir(pasta_assinados) if n.lower().endswith(".p7s")]
    normalizados_existentes = {_nome_normalizado_para_comparar_p7s(n) for n in p7s_existentes}
    faltando = []
    for nome_pdf in nomes_pdfs_originais:
        alvo = _nome_normalizado_para_comparar_p7s(nome_pdf)
        if not any(alvo in existente or existente in alvo for existente in normalizados_existentes):
            faltando.append(nome_pdf)
    return faltando


def _mostrar_dialogo_assinatura_externa_projudi_go(pasta_assinados, nomes_faltando, primeira_vez):
    """
    Janela BLOQUEANTE (fica parada ate o advogado clicar) com a instrucao
    de onde salvar os .p7s + botao ROXO 'Voltar para o Robo' - ver nota no
    topo desta secao pro motivo da cor diferente. Sem dependencia da GUI
    principal do projeto (customtkinter) - roda standalone com tkinter
    puro (stdlib), mesmo padrao de "funciona sozinho, GUI pode sobrescrever
    depois" ja usado em eproc_peticionar.aguardar_retomada_manual.
    """
    import tkinter as tk

    if primeira_vez:
        titulo = "Assinatura externa necessaria (Projudi-TJGO)"
        corpo = (
            "O Projudi-TJGO so aceita arquivos JA ASSINADOS (.p7s) no upload.\n\n"
            "1. Se o Edge perguntar o que fazer com 'sai.jar', clique em Abrir.\n"
            "2. Na janela 'Servico de Assinatura Digital', clique em Adicionar\n"
            "   e escolha os PDFs do cliente.\n"
            "3. Em 'Pasta onde ficara o(s) arquivo(s) assinado(s)', clique em\n"
            "   Selecionar e escolha EXATAMENTE esta pasta:\n\n"
            f"      {pasta_assinados}\n\n"
            "4. Clique no botao de recarregar (abaixo de 'Escolha o Certificado').\n"
            "5. Marque o certificado VITOR ANDRE VIANA.\n"
            "6. Clique em 'Assinar'.\n\n"
            "Quando os .p7s estiverem na pasta acima, clique no botao roxo abaixo."
        )
    else:
        titulo = "Ainda faltam arquivos assinados"
        lista = "\n".join(f"  - {n}" for n in nomes_faltando)
        corpo = (
            f"Ainda nao encontrei .p7s correspondente pra:\n\n{lista}\n\n"
            "Confira se todos foram assinados e salvos exatamente em:\n\n"
            f"      {pasta_assinados}\n\n"
            "Quando corrigir, clique no botao roxo abaixo de novo."
        )

    janela = tk.Tk()
    janela.title(titulo)
    janela.attributes("-topmost", True)
    janela.configure(bg=COR_FUNDO_DIALOGO_ASSINATURA)
    janela.geometry("580x380")

    tk.Label(
        janela, text=corpo, justify="left", anchor="w", wraplength=540,
        bg=COR_FUNDO_DIALOGO_ASSINATURA, fg=COR_TEXTO_DIALOGO_ASSINATURA, font=("Segoe UI", 10),
    ).pack(padx=20, pady=20, fill="both", expand=True)

    def _clicou():
        janela.destroy()

    btn = tk.Button(
        janela, text="🤖 Voltar para o Robô", command=_clicou,
        bg=COR_ROXO_ASSINATURA, fg="#ffffff", activebackground=COR_ROXO_ASSINATURA_HOVER,
        activeforeground="#ffffff", font=("Segoe UI", 11, "bold"), relief="flat",
        padx=20, pady=10, cursor="hand2",
    )
    btn.pack(pady=(0, 20))
    janela.protocol("WM_DELETE_WINDOW", _clicou)

    janela.mainloop()


def aguardar_assinatura_externa_projudi_go(pasta_cliente, nomes_pdfs_originais, log=print):
    """
    Loop principal da assinatura externa: mostra a janela de instrucao
    (_mostrar_dialogo_assinatura_externa_projudi_go), e quando o advogado
    clica 'Voltar para o Robo', confere se TODOS os PDFs de
    'nomes_pdfs_originais' ja tem .p7s correspondente em 'pasta_cliente/
    Assinados' (ver arquivos_assinados_faltando_projudi_go). Se faltar
    algum, mostra a janela de novo (agora so listando o que falta) e
    repete - nunca segue pro upload com arquivo faltando. Retorna o
    caminho da pasta 'Assinados' quando tudo estiver certo.
    """
    pasta_assinados = pasta_assinados_projudi_go(pasta_cliente)
    primeira_vez = True
    while True:
        faltando = arquivos_assinados_faltando_projudi_go(pasta_assinados, nomes_pdfs_originais)
        if not faltando:
            log(f"OK: os {len(nomes_pdfs_originais)} PDF(s) tem .p7s correspondente em '{pasta_assinados}'.")
            return pasta_assinados
        log(f"Aguardando assinatura externa - ainda faltam {len(faltando)}/{len(nomes_pdfs_originais)}: {faltando}")
        _mostrar_dialogo_assinatura_externa_projudi_go(pasta_assinados, faltando, primeira_vez)
        primeira_vez = False


def garantir_documentos_assinados_projudi_go(driver, pasta_cliente, nomes_pdfs_originais, log=print):
    """Orquestra o passo inteiro: clica 'Assinador Externo' e so retorna quando os .p7s estiverem prontos."""
    abrir_assinador_externo_projudi_go(driver, log=log)
    return aguardar_assinatura_externa_projudi_go(pasta_cliente, nomes_pdfs_originais, log=log)


# ---------------------------------------------------------------------
# Passo 2 - Upload de Arquivos - classificacao por 'Tipo de Arquivos'
# ---------------------------------------------------------------------
# Catalogo de 'Tipo de Arquivos' MAPEADO AO VIVO em 2026-08-10 (cliente
# Gilker Evangelista Duarte) - MUITO mais enxuto que o catalogo de 'Tipo
# do documento' do e-SAJ ou 'Classe' do Projudi-TJPR (ver
# projudi_peticionar.CLASSIFICACAO_DOCUMENTOS_PROJUDI, que tem ~10
# categorias especificas tipo 'Comprovante de Pagamento'/'CPF'/'Laudo
# Medico'). Buscando ao vivo no autocomplete 'arquivoTipo' do
# Projudi-TJGO, SO restaram 'Procuração', 'Petição Inicial' e 'Outros' -
# termos como 'Comprovante', 'Residencia', 'Hipossuficiencia',
# 'Documento(s) Pessoal(is)', 'Pagamento', 'Extrato', 'Sigilo Bancario',
# 'Declaracao', 'Anexo' NAO bateram em nenhuma opcao (confirmado com
# varias tentativas e limpeza de dialogo/overlay entre buscas, pra nao
# confundir com o bug abaixo). Por isso, seguindo pedido explicito do
# usuario 2026-08-10 ("se nao achar, coloque como outro"): qualquer PDF
# que nao seja a Procuracao ou a Minuta (Peticao Inicial) cai direto em
# 'Outros' - nao tenta adivinhar uma categoria mais especifica que nao
# existe nesse tribunal.
#
# BUG REAL confirmado ao vivo (o mesmo autocomplete): buscar termos SEM
# nenhum resultado ocasionalmente devolve, em vez de uma lista vazia, um
# dialog jQuery UI de "Erro na Consulta - Usuario invalido ou sessao
# expirada..." - MENSAGEM FALSA (a sessao continua valida; buscas
# seguintes no MESMO campo funcionam normalmente). Nao tratar esse dialog
# como sessao realmente expirada - so fechar e considerar "sem opcao
# encontrada" (cai no fallback 'Outros').
CLASSIFICACAO_ARQUIVOS_PROJUDI_GO = [
    ("PROCURACAO", "Procuração"),
    ("MINUTA", "Petição Inicial"),
]
TIPO_ARQUIVO_FALLBACK_PROJUDI_GO = "Outros"


def _tipo_arquivo_padrao_projudi_go(nome_arquivo):
    """Tipo de Arquivo pelo nome, usando CLASSIFICACAO_ARQUIVOS_PROJUDI_GO (primeira substring que bater ganha)."""
    nome_normalizado = verificar_minuta._sem_acento(nome_arquivo).upper()
    for chave, tipo in CLASSIFICACAO_ARQUIVOS_PROJUDI_GO:
        if chave in nome_normalizado:
            return tipo
    return None


def _fechar_dialogos_soltos_projudi_go(driver, log=None):
    """
    Remove qualquer `.ui-widget-overlay`/`.ui-dialog` preso na tela via JS
    (nao clica em botao - o dialog as vezes intercepta ate o proprio botao
    'OK'/'Fechar'). Cobre o "Erro na Consulta - Usuario invalido ou sessao
    expirada..." (MENSAGEM FALSA - ver nota historica em
    CLASSIFICACAO_ARQUIVOS_PROJUDI_GO, confirmada so na busca de 'Tipo de
    Arquivos') e, confirmado ao vivo 2026-08-17 (cliente Weder Carlos Leal
    Bernardo), a MESMA mensagem falsa aparecendo tambem em outras chamadas
    AJAX do Passo 2 (upload/'Selecionar Todos'/'Concluir') - nao e
    exclusiva do campo de busca, entao chamar defensivamente antes de
    QUALQUER interacao do Passo 2 evita que um dialog velho intercepte o
    proximo clique. Nunca falha se nao houver nada pra fechar.
    """
    elementos = driver.find_elements(By.CSS_SELECTOR, ".ui-widget-overlay, .ui-dialog")
    if elementos and log:
        log("AVISO: dialog/overlay solto na tela (provavel 'sessao expirada' falso) - fechando antes de continuar.")
    for elemento in elementos:
        try:
            driver.execute_script("arguments[0].remove();", elemento)
        except Exception:
            pass


def selecionar_tipo_arquivo_projudi_go(driver, tipo_texto, log=print, timeout=8):
    """
    Seleciona 'tipo_texto' no campo 'Tipo de Arquivos' (id='arquivoTipo',
    autocomplete `<ul id="listaarquivoTipo">`, mesmo padrao ja usado em
    Comarca/Area/Classe/Assunto). Fecha qualquer dialog/overlay preso de
    uma busca anterior antes de tentar (ver bug do "Erro na Consulta"
    falso na nota da secao) - nunca deixa um dialog velho interceptar o
    clique no campo.
    """
    _fechar_dialogos_soltos_projudi_go(driver)
    ok, _ = _selecionar_autocomplete_exato_ou_unico_projudi_go(
        driver, "arquivoTipo", "listaarquivoTipo", "id_ArquivoTipo", tipo_texto, log=log, timeout=timeout
    )
    return ok


def enviar_arquivo_assinado_projudi_go(driver, caminho_p7s, log=print, timeout=20):
    """
    Envia 'caminho_p7s' pro `<input type="file" id="fileupload" accept=".p7s">`
    do Passo 2. Confirmado ao vivo em 2026-08-10: o campo ja fica
    interagivel sem precisar clicar antes no botao 'Anexar Arquivos'
    (`send_keys` direto funciona, mesmo padrao ja usado no e-SAJ pra
    upload sem depender de dialogo nativo do SO). O proprio Projudi-TJGO
    rejeita qualquer extensao != '.p7s' com um alert() JS nativo - se
    'caminho_p7s' nao terminar em '.p7s', nem tenta (evita destravar esse
    alert por engano).
    """
    if not caminho_p7s.lower().endswith(".p7s"):
        log(f"AVISO: '{caminho_p7s}' nao e um .p7s - nao vou tentar enviar (Projudi-TJGO so aceita .p7s).")
        return False

    # Fecha qualquer dialog de "sessao expirada" falso deixado por uma
    # interacao anterior (ver _fechar_dialogos_soltos_projudi_go) - senao
    # ele intercepta o clique/campo desta funcao.
    _fechar_dialogos_soltos_projudi_go(driver, log=log)
    campo = driver.find_element(By.ID, "fileupload")
    # CAUSA RAIZ do "bug conhecido de duplicacao na LISTA DE ARQUIVOS"
    # (documentado desde 2026-08-10, so agora resolvido - confirmado ao
    # vivo 2026-08-17, cliente Weder Carlos Leal Bernardo): 'fileupload' e
    # um <input type="file"> que ACUMULA os arquivos de send_keys()
    # anteriores em vez de ser substituido - cada novo upload reenviava
    # TODOS os .p7s ja enviados antes junto com o novo, classificados com
    # o 'Tipo de Arquivos' selecionado NAQUELE momento (por isso o ultimo
    # lote inteiro saia como 'Petição Inicial', tipo do ultimo arquivo).
    # Zera o value do input via JS antes de cada envio pra garantir que
    # 'campo.files' tenha SO o arquivo novo quando o onchange dispara.
    driver.execute_script("arguments[0].value = '';", campo)
    campo.send_keys(caminho_p7s)

    try:
        alerta = WebDriverWait(driver, 3).until(EC.alert_is_present())
        texto_alerta = alerta.text
        alerta.accept()
        log(f"AVISO: Projudi-TJGO rejeitou '{os.path.basename(caminho_p7s)}': {texto_alerta}")
        return False
    except Exception:
        pass

    _fechar_dialogos_soltos_projudi_go(driver, log=log)
    nome_base = os.path.basename(caminho_p7s)
    # BUG REAL confirmado ao vivo 2026-08-17 (cliente Weder Carlos Leal
    # Bernardo): a tabela LISTA DE ARQUIVOS mostra o nome do arquivo em
    # minusculo e SEM acento (ex.: "autorizacaodequebra...pdf"), mas o
    # nome original ('nome_base') tem maiuscula/acento (ex.:
    # "AutorizaçãodeQuebra...pdf") - a comparacao direta NUNCA batia,
    # estourando os 'timeout' segundos inteiros em TODO envio (~20s
    # perdidos por arquivo, sempre caindo no 'except: pass' abaixo).
    # Normaliza os 2 lados (mesmo padrao ja usado no resto do projeto)
    # antes de comparar.
    alvo_confirmacao = verificar_minuta._sem_acento(nome_base.split(".p7s")[0][:20]).upper()
    try:
        WebDriverWait(driver, timeout).until(
            lambda d: any(
                alvo_confirmacao in verificar_minuta._sem_acento(linha.text or "").upper()
                for linha in d.find_elements(By.CSS_SELECTOR, "#LISTA_ARQUIVOS tr, table tr")
            )
        )
    except Exception:
        pass  # confirmacao best-effort - a lista de arquivos varia de estrutura; nao falha o upload por causa disso
    log(f"OK: '{nome_base}' enviado.")
    return True


def enviar_e_classificar_documentos_projudi_go(driver, pasta_cliente, log=print):
    """
    Fluxo completo do Passo 2 pro Projudi-TJGO: pra cada PDF na raiz de
    'pasta_cliente', acha o .p7s correspondente em 'pasta_cliente/
    Assinados' (mesmo pareamento por nome normalizado de
    arquivos_assinados_faltando_projudi_go - PRECISA ja estar tudo
    assinado, ver garantir_documentos_assinados_projudi_go/
    aguardar_assinatura_externa_projudi_go), classifica no campo 'Tipo de
    Arquivos' (CLASSIFICACAO_ARQUIVOS_PROJUDI_GO, fallback 'Outros') e
    envia. NUNCA clica 'Concluir' - so anexa e classifica, decisao de
    finalizar o Passo 2 fica pra fora desta funcao.
    """
    nomes_pdf = sorted(
        n for n in os.listdir(pasta_cliente)
        if n.lower().endswith(".pdf") and os.path.isfile(os.path.join(pasta_cliente, n))
    )
    if not nomes_pdf:
        log("AVISO: nenhum PDF na raiz da pasta do cliente pra enviar.")
        return False

    pasta_assinados = pasta_assinados_projudi_go(pasta_cliente)
    p7s_existentes = [n for n in os.listdir(pasta_assinados) if n.lower().endswith(".p7s")]
    normalizados_para_p7s = {_nome_normalizado_para_comparar_p7s(n): n for n in p7s_existentes}

    tudo_ok = True
    for nome_pdf in nomes_pdf:
        alvo = _nome_normalizado_para_comparar_p7s(nome_pdf)
        nome_p7s = next((n for norm, n in normalizados_para_p7s.items() if alvo in norm or norm in alvo), None)
        if not nome_p7s:
            log(f"AVISO: nenhum .p7s correspondente a '{nome_pdf}' encontrado em '{pasta_assinados}' - pulando.")
            tudo_ok = False
            continue

        tipo = _tipo_arquivo_padrao_projudi_go(nome_pdf) or TIPO_ARQUIVO_FALLBACK_PROJUDI_GO
        log(f"'{nome_pdf}' -> Tipo de Arquivo = '{tipo}' (.p7s: '{nome_p7s}')")

        if not selecionar_tipo_arquivo_projudi_go(driver, tipo, log=log):
            log(f"AVISO: nao consegui selecionar o Tipo de Arquivo '{tipo}' pra '{nome_pdf}' - pulando upload.")
            tudo_ok = False
            continue

        caminho_p7s = os.path.join(pasta_assinados, nome_p7s)
        if not enviar_arquivo_assinado_projudi_go(driver, caminho_p7s, log=log):
            tudo_ok = False

    return tudo_ok


def concluir_upload_projudi_go(driver, log=print, timeout=10):
    """
    Fecha o Passo 2 (Insercao de Arquivos): marca o checkbox 'Selecionar
    Todos' (`<input type="checkbox" id="chkSelTodos">`, mesmo padrao das
    demais listas com selecao em massa do Projudi-TJGO) e clica 'Concluir'
    (`<input type="submit" name="imgConcluir">`) - mapeado ao vivo
    2026-08-17 (cliente Weder Carlos Leal Bernardo). Confere is_selected()
    apos o clique no checkbox antes de seguir pro Concluir, mesmo padrao
    de conferencia ja usado no resto do arquivo (nao confia que "clicou
    sem excecao" prova que marcou de verdade).
    """
    _fechar_dialogos_soltos_projudi_go(driver, log=log)
    try:
        checkbox = WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "chkSelTodos"))
        )
    except Exception as e:
        log(f"AVISO: checkbox 'Selecionar Todos' (chkSelTodos) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False

    if not checkbox.is_selected():
        try:
            checkbox.click()
        except Exception:
            driver.execute_script("arguments[0].click();", checkbox)
        time.sleep(0.5)
        checkbox = driver.find_element(By.ID, "chkSelTodos")

    if not checkbox.is_selected():
        log("AVISO: cliquei em 'Selecionar Todos' (chkSelTodos) mas ele nao ficou marcado - parando.")
        return False
    log("OK: 'Selecionar Todos' marcado.")

    _fechar_dialogos_soltos_projudi_go(driver, log=log)
    try:
        botao_concluir = driver.find_element(By.CSS_SELECTOR, "input[name='imgConcluir']")
    except Exception as e:
        log(f"AVISO: botao 'Concluir' (imgConcluir) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False

    try:
        botao_concluir.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_concluir)
    log("OK: 'Concluir' (Passo 2) clicado.")

    try:
        WebDriverWait(driver, timeout).until(EC.staleness_of(botao_concluir))
    except Exception:
        log("AVISO: cliquei em 'Concluir' mas a tela do Passo 2 nao saiu do ar a tempo - revisar manualmente.")
        return False

    return True


def confirmar_dados_projudi_go(driver, log=print, timeout=10):
    """
    Passo 3 (Confirmacao de Dados) - mapeado ao vivo 2026-08-17 (cliente
    Weder Carlos Leal Bernardo): marca 'Segredo de Justica'
    (`<input type="checkbox" id="SegredoJustica">` - decisao do
    escritorio pra estes casos, sempre sigiloso), depois clica 'Confirmar'
    (`<input type="submit" id="imgInserir">`).

    NAO marca 'Deseja aderir ao Juizo 100% Digital?' (`id="digital100"` -
    mesmo id do checkbox de _desmarcar_juizo_100_digital_projudi_go, que
    fica no Cadastro de Parte). BUG REAL confirmado ao vivo em 2026-08-18
    (cliente Gilker Evangelista Duarte): marcar aqui tambem trava o
    'Confirmar' com "Para processos 100% Digitais o Email/Telefone dos
    Polos ATIVOS devem estar preenchidos" - dados que normalmente nao
    temos da minuta (mesmo motivo documentado em
    _desmarcar_juizo_100_digital_projudi_go). Ate 2026-08-17 este passo
    marcava o checkbox (funcionou por acaso pro Weder, que aparentemente
    tinha esses dados); usuario pediu pra nunca mais marcar, mesmo padrao
    do Cadastro de Parte.

    Confere is_selected() apos cada checkbox antes de seguir, mesmo
    padrao de conferencia ja usado no resto do arquivo.
    """
    _fechar_dialogos_soltos_projudi_go(driver, log=log)
    _desmarcar_juizo_100_digital_projudi_go(driver, log=log)

    for id_checkbox, rotulo in (("SegredoJustica", "Segredo de Justiça"),):
        try:
            checkbox = WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((By.ID, id_checkbox))
            )
        except Exception as e:
            log(f"AVISO: checkbox '{rotulo}' ({id_checkbox}) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
            return False

        if not checkbox.is_selected():
            try:
                checkbox.click()
            except Exception:
                driver.execute_script("arguments[0].click();", checkbox)
            time.sleep(0.5)
            checkbox = driver.find_element(By.ID, id_checkbox)

        if not checkbox.is_selected():
            log(f"AVISO: cliquei em '{rotulo}' ({id_checkbox}) mas ele nao ficou marcado - parando.")
            return False
        log(f"OK: '{rotulo}' marcado.")

    try:
        botao_confirmar = driver.find_element(By.ID, "imgInserir")
    except Exception as e:
        log(f"AVISO: botao 'Confirmar' (imgInserir) nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False

    try:
        botao_confirmar.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao_confirmar)
    log("OK: 'Confirmar' (Passo 3) clicado.")

    try:
        WebDriverWait(driver, timeout).until(EC.staleness_of(botao_confirmar))
    except Exception:
        log("AVISO: cliquei em 'Confirmar' mas a tela do Passo 3 nao saiu do ar a tempo - revisar manualmente.")
        return False

    return True


_RE_NUMERO_PROCESSO_PROJUDI_GO = re.compile(
    r"N[uú]mero\s+Processo\s*\n?\s*(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})", re.IGNORECASE
)
_RE_JUIZO_PROJUDI_GO = re.compile(r"Ju[ií]zo\s*\n?\s*(.+)", re.IGNORECASE)


def _extrair_confirmacao_protocolo_projudi_go(texto):
    """
    Extrai {'numero_processo', 'orgao'} da tela 'Processo cadastrado com
    sucesso' que aparece depois de clicar 'Confirmar' no Passo 3 (ver
    confirmar_dados_projudi_go) - mapeado ao vivo 2026-08-17 (cliente
    Weder Carlos Leal Bernardo, processo 5770988-84.2026.8.09.0129,
    Juízo 'Pontalina - Vara Cível'). Retorna None se nem o numero do
    processo aparecer (nunca inventa - mesmo padrao de
    pje_peticionar._extrair_confirmacao_protocolo_pje).
    """
    m = _RE_NUMERO_PROCESSO_PROJUDI_GO.search(texto)
    if not m:
        return None
    m_juizo = _RE_JUIZO_PROJUDI_GO.search(texto)
    orgao = re.sub(r"\s+", " ", m_juizo.group(1)).strip() if m_juizo else None
    return {"numero_processo": m.group(1), "orgao": orgao}


def aguardar_confirmacao_protocolo_projudi_go(driver, log=print, timeout=20):
    """
    Espera a tela 'Processo cadastrado com sucesso' aparecer depois do
    'Confirmar' do Passo 3 e extrai numero/juizo (ver
    _extrair_confirmacao_protocolo_projudi_go). IDEMPOTENTE: se a tela
    atual JA mostrar a confirmacao (retomada depois de um protocolo que
    ja tinha acontecido), extrai e retorna sem esperar de novo. Retorna
    None (nunca levanta excecao) se a confirmacao nao aparecer a tempo -
    quem chama decide o que fazer (nunca finge sucesso).
    """
    try:
        WebDriverWait(driver, timeout).until(
            lambda d: _extrair_confirmacao_protocolo_projudi_go(d.find_element(By.TAG_NAME, "body").text or "")
        )
    except Exception:
        log("AVISO: nao vi a tela 'Processo cadastrado com sucesso' a tempo - revisar manualmente.")
        return None
    texto_atual = driver.find_element(By.TAG_NAME, "body").text or ""
    confirmacao = _extrair_confirmacao_protocolo_projudi_go(texto_atual)
    log(f"OK: PROCESSO CADASTRADO. Numero: {confirmacao['numero_processo']}. Juizo: {confirmacao['orgao']}.")
    return confirmacao


def notificar_protocolo_via_whatsapp(driver, dados, numero_processo, orgao, log=print):
    """
    Mesmo papel de pje_peticionar.notificar_protocolo_via_whatsapp/
    eproc_peticionar.notificar_protocolo_via_whatsapp pro Projudi-TJGO:
    manda a notificacao de "Processo distribuído" pro contato configurado
    em configuracoes.carregar_configuracoes()["whatsapp_numero"]. Mesma
    cadeia de seguranca dos outros: mensagem sempre logada primeiro, ate
    3 tentativas de WhatsApp, fallback pro Telegram se todas falharem,
    NUNCA levanta excecao pra fora (o protocolo real ja aconteceu antes
    desta chamada) - regra explicita do usuario: o Zap final NUNCA pode
    falhar em silencio, pra QUALQUER TJ.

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
    log("MENSAGEM A SER ENVIADA (Projudi-TJGO - Processo distribuído):")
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


def processar_cliente_projudi_go(driver, dados, log=print):
    """
    Fluxo ponta a ponta do Projudi-TJGO, ligado ao orquestrador em
    2026-08-10 (ver orquestrador_eproc.abrir_outros_tribunais, branch
    'projudi-tjgo'): login por certificado -> Cadastro de Processo Comum
    Passo 1 completo (Tipo do Processo/Comarca/Area de Distribuicao/
    Classe/Assunto/Valor/Polo Ativo/Polo Passivo) -> Avancar pro Passo 2
    -> assinatura externa (.p7s) -> upload+classificacao dos documentos ->
    'Selecionar Todos' + 'Concluir' (ver concluir_upload_projudi_go) ->
    Passo 3 Confirmacao de Dados: Segredo de Justica + Juizo 100% Digital
    + 'Confirmar' (ver confirmar_dados_projudi_go) -> aguarda a tela
    'Processo cadastrado com sucesso' e extrai numero/juizo (ver
    aguardar_confirmacao_protocolo_projudi_go).

    CONFIRMADO AO VIVO 2026-08-17 (cliente Weder Carlos Leal Bernardo,
    processo 5770988-84.2026.8.09.0129): diferente do que se pensava
    antes, o 'Confirmar' do Passo 3 JA PROTOCOLA/DISTRIBUI o processo de
    verdade - nao existe um botao 'Protocolar' separado depois, como no
    PJe/e-SAJ. Por isso esta funcao AGORA E IRREVERSIVEL (distribui o
    processo de verdade) e retorna o dict de confirmacao
    {'numero_processo', 'orgao'} em vez de True - quem chama (ver
    orquestrador_eproc.py, branch 'projudi-tjgo') usa esse dict pra mandar
    o WhatsApp e criar PROTOCOLADO.txt (mesmo padrao do PJe -
    notificar_protocolo_via_whatsapp/_concluir_projudigo_com_sucesso),
    avancando sozinho pro proximo cliente sem bloquear com MessageBox.

    AINDA NAO VAI ALEM DISSO: Substituto Processual/Outras Partes (se
    precisar antes do Passo 3) continua manual - nunca chamado por esta
    funcao (ainda nao mapeado ao vivo).

    CORRIGIDO (era "AVISO CONHECIDO" desde 2026-08-10, cliente Gilker
    Evangelista Duarte, resolvido ao vivo 2026-08-17, cliente Weder Carlos
    Leal Bernardo): o upload do Passo 2 duplicava a tabela 'LISTA DE
    ARQUIVOS' (7 documentos viravam 28 linhas) porque o <input
    id="fileupload"> acumulava os arquivos de envios anteriores em vez de
    ser substituido a cada send_keys() - causa raiz e fix em
    enviar_arquivo_assinado_projudi_go (zera o value do input via JS antes
    de cada envio). Mesmo assim, SEMPRE revisar a 'LISTA DE ARQUIVOS' na
    tela manualmente antes de continuar/protocolar (defesa em profundidade
    - nunca confiar cegamente num upload silencioso).

    Levanta RuntimeError com mensagem clara no primeiro passo que falhar -
    nunca segue com o formulario num estado incerto (mesmo padrao do
    resto do projeto). Retorna o dict de confirmacao do protocolo real.
    """
    clicar_certificado_digital(driver, log=log)
    aguardar_login_advogado(driver, log=log)

    if not abrir_cadastro_processo(driver, log=log):
        raise RuntimeError("PAROU: nao consegui abrir 'Cadastro de Processo Comum'.")

    if not preencher_tipo_processo_e_comarca(driver, dados["cidade"], cep=dados.get("cep_autor"), log=log):
        raise RuntimeError("PAROU: Passo 1 - Tipo do Processo/Comarca nao preenchidos.")

    # Usa a Comarca REALMENTE selecionada (driver._vitorbot_comarca_selecionada,
    # ver selecionar_comarca_projudi_go) - nunca dados["cidade"] direto: quando a
    # cidade nao tem comarca propria (ex.: Vicentinopolis -> Pontalina, via
    # mapa_comarcas_tjgo.json), as opcoes de Area de Distribuicao vem
    # prefixadas com o nome da COMARCA, nao o da cidade original.
    comarca_selecionada = getattr(driver, "_vitorbot_comarca_selecionada", None) or dados["cidade"]
    if not selecionar_area_distribuicao_projudi_go(driver, comarca_selecionada, competencia="Cível", log=log):
        raise RuntimeError("PAROU: Passo 1 - Area de Distribuicao nao selecionada.")

    if not selecionar_classe_projudi_go(driver, log=log):
        raise RuntimeError("PAROU: Passo 1 - Classe nao selecionada.")

    if not selecionar_assunto_projudi_go(driver, log=log):
        raise RuntimeError("PAROU: Passo 1 - Assunto nao incluido.")

    if not preencher_valor_causa_projudi_go(driver, dados["valor_causa"], log=log):
        raise RuntimeError("PAROU: Passo 1 - Valor da causa nao preenchido.")

    dados_pessoa_autor = {
        "nome": eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"]),
        "sexo": dados.get("sexo_autor"),
        "estado_civil": dados.get("estado_civil_autor"),
        "profissao": dados.get("profissao_autor"),
        "uf": dados["uf"],
        "cidade": dados["cidade"],
        "bairro": dados.get("bairro"),
        "logradouro": dados.get("logradouro"),
        "numero": dados.get("numero_endereco_autor"),
        "complemento": dados.get("complemento_endereco_autor"),
        "cep": dados.get("cep_autor"),
    }
    if not incluir_parte_pessoa_fisica_projudi_go(
        driver, ID_BOTAO_LOCALIZAR_PROMOVENTE, dados["cpf_autor"], dados_pessoa_autor, log=log
    ):
        raise RuntimeError("PAROU: Passo 1 - Polo Ativo nao incluido.")

    if not incluir_reus_projudi_go(driver, dados["dados_reus"], log=log):
        raise RuntimeError("PAROU: Passo 1 - Polo Passivo (reu(s)) nao incluido(s).")

    if not _avancar_para_passo2_projudi_go(driver, log=log):
        raise RuntimeError("PAROU: nao consegui avancar do Passo 1 pro Passo 2.")

    pasta_cliente = dados["pasta_cliente"]
    nomes_pdf = sorted(
        n for n in os.listdir(pasta_cliente)
        if n.lower().endswith(".pdf") and os.path.isfile(os.path.join(pasta_cliente, n))
    )
    garantir_documentos_assinados_projudi_go(driver, pasta_cliente, nomes_pdf, log=log)

    if not enviar_e_classificar_documentos_projudi_go(driver, pasta_cliente, log=log):
        raise RuntimeError("PAROU: upload/classificacao dos documentos nao concluido - revisar manualmente.")

    if not concluir_upload_projudi_go(driver, log=log):
        raise RuntimeError("PAROU: nao consegui marcar 'Selecionar Todos'/clicar 'Concluir' no Passo 2.")

    if not confirmar_dados_projudi_go(driver, log=log):
        raise RuntimeError("PAROU: Passo 3 (Confirmacao de Dados) nao concluido - revisar manualmente.")

    # CONFIRMADO AO VIVO 2026-08-17 (cliente Weder Carlos Leal Bernardo,
    # processo 5770988-84.2026.8.09.0129): o 'Confirmar' do Passo 3 JA
    # DISTRIBUI o processo de verdade - nao existe um 'Protocolar'
    # separado no Projudi-TJGO como no PJe/e-SAJ. Se a tela de sucesso
    # nao aparecer, NAO finge que protocolou - deixa pra revisao manual.
    confirmacao = aguardar_confirmacao_protocolo_projudi_go(driver, log=log)
    if not confirmacao:
        raise RuntimeError(
            "PAROU: cliquei em 'Confirmar' (Passo 3) mas nao vi a tela 'Processo cadastrado com sucesso' - "
            "revisar manualmente (processo pode ou nao ter sido distribuido)."
        )

    return confirmacao


def _avancar_para_passo2_projudi_go(driver, log=print, timeout=15):
    """Clica 'Avançar' no fim do Passo 1 (Cadastro de Processo Comum) e confirma que o Passo 2 (Insercao de Arquivos) abriu."""
    if not _entrar_no_iframe_principal(driver, log=log):
        return False
    try:
        botao = driver.find_element(By.CSS_SELECTOR, "input[name='imgInserir'][value='Avançar']")
    except Exception as e:
        log(f"AVISO: botao 'Avancar' do Passo 1 nao encontrado: {eproc_peticionar._mensagem_curta(e)}")
        return False
    try:
        botao.click()
    except Exception:
        driver.execute_script("arguments[0].click();", botao)

    try:
        WebDriverWait(driver, timeout).until(EC.presence_of_element_located((By.ID, "arquivoTipo")))
    except Exception as e:
        log(f"AVISO: Passo 2 (Insercao de Arquivos) nao abriu a tempo apos 'Avancar': {eproc_peticionar._mensagem_curta(e)}")
        return False
    log("OK: Passo 2 (Insercao de Arquivos) aberto.")
    return True
