"""Financial, freshness, variant and report-to-journal regressions."""
from datetime import datetime,timedelta
from pathlib import Path
import json,tempfile,unittest
from unittest.mock import patch
from app import State
from market import UTC,LabError,atomic_json
from trade_selection import choose,filters

class SelectionTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name);self.now=datetime.now(UTC);self.allowed=lambda x:x['id']!='hidden'
 def snapshot(self,key='gear',first=100,quantity=1,age=0,history_age=0,complete=True,variant=None,settings=None):
  item={'id':key,'name':'Зелёный '+key,'group':'other','scanned':(self.now-timedelta(minutes=age)).isoformat()}
  signature=json.dumps(variant or {},sort_keys=True,separators=(',',':'))
  lots=[{'unit_price':price,'total_price':price*q,'amount':q,'variant':signature,'end':(self.now+timedelta(hours=2)).isoformat()} for price,q in [(first,quantity),(180,1)]]
  rows=[{'price':200,'amount':1,'time':(self.now-timedelta(hours=1+i*3)).isoformat(),'additional':variant or {}} for i in range(12)]
  atomic_json(self.root/'data/market'/f'RU-{key}.json',{'item':item,'snapshot':{'rows':rows,'downloaded':(self.now-timedelta(hours=history_age)).isoformat(),'all_history_complete':complete,'notes':[]},'lots':lots,'settings':settings or {'days':90}})
  return item
 def position(self,key='p',quantity=2,buy=50,plan=100,fee=5,region='RU',status='open',item='gear'):
  return {'id':key,'item':{'id':item,'name':'Зелёный '+item,'group':'other'},'region':region,'status':status,'quantity':quantity,'buy_price':str(buy),'planned_price':str(plan),'fee':str(fee),'bought_at':self.now.isoformat()}
 def select(self,direction='buy',opened=None,**kw):return choose(self.root,'RU',self.allowed,opened or [],filters({'direction':direction,'minimum':0,'min_return':0,'undercut':0,**kw}),self.now)
 def test_stack_profit_budget_and_threshold_boundaries(self):
  self.snapshot(quantity=10)
  # Keep the original single-lot financial boundary: the next offer equals the median.
  path=self.root/'data/market/RU-gear.json';raw=json.loads(path.read_text())
  for sale in raw['snapshot']['rows']:sale['price']=180
  atomic_json(path,raw)
  r,=self.select(budget=1000,minimum=710,min_return=71)['items']
  self.assertEqual((r['target'],r['profit'],r['profit_unit'],r['roi']),(180,710,71,71))
  for kw in [{'budget':999},{'minimum':710.01},{'min_return':71.01}]:self.assertFalse(self.select(**kw)['items'])
 def test_all_candidates_are_filtered_before_any_display_limit(self):
  for i in range(12):self.snapshot(key='item'+str(i),first=100-i)
  self.assertEqual(len(self.select()['items']),12);self.assertEqual([r['item']['id'] for r in self.select(query='ITEM0')['items']],['item0'])
 def test_search_normalizes_case_and_yo(self):
  self.snapshot();self.assertTrue(self.select(query='ЗЕЛЕНЫЙ')['items']);self.assertFalse(self.select(query='missing')['items'])
 def test_sell_uses_journal_fee_quantity_and_cost(self):
  self.snapshot();r,=self.select('sell',[self.position(quantity=5,fee=10)],fee=50)['items']
  self.assertEqual((r['target'],r['profit'],r['profit_unit'],r['commission'],r['fee']),(100,200,40,50,10));self.assertEqual(r['investment'],250);self.assertTrue(r['goal_reached'])
 def test_batches_keep_separate_purchase_prices_and_goals(self):
  self.snapshot();rows=self.select('sell',[self.position('cheap',buy=10,plan=90),self.position('dear',buy=90,plan=150)])['items']
  self.assertEqual([r['position_id'] for r in rows],['cheap','dear']);self.assertTrue(rows[0]['goal_reached']);self.assertFalse(rows[1]['goal_reached'])
 def test_goal_filter_includes_exact_target_but_not_unset_goal(self):
  self.snapshot();rows=[self.position('equal',plan=100),self.position('higher',plan=101),self.position('unset',plan=0)]
  self.assertEqual([r['position_id'] for r in self.select('sell',rows,goal_only=True)['items']],['equal'])
 def test_other_region_sold_and_hidden_positions_are_excluded(self):
  self.snapshot();self.snapshot('hidden');rows=[self.position('other',region='EU'),self.position('sold',status='sold'),self.position('hidden',item='hidden'),self.position('open')]
  self.assertEqual([r['position_id'] for r in self.select('sell',rows)['items']],['open'])
 def test_loss_is_not_a_profitable_sale(self):
  self.snapshot();self.assertFalse(self.select('sell',[self.position(buy=100)])['items'])
 def test_unknown_purchase_variant_is_preliminary_without_confirmed_goal(self):
  self.snapshot(variant={'ptn':5});r,=self.select('sell',[self.position()])['items']
  self.assertTrue(r['preliminary']);self.assertIsNone(r['goal_reached']);self.assertFalse(r['variant_verified'])
  self.assertFalse(self.select('sell',[self.position()],goal_only=True)['items']);self.assertFalse(self.select('sell',[self.position()],quality='strict')['items'])
  self.assertTrue(self.select(quality='strict')['items'])
 def test_partial_or_filtered_data_are_not_strict(self):
  for kw in [{'complete':False},{'settings':{'days':90,'max_price':1000}}]:
   self.snapshot(**kw);self.assertTrue(self.select()['items'][0]['preliminary']);self.assertFalse(self.select(quality='strict')['items'])
 def test_stale_data_show_unrated_inventory_without_price(self):
  self.snapshot(age=16);self.assertFalse(self.select()['items']);out=self.select('sell',[self.position()]);self.assertFalse(out['items']);self.assertEqual(len(out['unrated']),1);self.assertNotIn('profit',out['unrated'][0])
 def test_custom_freshness_limit(self):
  self.snapshot(age=6);self.assertTrue(self.select()['items']);self.assertFalse(self.select(max_age=5)['items']);self.assertEqual(len(self.select('sell',[self.position()],max_age=5)['unrated']),1)
 def test_old_history_and_future_scan_are_not_used(self):
  self.snapshot(history_age=25);self.assertFalse(self.select()['items']);self.snapshot(age=-1);self.assertFalse(self.select()['items'])
 def test_activity_is_fixed_48h_transaction_count(self):
  self.snapshot(quantity=1000);r,=self.select(min_activity=6)['items'];self.assertEqual(r['activity'],6);self.assertFalse(self.select(min_activity=6.01)['items'])
 def test_zero_cost_has_unknown_roi(self):
  self.snapshot();r,=self.select('sell',[self.position(buy=0)])['items'];self.assertIsNone(r['roi']);self.assertFalse(self.select('sell',[self.position(buy=0)],min_return=1)['items'])
 def test_profit_and_roi_sorting_are_distinct(self):
  self.snapshot();rows=[self.position('volume',quantity=100,buy=80),self.position('return',quantity=1,buy=1)]
  self.assertEqual(self.select('sell',rows,order='profit')['items'][0]['position_id'],'volume');self.assertEqual(self.select('sell',rows,order='roi')['items'][0]['position_id'],'return')
 def test_no_journal_writes_or_game_api_and_sounds_are_buy_only(self):
  self.snapshot();state=State(self.root);self.addCleanup(state.close)
  state.trades.create({'id':'gear','name':'Gear','group':'other'},'RU',{'quantity':2,'buy_price':50,'planned_price':100,'fee':5});before=state.trades.path.read_bytes()
  with patch.object(state,'auction',side_effect=AssertionError('No game API')),patch.object(state.sounds,'opportunities',return_value=0) as sound:
   state.assistant_view({'mode':'trade-selection','direction':'buy','minimum':0,'min_return':0});out=state.assistant_view({'mode':'trade-selection','direction':'sell','minimum':0,'min_return':0})
  self.assertTrue(out['items']);self.assertEqual(sound.call_count,0);self.assertEqual(before,state.trades.path.read_bytes())
 def test_ai_only_sees_first_eight_calculated_buys(self):
  for i in range(10):self.snapshot(key='x'+str(i),first=50+i)
  state=State(self.root);self.addCleanup(state.close)
  with patch.object(state.ai,'choose_market',return_value='7') as ai,patch.object(state.sounds,'opportunities',return_value=0):out=state.assistant_view({'mode':'trade-selection','direction':'buy','minimum':0,'min_return':0,'use_ai':True})
  self.assertEqual(len(ai.call_args.args[1]['options']),8);self.assertEqual(sum(bool(r.get('ai_choice')) for r in out['items']),1)
 def test_invalid_filter_values_are_rejected(self):
  for p in [{'direction':'oops'},{'order':'oops'},{'quality':'oops'},{'minimum':'NaN'},{'budget':-1},{'fee':True},{'goal_only':'true'},{'max_age':16}]:
   with self.assertRaises(LabError):filters(p)

class ReportPurchaseTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.state=State(self.temp.name);self.addCleanup(self.state.close)
  self.state.report={'item':{'id':'gear','name':'Saved Gear','group':'other'},'region':'EU'};self.payload={'source':'report','region':'EU','item_id':'gear','quantity':3,'buy_price':'100','planned_price':'150','fee':'5'}
 def test_report_purchase_uses_its_own_region_without_catalog(self):
  self.state.trade_create(self.payload);r,=self.state.trades.view()['open'];self.assertEqual((r['region'],r['quantity'],r['item']['name']),('EU',3,'Saved Gear'))
 def test_changed_report_does_not_create_wrong_purchase(self):
  self.state.report['region']='RU'
  with self.assertRaises(LabError):self.state.trade_create(self.payload)
  self.assertFalse(self.state.trades.view()['open'])
 def test_hidden_report_is_rejected(self):
  with patch.object(self.state,'catalog_allowed',return_value=False):
   with self.assertRaises(LabError):self.state.trade_create(self.payload)
  self.assertFalse(self.state.trades.view()['open'])
 def test_normal_purchase_still_requires_catalog(self):
  with self.assertRaises(LabError):self.state.trade_create({**self.payload,'source':'journal'})

if __name__=='__main__':unittest.main()
