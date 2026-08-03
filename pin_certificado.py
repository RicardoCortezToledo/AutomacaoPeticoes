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
import time

from pywinauto import Desktop
from pywinauto.keyboard import send_keys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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


def _handles_janelas_visiveis():
    handles = set()
    for win in Desktop(backend="uia").windows():
        try:
            if win.is_visible():
                handles.add(win.handle)
        except Exception:
            continue
    return handles


def _achar_botao_confirmar(win):
    for botao in win.descendants(control_type="Button"):
        try:
            texto = (botao.window_text() or "").strip().upper()
            if any(nome in texto for nome in NOMES_BOTAO_CONFIRMAR):
                return botao
        except Exception:
            continue
    return None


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

    handles_antes = _handles_janelas_visiveis()
    log(f"  [PIN] Observando ate {timeout}s por uma janela de PIN do certificado...")

    fim = time.time() + timeout
    while time.time() < fim:
        try:
            for win in Desktop(backend="uia").windows():
                try:
                    if not win.is_visible() or win.handle in handles_antes:
                        continue
                    edits = win.descendants(control_type="Edit")
                    if not edits or not _janela_parece_pin(win, edits):
                        continue

                    titulo = win.window_text() or "(sem titulo)"
                    campo = edits[0]
                    campo.click_input()
                    campo.type_keys(pin, with_spaces=True)
                    log(f"  [PIN] Janela '{titulo}' encontrada - PIN preenchido.")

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
