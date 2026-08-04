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
import os
import time

import telegram_alertas
import tj_browser
import eproc_peticionar
import pje_peticionar
from selenium.common.exceptions import UnexpectedAlertPresentException
from selenium.webdriver.common.by import By

_MAIUSCULAS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MINUSCULAS = "abcdefghijklmnopqrstuvwxyz"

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
            continue

        if decisao == "manual":
            log("Aguardando ajuste manual no fallback e clique em 'Voltar para o Robô'...", "ERROR")
            eproc_peticionar.aguardar_retomada_manual(log)
            log("OK: relendo o mesmo cliente no fallback; nao foi marcado como concluido.")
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
                if not eproc_peticionar.preencher_etapa2(driver):
                    raise RuntimeError(
                        f"nao consegui incluir o assunto ('{eproc_peticionar.TEXTO_ASSUNTO}', "
                        f"'{eproc_peticionar.TEXTO_ASSUNTO_FALLBACK}' nem "
                        f"'{eproc_peticionar.TEXTO_ASSUNTO_FALLBACK_2}') ou avancar da etapa 2/5"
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

            # Antes de incomodar o usuario, observa onde o navegador
            # realmente ficou e tenta novamente ao menos tres vezes. Se a
            # acao falhou no Python mas a pagina avancou, retoma da nova
            # etapa em vez de repetir a anterior e duplicar dados.
            if not finalizacao_iniciada and falhas_automaticas < TENTATIVAS_AUTOMATICAS_ETAPA:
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


def _processar_cliente_esaj(driver, entrada, log):
    """
    Unico sistema da fila "outros" ja treinado e validado ao vivo (ver
    tj_browser.logar_e_criar_peticao_inicial_esaj/enviar_e_classificar_documentos_esaj
    e memoria de projeto 'pin-certificado-automatico'): login por
    certificado+PIN automatico, cria a Peticao Inicial de 1o Grau, envia e
    classifica os documentos da pasta do cliente. Para ai de proposito -
    a automacao NUNCA clica em Protocolar, entao nao ha bloqueio/dialogo
    aqui (diferente do eProc): so deixa a peticao pronta pra revisao e
    segue pro proximo cliente da fila.
    """
    dados = entrada["dados"]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
    try:
        tj_browser.logar_e_criar_peticao_inicial_esaj(
            driver, entrada["url"], tj_browser.NOME_CERTIFICADO_PADRAO, log=log
        )
        tj_browser.enviar_e_classificar_documentos_esaj(driver, dados["pasta_cliente"], log=log)
        log(f"  OK: peticao inicial do e-SAJ pronta para '{nome_cliente}' - revisar e protocolar manualmente.")
        return True, None
    except Exception as e:
        detalhe = eproc_peticionar._mensagem_curta(e)
        log(
            f"  AVISO: falha no fluxo automatico do e-SAJ para '{nome_cliente}': "
            f"{detalhe} - pagina deixada aberta para conclusao manual.",
            "ERROR",
        )
        return False, detalhe


def _processar_cliente_pje(driver, entrada, log):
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

    PARA DE PROPOSITO antes de Assinar Documentos/Protocolar (mesma
    filosofia do e-SAJ - ver _processar_cliente_esaj, mais conservadora
    que o eproc que protocola sozinho na fila): NUNCA clica em 'Assinar
    documento(s)' automaticamente (essa acao depende do PJe Office, um app
    desktop local com janela nativa de PIN propria - o clique via Selenium
    NUNCA foi confirmado funcionando de ponta a ponta, so o clique MANUAL
    do usuario funcionou no teste de hoje - ver
    pje_peticionar.assinar_documentos) nem em 'Protocolar' (a tela pode
    exigir resolver um conflito de competencia, decisao humana - ver
    pje_peticionar.resolver_conflito_competencia). Deixa a peticao pronta
    com Dados Iniciais/Assuntos/Partes/Caracteristicas/Documentos
    preenchidos, pro advogado assinar (PJe Office) e protocolar
    manualmente.

    'tutela_liminar' e inferida pelo marcador '[REG]' no nome da pasta do
    cliente (ver memoria 'reg_acordo_checkbox_rule' - bet regulamentada
    costuma pedir tutela de urgencia antecipada) - e uma APROXIMACAO, nao
    uma extracao literal da minuta, entao o log avisa claramente pra
    conferir antes de protocolar.

    Retorna (sucesso: bool, detalhe_erro: str|None) - NUNCA decide sozinha
    se deve avancar pro proximo cliente: quem chama (abrir_outros_tribunais)
    SEMPRE bloqueia com _confirmar_avanco_pje depois desta chamada, sucesso
    ou falha, pra nunca abrir a aba do proximo cliente do PJe sem decisao
    explicita do usuario (pedido explicito 2026-08-02, depois de UFs sem
    validacao previa falharem em sequencia e o app abrir varias abas/pedir
    PIN de certificado de varios tribunais sem pausar entre clientes).
    """
    dados = entrada["dados"]
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])

    nome_pasta = os.path.basename(dados["pasta_cliente"].rstrip("/\\"))
    tutela_liminar = "[REG]" in nome_pasta
    log(f"  Tutela/liminar inferida pelo marcador '[REG]' da pasta ({nome_pasta}): {tutela_liminar} - "
        "CONFERIR contra o texto da minuta antes de assinar/protocolar.")

    try:
        pje_peticionar.abrir_novo_processo(
            driver, entrada["url"], uf=entrada.get("uf"), log=log
        )

        pje_peticionar.preencher_dados_iniciais(
            driver,
            materia_texto=pje_peticionar.MATERIA_PADRAO_LUDOPATIA,
            jurisdicao_texto=dados["cidade"],
            classe_texto=pje_peticionar.CLASSE_PADRAO_LUDOPATIA,
            uf=entrada["uf"],
            log=log,
        )

        # Tenta VARIOS termos de busca (Dano material -> Jogo e aposta ->
        # Jogo) antes de desistir - a arvore de Assuntos varia por
        # tribunal, nunca trava na 1a tentativa (pedido explicito do
        # usuario 2026-08-03, ver pje_peticionar.buscar_e_incluir_assunto_ludopatia).
        if not pje_peticionar.buscar_e_incluir_assunto_ludopatia(driver, log=log):
            raise RuntimeError("nao consegui incluir nenhum assunto de Jogo/Aposta (tentei varios termos de busca)")

        pje_peticionar.adicionar_autor_completo(driver, dados, log=log)

        for cnpj in dados["cnpjs_reus"]:
            pje_peticionar.adicionar_reu_pessoa_juridica(driver, pje_peticionar.TIPO_PARTE_REU_PADRAO, cnpj, log=log)

        pje_peticionar.preencher_caracteristicas(driver, dados["valor_causa"], tutela_liminar=tutela_liminar, log=log)

        # MISTERIO RESOLVIDO AO VIVO 2026-08-03: o crash "Unhandled or
        # Wrapper Exception" que aparecia em pontos DIFERENTES a cada
        # execucao (Peticao Inicial, Anexos, ou so na classificacao) nao
        # era um bug de codigo - era o servidor do PJe-TJBA ficando
        # instavel apos uma sequencia MUITO rapida e ininterrupta de AJAX
        # ao longo de varias abas seguidas (Dados Iniciais->Assunto->
        # Partes->2 Reus->Caracteristicas, tudo em ~1 minuto). O caso
        # original do Gilson (feito manualmente, ritmo humano) nunca bateu
        # nisso; testes ao vivo confirmaram que dar um respiro real aqui
        # (nao so os poucos segundos que ja existiam entre acoes
        # individuais) resolve de vez - ver memoria de projeto
        # 'pje_tjba_aprendizado'.
        log("  Pausa de 25s antes de Documentos (servidor do PJe fica instavel com AJAX rapido demais em sequencia).")
        time.sleep(25)

        arquivos = dados["arquivos_upload"]
        caminho_minuta, caminhos_anexos = arquivos[0], arquivos[1:]
        pje_peticionar.incluir_peticao_inicial_pdf(driver, caminho_minuta, log=log)
        if caminhos_anexos:
            pje_peticionar.incluir_anexos(driver, caminhos_anexos, log=log)
            pje_peticionar.classificar_anexos(driver, [os.path.basename(c) for c in caminhos_anexos], log=log)

        log(
            f"  OK: peticao do PJe pronta para '{nome_cliente}' - assinar (PJe Office, com o usuario preenchendo "
            "o PIN) e protocolar manualmente (a automacao nunca faz isso sozinha)."
        )
        return True, None
    except Exception as e:
        detalhe = eproc_peticionar._mensagem_curta(e)
        log(
            f"  AVISO: falha no fluxo automatico do PJe para '{nome_cliente}': "
            f"{detalhe} - pagina deixada aberta para conclusao manual.",
            "ERROR",
        )
        return False, detalhe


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
            if ao_retomar:
                try:
                    recuperou, detalhe = ao_retomar()
                    log(f"Retentativa no cliente atual: {detalhe}", None if recuperou else "ERROR")
                except Exception as e:
                    log(
                        f"Retentativa permaneceu no cliente atual: {eproc_peticionar._mensagem_curta(e)}",
                        "ERROR",
                    )
            else:
                log("Este sistema ainda nao tem retomada automatica segura; tela mantida para nova decisao.", "ERROR")
            continue
        if decisao == "manual":
            log(
                f"Cliente '{nome_cliente}' permanece bloqueando a fila. Resolva/posicione a tela e clique "
                "em 'Voltar para o Robô'; isso relera o cliente atual, sem concluir nem abrir o seguinte.",
                "ERROR",
            )
            eproc_peticionar.aguardar_retomada_manual(log)
            if ao_retomar:
                try:
                    recuperou, detalhe = ao_retomar()
                    log(f"Retomada do cliente atual: {detalhe}", None if recuperou else "ERROR")
                except Exception as e:
                    log(
                        f"Retomada permaneceu no cliente atual: {eproc_peticionar._mensagem_curta(e)}",
                        "ERROR",
                    )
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
    return _bloquear_ate_decisao(pergunta, nome_cliente, sistema, log, perguntar_fallback, ao_concluir_cliente)


def _tentar_retomar_pje_atual(driver, entrada, log):
    """Retoma somente estados PJe conhecidos e seguros, sem criar duplicata."""
    dados = entrada["dados"]
    url = driver.current_url

    # TJMA: falhou na cascata antes de clicar Incluir/criar o processo.
    # Reexecutar o fluxo e seguro porque ainda nao existe idProcesso.
    if "Processo/cadastrar.seam" in url and "Processo/update.seam" not in url:
        sucesso, detalhe = _processar_cliente_pje(driver, entrada, log)
        return sucesso, detalhe or "fluxo PJe retomado desde Dados Iniciais"

    # TJPA: falhou dentro do modal de pesquisa de endereco do autor. Retoma
    # exatamente o modal aberto, inclui o endereco e vincula o autor; nao
    # reinicia Dados Iniciais/Assunto e nao duplica processo ou parte.
    modal_endereco = driver.find_elements(
        By.XPATH,
        "//div[contains(@id,'mpSelecionadorFrom')]//*[contains(normalize-space(.),'PESQUISAR ENDEREÇO')]",
    )
    if any(e.is_displayed() for e in modal_endereco):
        ok = pje_peticionar._adicionar_endereco_via_modal_pesquisa(
            driver,
            dados.get("cep_autor"),
            dados.get("numero_endereco_autor"),
            dados.get("bairro"),
            dados.get("logradouro"),
            log,
        )
        if not ok:
            return False, "modal de endereço continuou sem confirmar a inclusão"
        pje_peticionar.finalizar_cadastro_parte(driver, log=log)
        return True, "endereço do autor incluído e autor vinculado; cliente permanece aberto para continuar/revisar"

    return False, (
        "estado atual do PJe ainda não possui retomada automática segura; "
        "nenhuma tela nova foi aberta e o cliente continua bloqueando a fila"
    )


def _confirmar_avanco_pje(driver, entrada, log, perguntar_fallback, sucesso, detalhe_erro=None, ao_concluir_cliente=None):
    """
    MESMA regra de ouro aplicada ao fluxo AUTOMATIZADO do PJe (diferente de
    _resolver_sistema_nao_treinado, que e so pro fluxo manual generico):
    bloqueia depois de CADA cliente do PJe, sucesso ou falha, antes de
    abrir a aba do proximo. Pedido explicito do usuario 2026-08-02: depois
    de ampliar _processar_cliente_pje pra rodar em qualquer UF, varias UFs
    ainda nao validadas falharam em sequencia (TJPB deu erro no clique de
    Incluir) e o app seguiu direto pro proximo cliente (TJRN) sem pausar,
    abrindo aba atras de aba e pedindo PIN de certificado de varios
    tribunais um atras do outro sem intervalo - o usuario descreveu como
    "abrindo loucamente todos os PJes... o app ficou completamente maluco".
    Mesmo no caminho de SUCESSO isso importa: a peticao fica pronta mas
    ainda precisa ser assinada (PJe Office) e protocolada manualmente
    NAQUELA aba antes de qualquer aba nova ser aberta.

    Retorna False se o usuario escolheu "sair".
    """
    nome_cliente = eproc_peticionar._nome_cliente_da_pasta(entrada["dados"]["pasta_cliente"])
    if sucesso:
        pergunta = (
            f"Peticao do PJe preenchida para '{nome_cliente}' - falta assinar (PJe Office) e protocolar "
            "manualmente NESSA aba antes de eu continuar.\n\n"
            "Avisar quando terminar, pular pro proximo cliente ou sair?"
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
        ao_retomar=lambda: _tentar_retomar_pje_atual(driver, entrada, log),
    )


def abrir_outros_tribunais(fila_outros, driver_holder, log, perguntar_fallback, ao_focar_cliente=None, ao_concluir_cliente=None):
    """
    Depois de terminar TODA a fila eProc, processa um cliente por vez dos
    demais sistemas (e-SAJ, PJe, PJD/Projudi etc.). Pro e-SAJ (treinado -
    ver _processar_cliente_esaj) e pro PJe, em QUALQUER UF (ver
    _processar_cliente_pje), roda o fluxo automatico completo de
    login+criacao da peticao+upload/classificacao de documentos, parando
    antes de Assinar/Protocolar pra revisao humana. Pros demais sistemas
    (Projudi, Portal do Advogado etc., ainda nao treinados), navega ate a
    URL de login e BLOQUEIA (ver _resolver_sistema_nao_treinado) ate o
    usuario dizer que terminou manualmente, pular, ou sair - nunca avanca
    sozinho.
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
        dados = entrada["dados"]
        nome_cliente = eproc_peticionar._nome_cliente_da_pasta(dados["pasta_cliente"])
        log(f"  [{idx}/{len(fila_outros)}] Abrindo aba para '{nome_cliente}' (TJ{entrada['uf']}, {entrada['site_label']})...")

        if ao_focar_cliente:
            ao_focar_cliente(nome_cliente)

        if entrada.get("sistema") == "e-saj":
            sucesso_esaj, detalhe_esaj = _processar_cliente_esaj(driver, entrada, log)
            pergunta_esaj = (
                f"Peticao do e-SAJ preparada para '{nome_cliente}'. Revise e protocole nessa aba."
                if sucesso_esaj else
                f"Falha no e-SAJ para '{nome_cliente}': {detalhe_esaj}. A aba permanece aberta."
            )
            pergunta_esaj += (
                "\n\nResolver manualmente mantém este cliente bloqueando a fila. "
                "Somente 'Próximo Cliente' autoriza abrir o seguinte."
            )
            if not _bloquear_ate_decisao(
                pergunta_esaj, nome_cliente, "e-SAJ", log, perguntar_fallback, ao_concluir_cliente
            ):
                return True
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

            sucesso, detalhe_erro = _processar_cliente_pje(driver, entrada, log)
            # NUNCA abre a aba do proximo cliente sem decisao explicita do
            # usuario, sucesso ou falha (ver _confirmar_avanco_pje) - regra
            # de ouro reforcada 2026-08-02 depois de UFs sem validacao
            # previa falharem em sequencia e o app abrir varias abas/pedir
            # PIN de certificado sem pausar entre clientes.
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

        if not _resolver_sistema_nao_treinado(driver, entrada, log, perguntar_fallback, ao_concluir_cliente):
            return True

    log("OK: fila dos demais tribunais concluida.")
    return False
