"""Compare public CPU contracts without changing routing."""
import argparse, json, math, time
from urllib.parse import urlsplit
import requests

OLD='https://rjkia0dgxlwugo-8000.proxy.runpod.net'
NEW='https://urbanfabric-r2-shadow.urbanfabric-semantic-map.workers.dev'
sessions=[requests.Session(),requests.Session()]
failures=[]


def equal(a,b):
    if isinstance(a,float) and isinstance(b,(float,int)):
        return math.isclose(a,b,rel_tol=2e-5,abs_tol=2e-6)
    if isinstance(a,dict) and isinstance(b,dict):
        return a.keys()==b.keys() and all(equal(a[k],b[k]) for k in a)
    if isinstance(a,list) and isinstance(b,list):
        return len(a)==len(b) and all(equal(x,y) for x,y in zip(a,b))
    return a==b


def pair(path,body=None,binary=False):
    values=[]
    times=[]
    for s,origin in zip(sessions,[OLD,NEW]):
        t=time.perf_counter()
        r=s.request('POST' if body else 'GET',origin+path,json=body,timeout=30)
        times.append(round((time.perf_counter()-t)*1000))
        if not r.ok:
            print('HTTP',r.status_code,path,r.text[:80],flush=True)
            failures.append(path)
            return None
        v=r.content if binary else r.json()
        if isinstance(v,dict) and 'image_url' in v:
            v['image_url']=v['image_url'].removeprefix(origin)
        if path.endswith('/batch'):
            v.pop('received_at',None)
            for item in v['queries']:
                for key in ['created_at','updated_at','job_id','message']:
                    item.get('job',{}).pop(key,None)
        values.append(v)
    ok=equal(*values)
    print('PASS' if ok else 'DIFF',path,*times,r.headers.get('X-Map-Cache'),len(r.content),flush=True)
    if not ok:
        failures.append(path)
        if not binary: print(str(values[0])[:260],str(values[1])[:260])
    return values[0]


def run(images):
    prompts=pair('/api/scoring/prompts')
    pair('/api/capabilities')
    pair('/api/scoring/jobs/batch',{'queries':[{'prompt':prompts['prompts'][0]['prompt']}]})
    pair('/api/region-atlas/index')
    pair('/api/region-atlas/query/st_pauls',binary=True)
    for city,tile,x,y in [('london','4092/2724',-.098,51.513),('new_york','2409/3079',-73.985,40.748),
                          ('rome','4377/3042',12.49,41.89),('shanghai','6857/3344',121.47,31.23)]:
        d=city+'_512_8_45_8B'
        base='/api/scoring/results/'+d+'/saved-5/revisions/catalog500-20261124-v1'
        pair(base+'/manifest')
        pair('/api/region-atlas/precheck',dict(city=city,lon=x,lat=y,radius=150))
        pair('/api/region-atlas/city/'+city,binary=True)
        v=pair(base+'/tiles/13/'+tile+'.geojson')
        if images and v:
            f=v['features'][0]
            x,y=f['geometry']['coordinates']
            a=f['properties']
            m=pair('/api/datasets/'+d+'/panos/'+a['id']+f'?lon={x}&lat={y}&date='+str(a['date']))
            if m: pair(m['image_url'],binary=True)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--images',action='store_true')
    run(p.parse_args().images)
    if failures: raise SystemExit(str(failures))
