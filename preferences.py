"""Small portable preferences file, separate from every downloaded site."""
from configparser import ConfigParser, Error
import os
from pathlib import Path
import sys
import tempfile

def preferences_path():
    override = os.environ.get('SITECLONER_PREFERENCES')
    if override:
        return Path(override)
    root = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    return root / 'SiteCloner-preferencias.ini'

def load_framework_preference(path=None):
    parser = ConfigParser()
    try:
        parser.read(path or preferences_path(), encoding='utf-8')
        return parser.getboolean('avancado', 'detectar_frameworks', fallback=False)
    except (ValueError, OSError, Error):
        # Broken optional preferences must never prevent traditional downloads.
        return False

def save_framework_preference(enabled, path=None):
    target = Path(path or preferences_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    parser = ConfigParser()
    parser['avancado'] = {'detectar_frameworks': str(bool(enabled)).lower()}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, prefix='preferencias-', suffix='.tmp', delete=False) as stream:
            parser.write(stream)
            temporary = Path(stream.name)
        temporary.replace(target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)