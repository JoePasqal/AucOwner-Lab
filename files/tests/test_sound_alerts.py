"""Audio submissions are mocked. No real device or game API calls."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from market import LabError
from sound_alerts import SoundAlerts
from windows_notifications import WindowsNotifications


class SoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.filename = Path(self.tmp.name)/'Attent.wav'
        self.filename.write_bytes(b'fixture')
        self.sounds = SoundAlerts(self.tmp.name, self.filename)
        self.addCleanup(self.sounds.close)
        self.now = datetime.now(timezone.utc)
        self.result = {'region':'RU', 'regular':[
            {'item':{'id':'crab'}, 'checked':self.now.isoformat(), 'target':100, 'profit':10,
             'expires_at':(self.now+timedelta(minutes=15)).isoformat(),
             'lot':{'unit_price':50, 'total_price':50, 'amount':1,
                    'start':self.now.isoformat(), 'end':(self.now+timedelta(hours=1)).isoformat()}}
        ], 'rare':[]}

    def test_rescan_price_estimate_changes_and_restart_do_not_replay_same_lot(self):
        with patch.object(self.sounds, 'play') as play:
            self.assertEqual(self.sounds.opportunities(self.result), 1)
            self.result['regular'][0].update(checked='changed', target=200, profit=160)
            self.assertEqual(self.sounds.opportunities(self.result), 0)
            play.assert_called_once_with('opportunities')
        restored = SoundAlerts(self.tmp.name, self.filename)
        with patch.object(restored, 'play') as play:
            self.assertEqual(restored.opportunities(self.result), 0)
            play.assert_not_called()

    def test_new_lot_region_and_expiry_are_handled(self):
        self.sounds.opportunities(self.result)
        with patch.object(self.sounds, 'play') as play:
            self.result['regular'][0]['lot']['total_price'] = 49
            self.assertEqual(self.sounds.opportunities(self.result), 1)
            self.result['region'] = 'EU'
            self.assertEqual(self.sounds.opportunities(self.result), 1)
            self.result['regular'][0]['expires_at'] = (self.now-timedelta(seconds=1)).isoformat()
            self.assertEqual(self.sounds.opportunities(self.result), 0)
            self.assertEqual(play.call_count, 2)

    def test_batch_of_opportunities_plays_one_sound(self):
        second = deepcopy(self.result['regular'][0])
        second['item']['id'] = 'second'
        self.result['rare'].append(second)
        with patch.object(self.sounds, 'play') as play:
            self.assertEqual(self.sounds.opportunities(self.result), 2)
            play.assert_called_once_with('opportunities')

    def test_audio_worker_keeps_ui_async_and_preferences_survive_restart(self):
        player = SimpleNamespace(PlaySound=Mock(), SND_FILENAME=1, SND_ASYNC=2, SND_NODEFAULT=4)
        with patch('sound_alerts.os', SimpleNamespace(name='nt')), patch.dict('sys.modules', winsound=player):
            self.sounds.configure({'watch':False})
            self.assertFalse(self.sounds.play('watch'))
            self.assertTrue(self.sounds.play('opportunities'))
            self.assertFalse(self.sounds.play('opportunities'))
            self.sounds.audio_queue.join()
            player.PlaySound.assert_called_once_with(str(self.filename), 5)
            self.assertTrue(self.sounds.play('watch', force=True))
        restored = SoundAlerts(self.tmp.name, self.filename)
        self.assertFalse(restored.status()['enabled']['watch'])
        self.assertTrue(restored.status()['enabled']['opportunities'])

    def test_watch_audio_is_attempted_even_if_windows_rejects_notification(self):
        sounds = Mock()
        notifier = WindowsNotifications(sounds=sounds)
        with patch('windows_notifications.os', SimpleNamespace(name='posix')):
            self.assertFalse(notifier.notify('Предмет', 'Найден лот'))
        sounds.play.assert_called_once_with('watch')

    def test_invalid_settings_and_failed_save_preserve_previous_preferences(self):
        original = self.sounds.status()['enabled']
        with self.assertRaises(LabError):
            self.sounds.configure({'watch':'false'})
        with patch('sound_alerts.atomic_json', side_effect=OSError()):
            with self.assertRaises(LabError):
                self.sounds.configure({'watch':False})
        self.assertEqual(self.sounds.status()['enabled'], original)
        self.sounds.path.parent.mkdir(parents=True, exist_ok=True)
        self.sounds.path.write_text('broken')
        restored = SoundAlerts(self.tmp.name, self.filename)
        with self.assertRaises(LabError):
            restored.configure({'watch':False})
        self.assertEqual(self.sounds.path.read_text(), 'broken')

    def test_play_failure_is_visible_and_does_not_remove_opportunity(self):
        player = SimpleNamespace(PlaySound=Mock(side_effect=RuntimeError()), SND_FILENAME=1, SND_ASYNC=2, SND_NODEFAULT=4)
        with patch('sound_alerts.os', SimpleNamespace(name='nt')), patch.dict('sys.modules', winsound=player):
            self.assertEqual(self.sounds.opportunities(self.result), 1)
        self.sounds.audio_queue.join()
        self.assertTrue(self.sounds.status()['error'])
        self.assertEqual(len(self.result['regular']), 1)


if __name__ == '__main__':
    unittest.main()
