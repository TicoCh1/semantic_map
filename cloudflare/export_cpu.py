"""Export the verified four-city generation to an isolated staging directory."""
import ast, json, re, shutil, urllib.request
from collections import defaultdict
from pathlib import Path
import numpy as np

ROOT = Path('/mnt/source')
BACK = ROOT / 'semantic_backend'
RUN = BACK / 'city-releases/curated-saber128-b0-lines-20261124'
REV = 'catalog500-20261124-v1'
GEN = RUN / 'catalog-generations' / REV
ATLAS = ROOT / 'experiments/spatial_semantic_matching_20261127/atlas_150m_release'
OUT = Path('/tmp/cpu')
ORIGIN = 'https://rjkia0dgxlwugo-8000.proxy.runpod.net/api/'


def read(p):
    return json.loads(p.read_text())


def write(key, data):
    f = OUT / key
    f.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        f.write_bytes(data)
    else:
        f.write_text(json.dumps(data, separators=(',', ':'), allow_nan=False))


def live(path):
    import subprocess
    return json.loads(subprocess.check_output(['curl','-fsS','--max-time','25',ORIGIN + path]))


def export_city(city, dataset, prompts):
    folder = city + '_embedding_comparison_20260917'
    refs = np.load(BACK / 'experiments' / folder / 'alignment.npz')['refs']
    matrix = np.load(GEN / folder / 'score_new4096.npy', mmap_mode='r')
    assert matrix.shape == (len(refs), 500)
    assert [x['query_id'] for x in read(GEN / folder / 'prompts.json')] == [p['prompt_id'] for p in prompts]
    # Transpose once. Avoid 500 strided reads over the network filesystem.
    scores = np.ascontiguousarray(matrix.T, dtype='<f4')
    assert np.isfinite(scores).all()
    stats = {}
    for p, col in zip(prompts, scores):
        key = p['prompt_id']
        mean = np.float32(col.mean(dtype=np.float64))
        std = np.float32(col.std(dtype=np.float64)) + np.float32(1e-12)
        z = (col - mean) / std
        stats[key] = [float(v) for v in (mean, std, col.min(), col.max(), z.min(), z.max())]
        write(f'scores/{dataset}/{key}', col.tobytes())
    write(f'stats/{dataset}', dict(count=len(refs), values=stats))
    del scores
    keys = []
    for zoom in range(10, 14):
        tiles = defaultdict(list)
        path = RUN / 'live-cache/cpu_cache/tile_index' / dataset / f'z{zoom}.jsonl'
        with path.open() as lines:
            for line in lines:
                v = json.loads(line)
                if not v['keep']:
                    continue
                i = v['row_index']
                pid, lon, lat, date = refs[i,:4]
                assert str(int(pid)) == str(v['pano_id'])
                tiles[f"{zoom}/{v['x']}/{v['y']}"].append([i,str(int(pid)),lon,lat,int(date)])
        for key, rows in tiles.items():
            write(f'geometry/{dataset}/{key}', rows)
            keys.append(key)
    write(f'tiles/{dataset}', keys)
    print(city, len(refs), len(keys), flush=True)


def export_precheck(city):
    folder = ATLAS / 'precheck' / city
    pos, z, corr = [np.load(folder / (name + '.npy'), mmap_mode='r')
                    for name in ('positions','catalog_z','catalog_corr')]
    assert z.shape == (len(pos),500) and corr.shape == (500,500)
    write(f'area/{city}/corr', (corr >= .75).astype('u1').tobytes())
    groups = defaultdict(list)
    for i, (lon,lat,_,_) in enumerate(pos):
        groups[f'{int(np.floor(lon*50))}_{int(np.floor(lat*50))}'].append(i)
    # Fixed records retain float64 positions, original sorting and float16 scores.
    dt = np.dtype([('xyz','<f8',3),('order','<u4'),('z','<f2',500)])
    assert dt.itemsize == 1028 and z.dtype == np.dtype('<f2')
    for key, ii in groups.items():
        block = np.empty(len(ii), dtype=dt)
        block['xyz'] = pos[ii,:3]
        block['order'] = ii
        block['z'] = z[pos[ii,3].astype(int)]
        write(f'area/{city}/{key}', block.tobytes())
    write(f'area/{city}/keys', list(groups))


def main():
    health, cap, prompts = [live(p) for p in ('health','capabilities','scoring/prompts')]
    rows = prompts['prompts']
    assert health['mode']=='cpu' and len(rows)==500
    ranges = read(GEN / 'cross_city_calibration_index.json')['by_prompt']
    audit = read(GEN / 'color_display_audit.json')
    assert audit['generation']==REV and audit['evaluated_ranges']==len(ranges)
    old = read(BACK / 'experiments/london_embedding_comparison_20260917/prompts.json')
    aliases = {old[int(p['prompt_id'][6:])]['prompt']:p['prompt_id'] for p in rows if p['prompt_id'].startswith('saved-')}
    write('catalog',dict(health=health,capabilities=cap,prompts=rows,aliases=aliases,
                         ranges={k:v for k,v in ranges.items() if k not in audit['withheld']}))
    tree = ast.parse(Path('/tmp/region_inspect_api.py').read_text())
    constants = {n.targets[0].id:ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)
                 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in ('THEMES','GROUP_LABELS')}
    labels = []
    for entry in read(ATLAS / 'precheck/catalog.json'):
        prompt = entry['prompt']
        label = next((name for pattern,name in constants['THEMES'] if re.search(pattern,prompt,re.I)),
                     constants['GROUP_LABELS'][entry['group']])
        labels.append([prompt,label])
    write('area/labels', labels)
    write('atlas/index.json', (ATLAS / 'index.json').read_bytes())
    for group in ('query','city','panoramas'):
        for f in (ATLAS / group).glob('*.bin'):
            write('atlas/'+group+'/'+f.name, f.read_bytes())
    for dataset in health['default_dataset_ids']:
        city = dataset.split('_512')[0]
        export_city(city,dataset,rows)
        export_precheck(city)
    write('complete',dict(revision=REV, count=len(rows)))


if __name__ == '__main__':
    main()
