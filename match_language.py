"""Small conditional next-word model for the fictional, fixed-event simulator."""
from random import Random

from sklearn.feature_extraction import DictVectorizer
from sklearn.neural_network import MLPClassifier
from threadpoolctl import threadpool_limits


# Original training examples double as a grammar. No inferred shot type, field
# placement, dismissal method or match result is supported by the simulator.
PLAY = {
    '0': ('Dot ball for {name}', '{name} adds nothing', 'No run for {name}'),
    '1': ('A single for {name}', '{name} takes one', 'One run to {name}'),
    '2': ('Two runs for {name}', '{name} takes two', 'A pair of runs for {name}'),
    '3': ('Three runs for {name}', '{name} takes three', 'Three more to {name}'),
    '4': ('Four for {name}', '{name} adds four', 'Four more to {name}'),
    '6': ('Six for {name}', '{name} adds six', 'Six more to {name}'),
    'Wd': ('Wide', 'One extra for a wide', 'A wide adds one'),
    'Nb': ('No-ball', 'One extra for a no-ball', 'A no-ball adds one'),
    'W': ('Wicket! {name} departs for {personal}', '{name} is out for {personal}',
          'Wicket! {name} falls for {personal}'),
}
DETAIL = {
    'score': ('{team} {score}', 'the score is {score}'),
    'bat': ('a personal total of {personal}', 'that takes {name} to {personal}'),
    'extra': ('the legal ball count stays at {legal}', '{team} now {score}'),
    'over': ('over {over} ends at {score}', '{team} finish the over at {score}'),
    'end': ('{team} finish on {score}', 'innings over at {score}'),
}


def features(event, context, prefix):
    return {'event': event, 'context': context, 'last': prefix[-1] if prefix else '<start>',
            'previous': prefix[-2] if len(prefix) > 1 else '<start>'}


def train():
    rows, targets = [], []
    for group, examples in (('play', PLAY), ('detail', DETAIL)):
        for key, lines in examples.items():
            for line in lines:
                words = line.split()
                for i, word in enumerate(words):
                    rows.append(features(key if group == 'play' else '*',
                                         key if group == 'detail' else 'play', words[:i]))
                    targets.append(word)
    vector = DictVectorizer()
    net = MLPClassifier(hidden_layer_sizes=(32,), activation='tanh', solver='lbfgs',
                        max_iter=500, random_state=42, alpha=0.3)
    with threadpool_limits(limits=1, user_api='blas'):
        net.fit(vector.fit_transform(rows), targets)
    return vector, net


VECTOR, NET = train()
INDEX = {word: i for i, word in enumerate(NET.classes_)}


def decode(event, context, lines, rng):
    # Mask next words to those still possible for this event. A single
    # continuation needs no inference. No line is a prefix of a longer one.
    candidates = [line.split() for line in lines]
    prefix = []
    while len(candidates) > 1:
        i = len(prefix)
        words = sorted({line[i] for line in candidates})
        if len(words) == 1:
            word = words[0]
        else:
            x = VECTOR.transform([features(event, context, prefix)])
            probs = NET.predict_proba(x)[0]
            word = rng.choices(words, weights=[probs[INDEX[w]] for w in words])[0]
        prefix.append(word)
        candidates = [line for line in candidates if line[i] == word]
    return ' '.join(candidates[0])


def generate(ball):
    event, name = ball['event'], ball['batter']
    if ball['ended']:
        context = 'end'
    elif ball['complete']:
        context = 'over'
    elif not ball['legal']:
        context = 'extra'
    elif ball['runs']:
        context = 'bat'
    else:
        context = 'score'
    rng = Random(ball['seq'])
    play = decode(event, 'play', PLAY[event], rng)
    # A scoreboard update is also valid after runs or extras. Let the
    # learned context distribution decide whether to focus on it.
    allowed = DETAIL[context] + (DETAIL['score'] if context in ('bat', 'extra') else ())
    detail = decode('*', context, allowed, rng)
    return (play + ' — ' + detail + '.').format(
        name=name, personal=ball['scores'][name], team=ball['team'],
        score=f"{ball['total']}/{ball['wickets']}", over=ball['over'], legal=ball['legalBalls'])
