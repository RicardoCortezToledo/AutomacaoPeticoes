"""
Orquestrador da fila de clientes eProc (integra eproc_peticionar.py ao
pipeline de main.py/AutomacaoPeticoesGoogleDrive.py).

Diferente do fluxo antigo de eproc_peticionar.py (que esperava encontrar
uma aba do eProc JA LOGADA manualmente antes de rodar), aqui o
orquestrador SEMPRE abre uma aba NOVA direto na URL do eProc do estado do
cliente em foco - login por certificado digital + PIN + 2FA continua
manual (nao confiavel via automacao, ver eproc_peticionar.py).

REGRA DE OURO (pedido explicito do usuario em 2026-07-31, depois de ver o
orquestrador abrir o eProc do 2o cliente E os PJe's da fila "outros"
enquanto o 1o cliente ainda nao tinha terminado): NUNCA abre nada do
proximo cliente - nem o proximo eProc, nem os "outros" tribunais - antes
do cliente atual estar REALMENTE concluido (processo distribuido + Zap
enviado) ou o usuario ter clicado explicitamente "Pular cliente"/"Sair"
num dos dialogos de decisao. Por isso nao ha mais nenhum timeout
automatico que pule um cliente sozinho (nem o login por certificado, nem
qualquer etapa do preenchimento) - so decisao explicita do usuario move a
fila adiante.

Todo ponto de decisao do app (login travado, etapa que nao avanca, erro
generico ao preencher, falha ao protocolar) passa por UM UNICO dialogo
(ver _pedir_decisao) com 3 botoes (Resolver Manualmente / Pular cliente /
Sair) ou 4 (+ Abrir fallback, se a UF tiver PJe/Projudi/e-SAJ cadastrado
no catalogo) - nunca dois dialogos diferentes pro mesmo tipo de decisao.

IMPORTANTE - ainda NAO validado ao vivo contra nenhum tribunal real com
este fluxo especifico (abrir aba nova + clicar automaticamente no botao/
link de 'Certificado Digital' antes do login manual): a deteccao desse
botao e generica (heuristica por texto, ver clicar_certificado_digital),
igual ja acontece com XPATH_CAMPO_TOKEN em tj_browser.py. Primeira
execucao real deve ser acompanhada de perto.
"""
import datetime
import os
import sys
import time
import traceback

import controle_execucao
import telegram_alertas
import tj_browser
import eproc_peticionar
import pje_peticionar
import projudi_peticionar
import projudi_go_peticionar
from selenium.common.exceptions import UnexpectedAlertPresentException
from selenium.webdriver.common.by import By

_MAIUSCULAS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MINUSCULAS = "abcdefghijklmnopqrstuvwxyz"

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
ARQUIVO_ERROS_DETALHADOS = os.path.join(BASE_DIR, "erros_detalhados.log")


def _registrar_traceback_completo(contexto):
    """
    Grava o traceback completo da excecao atual (sys.exc_info implicito, so
    pode ser chamado de dentro de um 'except') em erros_detalhados.log -
    pedido explicito do usuario 2026-08-05: a mensagem curta que aparece na
    caixa de decisao ("Message:.", sem linha nem stack) nao basta pra achar
    a causa raiz sem reconectar ao vivo via CDP toda vez.

    Arquivo SEPARADO de log.txt de proposito: log.txt e reconstruido do
    zero (sobrescrito) a partir do Memo a cada execucao (ver
    AutomacaoPeticoesGoogleDrive.salvar_log_txt), entao qualquer coisa
    escrita nele durante a execucao seria perdida no final. Este arquivo
    e sempre em modo 'append' (nunca sobrescrito) e nunca passa pelo
    Memo/log() da GUI - fica so pra leitura posterior via Read/Grep.
    """
    try:
        with open(ARQUIVO_ERROS_DETALHADOS, "a", encoding="utf-8") as f:
            agora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            f.write(f"\n{'=' * 70}\n[{agora}] {contexto}\n")
            f.write(traceback.format_exc())
            f.write("\n")
    except Exception:
        pass

# Heuristica generica (texto contem "certificado", sem distinguir
# maiuscula/minuscula) pra achar o botao/link que abre a selecao do
# certificado digital na tela de login do eProc - varia por tribunal, sem
# id conhecido e confirmado ao vivo ainda.
XPATH_CERTIFICADO_DIGITAL = (
    "//a[contains(translate(., '{M}', '{m}'), 'certificado')]"
    " | //button[contains(translate(., '{M}', '{m}'), 'certificado')]"
    " | //input[contains(translate(@value, '{M}', '{m}'), 'certificado')]"
).format(M=_MAIUSCULAS, m=_MINUSCULAS)

XPATH_PETICAO_INICIAL = "//a[@aria-label='Petição Inicial']"

MENSAGEM_AGUARDANDO = "Aguardando usuário Escolher Token, Senha PIN e 2FA..."
TENTATIVAS_AUTOMATICAS_ETAPA = 3


def _aguardar_pagina_estavel(driver, log, timeout=20):
    """Espera DOM/AJAX assentarem antes de uma nova tentativa."""
    from selenium.webdriver.support.ui import WebDriverWait

    _fechar_alerta_se_houver(driver, log)
    try:
        WebDriverWait(driver, timeout).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
        )
    except Exception:
        # readyState nao representa bem todos os portais JSF; e apenas um
        # sinal auxiliar, nunca motivo isolado para chamar o usuario.
        pass

    try:
        WebDriverWait(driver, 8).until(
            lambda d: not d.execute_script(
                """
                const sels = ['.ui-widget-overlay', '.blockUI', '.loading',
                              '.ajax-status', '.rf-st-start'];
                return sels.some(s => [...document.querySelectorAll(s)].some(e => {
                    const st = getComputedStyle(e);
                    return st.display !== 'none' && st.visibility !== 'hidden' &&
                           e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0;
                }));
                """
            )
        )
    except Exception:
        log("   AVISO: indicador de carregamento ainda visivel; dando mais tempo antes da nova tentativa.")
        time.sleep(2)


def _fechar_alerta_se_houver(driver, log):
    """
    Fecha (aceitando) qualquer alert() nativo do JS que esteja bloqueando a
    pagina - confirmado ao vivo em 2026-07-30 contra o eProc-TJRJ: abrir
    uma aba nova no eproc quando o navegador JA tem uma sessao valida (ex.:
    logado num cliente anterior da mesma fila) dispara um alert() "Usuario
    logado como <NOME>... Utilize o botao 'Sair do Sistema' caso queira
    efetuar novo login." - sem fechar esse alerta, QUALQUER comando
    Selenium seguinte (ate um find_elements) quebra com
    UnexpectedAlertPresentException. Retorna o texto do alerta fechado, ou
    None se nao havia nenhum.
    """
    try:
        alerta = driver.switch_to.alert
        texto = alerta.text
        alerta.accept()
        log(f"   Alerta JS detectado e fechado: '{texto}'")
        return texto
    except Exception:
        return None


def _concluir_projudi_com_sucesso(driver, dados, entrada, nome_cliente, log, ao_concluir_cliente):
    """
    Roda depois de 'continuar_ate_protocolo' ter sucesso (WhatsApp ja
    disparado dentro dela) - cria PROTOCOLADO.txt (impede main.py de
    requeueizar este cliente numa proxima execucao agendada), pinta a
    linha de verde na Treeview e fecha a aba do cliente.

    Extraido pra funcao compartilhada em 2026-08-07: antes so existia no
    caminho de PRIMEIRA tentativa (loop principal de abrir_outros_tribunais)
    - quando a primeira tentativa falhava e o usuario clicava 'Tentar
    Novamente'/'Voltar para o Robo' na MessageBox, _tentar_retomar_tela_atual
    ATE PROTOCOLAVA de verdade, mas nada disso (PROTOCOLADO.txt, verde,
    fechar aba) acontecia - o dialogo so voltava a perguntar de novo
    "Revise/protocole o cliente atual", mesmo ja estando 100% concluido.
    """
    caminho_protocolado = os.path.join(
        dados["pasta_cliente"], eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO
    )
    with open(caminho_protocolado, "w", encoding="utf-8") as f:
        f.write(
            f"Processado em {time.strftime('%Y-%m-%d %H:%M:%S')} - "
            f"TJ{entrada.get('uf') or dados.get('uf') or '?'} - protocolado (projudi)\n"
        )
    log(f"  OK: '{eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO}' criado para '{nome_cliente}'.")
    if ao_concluir_cliente:
        ao_concluir_cliente(nome_cliente)
    log(f"  OK: '{nome_cliente}' protocolado (Projudi), WhatsApp e PROTOCOLADO.txt confirmados - "
        "fechando aba e avançando automaticamente (sem perguntar).")
    _fechar_aba_atual_com_seguranca(driver, log)


def _fechar_aba_atual_com_seguranca(driver, log):
    """
    Fecha a aba do cliente que acabou de ser concluido (sucesso ou
    desistencia explicita via 'Proximo Cliente') e troca o foco pra outra
    aba existente - pedido explicito do usuario 2026-08-07: sem isso, cada
    cliente processado deixava uma aba aberta, acumulando dezenas de abas
    numa fila longa.

    SEGURANCA: fechar a UNICA aba restante mataria a sessao inteira do
    driver (comandos seguintes falhariam com 'no such window'). Se nao
    sobrar nenhuma aba depois do close(), abre uma em branco pra manter a
    sessao viva antes do proximo cliente abrir a dele.
    """
    handle_atual = driver.current_window_handle
    try:
        driver.close()
    except Exception as e:
        log(f"   AVISO: nao consegui fechar a aba do cliente concluido: {eproc_peticionar._mensagem_curta(e)}", "WARNING")
        return
    restantes = [h for h in driver.window_handles if h != handle_atual]
    if restantes:
        driver.switch_to.window(restantes[-1])
    else:
        driver.switch_to.new_window("tab")


def _find_elements_seguro(driver, log, xpath):
    """
    Wrapper de driver.find_elements(By.XPATH, xpath) que fecha sozinho
    qualquer alert() nativo que apareca no meio do polling (ver
    _fechar_alerta_se_houver) - sem isso, clicar_certificado_digital e
    aguardar_login_advogado_com_countdown quebravam com
    UnexpectedAlertPresentException em vez de simplesmente continuar
    tentando na proxima iteracao do loop.
    """
    try:
        return driver.find_elements(By.XPATH, xpath)
    except UnexpectedAlertPresentException:
        _fechar_alerta_se_houver(driver, log)
        return []


def clicar_certificado_digital(driver, log, timeout=15):
    """
    Procura (por ate 'timeout' segundos) um botao/link visivel com
    "certificado" no texto/value na tela de login do eProc recem-aberta, e
    clica nele pra abrir a selecao do certificado digital. Se nao achar,
    so avisa e deixa a pagina aberta pro advogado localizar manualmente -
    NUNCA trava o fluxo por causa disso.
    """
    fim = time.time() + timeout
    while time.time() < fim:
        controle_execucao.verificar_pausa()
        elementos = [e for e in _find_elements_seguro(driver, log, XPATH_CERTIFICADO_DIGITAL) if e.is_displayed()]
        if elementos:
            try:
                elementos[0].click()
            except Exception:
                driver.execute_script("arguments[0].click();", elementos[0])
            log("OK: botao/link 'Certificado Digital' encontrado e clicado.")
            return True
        time.sleep(0.5)

    log(
        "AVISO: nao encontrei automaticamente um botao/link 'Certificado Digital' nesta tela - "
        "pagina aberta para o advogado localizar/clicar manualmente.",
        "WARNING",
    )
    return False


def aguardar_login_advogado_com_countdown(driver, log, intervalo=4):
    """
    Fica esperando o advogado completar o login manual (escolher token,
    digitar PIN, completar 2FA se pedir) - SEM LIMITE DE TEMPO (pedido
    explicito do usuario em 2026-07-31: a automacao NUNCA deve desistir
    sozinha e passar pro proximo cliente so por causa de demora no login -
    so decisao explicita do usuario move a fila adiante). Detecta o fim do
    login pela presenca do botao 'Peticao Inicial' (Painel do Advogado) e
    repete uma mensagem de aviso em VERMELHO a cada 'intervalo' segundos
    (padrao 4s); depois de 60s decorridos, passa a mostrar o tempo
    decorrido em minutos/segundos na propria mensagem.
    """
    inicio = time.time()
    proximo_aviso = 0.0

    while True:
        controle_execucao.verificar_pausa()
        decorrido = time.time() - inicio

        if _find_elements_seguro(driver, log, XPATH_PETICAO_INICIAL):
            log(f"OK: tela do Painel do Advogado detectada apos {decorrido:.0f}s.")
            return

        if decorrido >= proximo_aviso:
            if decorrido < 60:
                msg = MENSAGEM_AGUARDANDO
            else:
                minutos = int(decorrido // 60)
                segundos = int(decorrido % 60)
                msg = f"{MENSAGEM_AGUARDANDO} ({minutos}min{segundos:02d}seg)"
            log(msg, "ERROR")
            proximo_aviso = decorrido + intervalo

        time.sleep(0.5)


def aguardar_login_advogado_pje(driver, log, intervalo=4):
    """
    Mesma filosofia de aguardar_login_advogado_com_countdown (SEM LIMITE DE
    TEMPO - nunca desiste sozinho), mas o indicador de "login concluido" e
    diferente no PJe: nao existe o link 'Petição Inicial' do eProc - em vez
    disso, detecta a URL do Painel do Advogado
    ('Painel/painel_usuario/advogado.seam', confirmado ao vivo em
    2026-08-02 contra o PJe-TJBA, apos o SSO nacional do PJe redirecionar
    de volta pro dominio do tribunal).
    """
    inicio = time.time()
    proximo_aviso = 0.0

    while True:
        controle_execucao.verificar_pausa()
        decorrido = time.time() - inicio

        try:
            if "painel_usuario/advogado.seam" in driver.current_url:
                log(f"OK: Painel do Advogado (PJe) detectado apos {decorrido:.0f}s.")
                return
            if "QuadroAviso/" in driver.current_url or "quadro de avisos" in driver.title.lower():
                log(
                    f"OK: login PJe autenticado; tela intermediaria 'Quadro de avisos' detectada "
                    f"apos {decorrido:.0f}s."
                )
                return
        except UnexpectedAlertPresentException:
            _fechar_alerta_se_houver(driver, log)
        except Exception:
            pass

        if decorrido >= proximo_aviso:
            if decorrido < 60:
                msg = MENSAGEM_AGUARDANDO
            else:
                minutos = int(decorrido // 60)
                segundos = int(decorrido % 60)
                msg = f"{MENSAGEM_AGUARDANDO} ({minutos}min{segundos:02d}seg)"
            log(msg, "ERROR")
            proximo_aviso = decorrido + intervalo

        time.sleep(0.5)


def _pedir_decisao(driver, entrada, motivo, log, perguntar_fallback):
    """
    Ponto UNICO de decisao do app inteiro - chamado sempre que o
    preenchimento automatico do eProc trava em qualquer ponto (etapa 2 nao
    incluiu assunto, qualquer outra etapa levantou excecao, documento sem
    Tipo definido, ou o proprio clique em 'Finalizar' falhou). Pergunta
    (via 'perguntar_fallback' - a GUI mostra o UNICO dialogo do app, com 3
    botoes se a UF nao tem fallback cadastrado, ou 4 se tiver) o que
    fazer. Retorna "manual", "fallback", "pular" ou "sair" - NUNCA levanta
    excecao sozinha (quem chama decide o que fazer com cada resposta).
    """
    uf = entrada["uf"]
    fallback_sistema = entrada.get("fallback_sistema")
    fallback_url = entrada.get("fallback_url")

    log(f"AVISO: {motivo}.", "ERROR")

    if fallback_url:
        pergunta = (
            f"Nao foi possivel continuar o preenchimento automatico do eProc ({motivo}).\n\n"
            f"Deseja resolver manualmente, abrir o {fallback_sistema} do Estado do {uf}, "
            "pular este cliente ou sair?"
        )
    else:
        pergunta = (
            f"Nao foi possivel continuar o preenchimento automatico do eProc ({motivo}).\n\n"
            f"Nao ha sistema fallback cadastrado pra TJ{uf}. Deseja resolver manualmente, "
            "pular este cliente ou sair?"
        )

    return perguntar_fallback(pergunta, tem_fallback=bool(fallback_url), nome_fallback=fallback_sistema)


def _abrir_fallback(driver, entrada, log):
    """Abre o sistema fallback (PJe/Projudi/e-SAJ) cadastrado pra UF do cliente, sem nenhuma automacao dali em diante."""
    fallback_sistema = entrada.get("fallback_sistema")
    fallback_url = entrada.get("fallback_url")

    log(f"Usuario optou por abrir o fallback ({fallback_sistema}) - abrindo nova aba: {fallback_url}")
    try:
        driver.switch_to.new_window("tab")
        driver.get(fallback_url)
    except UnexpectedAlertPresentException:
        pass
    except Exception as e:
        log(f"ERRO: falha ao abrir o fallback: {eproc_peticionar._mensagem_curta(e)}", "ERROR")
        return

    _fechar_alerta_se_houver(driver, log)
    log("OK: fallback aberto - aguardando preenchimento manual pelo advogado (sem automacao a partir daqui).")


def _resolver_fallback_manualmente(driver, entrada, log, perguntar_fallback):
    """
    Depois de abrir o sistema fallback (PJe/Projudi/e-SAJ), a automacao
    AINDA NAO foi treinada pra preencher esses sistemas sozinha - o
    preenchimento dali em diante e 100% manual. Bloqueia aqui (com o
    MESMO dialogo unico do app, agora so com 3 botoes - "Abrir fallback"
    nao faz sentido de novo, ja que acabou de abrir) ate o usuario
    explicitamente terminar/pular/sair. NUNCA deixa processar_fila_eproc
    avancar pro proximo cliente so por ter aberto a aba do fallback - bug
    real confirmado ao vivo em 2026-07-31 (cliente Guido Ricardo Moro dos
    Santos, TJPR): o fallback Projudi era aberto e a automacao ja saia
    processando o eProc do cliente seguinte, deixando o usuario perdido
    sobre em qual cliente a automacao estava.
    """
    sistema = entrada.get("fallback_sistema") or "sistema fallback"

    while True:
        pergunta = (
            f"O {sistema} foi aberto, mas a automacao ainda nao foi treinada pra preencher esse sistema "
            "sozinha - o preenchimento a partir daqui e manual.\n\n"
            "Deseja resolver manualmente (avisar quando terminar), pular este cliente ou sair?"
        )
        decisao = perguntar_fallback(pergunta, tem_fallback=False, nome_fallback="__PROXIMO__")

        if decisao == "sair":
            log("Usuario escolheu SAIR - interrompendo TODO o processamento.", "ERROR")
            raise eproc_peticionar.ProcessamentoInterrompido()

        if decisao == "pular":
            log("Usuario escolheu PULAR este cliente (fallback).", "ERROR")
            return

        if decisao == "proximo":
            log("Usuario clicou 'Próximo Cliente' no fallback - avancando SEM pintar verde.", "ERROR")
            return

        if decisao == "retry":
            log("'Tentar Novamente' clicado no fallback - relendo a mesma tela; nenhum cliente novo sera aberto.")
            recuperou, detalhe, _concluido = _tentar_retomar_tela_atual(driver, entrada, log)
            log(f"Retomada do fallback atual: {detalhe}", None if recuperou else "ERROR")
            continue

        if decisao == "manual":
            log("Aguardando ajuste manual no fallback e clique em 'Voltar para o Robô'...", "ERROR")
            eproc_peticionar.aguardar_retomada_manual(log)
            recuperou, detalhe, _concluido = _tentar_retomar_tela_atual(driver, entrada, log)
            log(f"Voltar para o Robo no fallback: {detalhe}", None if recuperou else "ERROR")
            continue

        # qualquer outra resposta inesperada (ex.: "fallback", que a GUI
        # nao deveria oferecer com tem_fallback=False) - pergunta de novo
        # em vez de arriscar avancar sozinho.


def processar_um_cliente_eproc(driver, entrada, log, perguntar_fallback):
    """
    Roda as 5 etapas do eproc_peticionar (preencher_etapa1..5) mais o
    clique real em 'Finalizar'/protocolar - SEM pedir confirmacao humana
    S/N (diferente do main() interativo de eproc_peticionar.py): aqui a
    decisao de protocolar automaticamente ja foi tomada ao entrar nesta
    fila. Se tudo der certo, notifica WhatsApp + Telegram e marca
    PROTOCOLADO.txt na pasta do cliente.

    Se qualquer etapa (ou o proprio 'Finalizar') falhar ANTES do clique em
    Finalizar ter acontecido de verdade, chama o dialogo UNICO de decisao
    (_pedir_decisao): "manual" espera o advogado resolver e clicar 'Voltar
    para o Robo' (aguardar_retomada_manual), detecta em que etapa o
    navegador ficou (detectar_etapa_atual) e RETOMA dali (pulando etapas
    ja concluidas manualmente) - sem abrir nada de novo, sem passar pro
    proximo cliente; "fallback" abre o sistema alternativo do estado e
    BLOQUEIA de novo (_resolver_fallback_manualmente) ate o usuario dizer
    que terminou/pular/sair - nunca avanca pro proximo cliente so por ter
    aberto a aba do fallback; "pular" desiste deste cliente (retorna
    False); "sair" levanta ProcessamentoInterrompido (para TODO o
    processamento).

    NUNCA pede decisao depois que 'Finalizar' ja foi clicado com sucesso -
    a essa altura o protocolo pode ja ter acontecido de verdade, e abrir
    outro sistema/repetir arriscaria duplicar o processo.

    Retorna (sucesso: bool, motivo_falha: str ou None).
    """
    dados = entrada["dados"]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
    # Usado por preencher_etapa3_autor (via dados_pessoa_autor['nome']) pra
    # preencher o campo Nome na tela de Cadastro de Pessoa Fisica quando a
    # integracao automatica do eproc por CPF nao preenche sozinha (CPF
    # novo - visto ao vivo 2026-08-07, cliente Lilian Vilas Boas Vieira).
    dados.setdefault("nome_autor", nome_cliente)

    etapa_retomada = None  # None = comeca do zero (clicar_peticao_inicial + etapa1)
    falhas_automaticas = 0
    etapa_em_execucao = 1
    finalizacao_iniciada = False

    while True:
        try:
            if etapa_retomada is None:
                etapa_em_execucao = 1
                eproc_peticionar.clicar_peticao_inicial(driver)

            if etapa_retomada is None or etapa_retomada <= 1:
                etapa_em_execucao = 1
                eproc_peticionar.preencher_etapa1(driver, dados)
                falhas_automaticas = 0

            if etapa_retomada is None or etapa_retomada <= 2:
                etapa_em_execucao = 2
                if not eproc_peticionar.preencher_etapa2(
                    driver, competencias_excluidas=dados.get("_eproc_competencias_excluidas")
                ):
                    raise RuntimeError(
                        f"nao consegui incluir o assunto principal "
                        f"'{eproc_peticionar.TEXTO_ASSUNTO}' nem o fallback "
                        f"'{eproc_peticionar.TEXTO_ASSUNTO_FALLBACK}', ou avancar da etapa 2/5"
                    )
                falhas_automaticas = 0

            if etapa_retomada is None or etapa_retomada <= 3:
                etapa_em_execucao = 3
                eproc_peticionar.preencher_etapa3_autor(driver, dados)
                falhas_automaticas = 0
            if etapa_retomada is None or etapa_retomada <= 4:
                etapa_em_execucao = 4
                eproc_peticionar.preencher_etapa4_reus(driver, dados)
                falhas_automaticas = 0

            etapa_em_execucao = 5
            documentos_ok = eproc_peticionar.preencher_etapa5_documentos(driver, dados)
            if not documentos_ok:
                raise RuntimeError("documento(s) sem Tipo definido apos upload")
            falhas_automaticas = 0

            # Depois deste ponto uma repeticao cega poderia distribuir o
            # mesmo processo duas vezes. clicar_finalizar ja possui suas
            # alternativas de clique; se houver incerteza apos o clique,
            # a decisao continua humana por seguranca juridica.
            finalizacao_iniciada = True
            eproc_peticionar.clicar_finalizar(driver)
            break  # preenchimento + protocolo OK - sai do loop de retomada
        except Exception as e:
            motivo = str(e) if isinstance(e, RuntimeError) else eproc_peticionar._mensagem_curta(e)
            log(f"ERRO: falha ao processar '{nome_cliente}': {motivo}", "ERROR")

            # BUG REAL confirmado ao vivo 2026-08-08 (eproc-TJSC, cliente
            # Fabricio Schmidt da Silva — [REG]): o erro nativo de
            # duplicidade de Competencia as vezes so aparece DEPOIS da
            # etapa 2 (na 1a consulta de Autor da etapa 3 - ver
            # eproc_peticionar._consultar_e_incluir_parte), deixando o
            # navegador numa tela de Erro "morta" sem nenhum formulario
            # conhecido. A recuperacao automatica generica abaixo
            # (detectar_etapa_atual + repetir a mesma etapa) NUNCA
            # funcionaria aqui - a tela de Erro nao tem 'selTipoPessoa'
            # nem nada reconhecivel, entao so desperdicaria as 3
            # tentativas automaticas relendo uma pagina morta (visto ao
            # vivo). Em vez disso: marca a Competencia usada como excluida
            # pra este cliente, volta com driver.back() ate reconhecer a
            # etapa 2/5 de novo, e forca a retomada direto na etapa 2 -
            # preencher_etapa2 (chamada de novo com a exclusao) vai
            # escolher automaticamente a PROXIMA Competencia civel segura
            # da lista, sem nunca repetir a que ja falhou.
            duplicidade_competencia = motivo.startswith("DUPLICIDADE_COMPETENCIA:")
            if not finalizacao_iniciada and duplicidade_competencia and falhas_automaticas < TENTATIVAS_AUTOMATICAS_ETAPA:
                falhas_automaticas += 1
                valor_falho = getattr(driver, "_vitorbot_competencia_valor_usada", None)
                if valor_falho:
                    excluidas = dados.setdefault("_eproc_competencias_excluidas", set())
                    excluidas.add(valor_falho)
                    log(f"   Competencia value='{valor_falho}' marcada como excluida pra este cliente (nao sera tentada de novo).")

                # BUG REAL confirmado ao vivo 2026-08-08: driver.back() as
                # vezes serve uma copia da etapa 2 que NAO reflete o
                # assunto ja incluido server-side, fazendo preencher_etapa2
                # reincluir e DUPLICAR o assunto - essa duplicidade de
                # ASSUNTO (nao de Competencia) e que causava o mesmo erro
                # se repetir com QUALQUER Competencia depois. Usa o link do
                # breadcrumb 'Assuntos' (navegacao de verdade, reflete o
                # estado real do servidor) em vez de back() - confirmado
                # pelo usuario que e o mesmo caminho que funciona manual.
                voltou = eproc_peticionar.voltar_para_etapa2_via_link(driver)
                etapa_apos_voltar = eproc_peticionar.detectar_etapa_atual(driver) if voltou else None

                if etapa_apos_voltar == 2:
                    etapa_retomada = 2
                    log(
                        f"RECUPERACAO AUTOMATICA {falhas_automaticas}/{TENTATIVAS_AUTOMATICAS_ETAPA}: "
                        "erro de duplicidade de Competencia - voltei pra etapa 2/5 e vou tentar outra "
                        "Competencia automaticamente, sem MessageBox.",
                        "ERROR",
                    )
                    _aguardar_pagina_estavel(driver, log)
                    time.sleep(1.5 * falhas_automaticas)
                    continue

                log(
                    "   AVISO: nao consegui voltar pra etapa 2/5 depois do erro de duplicidade "
                    f"(fiquei na etapa {etapa_apos_voltar or 'nao identificada'}) - caindo pro fluxo "
                    "normal de decisao.",
                    "ERROR",
                )
                # cai pro fluxo normal abaixo (decisao humana) - NUNCA cai
                # no bloco de recuperacao automatica generico logo abaixo
                # (ver 'not duplicidade_competencia' na condicao dele):
                # a tela de Erro nao tem nenhum formulario reconhecivel,
                # entao re-tentar a mesma etapa ali so desperdicaria as
                # tentativas automaticas que restam (visto ao vivo).

            # Antes de incomodar o usuario, observa onde o navegador
            # realmente ficou e tenta novamente ao menos tres vezes. Se a
            # acao falhou no Python mas a pagina avancou, retoma da nova
            # etapa em vez de repetir a anterior e duplicar dados. Pulado
            # se ja era um erro de duplicidade de Competencia (ver acima -
            # ou ja foi tratado com 'continue', ou a tela de Erro morta
            # tornaria essa recuperacao generica inutil).
            if not finalizacao_iniciada and not duplicidade_competencia and falhas_automaticas < TENTATIVAS_AUTOMATICAS_ETAPA:
                falhas_automaticas += 1
                etapa_detectada = eproc_peticionar.detectar_etapa_atual(driver)
                if etapa_detectada:
                    etapa_retomada = etapa_detectada
                elif etapa_retomada is None:
                    etapa_retomada = etapa_em_execucao
                log(
                    f"RECUPERACAO AUTOMATICA {falhas_automaticas}/{TENTATIVAS_AUTOMATICAS_ETAPA}: "
                    f"tela observada na etapa {etapa_detectada or 'nao identificada'}; "
                    f"vou aguardar e tentar novamente sem abrir a MessageBox.",
                    "ERROR",
                )
                _aguardar_pagina_estavel(driver, log)
                time.sleep(1.5 * falhas_automaticas)
                continue

            decisao = _pedir_decisao(driver, entrada, motivo, log, perguntar_fallback)

            if decisao == "sair":
                log("Usuario escolheu SAIR - interrompendo TODO o processamento.", "ERROR")
                raise eproc_peticionar.ProcessamentoInterrompido()

            if decisao == "pular":
                log("Usuario escolheu PULAR este cliente.", "ERROR")
                return False, motivo

            if decisao == "fallback":
                _abrir_fallback(driver, entrada, log)
                _resolver_fallback_manualmente(driver, entrada, log, perguntar_fallback)
                return False, motivo

            if decisao == "retry":
                # Mesmo caso da recuperacao automatica acima: se o motivo
                # foi o erro de duplicidade de Competencia, a tela atual
                # (Erro) nao tem NADA reconhecivel - reler a etapa aqui so
                # devolveria None/etapa_em_execucao de novo, fazendo
                # 'Tentar Novamente' repetir a mesma etapa 3 quebrada. Faz
                # a mesma manobra de voltar ate a etapa 2/5 antes de reler.
                if duplicidade_competencia and not finalizacao_iniciada:
                    # Mesmo motivo da recuperacao automatica: nunca usar
                    # driver.back() aqui (serve copia stale da etapa 2 sem
                    # o assunto ja incluido, causando reinclusao duplicada
                    # - ver voltar_para_etapa2_via_link).
                    eproc_peticionar.voltar_para_etapa2_via_link(driver)
                etapa_detectada = eproc_peticionar.detectar_etapa_atual(driver)
                if finalizacao_iniciada and etapa_detectada != 5:
                    log(
                        "'Tentar Novamente' nao repetira o clique Finalizar porque o estado do protocolo e incerto. "
                        "Posicione/confirme a tela manualmente antes de retomar.",
                        "ERROR",
                    )
                    eproc_peticionar.aguardar_retomada_manual(log)
                    etapa_detectada = eproc_peticionar.detectar_etapa_atual(driver)
                etapa_retomada = etapa_detectada or etapa_em_execucao
                falhas_automaticas = 0
                finalizacao_iniciada = False
                log(
                    f"'Tentar Novamente' clicado: tela relida; retomando na etapa "
                    f"{etapa_retomada}/5 do mesmo cliente."
                )
                _aguardar_pagina_estavel(driver, log)
                continue

            # decisao == "manual"
            log("Aguardando o advogado completar manualmente e clicar em 'Voltar para o Robô'...", "ERROR")
            eproc_peticionar.aguardar_retomada_manual(log)

            etapa_retomada = eproc_peticionar.detectar_etapa_atual(driver)
            falhas_automaticas = 0
            finalizacao_iniciada = False
            if not etapa_retomada:
                motivo = (
                    "nao consegui reconhecer em qual etapa o navegador esta apos a acao manual "
                    f"(titulo da pagina: '{driver.title}')"
                )
                log(f"ERRO: {motivo} - pulando este cliente.", "ERROR")
                return False, motivo

            log(f"OK: retomando a automacao a partir da etapa {etapa_retomada}/5.")
            # volta pro topo do while - continua dali, sem abrir nada novo

    # A partir daqui o clique em Finalizar ja aconteceu - o protocolo pode
    # ja ter sido feito de verdade, entao NAO pede mais decisao (evita
    # risco de duplicar o processo em outro sistema).
    resultado_notificacao = eproc_peticionar.notificar_protocolo_via_whatsapp(driver, dados)
    if not resultado_notificacao:
        log(
            f"ERRO: o protocolo de '{nome_cliente}' pode ter sido concluido, mas nao consegui confirmar "
            "(tela de 'Processo distribuído' nao detectada) - revisar manualmente.",
            "ERROR",
        )
        return False, "protocolo nao confirmado (tela de 'Processo distribuído' nao detectada)"

    mensagem, whatsapp_ok = resultado_notificacao

    telegram_alertas.enviar_alerta(mensagem, log=log)

    caminho_protocolado = os.path.join(dados["pasta_cliente"], eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO)
    with open(caminho_protocolado, "w", encoding="utf-8") as f:
        f.write(f"Processado em {time.strftime('%Y-%m-%d %H:%M:%S')} - TJ{dados['uf']} - protocolado (eproc)\n")
    log(f"OK: '{eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO}' criado para '{nome_cliente}'.")

    if not whatsapp_ok:
        log(
            f"ERRO: processo de '{nome_cliente}' foi protocolado e PROTOCOLADO.txt foi criado, mas o WhatsApp "
            "nao confirmou envio; a linha NAO sera pintada de verde.",
            "ERROR",
        )
        return False, "processo protocolado, mas notificacao de WhatsApp nao confirmada"

    if not os.path.exists(caminho_protocolado):
        log("ERRO: PROTOCOLADO.txt nao foi confirmado no disco; linha NAO sera pintada de verde.", "ERROR")
        return False, "PROTOCOLADO.txt nao confirmado no disco"

    return True, None


def processar_fila_eproc(fila_eproc, driver_holder, log, perguntar_fallback, ao_focar_cliente=None, ao_concluir_cliente=None):
    """
    Processa a fila de clientes eProc um por vez, na ordem ja definida
    (valor da causa decrescente) - NUNCA abre o eProc do proximo cliente
    antes do atual estar REALMENTE concluido (processo distribuido + Zap
    enviado) ou o usuario ter decidido explicitamente pular/sair (ver
    processar_um_cliente_eproc/_pedir_decisao). Nao ha mais nenhum timeout
    automatico que avance a fila sozinho.

    'ao_focar_cliente(nome_cliente)', se fornecido, e chamado logo antes
    de abrir a aba de cada cliente - a GUI usa isso pra destacar a linha
    correspondente na Treeview da fila. 'ao_concluir_cliente(nome_cliente)',
    se fornecido, e chamado quando processar_um_cliente_eproc confirma
    sucesso de verdade (protocolo distribuido, tela de confirmacao
    detectada por notificar_protocolo_via_whatsapp) - a GUI pinta essa
    linha de verde. NUNCA chamado se o cliente foi pulado/deu erro.

    Retorna (falhas, interrompido): 'falhas' e a lista de dict
    nome/tj_sigla/motivo pra virar um alerta final de "PRECISA DE ATENCAO
    MANUAL"; 'interrompido' e True se o usuario escolheu "sair" - quem
    chama (main.py) deve pular a abertura dos demais tribunais nesse caso.
    """
    log("=" * 70)
    log(
        f"PASSO 7 - Processando fila de clientes eProc ({len(fila_eproc)} cliente(s)), por ordem decrescente "
        "de valor da causa. Nunca abre o proximo antes do atual estar concluido."
    )

    falhas = []

    for idx, entrada in enumerate(fila_eproc, 1):
        controle_execucao.verificar_pausa()
        dados = entrada["dados"]
        nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
        tj_sigla = f"TJ{entrada['uf']}"
        log("=" * 70)
        log(f"[{idx}/{len(fila_eproc)}] Cliente eProc: {nome_cliente} ({tj_sigla}) - valor R$ {dados['valor_causa']}")

        if ao_focar_cliente:
            ao_focar_cliente(nome_cliente)

        if driver_holder.get("driver") is None:
            driver_holder["driver"] = tj_browser.conectar_chrome(log=log)
        driver = driver_holder["driver"]

        try:
            driver.switch_to.new_window("tab")
            driver.get(entrada["url"])
        except UnexpectedAlertPresentException:
            # Navegador ja tinha uma sessao valida (ex.: mesmo tribunal do
            # cliente anterior da fila) - o proprio eproc mostra um alert()
            # nativo "Usuario logado como ..." nesse caso, o que faz
            # ate o driver.get() disparar essa excecao. Nao e uma falha
            # real - so fecha o alerta a seguir e continua normalmente.
            pass
        except Exception as e:
            log(f"ERRO: nao consegui abrir nova aba do eProc para '{nome_cliente}': {eproc_peticionar._mensagem_curta(e)}", "ERROR")
            falhas.append({"nome": nome_cliente.upper(), "tj_sigla": tj_sigla, "motivo": f"falha ao abrir aba: {eproc_peticionar._mensagem_curta(e)}"})
            continue

        _fechar_alerta_se_houver(driver, log)
        clicar_certificado_digital(driver, log)

        # SEM timeout - so avanca quando o login realmente acontecer (ver
        # docstring de aguardar_login_advogado_com_countdown).
        aguardar_login_advogado_com_countdown(driver, log)

        try:
            sucesso, motivo_falha = processar_um_cliente_eproc(driver, entrada, log, perguntar_fallback)
        except eproc_peticionar.ProcessamentoInterrompido:
            log("=" * 70)
            log("PROCESSAMENTO INTERROMPIDO PELO USUARIO ('Sair') - nao vou abrir mais nenhum cliente.", "ERROR")
            return falhas, True

        if not sucesso:
            falhas.append({"nome": nome_cliente.upper(), "tj_sigla": tj_sigla, "motivo": motivo_falha})
        elif ao_concluir_cliente:
            ao_concluir_cliente(nome_cliente)

    log("=" * 70)
    log(f"OK: fila de clientes eProc concluida ({len(fila_eproc) - len(falhas)}/{len(fila_eproc)} protocolado(s) com sucesso).")
    return falhas, False


def _registrar_conclusao_esaj(driver, dados, log):
    """Confirma tela final, envia WhatsApp e cria PROTOCOLADO.txt."""
    resultado = eproc_peticionar.notificar_protocolo_via_whatsapp(driver, dados)
    if not resultado:
        return False, "protocolo enviado, mas a tela final/número do processo não foi reconhecida"

    mensagem, whatsapp_ok = resultado
    telegram_alertas.enviar_alerta(mensagem, log=log)
    if not whatsapp_ok:
        return False, "processo protocolado, mas o WhatsApp não confirmou o envio"

    caminho = os.path.join(
        dados["pasta_cliente"], eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO
    )
    with open(caminho, "w", encoding="utf-8") as arquivo:
        arquivo.write(
            f"Processado em {time.strftime('%Y-%m-%d %H:%M:%S')} - "
            f"TJ{dados['uf']} - protocolado (e-SAJ)\n"
        )
    if not os.path.exists(caminho):
        return False, "WhatsApp enviado, mas PROTOCOLADO.txt não foi confirmado no disco"
    log(f"OK: '{eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO}' criado após protocolo e-SAJ confirmado.")
    return True, "protocolo confirmado, WhatsApp enviado e PROTOCOLADO.txt criado"


def _executar_esaj_ponta_a_ponta(driver, entrada, log):
    """Máquina única e idempotente para qualquer tribunal e-SAJ."""
    dados = entrada["dados"]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
    dados.setdefault("nome_autor", nome_cliente)

    caminho_protocolado = os.path.join(
        dados["pasta_cliente"], eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO
    )
    if os.path.exists(caminho_protocolado):
        return True, "PROTOCOLADO.txt já existe; não repetirei nenhuma etapa nem o protocolo"

    if not tj_browser.protocolo_esaj_confirmado(driver):
        tj_browser.enviar_e_classificar_documentos_esaj(
            driver, dados["pasta_cliente"], log=log
        )
        tj_browser.desativar_sugestoes_preenchimento_esaj(driver, log=log)

        if tj_browser.dados_processo_esaj_ja_preenchidos(driver, dados):
            log("  OK: Dados para o Processo já estão salvos; não vou refazer os combos.")
        else:
            tj_browser.preencher_dados_processo_esaj(driver, dados, log=log)

        for tentativa_protocolo in range(1, 4):
            tj_browser.adicionar_autor_esaj(driver, dados, log=log)
            tj_browser.adicionar_reus_esaj(driver, dados, log=log)
            tj_browser.validar_partes_esaj_sem_erros(driver, dados, log=log)
            tj_browser.garantir_distribuicao_custas_esaj(driver, log=log)

            try:
                tj_browser.clicar_protocolar_esaj(driver, log=log, timeout=30)
                tj_browser.confirmar_envio_peticao_esaj(
                    driver, log=log, timeout=30
                )
                break
            except tj_browser.ErroCadastroPartesEsaj as e:
                log(
                    f"  AVISO: e-SAJ recusou o protocolo por erro nas partes "
                    f"(tentativa {tentativa_protocolo}/3): {e}. "
                    "Vou reler os cards, corrigir e tentar novamente.",
                    "ERROR",
                )
                if tentativa_protocolo == 3:
                    raise

    return _registrar_conclusao_esaj(driver, dados, log)


def _processar_cliente_esaj(driver, entrada, log):
    """
    Unico sistema da fila "outros" ja treinado e validado ao vivo (ver
    tj_browser.logar_e_criar_peticao_inicial_esaj/enviar_e_classificar_documentos_esaj
    e memoria de projeto 'pin-certificado-automatico'): login por
    certificado+PIN automatico, cria a Peticao Inicial de 1o Grau, envia e
    classifica os documentos da pasta do cliente, preenche Dados do
    Processo/Partes e PROTOCOLA sozinho (ver
    _executar_esaj_ponta_a_ponta/tj_browser.clicar_protocolar_esaj +
    confirmar_envio_peticao_esaj), sem bloqueio/dialogo por cliente
    (diferente do eProc/PJe/Projudi) - decisao confirmada explicitamente
    pelo usuario em 2026-08-05 (fluxo e-SAJ ja testado/validado ao vivo o
    suficiente pra rodar ponta a ponta sem pausa). Em caso de sucesso,
    ja manda o WhatsApp de "Processo distribuído" e cria PROTOCOLADO.txt
    sozinho (_registrar_conclusao_esaj) antes de seguir pro proximo
    cliente da fila.
    """
    dados = entrada["dados"]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
    try:
        if tj_browser.peticao_esaj_aberta_corresponde_a_pasta(driver, dados["pasta_cliente"]):
            log(
                f"  OK: a peticao e-SAJ aberta corresponde a '{nome_cliente}' - "
                "retomando a tela atual sem criar outra peticao."
            )
        else:
            tj_browser.logar_e_criar_peticao_inicial_esaj(
                driver, entrada["url"], tj_browser.NOME_CERTIFICADO_PADRAO, log=log
            )
        sucesso, detalhe = _executar_esaj_ponta_a_ponta(driver, entrada, log)
        if sucesso:
            log(f"  OK: e-SAJ concluído de ponta a ponta para '{nome_cliente}': {detalhe}.")
        return sucesso, detalhe
    except Exception as e:
        detalhe = eproc_peticionar._mensagem_curta(e)
        log(
            f"  AVISO: falha no fluxo automatico do e-SAJ para '{nome_cliente}': "
            f"{detalhe} - pagina deixada aberta para conclusao manual.",
            "ERROR",
        )
        return False, detalhe


def _tentar_retomar_esaj_atual(driver, entrada, log):
    """Relê a tela e continua o mesmo e-SAJ até o protocolo."""
    url = (driver.current_url or "").lower()
    if (
        "/petpg/peticoes/inicial/" not in url
        and not tj_browser.protocolo_esaj_confirmado(driver)
    ):
        return False, (
            "a tela atual nao e o formulario de Peticao Inicial do e-SAJ; "
            "nenhum documento foi reenviado"
        )
    try:
        return _executar_esaj_ponta_a_ponta(driver, entrada, log)
    except Exception as e:
        return False, eproc_peticionar._mensagem_curta(e)


def _nome_arquivo_aparece_na_tela_pje(driver, caminho):
    """Compara o nome original e o sanitizado com o HTML atual do PJe."""
    nome = os.path.basename(caminho)
    candidatos = {nome, eproc_peticionar._nome_sanitizado(nome)}
    html = pje_peticionar.verificar_minuta._sem_acento(driver.page_source or "").upper()
    return any(
        pje_peticionar.verificar_minuta._sem_acento(candidato).upper() in html
        for candidato in candidatos
    )


def _continuar_pje_da_etapa_atual(driver, entrada, log, tutela_liminar):
    """Executa o restante do wizard a partir da tela que realmente existe.

    Cada volta do loop relê URL + aba ativa. Assim, se o usuario avancar
    manualmente enquanto o robo esta parado, a retomada pula imediatamente
    para a nova etapa e nunca volta aos combos da pagina anterior.
    """
    dados = entrada["dados"]
    arquivos = dados["arquivos_upload"]
    caminho_minuta, caminhos_anexos = arquivos[0], arquivos[1:]

    for _ in range(12):
        etapa = pje_peticionar.detectar_etapa_processo(driver)
        log(f"  PJe: tela atual observada antes da acao: {etapa} ({driver.current_url})")

        if etapa == "dados_iniciais":
            pje_peticionar.preencher_dados_iniciais(
                driver,
                materia_texto=pje_peticionar.MATERIA_PADRAO_LUDOPATIA,
                jurisdicao_texto=dados["cidade"],
                classe_texto=pje_peticionar.CLASSE_PADRAO_LUDOPATIA,
                uf=entrada["uf"],
                cep=dados.get("cep_autor"),
                log=log,
            )
            continue

        if etapa == "assuntos":
            if pje_peticionar.assunto_associado_ja_existe(driver):
                log("  OK: a tela ja possui assunto associado; respeitando o preenchimento existente e seguindo.")
            elif not pje_peticionar.buscar_e_incluir_assunto_ludopatia(driver, log=log):
                raise RuntimeError(
                    "nao consegui incluir nenhum assunto de Jogo/Aposta (tentei varios termos de busca)"
                )
            pje_peticionar._clicar_aba_processo(driver, "PARTES", log=log)
            continue

        if etapa == "partes":
            # Retomada especifica do modal alternativo visto no TJPA.
            if pje_peticionar.modal_pesquisa_endereco_aberto(driver):
                ok = pje_peticionar._adicionar_endereco_via_modal_pesquisa(
                    driver,
                    dados.get("cep_autor"),
                    dados.get("numero_endereco_autor"),
                    dados.get("bairro"),
                    dados.get("logradouro"),
                    log,
                )
                if not ok:
                    raise RuntimeError("modal de endereco continuou sem confirmar a inclusao")
                pje_peticionar.finalizar_cadastro_parte(driver, log=log)

            if pje_peticionar.documento_ja_vinculado_nas_partes(driver, dados["cpf_autor"]):
                log(f"  OK: autor CPF {dados['cpf_autor']} ja esta vinculado; nao vou duplica-lo.")
            else:
                pje_peticionar.adicionar_autor_completo(driver, dados, log=log)

            for cnpj in dados["cnpjs_reus"]:
                if pje_peticionar.documento_ja_vinculado_nas_partes(driver, cnpj):
                    log(f"  OK: reu CNPJ {cnpj} ja esta vinculado; nao vou duplica-lo.")
                    continue
                pje_peticionar.adicionar_reu_pessoa_juridica(
                    driver, pje_peticionar.TIPO_PARTE_REU_PADRAO, cnpj, log=log
                )

            pje_peticionar._clicar_aba_processo(driver, "CARACTERÍSTICAS", log=log)
            continue

        if etapa == "caracteristicas":
            pje_peticionar.preencher_caracteristicas(
                driver, dados["valor_causa"], tutela_liminar=tutela_liminar, log=log
            )
            log("  Pausa de 25s antes de Documentos (servidor do PJe fica instavel com AJAX rapido demais em sequencia).")
            time.sleep(25)
            pje_peticionar._clicar_aba_processo(
                driver, "INCLUIR PETIÇÕES E DOCUMENTOS", log=log
            )
            continue

        if etapa == "documentos":
            # BUG REAL confirmado ao vivo 2026-08-07 (cliente Ramilton
            # Martins Baiao, PJe-TJBA): se a assinatura ja deu certo
            # (mensagem 'Documento(s) assinado(s) com sucesso' na tela) e a
            # retomada cai aqui de novo (ex.: usuario clicou 'Tentar
            # Novamente' enquanto ainda digitava o PIN), NUNCA reclassifica
            # nem reenvia os anexos - so avanca pro protocolo. Reclassificar
            # de novo reCARREGA a aba e perde as marcacoes de Sigiloso (ver
            # ARMADILHA em pje_peticionar.assinar_documentos).
            if pje_peticionar.documentos_ja_assinados(driver):
                log("  OK: documentos ja aparecem assinados ('Documento(s) assinado(s) com sucesso') - "
                    "nao vou reclassificar nem reenviar nada, so avancar pro protocolo.")
                pje_peticionar._clicar_aba_processo(driver, "PROTOCOLAR INICIAL", log=log)
                continue

            if _nome_arquivo_aparece_na_tela_pje(driver, caminho_minuta):
                log("  OK: Peticao Inicial ja aparece na tela; nao vou envia-la novamente.")
            else:
                pje_peticionar.incluir_peticao_inicial_pdf(driver, caminho_minuta, log=log)

            if caminhos_anexos:
                selects_existentes = driver.find_elements(
                    By.CSS_SELECTOR, "select[id$=':tipoDoc']"
                )
                if not selects_existentes:
                    pje_peticionar.incluir_anexos(driver, caminhos_anexos, log=log)
                elif len(selects_existentes) != len(caminhos_anexos):
                    raise RuntimeError(
                        f"PAROU: a tela ja tem {len(selects_existentes)} anexos, mas o cliente possui "
                        f"{len(caminhos_anexos)}. Nao vou reenviar nem duplicar arquivos; conferir manualmente."
                    )
                else:
                    log(f"  OK: os {len(caminhos_anexos)} anexos ja aparecem na tela; nao vou envia-los novamente.")
                pje_peticionar.classificar_anexos(
                    driver, [os.path.basename(c) for c in caminhos_anexos], log=log
                )
            pje_peticionar.assinar_documentos(driver, log=log)

            # Pedido explicito do usuario (2026-08-07): NAO mostrar mais a
            # MessageBox de decisao logo apos clicar em Assinar (isso
            # aparecia junto com a janela nativa de PIN do PJe Office e
            # parecia uma pane do sistema). Em vez disso, espera aqui mesmo
            # (sem bloquear com dialogo) o usuario digitar o PIN e a
            # confirmacao de assinatura aparecer, e ja segue sozinho pro
            # protocolo. So retorna cedo (o que ainda aciona a MessageBox,
            # como rede de seguranca) se a confirmacao realmente nao
            # aparecer dentro do timeout.
            if pje_peticionar.aguardar_documentos_assinados(driver, log=log, timeout=600):
                pje_peticionar._clicar_aba_processo(driver, "PROTOCOLAR INICIAL", log=log)
                continue
            return (
                True,
                "documentos classificados, todos sigilosos e botao ASSINAR DOCUMENTO(S) clicado, mas a "
                "confirmacao de assinatura nao apareceu em 180s (PIN ainda pendente?)",
                None,
            )

        if etapa == "protocolar":
            # Pedido explicito do usuario (2026-08-07): depois que a tela
            # mostrar 'Documento(s) assinado(s) com sucesso', pode ir direto
            # pra PROTOCOLAR INICIAL, resolver o conflito de competencia
            # (sempre 'Cível') e clicar em PROTOCOLAR sozinho, sem
            # MessageBox nenhuma. protocolar_e_confirmar e IDEMPOTENTE (se a
            # tela ja mostrar a confirmacao de um protocolo anterior, so
            # extrai sem clicar de novo).
            dados_protocolo = pje_peticionar.protocolar_e_confirmar(driver, log=log)
            return (
                True,
                f"protocolo confirmado: {dados_protocolo['numero_processo']} ({dados_protocolo['orgao']})",
                dados_protocolo,
            )

        if etapa in {"quadro_avisos", "painel", "fora_wizard"}:
            pje_peticionar.abrir_novo_processo(
                driver, entrada["url"], uf=entrada.get("uf"), log=log
            )
            continue

        raise RuntimeError(
            f"estado atual do PJe nao identificado com seguranca: {driver.current_url}"
        )

    raise RuntimeError("PAROU: o PJe mudou de tela repetidamente sem chegar a Documentos")


def _processar_cliente_pje(driver, entrada, log, ao_concluir_cliente=None):
    """
    Fluxo automatizado do PJe - totalmente validado ao vivo (2026-08-02)
    pro PJe-TJBA (Dados Iniciais/Assuntos/Partes/Caracteristicas/
    Documentos), testado com o cliente Gilson Coelho Nery dos Santos,
    processo real distribuido 8006531-08.2026.8.05.0141 - ver memoria de
    projeto 'pje_tjba_aprendizado'. A partir de 2026-08-02 (pedido
    explicito do usuario) roda pra QUALQUER UF cujo catalogo aponte
    sistema=='pje' (ver abrir_outros_tribunais) - a selecao de Materia/
    Jurisdicao/Classe/Assunto/Tipo da Parte e por TEXTO normalizado (ver
    pje_peticionar._selecionar_texto_normalizado), nao por 'value'
    numerico, entao tende a generalizar mesmo sem validacao individual
    por tribunal. UFs ainda nao confirmadas ao vivo podem ter combos com
    texto diferente do esperado (ex.: comarca com jurisdicao vinculada a
    outro municipio) - nesse caso cai no except abaixo e deixa a pagina
    aberta pra conclusao manual, nunca trava nem adivinha.

    Depois de preencher Documentos, confirma tipos + sigilo e clica em
    'ASSINAR DOCUMENTO(S)' automaticamente. O usuario ainda informa o PIN
    na janela nativa do PJe Office (unica etapa manual restante). A partir
    dai (pedido explicito do usuario, 2026-08-07) segue SOZINHA: espera a
    confirmacao de assinatura, vai pra PROTOCOLAR INICIAL, resolve o
    conflito de competencia (sempre 'Cível') e clica em PROTOCOLAR (ver
    pje_peticionar.protocolar_e_confirmar) - acao irreversivel, mas agora
    autorizada de ponta a ponta, igual eproc/e-SAJ. Em caso de sucesso,
    manda o WhatsApp de "Processo distribuído" (ver
    pje_peticionar.notificar_protocolo_via_whatsapp) e cria
    PROTOCOLADO.txt, igual aos outros fluxos.

    'tutela_liminar' e inferida pelo marcador '[REG]' no nome da pasta do
    cliente (ver memoria 'reg_acordo_checkbox_rule' - bet regulamentada
    costuma pedir tutela de urgencia antecipada) - e uma APROXIMACAO, nao
    uma extracao literal da minuta, entao o log avisa claramente pra
    conferir antes de protocolar.

    Retorna (sucesso: bool, detalhe: str|None, concluido: bool).
    'concluido' e True SO quando o processo foi protocolado de verdade
    E o WhatsApp/PROTOCOLADO.txt ja foram tratados nesta chamada - quem
    chama (abrir_outros_tribunais) pula a MessageBox de decisao nesse
    caso (mesmo padrao ja usado pelo e-SAJ/Projudi). Em qualquer outro
    caso (falha, ou documentos preparados mas ainda esperando o PIN alem
    do timeout), 'concluido' e False e quem chama SEMPRE bloqueia com
    _confirmar_avanco_pje antes de abrir a aba do proximo cliente (regra
    de ouro original, 2026-08-02).
    """
    dados = entrada["dados"]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])

    nome_pasta = os.path.basename(dados["pasta_cliente"].rstrip("/\\"))
    tutela_liminar = "[REG]" in nome_pasta
    log(f"  Tutela/liminar inferida pelo marcador '[REG]' da pasta ({nome_pasta}): {tutela_liminar} - "
        "CONFERIR contra o texto da minuta antes de assinar/protocolar.")

    try:
        sucesso, detalhe, dados_protocolo = _continuar_pje_da_etapa_atual(
            driver, entrada, log, tutela_liminar=tutela_liminar
        )

        if not dados_protocolo:
            log(f"  OK: '{nome_cliente}' - {detalhe}.")
            return sucesso, detalhe, False

        return _concluir_pje_com_sucesso(driver, dados, nome_cliente, dados_protocolo, log, ao_concluir_cliente)
    except Exception as e:
        detalhe = eproc_peticionar._mensagem_curta(e)
        log(
            f"  AVISO: falha no fluxo automatico do PJe para '{nome_cliente}': "
            f"{detalhe} - pagina deixada aberta para conclusao manual.",
            "ERROR",
        )
        return False, detalhe, False


def _concluir_pje_com_sucesso(driver, dados, nome_cliente, dados_protocolo, log, ao_concluir_cliente=None):
    """
    Manda o WhatsApp de "Processo distribuído" e cria PROTOCOLADO.txt
    depois que pje_peticionar.protocolar_e_confirmar ja confirmou o
    protocolo de verdade - mesmo papel de _registrar_conclusao_esaj pro
    e-SAJ. O protocolo em si JA ACONTECEU quando esta funcao e chamada,
    entao mesmo se a notificacao falhar, retorna sucesso=True (o processo
    foi protocolado) mas concluido=False, pra ainda assim bloquear com a
    MessageBox (regra: falha de notificacao nunca finge que o cliente
    esta 100% tratado, mas tambem nunca esconde que o protocolo real
    aconteceu).
    """
    numero_processo = dados_protocolo["numero_processo"]
    orgao = dados_protocolo["orgao"]

    whatsapp_ok = pje_peticionar.notificar_protocolo_via_whatsapp(
        driver, dados, numero_processo, orgao, log=log
    )

    caminho_protocolado = os.path.join(dados["pasta_cliente"], eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO)
    with open(caminho_protocolado, "w", encoding="utf-8") as f:
        f.write(
            f"Processado em {time.strftime('%Y-%m-%d %H:%M:%S')} - TJ{dados['uf']} - protocolado (PJe)\n"
            f"Processo: {numero_processo}\nOrgao: {orgao}\n"
        )
    log(f"  OK: '{eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO}' criado para '{nome_cliente}'.")

    if not whatsapp_ok:
        log(
            f"  ERRO: processo de '{nome_cliente}' foi protocolado (PJe, numero {numero_processo}) e "
            "PROTOCOLADO.txt foi criado, mas o WhatsApp nao confirmou envio; a linha NAO sera pintada de "
            "verde automaticamente.",
            "ERROR",
        )
        return True, f"protocolado ({numero_processo}), mas notificacao de WhatsApp nao confirmada", False

    if not os.path.exists(caminho_protocolado):
        log("  ERRO: PROTOCOLADO.txt nao foi confirmado no disco; linha NAO sera pintada de verde.", "ERROR")
        return True, f"protocolado ({numero_processo}), mas PROTOCOLADO.txt nao confirmado no disco", False

    detalhe = f"protocolo confirmado ({numero_processo}, {orgao}), WhatsApp enviado e PROTOCOLADO.txt criado"
    log(f"  OK: '{nome_cliente}' protocolado (PJe), WhatsApp e PROTOCOLADO.txt confirmados.")
    if ao_concluir_cliente:
        ao_concluir_cliente(nome_cliente)
    return True, detalhe, True


def _concluir_projudigo_com_sucesso(driver, dados, nome_cliente, dados_protocolo, log, ao_concluir_cliente=None):
    """
    Manda o WhatsApp de "Processo distribuído" e cria PROTOCOLADO.txt
    depois que projudi_go_peticionar.processar_cliente_projudi_go ja
    confirmou o protocolo de verdade (tela 'Processo cadastrado com
    sucesso' apos o 'Confirmar' do Passo 3 - CONFIRMADO AO VIVO 2026-08-17
    que esse clique JA distribui o processo, sem 'Protocolar' separado).
    Mesmo papel/mesma cadeia de seguranca de _concluir_pje_com_sucesso -
    o protocolo em si JA ACONTECEU quando esta funcao e chamada, entao
    mesmo se a notificacao falhar, retorna sucesso=True mas concluido=
    False (bloqueia com MessageBox pra nunca esconder que o protocolo
    real ja aconteceu, mesmo com a notificacao falha).
    """
    numero_processo = dados_protocolo["numero_processo"]
    orgao = dados_protocolo["orgao"]

    whatsapp_ok = projudi_go_peticionar.notificar_protocolo_via_whatsapp(
        driver, dados, numero_processo, orgao, log=log
    )

    caminho_protocolado = os.path.join(dados["pasta_cliente"], eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO)
    with open(caminho_protocolado, "w", encoding="utf-8") as f:
        f.write(
            f"Processado em {time.strftime('%Y-%m-%d %H:%M:%S')} - TJ{dados['uf']} - protocolado (Projudi-TJGO)\n"
            f"Processo: {numero_processo}\nJuizo: {orgao}\n"
        )
    log(f"  OK: '{eproc_peticionar.NOME_ARQUIVO_PROTOCOLADO}' criado para '{nome_cliente}'.")

    if not whatsapp_ok:
        log(
            f"  ERRO: processo de '{nome_cliente}' foi protocolado (Projudi-TJGO, numero {numero_processo}) e "
            "PROTOCOLADO.txt foi criado, mas o WhatsApp nao confirmou envio; a linha NAO sera pintada de "
            "verde automaticamente.",
            "ERROR",
        )
        return True, f"protocolado ({numero_processo}), mas notificacao de WhatsApp nao confirmada", False

    if not os.path.exists(caminho_protocolado):
        log("  ERRO: PROTOCOLADO.txt nao foi confirmado no disco; linha NAO sera pintada de verde.", "ERROR")
        return True, f"protocolado ({numero_processo}), mas PROTOCOLADO.txt nao confirmado no disco", False

    detalhe = f"protocolo confirmado ({numero_processo}, {orgao}), WhatsApp enviado e PROTOCOLADO.txt criado"
    log(f"  OK: '{nome_cliente}' protocolado (Projudi-TJGO), WhatsApp e PROTOCOLADO.txt confirmados.")
    if ao_concluir_cliente:
        ao_concluir_cliente(nome_cliente)
    return True, detalhe, True


def _bloquear_ate_decisao(
    pergunta, nome_cliente, sistema, log, perguntar_fallback,
    ao_concluir_cliente=None, ao_retomar=None,
):
    """
    REGRA DE OURO da fila eProc (nunca avancar pro proximo cliente sem
    decisao explicita do usuario) - nucleo compartilhado por
    _resolver_sistema_nao_treinado (sistema nunca automatizado) e
    _confirmar_avanco_pje (sistema automatizado, sucesso OU falha). Mostra
    o MESMO dialogo unico do app (3 botoes - sem "Abrir fallback", a aba ja
    esta aberta) e bloqueia ate o usuario dizer que terminou manualmente,
    pular este cliente, ou sair.

    IMPORTANTE: nenhuma decisao desta funcao pinta a linha de verde.
    "Proximo Cliente" apenas avanca a fila. Verde e exclusivo do protocolo
    confirmado + WhatsApp enviado + PROTOCOLADO.txt criado no fluxo eProc.

    Retorna False se o usuario escolheu "sair" (quem chama deve parar TODO
    o processamento dos demais tribunais, nao so este cliente).
    """
    def _reler_e_atualizar_pergunta(origem):
        """
        Unica porta de retomada para Retry e Voltar para o Robo. Retorna
        (pergunta_atualizada, concluido) - 'concluido' (novo em 2026-08-07)
        e True quando a retomada ja protocolou de verdade (ver
        _tentar_retomar_tela_atual); quem chama deve pular a MessageBox e
        avancar sozinho em vez de perguntar de novo.
        """
        if not ao_retomar:
            detalhe = (
                f"{sistema}: a tela atual foi relida, mas este fluxo nao recebeu "
                "um executor de retomada"
            )
            log(detalhe, "ERROR")
            return (
                f"{detalhe}.\n\nA tela foi mantida e o cliente continua bloqueando a fila.",
                False,
            )
        try:
            recuperou, detalhe, concluido = ao_retomar()
            log(
                f"{origem} do cliente atual: {detalhe}",
                None if recuperou else "ERROR",
            )
            if concluido:
                return detalhe, True
            if recuperou:
                return (
                    f"A tela atual de '{nome_cliente}' foi relida e a automacao continuou: {detalhe}.\n\n"
                    "Revise/protocole o cliente atual. Ele continua bloqueando a fila; somente "
                    "'Proximo Cliente' autoriza abrir o seguinte.",
                    False,
                )
            return (
                f"A tela atual de '{nome_cliente}' foi relida, mas ainda nao foi possivel concluir: "
                f"{detalhe}.\n\nNenhum cliente novo foi aberto. Voce pode tentar novamente, "
                "resolver manualmente, avancar explicitamente ou sair.",
                False,
            )
        except Exception as e:
            detalhe = eproc_peticionar._mensagem_curta(e)
            log(f"{origem} permaneceu no cliente atual: {detalhe}", "ERROR")
            return (
                f"A tela atual de '{nome_cliente}' foi relida, mas a continuacao encontrou outro erro: "
                f"{detalhe}.\n\nA tela foi mantida e nenhum cliente novo foi aberto.",
                False,
            )

    while True:
        decisao = perguntar_fallback(
            pergunta, tem_fallback=False, nome_fallback="__PROXIMO__"
        )

        if decisao == "sair":
            log("Usuario escolheu SAIR durante os demais tribunais - interrompendo TODO o processamento.", "ERROR")
            return False
        if decisao == "proximo":
            log(
                f"Usuario clicou 'Próximo Cliente' para '{nome_cliente}': avancando SEM pintar verde "
                "(nao houve confirmacao de WhatsApp + PROTOCOLADO.txt).",
                "ERROR",
            )
            return True
        if decisao == "retry":
            log(f"'Tentar Novamente' clicado para '{nome_cliente}' - relendo a tela atual.")
            pergunta, concluido = _reler_e_atualizar_pergunta("Retentativa")
            if concluido:
                log(f"OK: '{nome_cliente}' concluido durante a retentativa - avancando sozinho, sem MessageBox.")
                return True
            continue
        if decisao == "manual":
            log(
                f"Cliente '{nome_cliente}' permanece bloqueando a fila. Resolva/posicione a tela e clique "
                "em 'Voltar para o Robô'; isso relera o cliente atual, sem concluir nem abrir o seguinte.",
                "ERROR",
            )
            eproc_peticionar.aguardar_retomada_manual(log)
            pergunta, concluido = _reler_e_atualizar_pergunta("Voltar para o Robo")
            if concluido:
                log(f"OK: '{nome_cliente}' concluido apos 'Voltar para o Robô' - avancando sozinho, sem MessageBox.")
                return True
            continue
        # qualquer outra resposta inesperada - pergunta de novo


def _resolver_sistema_nao_treinado(driver, entrada, log, perguntar_fallback, ao_concluir_cliente=None):
    """
    REGRA DE OURO da fila eProc (nunca avancar pro proximo cliente sem
    decisao explicita do usuario) estendida pra fila "outros" (pedido
    explicito do usuario 2026-07-31): antes, abrir_outros_tribunais so
    abria a aba do PJe/Projudi/etc (sistemas ainda nao treinados pela
    automacao) e ja seguia sozinho pro proximo cliente, sem avisar nem
    bloquear - o usuario relatou ficar "perdido" sobre em qual cliente a
    automacao estava (caso real: abriu todos os PJe's da fila de uma vez
    e foi direto pro e-SAJ). Bloqueia com _bloquear_ate_decisao ate o
    usuario dizer que terminou manualmente, pular este cliente, ou sair.

    Retorna False se o usuario escolheu "sair" (quem chama deve parar
    TODO o processamento dos demais tribunais, nao so este cliente).
    """
    sistema = (entrada.get("site_label") or "sistema").split(".")[0]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(entrada["dados"]["pasta_cliente"])
    pergunta = (
        f"O {sistema} foi aberto para '{nome_cliente}', mas a automacao ainda nao foi treinada pra preencher "
        "esse sistema sozinha - o preenchimento a partir daqui e manual.\n\n"
        "Deseja resolver manualmente (avisar quando terminar), pular este cliente ou sair?"
    )
    return _bloquear_ate_decisao(
        pergunta,
        nome_cliente,
        sistema,
        log,
        perguntar_fallback,
        ao_concluir_cliente,
        ao_retomar=lambda: _tentar_retomar_tela_atual(driver, entrada, log, ao_concluir_cliente),
    )


def _tentar_retomar_pje_atual(driver, entrada, log, ao_concluir_cliente=None):
    """Rele a tela atual e retoma o MESMO processo a partir daquela etapa.

    Retorna (sucesso, detalhe, concluido) - 'concluido' vem direto de
    _processar_cliente_pje (True so quando o protocolo real + WhatsApp +
    PROTOCOLADO.txt ja foram confirmados nesta retomada).
    """
    etapa = pje_peticionar.detectar_etapa_processo(driver)
    log(f"  RETOMADA PJe: etapa observada antes de qualquer acao: {etapa} ({driver.current_url})")

    etapas_seguras = {
        "quadro_avisos", "painel", "dados_iniciais", "assuntos", "partes",
        "caracteristicas", "documentos", "protocolar",
    }
    if etapa not in etapas_seguras:
        return False, (
            f"tela atual classificada como '{etapa}'; nenhuma acao foi feita e "
            "o cliente continua bloqueando a fila"
        ), False

    sucesso, detalhe, concluido = _processar_cliente_pje(driver, entrada, log, ao_concluir_cliente)
    return sucesso, detalhe or f"fluxo PJe retomado a partir de '{etapa}'", concluido


def _tentar_retomar_tela_atual(driver, entrada, log, ao_concluir_cliente=None):
    """Despacha a retomada SEMPRE pelo conteudo/URL que existem agora.

    Esta e a regra comum a qualquer tribunal. O sistema salvo na fila e
    apenas informativo; a decisao principal vem da tela atual, pois o usuario
    pode ter navegado manualmente para outra etapa ou para um fallback.

    Retorna (sucesso, detalhe, concluido) - 'concluido' (novo em 2026-08-07)
    e True quando o Projudi OU o PJe protocolaram de verdade nesta retomada
    (mesmo criterio do caminho de primeira tentativa): permite que
    _bloquear_ate_decisao pule a MessageBox de confirmacao e avance sozinho
    pro proximo cliente, em vez de perguntar "Revise/protocole" pra um
    cliente que ja esta 100% concluido. e-SAJ/eproc continuam sempre com
    concluido=False aqui - a retomada deles usa maquinas de estado
    proprias que ja tratam sucesso por outro caminho (nao passam por este
    despachante universal).
    """
    url = driver.current_url or ""
    url_lower = url.lower()
    titulo = driver.title or ""
    sistema_fila = (entrada.get("sistema") or entrada.get("site_label") or "").lower()
    log(
        f"  OBSERVADOR UNIVERSAL: lendo tela atual antes de retomar: "
        f"titulo='{titulo}', url='{url}'."
    )

    if "/petpg/peticoes/inicial/" in url_lower or "e-saj" in titulo.lower():
        sucesso, detalhe = _tentar_retomar_esaj_atual(driver, entrada, log)
        return sucesso, detalhe, False

    if "/pje/" in url_lower:
        etapa = pje_peticionar.detectar_etapa_processo(driver)
        if etapa == "fora_wizard":
            return False, (
                f"PJe relido na tela '{titulo}', fora do wizard de Cadastro; "
                "nenhuma etapa anterior foi repetida"
            ), False
        sucesso, detalhe, concluido = _tentar_retomar_pje_atual(driver, entrada, log, ao_concluir_cliente)
        return sucesso, detalhe, concluido

    if "projudi.tjgo" in url_lower or sistema_fila == "projudi-tjgo":
        # Projudi-TJGO (software DIFERENTE do Projudi-TJPR - ver nota no
        # topo de projudi_go_peticionar.py) - checado ANTES do bloco
        # generico "projudi" abaixo, senao cairia por engano na logica do
        # TJPR (ids/fluxo incompativeis) so por url_lower conter a
        # substring "projudi". Retomada ainda NAO implementada pro
        # Projudi-TJGO (ver processar_cliente_projudi_go - nao ha maquina
        # de estados por etapa ainda) - nunca repete acao nenhuma aqui,
        # so avisa.
        return False, (
            "Projudi-TJGO relido - retomada automatica ainda nao implementada "
            "(ver orquestrador_eproc._tentar_retomar_tela_atual). Nenhuma acao anterior foi repetida."
        ), False

    if "projudi" in url_lower or "projudi" in sistema_fila or "pjd" in sistema_fila:
        dados = entrada["dados"]
        nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
        try:
            projudi_peticionar.entrar_no_projudi(driver, dados.get("uf"), log)
            projudi_peticionar.preencher_ate_final_da_etapa_4(driver, dados, log)
            projudi_peticionar.continuar_ate_protocolo(driver, dados, log)
            _concluir_projudi_com_sucesso(driver, dados, entrada, nome_cliente, log, ao_concluir_cliente)
            return True, "Projudi retomado pela tela atual e protocolado ate o fim.", True
        except Exception as exc:
            # Pedido explicito do usuario 2026-08-05: a mensagem curta
            # ("Message:.") que aparece na caixa de decisao nao tem
            # informacao suficiente pra achar a causa raiz sem reconectar ao
            # vivo via CDP toda vez. Traceback completo vai SO pro arquivo
            # dedicado (nunca pro Memo/log.txt) - ver _registrar_traceback_completo.
            _registrar_traceback_completo(f"Retomada do Projudi para '{dados.get('pasta_cliente', '?')}'")
            log(f"  AVISO: traceback completo desta falha gravado em '{ARQUIVO_ERROS_DETALHADOS}'.")
            return False, (
                "Projudi releu a tela atual e permaneceu no mesmo cliente: "
                f"{eproc_peticionar._mensagem_curta(exc)}"
            ), False

    if "eproc" in url_lower:
        etapa = eproc_peticionar.detectar_etapa_atual(driver)
        return False, (
            f"eProc relido na etapa {etapa or 'nao identificada'}; o fluxo eProc usa "
            "sua propria maquina de estados e nao repetiu a etapa anterior"
        ), False

    if sistema_fila == "eproc":
        etapa = eproc_peticionar.detectar_etapa_atual(driver)
        return False, f"eProc relido na etapa {etapa or 'nao identificada'}; nenhuma etapa anterior foi repetida", False

    return False, (
        f"tela relida, mas o sistema nao foi reconhecido: titulo='{titulo}', url='{url}'. "
        "Nenhuma acao anterior foi repetida"
    ), False


def _confirmar_avanco_pje(driver, entrada, log, perguntar_fallback, sucesso, detalhe_erro=None, ao_concluir_cliente=None):
    """
    MESMA regra de ouro aplicada ao fluxo AUTOMATIZADO do PJe (diferente de
    _resolver_sistema_nao_treinado, que e so pro fluxo manual generico):
    bloqueia antes de abrir a aba do proximo cliente, mas SO quando o
    cliente atual NAO terminou 100% concluido (protocolo automatico
    falhou, ou a confirmacao de assinatura/PIN nao apareceu dentro do
    timeout - ver _processar_cliente_pje/concluido). Pedido explicito do
    usuario 2026-08-02: depois de ampliar _processar_cliente_pje pra
    rodar em qualquer UF, varias UFs ainda nao validadas falharam em
    sequencia (TJPB deu erro no clique de Incluir) e o app seguiu direto
    pro proximo cliente (TJRN) sem pausar, abrindo aba atras de aba e
    pedindo PIN de certificado de varios tribunais um atras do outro sem
    intervalo - o usuario descreveu como "abrindo loucamente todos os
    PJes... o app ficou completamente maluco". Quando o protocolo real +
    WhatsApp + PROTOCOLADO.txt ja foram confirmados nesta mesma chamada
    (concluido=True), quem chama (abrir_outros_tribunais) nem invoca esta
    funcao - avanca sozinho, igual eProc/e-SAJ.

    Retorna False se o usuario escolheu "sair".
    """
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(entrada["dados"]["pasta_cliente"])
    if sucesso:
        pergunta = (
            f"Peticao do PJe preparada para '{nome_cliente}', mas a confirmacao de assinatura/protocolo "
            "automatico ainda nao chegou (PIN pendente ou etapa travada nessa aba).\n\n"
            "Resolva manualmente NESSA aba (assinar/protocolar), avise quando terminar, pule pro proximo "
            "cliente ou saia."
        )
    else:
        pergunta = (
            f"Falha no preenchimento automatico do PJe para '{nome_cliente}': {detalhe_erro}\n\n"
            "A pagina foi deixada aberta para conclusao manual. Resolver manualmente (avisar quando terminar), "
            "pular este cliente ou sair?"
        )
    return _bloquear_ate_decisao(
        pergunta,
        nome_cliente,
        "PJe",
        log,
        perguntar_fallback,
        ao_concluir_cliente,
        ao_retomar=lambda: _tentar_retomar_tela_atual(driver, entrada, log, ao_concluir_cliente),
    )


def abrir_outros_tribunais(fila_outros, driver_holder, log, perguntar_fallback, ao_focar_cliente=None, ao_concluir_cliente=None):
    """
    Depois de terminar TODA a fila eProc, processa um cliente por vez dos
    demais sistemas (e-SAJ, PJe, PJD/Projudi etc.). Pro e-SAJ (treinado -
    ver _processar_cliente_esaj), pro Projudi (treinado - ver
    projudi_peticionar.continuar_ate_protocolo, ligado ao orquestrador em
    2026-08-06) e pro PJe em QUALQUER UF (treinado - ver
    _processar_cliente_pje, protocolo automatico ligado 2026-08-07), roda
    o fluxo automatico completo ate PROTOCOLAR sozinho, manda o WhatsApp
    de "Processo distribuído" e cria PROTOCOLADO.txt - a UNICA pausa
    manual restante em qualquer um desses tres e o PIN nativo do
    certificado/token na hora de assinar os documentos (usuario precisa
    estar por perto nesse ponto especifico). Pros demais sistemas (Portal
    do Advogado etc., ainda nao treinados), navega ate a URL de login e
    BLOQUEIA (ver _resolver_sistema_nao_treinado) ate o usuario dizer que
    terminou manualmente, pular, ou sair - nunca avanca sozinho. Nos
    fluxos automaticos, uma MessageBox SO bloqueia o avanco pro proximo
    cliente quando ele NAO terminou 100% concluido (falha real, ou ainda
    esperando o PIN alem do timeout) - com sucesso completo (protocolo +
    WhatsApp + PROTOCOLADO.txt confirmados), avanca sozinho pro proximo
    cliente sem perguntar, igual eProc.
    'ao_focar_cliente(nome_cliente)', se fornecido, e chamado antes de
    processar cada cliente (ver processar_fila_eproc).

    Retorna True se o usuario escolheu 'Sair' em algum ponto (interrompeu
    o processamento dos demais tribunais), False se terminou a fila
    inteira normalmente.
    """
    log("=" * 70)
    log(f"PASSO 9 - Processando {len(fila_outros)} cliente(s) dos demais sistemas (nao-eProc).")

    if not fila_outros:
        log("OK: nenhum cliente na fila de outros sistemas.")
        return False

    if driver_holder.get("driver") is None:
        driver_holder["driver"] = tj_browser.conectar_chrome(log=log)
    driver = driver_holder["driver"]

    for idx, entrada in enumerate(fila_outros, 1):
        controle_execucao.verificar_pausa()
        dados = entrada["dados"]
        nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
        log(f"  [{idx}/{len(fila_outros)}] Abrindo aba para '{nome_cliente}' (TJ{entrada['uf']}, {entrada['site_label']})...")

        if ao_focar_cliente:
            ao_focar_cliente(nome_cliente)

        if entrada.get("sistema") == "e-saj":
            sucesso_esaj, detalhe_esaj = _processar_cliente_esaj(driver, entrada, log)
            if sucesso_esaj:
                if ao_concluir_cliente:
                    ao_concluir_cliente(nome_cliente)
                log(f"  OK: '{nome_cliente}' protocolado (e-SAJ), WhatsApp e PROTOCOLADO.txt confirmados - "
                    "fechando aba e avançando automaticamente (sem perguntar).")
                _fechar_aba_atual_com_seguranca(driver, log)
                continue

            pergunta_esaj = (
                f"Falha no e-SAJ para '{nome_cliente}': {detalhe_esaj}. A aba permanece aberta."
                "\n\nResolver manualmente mantém este cliente bloqueando a fila. "
                "Somente 'Próximo Cliente' autoriza abrir o seguinte."
            )
            if not _bloquear_ate_decisao(
                pergunta_esaj,
                nome_cliente,
                "e-SAJ",
                log,
                perguntar_fallback,
                ao_concluir_cliente,
                ao_retomar=lambda: _tentar_retomar_tela_atual(driver, entrada, log, ao_concluir_cliente),
            ):
                return True
            _fechar_aba_atual_com_seguranca(driver, log)
            continue

        if entrada.get("sistema") == "pje":
            # Fluxo automatico do PJe roda pra QUALQUER UF (pedido explicito
            # do usuario 2026-08-02: "Vamos completar PJe pelo programa
            # hoje") - so o TJBA foi validado ao vivo ate agora, mas o
            # preenchimento e por TEXTO normalizado (ver
            # pje_peticionar._selecionar_texto_normalizado), nao por 'value'
            # numerico, entao a mesma logica tende a funcionar nos demais
            # tribunais PJe sem mudanca de codigo. Falha graciosamente (try/
            # except dentro de _processar_cliente_pje) se algum combo/tela
            # for diferente na UF - loga AVISO e deixa a pagina aberta pra
            # conclusao manual, nunca trava nem avanca com dado errado.
            try:
                driver.switch_to.new_window("tab")
                driver.get(entrada["url"])
            except UnexpectedAlertPresentException:
                pass
            except Exception as e:
                log(f"  ERRO: nao consegui abrir aba do PJe para '{nome_cliente}': {eproc_peticionar._mensagem_curta(e)}", "ERROR")
                continue

            _fechar_alerta_se_houver(driver, log)
            clicar_certificado_digital(driver, log)
            aguardar_login_advogado_pje(driver, log)

            sucesso, detalhe_erro, concluido = _processar_cliente_pje(driver, entrada, log, ao_concluir_cliente)
            if concluido:
                # Pedido explicito do usuario (2026-08-07): quando o
                # protocolo do PJe ja foi confirmado de verdade e o
                # WhatsApp/PROTOCOLADO.txt ja foram tratados nesta mesma
                # chamada, avanca sozinho pro proximo cliente - mesmo
                # padrao ja usado pelo e-SAJ (_processar_cliente_esaj)
                # acima. So bloqueia com a MessageBox (regra de ouro
                # original, 2026-08-02) quando o cliente NAO estiver
                # 100% concluido (falha, ou ainda esperando o PIN).
                log(f"  OK: '{nome_cliente}' protocolado (PJe), WhatsApp e PROTOCOLADO.txt confirmados - "
                    "avançando automaticamente (sem perguntar).")
                _fechar_aba_atual_com_seguranca(driver, log)
                continue

            # NUNCA abre a aba do proximo cliente sem decisao explicita do
            # usuario quando o cliente NAO esta 100% concluido - regra de
            # ouro reforcada 2026-08-02 depois de UFs sem validacao previa
            # falharem em sequencia e o app abrir varias abas/pedir PIN de
            # certificado sem pausar entre clientes.
            if not _confirmar_avanco_pje(driver, entrada, log, perguntar_fallback, sucesso, detalhe_erro, ao_concluir_cliente):
                return True
            continue

        try:
            driver.switch_to.new_window("tab")
            driver.get(entrada["url"])
        except UnexpectedAlertPresentException:
            pass
        except Exception as e:
            log(f"  ERRO: nao consegui abrir aba para '{nome_cliente}': {eproc_peticionar._mensagem_curta(e)}", "ERROR")
            continue

        _fechar_alerta_se_houver(driver, log)

        if (entrada.get("sistema") or "").strip().lower() in ("projudi", "pjd"):
            try:
                projudi_peticionar.entrar_no_projudi(driver, dados.get("uf"), log)
                projudi_peticionar.preencher_ate_final_da_etapa_4(driver, dados, log)
                projudi_peticionar.continuar_ate_protocolo(driver, dados, log)
                sucesso_projudi = True
            except Exception as exc:
                sucesso_projudi = False
                detalhe_projudi = eproc_peticionar._mensagem_curta(exc)
                _registrar_traceback_completo(f"Primeira tentativa do Projudi para '{nome_cliente}'")
                log(f"  AVISO: traceback completo desta falha gravado em '{ARQUIVO_ERROS_DETALHADOS}'.")

            if sucesso_projudi:
                _concluir_projudi_com_sucesso(driver, dados, entrada, nome_cliente, log, ao_concluir_cliente)
                continue

            pergunta_projudi = (
                f"O Projudi parou com segurança para '{nome_cliente}': {detalhe_projudi}."
                "\n\nResolver manualmente mantém este cliente bloqueando a fila. "
                "Somente 'Próximo Cliente' autoriza abrir o seguinte."
            )
            if not _bloquear_ate_decisao(
                pergunta_projudi,
                nome_cliente,
                "Projudi",
                log,
                perguntar_fallback,
                ao_concluir_cliente,
                ao_retomar=lambda: _tentar_retomar_tela_atual(driver, entrada, log, ao_concluir_cliente),
            ):
                return True
            _fechar_aba_atual_com_seguranca(driver, log)
            continue

        if (entrada.get("sistema") or "").strip().lower() == "projudi-tjgo":
            # CONFIRMADO AO VIVO 2026-08-17 (cliente Weder Carlos Leal
            # Bernardo, processo 5770988-84.2026.8.09.0129): o 'Confirmar'
            # do Passo 3 do Projudi-TJGO JA DISTRIBUI o processo de
            # verdade - nao existe um 'Protocolar' separado depois, como
            # no PJe/e-SAJ (ver projudi_go_peticionar.
            # processar_cliente_projudi_go). A partir de agora protocola
            # sozinho: em sucesso, manda WhatsApp + cria PROTOCOLADO.txt
            # (_concluir_projudigo_com_sucesso) e avanca sem bloquear com
            # MessageBox, mesmo padrao ja usado pelo PJe/e-SAJ. So
            # bloqueia (revisao manual) se alguma etapa falhar antes do
            # protocolo, ou se a notificacao/PROTOCOLADO.txt falharem
            # DEPOIS do protocolo real - nunca finge sucesso.
            concluido = False
            try:
                confirmacao = projudi_go_peticionar.processar_cliente_projudi_go(driver, dados, log)
                _sucesso, detalhe_projudi_go, concluido = _concluir_projudigo_com_sucesso(
                    driver, dados, nome_cliente, confirmacao, log, ao_concluir_cliente
                )
            except Exception as exc:
                detalhe_projudi_go = eproc_peticionar._mensagem_curta(exc)
                _registrar_traceback_completo(f"Projudi-TJGO para '{nome_cliente}'")
                log(f"  AVISO: traceback completo desta falha gravado em '{ARQUIVO_ERROS_DETALHADOS}'.")

            if concluido:
                log(f"  OK: '{nome_cliente}' protocolado (Projudi-TJGO), WhatsApp e PROTOCOLADO.txt "
                    "confirmados - avançando automaticamente (sem perguntar).")
                _fechar_aba_atual_com_seguranca(driver, log)
                continue

            pergunta_projudi_go = (
                f"Projudi-TJGO - '{nome_cliente}': {detalhe_projudi_go}"
                "\n\nRevise a aba aberta. Somente 'Próximo Cliente' autoriza abrir o seguinte."
            )
            if not _bloquear_ate_decisao(
                pergunta_projudi_go,
                nome_cliente,
                "Projudi-TJGO",
                log,
                perguntar_fallback,
                ao_concluir_cliente=None,
            ):
                return True
            _fechar_aba_atual_com_seguranca(driver, log)
            continue

        if not _resolver_sistema_nao_treinado(driver, entrada, log, perguntar_fallback, ao_concluir_cliente):
            return True

    log("OK: fila dos demais tribunais concluida.")
    return False
