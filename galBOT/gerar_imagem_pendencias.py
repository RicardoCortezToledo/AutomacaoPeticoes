"""
Gera uma unica imagem PNG reunindo as pendencias de todos os clientes de uma
execucao (colchete "[CONFERIR: ...]" pendente no PDF, ou status "(FALTAM
DOCS)"/"(FALTA ...)" no nome da pasta/arquivo do cliente). Usada para revisao
humana antes de decidir se/como isso vai pro Telegram - por enquanto so salva
localmente (ver main.py).
"""
import os

from PIL import Image, ImageDraw, ImageFont

LARGURA_IMAGEM = 1400
MARGEM = 24
ESPACAMENTO_LINHA = 14
FONTE_TAMANHO_INICIAL = 28
FONTE_TAMANHO_MINIMO = 12
COR_FUNDO = (255, 255, 255)
COR_TEXTO = (20, 20, 20)

CAMINHO_FONTE_REGULAR = r"C:\Windows\Fonts\arial.ttf"
CAMINHO_FONTE_NEGRITO = r"C:\Windows\Fonts\arialbd.ttf"


def _carregar_fontes(tamanho):
    try:
        regular = ImageFont.truetype(CAMINHO_FONTE_REGULAR, tamanho)
        negrito = ImageFont.truetype(CAMINHO_FONTE_NEGRITO, tamanho)
    except OSError:
        regular = ImageFont.load_default()
        negrito = regular
    return regular, negrito


def _montar_segmentos(pendencia, numero, regular, negrito):
    """
    Pedacos (texto, fonte) de uma linha: 'N. cliente <negrito>NOME</negrito> ...'.
    "descricao" ja vem com o verbo incluido (ex: "possui pendências [...]" ou
    "faltam documentos (...)"), pra permitir frases diferentes por tipo de pendencia.
    """
    return [
        (f"{numero}. cliente ", regular),
        (pendencia["nome"], negrito),
        (f" {pendencia['descricao']}", regular),
    ]


def _largura_segmentos(draw, segmentos):
    total = 0
    for texto, fonte in segmentos:
        esquerda, _, direita, _ = draw.textbbox((0, 0), texto, font=fonte)
        total += direita - esquerda
    return total


def gerar_imagem(pendencias, caminho_saida):
    """
    pendencias: lista de dicts {"nome": str, "descricao": str}, um por linha,
    ja na ordem que devem ser numeradas (1, 2, 3, ...).
    Salva um PNG em caminho_saida (cria a pasta se precisar) e retorna o caminho.
    """
    imagem_medida = Image.new("RGB", (LARGURA_IMAGEM, 10), COR_FUNDO)
    draw_medida = ImageDraw.Draw(imagem_medida)

    largura_util = LARGURA_IMAGEM - 2 * MARGEM
    linhas = []  # (segmentos, altura_linha, largura_linha)

    for idx, pendencia in enumerate(pendencias, start=1):
        tamanho = FONTE_TAMANHO_INICIAL
        while True:
            regular, negrito = _carregar_fontes(tamanho)
            segmentos = _montar_segmentos(pendencia, idx, regular, negrito)
            largura = _largura_segmentos(draw_medida, segmentos)
            coube = largura <= largura_util
            if coube or tamanho <= FONTE_TAMANHO_MINIMO:
                _, topo, _, base = draw_medida.textbbox((0, 0), "Ãy", font=regular)
                linhas.append((segmentos, base - topo, largura))
                break
            tamanho -= 2

    # Mesmo no tamanho minimo, se alguma linha ainda nao coube na largura padrao,
    # alarga a imagem em vez de cortar o texto.
    largura_maxima_linha = max((largura for _, _, largura in linhas), default=0)
    largura_imagem_final = max(LARGURA_IMAGEM, largura_maxima_linha + 2 * MARGEM)

    altura_total = max(2 * MARGEM + sum(altura + ESPACAMENTO_LINHA for _, altura, _ in linhas), 60)

    imagem = Image.new("RGB", (int(largura_imagem_final), int(altura_total)), COR_FUNDO)
    draw = ImageDraw.Draw(imagem)

    y = MARGEM
    for segmentos, altura_linha, _ in linhas:
        x = MARGEM
        for texto, fonte in segmentos:
            draw.text((x, y), texto, font=fonte, fill=COR_TEXTO)
            esquerda, _, direita, _ = draw.textbbox((0, 0), texto, font=fonte)
            x += direita - esquerda
        y += altura_linha + ESPACAMENTO_LINHA

    os.makedirs(os.path.dirname(caminho_saida) or ".", exist_ok=True)
    imagem.save(caminho_saida)
    return caminho_saida
