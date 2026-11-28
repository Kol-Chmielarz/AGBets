from copy import deepcopy
import json
import unittest

from nba.context_history import build_context_index
from nba.game_experiment import pregame_features, fit_model, predict_model, paired_interval


def game(game_id,day,home_points=110,away_points=100):
    return {'id':str(game_id),'date':day+'T23:00:00Z','day':day,'season':2027,
            'home':{'id':'1','name':'Home','points':home_points,'fg3m':10,'fg3a':30},
            'away':{'id':'2','name':'Away','points':away_points,'fg3m':10,'fg3a':30},
            'estimatedPossessions':100,'pace48':100,'overtimePeriods':0,'players':[]}


class GameExperimentTests(unittest.TestCase):
    def test_same_day_future_and_target_scores_cannot_be_predictors(self):
        records=[game(i,f'2026-11-{i:02d}') for i in range(1,7)]
        target={'id':'55','date':'2026-11-15T23:00:00Z','season':2027,'teamId':'1','opponentId':'2'}
        base=pregame_features(target,build_context_index(records))
        extended=records+[game(55,'2026-11-15',150,80),game(56,'2026-11-16',200,90)]
        changed={**target,'home':{'points':99},'margin':70,'total':230,'pace48':130}
        self.assertEqual(base,pregame_features(changed,build_context_index(extended)))
        self.assertLess(base['featureThroughDate'],'2026-11-15')
        self.assertEqual(base['rawMargin'],10)
        self.assertEqual(base['rawTotal'],210)

    def test_cup_final_and_inadequate_history_not_game_targets(self):
        ctx=build_context_index([game(i,f'2026-11-{i:02d}') for i in range(1,5)])
        target={'id':'55','date':'2026-11-15T23:00:00Z','season':2027,'teamId':'1','opponentId':'2'}
        self.assertIsNone(pregame_features(target,ctx))
        self.assertIsNone(pregame_features({**target,'id':'401809839'},ctx))

    def test_model_uses_train_only_transform_and_ignores_target_outcome(self):
        train=[{'features':{'F.x':float(i)},'rawMargin':0,'rawTotal':210,'margin':i*2,
                'total':210+i,'day':'2024-12-01'} for i in range(30)]
        model=json.loads(json.dumps(fit_model(train,'margin','form',10)))
        example=deepcopy(train[4])
        prediction=predict_model(model,example)
        example.update(margin=999,total=999)
        self.assertEqual(prediction,predict_model(model,example))
        self.assertEqual(model['correction']['normalizer']['means'],[14.5])
        self.assertGreater(predict_model(model,train[25]),prediction)

    def test_uncertainty_requires_same_games_and_preserves_direction(self):
        baseline=[{'id':str(i),'day':str(i%3),'absoluteError':3} for i in range(6)]
        candidate=[{**r,'absoluteError':2} for r in baseline]
        result=paired_interval(baseline,candidate)
        self.assertEqual(result['improvement'],1)
        self.assertEqual(result['improvementCI95'],[1,1])
        with self.assertRaises(ValueError):paired_interval(baseline,candidate[::-1])
