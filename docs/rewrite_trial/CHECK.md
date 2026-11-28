# Offline check (Python 3.11, run from this directory)

This listing reconstructs both arms, verifies the fixture contract and prints compact UTF-8 sizes. `target` is an additional normalization: the complete changed turns from A in `[turnId,text,ids]` form, excluding all unaffected turns. `new chars` counts only replacement prose, not its anchor. Meaning and invented facts require separate reading.

```python
import json
import re
from collections import defaultdict
from pathlib import Path

def load(name):
    return json.loads(Path(name + '.json').read_text(encoding='utf-8-sig'))

def size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode())

totals = [0] * 5
for call, a, b in zip(load('calls'), load('full'), load('parts'), strict=True):
    name = call['case']
    assert name == a['case'] == b['case']
    targets = defaultdict(set)
    for fid, sid, _ in call['findings']:
        targets[sid].add(fid)
    source = {sid: text for sid, _, text in call['turns']}
    protected = {
        'price': [('o1', 'Здравствуйте! '), ('o1', ' Интернет для учёбы, верно?')],
        'two': [('o1','Тариф без ТВ — 540 ₽ в месяц. '), ('o1',' Номер заявки: ТК-017.'), ('o2','Про аренду уточню отдельно. '), ('o2',' До вашего согласия ничего не оформляем.')],
        'insert': [('o2','Номер обращения С-09. '), ('o2','До свидания!')],
        'repetition': [('o1','Адрес сверили. Всё верно. Время визита ещё не согласовано. ')],
        'dense': [],
    }[name]
    slices = defaultdict(list)
    coverage = defaultdict(set)
    for sid, old, nth, new, ids in b['edits']:
        assert old and old != new and ids and set(ids) <= targets[sid]
        matches = list(re.finditer(re.escape(old), source[sid]))
        assert type(nth) is int and 1 <= nth <= len(matches)
        left, right = matches[nth - 1].span()
        slices[sid].append((left, right, new))
        coverage[sid].update(ids)
    assert coverage == targets
    restored = dict(source)
    for sid, edits in slices.items():
        boundary = len(source[sid])
        for left, right, new in sorted(edits, reverse=True):
            assert right <= boundary
            restored[sid] = restored[sid][:left] + new + restored[sid][right:]
            boundary = left
    whole = {}
    targeted = []
    for (sid, role, text), (aid, arole, corrected, ids) in zip(call['turns'], a['turns'], strict=True):
        assert (sid, role) == (aid, arole) and set(ids) == targets.get(sid, set())
        if sid in targets:
            assert role == 'operator' and corrected != text and restored[sid] != text
            targeted.append([sid, corrected, ids])
        else:
            assert corrected == restored[sid] == text
        whole[sid] = corrected
    for sid, keep in protected:
        assert keep in whole[sid] and keep in restored[sid]
    row = [size(a), size({'case':name, 'edits':targeted}), size(b), sum(len(t) for _, t, _ in targeted), sum(len(new) for _, _, _, new, _ in b['edits'])]
    totals = [x+y for x, y in zip(totals, row, strict=True)]
    print(name, 'A/target/B bytes; A/B new chars:', *row)
print('total (sum of per-call responses)', totals)
```
