"""Regression for Windows fsync of a read-only backup during journal writes."""
from contextlib import contextmanager
from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from app import Handler, LabServer, State
from market import LabError
from trades import TradeBook

ITEM = {'id': 'journalgear', 'name': 'Предмет проверки', 'group': 'other'}
PARAMS = {'quantity': 10, 'buy_price': 1000, 'planned_price': 2000, 'fee': 5}


@contextmanager
def windows_flush_rules():
    """FlushFileBuffers requires a writable handle; enforce this on POSIX CI too."""
    real_open, real_fsync = Path.open, os.fsync
    streams, flushed = {}, []

    def tracked_open(path, *args, **kwargs):
        stream = real_open(path, *args, **kwargs)
        streams[stream.fileno()] = (path, stream)
        return stream

    def fsync(fd):
        path, stream = streams[fd]
        if not stream.writable():
            raise OSError(errno.EBADF, 'Windows flush needs write access')
        flushed.append(path)
        return real_fsync(fd)

    with patch.object(Path, 'open', tracked_open), patch('trades.os.fsync', fsync):
        yield flushed


class JournalWriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.book = TradeBook(self.root)
        self.key = self.book.create(ITEM, 'RU', PARAMS)

    def test_second_purchase_can_flush_existing_journal_backup_on_windows(self):
        before = self.book.path.read_bytes()
        with windows_flush_rules() as flushed:
            second = self.book.create(ITEM, 'RU', dict(PARAMS, quantity=2))
        self.assertNotEqual(second, self.key)
        self.assertEqual(len(TradeBook(self.root).view()['open']), 2)
        self.assertEqual(self.book.path.with_name('purchases-sales.json.bak').read_bytes(), before)
        self.assertIn(self.book.path.with_name('purchases-sales.json.bak.tmp'), flushed)
        self.assertFalse(self.book.path.with_name('purchases-sales.json.bak.tmp').exists())

    def test_all_journal_mutations_use_windows_compatible_backup(self):
        for operation in ('update', 'balance', 'clone', 'sell', 'remove'):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as folder:
                book = TradeBook(folder)
                key = book.create(ITEM, 'RU', PARAMS)
                before = book.path.read_bytes()
                with windows_flush_rules():
                    if operation == 'update':
                        book.update(key, dict(PARAMS, planned_price=2500))
                    elif operation == 'balance':
                        book.set_balance('RU', 12345)
                    elif operation == 'clone':
                        book.clone(key)
                    elif operation == 'sell':
                        self.assertEqual(book.sell(key, dict(PARAMS, quantity=3, sold_price=2200)), 7)
                        self.assertEqual(book.view()['summary']['invested'], 7000)
                    else:
                        book.remove(key, confirmed=True)
                self.assertEqual(book.path.with_name('purchases-sales.json.bak').read_bytes(), before)
                self.assertIsNone(TradeBook(folder).view()['error'])

    def test_real_backup_flush_failure_preserves_disk_memory_and_previous_backup(self):
        self.book.set_balance('RU', 500)
        before = self.book.path.read_bytes()
        backup = self.book.path.with_name('purchases-sales.json.bak')
        prior_backup = backup.read_bytes()
        positions, balances = deepcopy(self.book.positions), deepcopy(self.book.balances)
        with patch('trades.os.fsync', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(LabError, 'Предыдущие записи не изменены'):
                self.book.create(ITEM, 'RU', PARAMS)
        self.assertEqual(self.book.path.read_bytes(), before)
        self.assertEqual(backup.read_bytes(), prior_backup)
        self.assertEqual(self.book.positions, positions)
        self.assertEqual(self.book.balances, balances)
        self.assertFalse(backup.with_name(backup.name + '.tmp').exists())
        with windows_flush_rules():
            self.book.create(ITEM, 'RU', PARAMS)
        self.assertEqual(len(self.book.view()['open']), 2)

    def test_atomic_journal_replace_failure_does_not_change_positions_or_balances(self):
        self.book.set_balance('RU', 500)
        before = self.book.path.read_bytes()
        positions, balances = deepcopy(self.book.positions), deepcopy(self.book.balances)
        real_replace = Path.replace

        def replace(path, target):
            if path == self.book.path.with_name('purchases-sales.json.tmp'):
                raise PermissionError('sharing violation')
            return real_replace(path, target)

        with windows_flush_rules(), patch.object(Path, 'replace', replace):
            with self.assertRaises(LabError):
                self.book.set_balance('RU', 1000)
        self.assertEqual(self.book.path.read_bytes(), before)
        self.assertEqual(self.book.positions, positions)
        self.assertEqual(self.book.balances, balances)


class PurchaseFromReportHTTPTests(unittest.TestCase):
    def test_report_and_catalog_purchase_endpoints_preserve_existing_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            state = State(folder)
            server = LabServer(('127.0.0.1', 0), Handler)
            server.state = state
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                state.trades.create(ITEM, 'RU', PARAMS)
                state.trades.set_balance('RU', 777)
                state.report = {'region': 'EU', 'item': ITEM}
                state.index = {'items': [ITEM]}
                state.region = 'RU'
                before = state.trades.path.read_bytes()
                url = f'http://127.0.0.1:{server.server_port}/api/trade-create'
                headers = {'X-Lab-Session': state.nonce, 'Content-Type': 'application/json'}
                for source, region in [('report', 'EU'), ('journal', 'RU')]:
                    payload = dict(PARAMS, item_id=ITEM['id'], region=region, source=source, quantity=3)
                    with windows_flush_rules():
                        with urlopen(Request(url, data=json.dumps(payload).encode(), headers=headers), timeout=3) as response:
                            result = json.load(response)
                    self.assertTrue(result['ok'])
                    saved = state.trades.positions[result['id']]
                    self.assertEqual((saved['region'], saved['item']['id'], saved['quantity']), (region, ITEM['id'], 3))
                    self.assertEqual(state.trades.path.with_name('purchases-sales.json.bak').read_bytes(), before)
                    before = state.trades.path.read_bytes()
                view = TradeBook(folder).view()
                self.assertEqual(len(view['open']), 3)
                self.assertEqual(view['capital']['RU']['balance'], 777)
                self.assertEqual(view['capital']['EU']['invested'], 3000)
            finally:
                server.shutdown()
                thread.join(3)
                server.server_close()
                state.close()


if __name__ == '__main__':
    unittest.main()
