"""
Parte 1 - AutomacaoPeticoes / GoogleDrive

Fluxo:
1. Autentica no Google Drive (OAuth Desktop).
2. Baixa/atualiza o PDF "Pipeline Ludopatia.pdf".
3. Localiza a pasta Torres & Viana > Clientes.
4. Baixa localmente as pastas que contenham tanto "🔵" quanto "CONFERIDO"
   (em qualquer posição no nome; clientes com peticao ja conferida),
   pulando quem ja tem PROTOCOLADO.txt local e quem ainda tem pendencia real de
   documentos no nome da pasta (so "CONFERIDO" puro ou "(FALTA: apoio/extratos/
   prints, em qualquer combinacao)" baixam).
4b. Remove pastas locais desatualizadas de clientes que o Drive ja marca como
    "DISTRIBUIDO" (caso ja concluido, pasta local nao e mais necessaria).
5. Para cada cliente, usa prioritariamente o PDF oficial "🔵 CONFERIDO ... MINUTA"
   na raiz e remove apenas a minuta local obsoleta sem esse marcador:
   a. Preserva o nome oficial local e no Drive; o marcador é retirado somente
      da cópia temporária criada para upload no tribunal.
   b. Sempre checa se o PDF oficial ainda tem
      colchete '[' pendente (ex: "[CONFERIR: ...]"): se tiver, marca inconsistencia
      (cria "🔴 INCONSISTENCIA CONFERIDO" local + Drive) e fica de fora da fila.
   c. Senao (sem colchete pendente): coleta os dados completos da minuta (valor da
      causa, UF, CPF do autor, CNPJs dos reus etc. - reaproveitando
      eproc_peticionar.coletar_dados_cliente) pra entrar na fila de processamento.
   Se nao houver PDF de minuta na raiz, verifica a minuta dentro de "Pasta de
   Seguranca": se tiver texto em vermelho ou referencia a "gerado por IA", tambem
   marca a mesma inconsistencia.
6. Monta duas filas por sistema (eproc / demais sistemas), cada uma ja ordenada
   por valor da causa (maior -> menor) - ver montar_filas.
7. Combina as duas filas numa UNICA ordem final de execucao, de acordo com a
   prioridade entre eProc/PJe/e-SAJ/Projudi escolhida na tela de Configuracoes
   da GUI (ou "Nenhuma", que ignora sistema e ordena so por valor da causa) -
   ver ordem_final_fila/configuracoes.py. Exibe essa ordem final como mini-tabela
   no log/Memo, e e a MESMA ordem usada no passo seguinte.
8. Processa a fila final em blocos contiguos do mesmo sistema (nunca abre o
   proximo cliente antes de terminar o atual): bloco eproc via
   orquestrador_eproc.processar_fila_eproc (abre aba, aguarda login por
   certificado/PIN/2FA, preenche as 5 etapas, protocola e notifica WhatsApp/
   Telegram); qualquer outro bloco (pje/e-saj/projudi/outros) via
   orquestrador_eproc.abrir_outros_tribunais.
"""
import os
import re
import shutil
import stat
import sys
import time

import configuracoes
import controle_execucao
import drive_client
import drive_config
import eproc_peticionar
import gerar_imagem_pendencias
import orquestrador_eproc
import telegram_alertas
import verificar_minuta
import verificar_pdf
import whatsapp_client
from extrair_endereco import carregar_catalogo_tj

# Nomes de pasta no Drive trazem emojis (ex: "🔵 CONFERIDO - Nome"), garante que o
# console Windows (cp1252) nao quebre ao logar esses caracteres. Quando rodado via
# pythonw.exe (sem console, usado pela interface grafica) sys.stdout/stderr sao None.
if sys.stdout is not None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr is not None:
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
# "Pasta pai"/nome do PDF pipeline sao especificos de cada escritorio - vem
# de credentials/drive_config.json (ver passo2_baixar_pipeline_pdf/
# passo3_localizar_pasta_clientes), nunca fixos aqui, pra permitir que o
# Replicador (C:\desenv\AutomacaoPeticoes\Replicador Projeto AutomacaoPeticoes)
# gere copias deste projeto pra outros escritorios sem editar este arquivo.
NOME_SUBPASTA_CLIENTES = "Clientes"
PREFIXO_CONFERIDO = "CONFERIDO"
EMOJI_CONFERIDO_OK = "🔵"
NOME_PASTA_INCONSISTENCIA = "🔴 INCONSISTENCIA CONFERIDO"
CAMINHO_IMAGEM_PENDENCIAS = os.path.join(BASE_DIR, "pendencias_clientes.png")

# Marcador de controle: se esse arquivo existir na pasta local do cliente, o TJ
# ja foi aberto pra ele em uma execucao anterior (protocolo ja encaminhado ao
# advogado) - NUNCA baixar nem reprocessar de novo, senao duplicariamos a acao
# do cliente no TJ (ex.: abrir o portal de novo e o advogado protocolar 2x).
NOME_ARQUIVO_PROTOCOLADO = "PROTOCOLADO.txt"

# Casa nomes como "🔵 CONFERIDO - Nome.pdf" ou "🔵CONFERIDO...pdf": qualquer
# simbolo/emoji nao alfanumerico antes da palavra CONFERIDO, e tambem consome o
# separador (espaco/traco/dois-pontos) logo depois, pra sobrar so "Nome.pdf".
RE_PDF_CONFERIDO_PREFIXO = re.compile(r"^[^A-Za-z0-9]*CONFERIDO[\s\-–—:]*", re.IGNORECASE)

# Primeiro parentese "(...)" de um nome (ex: pasta "Nome — CONFERIDO (FALTAM DOCS)
# (FALTA: procuracao, ...)" -> so pega "FALTAM DOCS", o primeiro).
RE_PRIMEIRO_PARENTESE = re.compile(r"\(([^)]+)\)")


def _pasta_tem_status_conferido(nome):
    """Bola azul + palavra CONFERIDO, em qualquer posição e separadas ou não."""
    normalizado = verificar_minuta._sem_acento(nome or "").upper()
    return EMOJI_CONFERIDO_OK in (nome or "") and bool(
        re.search(r"\bCONFERIDO\b", normalizado)
    )


def _log_aptidao(nome, apto, motivo=None):
    """
    Loga se um candidato '🔵 CONFERIDO' esta APTO (atende os pre-requisitos
    pra distribuicao) ou INAPTO (conferido, mas com pendencia real - falta
    documento, colchete pendente no PDF etc.) a entrar na fila/listView -
    pedido explicito do usuario 2026-08-17: verde/vermelho e fonte maior
    (ver tags "APTO"/"INAPTO" em AutomacaoPeticoesGoogleDrive.py). Chamada
    tanto no momento em que cada candidato e avaliado (passo4/passo6)
    quanto de novo no resumo final antes da listView aparecer (ver main()).
    Retorna o registro (reaproveitado no resumo final).
    """
    if apto:
        log(f"{nome}: APTO", "APTO")
    else:
        log(f"{nome}: INAPTO" + (f" ({motivo})" if motivo else ""), "INAPTO")
    return {"nome": nome, "apto": apto, "motivo": motivo}


def _notificar_inaptos_via_whatsapp(registro_aptidao_total, config):
    """
    Manda pro contato de pendencias (credentials/configuracoes.json,
    'pendencias_nome'/'pendencias_numero' - ver configuracoes.py) a lista
    de clientes INAPTOS (bola vermelha) desta execucao, cada linha com
    "🔴 Nome: motivo" - pedido explicito do usuario 2026-08-18, disparado
    logo apos passo4b, ANTES da listView/Treeview aparecer (ver main()).
    Nunca bloqueia o pipeline: se nao houver inapto nenhum, ou o contato
    de pendencias nao estiver configurado, so loga e segue (nao e um envio
    critico pos-protocolo como notificar_protocolo_via_whatsapp, que tem
    fallback pro Telegram - aqui e so um aviso de conveniencia).
    """
    inaptos = [item for item in registro_aptidao_total if not item["apto"]]
    if not inaptos:
        return

    numero = (config.get("pendencias_numero") or "").strip()
    if not numero:
        log("AVISO: ha cliente(s) INAPTO(s), mas 'pendencias_numero' nao esta configurado "
            "(tela de Configuracoes) - notificacao via WhatsApp pulada.")
        return

    nome_contato = config.get("pendencias_nome") or numero
    linhas = [f"🔴 {item['nome']}: {item['motivo'] or 'motivo nao informado'}" for item in inaptos]
    mensagem = f"Clientes INAPTOS nesta execução ({len(inaptos)}):\n\n" + "\n".join(linhas)

    log(f"Enviando lista de {len(inaptos)} cliente(s) INAPTO(s) para '{nome_contato}' via WhatsApp...")
    ok = whatsapp_client.enviar_whatsapp_com_retentativas(numero, mensagem, log_fn=log)
    if ok:
        log(f"OK: lista de INAPTOS enviada para '{nome_contato}'.")
    else:
        log(f"AVISO: falha ao enviar lista de INAPTOS para '{nome_contato}' apos varias tentativas.")


def log(msg, level=None):
    """
    Assinatura compativel com AutomacaoPeticoesGoogleDrive.log(msg, level):
    quando rodado standalone (sem GUI), 'level' e so ignorado (o console
    nao tem cor); quando a GUI substitui esta funcao (pipeline.log =
    self.log), 'level' controla a cor da linha no Memo (ex.: "ERROR" pra
    vermelho, usado pelas mensagens de espera do orquestrador_eproc).
    """
    ts = time.strftime("[%Y-%m-%d %H:%M:%S]")
    print(f"{ts} {msg}")


def perguntar_fallback(pergunta, tem_fallback=True, nome_fallback=None):
    """
    UNICO ponto de decisao do app (via console, quando rodado sem GUI)
    quando o preenchimento automatico do eProc trava em qualquer etapa -
    ver orquestrador_eproc._pedir_decisao. 'tem_fallback=False' indica que
    essa UF nao tem PJe/Projudi/e-SAJ cadastrado no catalogo - nesse caso
    a opcao de fallback nao faz sentido (a GUI nem mostra o botao).
    Retorna "manual" (advogado resolve essa parte a mao - ver
    aguardar_retomada_manual), "fallback" (abre o sistema alternativo),
    "pular" (vai pro proximo cliente) ou "sair" (para TODO o
    processamento). A GUI (AutomacaoPeticoesGoogleDrive.py) substitui esta
    funcao por uma versao que mostra um UNICO dialogo nativo (nunca dois
    dialogos diferentes pro mesmo tipo de decisao), de forma thread-safe.
    """
    if nome_fallback == "__PROXIMO__":
        resposta = input(f"{pergunta} (M=Manual / T=Tentar Novamente / N=Próximo Cliente / X=Sair) ").strip().upper()
        if resposta == "T":
            return "retry"
        if resposta == "N":
            return "proximo"
        if resposta == "X":
            return "sair"
        return "manual"
    rotulo_fallback = f"F=Abrir {nome_fallback}" if nome_fallback else "F=Fallback"
    opcoes = f"M=Manual / T=Tentar / {rotulo_fallback} / P=Pular / X=Sair" if tem_fallback else "M=Manual / T=Tentar / P=Pular / X=Sair"
    resposta = input(f"{pergunta} ({opcoes}) ").strip().upper()
    if resposta == "M":
        return "manual"
    if resposta == "T":
        return "retry"
    if resposta == "F" and tem_fallback:
        return "fallback"
    if resposta == "X":
        return "sair"
    return "pular"


def aguardar_retomada_manual(log_fn, permitir_proximo=False):
    """
    Bloqueia (via console) ate o advogado sinalizar que terminou a acao
    manual - ver eproc_peticionar.aguardar_retomada_manual (esta funcao a
    substitui, propagada em main()). A GUI substitui por uma espera real
    ligada ao botao 'Voltar para o Robo'.
    """
    if permitir_proximo:
        resposta = input("ENTER=retomar cliente atual / P=proximo cliente: ").strip().upper()
        return "proximo" if resposta == "P" else "retomar"
    input("Pressione ENTER quando quiser retomar o robo... ")
    return "retomar"


# Hooks opcionais que a GUI (AutomacaoPeticoesGoogleDrive.py) substitui pra
# popular/atualizar a Treeview de fila de clientes - None (nao faz nada)
# quando rodado standalone (sem GUI).
ao_montar_fila = None
ao_focar_cliente = None
# Chamado quando um cliente da fila (eproc, PJe, ou o fluxo manual generico)
# e REALMENTE concluido - processo distribuido/protocolado (eproc: confirmado
# pela propria automacao via notificar_protocolo_via_whatsapp; PJe/fluxo
# manual: o usuario confirmou "terminei" no dialogo de decisao, que ja pede
# explicitamente pra protocolar antes de avisar) - a GUI pinta a linha de
# verde na Treeview. Nao chamado se o usuario pulou ou saiu.
ao_concluir_cliente = None


def passo1_autenticar():
    log("=" * 70)
    log("PASSO 1 - Autenticando no Google Drive (OAuth Desktop)...")
    servico = drive_client.obter_servico()
    log("OK: autenticado com sucesso no Google Drive.")
    return servico


def passo2_baixar_pipeline_pdf(servico):
    log("=" * 70)
    config = drive_config.carregar()
    root_folder_id = config["root_folder_id"]
    nome_pdf_pipeline = config["nome_pdf_pipeline"]

    if not root_folder_id:
        log("PASSO 2 - 'root_folder_id' nao configurado (credentials/drive_config.json) - pulando este passo.")
        return None

    log(f"PASSO 2 - Procurando '{nome_pdf_pipeline}' na pasta raiz configurada...")
    itens = drive_client.listar_filhos(servico, root_folder_id)
    pdf = next((i for i in itens if i["name"] == nome_pdf_pipeline), None)

    if not pdf:
        log(f"AVISO: '{nome_pdf_pipeline}' nao encontrado diretamente na pasta raiz. Pulando este passo.")
        return None

    destino = os.path.join(BASE_DIR, nome_pdf_pipeline)
    drive_client.baixar_arquivo_se_necessario(servico, pdf, destino, log=log)
    log(f"OK: '{nome_pdf_pipeline}' atualizado em: {destino}")
    return destino


def _buscar_pasta_clientes_direto(servico):
    """
    Busca GLOBAL (Drive inteiro) por uma pasta chamada exatamente
    'NOME_SUBPASTA_CLIENTES' - usada quando 'nome_pasta_pai' nao esta
    configurado (escritorio novo, so garante que existe UMA pasta
    "Clientes" em algum lugar da conta, sem saber o nome da pasta raiz
    - pedido explicito do usuario ao planejar o Replicador). Se houver
    mais de uma pasta com esse nome na conta, usa a primeira e avisa no
    log, ja que nao ha como desambiguar sem mais informacao.
    """
    resp = (
        servico.files()
        .list(
            q=f"name = '{NOME_SUBPASTA_CLIENTES}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
            spaces="drive",
            fields="files(id, name)",
        )
        .execute()
    )
    candidatos = resp.get("files", [])
    if not candidatos:
        raise RuntimeError(f"Nenhuma pasta '{NOME_SUBPASTA_CLIENTES}' encontrada no Drive.")
    if len(candidatos) > 1:
        log(f"AVISO: {len(candidatos)} pastas '{NOME_SUBPASTA_CLIENTES}' encontradas no Drive - usando a primeira.")
    return candidatos[0]["id"]


def passo3_localizar_pasta_clientes(servico):
    log("=" * 70)
    log("PASSO 3 - Localizando pasta de Clientes...")
    config = drive_config.carregar()

    cache_id = config["pasta_clientes_id_cache"]
    if cache_id:
        try:
            info = servico.files().get(fileId=cache_id, fields="id, name, trashed").execute()
            if not info.get("trashed"):
                log(f"OK: usando pasta '{NOME_SUBPASTA_CLIENTES}' ja memorizada (id={cache_id}).")
                return cache_id
            log("AVISO: pasta 'Clientes' memorizada foi excluida no Drive - buscando de novo.")
        except Exception:
            log("AVISO: pasta 'Clientes' memorizada nao existe mais no Drive - buscando de novo.")

    nome_pasta_pai = config["nome_pasta_pai"]
    if nome_pasta_pai:
        log(f"Localizando pasta '{nome_pasta_pai}' > '{NOME_SUBPASTA_CLIENTES}'...")
        resp = (
            servico.files()
            .list(
                q=f"name = '{nome_pasta_pai}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
                spaces="drive",
                fields="files(id, name)",
            )
            .execute()
        )
        candidatos = resp.get("files", [])
        if not candidatos:
            raise RuntimeError(f"Pasta '{nome_pasta_pai}' nao encontrada no Drive.")

        pasta_pai = candidatos[0]
        log(f"OK: pasta '{nome_pasta_pai}' encontrada (id={pasta_pai['id']}).")

        pasta_clientes = drive_client.encontrar_subpasta_por_nome(
            servico, pasta_pai["id"], NOME_SUBPASTA_CLIENTES
        )
        if not pasta_clientes:
            raise RuntimeError(f"Subpasta '{NOME_SUBPASTA_CLIENTES}' nao encontrada dentro de '{nome_pasta_pai}'.")
        pasta_clientes_id = pasta_clientes["id"]
    else:
        pasta_clientes_id = _buscar_pasta_clientes_direto(servico)

    log(f"OK: subpasta '{NOME_SUBPASTA_CLIENTES}' encontrada (id={pasta_clientes_id}).")
    drive_config.memorizar_pasta_clientes(pasta_clientes_id)
    return pasta_clientes_id


def _baixar_minuta_inicial_da_pasta_seguranca(servico, pasta_seguranca_id, destino_local_pasta_seguranca, log):
    """
    Dentro de 'Pasta de Seguranca', baixa so o DOCX da minuta inicial (mesmo
    criterio de verificar_minuta.encontrar_minuta_inicial: "MINUTA" + "INICIAL"
    ou "ACAO" no nome) - nada mais dessa subpasta (nem outros arquivos, nem
    suas subpastas como '_Versoes antigas', 'Documentos de origem' etc.).
    """
    itens = drive_client.listar_filhos(servico, pasta_seguranca_id)

    for item in itens:
        if item["mimeType"] == drive_client.FOLDER_MIME or not item["name"].lower().endswith(".docx"):
            continue
        nome_normalizado = verificar_minuta._sem_acento(item["name"])
        if "MINUTA" in nome_normalizado and ("INICIAL" in nome_normalizado or "ACAO" in nome_normalizado):
            os.makedirs(destino_local_pasta_seguranca, exist_ok=True)
            caminho_item = os.path.join(destino_local_pasta_seguranca, drive_client.nome_seguro(item["name"]))
            drive_client.baixar_arquivo_se_necessario(
                servico, item, caminho_item, log=log, sufixo_log=" (unico item baixado de 'Pasta de Seguranca')"
            )
            return

    log("   AVISO: nenhum DOCX de minuta inicial encontrado em 'Pasta de Seguranca'.")


def _baixar_cliente_seletivo(servico, pasta_id, destino_local, log):
    """
    Baixa so o que interessa da pasta do cliente (nao mais tudo recursivamente -
    Anexos WhatsApp, Audios, Conversa.txt, versoes antigas etc. ficam de fora):
    1. PDFs na raiz (junto com a minuta).
    2. Subpasta 'Pasta de Seguranca': so o DOCX da minuta inicial, nada mais.
    3. Subpasta 'Assinados gov.br (...)' inteira.
    """
    os.makedirs(destino_local, exist_ok=True)
    itens = drive_client.listar_filhos(servico, pasta_id)

    for item in itens:
        nome_normalizado = verificar_minuta._sem_acento(item["name"])

        if item["mimeType"] == drive_client.FOLDER_MIME:
            if "PASTA DE SEGURAN" in nome_normalizado:
                caminho_item = os.path.join(destino_local, drive_client.nome_seguro(item["name"]))
                log(f"   [PASTA] {item['name']} (so a minuta inicial)")
                _baixar_minuta_inicial_da_pasta_seguranca(servico, item["id"], caminho_item, log)
            elif "ASSINADOS GOV" in nome_normalizado:
                caminho_item = os.path.join(destino_local, drive_client.nome_seguro(item["name"]))
                log(f"   [PASTA] {item['name']}")
                drive_client.baixar_pasta_recursiva(servico, item["id"], caminho_item, log=log)
            continue

        if item["name"].lower().endswith(".pdf"):
            caminho_item = os.path.join(destino_local, drive_client.nome_seguro(item["name"]))
            drive_client.baixar_arquivo_se_necessario(servico, item, caminho_item, log=log)

    _remover_minutas_locais_obsoletas(destino_local, log)
    return destino_local


def passo4_baixar_pastas_conferido(servico, clientes_folder_id):
    log("=" * 70)
    log(f"PASSO 4 - Listando pastas de clientes '{EMOJI_CONFERIDO_OK} {PREFIXO_CONFERIDO}' (bola azul)...")

    todas = drive_client.listar_filhos(servico, clientes_folder_id, apenas_pastas=True)
    # So bola azul "🔵 CONFERIDO - Nome" - exclui "🟡 CONFERIDO (FALTAM DOCS) - Nome"
    # (que tambem contem a palavra CONFERIDO, mas nao esta pronto de verdade) e
    # "🔴 A CONFERIR - Nome".
    # PRECAUCAO (2026-07-28): o controle manual de protocolados as vezes deixa uma
    # pasta extra tipo "🔵 Nome (Ja distribuido) - CONFERIDO" em vez de renomear a
    # pasta original (que deveria virar bola rosa) - isso gerava duplicata (mesmo
    # cliente baixado 2x). Por seguranca, NUNCA baixar pasta com "distribuido" no
    # nome, mesmo com bola azul + CONFERIDO - so processar CONFERIDO puro ou
    # CONFERIDO (FALTA ...).
    #
    # CORRIGIDO (2026-08-02, mais tarde): tambem NUNCA baixar pasta com
    # "desistencia" ou "nao distribuir" no nome (accent/case-insensitive) - sinal
    # de desistencia REAL do cliente (caso confirmado ao vivo: pasta do Jose
    # Carlos Duarte Aureliano, "(NAO DISTRIBUIR - desistencia do proc.
    # 4063455-54.2026.8.26.0002)"). ATENCAO: uma tentativa anterior no mesmo dia
    # tinha estreitado esse filtro pra so bloquear a palavra exata "DISTRIBUIDO",
    # por achar que "NAO DISTRIBUIR" sinalizava reprocessamento (protocolo feito
    # no foro errado por engano) - o usuario confirmou depois, ao ver a pasta
    # baixada de verdade, que esse caso especifico e uma desistencia genuina, e
    # pediu pra nunca mais baixar pastas assim. Se um dia aparecer um caso
    # legitimo de "precisa reprocessar", ele vai precisar de uma palavra-chave
    # DIFERENTE no nome da pasta - o texto "nao distribuir"/"desistencia" sozinho
    # nao da pra usar pros dois significados opostos.
    TERMOS_BLOQUEADOS_CONFERIDO = ("DISTRIBUIDO", "DESISTENCIA", "NAO DISTRIBUIR")
    conferidas = [
        f for f in todas
        if _pasta_tem_status_conferido(f["name"])
        and not any(t in verificar_minuta._sem_acento(f["name"]).upper() for t in TERMOS_BLOQUEADOS_CONFERIDO)
    ]

    log(f"OK: {len(conferidas)} pasta(s) '{EMOJI_CONFERIDO_OK} {PREFIXO_CONFERIDO}...' encontrada(s) de {len(todas)} pasta(s) totais.")

    _remover_pastas_locais_sem_correspondencia_conferido(conferidas)

    clientes = []
    registro_aptidao = []
    for idx, pasta in enumerate(conferidas, 1):
        controle_execucao.verificar_pausa()
        # So baixa CONFERIDO "puro" (sem parentese) ou "(FALTA: apoio)" - Documentos
        # de Apoio nao e obrigatorio pra protocolar, entao continua baixando. Qualquer
        # outra pendencia real (ex: "(FALTA: extratos)", "(FALTAM DOCS)") NAO baixa
        # mais - antes disso so era detectado DEPOIS do download (passo6), gastando
        # banda/disco com clientes que ainda nao estao prontos. Mesma heuristica de
        # _tem_pendencia_real, usada la pra decidir nao abrir o TJ.
        parentese = _extrair_primeiro_parentese(pasta["name"])
        if parentese and _tem_pendencia_real(parentese):
            log(
                f"  [{idx}/{len(conferidas)}] '{pasta['name']}' com pendencia real de documentos "
                f"'({parentese})' - NAO baixando ainda."
            )
            _apagar_pasta_local_com_pendencia(pasta["name"])
            registro_aptidao.append(
                _log_aptidao(_nome_cliente_limpo(pasta["name"]), False, f"faltam documentos ({parentese})")
            )
            continue

        nome_pasta_seguro = drive_client.nome_seguro(pasta["name"])
        destino_local = os.path.join(BASE_DIR, nome_pasta_seguro)

        _remover_pasta_local_desatualizada(nome_pasta_seguro)

        if os.path.exists(os.path.join(destino_local, NOME_ARQUIVO_PROTOCOLADO)):
            log(
                f"  [{idx}/{len(conferidas)}] '{pasta['name']}' ja tem '{NOME_ARQUIVO_PROTOCOLADO}' "
                "- ja foi protocolado antes, NAO baixando de novo e NAO contando como cliente novo."
            )
            continue

        log(f"  [{idx}/{len(conferidas)}] Baixando '{pasta['name']}' (PDFs da raiz + Pasta de Seguranca + Assinados gov.br)...")
        if nome_pasta_seguro != pasta["name"]:
            log(f"  AVISO: nome de pasta com caractere invalido no Windows, salvando como '{nome_pasta_seguro}'")
        _baixar_cliente_seletivo(servico, pasta["id"], destino_local, log)
        log(f"  OK: '{pasta['name']}' baixada em: {destino_local}")
        clientes.append({"local": destino_local, "drive_id": pasta["id"], "nome": pasta["name"]})

    return clientes, registro_aptidao


def _remover_arvore_local(caminho, log_fn=None):
    """
    shutil.rmtree(caminho) com retentativas - `OSError: [WinError 145] The
    directory is not empty` acontece na pratica (visto ao vivo 2026-08-08,
    pasta 'Assinados gov.br' de um cliente) quando algum processo externo
    (indexacao do Windows, antivirus, sincronizacao de OneDrive/Drive)
    ainda segura um arquivo por uma fracao de segundo bem no momento do
    rmtree - o arquivo em si e removido, mas o rmdir final da pasta falha
    porque o SO ainda nao "soltou" a entrada. Tenta 3x com pausa crescente
    e, na 2a/3a tentativa, limpa o atributo somente-leitura de tudo que
    sobrar (outra causa comum de travar a remocao no Windows) antes de
    tentar de novo. NUNCA levanta excecao pra fora - se todas as
    tentativas falharem, loga AVISO e retorna False, pra nunca derrubar o
    pipeline inteiro (main.py) por causa de uma pasta orfa que nao foi
    removida a tempo (ela so fica pra proxima execucao tentar de novo).
    """
    log_fn = log_fn or log
    ultimo_erro = None
    for tentativa in range(1, 4):
        try:
            shutil.rmtree(caminho)
            return True
        except FileNotFoundError:
            return True  # ja foi removida (ou nunca existiu) - sucesso
        except OSError as e:
            ultimo_erro = e
            if tentativa < 3:
                for raiz, _dirs, arquivos in os.walk(caminho):
                    for nome_arquivo in arquivos:
                        try:
                            os.chmod(os.path.join(raiz, nome_arquivo), stat.S_IWRITE)
                        except OSError:
                            pass
                time.sleep(0.8 * tentativa)

    log_fn(f"  AVISO: nao consegui remover a pasta '{caminho}' apos 3 tentativas: {ultimo_erro}")
    return False


def _apagar_pasta_local_com_pendencia(nome_pasta_drive):
    """
    Quando um cliente com pendencia real de documentos (ex.: "(FALTA:
    extratos, apoio)") deixa de ser baixado (regra em
    passo4_baixar_pastas_conferido), pode existir uma pasta local
    RESQUICIO de uma execucao anterior a essa regra (quando o download
    ainda acontecia mesmo com pendencia) - apaga essa pasta local por
    completo, ja que ela nao vai mais ser atualizada enquanto a pendencia
    nao for resolvida no Drive.

    SEGURANCA: igual a _remover_pasta_local_desatualizada, NUNCA apaga uma
    pasta que contenha NOME_ARQUIVO_PROTOCOLADO - isso indicaria que o
    cliente ja foi processado, e apagar perderia esse controle.
    """
    nome_pasta_seguro = drive_client.nome_seguro(nome_pasta_drive)
    caminho_local = os.path.join(BASE_DIR, nome_pasta_seguro)

    if not os.path.isdir(caminho_local):
        return

    if os.path.exists(os.path.join(caminho_local, NOME_ARQUIVO_PROTOCOLADO)):
        log(
            f"  AVISO: pasta local '{nome_pasta_seguro}' tem pendencia no Drive, mas contem "
            f"'{NOME_ARQUIVO_PROTOCOLADO}' - NAO apagando (revisar manualmente)."
        )
        return

    log(f"  OK: pasta local '{nome_pasta_seguro}' e resquicio de antes da pendencia ser detectada - apagando.")
    _remover_arvore_local(caminho_local)


def passo4b_limpar_pastas_distribuidas_no_drive(servico, clientes_folder_id):
    """
    Quando o escritorio marca manualmente no Drive que um caso ja foi
    distribuido (renomeia a pasta pra ter 'DISTRIBUIDO' no nome, no lugar
    de 'CONFERIDO'), a pasta LOCAL baixada antes (com o nome antigo,
    'CONFERIDO') fica orfa - o caso ja acabou, nao precisa mais dela em
    disco. Compara toda pasta 'DISTRIBUIDO' do Drive (por nome "limpo",
    ver _nome_cliente_limpo) contra as pastas locais existentes: se achar
    uma pasta local do MESMO cliente ainda com 'CONFERIDO' no nome, apaga
    a pasta local inteira.
    """
    log("=" * 70)
    log("PASSO 4b - Verificando clientes ja 'DISTRIBUIDO' no Drive (pasta local pode ser removida)...")

    todas = drive_client.listar_filhos(servico, clientes_folder_id, apenas_pastas=True)
    # Mesma correcao de palavra completa "DISTRIBUIDO" (nao so prefixo "DISTRIBU")
    # aplicada em passo4_baixar_pastas_conferido - ver comentario la pra detalhes
    # da colisao real com "(NAO DISTRIBUIR - desistencia ...)".
    distribuidas_drive = [
        f for f in todas
        if re.search(
            r"\bDISTRIBUIDO\b",
            verificar_minuta._sem_acento(f["name"]).upper(),
        )
    ]

    if not distribuidas_drive:
        log("OK: nenhuma pasta 'DISTRIBUIDO' encontrada no Drive nesta execucao.")
        return

    removidas = 0
    for pasta_drive in distribuidas_drive:
        identidade_drive = _identidade_cliente_para_sincronizar_status(pasta_drive["name"])
        for nome_local in os.listdir(BASE_DIR):
            caminho_local = os.path.join(BASE_DIR, nome_local)
            if not os.path.isdir(caminho_local):
                continue
            if not _pasta_tem_status_conferido(nome_local):
                continue
            identidade_local = _identidade_cliente_para_sincronizar_status(nome_local)
            if identidade_local != identidade_drive:
                continue

            log(
                f"  OK: '{pasta_drive['name']}' ja consta como DISTRIBUIDO no Drive - removendo a pasta local "
                f"desatualizada '{nome_local}' (nao e mais necessaria)."
            )
            # A remocao foi religada em 2026-08-03 com autorizacao do usuario.
            # O filtro acima exige a palavra completa "DISTRIBUIDO"; portanto,
            # nomes como "NAO DISTRIBUIR" nao entram nesta rotina.
            _remover_arvore_local(caminho_local)
            removidas += 1

    if removidas == 0:
        log("OK: nenhuma pasta local desatualizada encontrada para os clientes DISTRIBUIDO do Drive.")


def _localizar_pdf_minuta(pasta_local):
    """
    Acha o PDF da minuta na raiz do cliente pela palavra MINUTA no nome
    (acento/caixa nao importam) - independente de ainda ter ou nao o prefixo
    emoji+CONFERIDO, pois depois da 1a renomeacao ele deixa de ter esse prefixo
    mas ainda precisa ser checado (colchete pode aparecer/ser corrigido depois).
    """
    if not os.path.isdir(pasta_local):
        return None
    candidatos = sorted(
        nome for nome in os.listdir(pasta_local)
        if nome.lower().endswith(".pdf")
        and "MINUTA" in verificar_minuta._sem_acento(nome)
    )
    oficiais = [nome for nome in candidatos if RE_PDF_CONFERIDO_PREFIXO.match(nome)]
    if len(oficiais) > 1:
        raise RuntimeError(
            f"Mais de uma minuta oficial '🔵 CONFERIDO' em '{pasta_local}': {oficiais}"
        )
    if oficiais:
        return oficiais[0]
    return candidatos[0] if candidatos else None


def _remover_minutas_locais_obsoletas(pasta_local, logger=log):
    """Apaga só rascunhos locais quando a minuta oficial azul existe.

    O Google Drive permanece intocado. A minuta oficial também permanece
    com seu nome original; somente as cópias sem o prefixo CONFERIDO são
    removidas da raiz da pasta do cliente.
    """
    if not os.path.isdir(pasta_local):
        return []
    candidatos = sorted(
        nome for nome in os.listdir(pasta_local)
        if nome.lower().endswith(".pdf")
        and "MINUTA" in verificar_minuta._sem_acento(nome)
    )
    oficiais = [nome for nome in candidatos if RE_PDF_CONFERIDO_PREFIXO.match(nome)]
    if not oficiais:
        return []
    if len(oficiais) > 1:
        raise RuntimeError(
            f"Mais de uma minuta oficial '🔵 CONFERIDO' em '{pasta_local}': {oficiais}"
        )
    removidos = []
    for nome in candidatos:
        if nome == oficiais[0]:
            continue
        caminho = os.path.abspath(os.path.join(pasta_local, nome))
        raiz = os.path.abspath(pasta_local)
        if os.path.dirname(caminho) != raiz:
            raise RuntimeError(f"Recusei apagar minuta fora da pasta do cliente: {caminho}")
        os.remove(caminho)
        removidos.append(nome)
        logger(
            f"    OK: rascunho local obsoleto removido: '{nome}'. "
            f"A minuta oficial mantida e '{oficiais[0]}'."
        )
    return removidos


def _nome_cliente_limpo(nome_pasta_cliente):
    """
    Nome "de gente" do cliente pra usar na imagem de pendencias, na
    mini-tabela/Treeview da fila e pra casar o mesmo cliente entre pastas
    com nomes/status diferentes (ver _remover_pasta_local_desatualizada e
    passo4b_limpar_pastas_distribuidas_no_drive). Delega pra
    verificar_minuta.nome_cliente_limpo - implementacao centralizada la
    pra ficar identica em main.py, eproc_peticionar.py e
    orquestrador_eproc.py (ex.: nome usado como iid da linha na Treeview
    da GUI precisa bater exatamente com o nome que orquestrador_eproc usa
    ao marcar o cliente em foco).
    """
    return verificar_minuta.nome_cliente_limpo(nome_pasta_cliente)


def _identidade_cliente_para_sincronizar_status(nome_pasta_cliente):
    """Chave para comparar a pasta CONFERIDO local com DISTRIBUIDO no Drive.

    ``[REG]`` orienta outras regras juridicas do programa, mas nao integra o
    nome da pessoa e pode existir somente de um lado. A remocao fica restrita
    a esta comparacao para preservar o marcador no restante do fluxo.
    """
    texto = re.sub(r"\[\s*REG\s*\]", "", nome_pasta_cliente or "", flags=re.IGNORECASE)
    texto = _nome_cliente_limpo(texto)
    texto = verificar_minuta._sem_acento(texto).upper()
    return re.sub(r"[^A-Z0-9]+", " ", texto).strip()


def _remover_pastas_locais_sem_correspondencia_conferido(conferidas):
    """
    Quando um cliente deixa de estar "🔵 CONFERIDO" no Drive (a bola muda
    de cor, o rotulo muda pra outra coisa que nao seja "DISTRIBUIDO" - a
    pasta simplesmente some da lista 'conferidas'), a pasta LOCAL baixada
    antes NUNCA e revisitada pelo loop de download (que so itera as
    pastas que ESTAO conferidas agora) - fica orfa em disco pra sempre.
    Bug real confirmado ao vivo 2026-08-07 (cliente Gilker Evangelista
    Duarte): a bola mudou de cor no Drive e "CONFERIDO" sumiu do nome,
    mas a pasta local continuou intacta indefinidamente - passo4b so
    cobre a transicao especifica pra "DISTRIBUIDO", nao qualquer outra
    mudanca de status.

    Roda logo apos calcular 'conferidas' (a lista atual de pastas
    "🔵 CONFERIDO" do Drive, ANTES do filtro de pendencia real - cliente
    com pendencia real ainda esta "conferido", so nao baixa ainda, entao
    continua contando como identidade valida aqui). Qualquer pasta LOCAL
    que ainda tenha "CONFERIDO" no proprio nome mas cuja identidade nao
    bata com NENHUMA pasta 'conferidas' atual e removida.

    SEGURANCA identica as demais rotinas de limpeza deste arquivo: nunca
    remove uma pasta que contenha NOME_ARQUIVO_PROTOCOLADO.
    """
    identidades_validas = {
        _identidade_cliente_para_sincronizar_status(pasta["name"]) for pasta in conferidas
    }
    for nome_local in os.listdir(BASE_DIR):
        caminho_local = os.path.join(BASE_DIR, nome_local)
        if not os.path.isdir(caminho_local):
            continue
        if not _pasta_tem_status_conferido(nome_local):
            continue
        if _identidade_cliente_para_sincronizar_status(nome_local) in identidades_validas:
            continue

        if os.path.exists(os.path.join(caminho_local, NOME_ARQUIVO_PROTOCOLADO)):
            log(
                f"  AVISO: pasta local '{nome_local}' nao esta mais '{EMOJI_CONFERIDO_OK} {PREFIXO_CONFERIDO}' "
                f"no Drive, mas tem '{NOME_ARQUIVO_PROTOCOLADO}' - NAO removendo (revisar manualmente)."
            )
            continue

        log(
            f"  OK: '{nome_local}' nao esta mais '{EMOJI_CONFERIDO_OK} {PREFIXO_CONFERIDO}' no Drive "
            "(status mudou) - removendo a pasta local desatualizada."
        )
        _remover_arvore_local(caminho_local)


def _remover_pasta_local_desatualizada(nome_pasta_atual):
    """
    Quando a pendencia de um cliente e resolvida no Drive (ex.: "(FALTA:
    procuracao, hipossuficiencia, sigilo, apoio)" vira "(FALTA: apoio)"
    depois que os documentos sao enviados), o nome da pasta muda - mas a
    pasta local baixada com o nome ANTIGO fica orfa em disco, gerando uma
    duplicata do mesmo cliente (bug relatado pelo usuario em 2026-07-28,
    caso da Mariana Serafim da Costa). Remove qualquer outra pasta local
    cujo nome "limpo" (sem emoji/status - ver _nome_cliente_limpo) bata
    com o da pasta atual, mas cujo nome completo seja diferente - ou seja,
    mesma pessoa, nome de pasta desatualizado.

    SEGURANCA: nunca remove uma pasta antiga que contenha
    NOME_ARQUIVO_PROTOCOLADO - isso indicaria que o cliente ja foi
    processado sob aquele nome antigo, e apagar perderia esse controle.
    """
    nome_limpo_atual = _nome_cliente_limpo(nome_pasta_atual)
    for nome_existente in os.listdir(BASE_DIR):
        if nome_existente == nome_pasta_atual:
            continue
        caminho_existente = os.path.join(BASE_DIR, nome_existente)
        if not os.path.isdir(caminho_existente):
            continue
        if _nome_cliente_limpo(nome_existente) != nome_limpo_atual:
            continue

        if os.path.exists(os.path.join(caminho_existente, NOME_ARQUIVO_PROTOCOLADO)):
            log(
                f"  AVISO: pasta local '{nome_existente}' parece ser uma versao antiga do mesmo cliente "
                f"de '{nome_pasta_atual}', mas tem '{NOME_ARQUIVO_PROTOCOLADO}' - NAO removendo (revisar manualmente)."
            )
            continue

        log(f"  OK: pasta local desatualizada '{nome_existente}' (mesmo cliente de '{nome_pasta_atual}', nome antigo) - removendo.")
        _remover_arvore_local(caminho_existente)


def _extrair_primeiro_parentese(nome):
    """Conteudo do primeiro '(...)' no nome (ex: '(FALTAM DOCS)' -> 'FALTAM DOCS'), ou None."""
    m = RE_PRIMEIRO_PARENTESE.search(nome)
    return m.group(1).strip() if m else None


# Pendencias que NAO bloqueiam o download (regra atualizada em 2026-08-07):
# "apoio" (Documentos de Apoio nao e obrigatorio), "extratos" (aceito
# entrar mesmo faltando, revisao fica pra depois) e "prints" (Prints das
# Plataformas, mesmo tratamento - pode vir junto ou separado de
# apoio/extratos) - sozinhos OU combinados entre si, em qualquer
# ordem/separador. Qualquer outro item (ex.: procuracao, hipossuficiencia,
# sigilo bancario) continua bloqueando.
ITENS_PENDENCIA_PERMITIDOS = {"APOIO", "EXTRATOS", "PRINTS"}


def _tem_pendencia_real(parentese):
    """
    So conta como pendencia real um status "FALTA/FALTAM ..." que mencione
    pelo menos um item FORA de ITENS_PENDENCIA_PERMITIDOS - "FALTA: apoio",
    "FALTA extratos", "FALTA prints" e "FALTA- apoio, extratos, prints"
    (em qualquer ordem/combinacao) NAO contam como pendencia real; "FALTAM
    DOCS", "FALTA: procuracao" etc. continuam contando. Separador depois
    de FALTA/FALTAM (":" no nome original do Drive, "-" no nome local
    depois de drive_client.nome_seguro trocar ":", travessao, virgula,
    espaco) e irrelevante - so as palavras-chave importam.
    """
    normalizado = verificar_minuta._sem_acento(parentese).upper().strip()
    if not normalizado.startswith("FALTA"):
        return False

    sem_rotulo = re.sub(r"^FALTA[M]?[\s:\-–—]*", "", normalizado)
    itens = [item.strip() for item in re.split(r"[,;]", sem_rotulo) if item.strip()]
    if not itens:
        return True

    return any(item not in ITENS_PENDENCIA_PERMITIDOS for item in itens)


def _marcar_inconsistencia(servico, r, motivo):
    """Cria (se ainda nao existir) a pasta 🔴 INCONSISTENCIA CONFERIDO local + Drive."""
    pasta_local = r["local"]
    nome_cliente = os.path.basename(pasta_local)
    log(f"    INCONSISTENCIA: {motivo}")

    pasta_local_inconsistencia = os.path.join(pasta_local, NOME_PASTA_INCONSISTENCIA)
    os.makedirs(pasta_local_inconsistencia, exist_ok=True)
    log(f"    OK: pasta local '{NOME_PASTA_INCONSISTENCIA}' criada em '{pasta_local_inconsistencia}'.")

    itens_drive = drive_client.listar_filhos(servico, r["drive_id"], apenas_pastas=True)
    ja_existe_no_drive = any(i["name"] == NOME_PASTA_INCONSISTENCIA for i in itens_drive)
    if ja_existe_no_drive:
        log(f"    OK: pasta '{NOME_PASTA_INCONSISTENCIA}' ja existe no Drive dentro de '{nome_cliente}' - nao criei outra.")
    else:
        drive_client.criar_pasta(servico, NOME_PASTA_INCONSISTENCIA, r["drive_id"])
        log(f"    OK: pasta '{NOME_PASTA_INCONSISTENCIA}' criada no Drive dentro de '{nome_cliente}'.")


def _remover_pasta_inconsistencia(servico, r):
    """
    Remove a pasta 🔴 INCONSISTENCIA CONFERIDO (local + Drive) quando o PDF
    deixa de ter colchete pendente. So remove se estiver vazia - se alguem ja
    colocou algum arquivo dentro pra revisao, avisa e nao mexe.
    """
    pasta_local = r["local"]
    nome_cliente = os.path.basename(pasta_local)
    pasta_local_inconsistencia = os.path.join(pasta_local, NOME_PASTA_INCONSISTENCIA)

    if os.path.isdir(pasta_local_inconsistencia):
        if os.listdir(pasta_local_inconsistencia):
            log(f"    AVISO: pasta local '{NOME_PASTA_INCONSISTENCIA}' tem arquivo(s) dentro - nao removi.")
        else:
            os.rmdir(pasta_local_inconsistencia)
            log(f"    OK: pasta local '{NOME_PASTA_INCONSISTENCIA}' removida (sem colchete pendente no PDF).")

    itens_drive = drive_client.listar_filhos(servico, r["drive_id"], apenas_pastas=True)
    for pasta in itens_drive:
        if pasta["name"] != NOME_PASTA_INCONSISTENCIA:
            continue
        conteudo = drive_client.listar_filhos(servico, pasta["id"])
        if conteudo:
            log(f"    AVISO: pasta '{NOME_PASTA_INCONSISTENCIA}' no Drive de '{nome_cliente}' tem arquivo(s) - nao removi.")
            continue
        servico.files().update(fileId=pasta["id"], body={"trashed": True}).execute()
        log(f"    OK: pasta '{NOME_PASTA_INCONSISTENCIA}' removida (lixeira) do Drive de '{nome_cliente}'.")


def _montar_estatisticas(total_clientes, nomes_inconsistentes):
    """Monta o texto de estatisticas da execucao (enviado ao Telegram apos a imagem de pendencias)."""
    if total_clientes == 0:
        return 'Nenhum cliente novo com status "🔵 CONFERIDO" localizado no Google Drive.'

    linha1 = f'{total_clientes} cliente(s) novo(s) com minutas com status "🔵 CONFERIDO" localizado(s)'

    if nomes_inconsistentes:
        if len(nomes_inconsistentes) == 1:
            nomes_texto = nomes_inconsistentes[0]
        else:
            nomes_texto = ", ".join(nomes_inconsistentes[:-1]) + " e " + nomes_inconsistentes[-1]
        linha2 = (
            f'Destes {total_clientes} cliente(s), {len(nomes_inconsistentes)} minuta(s) ainda com '
            f'"🔴 INCONSISTENCIA" registrada(s) ({nomes_texto})'
        )
    else:
        linha2 = "Nenhuma INCONSISTENCIA encontrada."

    return "\n".join([linha1, linha2])


def _montar_mensagem_atencao_manual(precisam_atencao):
    """
    Lista numerada dos clientes da fila eproc que NAO terminaram de
    protocolar automaticamente (timeout de login, erro em alguma etapa, ou
    documento com pendencia) - ver orquestrador_eproc.processar_fila_eproc.
    """
    return "\n".join(
        f'{idx}. cliente <b>{p["nome"]}</b> - {p["tj_sigla"]} - PRECISA DE ATENCAO MANUAL ({p["motivo"]}) ⚠️'
        for idx, p in enumerate(precisam_atencao, 1)
    )


def _montar_mensagem_pendencias_vermelhas(inconsistencias_pdf):
    """Monta no Telegram a mesma lista de pendencias vermelhas da GUI."""
    linhas = ["🔴 CLIENTES COM PENDÊNCIAS"]
    for idx, item in enumerate(inconsistencias_pdf, 1):
        pagina = item.get("pagina") or "-"
        nome = item.get("nome") or "Cliente não identificado"
        linhas.append(f"{idx}. [CONFERIR] - pág. {pagina} - {nome}")
    return "\n".join(linhas)


def passo6_vetting_e_coleta_dados(servico, clientes, catalogo_tj):
    """
    Primeira passada por todos os clientes baixados: detecta inconsistencia
    (colchete pendente no PDF, pendencia real no nome da pasta, ou minuta
    so em 'Pasta de Seguranca' com sinais de IA/revisao) e, pros clientes
    SEM inconsistencia, coleta os dados completos da minuta (valor da
    causa, UF, CPF do autor, CNPJs dos reus, arquivos pra upload) via
    eproc_peticionar.coletar_dados_cliente - esses dados alimentam tanto a
    fila eproc quanto a fila dos demais sistemas (ver montar_filas).

    Retorna (clientes_prontos, inconsistencias_pdf, registro_aptidao):
    - clientes_prontos: lista de dict {"cliente": ..., "dados": ...}
      pros clientes aptos a entrar nas filas de processamento.
    - inconsistencias_pdf: lista de dict {"nome": ..., "pagina": ...}
      SO com o gatilho especifico de colchete pendente no PDF (unico
      tipo de inconsistencia que tem numero de pagina) - usada pra
      exibir essas linhas em destaque na Treeview da GUI (ver
      ao_montar_fila em main()).
    - registro_aptidao: um item por cliente avaliado aqui (ver
      _log_aptidao) - combinado com o de passo4_baixar_pastas_conferido
      pra montar o resumo APTO/INAPTO exibido antes da listView (main()).
    """
    log("=" * 70)
    log("PASSO 6 - Verificando inconsistencias e coletando dados da minuta de cada cliente...")

    pendencias = []
    nomes_inconsistentes = []
    clientes_prontos = []
    registro_aptidao = []
    inconsistencias_pdf = []

    for cliente in clientes:
        pasta_local = cliente["local"]
        nome_cliente = os.path.basename(pasta_local)
        nome_limpo = _nome_cliente_limpo(nome_cliente)
        log(f"  Cliente: '{nome_cliente}'")

        _remover_minutas_locais_obsoletas(pasta_local, log)

        pdf_conferido = _localizar_pdf_minuta(pasta_local)

        if pdf_conferido:
            match_prefixo = RE_PDF_CONFERIDO_PREFIXO.match(pdf_conferido)
            if match_prefixo:
                sem_extensao = os.path.splitext(pdf_conferido)[0]
                restante = RE_PDF_CONFERIDO_PREFIXO.sub("", sem_extensao, count=1).strip()
                log(
                    f"    OK: minuta oficial '{pdf_conferido}' selecionada "
                    f"(nome de upload: '{restante}.pdf'; original local preservado)."
                )
            else:
                log(
                    f"    AVISO: minuta sem o marcador oficial encontrada: '{pdf_conferido}'. "
                    "Ela so sera usada porque nao existe uma '🔵 CONFERIDO' nesta pasta."
                )

            caminho_pdf = os.path.join(pasta_local, pdf_conferido)
            marcacao = verificar_pdf.localizar_marcacao_pendente(caminho_pdf)

            if marcacao["encontrado"]:
                _marcar_inconsistencia(
                    servico, cliente,
                    f"'{pdf_conferido}' ainda tem colchete '[{marcacao['conteudo']}]' "
                    f"na pagina {marcacao['pagina']} - documento incompleto.",
                )
                nomes_inconsistentes.append(nome_limpo)
                pendencias.append({
                    "nome": nome_limpo,
                    "descricao": f"possui pendências [{marcacao['conteudo']}] (pág. {marcacao['pagina']})",
                })
                # Tenta extrair valor/UF/site mesmo com o colchete pendente -
                # so pra exibir na Treeview da GUI (nunca entra em
                # clientes_prontos/fila de processamento). E "best effort":
                # se o colchete pendente for justamente no valor da causa ou
                # no endereco, a extracao falha e essas colunas ficam "-"
                # mesmo assim (nao ha como inventar o dado).
                valor_exibicao, uf_exibicao, site_exibicao = "-", "-", "-"
                try:
                    dados_exibicao = eproc_peticionar.coletar_dados_cliente(pasta_local)
                    valor_exibicao = f"R$ {dados_exibicao['valor_causa']}"
                    uf_exibicao = dados_exibicao["uf"] or "-"
                    tj_exibicao = catalogo_tj.get(dados_exibicao["uf"]) if dados_exibicao["uf"] and catalogo_tj else None
                    if tj_exibicao:
                        site_exibicao = _rotulo_site(tj_exibicao.get("sistema", ""), dados_exibicao["uf"])
                except Exception:
                    pass
                inconsistencias_pdf.append({
                    "nome": nome_limpo,
                    "pagina": marcacao["pagina"],
                    "valor": valor_exibicao,
                    "uf": uf_exibicao,
                    "site": site_exibicao,
                })
                registro_aptidao.append(
                    _log_aptidao(nome_limpo, False, f"pendências [{marcacao['conteudo']}] pág. {marcacao['pagina']}")
                )
                continue

            # Sem colchete pendente: se uma pasta INCONSISTENCIA CONFERIDO tivesse
            # ficado de uma execucao anterior (documento foi corrigido depois), remove.
            _remover_pasta_inconsistencia(servico, cliente)

            # Mesmo sem colchete, o nome da pasta pode ja trazer um status conhecido
            # pelo escritorio (ex: "(FALTA: extratos)") - se for uma pendencia real
            # (qualquer coisa alem de "apoio", que nao e documento obrigatorio),
            # trata como a mesma inconsistencia dos outros gatilhos (colchete/IA):
            # NAO entra na fila de processamento. Bug corrigido em 2026-07-27: antes
            # esse aviso so entrava na imagem de pendencias do Telegram, mas o codigo
            # seguia mesmo faltando documento obrigatorio (ex: extratos).
            parentese = _extrair_primeiro_parentese(nome_cliente)
            if parentese and _tem_pendencia_real(parentese):
                _marcar_inconsistencia(
                    servico, cliente,
                    f"pasta do cliente indica pendencia de documentos: '({parentese})'.",
                )
                nomes_inconsistentes.append(nome_limpo)
                pendencias.append({"nome": nome_limpo, "descricao": f"faltam documentos ({parentese})"})
                registro_aptidao.append(_log_aptidao(nome_limpo, False, f"faltam documentos ({parentese})"))
                continue

            try:
                dados = eproc_peticionar.coletar_dados_cliente(pasta_local)
            except Exception as e:
                log(f"    AVISO: nao consegui coletar os dados completos da minuta de '{nome_cliente}': {e}")
                nomes_inconsistentes.append(nome_limpo)
                pendencias.append({"nome": nome_limpo, "descricao": f"falha ao extrair dados da minuta ({e})"})
                registro_aptidao.append(_log_aptidao(nome_limpo, False, "falha ao extrair dados da minuta"))
                continue

            log(f"    OK: dados coletados - UF={dados['uf']}, valor=R$ {dados['valor_causa']}")
            clientes_prontos.append({"cliente": cliente, "dados": dados})
            registro_aptidao.append(_log_aptidao(nome_limpo, True))
            continue

        # Pedido explicito do usuario 2026-08-08: nao verifica mais a
        # 'Pasta de Seguranca' como fallback pra achar a minuta em DOCX -
        # ter o PDF oficial '🔵 CONFERIDO ... MINUTA' na RAIZ do cliente e
        # o UNICO requisito. Sem ele, o cliente so e pulado (nao entra na
        # fila, sem marcar inconsistencia) ate a minuta ser promovida pra
        # PDF na raiz.
        log(f"    AVISO: nenhum PDF de minuta na raiz de '{nome_cliente}' - pulando ate a minuta ser promovida pra PDF.")
        registro_aptidao.append(_log_aptidao(nome_limpo, False, "minuta ainda nao promovida a PDF na raiz"))
        continue

    # Sempre exclui a imagem antiga antes de decidir - nunca deixa um arquivo de
    # execucao anterior parado no disco, pra nao correr risco de reenviar (ou
    # alguem abrir por engano) uma imagem de pendencias desatualizada.
    if os.path.exists(CAMINHO_IMAGEM_PENDENCIAS):
        os.remove(CAMINHO_IMAGEM_PENDENCIAS)

    if pendencias:
        gerar_imagem_pendencias.gerar_imagem(pendencias, CAMINHO_IMAGEM_PENDENCIAS)
        log("=" * 70)
        log(f"OK: imagem com {len(pendencias)} pendencia(s) salva em '{CAMINHO_IMAGEM_PENDENCIAS}'.")
    else:
        log("=" * 70)
        log("OK: nenhuma pendencia encontrada nesta execucao - imagem nao gerada.")

    texto_estatisticas = _montar_estatisticas(len(clientes), nomes_inconsistentes)
    log("=" * 70)
    log(f"ESTATISTICAS:\n{texto_estatisticas}")

    return clientes_prontos, inconsistencias_pdf, registro_aptidao


# Nome curto pra coluna "Site" da mini-tabela (ver exibir_tabela_fila) por
# valor (minusculo) do campo "sistema" do tj_catalog.json - qualquer sistema
# nao mapeado aqui cai no fallback (1a palavra do texto do catalogo).
_SISTEMA_CURTO = {
    "eproc": "Eproc",
    "e-saj": "Esaj",
    "pje": "PJe",
}


def _rotulo_site(sistema, uf):
    """Rotulo curto pra coluna 'Site', ex.: 'Eproc.tjsc', 'Esaj.tjsp', 'PJe.tjba'."""
    chave = (sistema or "").strip().lower()
    curto = _SISTEMA_CURTO.get(chave)
    if not curto:
        curto = (sistema or "TJ").split()[0].split("(")[0].strip() or "TJ"
    return f"{curto}.tj{(uf or '??').lower()}"


def _valor_causa_para_float(valor_causa_str):
    """Converte '1.650.000,00' (formato BR) pra float, pra ordenar a fila por valor. 0.0 se nao conseguir."""
    if not valor_causa_str:
        return 0.0
    try:
        return float(valor_causa_str.replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def montar_filas(clientes_prontos, catalogo_tj):
    """
    Separa clientes_prontos em duas filas ordenadas por valor da causa
    (maior -> menor): fila_eproc (TJ cujo catalogo diz sistema == 'eproc')
    e fila_outros (qualquer outro sistema: e-SAJ, PJe, PJD/Projudi, Portal
    do Advogado etc.). Cliente sem TJ catalogado (ou sem URL de login)
    fica de fora das duas filas - so um aviso no log.
    """
    fila_eproc = []
    fila_outros = []

    for item in clientes_prontos:
        dados = item["dados"]
        uf = dados["uf"]
        nome_limpo = _nome_cliente_limpo(os.path.basename(dados["pasta_cliente"]))
        tj = catalogo_tj.get(uf) if uf and catalogo_tj else None

        if not tj or not tj.get("url_login_advogado"):
            log(f"  AVISO: sem URL de TJ cadastrada para UF={uf} ('{nome_limpo}') - fica de fora das filas.")
            continue

        sistema = tj.get("sistema", "")
        entrada = {
            "cliente": item["cliente"],
            "dados": dados,
            "uf": uf,
            "sistema": sistema.strip().lower(),
            "url": tj["url_login_advogado"],
            "site_label": _rotulo_site(sistema, uf),
            "valor_num": _valor_causa_para_float(dados["valor_causa"]),
            # Sistema/URL alternativo (PJe/Projudi/e-SAJ) cadastrado no
            # catalogo pra essa UF - usado pelo orquestrador_eproc quando o
            # preenchimento automatico do eProc falha (pergunta ao usuario
            # via MessageBox antes de abrir). None se nao houver fallback
            # catalogado (ex.: TJSC ainda nao tem um cadastrado).
            "fallback_sistema": tj.get("sistema_fallback"),
            "fallback_url": tj.get("url_login_fallback"),
        }

        if sistema.strip().lower() == "eproc":
            fila_eproc.append(entrada)
        else:
            fila_outros.append(entrada)

    fila_eproc.sort(key=lambda e: e["valor_num"], reverse=True)
    fila_outros.sort(key=lambda e: e["valor_num"], reverse=True)
    return fila_eproc, fila_outros


def _categoria_sistema_entrada(entrada):
    """'eproc' e um caso especial (montar_filas ja separa esse balde por igualdade exata) - os demais usam configuracoes.categoria_sistema (pje/e-saj/projudi/outros)."""
    return "eproc" if entrada["sistema"] == "eproc" else configuracoes.categoria_sistema(entrada["sistema"])


def ordem_final_fila(fila_eproc, fila_outros, config):
    """
    Decide a ordem final (lista unica, achatada) de processamento entre
    eProc/PJe/e-SAJ/Projudi/outros, conforme a config salva na tela de
    Configuracoes (ver configuracoes.carregar_configuracoes/
    'ordem_sistemas'/'ordem_sistemas_ativa'). Usada tanto pra disparar o
    processamento de verdade (ver _agrupar_em_blocos_por_sistema/main())
    quanto pra exibir a fila na mesma ordem (Treeview/log) - as duas coisas
    SEMPRE usam esta mesma funcao, pra nunca a tela mostrar uma ordem
    diferente da que realmente vai rodar.

    Se 'ordem_sistemas_ativa' (padrao): cada sistema roda a fila INTEIRA
    dele de uma vez (ja ordenada por valor decrescente), na ordem escolhida
    na tela. "outros" (sistemas sem tratamento especifico, tipo Portal do
    Advogado) nunca e uma opcao selecionavel - encaixado sempre bem antes
    do eProc (mesmo lugar em que essa fila combinada rodava antes desta
    tela existir), ou no fim se por algum motivo "eproc" nao estiver na
    lista configurada.

    Se NAO ("Nenhuma" na tela): ignora qualquer nocao de sistema/site pra
    ordenar - combina TODOS os clientes (eproc + outros) numa unica lista
    só por valor da causa decrescente.
    """
    todos = fila_eproc + fila_outros

    if not config.get("ordem_sistemas_ativa", True):
        return sorted(todos, key=lambda e: e["valor_num"], reverse=True)

    ordem = list(config.get("ordem_sistemas") or configuracoes.ORDEM_SISTEMAS_PADRAO)
    if "eproc" in ordem:
        idx = ordem.index("eproc")
        ordem = ordem[:idx] + ["outros"] + ordem[idx:]
    else:
        ordem = ordem + ["outros"]

    resultado = []
    for categoria in ordem:
        sub = [e for e in todos if _categoria_sistema_entrada(e) == categoria]
        sub.sort(key=lambda e: e["valor_num"], reverse=True)
        resultado.extend(sub)
    return resultado


def _agrupar_em_blocos_por_sistema(fila_ordenada):
    """
    Particiona uma fila ja na ordem final de execucao (ver
    ordem_final_fila) em blocos CONTIGUOS do mesmo 'categoria de sistema'
    (eproc/pje/e-saj/projudi/outros) - cada bloco e despachado de uma vez
    pra processar_fila_eproc ou abrir_outros_tribunais (ver main()), sem
    mudar em NADA a logica interna dessas 2 funcoes (que continuam
    exatamente como sao hoje - so a ORDEM/particionamento de quem chama
    muda aqui). No modo "ordenado" cada categoria ja fica naturalmente
    contigua (um bloco por categoria); no modo "Nenhuma" (so por valor),
    categorias podem se intercalar - nesse caso vira mais de um bloco da
    mesma categoria, cada um despachado na hora certa pra preservar a
    ordem por valor o mais fielmente possivel.
    """
    blocos = []
    for entrada in fila_ordenada:
        categoria = _categoria_sistema_entrada(entrada)
        if blocos and blocos[-1][0] == categoria:
            blocos[-1][1].append(entrada)
        else:
            blocos.append((categoria, [entrada]))
    return blocos


def exibir_tabela_fila(fila_ordenada, registro_aptidao_total=None, inconsistencias_pdf=None):
    """
    Mostra no log/Memo a mini-tabela de processamento, na ordem final real de
    execucao (ver ordem_final_fila) - linhas APTAS (fila_ordenada) em verde,
    seguidas das INAPTAS (registro_aptidao_total com apto=False) em vermelho,
    fonte grande nas duas (ver tags "APTO"/"INAPTO" em
    AutomacaoPeticoesGoogleDrive.py) - pedido explicito do usuario 2026-08-17
    pra bater o olho na fila inteira (quem entra e quem fica de fora) direto
    nesta tabela, nao so no resumo em texto solto acima dela (ver main()).
    Linha INAPTA usa "-" nas colunas Valor/Estado/Site quando o dado nao foi
    coletado (so o gatilho de colchete pendente no PDF, em
    inconsistencias_pdf, tem essas colunas com valor "best effort").
    """
    total_inaptos = len([r for r in (registro_aptidao_total or []) if not r["apto"]])
    log("=" * 70)
    log(
        f"FILA DE PROCESSAMENTO - {len(fila_ordenada)} apto(s), {total_inaptos} inapto(s), "
        "na ordem configurada em Configuracoes:"
    )
    log(f"{'Cliente':<32}{'Valor Causa':>16}   {'Estado':^7} {'Site':<14}")
    log("-" * 78)
    for entrada in fila_ordenada:
        nome = _nome_cliente_limpo(os.path.basename(entrada["dados"]["pasta_cliente"]))
        valor_fmt = f"R$ {entrada['dados']['valor_causa']}"
        log(f"{nome:<32}{valor_fmt:>16}   {entrada['uf']:^7} {entrada['site_label']:<14}", "APTO")

    if registro_aptidao_total:
        dados_inconsistencia = {item["nome"]: item for item in (inconsistencias_pdf or [])}
        for item in registro_aptidao_total:
            if item["apto"]:
                continue
            extra = dados_inconsistencia.get(item["nome"])
            valor_fmt = extra["valor"] if extra else "-"
            uf = extra["uf"] if extra else "-"
            site = extra["site"] if extra else "-"
            log(f"{item['nome']:<32}{valor_fmt:>16}   {uf:^7} {site:<14}", "INAPTO")
    log("-" * 78)


def main():
    # eproc_peticionar.py (e, por tabela, whatsapp_client.py - ver
    # notificar_protocolo_via_whatsapp) tem seu proprio "log(msg)" modulo a
    # modulo, usado internamente em toda etapa (preencher_etapa1..5,
    # clicar_finalizar etc.) - por padrao so faz print() no console.
    # Redireciona pro mesmo "log" deste modulo (que a GUI substitui por
    # self.log via 'pipeline.log = self.log' antes de chamar main()), pra
    # TODAS as mensagens de eproc_peticionar tambem aparecerem no Memo,
    # nao so no console.
    eproc_peticionar.log = log
    # Mesma logica pro hook de retomada manual (ver
    # eproc_peticionar.aguardar_retomada_manual) - a GUI substitui
    # 'aguardar_retomada_manual' (nome deste modulo) antes de chamar
    # main(), igual ja faz com 'log'. 'perguntar_fallback' e passado
    # direto como parametro pra orquestrador_eproc.processar_fila_eproc
    # (nao precisa ser propagado pro eproc_peticionar.py).
    eproc_peticionar.aguardar_retomada_manual = aguardar_retomada_manual

    log("#" * 70)
    log("INICIANDO AUTOMACAO - PARTE 1 (Google Drive)")
    log("#" * 70)

    servico = passo1_autenticar()
    passo2_baixar_pipeline_pdf(servico)
    clientes_folder_id = passo3_localizar_pasta_clientes(servico)
    clientes, registro_aptidao_passo4 = passo4_baixar_pastas_conferido(servico, clientes_folder_id)
    passo4b_limpar_pastas_distribuidas_no_drive(servico, clientes_folder_id)

    catalogo_tj = carregar_catalogo_tj()
    if not catalogo_tj:
        log("AVISO: tj_catalog.json vazio ou nao encontrado - filas de processamento ficarao vazias.")

    clientes_prontos, inconsistencias_pdf, registro_aptidao_passo6 = passo6_vetting_e_coleta_dados(
        servico, clientes, catalogo_tj
    )
    fila_eproc, fila_outros = montar_filas(clientes_prontos, catalogo_tj)

    # Ordem de execucao entre eProc/PJe/e-SAJ/Projudi (ou "Nenhuma" - so por
    # valor da causa) vem da tela de Configuracoes da GUI - ver
    # configuracoes.py/ordem_final_fila. A MESMA ordem e usada tanto pra
    # exibir a fila (log/Treeview) quanto pra disparar o processamento de
    # verdade logo abaixo, pra nunca a tela mostrar uma ordem diferente da
    # que realmente vai rodar.
    config = configuracoes.carregar_configuracoes()
    fila_ordenada = ordem_final_fila(fila_eproc, fila_outros, config)

    # Resumo final APTO/INAPTO (ver _log_aptidao) - reloga, um abaixo do
    # outro, TODOS os candidatos ja avaliados em passo4/passo6 (verde/
    # vermelho, fonte maior no Memo da GUI), logo ANTES da listView/
    # Treeview aparecer (exibir_tabela_fila/ao_montar_fila abaixo) - pedido
    # explicito do usuario 2026-08-17, pra bater o olho no log e ja saber
    # quem vai entrar na fila antes mesmo da tabela renderizar.
    registro_aptidao_total = registro_aptidao_passo4 + registro_aptidao_passo6
    if registro_aptidao_total:
        log("=" * 70)
        log("RESUMO - candidatos APTOS/INAPTOS a entrar na fila:")
        for item in registro_aptidao_total:
            _log_aptidao(item["nome"], item["apto"], item["motivo"])

    _notificar_inaptos_via_whatsapp(registro_aptidao_total, config)

    exibir_tabela_fila(fila_ordenada, registro_aptidao_total, inconsistencias_pdf)

    if ao_montar_fila:
        # Inconsistencias primeiro (nao entram na fila de processamento, so
        # de exibicao - ver popular_fila_clientes na GUI, que pinta essas
        # linhas de vermelho e comeca o destaque amarelo no 1o cliente valido).
        linhas_inconsistencia = [
            {
                "nome": f"[CONFERIR] - pág. {item['pagina']} - {item['nome']}",
                "valor": item["valor"],
                "uf": item["uf"],
                "site": item["site"],
                "tipo": "inconsistencia",
            }
            for item in inconsistencias_pdf
        ]
        linhas_validas = [
            {
                "nome": _nome_cliente_limpo(os.path.basename(e["dados"]["pasta_cliente"])),
                "valor": f"R$ {e['dados']['valor_causa']}",
                "uf": e["uf"],
                "site": e["site_label"],
                "tipo": "valido",
            }
            for e in fila_ordenada
        ]
        ao_montar_fila(linhas_inconsistencia + linhas_validas)

    driver_holder = {"driver": None}
    # Despacha cada bloco contiguo da fila ordenada pra
    # processar_fila_eproc (bloco 'eproc') ou abrir_outros_tribunais
    # (qualquer outro bloco - essa funcao ja dispatcha por
    # entrada["sistema"] internamente pra pje/e-saj, e cai no fluxo
    # generico/manual pra projudi e qualquer sistema nao treinado) - NENHUMA
    # das 2 funcoes muda de comportamento, so a ORDEM/particionamento de
    # quem chama.
    falhas_eproc = []
    interrompido = False
    for categoria, sub_fila in _agrupar_em_blocos_por_sistema(fila_ordenada):
        if categoria == "eproc":
            falhas, interrompido = orquestrador_eproc.processar_fila_eproc(
                sub_fila, driver_holder, log, perguntar_fallback, ao_focar_cliente, ao_concluir_cliente
            )
            falhas_eproc.extend(falhas)
        else:
            interrompido = orquestrador_eproc.abrir_outros_tribunais(
                sub_fila, driver_holder, log, perguntar_fallback, ao_focar_cliente, ao_concluir_cliente
            )
        if interrompido:
            log("=" * 70)
            log("Processamento interrompido pelo usuario ('Sair') - pulando os demais blocos da fila.", "ERROR")
            break

    if falhas_eproc:
        texto_atencao = _montar_mensagem_atencao_manual(falhas_eproc)
        log("=" * 70)
        log(f"PRECISAM DE ATENCAO MANUAL:\n{texto_atencao}")

    # Envia somente as linhas vermelhas da fila, uma unica vez e apenas
    # quando a fila chegou ao fim normalmente. Isso inclui o caso em que o
    # ultimo cliente foi encerrado pelo botao "Proximo Cliente". "Sair" e
    # uma interrupcao, nao o encerramento normal da fila, e nao dispara.
    if not interrompido and inconsistencias_pdf:
        texto_pendencias = _montar_mensagem_pendencias_vermelhas(inconsistencias_pdf)
        log("=" * 70)
        log("Enviando ao Telegram os clientes com pendencias (linhas vermelhas da fila)...")
        telegram_alertas.enviar_alerta(
            texto_pendencias,
            log=log,
            ignorar_toggle=True,
        )
    elif not interrompido:
        log("OK: fila finalizada sem clientes vermelhos - nenhum Telegram de pendencias enviado.")

    log("#" * 70)
    log("PROCESSO CONCLUIDO.")
    log("#" * 70)


if __name__ == "__main__":
    main()
