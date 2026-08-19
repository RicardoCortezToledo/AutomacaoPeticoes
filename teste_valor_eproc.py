"""
Script de teste (NAO faz parte do fluxo automatico principal - nao roda via
main.py/Agendador). Reaproveita as funcoes de download/extracao do main.py
(passo1/3/4) sem chamar main() nem o passo6 (login/PIN/Telegram/PROTOCOLADO):

1. Baixa de novo as pastas 'CONFERIDO' do Drive.
2. Pra cada uma, extrai o valor da causa e a cidade/UF da minuta.
3. Monta uma tabela ordenada por valor da causa (maior -> menor), com o
   eProc (Site 1) e o fallback do catalogo (Site 2) de cada TJ.
4. Abre (so navega, sem login/PIN/foco de token) uma aba pro eProc de cada
   cliente que tiver eProc catalogado - NUNCA decide ir direto pro fallback
   (e-SAJ/PJe/Projudi) por conta propria; clientes sem eProc catalogado ficam
   listados a parte, sem abrir nada.
"""
import os
import time

import extrair_endereco
import main as pipeline
import tj_browser
import verificar_pdf

pipeline.log = print


def valor_para_float(valor_str):
    if not valor_str:
        return -1.0
    return float(valor_str.replace(".", "").replace(",", "."))


def eproc_e_fallback(tj):
    """Retorna (eproc_url, (fallback_sistema, fallback_url)) a partir do catalogo."""
    if not tj:
        return None, (None, None)

    sistema = tj.get("sistema")
    if sistema == "eproc":
        return tj.get("url_login_advogado"), (tj.get("sistema_fallback"), tj.get("url_login_fallback"))

    return None, (sistema, tj.get("url_login_advogado"))


def main():
    servico = pipeline.passo1_autenticar()
    clientes_folder_id = pipeline.passo3_localizar_pasta_clientes(servico)
    clientes, _registro_aptidao = pipeline.passo4_baixar_pastas_conferido(servico, clientes_folder_id)
    catalogo = extrair_endereco.carregar_catalogo_tj()

    linhas = []
    for cliente in clientes:
        pasta_local = cliente["local"]
        nome_pasta = os.path.basename(pasta_local)
        nome_limpo = pipeline._nome_cliente_limpo(nome_pasta)

        pdf_nome = pipeline._localizar_pdf_minuta(pasta_local)
        if not pdf_nome:
            print(f"AVISO: '{nome_limpo}' sem PDF de minuta na raiz - pulando.")
            continue

        caminho_pdf = os.path.join(pasta_local, pdf_nome)
        texto = verificar_pdf.extrair_texto(caminho_pdf)

        valor_str = extrair_endereco.extrair_valor_causa(texto)
        info = extrair_endereco.extrair_endereco_e_uf_de_texto(texto)
        uf = info["uf"]
        tj = catalogo.get(uf) if uf else None
        eproc_url, (fallback_sistema, fallback_url) = eproc_e_fallback(tj)

        linhas.append({
            "nome": nome_limpo,
            "uf": uf,
            "tj_sigla": f"tj{uf.lower()}" if uf else "??",
            "valor_str": valor_str,
            "valor_float": valor_para_float(valor_str),
            "eproc_url": eproc_url,
            "fallback_sistema": fallback_sistema,
            "fallback_url": fallback_url,
        })

    linhas.sort(key=lambda x: x["valor_float"], reverse=True)

    print("\n" + "=" * 70)
    print("RESUMO ORDENADO POR VALOR DA CAUSA (maior -> menor)")
    print("=" * 70)
    for l in linhas:
        print(f"NOME: {l['nome']}")
        print(f"  UF/TJ: {l['uf']} ({l['tj_sigla']})")
        print(f"  VALOR: R$ {l['valor_str']}" if l["valor_str"] else "  VALOR: NAO ENCONTRADO")
        print(f"  EPROC (site 1): {l['eproc_url'] or 'NAO CATALOGADO'}")
        print(f"  FALLBACK (site 2) [{l['fallback_sistema']}]: {l['fallback_url']}")
        print("-" * 70)

    print("\n" + "=" * 70)
    print("ABRINDO EPROC DE CADA CLIENTE (so navegacao, sem login/PIN)")
    print("=" * 70)
    driver = None
    for l in linhas:
        if not l["eproc_url"]:
            print(f"PULANDO '{l['nome']}' - sem eProc catalogado para UF {l['uf']}.")
            continue
        if driver is None:
            driver = tj_browser.conectar_chrome(log=print)
        print(f"Abrindo eProc de '{l['nome']}' ({l['uf']}): {l['eproc_url']}")
        driver.switch_to.new_window("tab")
        driver.get(l["eproc_url"])
        time.sleep(1.5)

    print("\nCONCLUIDO.")


if __name__ == "__main__":
    main()
