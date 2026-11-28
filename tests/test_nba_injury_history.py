import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nba.injury_history import (Collector, PDF_BASE, build_injury_index,
                                normalize_name, parse_report_layout, planned_urls)


def word(text, x, top):
    return {'text': text, 'x0': x, 'x1': x+35, 'top': top, 'bottom': top+10}


def layout(day='11/01/24', clock='06:30 PM', rows=None):
    words = [word(f'Injury Report: {day} {clock}', 30, 45)]
    positions = [30, 200, 265, 425, 586, 666]
    for label, x in zip(['Game', 'Matchup', 'Team', 'Player', 'Current', 'Reason'], positions):
        words.append(word(label, x, 105))
    words.append(word('Page', 710, 570))
    lines = []
    for i, row in enumerate(rows or [
        ['11/01/2024 07:00 (ET)', 'BOS@CHA', 'Charlotte Hornets', 'Miller, Brandon', 'Questionable', 'Left Glute; Strain'],
        ['', '', '', 'Williams, Mark', 'Out', 'Left Foot; Injury'],
        ['', '', 'Boston Celtics', '', '', 'NOT YET SUBMITTED'],
    ]):
        top = 130+i*25
        words.extend(word(text, x, top) for text, x in zip(row, positions) if text)
        lines.append({'x0': 662, 'x1': 823, 'top': top+19})
    return [{'width': 842, 'height': 600, 'words': words, 'lines': lines}]


def record(status='Questionable', published='2024-11-01T22:30:00Z', player='Brandon Miller', team='30'):
    return {'publishedAt': published, 'gameDate': '2024-11-01', 'matchup': 'BOS@CHA',
            'teamId': team, 'team': 'Charlotte Hornets' if team=='30' else 'Boston Celtics',
            'player': player, 'status': status, 'reason': 'Fixture injury',
            'teamReportSubmitted': status != 'NOT YET SUBMITTED',
            'sourceUrl': PDF_BASE+'Injury-Report_2024-11-01_06PM.pdf',
            'observedAt': '2026-11-27T20:00:00Z', 'publicationTimeZone': 'America/New_York'}


def target(**kwargs):
    result = {'date': '2024-11-01T23:00:00Z', 'teamId': '30', 'opponentId': '2',
              'home': True, 'playerId': '4433287', 'playerName': 'Brandon Miller', 'season': 2025}
    result.update(kwargs)
    return result


class PdfParsingTests(unittest.TestCase):
    def test_printed_header_not_filename_and_submission_unknown(self):
        report = parse_report_layout(layout(), PDF_BASE+'Injury-Report_2024-11-01_06PM.pdf', '2026-11-27T20:00:00Z')
        self.assertEqual(report['publishedAt'], '2024-11-01T22:30:00+00:00')
        self.assertEqual(len(report['records']), 3)
        self.assertEqual(report['records'][0]['player'], 'Brandon Miller')
        self.assertEqual(report['records'][0]['reason'], 'Left Glute; Strain')
        self.assertEqual(report['records'][1]['gameDate'], '2024-11-01')
        self.assertFalse(report['records'][2]['teamReportSubmitted'])
        self.assertIsNone(report['records'][2]['player'])

    def test_dst_uses_eastern_calendar_date(self):
        before = parse_report_layout(layout(day='11/01/24'), 'fixture', '2026-11-27T20:00:00Z')
        after = parse_report_layout(layout(day='11/04/24'), 'fixture', '2026-11-27T20:00:00Z')
        self.assertTrue(before['publishedAt'].endswith('22:30:00+00:00'))
        self.assertTrue(after['publishedAt'].endswith('23:30:00+00:00'))

    def test_page_spanning_reason_is_attached_to_previous_row(self):
        pages = layout(rows=[['11/01/2024 07:00 (ET)', 'BOS@CHA', 'Charlotte Hornets', 'Miller, Brandon', 'Out', 'Injury/Illness - Left']])
        pages.append({'width': 842, 'height': 600,
                      'words': [word('Glute; Strain', 666, 84), word('Page', 710, 570)],
                      'lines': [{'x0': 662, 'x1': 823, 'top': 105}]})
        report = parse_report_layout(pages, 'fixture', '2026-11-27T20:00:00Z')
        self.assertEqual(report['records'][0]['reason'], 'Injury/Illness - Left Glute; Strain')

    def test_unknown_status_or_wrong_team_rejects_whole_report(self):
        for field, value in [(4, 'Some New Status'), (2, 'Los Angeles Lakers')]:
            row = ['11/01/2024 07:00 (ET)', 'BOS@CHA', 'Charlotte Hornets', 'Miller, Brandon', 'Out', 'Ankle']
            row[field] = value
            with self.assertRaises(ValueError):
                parse_report_layout(layout(rows=[row]), 'fixture', '2026-11-27T20:00:00Z')

    def test_future_printed_timestamp_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_report_layout(layout(), 'fixture', '2024-11-01T20:00:00Z')


class AsOfFeatureTests(unittest.TestCase):
    def test_strict_pretipoff_latest_revision_and_no_future_injuries(self):
        index = build_injury_index({'records': [record('Probable', '2024-11-01T15:30:00Z'),
                                                record('Questionable'),
                                                record('Out', '2024-11-01T23:00:00Z')]})
        self.assertEqual(index.features_for(target())['playerStatus'], 'Questionable')
        self.assertEqual(index.features_for(target(date='2024-11-01T20:00:00Z'))['playerStatus'], 'Probable')
        self.assertEqual(index.features_for(target(date='2024-11-01T23:00:01Z'))['playerStatus'], 'Out')

    def test_date_only_target_cannot_take_same_day_report(self):
        result = build_injury_index({'records': [record()]}).features_for(target(date='2024-11-01'))
        self.assertFalse(result['pointInTime'])
        self.assertIsNone(result['features']['injury_teammates_out'])

    def test_forecast_knowledge_cutoff_excludes_later_pretip_reports(self):
        index=build_injury_index({'records':[record('Probable','2024-11-01T15:30:00Z'),record('Questionable')]})
        result=index.features_for(target(knowledgeCutoff='2024-11-01T19:00:00Z'))
        self.assertEqual(result['playerStatus'],'Probable')
        self.assertEqual(result['knowledgeCutoff'],'2024-11-01T19:00:00+00:00')
        self.assertEqual(index.features_for(target(knowledgeCutoff='2024-11-01T15:30:00Z'))['playerStatus'],'Unknown')

    def test_prior_day_forecast_keeps_target_game_date_and_tipoff_upper_bound(self):
        index=build_injury_index({'records':[record('Probable','2024-10-31T22:30:00Z'),
                                            record('Out','2024-11-01T23:01:00Z')]})
        self.assertEqual(index.features_for(target(knowledgeCutoff='2024-10-31T23:00:00Z'))['playerStatus'],'Probable')
        self.assertEqual(index.features_for(target(knowledgeCutoff='2024-11-02T01:00:00Z'))['playerStatus'],'Probable')

    def test_missing_unsubmitted_and_unlisted_are_distinct(self):
        index = build_injury_index({'records': [record('Out', player='Mark Williams'),
                                                record('NOT YET SUBMITTED', player=None, team='2')]})
        result = index.features_for(target())
        self.assertTrue(result['availability']['teamReportKnown'])
        self.assertFalse(result['availability']['opponentReportKnown'])
        self.assertEqual(result['playerStatus'], 'Not listed')
        self.assertIsNone(result['features']['injury_player_out'])
        self.assertEqual(result['features']['injury_teammates_out'], 1)
        self.assertIsNone(result['features']['injury_opponent_out'])
        self.assertIsNone(result['features']['injury_teammate_prior_minutes_out'])

    def test_latest_not_submitted_does_not_carry_forward_old_team_report(self):
        result = build_injury_index({'records': [record('Out','2024-11-01T15:30:00Z'),
                                                record('NOT YET SUBMITTED',player=None)]}).features_for(target())
        self.assertFalse(result['availability']['teamReportKnown'])
        self.assertEqual(result['playerStatus'], 'Unknown')
        self.assertIsNone(result['values']['teamOutCount'])

    def test_exact_matchup_and_home_away_required(self):
        index = build_injury_index({'records': [record()]})
        self.assertFalse(index.features_for(target(opponentId='3'))['pointInTime'])
        self.assertFalse(index.features_for(target(home=False))['pointInTime'])
        self.assertFalse(index.features_for(target(date='2024-11-02T23:00:00Z'))['pointInTime'])
        self.assertTrue(index.features_for(target(home=None))['pointInTime'])

    def test_duplicates_deduplicated_and_conflicting_statuses_unknown(self):
        duplicate = record()
        result = build_injury_index({'records': [duplicate, copy.deepcopy(duplicate)]}).features_for(target())
        self.assertEqual(result['values']['teamQuestionableCount'], 1)
        result = build_injury_index({'records': [record('Out'), record('Questionable')]}).features_for(target())
        self.assertFalse(result['availability']['teamReportKnown'])
        self.assertIsNone(result['values']['teamOutCount'])

    def test_prior_roles_exclude_target_player_and_map_both_teams(self):
        calls=[]
        class Context:
            def prior_team_players(self, team_id, cutoff, season):
                calls.append((team_id,cutoff,season))
                if team_id=='30':
                    return [{'id':'2','name':'Mark Williams','recentMeanMinutes':27.,'recentMean3pa':0.},
                            {'id':'1','name':'Brandon Miller','recentMeanMinutes':32.,'recentMean3pa':7.}]
                return [{'id':'3','name':'Al Horford','recentMeanMinutes':25.,'recentMean3pa':4.}]
        records=[record('Out'), record('Out',player='Mark Williams'), record('Out',player='Al Horford',team='2')]
        result=build_injury_index({'records':records}).features_for(target(),Context())
        self.assertEqual(result['features']['injury_teammates_out'],1)
        self.assertEqual(result['features']['injury_teammate_prior_minutes_out'],27.)
        self.assertEqual(result['features']['injury_teammate_prior_3pa_out'],0.)
        self.assertEqual(result['opponentInjuries'][0]['playerId'],'3')
        self.assertEqual(calls,[('30',target()['date'],2025),('2',target()['date'],2025)])
        self.assertNotIn('playerId',records[0])

    def test_names_accent_punctuation_and_comma_order_only(self):
        self.assertEqual(normalize_name('Jokić, Nikola'),normalize_name('Nikola Jokic'))
        self.assertEqual(normalize_name('Trent Jr., Gary'),normalize_name('Gary Trent Jr.'))
        self.assertNotEqual(normalize_name('Nicolas Claxton'),normalize_name('Nic Claxton'))

    def test_missing_prior_role_is_unknown_not_zero_minutes(self):
        class Context:
            def prior_team_players(self,*args):
                return [{'id':'2','name':'Mark Williams','recentMeanMinutes':None,'recentMean3pa':None}]
        result=build_injury_index({'records':[record('Out',player='Mark Williams')]}).features_for(target(),Context())
        self.assertEqual(result['roleMapping']['matchedOutPlayers'],1)
        self.assertFalse(result['roleMapping']['minutesWeightComplete'])
        self.assertIsNone(result['features']['injury_teammate_prior_minutes_out'])
        self.assertIsNone(result['features']['injury_teammate_prior_3pa_out'])


class CollectionTests(unittest.TestCase):
    def test_planning_has_earlier_snapshot_for_afternoon_tipoff(self):
        dataset={'rows':[target(),target(date='2024-11-02T17:00:00Z')]}
        urls=planned_urls(dataset,'2024-11-01','2024-11-02')
        self.assertEqual(len(urls),3)
        self.assertIn('2024-11-02_11AM.pdf',urls[-1][0])

    def test_all_star_team_ids_do_not_create_archive_requests(self):
        dataset={'rows':[target(teamId='130579',opponentId='130581')]}
        self.assertEqual(planned_urls(dataset,'2024-11-01','2024-11-02'),[])

    def test_modern_filename_candidates_and_no_unpublished_future_plan(self):
        dataset={'rows':[target(date='2026-01-11T00:00:00Z')]}
        plans=planned_urls(dataset,'2026-01-10','2026-01-10',now='2026-01-11T00:00:00Z')
        self.assertIn('2026-01-10_06_30PM.pdf',plans[0][0])
        self.assertEqual(planned_urls(dataset,'2026-01-10','2026-01-10',now='2026-01-10T22:00:00Z'),[])

    def test_explicit_request_only_official_pdf_and_resume_cached(self):
        with tempfile.TemporaryDirectory() as directory:
            collector=Collector(directory)
            with self.assertRaises(ValueError):
                collector.ingest('https://example.com/fake.pdf')
            url=PDF_BASE+'Injury-Report_2024-11-01_06PM.pdf'
            collector.manifest['reports'][url]={'status':'access_denied','httpStatus':403}
            with patch.object(collector,'fetch') as fetch:
                self.assertEqual(collector.ingest(url)['status'],'access_denied')
                fetch.assert_not_called()


if __name__=='__main__':
    unittest.main()
