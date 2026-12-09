"""Two isolated API channels and background notifications; synthetic fixtures only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
import copy,json,tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

from app import State
from api_credentials import install_bootstrap,load_profiles,save_profiles
from market import API_BASES,Cancelled,LabError,UTC,atomic_json,stamp
from market_locks import item_lock
from opportunity_scanner import OpportunityScanner
from sound_alerts import SoundAlerts
from storage import HistoryArchive,MarketEvidence
from trade_selection import choose,filters
from test_history_refresh_0411 import fresh_snapshot,live_reply,SETTINGS

MAIN=('101','synthetic-main-only',API_BASES[0])
SECOND=('202','synthetic-second-only',API_BASES[0])


def until(check):
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        if check():return
        time.sleep(.005)
    raise AssertionError('Background worker did not finish')


class DualApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.state=State(self.tmp.name);self.addCleanup(self.state.close)
        self.state.credentials=MAIN;self.state.secondary_credentials=SECOND
        self.item={'id':'dualfixture','name':'Synthetic gear','group':'other'}
        self.path=self.state.root/'data/market/RU-dualfixture.json'
        self.requests=[];outer=self
        class Fake:
            calls=0
            def get(self,*args,**kw):self.calls+=1;outer.requests.append(('lots',args,kw));return live_reply(price=100)
            def history(self,*args,**kw):self.calls+=1;outer.requests.append(('history',args,kw));return fresh_snapshot(20,price=200)
        self.fake=Fake

    def raw(self,lots_age=60,history_age=0,settings=None):
        snapshot=fresh_snapshot(20,price=200)
        snapshot['downloaded']=(datetime.now(UTC)-timedelta(seconds=history_age)).isoformat()
        raw={'item':dict(self.item,scanned=(datetime.now(UTC)-timedelta(seconds=lots_age)).isoformat()),'snapshot':snapshot,'lots':[],'settings':settings or SETTINGS}
        atomic_json(self.path,raw);return raw

    def test_strict_profile_routing_independent_gates_tokens_and_cancellation(self):
        main=self.state.auction({'request_budget':10});watch=self.state.watch_api(threading.Event(),10);feed=self.state.secondary_api({'request_budget':10})
        self.assertEqual((main.client_id,watch.client_id,feed.client_id),(MAIN[0],SECOND[0],SECOND[0]))
        self.assertIs(watch.gate,feed.gate);self.assertIs(watch.token_cache,feed.token_cache)
        self.assertIsNot(main.gate,watch.gate);self.assertIsNot(main.token_cache,watch.token_cache)
        self.state.stop.set();self.assertFalse(watch.stop.is_set());self.assertFalse(feed.stop.is_set())
        self.state.secondary_gate.defer(60);main.gate.wait(threading.Event())
        self.assertEqual(main.gate.blocked_until,0)
        self.state.secondary_credentials=None
        with self.assertRaises(LabError):self.state.watch_api(threading.Event(),1)
        with self.assertRaises(LabError):self.state.secondary_api({'request_budget':1})

    def test_counters_are_separate(self):
        main=self.state.auction({'request_budget':10});feed=self.state.secondary_api({'request_budget':10})
        main.on_request(4);feed.on_request(1);feed.on_request(2)
        self.assertEqual(self.state.job['calls'],4);self.assertEqual(self.state.secondary_requests,2)

    def test_warm_search_fetches_only_current_lots_without_heavy_analysis(self):
        before=self.raw()
        with patch.object(self.state,'secondary_api',return_value=self.fake()),patch.object(self.state,'auction',side_effect=AssertionError('primary')),patch.object(self.state,'analysis',side_effect=AssertionError('models')),patch.object(self.state.ai,'explain',side_effect=AssertionError('AI')):
            self.assertTrue(self.state.fast_refresh_one(self.item,'RU',threading.Event()))
        self.assertEqual([r[0] for r in self.requests],['lots'])
        self.assertTrue(self.requests[0][2]['_fresh'])
        updated=json.loads(self.path.read_text())
        self.assertEqual(updated['snapshot'],before['snapshot']);self.assertTrue(updated['lots'])
        self.assertEqual(self.state.job['calls'],0)

    def test_old_history_refreshed_and_archive_remains_shared(self):
        self.raw(history_age=601)
        with patch.object(self.state,'secondary_api',return_value=self.fake()):self.state.fast_refresh_one(self.item,'RU',threading.Event())
        self.assertEqual([r[0] for r in self.requests],['lots','history'])
        self.assertTrue(HistoryArchive(self.state.root,'RU',self.item['id']).path.exists())

    def test_fresh_primary_snapshot_avoids_duplicate_requests(self):
        self.raw(lots_age=1)
        with patch.object(self.state,'secondary_api',side_effect=AssertionError('duplicate')):
            self.assertFalse(self.state.fast_refresh_one(self.item,'RU',threading.Event()))

    def test_failed_snapshot_or_filtered_scope_is_rechecked_even_if_recent(self):
        for changes in ({'refresh_error':{'message':'failed'}},{'settings':dict(SETTINGS,max_price=1000)}):
            raw=self.raw(lots_age=1);raw.update(changes);atomic_json(self.path,raw)
            with patch.object(self.state,'secondary_api',return_value=self.fake()):self.assertTrue(self.state.fast_refresh_one(self.item,'RU',threading.Event()))
            self.assertNotIn('refresh_error',json.loads(self.path.read_text()))
        self.assertEqual(len(self.requests),2)

    def test_busy_primary_item_does_not_block_secondary_channel(self):
        self.raw();entered=threading.Event();release=threading.Event()
        def hold():
            with item_lock(self.state.root,'RU',self.item['id']):entered.set();release.wait(3)
        thread=threading.Thread(target=hold);thread.start();self.assertTrue(entered.wait(1))
        try:
            with patch.object(self.state,'secondary_api',side_effect=AssertionError('busy')):
                self.assertFalse(self.state.fast_refresh_one(self.item,'RU',threading.Event()))
                with self.assertRaisesRegex(LabError,'Предмет занят'):
                    self.state.refresh_analysis({'id':self.item['id']},market_only=True,channel='secondary')
        finally:release.set();thread.join(1)

    def test_cancelled_search_does_not_publish_half_snapshot(self):
        self.raw();before=self.path.read_bytes();stop=threading.Event();fake=self.fake();get=fake.get
        def cancel(*a,**k):result=get(*a,**k);stop.set();return result
        fake.get=cancel
        with patch.object(self.state,'secondary_api',return_value=fake),self.assertRaises(Cancelled):
            self.state.fast_refresh_one(self.item,'RU',stop)
        self.assertEqual(self.path.read_bytes(),before)

    def test_history_failure_marks_saved_snapshot_unusable(self):
        before=self.raw(history_age=601);fake=self.fake();fake.history=Mock(side_effect=LabError('History failed'))
        with patch.object(self.state,'secondary_api',return_value=fake),self.assertRaises(LabError):self.state.fast_refresh_one(self.item,'RU',threading.Event())
        raw=json.loads(self.path.read_text());self.assertIn('refresh_error',raw);self.assertEqual(raw['item']['scanned'],before['item']['scanned'])

    def test_selected_categories_limit_active_search_across_catalog(self):
        groups=[g['id'] for g in self.state.catalog.rules.groups]
        a,b=groups[:2];self.state.index={'items':[dict(self.item,group=a),dict(self.item,id='anotherfixture',group=b)]}
        self.state.active_group=b
        with patch.object(self.state.fast,'start') as start:self.state.configure_fast({'categories':[a]},start=True)
        self.assertEqual([i['id'] for i in start.call_args.args[0]],[self.item['id']])
        with self.assertRaises(LabError):self.state.configure_fast({'categories':['invalid_group']},start=True)
        with self.assertRaises(LabError):self.state.configure_fast({'categories':[]},start=True)

    def test_failed_credential_save_preserves_running_profiles_and_no_secrets_in_state(self):
        payload={'profile':'secondary','client_id':'303','secret':'new-synthetic-only'}
        with patch('app.save_profiles',side_effect=LabError('Store failed')),patch.object(self.state.fast,'stop') as stop:
            with self.assertRaises(LabError):self.state.connect_profile(payload)
            stop.assert_not_called()
        self.assertEqual(self.state.secondary_credentials,SECOND)
        public=json.dumps(self.state.view())
        self.assertNotIn(MAIN[1],public);self.assertNotIn(SECOND[1],public)

    def test_independent_evidence_instances_do_not_lose_other_items(self):
        a=MarketEvidence(self.state.root,'RU');b=MarketEvidence(self.state.root,'RU')
        with ThreadPoolExecutor(2) as pool:list(pool.map(lambda pair:pair[0].observe(pair[1],active=True,sales=False),[(a,'firstfixture'),(b,'secondfixture')]))
        fresh=MarketEvidence(self.state.root,'RU')
        self.assertTrue(fresh.confirmed({'id':'firstfixture'}));self.assertTrue(fresh.confirmed({'id':'secondfixture'}))


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
    def scanner(self,refresh=None,notify=None,watch=None):
        worker=OpportunityScanner(self.tmp.name,threading.Lock(),refresh or Mock(),notify or Mock(return_value=0),watch or Mock(),lambda:False,Mock())
        self.addCleanup(worker.shutdown);return worker

    def test_monitor_runs_without_browser_or_fast_api_search(self):
        event=threading.Event()
        def notify(region,f,ids):event.set();return 1
        worker=self.scanner(notify=notify);worker.launch()
        self.assertTrue(event.wait(2));until(lambda:worker.view()['new_count']==1)
        self.assertFalse(worker.enabled)

    def test_saved_filters_survive_restart_for_background_monitor(self):
        worker=self.scanner();wanted=filters({'minimum':123,'categories':['weapon'],'query':'test'})
        worker.configure(wanted,'EU');restored=self.scanner()
        self.assertEqual(restored.view()['filters'],wanted);self.assertEqual(restored.region,'EU')
        self.assertNotIn('secret',worker.path.read_text())

    def test_watch_gets_turn_before_fast_item_and_stop_leaves_watch_untouched(self):
        events=[];done=threading.Event()
        def refresh(item,region,stop):events.append('item');done.set()
        worker=self.scanner(refresh=refresh,watch=lambda:events.append('watch'))
        worker.start([{'id':'fixture','name':'Test'}],'RU',filters({}))
        self.assertTrue(done.wait(2));worker.stop();until(lambda:not worker.view()['active'])
        self.assertEqual(events[:2],['watch','item'])
        self.assertFalse(worker.enabled)

    def test_distinct_sounds_queue_in_background_without_interrupting(self):
        root=Path(self.tmp.name);op=root/'Attent.wav';watch=root/'watch.wav'
        op.write_bytes(b'synthetic');watch.write_bytes(b'synthetic')
        sounds=SoundAlerts(root,op,watch);self.addCleanup(sounds.close)
        entered=threading.Event();release=threading.Event();calls=[]
        def playback(filename,flags):calls.append((filename,flags));entered.set();release.wait(2)
        player=SimpleNamespace(PlaySound=playback,SND_FILENAME=1,SND_NODEFAULT=4)
        with patch('sound_alerts.os',SimpleNamespace(name='nt')),patch.dict('sys.modules',winsound=player):
            self.assertTrue(sounds.play('watch'));self.assertTrue(entered.wait(1))
            self.assertTrue(sounds.play('opportunities'));self.assertFalse(sounds.play('watch'))
            release.set();sounds.audio_queue.join()
        self.assertEqual(calls,[(str(watch),5),(str(op),5)])


class ProtectedProfilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
    def test_two_profile_bootstrap_round_trip_and_automatic_state_load(self):
        payload={name:{'client_id':v[0],'client_secret':v[1],'base':v[2]} for name,v in [('main',MAIN),('secondary',SECOND)]}
        boot=self.root/'bootstrap.json';boot.write_text(json.dumps(payload))
        # Simulate an opaque platform store; no real Windows or credentials required.
        sealed={}
        def crypt(data,protect):
            if protect:sealed[b'OPAQUE-TEST-CIPHERTEXT']=data;return b'OPAQUE-TEST-CIPHERTEXT'
            return sealed[data]
        with patch('api_credentials._crypt',side_effect=crypt):
            install_bootstrap(self.root,boot);loaded,error=load_profiles(self.root)
            self.assertEqual(loaded,{'main':MAIN,'secondary':SECOND});self.assertEqual(error,'')
            state=State(self.root)
            try:self.assertEqual(state.credentials,MAIN);self.assertEqual(state.secondary_credentials,SECOND)
            finally:state.close()
        data=(self.root/'config/game-api.key').read_bytes();self.assertNotIn(MAIN[1].encode(),data);self.assertNotIn(SECOND[1].encode(),data)
    def test_encryption_failure_is_generic_and_does_not_replace_existing_key(self):
        path=self.root/'config/game-api.key';path.parent.mkdir();path.write_bytes(b'old')
        with patch('api_credentials._crypt',side_effect=RuntimeError('sensitive diagnostics')):
            with self.assertRaises(LabError) as ctx:save_profiles(self.root,{'main':MAIN})
        self.assertNotIn('sensitive',str(ctx.exception));self.assertEqual(path.read_bytes(),b'old')
    def test_duplicate_profile_bootstrap_rejected_before_writing(self):
        same={'client_id':MAIN[0],'client_secret':MAIN[1]};boot=self.root/'bootstrap.json';boot.write_text(json.dumps({'main':same,'secondary':same}))
        with self.assertRaises(LabError):install_bootstrap(self.root,boot)
        self.assertFalse((self.root/'config/game-api.key').exists())


if __name__=='__main__':unittest.main()
