"""Select and verify the atlas GPU dependencies from the private volume inventory."""
import boto3,collections,concurrent.futures,gzip,hashlib,json,os,re,shutil,sys,tarfile,tempfile,time
from pathlib import Path
s=boto3.client('s3',endpoint_url=os.environ['R2_ENDPOINT'],region_name='auto')
bucket='urbanfabric-private-archive'
base=Path('/workspace')
prefix='experiments/spatial_semantic_matching_20261127/'
inventory=Path('/tmp/uf/area.jsonl')
inventory.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
if not inventory.exists():
    with inventory.with_suffix('.tmp').open('w') as out:
        for vol in ['ozp1koqay0','1jvma8bvsv']:
            obj=s.get_object(Bucket=bucket,Key='supplement-v2/'+vol+'/audit1/files.jsonl.gz')
            with gzip.GzipFile(fileobj=obj['Body']) as f:
                for l in f:
                    if b'spatial_semantic_matching_20261127/' not in l:continue
                    r=json.loads(l)
                    if prefix in r['path']:print(json.dumps(r),file=out)
    inventory.with_suffix('.tmp').replace(inventory)
rows=[json.loads(l) for l in inventory.open()]
if '--inventory' in sys.argv:
    c=collections.Counter()
    for r in rows:c['/'.join(r['path'].split(prefix)[1].split('/')[:2])]+=r['size']
    print(c.most_common(40));sys.exit()
pattern=re.compile(
    r'^(?:(?:phase2_deep_dive|atlas_150m_release/build|ablation_semantic_whiten|ablation_shanghai_noise)/[^/]+\.py'
    r'|[^/]+\.py|phase2_deep_dive/cache/[^/]+_(?:white|full)\.npy'
    r'|atlas_150m_release/(?:index\.json|build/[^/]+_rep\.npy|city/[^/]+\.bin|precheck/(?:catalog\.json|[^/]+/catalog_z\.npy))'
    r'|[^/]+/queries\.json|(?:london|rome|new_york|ablation_shanghai_noise/shanghai)/(?:xy|vxy|ll|vll|raw|vox|area|inv|raw_pc|vox_pc)\.npy)$'
)
if not __debug__:raise RuntimeError('Run without Python optimization so all verification checks execute')
groups=collections.defaultdict(list)
for r in rows:
    suffix=r['path'].split(prefix)[1]
    if pattern.search(suffix):groups[(r['bucket'],r['object'])].append((r,base/prefix/suffix))
if not groups:raise RuntimeError('No matching archive entries')
print('selected',len(groups),sum(r['size'] for g in groups.values() for r,_ in g),flush=True)
def restore(item):
    (b,k),g=item
    with tempfile.TemporaryDirectory(dir=base) as t:
        src=Path(t)/'obj';s.download_file(b,k,str(src))
        with tarfile.open(src) if g[0][0]['member'] else __import__('contextlib').nullcontext() as tar:
            for r,p in g:
                assert p.resolve().is_relative_to(base/prefix)
                p.parent.mkdir(parents=True,exist_ok=True)
                h=hashlib.blake2b(digest_size=32)
                tmp=Path(t)/'out'
                with (tar.extractfile(r['member']) if tar else src.open('rb')) as f,tmp.open('wb') as out:
                    while chunk:=f.read(4194304):h.update(chunk);out.write(chunk)
                assert h.hexdigest()==r['digest'] and tmp.stat().st_size==r['size']
                if p.exists():
                    with p.open('rb') as f:assert hashlib.file_digest(f,lambda:hashlib.blake2b(digest_size=32)).hexdigest()==r['digest']
                else:tmp.replace(p)
                with open('/tmp/uf/restored.jsonl','a') as log:print(json.dumps([str(p),r['size'],r['digest']]),file=log)
base.mkdir(parents=True,exist_ok=True)
with concurrent.futures.ThreadPoolExecutor(6) as pool:list(pool.map(restore,groups.items()))
print('verified',time.time())
