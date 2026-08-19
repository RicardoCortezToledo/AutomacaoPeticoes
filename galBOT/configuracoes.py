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
import sys

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
ARQUIVO_CONFIG = os.path.join(BASE_DIR, "credentials", "configuracoes.json")

# Contato padrao usado se credentials/configuracoes.json ainda nao existir -
# mesmo contato configurado hoje em eproc_peticionar.NUMERO_WHATSAPP_BOT
# (trocado em 2026-08-03 depois que o numero antigo, "Torres & Viana BOT",
# foi derrubado pela Meta).
WHATSAPP_NOME_PADRAO = "Fernando Camargo JUIZ"
WHATSAPP_NUMERO_PADRAO = "+55 11 93800-2251"

# Ordem padrao entre os sistemas nomeados - reproduz o comportamento
# hardcoded temporario que ja existia em main.py antes desta tela existir
# ("outros tribunais" antes do eProc, pedido explicito do usuario
# 2026-08-02 enquanto PJe/Projudi ainda estavam em fase de bugs). "outros"
# (sistemas sem tratamento especifico, tipo Portal do Advogado) NUNCA e uma
# opcao selecionavel na tela - ver categoria_sistema/main.py._ordem_final_fila,
# que sempre encaixa esse balde bem antes do eProc, no mesmo lugar onde ele
# rodava antes desta tela existir.
#
# "pjd" adicionado como categoria PROPRIA (separada de "projudi") em
# 2026-08-07, pedido explicito do usuario: o unico TJ com esse sistema (GO)
# usava o rotulo composto "PJD (Processo Judicial Digital) / Projudi" no
# catalogo, que so BATIA como "projudi" pela comparacao por substring de
# categoria_sistema - mas quebrava silenciosamente o roteamento por
# igualdade EXATA em orquestrador_eproc.py (`sistema in ("projudi", "pjd")`),
# fazendo clientes de GO carem no fallback manual em vez da automacao real
# do Projudi. Corrigido o catalogo (tj_catalog.json GO agora e so "PJD",
# igual ao "Projudi" limpo do PR) e criada esta categoria separada, pra
# tambem dar ao usuario controle independente de prioridade entre os dois.
ORDEM_SISTEMAS_PADRAO = ["pje", "e-saj", "projudi", "pjd", "eproc"]

# As opcoes nomeadas que aparecem na lista reordenavel da tela de
# Configuracoes - "outros" e "nenhuma" NAO entram aqui (ver acima/abaixo).
SISTEMAS_ORDENAVEIS = ["eproc", "pje", "e-saj", "projudi", "pjd"]

# Rotulo de exibicao (tela) por chave interna - usado pela GUI.
ROTULO_SISTEMA = {
    "eproc": "eProc",
    "pje": "PJe",
    "e-saj": "e-SAJ",
    "projudi": "Projudi",
    "pjd": "PJD",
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

    # Migracao 2026-08-07: config salva ANTES de "pjd" existir como
    # categoria nao tem essa chave em 'ordem_sistemas' - insere logo apos
    # "projudi" (ou no fim, se "projudi" nao estiver na lista por algum
    # motivo) em vez de deixar faltando, pra nao exigir edicao manual do
    # JSON nem perder a prioridade que o usuario ja configurou pros demais.
    if "pjd" not in config["ordem_sistemas"]:
        if "projudi" in config["ordem_sistemas"]:
            idx = config["ordem_sistemas"].index("projudi") + 1
            config["ordem_sistemas"].insert(idx, "pjd")
        else:
            config["ordem_sistemas"].append("pjd")

    return config


def salvar_configuracoes(config):
    """Grava credentials/configuracoes.json (json.dump simples, mesmo padrao de indentacao do resto do projeto)."""
    os.makedirs(os.path.dirname(ARQUIVO_CONFIG), exist_ok=True)
    with open(ARQUIVO_CONFIG, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def categoria_sistema(sistema_normalizado):
    """
    Mapeia o campo 'sistema' de uma entrada da fila (ja normalizado/
    lowercase, ver main.py.montar_filas) pra uma das categorias ordenaveis
    (eproc/pje/e-saj/projudi/pjd) ou 'outros' (qualquer sistema sem
    tratamento especifico, ex.: "portal do advogado (sistema proprio)").

    'pjd' checado ANTES de 'projudi' (2026-08-07): sao categorias
    SEPARADAS agora (ver ORDEM_SISTEMAS_PADRAO) - o unico TJ com "pjd" no
    catalogo (GO) roda na MESMA automacao Selenium de projudi_peticionar.py
    (o proprio orquestrador despacha 'projudi' e 'pjd' pro mesmo executor),
    mas o usuario pediu prioridade de fila independente entre os dois.
    """
    s = (sistema_normalizado or "").lower()
    if "eproc" in s:
        return "eproc"
    if "pje" in s:
        return "pje"
    if "e-saj" in s or "esaj" in s:
        return "e-saj"
    if "pjd" in s:
        return "pjd"
    if "projudi" in s:
        return "projudi"
    return "outros"
