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
        with mock.patch.dict(os.environ, {'LISTING_BOT_STORES': cfg['STORES_FILE']}):
            self.assertEqual(poller.runnable_stores(Path(cfg['REVERB_BOT_DIR'])), ['AMH'])
            self.assertEqual(poller._debug_port(Path(cfg['ETSY_BOT_DIR'])), listing_setup.PORT)
            self.assertIn('not in this laptop', poller.store_problem(Path(cfg['ETSY_BOT_DIR']), 'IQ'))
        self.assertTrue((root / 'chrome' / 'AMH').is_dir())


class SignInTests(unittest.TestCase):
    def sign_in(self, looks):
        """looks: the open tabs at each look (addresses); the last one stays."""
        root, says, opened = folder(self), [], []
        steps = iter(looks)
        state = {'tabs': []}

        def tabs(_port):
            state['tabs'] = next(steps, state['tabs'])
            return [{'type': 'page', 'url': t} if isinstance(t, str) else t for t in state['tabs']]

        bot = SimpleNamespace(
            _load_config=lambda: {'debug_port': 9333, 'stores': {'AMH': {}}}, chrome_tabs=tabs,
            resolve_paths=lambda cfg: (Path('chrome.exe'), root / 'chrome', None), close_bot_chrome=mock.Mock())
        clock = [0.0]
        with mock.patch.object(listing_setup.subprocess, 'Popen', side_effect=opened.append), \
                mock.patch.object(poller, 'JOBS_DIR', root / 'jobs'), \
                mock.patch.object(listing_setup.time, 'time', lambda: clock[0]), \
                mock.patch.object(listing_setup.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s)):
            code = listing_setup.sign_in(root, bot, says.append)
        self.assertFalse((root / poller.SIGN_IN_NAME).exists())
        self.assertTrue(bot.close_bot_chrome.called)
        return code, '\n'.join(says), opened

    def test_both_shops(self):
        code, _, opened = self.sign_in([
            [], ['https://reverb.com/signin?x', 'https://www.etsy.com/signin'], [REVERB, 'https://www.etsy.com/signin'],
            [REVERB, ETSY]])
        self.assertEqual((code, len(opened)), (0, 1))
        self.assertEqual(opened[0][-2:], [REVERB, ETSY])

    def test_only_one_shop_then_chrome_is_closed(self):
        code, says, _ = self.sign_in([[REVERB, 'https://www.etsy.com/signin']] * 4 + [[]])
        self.assertEqual(code, 3)
        self.assertIn('Etsy: NOT signed in', says)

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
            self.assertFalse(listing_setup.bot_is_working(root))   # only left over from a restart
            self.assertTrue(poller.only_one(root))                 # and the lock is free again
            poller._lock.close()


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

    def http(self, data=b'', version='v2'):
        def get(url, headers, timeout):
            assert headers == {'Authorization': 'Bearer tok'}
            return SimpleNamespace(raise_for_status=lambda: None, content=data, json=lambda: {'version': version})
        return SimpleNamespace(get=get)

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
            download=lambda url, dest: (dest.parent.mkdir(parents=True, exist_ok=True), dest.write_bytes(b'x')),
            progress=lambda vendor, job, status: self.sent.append(status) or self.cancel, should_stop=lambda *_: self.cancel)
        self.cancel = False

    def run_job(self, **env):
        job = {'vendor': 'reverb', 'job_id': 'j1', 'job_type': 'reverb-stock', 'store_name': 'AMH', 'file_name': 'p.xlsx', 'file_url': 'u'}
        with mock.patch.dict(os.environ, env):
            poller.handle_job(job, self.server, {'reverb': self.bot}, {'ONE_CLICK': '1', 'CANCEL_CHECK_EVERY': '2'})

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
        with mock.patch.object(poller, '_is_running', return_value=False):
            poller.recover(self.server, {'reverb': self.bot})
        self.assertEqual(self.reports[0][0], 'done')
        self.assertIn('restarted', self.reports[0][1])
        self.assertFalse(path.exists())
        path.write_text('broken')
        poller.recover(self.server, {'reverb': self.bot})
        self.assertFalse(path.exists())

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
        self.assertIn(b'listing_setup.py sign-in', (root / 'sign-in.bat').read_bytes())


if __name__ == '__main__':
    unittest.main()
