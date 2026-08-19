# -*- coding: utf-8 -*-
"""
Persistencia da identidade do Google Drive deste projeto (conta que faz
login, pasta raiz do PDF pipeline, pasta pai dos clientes e cache da pasta
"Clientes" ja localizada) - grava em credentials/drive_config.json, mesmo
padrao ja usado por configuracoes.py.

Existe pra permitir que o Replicador
(C:\\desenv\\AutomacaoPeticoes\\Replicador Projeto AutomacaoPeticoes) gere
copias deste projeto pra outros escritorios sem editar drive_client.py/
main.py na mao - cada copia so precisa do seu proprio
credentials/drive_config.json. Todo escritorio gerado pelo Replicador
aponta pro mesmo Google Drive (conta do Fernando) e ja sai com
client_secret.json pronto (copiado automaticamente pelo Replicador) -
so escritorios com Drive proprio (ex: Claudia/NB Advocacia) tem
client_secret.json diferente, colado a mao.

Quando "nome_pasta_pai" esta vazio (escritorio novo, sem saber o nome da
pasta raiz no Drive dele), main.py.passo3_localizar_pasta_clientes busca
GLOBALMENTE por uma pasta chamada "Clientes" (unica garantia dada pelo
usuario) e grava o id encontrado em "pasta_clientes_id_cache" via
memorizar_pasta_clientes(), pra nunca mais precisar buscar de novo.
"""
import json
import os
import sys

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
ARQUIVO_CONFIG = os.path.join(BASE_DIR, "credentials", "drive_config.json")


def _padroes():
    return {
        # E-mail da conta Google que deve logar no OAuth - so usado como
        # "login_hint" (pre-seleciona a conta na tela do Google), nao
        # substitui o login manual/senha/2FA.
        "conta_google_email": "",
        # Id da pasta raiz onde procurar o PDF pipeline (passo2) - vazio
        # pula o passo (ver main.py.passo2_baixar_pipeline_pdf).
        "root_folder_id": "",
        "nome_pdf_pipeline": "Pipeline Ludopatia.pdf",
        # Nome da pasta pai que contem a subpasta "Clientes" - vazio ativa
        # a busca global direta por "Clientes" (ver docstring acima).
        "nome_pasta_pai": "",
        # Preenchido automaticamente na 1a vez que a pasta "Clientes" e
        # encontrada - nunca editar a mao.
        "pasta_clientes_id_cache": "",
    }


def carregar():
    """Le credentials/drive_config.json; preenche com os padroes qualquer chave ausente/arquivo inexistente."""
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


def salvar(config):
    os.makedirs(os.path.dirname(ARQUIVO_CONFIG), exist_ok=True)
    with open(ARQUIVO_CONFIG, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def memorizar_pasta_clientes(folder_id):
    """Grava o id encontrado da pasta 'Clientes' - proximas execucoes usam direto, sem buscar de novo."""
    config = carregar()
    config["pasta_clientes_id_cache"] = folder_id
    salvar(config)
