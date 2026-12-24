import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import poller
from poller import runnable_stores, store_problem


def bot_dir(stores, profiles=()):
    root = Path(tempfile.mkdtemp())
    chrome = root / 'chrome'
    for name in profiles:
        (chrome / name).mkdir(parents=True)
    (root / 'stores.json').write_text(json.dumps({
        'chrome_user_data_dir': str(chrome),
        'stores': {k: {'chrome_profile': v} for k, v in stores.items()},
    }), encoding='utf-8')
    return root


class StoreProblemTests(unittest.TestCase):
    def test_store_with_profile_is_fine(self):
        d = bot_dir({'IQ': 'Profile 29'}, ['Profile 29'])
        self.assertEqual(store_problem(d, 'iq'), '')

    def test_blank_store_is_fine(self):
        self.assertEqual(store_problem(bot_dir({}), ''), '')

    def test_store_missing_from_stores_json(self):
        self.assertIn('not in this laptop', store_problem(bot_dir({'IQ': 'Profile 29'}, ['Profile 29']), 'MMS'))

    def test_profile_folder_missing(self):
        self.assertIn('Profile 18', store_problem(bot_dir({'MMS': 'Profile 18'}), 'MMS'))

    def test_unreadable_stores_json(self):
        self.assertIn('stores.json', store_problem(Path(tempfile.mkdtemp()), 'IQ'))


class RunnableStoresTests(unittest.TestCase):
    def test_only_stores_with_a_profile(self):
        d = bot_dir({'IQ': 'Profile 29', 'MMS': 'Profile 18', 'AMH': 'Profile 15'}, ['Profile 29', 'Profile 15'])
        self.assertEqual(runnable_stores(d), ['AMH', 'IQ'])

    def test_unreadable_stores_json_says_nothing(self):
        self.assertIsNone(runnable_stores(Path(tempfile.mkdtemp())))

    def test_no_profiles_means_no_stores(self):
        self.assertEqual(runnable_stores(bot_dir({'IQ': 'Profile 29'})), [])


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self.text = ''
        self.headers = {}
        self._body = body or {}

    def json(self):
        return self._body


def make_server():
    return poller.Server('https://example.test/api/v1/ingest/', 'tok', timeout=5, verify=True)


class RetryDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.jobs = Path(tempfile.mkdtemp())
        patches = [
            mock.patch.object(poller, 'JOBS_DIR', self.jobs),
            mock.patch.object(poller, 'log', lambda msg: None),
            mock.patch.object(poller.time, 'sleep', lambda s: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_complete_retries_a_503_then_succeeds(self):
        answers = [FakeResponse(503), FakeResponse(502), FakeResponse(200)]
        with mock.patch.object(poller.requests, 'request', side_effect=answers) as req:
            make_server().complete('reverb', 'j1', 'done', 'ok')
        self.assertEqual(req.call_count, 3)

    def test_other_errors_are_not_retried(self):
        with mock.patch.object(poller.requests, 'request', return_value=FakeResponse(400)) as req:
            make_server().complete('reverb', 'j1', 'done', 'ok')
        self.assertEqual(req.call_count, 1)

    def test_server_down_raises_after_every_attempt(self):
        with mock.patch.object(poller.requests, 'request', side_effect=poller.requests.ConnectionError('down')) as req:
            with self.assertRaises(poller.ServerUnavailable):
                make_server().complete('reverb', 'j1', 'done', 'ok', attempts=3)
        self.assertEqual(req.call_count, 3)

    def test_idle_poll_stays_quiet_when_server_is_down(self):
        with mock.patch.object(poller.requests, 'request', side_effect=poller.requests.ConnectionError('down')):
            self.assertIsNone(make_server().poll_next_job('reverb', ['IQ']))

    def test_report_keeps_results_then_flush_sends_them(self):
        out = Path(tempfile.mkdtemp()) / 'Created(2026-12-12).xlsx'
        out.write_bytes(b'xlsx')
        down = poller.requests.ConnectionError('down')
        with mock.patch.object(poller.requests, 'request', side_effect=down):
            poller.report(make_server(), 'reverb', 'j9', 'done', 'finished',
                          done=out, exit_code=0, upload=True, attempts=2)
        pending = self.jobs / 'j9' / poller.PENDING_NAME
        self.assertTrue(pending.is_file())
        self.assertTrue((self.jobs / 'j9' / 'result-Created(2026-12-12).xlsx').is_file())

        out.unlink()  # the bot's own copy may be replaced; the kept copy is what is sent
        with mock.patch.object(poller.requests, 'request', return_value=FakeResponse(200, {'stats': {}})) as req:
            poller.flush_pending([make_server()])
        self.assertEqual(req.call_count, 2)  # upload, then complete
        self.assertFalse(pending.exists())

    def test_flush_keeps_entry_while_server_is_down(self):
        poller._save_pending({'vendor': 'reverb', 'job_id': 'j8', 'status': 'failed', 'note': 'x',
                              'exit_code': None, 'upload': False, 'uploaded': False, 'done': '', 'remaining': ''})
        with mock.patch.object(poller.requests, 'request', side_effect=poller.requests.ConnectionError('down')):
            poller.flush_pending([make_server()])
        self.assertTrue((self.jobs / 'j8' / poller.PENDING_NAME).is_file())


if __name__ == '__main__':
    unittest.main()
