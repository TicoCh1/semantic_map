"""Run with the original UrbanFabric directory as argument. Export only coordinates and QGIS colour classes."""
from pathlib import Path
import gzip, json, sqlite3, sys, zipfile
import xml.etree.ElementTree as ET
import numpy as np

root = Path(sys.argv[1]).resolve()
out = Path(__file__).resolve().parents[1] / 'public/fpts'
out.mkdir(parents=True, exist_ok=True)
catalog = {}

def project(city, folder, file, maps):
    base = root / folder / 'qgis'
    with zipfile.ZipFile(base / file) as z:
        xml = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith('.qgs'))))
    layers = xml.findall('./projectlayers/maplayer')
    for slug, title, camera, names in maps:
        channels, classes = [], []
        for index, name in enumerate(names):
            layer = next(l for l in layers if l.findtext('layername') == name and (city != 'Shanghai' or slug != 'activity' or ['social_interaction','many_people_gathering','moving_through_the_space'][index] in l.find('renderer-v2').get('attr','')))
            path, table, *filters = layer.findtext('datasource').split('|')
            where = ' WHERE ' + filters[0].removeprefix('subset=') if filters else ''
            style = layer.find('renderer-v2')
            field = style.get('attr')
            # The published facade plate specifies generic brick. Use that score
            # with the red ramp from the later brown-brick QGIS experiment.
            if slug == 'facades' and index == 0:
                path, table = '../MATERIAL_london/materials.gpkg', 'layername=materials'
                field = 'zscore_the_scene_contains_brick_facade'
            with sqlite3.connect((base/path).resolve().as_uri()+'?mode=ro', uri=True) as db:
                rows = np.array(db.execute(f'SELECT ID,LON,LAT,"{field}" FROM [{table.split("=")[1]}]{where} ORDER BY ID').fetchall(), dtype=float)
            if not index:
                points = rows[:,:3].copy()
            else:
                np.testing.assert_allclose(points, rows[:,:3], rtol=0, atol=0.00001)
            assert np.isfinite(rows).all()
            colors, limits = [], []
            for item in style.findall('./ranges/range'):
                symbol = style.find('./symbols/symbol[@name="'+item.get('symbol')+'"]')
                colors.append(list(map(int,symbol.find('.//Option[@name="color"]').get('value').split(',')[:3])))
                limits.append(round(float(item.get('upper')), 4))
            classes.append(np.searchsorted(limits[:-1], rows[:,3]))
            channels.append(dict(prompt=field.removeprefix('zscore_').replace('_',' '), colors=colors, limits=limits[:-1]))
        key = city.lower()+'-'+slug
        # Little-endian microdegrees followed by one byte per channel.
        xy = np.rint(points[:,1:]*1e6).astype('<i4').view('u1')
        payload = np.column_stack([xy,*classes]).astype('u1').tobytes()
        (out/(key+'.bin')).write_bytes(gzip.compress(payload, compresslevel=6, mtime=0))
        catalog[key] = dict(city=city,title=title,camera=camera,count=len(points),channels=channels,filter=where.replace(' WHERE ','').replace('"',''))
        print(key,len(points),flush=True)

project('London','london test','londontest.qgz',[
 ('brick','Brick façades',[-.096,51.51,14],['METAL']),
 ('activity','Human activity',[-.12,51.51,11],['R_contains_social_interaction','G_many_people_gathering','B_moving_through_the_space']),
 ('character','Urban character',[-.12,51.51,11],['PUNK_facade_perception_filtered_0414','WEALTHY_facade_perception_filtered_0414 copy','GLOBALISED_facade_perception_filtered_0414 copy copy']),
 ('facades','Façade materials',[-.12,51.51,11],['BRICK_facade_filtered_0413','STONE_facade_filtered_0413','GLASS_facade_filtered_0413'])])
project('Shanghai','shanghai','shanghai.qgz',[
 ('activity','Human activity',[121.48,31.23,12],['perception_filtered_0423_1 copy copy','perception_filtered_0423_1 copy','perception_filtered_0423_1 copy']),
 ('shikumen','Shikumen lane similarity',[121.48232,31.22365,13],['SHIKUMEN'])])
(out.parents[1]/'src/fpts.json').write_text(json.dumps(catalog,indent=2)+'\n',encoding='utf8')

