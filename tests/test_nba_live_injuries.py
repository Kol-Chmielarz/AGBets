from datetime import datetime,timezone
import fcntl
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nba.live_injuries import refresh_official


class LiveInjuriesTests(unittest.TestCase):
    def test_fresh_check_does_not_refetch_and_failure_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/'data/injuries';directory.mkdir(parents=True)
            payload={'status':'failed','checkedAt':datetime.now(timezone.utc).isoformat(),'warnings':['offline']}
            (directory/'refresh-status.json').write_text(json.dumps(payload))
            with patch('nba.live_injuries.Collector',side_effect=AssertionError('Unexpected network')):
                result=refresh_official(tmp)
            self.assertTrue(result['cachedCheck'])
            self.assertEqual(result['status'],'failed')
            self.assertEqual(result['warnings'],['offline'])

    def test_concurrent_writer_preserves_existing_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/'data/injuries';directory.mkdir(parents=True)
            with (directory/'refresh.lock').open('a') as handle:
                fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with patch('nba.live_injuries.Collector',side_effect=AssertionError('Unexpected collector')):
                    self.assertEqual(refresh_official(tmp)['status'],'refreshing')

    def test_refresh_publishes_success_or_explicit_cached_error(self):
        with tempfile.TemporaryDirectory() as tmp,patch('nba.live_injuries.Collector') as cls:
            cls.return_value.latest_official_url.return_value='https://example.test/report.pdf'
            cls.return_value.ingest.return_value={'status':'parsed'}
            cls.return_value.publish.return_value={'counts':{'reports':10},'reports':[
                {'sourceUrl':'https://example.test/report.pdf','publishedAt':'2026-11-27T22:00:00Z'}]}
            first=refresh_official(tmp)
            self.assertEqual(first['status'],'ok')
            self.assertEqual(first['publishedAt'],'2026-11-27T22:00:00Z')
            cls.return_value.latest_official_url.side_effect=TimeoutError('offline')
            failed=refresh_official(tmp,force=True)
            self.assertEqual(failed['status'],'failed')
            self.assertIn('archived source',failed['warnings'][0])

    def test_transport_retry_is_bounded_and_http_denial_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp,patch('nba.live_injuries.Collector') as cls:
            cls.return_value.manifest={'indexChecks':[{'error':'URLError'}]}
            cls.return_value.latest_official_url.return_value=None
            self.assertEqual(refresh_official(tmp)['status'],'failed')
            self.assertEqual(cls.return_value.latest_official_url.call_count,2)
            cls.return_value.latest_official_url.reset_mock()
            cls.return_value.manifest={'indexChecks':[{'error':'HTTPError'}]}
            self.assertEqual(refresh_official(tmp,force=True)['status'],'failed')
            self.assertEqual(cls.return_value.latest_official_url.call_count,1)
