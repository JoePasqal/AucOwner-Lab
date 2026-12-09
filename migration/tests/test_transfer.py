"""Synthetic portable migration checks: no real user state or credentials."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'files'))
import transfer_data as transfer


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'old'
        (self.root / 'app').mkdir(parents=True)
        (self.root / 'app/app.py').write_text('# synthetic application')
        self.original = {
            'data/purchases-sales.json': json.dumps({'schema':1,'positions':{},'balances':{'RU':123}}).encode(),
            'data/history-archive/RU-test.json': b'{"synthetic":true}',
            'data/watchlist.json': b'{"schema":1,"rules":[],"alerts":[]}',
            'config/game-api.key': b'synthetic encrypted bytes',
            'config/inventory-boost.json': b'{"enabled":false}',
            'logs/launcher.log': 'Русский тестовый лог'.encode(),
            'results/reports/RU-test.json': b'{"synthetic":true}',
            'root.log': b'root log',
        }
        for name, content in self.original.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        for name in ['.venv/big.bin','runtime/python.exe','cache/big.bin','temp/ignore.tmp','results/code-backup-old/app.py','data/ignore.tmp']:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'excluded')
        self.archive = self.base / 'state.zip'
        self.target = self.base / 'new'

    def export(self):
        return transfer.export_data(self.root, self.archive)

    def rewrite(self, mutate):
        with zipfile.ZipFile(self.archive) as archive:
            data = {n:archive.read(n) for n in archive.namelist()}
        manifest = json.loads(data[transfer.MARKER])
        mutate(data, manifest)
        data[transfer.MARKER] = json.dumps(manifest).encode()
        with zipfile.ZipFile(self.archive, 'w') as archive:
            for name, content in data.items():
                archive.writestr(name, content)

    def test_export_includes_exact_user_state_and_no_environment(self):
        result = self.export()
        self.assertEqual(result['files'], len(self.original))
        with zipfile.ZipFile(self.archive) as archive:
            manifest = json.loads(archive.read(transfer.MARKER))
            self.assertEqual({r['path'] for r in manifest['files']}, set(self.original))
            for record in manifest['files']:
                content = archive.read(record['path'])
                self.assertEqual(content, self.original[record['path']])
                self.assertEqual(hashlib.sha256(content).hexdigest(), record['sha256'])
        for name, content in self.original.items():
            self.assertEqual((self.root/name).read_bytes(), content)

    def test_round_trip_preserves_all_bytes_and_existing_program_code(self):
        self.export()
        (self.target/'app').mkdir(parents=True)
        (self.target/'app/app.py').write_text('# improved application')
        result = transfer.import_data(self.target, self.archive)
        self.assertEqual(result['files'], len(self.original))
        for name, content in self.original.items():
            self.assertEqual((self.target/name).read_bytes(), content)
        self.assertEqual((self.target/'app/app.py').read_text(), '# improved application')
        self.assertFalse(list(self.target.glob('.aucowner-import-*')))

    def test_export_records_installed_version_and_code_hash_without_restoring_source(self):
        (self.root/'app/app.py').write_text('VERSION = "owner-custom"\n')
        self.export()
        with zipfile.ZipFile(self.archive) as archive:
            identity = json.loads(archive.read(transfer.MARKER))['installed_code']
            self.assertEqual(identity['version'],'owner-custom')
            self.assertEqual(identity['source_sha256']['app.py'],hashlib.sha256((self.root/'app/app.py').read_bytes()).hexdigest())
            self.assertNotIn('app/app.py',archive.namelist())

    def test_existing_data_is_never_overwritten(self):
        self.export()
        (self.target/'data').mkdir(parents=True)
        journal = self.target/'data/purchases-sales.json'
        journal.write_bytes(b'newer existing journal')
        with self.assertRaisesRegex(transfer.TransferError, 'уже есть data'):
            transfer.import_data(self.target, self.archive)
        self.assertEqual(journal.read_bytes(), b'newer existing journal')
        self.assertFalse((self.target/'config').exists())

    def test_export_refuses_running_instance(self):
        with transfer.instance_lock(self.root):
            with self.assertRaisesRegex(transfer.TransferError, 'Программа работает'):
                self.export()
        self.assertFalse(self.archive.exists())

    def test_export_refuses_archive_inside_live_data(self):
        with self.assertRaisesRegex(transfer.TransferError, 'вне папок'):
            transfer.export_data(self.root, self.root/'data/state.zip')

    def test_export_refuses_to_replace_an_existing_archive(self):
        self.archive.write_bytes(b'previous archive')
        with self.assertRaises(transfer.TransferError):
            self.export()
        self.assertEqual(self.archive.read_bytes(), b'previous archive')

    def test_corrupted_content_does_not_install_any_data(self):
        self.export()
        self.rewrite(lambda data, manifest: data.update({'root.log':b'damaged!'}))
        with self.assertRaises(transfer.TransferError):
            transfer.import_data(self.target, self.archive)
        for folder in transfer.ROOTS:
            self.assertFalse((self.target/folder).exists())

    def test_damaged_journal_is_preserved_in_archive_but_not_installed(self):
        (self.root/'data/purchases-sales.json').write_bytes(b'{broken')
        self.export()
        with self.assertRaisesRegex(transfer.TransferError, 'журнале есть повреждения'):
            transfer.import_data(self.target, self.archive)
        self.assertEqual((self.root/'data/purchases-sales.json').read_bytes(), b'{broken')
        self.assertTrue(self.archive.exists())
        self.assertFalse((self.target/'data').exists())

    def test_rejects_path_escape_absolute_paths_and_windows_special_names(self):
        for path in ['data/../escape','/data/file','data/x:y','data\\escape','data/CON.txt','data/file.','data/aux/x','data//x']:
            with self.subTest(path=path), self.assertRaises(transfer.TransferError):
                transfer.safe_name(path)

    def test_rejects_duplicate_zip_entries(self):
        self.export()
        with zipfile.ZipFile(self.archive,'a') as archive:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                archive.writestr('root.log',b'duplicate')
        with self.assertRaisesRegex(transfer.TransferError, 'повторяющиеся'):
            transfer.import_data(self.target, self.archive)

    def test_partial_publish_failure_rolls_back_all_new_directories(self):
        self.export()
        real_replace = Path.replace
        moved = []
        def failing_replace(path, target):
            if path.parent.name.startswith('.aucowner-import-'):
                if moved:
                    raise OSError('synthetic disk failure')
                moved.append(path.name)
            return real_replace(path,target)
        with patch.object(Path,'replace',failing_replace), self.assertRaises(OSError):
            transfer.import_data(self.target,self.archive)
        for folder in transfer.ROOTS:
            self.assertFalse((self.target/folder).exists())
        self.assertFalse(list(self.target.glob('.aucowner-import-*')))

    @unittest.skipIf(os.name=='nt','POSIX symlink fixture; Windows junctions require a native check')
    def test_export_rejects_symlink_to_data_outside_install(self):
        outside = self.base/'outside'
        outside.write_bytes(b'not part of installation')
        (self.root/'data/link.json').symlink_to(outside)
        with self.assertRaisesRegex(transfer.TransferError, 'нестандартный файл'):
            self.export()

    def fake_private_dir(self):
        from market import API_BASES
        private = self.base/'private'
        private.mkdir()
        game = {kind:{'client_id':cid,'client_secret':'synthetic-secret-value-'+cid,'base':API_BASES[0]}
                for kind,cid in [('main','101'),('secondary','102')]}
        (private/'game-api-bootstrap.json').write_text(json.dumps(game))
        (private/'pollinations-bootstrap.json').write_text(json.dumps({'api_key':'sk_synthetic_test_key_123456','model':'openai/gpt-5.4-nano'}))
        return private

    def test_key_installation_uses_supplied_profiles_and_keeps_backup(self):
        import install_private_keys as keys
        import api_credentials
        import pollinations_client
        from types import SimpleNamespace
        private = self.fake_private_dir()
        before = (self.root/'config/game-api.key').read_bytes()
        with patch.object(keys,'os',SimpleNamespace(name='nt')), \
             patch.object(api_credentials,'_crypt',side_effect=lambda data,protect:data), \
             patch.object(pollinations_client,'_crypt',side_effect=lambda data,protect:data):
            backup = keys.install_keys(self.root,private)
        self.assertEqual((backup/'game-api.key').read_bytes(),before)
        saved = json.loads((self.root/'config/game-api.key').read_text())
        self.assertEqual(saved['main']['client_id'],'101')
        self.assertEqual(saved['secondary']['client_id'],'102')
        self.assertEqual((self.root/'config/pollinations.key').read_text(),'sk_synthetic_test_key_123456')

    def test_key_install_failure_restores_old_profiles_and_does_not_touch_journal(self):
        import install_private_keys as keys
        import api_credentials
        import pollinations_client
        from types import SimpleNamespace
        private = self.fake_private_dir()
        before = (self.root/'config/game-api.key').read_bytes()
        with patch.object(keys,'os',SimpleNamespace(name='nt')), \
             patch.object(api_credentials,'_crypt',side_effect=lambda data,protect:data), \
             patch.object(pollinations_client,'install_bootstrap',side_effect=OSError('synthetic failure')):
            with self.assertRaisesRegex(transfer.TransferError,'Прежние настройки восстановлены'):
                keys.install_keys(self.root,private)
        self.assertEqual((self.root/'config/game-api.key').read_bytes(),before)
        self.assertFalse((self.root/'config/pollinations.key').exists())
        self.assertEqual((self.root/'data/purchases-sales.json').read_bytes(),self.original['data/purchases-sales.json'])

    def test_key_rollback_io_failure_reports_preserved_backup(self):
        import install_private_keys as keys
        import api_credentials
        import pollinations_client
        import shutil
        from types import SimpleNamespace
        private = self.fake_private_dir()
        original_copy = shutil.copyfile
        before = (self.root/'config/game-api.key').read_bytes()
        def copy(source,target):
            if Path(source).parent.name.startswith('keys-backup-'):
                raise OSError('synthetic rollback failure')
            return original_copy(source,target)
        with patch.object(keys,'os',SimpleNamespace(name='nt')), \
             patch.object(api_credentials,'_crypt',side_effect=lambda data,protect:data), \
             patch.object(pollinations_client,'install_bootstrap',side_effect=OSError('synthetic failure')), \
             patch.object(shutil,'copyfile',side_effect=copy):
            with self.assertRaisesRegex(transfer.TransferError,'автоматический откат не завершён'):
                keys.install_keys(self.root,private)
        backup, = list((self.root/'results').glob('keys-backup-*'))
        self.assertEqual((backup/'game-api.key').read_bytes(),before)


if __name__ == '__main__':
    unittest.main()
