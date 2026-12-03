"""Check deterministic random JPEG ranges against mounted originals, without copying full TARs."""
import json,random,sqlite3,subprocess,time,sys
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,urlopen

origin='https://urbanfabric-r2-shadow.urbanfabric-semantic-map.workers.dev'
root=Path('/mnt/source')
idx=root/'semantic_backend/pano_index_native_q90_20260916'
prefix='/workspace/reruns/pano512_8B_q90_20260915_b200/pano/'
remote='target:semantic-map-app/imagery/q90-v1/tar'
sizes={e['Path']:e['Size'] for e in json.loads(subprocess.check_output(
    ['rclone','lsjson',remote,'-R','--files-only']))}
rng=random.Random(20261203)


def get(url):
    t=time.perf_counter()
    with urlopen(Request(url,headers={'User-Agent':'UrbanFabric-Release-Check/1'}),timeout=30) as r:
        data=r.read()
        return data,round((time.perf_counter()-t)*1000),r.headers.get('X-Map-Cache')


seen=0
for item in json.loads((idx/'report.json').read_text())['shards']:
    path=item['archive']
    rel=path.removeprefix(prefix)
    dataset=rel.split('/')[0]
    city=dataset.split('_512')[0]
    db=sqlite3.connect((idx/(city+'.sqlite')).as_uri()+'?mode=ro&immutable=1',uri=True)
    rows=db.execute('select pano_id,entry_key,offset_data,byte_size,lon,lat,capture_date from panos where tar_id=? order by entry_key',(path,)).fetchall()
    db.close()
    assert len(rows)==item['images']
    sample=rng.sample(rows,2)
    if rel not in sizes and '--partial' in sys.argv: continue
    f=root/path.removeprefix('/workspace/')
    assert sizes[rel]==f.stat().st_size==item['bytes']
    with f.open('rb') as stream:
        for pid,key,start,n,lon,lat,date in sample:
            stream.seek(start)
            expected=stream.read(n)
            assert len(expected)==n and expected.startswith(bytes([255,216]))
            base=f'{origin}/api/datasets/{dataset}/panos/{pid}'
            raw,meta_ms,_=get(base+'?'+urlencode(dict(lon=lon,lat=lat,date=date)))
            meta=json.loads(raw)
            assert meta['byte_size']==n and meta['image_url']==base+'/image?entry_key='+key
            a,first,cache=get(meta['image_url'])
            b,second,hit=get(meta['image_url'])
            assert a==b==expected
            print(json.dumps(dict(city=city,tar=rel,bytes=n,meta_ms=meta_ms,first_ms=first,
                                  repeat_ms=second,first_cache=cache,repeat_cache=hit)),flush=True)
    seen+=1
assert seen>0 and (seen==77 or '--partial' in sys.argv)
