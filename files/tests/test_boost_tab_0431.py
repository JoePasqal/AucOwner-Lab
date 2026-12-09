"""Explicit boost controls, live journal scope and notification destinations."""
from concurrent.futures import Future
import tempfile,unittest
from unittest.mock import Mock,patch
from urllib.parse import urlsplit,parse_qs
from app import State
from inventory_boost import InventoryBoost
from market import API_BASES,LabError
from windows_notifications import WindowsNotifications


class BoostControlsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.state=State(self.temp.name);self.addCleanup(self.state.close)
        self.state.secondary_credentials=('202','synthetic-secondary',API_BASES[0])
        launch=patch.object(self.state.fast,'launch');self.launch=launch.start();self.addCleanup(launch.stop)
        self.item={'id':'nerpafixture','name':'Нерпа для проверки','group':'other'}
    def buy(self,item=None,q=1,region='RU'):
        return self.state.trades.create(item or self.item,region,{'quantity':q,'buy_price':100000,'planned_price':200000,'fee':5})
    def candidates(self):return self.state.boost.candidates(self.state.trades.view(),self.state.catalog_allowed)
    def test_new_install_waits_for_explicit_start_and_stop_persists(self):
        self.buy();self.assertFalse(self.state.boost.enabled);self.assertEqual(self.candidates(),[])
        self.state.start_boost();self.assertTrue(self.state.boost.enabled);self.assertEqual(len(self.candidates()),1);self.launch.assert_called_once()
        self.state.stop_boost();self.assertFalse(self.state.boost.enabled);self.assertTrue(self.state.boost.stop_event.is_set());self.assertEqual(self.candidates(),[])
        restored=InventoryBoost(self.state.root,Mock());self.assertFalse(restored.enabled)
    def test_applied_threshold_and_saved_enabled_state_are_preserved(self):
        self.state.boost.configure({'threshold':30});self.assertFalse(self.state.boost.enabled)
        self.state.start_boost();self.state.boost.configure({'threshold':40})
        self.assertTrue(self.state.boost.enabled);self.assertEqual(self.state.boost.threshold,40)
        restored=InventoryBoost(self.state.root,Mock());self.assertTrue(restored.enabled);self.assertEqual(restored.threshold,40)
    def test_start_without_secondary_key_is_rejected(self):
        self.state.credentials=('101','synthetic-primary',API_BASES[0]);self.state.secondary_credentials=None
        with self.assertRaises(LabError):self.state.start_boost()
        self.assertFalse(self.state.boost.enabled);self.launch.assert_not_called()
    def test_start_stop_do_not_control_buy_search_watch_or_manual_check(self):
        key=self.state.watch.add(self.item,'RU');self.state.watch.rules[key]['enabled']=True
        self.state.fast.enabled=True;self.state.start_boost();self.state.stop_boost()
        self.assertTrue(self.state.fast.enabled);self.assertTrue(self.state.watch.rules[key]['enabled']);self.assertFalse(self.state.secondary_stop.is_set())
    def test_repeated_start_does_not_cancel_an_active_boost_request(self):
        self.state.start_boost();stop=self.state.boost.stop_event
        self.state.start_boost();self.assertIs(self.state.boost.stop_event,stop);self.assertFalse(stop.is_set())
    def test_new_purchases_join_scope_while_active_and_duplicates_are_one_item(self):
        self.state.start_boost();self.assertEqual(self.candidates(),[])
        a=self.buy(q=4);b=self.buy(q=6)
        self.assertEqual(len(self.candidates()),1)
        held=self.state.boost.holdings(self.state.trades.view(),self.state.catalog_allowed)
        self.assertEqual(held['RU:nerpafixture']['quantity'],10)
        other=self.buy(dict(self.item,id='newfixture',name='Новый предмет'))
        self.assertEqual({i['id'] for i in self.candidates()},{'nerpafixture','newfixture'})
        self.state.trades.remove(a,True);self.state.trades.remove(b,True)
        self.assertEqual([i['id'] for i in self.candidates()],['newfixture']);self.assertTrue(self.state.boost.enabled)
        self.state.trades.remove(other,True);self.assertEqual(self.candidates(),[])


class NotificationDestinationTests(unittest.TestCase):
    def test_boost_and_watch_route_to_their_tabs_on_configured_port(self):
        notifier=WindowsNotifications(url='http://127.0.0.1:8779/?tab=watch&region=RU')
        for kind,tab in [('opportunities','boost'),('watch','watch')]:
            url=urlsplit(notifier.target_url(kind));self.assertEqual(url.port,8779)
            self.assertEqual(parse_qs(url.query),{'tab':[tab],'region':['RU']})
    def test_only_accepted_notification_changes_click_destination(self):
        notifier=WindowsNotifications();future=Future()
        notifier.pending[1]=('Title','Text',future,notifier.target_url('opportunities'))
        notifier._deliver_pending(1,lambda *args:True)
        self.assertTrue(future.result());self.assertIn('tab=boost',notifier.click_url)
        rejected=Future();notifier.pending[2]=('Title','Text',rejected,notifier.target_url('watch'))
        notifier._deliver_pending(2,lambda *args:False)
        self.assertFalse(rejected.result());self.assertIn('tab=boost',notifier.click_url)
