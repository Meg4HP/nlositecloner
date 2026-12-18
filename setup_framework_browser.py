"""Install only the headless Chromium used by SiteCloner."""
import os
from pathlib import Path
import subprocess
import sys
root=Path(__file__).resolve().parent
if not (root / 'sitecloner.py').is_file(): raise SystemExit('Use a pasta do código-fonte do projeto.')
env=dict(os.environ)
env['PLAYWRIGHT_BROWSERS_PATH']=str(root/'bin/playwright')
env['PLAYWRIGHT_SKIP_BROWSER_GC']='1'
subprocess.run([sys.executable,'-m','playwright','install','chromium','--only-shell'],env=env,check=True,
               creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)