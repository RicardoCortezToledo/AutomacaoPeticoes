"""
Le o texto do PDF "CONFERIDO*.pdf" de um cliente: usado tanto para checar
marcacoes pendentes de revisao (ex: "[CONFERIR: endereco]", que indicam que o
documento nao esta realmente completo) quanto, quando ok, como fonte dos dados
de residencia/UF (ver extrair_endereco.extrair_endereco_e_uf_pdf).
"""
import re

import pypdf

RE_COLCHETE = re.compile(r"\[([^\]]+)\]")


def extrair_texto(caminho_pdf):
    """Extrai e concatena o texto de todas as paginas do PDF."""
    leitor = pypdf.PdfReader(caminho_pdf)
    return "\n".join(pagina.extract_text() or "" for pagina in leitor.pages)


def localizar_marcacao_pendente(caminho_pdf):
    """
    Acha o primeiro colchete '[CONFERIR ...]' pendente no PDF (ex: "[CONFERIR:
    endereco]") e em qual pagina ele esta. So conta colchete cujo conteudo
    comeca com "CONFERIR" - peticoes usam colchete normalmente pra inserir
    palavras de ligacao dentro de citacoes diretas (ex: "em 2 anos [perdeu]
    todo pagamento", "emprestimo consignado [em] varios bancos"), o que nao e
    marcacao de pendencia e nao deve ser sinalizado. Retorna dict:
      {"encontrado": bool, "conteudo": str ou None, "pagina": int ou None}
    "pagina" e 1-indexado (pagina 1 = primeira pagina do PDF).
    """
    leitor = pypdf.PdfReader(caminho_pdf)
    for idx, pagina in enumerate(leitor.pages, start=1):
        texto_pagina = pagina.extract_text() or ""
        for m in RE_COLCHETE.finditer(texto_pagina):
            conteudo = m.group(1).strip()
            if conteudo.upper().startswith("CONFERIR"):
                return {"encontrado": True, "conteudo": conteudo, "pagina": idx}

    return {"encontrado": False, "conteudo": None, "pagina": None}
