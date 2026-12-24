"""One-click listing laptop: write its settings, and let a person sign in to the shops. Used by setup/listing.ps1.

    python listing_setup.py configure     (SPH_SERVER, SPH_TOKEN and SPH_ACCOUNT come from the setup file)
    python listing_setup.py sign-in       (also the desktop icon "Listing bot sign in")

The bots' Chrome has its own folder with its own sign-ins. Nothing is typed here for the person.
"""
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
    stores = root / 'stores.json'
    stores.write_text(json.dumps({
        'own_chrome': True, 'debug_port': PORT, 'chrome_user_data_dir': str(chrome),
        'stores': {account: {'chrome_profile': 'Default'}},
    }, indent=2), encoding='utf-8')
    (app / 'runner' / 'ingest.env').write_text('\n'.join([
        '# Written by setup. Do not share: the token connects this laptop to your account.',
        f'INGEST_BASE_URL={server}/api/v1/ingest/', f'INGEST_TOKEN={token}', 'ONE_CLICK=1', f'RUNNER_NAME={account} laptop',
        f'ROOT={root}', f'STORES_FILE={stores}', f"REVERB_BOT_DIR={app / 'reverb'}", f"ETSY_BOT_DIR={app / 'etsy'}", '',
    ]), encoding='utf-8')
    print(f'  This laptop runs the listing jobs of {account}.')
    return 0


def reverb_bot(root=ROOT):
    """The Reverb bot's own functions to find, look at and close the bots' Chrome."""
    os.environ['LISTING_BOT_STORES'] = str(Path(root) / 'stores.json')
    sys.path.insert(0, str(Path(root) / 'app' / 'reverb' / 'create_listing'))
    import create_listing

    return create_listing


def bot_is_working(root=ROOT):
    if not list(poller.JOBS_DIR.glob(f'*/{poller.RUNNING_NAME}')):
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


def sign_in(root=ROOT, bot=None, say=print):
    """0: signed in to both shops. 3: to one of them. 4: to none. 5: the bot is working on a job."""
    root = Path(root)
    if bot_is_working(root):
        say('The bot is working on a job right now, with its own Chrome window open.')
        say('Does it ask you to sign in? Then do it in that window. If not, wait until the job is done.')
        return 5
    bot = bot or reverb_bot(root)
    cfg = bot._load_config()
    chrome, folder, _ = bot.resolve_paths(cfg)
    port, account = int(cfg['debug_port']), next(iter(cfg['stores']))
    marker = root / poller.SIGN_IN_NAME

    def open_chrome(*urls):
        subprocess.Popen([str(chrome), f'--remote-debugging-port={port}', f'--user-data-dir={folder}',
                          '--profile-directory=Default', '--no-first-run', '--no-default-browser-check', *urls])

    marker.touch()
    say(f'Chrome opens. Sign in to the {account} account in the Reverb tab and in the Etsy tab.')
    say('No shop on one of them? Sign in to the other one, then close that Chrome window.')
    open_chrome(*(shop[2] for shop in SHOPS.values()))
    done, seen, lost, opened, closed = set(), {}, {}, False, 0
    end = time.time() + SIGN_IN_MINUTES * 60
    try:
        while time.time() < end and len(done) < len(SHOPS):
            time.sleep(2)
            marker.touch()
            tabs = [tab for tab in bot.chrome_tabs(port) if tab.get('type') in (None, 'page')]
            if not tabs:
                closed += 1
                if closed >= (3 if opened else 45):
                    break
                continue
            opened, closed = True, 0
            for shop in SHOPS:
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
    for shop in SHOPS:
        if shop not in done:
            say(f'  {shop}: NOT signed in.')
    if len(done) < len(SHOPS):
        say(f'If {account} has that shop, double-click "Listing bot sign in" on the desktop.')
    return 0 if len(done) == len(SHOPS) else 3 if done else 4


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command not in ('configure', 'sign-in'):
        print(__doc__)
        sys.exit(2)
    sys.exit(configure() if command == 'configure' else sign_in())
