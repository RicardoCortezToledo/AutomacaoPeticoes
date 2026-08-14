"""
Verifica, dentro da subpasta "Pasta de Seguranca" de um cliente, se a minuta
da acao inicial (DOCX) tem algum sinal de inconsistencia: texto em vermelho
(revisao/duvida do advogado) ou referencia a "gerado por IA".
"""
import os
import re
import unicodedata

import docx

RE_REFERENCIA_IA = re.compile(
    r"gerad[oa]\s+por\s+i\.?a\.?|intelig[eê]ncia\s+artificial",
    re.IGNORECASE,
)


def _sem_acento(texto):
    return "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    ).upper()


# REGRA ABSOLUTA do escritorio (pedido explicito do usuario em 2026-08-02,
# depois de um caso real ja PROTOCOLADO por engano no Juizado Especial Civel
# do eproc-TJSP - processo 4063455-54.2026.8.26.0002, valor R$88.003,31, bem
# acima do teto de 40 salarios minimos do JEC): NUNCA, JAMAIS selecionar/
# protocolar uma acao em Juizado Especial - sempre Vara/Foro/Regional Civel
# ou Civil comum (as 2 grafias). JEC e sempre uma OPCAO do autor (Lei
# 9.099/95), nunca o default automatico da automacao. Usado tanto por
# eproc_peticionar.py (combo Localidade Judicial) quanto por tj_browser.py
# (campos Foro/Competencia/Classe/Assunto do e-SAJ) - fica aqui (modulo
# ja importado pelos dois) pra nao duplicar a regra em 2 lugares.
TERMOS_JUIZADO_ESPECIAL_PROIBIDOS = ("JUIZADO", "JEC", "JECC")


def proibir_juizado_especial(texto_opcao, log=print):
    """
    Levanta RuntimeError SE 'texto_opcao' (o texto visivel de uma opcao de
    Localidade/Foro/Vara que a automacao esta prestes a selecionar) for um
    Juizado Especial (ver TERMOS_JUIZADO_ESPECIAL_PROIBIDOS) - checagem
    final, DEPOIS de qualquer filtro/match ja feito por quem chama (defesa
    em profundidade: mesmo que um filtro anterior tenha uma lacuna, essa
    funcao para a selecao antes dela acontecer de verdade). Nao faz nada
    (retorna None) se 'texto_opcao' nao for Juizado Especial.
    """
    texto_norm = _sem_acento(texto_opcao).upper()
    if any(termo in texto_norm for termo in TERMOS_JUIZADO_ESPECIAL_PROIBIDOS):
        log(f"   ERRO: '{texto_opcao}' e um JUIZADO ESPECIAL - REGRA ABSOLUTA: nunca protocolar ai, "
            "sempre Vara/Foro/Regional Civel ou Civil comum (JEC e sempre OPCAO do autor, nunca default).")
        raise RuntimeError(
            f"PAROU: '{texto_opcao}' e Juizado Especial - proibido pela regra absoluta do escritorio "
            "(ver verificar_minuta.proibir_juizado_especial). Selecionar a Vara/Foro Civel comum manualmente."
        )


def nome_cliente_limpo(nome_pasta_cliente):
    """
    Nome "de gente" do cliente a partir do nome de uma pasta com prefixo de
    emoji e status (ex.: "🔵 Claudio Felipe Dias Cardoso — CONFERIDO
    (FALTAM DOCS)" -> "Claudio Felipe Dias Cardoso"; "🩷 Andrey Ribeiro
    Galvão — DISTRIBUIDO" -> "Andrey Ribeiro Galvão"). Centralizado aqui
    (em vez de duplicado em main.py/eproc_peticionar.py) pra garantir que
    o MESMO cliente seja reconhecido com o mesmo nome em todo o projeto,
    independente do status atual da pasta - usado, por exemplo, pra casar
    a linha certa na Treeview de fila da GUI com o cliente que esta sendo
    processado no momento.

    BUG REAL confirmado ao vivo 2026-08-13 (PJe-TJCE, cliente Carlos
    Henrique Alves Araújo — CONFERIDO [REG]): o marcador interno "[REG]"
    (ver orquestrador_eproc._continuar_pje_da_etapa_atual - so sinaliza bet
    regulamentada pro checkbox de acordo, nunca deveria aparecer em campo
    nenhum) so era removido se estivesse entre PARENTESES - entre colchetes
    ele sobrevivia e ia digitado de verdade no campo "Nome registrado neste
    documento" do PJe (nome final: "Carlos Henrique Alves Araújo — [REG]"),
    derrubando o INSERT no banco do PJe com
    'org.hibernate.exception.DataException: could not execute batch'.
    Colchetes agora sao removidos do mesmo jeito que parenteses.
    """
    texto = re.sub(r"^[^A-Za-z0-9]+", "", nome_pasta_cliente)
    texto = re.sub(r"\([^)]*\)", "", texto)
    texto = re.sub(r"\[[^\]]*\]", "", texto)
    texto = re.sub(r"\bA\s+CONFERIR\b", "", texto, flags=re.IGNORECASE)
    texto = re.sub(r"\bCONFERIDO\b", "", texto, flags=re.IGNORECASE)
    texto = re.sub(r"\bDISTRIBU[IÍ]DO\b", "", texto, flags=re.IGNORECASE)
    texto = re.sub(r"^[\s\-–—]+|[\s\-–—]+$", "", texto)
    return re.sub(r"\s{2,}", " ", texto).strip()


def _e_vermelho(rgb):
    if rgb is None:
        return False
    try:
        return rgb[0] >= 150 and rgb[1] <= 90 and rgb[2] <= 90
    except (TypeError, IndexError):
        return False


def encontrar_pasta_seguranca(pasta_cliente):
    """Procura a subpasta 'Pasta de Seguranca' (acento/maiusculas variam) dentro do cliente."""
    if not os.path.isdir(pasta_cliente):
        return None
    for nome in os.listdir(pasta_cliente):
        caminho = os.path.join(pasta_cliente, nome)
        if os.path.isdir(caminho) and "PASTA DE SEGURAN" in _sem_acento(nome):
            return caminho
    return None


def encontrar_minuta_inicial(pasta_seguranca):
    """Procura um DOCX de minuta de acao inicial dentro da 'Pasta de Seguranca'."""
    if not pasta_seguranca or not os.path.isdir(pasta_seguranca):
        return None
    for nome in os.listdir(pasta_seguranca):
        if not nome.lower().endswith(".docx"):
            continue
        nome_normalizado = _sem_acento(nome)
        if "MINUTA" in nome_normalizado and ("INICIAL" in nome_normalizado or "ACAO" in nome_normalizado):
            return os.path.join(pasta_seguranca, nome)
    return None


def verificar_inconsistencia(caminho_docx):
    """
    Le o DOCX e retorna dict:
      {"inconsistente": bool, "motivo": str ou None}
    "motivo" descreve o que foi encontrado (texto vermelho e/ou referencia a IA).
    """
    doc = docx.Document(caminho_docx)
    tem_vermelho = False
    tem_referencia_ia = False

    for paragrafo in doc.paragraphs:
        if not tem_referencia_ia and RE_REFERENCIA_IA.search(paragrafo.text):
            tem_referencia_ia = True

        if tem_vermelho:
            continue
        for run in paragrafo.runs:
            try:
                rgb = run.font.color.rgb if run.font.color else None
            except AttributeError:
                rgb = None
            if _e_vermelho(rgb):
                tem_vermelho = True
                break

    motivos = []
    if tem_vermelho:
        motivos.append("texto em vermelho encontrado")
    if tem_referencia_ia:
        motivos.append("referencia a 'gerado por IA' encontrada")

    return {
        "inconsistente": bool(motivos),
        "motivo": "; ".join(motivos) if motivos else None,
    }


def processar_pasta_cliente(pasta_cliente):
    """
    Fluxo completo: acha 'Pasta de Seguranca' -> acha a minuta -> verifica inconsistencia.
    Retorna dict: {"caminho_docx": str ou None, "inconsistente": bool, "motivo": str ou None}
    """
    pasta_seguranca = encontrar_pasta_seguranca(pasta_cliente)
    caminho_docx = encontrar_minuta_inicial(pasta_seguranca)

    if not caminho_docx:
        return {"caminho_docx": None, "inconsistente": False, "motivo": None}

    resultado = verificar_inconsistencia(caminho_docx)
    resultado["caminho_docx"] = caminho_docx
    return resultado
