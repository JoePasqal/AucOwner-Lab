from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app import Handler, State
from market import UTC, atomic_json, normalize_lots, stamp
from test_history_refresh_0411 import fresh_snapshot, live_reply

first = {'id': 'qatest1', 'name': 'Новый предмет', 'group': 'armor'}
second = {'id': 'qatest2', 'name': 'Предмет из сигнала', 'group': 'armor'}


class MockAuction:
    def __init__(self):
        self.calls = 0

    def get(self, region, item_id, endpoint, **kwargs):
        print(f'API {region} {item_id} {endpoint}', flush=True)
        self.calls += 1
        return live_reply()

    def history(self, region, item_id, *args):
        print(f'API {region} {item_id} history', flush=True)
        self.calls += 1
        return fresh_snapshot(20)


with TemporaryDirectory() as root:
    state = State(root)
    state.credentials = ('test-key', 'unused', '')
    key = state.watch.add(first, 'EU')
    lots = [dict(lot, fingerprint=f'sample-{i}') for i, lot in enumerate(normalize_lots(live_reply()['lots']))]
    state.watch.rules[key]['matches'] = lots
    state.watch.alerts = [{
        'region': 'NA', 'item': second, 'time': stamp(), 'kind': 'new_lots',
        'lot': lots[0], 'new_count': 1, 'windows_accepted': True,
    }]
    stale = (datetime.now(UTC)-timedelta(hours=1)).isoformat()
    snapshot = dict(fresh_snapshot(20), downloaded=stale)
    atomic_json(Path(root)/'data/market/NA-qatest2.json', {
        'item': dict(second, scanned=stale), 'snapshot': snapshot, 'lots': lots,
        'settings': {'days': 90, 'fee': 5, 'min_return': 10},
    })
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as http, \
            patch.object(state, 'auction', side_effect=lambda *_: MockAuction()), \
            patch.object(state.ai, 'explain', return_value={'status': 'disabled'}), \
            patch('analysis.measure_method', return_value={'error': 'short synthetic sample'}):
        http.state = state
        print(http.server_port, flush=True)
        http.serve_forever()
