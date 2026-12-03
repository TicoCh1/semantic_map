"""Build portable INT4 shards and measure paired-view error on real panoramas."""
from pathlib import Path
import json, subprocess, tempfile
import numpy as np
from search_index import quantize

root=Path('/mnt/source/reruns/pano512_8B_curated_saber128_b0_lines_20261124/embedding')
paths=sorted(root.glob('*/views_emb_shard_[0-9][0-9][0-9][0-9][0-9].npy'))
rng=np.random.default_rng(20261203)
queries=[]
samples=[]
for city in sorted({p.parent for p in paths}):
    files=[p for p in paths if p.parent==city]
    for f in rng.choice(files,3,replace=False):
        a=np.load(f,mmap_mode='r')
        i=int(rng.integers(len(a)))
        q=a[i].astype('f4')
        queries.append(q/np.maximum(np.linalg.norm(q,axis=1,keepdims=True),1e-12))
        samples.append([str(f.relative_to(root)),i])
q=np.stack(queries)
exact=[]
approx=[]
manifest=[]
for f in paths:
    rel=str(f.relative_to(root))
    a=np.load(f,mmap_mode='r')
    assert a.dtype==np.dtype('<f2') and a.shape[1:]==(8,4096)
    n=len(a)
    dest='target:semantic-map-app/gpu/v1/int4/'+rel+'/'
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        codes=np.lib.format.open_memmap(Path(tmp)/'codes.npy','w+','u1',(n,8,2048))
        scales=np.lib.format.open_memmap(Path(tmp)/'scales.npy','w+','f2',(n,8,32))
        for i in range(0,n,128):
            x=a[i:i+128].astype('f4')
            c,s=quantize(x)
            codes[i:i+len(x)]=c
            scales[i:i+len(x)]=s
            nib=np.stack([c&15,c>>4],axis=-1).reshape(-1,8,32,128)
            y=(((nib.astype('i1')^8)-8)*s.astype('f4')[...,None]).reshape(x.shape)
            for target,views in [(exact,x),(approx,y)]:
                target.append(sum(views[:,j]@q[:,j].T for j in range(8))/8)
        codes.flush()
        scales.flush()
        del codes,scales
        subprocess.run(['rclone','copy',tmp,dest,'--immutable','--transfers','2'],check=True)
    manifest.append(dict(path=rel,rows=n,offset=int(a.offset),row_bytes=65536))
    print(len(manifest),rel,flush=True)
x,y=map(np.concatenate,(exact,approx))
assert x.shape==(601028,12)
def z(v):
    return (v-v.mean(0,dtype='f8'))/v.std(0,dtype='f8')
def ranks(v):
    return np.argsort(np.argsort(-v,axis=0,kind='stable'),axis=0)
rx,ry=ranks(x),ranks(y)
diff=np.abs(z(x)-z(y))
metrics=dict(samples=samples,rows=len(x),score_mae=np.abs(x-y).mean(0).tolist(),
    z_mae=diff.mean(0).tolist(),z_p95=np.quantile(diff,.95,axis=0).tolist(),
    spearman=[float(np.corrcoef(a,b)[0,1]) for a,b in zip(rx.T,ry.T)],
    overlap={str(k):(((rx<k)&(ry<k)).sum(0)/k).tolist() for k in (10,100,1000)})
for name,obj in [('index',manifest),('accuracy',metrics)]:
    f=Path('/tmp/'+name+'.json')
    f.write_text(json.dumps(obj,allow_nan=False))
    subprocess.run(['rclone','copyto',str(f),'target:semantic-map-app/gpu/v1/'+f.name,'--immutable'],check=True)
