import { basemapById, basemapStyle } from './state/basemaps';
import { useEffect, useRef, useState } from "react";
import * as ml from "maplibre-gl";
import catalog from "./fpts.json";
import "./fpts.css";

export const plate = new URLSearchParams(location.search).get("fpts") ?? "";
export const preset = Object.prototype.hasOwnProperty.call(catalog, plate)
  ? catalog[plate as keyof typeof catalog] : undefined;

export function PublishedMap() {
  const { city, title, camera, channels, count, filter } = preset!;
  const host = useRef<HTMLDivElement>(null);
  const [mask, setMask] = useState(7);
  const enabled = useRef(mask);
  const redraw = useRef(() => {});
  const [status, setStatus] = useState("Loading published scores…");
  const [sample, setSample] = useState<string[]>([]);
  useEffect(() => { enabled.current = mask; redraw.current(); }, [mask]);
  useEffect(() => {
    document.title = title + " · " + city + " | Semantic Map";
    const abort = new AbortController();
    const map = new ml.Map({
      container: host.current!, center: [camera[0],camera[1]], zoom: camera[2],
      minZoom: 9, maxZoom: 18, maxPitch: 0, dragRotate: false, touchPitch: false,
      keyboard: false, renderWorldCopies: false,
      style: basemapStyle(basemapById("openfreemap_dark"))
    });
    map.touchZoomRotate.disableRotation();
    map.getCanvas().style.opacity = "0.55";
    map.addControl(new ml.NavigationControl({showCompass:false}));
    const canvas = document.createElement("canvas");
    canvas.className = "published-points";
    map.getCanvasContainer().append(canvas);
    const ctx = canvas.getContext("2d")!;
    async function load() {
      const res = await fetch("./fpts/"+plate+".bin",{signal:abort.signal});
      if (!res.ok || !res.body) throw Error("Missing scores");
      const data = new DataView(await new Response(res.body.pipeThrough(new DecompressionStream("gzip"))).arrayBuffer());
      if (abort.signal.aborted) return;
      const stride = 8 + channels.length;
      if (data.byteLength !== count*stride) throw Error("Incomplete scores");
      const x = new Float64Array(count), y = new Float64Array(count);
      const groups = new Map<number,number[]>();
      for (let i=0;i<count;i++) {
        const offset = i*stride;
        const p = ml.MercatorCoordinate.fromLngLat([data.getInt32(offset,true)/1e6,data.getInt32(offset+4,true)/1e6]);
        x[i]=p.x; y[i]=p.y;
        let rgb=0;
        for (let j=0;j<channels.length;j++) {
          const [r,g,b]=channels[j].colors[data.getUint8(offset+8+j)];
          rgb |= (r<<16)|(g<<8)|b;
        }
        if (!groups.has(rgb)) groups.set(rgb,[]);
        groups.get(rgb)!.push(i);
      }
      function draw() {
        const w=map.getContainer().clientWidth,h=map.getContainer().clientHeight;
        const ratio=Math.min(devicePixelRatio,2);
        if(canvas.width!==Math.round(w*ratio)) canvas.width=Math.round(w*ratio);
        if(canvas.height!==Math.round(h*ratio)) canvas.height=Math.round(h*ratio);
        ctx.setTransform(ratio,0,0,ratio,0,0);
        ctx.clearRect(0,0,w,h);
        ctx.globalCompositeOperation="lighten";
        const center=ml.MercatorCoordinate.fromLngLat(map.getCenter());
        const scale=512*2**map.getZoom(), size=Math.max(1.35,Math.min(10,scale/1150000));
        const m=enabled.current;
        const bits=channels.length===1 ? (m&1 ? 0xffffff : 0) :
          ((m&1?0xff0000:0)|(m&2?0xff00:0)|(m&4?255:0));
        for(const [color,ids] of groups) {
          if(!(color&bits)) continue;
          ctx.fillStyle="#"+(color&bits).toString(16).padStart(6,"0");
          for(const i of ids) {
            const a=(x[i]-center.x)*scale+w/2,b=(y[i]-center.y)*scale+h/2;
            if(a>=-size && b>=-size && a<w+size && b<h+size) ctx.fillRect(a-size/2,b-size/2,size,size);
          }
        }
      }
      redraw.current=draw;
      map.on("move",draw);
      map.on("resize",draw);
      map.on("click",event=>{
        const p=ml.MercatorCoordinate.fromLngLat(event.lngLat);
        let best=(14/(512*2**map.getZoom()))**2, id=-1;
        for(let i=0;i<count;i++){
          const d=(x[i]-p.x)**2+(y[i]-p.y)**2;
          if(d<best){best=d;id=i;}
        }
        setSample(id<0?[]:channels.map(({limits},j)=>{
          const k=data.getUint8(id*stride+8+j);
          return k===0?"z ≤ "+limits[0]:k===limits.length?"z > "+limits[k-1]:limits[k-1]+" < z ≤ "+limits[k];
        }));
      });
      draw();
      setStatus(count.toLocaleString("en-GB")+" samples · Select a point for its z-score range");
    }
    load().catch(()=>{if(!abort.signal.aborted)setStatus("Could not load published scores. Reload to retry.");});
    return ()=>{abort.abort();redraw.current=()=>{};map.remove();};
  },[camera,channels,city,count,title]);
  return <main className="published">
    <div ref={host} className="published-map"/>
    <section aria-label="Published layers">
      <a href="./">Semantic Map ↗</a>
      <h1>{city} · {title}</h1>
      {plate==="shanghai-shikumen" && <img src="./fpts/reference.webp" alt="Reference panorama of a Shikumen lane"/>}
      {channels.map(({prompt,colors,limits},i)=><label key={prompt}>
        <input type="checkbox" checked={!!(mask&(1<<i))} onChange={()=>setMask(mask^(1<<i))}
          style={{accentColor:channels.length===1?"#e6bb74":["#ff6363","#65de91","#709aff"][i]}}/>
        {channels.length===3 && <b>{"RGB"[i]} · </b>}{prompt}
        {sample[i] && <strong> {sample[i]}</strong>}
        {channels.length===1 && <div className="published-scale">
          <span style={{background:"linear-gradient(90deg,"+colors.map(c=>"rgb("+c.join(",")+")").join(",")+")"}}/>
          z ≤ {limits[0]} <span>z &gt; {limits[limits.length-1]}</span>
        </div>}
      </label>)}
      <small role="status">{status}</small>
      {filter && <small>Archive filter · {filter}</small>}
    </section>
  </main>;
}

