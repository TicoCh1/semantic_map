"""Persist private GPU outputs. Run alongside the API, then run --once after traffic drains."""
import argparse
import json
import os
from pathlib import Path
import time
from publish_result import ROOT, put, segment


def drain(outbox):
    receipts=outbox/'receipts'
    receipts.mkdir(mode=0o700,parents=True,exist_ok=True)
    for file in sorted(outbox.glob('*.json')):
        receipt=receipts/file.name
        if receipt.exists(): continue
        job=json.loads(file.read_text())
        jid=segment(job['job_id'])
        if file.stem!=jid or job['status']!='ready' or not job['results']:
            raise ValueError('Invalid outbox record')
        prefix='private-results/v1/jobs/'+jid+'/'
        refs=[]
        for item in job['results']:
            d,k,r=[segment(item[key]) for key in ('dataset_id','prompt_id','result_revision')]
            rel=f'{d}/{k}/revisions/{r}/'
            folder=ROOT/'results'/rel
            manifest=json.loads((folder/'manifest.json').read_text())
            if manifest['dataset_id']!=d or manifest['result_revision']!=r:
                raise ValueError('Revision mismatch')
            for name in ('score.npy','zscore.npy','manifest.json','scores.jsonl'):
                f=folder/name
                if name=='scores.jsonl' and not f.exists(): continue
                put(prefix+rel+name,f.read_bytes())
            refs.append(dict(dataset_id=d,prompt_id=k,result_revision=r))
        record={k:job.get(k) for k in ('job_id','query_type','prompt','reference_pano','created_at','updated_at')}
        put(prefix+'complete.json',dict(record,results=refs))
        receipt.touch(mode=0o600)
    for file in sorted((ROOT/'rerank_calibration').glob('*.json')):
        key=segment(file.stem)
        receipt=receipts/('cal-'+key)
        if receipt.exists() and receipt.read_text()==str(file.stat().st_mtime_ns): continue
        stamp=str(file.stat().st_mtime_ns)
        payload=file.read_bytes()
        json.loads(payload)
        put('private-results/v1/calibration/'+key+'/'+stamp+'.json',payload)
        receipt.write_text(stamp)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--once',action='store_true')
    args=p.parse_args()
    while True:
        try:
            drain(Path(os.environ['SEMANTIC_MAP_RESULT_OUTBOX']))
        except Exception as error:
            print('Persistence incomplete:',type(error).__name__,flush=True)
            if args.once: raise SystemExit(1)
        if args.once: break
        time.sleep(10)
