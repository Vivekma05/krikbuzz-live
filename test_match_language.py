import unittest
from unittest.mock import patch

from cricket import EVENTS, advance
from match_language import NET, PLAY, generate


class LanguageTests(unittest.TestCase):
    def test_all_events_use_inference_and_grounded_facts(self):
        self.assertEqual(set(EVENTS), set(PLAY))
        ball = {}
        with patch.object(NET, 'predict_proba', wraps=NET.predict_proba) as infer:
            for event in list(EVENTS) * 12 + ['W'] * 10:
                ball = advance(ball, event)
                before = infer.call_count
                line = generate(ball)
                self.assertGreaterEqual(infer.call_count - before, 2)
                self.assertEqual(line, generate(ball))
                self.assertEqual(len(line.splitlines()), 1)
                self.assertNotIn('{', line)
                play, detail = line.split(' — ')
                name = ball['batter']
                personal = ball['scores'][name]
                score = f"{ball['total']}/{ball['wickets']}"
                self.assertIn(play, [s.format(name=name, personal=personal) for s in PLAY[event]])
                if ball['ended']:
                    self.assertTrue('finish' in detail or 'innings over' in detail)
                    self.assertIn(score, detail)
                elif ball['complete']:
                    self.assertIn('over', detail)
                    self.assertIn(score, detail)
                elif score not in detail:
                    expected = personal if ball['legal'] else ball['legalBalls']
                    self.assertTrue(detail.endswith(f' {expected}.'), line)

    def test_all_out_and_new_innings(self):
        ball = {}
        for _ in range(10):
            ball = advance(ball, 'W')
        self.assertIn('0/10', generate(ball))
        next_ball = advance(ball, '0')
        self.assertIn('0/0', generate(next_ball))
        self.assertIn(next_ball['batter'], generate(next_ball))
