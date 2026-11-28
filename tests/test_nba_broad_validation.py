import unittest

from nba.broad_validation import player_dataset,strata


class BroadValidationTests(unittest.TestCase):
    def test_dnp_cup_and_disagreement_are_not_zero_outcomes(self):
        game={'id':'7','date':'2026-11-01T23:00:00Z','season':2027,
              'home':{'id':'1'},'away':{'id':'2'},'players':[
                  {'id':'100','teamId':'1','name':'Example','minutes':30,'fg3m':0,'fg3a':5},
                  {'id':'101','teamId':'2','name':'DNP','minutes':0,'fg3m':0,'fg3a':0,'didNotPlay':True}]}
        result=player_dataset({'records':[game,{**game,'id':'8','countsTowardRegularSeason':False},
                                          {**game,'id':'9','qualityIssues':['source mismatch']}]})
        self.assertEqual(result['counts'],{'rows':1,'players':1})
        self.assertEqual(result['rows'][0]['fg3m'],0)
        self.assertEqual(result['rows'][0]['opponentId'],'2')
        self.assertEqual(result['excluded']['missingOrNonAppearance'],1)
        self.assertEqual(result['excluded']['gamesWithSourceDisagreement'],1)

    def test_strata_use_prior_opportunity_not_target_minutes_or_shots(self):
        row={'playerId':'new','targetMinutes':1,'actual':0,
             'features':{'M.minutes_mean_20':30,'B.attemptRate20':.15}}
        a=strata(row,{'old'})
        self.assertTrue(a['threePointRotation'])
        self.assertTrue(a['outsideOriginalCohort'])
        row.update(targetMinutes=48,actual=15)
        self.assertEqual(a,strata(row,{'old'}))
