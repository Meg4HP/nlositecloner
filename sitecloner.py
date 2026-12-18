"""A direct Windows interface for recursively saving a site's linked pages."""

from __future__ import annotations

import os
import io
import sys
from contextlib import nullcontext, redirect_stderr
import queue
import subprocess
import threading
import tkinter as tk
# A windowed executable has no stderr. The toolkit emits an import diagnostic
# for UNC font paths; FontResources supplies local fonts before drawing the UI.
with redirect_stderr(io.StringIO()) if sys.stderr is None else nullcontext():
    import customtkinter as ctk
from pathlib import Path
from PIL import Image, ImageTk
from tkinter import filedialog, messagebox, ttk, font as tkfont

from cloner import DEFAULT_USER_AGENT, DownloadJob, DownloadSettings, export_zip
from ui_fonts import FontResources
from ui_fields import EntryPlaceholder
from preferences import load_framework_preference, save_framework_preference
from session_cookies import read_cookie_file

BG = "#fafafa"
CARD = "#ffffff"
INK = "#18181b"
MUTED = "#71717a"
ACCENT = "#2563eb"
BORDER = "#e4e4e7"
PRIMARY = "#18181b"
SCROLL_PIXELS_PER_STEP = 100


def readable_size(value):
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{value} B"
        value /= 1024


class OptionBox(ctk.CTkCheckBox):
    def invoke(self):
        if self.cget("state") != "disabled":
            self.toggle()


class SiteCloner(tk.Tk):
    def __init__(self):
        self.font_resources = FontResources()
        super().__init__()
        ctk.set_appearance_mode("light")
        if self.font_resources.shapes_loaded:
            from customtkinter.windows.widgets.core_rendering import DrawEngine
            DrawEngine.preferred_drawing_method = "font_shapes"
        self.title("SiteCloner")
        self.geometry("840x700")
        self.minsize(740, 660)
        self.configure(bg=BG)
        self.asset_dir = Path(__file__).resolve().parent / "assets"
        with Image.open(self.asset_dir / "sitecloner.png") as icon:
            self.window_icons = [ImageTk.PhotoImage(
                icon.resize((size, size), Image.Resampling.LANCZOS), master=self,
            ) for size in (16, 32, 64)]
        self.window_icon = self.window_icons[1]
        self.iconphoto(True, *self.window_icons)
        available = set(tkfont.families(self))
        self.ui_font = next((name for name in ("Geist", "Inter", "Segoe UI Variable Text", "Segoe UI")
                             if name in available), "TkDefaultFont")
        self.display_font = self.ui_font
        self.option_add("*Font", (self.ui_font, 10))
        self.job = None
        self.busy = False
        self.closing = False
        self.last_folder = None
        self.preview_server = None
        self.zip_events = queue.Queue()
        self.url = tk.StringVar()
        self.folder = tk.StringVar()
        self.preserve_external = tk.BooleanVar(value=True)
        self.block_trackers = tk.BooleanVar(value=True)
        self.detect_frameworks = tk.BooleanVar(value=load_framework_preference())
        self.detect_frameworks.trace_add("write", self.save_framework_option)
        self.user_agent_mode = tk.StringVar(value="default")
        self.status = tk.StringVar(value="")
        self.stats = tk.StringVar(value="0 páginas HTML   ·   0 arquivos   ·   0 B")
        self._style()
        self._layout()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(200, self.poll)

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Card.TCheckbutton", background=CARD, foreground=INK,
                        font=(self.ui_font, 11), padding=(0, 4))
        style.map("Card.TCheckbutton", background=[("active", CARD)],
                  foreground=[("disabled", "#a0abb1")])
        style.configure("Accent.Horizontal.TProgressbar", troughcolor="#e4e4e7",
                        background=ACCENT, bordercolor=BG, lightcolor=ACCENT,
                        darkcolor=ACCENT, thickness=4)
        style.configure("Clean.Vertical.TScrollbar", background="#d4d4d8",
                        troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                        lightcolor=BG, darkcolor=BG, gripcount=0, arrowsize=12)

    def label(self, parent, text, size=10, color=INK, bold=False, **kwargs):
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color,
                        font=(self.ui_font, size, "bold" if bold else "normal"),
                        bd=0, **kwargs)

    def button(self, parent, text, command, primary=False):
        background = PRIMARY if primary else "#f4f4f5"
        hover = "#27272a" if primary else "#e4e4e7"
        widget = ctk.CTkButton(
            parent, text=text, command=command, height=48,
            width=max(120, len(text) * 8 + 36), corner_radius=24,
            fg_color=background, hover_color=hover,
            text_color="white" if primary else INK,
            text_color_disabled="#a1a1aa", border_width=0,
            font=(self.ui_font, 15, "bold" if primary else "normal"),
        )
        self.keyboard_button(widget)
        return widget

    def keyboard_button(self, widget):
        # Keep keyboard activation and a visible focus ring for the rounded controls.
        widget._text_label.configure(takefocus=True)
        widget.bind("<Return>", lambda event: widget.invoke())
        widget.bind("<space>", lambda event: widget.invoke())
        widget.bind("<FocusIn>", lambda event: widget.configure(border_width=2, border_color=ACCENT))
        widget.bind("<FocusOut>", lambda event: widget.configure(border_width=0))

    def option_box(self, parent, text, variable):
        widget = OptionBox(parent, text=text, variable=variable, font=(self.ui_font, 15),
                           corner_radius=6, checkbox_width=18, checkbox_height=18,
                           border_width=1, border_color="#d4d4d8", fg_color=PRIMARY,
                           hover_color="#3f3f46", text_color=INK, checkmark_color="white")
        widget._text_label.configure(takefocus=True)
        widget.bind("<Return>", lambda event: widget.invoke())
        widget.bind("<space>", lambda event: widget.invoke())
        return widget

    def entry(self, parent, variable, placeholder=""):
        widget = ctk.CTkEntry(
            parent, textvariable=variable, height=46, corner_radius=23,
            fg_color=CARD, border_width=1, border_color=BORDER,
            text_color=INK, font=(self.ui_font, 15),
        )
        widget.pack(fill="x", expand=True)
        widget.bind("<FocusIn>", lambda event: widget.configure(border_color=ACCENT))
        widget.bind("<FocusOut>", lambda event: widget.configure(border_color=BORDER))
        if placeholder:
            widget.placeholder = EntryPlaceholder(widget, variable, placeholder, CARD, MUTED)
        return widget

    def _layout(self):
        header = tk.Frame(self, bg=BG, padx=36)
        header.pack(fill="x", pady=(24, 12))
        self.brand_header = header
        brand = tk.Frame(header, bg=BG)
        brand.pack(fill="x")
        mark = tk.Canvas(brand, width=30, height=30, bg=BG, highlightthickness=0)
        mark.pack(side="left", padx=(0, 10))
        mark.create_oval(0, 0, 30, 30, fill="#f4f4f5", outline="")
        mark.create_rectangle(10, 7, 21, 20, outline=PRIMARY, width=1.5)
        mark.create_rectangle(7, 10, 18, 23, fill="#f4f4f5", outline=PRIMARY, width=1.5)
        self.label(brand, "SiteCloner", 13, bold=True).pack(side="left")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        self.form_canvas = tk.Canvas(body, bg=BG, highlightthickness=0, yscrollincrement=1)
        self.form_scroll = ttk.Scrollbar(body, orient="vertical", command=self.form_canvas.yview,
                                         style="Clean.Vertical.TScrollbar")
        self.form_scroll_visible = False
        self.form_wheel_remainder = 0
        self.form_canvas.pack(fill="both", expand=True)
        self.form_canvas.configure(yscrollcommand=self.form_scroll.set)
        container = tk.Frame(self.form_canvas, bg=BG, padx=36, pady=2)
        self.form_window = self.form_canvas.create_window((0, 0), window=container, anchor="nw")
        self.form_update_pending = False
        container.bind("<Configure>", self.schedule_form_layout)
        self.form_canvas.bind("<Configure>", self.schedule_form_layout)
        self.bind("<MouseWheel>", self.scroll_form)

        self.card_surface = ctk.CTkFrame(container, fg_color=CARD, bg_color=BG,
                                         corner_radius=28, border_width=1, border_color=BORDER)
        self.card_surface.pack(fill="x", pady=(12, 10))
        card = tk.Frame(self.card_surface, bg=CARD)
        self.form_card = card
        card.pack(fill="x", padx=28, pady=20)
        self.label(card, "Link do site", 11, bold=True).pack(anchor="w")
        url_field = tk.Frame(card, bg=CARD)
        url_field.pack(fill="x", pady=(8, 0))
        self.url_entry = self.entry(url_field, self.url, "https://nlodev.vercel.app/exemplo")
        self.url_entry.focus_set()
        self.url_help = self.label(
            card, "As páginas conectadas a ele serão salvas juntas.",
            color=MUTED, justify="left", wraplength=600,
        )
        self.url_help.pack(anchor="w", pady=(6, 0))

        self.label(card, "Onde salvar", 11, bold=True).pack(anchor="w", pady=(16, 8))
        destination = tk.Frame(card, bg=CARD)
        destination.pack(fill="x")
        destination_field = tk.Frame(destination, bg=CARD)
        destination_field.pack(side="left", fill="x", expand=True)
        self.folder_entry = self.entry(destination_field, self.folder, "C:/Users/nlodev/exemplo")
        self.browse = self.button(destination, "Escolher pasta", self.choose_folder)
        self.browse.pack(side="right", padx=(10, 0))
        self.label(card, "Escolha uma pasta vazia para guardar os arquivos.",
                   color=MUTED).pack(anchor="w", pady=(6, 0))

        tk.Frame(card, bg="#edf0f2", height=1).pack(fill="x", pady=(16, 4))
        self.advanced_toggle = ctk.CTkButton(
            card, text="▸  Opções avançadas", command=self.toggle_advanced,
            fg_color="transparent", hover_color="#f4f4f5", text_color=MUTED,
            corner_radius=18, height=34, anchor="w", border_spacing=10,
            font=(self.ui_font, 15), text_color_disabled="#a1a1aa",
        )
        self.keyboard_button(self.advanced_toggle)
        self.advanced_toggle.pack(fill="x")
        self.advanced_open = False
        self.advanced_panel = tk.Frame(card, bg=CARD, pady=10)
        self.external_box = self.option_box(
            self.advanced_panel, "Preservar links externos", self.preserve_external,
        )
        self.external_box.pack(anchor="w")
        self.label(self.advanced_panel,
                   "Mantém links e arquivos de outros domínios online, sem baixá-los.",
                   color=MUTED, wraplength=620, justify="left").pack(anchor="w", padx=(24, 0))
        self.tracker_box = self.option_box(
            self.advanced_panel, "Ignorar rastreadores conhecidos", self.block_trackers,
        )
        self.tracker_box.pack(anchor="w", pady=(14, 0))
        self.tracker_help = self.label(
            self.advanced_panel,
            "",
            color=MUTED, wraplength=620, justify="left",
        )
        self.tracker_help.pack(anchor="w", padx=(24, 0), pady=(0, 18))
        self.preserve_external.trace_add("write", self.update_tracker_help)
        self.update_tracker_help()
        self.framework_box = self.option_box(
            self.advanced_panel, "Tentar detectar frameworks", self.detect_frameworks,
        )
        self.framework_box.pack(anchor="w")
        self.framework_help = self.label(
            self.advanced_panel,
            "Procura na página inicial um JavaScript /assets/index-ID.js e um CSS /assets/index-ID.css. "
            "Cada ID precisa ter pelo menos 5 letras ASCII ou números; os IDs podem ser diferentes.\n\n"
            "Se encontrar os dois, usa Playwright com Chromium em segundo plano, sem abrir janela, "
            "para executar o JavaScript, explorar interações seguras e rotas SPA e capturar recursos estáticos. "
            "Adapta caminhos e imports, testa a cópia local e tenta corrigir falhas. "
            "As APIs continuam online; suas respostas não são salvas. "
            "Se a detecção não corresponder ou a rotina falhar, usa o clonador tradicional.",
            color=MUTED, wraplength=600, justify="left",
        )
        self.framework_help.pack(anchor="w", padx=(24, 0), pady=(4, 14))
        tk.Frame(self.advanced_panel, bg="#edf0f2", height=1).pack(fill="x", pady=(0, 18))
        self.label(self.advanced_panel, "Cookies de sessão (opcional)", 10, bold=True).pack(anchor="w")
        self.label(self.advanced_panel,
                   "Cole cookies em JSON, header Cookie ou formato Netscape.",
                   color=MUTED, wraplength=600, justify="left").pack(anchor="w", pady=(4, 8))
        self.cookies_surface = ctk.CTkFrame(self.advanced_panel, fg_color="#fafafa", bg_color=CARD,
                                           corner_radius=18, border_width=1, border_color=BORDER)
        self.cookies_surface.pack(fill="x")
        self.cookies_input = tk.Text(self.cookies_surface, height=4, wrap="word", relief="flat", bd=0,
                                     bg="#fafafa", fg=INK, insertbackground=ACCENT, highlightthickness=0,
                                     font=(self.ui_font, 10), undo=True)
        self.cookies_input.pack(fill="x", padx=18, pady=12)
        self.cookies_input.bind("<FocusIn>", lambda event: self.cookies_surface.configure(border_color=ACCENT))
        self.cookies_input.bind("<FocusOut>", lambda event: self.cookies_surface.configure(border_color=BORDER))
        self.import_cookies_button = self.button(self.advanced_panel, "Importar arquivo no campo", self.import_cookies)
        self.import_cookies_button.pack(anchor="w", pady=(8, 4))
        self.label(self.advanced_panel, "O arquivo só preenche o campo acima; você pode editar o conteúdo.",
                   color=MUTED, wraplength=600, justify="left").pack(anchor="w", pady=(0, 14))
        tk.Frame(self.advanced_panel, bg="#edf0f2", height=1).pack(fill="x", pady=(0, 18))
        self.label(self.advanced_panel, "Identificação do navegador (user agent)",
                   10, bold=True).pack(anchor="w")
        self.label(self.advanced_panel, "Escolha o padrão ou informe uma identificação própria.",
                   color=MUTED).pack(anchor="w", pady=(4, 12))
        self.ua_default_choice = self.user_agent_choice("Padrão — Chrome no Android", "default")
        self.ua_default_choice.pack(anchor="w")
        self.default_ua_surface = ctk.CTkFrame(self.advanced_panel, fg_color="#fafafa", bg_color=CARD,
                                               corner_radius=18, border_width=1, border_color=BORDER)
        self.default_ua_surface.pack(fill="x", padx=(24, 0), pady=(8, 14))
        self.default_ua = tk.Text(self.default_ua_surface, height=2, wrap="word", relief="flat", bd=0,
                                  bg="#fafafa", fg=MUTED, highlightthickness=0,
                                  font=(self.ui_font, 10), takefocus=False)
        self.default_ua.insert("1.0", DEFAULT_USER_AGENT)
        self.default_ua.configure(state="disabled")
        self.default_ua.pack(fill="x", padx=18, pady=12)
        self.ua_custom_choice = self.user_agent_choice("Personalizado", "custom")
        self.ua_custom_choice.pack(anchor="w")
        self.custom_ua_panel = tk.Frame(self.advanced_panel, bg=CARD)
        self.label(self.custom_ua_panel, "Cole abaixo o user agent que deseja usar.",
                   color=MUTED).pack(anchor="w", pady=(8, 8))
        self.ua_surface = ctk.CTkFrame(self.custom_ua_panel, fg_color="#fafafa", bg_color=CARD,
                                       corner_radius=18, border_width=1, border_color=BORDER)
        self.ua_surface.pack(fill="x")
        self.ua = tk.Text(self.ua_surface, height=2, wrap="word", relief="flat", bd=0,
                          bg="#fafafa", fg=INK, insertbackground=ACCENT,
                          highlightthickness=0, font=(self.ui_font, 10), state="disabled")
        self.ua.pack(fill="x", padx=18, pady=12)
        self.ua.bind("<FocusIn>", lambda event: self.ua_surface.configure(border_color=ACCENT))
        self.ua.bind("<FocusOut>", lambda event: self.ua_surface.configure(border_color=BORDER))
        self.url_entry.bind("<Return>", lambda event: self.start_download())

        # Owner signature: a sibling of the form card, never part of the header.
        with Image.open(self.asset_dir / "NLO.png") as source_logo:
            logo = source_logo.convert("RGBA")
            visible = logo.getchannel("A").getbbox()
            if visible:
                logo = logo.crop(visible)
            logo.thumbnail((104, 44), Image.Resampling.LANCZOS)
            self.logo_image = ImageTk.PhotoImage(logo, master=self)
        self.owner_logo = tk.Label(container, image=self.logo_image, bg=BG,
                                   bd=0, highlightthickness=0, padx=0, pady=0,
                                   takefocus=False)
        self.owner_logo.pack(anchor="center", pady=(8, 0))

        footer = tk.Frame(self, bg=BG, padx=36, pady=18)
        footer.pack(side="bottom", fill="x")
        self.status_label = tk.Label(footer, textvariable=self.status, bg=BG, fg=MUTED,
                                     font=(self.ui_font, 10), anchor="w",
                                     wraplength=750, justify="left", bd=0)
        self.status_label.pack(fill="x")
        self.metrics = tk.Frame(footer, bg=BG)
        self.progress = ttk.Progressbar(self.metrics, mode="determinate",
                                        style="Accent.Horizontal.TProgressbar")
        self.stats_label = tk.Label(self.metrics, textvariable=self.stats, bg=BG, fg=MUTED,
                                    font=(self.ui_font, 10), anchor="w", bd=0)
        self.stats_label.pack(fill="x")
        self.actions = tk.Frame(footer, bg=BG)
        self.actions.pack(fill="x", pady=(14, 0))
        self.actions.columnconfigure(0, weight=1)
        self.download = self.button(self.actions, "Baixar site", self.start_download, primary=True)
        self.download.grid(row=0, column=0, sticky="ew")
        self.cancel_button = self.button(self.actions, "Interromper", self.cancel_download)
        self.cancel_button.grid(row=0, column=1, padx=(10, 0))
        self.cancel_button.configure(state="disabled")
        self.cancel_button.grid_remove()
        self.open_button = self.button(self.actions, "Abrir pasta", self.open_folder)
        self.open_button.grid(row=0, column=2, padx=(10, 0))
        self.open_button.configure(state="disabled")
        self.open_button.grid_remove()
        self.zip_button = self.button(self.actions, "Exportar ZIP", self.make_zip)
        self.zip_button.grid(row=0, column=3, padx=(10, 0))
        self.zip_button.configure(state="disabled")
        self.zip_button.grid_remove()
        self.preview_button = self.button(self.actions, "Ver cópia", self.show_preview)
        self.preview_button.grid(row=0, column=4, padx=(10, 0))
        self.preview_button.grid_remove()
        self.inputs = [self.url_entry, self.folder_entry, self.browse, self.advanced_toggle,
                       self.external_box, self.tracker_box, self.framework_box, self.ua_default_choice,
                       self.ua_custom_choice, self.ua, self.cookies_input, self.import_cookies_button, self.download]

    def save_framework_option(self, *_):
        try:
            save_framework_preference(self.detect_frameworks.get())
        except OSError:
            self.status.set("A opção será usada nesta sessão; não foi possível salvar a preferência.")

    def show_preview(self):
        if self.preview_server is not None:
            self.clipboard_clear()
            self.clipboard_append(self.preview_server.url)
            messagebox.showinfo("Visualização local", "Servidor local ativo. O endereço foi copiado:\n\n"
                                + self.preview_server.url + "\n\nAbra-o no seu navegador e mantenha o SiteCloner aberto.", parent=self)

    def update_tracker_help(self, *_):
        text = "Bloqueia downloads da lista conhecida, como Meta Pixel e Google Analytics. "
        if self.preserve_external.get():
            text += "Com links externos preservados, rastreadores de outros domínios já ficam fora do download. "
        else:
            text += "Aplica esse bloqueio mesmo permitindo baixar arquivos externos. "
        text += "Os links são mantidos e podem carregar com internet."
        self.tracker_help.configure(text=text)

    def user_agent_choice(self, text, value):
        widget = ctk.CTkRadioButton(
            self.advanced_panel, text=text, value=value, variable=self.user_agent_mode,
            command=self.update_user_agent_mode, font=(self.ui_font, 15),
            radiobutton_width=18, radiobutton_height=18, border_width_unchecked=1,
            border_width_checked=5, border_color="#d4d4d8", fg_color=PRIMARY,
            hover_color="#3f3f46", text_color=INK,
        )
        widget._text_label.configure(takefocus=True)
        widget.bind("<Return>", lambda event: widget.invoke())
        widget.bind("<space>", lambda event: widget.invoke())
        return widget

    def update_user_agent_mode(self):
        custom = self.user_agent_mode.get() == "custom"
        if custom:
            self.default_ua_surface.pack_forget()
            self.custom_ua_panel.pack(fill="x", padx=(24, 0), pady=(0, 4))
        else:
            self.custom_ua_panel.pack_forget()
            self.default_ua_surface.pack(fill="x", after=self.ua_default_choice,
                                         padx=(24, 0), pady=(8, 14))
        self.ua.configure(state="normal" if custom and not self.busy else "disabled")
        self.schedule_form_layout()

    def selected_user_agent(self):
        if self.user_agent_mode.get() == "default":
            return DEFAULT_USER_AGENT
        return self.ua.get("1.0", "end-1c")

    def toggle_advanced(self):
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.advanced_panel.pack(fill="x")
            self.advanced_toggle.configure(text="▾  Opções avançadas", text_color=INK)
        else:
            self.advanced_panel.pack_forget()
            self.advanced_toggle.configure(text="▸  Opções avançadas", text_color=MUTED)
            self.form_canvas.yview_moveto(0)
        self.schedule_form_layout()
        if self.advanced_open:
            self.after_idle(self.reveal_advanced)

    def reveal_advanced(self):
        if not self.advanced_open:
            return
        self.update_idletasks()
        bounds = self.form_canvas.bbox(self.form_window)
        if bounds and self.form_scroll_visible:
            y = self.card_surface.winfo_y() + self.form_card.winfo_y() + self.advanced_toggle.winfo_y()
            self.form_canvas.yview_moveto(max(0, y - 12) / max(1, bounds[3] - bounds[1]))

    def schedule_form_layout(self, event=None):
        if not self.form_update_pending:
            self.form_update_pending = True
            self.after_idle(self.update_form_layout)

    def update_form_layout(self):
        self.form_update_pending = False
        canvas = self.form_canvas
        canvas.itemconfigure(self.form_window, width=canvas.winfo_width())
        bounds = canvas.bbox(self.form_window)
        if bounds is None:
            return
        needs_scroll = bounds[3] - bounds[1] > canvas.winfo_height() + 1
        if needs_scroll != self.form_scroll_visible:
            self.form_scroll_visible = needs_scroll
            if needs_scroll:
                self.form_scroll.pack(side="right", fill="y", before=canvas)
            else:
                self.form_scroll.pack_forget()
                canvas.yview_moveto(0)
                self.form_wheel_remainder = 0
        canvas.configure(scrollregion=bounds)

    def scroll_form(self, event):
        if not self.form_scroll_visible or isinstance(event.widget, tk.Text):
            return
        # Windows wheel steps are 120 delta units. Keep fractional pixels so
        # touchpads and smooth wheels can send smaller movements without loss.
        total = self.form_wheel_remainder - event.delta * SCROLL_PIXELS_PER_STEP
        pixels = int(total / 120)
        self.form_wheel_remainder = total - pixels * 120
        if pixels:
            self.form_canvas.yview_scroll(pixels, "units")

    def import_cookies(self):
        if self.busy:
            return
        filename = filedialog.askopenfilename(
            parent=self, title="Importar cookies para o campo",
            filetypes=[("Cookies e arquivos de texto", "*.txt *.json"), ("Todos os arquivos", "*.*")],
        )
        if not filename:
            return
        try:
            content = read_cookie_file(filename)
        except (OSError, ValueError):
            messagebox.showerror("Importar cookies", "Não foi possível ler o arquivo. Use um arquivo de texto de até 2 MB.", parent=self)
            return
        self.cookies_input.delete("1.0", "end")
        self.cookies_input.insert("1.0", content)
        self.cookies_input.focus_set()

    def choose_folder(self):
        folder = filedialog.askdirectory(
            parent=self, title="Escolha a pasta onde o site será salvo",
            initialdir=self.folder.get() or str(Path.home()), mustexist=True,
        )
        if folder:
            self.folder.set(folder)

    def set_busy(self, value):
        self.busy = value
        for widget in self.inputs:
            widget.configure(state="disabled" if value else "normal")
        self.update_user_agent_mode()
        self.download.configure(text="Baixando site…" if value and self.job else "Baixar site")
        if value or self.last_folder:
            self.metrics.pack(fill="x", before=self.actions, pady=(10, 0))
        else:
            self.metrics.pack_forget()
        if value:
            self.progress.pack(fill="x", before=self.stats_label, pady=(0, 8))
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
            self.open_button.configure(state="disabled")
            self.zip_button.configure(state="disabled")
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress["value"] = 0
            self.progress.pack_forget()
            state = "normal" if self.last_folder else "disabled"
            self.open_button.configure(state=state)
            self.zip_button.configure(state=state)
        self.preview_button.configure(state="normal" if self.preview_server is not None and not value else "disabled")
        if self.preview_server is not None:
            self.preview_button.grid()
        else:
            self.preview_button.grid_remove()
        self.cancel_button.configure(state="normal" if value and self.job else "disabled")
        if value and self.job:
            self.cancel_button.grid()
        else:
            self.cancel_button.grid_remove()
        for widget in (self.open_button, self.zip_button):
            if self.last_folder:
                widget.grid()
            else:
                widget.grid_remove()

    def start_download(self):
        if self.busy:
            return
        try:
            if not self.folder.get().strip():
                raise ValueError("Escolha uma pasta para salvar o site.")
            settings = DownloadSettings(
                self.url.get(), Path(self.folder.get()), self.selected_user_agent(),
                self.preserve_external.get(), self.block_trackers.get(), self.detect_frameworks.get(),
                self.cookies_input.get("1.0", "end-1c"),
            ).validated()
            self.job = DownloadJob(settings)
        except ValueError as exc:
            messagebox.showerror("Confira os dados", str(exc), parent=self)
            return
        if self.preview_server is not None:
            self.preview_server.close()
            self.preview_server = None
        self.last_folder = None
        self.url.set(settings.url)
        self.status.set("Preparando o download…")
        self.stats.set("0 páginas HTML   ·   0 arquivos   ·   0 B")
        self.set_busy(True)
        self.job.start()

    def update_stats(self, stats):
        self.stats.set(
            f"{stats.get('pages', 0)} páginas HTML   ·   "
            f"{stats.get('files', 0)} arquivos   ·   "
            f"{readable_size(stats.get('bytes', 0))}   ·   "
            f"{stats.get('seconds', 0)} s"
        )

    def cancel_download(self):
        if self.job:
            self.job.cancel()
            self.status.set("Interrompendo o download…")
            self.cancel_button.configure(state="disabled")

    def poll(self):
        if self.job:
            while True:
                try:
                    kind, data = self.job.events.get_nowait()
                except queue.Empty:
                    break
                if kind == "status":
                    self.status.set(data)
                elif kind == "progress":
                    self.update_stats(data)
                elif kind in {"finished", "cancelled", "error"}:
                    folder = self.job.settings.folder
                    if self.job.has_output:
                        self.last_folder = folder
                    if kind == "finished" and self.job.preview_server is not None:
                        self.preview_server = self.job.preview_server
                    self.job = None
                    self.set_busy(False)
                    if kind == "error":
                        self.status.set("Não foi possível concluir o download.")
                        if not self.closing:
                            messagebox.showerror("Download não concluído", data, parent=self)
                    else:
                        self.update_stats(data)
                        self.status.set(
                            "Site salvo. Relatório de links e redirecionamentos disponível na pasta."
                            if kind == "finished" else "Download interrompido. Os arquivos foram mantidos."
                        )
                    if kind == "finished" and data.get("framework"):
                        self.status.set(
                            ("Cópia validada. " if data.get("complete") else "Cópia salva com limitações. ")
                            + "Consulte SITECLONER-framework-validacao.txt. Use Ver cópia para o endereço local."
                        )
                    if kind == "finished" and data.get("framework_fallback"):
                        self.status.set("Arquivos salvos pelo clonador tradicional. A cópia moderna não pôde ser validada; consulte o relatório de fallback.")
                    break
        while True:
            try:
                kind, data = self.zip_events.get_nowait()
            except queue.Empty:
                break
            self.set_busy(False)
            if kind == "error":
                self.status.set("Não foi possível exportar o ZIP.")
                if not self.closing:
                    messagebox.showerror("Exportar ZIP", data, parent=self)
            else:
                self.status.set(f"ZIP salvo em {data}")
        if self.closing and not self.busy:
            self.destroy()
            return
        self.after(200, self.poll)

    def open_folder(self):
        if self.last_folder:
            if os.name == "nt":
                os.startfile(self.last_folder)
            else:
                subprocess.Popen(["xdg-open", str(self.last_folder)])

    def make_zip(self):
        if not self.last_folder or self.busy:
            return
        target = filedialog.asksaveasfilename(
            parent=self, title="Salvar cópia em ZIP", defaultextension=".zip",
            initialdir=str(self.last_folder.parent),
            initialfile=self.last_folder.name + ".zip",
            filetypes=[("Arquivo ZIP", "*.zip")],
        )
        if not target:
            return
        folder = self.last_folder
        self.set_busy(True)
        self.status.set("Exportando arquivos para ZIP…")

        def work():
            try:
                export_zip(folder, Path(target))
                self.zip_events.put(("finished", target))
            except Exception as exc:
                self.zip_events.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def destroy(self):
        if self.preview_server is not None:
            self.preview_server.close()
            self.preview_server = None
        try:
            super().destroy()
        finally:
            self.font_resources.close()

    def close(self):
        if self.busy:
            self.closing = True
            self.status.set("Finalizando antes de fechar…")
            if self.job:
                self.job.cancel()
            self.withdraw()
        else:
            self.destroy()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--serve":
        from framework_server import serve_window
        serve_window(Path(sys.argv[2]).resolve())
    else:
        SiteCloner().mainloop()
