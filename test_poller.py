import json
import tempfile
import unittest
from pathlib import Path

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


if __name__ == '__main__':
    unittest.main()
