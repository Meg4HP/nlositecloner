"""Display hints without inserting placeholder text into bound input values."""
import tkinter as tk


class EntryPlaceholder:
    def __init__(self, entry, variable, text, background, foreground):
        self.entry = entry
        self.variable = variable
        self.hint = tk.Label(entry, text=text, bg=background, fg=foreground,
                             anchor='w', bd=0, padx=0, pady=0, cursor='xterm', takefocus=False)
        self.hint.bind('<Button-1>', self.focus_entry)
        self.trace = variable.trace_add('write', self.refresh)
        entry.bind('<Configure>', self.refresh)
        entry.bind('<Destroy>', self.dispose)
        self.refresh()

    def focus_entry(self, event=None):
        if self.entry.cget('state') != 'disabled':
            self.entry.focus_set()

    def refresh(self, *_):
        try:
            if self.variable.get():
                self.hint.place_forget()
                return
            inner = self.entry._entry
            self.hint.configure(font=inner.cget('font'))
            self.hint.place(x=inner.winfo_x() + 3, rely=0.5, anchor='w',
                            width=max(1, inner.winfo_width() - 4))
            self.hint.lift()
        except tk.TclError:
            pass

    def dispose(self, event=None):
        try:
            self.variable.trace_remove('write', self.trace)
        except tk.TclError:
            pass