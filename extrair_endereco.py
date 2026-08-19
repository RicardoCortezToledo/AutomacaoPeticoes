"""
Le um DOCX de peticao inicial ("CONFERIDO - MINUTA INICIAL - <Nome>.docx")
e extrai a cidade/UF onde o requerente reside, para decidir a qual
Tribunal de Justica estadual a peticao deve ser encaminhada.
"""
import re
import sys
import json
import os
import unicodedata

import docx
import requests

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)


UFS_VALIDAS = {
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS",
    "MT", "PA", "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC",
    "SP", "SE", "TO",
}


def resolver_municipio_por_cep(cep, tentativas=3, log=None):
    """
    Consulta a API publica ViaCEP (https://viacep.com.br) e devolve o
    NOME OFICIAL do municipio (campo 'localidade') pra qualquer CEP
    brasileiro valido - independente do estado, sem precisar de mapeamento
    manual por TJ/comarca.

    Pedido explicito do usuario 2026-08-07: em vez de mapear comarca por
    comarca na mao (como foi feito pontualmente antes pra alguns TJs), usa
    uma fonte oficial/generica por CEP. Motivador: cliente Lilian Vilas
    Boas Vieira - a minuta descreve o endereco como "Sítio Santa Lucinda,
    área rural do Município de Andradas" (endereco rural legitimo), mas o
    combo 'Localidade Judicial' do eproc-TJMG so lista o nome limpo do
    municipio ("Andradas") - a frase completa nunca bate como substring
    de uma opcao tao mais curta. ViaCEP resolve isso devolvendo sempre o
    nome limpo do municipio (IBGE), nunca a descricao textual da minuta.

    Minimo de 3 tentativas (regra do usuario 2026-08-07: nenhuma chamada
    de rede desiste na primeira falha), cada uma com um timeout curto.
    Retorna None (nunca levanta excecao) se o CEP for invalido, a API
    nao responder, ou o CEP nao existir na base dos Correios - quem chama
    deve tratar None como "nao consegui resolver, cai pro proximo
    fallback", nunca como erro fatal.
    """
    digitos = re.sub(r"\D", "", cep or "")
    if len(digitos) != 8:
        return None

    ultimo_erro = None
    for tentativa in range(1, max(3, tentativas) + 1):
        try:
            resp = requests.get(f"https://viacep.com.br/ws/{digitos}/json/", timeout=6)
            resp.raise_for_status()
            dados = resp.json()
            if dados.get("erro"):
                return None  # CEP bem formado mas nao existe na base dos Correios - nao e erro de rede, nao adianta tentar de novo
            municipio = (dados.get("localidade") or "").strip()
            return municipio or None
        except Exception as e:
            ultimo_erro = e
            if log:
                log(f"   AVISO: tentativa {tentativa}/{max(3, tentativas)} de resolver municipio do CEP {cep} via ViaCEP falhou: {e}")
    if log:
        log(f"   AVISO: nao consegui resolver o municipio do CEP {cep} via ViaCEP apos {max(3, tentativas)} tentativas: {ultimo_erro}")
    return None


def cep_com_final_000(cep):
    """Troca os 3 últimos dígitos por 000 para consulta em bases antigas."""
    digitos = re.sub(r"\D", "", cep or "")
    if len(digitos) != 8 or digitos.endswith("000"):
        return None
    return f"{digitos[:5]}-000"

# Nome do estado por extenso -> sigla (chaves ja sem acento/maiusculo) - ver
# _extrair_cidade_uf_extenso. Algumas minutas escrevem "Cidade — Maranhão"
# em vez de "Cidade — MA" (confirmado ao vivo: minuta do Marcio Pinto
# Maroun), o que RE_CIDADE_UF (so siglas de 2 letras) nunca bate.
NOMES_UF_POR_EXTENSO = {
    "ACRE": "AC", "ALAGOAS": "AL", "AMAPA": "AP", "AMAZONAS": "AM", "BAHIA": "BA",
    "CEARA": "CE", "DISTRITO FEDERAL": "DF", "ESPIRITO SANTO": "ES", "GOIAS": "GO",
    "MARANHAO": "MA", "MATO GROSSO DO SUL": "MS", "MATO GROSSO": "MT",
    "MINAS GERAIS": "MG", "PARAIBA": "PB", "PARANA": "PR", "PARA": "PA",
    "PERNAMBUCO": "PE", "PIAUI": "PI", "RIO DE JANEIRO": "RJ",
    "RIO GRANDE DO NORTE": "RN", "RIO GRANDE DO SUL": "RS", "RONDONIA": "RO",
    "RORAIMA": "RR", "SANTA CATARINA": "SC", "SAO PAULO": "SP", "SERGIPE": "SE",
    "TOCANTINS": "TO",
}
# Do mais longo pro mais curto - "MATO GROSSO DO SUL" tem que ser tentado
# ANTES de "MATO GROSSO" (senao "MATO GROSSO" bate primeiro e sobra " DO
# SUL" pendurado, dando o UF errado - MT em vez de MS).
_NOMES_UF_ORDENADOS = sorted(NOMES_UF_POR_EXTENSO, key=len, reverse=True)


def _sem_acento_local(texto):
    """Mesma logica de verificar_minuta._sem_acento, duplicada aqui pra nao criar dependencia cruzada entre os 2 modulos."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    ).upper()


def _extrair_cidade_uf_extenso(fonte):
    """
    Fallback pra quando o UF vem por EXTENSO (ex.: 'Davinópolis —
    Maranhão'), nao pela sigla de 2 letras que RE_CIDADE_UF reconhece -
    confirmado ao vivo em 2026-08-01. Normaliza uma copia do texto so pra
    ACHAR a posicao do nome do estado (remove acento mas preserva o
    tamanho da string, entao os indices batem com o texto original); a
    cidade devolvida usa o texto ORIGINAL (com acento).

    Retorna (cidade, uf, posicao_inicial_da_cidade_em_'fonte') ou
    (None, None, None) se nao achar nenhum nome de estado por extenso -
    a posicao inicial e usada por quem chama pra fatiar o texto ANTES da
    cidade (mesma logica ja usada pra achar o bairro).
    """
    # '(?:Estado\s+d[eoa]\s+)?' entre o separador e o nome do UF: BUG REAL
    # confirmado ao vivo em 2026-08-07 (cliente Christian mota Garcia) -
    # a minuta usa "Santarém, Estado do Pará" (frase completa "Estado do"
    # entre a virgula e o nome do estado), que o regex antigo (so um
    # separador solto) nunca batia. Sem achar o UF extenso aqui, o
    # chamador (extrair_endereco_e_uf_de_texto) caia no fallback de
    # procurar cidade/UF no PARAGRAFO INTEIRO, e como a minuta nao separa
    # a qualificacao da autora do "em face de" do reu por paragrafo real,
    # esse fallback pegava a cidade/UF do REU por engano.
    fonte_norm = _sem_acento_local(fonte)
    for nome_uf in _NOMES_UF_ORDENADOS:
        m = re.search(
            r"([A-Z][A-ZÀ-Ú a-zà-ú'\-]*?)\s*[-/,–—]\s*(?:ESTADO\s+D[EOA]\s+)?" + re.escape(nome_uf) + r"\b",
            fonte_norm,
        )
        if m:
            return fonte[m.start(1):m.end(1)].strip(), NOMES_UF_POR_EXTENSO[nome_uf], m.start(1)
    return None, None, None

# Chunk de texto entre "residente e domiciliado(a)" e o proximo marcador
# (telefone, e-mail, ou o trecho "por (meio de) seu(s) procurador(es)/
# advogado(a)(s)").
# ATUALIZADO 2026-08-01: so aceitava "seus" (plural) - a minuta do Marcio
# Pinto Maroun usa "por seu advogado" (singular), o que fazia o match
# FALHAR POR COMPLETO (nao so o numero/CEP - cidade/UF tambem ficavam
# None, ja que vem do mesmo trecho) porque nenhum outro terminador
# aparecia perto o suficiente. Aceita singular e plural, advogado(a)(s) e
# procurador(es).
# ATUALIZADO 2026-08-01 (2a vez), confirmado ao vivo com a cliente Rafaele
# Cristina Rodrigues Piloto: a minuta dela usa "por MEIO DE seus
# procuradores" (nao so "por seus procuradores") - o "meio de" no meio
# fazia o match FALHAR IGUALZINHO ao caso do Marcio (cidade/UF/CEP todos
# None), e o cliente sumia da fila inteira em main.montar_filas (uf=None
# nao bate com nenhum TJ do catalogo) sem NENHUM aviso claro do motivo -
# so o log generico "sem URL de TJ cadastrada para UF=None". "meio de" e
# opcional agora.
# '(?<!\bDr)(?<!\bDra)...' antes do '\.\s+(?=[A-ZÀ-Ú])': BUG REAL
# confirmado ao vivo em 2026-08-07 (cliente Viviane Souza Vilas Boas) - o
# heuristico de "fim de frase" (ponto seguido de maiuscula) disparava em
# ABREVIACOES comuns de logradouro ("Rua Dr. Kleber Nuno Maia" - o "Dr."
# antes do nome proprio parecia fim de frase), cortando o trecho cedo
# demais ("Rua Dr", sem CEP/cidade/numero nenhum dentro). Isso forcava
# extrair_endereco_e_uf_de_texto a cair no fallback de procurar cidade/UF
# no PARAGRAFO INTEIRO (em vez de so dentro do trecho) - como a minuta nao
# tem quebra de paragrafo real entre a qualificacao da autora e o "em face
# de" do reu, esse fallback as vezes pegava o cidade/UF do REU (ultimo
# match do paragrafo) em vez da autora, produzindo logradouro/bairro
# errados (do reu, nao da cliente). Abreviacoes comuns de titulo/logradouro
# nunca contam como fim de frase aqui.
RE_TRECHO_ENDERECO = re.compile(
    r"residente\s+e\s+domiciliad[oa]\s*(?:a|à|no|na)?\s*(.*?)"
    r"(?:,?\s*telefone|,?\s*celular|,?\s*e-?mail|\bpor\s+(?:meio\s+de\s+)?se(?:u|us)\s+(?:procurador(?:es)?|advogad[oa]s?)"
    r"|(?<!\bDr)(?<!\bDra)(?<!\bSr)(?<!\bSra)(?<!\bAv)(?<!\bProf)(?<!\bProfa)(?<!\bSta)(?<!\bSto)\.\s+(?=[A-ZÀ-Ú])|\n)",
    re.IGNORECASE | re.DOTALL,
)

# Cidade + UF dentro do trecho de endereco (ex: "Manaus AM", "Manaus/AM", "Manaus - AM",
# "Sao Paulo — SP" com travessao/en-dash)
RE_CIDADE_UF = re.compile(
    r"([A-ZÀ-Ú][a-zà-ú'\-]+(?:\s+[A-ZÀ-Úa-zà-ú'\-]+){0,4})\s*[-/,–—]?\s*\b("
    + "|".join(sorted(UFS_VALIDAS))
    + r")\b"
)

# CEP e numero do imovel dentro do trecho de endereco (ex.: "..., nº 116,
# ..., CEP 88060-257" ou "..., nº 1.427, ap. 101, ..., CEP 20.771-421") -
# usados pra INCLUIR o endereco na tela de Cadastro de Pessoa (autor ou
# reu) do eproc (ver eproc_peticionar._incluir_endereco_pessoa): o CEP
# aciona a busca automatica do proprio site (preenche Logradouro/Bairro/
# Cidade sozinho), so falta o numero que a busca por CEP nao traz.
RE_CEP = re.compile(r"CEP\s*(\d{2}\.?\d{3}-?\d{3})", re.IGNORECASE)
RE_NUMERO_ENDERECO = re.compile(r"n[ºo°]\.?\s*([\d.]+)", re.IGNORECASE)

# Valor da causa - REPROGRAMADO por pedido explicito do usuario 2026-08-17
# (2a vez que pede - regex de FRASE EXATA e um jogo de gato-e-rato: cada
# modelo novo de minuta com fraseado diferente quebra a extracao e derruba
# o cliente inteiro em "Nao consegui extrair o valor da causa da minuta".
# Confirmado ao vivo: "Dá-se à causa o valor de R$X" (modelo classico) E
# "Valor da causa: R$X" (modelo "PREMIUM", cliente Daniella Dinalli de
# Almeida Brandão) sao dois fraseados DIFERENTES que uma regex de frase
# nunca cobre os dois ao mesmo tempo sem virar uma lista infinita de
# variantes). Em vez de casar uma frase inteira, procura as palavras
# ISOLADAS "valor" e "causa" (em qualquer ordem) pertinho de uma quantia
# "R$ X,XX" - robusto contra qualquer fraseado novo que ainda mencione
# essas 2 palavras perto do valor (garantido: toda minuta fala de "valor"
# e "causa" no pedido de valor da causa, universal em peticoes CPC).
JANELA_VALOR_CAUSA = 150  # caracteres de contexto ANTES da quantia R$ onde "valor"/"causa" precisam aparecer
_RE_PALAVRA_VALOR = re.compile(r"\bvalor\b", re.IGNORECASE)
_RE_PALAVRA_CAUSA = re.compile(r"\bcausa\b", re.IGNORECASE)
_RE_QUANTIA_REAIS = re.compile(r"R\$\s*([\d.]+,\d{2})")

# Foro Regional/Central: nao e mais so em Sao Paulo (confirmado em 2026-07-26/27
# contra 12 minutas de SP - Elisa Fernandes foi pro "FORO CENTRAL" com valor
# R$350.000,00 e Francisco de Assis da Cruz Santana foi pro "FORO REGIONAL IX -
# VILA PRUDENTE" com R$160.605,32; e em 2026-07-30 confirmado que a Comarca da
# Capital do Rio de Janeiro tambem distingue por "FÓRUM REGIONAL DO <bairro>",
# ex.: "FÓRUM REGIONAL DO MÉIER" - RJ usa a grafia "Fórum", SP usa "Foro", por
# isso a regex aceita as duas). So procura no CABECALHO da minuta (primeiros
# MAX_CARACTERES_CABECALHO caracteres, onde fica o enderecamento ao juizo) -
# nunca no texto inteiro, pra nao pegar citacao de jurisprudencia de Foro de
# outra comarca mais a frente no documento. Uma regra por teto de valor
# (pesquisada na web: ate 500 salarios minimos = Regional, acima = Central)
# FOI TESTADA E REJEITADA pro caso de SP - o caso da Elisa (R$350.000, bem
# abaixo do teto de ~R$759.000 com salario minimo atual) deveria ser Regional
# por essa regra, mas a propria minuta (redigida pela advogada) o endereca ao
# Central. Por isso a extracao usa o texto do cabecalho da minuta (a decisao
# que a advogada ja tomou), nao um calculo por valor.
MAX_CARACTERES_CABECALHO = 2000

RE_FORO_REGIONAL = re.compile(
    r"F[ÓO]R(?:O|UM)\s+(CENTRAL|REGIONAL\s+.+?)\s*[—\-,]?\s*(?:D[AEO]\s+)?COMARCA",
    re.IGNORECASE | re.DOTALL,
)

# Documento de identidade (RG) do autor - so aparece em ALGUMAS minutas (as
# que citam CNH normalmente NAO tem RG, ver ESTADOS_CIVIS abaixo); o formato
# visto ao vivo varia entre "documento de identidade nº 103132718 DIC/RJ",
# "cédula de identidade RG nº 43.873.450 SSP/SP" (numero seguido do orgao
# emissor/UF, sigla curta opcional - confirmado 2026-08-02, cliente José
# Carlos Duarte Aureliano, e-SAJ-TJSP) e "cédula de identidade (RG) nº
# 30.961.840 SEDS/AL" (RG entre PARENTESES - confirmado ao vivo 2026-08-03,
# cliente Rogério Francisco Barbosa de Lins, e-SAJ-TJAL: a regex antiga so
# aceitava 'RG' solto, sem parenteses, entao devolvia (None, None) mesmo a
# minuta tendo RG - o e-SAJ exige esse campo, travando o cadastro do autor
# por um dado que a minuta na verdade tinha).
RE_RG_AUTOR = re.compile(
    r"(?:documento|c[ée]dula)\s+de\s+identidade\s*(?:\(?RG\)?)?\s*n[ºo]\.?\s*([\d.\-xX]+)\s*([A-ZÀ-Ú]{2,10}(?:/[A-Z]{2})?)?",
    re.IGNORECASE,
)

# Estado civil - usado so pra RECONHECER e EXCLUIR esse segmento da
# qualificacao (nunca precisou ser preenchido no eproc: a integracao por
# CPF ja pre-preenche 'Estado Civil' sozinha) na hora de isolar a
# profissao, que fica no mesmo trecho separada por virgula.
_ESTADOS_CIVIS = (
    "solteir[oa]", "casad[oa]", "divorciad[oa]", "vi[uú]v[oa]",
    "separad[oa]", "(?:em\\s+)?uni[ãa]o\\s+est[áa]vel",
)
RE_ESTADO_CIVIL_SEGMENTO = re.compile(r"^(?:" + "|".join(_ESTADOS_CIVIS) + r")\b", re.IGNORECASE)

# Profissao do autor: o trecho entre a nacionalidade ("brasileiro,"/
# "brasileira,") e o primeiro marcador seguinte da qualificacao ("nascido
# em", "natural d[ao]", "portador", "inscrit[oa] no CPF") - pode conter
# tambem o estado civil (ex.: "brasileiro, divorciado, operador de
# radiografia, nascido em...") ou vir vazio (ex.: "brasileiro, inscrito no
# CPF..." - minuta sem profissao). Confirmado contra 4 minutas reais com
# fraseado bem variado (Samuel, Gilker, Marcio, Lueryson) em 2026-07-31.
RE_TRECHO_QUALIFICACAO = re.compile(
    r"brasileir[oa]\s*,\s*(.*?)(?=,?\s*(?:nascid[oa]\s+em|natural\s+d(?:e|a|o)|portador|inscrit[oa]\s+no\s+CPF))",
    re.IGNORECASE | re.DOTALL,
)

# Algumas minutas colocam a profissao DEPOIS da naturalidade e da data de
# nascimento: "brasileiro, natural de Maceio, nascido em 14 de agosto de
# 1986, autonomo, inscrito no CPF...". Nesse formato a regra acima termina
# corretamente antes de "natural de", mas a profissao precisa ser procurada
# entre a data de nascimento e o proximo documento qualificativo.
RE_PROFISSAO_APOS_NASCIMENTO = re.compile(
    r"nascid[oa]\s+em\s+"
    r"(?:\d{1,2}\s+de\s+[a-zà-ú]+\s+de\s+\d{4}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})"
    r"\s*,\s*(.*?)"
    r"(?=,?\s*(?:portador(?:a)?|inscrit[oa]\s+no\s+CPF|residente\s+e\s+domiciliad[oa]))",
    re.IGNORECASE | re.DOTALL,
)

RE_NACIONALIDADE_AUTOR = re.compile(r"\bbrasileir([oa])\b", re.IGNORECASE)
RE_ESTADO_CIVIL_AUTOR = re.compile(
    r"\b(solteir[oa]|casad[oa]|divorciad[oa]|vi[uú]v[oa]|separad[oa]|(?:em\s+)?uni[ãa]o\s+est[áa]vel)\b",
    re.IGNORECASE,
)


def _primeiros_paragrafos_qualificacao(texto):
    paragrafos = _dividir_paragrafos(texto) or [re.sub(r"\s+", " ", texto).strip()]
    return paragrafos[:MAX_PARAGRAFOS_QUALIFICACAO]


def extrair_profissao_autor(texto):
    """
    Extrai a profissao do autor do trecho de qualificacao (ver
    RE_TRECHO_QUALIFICACAO), removendo o segmento de estado civil se
    vier junto. So procura nos primeiros MAX_PARAGRAFOS_QUALIFICACAO
    paragrafos (mesma razao da extracao de endereco: evita pegar texto de
    jurisprudencia mais adiante no documento). Retorna None se a minuta
    nao mencionar profissao nenhuma - NUNCA inventa/adivinha.
    """
    for paragrafo in _primeiros_paragrafos_qualificacao(texto):
        for regra in (RE_TRECHO_QUALIFICACAO, RE_PROFISSAO_APOS_NASCIMENTO):
            m = regra.search(paragrafo)
            if not m:
                continue
            segmentos = [s.strip(" .") for s in m.group(1).split(",")]
            profissao_partes = [
                s for s in segmentos
                if s and not RE_ESTADO_CIVIL_SEGMENTO.match(s)
            ]
            if profissao_partes:
                return ", ".join(profissao_partes)
    return None


def extrair_nacionalidade_autor(texto):
    """Retorna o texto do combo do e-SAJ somente quando constar na minuta."""
    for paragrafo in _primeiros_paragrafos_qualificacao(texto):
        m = RE_NACIONALIDADE_AUTOR.search(paragrafo)
        if m:
            # O combo de Nacionalidade usa o gentílico no feminino.
            return "Brasileira"
    return None


def extrair_estado_civil_autor(texto):
    """Extrai estado civil da qualificacao; nunca deduz pelo nome/sexo."""
    for paragrafo in _primeiros_paragrafos_qualificacao(texto):
        m = RE_ESTADO_CIVIL_AUTOR.search(paragrafo)
        if m:
            valor = re.sub(r"\s+", " ", m.group(1)).strip()
            return valor[:1].upper() + valor[1:].lower()
    return None


def extrair_rg_autor(texto):
    """
    Extrai numero e orgao emissor do RG do autor, se a minuta citar
    ("documento de identidade nº ..."). Muitas minutas so citam CNH (nao e
    RG) ou so o CPF - nesses casos retorna (None, None), NUNCA inventa.
    So procura nos primeiros MAX_PARAGRAFOS_QUALIFICACAO paragrafos.
    """
    paragrafos = _dividir_paragrafos(texto) or [re.sub(r"\s+", " ", texto).strip()]
    for paragrafo in paragrafos[:MAX_PARAGRAFOS_QUALIFICACAO]:
        m = RE_RG_AUTOR.search(paragrafo)
        if m:
            numero = m.group(1).strip(" .")
            orgao = m.group(2).strip() if m.group(2) else None
            return numero, orgao
    return None, None


# Sexo do autor pela concordancia gramatical do adjetivo 'brasileiro'/
# 'brasileira' na qualificacao - FATO OBJETIVO do proprio texto legal
# (nao e suposicao por nome proprio, que pode falhar/ser ambiguo) -
# confirmado ao vivo em 2026-08-02 (eproc-TJMG, cliente Darmiton Rogerio
# Almeida Conrado: minuta dizia "..., brasileiro, casado, autônomo,...").
# Usado pra preencher o combo obrigatorio 'Sexo' do Cadastro de Pessoa
# Fisica do eproc quando a integracao automatica por CPF nao traz ele
# sozinha (ver eproc_peticionar._preencher_cadastro_pessoa_fisica) -
# NUNCA usa Raca/Etnia/Orientacao Sexual/Identidade de Genero como base
# (esses continuam sempre "Nao Declarado", nunca extraidos/adivinhados).
RE_SEXO_AUTOR = re.compile(r"\bbrasileir([oa])\b", re.IGNORECASE)


def extrair_sexo_autor(texto):
    """
    Retorna 'M'/'F' (mesmos valores do <select id=selSexo> do eproc) pela
    concordancia de 'brasileiro'/'brasileira' nos primeiros
    MAX_PARAGRAFOS_QUALIFICACAO paragrafos, ou None se nao encontrar
    nenhuma das duas formas (nunca adivinha por outro criterio).
    """
    paragrafos = _dividir_paragrafos(texto) or [re.sub(r"\s+", " ", texto).strip()]
    for paragrafo in paragrafos[:MAX_PARAGRAFOS_QUALIFICACAO]:
        m = RE_SEXO_AUTOR.search(paragrafo)
        if m:
            return "M" if m.group(1).lower() == "o" else "F"
    return None


def ler_paragrafos(caminho_docx):
    doc = docx.Document(caminho_docx)
    return [p.text for p in doc.paragraphs if p.text.strip()]


# O paragrafo de qualificacao do cliente (nome, CPF, endereco) fica tipicamente
# entre o 2o e 3o paragrafo da peticao/minuta (logo apos o enderecamento ao juizo,
# antes do corpo da causa). So procura "residente e domiciliado" nos primeiros
# paragrafos do documento - nunca no documento inteiro - porque um PDF final de
# peticao tem paginas de jurisprudencia/precedentes depois, muitas vezes citando
# Cidade/UF de OUTROS estados (ex: "Comarca de Porto Alegre/RS"); se a busca
# vasculhasse o texto todo, acabava pegando essas citacoes em vez do endereco
# real do cliente.
MAX_PARAGRAFOS_QUALIFICACAO = 6


def _dividir_paragrafos(texto):
    """
    Divide um bloco de texto em paragrafos por linha(s) em branco. Funciona tanto
    para o texto de um DOCX (chamada com um paragrafo isolado - vira uma lista de
    1 item) quanto para o texto concatenado de um PDF (varios paragrafos reais,
    separados por linha em branco na maioria dos templates de peticao).
    """
    brutos = re.split(r"\n\s*\n+", texto.replace("\r\n", "\n").replace("\r", "\n"))
    return [re.sub(r"\s+", " ", p).strip() for p in brutos if p.strip()]


# Reu (pessoa juridica) - "NOME LTDA., pessoa juridica de direito privado
# inscrita no CNPJ nº XX.XXX.XXX/XXXX-XX, com sede na Rua ..., nº NUM,
# BAIRRO, CIDADE/UF, CEP XXXXX-XXX" - confirmado ao vivo em 2026-08-01
# (cliente Maykson Willams dos Santos de Oliveira, reu Kaizen Gaming Brasil
# Ltda./TJSC). So usado quando o CNPJ AINDA NAO esta cadastrado na base do
# eproc e a consulta cai na tela de Cadastro de Pessoa Juridica (ver
# eproc_peticionar._consultar_e_incluir_parte) - a maioria dos reus
# recorrentes (grandes operadoras) ja esta cadastrada e nunca passa por
# essa tela. O trecho do endereco e capturado ate a proxima ocorrencia de
# "CEP ####-###" (em vez de tentar achar o fim da frase, que se confunde
# com abreviacoes tipo "Dra." no meio do logradouro).
#
# 'com sede N[AO]' -> 'com sede (N[AO]|EM)': CONFIRMADO AO VIVO 2026-08-03
# (cliente Rogério Francisco Barbosa de Lins, e-SAJ-TJAL, 16 reus) - essa
# minuta usa "com sede EM Rua ..." (nao "na"/"no"), fazendo o grupo do
# endereco (CEP/numero/cidade/uf/logradouro/bairro) falhar silenciosamente
# pra TODOS os 16 reus - cada um caia em extrair_dados_reus com endereco
# inteiro None, apesar do endereco completo estar na minuta.
#
# '(?:\s*\([^)]{0,150}\)|\s*,\s*operadora\s+da\s+(?:marca|plataforma)\s+comercial...)?'
# entre o nome e o CNPJ: CONFIRMADO AO VIVO 2026-08-07 (clientes Saulo André
# Siqueira/Kaizen-Betano e Leonardo de Carvalho/varios reus) - minutas mais
# novas inserem um aside com o nome comercial/marca entre o nome da empresa
# e a qualificacao, em DUAS formas distintas: parenteses ("LTDA. (operadora
# da marca comercial "Betano"), pessoa juridica...") OU virgula ("S.A.,
# operadora da marca comercial "LUCKBET", pessoa juridica..."). Sem esse
# trecho opcional o regex inteiro falhava em achar o resto do padrao logo
# apos o nome, e o reu inteiro ficava sem nenhum dado (razao social, CEP,
# endereco - tudo None).
#
# 'pessoa juridica de direito privado' e 'inscrita no' viraram OPCIONAIS
# (grupos '(?:...)?' em vez de literais obrigatorios), e 'CNPJ' aceita
# 'sob nº' alem de so 'nº': CONFIRMADO AO VIVO 2026-08-07 (mesmo cliente
# Leonardo, reu Hope Gaming/PlayPix: "... (operadora da plataforma
# comercial "PlayPix"), inscrita no CNPJ sob nº ..." - sem a frase "pessoa
# juridica de direito privado" nenhuma; cliente Lilian Vilas Boas Vieira,
# TODOS os reus: "NOME, CNPJ nº XX.XXX.XXX/XXXX-XX, com sede na ..." - sem
# nenhuma qualificacao entre o nome e o CNPJ). Tornar esses trechos
# opcionais em vez de reescrever o regex pra cada variante nova evita
# repetir o mesmo bug de "reu inteiro sem dado nenhum" a cada minuta com
# uma redacao ligeiramente diferente.
RE_REU_PJ = re.compile(
    r"([A-ZÀ-Ú][A-ZÀ-Ú0-9&'\.\-\s]{2,100}?)"
    r"(?:\s*\([^)]{0,150}\)|\s*,\s*operadora\s+da\s+(?:marca|plataforma)\s+comercial\s*[^,]{0,80})?"
    r"\s*,?\s*(?:pessoa\s+jur[íi]dica\s+de\s+direito\s+privado\s*)?(?:inscrit[ao]\s+no\s+)?"
    r"CNPJ\s*(?:sob\s+)?n[ºo°]\.?\s*(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})"
    r"(?:[^.]{0,300}?com\s+sede\s+(?:n[ao]|em)\s+(.*?CEP\s*\d{2}\.?\d{3}-?\d{3}))?",
    re.IGNORECASE | re.DOTALL,
)

# Variante ANCORADA em item de lista numerada ("1. NOME LTDA, pessoa
# juridica...", "2. OUTRO NOME, pessoa juridica...") - CONFIRMADO AO VIVO
# 2026-08-03 (mesmo cliente/minuta acima, caso com MUITOS reus/paginas):
# o RE_REU_PJ generico acima captura a razao social olhando pra TRAS a
# partir de ", pessoa juridica" ate 100 caracteres, sem nenhuma ancora real
# - quando um reu cai logo apos uma quebra de pagina, o cabecalho/rodape do
# proprio escritorio ("TORRES & VIANA ADVOGADOS ASSOCIADOS", "Vitor André
# Viana — OAB/SP 321.219", "PÁG. N") ou o final da frase do reu ANTERIOR
# ("...com situação cadastral BAIXADA perante a Receita Federal") fica
# GRUDADO no texto extraido do PDF (paginas nao se separam de forma limpa),
# e o regex generico (com re.IGNORECASE fazendo [A-Z] bater minuscula
# TAMBEM) engole esse lixo junto com o nome de verdade (ex.: capturou "SP
# 321.219 PÁG. 2 2. PRIMAX LTDA" em vez de so "PRIMAX LTDA"). Como a minuta
# desse tipo de caso (varias operadoras re solidarias) sempre numera cada
# reu em sequencia, ancorar no inicio da linha + "N." ANTES do nome e uma
# fonte de verdade muito mais confiavel - tentada PRIMEIRO (ver
# extrair_dados_reus), com RE_REU_PJ generico servindo de fallback so pros
# reus sem numeracao (ex.: minuta de reu unico, como Kaizen Gaming/Betano).
RE_REU_PJ_NUMERADO = re.compile(
    r"(?:^|\n)[ \t]*\d{1,3}[.\)][ \t]*([A-ZÀ-Ú][A-ZÀ-Ú0-9&'\.\-\s]{2,100}?)"
    r"(?:\s*\([^)]{0,150}\)|\s*,\s*operadora\s+da\s+(?:marca|plataforma)\s+comercial\s*[^,]{0,80})?"
    r"\s*,?\s*(?:pessoa\s+jur[íi]dica\s+de\s+direito\s+privado\s*)?(?:inscrit[ao]\s+no\s+)?"
    r"CNPJ\s*(?:sob\s+)?n[ºo°]\.?\s*(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})"
    r"(?:[^.]{0,300}?com\s+sede\s+(?:n[ao]|em)\s+(.*?CEP\s*\d{2}\.?\d{3}-?\d{3}))?",
    re.IGNORECASE | re.DOTALL | re.MULTILINE,
)

# Bloco de qualificacao numerado usado pelas minutas mais novas:
# ``1º RÉU(É): NOME..., inscrita no CNPJ ...``.  Diferentemente de
# RE_REU_PJ_NUMERADO, nao exige a expressao literal ``pessoa juridica`` e
# aceita qualificacoes longas entre a razao social e o CNPJ.  O limite do
# bloco e SEMPRE o proximo item ``Nº RÉU``.  Isso e tambem uma trava de
# integridade: CNPJs apenas mencionados dentro do texto de um reu (filial,
# empresa do mesmo grupo, litisconsorcio futuro ou empresa expressamente
# nao incluida) nao viram novas partes por engano.
RE_BLOCO_REU_NUMERADO = re.compile(
    r"(?:^|[;\n])[ \t]*(\d{1,3})\s*[ºªo°.]?\s*R[ÉE]U(?:\(É\))?\s*:\s*"
    r"(.*?)"
    r"(?=(?:[;\n][ \t]*\d{1,3}\s*[ºªo°.]?\s*R[ÉE]U(?:\(É\))?\s*:)|\Z)",
    re.IGNORECASE | re.DOTALL | re.MULTILINE,
)
RE_CNPJ_TEXTO = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")

# Ancora que sempre precede a lista de reus, logo apos a qualificacao da
# autora - observacao do usuario 2026-08-07, confirmada contra as 5 minutas
# reais em carteira (todas tem literalmente "em face de:" nessa posicao,
# tipicamente dentro dos primeiros ~2000 caracteres do documento).
RE_EM_FACE_DE = re.compile(r"em\s+face\s+de\s*:?", re.IGNORECASE)

# Janela generosa a partir de "em face de" onde a lista de reus efetivamente
# mora. CONFIRMADO AO VIVO 2026-08-07: CNPJs de TERCEIROS mencionados so no
# corpo do pedido (instituicoes financeiras da propria AUTORA, oficiadas
# pro SISBAJUD - ex.: Nubank/cliente Lilian, Banco Inter/cliente Viviane)
# ficam a ~22-27 mil caracteres de "em face de", enquanto o maior bloco real
# de reus observado (16 reus, cliente Lilian) termina antes dos 3 mil
# caracteres. 10 mil caracteres da uma folga generosa (~3.5x o maior caso
# real) sem nunca alcancar esses CNPJs de terceiro.
_TAMANHO_JANELA_REUS = 10000


def _texto_secao_reus(texto):
    """
    Recorta o texto a partir da primeira ocorrencia de "em face de" ate
    _TAMANHO_JANELA_REUS caracteres depois - fora dessa janela, nenhum CNPJ
    deve virar reu (e sempre mencao de terceiro no corpo do pedido, nunca
    parte). Se a ancora nao for encontrada (minuta com redacao diferente),
    devolve o texto inteiro sem cortar - preserva o comportamento anterior
    em vez de arriscar cortar reus de verdade fora da janela.
    """
    m = RE_EM_FACE_DE.search(texto or "")
    if not m:
        return texto or ""
    return texto[m.start():m.start() + _TAMANHO_JANELA_REUS]


def extrair_cnpjs_reus(texto):
    """Retorna somente os CNPJs das partes efetivamente enumeradas.

    Primeiro recorta o texto pra secao de reus (ver _texto_secao_reus) -
    unica trava que protege TODAS as estrategias abaixo (inclusive o
    fallback historico) contra CNPJ de terceiro citado so no corpo do
    pedido (ex.: instituicao financeira da autora, oficiada pro SISBAJUD).

    Dentro dessa secao: quando ha blocos ``Nº RÉU``, usa apenas o PRIMEIRO
    CNPJ de cada bloco - os demais CNPJs do mesmo bloco sao referencias
    explicativas e nunca podem ser promovidos automaticamente a partes.
    Na ausencia desse formato, tenta o item de lista numerada "N. NOME...,
    CNPJ..." (ver RE_REU_PJ_NUMERADO). So cai no fallback historico (todos
    os CNPJs da secao) se NENHUMA das duas estruturas numeradas for
    encontrada (minutas de reu unico, sem numeracao nenhuma - ex.: cliente
    Viviane Souza Vilas Boas, "em face de:\\n SORTENABET GAMING...", sem
    "1." na frente).
    """
    secao = _texto_secao_reus(texto)

    blocos = list(RE_BLOCO_REU_NUMERADO.finditer(secao))
    if blocos:
        resultado = []
        for bloco in blocos:
            encontrados = RE_CNPJ_TEXTO.findall(bloco.group(2))
            if encontrados and encontrados[0] not in resultado:
                resultado.append(encontrados[0])
        if resultado:
            return resultado

    itens_numerados = list(RE_REU_PJ_NUMERADO.finditer(secao))
    if itens_numerados:
        resultado = []
        for item in itens_numerados:
            cnpj = item.group(2)
            if cnpj and cnpj not in resultado:
                resultado.append(cnpj)
        if resultado:
            return resultado

    return list(dict.fromkeys(RE_CNPJ_TEXTO.findall(secao)))


def _razao_social_bloco_numerado(bloco):
    """Isola o nome inicial sem engolir qualificadores entre parenteses."""
    profundidade = 0
    fim = len(bloco)
    for indice, caractere in enumerate(bloco):
        if caractere == "(":
            profundidade += 1
        elif caractere == ")" and profundidade:
            profundidade -= 1
        elif caractere == "," and profundidade == 0:
            fim = indice
            break
    nome = bloco[:fim].strip(" ,.;")
    nome = re.sub(r"\s*\([^)]*\)\s*$", "", nome).strip(" ,.;")
    # Travessoes com espaco introduzem explicacoes/nomes anteriores. Hifens
    # internos de nomes como FIVE-TECH e ON-LINE nao casam este separador.
    # Remove primeiro o parentesis explicativo completo; alguns deles
    # tambem contem travessao e seriam cortados no meio se a ordem invertesse.
    nome = re.split(r"\s+[—–]\s+", nome, maxsplit=1)[0]
    return re.sub(r"\s+", " ", nome) or None


def _dados_do_bloco_reu(bloco, cnpj):
    dados = {
        "razao_social": _razao_social_bloco_numerado(bloco),
        "cep": None, "numero_endereco": None, "logradouro": None,
        "complemento": None, "bairro": None, "cidade": None, "uf": None,
    }
    pos_cnpj = bloco.find(cnpj)
    cauda = bloco[pos_cnpj + len(cnpj):] if pos_cnpj >= 0 else bloco
    # Algumas qualificacoes informam apenas a cidade da matriz e depois o
    # endereco completo de uma filial com OUTRO CNPJ. Guarda cidade/UF da
    # matriz antes de procurar um CEP, sem herdar os dados da filial.
    m_cidade_matriz = re.search(
        r"com\s+sede\s+na\s+cidade\s+de\s+"
        r"([A-ZÀ-Ú][A-ZÀ-Úa-zà-ú'\- ]{1,80}?)\s*[/\-–—]\s*([A-Z]{2})\b",
        cauda,
        re.IGNORECASE,
    )
    if m_cidade_matriz:
        dados["cidade"] = re.sub(r"\s+", " ", m_cidade_matriz.group(1)).strip()
        dados["uf"] = m_cidade_matriz.group(2).upper()
    m_sede = re.search(
        r"(?:com\s+sede|com\s+[uú]ltimo\s+domic[ií]lio)\s+(?:n[ao]|em)\s+"
        r"(.*?CEP\s*\d{2}\.?\d{3}-?\d{3})",
        cauda,
        re.IGNORECASE | re.DOTALL,
    )
    if not m_sede:
        return dados

    trecho = re.sub(r"\s+", " ", m_sede.group(1)).strip(" ,.")
    # Se o trecho de endereco contem outro CNPJ, normalmente descreve uma
    # filial/terceiro. Nao atribuir rua/CEP ao CNPJ principal. Preserva,
    # contudo, a cidade/UF da matriz se ela apareceu ANTES do segundo CNPJ
    # (ex.: "matriz em Campinas/SP, e filial ... CNPJ ... Americana/SP").
    outro_cnpj = RE_CNPJ_TEXTO.search(trecho)
    if outro_cnpj:
        cidades_matriz = list(RE_CIDADE_UF.finditer(trecho[:outro_cnpj.start()]))
        if cidades_matriz:
            dados["cidade"] = cidades_matriz[-1].group(1).strip()
            dados["uf"] = cidades_matriz[-1].group(2).upper()
        return dados
    m_cep = RE_CEP.search(trecho)
    if m_cep:
        dados["cep"] = m_cep.group(1)
    m_numero = RE_NUMERO_ENDERECO.search(trecho)
    if m_numero:
        dados["numero_endereco"] = m_numero.group(1)
    cidades = list(RE_CIDADE_UF.finditer(trecho))
    if cidades:
        cidade = cidades[-1]
        dados["cidade"] = cidade.group(1).strip()
        dados["uf"] = cidade.group(2).upper()
        antes = trecho[:cidade.start()].strip(" ,.")
        segmentos = [s.strip(" .") for s in antes.split(",") if s.strip(" .")]
        if segmentos:
            dados["logradouro"] = segmentos[0]
            dados["bairro"] = re.sub(
                r"^bairro\s+", "", segmentos[-1], flags=re.IGNORECASE
            ).strip()
            complementos = []
            for segmento in segmentos[1:-1]:
                if RE_NUMERO_ENDERECO.search(segmento) or re.fullmatch(
                    r"s/?n[ºo°]?", segmento, flags=re.IGNORECASE
                ):
                    continue
                complementos.append(segmento)
            if complementos:
                dados["complemento"] = ", ".join(complementos)
    return dados


def extrair_dados_reus(texto, cnpjs_reus):
    """
    Pra cada CNPJ em 'cnpjs_reus', procura a razao social e o endereco da
    empresa re no texto da minuta (ver RE_REU_PJ) - usado SO se a consulta
    do CNPJ cair na tela de Cadastro de Pessoa Juridica do eproc (CNPJ
    ainda nao cadastrado na base), pra preencher CEP/numero do endereco
    (ver eproc_peticionar._incluir_endereco_pessoa). Retorna dict {cnpj:
    {"razao_social", "cep", "numero_endereco", "logradouro", "bairro",
    "cidade", "uf"}} - qualquer campo nao encontrado fica None, nunca
    inventa.

    'logradouro': adicionado em 2026-08-02 depois de um BUG REAL ao vivo
    (eproc-TJSP, reu 'IDEALIZE MATERIAIS PARA CONSTRUCAO LTDA', CEP
    85930-000/Nova Santa Rosa-PR) - a suposicao antiga era que a busca
    automatica por CEP do eproc (buscarCEP()) SEMPRE preenchia Logradouro
    sozinha, entao essa funcao nunca extraia o nome da rua. Pra esse CEP
    (cidade pequena/rural) a busca automatica NAO resolveu nada, travando
    com o alert() nativo "Informe o logradouro do endereço" - agora
    'logradouro' e o PRIMEIRO segmento (separado por virgula) do trecho de
    endereco, antes do numero (ex.: "Santo Cristo, nº 1.137, Centro, Nova
    Santa Rosa/PR" -> logradouro='Santo Cristo') - serve de fallback
    manual quando buscarCEP() nao resolve (ver
    eproc_peticionar._incluir_endereco_pessoa).
    """
    resultado = {
        cnpj: {
            "razao_social": None, "cep": None, "numero_endereco": None,
            "logradouro": None, "complemento": None, "bairro": None,
            "cidade": None, "uf": None,
        }
        for cnpj in cnpjs_reus
    }

    # Fonte preferencial: cada CNPJ fica preso ao proprio bloco numerado.
    # O primeiro CNPJ e a identidade da parte; referencias posteriores no
    # mesmo bloco nunca podem contaminar o cadastro da empresa seguinte.
    for match in RE_BLOCO_REU_NUMERADO.finditer(texto or ""):
        bloco = match.group(2)
        encontrados = RE_CNPJ_TEXTO.findall(bloco)
        if not encontrados:
            continue
        cnpj_principal = encontrados[0]
        if cnpj_principal in resultado:
            resultado[cnpj_principal].update(_dados_do_bloco_reu(bloco, cnpj_principal))

    def _preencher(m):
        cnpj = m.group(2)
        if cnpj not in resultado or resultado[cnpj]["razao_social"]:
            # ja preenchido numa passada anterior (RE_REU_PJ_NUMERADO, mais
            # confiavel) - nunca sobrescreve com um match pior.
            return

        resultado[cnpj]["razao_social"] = re.sub(r"\s+", " ", m.group(1)).strip(" ,.")

        trecho_sede = m.group(3)
        if not trecho_sede:
            return
        trecho_sede = re.sub(r"\s+", " ", trecho_sede).strip(" ,.")

        m_cep = RE_CEP.search(trecho_sede)
        if m_cep:
            resultado[cnpj]["cep"] = m_cep.group(1)

        m_numero = RE_NUMERO_ENDERECO.search(trecho_sede)
        if m_numero:
            resultado[cnpj]["numero_endereco"] = m_numero.group(1)

        candidatos = list(RE_CIDADE_UF.finditer(trecho_sede))
        if candidatos:
            ultimo = candidatos[-1]
            resultado[cnpj]["cidade"] = ultimo.group(1).strip()
            resultado[cnpj]["uf"] = ultimo.group(2).upper()
            segmentos_antes = [s.strip(" .") for s in trecho_sede[:ultimo.start()].split(",")]
            # Descarta qualquer segmento que seja cabecalho/rodape do
            # proprio escritorio vazado por quebra de pagina no meio do
            # endereco (ver comentario de RE_REU_PJ_NUMERADO acima) -
            # CONFIRMADO AO VIVO 2026-08-03 (reu MP9 CAPITAL PAY LTDA,
            # mesma minuta): o campo 'bairro' veio com "TORRES & VIANA
            # ADVOGADOS ASSOCIADOS ... OAB/SP 321.219 PÁG. 4" grudado -
            # nunca digitar isso numa peticao real.
            segmentos_antes = [
                s for s in segmentos_antes
                if s and not re.search(r"ADVOGADOS ASSOCIADOS|OAB[/ ]|P[ÁA]G\.\s*\d", s, re.IGNORECASE)
            ]
            if segmentos_antes:
                resultado[cnpj]["logradouro"] = segmentos_antes[0]
                resultado[cnpj]["bairro"] = re.sub(r"^bairro\s+", "", segmentos_antes[-1], flags=re.IGNORECASE).strip()

    # 1a passada (mais confiavel): reus numerados ("1. NOME, pessoa
    # juridica..."). 2a passada (fallback): regex generico sem ancora,
    # so preenche quem a 1a passada nao achou (reus sem numeracao, ex.:
    # minuta de reu unico) - ver comentario de RE_REU_PJ_NUMERADO.
    for m in RE_REU_PJ_NUMERADO.finditer(texto):
        _preencher(m)
    for m in RE_REU_PJ.finditer(texto):
        _preencher(m)

    return resultado


def extrair_endereco_e_uf_de_texto(texto):
    """
    Aplica a mesma heuristica de regex (usada tanto para DOCX quanto PDF) sobre
    um unico bloco de texto ja extraido. Retorna dict:
      {"trecho_endereco": str ou None, "cidade": str ou None, "uf": str ou None,
       "logradouro": str ou None, "complemento": str ou None,
       "bairro": str ou None, "cep": str ou None, "numero": str ou None}

    'bairro': o segmento (separado por virgula) imediatamente ANTES da
    cidade/UF dentro do trecho de endereco (ex.: "..., Cachambi, Rio de
    Janeiro/RJ" -> bairro='Cachambi'; "..., bairro Centro, Davinópolis/MA"
    -> bairro='Centro', removendo o prefixo "bairro" se vier explicito).
    Usado como fallback pra achar a Localidade Judicial em comarcas
    (ex.: Rio de Janeiro capital) onde os Foruns Regionais sao nomeados
    por bairro, mas a minuta NAO menciona o Foro/Regional no cabecalho
    (ver eproc_peticionar.preencher_etapa1) - nunca inventa, None se nao
    conseguir isolar um segmento com letras de verdade antes da cidade.

    'logradouro': adicionado em 2026-08-02 (ver extrair_dados_reus, mesmo
    bug/motivo pro lado do reu) - o PRIMEIRO segmento (separado por
    virgula) do trecho de endereco, antes do numero (ex.: "Rua das Flores,
    nº 123, Centro, Cidade/UF" -> logradouro='Rua das Flores'). Fallback
    manual pra quando a busca automatica por CEP do eproc (buscarCEP())
    nao resolve o endereco sozinha (comum em cidades pequenas/rurais) -
    ver eproc_peticionar._incluir_endereco_pessoa.

    'cep'/'numero': usados pra INCLUIR o endereco na tela de Cadastro de
    Pessoa Fisica do eproc quando o CPF nao esta cadastrado (ver
    eproc_peticionar._incluir_endereco_pessoa_fisica) - o CEP aciona a
    busca automatica do proprio site do eproc (preenche Logradouro/
    Bairro/Cidade sozinho), so falta o numero do imovel.
    """
    resultado = {
        "trecho_endereco": None, "cidade": None, "uf": None,
        "logradouro": None, "complemento": None, "bairro": None,
        "cep": None, "numero": None,
    }

    paragrafos = _dividir_paragrafos(texto) or [re.sub(r"\s+", " ", texto).strip()]

    for paragrafo in paragrafos[:MAX_PARAGRAFOS_QUALIFICACAO]:
        m = RE_TRECHO_ENDERECO.search(paragrafo)
        if not m:
            continue

        trecho = m.group(1).strip(" ,.")
        resultado["trecho_endereco"] = trecho

        m_cep = RE_CEP.search(trecho) or RE_CEP.search(paragrafo)
        if m_cep:
            resultado["cep"] = m_cep.group(1)

        m_numero = RE_NUMERO_ENDERECO.search(trecho)
        if m_numero:
            resultado["numero"] = m_numero.group(1)

        # Cidade/UF dentro do trecho capturado (sigla de 2 letras); se nao
        # achar, tenta o UF por EXTENSO (ex.: 'Davinópolis — Maranhão') -
        # AINDA dentro do trecho, nunca no paragrafo inteiro (evita pegar
        # boilerplate tipo 'OAB/SP' do cabecalho do escritorio). So se
        # NENHum dos dois achar dentro do trecho, cai pro paragrafo
        # inteiro como ultimo recurso (comportamento antigo).
        candidatos = list(RE_CIDADE_UF.finditer(trecho))
        fonte = trecho
        pos_inicio_cidade = None
        cidade_extenso, uf_extenso, pos_extenso = _extrair_cidade_uf_extenso(trecho) if not candidatos else (None, None, None)

        if not candidatos and not cidade_extenso:
            candidatos = list(RE_CIDADE_UF.finditer(paragrafo))
            fonte = paragrafo

        if cidade_extenso:
            resultado["cidade"] = cidade_extenso
            resultado["uf"] = uf_extenso
            pos_inicio_cidade = pos_extenso
        elif candidatos:
            ultimo = candidatos[-1]  # a cidade/UF normalmente aparece por ultimo, perto do telefone
            resultado["cidade"] = ultimo.group(1).strip()
            resultado["uf"] = ultimo.group(2).upper()
            pos_inicio_cidade = ultimo.start()

        if pos_inicio_cidade is not None:
            segmentos_antes = [s.strip(" .") for s in fonte[:pos_inicio_cidade].split(",")]
            # Descarta qualquer segmento que seja cabecalho/rodape do
            # proprio escritorio vazado por quebra de pagina no meio do
            # endereco - MESMO filtro ja usado no lado do reu (ver
            # extrair_dados_reus/_dados_do_bloco_reu). BUG REAL confirmado
            # ao vivo em 2026-08-07 (cliente Viviane Souza Vilas Boas,
            # eproc-TJSP): sem esse filtro aqui (so existia pro reu), o
            # logradouro do AUTOR virou literalmente "TORRES & VIANA
            # ADVOGADOS ASSOCIADOS" - o campo de Logradouro do cadastro de
            # Pessoa Fisica ficou com o nome do proprio escritorio em vez
            # do endereco real da cliente. O eproc so acusou via alert()
            # de "Tamanho do campo excedido" (o nome do escritorio e mais
            # longo que o limite do campo), mas o dado errado ja tinha
            # sido digitado - a validacao de tamanho so evitou o pior por
            # coincidencia, nunca detectaria um vazamento de texto mais
            # curto que o limite.
            segmentos_antes = [
                s for s in segmentos_antes
                if s and not re.search(r"ADVOGADOS ASSOCIADOS|OAB[/ ]|P[ÁA]G\.\s*\d", s, re.IGNORECASE)
            ]
            if segmentos_antes:
                logradouro_bruto = segmentos_antes[0]
                if logradouro_bruto and re.search(r"[A-Za-zÀ-ú]", logradouro_bruto):
                    resultado["logradouro"] = logradouro_bruto

                bairro_bruto = re.sub(r"^bairro\s+", "", segmentos_antes[-1], flags=re.IGNORECASE).strip()
                if bairro_bruto and re.search(r"[A-Za-zÀ-ú]", bairro_bruto):
                    resultado["bairro"] = bairro_bruto

                # Tudo que fica entre o segmento do número e o bairro é
                # complemento. Ex.: "Rua Jangada, nº 403, Apto. 1602,
                # Bloco B1, Zona 07, Maringá/PR".
                indice_numero = next(
                    (i for i, segmento in enumerate(segmentos_antes) if RE_NUMERO_ENDERECO.search(segmento)),
                    None,
                )
                if indice_numero is not None and indice_numero + 1 < len(segmentos_antes) - 1:
                    complemento = ", ".join(segmentos_antes[indice_numero + 1:-1]).strip(" ,.")
                    if complemento:
                        resultado["complemento"] = complemento

        break

    return resultado


def extrair_endereco_e_uf(caminho_docx):
    """
    Le um DOCX paragrafo por paragrafo (usa so a primeira ocorrencia de
    "residente e domiciliado" no documento). Retorna dict com "paragrafo_origem"
    a mais que extrair_endereco_e_uf_de_texto (indice do paragrafo onde achou).
    """
    paragrafos = ler_paragrafos(caminho_docx)

    for idx, texto in enumerate(paragrafos):
        resultado = extrair_endereco_e_uf_de_texto(texto)
        if resultado["trecho_endereco"] is not None:
            resultado["paragrafo_origem"] = idx
            return resultado

    return {"trecho_endereco": None, "cidade": None, "uf": None, "paragrafo_origem": None}


def extrair_endereco_e_uf_pdf(caminho_pdf):
    """Le todo o texto do PDF (todas as paginas) e aplica a mesma heuristica de endereco/UF."""
    import verificar_pdf

    texto = verificar_pdf.extrair_texto(caminho_pdf)
    return extrair_endereco_e_uf_de_texto(texto)


def extrair_valor_causa(texto):
    """
    Extrai o valor da causa (ex: "350.000,00") do texto da minuta -
    procura por PALAVRAS ISOLADAS (nao frase exata, ver nota historica
    acima de JANELA_VALOR_CAUSA): pra cada quantia "R$ X,XX" encontrada no
    texto, confere se "valor" E "causa" aparecem os 2 nos JANELA_VALOR_
    CAUSA caracteres imediatamente ANTES dela. Retorna a PRIMEIRA quantia
    que bater (minutas sempre declaram o valor da causa antes de citar
    valores de transacoes/perdas individuais mais a frente no texto).
    Retorna None se nenhuma quantia tiver as 2 palavras por perto (nunca
    inventa).
    """
    for m in _RE_QUANTIA_REAIS.finditer(texto):
        contexto = texto[max(0, m.start() - JANELA_VALOR_CAUSA):m.start()]
        if _RE_PALAVRA_VALOR.search(contexto) and _RE_PALAVRA_CAUSA.search(contexto):
            return m.group(1)
    return None


def extrair_pedido_urgencia(texto):
    """
    Detecta se a minuta pede tutela de urgencia/liminar/arresto, procurando
    literalmente a palavra "liminar" no corpo inteiro do texto. Confirmado
    ao vivo em 2026-08-06 (cliente Rafaele Cristina Rodrigues Piloto,
    Projudi-TJPR): os casos de ludopatia do escritorio costumam pedir
    liminarmente o bloqueio SISBAJUD e a autoexclusao centralizada de
    apostas, mesmo sem o marcador '[REG]' na pasta do cliente - por isso
    essa extracao e literal (nao uma aproximacao por nome de pasta, como o
    fluxo do PJe faz pra 'tutela_liminar' - ver orquestrador_eproc.py).
    """
    return "liminar" in texto.lower()


def extrair_foro_regional(texto):
    """
    Extrai do cabecalho da minuta o Foro/Regional (ex.: "CENTRAL",
    "REGIONAL IX — VILA PRUDENTE" em SP, "REGIONAL DO MÉIER" no RJ) quando
    a comarca da capital do estado tem essa distincao - retorna None se
    nao encontrar (comarcas do interior costumam so ter "Vara Cível da
    Comarca de <cidade>", sem Foro Regional/Central).
    """
    m = RE_FORO_REGIONAL.search(texto[:MAX_CARACTERES_CABECALHO])
    if not m:
        return None
    return re.sub(r"\s+", " ", m.group(1)).strip().upper()


def processar_arquivo(caminho_docx, catalogo_tj=None):
    info = extrair_endereco_e_uf(caminho_docx)

    if catalogo_tj is not None and info["uf"]:
        info["tj"] = catalogo_tj.get(info["uf"])
    else:
        info["tj"] = None

    return info


def carregar_catalogo_tj(caminho_json=None):
    if caminho_json is None:
        caminho_json = os.path.join(BASE_DIR, "tj_catalog.json")
    if not os.path.exists(caminho_json):
        return {}
    with open(caminho_json, "r", encoding="utf-8") as f:
        return json.load(f)


def salvar_catalogo_tj(catalogo, caminho_json=None):
    """
    Grava o dict inteiro de volta em tj_catalog.json (mesmo formato de
    carregar_catalogo_tj) - usado pela tela de Configuracoes da GUI depois
    que o usuario troca o site principal/fallback de alguma UF (ver
    trocar_principal_fallback). Antes desta funcao, tj_catalog.json era um
    arquivo so de leitura (editado a mao) - agora tambem pode ser
    reescrito pela propria aplicacao.
    """
    if caminho_json is None:
        caminho_json = os.path.join(BASE_DIR, "tj_catalog.json")
    with open(caminho_json, "w", encoding="utf-8") as f:
        json.dump(catalogo, f, ensure_ascii=False, indent=2)


def trocar_principal_fallback(catalogo, uf):
    """
    Troca 'sistema'/'url_login_advogado' com 'sistema_fallback'/
    'url_login_fallback' de uma UF - o que era fallback vira o principal e
    vice-versa (mutacao in-place do dict 'catalogo'). Nao faz nada e
    devolve False se essa UF nao existir no catalogo ou nao tiver um
    fallback cadastrado (nunca inventa um fallback vazio).
    """
    entrada = catalogo.get(uf)
    if not entrada or not entrada.get("sistema_fallback") or not entrada.get("url_login_fallback"):
        return False
    entrada["sistema"], entrada["sistema_fallback"] = entrada["sistema_fallback"], entrada["sistema"]
    entrada["url_login_advogado"], entrada["url_login_fallback"] = (
        entrada["url_login_fallback"],
        entrada["url_login_advogado"],
    )
    return True


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso: python extrair_endereco.py <caminho_para_docx>")
        sys.exit(1)

    caminho = sys.argv[1]
    catalogo = carregar_catalogo_tj()
    resultado = processar_arquivo(caminho, catalogo)

    print(json.dumps(resultado, ensure_ascii=False, indent=2))
