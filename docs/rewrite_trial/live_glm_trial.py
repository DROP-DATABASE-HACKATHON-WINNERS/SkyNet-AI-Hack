"""Explicit, single-use product experiment; no network on import. Run --live only."""

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMMON = ('Correct only the listed findings in this invented Russian conversation. Return a single JSON object, no prose. '
          'Preserve all other wording, including sound portions of operator turns. Keep facts, roles, order and customer words verbatim. '
          'Fix all findings; link each correction to its finding IDs. No invented promises or terms. Write natural Russian. '
          'Input turns are [turnId,speaker,text], findings are [findingId,turnId,description]. ')
FORMATS = {'full': 'Return {"case":"input case id","turns":[["turnId","speaker","complete corrected or original text",["findingId"]]]}. Include ALL turns, empty ids if unchanged.',
           'parts': 'Return {"case":"input case id","edits":[["turnId","exact old substring",1,"replacement",["findingId"]]]}. Change just problematic parts. Occurrence is 1-based in original; use exact nonempty anchors, disjoint and nonidentical replacements. For insertion retain neighboring anchor in replacement. May replace a whole turn if necessary.'}


def run():
    if sys.argv[1:] != ['--live']:
        raise SystemExit('Explicit --live required')
    sys.path.insert(0, str(HERE.parents[2] / 'SkyNet-block3'))
    from experiments.block3_eval import live as api

    cases = json.loads((HERE/'calls.json').read_text(encoding='utf8'))
    assert len(cases) == 5
    key = api._load_key(Path.home()/'.codex/.env.routerai')
    # Never reuse/reset run. Keep every upper bound even after an inexpensive outcome.
    # Count old reservation conservatively WITHOUT changing or settling its ledger.
    prior=[json.loads(row) for filename in ('glm-live-v1.jsonl','glm-live-v2.jsonl') for row in (HERE/filename).read_text(encoding='utf8').splitlines()]
    reserved = Decimal('0.22977765276180') + sum(Decimal(row['bound_rub']) for row in prior if row['event']=='reserve')
    api.PROVIDER = 'z-ai'  # pin the model vendor for both arms of this series
    out = (HERE/'glm-live-v3.jsonl').open('x', encoding='utf8')

    def record(value):
        out.write(json.dumps(value, ensure_ascii=False) + '\n')
        out.flush()
        os.fsync(out.fileno())

    with out:
        for i, case in enumerate(cases):
            for arm in (('full','parts') if i % 2 == 0 else ('parts','full')):
                if any(r.get('event')=='response' and r['arm']==arm and r['case']==case['case'] and r.get('model')==api.MODEL and r.get('provider')=='Z.AI' for r in prior):
                    continue
                body = {'model':api.MODEL,'provider':{'only':[api.PROVIDER],'order':[api.PROVIDER],'allow_fallbacks':False},'temperature':0,'max_tokens':1200,'reasoning':{'effort':'none'},'response_format':{'type':'json_object'},'messages':[{'role':'system','content':COMMON+FORMATS[arm]},{'role':'user','content':json.dumps(case,ensure_ascii=False)}]}
                upper_input = len(api._encode(body).encode()) + api.CHAT_OVERHEAD
                # Existing pricing guard reserves for 2000 output tokens (sent: 1200).
                bound, reasoning = api._pricing(api._api('GET',api.ENDPOINTS),upper_input)
                if not reasoning or reserved + bound > Decimal('5'):
                    raise SystemExit('Stopped before paid call: pricing/budget')
                before = api._spent(api._api('GET',api.KEY_USAGE,key=key))
                reserved += bound
                record({'event':'reserve','case':case['case'],'arm':arm,'bound_rub':str(bound),'accumulated_ceiling_including_old':str(reserved)})
                res = api._api('POST',api.COMPLETIONS,key=key,body=body)
                after = api._spent(api._api('GET',api.KEY_USAGE,key=key))
                delta = after-before
                usage=res.get('usage',{})
                verified = (res.get('model')==api.MODEL and res.get('provider') in ('Z.AI','z-ai') and 0 <= usage.get('prompt_tokens',-1) <= upper_input and 0 <= usage.get('completion_tokens',-1) <= 1200)
                if not res.get('choices'):
                    err=res.get('error') or {}; message=str(err.get('message','')).lower() if isinstance(err,dict) else ''
                    category=next((s for s in ('insufficient','rate limit','timeout','provider','unsupported','balance','no available') if s in message),'unclassified')
                    record({'event':'provider_error','arm':arm,'case':case['case'],'key_delta_rub':str(delta),'category':category,'code':str(err.get('code',''))[:20] if isinstance(err,dict) else ''})
                    raise SystemExit('Provider returned no choices: '+category)
                msg=res['choices'][0]; text=msg['message'].get('content','')
                try:
                    reply=json.loads(text) if msg.get('finish_reason')=='stop' else None
                except (TypeError,ValueError):
                    reply=None
                record({'event':'response','case':case['case'],'arm':arm,'model':res.get('model'),'provider':res.get('provider'),'id':res.get('id'),'finish':msg.get('finish_reason'),'prompt_tokens':usage.get('prompt_tokens'),'completion_tokens':usage.get('completion_tokens'),'cost_field':usage.get('cost'),'key_delta_rub':str(delta),'reply':reply})
                print(case['case'],arm,'verified',verified,'valid json',isinstance(reply,dict),'key delta',delta,flush=True)
                if not verified or delta < 0 or delta > bound:
                    raise SystemExit('Stopped after current request: attribution/pricing mismatch')


if __name__=='__main__':
    run()
