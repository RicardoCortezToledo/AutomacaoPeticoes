"""
Cliente de autenticacao e operacoes no Google Drive (OAuth Desktop),
usado para sincronizar as pastas "CONFERIDO..." dos clientes e baixar
o PDF "Pipeline Ludopatia.pdf" da pasta Torres & Viana.
"""
import io
import json
import os
import re
from datetime import datetime, timezone

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow, WSGITimeoutError
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

# Escopo completo (leitura + escrita): alem de baixar as pastas dos clientes,
# o passo de deteccao de inconsistencia precisa criar a subpasta
# "🔴 INCONSISTENCIA CONFERIDO" dentro da pasta do cliente no Drive.
SCOPES = ["https://www.googleapis.com/auth/drive"]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_DIR = os.path.join(BASE_DIR, "credentials")
CLIENT_SECRET_FILE = os.path.join(CREDENTIALS_DIR, "client_secret.json")
TOKEN_FILE = os.path.join(CREDENTIALS_DIR, "token.json")

# ID da pasta raiz "Ludopatia" no Drive, extraido da URL fornecida:
# https://drive.google.com/drive/u/2/folders/1RLW6l6JQy3XMgG52kPs9NC1yvyByJHns
ROOT_FOLDER_ID = "1RLW6l6JQy3XMgG52kPs9NC1yvyByJHns"

FOLDER_MIME = "application/vnd.google-apps.folder"

# Caracteres proibidos em nomes de arquivo/pasta no Windows (nomes do Drive
# trazem ":" e outros simbolos livremente, ex: "...FALTA gov.br: procuracao...").
RE_CARACTERES_INVALIDOS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Limite pratico de caminho no Windows sem o prefixo estendido "\\?\".
LIMITE_CAMINHO_WINDOWS = 240


def nome_seguro(nome):
    """Troca caracteres invalidos no Windows por '-' e tira espacos/pontos no final."""
    limpo = RE_CARACTERES_INVALIDOS.sub("-", nome)
    return limpo.rstrip(" .") or limpo


def _caminho_longo(caminho):
    """Prefixa com '\\\\?\\' para destravar o limite de 260 caracteres do Windows."""
    if os.name == "nt" and not caminho.startswith("\\\\?\\"):
        absoluto = os.path.abspath(caminho)
        if len(absoluto) >= LIMITE_CAMINHO_WINDOWS:
            return "\\\\?\\" + absoluto
    return caminho


def _rodar_flow_interativo(flow, tentativas=3):
    """
    Roda flow.run_local_server(port=0) com algumas retentativas. Visto ao
    vivo em 2026-07-31: mesmo com timeout_seconds=None (sem limite de
    tempo - o advogado pode demorar o quanto quiser na tela de
    consentimento), o servidor WSGI local as vezes recebe uma conexao
    espuria (ex.: alguma sonda de porta/antivirus/prefetch do navegador)
    que "consome" o unico handle_request() esperado sem nunca preencher
    wsgi_app.last_request_uri, e a biblioteca converte isso num
    WSGITimeoutError mesmo o usuario tendo clicado 'Continuar' normalmente
    na tela do Google. Cada retentativa abre uma NOVA aba/janela do
    navegador - avisa no console pra nao confundir o usuario.
    """
    for tentativa in range(1, tentativas + 1):
        try:
            return flow.run_local_server(port=0)
        except WSGITimeoutError:
            if tentativa == tentativas:
                raise
            print(
                f"  AVISO: o login (aba do navegador) nao completou na tentativa {tentativa}/{tentativas} "
                "(conexao espuria no servidor local, nao foi erro seu) - abrindo o login de novo..."
            )


def obter_credenciais():
    creds = None
    if os.path.exists(TOKEN_FILE):
        # Le o JSON bruto em vez de usar from_authorized_user_file(TOKEN_FILE, SCOPES):
        # esse metodo ignora o campo "scopes" salvo no arquivo e usa o SCOPES passado
        # como parametro, entao um simples "issubset" contra creds.scopes nunca pega
        # um token salvo com escopo antigo (drive.readonly). O refresh_token e vinculado
        # ao escopo com que foi consentido - pedir refresh com escopo maior da
        # 'invalid_scope: Bad Request'; a unica saida e forcar um novo consentimento.
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            info_salva = json.load(f)
        escopos_salvos = set(info_salva.get("scopes", []))
        if set(SCOPES).issubset(escopos_salvos):
            creds = Credentials.from_authorized_user_info(info_salva, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError:
                # Token revogado/expirado de vez (ex.: consentimento removido na
                # conta Google, ou app em modo "Testing" no Cloud Console cujo
                # refresh_token expira sozinho em 7 dias) - o refresh_token salvo
                # nao serve mais pra nada. Cair pro fluxo interativo abaixo em vez
                # de deixar a excecao subir e derrubar o pipeline inteiro.
                creds = None

        if not creds or not creds.valid:
            if not os.path.exists(CLIENT_SECRET_FILE):
                raise FileNotFoundError(
                    f"Nao encontrei {CLIENT_SECRET_FILE}. "
                    "Baixe o client_secret.json no Google Cloud Console e salve nesse caminho."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_FILE, SCOPES)
            creds = _rodar_flow_interativo(flow)

        os.makedirs(CREDENTIALS_DIR, exist_ok=True)
        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(creds.to_json())

    return creds


def obter_servico():
    creds = obter_credenciais()
    return build("drive", "v3", credentials=creds)


def listar_filhos(servico, folder_id, apenas_pastas=False, nome_contem=None):
    """Lista os itens (arquivos/pastas) diretamente dentro de uma pasta."""
    query = f"'{folder_id}' in parents and trashed = false"
    if apenas_pastas:
        query += f" and mimeType = '{FOLDER_MIME}'"
    if nome_contem:
        query += f" and name contains '{nome_contem}'"

    itens = []
    page_token = None
    while True:
        resp = (
            servico.files()
            .list(
                q=query,
                spaces="drive",
                fields="nextPageToken, files(id, name, mimeType, modifiedTime, size)",
                pageToken=page_token,
            )
            .execute()
        )
        itens.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return itens


def encontrar_subpasta_por_nome(servico, folder_id, nome_exato):
    """Busca uma subpasta filha com nome exatamente igual (ex: 'Clientes')."""
    itens = listar_filhos(servico, folder_id, apenas_pastas=True)
    for item in itens:
        if item["name"].strip().lower() == nome_exato.strip().lower():
            return item
    return None


def _epoch_modified_time(modified_time_str):
    """Converte o 'modifiedTime' RFC3339 do Drive (ex: '2026-08-06T22:27:14.123Z') pra epoch (float)."""
    return datetime.fromisoformat(modified_time_str.replace("Z", "+00:00")).timestamp()


def baixar_arquivo(servico, file_id, destino_local, modified_time=None):
    """
    Baixa um arquivo binario (docx, pdf, jpg, etc) do Drive para o caminho
    local. Se 'modified_time' (o 'modifiedTime' RFC3339 do Drive) for
    passado, grava essa data como mtime do arquivo local (os.utime) - e o
    que permite baixar_arquivo_se_necessario comparar depois "Drive mudou
    desde que eu baixei?" sem precisar de um manifesto separado.
    """
    request = servico.files().get_media(fileId=file_id)
    caminho = _caminho_longo(destino_local)
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with io.FileIO(caminho, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
    if modified_time:
        epoch = _epoch_modified_time(modified_time)
        os.utime(caminho, (epoch, epoch))
    return destino_local


def baixar_arquivo_se_necessario(servico, item, destino_local, log=print, sufixo_log=""):
    """
    Baixa 'item' (dict do Drive - precisa ter pelo menos id/name/modifiedTime)
    pra 'destino_local', A NAO SER que ja exista localmente com mtime >=
    'modifiedTime' do Drive - nesse caso pula o download (pedido do usuario
    2026-07-31, refinado 2026-08-07 pra comparar DATA em vez de tamanho:
    tamanho em bytes nao pega edicao que mantem o mesmo numero de
    caracteres). USAR SEMPRE este helper em vez de chamar baixar_arquivo()
    direto pra qualquer download individual - baixar_arquivo() sozinho nao
    tem esse cache/verificacao.

    A comparacao so funciona porque baixar_arquivo() grava o 'modifiedTime'
    do Drive como mtime do arquivo local (os.utime) no momento do download -
    sem isso, o mtime local seria so "quando eu baixei", sem relacao com a
    data de edicao no Drive. 'modifiedTime' ausente no item (raro nesse
    projeto, que so lida com PDF/DOCX reais) sempre baixa de novo, por
    seguranca.

    'sufixo_log': texto extra pro log quando o arquivo E baixado (ex.:
    "(unico item baixado de 'Pasta de Seguranca')") - ignorado quando o
    download e pulado (usa sempre a mesma mensagem generica de 'pulando').
    """
    modified_time = item.get("modifiedTime")
    caminho_longo = _caminho_longo(destino_local)
    if modified_time and os.path.exists(caminho_longo):
        if os.path.getmtime(caminho_longo) >= _epoch_modified_time(modified_time):
            log(f"   [ARQUIVO] {item['name']} - ja existe localmente atualizado, pulando download.")
            return destino_local

    log(f"   [ARQUIVO] {item['name']}{sufixo_log}")
    return baixar_arquivo(servico, item["id"], destino_local, modified_time=modified_time)


def baixar_pasta_recursiva(servico, folder_id, destino_local, log=print):
    """
    Baixa recursivamente todo o conteudo de uma pasta do Drive para uma
    pasta local - ver baixar_arquivo_se_necessario pra a logica de pular
    arquivos ja baixados e atualizados (compara data de modificacao).
    """
    os.makedirs(_caminho_longo(destino_local), exist_ok=True)
    itens = listar_filhos(servico, folder_id)

    for item in itens:
        nome_local = nome_seguro(item["name"])
        if nome_local != item["name"]:
            log(f"   AVISO: nome com caractere invalido no Windows, salvando como '{nome_local}'")
        caminho_item = os.path.join(destino_local, nome_local)
        if item["mimeType"] == FOLDER_MIME:
            log(f"   [PASTA] {item['name']}")
            baixar_pasta_recursiva(servico, item["id"], caminho_item, log=log)
            continue

        baixar_arquivo_se_necessario(servico, item, caminho_item, log=log)

    return destino_local


def criar_pasta(servico, nome, pasta_pai_id):
    """Cria uma subpasta nova dentro de 'pasta_pai_id' e retorna o dict {id, name} criado."""
    metadata = {"name": nome, "mimeType": FOLDER_MIME, "parents": [pasta_pai_id]}
    pasta = servico.files().create(body=metadata, fields="id, name").execute()
    return pasta


def renomear_arquivo(servico, file_id, novo_nome):
    """Renomeia um arquivo existente no Drive (mantendo pasta/parents e conteudo)."""
    return servico.files().update(fileId=file_id, body={"name": novo_nome}, fields="id, name").execute()
