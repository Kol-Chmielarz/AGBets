import copy
import unittest
from nba.data_quality import appearance_exclusion, clean_dataset


class QualityTests(unittest.TestCase):
    def test_special_event_classification_does_not_depend_on_performance(self):
        normal = {'id': '123', 'teamId': '18', 'opponentId': '14', 'minutes': 1, 'fg3m': 0, 'season': 2025}
        self.assertIsNone(appearance_exclusion(normal))
        self.assertIsNotNone(appearance_exclusion({**normal, 'teamId': '130579'}))
        self.assertIsNotNone(appearance_exclusion({**normal, 'id': '401734908', 'fg3m': 20}))
        self.assertIsNotNone(appearance_exclusion({**normal, 'id': '401809839'}))

    def test_original_data_is_preserved_and_exclusions_audited(self):
        data = {'rows': [{'id': '1', 'teamId': '1', 'opponentId': '2', 'season': 2025},
                         {'id': '2', 'teamId': '130579', 'opponentId': '130581', 'season': 2025}]}
        original = copy.deepcopy(data)
        clean = clean_dataset(data)
        self.assertEqual(data, original)
        self.assertEqual(len(clean['rows']), 1)
        self.assertEqual(clean['classificationAudit']['excludedRows'], 1)
        self.assertEqual(clean['classificationAudit']['exclusions'][0]['gameId'], '2')


if __name__ == '__main__':
    unittest.main()
