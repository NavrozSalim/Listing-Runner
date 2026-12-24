"""One-click listing laptop: the settings of its accounts. Each account has its own file (stores-<account>.json) with its
IP (SoftEther connection), its Chrome and its marketplaces, so a laptop can run several accounts, one job at a time.
The windows that ask are in setup/listing.ps1, which calls these for the account in SPH_ACCOUNT:

    python listing_setup.py configure     (SPH_SERVER, SPH_TOKEN and SPH_ACCOUNT come from the setup file)
    python listing_setup.py accounts      the accounts of this laptop
    python listing_setup.py hold          no job starts while a person chooses; code 5 when the bot is working
    python listing_setup.py connections   the SoftEther connections of this laptop
    python listing_setup.py connect       connects SPH_VPN (empty: the laptop's own internet) and tells the IP
    python listing_setup.py profiles      the Chrome profiles to choose from
    python listing_setup.py shops         the marketplaces, and which this laptop works for
    python listing_setup.py save          writes down SPH_VPN, SPH_IP, SPH_CHROME and SPH_PROFILE
    python listing_setup.py sign-in       opens the shops of SPH_SHOPS in that profile until they are signed in
    python listing_setup.py ask-missing   (started by the runner) asks to sign in to a shop that is not signed in yet
    python listing_setup.py prepare       (started by the runner) no Chrome and no IP of another account before a job

A choice is asked for with one line "RESULT <json>". Nothing is typed here for the person.
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import poller

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent          # %USERPROFILE%\SellerPilotListingBot: app (runner, reverb, etsy), chrome, data, python
PORT = 9333                        # not 9222: a bot set up by hand on the same laptop uses that
SIGN_IN_MINUTES = 60
ASK_SECONDS = 30                   # nobody at the laptop: the bot starts without an answer
ASKED_SIGN_IN_MINUTES = 15
ASKED_NAME = 'asked.txt'
HOLD_MINUTES = 20                  # for the person at the IP and profile windows
IP_CHANGE_SECONDS = 40             # after connecting, until the internet really goes through the connection
SIGNED_IN_NAME = 'signed-in.txt'   # in the bot's own Chrome folder: a person signed in there
SHOPS = {
    'Reverb': ('https://reverb.com/', '/my/', 'https://reverb.com/my/selling/listings'),
    'Etsy': ('https://www.etsy.com/', '/your/', 'https://www.etsy.com/your/shops/me/tools/listings'),
}


def configure(env=os.environ, root=ROOT):
    server, token, account = (str(env.get(key) or '').strip() for key in ('SPH_SERVER', 'SPH_TOKEN', 'SPH_ACCOUNT'))
    if not (server and token and account):
        print('Start setup with the file you downloaded from the app (Auto Bot, Laptops).')
        return 1
    root, app = Path(root), Path(root) / 'app'
    chrome = root / 'chrome' / account   # per account, so another account never gets these sign-ins
    chrome.mkdir(parents=True, exist_ok=True)
    (root / 'data').mkdir(exist_ok=True)
    files, settings = poller.account_files(root), app / 'runner' / 'ingest.env'
    tokens = {**poller.account_tokens(poller.load_env(settings), files), account: token}     # the others keep theirs
    if account not in files:             # the same account keeps the IP and profile that were chosen before
        write_stores(root, {
            'own_chrome': True, 'debug_port': PORT, 'chrome_user_data_dir': str(chrome),
            'stores': {account: {'chrome_profile': 'Default'}},
        })
    names = sorted(name for name in poller.account_files(root) if name in tokens)
    settings.write_text('\n'.join([
        '# Written by setup. Do not share: the tokens connect this laptop to your account.',
        f'INGEST_BASE_URL={server}/api/v1/ingest/', f'INGEST_TOKEN={token}', *(f'TOKEN_{name}={tokens[name]}' for name in names),
        'ONE_CLICK=1', f"RUNNER_NAME={', '.join(names)} laptop", f'ROOT={root}',
        f"REVERB_BOT_DIR={app / 'reverb'}", f"ETSY_BOT_DIR={app / 'etsy'}", '',
    ]), encoding='utf-8')
    print(f"  This laptop runs the listing jobs of {' and '.join(names)}.")
    return 0


def stores_path(root, account):
    """The settings file of an account. A laptop set up before it could have several accounts has it in stores.json."""
    return poller.account_files(root).get(account) or Path(root) / f'stores-{account}.json'


def read_stores(root, account=''):
    try:
        return json.loads(stores_path(root, account or this_account(root)).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def write_stores(root, cfg):
    path = stores_path(root, next(iter(cfg['stores'])))
    part = path.with_name(path.name + '.new')
    part.write_text(json.dumps(cfg, indent=2), encoding='utf-8')
    part.replace(path)


def this_account(root=ROOT):
    """The account that is set up now (SPH_ACCOUNT), else the first one of this laptop, or ''."""
    names, now = sorted(poller.account_files(root)), os.environ.get('SPH_ACCOUNT') or ''
    return now if now in names else next(iter(names), '')


def other_accounts(root, account):
    """{account: its settings} of the other accounts on this laptop."""
    return {name: read_stores(root, name) for name in sorted(poller.account_files(root)) if name != account}


# --- which marketplaces the account has on this laptop -------------------------------------------------

def active_shops(root=ROOT, account=''):
    """The shops this laptop works for ("Reverb", "Etsy"). None: never asked, then both."""
    cfg = read_stores(root, account)
    names = cfg.get('shops')
    if names is None:   # set up before setup asked this: the shops that were signed in then
        try:
            names = (Path(cfg['chrome_user_data_dir']) / SIGNED_IN_NAME).read_text(encoding='utf-8').split(', ')
        except (OSError, KeyError):
            return None
    return [shop for shop in SHOPS if shop in names] or None


def set_shops(root, names):
    write_stores(root, {**read_stores(root), 'shops': [shop for shop in SHOPS if shop in names]})


def popup(text, title, seconds=ASK_SECONDS, run=subprocess.run):
    """A Yes/No window that closes by itself. True only for Yes."""
    ask = '(New-Object -ComObject WScript.Shell).Popup($env:SPH_ASK, [int]$env:SPH_SECONDS, $env:SPH_TITLE, 4 + 32 + 4096)'
    try:
        out = run(['powershell', '-NoProfile', '-Command', ask], capture_output=True, text=True, timeout=seconds + 60,
                  env={**os.environ, 'SPH_ASK': text, 'SPH_TITLE': title, 'SPH_SECONDS': str(seconds)}).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return (out or '').strip() == '6'


def ask_missing(window='', root=ROOT, ask=popup, bot=None, say=print, accounts=()):
    """The bot starts: does the person want to sign in to the shop that is not signed in here yet? Once per window of
    the bot (``window``), so not again after an update. Without an answer the bot starts with the shops it has."""
    root, missing = Path(root), {}
    for account in accounts or sorted(poller.account_files(root)):
        known = active_shops(root, account)
        if known and len(known) < len(SHOPS):
            missing[account] = [shop for shop in SHOPS if shop not in known]
    asked = root / 'data' / ASKED_NAME
    last, age = (asked.read_text(encoding='utf-8'), time.time() - asked.stat().st_mtime) if asked.exists() else ('', 0)
    asked.parent.mkdir(exist_ok=True)
    asked.write_text(window, encoding='utf-8')
    if not missing or (window and last == window) or (last == 'setup' and age < 600):    # setup asked it just now
        return 0
    if len(missing) > 1:        # one question first, not one after the other when nobody is there
        lines = '\n'.join(f"{account}: {' and '.join(shops)}" for account, shops in missing.items())
        say('Some accounts are not signed in everywhere on this laptop. A window asks if you want to do that now.')
        if not ask(f'Not signed in on this laptop yet:\n\n{lines}\n\nDo you want to sign in now? It then asks for each one.\n\n'
                   f'No answer in {ASK_SECONDS} seconds: the bot starts with what it has.', 'Listing bot'):
            say('The bot starts with what it has. It asks again when you start it the next time.')
            return 0
    for account, shops in missing.items():
        os.environ['SPH_ACCOUNT'] = account
        code = ask_one(account, shops, root, ask, bot, say)
    return code


def ask_one(account, missing, root, ask, bot, say):
    known = active_shops(root, account)
    shops, have = ' and '.join(missing), ' and '.join(known)
    say(f'{account} is not signed in to {shops} on this laptop. A window asks if you want to do that now.')
    if not ask(f'{account} is not signed in to {shops} on this laptop yet.\n\nDo you want to sign in to {shops} now?\n\n'
               f'No answer in {ASK_SECONDS} seconds: the bot starts with {have} only.', f'{account} listing bot'):
        say(f'The bot runs {have} jobs only. It asks again when you start it the next time.')
        return 0
    bot = bot or reverb_bot(root)
    cfg, vpncmd = read_stores(root, account), find_vpncmd()
    vpn = cfg['stores'][account].get('vpn') or ''
    close_chrome(bot, cfg)
    if vpn or other_accounts(root, account):    # the shop must see the IP of this account from the first page on
        result = connect(vpn, bot, vpncmd, connections(vpncmd), say)
        if not result['ok']:
            say(f"{result['why']} So {shops} was not opened. The bot starts with {have} only.")
            return 0
    return sign_in(root, bot, say, missing, keep=known, minutes=ASKED_SIGN_IN_MINUTES)


# --- which IP: a connection of the SoftEther VPN Client ----------------------------------------------

def find_vpncmd(env=os.environ):
    bases = [Path(env[key]) for key in ('ProgramFiles', 'ProgramFiles(x86)') if env.get(key)]
    return next((found for base in bases for found in sorted(base.glob('SoftEther VPN Client*/vpncmd.exe'))), None)


def connections(vpncmd, run=subprocess.run):
    """[{name, server, on}] of the SoftEther VPN Client on this laptop. Read only."""
    if not vpncmd:
        return []
    try:
        out = run([str(vpncmd), 'localhost', '/CLIENT', '/CSV', '/CMD', 'AccountList'], capture_output=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    # A line for the client, an empty line, the headings, then: name, status, server, hub, network adapter.
    rows = [row for row in csv.reader(io.StringIO((out or b'').decode('utf-8', 'replace'))) if len(row) >= 5][1:]
    return [{'name': row[0], 'server': re.sub(r'(:\d+)?\s*\(.*$', '', row[2]).strip(), 'on': row[1].strip().lower() != 'offline'}
            for row in rows if row[0]]


def connect(name, bot, vpncmd, found, say=print):
    """Turn on this connection only ('' for none). {'ok', 'ip', 'why'}: ip is what the shops will see."""
    others = [row['name'] for row in found if row['on'] and row['name'] != name]
    already = any(row['on'] and row['name'] == name for row in found)
    before = '' if already and not others else bot.read_ip()
    for other in others:
        say(f'Turning off the connection {other}.')
        bot.run_vpncmd(vpncmd, ['AccountDisconnect', other], timeout=20)
    if others and name and not already:
        # The laptop's own IP comes back first. It must not be taken for the IP of the new connection.
        end = time.time() + IP_CHANGE_SECONDS
        while time.time() < end:
            time.sleep(3)
            own = bot.read_ip()
            if own and own != before:
                before = own
                break
    if name:
        say(f'Connecting {name}...')
        if not (bot.vpn_account_status(vpncmd, name) == 'up' or (
                bot.connect_store_vpn(vpncmd, name) and bot.wait_for_vpn(vpncmd, name))):
            bot.run_vpncmd(vpncmd, ['AccountDisconnect', name], timeout=20)
            return {'ok': False, 'ip': '', 'why': f'{name} does not connect. Connect it once by hand in SoftEther to see why, or choose another one.'}
    ip, end = '', time.time() + IP_CHANGE_SECONDS
    while time.time() < end:     # the internet goes through it a few seconds after it says connected
        ip = bot.read_ip()
        if ip and (ip != before or not (name or others)):
            return {'ok': True, 'ip': ip, 'why': ''}
        time.sleep(3)
    if not ip:
        return {'ok': False, 'ip': '', 'why': 'There is no internet with this choice. Choose another one.'}
    return {'ok': True, 'ip': ip, 'why': '' if already or not name else 'The IP did not change.'}


# --- which Chrome profile ------------------------------------------------------------------------------

def old_bot_chromes(places=None):
    """Chrome folders of listing bots set up by hand on this laptop, with the shops signed in."""
    if places is None:
        home = Path.home()
        places = [Path('C:/'), Path('D:/'), home, home / 'Desktop', home / 'Documents', home / 'Downloads']
    found = {}
    for place in places:
        for pattern in ('*/chrome_debug_data', '*/*/chrome_debug_data'):
            try:
                found.update({str(path).lower(): path for path in Path(place).glob(pattern) if path.is_dir()})
            except OSError:
                continue
    return list(found.values())


def profiles_in(folder):
    """[(folder name, the name Chrome shows, email)]"""
    try:
        info = json.loads((folder / 'Local State').read_text(encoding='utf-8-sig'))['profile']['info_cache']
    except Exception:
        info = {}
    names = [path.parent.name for path in folder.glob('*/Preferences') if re.fullmatch(r'Default|Profile \d+', path.parent.name)]
    names.sort(key=lambda name: 0 if name == 'Default' else int(name.split()[-1]))
    return [(name, str(info.get(name, {}).get('name') or name), str(info.get(name, {}).get('user_name') or '')) for name in names]


def profiles(root=ROOT, old=None):
    """What the profile window shows: {text, chrome, profile, ready, chosen}. ready: signed in there before.

    Profiles of the normal Chrome are not in it: since version 136 Chrome does not let any program work in them, and a
    copy opens signed out. So the bot has its own Chrome for the account, where a person signs in once.
    """
    root, account, cfg = Path(root), this_account(root), read_stores(root)
    own = root / 'chrome' / account
    used = (own / SIGNED_IN_NAME).exists()
    rows = [{'text': f'{account}   (the bot\'s own Chrome, ' + ('signed in before)' if used else 'new: sign in once)'),
             'chrome': str(own), 'profile': 'Default', 'ready': used, 'name': account}]
    for folder in old_bot_chromes() if old is None else old:
        for profile, name, email in profiles_in(folder):
            rows.append({'text': f'{name}{f"   {email}" if email else ""}   (the older bot in {folder.parent} uses this one)',
                         'chrome': str(folder), 'profile': profile, 'ready': True, 'name': name})
    # Never the sign-ins of another account on this laptop: its products would go to the wrong shop.
    taken = {(other.get('chrome_user_data_dir'), other['stores'][name].get('chrome_profile') or 'Default')
             for name, other in other_accounts(root, account).items()}
    rows = [row for row in rows if (row['chrome'], row['profile']) not in taken]
    now = (cfg.get('chrome_user_data_dir'), ((cfg.get('stores') or {}).get(account) or {}).get('chrome_profile'))
    named = [i for i, row in enumerate(rows) if row['ready'] and row['name'].strip().upper() == account]
    chosen = next((i for i, row in enumerate(rows) if row['ready'] and (row['chrome'], row['profile']) == now),
                  named[0] if named else 0)
    return [{**row, 'chosen': i == chosen} for i, row in enumerate(rows)]


def name_chrome(folder, name):
    """Show the account's name on the bot's own Chrome, so a person knows which Chrome this is. Only while it is closed."""
    shown = {'name': name, 'is_using_default_name': False}
    for path, place in ((folder / 'Default' / 'Preferences', lambda data: data.setdefault('profile', {})),
                        (folder / 'Local State', lambda data: data.setdefault('profile', {}).setdefault('info_cache', {}).setdefault('Default', {}))):
        try:
            data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            place(data).update(shown if path.name == 'Local State' else {'name': name})
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(path.name + '.new')
            part.write_text(json.dumps(data), encoding='utf-8')
            part.replace(path)
        except (OSError, ValueError, AttributeError, TypeError):
            continue        # only a name: Chrome works without it


def save(env=os.environ, root=ROOT, found=(), vpncmd=None):
    """Write the chosen IP and profile where both bots and the runner read them."""
    cfg, account = read_stores(root), this_account(root)
    vpn = str(env.get('SPH_VPN') or '')
    entry = {'chrome_profile': env.get('SPH_PROFILE') or 'Default'}
    was = (cfg.get('chrome_user_data_dir'), ((cfg.get('stores') or {}).get(account) or {}).get('chrome_profile'))
    if vpn:
        entry.update(vpn=vpn, ip=str(env.get('SPH_IP') or ''))
    cfg.update(chrome_user_data_dir=env.get('SPH_CHROME') or str(Path(root) / 'chrome' / account), stores={account: entry},
               vpncmd_path=str(vpncmd or ''), other_vpns=[row['name'] for row in found if row['name'] != vpn] if vpn else [])
    if was != (cfg['chrome_user_data_dir'], entry['chrome_profile']):
        cfg.pop('shops', None)      # another Chrome profile: what was signed in before does not count
    write_stores(root, cfg)
    own = Path(root) / 'chrome' / account
    if Path(cfg['chrome_user_data_dir']) == own:
        name_chrome(own, f'{account} listing bot')
    return 0


def hold(root=ROOT):
    """Keep new jobs away while a person chooses. 5: a job is running, so its IP must stay as it is."""
    marker = Path(root) / poller.SIGN_IN_NAME
    marker.touch()
    until = time.time() + HOLD_MINUTES * 60
    os.utime(marker, (until, until))
    time.sleep(3)      # a job that was being handed out right now shows itself
    if bot_is_working(root):
        marker.unlink(missing_ok=True)
        return 5
    return 0


def close_chrome(bot, cfg):
    """All accounts use one debug port, so a Chrome that is still open there can be another account's. True: none is open."""
    port = int(cfg.get('debug_port') or PORT)
    bot.close_bot_chrome(port)
    return not bot.chrome_tabs(port)


def prepare(account, root=ROOT, bot=None, vpncmd=None, found=(), say=print):
    """Before a job on a laptop with several accounts: {'ok', 'why'}. The account before this one leaves nothing behind:
    first its Chrome is closed, then its IP is turned off. The bot itself connects the account's own connection and
    checks the IP before it opens the shop."""
    bot, cfg = bot or reverb_bot(root), read_stores(root, account)
    vpn = cfg['stores'][account].get('vpn') or ''
    if not close_chrome(bot, cfg):
        return {'ok': False, 'why': 'A Chrome window of the listing bot is still open and does not close. Close it on the laptop.'}
    if vpn:
        for row in found:
            if row['on'] and row['name'] != vpn:
                say(f"Turning off the connection {row['name']}.")
                bot.run_vpncmd(vpncmd, ['AccountDisconnect', row['name']], timeout=20)
        return {'ok': True, 'why': ''}
    result = connect('', bot, vpncmd, found, say)
    theirs = {entry.get('ip'): name for name, other in other_accounts(root, account).items()
              for entry in other['stores'].values() if entry.get('vpn') and entry.get('ip')}
    if result['ok'] and result['ip'] in theirs:
        return {'ok': False, 'why': f"The laptop still has the IP {result['ip']} of {theirs[result['ip']]}. "
                                    f'{account} uses the laptop\'s own internet.'}
    return {'ok': result['ok'], 'why': '' if result['ok'] else 'The laptop has no internet without a SoftEther connection.'}


def reverb_bot(root=ROOT):
    """The Reverb bot's own functions to find, look at and close the bots' Chrome."""
    os.environ['LISTING_BOT_STORES'] = str(stores_path(root, this_account(root)))
    sys.path.insert(0, str(Path(root) / 'app' / 'reverb' / 'create_listing'))
    import create_listing

    return create_listing


def bot_is_working(root=ROOT):
    if not any(list(poller.JOBS_DIR.glob(f'*/{name}')) for name in (poller.RUNNING_NAME, poller.WORKING_NAME)):
        return False
    if poller.only_one(Path(root)):     # the bot is not running: the file is left from a restart
        poller._lock.close()
        return False
    return True


def shop_state(tabs, shop):
    """'in' on a page of the account itself, 'sign-in' on a sign-in page, 'other' elsewhere in the shop, '' without a tab."""
    home, account_part, _ = SHOPS[shop]
    # A captcha page keeps the address of the page behind it, so its title tells.
    urls = [str(tab.get('url')) for tab in tabs if str(tab.get('url') or '').startswith(home)
            and not re.search(r'just a moment|are you human|verifying|captcha', str(tab.get('title') or ''), re.I)]
    if any(account_part in url and 'signin' not in url for url in urls):
        return 'in'
    if any(word in url for url in urls for word in ('signin', 'login', 'signup', 'join')):
        return 'sign-in'
    return 'other' if urls else ''


def sign_in(root=ROOT, bot=None, say=print, shops=None, keep=None, minutes=SIGN_IN_MINUTES):
    """Open these shops until a person is signed in. The laptop then works for those, and for the shops in ``keep``.

    0: signed in to all of them. 3: to one of them. 4: to none. 5: the bot is working on a job. 6: not the chosen IP."""
    root = Path(root)
    if bot_is_working(root):
        say('The bot is working on a job right now, with its own Chrome window open.')
        say('Does it ask you to sign in? Then do it in that window. If not, wait until the job is done.')
        return 5
    bot = bot or reverb_bot(root)
    cfg = read_stores(root)
    chrome, folder, _ = bot.resolve_paths(cfg)
    port, account = int(cfg['debug_port']), next(iter(cfg['stores']))
    entry, marker = cfg['stores'][account], root / poller.SIGN_IN_NAME
    before = active_shops(root)
    shops = [shop for shop in SHOPS if shop in (shops or before or SHOPS)]
    keep = [shop for shop in before or [] if shop in shops] if keep is None else keep
    if before is None:
        set_shops(root, shops)
    if entry.get('ip') and bot.read_ip() != entry['ip']:
        say(f"This laptop does not have the IP {entry['ip']} of {account} now, so the shops were not opened.")
        return 6

    def open_chrome(*urls):
        subprocess.Popen([str(chrome), f'--remote-debugging-port={port}', f'--user-data-dir={folder}',
                          f"--profile-directory={entry.get('chrome_profile') or 'Default'}", '--no-first-run',
                          '--no-default-browser-check', *urls])

    marker.touch()
    pages = [SHOPS[shop][2] for shop in shops]
    say(f"Chrome opens. Sign in to the {account} account in {' and in '.join(shops)}.")
    say('Signed in already? Then it closes by itself after a few seconds.')
    if len(shops) > 1:
        say('Cannot sign in to one of them now? Sign in to the other one, then close that Chrome window.')
    open_chrome(*pages)
    done, seen, lost, opened, closed = set(), {}, {}, False, 0
    end = time.time() + minutes * 60
    try:
        while time.time() < end and len(done) < len(shops):
            time.sleep(2)
            marker.touch()
            tabs = [tab for tab in bot.chrome_tabs(port) if tab.get('type') in (None, 'page')]
            if not tabs:
                closed += 1
                if closed >= (3 if opened else 90):
                    break
                if not opened and closed == 10:
                    say('Chrome does not answer. Close every other window of a listing bot\'s Chrome on this laptop.')
                if not opened and closed in (25, 50, 75):
                    open_chrome(*pages)
                continue
            opened, closed = True, 0
            for shop in shops:
                if shop in done:
                    continue
                state = shop_state(tabs, shop)
                seen[shop] = seen.get(shop, 0) + 1 if state == 'in' else 0
                if seen[shop] >= 3:     # three looks in a row: not just passing by on the way to the sign-in page
                    done.add(shop)
                    say(f'  {shop}: signed in.')
                # Signed in, but the shop went to its home page: open the listings page to be sure. Three times at most.
                lost[shop] = lost.get(shop, 0) + 1 if state == 'other' else lost.get(shop, 0)
                if state == 'other' and lost[shop] in (8, 30, 60):
                    open_chrome(SHOPS[shop][2])
        bot.close_bot_chrome(port)      # asks it to close, so Chrome keeps the sign-ins
    finally:
        marker.unlink(missing_ok=True)
    active = [shop for shop in SHOPS if shop in done or shop in keep]
    set_shops(root, active or shops)    # signed in to none: the bot asks when a job needs the shop
    if done and Path(folder) == root / 'chrome' / account and Path(folder).is_dir():
        (Path(folder) / SIGNED_IN_NAME).write_text(', '.join(active), encoding='utf-8')
    for shop in shops:
        if shop not in done:
            say(f'  {shop}: NOT signed in.')
    if len(done) < len(shops):
        say('The bot asks again when it starts. Or double-click "Listing bot sign in" on the desktop.')
    return 0 if len(done) == len(shops) else 3 if done else 4


def main(command):
    if command == 'configure':
        return configure()
    if command == 'hold':
        return hold()
    if command == 'sign-in':
        code = sign_in(shops=[shop for shop in SHOPS if shop in (os.environ.get('SPH_SHOPS') or '').split(',')])
        (ROOT / 'data' / ASKED_NAME).write_text('setup', encoding='utf-8')
        return code
    if command == 'ask-missing':
        return ask_missing(sys.argv[2] if len(sys.argv) > 2 else '', accounts=sys.argv[3:])
    vpncmd = find_vpncmd()
    if command == 'connections':
        now = (read_stores(ROOT).get('stores') or {}).get(this_account(), {}).get('vpn')
        used = [(name, cfg['stores'][name].get('vpn')) for name, cfg in other_accounts(ROOT, this_account()).items()]
        result = [{**row, 'chosen': row['name'] == now if now else row['name'].strip().upper() == this_account(),
                   'used': ', '.join(name for name, vpn in used if vpn == row['name'])} for row in connections(vpncmd)]
    elif command == 'accounts':
        result = [{'name': name, 'text': f"{name}   ({' and '.join(active_shops(ROOT, name) or SHOPS)})", 'chosen': name == this_account()}
                  for name in sorted(poller.account_files(ROOT))]
    elif command == 'connect':
        bot = reverb_bot()
        close_chrome(bot, read_stores(ROOT))    # a shop that is still open must not see the IP change
        result = connect(os.environ.get('SPH_VPN') or '', bot, vpncmd, connections(vpncmd))
    elif command == 'prepare':
        result = prepare(this_account(), vpncmd=vpncmd, found=connections(vpncmd))
    elif command == 'shops':
        result = [{'name': shop, 'chosen': shop in (active_shops() or SHOPS)} for shop in SHOPS]
    elif command == 'profiles':
        result = profiles()
    elif command == 'save':
        return save(found=connections(vpncmd), vpncmd=vpncmd)
    else:
        print(__doc__)
        return 2
    print('RESULT ' + json.dumps(result), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ''))
