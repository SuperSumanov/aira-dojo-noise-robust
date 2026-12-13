"""Prospective read-only history adapter and synthetic mini-SWE parity check."""
from pathlib import Path
import collections, hashlib, json
from assets import D
R = D / 'shared'
G = D / 'prior'
INDEX = D / 'history' / 'index.private.json'
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
rd=lambda p:json.loads(p.read_bytes())
dig=lambda v:hashlib.sha256(json.dumps(v,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

class History:
    def __init__(self, expected_sha):
        if sha(INDEX)!=expected_sha:
            raise ValueError('unknown_source')
        idx=rd(INDEX)
        self.guard(idx)
        self.ids=[n['key'] for n in rd(R/'node-pool.private.json')['nodes']]
        self.queries={q['row_index']:q for q in rd(G/'inputs/feedback.private.json')}
        self.bank=collections.defaultdict(dict)
        for ev in idx['events']:
            key=ev['key']; row=ev['row']
            path=G/'run0/search/evaluations'/ev['eval_id']/'result.private.json'
            if sha(path)!=ev['eval_SHA']:raise ValueError('input_changed')
            val=rd(path)['payload']
            self.check(ev,val)
            t=val['traces'][ev['position']]
            data=dict(question=t['Inputs']['question'],language=t['Inputs']['language'],
                      prediction=t['Generated Output'],training_feedback=t['Feedback']['correct_answer'],
                      observed_score=t['Feedback']['score'])
            first=self.bank[key].setdefault(row,data)
            if first!=data:raise ValueError('repeat_identity')
    @staticmethod
    def guard(idx):
        required=dict(feedback=sha(R/'inputs/feedback.private.json'),pool=sha(R/'inputs/pool.private.json'),
                      article_policy=sha(R/'inputs/article-policy.safe.json'),model=sha(R/'inference-identity.safe.json'))
        if idx['source_pool']!=sha(R/'node-pool.private.json') or idx['data']!=required:raise ValueError('wrong_version')
    def check(self,ev,v):
        row=ev['row'];t=v['traces'][ev['position']]
        if ev['key'] not in self.ids or ev['key']!=v['key']:raise ValueError('identity')
        if row not in self.queries or self.queries[row]!=t['Inputs'] or t['role']!='feedback':raise ValueError('role')
        if t['Feedback']['score']!=ev['score']:raise ValueError('score_identity')
    def read(self,index):
        if type(index)!=int or not 0<=index<len(self.ids):raise ValueError('unknown_node')
        evidence=list(self.bank.get(self.ids[index],{}).values())
        return dict(node=index,origin='37613/historical_training_feedback',
                    state='observed' if evidence else 'missing',count=len(evidence),records=evidence)
