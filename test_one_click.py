"""One-click listing laptop: settings, sign-in, updates and live progress. No Chrome, no network, no installs."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import laptop_update
import listing_setup
import poller
from test_poller import FakeResponse, make_server

REVERB = 'https://reverb.com/my/selling/listings'
ETSY = 'https://www.etsy.com/your/shops/me/tools/listings'


def folder(test):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return Path(tmp.name)


def patched(test, *patchers):
    for p in patchers:
        p.start()
        test.addCleanup(p.stop)


class ConfigureTests(unittest.TestCase):
    def test_settings_are_read_by_the_runner(self):
        root = folder(self)
        (root / 'app' / 'runner').mkdir(parents=True)
        env = {'SPH_SERVER': 'https://app.test', 'SPH_TOKEN': 'tok', 'SPH_ACCOUNT': 'AMH'}
        with mock.patch('builtins.print'):
            self.assertEqual(listing_setup.configure({}, root), 1)
            self.assertEqual(listing_setup.configure(env, root), 0)
        cfg = poller.load_env(root / 'app' / 'runner' / 'ingest.env')
        self.assertEqual((cfg['INGEST_BASE_URL'], cfg['INGEST_TOKEN'], cfg['ONE_CLICK']), ('https://app.test/api/v1/ingest/', 'tok', '1'))
        self.assertEqual(laptop_update.config(root / 'app')['INGEST_TOKEN'], 'tok')
        self.assertEqual(poller.account_tokens(cfg, poller.account_files(root)), {'AMH': 'tok'})
        with mock.patch.dict(os.environ, {'LISTING_BOT_STORES': str(listing_setup.stores_path(root, 'AMH'))}):
            self.assertEqual(poller.runnable_stores(Path(cfg['REVERB_BOT_DIR'])), ['AMH'])
            self.assertEqual(poller._debug_port(Path(cfg['ETSY_BOT_DIR'])), listing_setup.PORT)
            self.assertIn('not in this laptop', poller.store_problem(Path(cfg['ETSY_BOT_DIR']), 'IQ'))
        self.assertTrue((root / 'chrome' / 'AMH').is_dir())

    def test_setup_again_keeps_the_ip_and_profile_and_another_account_is_added(self):
        root = folder(self)
        (root / 'app' / 'runner').mkdir(parents=True)
        env = {'SPH_SERVER': 'https://app.test', 'SPH_TOKEN': 'tok', 'SPH_ACCOUNT': 'AMH'}
        with mock.patch('builtins.print'):
            listing_setup.configure(env, root)
            listing_setup.save({'SPH_VPN': 'AMH', 'SPH_IP': '1.1.1.1', 'SPH_CHROME': 'C:/x', 'SPH_PROFILE': 'Profile 3'}, root)
            listing_setup.configure({**env, 'SPH_TOKEN': 'new'}, root)
            self.assertEqual(listing_setup.read_stores(root)['stores'], {'AMH': {'chrome_profile': 'Profile 3', 'vpn': 'AMH', 'ip': '1.1.1.1'}})
            before = listing_setup.read_stores(root, 'AMH')
            listing_setup.configure({**env, 'SPH_ACCOUNT': 'IQ', 'SPH_TOKEN': 'iq'}, root)
        cfg = listing_setup.read_stores(root, 'IQ')
        self.assertEqual((cfg['stores'], cfg['chrome_user_data_dir']), ({'IQ': {'chrome_profile': 'Default'}}, str(root / 'chrome' / 'IQ')))
        self.assertEqual(listing_setup.read_stores(root, 'AMH'), before)
        settings = poller.load_env(root / 'app' / 'runner' / 'ingest.env')
        self.assertEqual(poller.account_tokens(settings, {}), {'AMH': 'new', 'IQ': 'iq'})
        self.assertEqual((settings['INGEST_TOKEN'], settings['RUNNER_NAME']), ('iq', 'AMH, IQ laptop'))

    def test_a_laptop_from_before_gets_a_second_account(self):
        """MMS was set up when a laptop could only have one: stores.json and one token. AMH is added, MMS stays."""
        root = folder(self)
        (root / 'app' / 'runner').mkdir(parents=True)
        old = {'own_chrome': True, 'debug_port': 9333, 'chrome_user_data_dir': 'C:/x', 'shops': ['Reverb'],
               'stores': {'MMS': {'chrome_profile': 'Default', 'vpn': 'MMS', 'ip': '1.1.1.1'}}}
        (root / 'stores.json').write_text(json.dumps(old))
        settings = root / 'app' / 'runner' / 'ingest.env'
        settings.write_text(f'INGEST_BASE_URL=https://app.test/api/v1/ingest/\nINGEST_TOKEN=mms\nONE_CLICK=1\nSTORES_FILE={root}\\stores.json\n')
        files = poller.account_files(root)
        self.assertEqual(poller.account_tokens(poller.load_env(settings), files), {'MMS': 'mms'})     # it works on as it is
        with mock.patch('builtins.print'), mock.patch.dict(os.environ, {'SPH_ACCOUNT': 'AMH'}):
            listing_setup.configure({'SPH_SERVER': 'https://app.test', 'SPH_TOKEN': 'amh', 'SPH_ACCOUNT': 'AMH'}, root)
            self.assertEqual(listing_setup.this_account(root), 'AMH')
            listing_setup.save({'SPH_VPN': 'AMH', 'SPH_IP': '2.2.2.2'}, root)
            listing_setup.set_shops(root, ['Etsy'])
        self.assertEqual(json.loads((root / 'stores.json').read_text()), old)
        self.assertEqual(poller.account_tokens(poller.load_env(settings), {}), {'AMH': 'amh', 'MMS': 'mms'})
        self.assertEqual({name: path.name for name, path in poller.account_files(root).items()}, {'AMH': 'stores-AMH.json', 'MMS': 'stores.json'})
        self.assertEqual((listing_setup.active_shops(root, 'MMS'), listing_setup.active_shops(root, 'AMH')), (['Reverb'], ['Etsy']))


class ConnectionTests(unittest.TestCase):
    """SoftEther is a fake here: nothing is connected."""

    CSV = ('Connected to VPN Client "localhost".\r\n\r\nVPN Connection Setting Name,Status,VPN Server Hostname,Virtual Hub,Virtual Network Adapter Name\r\n'
           'AMH,Offline,9.9.9.9:443 (Direct TCP/IP Connection),HUB,VPN\r\n"IQ, old",Connected,vpn.test:5555 (Direct TCP/IP Connection),HUB,VPN\r\n')

    def test_the_list_of_connections(self):
        found = listing_setup.connections('vpncmd', lambda *a, **k: SimpleNamespace(stdout=self.CSV.encode()))
        self.assertEqual(found, [{'name': 'AMH', 'server': '9.9.9.9', 'on': False}, {'name': 'IQ, old', 'server': 'vpn.test', 'on': True}])
        self.assertEqual(listing_setup.connections(None), [])
        self.assertEqual(listing_setup.connections('vpncmd', mock.Mock(side_effect=OSError)), [])
        error = b'Error occurred. (Error code: 2)\r\nConnection failed.'
        self.assertEqual(listing_setup.connections('vpncmd', lambda *a, **k: SimpleNamespace(stdout=error)), [])

    def connect(self, name, found, ips, works=True):
        steps, clock = iter(ips), [0.0]
        last = ['']

        def read_ip():
            last[0] = next(steps, last[0])
            return last[0]

        bot = mock.Mock()
        bot.read_ip.side_effect = read_ip
        bot.vpn_account_status.return_value = 'down'
        bot.connect_store_vpn.return_value = bot.wait_for_vpn.return_value = works
        with mock.patch.object(listing_setup.time, 'time', lambda: clock[0]), \
                mock.patch.object(listing_setup.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s)):
            result = listing_setup.connect(name, bot, 'vpncmd', found, lambda _t: None)
        return result, [call.args[1] for call in bot.run_vpncmd.call_args_list]

    def test_connects_the_chosen_one_only_and_waits_for_its_ip(self):
        found = [{'name': 'AMH', 'on': False}, {'name': 'IQ', 'on': True}]
        # IQ's IP, still IQ's, no internet, the laptop's own IP twice, and only then the IP of AMH
        result, off = self.connect('AMH', found, ['2.2.2.2', '2.2.2.2', '', '5.5.5.5', '5.5.5.5', '9.9.9.9'])
        self.assertEqual((result, off), ({'ok': True, 'ip': '9.9.9.9', 'why': ''}, [['AccountDisconnect', 'IQ']]))

    def test_an_ip_that_does_not_change_is_told(self):
        result, _ = self.connect('AMH', [{'name': 'AMH', 'on': False}], ['5.5.5.5'])
        self.assertEqual((result['ok'], result['ip']), (True, '5.5.5.5'))
        self.assertIn('did not change', result['why'])

    def test_a_connection_that_fails(self):
        result, off = self.connect('AMH', [{'name': 'AMH', 'on': False}], ['5.5.5.5'], works=False)
        self.assertFalse(result['ok'])
        self.assertIn('AMH does not connect', result['why'])
        self.assertEqual(off, [['AccountDisconnect', 'AMH']])

    def test_own_internet(self):
        self.assertEqual(self.connect('', [], ['5.5.5.5'])[0], {'ok': True, 'ip': '5.5.5.5', 'why': ''})
        self.assertFalse(self.connect('', [], [''])[0]['ok'])


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.root, self.old = folder(self), folder(self) / 'Reverb' / 'chrome_debug_data'
        self.own = self.root / 'chrome' / 'AMH'
        listing_setup.write_stores(self.root, {'chrome_user_data_dir': str(self.own), 'stores': {'AMH': {'chrome_profile': 'Default'}}})
        self.chrome(self.old, {'Profile 10': 'IQ', 'Profile 9': 'amh'})

    def chrome(self, path, names):
        for name in (*names, 'System Profile'):
            (path / name).mkdir(parents=True)
            (path / name / 'Preferences').write_text('{}')
        info = {name: {'name': shown, 'user_name': 'a@b.c' if shown == 'IQ' else ''} for name, shown in names.items()}
        (path / 'Local State').write_text(json.dumps({'profile': {'info_cache': info}}))

    def list(self):
        return listing_setup.profiles(self.root, [self.old])

    def test_what_the_person_can_choose(self):
        rows = self.list()
        self.assertEqual([(r['name'], r['profile'], r['ready']) for r in rows], [
            ('AMH', 'Default', False), ('amh', 'Profile 9', True), ('IQ', 'Profile 10', True)])
        self.assertEqual([r['chosen'] for r in rows], [False, True, False])     # signed in, and named AMH
        self.assertIn('a@b.c', rows[2]['text'])

    def test_the_bots_own_chrome_is_named_and_remembers_the_sign_in(self):
        listing_setup.save({}, self.root)
        state = lambda: json.loads((self.own / 'Local State').read_text())['profile']['info_cache']['Default']['name']
        prefs = self.own / 'Default' / 'Preferences'
        self.assertEqual((state(), json.loads(prefs.read_text())['profile']['name']), ('AMH listing bot',) * 2)
        self.assertFalse(self.list()[0]['ready'])       # opened before is not signed in
        (self.own / listing_setup.SIGNED_IN_NAME).write_text('Reverb')
        self.assertIn('signed in before', self.list()[0]['text'])
        prefs.write_text('{"extensions": {"a": 1}, "profile": {"name": "Your Chrome", "x": 2}}')
        listing_setup.save({}, self.root)               # everything else in it stays
        self.assertEqual(json.loads(prefs.read_text()), {'extensions': {'a': 1}, 'profile': {'name': 'AMH listing bot', 'x': 2}})
        prefs.write_text('broken')
        listing_setup.save({}, self.root)
        self.assertEqual(prefs.read_text(), 'broken')
        before = (self.old / 'Local State').read_text()
        listing_setup.save({'SPH_CHROME': str(self.old), 'SPH_PROFILE': 'Profile 9'}, self.root)
        self.assertEqual((self.old / 'Local State').read_text(), before)     # the older bot's Chrome is left as it is

    def test_the_sign_in_of_another_account_cannot_be_chosen(self):
        listing_setup.write_stores(self.root, {'chrome_user_data_dir': str(self.old), 'stores': {'IQ': {'chrome_profile': 'Profile 10'}}})
        self.assertEqual([r['name'] for r in self.list()], ['AMH', 'amh'])

    def test_the_last_choice_is_shown_again(self):
        listing_setup.save({'SPH_CHROME': str(self.old), 'SPH_PROFILE': 'Profile 10'}, self.root)
        self.assertEqual([r['name'] for r in self.list() if r['chosen']], ['IQ'])

    def test_old_bots_are_found(self):
        place = self.old.parent.parent
        self.assertEqual(listing_setup.old_bot_chromes([place, place / 'Reverb', place / 'missing']), [self.old])

    def test_the_runner_uses_the_chosen_ip(self):
        found = [{'name': 'AMH'}, {'name': 'IQ'}]
        with mock.patch.dict(os.environ, {'LISTING_BOT_STORES': str(self.root / 'stores-AMH.json')}):
            self.assertEqual(poller._ip_options(self.root, 'AMH'), ['--no-vpn', '--skip-ip-check'])
            listing_setup.save({'SPH_VPN': 'AMH', 'SPH_IP': '9.9.9.9'}, self.root, found, 'C:/v/vpncmd.exe')
            self.assertEqual(poller._ip_options(self.root, 'amh'), [])
            cfg = listing_setup.read_stores(self.root)
            self.assertEqual((cfg['other_vpns'], cfg['vpncmd_path']), (['IQ'], 'C:/v/vpncmd.exe'))
            listing_setup.save({'SPH_IP': '9.9.9.9'}, self.root, found)      # the laptop's own internet can change its IP
            self.assertEqual(poller._ip_options(self.root, 'AMH'), ['--no-vpn', '--skip-ip-check'])
            self.assertEqual(listing_setup.read_stores(self.root)['other_vpns'], [])


class SignInTests(unittest.TestCase):
    def sign_in(self, looks, entry=None, ip='', before=None, **options):
        """looks: the open tabs at each look (addresses); the last one stays."""
        root, says, opened = folder(self), [], []
        own = root / 'chrome' / 'AMH'
        own.mkdir(parents=True)
        listing_setup.write_stores(root, {'debug_port': 9333, 'stores': {'AMH': entry or {}}, **({'shops': before} if before else {})})
        steps = iter(looks)
        state = {'tabs': []}

        def tabs(_port):
            state['tabs'] = next(steps, state['tabs'])
            return [{'type': 'page', 'url': t} if isinstance(t, str) else t for t in state['tabs']]

        bot = SimpleNamespace(
            chrome_tabs=tabs, read_ip=lambda: ip,
            resolve_paths=lambda cfg: (Path('chrome.exe'), own, None), close_bot_chrome=mock.Mock())
        clock = [0.0]
        with mock.patch.object(listing_setup.subprocess, 'Popen', side_effect=opened.append), \
                mock.patch.object(poller, 'JOBS_DIR', root / 'jobs'), \
                mock.patch.object(listing_setup.time, 'time', lambda: clock[0]), \
                mock.patch.object(listing_setup.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s)):
            code = listing_setup.sign_in(root, bot, says.append, **options)
        self.shops = listing_setup.read_stores(root)['shops']
        self.assertFalse((root / poller.SIGN_IN_NAME).exists())
        self.assertEqual(bot.close_bot_chrome.called, code != 6)
        self.assertEqual((own / listing_setup.SIGNED_IN_NAME).exists(), code in (0, 3))
        return code, '\n'.join(says), opened

    def test_both_shops(self):
        code, _, opened = self.sign_in([
            [], ['https://reverb.com/signin?x', 'https://www.etsy.com/signin'], [REVERB, 'https://www.etsy.com/signin'],
            [REVERB, ETSY]])
        self.assertEqual((code, len(opened)), (0, 1))
        self.assertEqual(opened[0][-2:], [REVERB, ETSY])

    def test_the_chosen_profile_on_the_chosen_ip(self):
        entry = {'chrome_profile': 'Profile 9', 'vpn': 'AMH', 'ip': '9.9.9.9'}
        code, _, opened = self.sign_in([[REVERB, ETSY]], entry, '9.9.9.9')
        self.assertEqual(code, 0)
        self.assertIn('--profile-directory=Profile 9', opened[0])
        code, says, opened = self.sign_in([[REVERB, ETSY]], entry, '5.5.5.5')
        self.assertEqual((code, opened), (6, []))       # no shop is opened on another IP
        self.assertIn('9.9.9.9', says)

    def test_a_chrome_that_does_not_open_is_tried_again(self):
        code, says, opened = self.sign_in([[]])
        self.assertEqual((code, len(opened)), (4, 4))
        self.assertIn('Close every other window', says)

    def test_only_one_shop_then_chrome_is_closed(self):
        code, says, _ = self.sign_in([[REVERB, 'https://www.etsy.com/signin']] * 4 + [[]])
        self.assertEqual((code, self.shops), (3, ['Reverb']))       # no Etsy jobs until somebody signs in there
        self.assertIn('Etsy: NOT signed in', says)

    def test_only_the_chosen_shop_is_opened(self):
        code, says, opened = self.sign_in([['https://reverb.com/signin'], [REVERB]], shops=['Reverb'])
        self.assertEqual((code, opened[0][-1], ETSY in opened[0], self.shops), (0, REVERB, False, ['Reverb']))
        self.assertNotIn('Etsy', says)

    def test_the_other_shop_later(self):
        code, _, opened = self.sign_in([[ETSY]], before=['Reverb'], shops=['Etsy'], keep=['Reverb'])
        self.assertEqual((code, opened[0][-1], self.shops), (0, ETSY, ['Reverb', 'Etsy']))
        code, _, _ = self.sign_in([['https://www.etsy.com/signin'], []], before=['Reverb'], shops=['Etsy'], keep=['Reverb'])
        self.assertEqual((code, self.shops), (4, ['Reverb']))
        self.sign_in([[ETSY], []], before=['Reverb', 'Etsy'], shops=['Etsy'])       # Reverb was unticked
        self.assertEqual(self.shops, ['Etsy'])

    def test_signed_in_to_none_keeps_the_choice(self):
        self.assertEqual(self.sign_in([['https://reverb.com/signin'], []])[0], 4)
        self.assertEqual(self.shops, ['Reverb', 'Etsy'])

    def test_passing_by_or_a_captcha_is_not_signed_in(self):
        captcha = {'type': 'page', 'url': REVERB, 'title': 'Just a moment...'}
        code, _, _ = self.sign_in([[captcha, ETSY], [captcha, 'https://www.etsy.com/signin']] * 4 + [[]])
        self.assertEqual(code, 4)

    def test_home_page_after_the_sign_in_opens_the_listings_page(self):
        _, _, opened = self.sign_in([['https://reverb.com/', ETSY]] * 10 + [[REVERB, ETSY]])
        self.assertEqual([args[-1] for args in opened[1:]], [REVERB])

    def test_not_while_a_job_runs(self):
        root = folder(self)
        (root / 'jobs' / 'j1').mkdir(parents=True)
        (root / 'jobs' / 'j1' / poller.RUNNING_NAME).write_text('{}')
        with mock.patch.object(poller, 'JOBS_DIR', root / 'jobs'):
            with mock.patch.object(poller, 'only_one', return_value=False):
                self.assertEqual(listing_setup.sign_in(root, None, lambda _t: None), 5)
                (root / 'jobs' / 'j1' / poller.RUNNING_NAME).rename(root / 'jobs' / 'j1' / poller.WORKING_NAME)
                self.assertTrue(listing_setup.bot_is_working(root))     # a job that is being made ready counts too
            self.assertFalse(listing_setup.bot_is_working(root))   # only left over from a restart
            self.assertTrue(poller.only_one(root))                 # and the lock is free again
            poller._lock.close()

    def test_no_job_starts_while_a_person_chooses_the_ip(self):
        root = folder(self)
        with mock.patch.object(listing_setup.time, 'sleep'):
            with mock.patch.object(listing_setup, 'bot_is_working', return_value=False):
                self.assertEqual(listing_setup.hold(root), 0)
            with mock.patch.object(poller.time, 'time', return_value=time.time() + 600):
                self.assertTrue(poller.signing_in(root))
            with mock.patch.object(poller.time, 'time', return_value=time.time() + 3600):
                self.assertFalse(poller.signing_in(root))
            with mock.patch.object(listing_setup, 'bot_is_working', return_value=True):
                self.assertEqual(listing_setup.hold(root), 5)
        self.assertFalse(poller.signing_in(root))


class AskMissingTests(unittest.TestCase):
    def setUp(self):
        self.root = folder(self)
        self.write(shops=['Reverb'])
        self.asked, self.opened, self.says = [], [], []
        patched(self, mock.patch.dict(os.environ))     # it sets SPH_ACCOUNT

    def write(self, entry=None, account='AMH', **more):
        listing_setup.write_stores(self.root, {'chrome_user_data_dir': str(self.root / 'chrome'), 'stores': {account: entry or {}}, **more})

    def start(self, window='1', answer=True, connected=None):
        def ask(text, _title):
            self.asked.append(text)
            return answer

        def sign_in(_root, _bot, _say, shops, keep, minutes):
            self.opened.append((shops, keep))
            return 0

        with mock.patch.object(listing_setup, 'sign_in', sign_in), mock.patch.object(listing_setup, 'connections', return_value=[]), \
                mock.patch.object(listing_setup, 'connect', return_value=connected):
            listing_setup.ask_missing(window, self.root, ask, mock.Mock(), self.says.append)

    def test_yes_opens_only_the_missing_shop(self):
        self.start()
        self.assertIn('Do you want to sign in to Etsy now?', self.asked[0])
        self.assertEqual(self.opened, [(['Etsy'], ['Reverb'])])

    def test_several_accounts_are_asked_in_one_window_first(self):
        self.write(account='MMS', shops=['Etsy'])
        self.write(account='ZAK', shops=['Reverb', 'Etsy'])
        self.start(answer=False)
        self.assertEqual(len(self.asked), 1)
        self.assertIn('AMH: Etsy\nMMS: Reverb\n', self.asked[0])
        self.assertEqual(self.opened, [])
        self.start(window='2', connected={'ok': True, 'ip': '', 'why': ''})
        self.assertEqual(len(self.asked), 4)
        self.assertEqual(self.opened, [(['Etsy'], ['Reverb']), (['Reverb'], ['Etsy'])])

    def test_no_starts_the_bot_and_asks_at_the_next_start_only(self):
        self.start(answer=False)
        self.start(answer=False)            # the same window, after an update
        self.assertEqual((len(self.asked), self.opened), (1, []))
        self.assertIn('Reverb jobs only', self.says[-1])
        self.start(window='2', answer=False)
        self.assertEqual(len(self.asked), 2)

    def test_nothing_to_ask(self):
        self.write(shops=['Reverb', 'Etsy'])
        self.start()
        self.write()                        # set up before this question existed, and not known
        self.start(window='2')
        self.assertEqual(self.asked, [])

    def test_not_right_after_setup(self):
        (self.root / 'data').mkdir()
        (self.root / 'data' / listing_setup.ASKED_NAME).write_text('setup')
        self.start()
        self.start()
        self.assertEqual(self.asked, [])
        self.start(window='2')
        self.assertEqual(len(self.asked), 1)

    def test_the_shop_is_never_opened_without_its_ip(self):
        self.write({'vpn': 'AMH', 'ip': '9.9.9.9'}, shops=['Reverb'])
        self.start(connected={'ok': False, 'ip': '', 'why': 'AMH does not connect.'})
        self.assertEqual(self.opened, [])
        self.assertIn('Etsy was not opened', self.says[-1])
        self.start(window='2', connected={'ok': True, 'ip': '9.9.9.9', 'why': ''})
        self.assertEqual(len(self.opened), 1)

    def test_a_laptop_set_up_before_knows_its_sign_ins(self):
        self.write()
        (self.root / 'chrome').mkdir()
        (self.root / 'chrome' / listing_setup.SIGNED_IN_NAME).write_text('Reverb')
        self.assertEqual(listing_setup.active_shops(self.root), ['Reverb'])

    def test_another_profile_forgets_the_sign_ins(self):
        listing_setup.save({'SPH_CHROME': str(self.root / 'chrome')}, self.root)
        self.assertIsNone(listing_setup.active_shops(self.root))
        self.write({'chrome_profile': 'Default'}, shops=['Reverb'])
        listing_setup.save({'SPH_CHROME': str(self.root / 'chrome')}, self.root)
        self.assertEqual(listing_setup.active_shops(self.root), ['Reverb'])

    def test_only_yes_is_yes(self):
        for out, yes in (('6\n', True), ('7\n', False), ('-1\n', False), ('', False)):
            run = mock.Mock(return_value=SimpleNamespace(stdout=out))
            self.assertEqual(listing_setup.popup('text', 'title', 30, run), yes)
        self.assertEqual(run.call_args.kwargs['env']['SPH_ASK'], 'text')
        self.assertFalse(listing_setup.popup('t', 't', 30, mock.Mock(side_effect=subprocess.TimeoutExpired('x', 1))))


class PrepareTests(unittest.TestCase):
    """Before each job on a laptop with several accounts. Chrome and SoftEther are fakes."""

    def setUp(self):
        self.root, self.steps = folder(self), []
        listing_setup.write_stores(self.root, {'debug_port': 9333, 'stores': {'MMS': {'vpn': 'MMS', 'ip': '1.1.1.1'}}})
        listing_setup.write_stores(self.root, {'debug_port': 9333, 'stores': {'AMH': {'vpn': 'AMH', 'ip': '2.2.2.2'}}})
        listing_setup.write_stores(self.root, {'debug_port': 9333, 'stores': {'ZAK': {'chrome_profile': 'Default'}}})

    def prepare(self, account, on=(), ips=(), chrome_stays=False):
        steps, last, clock = iter(ips), [''], [0.0]

        def read_ip():
            last[0] = next(steps, last[0])
            return last[0]

        bot = SimpleNamespace(
            close_bot_chrome=lambda port: self.steps.append(f'close {port}'), chrome_tabs=lambda port: ['tab'] if chrome_stays else [],
            run_vpncmd=lambda _cmd, args, timeout: self.steps.append(' '.join(args)), read_ip=read_ip)
        found = [{'name': name, 'on': name in on} for name in ('MMS', 'AMH', 'other')]
        with mock.patch.object(listing_setup.time, 'time', lambda: clock[0]), \
                mock.patch.object(listing_setup.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s)):
            return listing_setup.prepare(account, self.root, bot, 'vpncmd', found, lambda _t: None)

    def test_chrome_is_closed_before_the_ip_of_the_other_account_goes_off(self):
        self.assertTrue(self.prepare('AMH', on=['MMS', 'other'])['ok'])
        self.assertEqual(self.steps, ['close 9333', 'AccountDisconnect MMS', 'AccountDisconnect other'])

    def test_its_own_connection_stays_on(self):
        self.assertTrue(self.prepare('AMH', on=['AMH'])['ok'])
        self.assertEqual(self.steps, ['close 9333'])

    def test_no_job_with_a_chrome_that_does_not_close(self):
        result = self.prepare('AMH', on=['MMS'], chrome_stays=True)
        self.assertEqual((result['ok'], self.steps), (False, ['close 9333']))       # and the IP stays, a shop is open
        self.assertIn('Close it on the laptop', result['why'])

    def test_an_account_on_the_laptops_own_internet_never_uses_the_ip_of_another(self):
        self.assertTrue(self.prepare('ZAK', on=['MMS'], ips=['1.1.1.1', '1.1.1.1', '5.5.5.5'])['ok'])
        self.assertIn('AccountDisconnect MMS', self.steps)
        result = self.prepare('ZAK', on=['MMS'], ips=['1.1.1.1'])
        self.assertFalse(result['ok'])
        self.assertIn('still has the IP 1.1.1.1 of MMS', result['why'])


class UpdateTests(unittest.TestCase):
    FILES = {'version.txt': 'v2', 'runner/poller.py': 'x = 2', 'runner/requirements-laptop.txt': 'selenium',
             'reverb/shared/reverb_edit.py': 'x = 1', 'etsy/etsy_edit.py': 'x = 1', 'runner/ingest.env': 'INGEST_TOKEN=stolen'}

    def setUp(self):
        self.app = folder(self)
        (self.app / 'runner').mkdir()
        (self.app / 'runner' / 'ingest.env').write_text('INGEST_BASE_URL=https://a.test/api/v1/ingest/\nINGEST_TOKEN=tok\n')
        (self.app / 'runner' / 'poller.py').write_text('x = 1')
        (self.app / 'version.txt').write_text('v1')

    def package(self, **changes):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            for name, text in {**self.FILES, **changes}.items():
                if text is not None:
                    z.writestr(name, text)
        return buf.getvalue()

    def http(self, data=b'', version='v2', good='tok'):
        def get(url, headers, timeout):
            code = 200 if headers == {'Authorization': f'Bearer {good}'} else 401
            return SimpleNamespace(status_code=code, raise_for_status=mock.Mock(side_effect=None if code == 200 else OSError('401')),
                                   content=data, json=lambda: {'version': version})
        return SimpleNamespace(get=get)

    def test_updates_go_on_when_one_account_was_moved_to_another_laptop(self):
        env = self.app / 'runner' / 'ingest.env'
        env.write_text(env.read_text() + 'TOKEN_AMH=tok\nTOKEN_MMS=second\n')
        self.assertEqual(laptop_update.newest_version(laptop_update.config(self.app), self.http(good='second')), 'v2')
        with self.assertRaises(OSError):
            laptop_update.newest_version(laptop_update.config(self.app), self.http(good='none'))

    def update(self, data):
        run, said = mock.Mock(), []
        laptop_update.main(self.app, self.http(data), run, said.append)
        return run, said[-1]

    def test_update(self):
        run, said = self.update(self.package())
        self.assertIn('Updated to version v2', said)
        self.assertEqual((self.app / 'runner' / 'poller.py').read_text(), 'x = 2')
        self.assertIn('tok', (self.app / 'runner' / 'ingest.env').read_text())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(laptop_update.current_version(self.app), 'v2')

    def test_a_broken_package_changes_nothing(self):
        for bad in ({'reverb/shared/reverb_edit.py': 'def ('}, {'etsy/etsy_edit.py': None}, {'../evil.py': 'x'}, {'other/x.py': 'x'}):
            _, said = self.update(self.package(**bad))
            self.assertIn('No update this time', said)
            self.assertEqual((self.app / 'runner' / 'poller.py').read_text(), 'x = 1')

    def test_restarts_once_for_a_version(self):
        self.assertFalse(laptop_update.update_waiting(self.app, self.http(version='v1')))
        self.assertTrue(laptop_update.update_waiting(self.app, self.http()))
        self.assertFalse(laptop_update.update_waiting(self.app, self.http()))
        self.assertFalse(laptop_update.update_waiting(self.app, SimpleNamespace(get=mock.Mock(side_effect=OSError))))


class RunnerTests(unittest.TestCase):
    """A real (very small) Python script as the bot."""

    BOT = ('import json, os, sys, time\nfrom pathlib import Path\n'
           'Path(os.environ["LISTING_BOT_STATUS"]).write_text(json.dumps({"done": 1, "total": 2, "sku": "A", "waiting": ""}))\n'
           'out = Path(__file__).resolve().parent.parent / "output" / "price_stock"\nout.mkdir(parents=True, exist_ok=True)\n'
           '(out / "Updated(2026-12-24).xlsx").write_text(" ".join(sys.argv[2:]))\ntime.sleep(float(os.environ.get("BOT_SECONDS", "3")))\n'
           'sys.exit(int(os.environ.get("BOT_CODE", "0")))\n')

    def setUp(self):
        self.root = folder(self)
        self.bot = self.root / 'reverb'
        (self.bot / 'price_stock').mkdir(parents=True)
        (self.bot / 'price_stock' / 'update_price_stock.py').write_text(self.BOT)
        stores = self.root / 'stores.json'
        stores.write_text(json.dumps({'own_chrome': True, 'debug_port': 9333, 'stores': {'AMH': {'chrome_profile': 'Default'}}}))
        self.reports, self.said, self.sent = [], [], []
        patched(self, mock.patch.dict(os.environ, {'LISTING_BOT_STORES': str(stores)}),
                mock.patch.object(poller, 'JOBS_DIR', self.root / 'jobs'), mock.patch.object(poller, 'log', self.said.append),
                mock.patch.object(poller, 'stop_bot', side_effect=lambda proc, port: (proc.kill(), proc.wait())),
                mock.patch.object(poller, 'report', side_effect=lambda *a, **k: self.reports.append((a[3], a[4], k))),
                mock.patch.object(poller.subprocess, 'CREATE_NEW_CONSOLE', getattr(subprocess, 'CREATE_NO_WINDOW', 0)))
        self.server = SimpleNamespace(
            account='AMH', stores_file=stores,
            download=lambda url, dest: (dest.parent.mkdir(parents=True, exist_ok=True), dest.write_bytes(b'x')),
            progress=lambda vendor, job, status: self.sent.append(status) or self.cancel, should_stop=lambda *_: self.cancel)
        self.cancel = False

    def run_job(self, several=False, **env):
        job = {'vendor': 'reverb', 'job_id': 'j1', 'job_type': 'reverb-stock', 'store_name': 'AMH', 'file_name': 'p.xlsx', 'file_url': 'u'}
        with mock.patch.dict(os.environ, env):
            poller.handle_job(job, self.server, {'reverb': self.bot}, {'ONE_CLICK': '1', 'CANCEL_CHECK_EVERY': '2'}, several)

    def test_several_accounts_a_job_starts_only_on_a_clean_laptop(self):
        with mock.patch.object(poller, 'make_ready', return_value='Close it on the laptop.') as ready:
            self.run_job(several=True)
        self.assertEqual((self.reports[0][0], self.sent), ('failed', []))
        self.assertIn('nothing was changed in the shop. Close it on the laptop.', self.reports[0][1])
        self.assertEqual(list(self.root.glob('jobs/*/*.txt')), [])
        with mock.patch.object(poller, 'make_ready', side_effect=lambda account: self.assertTrue(
                (self.root / 'jobs' / 'j1' / poller.WORKING_NAME).exists()) or '') as ready:
            self.run_job(several=True, BOT_SECONDS='0')
        ready.assert_called_once_with('AMH')
        self.assertEqual(self.reports[1][0], 'done')

    def test_the_answer_of_prepare(self):
        answers = (('x\nRESULT {"ok": true, "why": ""}\n', ''), ('RESULT {"ok": false, "why": "Chrome is open."}\n', 'Chrome is open.'))
        for out, why in answers:
            with mock.patch.object(poller.subprocess, 'run', return_value=SimpleNamespace(stdout=out, stderr='')) as run:
                self.assertEqual(poller.make_ready('AMH'), why)
            self.assertEqual(run.call_args.kwargs['env']['SPH_ACCOUNT'], 'AMH')
        with mock.patch.object(poller.subprocess, 'run', return_value=SimpleNamespace(stdout='', stderr='Traceback x')):
            self.assertIn('Traceback x', poller.make_ready('AMH'))

    def test_progress_is_sent_once_per_change_and_the_vpn_is_off(self):
        self.run_job(BOT_SECONDS='5')
        self.assertEqual(self.sent, [{'done': 1, 'total': 2, 'sku': 'A', 'waiting': ''}])
        status, _, extra = self.reports[0]
        self.assertEqual((status, extra['exit_code']), ('done', 0))
        self.assertEqual(extra['done'].read_text().split()[:4], ['--store', 'AMH', '--no-vpn', '--skip-ip-check'])
        self.assertEqual(list(self.root.glob('jobs/*/running.json')), [])

    def test_cancel_stops_the_bot(self):
        self.cancel = True
        started = time.time()
        self.run_job(BOT_SECONDS='30')
        self.assertLess(time.time() - started, 20)
        self.assertEqual(self.reports, [])

    def test_etsy_restriction_has_its_own_note(self):
        self.run_job(BOT_SECONDS='0', BOT_CODE='4')
        self.assertIn('temporarily restricted', self.reports[0][1])
        self.assertEqual(self.reports[0][2]['exit_code'], 4)

    def test_a_restart_during_a_job_sends_the_finished_rows(self):
        out = self.bot / 'output' / 'price_stock'
        out.mkdir(parents=True)
        (out / 'Updated(2026-12-24).xlsx').write_text('one row')
        path = self.root / 'jobs' / 'j9' / poller.RUNNING_NAME
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'vendor': 'reverb', 'job_id': 'j9', 'job_type': 'reverb-stock', 'pid': 4, 'started': time.time() - 60}))
        (path.parent / poller.WORKING_NAME).touch()
        with mock.patch.object(poller, '_is_running', return_value=False):
            poller.recover([self.server], {'reverb': self.bot})
        self.assertFalse((path.parent / poller.WORKING_NAME).exists())
        self.assertEqual(self.reports[0][0], 'done')
        self.assertIn('restarted', self.reports[0][1])
        self.assertFalse(path.exists())
        path.write_text('broken')
        poller.recover([self.server], {'reverb': self.bot})
        self.assertFalse(path.exists())

    def test_jobs_of_signed_in_marketplaces_only(self):
        """The whole start of the runner, with a pretend server: Etsy is not asked for before somebody signed in there."""
        stores, env = self.root / 'stores.json', self.root / 'ingest.env'
        cfg = json.loads(stores.read_text())
        env.write_text(f'INGEST_BASE_URL=https://a.test/\nINGEST_TOKEN=t\nONE_CLICK=1\nROOT={self.root}\nSTORES_FILE={stores}\n'
                       f'REVERB_BOT_DIR={self.bot}\nETSY_BOT_DIR={self.bot}\n')
        for shops, polled in ((['Reverb'], ['reverb']), (['Etsy'], ['etsy']), (['Reverb', 'Etsy'], ['reverb', 'etsy']), (None, ['reverb', 'etsy'])):
            stores.write_text(json.dumps({**cfg, **({'shops': shops} if shops else {})}))
            with mock.patch.object(poller, 'ENV_FILE', env), mock.patch.object(sys, 'argv', ['poller.py', '--once']), \
                    mock.patch.object(poller.subprocess, 'run') as run, \
                    mock.patch.object(poller.requests, 'request', return_value=FakeResponse(200, {'job_id': None})) as req:
                self.assertEqual(poller.main(), 0)
            poller._lock.close()
            self.assertEqual([call.args[1].split('/')[-3] for call in req.call_args_list], polled)
            self.assertEqual(req.call_args.kwargs['params']['shops'], ','.join(polled))
            self.assertEqual(run.call_args.args[0][-3:], ['ask-missing', str(os.getppid()), 'AMH'])
            self.assertNotIn('accounts', req.call_args.kwargs['params'])

    def test_several_accounts_take_turns_each_with_its_own_token(self):
        """The whole runner with a pretend server: MMS has two jobs, AMH one, and ZAK was moved to another laptop."""
        (self.root / 'stores.json').unlink()
        env = self.root / 'ingest.env'
        for name, shops in (('MMS', ['Reverb']), ('AMH', ['Reverb', 'Etsy']), ('ZAK', ['Reverb'])):
            (self.root / f'stores-{name}.json').write_text(json.dumps({'stores': {name: {}}, 'own_chrome': True, 'shops': shops}))
        env.write_text(f'INGEST_BASE_URL=https://a.test/\nINGEST_TOKEN=t-MMS\nTOKEN_MMS=t-MMS\nTOKEN_AMH=t-AMH\nTOKEN_ZAK=t-ZAK\nONE_CLICK=1\n'
                       f'ROOT={self.root}\nREVERB_BOT_DIR={self.bot}\nETSY_BOT_DIR={self.bot}\n')
        waiting, asked, done = {'MMS': ['m1', 'm2'], 'AMH': ['a1']}, [], []

        def request(method, url, headers, params=None, **_kw):
            name = headers['Authorization'][-3:]
            if name == 'ZAK':
                asked.append((name, url.split('/')[-3]))
                return FakeResponse(401)
            if 'next-job' not in url:
                return FakeResponse(200, {'version': ''})
            asked.append((name, url.split('/')[-3], params['stores'], params['shops'], params['accounts']))
            if url.split('/')[-3] == 'reverb' and waiting[name]:
                return FakeResponse(200, {'job_id': waiting[name].pop(0), 'store_name': name})
            return FakeResponse(200, {'job_id': None})

        def handle(job, server, _dirs, _cfg, several):
            done.append((job['job_id'], server.account, several, Path(os.environ['LISTING_BOT_STORES']).name))

        class Stop(Exception):
            pass

        with mock.patch.object(poller, 'ENV_FILE', env), mock.patch.object(sys, 'argv', ['poller.py']), \
                mock.patch.object(poller.subprocess, 'run') as run, mock.patch.object(poller.requests, 'request', side_effect=request), \
                mock.patch.object(poller, 'handle_job', side_effect=handle), mock.patch.object(poller.time, 'sleep', side_effect=Stop), \
                self.assertRaises(Stop):
            poller.main()
        poller._lock.close()
        self.assertEqual(done, [('a1', 'AMH', True, 'stores-AMH.json'), ('m1', 'MMS', True, 'stores-MMS.json'), ('m2', 'MMS', True, 'stores-MMS.json')])
        self.assertEqual([one[0] for one in asked].count('ZAK'), 1)             # asked once, not at every poll
        self.assertEqual(sum('ZAK no longer runs on this laptop' in line for line in self.said), 1)
        self.assertEqual(run.call_args.args[0][-2:], ['AMH', 'MMS'])            # and no question about it
        self.assertIn(('MMS', 'reverb', 'MMS', 'reverb', 'AMH,MMS'), asked)
        self.assertNotIn(('MMS', 'etsy'), [one[:2] for one in asked])
        self.assertIn(('AMH', 'etsy', 'AMH', 'reverb,etsy', 'AMH,MMS'), asked)

    def test_kept_results_go_to_the_account_they_belong_to(self):
        old, new = SimpleNamespace(account='MMS', stores_file=Path('stores.json')), SimpleNamespace(account='AMH', stores_file=Path('stores-AMH.json'))
        self.assertIs(poller.owner([new, old], {'account': 'AMH'}), new)
        self.assertIs(poller.owner([new, old], {}), old)            # kept before AMH was added
        by_hand = SimpleNamespace(account='', stores_file=None)
        self.assertIs(poller.owner([by_hand], {'account': ''}), by_hand)

    def test_only_one_runner_and_no_job_while_signing_in(self):
        self.assertFalse(poller.signing_in(self.root))
        (self.root / poller.SIGN_IN_NAME).touch()
        self.assertTrue(poller.signing_in(self.root))
        self.assertTrue(poller.only_one(self.root))
        self.addCleanup(poller._lock.close)
        other = subprocess.run([sys.executable, '-c', f'import poller, pathlib; print(poller.only_one(pathlib.Path({str(self.root)!r})))'],
                               cwd=Path(poller.__file__).parent, capture_output=True, text=True, timeout=60)
        self.assertEqual(other.stdout.strip(), 'False')


class ServerTests(unittest.TestCase):
    def test_progress_answers_whether_to_stop(self):
        with mock.patch.object(poller.requests, 'request', return_value=FakeResponse(200, {'cancelled': True})) as req:
            self.assertTrue(make_server().progress('etsy', 'j1', {'done': 3, 'waiting': 'sign in'}))
        self.assertTrue(req.call_args.args[1].endswith('/etsy/jobs/j1/progress/'))
        self.assertEqual(req.call_args.kwargs['json'], {'done': 3, 'total': 0, 'sku': '', 'waiting': 'sign in'})
        with mock.patch.object(poller.requests, 'request', return_value=FakeResponse(404)):
            self.assertIsNone(make_server().progress('etsy', 'j1', {}))     # an older server: asked the old way

    def test_the_version_is_sent_with_the_poll(self):
        with mock.patch.object(poller.requests, 'request', return_value=FakeResponse(200, {'job_id': None})) as req:
            make_server().poll_next_job('reverb', ['AMH'], '1-2-3')
        self.assertEqual(req.call_args.kwargs['params'], {'stores': 'AMH', 'version': '1-2-3'})


class SetupScriptTests(unittest.TestCase):
    def test_scripts_are_valid_and_write_the_start_files(self):
        here = Path(poller.__file__).resolve().parent
        root = folder(self)
        script = (
            "$env:SPH_ACCOUNT='AMH'; $e=$null; "
            f"foreach ($f in 'common.ps1','listing.ps1') {{ [void][Management.Automation.Language.Parser]::ParseFile((Join-Path '{here}\\setup' $f),[ref]$null,[ref]$e); if ($e) {{ $e; exit 1 }} }}; "
            f". '{here}\\setup\\listing.ps1'; $root='{root}'; function New-Shortcut($folder,$name,$target) {{ Write-Output \"$name\" }}; Add-Shortcuts")
        out = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                             capture_output=True, text=True, timeout=90)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(out.stdout.split('\n')[0].strip(), 'Listing bot')
        start = (root / 'start.bat').read_bytes()
        self.assertNotIn(b'\n', start.replace(b'\r\n', b''))
        for part in (b':loop', b'laptop_update.py', b'poller.py', b'==75 goto loop', b'==76'):
            self.assertIn(part, start)
        sign_in = (root / 'sign-in.bat').read_bytes()
        self.assertIn(b'listing.ps1" -SignInOnly', sign_in)
        self.assertIn(b'set "SPH_ACCOUNT=AMH"', sign_in)

    def powershell(self, script):
        here = Path(poller.__file__).resolve().parent
        out = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
                              f"$env:SPH_ACCOUNT='AMH'; . '{here}\\setup\\listing.ps1'; $root='{folder(self)}'; {script}"],
                             capture_output=True, text=True, timeout=90)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        return [line.strip() for line in out.stdout.splitlines() if line.strip()]

    def test_the_ip_is_asked_until_it_is_right(self):
        lines = self.powershell("""
            $script:n = 0; $script:picks = 0, 1, 2
            function Select-One($text, $names, $chosen, $button) {
                if ($script:n -eq 0) { Write-Host "names=$($names -join ';') chosen=$chosen" }
                $script:question = $text.Split("`n")[0]; $script:n++; return $script:picks[$script:n - 1] }
            function Invoke-Setup($command) {
                if ($command -eq 'connections') { return @([pscustomobject]@{name='AMH';server='1.1.1.1';on=$false;chosen=$true}, [pscustomobject]@{name='IQ';server='2.2.2.2';on=$true;chosen=$false}) }
                if ($env:SPH_VPN -eq 'AMH') { return [pscustomobject]@{ok=$false;ip='';why='AMH does not connect'} }
                if ($env:SPH_VPN -eq 'IQ') { return [pscustomobject]@{ok=$true;ip='2.2.2.2';why=''} }
                return [pscustomobject]@{ok=$true;ip='3.3.3.3';why=''} }
            function Show-Message($text, $buttons, $icon) {
                Write-Host "asked=$($text -replace '\\s+', ' ')"
                if ($text -like '*2.2.2.2*') { return 'No' } else { return 'Yes' } }
            Set-Connection
            Write-Host $script:question
            Write-Host "vpn=[$env:SPH_VPN] ip=$env:SPH_IP" """)
        self.assertEqual(lines[0], "names=AMH     1.1.1.1;IQ     2.2.2.2     (connected now);No VPN: this laptop's own internet chosen=0")
        self.assertEqual(lines[1], 'asked=AMH does not connect')
        self.assertIn('should the bot use for AMH?', lines[-2])
        self.assertIn('the IP 2.2.2.2 (through IQ). Is this the right IP for AMH?', lines[2])
        self.assertIn('the IP 3.3.3.3 (on its own internet)', lines[3])
        self.assertEqual(lines[-1], 'vpn=[] ip=3.3.3.3')

    def test_the_profile_is_asked_and_another_account_is_not_replaced_silently(self):
        lines = self.powershell("""
            function Select-One($text, $names, $chosen, $button) { Write-Host "chosen=$chosen"; return 0 }
            function Invoke-Setup($command) { return @([pscustomobject]@{text='AMH (normal)';chrome='C:/c';profile='Default';ready=$false;chosen=$false}, [pscustomobject]@{text='b';chrome='C:/d';profile='Profile 2';ready=$true;chosen=$true}) }
            $new = Set-Profile
            Write-Host "new=$new $env:SPH_CHROME $env:SPH_PROFILE"
            function Invoke-Setup($command) { return @([pscustomobject]@{text='only one';chrome='C:/e';profile='Default';ready=$false;chosen=$true}) }
            $new = Set-Profile
            Write-Host "new=$new $env:SPH_CHROME"
            function Show-Message($text, $buttons, $icon) { Write-Host $text.Split('.')[0]; return 'No' }
            Write-Host "first=$(Test-OtherAccount)"
            Set-Content (Join-Path $root 'stores.json') '{"stores": {"IQ": {"vpn": "x"}}}'
            Write-Host "other=$(Test-OtherAccount)"
            function Show-Message($text, $buttons, $icon) { Write-Host ($text -replace '\\s+', ' '); return 'Yes' }
            Set-Content (Join-Path $root 'stores-MMS.json') '{"stores": {"MMS": {}}}'
            Set-Content (Join-Path $root 'stores-BAD.json') 'broken'
            Write-Host "more=$(Test-OtherAccount)"
            Set-Content (Join-Path $root 'stores-AMH.json') '{"stores": {"AMH": {}}}'
            Write-Host "same=$(Test-OtherAccount) $(@(Get-Accounts) -join ',')" """)
        self.assertEqual(lines[:8], ['chosen=1', 'AMH (normal)', 'new=True C:/c Default', 'only one', 'new=True C:/e', 'first=True',
                                     'This laptop already runs IQ', 'other=False'])
        self.assertIn('This laptop already runs IQ and MMS. Add AMH to it too? IQ and MMS stay as before.', lines[8])
        self.assertEqual(lines[9:], ['more=True', 'same=True AMH,IQ,MMS'])

    def test_sign_in_asks_which_account(self):
        lines = self.powershell("""
            function Select-One($text, $names, $chosen, $button) { Write-Host "$($names -join ';') chosen=$chosen"; return 1 }
            function Invoke-Setup($command) { return @([pscustomobject]@{name='AMH';text='AMH   (Reverb)';chosen=$true}) }
            Set-Account; Write-Host "$account $env:SPH_ACCOUNT"
            function Invoke-Setup($command) { return @([pscustomobject]@{name='AMH';text='AMH   (Reverb)';chosen=$true}, [pscustomobject]@{name='MMS';text='MMS   (Reverb and Etsy)';chosen=$false}) }
            Set-Account; Write-Host "$account $env:SPH_ACCOUNT $title" """)
        self.assertEqual(lines, ['AMH AMH', 'AMH   (Reverb);MMS   (Reverb and Etsy) chosen=0', 'MMS MMS MMS listing laptop setup'])

    def test_the_marketplaces_are_asked(self):
        lines = self.powershell("""
            function Invoke-Setup($command) { return @([pscustomobject]@{name='Reverb';chosen=$true}, [pscustomobject]@{name='Etsy';chosen=$false}) }
            function Select-Shops($shops) { Write-Host "$($shops.Count) $($shops[0].name)"; return $script:answer }
            $script:answer = @('Reverb'); Set-Shops; Write-Host "[$env:SPH_SHOPS]"
            $script:answer = @('Reverb', 'Etsy'); Set-Shops; Write-Host "[$env:SPH_SHOPS]"
            $script:answer = @(); try { Set-Shops } catch { Write-Host $_.Exception.Message }
            function Show-Message($text) { Write-Host ($text -replace '\\s+', ' ') }
            $python = 'cmd.exe'
            function cmd.exe { $global:LASTEXITCODE = 0 }
            $env:SPH_SHOPS = 'Reverb'; [void](Start-SignIn $true)
            $env:SPH_SHOPS = 'Reverb,Etsy'; [void](Start-SignIn $false) """)
        self.assertEqual(lines[:7], ['2 Reverb', 'Reverb', '[Reverb]', '2 Reverb', 'Reverb and Etsy', '[Reverb,Etsy]', '2 Reverb'])
        said = ' '.join(lines[7:])
        self.assertIn('Stopped: no marketplace was chosen.', said)
        self.assertIn('new and empty, with Reverb. Sign in to the AMH account there.', said)
        self.assertIn('Chrome now opens Reverb and Etsy.', said)
        self.assertEqual(said.count('Cannot sign in to one of them now?'), 1)

    def test_answers_of_python_are_read(self):
        root = folder(self)
        fake = root / 'fake.cmd'
        fake.write_text('@echo a line of the bot\r\n@if %3==connections (echo RESULT [{"name": "A B", "on": true}]) else (echo RESULT [])\r\n')
        lines = self.powershell(f"""
            $python = '{fake}'
            $one = @(Invoke-Setup 'connections'); $none = @(Invoke-Setup 'other')
            Write-Host "$($one.Count) $($one[0].name) $($one[0].on) $($none.Count)" """)
        self.assertEqual(lines, ['a line of the bot', 'a line of the bot', '1 A B True 0'])


if __name__ == '__main__':
    unittest.main()
