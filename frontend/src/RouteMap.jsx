import { useEffect, useRef } from "react";
import { hhmm } from "./util";

const KEY = import.meta.env.VITE_MAP_KEY;
const REGION = import.meta.env.VITE_MAP_REGION || "us-east-1";
const FOG_COLOR = { dense: "#ef5350", thick: "#ff9f43", moderate: "#ffd166", light: "#9ad1d4", clear: "#48c774" };
const levelOf = (v) => (v == null ? null : v < 200 ? "dense" : v < 500 ? "thick" : v < 1000 ? "moderate" : v < 2000 ? "light" : "clear");

// Route line (live: RailRadar route; demo: scripted points), fog on the stretch ahead, train position.
function mapData(trip) {
  const rf = trip.world.route_fog;
  const live = trip.live?.last;
  const line = (live?.route?.length ? live.route : rf?.points || []).filter((p) => p.lat != null);
  const fogPts = (rf?.points || []).filter((p) => p.lat != null);
  let train = null;
  if (live?.current?.code) {
    const p = line.find((x) => x.code === live.current.code);
    if (p) train = [p.lon, p.lat];
  }
  if (!train && line.length > 1 && !trip.world.inbound_arrived_at) {
    // Demo: place the train along the line by time between departure and ETA.
    const t0 = new Date(trip.legs.inbound.dep).getTime(), t1 = new Date(trip.risk?.eta || trip.legs.inbound.sched_arr).getTime();
    const f = Math.max(0, Math.min(1, (new Date(trip.clock).getTime() - t0) / (t1 - t0)));
    const i = Math.min(line.length - 2, Math.floor(f * (line.length - 1)));
    const g = f * (line.length - 1) - i;
    train = [line[i].lon + (line[i + 1].lon - line[i].lon) * g, line[i].lat + (line[i + 1].lat - line[i].lat) * g];
  }
  const segs = (rf?.segments || []).map((s) => {
    const a = fogPts.find((p) => p.code === s.from), b = fogPts.find((p) => p.code === s.to);
    return a && b ? { a, b, level: levelOf(s.vis), extra: s.extra_min } : null;
  }).filter(Boolean);
  return { line, fogPts, train, segs, rf };
}

function SvgMap({ data }) {
  const all = [...data.line, ...data.fogPts];
  if (all.length < 2) return null;
  const lons = all.map((p) => p.lon), lats = all.map((p) => p.lat);
  const [x0, x1, y0, y1] = [Math.min(...lons), Math.max(...lons), Math.min(...lats), Math.max(...lats)];
  const W = 520, H = 240, P = 24;
  const sx = (W - 2 * P) / Math.max(x1 - x0, 0.01), sy = (H - 2 * P) / Math.max(y1 - y0, 0.01), s = Math.min(sx, sy);
  const X = (lon) => P + (lon - x0) * s, Y = (lat) => H - P - (lat - y0) * s;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="chart" role="img" aria-label="Route fog map">
      <polyline points={data.line.map((p) => `${X(p.lon)},${Y(p.lat)}`).join(" ")} fill="none" stroke="#5b6b82" strokeWidth="2" />
      {data.segs.map((g, i) => g.level && g.level !== "clear" && g.level !== "light" && (
        <line key={i} x1={X(g.a.lon)} y1={Y(g.a.lat)} x2={X(g.b.lon)} y2={Y(g.b.lat)} stroke={FOG_COLOR[g.level]} strokeWidth="6" strokeOpacity="0.7" strokeLinecap="round" />
      ))}
      {data.fogPts.map((p) => (
        <g key={p.code}><circle cx={X(p.lon)} cy={Y(p.lat)} r="5" fill={FOG_COLOR[levelOf(p.vis)] || "#888"} />
          <text x={X(p.lon) + 7} y={Y(p.lat) - 6} className="axis">{p.code}</text></g>
      ))}
      {data.train && <text x={X(data.train[0]) - 8} y={Y(data.train[1]) + 6} fontSize="16">🚆</text>}
    </svg>
  );
}

function AwsMap({ data }) {
  const el = useRef(null);
  const map = useRef(null);
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const maplibregl = (await import("maplibre-gl")).default;
      await import("maplibre-gl/dist/maplibre-gl.css");
      if (cancelled || !el.current) return;
      const pts = [...data.line, ...data.fogPts];
      const bounds = pts.reduce((b, p) => b.extend([p.lon, p.lat]), new maplibregl.LngLatBounds([pts[0].lon, pts[0].lat], [pts[0].lon, pts[0].lat]));
      map.current = new maplibregl.Map({
        container: el.current,
        style: `https://maps.geo.${REGION}.amazonaws.com/v2/styles/Monochrome/descriptor?key=${KEY}&color-scheme=Dark`,
        bounds, fitBoundsOptions: { padding: 40 }, attributionControl: { compact: true },
        preserveDrawingBuffer: true, // lets screenshots and screen recorders capture the map
      });
      map.current.on("load", () => draw(map.current, maplibregl, data));
    })();
    return () => { cancelled = true; map.current?.remove(); map.current = null; };
  }, []);
  useEffect(() => { if (map.current?.loaded()) draw(map.current, null, data); }, [data]);
  return <div ref={el} className="routemap" />;
}

function draw(m, maplibregl, data) {
  const line = { type: "Feature", geometry: { type: "LineString", coordinates: data.line.map((p) => [p.lon, p.lat]) } };
  const segs = { type: "FeatureCollection", features: data.segs.filter((g) => g.level && !["clear", "light"].includes(g.level)).map((g) => ({
    type: "Feature", properties: { color: FOG_COLOR[g.level] },
    geometry: { type: "LineString", coordinates: [[g.a.lon, g.a.lat], [g.b.lon, g.b.lat]] } })) };
  const pts = { type: "FeatureCollection", features: data.fogPts.map((p) => ({
    type: "Feature", properties: { color: FOG_COLOR[levelOf(p.vis)] || "#888", label: `${p.code} ${p.vis != null ? Math.round(p.vis) + " m" : ""}` },
    geometry: { type: "Point", coordinates: [p.lon, p.lat] } })) };
  const train = { type: "FeatureCollection", features: data.train ? [{ type: "Feature", geometry: { type: "Point", coordinates: data.train } }] : [] };
  const set = (id, d) => (m.getSource(id) ? m.getSource(id).setData(d) : m.addSource(id, { type: "geojson", data: d }));
  set("route", line); set("fog", segs); set("pts", pts); set("train", train);
  if (!m.getLayer("route")) {
    m.addLayer({ id: "route", type: "line", source: "route", paint: { "line-color": "#7d8ea8", "line-width": 3 } });
    m.addLayer({ id: "fog", type: "line", source: "fog", paint: { "line-color": ["get", "color"], "line-width": 9, "line-opacity": 0.65 }, layout: { "line-cap": "round" } });
    m.addLayer({ id: "pts", type: "circle", source: "pts", paint: { "circle-radius": 6, "circle-color": ["get", "color"], "circle-stroke-color": "#0b1220", "circle-stroke-width": 2 } });
    m.addLayer({ id: "train", type: "circle", source: "train", paint: { "circle-radius": 9, "circle-color": "#4fd1c5", "circle-stroke-color": "#fff", "circle-stroke-width": 2 } });
  }
}

export default function RouteMap({ trip }) {
  const data = mapData(trip);
  const rf = data.rf;
  if (data.line.length < 2 && data.fogPts.length < 2) return null;
  return (
    <section className="card">
      <div className="step">FOG AHEAD · ROUTE TO {trip.names?.[trip.interchange]?.toUpperCase() || trip.interchange}</div>
      <h2>{rf?.foggy_km ? `${rf.foggy_km} km of foggy track forecast, about +${Math.round(rf.fog_ahead_min)} min` : "No dense fog forecast on the route"}</h2>
      {KEY ? <AwsMap data={data} /> : <SvgMap data={data} />}
      <div className="legend tiny">
        {["dense", "thick", "moderate", "clear"].map((l) => <span key={l}><i style={{ background: FOG_COLOR[l] }} />{l}</span>)}
        <span><i style={{ background: "#4fd1c5" }} />train</span>
      </div>
      <div className="tiny muted">
        Forecast visibility (Open-Meteo) at each point when the train is due there{rf?.ts ? `, updated ${hhmm(rf.ts)}` : ""}.
        In dense fog trains run at restricted speed (about 60 km/h), so foggy track becomes delay.
        {rf && !rf.applied ? " Demo: shown on the map, not added to the scripted ETA." : rf ? " Added to the ETA above." : ""}
        {KEY ? " Map: Amazon Location Service." : ""}
      </div>
    </section>
  );
}
