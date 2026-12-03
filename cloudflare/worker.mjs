// Public, read-only Semantic Map API. No arbitrary object paths or private bindings.
const REV = 'catalog500-20261124-v1'
const BASE = 'app/' + REV + '/'
const IMG = 'imagery/q90-v1/'
const cities = ['london','new_york','rome','shanghai']
const json = Response.json.bind(Response)
function fail(status,detail) { throw Object.assign(new Error(detail),{status}) }
async function object(env,key,options) {
  const obj = await env.APP.get(key,options)
  if (!obj) fail(503,'Release asset unavailable')
  return obj
}
// Only immutable, public release data is reused across requests. Never retain streams.
const hot=new Map()
let used=0
async function cached(env,key,binary=false) {
  if (hot.has(key)) {
    const item=hot.get(key)
    hot.delete(key)
    hot.set(key,item)
    return item.value
  }
  const obj=await object(env,key)
  const value=binary?await obj.arrayBuffer():await obj.json()
  const bytes=obj.size*(binary?1:4)
  if (bytes<8e6 && !hot.has(key)) {
    while (used+bytes>24000000 && hot.size) {
      const first=hot.keys().next().value
      used-=hot.get(first).bytes
      hot.delete(first)
    }
    hot.set(key,{value,bytes})
    used+=bytes
  }
  return value
}
function data(env,key) { return cached(env,key) }
function normalize(s) {
  return s.normalize('NFKC').toLowerCase().replace(/[\u200b-\u200f\ufeff]/gu,'')
    .replace(/[\u2010-\u2015]/gu,'-').replace(/["'\x60\u2018-\u201f]/gu,'')
    .replace(/[^\p{L}\p{N}]+/gu,' ').trim()
}
function ref(d,k) {
  const base = '/api/scoring/results/'+d+'/'+k+'/revisions/'+REV
  return {dataset_id:d,prompt_id:k,result_revision:REV,embedding:'new',color_range_scope:'cross_city',
    manifest_url:base+'/manifest',tile_url_template:base+'/tiles/{z}/{x}/{y}.geojson'}
}
async function published(env) {
  const obj=await env.APP.get('results/published.json')
  return obj?obj.json():[]
}
function replay(jobs,q) {
  if (!q||q.force_override) return
  const ref=q.reference_pano
  const match=jobs.find(j=>{
    if ((q.query_type||'text')==='text'&&j.query_type==='pano_reference')
      return normalize(q.prompt||'')===normalize(j.prompt)
    if ((q.query_type||'text')!==j.query_type) return false
    if (j.query_type==='text') return normalize(q.prompt||'')===normalize(j.prompt)
    return ref&&['dataset_id','pano_id','pano_dataset_id','lon','lat','date'].every(k=>
      String(ref[k]??'')===String(j.reference_pano?.[k]??''))
  })
  if (!match) return
  const ids=q.dataset_ids?.length?q.dataset_ids:q.dataset_id?[q.dataset_id]:match.dataset_ids
  if (!Array.isArray(ids)||!ids.length) return
  const results=ids.map(d=>match.results.find(r=>r.dataset_id===d))
  if (results.some(r=>!r)) return
  return {...match,dataset_ids:ids,dataset_id:ids[0],results,manifest_url:results[0].manifest_url,
    tile_url_template:results[0].tile_url_template}
}
async function archived(env,d,k,r,tail) {
  const jobs=await published(env)
  const item=jobs.find(j=>j.results.some(x=>x.dataset_id===d&&x.prompt_id===k&&x.result_revision===r))
  if (!item) fail(404,'Unknown revision')
  const base='results/v1/'+item.job_id+'/'+d+'/'+k+'/revisions/'+r+'/'
  if (tail==='manifest') return json(await data(env,base+tail))
  const m=/^tiles\/(\d+)\/(\d+)\/(\d+)\.geojson$/.exec(tail)
  if (!m) fail(404,'Unknown route')
  const [z,x,y]=m.slice(1).map(Number)
  if (![10,11,12,13].includes(z)||x>=2**z||y>=2**z) fail(400,'Invalid tile')
  const tile=[z,x,y].join('/')
  if (!(await data(env,base+'tiles.json')).includes(tile))
    return json({type:'FeatureCollection',features:[],metadata:{dataset_id:d,prompt_id:k,tile,feature_count:0}})
  return new Response((await object(env,base+tail)).body,{headers:{'content-type':'application/geo+json'}})
}
function job(c,q) {
  if (!q || typeof q.prompt!=='string') fail(422,'A prompt is required')
  const name=normalize(q.prompt)
  const alias=Object.entries(c.aliases).find(([s])=>normalize(s)===name)?.[1]
  const row=c.prompts.find(p=>normalize(p.prompt)===name)||c.prompts.find(p=>p.prompt_id===alias)
  if (!row || q.force_override || (q.query_type && q.query_type!=='text'))
    fail(403,'CPU mode only opens existing prompts; new scoring and reference queries are disabled.')
  const ids=q.dataset_ids?.length?q.dataset_ids:q.dataset_id?[q.dataset_id]:row.dataset_ids
  if (!Array.isArray(ids)||!ids.every(d=>row.dataset_ids.includes(d))) fail(404,'Dataset unavailable')
  const k=row.prompt_id,results=ids.map(d=>ref(d,k)),stamp=new Date().toISOString()
  return {job_id:'cpu-'+crypto.randomUUID().replaceAll('-',''),prompt_id:k,dataset_id:ids[0],dataset_ids:ids,
    dataset_group_id:q.dataset_group_id??null,prompt:row.prompt,query_type:'text',status:'ready',progress:1,
    message:'Loaded saved scores.',created_at:stamp,updated_at:stamp,results,cache_status:'cache_hit',
    manifest_url:results[0].manifest_url,tile_url_template:results[0].tile_url_template,rerank_calibration:c.ranges[k]}
}
async function result(env,url,d,k,revision,tail) {
  if (revision!==REV) return archived(env,d,k,revision,tail)
  if ((url.searchParams.get('embedding')||'new')!=='new') fail(404,'Unknown revision')
  const c=await data(env,BASE+'catalog')
  const row=c.prompts.find(p=>p.prompt_id===k && p.dataset_ids.includes(d))
  if (!row) fail(404,'Unknown result')
  const stats=await data(env,BASE+'stats/'+d)
  const [mean,std,score_min,score_max,zscore_min,zscore_max]=stats.values[k]
  if (tail==='manifest') return json({...ref(d,k),prompt:row.prompt,source_type:'zxy_geojson',
    score_property:'score',zscore_property:'zscore',zooms:[10,11,12,13],model_version:'8B',
    scoring_version:'saved-city-only-4096',density_rule:'base_zoom_area_scaled_v1',density_base_zoom:13,
    stats:{count:stats.count,score_min,score_max,zscore_min,zscore_max},rerank_calibration:c.ranges[k],
    color_range:c.ranges[k]?.color_range})
  const m=/^tiles\/(\d+)\/(\d+)\/(\d+)\.geojson$/.exec(tail)
  if (!m) fail(404,'Unknown route')
  const [z,x,y]=m.slice(1).map(Number)
  if (z<10||z>13||x>=2**z||y>=2**z) fail(400,'Invalid tile coordinates or unsupported zoom')
  const tile=[z,x,y].join('/')
  let features=[]
  if ((await data(env,BASE+'tiles/'+d)).includes(tile)) {
    const [geo,raw]=await Promise.all([data(env,BASE+'geometry/'+d+'/'+tile),cached(env,BASE+'scores/'+d+'/'+k,true)])
    const scores=new Float32Array(raw)
    if (scores.length!==stats.count) fail(503,'Incomplete scores')
    features=geo.map(([i,id,lon,lat,date])=>{
      const score=scores[i],zscore=Math.fround(Math.fround(score-mean)/std)
      return {type:'Feature',geometry:{type:'Point',coordinates:[lon,lat]},
        properties:{id,pano_id:id,score,zscore,prompt_id:k,dataset_id:d,date}}
    })
  }
  return json({type:'FeatureCollection',features,metadata:{prompt_id:k,dataset_id:d,tile,feature_count:features.length}},
    {headers:{'content-type':'application/geo+json'}})
}
function choose(rows,q) {
  const key=q.get('entry_key')
  if (key!==null) rows=rows.filter(r=>r[0]===key)
  if (!rows.length) fail(404,'Panorama not found')
  if (key===null) {
    const dated=rows.filter(r=>String(r[5])===q.get('date'))
    if (dated.length) rows=dated
    if (q.has('lon')!==q.has('lat')) fail(409,'Both coordinates are required')
    if (q.has('lon')) {
      const x=+q.get('lon'),y=+q.get('lat')
      if (!Number.isFinite(x+y)) fail(422,'Invalid coordinates')
      const near=rows.filter(r=>r[3]!=null&&r[4]!=null).map(r=>[Math.hypot(
        (x-r[3])*111320*Math.cos((y+r[4])*Math.PI/360),(y-r[4])*110540),r]).sort((a,b)=>a[0]-b[0])
      if (!near.length||near[0][0]>5) fail(409,'Panorama coordinates do not match')
      if (near.length>1&&near[1][0]-near[0][0]<=.5) fail(409,'Ambiguous panorama')
      return near[0][1]
    }
  }
  if (rows.length!==1) fail(409,'Ambiguous panorama')
  return rows[0]
}
async function pano(env,url,d,id,image) {
  const names=await data(env,IMG+'datasets.json')
  if (!Object.hasOwn(names,d)||!Number.isSafeInteger(+id)) fail(404,'Unknown dataset or panorama')
  const shard=await env.APP.get(IMG+'lookup/'+names[d]+'/'+(+id%512)+'.json')
  if (!shard) fail(404,'Panorama not found')
  const [key,tar,member,,,,offset,length]=choose((await shard.json())[String(+id)]||[],url.searchParams)
  const image_url=url.origin+'/api/datasets/'+d+'/panos/'+id+'/image?entry_key='+encodeURIComponent(key)
  if (!image) return json({pano_id:id,pano_dataset_id:d,status:'ready',image_url,byte_size:length,member_name:member})
  const obj=await object(env,IMG+'tar/'+tar,{range:{offset,length}})
  if (obj.range?.offset!==offset||obj.range?.length!==length) fail(503,'Invalid archive range')
  return new Response(obj.body,{headers:{'content-type':'image/jpeg','content-length':String(length),etag:'"'+key+'"'}})
}
function half(v) {
  const e=(v>>10)&31,m=v&1023
  return (v&32768?-1:1)*(e?(1024+m)*2**(e-25):m*2**-24)
}
async function inspect(env,q) {
  const {city,lon,lat,radius}=q||{}
  if (!cities.includes(city)||!Number.isFinite(lon)||!Number.isFinite(lat)||Math.abs(lon)>180||
      Math.abs(lat)>90||!Number.isInteger(radius)||radius<50||radius>600||
      Object.keys(q).some(k=>!['city','lon','lat','radius'].includes(k))) fail(422,'Invalid circle')
  const a=lat*Math.PI/180,b=1-.00669437999014*Math.sin(a)**2
  const north=Math.PI/180*6378137*(1-.00669437999014)/b**1.5,east=Math.PI/180*6378137*Math.cos(a)/Math.sqrt(b)
  const base=BASE+'area/'+city+'/',keys=await data(env,base+'keys')
  const rows=[]
  const needed=keys.filter(key=>{
    const [x,y]=key.split('_').map(Number)
    return !(x>50*(lon+radius/east)||x+1<50*(lon-radius/east)||y>50*(lat+radius/north)||y+1<50*(lat-radius/north))
  })
  const [labels,rawCorr,blocks]=await Promise.all([data(env,BASE+'area/labels'),cached(env,base+'corr',true),
    Promise.all(needed.map(key=>cached(env,base+key,true)))])
  for (const block of blocks) {
    const v=new DataView(block)
    for (let i=0;i<v.byteLength;i+=1028) {
      if (((v.getFloat64(i,true)-lon)*east)**2+((v.getFloat64(i+8,true)-lat)*north)**2>radius**2) continue
      rows.push([v.getUint32(i+24,true),Math.fround(v.getFloat64(i+16,true)),new Uint16Array(v.buffer,i+28,500)])
      if (rows.length>2500) fail(422,'This circle contains over 2,500 captures. Reduce its radius.')
    }
  }
  const count=rows.length
  if (!count) return json({count,effective_count:0,themes:[],warning:'No captures here. Move or enlarge the circle.'})
  rows.sort((a,b)=>a[0]-b[0])
  const total=Math.fround(rows.reduce((s,r)=>s+r[1],0)),mean=new Float32Array(500),coverage=new Float32Array(500)
  let squares=0
  for (const [,weight,z] of rows) {
    const w=Math.fround(weight/total)
    squares+=w*w
    for (let i=0;i<500;i++) {
      const t=half(z[i])
      mean[i]+=Math.fround(w*t)
      if (t>=1) coverage[i]+=w
    }
  }
  const corr=new Uint8Array(rawCorr)
  const rank=i=>Math.fround(coverage[i]*Math.max(mean[i],0)),chosen=[]
  for (const i of Array.from(mean.keys()).sort((a,b)=>rank(b)-rank(a))) {
    if (!rank(i)||chosen.length===6) break
    if (chosen.every(j=>!corr[i*500+j]&&labels[i][1]!==labels[j][1])) chosen.push(i)
  }
  const themes=chosen.map(i=>({label:labels[i][1],prompt:labels[i][0],coverage:coverage[i],z:mean[i]}))
  const warning=count<3?'Too few captures to match. Move or enlarge the circle.':
    !themes.some(t=>t.coverage>=.35)?'No leading feature covers 35% of the area. Try a smaller circle or move its center.':
    radius>300?'This circle spans several blocks. Reduce the radius to isolate a landmark.':''
  return json({count,effective_count:Math.round(10/squares)/10,themes,warning})
}

async function circle(req,env,q,ctx) {
  // Cache only successful, deterministic responses. Include every submitted field
  // so an invalid request cannot hit a valid response with the same coordinates.
  const body=JSON.stringify(q)
  if (!ctx||body.length>256) return inspect(env,q)
  const key=new Request(new URL('/_circle/'+REV+'/'+encodeURIComponent(body),req.url))
  const cache=caches.default
  const hit=await cache.match(key)
  if (hit) {
    const response=new Response(hit.body,hit)
    response.headers.set('X-Map-Cache','HIT')
    return response
  }
  const result=await inspect(env,q)
  if (result.ok) {
    result.headers.set('Cache-Control','public,max-age=0,s-maxage=3600')
    ctx.waitUntil(cache.put(key,result.clone()))
    result.headers.set('X-Map-Cache','MISS')
  }
  return result
}

async function route(req,env,u,ctx) {
  const p=u.pathname
  if (req.method==='POST') {
    if ((+req.headers.get('content-length')||0)>65536) fail(413,'Payload too large')
    const text=await req.text()
    if (text.length>65536) fail(413,'Payload too large')
    let q
    try { q=JSON.parse(text) } catch { fail(422,'Invalid JSON') }
    if (p==='/api/region-atlas/precheck') return circle(req,env,q,ctx)
    const c=await data(env,BASE+'catalog')
    let history
    const open=async v=>{
      if (v?.query_type==='pano_reference') {
        const saved=replay(await (history??=published(env)),v)
        if (saved) return saved
        fail(403,'This reference has no published result.')
      }
      try { return job(c,v) }
      catch(e) {
        if (e.status!==403) throw e
        const saved=replay(await (history??=published(env)),v)
        if (!saved) throw e
        return saved
      }
    }
    if (p==='/api/scoring/jobs') return json(await open(q))
    if (p==='/api/scoring/jobs/batch') {
      if (!Array.isArray(q?.queries)||q.queries.length>500) fail(422,'Invalid batch')
      return json({request_id:'cpu-saved',received_at:new Date().toISOString(),queries:await Promise.all(q.queries.map(async (v,index)=>{
        try { return {index,status:'accepted',job:await open(v)} }
        catch(e) { if (!e.status) throw e; return {index,status:'rejected',error:e.message} }
      }))})
    }
    if (p==='/api/scoring/comparison') fail(404,'Embedding comparison unavailable for this release')
    fail(404,'Unknown route')
  }
  if (req.method!=='GET'&&req.method!=='HEAD') fail(405,'Method not allowed')
  if (p==='/health') {
    const ready=!!await env.APP.head(BASE+'verified')
    return json({ok:!!await env.APP.head(BASE+'complete'),ready,stage:ready?'ready':'shadow'})
  }
  if (['/api/ready','/api/health','/api/capabilities','/api/scoring/prompts'].includes(p)) {
    const c=await data(env,BASE+'catalog')
    if (p.endsWith('/prompts')) {
      const q=(u.searchParams.get('q')||'').toLowerCase()
      if (q.length>500) fail(422,'Query too long')
      const prompts=c.prompts.filter(x=>x.prompt.toLowerCase().includes(q))
      if (u.searchParams.get('include_published')==='1') {
        const seen=new Set(c.prompts.map(x=>normalize(x.prompt)))
        for (const j of await published(env)) {
          if (!j.prompt||seen.has(normalize(j.prompt))||!j.prompt.toLowerCase().includes(q)) continue
          seen.add(normalize(j.prompt))
          prompts.push({prompt:j.prompt,prompt_id:j.prompt_id,dataset_ids:j.dataset_ids})
        }
      }
      return json({prompts})
    }
    if (p.endsWith('/capabilities')) return json(c.capabilities)
    const ready=!!await env.APP.head(BASE+'verified')
    const verification='https://rjkia0dgxlwugo-8000.proxy.runpod.net'
    return json({...c.health,ready,stage:ready?'ready':'shadow',
      verification_url:verification+'/api/verification',ai_verification_url:verification+'/api/ai-verification'})
  }
  let m=/^\/api\/datasets\/([\w-]+)\/panos\/(\d+)(\/image)?$/.exec(p)
  if (m) return pano(env,u,...m.slice(1))
  m=/^\/api\/scoring\/results\/([\w-]+)\/([\w-]+)\/revisions\/([\w-]+)\/(.+)$/.exec(p)
  if (m) return result(env,u,...m.slice(1))
  m=/^\/api\/region-atlas\/(index|(?:query|city|panoramas)\/[a-z0-9_]{1,64})$/.exec(p)
  if (m) {
    const index=m[1]==='index'
    const obj=await env.APP.get(BASE+'atlas/'+m[1]+(index?'.json':'.bin'))
    if (!obj) fail(404,'Atlas file unavailable')
    return new Response(obj.body,{headers:{etag:obj.httpEtag,'content-type':index?'application/json':'application/octet-stream'}})
  }
  fail(404,'Unknown route')
}

export default {
  async fetch(req,env,ctx) {
    const u=new URL(req.url)
    const cors={'access-control-allow-origin':'*','access-control-allow-methods':'GET, HEAD, POST, OPTIONS',
      'access-control-allow-headers':'Content-Type, Authorization, If-None-Match',
      'access-control-expose-headers':'ETag, X-Map-Cache'}
    if (req.method==='OPTIONS') return new Response(null,{status:204,headers:cors})
    try {
      const cacheable=req.method==='GET'&&/^\/api\/(datasets\/|region-atlas\/|scoring\/results\/)/.test(u.pathname)
      const catalogue=u.pathname==='/api/scoring/prompts'&&!u.search
      const cache=cacheable||(req.method==='GET'&&catalogue)?caches.default:null
      const cacheKey=new Request(u.href)
      let res=cache?await cache.match(cacheKey):null
      const hit=!!res
      if (!res) {
        res=await route(req,env,u,ctx)
        if (cache&&res.ok) {
          res.headers.set('Cache-Control','public,max-age=300,s-maxage=86400')
          ctx.waitUntil(cache.put(cacheKey,res.clone()))
        }
      }
      const h=new Headers(res.headers)
      for (const [k,v] of Object.entries(cors)) h.set(k,v)
      if (!h.has('X-Map-Cache')) h.set('X-Map-Cache',hit?'HIT':cache?'MISS':'BYPASS')
      const tag=h.get('etag')
      if (tag&&(req.headers.get('if-none-match')||'').split(',').some(x=>x.trim().replace(/^W\//,'')===tag))
        return new Response(null,{status:304,headers:h})
      return new Response(req.method==='HEAD'?null:res.body,{status:res.status,headers:h})
    } catch(e) {
      return json({detail:e.status?e.message:'Release request failed'},{status:e.status||503,headers:cors})
    }
  }
}
