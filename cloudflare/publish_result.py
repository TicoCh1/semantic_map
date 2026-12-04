"""Persist one completed GPU job. Public replay requires an explicit release flag."""
import argparse, concurrent.futures, json, os, re
from pathlib import Path
from urllib.request import urlopen
import boto3

BUCKET='semantic-map-app'
ROOT=Path(os.environ.get('WORKSPACE_ROOT','/workspace'))/'semantic_backend'
s3=boto3.client('s3',endpoint_url=os.environ['R2_ENDPOINT'],region_name='auto')


def segment(x):
    if not re.fullmatch(r'[A-Za-z0-9_-]+',x): raise ValueError('Invalid result identifier')
    return x


def put(key,payload):
    if not isinstance(payload,bytes):
        payload=json.dumps(payload,separators=(',',':'),allow_nan=False).encode()
    s3.put_object(Bucket=BUCKET,Key=key,Body=payload)
    with s3.get_object(Bucket=BUCKET,Key=key)['Body'] as stream:
        if stream.read()!=payload: raise IOError('Result readback failed')


def publish(job,calibration,public):
    assert job['status']=='ready' and job['results']
    jid=segment(job['job_id'])
    prefix='results/v1/'+jid+'/'
    if calibration:
        if calibration.get('status','ready')!='ready' or not calibration.get('color_range'):
            raise ValueError('Expected completed calibration with a colour range')
        put(prefix+'calibration.json',calibration)
        details=calibration.get('calibration') or calibration
        calibration=dict(job_id=calibration['job_id'],color_range=calibration['color_range'],
                         center_method=details.get('center_method'),correlations=details.get('correlations'))
    refs=[]
    for item in job['results']:
        d,k,r=[segment(item[f]) for f in ('dataset_id','prompt_id','result_revision')]
        rel=f'{d}/{k}/revisions/{r}/'
        base='/api/scoring/results/'+rel
        folder=ROOT/'results'/rel
        manifest=json.loads((folder/'manifest.json').read_text())
        assert manifest['result_revision']==r and manifest['dataset_id']==d
        ref=dict(dataset_id=d,prompt_id=k,result_revision=r,manifest_url=base+'manifest',
                 tile_url_template=base+'tiles/{z}/{x}/{y}.geojson')
        manifest.update(ref)
        if calibration:
            manifest.update(rerank_calibration=calibration,color_range=calibration['color_range'])
        for filename in ('score.npy','zscore.npy','scores.jsonl'):
            f=folder/filename
            if f.exists(): put(prefix+rel+filename,f.read_bytes())
            elif filename!='scores.jsonl': raise FileNotFoundError(f)
        tiles=set()
        for z in manifest['zooms']:
            with (ROOT/'tile_index'/d/f'z{z}.jsonl').open() as lines:
                for line in lines:
                    v=json.loads(line)
                    if v['keep']: tiles.add(str(z)+'/'+str(v['x'])+'/'+str(v['y']))
        if not tiles: raise ValueError('Empty tile index')
        def upload(tile):
            suffix='tiles/'+tile+'.geojson'
            port=int(os.environ.get('SEMANTIC_MAP_LOCAL_PORT','8000'))
            with urlopen(f'http://127.0.0.1:{port}'+base+suffix,timeout=90) as response:
                payload=response.read()
            obj=json.loads(payload)
            assert obj['metadata']['tile']==tile and obj['metadata']['dataset_id']==d
            put(prefix+rel+suffix,payload)
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            list(pool.map(upload,sorted(tiles)))
        put(prefix+rel+'tiles.json',sorted(tiles))
        put(prefix+rel+'manifest',manifest)
        refs.append(ref)
    replay={k:job.get(k) for k in ('job_id','prompt_id','dataset_id','dataset_ids','dataset_group_id',
            'prompt','query_type','reference_pano','created_at','updated_at')}
    replay.update(status='ready',progress=1,message='Loaded an archived result.',cache_status='cache_hit',
                  results=refs,manifest_url=refs[0]['manifest_url'],tile_url_template=refs[0]['tile_url_template'])
    if calibration: replay['rerank_calibration']=calibration
    put(prefix+'complete.json',replay)
    if public:
        # Conditional update prevents concurrent releases from losing one another.
        key='results/published.json'
        try:
            old=s3.get_object(Bucket=BUCKET,Key=key)
            jobs=json.loads(old['Body'].read())
            cond={'IfMatch':old['ETag']}
        except s3.exceptions.NoSuchKey:
            jobs=[]
            cond={'IfNoneMatch':'*'}
        jobs=[replay]+[j for j in jobs if j['job_id']!=jid]
        s3.put_object(Bucket=BUCKET,Key=key,Body=json.dumps(jobs).encode(),**cond)
    print(json.dumps(dict(job_id=jid,public=public,datasets=len(refs))))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('job',type=Path)
    parser.add_argument('--calibration',type=Path)
    parser.add_argument('--publish-public',action='store_true')
    a=parser.parse_args()
    publish(json.loads(a.job.read_text()),json.loads(a.calibration.read_text()) if a.calibration else None,a.publish_public)
