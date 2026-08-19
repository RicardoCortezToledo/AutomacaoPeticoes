"""
Interface grafica da Parte 1 (Google Drive) - VITORBOT / AutomacaoPeticoes.

Abre mostrando uma tela inicial (imagem Imagens/vitorBOT.jpg) com os botoes
"Abrir WhatsApp", "Iniciar", "Configurações" e "Sair" na barra lateral - a
automacao (autenticar -> baixar Pipeline PDF -> baixar pastas CONFERIDO ->
montar filas -> processar eProc -> abrir demais tribunais) SO comeca quando
o usuario clica em "Iniciar", nunca sozinha. Ao clicar, a tela inicial da
lugar ao Memo com o log colorido em tempo real. Ao concluir (com sucesso ou
erro), salva o log em log.txt e reabilita o botao "Iniciar" pra rodar de
novo - a janela NUNCA se fecha sozinha, so pelo botao "Sair" ou pelo X.
"""
import os
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import messagebox, ttk

import customtkinter as ctk
from PIL import Image

import configuracoes
import controle_execucao
import drive_client
import extrair_endereco
import main as pipeline
import whatsapp_client

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

BASE_DIR = (
    os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
LOG_FILE = os.path.join(BASE_DIR, "log.txt")
CAMINHO_IMAGEM_INICIAL = os.path.join(BASE_DIR, "Imagens", "vitorBOT.jpg")

# Nome exato da subpasta em Google Drive -> "RoboPeticoes" -> "<este nome>"
# usada pelo kill-switch remoto (ver drive_client.verificar_bomba_ligada /
# _iniciar_verificacao_bomba) - o Replicador troca esse valor pelo nome de
# cada copia gerada, igual ja faz com o titulo da janela.
NOME_PROJETO = "VitorBOT"

# Fracao da area central (largura/altura) ocupada pela imagem inicial.
FRACAO_IMAGEM = 0.6

# Paleta com 2 temas (botao "Tema Claro"/"Tema Escuro" no cabecalho, ver
# btn_tema/_alternar_tema) - cada constante de cor de fundo/texto e uma
# tupla (cor_no_tema_claro, cor_no_tema_escuro), padrao nativo do
# customtkinter: todo widget ctk.CTk* troca de cor sozinho quando
# ctk.set_appearance_mode() muda, sem precisar recriar nada. O tema Escuro
# nasce com a cor escolhida no Replicador (BG_MAIN[1]); o tema Claro usa
# paleta fixa. Os 4 widgets tk/ttk puros (log_text, listbox_ordem_config e
# as 2 Treeview) NAO seguem esse mecanismo automatico - usam _cor_no_modo()
# na criacao e sao reconfigurados a mao em _aplicar_tema_tk_ttk.
BG_MAIN = ("#EDE8DE", "#463F3F")          # Fundo da janela (claro, escuro - cor escolhida no Replicador)
BG_CARD = ("#F7F4EC", "#3A3A3A")          # Fundo dos cards/painéis
TEXT_PRIMARY = ("#1F2937", "#F8FAFC")     # Texto principal
TEXT_SECONDARY = ("#6B6357", "#B9AFAF")   # Texto secundário
COLOR_ACCENT = "#2563EB"     # Azul royal principal (igual nos 2 temas)
COLOR_ACCENT_HOVER = "#1D4ED8"
COLOR_HOVER = ("#E3DDD0", "#5A5252")      # Hover de botões secundários
COLOR_RED = "#EF4444"        # Vermelho suave para alertas/perigo (igual nos 2 temas)
COLOR_RED_HOVER = "#DC2626"
COLOR_GREEN = "#16A34A"      # Verde para a acao de retomar o robo (igual nos 2 temas)
COLOR_GREEN_HOVER = "#15803D"
COLOR_BLUE_DARK = ("#DDD6C7", "#5A5252")  # Fundo de cabeçalhos de tabela
COLOR_BORDER = ("#D8D2C4", "#6B6060")     # Borda sutil de cards


def _cor_no_modo(cor):
    """Extrai o valor (string hex) certo de uma tupla de cor (claro, escuro) pro modo de aparência ATUAL do customtkinter."""
    return cor[0] if ctk.get_appearance_mode() == "Light" else cor[1]


class AutomacaoDriveApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("VITORBOT - Automação de Petições")
        self.geometry("1280x1024")
        self.minsize(800, 500)
        self.configure(fg_color=BG_MAIN)

        self._log_linhas = []
        self._imagem_pil = Image.open(CAMINHO_IMAGEM_INICIAL) if os.path.exists(CAMINHO_IMAGEM_INICIAL) else None

        self.setup_ui()

        # Forca a janela para frente e com foco - necessario quando o processo e
        # iniciado pelo Agendador de Tarefas em segundo plano, senao a janela pode
        # abrir atras de outras ou sem ser percebida pelo usuario.
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(1000, lambda: self.attributes("-topmost", False))
        self.focus_force()

        # Redireciona o log das funcoes de main.py (e drive_client.py/
        # eproc_peticionar.py/orquestrador_eproc.py, que recebem esse mesmo
        # "log" como parametro ou tem seu proprio log redirecionado por
        # main.main()) para a interface grafica.
        pipeline.log = self.log

        # Hooks da fila de clientes (Treeview) e do UNICO dialogo de decisao
        # do app - ver popular_fila_clientes/marcar_cliente_em_foco/
        # marcar_cliente_concluido/perguntar_fallback_dialog/aguardar_retomada_manual.
        pipeline.ao_montar_fila = self.popular_fila_clientes
        pipeline.ao_focar_cliente = self.marcar_cliente_em_foco
        pipeline.ao_concluir_cliente = self.marcar_cliente_concluido
        pipeline.perguntar_fallback = self.perguntar_fallback_dialog
        pipeline.aguardar_retomada_manual = self.aguardar_retomada_manual

        # NAO inicia a automacao sozinha - so quando o usuario clicar em "Iniciar".

        # Kill-switch remoto (bomba) - dispara JA na abertura do programa,
        # antes de qualquer clique, pra checar Google Drive -> RoboPeticoes
        # -> NOME_PROJETO -> "bomba ligada.txt" em paralelo (thread) sem
        # travar a UI, e desabilita "Iniciar" na hora se ja achar a bomba
        # ligada. Essa e SO a checagem de abertura, pra feedback imediato -
        # executar_pipeline() faz a SUA PROPRIA checagem fresca (via
        # _checar_bomba_agora) toda vez que "Iniciar"/"Iniciar novamente" e
        # clicado, nunca reaproveitando so este resultado (ver
        # _checar_bomba_agora pro motivo).
        #
        # FAIL-CLOSED de proposito (pedido do usuario 2026-08-12): conectar
        # em rcortez.toledo@gmail.com pra essa checagem e condicao pro
        # VitorBOT (e todas as copias geradas pelo Replicador) continuar
        # funcionando - se a checagem falhar (sem internet, token revogado,
        # API fora do ar etc.) o programa NAO pode seguir como se estivesse
        # tudo bem. Nesse caso bloqueia igual a bomba ligada, mas com uma
        # mensagem generica de problema tecnico - NUNCA expor a palavra
        # "bomba"/o conceito do kill-switch pro usuario final, so pro
        # desenvolvedor (ver _bloquear_por_erro_conexao).
        self._bomba_ligada = False
        self._bomba_erro_conexao = False
        self._bomba_thread = threading.Thread(target=self._verificar_bomba_thread, daemon=True)
        self._bomba_thread.start()

    def _checar_bomba_agora(self):
        """
        Consulta o Drive (credencial dedicada da licenca) NA HORA - usada
        tanto pela thread de abertura (__init__) quanto por
        executar_pipeline() a CADA clique em "Iniciar"/"Iniciar novamente"
        (pedido explicito do usuario 2026-08-12: o escritorio pode nunca
        fechar o programa depois de aberto, entao o resultado da checagem
        de abertura fica desatualizado pra sempre - so confiar nela travava
        um caso real onde o usuario criou 'bomba ligada.txt' DEPOIS do
        programa ja estar aberto e o app ignorou, porque so tinha checado
        uma vez, na inicializacao).

        Levanta a excecao pra quem chama decidir o que fazer (fail-closed -
        ver __init__).
        """
        servico = drive_client.obter_servico_licenca()
        return drive_client.verificar_bomba_ligada(servico, NOME_PROJETO)

    def _verificar_bomba_thread(self):
        """Roda em background (ver __init__): checagem da bomba so na abertura do programa - qualquer falha bloqueia (fail-closed, ver comentario acima). executar_pipeline faz a SUA PROPRIA checagem fresca a cada clique, nunca reaproveita so este resultado."""
        try:
            self._bomba_ligada = self._checar_bomba_agora()
        except Exception:
            traceback.print_exc()
            self._bomba_erro_conexao = True
            self.after(0, self._bloquear_por_erro_conexao)
            return
        if self._bomba_ligada:
            self.after(0, self._bloquear_por_bomba)

    def _bloquear_por_bomba(self):
        """
        UNICO lugar que desabilita o Iniciar/mostra a messagebox por bomba
        ligada - chamado da UI thread (self.after). Texto pro usuario final
        e SEMPRE so "falta de pagamento" - nunca menciona bomba, Google
        Drive, RoboPeticoes ou qualquer detalhe de como a checagem funciona
        (pedido explicito do usuario 2026-08-12: o cliente nao pode saber
        onde/como o kill-switch e verificado).
        """
        self.btn_iniciar.configure(state="disabled")
        messagebox.showerror("Aviso", "Programa desabilitado por falta de pagamento.")

    def _bloquear_por_erro_conexao(self):
        """
        UNICO lugar que desabilita o Iniciar/mostra a messagebox quando a
        checagem da bomba falhou (sem Drive, sem internet, token invalido
        etc.) - texto GENERICO de proposito, nunca menciona bomba/kill-switch
        pro usuario final (pedido do usuario 2026-08-12).
        """
        self.btn_iniciar.configure(state="disabled")
        messagebox.showerror(
            "Problema Técnico",
            "Problemas técnicos precisam ser resolvidos primeiro.\nContate o desenvolvedor.",
        )

    def setup_ui(self):
        # DIV 1 - cabecalho, largura toda, "VITORBOT" centralizado + botao
        # de alternar Tema Claro/Escuro na borda direita (ver _alternar_tema).
        header = ctk.CTkFrame(self, height=60, corner_radius=0, fg_color=BG_MAIN)
        header.pack(side="top", fill="x")
        header.pack_propagate(False)

        self.btn_tema = ctk.CTkButton(
            header,
            text="☀️ Tema Claro",
            width=150,
            height=32,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=COLOR_HOVER,
            hover_color=BG_CARD,
            text_color=TEXT_PRIMARY,
            command=self._alternar_tema,
        )
        self.btn_tema.pack(side="right", padx=20)

        lbl_titulo = ctk.CTkLabel(
            header,
            text="VITORBOT",
            font=ctk.CTkFont(family="Roboto", size=22, weight="bold"),
            text_color=TEXT_PRIMARY,
            cursor="hand2",
        )
        lbl_titulo.pack(expand=True)
        # Clicar no titulo do cabecalho volta pra tela inicial (imagem) -
        # pedido explicito do usuario 2026-08-12, mesmo padrao de troca de
        # painel usado em abrir_configuracoes/_salvar_configuracoes/
        # iniciar_automacao (ver voltar_tela_inicial).
        lbl_titulo.bind("<Button-1>", self.voltar_tela_inicial)
        ctk.CTkFrame(self, height=2, fg_color=COLOR_ACCENT, corner_radius=0).pack(side="top", fill="x")

        corpo = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        corpo.pack(side="top", fill="both", expand=True)

        # DIV 2 - painel lateral esquerdo, com os botoes de acao.
        sidebar = ctk.CTkFrame(corpo, width=200, corner_radius=0, fg_color=BG_MAIN)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        self.btn_whatsapp = ctk.CTkButton(
            sidebar,
            text="💬 Abrir WhatsApp",
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#25D366",
            hover_color="#1DA851",
            text_color="#062013",
            height=42,
            command=self.abrir_whatsapp,
        )
        self.btn_whatsapp.pack(fill="x", padx=20, pady=(30, 10))

        # Vira "|| Pausar" (e depois "> Continuar") enquanto a automacao
        # roda - ver _clique_botao_iniciar/iniciar_automacao/finalizar.
        self._pipeline_rodando = False
        self.btn_iniciar = ctk.CTkButton(
            sidebar,
            text="Iniciar",
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=COLOR_ACCENT,
            hover_color=COLOR_ACCENT_HOVER,
            text_color="#ffffff",
            height=42,
            command=self._clique_botao_iniciar,
        )
        self.btn_iniciar.pack(fill="x", padx=20, pady=(0, 10))

        self.btn_configuracoes = ctk.CTkButton(
            sidebar,
            text="Configurações",
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=COLOR_HOVER,
            hover_color=BG_MAIN,
            text_color=TEXT_PRIMARY,
            height=42,
            command=self.abrir_configuracoes,
        )
        self.btn_configuracoes.pack(fill="x", padx=20, pady=(0, 10))

        self.btn_sair = ctk.CTkButton(
            sidebar,
            text="Sair",
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=COLOR_RED,
            hover_color=COLOR_RED_HOVER,
            text_color="#ffffff",
            height=42,
            command=self.sair_do_sistema,
        )
        self.btn_sair.pack(fill="x", padx=20, pady=(0, 10))

        # DIV 3/4 - area central: alterna entre painel da imagem, painel do Memo
        # e painel de Configuracoes (so um visivel por vez, ver
        # abrir_configuracoes/_fechar_painel_config).
        self.area_central = ctk.CTkFrame(corpo, fg_color=BG_MAIN, corner_radius=0)
        self.area_central.pack(side="left", fill="both", expand=True)

        self._setup_painel_imagem()
        self._setup_painel_memo()
        self._setup_painel_config()

        self.painel_memo.pack_forget()
        self.painel_config.pack_forget()
        self.painel_imagem.pack(fill="both", expand=True)

    def _alternar_tema(self):
        """
        Unico command do btn_tema - troca ctk.set_appearance_mode(), que
        atualiza sozinho TODOS os widgets ctk.CTk* ja construidos (toda
        cor definida como tupla (claro, escuro) na paleta acima). Os 4
        widgets tk/ttk puros (log_text, listbox_ordem_config, as 2
        Treeview) nao seguem esse mecanismo automatico - ver
        _aplicar_tema_tk_ttk.
        """
        vai_pro_claro = ctk.get_appearance_mode() == "Dark"
        ctk.set_appearance_mode("Light" if vai_pro_claro else "Dark")
        self._aplicar_tema_tk_ttk()
        self.btn_tema.configure(text="🌙 Tema Escuro" if vai_pro_claro else "☀️ Tema Claro")

    def _aplicar_tema_tk_ttk(self):
        """Reconfigura os 4 widgets tk/ttk puros (Memo, Listbox de ordem, Treeview de fila e de Configurações) pro modo de aparência atual."""
        cor_card = _cor_no_modo(BG_CARD)
        cor_texto = _cor_no_modo(TEXT_PRIMARY)
        cor_cabecalho = _cor_no_modo(COLOR_BLUE_DARK)
        cor_borda = _cor_no_modo(COLOR_BORDER)

        self.log_text.configure(bg=cor_card, fg=cor_texto, insertbackground=cor_texto)
        self.log_text.tag_config("INFO", foreground=cor_texto)
        self.listbox_ordem_config.configure(bg=cor_card, fg=cor_texto, highlightbackground=cor_borda)

        style = ttk.Style()
        for nome_estilo in ("VitorBot.Treeview", "Config.Treeview"):
            style.configure(nome_estilo, background=cor_card, foreground=cor_texto, fieldbackground=cor_card)
            style.configure(f"{nome_estilo}.Heading", background=cor_cabecalho, foreground=cor_texto)

        self.tree_fila.tag_configure("branco", background=cor_card, foreground=cor_texto)
        self.tree_fila.tag_configure("inconsistencia", background=cor_card, foreground="#F87171")
        self.tree_fila.tag_configure("concluido", background=cor_card, foreground="#4ADE80")

    def voltar_tela_inicial(self, event=None):
        """
        Volta a DIV central pra tela da imagem inicial - chamado ao clicar
        no titulo do cabecalho (ver bind do lbl_titulo em setup_ui). Mesmo
        padrao de troca de painel usado em abrir_configuracoes/
        _salvar_configuracoes/iniciar_automacao: esconde os outros 2
        paineis (Memo, Configuracoes) e mostra o da imagem. Nao interrompe
        a automacao se estiver rodando em background - so troca o que
        aparece na tela.
        """
        self.painel_memo.pack_forget()
        self.painel_config.pack_forget()
        self.painel_imagem.pack(fill="both", expand=True)

    def _setup_painel_imagem(self):
        self.painel_imagem = ctk.CTkFrame(self.area_central, fg_color="transparent")

        self.lbl_imagem = ctk.CTkLabel(self.painel_imagem, text="")
        self.lbl_imagem.place(relx=0.5, rely=0.5, anchor="center")

        if self._imagem_pil is not None:
            self.painel_imagem.bind("<Configure>", self._redimensionar_imagem)
        else:
            self.lbl_imagem.configure(text="(Imagens/vitorBOT.jpg não encontrada)", text_color=TEXT_SECONDARY)

    def _redimensionar_imagem(self, event):
        if event.width < 10 or event.height < 10:
            return
        lado = max(1, int(min(event.width, event.height) * FRACAO_IMAGEM))
        ctk_img = ctk.CTkImage(light_image=self._imagem_pil, dark_image=self._imagem_pil, size=(lado, lado))
        self.lbl_imagem.configure(image=ctk_img)

    def _setup_painel_memo(self):
        self.painel_memo = ctk.CTkFrame(self.area_central, fg_color="transparent")

        # Botao "Voltar para o Robo" - so aparece quando o advogado escolhe
        # "Resolver Manualmente" no dialogo de decisao (ver
        # perguntar_fallback_dialog/aguardar_retomada_manual). Fica no topo
        # do painel do Memo, bem visivel, e comeca oculto.
        self.btn_voltar_robo = ctk.CTkButton(
            self.painel_memo,
            text="🤖 Voltar para o Robô",
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=COLOR_GREEN,
            hover_color=COLOR_GREEN_HOVER,
            text_color="#ffffff",
            height=44,
            command=self._clicou_voltar_robo,
        )
        # NAO empacotado ainda - so aparece via aguardar_retomada_manual.

        self.lbl_status = ctk.CTkLabel(
            self.painel_memo,
            text="Status: aguardando início",
            font=ctk.CTkFont(size=14),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_status.pack(anchor="w", padx=20, pady=(15, 0))

        log_container = ctk.CTkFrame(self.painel_memo, fg_color=BG_CARD, corner_radius=8)
        log_container.pack(fill="both", expand=True, padx=20, pady=15)

        self.log_text = tk.Text(
            log_container,
            bg=_cor_no_modo(BG_CARD),
            fg=_cor_no_modo(TEXT_PRIMARY),
            insertbackground=_cor_no_modo(TEXT_PRIMARY),
            font=("Consolas", 11),
            bd=0,
            highlightthickness=0,
            wrap="word",
        )
        scrollbar = ctk.CTkScrollbar(log_container, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y", padx=(0, 5), pady=5)
        self.log_text.pack(side="left", fill="both", expand=True, padx=10, pady=5)

        self.log_text.tag_config("INFO", foreground=_cor_no_modo(TEXT_PRIMARY))
        self.log_text.tag_config("SUCCESS", foreground="#4ADE80", font=("Consolas", 11, "bold"))
        self.log_text.tag_config("EMPHASIS", foreground="#5EEAD4", font=("Consolas", 12, "bold"))
        self.log_text.tag_config("STEP", foreground="#38BDF8", font=("Consolas", 11, "bold"))
        self.log_text.tag_config("WARNING", foreground="#FACC15", font=("Consolas", 11, "bold"))
        self.log_text.tag_config("ERROR", foreground="#F87171", font=("Consolas", 11, "bold"))
        # Candidato CONFERIDO apto/inapto a entrar na fila/listView (ver
        # main._log_aptidao) - fonte maior que o resto do log, pedido
        # explicito do usuario pra achar rapido no meio do log (2026-08-17).
        self.log_text.tag_config("APTO", foreground="#22C55E", font=("Consolas", 14, "bold"))
        self.log_text.tag_config("INAPTO", foreground="#EF4444", font=("Consolas", 14, "bold"))

        self._setup_treeview_fila()

    def _setup_treeview_fila(self):
        """
        Tabela (Treeview) com a mesma fila de clientes exibida no Memo
        (Cliente/Valor Causa/Estado/Site) - fica oculta ate a fila ser
        conhecida (ver popular_fila_clientes) e alinhada ao fundo do
        painel do Memo, com altura fixa pra pelo menos 5 clientes visiveis
        (rolagem pros demais). A linha do cliente em foco no momento fica
        amarela (ver marcar_cliente_em_foco) - as demais continuam com a
        cor padrao.
        """
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "VitorBot.Treeview",
            background=_cor_no_modo(BG_CARD),
            foreground=_cor_no_modo(TEXT_PRIMARY),
            fieldbackground=_cor_no_modo(BG_CARD),
            rowheight=26,
            font=("Consolas", 10),
            borderwidth=0,
        )
        style.configure(
            "VitorBot.Treeview.Heading",
            background=_cor_no_modo(COLOR_BLUE_DARK),
            foreground=_cor_no_modo(TEXT_PRIMARY),
            font=("Consolas", 10, "bold"),
        )
        style.map("VitorBot.Treeview", background=[("selected", COLOR_ACCENT)], foreground=[("selected", "#ffffff")])

        # Painel-pai da Treeview: NAO empacotado ainda (fica invisivel ate
        # popular_fila_clientes ser chamado, quando a fila e conhecida).
        self.painel_fila = ctk.CTkFrame(self.painel_memo, fg_color=BG_CARD, corner_radius=8)

        # Contagem de linhas/clientes da fila - atualizada em popular_fila_clientes.
        self.lbl_contagem_fila = ctk.CTkLabel(
            self.painel_fila,
            text="0 cliente(s) na fila",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        )
        self.lbl_contagem_fila.pack(side="top", fill="x", padx=10, pady=(8, 0))

        self.tree_fila = ttk.Treeview(
            self.painel_fila,
            style="VitorBot.Treeview",
            columns=("cliente", "valor", "estado", "site"),
            show="headings",
            height=5,
            selectmode="browse",
        )
        self.tree_fila.heading("cliente", text="Cliente", anchor="w")
        self.tree_fila.heading("valor", text="Valor Causa", anchor="e")
        self.tree_fila.heading("estado", text="Estado", anchor="center")
        self.tree_fila.heading("site", text="Site", anchor="w")
        self.tree_fila.column("cliente", width=280, anchor="w")
        self.tree_fila.column("valor", width=150, anchor="e")
        self.tree_fila.column("estado", width=80, anchor="center")
        self.tree_fila.column("site", width=140, anchor="w")

        self.tree_fila.tag_configure("branco", background=_cor_no_modo(BG_CARD), foreground=_cor_no_modo(TEXT_PRIMARY))
        self.tree_fila.tag_configure("foco", background="#ffd60a", foreground="#000000")
        # Linha de cliente com inconsistencia no PDF ([CONFERIR]) - so a
        # FONTE fica vermelha, o fundo continua o padrao (BG_CARD).
        self.tree_fila.tag_configure("inconsistencia", background=_cor_no_modo(BG_CARD), foreground="#F87171")
        # Linha de cliente com processo REALMENTE distribuido/protocolado
        # (ver marcar_cliente_concluido) - so a FONTE fica verde, mesmo
        # padrao da "inconsistencia" (fundo continua BG_CARD).
        self.tree_fila.tag_configure("concluido", background=_cor_no_modo(BG_CARD), foreground="#4ADE80")

        scrollbar_fila = ctk.CTkScrollbar(self.painel_fila, command=self.tree_fila.yview)
        self.tree_fila.configure(yscrollcommand=scrollbar_fila.set)
        scrollbar_fila.pack(side="right", fill="y", padx=(0, 5), pady=(0, 5))
        self.tree_fila.pack(side="left", fill="both", expand=True, padx=10, pady=(0, 5))

    @staticmethod
    def _classificar(msg):
        limpo = msg.strip()
        m = limpo.upper()
        if "ERRO" in m or "TRACEBACK" in m:
            return "ERROR"
        if "AVISO" in m:
            return "WARNING"
        if limpo.startswith("#") or limpo.startswith("=") or m.startswith("PASSO"):
            return "STEP"
        if "OK:" in limpo or "CONCLUIDO" in m or "SUCESSO" in m:
            return "SUCCESS"
        return "INFO"

    def log(self, msg, level=None):
        """Assinatura compativel com main.log(msg, level): usada tambem por drive_client.py/eproc_peticionar.py/orquestrador_eproc.py."""
        if level is None:
            level = self._classificar(msg)
        ts = time.strftime("[%Y-%m-%d %H:%M:%S] ")
        self._log_linhas.append(f"{ts}{msg}")

        def append():
            self.log_text.insert(tk.END, ts, "INFO")
            self.log_text.insert(tk.END, f"{msg}\n", level)
            self.log_text.see(tk.END)

        self.after(0, append)

    def popular_fila_clientes(self, linhas):
        """
        Preenche a Treeview de fila (mesma ordem/colunas da mini-tabela do
        Memo: Cliente, Valor Causa, Estado, Site) e so ENTAO a torna
        visivel - 'linhas' e uma lista de dict {"nome", "valor", "uf",
        "site", "tipo"}, onde "tipo" e "inconsistencia" (cliente com
        colchete [CONFERIR] pendente no PDF - main.py ja manda essas
        linhas primeiro, com "[CONFERIR] - pág. XX - " no nome) ou
        "valido" (cliente apto a entrar na fila de processamento). O
        "nome" e usado como iid da linha, pra marcar_cliente_em_foco
        conseguir achar a linha certa depois.

        Linhas "inconsistencia" ficam com a fonte vermelha (tag
        "inconsistencia") e nunca recebem o destaque amarelo. O 1o
        cliente "valido" da lista ja comeca marcado em amarelo (tag
        "foco"), acompanhando de onde marcar_cliente_em_foco vai
        avancando conforme a fila e processada; os demais clientes
        validos comecam brancos.

        Atualiza tambem lbl_contagem_fila com a quantidade de clientes
        validos e, se houver, quantas inconsistencias.
        """
        def montar():
            self.tree_fila.delete(*self.tree_fila.get_children())
            qtd_validos = 0
            qtd_inconsistencias = 0
            primeiro_valido_marcado = False
            for linha in linhas:
                if linha.get("tipo") == "inconsistencia":
                    qtd_inconsistencias += 1
                    tag = "inconsistencia"
                else:
                    qtd_validos += 1
                    if not primeiro_valido_marcado:
                        tag = "foco"
                        primeiro_valido_marcado = True
                    else:
                        tag = "branco"
                self.tree_fila.insert(
                    "", "end", iid=linha["nome"],
                    values=(linha["nome"], linha["valor"], linha["uf"], linha["site"]),
                    tags=(tag,),
                )
            plural = "s" if qtd_validos != 1 else ""
            texto_contagem = f"{qtd_validos} cliente{plural} na fila"
            if qtd_inconsistencias:
                plural_inc = "s" if qtd_inconsistencias != 1 else ""
                texto_contagem += f", {qtd_inconsistencias} inconsistência{plural_inc}"
            self.lbl_contagem_fila.configure(text=texto_contagem)
            self.painel_fila.pack(side="bottom", fill="x", padx=20, pady=(0, 15))

        self.after(0, montar)

    def marcar_cliente_em_foco(self, nome_cliente):
        """
        Destaca em amarelo APENAS a linha do cliente que esta sendo
        processado agora (ver orquestrador_eproc.py) - qualquer linha
        "branco"/"foco" destacada antes volta pra cor padrao (branca),
        entao so um cliente fica amarelo por vez, acompanhando o avanco
        da fila. Linhas "inconsistencia" (fonte vermelha) e "concluido"
        (fonte verde - ver popular_fila_clientes/marcar_cliente_concluido)
        nunca sao tocadas aqui: inconsistencia nunca entra na fila de
        processamento, e concluido e um estado FINAL (cliente ja
        distribuido/protocolado) que nao deve voltar a ficar branco so
        porque outro cliente entrou em foco.

        So rola a Treeview (tree_fila.see) se a linha em foco ja NAO
        estiver visivel na janela atual - senao, o "see" empurrava a
        rolagem pra baixo mesmo quando a linha ja aparecia na tela,
        escondendo as linhas de inconsistencia que ficam sempre no topo.
        """
        def marcar():
            for item in self.tree_fila.get_children():
                if self.tree_fila.item(item, "tags") in (("inconsistencia",), ("concluido",)):
                    continue
                self.tree_fila.item(item, tags=("foco",) if item == nome_cliente else ("branco",))
            if self.tree_fila.exists(nome_cliente) and not self.tree_fila.bbox(nome_cliente):
                self.tree_fila.see(nome_cliente)

        self.after(0, marcar)

    def marcar_cliente_concluido(self, nome_cliente):
        """
        Pinta a FONTE de verde (tag "concluido") na linha do cliente cujo
        processo foi REALMENTE distribuido/protocolado (ver
        orquestrador_eproc.py: chamado via 'ao_concluir_cliente', so no
        caminho de sucesso confirmado - nunca em pular/erro/sair). Pedido
        explicito do usuario 2026-08-02: "todo cliente que for distribuido
        o processo e chegar ao final, pinta a fonte de verde na TreeView e
        parte pro proximo" - o "parte pro proximo" ja e o comportamento
        natural do loop em orquestrador_eproc, essa funcao so cuida da cor.
        Estado FINAL: uma vez verde, marcar_cliente_em_foco nunca mais
        sobrescreve essa linha.
        """
        def marcar():
            if self.tree_fila.exists(nome_cliente):
                self.tree_fila.item(nome_cliente, tags=("concluido",))

        self.after(0, marcar)

    def _dialogo_decisao(self, titulo, pergunta, botoes, largura_botao=110):
        """
        Mostra o UNICO dialogo de decisao do app (ver
        perguntar_fallback_dialog/orquestrador_eproc._pedir_decisao) - um
        CTkToplevel modal com 'pergunta' e uma linha de botoes
        customizados. 'botoes' e uma lista
        de tuplas (texto, valor, fg_color, hover_color); 'largura_botao'
        ajusta a largura de cada botao (rotulos mais longos, tipo
        'Resolver Manualmente', precisam de mais espaco que 'Sim'/'Não').
        Chamada de dentro da thread de background do pipeline - agenda a
        exibicao real na THREAD PRINCIPAL via self.after (Tkinter nao e
        thread-safe) e bloqueia (com um Event) ate o usuario responder,
        retornando o 'valor' do botao escolhido (ou o valor do ultimo
        botao se a janela for fechada pelo X).
        """
        resultado = {}
        evento = threading.Event()

        def responder(valor):
            resultado["valor"] = valor
            evento.set()

        def mostrar():
            largura_modal = max(480, largura_botao * len(botoes) + 32 * (len(botoes) + 1))
            modal = ctk.CTkToplevel(self)
            modal.title(titulo)
            modal.geometry(f"{largura_modal}x220")
            modal.resizable(False, False)
            modal.configure(fg_color=BG_CARD)
            modal.attributes("-topmost", True)

            def fechar(valor):
                responder(valor)
                modal.grab_release()
                modal.destroy()

            modal.protocol("WM_DELETE_WINDOW", lambda: fechar(botoes[-1][1]))

            ctk.CTkLabel(
                modal, text=pergunta, wraplength=largura_modal - 50, justify="left",
                font=ctk.CTkFont(size=13), text_color=TEXT_PRIMARY,
            ).pack(padx=25, pady=(25, 15), fill="both", expand=True)

            frame_botoes = ctk.CTkFrame(modal, fg_color="transparent")
            frame_botoes.pack(pady=(0, 20))

            for texto, valor, fg_color, hover_color in botoes:
                ctk.CTkButton(
                    frame_botoes, text=texto, width=largura_botao, fg_color=fg_color, hover_color=hover_color,
                    command=lambda v=valor: fechar(v),
                ).pack(side="left", padx=8)

            modal.grab_set()
            modal.focus_force()

        self.after(0, mostrar)
        evento.wait()
        return resultado.get("valor", botoes[-1][1])

    def perguntar_fallback_dialog(self, pergunta, tem_fallback=True, nome_fallback=None):
        """
        UNICO dialogo de decisao do app (ver
        orquestrador_eproc._pedir_decisao) - chamado sempre que o
        preenchimento automatico do eProc trava em qualquer ponto (etapa
        que nao avanca, erro ao preencher, documento sem Tipo, falha ao
        protocolar). 3 botoes se a UF nao tem PJe/Projudi/e-SAJ cadastrado
        no catalogo ('tem_fallback=False'), ou 4 se tiver:
          - "Resolver Manualmente": o advogado termina essa parte a mao no
            navegador (mostra o botao 'Voltar para o Robô' - ver
            aguardar_retomada_manual - a automacao retoma sozinha de onde
            a tela indicar).
          - "Abrir <nome_fallback>" (ex: "Abrir Projudi", "Abrir eSaj",
            "Abrir PJe"): so aparece se 'tem_fallback'. 'nome_fallback' vem
            de entrada["fallback_sistema"] (tj_catalog.json) - se vier
            vazio por algum motivo, cai no rotulo generico "Abrir fallback".
          - "Pular cliente": desiste deste cliente, vai pro proximo.
          - "Sair": interrompe TODO o processamento.
        """
        botoes = [("Resolver Manualmente", "manual", COLOR_ACCENT, COLOR_ACCENT_HOVER)]
        if nome_fallback == "__PROXIMO__":
            botoes.append(("Tentar Novamente", "retry", "#D97706", "#B45309"))
            botoes.append(("Próximo Cliente", "proximo", COLOR_GREEN, COLOR_GREEN_HOVER))
            botoes.append(("Sair", "sair", COLOR_RED, COLOR_RED_HOVER))
            return self._dialogo_decisao(
                "Cliente atual aguardando conclusão", pergunta, botoes, largura_botao=155
            )
        botoes.append(("Tentar Novamente", "retry", "#D97706", "#B45309"))
        if tem_fallback:
            rotulo = f"Abrir {nome_fallback}" if nome_fallback else "Abrir fallback"
            botoes.append((rotulo, "fallback", "#7c3aed", "#6d28d9"))
        botoes.append(("Pular cliente", "pular", COLOR_HOVER, BG_MAIN))
        botoes.append(("Sair", "sair", COLOR_RED, COLOR_RED_HOVER))
        return self._dialogo_decisao("Falha no preenchimento automatico", pergunta, botoes, largura_botao=150)

    def _clicou_voltar_robo(self):
        self._resultado_retomada = "retomar"
        self._evento_voltar_robo.set()

    def aguardar_retomada_manual(self, log_fn, permitir_proximo=False):
        """
        Mostra o botao 'Voltar para o Robô' (topo do painel do Memo) e
        bloqueia a thread do pipeline ate o advogado clicar nele - so
        entao a automacao detecta em que etapa o navegador esta (ver
        eproc_peticionar.detectar_etapa_atual) e continua dali. Chamada de
        dentro da thread de background - por isso mostra/esconde o botao
        via self.after (Tkinter nao e thread-safe).
        """
        self._evento_voltar_robo = threading.Event()
        self._resultado_retomada = None
        self.after(0, lambda: self.btn_voltar_robo.pack(side="top", fill="x", padx=20, pady=(15, 0)))
        self._evento_voltar_robo.wait()
        self.after(0, self.btn_voltar_robo.pack_forget)
        log_fn("OK: 'Voltar para o Robô' clicado - relendo o cliente atual.")
        return "retomar"

    def abrir_whatsapp(self):
        """
        Abre (ou conecta n)o Chrome dedicado do WhatsApp Web (perfil
        proprio, separado do usado pro e-SAJ/eproc) e deixa a sessao
        logada com antecedencia - a mesma sessao e usada depois por
        eproc_peticionar.notificar_protocolo_via_whatsapp pra mandar a
        notificacao de "Processo distribuído" pro Torres & Viana BOT. Roda
        numa thread separada pra nao travar a GUI enquanto espera o QR
        code ser escaneado.
        """
        self.btn_whatsapp.configure(state="disabled", text="Abrindo WhatsApp...")

        def tarefa():
            try:
                whatsapp_client.abrir_e_aguardar_login(log_fn=self.log)
                self.after(0, lambda: self.btn_whatsapp.configure(text="💬 WhatsApp conectado"))
            except Exception:
                self.log(traceback.format_exc(), "ERROR")
                self.after(0, lambda: self.btn_whatsapp.configure(text="💬 Abrir WhatsApp"))
            finally:
                self.after(0, lambda: self.btn_whatsapp.configure(state="normal"))

        threading.Thread(target=tarefa, daemon=True).start()

    def _setup_painel_config(self):
        """
        Painel de Configuracoes - DIV lateral persistente dentro de
        area_central (mesmo lugar/mesmo padrao de painel_imagem/painel_memo,
        ver setup_ui), NUNCA uma janela flutuante. Fica escondida
        (pack_forget) ate o usuario clicar em "Configurações"
        (ver abrir_configuracoes) e some de volta pra tela anterior ao
        clicar em "Salvar" (ver _salvar_configuracoes). Construida UMA vez
        so aqui - abrir_configuracoes so RECARREGA os dados (disco -> tela)
        nos widgets ja existentes, nunca reconstroi nada.

        3 secoes:
          1. Nome/numero do contato do WhatsApp que recebe a notificacao de
             "Processo distribuído" (ver eproc_peticionar.notificar_protocolo_via_whatsapp),
             mais uma sub-linha na MESMA DIV/card com o contato (nome/telefone)
             que recebe os "clientes com pendencias" pra conferir - so cadastro
             por enquanto, sem canal de envio automatico ligado ainda (nao e
             WhatsApp).
          2. Treeview com o site Principal/Fallback/Observacoes de cada UF
             do tj_catalog.json, com um botao pra trocar Principal<->Fallback
             da UF selecionada (edicao fica so em memoria ate Salvar).
          3. Ordem de prioridade de processamento entre eProc/PJe/e-SAJ/
             Projudi (ou "Nenhuma", que ordena a fila so por valor da causa
             decrescente - ver main.ordem_final_fila).
        Um UNICO botao "Salvar" no rodape grava as 3 secoes de uma vez:
        credentials/configuracoes.json (1 e 3) e tj_catalog.json (2, so se
        alguma troca de Principal/Fallback foi feita).
        """
        self.painel_config = ctk.CTkFrame(self.area_central, fg_color="transparent")

        # Estado em memoria da secao 2/3 - recarregado do disco a cada
        # abertura (ver abrir_configuracoes), so persistido de fato ao
        # clicar Salvar.
        self._catalogo_config = {}
        self._ordem_interna_config = []

        # Layout: secao 1 fixa no topo, secao 3 (+ rodape do Salvar) fixas
        # embaixo, e a secao 2 (Treeview de sites) OCUPA TODO o espaco que
        # sobrar entre elas - cresce/encolhe junto com o tamanho da janela
        # (nada de CTkScrollableFrame aqui: a Treeview ja tem suas proprias
        # barras de rolagem pras linhas, um scroll externo so criava um
        # espaco vazio enorme entre a secao 3 e o botao Salvar). O TRUQUE do
        # pack(): quem for compartilhar side="bottom" precisa ser
        # EMPACOTADO nessa ordem (frame_rodape primeiro, depois card_ordem,
        # cada um empilha por CIMA do anterior) - por isso os 4 .pack() dos
        # containers de 1o nivel ficam juntos no fim do metodo, nao logo
        # apos cada secao ser construida.

        # --- Secao 1: contato do WhatsApp ---------------------------------
        card_zap = ctk.CTkFrame(self.painel_config, fg_color=BG_CARD, corner_radius=8)
        ctk.CTkLabel(
            card_zap, text="1. Contato do WhatsApp (recebe \"Processo distribuído\")",
            font=ctk.CTkFont(size=15, weight="bold"), text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=15, pady=(12, 8))

        linha_zap = ctk.CTkFrame(card_zap, fg_color="transparent")
        linha_zap.pack(fill="x", padx=15, pady=(0, 15))
        ctk.CTkLabel(linha_zap, text="Nome:", text_color=TEXT_SECONDARY, width=60, anchor="w").pack(side="left")
        self.entry_nome_zap = ctk.CTkEntry(linha_zap, width=260)
        self.entry_nome_zap.pack(side="left", padx=(5, 25))
        ctk.CTkLabel(linha_zap, text="Número:", text_color=TEXT_SECONDARY, width=60, anchor="w").pack(side="left")
        self.entry_numero_zap = ctk.CTkEntry(linha_zap, width=200)
        self.entry_numero_zap.pack(side="left", padx=(5, 0))

        # --- Sub-secao: contato para envio das pendencias (mesma DIV/card
        # acima - pedido explicito do usuario em 2026-08-04) - so o cadastro
        # do contato por enquanto, sem canal de envio automatico ligado a
        # ele ainda (nao sera WhatsApp).
        ctk.CTkLabel(
            card_zap, text="Contato para envio das pendências",
            font=ctk.CTkFont(size=15, weight="bold"), text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=15, pady=(0, 8))

        linha_pendencias = ctk.CTkFrame(card_zap, fg_color="transparent")
        linha_pendencias.pack(fill="x", padx=15, pady=(0, 15))
        ctk.CTkLabel(linha_pendencias, text="Nome:", text_color=TEXT_SECONDARY, width=60, anchor="w").pack(side="left")
        self.entry_nome_pendencias = ctk.CTkEntry(linha_pendencias, width=260, placeholder_text="Nome do contato")
        self.entry_nome_pendencias.pack(side="left", padx=(5, 25))
        ctk.CTkLabel(linha_pendencias, text="Número:", text_color=TEXT_SECONDARY, width=60, anchor="w").pack(side="left")
        self.entry_numero_pendencias = ctk.CTkEntry(linha_pendencias, width=200, placeholder_text="Fone do Contato")
        self.entry_numero_pendencias.pack(side="left", padx=(5, 0))

        # --- Secao 2: sites por UF (Principal/Fallback/Observacoes) ------
        card_sites = ctk.CTkFrame(self.painel_config, fg_color=BG_CARD, corner_radius=8)
        ctk.CTkLabel(
            card_sites, text="2. Sites dos Tribunais (Principal / Fallback)",
            font=ctk.CTkFont(size=15, weight="bold"), text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=15, pady=(12, 8))

        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Config.Treeview", background=_cor_no_modo(BG_CARD), foreground=_cor_no_modo(TEXT_PRIMARY),
            fieldbackground=_cor_no_modo(BG_CARD), rowheight=26, font=("Consolas", 10), borderwidth=0,
        )
        style.configure(
            "Config.Treeview.Heading", background=_cor_no_modo(COLOR_BLUE_DARK),
            foreground=_cor_no_modo(TEXT_PRIMARY), font=("Consolas", 10, "bold"),
        )
        style.map("Config.Treeview", background=[("selected", COLOR_ACCENT)], foreground=[("selected", "#ffffff")])

        frame_tree = ctk.CTkFrame(card_sites, fg_color="transparent")
        frame_tree.pack(fill="both", expand=True, padx=15, pady=(0, 10))

        self.tree_sites_config = ttk.Treeview(
            frame_tree, style="Config.Treeview",
            columns=("uf", "estado", "principal", "fallback", "observacoes"),
            show="headings", height=10, selectmode="browse",
        )
        self.tree_sites_config.heading("uf", text="UF", anchor="center")
        self.tree_sites_config.heading("estado", text="Estado", anchor="w")
        self.tree_sites_config.heading("principal", text="Site Principal", anchor="w")
        self.tree_sites_config.heading("fallback", text="Site Fallback", anchor="w")
        self.tree_sites_config.heading("observacoes", text="Observações", anchor="w")
        self.tree_sites_config.column("uf", width=45, anchor="center")
        self.tree_sites_config.column("estado", width=130, anchor="w")
        self.tree_sites_config.column("principal", width=280, anchor="w")
        self.tree_sites_config.column("fallback", width=280, anchor="w")
        self.tree_sites_config.column("observacoes", width=320, anchor="w")

        scroll_y = ctk.CTkScrollbar(frame_tree, orientation="vertical", command=self.tree_sites_config.yview)
        scroll_x = ctk.CTkScrollbar(frame_tree, orientation="horizontal", command=self.tree_sites_config.xview)
        self.tree_sites_config.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        scroll_y.pack(side="right", fill="y")
        scroll_x.pack(side="bottom", fill="x")
        self.tree_sites_config.pack(side="left", fill="both", expand=True)

        ctk.CTkButton(
            card_sites, text="🔄 Trocar Principal ↔ Fallback da UF selecionada",
            font=ctk.CTkFont(size=13, weight="bold"), fg_color=COLOR_RED, hover_color=COLOR_RED_HOVER,
            text_color="#ffffff", height=36, command=self._trocar_principal_fallback_config,
        ).pack(anchor="w", padx=15, pady=(0, 15))

        # --- Secao 3: ordem de prioridade de processamento ---------------
        card_ordem = ctk.CTkFrame(self.painel_config, fg_color=BG_CARD, corner_radius=8)
        ctk.CTkLabel(
            card_ordem, text="3. Ordem de Prioridade de Processamento",
            font=ctk.CTkFont(size=15, weight="bold"), text_color=TEXT_PRIMARY,
        ).pack(anchor="w", padx=15, pady=(12, 8))

        self.var_modo_ordem_config = tk.StringVar(value="ordenado")

        frame_ordem = ctk.CTkFrame(card_ordem, fg_color="transparent")
        frame_ordem.pack(fill="x", padx=15, pady=(0, 15))

        frame_lista = ctk.CTkFrame(frame_ordem, fg_color="transparent")
        frame_lista.pack(side="left", padx=(0, 25))

        self.listbox_ordem_config = tk.Listbox(
            frame_lista, height=len(configuracoes.SISTEMAS_ORDENAVEIS), width=22,
            bg=_cor_no_modo(BG_CARD), fg=_cor_no_modo(TEXT_PRIMARY),
            selectbackground=COLOR_ACCENT, selectforeground="#ffffff",
            font=("Consolas", 11), bd=0, highlightthickness=1, highlightbackground=_cor_no_modo(COLOR_BORDER),
            exportselection=False,
        )
        self.listbox_ordem_config.pack(side="left")

        self.frame_setas_config = ctk.CTkFrame(frame_lista, fg_color="transparent")
        self.frame_setas_config.pack(side="left", padx=(10, 0))

        ctk.CTkButton(
            self.frame_setas_config, text="▲ Subir", width=90, font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=COLOR_HOVER, hover_color=BG_MAIN, command=lambda: self._mover_ordem_config(-1),
        ).pack(pady=(0, 8))
        ctk.CTkButton(
            self.frame_setas_config, text="▼ Descer", width=90, font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=COLOR_HOVER, hover_color=BG_MAIN, command=lambda: self._mover_ordem_config(1),
        ).pack()

        frame_radios = ctk.CTkFrame(frame_ordem, fg_color="transparent")
        frame_radios.pack(side="left", anchor="n", padx=(0, 0))

        ctk.CTkRadioButton(
            frame_radios, text="Usar a ordem ao lado", variable=self.var_modo_ordem_config, value="ordenado",
            text_color=TEXT_PRIMARY, fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER,
            command=self._atualizar_estado_lista_config,
        ).pack(anchor="w", pady=(2, 10))
        ctk.CTkRadioButton(
            frame_radios, text="Nenhuma (ordenar só por valor da causa, decrescente)",
            variable=self.var_modo_ordem_config, value="nenhuma", text_color=TEXT_PRIMARY,
            fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER, command=self._atualizar_estado_lista_config,
        ).pack(anchor="w")

        # --- Rodape: unico botao Salvar ------------------------------------
        frame_rodape = ctk.CTkFrame(self.painel_config, fg_color="transparent")

        ctk.CTkButton(
            frame_rodape, text="Salvar", font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=COLOR_GREEN, hover_color=COLOR_GREEN_HOVER, text_color="#ffffff",
            height=42, command=self._salvar_configuracoes,
        ).pack(side="right")

        # Label "SALVO!" (pedido explicito do usuario 2026-08-07): aparece
        # na mesma linha do botao Salvar, mas colada na borda ESQUERDA do
        # frame_rodape (lado oposto ao botao, que fica na borda direita) -
        # em vez de messagebox bloqueante + navegar pra tela inicial. Fica
        # SEMPRE empacotada (pack() uma unica vez aqui, com side="left") -
        # mostrar/esconder e feito so trocando o texto (texto vazio nao
        # ocupa espaco visivel), nunca chamando pack()/pack_forget() de
        # novo (reempacotar dinamicamente depois do layout inicial ja
        # montado bagunçava a posicao - bug real observado ao vivo).
        self.lbl_salvo_config = ctk.CTkLabel(
            frame_rodape, text="", font=ctk.CTkFont(size=18, weight="bold"),
            text_color="#4ADE80",
        )
        self.lbl_salvo_config.pack(side="left")

        # Ordem de empacotamento pensada de proposito (ver comentario no
        # topo do metodo): card_zap no topo, frame_rodape/card_ordem fixos
        # embaixo (frame_rodape primeiro pra ficar na base de tudo, card_ordem
        # empilha logo acima dele), e card_sites por ultimo pra herdar TODO o
        # espaco vertical que sobrar entre a secao 1 e a secao 3.
        card_zap.pack(side="top", fill="x", padx=20, pady=(20, 15))
        frame_rodape.pack(side="bottom", fill="x", padx=20, pady=15)
        card_ordem.pack(side="bottom", fill="x", padx=20, pady=(0, 15))
        card_sites.pack(side="top", fill="both", expand=True, padx=20, pady=(0, 15))

    @staticmethod
    def _valores_linha_config(uf, entrada):
        principal = f"{entrada.get('sistema', '')} — {entrada.get('url_login_advogado', '')}"
        if entrada.get("sistema_fallback") and entrada.get("url_login_fallback"):
            fallback = f"{entrada['sistema_fallback']} — {entrada['url_login_fallback']}"
        else:
            fallback = "—"
        observacoes = (entrada.get("observacoes") or "").strip()
        return (uf, entrada.get("estado", ""), principal, fallback, observacoes)

    def _trocar_principal_fallback_config(self):
        selecionado = self.tree_sites_config.selection()
        if not selecionado:
            messagebox.showinfo("Configurações", "Selecione uma UF na lista primeiro.")
            return
        uf = selecionado[0]
        if not extrair_endereco.trocar_principal_fallback(self._catalogo_config, uf):
            messagebox.showwarning(
                "Configurações", f"'{uf}' não tem um site fallback cadastrado - nada para trocar.",
            )
            return
        self.tree_sites_config.item(uf, values=self._valores_linha_config(uf, self._catalogo_config[uf]))

    def _redesenhar_listbox_ordem_config(self, selecionar=0):
        self.listbox_ordem_config.delete(0, tk.END)
        for chave in self._ordem_interna_config:
            self.listbox_ordem_config.insert(tk.END, configuracoes.ROTULO_SISTEMA.get(chave, chave))
        if self._ordem_interna_config:
            self.listbox_ordem_config.selection_set(min(selecionar, len(self._ordem_interna_config) - 1))

    def _mover_ordem_config(self, delta):
        sel = self.listbox_ordem_config.curselection()
        if not sel:
            return
        i = sel[0]
        j = i + delta
        if 0 <= j < len(self._ordem_interna_config):
            self._ordem_interna_config[i], self._ordem_interna_config[j] = (
                self._ordem_interna_config[j],
                self._ordem_interna_config[i],
            )
            self._redesenhar_listbox_ordem_config(selecionar=j)

    def _atualizar_estado_lista_config(self):
        estado = "normal" if self.var_modo_ordem_config.get() == "ordenado" else "disabled"
        self.listbox_ordem_config.configure(state=estado)
        for w in self.frame_setas_config.winfo_children():
            w.configure(state=estado)

    def abrir_configuracoes(self):
        """
        Recarrega os dados do disco (configuracoes.json + tj_catalog.json)
        nos widgets do painel_config (ja construidos por
        _setup_painel_config) e troca a DIV visivel de area_central pra
        ele - escondendo qualquer painel que estivesse aparecendo antes
        (imagem ou Memo). "Salvar" sempre devolve a tela pra imagem inicial
        (ver _salvar_configuracoes) - nunca pro Memo, mesmo que o Memo
        estivesse visivel antes de abrir Configuracoes.
        """
        config_atual = configuracoes.carregar_configuracoes()
        self._catalogo_config = extrair_endereco.carregar_catalogo_tj()
        self._ordem_interna_config = list(config_atual["ordem_sistemas"])

        self.entry_nome_zap.delete(0, tk.END)
        self.entry_nome_zap.insert(0, config_atual["whatsapp_nome"])
        self.entry_numero_zap.delete(0, tk.END)
        self.entry_numero_zap.insert(0, config_atual["whatsapp_numero"])

        # .insert() (mesmo com string vazia) desativa o placeholder do
        # CTkEntry pra sempre (customtkinter/ctk_entry.py: insert() chama
        # _deactivate_placeholder() incondicionalmente) - confirmado ao vivo
        # em 2026-08-04, o placeholder "Nome do contato"/"Fone do Contato"
        # sumia mesmo com o campo vazio. So insere se tiver valor salvo de
        # verdade; .delete() sozinho ja reativa o placeholder quando vazio.
        self.entry_nome_pendencias.delete(0, tk.END)
        if config_atual["pendencias_nome"]:
            self.entry_nome_pendencias.insert(0, config_atual["pendencias_nome"])
        self.entry_numero_pendencias.delete(0, tk.END)
        if config_atual["pendencias_numero"]:
            self.entry_numero_pendencias.insert(0, config_atual["pendencias_numero"])

        self.tree_sites_config.delete(*self.tree_sites_config.get_children())
        for uf in sorted(self._catalogo_config.keys()):
            self.tree_sites_config.insert("", "end", iid=uf, values=self._valores_linha_config(uf, self._catalogo_config[uf]))

        self.var_modo_ordem_config.set("ordenado" if config_atual["ordem_sistemas_ativa"] else "nenhuma")
        self._redesenhar_listbox_ordem_config()
        self._atualizar_estado_lista_config()

        self.lbl_salvo_config.configure(text="")
        self.painel_imagem.pack_forget()
        self.painel_memo.pack_forget()
        self.painel_config.pack(fill="both", expand=True)

    def _salvar_configuracoes(self):
        novo_config = {
            "whatsapp_nome": self.entry_nome_zap.get().strip(),
            "whatsapp_numero": self.entry_numero_zap.get().strip(),
            "pendencias_nome": self.entry_nome_pendencias.get().strip(),
            "pendencias_numero": self.entry_numero_pendencias.get().strip(),
            "ordem_sistemas": list(self._ordem_interna_config),
            "ordem_sistemas_ativa": self.var_modo_ordem_config.get() == "ordenado",
        }
        configuracoes.salvar_configuracoes(novo_config)
        extrair_endereco.salvar_catalogo_tj(self._catalogo_config)
        self.log("OK: configurações salvas (contato WhatsApp, catálogo de sites e ordem de prioridade).")
        self.lbl_salvo_config.configure(text="SALVO!")

    def sair_do_sistema(self):
        """Fecha o aplicativo imediatamente - unica forma de encerrar alem do X da janela."""
        self.destroy()

    def _clique_botao_iniciar(self):
        """
        UNICO command do btn_iniciar - o rotulo/acao muda conforme o estado
        (pedido explicito do usuario 2026-08-05):
          - parado: "Iniciar" -> comeca a automacao (iniciar_automacao).
          - rodando, nao pausado: "|| Pausar" -> pausa o mais rapido
            possivel (controle_execucao.pausar(), checado dentro dos loops
            de espera de cada automacao - eproc/PJe/e-SAJ/Projudi - nunca
            no meio de uma acao atomica unica do Selenium).
          - rodando, pausado: "> Continuar" -> retoma exatamente de onde
            parou (controle_execucao.continuar()).
        """
        if not self._pipeline_rodando:
            self.iniciar_automacao()
            return
        if controle_execucao.esta_pausado():
            controle_execucao.continuar()
            self.btn_iniciar.configure(text="|| Pausar")
            self.lbl_status.configure(text="Status: Executando...", text_color="#4ADE80")
            self.log("OK: automação retomada ('Continuar' clicado).")
        else:
            controle_execucao.pausar()
            self.btn_iniciar.configure(text="> Continuar")
            self.lbl_status.configure(text="Status: Pausado", text_color="#FBBF24")
            self.log("AVISO: automação pausada pelo usuário - clique em '> Continuar' pra retomar.")

    def iniciar_automacao(self):
        controle_execucao.reiniciar_para_nova_execucao()
        self._pipeline_rodando = True
        self.btn_iniciar.configure(text="|| Pausar")
        self.painel_imagem.pack_forget()
        self.painel_config.pack_forget()
        self.painel_memo.pack(fill="both", expand=True)

        self.btn_voltar_robo.pack_forget()
        self.tree_fila.delete(*self.tree_fila.get_children())
        self.painel_fila.pack_forget()

        self.log_text.delete("1.0", tk.END)
        self._log_linhas = []
        threading.Thread(target=self.executar_pipeline, daemon=True).start()

    def executar_pipeline(self):
        sucesso = True
        self.after(0, lambda: self.lbl_status.configure(text="Status: Executando...", text_color="#4ADE80"))

        # Checagem da bomba SEMPRE FRESCA neste clique - nunca reaproveita
        # so o resultado da checagem de abertura (__init__), porque o
        # programa pode ficar aberto por dias e o arquivo "bomba ligada.txt"
        # pode ser criado no Drive DEPOIS da abertura (pedido explicito do
        # usuario 2026-08-12, caso real: criou o arquivo com o programa ja
        # aberto, clicou 'Iniciar' e o app ignorou porque so tinha checado
        # uma vez). A tela ja mostra o Memo/"INICIANDO..." normalmente (ver
        # iniciar_automacao) enquanto essa checagem roda em background - so
        # segue pra pipeline.main() de verdade depois dela confirmar OK.
        try:
            bomba_ligada = self._checar_bomba_agora()
        except Exception:
            traceback.print_exc()
            self.log("Nao foi possivel confirmar a liberacao do sistema - execucao bloqueada.", "ERROR")
            self._bomba_erro_conexao = True
            self.after(0, self._bloquear_por_erro_conexao)
            self.after(0, lambda: self.finalizar(False, bloquear_iniciar=True))
            return

        self._bomba_ligada = bomba_ligada
        if bomba_ligada:
            # Log do Memo (visivel pro cliente que roda o programa) SEMPRE
            # generico - "bomba"/Drive/RoboPeticoes/NOME_PROJETO sao termos
            # de uso interno, nunca podem aparecer pro usuario final (pedido
            # explicito do usuario 2026-08-12).
            self.log("Programa desabilitado por falta de pagamento.", "ERROR")
            self.after(0, self._bloquear_por_bomba)
            self.after(0, lambda: self.finalizar(False, bloquear_iniciar=True))
            return

        try:
            pipeline.main()
        except Exception:
            sucesso = False
            self.log(traceback.format_exc(), "ERROR")
        finally:
            self.after(0, lambda: self.finalizar(sucesso))

    def finalizar(self, sucesso, bloquear_iniciar=False):
        self._pipeline_rodando = False
        # Garante estado liberado pro proximo "Iniciar" - nunca deixa uma
        # pausa de uma execucao anterior vazando pra proxima.
        controle_execucao.reiniciar_para_nova_execucao()
        self.lbl_status.configure(
            text="Status: Concluído" if sucesso else "Status: Erro",
            text_color="#4ADE80" if sucesso else "#F87171",
        )
        self.salvar_log_txt()
        if bloquear_iniciar:
            # Bomba ligada OU erro de conexao (pegos na corrida entre o
            # clique e a thread do Drive, ver executar_pipeline) - so
            # garante o botao desabilitado; a messagebox certa (bomba ou
            # problema tecnico) ja foi disparada pela propria thread
            # (_bloquear_por_bomba/_bloquear_por_erro_conexao). NAO reabilita
            # "Iniciar" nesse caso.
            self.btn_iniciar.configure(state="disabled", text="Iniciar")
        else:
            # NUNCA fecha sozinha (nem em sucesso, nem em erro) - so o
            # usuario fecha manualmente (botao "Sair" ou X). Reabilita
            # "Iniciar" pra rodar de novo.
            self.btn_iniciar.configure(state="normal", text="Iniciar novamente")

    def salvar_log_txt(self):
        with open(LOG_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(self._log_linhas))


if __name__ == "__main__":
    app = AutomacaoDriveApp()
    app.mainloop()
