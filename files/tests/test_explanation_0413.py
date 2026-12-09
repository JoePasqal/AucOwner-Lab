"""Regression for the contradictory purchase explanation and old saved reports."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import State
from explain_facts import explanation_parts
from market import UTC, atomic_json


def screenshot_report(now):
    return {
        'region': 'RU', 'analysis_version': '0.4.12',
        'item': {'id': 'fixture', 'name': 'Тестовый предмет', 'group': 'device'},
        'analyzed': now.isoformat(), 'downloaded': now.isoformat(),
        'trade_plan': {'status': 'estimate', 'source': 'observed_sales', 'entry': 7340909,
                       'target': 8500000, 'records': 47, 'units': 47, 'window_hours': 48,
                       'half_life_hours': 48, 'change_24h_pct': 1.5,
                       'net_profit_at_entry': 734091},
        'current_assessment': {'status': 'expensive', 'current_price': 8500000, 'net_profit': -425000},
        'summary': {'recent_sales': 47},
    }


class ExplanationRegressionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(UTC)
        self.report = screenshot_report(self.now)

    def test_current_loss_is_at_current_buyout_and_not_at_entry_limit(self):
        briefing, sections, _ = explanation_parts(self.report, self.now)
        self.assertEqual(briefing['verdict'], 'wait')
        self.assertEqual(sections['buy'],
            'Ищите выкуп до 7 340 909 ₽ за штуку. Комиссия и нужный доход учтены. '
            'При выкупе за 8 500 000 ₽ и продаже по цели результат после комиссии — убыток 425 000 ₽ за штуку.')
        self.assertIn('8 500 000 ₽', sections['sell'])
        self.assertIn('2%', sections['observations'])

    def test_stale_buyout_is_not_described_as_current(self):
        self.report['lots_downloaded'] = (self.now-timedelta(hours=1)).isoformat()
        briefing, sections, _ = explanation_parts(self.report, self.now)
        self.assertEqual(briefing['verdict'], 'refresh')
        self.assertIn('Снимок лотов устарел', sections['buy'])
        self.assertNotIn('8 500 000', sections['buy'])

    def test_small_number_of_lots_does_not_create_profit_claim(self):
        self.report['current_assessment'] = {'status': 'unavailable', 'current_price': 8500000}
        _, sections, _ = explanation_parts(self.report, self.now)
        self.assertIn('мало сопоставимых лотов', sections['buy'])
        self.assertNotIn('425 000', sections['buy'])

    def test_failed_history_refresh_cannot_be_hidden_by_choice(self):
        self.report['history_notes'] = ['История не обновилась. Synthetic HTTP 429']
        _, sections, choices = explanation_parts(self.report, self.now)
        self.assertEqual(list(choices['risks']), ['old_history'])
        self.assertIn('сохранённым продажам', sections['risks'])

    def test_opening_old_report_supplies_clean_local_text_without_rewrite(self):
        self.report['ai'] = {'status': 'ok', 'sections': {'buy': 'Старый несвязный текст'}}
        with tempfile.TemporaryDirectory() as root:
            state = State(root)
            try:
                path = Path(root)/'results/reports/RU-fixture.json'
                atomic_json(path, self.report)
                with patch.object(state.ai, 'explain', side_effect=AssertionError('No request on opening')):
                    state.show_report({'id':'fixture'})
                self.assertIn('убыток 425 000 ₽', state.report['local_explanation']['buy'])
                self.assertEqual(json.loads(path.read_text()), self.report)
            finally:
                state.close()


if __name__ == '__main__':
    unittest.main()
