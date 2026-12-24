#!/usr/bin/env python3
"""
Listing Runner: runs the Reverb and Etsy Excel bots for SellerPilot Hub (Auto Bot page).

The server is the master. This laptop:
  1. polls GET <INGEST_BASE_URL>reverb/next-job/ and .../etsy/next-job/ with its ingest token,
  2. downloads that job's Excel,
  3. runs the existing bot script with the Excel path (and --store when set),
  4. when the bot stops, uploads the finished and remaining Excel files and marks the job complete.

While a bot runs, GET .../jobs/<id>/ is checked every few seconds. When the job is
cancelled or deleted on the server, only that bot's Python run and its Chrome window
are stopped. The runner keeps going.

When the server is briefly unavailable (a deploy or restart: HTTP 502/503/504, or no
connection), the runner waits and tries again instead of failing:
  - idle polls stay quiet; one line is logged only if the outage lasts a few minutes,
    and another when the server is back,
  - the Excel download, result upload and "complete" call retry for about 5 minutes,
  - results that still cannot be sent are kept in jobs/<id>/ and sent once the server
    is back, so a finished run is never lost.

The bots, their stores.json, Chrome profiles and VPN settings are never changed here.

A one-click laptop (ONE_CLICK=1 in ingest.env, written by setup) runs one or more accounts. Each account has its own
token (TOKEN_<account>) and its own settings file (stores-<account>.json in ROOT, with the SoftEther connection, IP and
Chrome profile chosen in setup). The accounts take turns, one job at a time, and before each job the Chrome and the IP
of the account before it are closed (listing_setup.py prepare). The bots open Chrome themselves, and the runner updates
itself between jobs (laptop_update.py).

Usage:
  python poller.py              # run forever
  python poller.py --once       # handle at most one job, then exit
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

import requests

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / 'ingest.env'
LOG_FILE = HERE / 'ingest.log'
JOBS_DIR = HERE / 'jobs'
PENDING_NAME = 'pending_report.json'
RUNNING_NAME = 'running.json'   # the job in work, so a restart can finish it
WORKING_NAME = 'working.txt'    # one-click laptop: from the moment a job is taken until its result is sent
STATUS_NAME = 'status.json'     # written by the bot: how far it is and what it waits for
SIGN_IN_NAME = 'signing-in.txt' # listing_setup.py touches it while a person signs in

UPDATE_EXIT = 75                # start.bat gets the newest version and starts again
ALREADY_RUNNING = 76
UPDATE_CHECK_SECONDS = 60
REFUSED_SECONDS = 600           # an account that was moved to another laptop: ask again this seldom

DEFAULT_POLL_INTERVAL = 20      # seconds between next-job polls when idle
DEFAULT_CANCEL_CHECK_EVERY = 5  # seconds between GET /jobs/<id>/ probes
DEFAULT_TIMEOUT = 60
VENDORS = ('reverb', 'etsy')

# The server is restarting or overloaded: wait and try again.
TRANSIENT_STATUSES = {502, 503, 504}
# Waits between attempts; the last value repeats. 8 attempts ~ 5 minutes in total.
RETRY_DELAYS = (5, 15, 30, 60)
IMPORTANT_ATTEMPTS = 8
# Idle polls log nothing until the server has been unreachable this long.
OUTAGE_LOG_AFTER = 180

XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

# job_type -> (script under the bot folder, output folder under the bot folder, done prefix, remaining prefix)
JOB_TYPES: dict[str, tuple[str, str, str, str]] = {
    'reverb-create': (r'create_listing\create_listing.py', 'output', 'Created', 'Remaining'),
    'reverb-stock': (r'price_stock\update_price_stock.py', r'output\price_stock', 'Updated', 'remain-to-update'),
    'reverb-sku': (r'sku_replace\sku_replace.py', r'output\sku_replace', 'Updated', 'remain-to-update'),
    'etsy-create': (r'create_listing\create_listing.py', 'output', 'Created', 'Remaining'),
    'etsy-stock': (r'price_stock\update_price_stock.py', r'output\price_stock', 'Updated', 'remain-to-update'),
    'etsy-sku': (r'sku_replace\sku_replace.py', r'output\sku_replace', 'Updated', 'remain-to-update'),
}

EXIT_NOTES = {
    0: 'Bot finished.',
    2: 'Bot finished. Some rows failed; they are in the remaining file.',
    3: 'Bot stopped on a login or human check that nobody finished in time. Chrome was left open.',
    4: 'Etsy says that access to this shop is temporarily restricted, so the bot stopped at once.',
    130: 'Bot was stopped by the user on the laptop.',
}


def log(msg: str) -> None:
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    line = f'[{ts}] [runner] {msg}'
    print(line, flush=True)
    try:
        with LOG_FILE.open('a', encoding='utf-8') as fh:
            fh.write(line + '\n')
    except Exception:
        pass


def load_env(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


# --------------------------------------------------------------------------- #
# HTTP (same rules as the Costco/HEB poller)                                  #
# --------------------------------------------------------------------------- #

def _normalize_api_url(api_url: str) -> str:
    """Force https:// on non-loopback hosts. A 301 from http would turn POST into GET."""
    url = (api_url or '').strip()
    if not url.lower().startswith('http://'):
        return url
    rest = url[len('http://'):]
    host = rest.split('/', 1)[0].split(':', 1)[0].lower()
    if host in ('localhost', '127.0.0.1', '::1') or host.endswith('.local'):
        return url
    return 'https://' + rest


def _endpoint(api_url: str, suffix: str) -> str:
    return api_url.rstrip('/') + '/' + suffix.lstrip('/')


class ServerUnavailable(Exception):
    """The server did not answer (no connection, timeout, or HTTP 502/503/504) after every attempt."""


def _short_body(resp: requests.Response) -> str:
    """One readable line from a response: the <title> of an HTML error page, else the start of the text."""
    try:
        text = (resp.text or '').strip()
    except Exception:
        return ''
    title = re.search(r'<title>(.*?)</title>', text, re.I | re.S)
    if title:
        return ' '.join(title.group(1).split())
    try:
        detail = resp.json().get('detail')
        if detail:
            return str(detail)[:200]
    except Exception:
        pass
    return ' '.join(text.split())[:200]


def _retry_after(resp: requests.Response | None) -> float:
    if resp is None:
        return 0.0
    try:
        return min(120.0, max(1.0, float(resp.headers.get('Retry-After', ''))))
    except (TypeError, ValueError):
        return 0.0


def _delay(attempt: int) -> float:
    return float(RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)])


class Server:
    """The app, for one token. A one-click laptop has one for each ``account``, with that account's settings file."""

    def __init__(self, base_url: str, token: str, *, timeout: int, verify: bool, account: str = '', stores_file: Path | None = None):
        self.account = account
        self.stores_file = stores_file
        self.refused_until = 0.0
        self.base = _normalize_api_url(base_url).rstrip('/') + '/'
        self.token = token
        self.timeout = timeout
        self.verify = verify
        self.outage_since: float | None = None
        self.outage_logged = False

    def _headers(self) -> dict[str, str]:
        return {'Authorization': f'Bearer {self.token}'}

    def vendor_url(self, vendor: str) -> str:
        return self.base + vendor + '/'

    def _send(
        self, method: str, url: str, *, what: str, attempts: int = 1, timeout: int | None = None,
        files_factory: Callable[[], tuple[dict, list]] | None = None, **kwargs,
    ) -> requests.Response:
        """Send a request, retrying while the server is unavailable.

        Returns any answer that is not 502/503/504 (the caller checks the status).
        Raises ServerUnavailable when every attempt failed that way.
        ``files_factory`` reopens upload files for each attempt.
        """
        last = ''
        for attempt in range(1, attempts + 1):
            resp = None
            handles: list = []
            try:
                extra = {}
                if files_factory is not None:
                    files, handles = files_factory()
                    extra['files'] = files or None
                resp = requests.request(
                    method, url, headers=self._headers(), timeout=timeout or self.timeout,
                    verify=self.verify, allow_redirects=False, **kwargs, **extra,
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = f'{type(exc).__name__}: {str(exc)[:150]}'
            finally:
                for fh in handles:
                    fh.close()
            if resp is not None and resp.status_code not in TRANSIENT_STATUSES:
                return resp
            if resp is not None:
                last = f'HTTP {resp.status_code} {_short_body(resp)}'.strip()
            if attempt == attempts:
                break
            wait = _retry_after(resp) or _delay(attempt)
            log(f'  {what}: server unavailable ({last}). Try {attempt + 1}/{attempts} in {wait:.0f}s.')
            time.sleep(wait)
        raise ServerUnavailable(f'{what}: {last}')

    def _get(self, url: str, *, what: str, attempts: int = 1, **kwargs) -> requests.Response:
        return self._send('GET', url, what=what, attempts=attempts, **kwargs)

    # -- outage bookkeeping for the quiet idle polls ---------------------------- #

    def _outage(self, reason: str) -> None:
        now = time.time()
        if self.outage_since is None:
            self.outage_since = now
        if not self.outage_logged and now - self.outage_since >= OUTAGE_LOG_AFTER:
            self.outage_logged = True
            log(f'Server unavailable for {int(now - self.outage_since)}s ({reason}). Still trying every poll.')

    def _reachable(self) -> None:
        if self.outage_since is not None and self.outage_logged:
            log(f'Server is back after {int(time.time() - self.outage_since)}s.')
        self.outage_since = None
        self.outage_logged = False

    def _refuse(self) -> None:
        if not self.refused_until:
            log(f'{self.account} no longer runs on this laptop: a newer setup file was made for it, or it was removed on '
                'the Auto Bot page.')
        self.refused_until = time.time() + REFUSED_SECONDS

    def refused(self) -> bool:
        return time.time() < self.refused_until

    def check_token(self) -> None:
        """Does this account still run here? Only a clear no counts, not a server that is down."""
        try:
            resp = self._get(_endpoint(self.base, 'listing-bot/package/version/'), what=f'{self.account} check')
        except Exception:
            return
        if resp.status_code in (401, 403):
            self._refuse()

    # -- endpoints --------------------------------------------------------------- #

    def poll_next_job(
        self, vendor: str, stores: list[str] | None = None, version: str = '', shops: str = '', accounts: str = '',
    ) -> dict[str, Any] | None:
        """A job dict, or None. Never raises, so a server outage never stops the runner.

        ``stores`` are the stores this laptop can run; the server only hands out jobs for them.
        ``shops`` are the marketplaces this account is signed in to on a one-click laptop, and ``accounts`` all accounts
        of a laptop that has several, both for the page.
        """
        try:
            params = {'stores': ','.join(stores)} if stores is not None else {}
            if version:
                params['version'] = version
            if shops:
                params['shops'] = shops
            if accounts:
                params['accounts'] = accounts
            resp = self._get(_endpoint(self.vendor_url(vendor), 'next-job/'), what=f'{vendor} poll', params=params or None)
        except ServerUnavailable as exc:
            self._outage(str(exc))
            return None
        except Exception as exc:
            log(f'{vendor} poll error: {exc}')
            return None
        self._reachable()
        if self.account and resp.status_code in (401, 403):
            self._refuse()
            return None
        self.refused_until = 0.0
        if resp.status_code in (301, 302, 303, 307, 308):
            log(f'{vendor} poll redirect -> {resp.headers.get("Location", "")!r}. Use https:// in INGEST_BASE_URL.')
            return None
        if resp.status_code != 200:
            log(f'{vendor} poll failed: HTTP {resp.status_code} {_short_body(resp)}')
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) and data.get('job_id') else None

    def download(self, file_url: str, dest: Path) -> None:
        url = urljoin(self.base, file_url)
        with self._get(url, what='Excel download', attempts=IMPORTANT_ATTEMPTS, stream=True) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f'Excel download failed: HTTP {resp.status_code} {_short_body(resp)}')
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('wb') as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    fh.write(chunk)

    def should_stop(self, vendor: str, job_id: str) -> bool:
        """True when the job was cancelled or deleted. Network errors keep the bot running."""
        try:
            resp = self._get(_endpoint(self.vendor_url(vendor), f'jobs/{job_id}/'), what='status check')
        except ServerUnavailable:
            return False  # the server is restarting; keep the bot going and ask again next time
        except Exception as exc:
            log(f'  status check error: {exc}')
            return False
        if resp.status_code == 404:
            log('  job was deleted on the server.')
            return True
        if resp.status_code != 200:
            log(f'  status check failed: HTTP {resp.status_code} {_short_body(resp)}')
            return False
        try:
            return bool(resp.json().get('cancelled'))
        except ValueError:
            return False

    def progress(self, vendor: str, job_id: str, status: dict[str, Any]) -> bool | None:
        """Tell the page how far the bot is. True when the job was cancelled, None when the server did not take it."""
        try:
            resp = self._send('POST', _endpoint(self.vendor_url(vendor), f'jobs/{job_id}/progress/'), what='progress',
                              json={key: status.get(key) or 0 for key in ('done', 'total')}
                              | {key: str(status.get(key) or '') for key in ('sku', 'waiting')})
            return bool(resp.json().get('cancelled')) if resp.status_code == 200 else None
        except Exception:
            return None

    def upload_results(
        self, vendor: str, job_id: str, done: Path | None, remaining: Path | None, exit_code: int | None,
        note: str, *, attempts: int = IMPORTANT_ATTEMPTS,
    ) -> bool:
        """True when the server took the files (or rejected them for good). Raises ServerUnavailable."""
        def files_factory() -> tuple[dict, list]:
            files, handles = {}, []
            for field, path in (('done_file', done), ('remaining_file', remaining)):
                if path is not None:
                    fh = path.open('rb')
                    handles.append(fh)
                    files[field] = (path.name, fh, XLSX_TYPE)
            return files, handles

        data = {'job_id': job_id, 'note': note}
        if exit_code is not None:
            data['exit_code'] = str(exit_code)
        resp = self._send(
            'POST', self.vendor_url(vendor), what='result upload', attempts=attempts,
            timeout=max(self.timeout, 120), data=data, files_factory=files_factory,
        )
        if resp.status_code != 200:
            log(f'  result upload failed: HTTP {resp.status_code} {_short_body(resp)}')
            return False
        try:
            stats = resp.json().get('stats')
        except ValueError:
            stats = None
        log(f'  results uploaded: {stats}')
        return True

    def complete(self, vendor: str, job_id: str, status: str, note: str, *, attempts: int = IMPORTANT_ATTEMPTS) -> None:
        """Mark the job finished on the server. Raises ServerUnavailable."""
        resp = self._send(
            'POST', _endpoint(self.vendor_url(vendor), f'jobs/{job_id}/complete/'), what='complete',
            attempts=attempts, json={'status': status, 'note': note[:2000]},
        )
        if resp.status_code == 200:
            log(f'  job {job_id} marked {status}.')
        else:
            log(f'  complete failed: HTTP {resp.status_code} {_short_body(resp)}')


# --------------------------------------------------------------------------- #
# Reporting results, with a local copy kept until the server has them          #
# --------------------------------------------------------------------------- #

def _keep_copy(path: Path | None, job_dir: Path) -> str:
    """Copy a result file into the job folder: a later run the same day reuses the bot's output name."""
    if path is None:
        return ''
    job_dir.mkdir(parents=True, exist_ok=True)
    target = job_dir / ('result-' + path.name)
    try:
        shutil.copy2(path, target)
        return str(target)
    except OSError as exc:
        log(f'  could not keep a copy of {path}: {exc}')
        return str(path)


def _save_pending(entry: dict[str, Any]) -> None:
    job_dir = JOBS_DIR / entry['job_id']
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / PENDING_NAME).write_text(json.dumps(entry, indent=2), encoding='utf-8')


def _deliver(server: Server, entry: dict[str, Any], *, attempts: int) -> None:
    """Upload (if not done yet) then complete. Raises ServerUnavailable; progress is kept in ``entry``."""
    if entry.get('upload') and not entry.get('uploaded'):
        done = Path(entry['done']) if entry.get('done') else None
        remaining = Path(entry['remaining']) if entry.get('remaining') else None
        server.upload_results(
            entry['vendor'], entry['job_id'], done, remaining, entry.get('exit_code'), entry['note'], attempts=attempts,
        )
        entry['uploaded'] = True
    server.complete(entry['vendor'], entry['job_id'], entry['status'], entry['note'], attempts=attempts)


def report(
    server: Server, vendor: str, job_id: str, status: str, note: str, *,
    done: Path | None = None, remaining: Path | None = None, exit_code: int | None = None,
    upload: bool = False, attempts: int = IMPORTANT_ATTEMPTS,
) -> None:
    """Send a job's outcome. If the server stays unavailable, keep it on disk to send later."""
    entry: dict[str, Any] = {
        'vendor': vendor, 'job_id': job_id, 'status': status, 'note': note,
        'exit_code': exit_code, 'upload': upload, 'uploaded': False,
        'done': str(done) if done else '', 'remaining': str(remaining) if remaining else '', 'account': server.account,
    }
    try:
        _deliver(server, entry, attempts=attempts)
    except ServerUnavailable as exc:
        job_dir = JOBS_DIR / job_id
        entry['done'] = _keep_copy(done, job_dir) if done else ''
        entry['remaining'] = _keep_copy(remaining, job_dir) if remaining else ''
        _save_pending(entry)
        log(f'  server still unavailable ({exc}). Results kept in {job_dir} and will be sent when it is back.')


def owner(servers: list[Server], entry: dict[str, Any]) -> Server:
    """The account a kept job belongs to. Without a name it is from before this laptop had several (stores.json)."""
    name = entry.get('account')
    return next((s for s in servers if (s.account == name if name else s.stores_file and s.stores_file.name == 'stores.json')),
                servers[0])


def flush_pending(servers: list[Server]) -> bool:
    """Send results that were kept while the server was down. One quiet try each; failures wait for the next loop.

    False while the server is still down: no new job is asked for before the last one's result is there.
    """
    if not JOBS_DIR.is_dir():
        return True
    for pending in sorted(JOBS_DIR.glob(f'*/{PENDING_NAME}')):
        try:
            entry = json.loads(pending.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            log(f'Unreadable saved result {pending}: {exc}')
            continue
        try:
            _deliver(owner(servers, entry), entry, attempts=1)
        except ServerUnavailable:
            _save_pending(entry)  # keeps "uploaded" so the files are not sent twice
            return False  # server still down; try again on the next loop
        except Exception as exc:
            log(f'Could not send saved results for job {entry.get("job_id")}: {exc!r}')
            continue
        log(f'Sent saved results for job {entry["job_id"]}.')
        try:
            pending.unlink()
        except OSError:
            pass
    return True


# --------------------------------------------------------------------------- #
# Bot process                                                                  #
# --------------------------------------------------------------------------- #

def _bot_python(bot_dir: Path, configured: str) -> str:
    if configured:
        return configured
    venv = bot_dir / '.venv' / 'Scripts' / 'python.exe'
    return str(venv) if venv.is_file() else sys.executable


def account_files(root: Path) -> dict[str, Path]:
    """One-click laptop: {account: its settings file}. A laptop set up when it could only have one has it in stores.json."""
    found: dict[str, Path] = {}
    for path in sorted(Path(root).glob('stores*.json')):
        try:
            names = list(json.loads(path.read_text(encoding='utf-8')).get('stores') or {})
        except (OSError, ValueError, AttributeError):
            continue
        if names:
            found.setdefault(names[0], path)
    return found


def account_tokens(cfg: dict[str, str], files: dict[str, Path]) -> dict[str, str]:
    """{account: token} from ingest.env. A laptop set up when it could only have one account has just INGEST_TOKEN."""
    tokens = {key[len('TOKEN_'):]: value for key, value in cfg.items() if key.startswith('TOKEN_') and value}
    if not tokens and files and cfg.get('INGEST_TOKEN'):
        tokens = {next(iter(files)): cfg['INGEST_TOKEN']}
    return tokens


def use(server: Server) -> None:
    """The bots and the functions below read the settings of this account from now on."""
    if server.stores_file:
        os.environ['LISTING_BOT_STORES'] = str(server.stores_file)


def make_ready(account: str) -> str:
    """Several accounts on this laptop: close the Chrome and the IP of the other ones (listing_setup.py prepare).
    '' when the job can start, else why not."""
    try:
        out = subprocess.run([sys.executable, '-u', str(HERE / 'listing_setup.py'), 'prepare'], cwd=str(HERE), capture_output=True,
                             text=True, errors='replace', timeout=300, env={**os.environ, 'SPH_ACCOUNT': account})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f'The laptop could not be made ready for {account}: {exc}'
    for line in out.stdout.splitlines():
        if line.startswith('RESULT '):
            answer = json.loads(line[len('RESULT '):])
            return '' if answer.get('ok') else str(answer.get('why') or 'The laptop is not ready.')
        log(f'  {line}')
    return f'The laptop could not be made ready for {account}: {out.stderr.strip()[-300:]}'


def _stores_file(bot_dir: Path) -> Path:
    """The bot's stores.json, or on a one-click laptop the file that setup wrote for this account (see ``use``)."""
    return Path(os.environ.get('LISTING_BOT_STORES') or bot_dir / 'stores.json')


def _debug_port(bot_dir: Path) -> int:
    """Chrome debug port from the bot's stores.json. Read only, never written."""
    try:
        cfg = json.loads(_stores_file(bot_dir).read_text(encoding='utf-8'))
        return int(cfg.get('debug_port') or 9222)
    except Exception:
        return 9222


def store_problem(bot_dir: Path, store: str) -> str:
    """Why this laptop cannot run ``store`` (empty text when it can). Read only, never written.

    The bot logs in through a Chrome profile named in the bot's stores.json, so a store needs
    its stores.json entry and that profile's folder on this laptop.
    """
    if not store:
        return ''
    try:
        cfg = json.loads(_stores_file(bot_dir).read_text(encoding='utf-8'))
    except Exception as exc:
        return f'stores.json could not be read in {bot_dir}: {exc}'
    stores = {str(k).strip().upper(): v for k, v in (cfg.get('stores') or {}).items()}
    entry = stores.get(store.strip().upper())
    if not isinstance(entry, dict):
        return f'Store {store} is not in this laptop\'s stores.json. Add it, log its Chrome profile in once, then send the job again.'
    profile = str(entry.get('chrome_profile') or '').strip()
    base = str(cfg.get('chrome_user_data_dir') or '').strip()
    # A one-click laptop has its own Chrome folder; Chrome makes the profile in it when it starts.
    if not cfg.get('own_chrome') and profile and base and not (Path(base) / profile).is_dir():
        return f'Store {store} uses Chrome profile "{profile}", which does not exist on this laptop. Create it and log in once, then send the job again.'
    return ''


def _ip_options(bot_dir: Path, store: str) -> list[str]:
    """One-click laptop: the bot connects the SoftEther connection chosen in setup and checks the IP before a shop is
    opened. Without one the laptop's own internet is used."""
    entry = (json.loads(_stores_file(bot_dir).read_text(encoding='utf-8')).get('stores') or {}).get(store.upper()) or {}
    if not entry.get('vpn'):
        return ['--no-vpn', '--skip-ip-check']
    return [] if entry.get('ip') else ['--skip-ip-check']


def signed_in_vendors(vendors: list[str]) -> list[str]:
    """One-click laptop: only the marketplaces a person signed in to here (listing_setup.py). Read before every poll,
    so a new sign-in counts at once. All of them when that is not known."""
    try:
        shops = json.loads(_stores_file(HERE).read_text(encoding='utf-8')).get('shops') or []
    except Exception:
        shops = []
    return [vendor for vendor in vendors if vendor in [str(shop).lower() for shop in shops]] or vendors


def ask_for_missing_shop(accounts: list[str]) -> None:
    """A question in its own program, before the first job: sign in to the marketplace that is not signed in yet?"""
    try:
        subprocess.run([sys.executable, '-u', str(HERE / 'listing_setup.py'), 'ask-missing', str(os.getppid()), *accounts], cwd=str(HERE))
    except OSError as exc:
        log(f'Could not ask for the sign-in: {exc}')


def runnable_stores(bot_dir: Path) -> list[str] | None:
    """Stores this laptop can run for a bot: in its stores.json with the Chrome profile present.

    None when stores.json cannot be read (the server then sends every store and handle_job reports it).
    """
    try:
        cfg = json.loads(_stores_file(bot_dir).read_text(encoding='utf-8'))
    except Exception:
        return None
    return sorted(str(name).strip().upper() for name in (cfg.get('stores') or {})
                  if not store_problem(bot_dir, str(name)))


def stop_bot(proc: subprocess.Popen, port: int) -> None:
    """Stop this bot's Python run and the Chrome it drives. The runner itself stays up."""
    if proc.poll() is None:
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True, text=True)
    # The bot's Chrome is the only chrome.exe started with this remote-debugging port.
    script = (
        "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'chrome.exe' -or "
        "$_.Name -eq 'chromedriver.exe') -and $_.CommandLine -and "
        f"$_.CommandLine -like '*--remote-debugging-port={port}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(['powershell', '-NoProfile', '-Command', script], capture_output=True, text=True)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pass


def _is_running(pid: int, script: str) -> bool:
    """True when this process is still the bot run (Windows gives a number of a closed program out again)."""
    ask = f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"
    try:
        out = subprocess.run(['powershell', '-NoProfile', '-Command', ask], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return False
    return script.lower() in (out or '').lower()


def recover(servers: list[Server], bot_dirs: dict[str, Path]) -> None:
    """The runner was closed or the laptop restarted during a job: stop what is left of that bot run and send the rows
    it had finished, so the page has them and the store is free again."""
    for path in JOBS_DIR.glob(f'*/{WORKING_NAME}') if JOBS_DIR.is_dir() else []:
        path.unlink(missing_ok=True)
    for path in sorted(JOBS_DIR.glob(f'*/{RUNNING_NAME}')) if JOBS_DIR.is_dir() else []:
        try:
            entry = json.loads(path.read_text(encoding='utf-8'))
            script_rel, out_rel, done_prefix, remain_prefix = JOB_TYPES[entry['job_type']]
            bot_dir, pid = bot_dirs[entry['vendor']], int(entry['pid'])
            if _is_running(pid, str(bot_dir / script_rel)):
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)], capture_output=True, text=True)
            (bot_dir / 'output' / 'create_listing.lock').unlink(missing_ok=True)  # of the Etsy run that ended here
            folder, since = bot_dir / out_rel, float(entry['started'])
            done, remaining = newest_output(folder, done_prefix, since), newest_output(folder, remain_prefix, since)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f'The job left from before the restart could not be read ({exc!r}).')
            path.unlink(missing_ok=True)
            continue
        log(f'Job {entry["job_id"]} was cut off by a restart. Sending the rows it had finished.')
        report(owner(servers, entry), entry['vendor'], entry['job_id'], 'done' if (done or remaining) else 'failed',
               'The laptop restarted during this job. The row it was working on can be done or half done: check it in '
               'the shop before you send the remaining file.', done=done, remaining=remaining, upload=True)
        path.unlink(missing_ok=True)


def read_status(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def newest_output(folder: Path, prefix: str, since: float) -> Path | None:
    """The newest <prefix>(YYYY-MM-DD).xlsx (or its -HHMMSS fallback) written after the bot started."""
    pattern = re.compile(rf'^{re.escape(prefix)}\(\d{{4}}-\d{{2}}-\d{{2}}\)(-\d+)?\.xlsx$', re.I)
    found = [
        p for p in folder.glob('*.xlsx')
        if pattern.match(p.name) and p.stat().st_mtime >= since - 2
    ]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def _log_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _read_tail(path: Path, start: int = 0) -> list[str]:
    try:
        with path.open('rb') as fh:
            fh.seek(start)
            text = fh.read().decode('utf-8', errors='replace')
    except OSError:
        return []
    # Selenium dumps long "(No symbol)" stack frames; they never help on the page.
    return [line.rstrip() for line in text.splitlines() if line.strip() and '(No symbol)' not in line]


def bot_error_text(log_path: Path, log_start: int, err_path: Path, limit: int = 1400) -> str:
    """Why the bot failed, for the job note: its error output plus this run's error and FAIL log lines."""
    errors = _read_tail(err_path)[-12:]
    logged = _read_tail(log_path, log_start)
    picked = [line for line in logged if re.search(r'\[(ERROR|CRITICAL|WARNING)\]|\bFAIL\b|Traceback', line)]
    lines = errors + (picked or logged)[-12:]
    text = '\n'.join(lines).strip()
    return text[-limit:] if text else ''


def _safe_name(name: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', Path(name or 'input.xlsx').name).strip(' .')
    return clean if clean.lower().endswith('.xlsx') else (clean or 'input') + '.xlsx'


class BotCancelled(Exception):
    """The job was cancelled or deleted on the page, and its bot was stopped."""


def _watch(
    proc: subprocess.Popen, server: Server, vendor: str, job_id: str, port: int, every: int, status_path: Path,
) -> None:
    """Until the bot ends: tell the page how far it is, and stop it when the job was cancelled."""
    told: dict[str, Any] = {}
    next_check = time.time() + every
    while proc.poll() is None:
        time.sleep(1)
        if time.time() < next_check:
            continue
        next_check = time.time() + every
        status = read_status(status_path)
        cancelled = None
        if status and status != told:
            cancelled = server.progress(vendor, job_id, status)
            if cancelled is not None:
                told = status
        if cancelled is None:
            cancelled = server.should_stop(vendor, job_id)
        if cancelled:
            log('  stopping the bot (cancelled or deleted on the server).')
            stop_bot(proc, port)
            raise BotCancelled


def handle_job(
    job: dict[str, Any], server: Server, bot_dirs: dict[str, Path], cfg: dict[str, str], several: bool = False,
) -> None:
    """``several``: this laptop has more than one account. The file says that a job is in work, so nobody chooses
    another IP in the setup window meanwhile."""
    working = JOBS_DIR / job['job_id'] / WORKING_NAME
    if cfg.get('ONE_CLICK') == '1':
        working.parent.mkdir(parents=True, exist_ok=True)
        working.touch()
    try:
        run_job(job, server, bot_dirs, cfg, several)
    finally:
        working.unlink(missing_ok=True)


def run_job(job: dict[str, Any], server: Server, bot_dirs: dict[str, Path], cfg: dict[str, str], several: bool) -> None:
    vendor = job['vendor']
    job_id = job['job_id']
    job_type = job.get('job_type') or ''
    store = (job.get('store_name') or '').strip()
    log(f'Claimed {job_type} job {job_id} ({job.get("file_name")}){f" store {store}" if store else ""}')

    spec = JOB_TYPES.get(job_type)
    bot_dir = bot_dirs.get(vendor)
    if spec is None or bot_dir is None or not bot_dir.is_dir():
        report(server, vendor, job_id, 'failed', f'This laptop cannot run {job_type}: bot folder not set or missing.')
        return
    script_rel, out_rel, done_prefix, remain_prefix = spec
    script = bot_dir / script_rel
    if not script.is_file():
        report(server, vendor, job_id, 'failed', f'Bot script not found on {cfg.get("RUNNER_NAME") or "laptop"}: {script}')
        return

    problem = store_problem(bot_dir, store)
    if problem:
        who = cfg.get('RUNNER_NAME') or 'laptop'
        log(f'  cannot run store {store}: {problem}')
        report(server, vendor, job_id, 'failed', f'{who} cannot run {store}. {problem}')
        return

    excel = JOBS_DIR / job_id / _safe_name(job.get('file_name') or 'input.xlsx')
    try:
        server.download(job['file_url'], excel)
    except Exception as exc:
        report(server, vendor, job_id, 'failed', f'Could not download the Excel: {exc}')
        return

    if several:
        problem = make_ready(server.account)
        if problem:
            log(f'  the job did not start: {problem}')
            report(server, vendor, job_id, 'failed', f'The job did not start, so nothing was changed in the shop. {problem} Send the file again after that.')
            return

    # Arguments stay separate list items: paths contain spaces.
    args = [_bot_python(bot_dir, cfg.get('POLLER_PYTHON', '')), str(script), str(excel)]
    if store:
        args += ['--store', store]
    if cfg.get('ONE_CLICK') == '1':
        args += _ip_options(bot_dir, store)
    status_path = excel.parent / STATUS_NAME
    status_path.unlink(missing_ok=True)
    port = _debug_port(bot_dir)
    cancel_every = max(2, int(cfg.get('CANCEL_CHECK_EVERY') or DEFAULT_CANCEL_CHECK_EVERY))
    # Each bot logs to <script>.log. Remember where this run starts so only its lines are reported.
    bot_log = script.with_suffix('.log')
    log_start = _log_size(bot_log)
    # Crashes before logging starts (missing Chrome, missing package) only reach stderr, so keep it.
    err_path = excel.parent / 'bot_errors.txt'
    started = time.time()
    log(f'  running {script} ...')
    with err_path.open('w', encoding='utf-8') as err_file:
        proc = subprocess.Popen(
            args, cwd=str(script.parent), creationflags=subprocess.CREATE_NEW_CONSOLE, stderr=err_file,
            env={**os.environ, 'LISTING_BOT_STATUS': str(status_path)},
        )
    running = excel.parent / RUNNING_NAME
    running.write_text(json.dumps({'vendor': vendor, 'job_id': job_id, 'job_type': job_type, 'pid': proc.pid,
                                   'started': started, 'account': server.account}), encoding='utf-8')
    try:
        _watch(proc, server, vendor, job_id, port, cancel_every, status_path)
    except KeyboardInterrupt:
        log('  runner stopped by user. Stopping the bot.')
        stop_bot(proc, port)
        report(server, vendor, job_id, 'failed', 'The laptop runner was stopped. Send the file again.', attempts=2)
        raise
    except BotCancelled:
        return
    finally:
        running.unlink(missing_ok=True)

    code = proc.returncode
    out_dir = bot_dir / out_rel
    done = newest_output(out_dir, done_prefix, started)
    remaining = newest_output(out_dir, remain_prefix, started)
    note = EXIT_NOTES.get(code, f'Bot exited with code {code}.')
    if done is None and remaining is None:
        note += ' The bot wrote no result files.'
    if code != 0:
        detail = bot_error_text(bot_log, log_start, err_path)
        if detail:
            note += '\nBot output:\n' + detail
    log(f'  bot exited with code {code}. done={done} remaining={remaining}')
    if code != 0 and detail:
        log('  why (from the bot):\n    ' + detail.replace('\n', '\n    '))
    report(
        server, vendor, job_id, 'done' if (done or remaining) else 'failed', note,
        done=done, remaining=remaining, exit_code=code, upload=True,
    )


# --------------------------------------------------------------------------- #
# Main loop                                                                    #
# --------------------------------------------------------------------------- #

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Run Reverb/Etsy Excel jobs from SellerPilot Hub')
    parser.add_argument('--once', action='store_true', help='Handle at most one job, then exit')
    parser.add_argument('--interval', type=int, default=0, help='Seconds between polls when idle')
    return parser.parse_args()


_lock = None  # kept open while this runner lives


def only_one(root: Path) -> bool:
    """False when this one-click laptop's bot already runs: two would work on the same job."""
    global _lock
    import msvcrt

    _lock = (root / 'runner.lock').open('a+')
    try:
        _lock.seek(0)
        msvcrt.locking(_lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def signing_in(root: Path) -> bool:
    """A person signs in to the shops right now in the bot's Chrome (listing_setup.py): no job starts meanwhile."""
    try:
        return time.time() - (root / SIGN_IN_NAME).stat().st_mtime < 30
    except OSError:
        return False


def main() -> int:
    args = parse_args()
    cfg = load_env(ENV_FILE)
    one_click = cfg.get('ONE_CLICK') == '1'
    root = Path(cfg.get('ROOT') or HERE)
    if one_click:
        os.environ['LISTING_BOT_DATA'] = str(root / 'data')
        if not only_one(root):
            log('The listing bot already runs on this laptop. This window closes.')
            return ALREADY_RUNNING
        import laptop_update
    base = cfg.get('INGEST_BASE_URL', '')
    files = account_files(root) if one_click else {}
    # A laptop set up by hand has one token for all its stores, so one entry without a name.
    tokens = account_tokens(cfg, files) if one_click else {'': cfg.get('INGEST_TOKEN', '')}
    accounts = sorted(name for name, token in tokens.items() if token and (name in files or not one_click))
    if one_click and not accounts:
        log('The settings of this laptop are missing. Double-click the setup file of an account again (Auto Bot, Laptops).')
        return 2
    if not base or not accounts:
        log(f'Set INGEST_BASE_URL and INGEST_TOKEN in {ENV_FILE}')
        return 2
    bot_dirs = {
        vendor: Path(cfg[key])
        for vendor, key in (('reverb', 'REVERB_BOT_DIR'), ('etsy', 'ETSY_BOT_DIR'))
        if cfg.get(key)
    }
    vendors = [v for v in VENDORS if v in bot_dirs]
    if not vendors:
        log('Set REVERB_BOT_DIR and/or ETSY_BOT_DIR in ingest.env')
        return 2
    servers = [Server(
        base, tokens[name],
        timeout=int(cfg.get('INGEST_TIMEOUT') or DEFAULT_TIMEOUT),
        verify=(cfg.get('INGEST_VERIFY_SSL', '1') != '0'),
        account=name, stores_file=files.get(name),
    ) for name in accounts]
    several = len(files) > 1
    use(servers[0])
    interval = args.interval or int(cfg.get('POLLER_INTERVAL') or DEFAULT_POLL_INTERVAL)
    version = laptop_update.current_version() if one_click else ''
    log(f'Listing Runner started. Polling {", ".join(vendors)} every {interval}s at {servers[0].base}'
        + (f'. Accounts: {", ".join(accounts)}' if several else '') + (f'. Bot version {version}' if version else ''))
    recover(servers, bot_dirs)
    if several:
        for server in servers:
            server.check_token()
    here = [server.account for server in servers if not server.refused()]
    if one_click and here:
        ask_for_missing_shop(here)
    next_update = time.time() + UPDATE_CHECK_SECONDS

    while True:
        if one_click and time.time() >= next_update:
            next_update = time.time() + UPDATE_CHECK_SECONDS
            if laptop_update.update_waiting():
                log('A new bot version is ready. Restarting with it.')
                return UPDATE_EXIT
        # Results kept during an earlier outage go first.
        if not flush_pending(servers) or (one_click and signing_in(root)):
            if args.once:
                return 0
            time.sleep(interval)
            continue
        # One job at a time: the bots share the Chrome debug port, and a laptop has one IP.
        job = None
        here = [server.account for server in servers if not server.refused()]
        for server in servers:
            if server.refused():
                continue
            use(server)
            active = signed_in_vendors(vendors) if one_click else vendors
            for vendor in active:
                job = server.poll_next_job(
                    vendor, runnable_stores(bot_dirs[vendor]), version, ','.join(active) if one_click else '',
                    ','.join(sorted(here)) if len(here) > 1 else '')
                if job or server.refused():
                    break
            if job:
                job.setdefault('vendor', vendor)
                break
        if job:
            servers = [other for other in servers if other is not server] + [server]    # the accounts take turns
            try:
                handle_job(job, server, bot_dirs, cfg, several)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                log(f'job crashed: {exc!r}')
                report(server, job['vendor'], job['job_id'], 'failed', f'Runner error: {exc!r}'[:500])
            if args.once:
                return 0
            continue
        if args.once:
            return 0
        time.sleep(interval)


def _run_forever() -> int:
    """Restart after an unexpected error instead of dying. Ctrl+C stops it."""
    while True:
        try:
            return main()
        except KeyboardInterrupt:
            log('interrupted - bye')
            return 130
        except SystemExit:
            raise
        except Exception as exc:
            log(f'FATAL: {exc!r} - restarting in 30s')
            try:
                time.sleep(30)
            except KeyboardInterrupt:
                return 130


if __name__ == '__main__':
    sys.exit(_run_forever())
