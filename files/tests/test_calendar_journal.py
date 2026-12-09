"""Calendar date is recorded once; old journals remain readable without a migration."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from market import LabError
from trades import TradeBook
from watchlist import limits, matching_lots
from datetime import datetime,timedelta
from market import UTC

ITEM={'id':'gear','name':'Gear','group':'other'}
PARAMS={'quantity':2,'buy_price':100,'planned_price':200,'fee':5,'sold_price':200}

class CalendarJournalTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.book=TradeBook(self.temp.name)
  self.key=self.book.create(ITEM,'RU',PARAMS)
 def test_day_after_utc_midnight_and_before_local_midnight_are_recorded_correctly(self):
  for stamp,offset,day in [('2026-11-05T20:30:00+00:00',300,'2026-11-06'),('2026-11-06T01:30:00+00:00',-300,'2026-11-05')]:
   key=self.book.create(ITEM,'RU',PARAMS)
   with patch('trades.stamp',return_value=stamp):self.book.sell(key,dict(PARAMS,utc_offset_minutes=offset))
   row=self.book.positions[key];self.assertEqual((row['sold_day'],row['sold_utc_offset_minutes']),(day,offset))
  restored=TradeBook(self.temp.name);self.assertIsNone(restored.error);self.assertEqual(restored.positions,self.book.positions)
 def test_client_cannot_backdate_confirmation_with_arbitrary_day(self):
  with patch('trades.stamp',return_value='2026-11-05T12:00:00+00:00'):self.book.sell(self.key,dict(PARAMS,utc_offset_minutes=0,sold_day='2000-01-01'))
  self.assertEqual(self.book.positions[self.key]['sold_day'],'2026-11-05')
 def test_invalid_timezone_does_not_write_or_sell_position(self):
  before=self.book.path.read_bytes()
  for offset in (None,True,841,-841,2.5,'NaN'):
   with self.assertRaises(LabError):self.book.sell(self.key,dict(PARAMS,utc_offset_minutes=offset))
   self.assertEqual(self.book.path.read_bytes(),before);self.assertEqual(self.book.positions[self.key]['status'],'open')
 def test_legacy_rows_are_read_without_inventing_dates_or_rewriting_journal(self):
  self.book.sell(self.key,PARAMS);positions=self.book.positions.copy();positions[self.key].pop('sold_day');positions[self.key].pop('sold_utc_offset_minutes');self.book._commit(positions)
  before=self.book.path.read_bytes();restored=TradeBook(self.temp.name);self.assertIsNone(restored.error)
  self.assertNotIn('sold_day',restored.view()['history'][0]);self.assertEqual(restored.path.read_bytes(),before)

class LinkedWatchLimitsTests(unittest.TestCase):
 def test_default_link_rejects_stack_whose_total_exceeds_unit_threshold(self):
  params=limits({'max_unit':100})
  rows=[{'buyoutPrice':200,'amount':2,'endTime':(datetime.now(UTC)+timedelta(hours=1)).isoformat()}]
  rule={'params':params};self.assertEqual(params['max_total'],100);self.assertEqual(matching_lots(rows,rule),[])
  rule['params']=limits({'max_unit':100,'max_total':300,'max_total_linked':False})
  self.assertEqual(len(matching_lots(rows,rule)),1)
 def test_link_is_enforced_server_side_and_zero_removes_both_price_caps(self):
  self.assertEqual(limits({'max_unit':120000,'max_total':1,'max_total_linked':True})['max_total'],120000)
  self.assertEqual(limits({'max_unit':0,'max_total':120000,'max_total_linked':True})['max_total'],0)
 def test_existing_independent_cap_including_disabled_cap_is_preserved(self):
  for total in (0,300):
   params=limits({'max_unit':100,'max_total':total});self.assertFalse(params['max_total_linked']);self.assertEqual(params['max_total'],total)
  self.assertTrue(limits({'max_unit':100,'max_total':100})['max_total_linked'])
 def test_invalid_link_flag_is_rejected(self):
  for value in (1,'false',None):
   with self.assertRaises(LabError):limits({'max_unit':100,'max_total_linked':value})
