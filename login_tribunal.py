"""
Catalogo de logins por CPF/senha para tribunais cujo Projudi (ou outro
sistema) nao aceita certificado digital para peticao inicial nova - caso do
Projudi-TJAM, mapeado ao vivo em 2026-08-14: o certificado digital do
advogado abre a tela de login, mas o TJAM exige entrar com CPF+senha mesmo
assim (nao "Certificado Digital" como TJPR/TJGO). Mesmo padrao de arquivo
JSON simples de credentials/tokens_certificados.json (pin_certificado.py),
so que pra login completo em vez de PIN de token.
"""
import json
import os
import sys

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
LOGINS_FILE = os.path.join(BASE_DIR, "credentials", "logins_tribunais.json")


def carregar_logins():
    if not os.path.exists(LOGINS_FILE):
        return []
    with open(LOGINS_FILE, "r", encoding="utf-8") as f:
        return json.load(f).get("logins", [])


def obter_login(uf, sistema):
    """
    Busca o login CPF/senha configurado para 'uf'+'sistema' (ex.: "AM"+"Projudi").
    Prefere o marcado como "padrao" se houver mais de um; senao, o primeiro
    com cpf+senha preenchidos. Retorna None se nao houver nenhum cadastrado -
    quem chama deve tratar isso como "nao ha login automatico, seguir pelo
    fluxo de certificado digital manual".
    """
    candidatos = [
        l for l in carregar_logins()
        if l.get("uf", "").upper() == uf.upper()
        and l.get("sistema", "").upper() == sistema.upper()
        and l.get("cpf") and l.get("senha")
    ]
    for login in candidatos:
        if login.get("padrao"):
            return login
    return candidatos[0] if candidatos else None
