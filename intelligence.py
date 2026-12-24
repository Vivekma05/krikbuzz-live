"""Constrained generation. Provider output is never rendered directly."""
import asyncio
import os
import re
import unicodedata

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from match_language import generate

BAD = ('idiot moron stupid loser trash bastard scum fuck fucking shit asshole bitch '
       'dumbass fool clown prick douchebag cunt dickhead retard chutiya madarchod bhenchod asshole kys').split()
TOXIC = [f'{prefix} {word}' for prefix in ('you are a','what a','this player is','') for word in BAD]
BLOCKED_PHRASES = ['kill yourself','go die','i hate you','i will kill you','you suck','piece of garbage']
TOXIC += BLOCKED_PHRASES
THREAT = re.compile(
    r"\b(?:i|we) (?:will|ll|am going to|re going to|are going to) "
    r"(?:hurt|attack|stab|kill|punch) (?:you|him|her|them|your (?:family|face|head))\b"
    r"|\bbreak (?:your|his|her|their) (?:legs?|arms?|neck|jaw)\b"
    r"|\b(?:hope|wish) (?:you|he|she|they|your family) (?:die|dies|were dead)\b"
)
CLEAN = ['great shot','nice batting','what a catch','what a ball','good luck','hello',
         'you are a star','bad shot','come on india','let us win','how many runs',
         'six','this player is great','well done','wow','hi','go team','class',
         'what a delivery','what a six','what a boundary','what a shot',
         'attack the bowling','i will attack your bowling','break the partnership']
vector = TfidfVectorizer(analyzer='char_wb', ngram_range=(2,5))
model = LogisticRegression(C=12, class_weight='balanced').fit(
    vector.fit_transform(TOXIC+CLEAN), [1]*len(TOXIC)+[0]*len(CLEAN))


async def abusive(client, text):
    clean = unicodedata.normalize('NFKC', text).lower().translate(str.maketrans('01345@','oieasa'))
    clean = ''.join(c for c in clean if unicodedata.category(c) != 'Cf')
    words = ' '.join(re.findall(r'[^\W_]+',clean))
    if THREAT.search(words):
        return True
    if set(words.split()).intersection(BAD) or any(x in words for x in BLOCKED_PHRASES):
        return True
    if model.predict_proba(vector.transform([words]))[0,1] > .61:
        return True
    verdict = await client.choose('moderation', 'Reject insults, hate, threats and abusive language.',
                                  text, ['reject', 'allow'], None)
    if verdict is None and os.getenv('LLM_STRICT_MODERATION') == '1':
        return None
    return verdict == 'reject'


def phrases(b):
    name, event = b['batter'], b['event']
    return {
        'W':[f'Wicket! {name} is out.', f'{name} departs for {b["scores"][name]}.'],
        '0':[f'Dot ball for {name}.',f'{name} adds nothing this ball.'],
        'Wd':['Wide, one extra.', 'One added for a wide.'],
        'Nb':['No-ball, one extra.', 'One added for a no-ball.'],
        '1':[f'A single for {name}.', f'{name} rotates the strike with one.'],
        '4':[f'Four for {name}!', f'{name} adds four to the total.'],
        '6':[f'Six for {name}!', f'{name} goes big for six!']
    }.get(event,[f'{name} scores {event}.', f'{event} runs for {name}.'])


async def commentary(client,b):
    options = phrases(b)
    facts = {key: b[key] for key in ('batter', 'event', 'runs', 'wicket', 'legal')}
    facts['batterRuns'] = b['scores'][b['batter']]
    selected = await client.choose('commentary', 'Pick the best cricket commentary line for this delivery.',
                                   str(facts), options, None, seq=b['seq'])
    if selected in options:
        return selected
    return await asyncio.to_thread(generate, b)


async def summary(client, b, best):
    leader = max(b['scores'],key=b['scores'].get)
    highlights = [f"{leader} led with {b['scores'][leader]} runs.",
                  f"Over {best['over']} yielded {best['overRuns']} runs.",
                  f"Final run rate: {b['score']['runRate']:.2f}."]
    first = await client.choose('summary', 'Choose the lead innings highlight.',
                                str(b), highlights, highlights[0], seq=b['seq'])
    return dict(innings=b['innings'],team=b['team'],score=b['score'],
                highlights=[first]+[h for h in highlights if h != first])


async def ask(client,b,q):
    refusal = "I can’t answer that from the current innings data."
    if not b:
        return refusal
    query = re.sub(r"^(?:what(?: is|'s|s)|who(?: is|'s|s)|show me|tell me|how many|give me) ",
                   '', q.lower().strip(' ?.'))
    query = re.sub(r'^(?:the |our |current |live )+', '',query)
    leader = max(b['scores'],key=b['scores'].get)
    s = b['score']
    facts = {
        'top scorer|highest scorer|leading run scorer|scored the most runs|has the most runs|is leading':
            f"{leader} leads with {b['scores'][leader]} runs.",
        'score|scorecard|runs|runs scored|total runs|wickets|wickets fallen|overs|overs bowled':
            f"{b['team']} {s['runs']}/{s['wickets']} after {s['overs']} overs.",
        'run rate|runrate|crr': f"Run rate: {s['runRate']:.2f}.",
        'last ball|happened on the last ball': phrases(b)[0],
        'runs this over|runs in this over': f"Over {b['over']}: {b['overRuns']} runs."
    }
    for pattern, answer in facts.items():
        if re.fullmatch(pattern,query):
            return await client.choose('ask', 'Answer the question using the provided fact only.',q,
                                       [answer,'Current innings: '+answer],answer)
    return refusal
