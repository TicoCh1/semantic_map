"""Commit an exact boundary revision privately. Public replay is opt-in per request."""
import json
import re
from pathlib import Path
from publish_result import put

def archive(query, folder, *, release=False):
    key = query['id']
    if not re.fullmatch(r'live_[0-9a-f]{32}', key):
        raise ValueError('Invalid boundary identifier')
    scores = (Path(folder) / (key + '.bin')).read_bytes()
    if len(scores) != 111115 * 6 or set(query['targets']) != {'london','rome','new_york','shanghai'}:
        raise ValueError('Incomplete four-city atlas')
    meta = dict(version='atlas150-geocheck-v3', query=query)
    private = 'private-results/v1/boundaries/' + key + '/'
    put(private + 'scores.bin', scores)
    put(private + 'complete.json', meta)
    if release:
        public = 'app/catalog500-20261124-v1/atlas/query/' + key
        put(public + '.bin', scores)
        put(public + '_meta.bin', meta)
