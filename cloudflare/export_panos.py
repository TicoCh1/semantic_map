"""Build immutable lookup shards from the prepared native Q90 indexes."""
import json
import sqlite3
from pathlib import Path
from collections import defaultdict

root = Path('/mnt/source')
out = Path('/tmp/export/imagery/q90-v1')
index = root / 'semantic_backend/pano_index_native_q90_20260916'
manifest = json.loads((root / 'semantic_backend/cpu_preparation_20260916/pano_manifest.json').read_text())
names = {k: v['namespace'] for k, v in manifest['datasets'].items()}
archives = {x['archive']: x['bytes'] for x in json.loads((index / 'report.json').read_text())['shards']}
prefix = '/workspace/reruns/pano512_8B_q90_20260915_b200/pano/'
counts = {}
for city in sorted(set(names.values())):
    target = out / 'lookup' / city
    target.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect((index / (city + '.sqlite')).as_uri() + '?mode=ro&immutable=1', uri=True)
    shards = defaultdict(dict)
    count = 0
    for key, pid, tar, member, lon, lat, date, start, size, source in db.execute(
        'select entry_key,pano_id,tar_id,member_name,lon,lat,capture_date,offset_data,byte_size,source_tar '
        'from panos join provenance using(entry_key) order by pano_id,entry_key'
    ):
        assert tar.startswith(prefix) and start >= 0 and size > 0 and start + size <= archives[tar]
        shards[int(pid) % 512].setdefault(str(pid), []).append(
            [key, tar[len(prefix):], member, lon, lat, date, start, size, source])
        count += 1
    assert count == db.execute('select count(*) from panos').fetchone()[0]
    db.close()
    for part, rows in shards.items():
        (target / f'{part}.json').write_text(json.dumps(rows, separators=(',', ':'), allow_nan=False))
    counts[city] = count
    print(city, count, flush=True)
assert sum(counts[c] for c in ('london','new_york','rome','shanghai')) == 601028
(out / 'datasets.json').write_text(json.dumps(names))
(out / 'inventory.json').write_text(json.dumps(dict(counts=counts, archives=archives)))
