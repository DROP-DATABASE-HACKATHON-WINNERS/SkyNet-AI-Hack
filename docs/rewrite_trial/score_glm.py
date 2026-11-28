"""Offline representation check of the ten saved GLM responses; no API key."""

import json
import re
from collections import defaultdict
from pathlib import Path

root = Path(__file__).parent
calls = {c['case']: c for c in json.loads((root/'calls.json').read_text(encoding='utf8'))}
protected = {
    'price': [('o1','Здравствуйте! '), ('o1',' Интернет для учёбы, верно?')],
    'two': [('o1','Тариф без ТВ — 540 ₽ в месяц. '), ('o1',' Номер заявки: ТК-017.'), ('o2','Про аренду уточню отдельно. '), ('o2',' До вашего согласия ничего не оформляем.')],
    'insert': [('o2','Номер обращения С-09. '), ('o2','До свидания!')],
    'repetition': [('o1','Адрес сверили. Всё верно. Время визита ещё не согласовано. ')],
    'dense': [],
}

def score(row):
    c = calls[row['case']]; reply = row['reply']; assert reply['case'] == c['case']
    texts = {sid:t for sid,role,t in c['turns']}; original = texts.copy(); expected = defaultdict(set)
    for fid, sid, _ in c['findings']:
        expected[sid].add(fid)
    if row['arm'] == 'full':
        assert len(c['turns']) == len(reply['turns'])
        for (sid,role,t),(rid,role2,new,ids) in zip(c['turns'], reply['turns']):
            assert (sid,role)==(rid,role2) and set(ids)==expected.get(sid,set())
            assert (new!=t)==bool(ids)
            texts[sid]=new
    else:
        spans = defaultdict(list); seen = defaultdict(set)
        for sid,old,n,new,ids in reply['edits']:
            assert type(n) is int and n>=1 and old and new!=old and ids and set(ids)<=expected[sid]
            matches = list(re.finditer(re.escape(old), original[sid])); assert n<=len(matches)
            spans[sid].append((*matches[n-1].span(),new)); seen[sid].update(ids)
        assert seen == expected
        for sid, ops in spans.items():
            bound=len(texts[sid]);
            for left,right,new in sorted(ops,reverse=True):
                assert right<=bound; texts[sid]=texts[sid][:left]+new+texts[sid][right:]; bound=left
    return all(texts[sid].count(t)==original[sid].count(t) for sid,t in protected[c['case']])

for row in json.loads((root/'glm_results.json').read_text(encoding='utf8')):
    try: print(row['case'], row['arm'], 'valid schema; preservation:', score(row))
    except (ValueError, AssertionError, KeyError, IndexError, TypeError): print(row['case'],row['arm'],'invalid')
