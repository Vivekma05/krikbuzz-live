import unittest
from cricket import advance, points, BUCKETS, target


class Scoring(unittest.TestCase):
    def test_extras_strike_and_rollover(self):
        b = {}
        for e in 'Wd Nb 1 4 W 0 0 2'.split():
            b = advance(b, e)
        self.assertEqual(b['score'], dict(runs=9,wickets=1,legalBalls=6,overs='1.0',runRate=9))
        self.assertEqual(b['scores'], {'Arjun':1,'Dev':4,'Rohan':2})
        b = advance(b, 'Wd')
        self.assertEqual((b['over'], b['overRuns'], b['legalBalls']), (2,1,6))
        for _ in range(9):
            b = advance(b,'W')
        self.assertEqual(target(b), (2,1))
        self.assertEqual(advance(b,'6')['total'], 6)

    def test_points(self):
        for n, result in [(5,[10,3,0]),(6,[3,10,3]),(10,[3,10,3]),(11,[0,3,10])]:
            self.assertEqual([points(x,n) for x in BUCKETS], result)
