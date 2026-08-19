"""
Depois que o advogado escolhe o certificado digital (dialogo nativo do
Windows ou extensao do navegador), costuma aparecer uma janela nativa pedindo
o PIN do certificado. Esse modulo fica de olho no Desktop (fora do navegador -
via UI Automation, 'pywinauto') e, assim que essa janela aparecer, digita o
PIN sozinho e confirma - o advogado nao precisa digitar o PIN manualmente, so
escolher o certificado.

IMPORTANTE (aprendido ao vivo em 2026-07-27, quase bloqueou um certificado
real): o texto da propria janela nativa ("Para efetuar logon em 'Certisign'")
NAO e suficiente pra saber qual PIN usar - "Certisign" e o nome generico da
certificadora/CSP, o mesmo texto aparece pra certificados de pessoas
diferentes. Por isso essa funcao NUNCA escolhe o PIN sozinha lendo a janela -
quem chama (que acabou de selecionar um certificado especifico pelo nome, ex:
"VITOR ANDRE VIANA") e quem sabe qual PIN usar, e passa explicitamente via
parametro 'pin'. Ver obter_pin_por_certificado() pra buscar o PIN certo no
config a partir do nome do certificado.

Heuristica de deteccao da janela ainda e generica (identifica por conter a
palavra "PIN" no titulo ou em algum campo dela, e o botao de confirmar por
nomes comuns: OK, Confirmar, Entrar, Acessar...) - isso ja foi validado ao
vivo contra a janela real "Introduzir PIN" (2026-07-26/27).
"""
import json
import os
import sys
import time

from pywinauto import Desktop
from pywinauto.keyboard import send_keys

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
TOKENS_FILE = os.path.join(BASE_DIR, "credentials", "tokens_certificados.json")

NOMES_BOTAO_CONFIRMAR = ("OK", "CONFIRMAR", "ENTRAR", "ACESSAR", "CONTINUAR", "AVANCAR", "PROSSEGUIR")


def carregar_tokens():
    """
    Le credentials/tokens_certificados.json - catalogo de todos os tokens/
    certificados ja cadastrados nesta maquina (advogado, OAB, numero do token,
    senha, se e o padrao atual). Fonte unica de verdade pra PIN - nao ha mais
    um "certificado_config.json" separado (removido em 2026-07-27 pra nao
    duplicar PIN em dois arquivos e correr risco de ficarem dessincronizados).
    """
    if not os.path.exists(TOKENS_FILE):
        return []
    with open(TOKENS_FILE, "r", encoding="utf-8") as f:
        return json.load(f).get("tokens", [])


def obter_token_padrao():
    """Retorna o dict do token marcado 'padrao': true, ou None se nao houver nenhum."""
    for token in carregar_tokens():
        if token.get("padrao"):
            return token
    return None


def obter_pin_por_certificado(nome_certificado):
    """
    Busca o PIN configurado para 'nome_certificado' (nome do advogado, ex:
    "VITOR ANDRE VIANA") em credentials/tokens_certificados.json. Se houver
    mais de um token cadastrado pro mesmo nome (ex: 2 tokens do Vitor),
    prefere o marcado como "padrao"; senao, o primeiro com senha preenchida.
    Retorna None se nao houver PIN cadastrado - quem chama deve tratar isso
    como "nao auto-preencher, deixar manual" (NUNCA usar um PIN de outro
    certificado como chute - ver aviso no topo do arquivo).
    """
    candidatos = [t for t in carregar_tokens() if t.get("advogado", "").upper() == nome_certificado.upper()]

    for token in candidatos:
        if token.get("padrao") and token.get("senha"):
            return token["senha"]
    for token in candidatos:
        if token.get("senha"):
            return token["senha"]
    return None


def _janelas_candidatas():
    """
    Gera pares (janela, aninhada) tanto de janelas de nivel superior do
    Desktop (caso do e-SAJ/extensao Lacuna Web PKI, ja validado ao vivo -
    'aninhada=False') quanto de janelas ANINHADAS dentro de um processo de
    navegador Chromium ('Chrome_WidgetWin_1', 'aninhada=True') - caso do
    eProc e do Projudi, confirmado ao vivo em 2026-08-06 (Projudi/TJPR): o
    dialogo nativo 'Introduzir PIN' nao aparecia nunca em Desktop().windows()
    porque e uma janela filha renderizada dentro da propria janela do
    navegador (mesmo padrao ja documentado pro dialogo de selecao de
    certificado do eProc), nao top-level.
    """
    for win in Desktop(backend="uia").windows():
        try:
            eh_navegador = win.element_info.class_name == "Chrome_WidgetWin_1"
        except Exception:
            eh_navegador = False
        if not eh_navegador:
            # SEGURANCA: a propria janela do navegador NUNCA e considerada
            # candidata top-level - descendants() dela inclui TUDO
            # recursivamente (inclusive os campos do dialogo aninhado la
            # dentro), entao ela "bateria" no filtro de PIN so por
            # coincidencia de conter o campo certo em algum lugar da arvore,
            # mas o codigo pegaria edits[0] (normalmente a barra de
            # endereco), nao necessariamente o campo que causou o match -
            # risco real de digitar '1234' no campo errado da pagina.
            yield win, False
            continue
        try:
            for aninhada in win.descendants(control_type="Window"):
                yield aninhada, True
        except Exception:
            continue


def _identificador_janela(win, aninhada):
    """
    Identificador usado so pra saber se uma janela 'ja existia antes' de
    comecar a observar. Handle real de HWND pras top-level (confiavel,
    igual sempre foi) - janelas aninhadas do Chromium nem sempre expoem um
    HWND proprio, entao usa titulo+control_type como aproximacao (pior caso:
    se a MESMA janela aninhada fechar e abrir de novo com o mesmo titulo
    durante a mesma observacao, seria tratada como 'ja vista' - aceitavel,
    o cenario real e so 1 abertura por tentativa de login).
    """
    try:
        if not aninhada:
            return ("top", win.handle)
        return ("aninhada", win.window_text(), win.element_info.control_type)
    except Exception:
        return None


def _identificadores_janelas_visiveis():
    ids_vistos = set()
    for win, aninhada in _janelas_candidatas():
        try:
            if not win.is_visible():
                continue
        except Exception:
            continue
        ident = _identificador_janela(win, aninhada)
        if ident is not None:
            ids_vistos.add(ident)
    return ids_vistos


def _achar_botao_confirmar(win):
    for botao in win.descendants(control_type="Button"):
        try:
            texto = (botao.window_text() or "").strip().upper()
            if any(nome in texto for nome in NOMES_BOTAO_CONFIRMAR):
                return botao
        except Exception:
            continue
    return None


def selecionar_certificado_nativo(nome_certificado, log=print, timeout=30, intervalo=0.5):
    """
    Espera o dialogo NATIVO do Chromium 'Select a certificate for
    authentication'/'Selecione um certificado' (autenticacao TLS por
    certificado de cliente - mesmo tipo de dialogo ja documentado pro eProc,
    aninhado dentro da janela do navegador, confirmado ao vivo em 2026-08-06
    no Projudi/TJPR) aparecer, seleciona a entrada cujo nome COMECA COM
    'nome_certificado' e clica OK.

    Cada certificado aparece como um controle 'List' proprio dentro do
    dialogo (confirmado ao vivo - NAO sao itens dentro de uma unica lista),
    com nome completo tipo 'VITOR ANDRE VIANA, AC OAB G3, VITOR ANDRE VIANA
    (01/08/2024 ~ 01/08/2027), , 8/1/2024' - por isso a comparacao e
    'comeca com', nunca igualdade exata.

    Se houver mais de uma entrada comecando com o mesmo nome (2 tokens do
    mesmo advogado), pega a ULTIMA da lista - mesma regra ja usada pro
    e-SAJ/eproc (token fisico mais recente costuma vir depois do antigo/
    nuvem na ordem que o Windows lista os certificados).

    Retorna True se selecionou e confirmou, False se o dialogo nao apareceu
    dentro do timeout (ex.: sessao ja estava autenticada e o dialogo nunca
    surgiu) ou se nenhuma entrada bateu com o nome - NUNCA levanta excecao,
    quem chama decide o que fazer com o retorno.
    """
    fim = time.time() + timeout
    while time.time() < fim:
        for win, aninhada in _janelas_candidatas():
            if not aninhada:
                continue
            try:
                if not win.is_visible():
                    continue
                titulo = (win.window_text() or "").upper()
                if "CERTIFICATE" not in titulo and "CERTIFICADO" not in titulo:
                    continue
                candidatos = [
                    el for el in win.descendants(control_type="List")
                    if (el.element_info.name or "").strip().upper().startswith(nome_certificado.upper())
                ]
                if not candidatos:
                    log(
                        f"  AVISO: dialogo de selecao de certificado apareceu, mas nenhuma "
                        f"entrada comeca com '{nome_certificado}'."
                    )
                    return False
                escolhido = candidatos[-1]
                log(f"  [CERTIFICADO] Selecionando: {escolhido.element_info.name!r}")
                escolhido.click_input()
                time.sleep(0.3)
                botao_ok = next(
                    (
                        b for b in win.descendants(control_type="Button")
                        if (b.element_info.name or "").strip().upper() == "OK"
                    ),
                    None,
                )
                if botao_ok is None:
                    log("  AVISO: botao OK nao encontrado no dialogo de selecao de certificado.")
                    return False
                botao_ok.click_input()
                log("  [CERTIFICADO] 'OK' clicado - aguardando token/PIN.")
                return True
            except Exception:
                continue
        time.sleep(intervalo)
    log(f"  [CERTIFICADO] dialogo de selecao nao apareceu em {timeout}s (sessao pode ja estar autenticada).")
    return False


def _janela_parece_pin(win, edits):
    titulo = (win.window_text() or "").upper()
    if "PIN" in titulo:
        return True
    return any("PIN" in (e.window_text() or "").upper() for e in edits)


def observar_e_preencher_pin(pin, log=print, timeout=180, intervalo=1.5):
    """
    Fica ate 'timeout' segundos observando o Desktop por uma janela nova
    (que nao existia quando essa funcao comecou) com algum campo de texto e
    a palavra "PIN" no titulo ou em algum campo - assim que achar, digita
    'pin' (que quem chamou ja escolheu com base no certificado selecionado -
    ver aviso no topo do arquivo) e clica no botao de confirmar (ou manda
    ENTER se nao achar botao). Deve ser chamada em thread separada, pois fica
    bloqueada ate achar a janela ou estourar o timeout.
    """
    if not pin:
        log("  AVISO: nenhum PIN fornecido - PIN nao sera preenchido automaticamente (fica manual).")
        return False

    ids_antes = _identificadores_janelas_visiveis()
    log(f"  [PIN] Observando ate {timeout}s por uma janela de PIN do certificado...")

    fim = time.time() + timeout
    while time.time() < fim:
        try:
            for win, aninhada in _janelas_candidatas():
                try:
                    if not win.is_visible():
                        continue
                    ident = _identificador_janela(win, aninhada)
                    if ident is not None and ident in ids_antes:
                        continue
                    edits = win.descendants(control_type="Edit")
                    if not edits or not _janela_parece_pin(win, edits):
                        continue

                    titulo = win.window_text() or "(sem titulo)"
                    campo = edits[0]
                    campo.click_input()
                    # SEGURANCA: type_keys ACRESCENTA, nunca substitui - se o
                    # campo ja tiver algum caractere residual (confirmado ao
                    # vivo em 2026-08-06, Projudi/TJPR: um "*" ja aparecia no
                    # campo antes de qualquer preenchimento automatico), o
                    # PIN resultante fica ERRADO (ex.: "*1234" em vez de
                    # "1234") - risco real de consumir uma tentativa no token
                    # fisico. Limpa com BACKSPACE (mais confiavel que Ctrl+A
                    # num campo nativo mascarado, onde nao da pra conferir o
                    # resultado visualmente) antes de digitar.
                    campo.type_keys("{BACKSPACE 15}")
                    campo.type_keys(pin, with_spaces=True)
                    log(f"  [PIN] Janela '{titulo}' encontrada - campo limpo e PIN preenchido.")

                    botao = _achar_botao_confirmar(win)
                    if botao:
                        botao.click_input()
                        log(f"  [PIN] Botao '{botao.window_text()}' clicado - PIN confirmado.")
                    else:
                        send_keys("{ENTER}")
                        log("  [PIN] Nenhum botao de confirmar encontrado - ENTER enviado.")

                    return True
                except Exception:
                    continue
        except Exception:
            pass
        time.sleep(intervalo)

    log(f"  AVISO: nenhuma janela de PIN do certificado apareceu em {timeout}s.")
    return False
