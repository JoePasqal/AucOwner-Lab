import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gift_updater', HERE/'update_gift.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


def previous(name, new):
    text = new.decode('utf-8')
    if name == 'app.py':
        text = text.replace('VERSION = "0.4.37"', 'VERSION = "0.4.36"')
    elif name == 'market.py':
        text = text.replace('\nfrom catalog_additions import is_local_item, local_icon, supplement', '')
        text = text.replace('supplement(cached, realm, self.rules)', 'self.rules.classify(cached)')
        text = text.replace('supplement(result, realm, self.rules)', 'self.rules.classify(result)')
        text = text.replace('        if is_local_item(item):\n            result = dict(item, info=[])\n            atomic_json(target, result)\n            return result\n', '')
        text = text.replace('        bundled = local_icon(item)\n        if bundled is not None:\n            return bundled\n', '')
    elif name == 'tests/test_cosmetics_attachments.py':
        text = text.replace("self.assertEqual(len(result['items']), 2)  # Official item plus verified RU gift.\n        self.assertEqual(sum(x['id'] == item['id'] for x in result['items']), 1)", "self.assertEqual(len(result['items']), 1)")
    return text.encode()


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        expected = json.loads((HERE/'expected.json').read_text())
        for name in updater.FILES:
            if expected['old'][name] is not None:
                data = previous(name, (HERE/'payload'/name).read_bytes())
                self.assertEqual(updater.sha(data), expected['old'][name])
                target = self.root/'app'/name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        # Protect actual user-modifiable categories, journal, settings and logs.
        self.protected = ['app/catalog_categories.json', 'app/user_hidden_items.json',
                          'app/excluded_items.json', 'data/purchases-sales.json',
                          'config/game-api.key', 'config/pollinations.key', 'cache/catalog/index-ru.json',
                          'data/inventory-boost.json', 'data/opportunity-search.json', 'app.log']
        for name in self.protected:
            target = self.root/name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'owner-specific contents\x00')
        self.before = {name:(self.root/name).read_bytes() for name in self.protected}
        self.old = {name:(self.root/'app'/name).read_bytes() if (self.root/'app'/name).exists() else None for name in updater.FILES}

    def tearDown(self):
        self.tmp.cleanup()

    def assert_original(self):
        for name, value in self.old.items():
            target = self.root/'app'/name
            self.assertEqual(target.read_bytes() if target.exists() else None, value)

    def test_apply_repeat_and_rollback_preserve_all_user_files(self):
        backup = updater.apply(self.root)
        self.assertTrue((backup/'SUCCESS').exists())
        self.assertIsNone(updater.apply(self.root))
        for name in updater.FILES:
            self.assertEqual((self.root/'app'/name).read_bytes(), (HERE/'payload'/name).read_bytes())
        for name, value in self.before.items():
            self.assertEqual((self.root/name).read_bytes(), value)
        updater.rollback(self.root)
        self.assert_original()
        for name, value in self.before.items():
            self.assertEqual((self.root/name).read_bytes(), value)

    def test_different_source_is_rejected_without_overwrite(self):
        target = self.root/'app/market.py'
        target.write_bytes(b'local Claude modifications')
        with self.assertRaises(updater.UpdateError):
            updater.apply(self.root)
        self.assertEqual(target.read_bytes(), b'local Claude modifications')

    def test_publish_failure_restores_previously_replaced_code(self):
        real = updater.publish
        calls = []
        def fail_second(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError('synthetic disk failure')
            real(source, target)
        with patch.object(updater, 'publish', side_effect=fail_second):
            with self.assertRaises(updater.UpdateError):
                updater.apply(self.root)
        self.assert_original()

    def test_backup_failure_changes_no_code(self):
        with patch.object(updater, 'durable_write', side_effect=OSError('no space')):
            with self.assertRaises(OSError):
                updater.apply(self.root)
        self.assert_original()

    def test_running_program_blocks_update(self):
        with updater.instance_lock(self.root):
            with self.assertRaises(updater.UpdateError):
                updater.apply(self.root)
        self.assert_original()

    def test_rollback_refuses_to_erase_subsequent_changes(self):
        updater.apply(self.root)
        target = self.root/'app/market.py'
        target.write_bytes(b'new design changes')
        with self.assertRaises(updater.UpdateError):
            updater.rollback(self.root)
        self.assertEqual(target.read_bytes(), b'new design changes')


if __name__ == '__main__':
    unittest.main()
