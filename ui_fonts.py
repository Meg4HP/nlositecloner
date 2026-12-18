"""Load the packaged Geist files privately for the Windows application."""
import atexit
import ctypes
import importlib.util
import os
import shutil
import tempfile
from pathlib import Path


class FontResources:
    def __init__(self):
        self.temp = None
        self.paths = []
        self.library = None
        self.shapes_loaded = False
        if os.name != "nt":
            return
        self.library = ctypes.WinDLL("gdi32")
        self.library.AddFontResourceExW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        self.library.RemoveFontResourceExW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        # GDI cannot load fonts directly from some mapped/UNC volumes (Cryptomator).
        # Stage only these resources locally; no system-wide font installation.
        self.temp = tempfile.TemporaryDirectory(prefix="sitecloner-fonts-")
        sources = sorted((Path(__file__).resolve().parent / "assets" / "fonts").glob("*.ttf"))
        toolkit = importlib.util.find_spec("customtkinter")
        if toolkit and toolkit.origin:
            shapes = Path(toolkit.origin).parent / "assets" / "fonts" / "CustomTkinter_shapes_font.otf"
            if shapes.is_file():
                sources.append(shapes)
        for source in sources:
            local = Path(self.temp.name) / source.name
            shutil.copyfile(source, local)
            if self.library.AddFontResourceExW(str(local), 0x10, None):
                self.paths.append(local)
                if source.suffix == ".otf":
                    self.shapes_loaded = True
        atexit.register(self.close)

    def close(self):
        for path in self.paths:
            self.library.RemoveFontResourceExW(str(path), 0x10, None)
        self.paths.clear()
        if self.temp is not None:
            self.temp.cleanup()
            self.temp = None