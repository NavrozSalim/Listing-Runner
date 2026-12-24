"""One-click laptops only: get the newest listing bots from the web app. Runs before the runner starts (start.bat).

    python laptop_update.py

The app hands out one package with this runner, the Reverb bot and the Etsy bot. The new files are checked before they
replace the old ones; when anything is wrong the laptop keeps the version it has. The laptop's own settings
(ingest.env), job files and results are never touched, and the sign-ins are outside this folder.
"""
import io
import subprocess
import sys
import time
import warnings
import zipfile
from pathlib import Path

import requests

APP = Path(__file__).resolve().parent.parent   # holds runner, reverb and etsy
VERSION_FILE = 'version.txt'
TRIED_FILE = 'update_tried.txt'   # the version the running bot last restarted for
RETRY_SECONDS = 1800              # that version did not get installed: restart for it again after half an hour
REQUIREMENTS = 'runner/requirements-laptop.txt'
NEEDED = ('runner/poller.py', 'reverb/shared/reverb_edit.py', 'etsy/etsy_edit.py', REQUIREMENTS, VERSION_FILE)
FOLDERS = ('runner/', 'reverb/', 'etsy/')
KEEP = ('runner/ingest.env', 'runner/jobs/', 'reverb/output/', 'etsy/output/')


def config(app=APP):
    """Server and token. Read here and not with poller.py, so a broken poller.py can still be replaced."""
    values = {}
    for line in (Path(app) / 'runner' / 'ingest.env').read_text(encoding='utf-8-sig').splitlines():
        key, sep, value = line.partition('=')
        if sep and not key.strip().startswith('#'):
            values[key.strip()] = value.strip()
    return values


def current_version(app=APP):
    try:
        return (Path(app) / VERSION_FILE).read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _get(cfg, path, http, timeout):
    # A laptop with several accounts has a token for each. One that was moved to another laptop no longer works.
    tokens = dict.fromkeys([cfg['INGEST_TOKEN'], *(value for key, value in cfg.items() if key.startswith('TOKEN_') and value)])
    for token in tokens:
        r = http.get(cfg['INGEST_BASE_URL'].rstrip('/') + path, headers={'Authorization': f'Bearer {token}'}, timeout=timeout)
        if r.status_code not in (401, 403):
            break
    r.raise_for_status()
    return r


def newest_version(cfg, http=requests):
    return str(_get(cfg, '/listing-bot/package/version/', http, 30).json().get('version') or '')


def update_waiting(app=APP, http=requests):
    """True when the running bot should restart for another version. Any problem: False. The version is noted, so an
    update that cannot be installed (GitHub down, a broken package) does not restart the bot every minute."""
    try:
        newest = newest_version(config(app), http)
        if not newest or newest == current_version(app):
            return False
        tried = Path(app) / TRIED_FILE
        if tried.exists() and tried.read_text(encoding='utf-8').strip() == newest \
                and 0 <= time.time() - tried.stat().st_mtime < RETRY_SECONDS:
            return False
        tried.write_text(newest, encoding='utf-8')
    except Exception:
        return False
    return True


def read_package(data):
    """{file name: bytes} of the package, checked: safe names, the main files, and every .py file readable."""
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir():
                continue
            if '\\' in name or ':' in name or '..' in name.split('/') or not (name == VERSION_FILE or name.startswith(FOLDERS)):
                raise ValueError(f'unsafe file name in the package: {name!r}')
            if not name.startswith(KEEP):
                files[name] = z.read(info)
    missing = [name for name in NEEDED if name not in files]
    if missing:
        raise ValueError(f'the package has no {missing[0]}')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        for name, content in files.items():
            if name.endswith('.py'):
                compile(content, name, 'exec')
    return files


def install(files, app=APP, run=subprocess.run):
    """Write the new files. New libraries first, so a failed install leaves the old bot as it was."""
    app = Path(app)
    old = app / REQUIREMENTS
    if files[REQUIREMENTS].split() != (old.read_bytes().split() if old.exists() else []):
        new = app / 'requirements.new.txt'
        new.write_bytes(files[REQUIREMENTS])
        try:
            run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '-r', str(new)], check=True)
        finally:
            new.unlink(missing_ok=True)
    for name in sorted(files, key=lambda n: n == VERSION_FILE):  # the version last: a cut-off update runs again
        target = app / name
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + '.new')
        part.write_bytes(files[name])
        part.replace(target)


def main(app=APP, http=requests, run=subprocess.run, say=print):
    try:
        cfg = config(app)
        newest = newest_version(cfg, http)
        if not newest or newest == current_version(app):
            say(f"The bots are up to date ({current_version(app) or 'no version'}).")
            return 0
        say('Getting the newest version of the bots...')
        files = read_package(_get(cfg, '/listing-bot/package/', http, 120).content)
        install(files, app, run)
        say(f'Updated to version {files[VERSION_FILE].decode().strip()}.')
    except Exception as e:
        say(f'No update this time ({type(e).__name__}: {str(e)[:150]}). The bots start with the version they have.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
