"""Audit regressions on real journal, state and HTTP components; synthetic auction data."""
from copy import deepcopy
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from app import State, Handler, LabServer, acquire_instance_lock
from market import LabError, Cancelled, RequestGate, UTC, atomic_json, stamp
from trades import TradeBook
from storage import HistoryArchive, MarketEvidence
from inventory_boost import InventoryBoost
from market import quarantine
import test_boost_restart_0429 as boost_fixture
import test_history_refresh_0411 as refresh_fixture

ITEM = {'id': 'audititem', 'name': 'Предмет аудита', 'group': 'armor'}
PARAMS = {'quantity': 10, 'buy_price': 1000, 'planned_price': 2000, 'fee': 5}


class JournalAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.book = TradeBook(self.root)
        self.key = self.book.create(ITEM, 'RU', PARAMS)

    def test_partial_sale_preserves_original_cost_plan_fee_date_and_rejects_oversell(self):
        original = deepcopy(self.book.positions[self.key])
        remaining = self.book.sell(self.key, dict(PARAMS, quantity=3, buy_price=1100,
                                                planned_price=2100, fee=7, sold_price=2300))
        self.assertEqual(remaining, 7)
        view = TradeBook(self.root).view()
        self.assertEqual(view['summary']['invested'], 7000)
        self.assertEqual(view['history'][0]['quantity'], 3)
        remainder = view['open'][0]
        self.assertNotEqual(remainder['id'], self.key)
        self.assertEqual(len(remainder['id']), 32)
        for field in ('buy_price', 'planned_price', 'fee', 'bought_at'):
            self.assertEqual(remainder[field], original[field])
        before = self.book.path.read_bytes()
        with self.assertRaisesRegex(LabError, 'больше остатка'):
            self.book.sell(remainder['id'], dict(PARAMS, quantity=8, sold_price=2000))
        self.assertEqual(self.book.path.read_bytes(), before)

    def test_partial_sale_is_atomic_when_disk_write_fails(self):
        before = self.book.path.read_bytes()
        with patch('trades.atomic_json', side_effect=OSError('disk failed')):
            with self.assertRaises(LabError):
                self.book.sell(self.key, dict(PARAMS, quantity=3, sold_price=2000))
        self.assertEqual(self.book.path.read_bytes(), before)
        self.assertEqual(self.book.view()['open'][0]['quantity'], 10)
        self.assertEqual(self.book.view()['history'], [])

    def test_legacy_rows_are_normalized_only_in_memory_until_valid_write(self):
        self.book.sell(self.key, dict(PARAMS, sold_price=2300))
        raw = json.loads(self.book.path.read_text())
        row = raw['positions'][self.key]
        del row['fee']
        del row['quantity']
        row.update(buy_price=1000, planned_price=2000, sold_price=2300)
        atomic_json(self.book.path, raw)
        before = self.book.path.read_bytes()
        book = TradeBook(self.root)
        view = book.view()
        self.assertIsNone(view['error'])
        self.assertEqual(view['history'][0]['fee'], '5.00')
        self.assertEqual(view['history'][0]['quantity'], 1)
        self.assertEqual(view['history'][0]['sold_price'], '2300.00')
        self.assertEqual(view['summary']['realized_profit'], 1185)
        self.assertEqual(book.path.read_bytes(), before)
        book.set_balance('RU', 100)
        self.assertEqual(json.loads(book.path.read_text())['positions'][self.key]['fee'], '5.00')

    def test_missing_prices_remain_corrupt_and_are_never_overwritten(self):
        raw = json.loads(self.book.path.read_text())
        del raw['positions'][self.key]['buy_price']
        atomic_json(self.book.path, raw)
        before = self.book.path.read_bytes()
        book = TradeBook(self.root)
        self.assertTrue(book.view()['error'])
        with self.assertRaises(LabError):
            book.create(ITEM, 'RU', PARAMS)
        self.assertEqual(book.path.read_bytes(), before)

    def test_two_journal_instances_sync_changes_and_preserve_deleted_file_memory(self):
        other = TradeBook(self.root)
        second = self.book.create(ITEM, 'EU', PARAMS)
        other.set_balance('RU', 123)
        self.assertEqual(len(other.view()['open']), 2)
        self.assertEqual(self.book.view()['capital']['RU']['balance'], 123)
        other.sell(second, dict(PARAMS, quantity=4, sold_price=2000))
        self.assertEqual(self.book.view()['history'][0]['quantity'], 4)
        self.book.path.unlink()
        self.book.set_balance('RU', 456)
        self.assertEqual(len(TradeBook(self.root).view()['open']), 2)
        self.assertEqual(TradeBook(self.root).view()['history'][0]['quantity'], 4)

    def test_external_corruption_blocks_writes_until_repaired(self):
        before = self.book.path.read_bytes()
        self.book.path.write_text('{broken')
        self.assertTrue(self.book.view()['error'])
        with self.assertRaises(LabError):
            self.book.set_balance('RU', 123)
        self.assertEqual(self.book.path.read_text(), '{broken')
        self.book.path.write_bytes(before)
        self.book.set_balance('RU', 123)
        self.assertIsNone(self.book.view()['error'])
        with self.assertRaisesRegex(LabError, 'регион'):
            self.book.create(ITEM, 'invalid', PARAMS)

    def test_journal_backup_contains_previous_valid_bytes_without_auto_restore(self):
        before = self.book.path.read_bytes()
        self.book.set_balance('RU', 50)
        backup = self.book.path.with_name(self.book.path.name + '.bak')
        self.assertEqual(backup.read_bytes(), before)
        self.book.path.write_text('{broken')
        broken = TradeBook(self.root)
        self.assertIn('.bak', broken.view()['error'])
        with self.assertRaises(LabError):
            broken.set_balance('RU', 100)
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual(self.book.path.read_text(), '{broken')

    def test_backup_failure_prevents_journal_update(self):
        before = self.book.path.read_bytes()
        with patch('trades.shutil.copyfile',side_effect=OSError('backup failed')):
            with self.assertRaises(LabError):
                self.book.set_balance('RU', 50)
        self.assertEqual(self.book.path.read_bytes(), before)
        self.assertIsNone(self.book.view()['capital']['RU']['balance'])

    def test_partial_sale_keeps_schema_and_full_sale_returns_zero(self):
        original = json.loads(self.book.path.read_text())
        original_fields = set(original['positions'][self.key])
        self.assertEqual(self.book.sell(self.key, dict(PARAMS,quantity=3,sold_price=2000)),7)
        remainder = self.book.view()['open'][0]
        raw = json.loads(self.book.path.read_text())
        self.assertEqual(raw['schema'], original['schema'])
        self.assertEqual(set(raw), set(original))
        self.assertEqual(set(raw['positions'][remainder['id']]), original_fields)
        self.assertEqual(self.book.sell(remainder['id'],dict(PARAMS,quantity=7,sold_price=2000)),0)
        final = self.book.view()
        self.assertEqual(final['open'], [])
        self.assertEqual(sum(row['quantity'] for row in final['history']), 10)
        self.assertEqual(final['summary']['invested'],0)

    def test_same_process_concurrent_book_writes_do_not_drop_rows(self):
        other = TradeBook(self.root)
        errors = []
        def add(book, region):
            try:
                for _ in range(5):
                    book.create(ITEM,region,PARAMS)
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=add,args=(self.book,'RU')),
                   threading.Thread(target=add,args=(other,'EU'))]
        for worker in threads:
            worker.start()
        for worker in threads:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(TradeBook(self.root).view()['open']),11)


class InstanceAuditTests(unittest.TestCase):
    def test_waiting_request_cancels_while_another_request_holds_gate_for_four_seconds(self):
        gate = RequestGate()
        gate.defer(4)
        first_stop, second_stop = threading.Event(), threading.Event()
        cancellations = []
        def wait(stop):
            try:
                gate.wait(stop)
            except Cancelled:
                cancellations.append(stop)
        first = threading.Thread(target=wait,args=(first_stop,))
        second = threading.Thread(target=wait,args=(second_stop,))
        first.start()
        timer = threading.Timer(.3, second_stop.set)
        try:
            deadline = time.monotonic()+1
            while not gate.lock.locked() and time.monotonic()<deadline:
                time.sleep(.005)
            self.assertTrue(gate.lock.locked())
            began = time.monotonic()
            second.start()
            timer.start()
            second.join(1.2)
            self.assertFalse(second.is_alive())
            self.assertLess(time.monotonic()-began, 1)
            self.assertIn(second_stop,cancellations)
            self.assertTrue(first.is_alive())
        finally:
            timer.cancel()
            first_stop.set()
            second_stop.set()
            first.join(2)
            if second.ident:
                second.join(2)

    def test_second_process_exits_before_state_and_lock_is_released(self):
        with tempfile.TemporaryDirectory() as root:
            handle = acquire_instance_lock(root)
            try:
                result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'app.py'),
                                         '--root', root, '--no-browser'], capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 1)
                self.assertIn('Эта папка данных уже открыта другой копией', result.stderr.decode())
                self.assertFalse((Path(root) / 'data').exists())
            finally:
                handle.close()
            acquire_instance_lock(root).close()

    def test_occupied_port_is_reported_and_data_lock_released(self):
        from app import main
        with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            with patch('sys.argv', ['app.py', '--root', root, '--port', str(server.server_port)]), patch('sys.stderr') as err:
                self.assertEqual(main(), 1)
                self.assertIn('порт', ''.join(call.args[0] for call in err.write.call_args_list))
            acquire_instance_lock(root).close()
        self.assertEqual(LabServer.allow_reuse_address, os.name != 'nt')

    def test_stopped_search_still_monitors_boost_but_never_selects_or_notifies_buys(self):
        with tempfile.TemporaryDirectory() as root:
            state = State(root)
            self.addCleanup(state.close)
            with patch.object(state.boost,'monitor',wraps=state.boost.monitor) as monitor, \
                    patch('app.trade_selection.choose',return_value={}) as choose, \
                    patch.object(state.sounds,'opportunities',return_value=2) as sound:
                state.fast.monitor({ITEM['id']})
                monitor.assert_called_once()
                self.assertEqual(monitor.call_args.kwargs['ids'], {ITEM['id']})
                choose.assert_not_called()
                sound.assert_not_called()
                self.assertEqual(state.fast.new_count, 0)
                state.fast.enabled = True
                state.fast.monitor({ITEM['id']})
                choose.assert_called_once()
                sound.assert_called_once()
                self.assertEqual(state.fast.new_count, 2)


class RecoveryAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_json_fsync_failure_preserves_previous_file_before_replace(self):
        path = self.root/'state.json'
        atomic_json(path, {'old':True})
        before = path.read_bytes()
        with patch('market.os.fsync',side_effect=OSError('fsync failed')):
            with self.assertRaises(OSError):
                atomic_json(path, {'new':True})
        self.assertEqual(path.read_bytes(), before)

    def test_quarantine_preserves_repeated_corruption_and_market_starts_empty(self):
        path = self.root / 'data/auction-items-RU.json'
        path.parent.mkdir()
        path.write_text('{first')
        evidence = MarketEvidence(self.root, 'RU')
        self.assertEqual(evidence.items, {})
        first = path.with_name(path.name + '.unreadable')
        self.assertEqual(first.read_text(), '{first')
        path.write_text('{second')
        second = quarantine(path)
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_text(), '{first')
        self.assertEqual(second.read_text(), '{second')

    def test_archive_recovers_multiplicity_and_coverage_from_last_merged_snapshot(self):
        now = datetime.now(UTC)
        date = (now - timedelta(hours=4)).isoformat()
        row = {'time':date, 'amount':1, 'price':1000, 'additional':{}}
        intervals = [{'start':(now-timedelta(hours=5)).isoformat(), 'end':now.isoformat()}]
        old = {'downloaded':stamp(), 'rows':[row, row, row], 'archive':{'records':3},
               'coverage_intervals':intervals, 'notes':[]}
        archive = HistoryArchive(self.root, 'RU', ITEM['id'])
        atomic_json(archive.legacy, {'snapshot':old})
        archive.path.parent.mkdir(parents=True)
        archive.path.write_text('{broken')
        result = archive.merge({'downloaded':stamp(), 'rows':[row], 'notes':[]})
        self.assertEqual(len(result['rows']), 3)
        self.assertEqual(result['coverage_intervals'], intervals)
        self.assertEqual(archive.path.with_name(archive.path.name+'.unreadable').read_text(), '{broken')

    def test_corrupt_archive_without_snapshot_starts_from_new_observations(self):
        archive = HistoryArchive(self.root, 'RU', ITEM['id'])
        archive.path.parent.mkdir(parents=True)
        archive.path.write_text('[]')
        result = archive.merge({'downloaded':stamp(), 'rows':[], 'notes':[]})
        self.assertEqual(result['rows'], [])
        self.assertTrue(archive.path.exists())

    def test_bad_boost_and_search_settings_allow_reconfiguration_with_warning(self):
        for name in ('inventory-boost.json', 'opportunity-search.json'):
            atomic_json(self.root/'config'/name, [])
        state = State(self.root)
        self.addCleanup(state.close)
        self.assertFalse(state.boost.enabled)
        self.assertEqual(state.boost.threshold, 50)
        self.assertIn('.unreadable', state.boost.view(state.trades.view(), lambda _:True)['warning'])
        self.assertIn('.unreadable', state.fast.view()['warning'])
        state.boost.configure({'enabled':True})
        state.fast.configure(state.fast.filters, 'RU')
        self.assertTrue(state.boost.enabled)
        self.assertFalse(state.fast.load_error)


class BoostAuditTests(unittest.TestCase):
    setUp = boost_fixture.BoostTests.setUp
    sample = boost_fixture.BoostTests.sample

    def test_monitor_skips_unchanged_bytes_and_only_assesses_selected_ids(self):
        self.sample(300000, 60)
        raw = json.loads(self.path.read_text())
        extra = dict(self.item, id='anotheritem')
        self.book['open'].append(dict(self.book['open'][0], item=extra))
        atomic_json(self.root/'data/market/RU-anotheritem.json', dict(raw,item=extra))
        with patch.object(self.boost, 'assess', wraps=self.boost.assess) as assess:
            self.boost.monitor(self.root,self.book,lambda _:True,self.now,ids={self.item['id']})
            assess.assert_not_called()
            self.boost.monitor(self.root,self.book,lambda _:True,self.now,ids={'anotheritem'})
            self.assertEqual(assess.call_count, 1)
        self.boost.configure({'threshold':60})
        self.assertEqual(self.boost._assessed, {})

    def test_failed_commit_restores_hash_cache_and_retry_delivers_signal(self):
        self.sample(300000, 60)
        before = self.boost._assessed.copy()
        with patch('inventory_boost.atomic_json', side_effect=OSError('full disk')):
            with self.assertRaises(LabError):
                self.sample(300000, 0)
        self.assertEqual(self.boost._assessed, before)
        self.assertEqual(self.boost.alerts, [])
        self.assertEqual(self.boost.monitor(self.root,self.book,lambda _:True,self.now), 1)
        self.notify.assert_called_once()

    def test_normalization_receives_only_rows_from_last_48_hours(self):
        self.sample(300000, 60)
        raw = json.loads(self.path.read_text())
        raw['snapshot']['rows'].append(dict(raw['snapshot']['rows'][0],time=(self.now-timedelta(days=30)).isoformat()))
        import inventory_boost
        with patch('inventory_boost.normalize_sales', wraps=inventory_boost.normalize_sales) as normalize:
            self.boost.assess(raw, self.now)
        self.assertEqual(len(normalize.call_args.args[0]), 6)

    def test_slow_assessment_does_not_hold_boost_view_lock(self):
        self.sample(300000, 60)
        self.boost._assessed.clear()
        entered, release = threading.Event(), threading.Event()
        original = self.boost.assess
        def slow(raw, now):
            entered.set()
            release.wait(3)
            return original(raw, now)
        with patch.object(self.boost, 'assess', side_effect=slow):
            worker = threading.Thread(target=self.boost.monitor,args=(self.root,self.book,lambda _:True,self.now))
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                began = time.monotonic()
                self.boost.view(self.book, lambda _:True)
                self.assertLess(time.monotonic()-began, .5)
            finally:
                release.set()
                worker.join(3)

    def test_boost_view_marks_ten_minute_staleness_without_writing_schema(self):
        self.sample(300000, 60)
        self.sample(300000, 0)
        before = self.boost.path.read_bytes()
        with patch('inventory_boost.datetime') as clock:
            clock.now.return_value = self.now + timedelta(minutes=10)
            self.assertFalse(self.boost.view(self.book,lambda _:True)['alerts'][0]['stale'])
            clock.now.return_value = self.now + timedelta(minutes=10,seconds=1)
            self.assertTrue(self.boost.view(self.book,lambda _:True)['alerts'][0]['stale'])
        self.assertEqual(self.boost.path.read_bytes(), before)
        self.assertNotIn('stale', self.boost.alerts[0])


class AnalysisAuditTests(unittest.TestCase):
    setUp = refresh_fixture.RefreshTests.setUp
    tearDown = refresh_fixture.RefreshTests.tearDown

    def test_trade_analysis_refreshes_old_snapshot_via_main_then_builds_report(self):
        self.state.credentials = ('main', 'dummy-secret', 'https://eapi.stalzone.com')
        key = self.state.trades.create(refresh_fixture.ITEM, 'RU', PARAMS)
        self.state.trade_analysis({'purchase_id':key})
        self.assertEqual([r[0] for r in self.requests], ['lots','history'])
        self.assertEqual(self.state.report['item']['id'], refresh_fixture.ITEM['id'])
        self.assertFalse(State.market_snapshot_stale(self.path))

    def test_boost_analysis_refreshes_old_snapshot_then_reuses_fresh_snapshot(self):
        self.state.credentials = ('main', 'dummy-secret', 'https://eapi.stalzone.com')
        payload = {'id':refresh_fixture.ITEM['id'],'region':'RU','refresh_if_stale':True}
        self.state.analysis_or_refresh(payload)
        self.assertEqual([r[0] for r in self.requests], ['lots','history'])
        self.state.analysis_or_refresh(payload)
        self.assertEqual(len(self.requests), 2)

    def test_stale_analysis_without_main_credentials_keeps_readable_previous_error(self):
        self.assertIsNone(self.state.credentials)
        with self.assertRaisesRegex(LabError, 'старше 30 минут'):
            self.state.analysis_or_refresh({'id':refresh_fixture.ITEM['id'],'refresh_if_stale':True})
        key = self.state.trades.create(refresh_fixture.ITEM, 'RU', PARAMS)
        with self.assertRaisesRegex(LabError, 'старше 30 минут'):
            self.state.trade_analysis({'purchase_id':key})
        self.assertEqual(self.requests, [])
        self.assertTrue(State.market_snapshot_stale(self.root/'absent.json'))


class HttpAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = State(self.root)
        self.server = LabServer(('127.0.0.1',0),Handler)
        self.server.state = self.state
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(3)
        self.server.server_close()
        self.state.close()
        self.temp.cleanup()

    def request(self, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(self.base+path,data=data,headers={
            'X-Lab-Session':self.state.nonce,'Content-Type':'application/json'})
        with urlopen(request,timeout=3) as response:
            return json.load(response)

    def test_partial_sale_endpoint_and_legacy_state_are_readable(self):
        key = self.state.trades.create(ITEM,'RU',PARAMS)
        result = self.request('/api/trade-sell',dict(PARAMS,id=key,quantity=3,sold_price=2000))
        self.assertEqual(result, {'ok':True,'remaining':7})
        self.assertEqual(self.request('/api/state')['trades']['summary']['invested'],7000)
        raw = json.loads(self.state.trades.path.read_text())
        for row in raw['positions'].values():
            del row['fee']
            del row['quantity']
        atomic_json(self.state.trades.path, raw)
        book = self.request('/api/state')['trades']
        self.assertIsNone(book['error'])
        self.assertEqual(book['open'][0]['fee'],'5.00')

    def test_unexpected_get_and_post_errors_return_json_500_and_server_recovers(self):
        for path,payload,target in [('/api/state',None,'view'),
                                    ('/api/trade-balance',{'region':'RU','balance':1},'balance')]:
            obj = self.state if target=='view' else self.state.trades
            method = 'view' if target=='view' else 'set_balance'
            with patch.object(obj,method,side_effect=RuntimeError('synthetic error')), patch('sys.stderr') as stderr:
                with self.assertRaises(HTTPError) as raised:
                    self.request(path,payload)
                self.assertEqual(raised.exception.code,500)
                self.assertIn('Внутренняя ошибка',json.load(raised.exception)['error'])
                self.assertIn('RuntimeError', ''.join(str(c.args[0]) for c in stderr.write.call_args_list))
        self.assertIn('trades',self.request('/api/state'))

    def test_analyze_route_dispatches_refresh_flag(self):
        payload = {'id':ITEM['id'],'region':'RU','refresh_if_stale':True}
        with patch.object(self.state,'start',side_effect=lambda task:task()), \
                patch.object(self.state,'analysis_or_refresh') as refresh:
            self.assertEqual(self.request('/api/analyze',payload),{'ok':True})
            refresh.assert_called_once_with(payload)

    def test_disconnect_during_get_or_post_does_not_log_internal_error(self):
        from unittest.mock import Mock
        for entry,method in [(Handler.do_GET,'_get'),(Handler.do_POST,'_post')]:
            handler = Mock()
            getattr(handler,method).side_effect = BrokenPipeError('client gone')
            entry(handler)
            handler._internal_error.assert_not_called()


if __name__ == '__main__':
    unittest.main()
