"""Refresh local environment paths after moving the source directory."""
from pathlib import Path
import importlib.metadata
import sys
import venv
from pip._vendor.distlib.scripts import ScriptMaker


def main():
    source = Path(__file__).resolve().parents[1]
    if not (source / 'sitecloner.py').is_file():
        raise SystemExit('Execute esta ferramenta dentro do codigo-fonte do projeto.')
    builder = venv.EnvBuilder(with_pip=False)
    context = builder.ensure_directories(str(source / '.venv'))
    builder.create_configuration(context)
    builder.setup_scripts(context)
    maker = ScriptMaker(None, str(source / '.venv' / 'Scripts'))
    maker.executable = str(source / '.venv' / 'Scripts' / 'python.exe')
    maker.clobber = True
    for distribution in importlib.metadata.distributions():
        for entry in distribution.entry_points:
            if entry.group == 'console_scripts':
                maker.variants = {'', 'X', 'X.Y'} if entry.name == 'pip' else {''}
                maker.make(f'{entry.name} = {entry.value}')
    print('Ambiente de desenvolvimento ajustado:', sys.prefix)


if __name__ == '__main__':
    main()