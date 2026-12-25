"""Launcher colors and ttk styles."""
import ctypes
import sys
import tkinter as tk
from tkinter import ttk

BG, SIDEBAR, PANEL, FIELD = '#14161c', '#0d0f14', '#1c1f28', '#262a35'
LINE, HOVER, SELECT = '#343a48', '#303645', '#4a3b1c'
TEXT, MUTED, GOLD, GOLD_HOVER = '#eceae4', '#a0a7b6', '#e0ae4a', '#f0c263'
GREEN, RED = '#6cc58a', '#ec8278'
FONT = '맑은 고딕'


def enable_dpi_awareness():
    """Must run before the first window is created."""
    if sys.platform == 'win32':
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


def dark_title_bar(window):
    if sys.platform == 'win32':
        try:
            window.update_idletasks()
            handle = ctypes.windll.user32.GetParent(window.winfo_id())
            value = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(value), 4)
        except (AttributeError, OSError):
            pass


def check_image(root, size, on):
    """Box with a tick mark; the image keeps a right margin for the label."""
    image = tk.PhotoImage(master=root, width=size + size // 2, height=size)
    image.put(GOLD if on else LINE, to=(0, 0, size, size))
    edge = max(1, size // 14)
    if not on:
        image.put(FIELD, to=(edge, edge, size - edge, size - edge))
        return image
    thick = max(2, size // 7)
    for step in range(size):
        x = step / size
        y = .5 + (x - .22) if .22 <= x <= .42 else .7 - (x - .42) * 1.15 if .42 < x <= .78 else None
        if y is not None:
            top = round(y * size) - thick // 2
            image.put('#1b1406', to=(step, top, step + 1, top + thick + 1))
    return image


def apply(root):
    scale = root.winfo_fpixels('1i') / 96
    px = lambda value: round(value * scale)
    root.configure(bg=BG)
    root.option_add('*TCombobox*Listbox.background', FIELD)
    root.option_add('*TCombobox*Listbox.foreground', TEXT)
    root.option_add('*TCombobox*Listbox.selectBackground', SELECT)
    root.option_add('*TCombobox*Listbox.selectForeground', TEXT)
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('.', background=BG, foreground=TEXT, font=(FONT, 10), bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, troughcolor=BG, focuscolor=GOLD)
    for name, color in (('TFrame', BG), ('Side.TFrame', SIDEBAR), ('Panel.TFrame', PANEL)):
        style.configure(name, background=color)
    for name, color, foreground, font in (
            ('TLabel', BG, TEXT, (FONT, 10)), ('Muted.TLabel', BG, MUTED, (FONT, 9)),
            ('Title.TLabel', BG, TEXT, (FONT, 18, 'bold')),
            ('Panel.TLabel', PANEL, TEXT, (FONT, 10)), ('PanelMuted.TLabel', PANEL, MUTED, (FONT, 9)),
            ('PanelTitle.TLabel', PANEL, TEXT, (FONT, 12, 'bold')), ('Key.TLabel', PANEL, GOLD, (FONT, 10, 'bold')),
            ('Brand.TLabel', SIDEBAR, GOLD, (FONT, 15, 'bold')), ('SideMuted.TLabel', SIDEBAR, MUTED, (FONT, 9))):
        style.configure(name, background=color, foreground=foreground, font=font)

    def button(name, normal, hover, foreground, **options):
        style.configure(name, background=normal, foreground=foreground, bordercolor=options.pop('border', normal),
                        lightcolor=normal, darkcolor=normal, relief='flat', **options)
        style.map(name, background=[('disabled', FIELD), ('active', hover), ('pressed', hover)],
                  foreground=[('disabled', '#737a89')], bordercolor=[('focus', GOLD)],
                  lightcolor=[('active', hover)], darkcolor=[('active', hover)])
    button('TButton', FIELD, HOVER, TEXT, padding=(px(14), px(7)), border=LINE)
    button('Accent.TButton', GOLD, GOLD_HOVER, '#1b1406', padding=(px(18), px(8)), font=(FONT, 10, 'bold'))
    button('Play.TButton', GOLD, GOLD_HOVER, '#1b1406', padding=(px(12), px(13)), font=(FONT, 13, 'bold'))
    button('Nav.TButton', SIDEBAR, FIELD, MUTED, padding=(px(16), px(10)), anchor='w', font=(FONT, 11))
    button('NavOn.TButton', FIELD, FIELD, TEXT, padding=(px(16), px(10)), anchor='w', font=(FONT, 11, 'bold'))

    for name in ('TEntry', 'TSpinbox', 'TCombobox'):
        style.configure(name, fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT, bordercolor=LINE,
                        lightcolor=FIELD, darkcolor=FIELD, background=FIELD, arrowcolor=MUTED, padding=px(6),
                        selectbackground=SELECT, selectforeground=TEXT)
        style.map(name, bordercolor=[('focus', GOLD)], fieldbackground=[('readonly', FIELD)],
                  foreground=[('readonly', TEXT)], background=[('active', HOVER)])
    root.check_images = [check_image(root, px(17), on) for on in (False, True)]  # Tk needs a live reference.
    style.element_create('Check.indicator', 'image', root.check_images[0], ('selected', root.check_images[1]))
    for name, color in (('Panel.TCheckbutton', PANEL), ('Side.TCheckbutton', SIDEBAR)):
        style.layout(name, [('Checkbutton.padding', {'sticky': 'nswe', 'children': [
            ('Check.indicator', {'side': 'left', 'sticky': ''}),
            ('Checkbutton.focus', {'side': 'left', 'sticky': 'w', 'children': [
                ('Checkbutton.label', {'sticky': 'nswe'})]})]})])
        style.configure(name, background=color, foreground=TEXT, padding=(0, px(2)), focuscolor=color)
        style.map(name, background=[('active', color)], foreground=[('disabled', MUTED)],
                  focuscolor=[('focus', GOLD)])
    style.configure('Treeview', background=PANEL, fieldbackground=PANEL, foreground=TEXT, rowheight=px(34),
                    borderwidth=0, relief='flat', bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL)
    style.map('Treeview', background=[('selected', SELECT)], foreground=[('selected', '#fff4d8')])
    style.configure('Treeview.Heading', background=BG, foreground=MUTED, relief='flat', font=(FONT, 9),
                    padding=(px(4), px(7)), bordercolor=BG, lightcolor=BG, darkcolor=BG)
    style.map('Treeview.Heading', background=[('active', FIELD)])
    style.configure('Vertical.TScrollbar', background=LINE, troughcolor=PANEL, bordercolor=PANEL, lightcolor=LINE,
                    darkcolor=LINE, arrowcolor=MUTED, gripcount=0, arrowsize=px(12))
    style.map('Vertical.TScrollbar', background=[('disabled', PANEL), ('active', '#4a5164')],
              lightcolor=[('disabled', PANEL)], darkcolor=[('disabled', PANEL)], arrowcolor=[('disabled', PANEL)])
    return px
