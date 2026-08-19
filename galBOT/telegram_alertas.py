"""
Envia alertas para o grupo do Telegram (bot AutomacaoPeticoesBot) quando o
programa detecta uma inconsistencia e cria a pasta "🔴 INCONSISTENCIA CONFERIDO".
"""
import json
import os
import sys

import requests

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
CONFIG_FILE = os.path.join(BASE_DIR, "credentials", "telegram_config.json")

# Chave-mestra pra desligar TODO o disparo de mensagens/fotos do Telegram
# (pedido do usuario em 2026-07-31) sem mexer em cada ponto do projeto que
# chama enviar_alerta/enviar_foto - só virar essa flag pra True de novo
# quando quiser reativar.
TELEGRAM_ATIVO = False

# Limite de seguranca abaixo do maximo real do Telegram (4096 caracteres por
# mensagem) - se o texto passar disso, quebra em pedacos e manda em sequencia.
LIMITE_CARACTERES = 4000


def _carregar_config():
    if not os.path.exists(CONFIG_FILE):
        return None
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _enviar_um(url, chat_id, texto, log, parse_mode=None):
    dados = {"chat_id": chat_id, "text": texto}
    if parse_mode:
        dados["parse_mode"] = parse_mode
    try:
        resp = requests.post(url, data=dados, timeout=10)
        if resp.ok:
            return True
        log(f"  AVISO: Telegram respondeu com erro ao enviar alerta: {resp.status_code} {resp.text}")
        return False
    except requests.RequestException as e:
        log(f"  AVISO: falha ao enviar alerta do Telegram: {e}")
        return False


def enviar_alerta(texto, log=print, parse_mode=None, ignorar_toggle=False):
    """
    Envia 'texto' para o grupo configurado em credentials/telegram_config.json.
    'parse_mode' pode ser "HTML" (ex: "<b>negrito</b>") para mensagens com
    formatacao. Se passar de LIMITE_CARACTERES, quebra em pedacos e manda um
    por um. Nunca levanta excecao - so loga o resultado - para nao derrubar o
    pipeline por causa de uma falha de rede/config do Telegram.

    'ignorar_toggle=True' (pedido explicito do usuario em 2026-08-01) envia
    MESMO com TELEGRAM_ATIVO=False - reservado pra notificacoes CRITICAS que
    nao podem depender do interruptor geral de alertas (ex.:
    eproc_peticionar.notificar_protocolo_via_whatsapp usa isso como
    fallback quando o WhatsApp falha, porque essa mensagem aciona outro
    robo do outro lado do fluxo - silencio ali e inaceitavel) e pro resumo
    final EXCLUSIVO das linhas vermelhas da fila, autorizado em 2026-08-03.
    O interruptor geral continua desligado pros demais alertas rotineiros.
    """
    if not TELEGRAM_ATIVO and not ignorar_toggle:
        log("  AVISO: disparo de mensagens do Telegram esta DESLIGADO (TELEGRAM_ATIVO=False) - alerta nao enviado.")
        return False

    config = _carregar_config()
    if not config:
        log("  AVISO: credentials/telegram_config.json nao encontrado - alerta do Telegram nao enviado.")
        return False

    url = f"https://api.telegram.org/bot{config['bot_token']}/sendMessage"
    chat_id = config["chat_id"]

    pedacos = [texto[i:i + LIMITE_CARACTERES] for i in range(0, len(texto), LIMITE_CARACTERES)] or [texto]

    sucesso = True
    for idx, pedaco in enumerate(pedacos, 1):
        if not _enviar_um(url, chat_id, pedaco, log, parse_mode=parse_mode):
            sucesso = False

    if sucesso:
        sufixo = f" ({len(pedacos)} partes)" if len(pedacos) > 1 else ""
        log(f"  OK: alerta enviado para o grupo do Telegram{sufixo}.")

    return sucesso


def enviar_foto(caminho_imagem, legenda=None, log=print):
    """
    Envia uma imagem (ex: o PNG de pendencias) como foto para o grupo
    configurado em credentials/telegram_config.json. Nunca levanta excecao -
    so loga o resultado.
    """
    if not TELEGRAM_ATIVO:
        log("  AVISO: disparo de mensagens do Telegram esta DESLIGADO (TELEGRAM_ATIVO=False) - imagem nao enviada.")
        return False

    config = _carregar_config()
    if not config:
        log("  AVISO: credentials/telegram_config.json nao encontrado - imagem do Telegram nao enviada.")
        return False

    url = f"https://api.telegram.org/bot{config['bot_token']}/sendPhoto"
    dados = {"chat_id": config["chat_id"]}
    if legenda:
        dados["caption"] = legenda[:1024]

    try:
        with open(caminho_imagem, "rb") as f:
            resp = requests.post(url, data=dados, files={"photo": f}, timeout=30)
        if resp.ok:
            log(f"  OK: imagem enviada para o grupo do Telegram ({caminho_imagem}).")
            return True
        log(f"  AVISO: Telegram respondeu com erro ao enviar a imagem: {resp.status_code} {resp.text}")
        return False
    except (requests.RequestException, OSError) as e:
        log(f"  AVISO: falha ao enviar a imagem do Telegram: {e}")
        return False
