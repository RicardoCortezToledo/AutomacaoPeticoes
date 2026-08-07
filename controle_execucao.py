# -*- coding: utf-8 -*-
"""
Controle de pausa/continuar da automacao - pedido explicito do usuario em
2026-08-05: o botao "Iniciar" da GUI (AutomacaoPeticoesGoogleDrive.py) vira
"|| Pausar" enquanto a automacao roda; clicar pausa a execucao o mais rapido
possivel (nao so entre clientes) e escreve "Pausado" no status; o mesmo
botao vira "> Continuar" nesse estado, e retoma exatamente de onde parou.

Arquitetura: um unico threading.Event compartilhado por todo o processo.
SET = liberado pra rodar; CLEAR = pausado. Qualquer modulo de automacao
(eproc_peticionar.py, pje_peticionar.py, tj_browser.py,
projudi_peticionar.py, main.py, orquestrador_eproc.py) chama
verificar_pausa() dentro dos proprios loops de espera/polling ja existentes
- NUNCA no meio de uma unica acao atomica do Selenium (ex.: nunca entre um
.clear() e o .send_keys() seguinte), pra nao arriscar parar com um campo
preenchido pela metade. Como esses loops ja rodam com sleeps curtos (0.3-
0.8s) esperando o proximo passo do site, checar pausa ali da uma resposta
praticamente imediata sem precisar reescrever a logica de cada automacao.

NUNCA usar Event.clear()/set() diretamente fora deste modulo - sempre pausar()/
continuar(), que tambem notificam a GUI (registrar_callback_status).
"""
import threading

_evento_liberado = threading.Event()
_evento_liberado.set()  # comeca liberado (nao pausado)

_callback_status = None


def registrar_callback_status(callback):
    """
    GUI registra aqui uma funcao callback(status) - status e "pausado" ou
    "executando" - pra atualizar o label do botao/status sem este modulo
    precisar conhecer nada de customtkinter.
    """
    global _callback_status
    _callback_status = callback


def pausar():
    """Pausa a automacao o mais rapido possivel - proximo verificar_pausa() bloqueia."""
    _evento_liberado.clear()
    if _callback_status:
        _callback_status("pausado")


def continuar():
    """Retoma a automacao exatamente de onde qualquer verificar_pausa() estava bloqueado."""
    _evento_liberado.set()
    if _callback_status:
        _callback_status("executando")


def esta_pausado():
    return not _evento_liberado.is_set()


def verificar_pausa():
    """
    Bloqueia (sem gastar CPU - Event.wait, nao um loop de polling) enquanto
    pausado. Chamar dentro de qualquer loop de espera/polling ja existente
    nas automacoes (nunca no meio de uma acao atomica unica do Selenium).
    """
    _evento_liberado.wait()


def reiniciar_para_nova_execucao():
    """Garante estado 'liberado' no inicio de cada nova execucao (Iniciar do zero)."""
    _evento_liberado.set()
