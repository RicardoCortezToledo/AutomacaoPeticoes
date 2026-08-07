# -*- coding: utf-8 -*-
"""
Persistencia das opcoes editaveis pela tela de "Configuracoes" da GUI
(AutomacaoPeticoesGoogleDrive.py):

1. Nome/numero do contato do WhatsApp que recebe a notificacao automatica
   de "Processo distribuido" (ver eproc_peticionar.notificar_protocolo_via_whatsapp).
1b. Nome/telefone do contato que recebe os "clientes com pendencias" para
    conferir - so armazenado aqui por enquanto (campo criado a pedido do
    usuario em 2026-08-04, mesma DIV/card do contato do WhatsApp acima; sem
    envio automatico ligado a ele ainda).
2. Ordem de prioridade de processamento entre eProc/PJe/e-SAJ/Projudi (ou
   "Nenhuma", que ordena a fila inteira so por valor da causa decrescente,
   sem nenhuma nocao de sistema/site) - ver main.py._ordem_final_fila.

Guardado em credentials/configuracoes.json, no mesmo padrao ja usado por
credentials/telegram_config.json (JSON simples, sem lib de config).
"""
import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_CONFIG = os.path.join(BASE_DIR, "credentials", "configuracoes.json")

# Contato padrao usado se credentials/configuracoes.json ainda nao existir -
# mesmo contato configurado hoje em eproc_peticionar.NUMERO_WHATSAPP_BOT
# (trocado em 2026-08-03 depois que o numero antigo, "Torres & Viana BOT",
# foi derrubado pela Meta).
WHATSAPP_NOME_PADRAO = "Fernando Camargo JUIZ"
WHATSAPP_NUMERO_PADRAO = "+55 11 93800-2251"

# Ordem padrao entre os 4 sistemas nomeados - reproduz o comportamento
# hardcoded temporario que ja existia em main.py antes desta tela existir
# ("outros tribunais" antes do eProc, pedido explicito do usuario
# 2026-08-02 enquanto PJe/Projudi ainda estavam em fase de bugs). "outros"
# (sistemas sem tratamento especifico, tipo Portal do Advogado) NUNCA e uma
# opcao selecionavel na tela - ver categoria_sistema/main.py._ordem_final_fila,
# que sempre encaixa esse balde bem antes do eProc, no mesmo lugar onde ele
# rodava antes desta tela existir.
ORDEM_SISTEMAS_PADRAO = ["pje", "e-saj", "projudi", "eproc"]

# As 4 opcoes nomeadas que aparecem na lista reordenavel da tela de
# Configuracoes - "outros" e "nenhuma" NAO entram aqui (ver acima/abaixo).
SISTEMAS_ORDENAVEIS = ["eproc", "pje", "e-saj", "projudi"]

# Rotulo de exibicao (tela) por chave interna - usado pela GUI.
ROTULO_SISTEMA = {
    "eproc": "eProc",
    "pje": "PJe",
    "e-saj": "e-SAJ",
    "projudi": "Projudi",
}


def _padroes():
    return {
        "whatsapp_nome": WHATSAPP_NOME_PADRAO,
        "whatsapp_numero": WHATSAPP_NUMERO_PADRAO,
        "pendencias_nome": "",
        "pendencias_numero": "",
        "ordem_sistemas": list(ORDEM_SISTEMAS_PADRAO),
        "ordem_sistemas_ativa": True,
    }


def carregar_configuracoes():
    """Le credentials/configuracoes.json; preenche com os padroes qualquer chave ausente/arquivo inexistente."""
    config = _padroes()
    if os.path.exists(ARQUIVO_CONFIG):
        try:
            with open(ARQUIVO_CONFIG, "r", encoding="utf-8") as f:
                salvo = json.load(f)
            for chave in config:
                if chave in salvo:
                    config[chave] = salvo[chave]
        except Exception:
            # Arquivo corrompido/ilegivel - segue com os padroes (nunca
            # trava a automacao por causa de uma configuracao quebrada).
            pass
    return config


def salvar_configuracoes(config):
    """Grava credentials/configuracoes.json (json.dump simples, mesmo padrao de indentacao do resto do projeto)."""
    os.makedirs(os.path.dirname(ARQUIVO_CONFIG), exist_ok=True)
    with open(ARQUIVO_CONFIG, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def categoria_sistema(sistema_normalizado):
    """
    Mapeia o campo 'sistema' de uma entrada da fila (ja normalizado/
    lowercase, ver main.py.montar_filas) pra uma das 4 categorias
    ordenaveis (eproc/pje/e-saj/projudi) ou 'outros' (qualquer sistema sem
    tratamento especifico, ex.: "portal do advogado (sistema proprio)").
    """
    s = (sistema_normalizado or "").lower()
    if "eproc" in s:
        return "eproc"
    if "pje" in s:
        return "pje"
    if "e-saj" in s or "esaj" in s:
        return "e-saj"
    if "projudi" in s or "pjd" in s:
        return "projudi"
    return "outros"
