import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import RiskChart from "./RiskChart";
import RouteMap from "./RouteMap";
import { RoadCard, TelegramButton, TrackRecord } from "./Standout";
import { bandColor, fogLevel, hhmm, minsBetween, pct } from "./util";

const DEFAULT_SPEC = {
  passenger_name: "Asha",
  inbound_train: "IN-0545",
  onward_train: "OUT-0910",
  transfer_min: 15,
  priority: "safest",
  max_risk: 0.2,
  prefs: { diet: "veg", group: "solo", luggage: "light", budget: "any" },
  scenario: "fog_demo",
};

export default function App() {
  const shareToken = new URLSearchParams(window.location.search).get("share");
  if (shareToken) return <ShareView token={shareToken} />;
  return <MainApp />;
}

function MainApp() {
  const [tt, setTt] = useState(null);
  const [health, setHealth] = useState(null);
  const [spec, setSpec] = useState(DEFAULT_SPEC);
  const [trip, setTrip] = useState(null);
  const [last, setLast] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [scenarios, setScenarios] = useState([]);
  const [lang, setLang] = useState("en");
  const [playing, setPlaying] = useState(false);
  const [showEval, setShowEval] = useState(false);
  const [showScore, setShowScore] = useState(false);
  const [mode, setMode] = useState("live");
  const [liveSpec, setLiveSpec] = useState(null);
  const tripRef = useRef(null);
  tripRef.current = trip;

  useEffect(() => {
    api.timetable().then(setTt).catch((e) => setErr(e.message));
    api.health().then(setHealth).catch(() => {});
    api.scenarios().then(setScenarios).catch(() => {});
    // Deep link for demos and recordings: ?scenario=fog_demo&step=3&lang=hi&eval=1
    const q = new URLSearchParams(window.location.search);
    if (q.get("lang") === "hi") setLang("hi");
    if (q.get("eval") === "1") setShowEval(true);
    if (q.get("scenario")) {
      setMode("demo");
      (async () => {
        try {
          let t = await api.createTrip({ ...DEFAULT_SPEC, scenario: q.get("scenario") });
          let res = null;
          for (let i = 0; i < Number(q.get("step") || 0); i++) {
            const r = await api.replayNext(t.trip_id);
            t = r.trip; res = r.result;
          }
          setTrip(t); setLast(res);
        } catch (e) { setErr(e.message); }
      })();
    }
  }, []);

  // Auto-play: deliver one replay event every 1.6 s until the replay ends.
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(async () => {
      const t = tripRef.current;
      if (!t) return;
      const total = scenarios.find((s) => s.id === t.replay?.scenario)?.events ?? 0;
      if (t.status === "ended" || (t.replay?.cursor ?? 0) >= total) { setPlaying(false); return; }
      try {
        const r = await api.replayNext(t.trip_id);
        setTrip(r.trip);
        setLast(r.result);
      } catch (e) { setErr(e.message); setPlaying(false); }
    }, 1600);
    return () => clearInterval(id);
  }, [playing, scenarios]);

  const run = async (fn) => {
    setBusy(true);
    setErr("");
    try {
      await fn();
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const live = () => run(async () => {
    const r = await api.liveWeather(trip.trip_id);
    setTrip(r.trip);
    setLast(r.result);
  });
  const start = () => run(async () => {
    const { scenario, inbound_train, onward_train, ...prefs } = spec;
    if (!prefs.alert_email) delete prefs.alert_email;
    const body = mode === "live"
      ? { ...prefs, ...liveSpec, mode: "live" }
      : { ...spec, scenario: scenario || undefined, alert_email: spec.alert_email || undefined };
    const t = await api.createTrip(body);
    rememberTrip(t);
    setTrip(t);
    setLast(null);
  });
  const track = (live) => run(async () => {
    const { scenario, inbound_train, onward_train, ...prefs } = spec;
    if (!prefs.alert_email) delete prefs.alert_email;
    const t = await api.createTrip({ ...prefs, ...live, mode: "live" });
    rememberTrip(t);
    setMode("live");
    setTrip(t);
    setLast(null);
  });
  const reopen = (id) => run(async () => {
    const t = await api.getTrip(id);
    setMode(t.mode === "live" ? "live" : "demo");
    setTrip(t);
    setLast(null);
  });
  const refresh = () => run(async () => {
    const r = await api.refresh(trip.trip_id, true);
    setTrip(r.trip);
    setLast(r.result);
  });

  // Live trips: let the server poll on its own schedule; we re-check every 2 minutes.
  useEffect(() => {
    if (trip?.mode !== "live" || trip.status === "ended") return;
    const id = setInterval(async () => {
      try {
        const r = await api.refresh(tripRef.current.trip_id, false);
        setTrip(r.trip);
      } catch (e) { /* keep showing the last state */ }
    }, 120000);
    return () => clearInterval(id);
  }, [trip?.trip_id, trip?.mode, trip?.status]);
  const next = () => run(async () => {
    const r = await api.replayNext(trip.trip_id);
    setTrip(r.trip);
    setLast(r.result);
  });
  const send = (ev) => run(async () => {
    const r = await api.sendEvent(trip.trip_id, { source: ev.type, ...ev });
    setTrip(r.trip);
    setLast(r.result);
  });

  return (
    <div className="app">
      <header className="top">
        <div>
          <span className="brand">FOG GUARD</span>
          <span className="crumb">/ AGENTIC JOURNEY RECOVERY</span>
        </div>
        <div className="row gap">
          <button className="small-btn" onClick={() => setShowScore(!showScore)}>{showScore ? "Hide track record" : "Track record"}</button>
          <button className="small-btn" onClick={() => setShowEval(!showEval)}>{showEval ? "Hide evaluation" : "Evaluation"}</button>
          <button className="small-btn" onClick={() => setLang(lang === "en" ? "hi" : "en")}>{lang === "en" ? "हिंदी" : "English"}</button>
          {health && <span className="pill">{health.llm ? `Agents: Bedrock (${health.model})` : "Agents: offline templates"}</span>}
          {trip && <span className="pill clock">{trip.mode === "live" ? "Now" : "Demo clock"} {hhmm(trip.clock)} IST</span>}
          {trip?.mode === "live"
            ? <span className="pill livepill">● LIVE · {trip.live?.provider}</span>
            : <span className="pill warnpill">{trip?.replay ? "SIMULATED JOURNEY" : trip ? "MANUAL EVENTS" : "FOGGUARD"}</span>}
        </div>
      </header>
      {err && <div className="error">{err}</div>}
      {showScore && <TrackRecord />}
      {showEval && <Evaluation />}
      {!trip ? (
        <Setup tt={tt} spec={spec} setSpec={setSpec} onStart={start} busy={busy} scenarios={scenarios}
          mode={mode} setMode={setMode} liveSpec={liveSpec} setLiveSpec={setLiveSpec} setErr={setErr} onReopen={reopen}
          onTrack={track} />
      ) : (
        <Dashboard trip={trip} last={last} busy={busy} onNext={next} onSend={send} tt={tt} lang={lang}
          onLive={live} onRefresh={refresh} playing={playing} setPlaying={setPlaying}
          total={scenarios.find((s) => s.id === trip.replay?.scenario)?.events ?? 0}
          onReset={() => { setPlaying(false); setTrip(null); setLast(null); }} />
      )}
      <footer className="muted small">
        {trip?.mode === "live" || (!trip && mode !== "demo")
          ? "Live services and running status from RailRadar (crowd-sourced GPS), weather from Open-Meteo, stations from the open Indian Railways dataset. Verify on NTES / station enquiry. FogGuard never books or cancels tickets."
          : "Demo mode: illustrative timetable and replayed events. Verify services on NTES / station enquiry. FogGuard never books or cancels tickets."}
      </footer>
    </div>
  );
}

const RECENT_KEY = "fogguard.recentTrips";
function recentTrips() {
  try { return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"); } catch { return []; }
}
function rememberTrip(t) {
  const label = `${t.names?.[t.origin] || t.origin} → ${t.names?.[t.destination] || t.destination} · ${t.legs.inbound.train_id}${t.mode === "live" ? "" : " (demo)"}`;
  const list = [{ id: t.trip_id, label, date: t.service_date, mode: t.mode }, ...recentTrips().filter((x) => x.id !== t.trip_id)].slice(0, 8);
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(list)); } catch { /* private mode */ }
}

function RecentTrips({ onReopen }) {
  const list = recentTrips();
  if (!list.length) return null;
  return (
    <div className="recent">
      <div className="tiny muted">RECENT TRIPS ON THIS DEVICE</div>
      <div className="row gap wrap">
        {list.map((x) => <button key={x.id} className="small-btn" onClick={() => onReopen(x.id)}>{x.label} · {x.date}</button>)}
      </div>
    </div>
  );
}

function Setup({ tt, spec, setSpec, onStart, busy, scenarios, mode, setMode, liveSpec, setLiveSpec, setErr, onReopen, onTrack }) {
  const set = (k, v) => setSpec({ ...spec, [k]: v });
  const setPref = (k, v) => setSpec({ ...spec, prefs: { ...spec.prefs, [k]: v } });
  return (
    <section className="card setup">
      <div className="row between">
        <div className="step">01 / PLAN</div>
        <div className="tabs">
          <button className={mode === "live" ? "tab on" : "tab"} onClick={() => setMode("live")}>Live journey</button>
          <button className={mode === "plan" ? "tab on" : "tab"} onClick={() => setMode("plan")}>Fog planner</button>
          <button className={mode === "demo" ? "tab on" : "tab"} onClick={() => setMode("demo")}>Demo replay</button>
        </div>
      </div>
      <RecentTrips onReopen={onReopen} />
      <h1>{mode === "live" ? "Track a real two-train journey" : mode === "plan" ? "Pick the safest connection before you book" : "Replay the fog storyboard"}</h1>
      <p className="muted">{mode === "live"
        ? "Pick real trains. FogGuard watches the first train's running status and the fog at your change station, and replans the second leg before you miss it."
        : mode === "plan"
        ? "For every first train on a date, FogGuard checks the fog forecast along the way, estimates the delay it causes, and finds the best connection after it."
        : "Illustrative trains and scripted events, for demos and recordings."}</p>
      {mode === "live"
        ? <LiveFields liveSpec={liveSpec} setLiveSpec={setLiveSpec} setErr={setErr} transfer={spec.transfer_min} />
        : mode === "plan"
        ? <PlannerFields transfer={spec.transfer_min} setErr={setErr} onTrack={onTrack} busy={busy} />
        : <DemoFields tt={tt} spec={spec} set={set} scenarios={scenarios} />}
      <div className="grid3">
        <label>Passenger<input value={spec.passenger_name} onChange={(e) => set("passenger_name", e.target.value)} /></label>
        <label>Platform transfer (min)<input type="number" min="0" max="120" value={spec.transfer_min} onChange={(e) => set("transfer_min", Number(e.target.value))} /></label>
        <label>Priority
          <select value={spec.priority} onChange={(e) => set("priority", e.target.value)}>
            <option value="safest">Safest connection</option>
            <option value="fastest">Earliest arrival</option>
          </select>
        </label>
        <label>Max acceptable miss risk
          <select value={spec.max_risk} onChange={(e) => set("max_risk", Number(e.target.value))}>
            <option value={0.1}>10%</option><option value={0.2}>20%</option><option value={0.3}>30%</option>
          </select>
        </label>
        <label>Food
          <select value={spec.prefs.diet} onChange={(e) => setPref("diet", e.target.value)}>
            <option value="veg">Vegetarian</option><option value="any">Anything</option>
          </select>
        </label>
        <label>Travelling as
          <select value={spec.prefs.group} onChange={(e) => setPref("group", e.target.value)}>
            <option value="solo">Solo</option><option value="family">Family</option>
            <option value="elderly">With elderly</option><option value="kids">With kids</option>
          </select>
        </label>
        <label>Luggage
          <select value={spec.prefs.luggage} onChange={(e) => setPref("luggage", e.target.value)}>
            <option value="light">Light</option><option value="heavy">Heavy</option>
          </select>
        </label>
        <label>Email alerts (optional)<input type="email" placeholder="you@example.com" value={spec.alert_email || ""}
          onChange={(e) => set("alert_email", e.target.value)} /></label>
        <label>Alert language
          <select value={spec.prefs.lang || "en"} onChange={(e) => setPref("lang", e.target.value)}>
            <option value="en">English first</option><option value="hi">हिंदी पहले (Hindi first)</option>
          </select>
        </label>
      </div>
      {mode !== "plan" && <button className="primary" disabled={busy || (mode === "live" && !liveSpec?.onward_train)} onClick={onStart}>
        {mode === "live" ? "Start live monitoring" : "Start replay"}
      </button>}
    </section>
  );
}

const FOGC = (v) => (v == null ? "#2a3340" : v < 200 ? "#ef5350" : v < 500 ? "#ff9f43" : v < 1000 ? "#ffd166" : v < 2000 ? "#9ad1d4" : "#2f6f4f");

function PlannerFields({ transfer, setErr, onTrack, busy }) {
  const [a, setA] = useState(null);
  const [b, setB] = useState(null);
  const [c, setC] = useState(null);
  const [date, setDate] = useState(istDate(Date.now() + 86400000));
  const [res, setRes] = useState(null);
  const [loading, setLoading] = useState(false);
  const check = async () => {
    setLoading(true); setErr(""); setRes(null);
    try { setRes(await api.planner(a.code, b.code, c.code, date, transfer)); } catch (e) { setErr(e.message); } finally { setLoading(false); }
  };
  const fastest = res?.options.find((o) => o.best);
  return (
    <>
      <div className="grid3">
        <StationPicker label="From" value={a} onPick={setA} />
        <StationPicker label="Change trains at" value={b} onPick={setB} />
        <StationPicker label="To" value={c} onPick={setC} />
        <label>Travel date<input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></label>
        <label>&nbsp;<button disabled={!a || !b || !c || loading} onClick={check}>{loading ? "Checking fog and trains…" : "Check fog risk"}</button></label>
      </div>
      {res && (
        <div className="planner">
          {res.hub_hourly?.length > 0 && (
            <div className="strip">
              <div className="tiny muted">FOG FORECAST AT {b.name.toUpperCase()} (hourly visibility, next 48 h)</div>
              <div className="cells">{res.hub_hourly.map(([t, v]) => (
                <div key={t} className="cell" style={{ background: FOGC(v) }} title={`${t.slice(5, 16).replace("T", " ")}: ${Math.round(v)} m`}>
                  {t.slice(11, 13) === "00" || t.slice(11, 13) === "12" ? <span>{t.slice(8, 10)}/{t.slice(11, 13)}h</span> : null}
                </div>))}</div>
            </div>
          )}
          {!res.forecast && <div className="small warn">Fog forecast unavailable right now; risks assume clear weather.</div>}
          <table>
            <thead><tr><th>First train</th><th>Fog on the way</th><th>Best connection</th><th>Miss risk</th><th>You'd arrive (50% · 90%)</th><th></th></tr></thead>
            <tbody>{res.options.map((o) => (
              <tr key={o.inbound.id} className={o === fastest ? "active" : ""}>
                <td>{o.inbound.number} {o.inbound.name}<div className="tiny muted">{o.inbound.from} {hhmm(o.inbound.dep)} → {o.inbound.to} {hhmm(o.inbound.arr)}</div></td>
                <td>{o.fog.level ? <span style={{ color: FOGC(o.fog.at_arrival_m) }}>{o.fog.level} at arrival ({o.fog.at_arrival_m} m)</span> : "—"}
                  <div className="tiny muted">{o.fog.foggy_km ? `${o.fog.foggy_km} km foggy, ~+${Math.round(o.fog.expected_delay_min)} min` : "no dense fog forecast"}</div></td>
                <td>{o.best ? <>{o.best.train_id} {o.best.name}<div className="tiny muted">{o.best.from} {hhmm(o.best.dep)}{o.best.extra_transfer_min ? ` · +${o.best.extra_transfer_min} min cross-town` : ""}</div></> : <span className="bad small">no safe connection</span>}</td>
                <td>{o.best ? pct(o.best.p_miss) : "—"}</td>
                <td>{o.best?.arrival_dist ? <Fan d={o.best.arrival_dist} scale={null} /> : "—"}</td>
                <td>{o.best && <button className="small-btn" disabled={busy} onClick={() => onTrack({ origin: a.code, interchange: b.code, destination: c.code, date: o.inbound.dep.slice(0, 10), inbound_train: o.inbound.number, onward_train: o.best.train_id })}>Track this</button>}</td>
              </tr>))}</tbody>
          </table>
          <div className="tiny muted">Sorted by median arrival at {c.name}. Fog delay uses forecast visibility along the way and restricted speeds in dense fog (about 60 km/h). Planning estimates; book on IRCTC and verify on NTES.</div>
        </div>
      )}
    </>
  );
}

function DemoFields({ tt, spec, set, scenarios }) {
  if (!tt) return <div className="muted small">Loading timetable…</div>;
  const inbound = tt.trains.filter((t) => t.to === "NDLS");
  const onward = tt.trains.filter((t) => t.from === "NDLS");
  return (
    <div className="grid3">
      <label>Leg 1 (to New Delhi)
        <select value={spec.inbound_train} onChange={(e) => set("inbound_train", e.target.value)}>
          {inbound.map((t) => <option key={t.id} value={t.id}>{t.name} · {t.dep}→{t.arr}</option>)}
        </select>
      </label>
      <label>Leg 2 (to Chandigarh)
        <select value={spec.onward_train} onChange={(e) => set("onward_train", e.target.value)}>
          {onward.map((t) => <option key={t.id} value={t.id}>{t.name} · {t.dep}→{t.arr}</option>)}
        </select>
      </label>
      <label>Events
        <select value={spec.scenario} onChange={(e) => set("scenario", e.target.value)}>
          {scenarios.map((s) => <option key={s.id} value={s.id}>Replay: {s.title}</option>)}
          <option value="">Manual events only</option>
        </select>
      </label>
    </div>
  );
}

function StationPicker({ label, value, onPick }) {
  const [text, setText] = useState(value ? `${value.name} (${value.code})` : "");
  const [opts, setOpts] = useState([]);
  useEffect(() => {
    if (text.length < 2 || (value && text === `${value.name} (${value.code})`)) { setOpts([]); return; }
    const id = setTimeout(() => api.stations(text).then(setOpts).catch(() => setOpts([])), 200);
    return () => clearTimeout(id);
  }, [text]);
  return (
    <label className="picker">{label}
      <input value={text} placeholder="Station name or code" onChange={(e) => { setText(e.target.value); onPick(null); }} />
      {opts.length > 0 && (
        <div className="opts">
          {opts.map((o) => (
            <div key={o.code} className="opt" onMouseDown={() => { onPick(o); setText(`${o.name} (${o.code})`); setOpts([]); }}>
              <b>{o.code}</b> {o.name} <span className="muted tiny">{o.state}</span>
            </div>
          ))}
        </div>
      )}
    </label>
  );
}

// Server timestamps are IST ISO strings ("2026-12-20T09:15+05:30"), so date/hour can be read directly.
const fmtTrain = (t) => `${t.number} ${t.name} · ${t.from} ${t.dep.slice(11, 16)} → ${t.to} ${t.arr.slice(11, 16)}${t.arr.slice(0, 10) !== t.dep.slice(0, 10) ? " (+1)" : ""}`;
const istDate = (d) => new Date(new Date(d).getTime() + 5.5 * 3600000).toISOString().slice(0, 10);
const xferNote = (t) => (t.extra_transfer_min ? ` · +${t.extra_transfer_min} min cross-town` : "");

// Minutes between the first train's scheduled arrival (+ transfer) and the connection.
function bufferNote(arr1, t, transfer) {
  const buf = Math.round((new Date(t.dep) - new Date(arr1)) / 60000 - transfer - (t.extra_transfer_min || 0));
  const h = Math.floor(buf / 60), m = buf % 60;
  const txt = buf >= 120 ? `${h}h buffer` : `${h ? h + "h " : ""}${m} min buffer`;
  return buf < 30 ? ` · ${txt}, tight if fog delays the first train` : ` · ${txt}`;
}

function LiveFields({ liveSpec, setLiveSpec, setErr, transfer }) {
  const [a, setA] = useState(null);
  const [b, setB] = useState(null);
  const [c, setC] = useState(null);
  const [date, setDate] = useState(istDate(Date.now()));
  const [leg1, setLeg1] = useState(null);
  const [leg2, setLeg2] = useState(null);
  const [pick1, setPick1] = useState("");
  const [pick2, setPick2] = useState("");
  const [status, setStatus] = useState(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => { api.railStatus().then(setStatus).catch(() => {}); }, []);
  useEffect(() => { setLeg1(null); setLeg2(null); setPick1(""); setPick2(""); setLiveSpec(null); }, [a?.code, b?.code, c?.code, date]);

  const find = async () => {
    setLoading(true); setErr("");
    try {
      const r = await api.between(a.code, b.code, date);
      setLeg1(r.trains);
      if (!r.trains.length) setErr(`No trains found ${a.code} → ${b.code} on ${date}.`);
    } catch (e) { setErr(e.message); } finally { setLoading(false); api.railStatus().then(setStatus).catch(() => {}); }
  };
  const chooseLeg1 = async (num) => {
    setPick1(num); setPick2(""); setLiveSpec(null); setLeg2(null);
    const t = leg1.find((x) => x.number === num);
    if (!t) return;
    setLoading(true); setErr("");
    try {
      // The server applies the same rules a live trip uses (next-day options, cross-station transfers).
      const rows = (await api.onward(t.to, c.code, t.arr)).trains.filter((x) => x.dep > t.arr);
      setLeg2(rows);
      if (!rows.length) setErr(`No ${t.to} → ${c.code} trains after ${hhmm(t.arr)}.`);
    } catch (e) { setErr(e.message); } finally { setLoading(false); api.railStatus().then(setStatus).catch(() => {}); }
  };
  const chooseLeg2 = (id) => {
    setPick2(id);
    setLiveSpec(id ? { origin: a.code, interchange: b.code, destination: c.code, date, inbound_train: pick1, onward_train: id } : null);
  };
  return (
    <>
      {status && !status.configured && <div className="error">Live rail data is not configured on the server yet (RailRadar API key missing).</div>}
      <div className="grid3">
        <StationPicker label="From" value={a} onPick={setA} />
        <StationPicker label="Change trains at" value={b} onPick={setB} />
        <StationPicker label="To" value={c} onPick={setC} />
        <label>Travel date (first train)<input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></label>
        <label>&nbsp;<button disabled={!a || !b || !c || loading} onClick={find}>{loading ? "Searching…" : "Find trains"}</button></label>
        <div className="small muted">{status ? `Live data: ${status.used_today}/${status.daily_budget} calls today${status.remaining_month != null ? ` · ${status.remaining_month} left this month` : ""}` : ""}</div>
      </div>
      {leg1 && (
        <div className="grid3">
          <label>Leg 1 · {a.code} → {b.code}
            <select value={pick1} onChange={(e) => chooseLeg1(e.target.value)}>
              <option value="">Choose your first train</option>
              {leg1.map((t) => <option key={t.id} value={t.number}>{fmtTrain(t)}</option>)}
            </select>
          </label>
          {leg2 && (
            <label>Leg 2 · {leg1.find((x) => x.number === pick1)?.to} → {c.code}
              <select value={pick2} onChange={(e) => chooseLeg2(e.target.value)}>
                <option value="">Choose your connecting train</option>
                {leg2.map((t) => {
                  const arr1 = leg1.find((x) => x.number === pick1)?.arr || "";
                  const when = t.dep.slice(0, 10) !== arr1.slice(0, 10) ? "Tomorrow · " : "";
                  return <option key={t.id} value={t.id}>{when}{fmtTrain(t)}{xferNote(t)}{bufferNote(arr1, t, transfer)}</option>;
                })}
              </select>
            </label>
          )}
        </div>
      )}
    </>
  );
}

function Dashboard({ trip, last, busy, onNext, onSend, onReset, tt, lang, onLive, onRefresh, playing, setPlaying, total }) {
  const r = trip.risk || {};
  const w = trip.world;
  const plan = trip.plan;
  const planRow = trip.alternatives.find((a) => a.train_id === plan.train_id);
  const dataAge = r.data_age_min;
  const fanScale = fanRange(trip.alternatives);
  return (
    <>
      <Journey trip={trip} planRow={planRow} />
      <div className="tiles">
        <Tile label="Weather at interchange" value={w.visibility_m != null ? `Visibility ${Math.round(w.visibility_m)} m` : "No report"}
          sub={`${fogLevel(w.visibility_m)}${w.weather_ts ? " · " + hhmm(w.weather_ts) : ""}${trip.fog_outlook?.source === "forecast"
            ? ` · at arrival ${hhmm(trip.fog_outlook.at)}: ${trip.fog_outlook.visibility_m} m (${trip.fog_outlook.level}, forecast)` : ""}`}
          color={Math.min(w.visibility_m ?? 1e9, trip.fog_outlook?.visibility_m ?? 1e9) < 500 ? "var(--warn)" : "var(--ok)"} />
        <Tile label="Inbound train" value={w.inbound_arrived_at ? `Arrived ${hhmm(w.inbound_arrived_at)}` : `${w.inbound_delay_min >= 0 ? "+" : ""}${Math.round(w.inbound_delay_min)} min`}
          sub={`ETA ${hhmm(r.eta)} · ±${Math.round(r.sigma_min ?? 0)} min`} color={w.inbound_delay_min > 30 ? "var(--bad)" : "var(--ok)"} />
        <Tile label="Data freshness" value={dataAge == null ? "—" : `${Math.round(dataAge)} min old`} sub="Stale reports widen uncertainty"
          color={dataAge > 20 ? "var(--warn)" : "var(--accent2)"} />
        <Tile label="State" value={{ monitoring: "Monitoring", no_option: "No safe option", ended: "Journey complete" }[trip.status]}
          sub={w.onboard ? `On board ${plan.train_id}` : `Plan v${plan.version} · ${plan.status}`} color={trip.status === "no_option" ? "var(--bad)" : "var(--ok)"} />
      </div>

      {trip.graded?.n ? (
        <div className="graded small">Graded on arrival: {trip.graded.n} predictions, average error <b>{trip.graded.mae} min</b>
          {trip.graded.rr_mae != null ? ` (RailRadar's own: ${trip.graded.rr_mae} min)` : ""}
          {trip.graded.cover80 != null ? `, ${Math.round(trip.graded.cover80 * 100)}% inside the 80% band` : ""}. Real outcomes tune the model for future trips.</div>
      ) : null}
      <div className="cols">
        <div className="col">
          <RouteMap trip={trip} />
          <section className="card">
            <div className="step">EVALUATE</div>
            <h2>Will the passenger miss the connection?</h2>
            <div className="riskrow">
              <RiskChart risk={r} />
              <div className="riskbox" style={{ borderColor: bandColor(r.band) }}>
                <div className="small muted">MISSED CONNECTION RISK</div>
                <div className="big" style={{ color: bandColor(r.band) }}>{pct(r.p_miss)}</div>
                <div className="bar"><div style={{ width: `${Math.round((r.p_miss || 0) * 100)}%`, background: bandColor(r.band) }} /></div>
                <div className="small">{r.band === "high" ? "High risk · replan" : r.band === "medium" ? "Medium risk · watching" : "Low risk"}</div>
                {r.slack_min != null && <div className="small muted">Slack on point ETA: {Math.round(r.slack_min)} min</div>}
                <div className="small muted">for {plan.train_id}</div>
                {plan.train_id !== trip.legs.onward.train_id && (() => {
                  const o = trip.alternatives.find((a) => a.train_id === trip.legs.onward.train_id);
                  return o && <div className="small" style={{ color: "var(--bad)" }}>Original {hhmm(o.dep)}: {o.p_miss == null ? o.decision.toLowerCase() : pct(o.p_miss)}</div>;
                })()}
              </div>
            </div>
            <div className="muted small">P(miss) = P(A + T &gt; D): arrival A ~ Normal(ETA, σ), σ grows with fog and data age; T = {trip.passenger.transfer_min} min transfer.</div>
          </section>

          <section className="card">
            <div className="step">PLAN</div>
            <h2>Ranked alternatives from {trip.names?.[trip.interchange] || trip.interchange}</h2>
            <table>
              <thead><tr><th>Train</th><th>Departure</th><th>Arrival</th><th>Miss risk</th><th title="If you aim for this train and take the next one when you miss it: median and 90% arrival at the destination">You'd arrive (50% · 90%)</th><th>Decision</th></tr></thead>
              <tbody>
                {trip.alternatives.map((a) => (
                  <tr key={a.train_id} className={a.active ? "active" : a.status !== "open" ? "dim" : ""}>
                    <td>{a.name}<div className="small muted">{a.train_id}{a.from && a.from !== trip.interchange
                      ? <span className="warn"> · from {trip.names?.[a.from] || a.from}, +{Math.round(a.extra_transfer_min)} min to get there</span> : null}</div></td>
                    <td className={a.status === "cancelled" ? "strike" : ""}>{hhmm(a.dep)}{dayMark(a.dep, trip.legs.inbound.sched_arr)}{a.dep_delay_min ? <span className="small bad"> +{a.dep_delay_min}</span> : null}</td>
                    <td>{hhmm(a.arr)}{dayMark(a.arr, trip.legs.inbound.sched_arr)}</td>
                    <td style={{ color: a.p_miss == null ? "var(--muted)" : a.p_miss > 0.2 ? "var(--bad)" : "var(--ok)" }}>{pct(a.p_miss)}</td>
                    <td><Fan d={a.arrival_dist} scale={fanScale} /></td>
                    <td><span className={`tag ${a.decision.toLowerCase().replace(" ", "-")}`}>{a.decision}</span>{a.active && <span className="dot" />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="muted small">Ranked by miss-risk bucket, then arrival time. Cancelled, departed and non-running services excluded.
              "You'd arrive" assumes you aim for that train and take the next one if you miss it: the dot is the median arrival, the bar runs to the 90% arrival.</div>
          </section>

          <RoadCard key={trip.trip_id} trip={trip} />
          <Concierge trip={trip} lang={lang} />
        </div>

        <div className="col">
          <section className="card plan">
            <div className="row between">
              <div className="step">ACTIVE PLAN · V{plan.version}</div>
              <span className={`tag ${plan.status}`}>{plan.status.toUpperCase()}</span>
            </div>
            {planRow && <div className="planmain">{hhmm(planRow.dep)} <span className="small muted">{planRow.name}</span></div>}
            <div className="small">{lang === "hi" && plan.reason_hi ? plan.reason_hi : plan.reason}</div>
            {plan.backup_train_id && <div className="small muted">Backup: {plan.backup_train_id}</div>}
            {plan.status === "proposed" && trip.status === "monitoring" && (
              <div className="row gap">
                <button className="primary" disabled={busy} onClick={() => onSend({ type: "approve", source: "passenger", payload: { train_id: plan.train_id } })}>Approve {plan.train_id}</button>
                {plan.backup_train_id && <button disabled={busy} onClick={() => onSend({ type: "approve", source: "passenger", payload: { train_id: plan.backup_train_id } })}>Choose backup</button>}
              </div>
            )}
            <Listen trip={trip} />
            <div className="tiny muted">Passenger confirmation required. Ticket availability still needs verification.</div>
          </section>

          <section className="card">
            <div className="step">AGENTS</div>
            <AgentLine name="Monitor agent" text={trip.narration?.monitor} />
            <AgentLine name="Replan agent" text={trip.narration?.replan} />
            <AgentLine name="Delay Concierge" text={trip.narration?.concierge} />
            <div className="tiny muted">{trip.narration?.source ? `Source: ${trip.narration.source}` : "Agents speak when the plan or risk changes."}</div>
          </section>

          {trip.mode === "live" && <LivePanel trip={trip} busy={busy} onRefresh={onRefresh} />}
          <Controls trip={trip} busy={busy} onNext={onNext} onSend={onSend} onReset={onReset} last={last} total={total}
            onLive={onLive} playing={playing} setPlaying={setPlaying} />

          <ShareCard key={trip.trip_id} trip={trip} />

          <section className="card">
            <div className="step">ALERTS SENT ({trip.alerts.length})</div>
            {trip.alerts.length === 0 && <div className="muted small">No alerts yet. FogGuard notifies only when the recommendation or risk band materially changes.</div>}
            {[...trip.alerts].reverse().map((a, i) => (
              <div key={i} className="alert">
                <div className="row between"><b>{lang === "hi" && a.title_hi ? a.title_hi : a.title}</b><span className="small muted">{hhmm(a.at)} · v{a.plan_version} · {a.channel}</span></div>
                <div className="small">{lang === "hi" && a.message_hi ? a.message_hi : a.message}</div>
              </div>
            ))}
          </section>

          <section className="card">
            <div className="step">DECISION HISTORY</div>
            <ol className="timeline">
              {[...trip.timeline].reverse().map((e, i) => (
                <li key={i} className={e.outcome}>
                  <span className="small muted">{hhmm(e.at)}</span> <span className={`tag ${e.outcome}`}>{e.outcome.replace("_", " ")}</span> {e.summary}
                  {e.actions?.length > 0 && <div className="tiny accent">→ {e.actions.join(" · ")}</div>}
                </li>
              ))}
            </ol>
          </section>
        </div>
      </div>
    </>
  );
}

function fanRange(rows) {
  const ts = rows.flatMap((a) => (a.arrival_dist ? [a.arrival_dist.p50, a.arrival_dist.p90] : [])).filter(Boolean).map((t) => new Date(t).getTime());
  return ts.length ? [Math.min(...ts), Math.max(...ts)] : null;
}

function Fan({ d, scale }) {
  if (!d || !d.p50) return <span className="muted small">{d && d.no_connection > 0.5 ? "no connection" : "—"}</span>;
  const W = 110, x = (t) => (scale && scale[1] > scale[0] ? 4 + ((new Date(t).getTime() - scale[0]) / (scale[1] - scale[0])) * (W - 8) : W / 2);
  const p90 = d.p90 || d.p50;
  const color = d.p_on_plan >= 0.8 ? "var(--ok)" : d.p_on_plan >= 0.3 ? "var(--warn)" : "var(--bad)";
  return (
    <span className="fan" title={`${Math.round(d.p_on_plan * 100)}% chance this train is the one you take`}>
      <svg width={W} height="12"><line x1={x(d.p50)} x2={x(p90)} y1="6" y2="6" stroke={color} strokeWidth="4" strokeOpacity="0.5" strokeLinecap="round" />
        <circle cx={x(d.p50)} cy="6" r="4" fill={color} /></svg>
      <span className="small">{hhmm(d.p50)}{d.p90 && d.p90 !== d.p50 ? ` · ${hhmm(d.p90)}` : ""}{d.no_connection > 0.1 ? " · may miss all" : ""}</span>
    </span>
  );
}

// "+1" when a time falls on a later IST date than the reference (ISO strings carry IST dates).
function dayMark(t, ref) {
  if (!t || !ref) return null;
  const d = Math.round((new Date(t.slice(0, 10)) - new Date(ref.slice(0, 10))) / 86400000);
  return d > 0 ? <sup className="tiny muted"> +{d}</sup> : null;
}

function Journey({ trip, planRow }) {
  const leg = trip.legs.inbound;
  const start = new Date(leg.dep).getTime();
  const eta = new Date(trip.risk?.eta || leg.sched_arr).getTime();
  const now = new Date(trip.clock).getTime();
  let prog = Math.max(0, Math.min(1, (now - start) / (eta - start)));
  if (trip.world.inbound_arrived_at) prog = 1;
  const onward = trip.world.onboard || trip.status === "ended";
  return (
    <section className="card journey">
      <div className="row between small">
        <span className="muted">INBOUND · {trip.mode === "live" ? `${leg.train_id} ` : ""}{leg.name}</span>
        <span className="accent">CONNECTION · {planRow ? hhmm(planRow.dep) : "—"} {planRow?.name}</span>
      </div>
      <div className="track">
        <div className="seg seg1"><div className="fill" style={{ width: `${prog * 100}%` }} /><div className="train" style={{ left: `${prog * 100}%` }}>🚆</div></div>
        <div className={`seg seg2 ${onward ? "done" : ""}`} />
        <div className="stop" style={{ left: "0%" }} /><div className="stop" style={{ left: "50%" }} /><div className="stop" style={{ left: "100%" }} />
      </div>
      <div className="row between stations">
        <div><b>{trip.names?.[trip.origin] || trip.origin}</b><div className="small muted">Dep {hhmm(leg.dep)}</div></div>
        <div className="center"><b>{trip.names?.[trip.interchange] || trip.interchange}</b><div className="small muted">Sched {hhmm(leg.sched_arr)} · ETA {hhmm(trip.risk?.eta)}</div></div>
        <div className="right"><b>{trip.names?.[trip.destination] || trip.destination}</b><div className="small muted">{planRow ? <>Arr {hhmm(planRow.arr)}{dayMark(planRow.arr, leg.dep)}</> : "—"}</div></div>
      </div>
    </section>
  );
}

function Tile({ label, value, sub, color }) {
  return (
    <div className="tile">
      <div className="small muted">{label.toUpperCase()}</div>
      <div className="tilev" style={{ color }}>{value}</div>
      <div className="tiny muted">{sub}</div>
    </div>
  );
}

function AgentLine({ name, text }) {
  if (!text) return null;
  return <div className="agent"><div className="tiny accent">{name.toUpperCase()}</div><div className="small">{text}</div></div>;
}

function Concierge({ trip, lang }) {
  const it = trip.itinerary;
  const [q, setQ] = useState("");
  const [ans, setAns] = useState(null);
  const [copied, setCopied] = useState(false);
  if (!it) return null;
  const ask = async () => {
    setAns({ answer: "Thinking…" });
    try { setAns(await api.ask(trip.trip_id, q)); } catch (e) { setAns({ answer: e.message }); }
  };
  return (
    <section className="card">
      <div className="step">DELAY CONCIERGE</div>
      <h2>{it.free_min >= 15 ? `${Math.floor(it.free_min / 60) ? Math.floor(it.free_min / 60) + "h " : ""}${it.free_min % 60} min to spare at ${it.station_name}` : `Tight connection at ${it.station_name}`}</h2>
      <div className="small muted">Start heading to the platform by <b className="accent">{it.return_by}</b> (includes a {it.return_buffer_min} min buffer, larger in fog).</div>
      <ol className="itin">
        {it.items.map((i, k) => (
          <li key={k} className={i.kind}>
            <span className="time">{i.start}–{i.end}</span>
            <div><b>{i.title}</b><div className="tiny muted">{i.detail}</div></div>
          </li>
        ))}
      </ol>
      <ul className="tips">{it.tips.map((t, k) => <li key={k} className="small">{t}</li>)}</ul>
      <div className="family">
        <div className="tiny muted">DRAFT MESSAGE TO FAMILY</div>
        <div className="small">{lang === "hi" ? it.family_message_hi : it.family_message}</div>
        <button className="small-btn" onClick={() => { navigator.clipboard?.writeText(lang === "hi" ? it.family_message_hi : it.family_message); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>{copied ? "Copied" : "Copy"}</button>
      </div>
      <div className="row gap ask">
        <input placeholder="Ask the concierge, e.g. 'I'm with my mother, where can we sit?'" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && q && ask()} />
        <button disabled={!q} onClick={ask}>Ask</button>
      </div>
      {ans && <div className="small answer">{ans.answer}{ans.source && <div className="tiny muted">via {ans.source}</div>}</div>}
      <div className="tiny muted">{it.disclaimer}</div>
    </section>
  );
}

function Controls({ trip, busy, onNext, onSend, onReset, last, total, onLive, playing, setPlaying }) {
  const [delay, setDelay] = useState(60);
  const [vis, setVis] = useState(150);
  const [cancel, setCancel] = useState("");
  const [transfer, setTransfer] = useState(trip.passenger.transfer_min);
  const open = trip.alternatives.filter((a) => a.status === "open");
  const cursor = trip.replay?.cursor ?? 0;
  const ended = trip.status === "ended";
  return (
    <section className="card">
      <div className="step">EVENTS</div>
      {trip.replay && (
        <div className="row gap">
          <button className="primary" disabled={busy || ended || cursor >= total} onClick={onNext}>
            {cursor >= total || ended ? "Replay finished" : `Next replay event (${cursor + 1}/${total})`}
          </button>
          <button disabled={ended || cursor >= total} onClick={() => setPlaying(!playing)}>{playing ? "Pause" : "Auto-play"}</button>
          <button disabled={busy} onClick={onReset}>New trip</button>
        </div>
      )}
      {last && <div className={`small lastres ${last.outcome}`}><b>{last.outcome.replace("_", " ")}</b>: {last.summary}{last.latency_ms != null && <span className="muted"> · {last.latency_ms} ms</span>}</div>}
      <details open={!trip.replay && trip.mode !== "live"}>
        <summary className="small">{trip.mode === "live" ? "Report manually (if live data is missing or wrong)" : "Inject an event (as a live feed would)"}</summary>
        <div className="inject">
          <div className="row gap"><span className="small">Inbound delay</span><input type="number" value={delay} onChange={(e) => setDelay(Number(e.target.value))} /><button disabled={busy || ended} onClick={() => onSend({ type: "train_status", source: "train", payload: { train_id: trip.legs.inbound.train_id, delay_min: delay } })}>Send</button></div>
          <div className="row gap"><span className="small">Visibility (m)</span><input type="number" value={vis} onChange={(e) => setVis(Number(e.target.value))} /><button disabled={busy || ended} onClick={() => onSend({ type: "weather", source: "weather", payload: { station: trip.interchange, visibility_m: vis } })}>Send</button></div>
          <div className="row gap"><span className="small">Cancel</span>
            <select value={cancel} onChange={(e) => setCancel(e.target.value)}><option value="">choose train</option>{open.map((a) => <option key={a.train_id} value={a.train_id}>{a.train_id}</option>)}</select>
            <button disabled={busy || ended || !cancel} onClick={() => onSend({ type: "cancellation", source: "service", payload: { train_id: cancel } })}>Send</button></div>
          <div className="row gap"><span className="small">Transfer (min)</span><input type="number" value={transfer} onChange={(e) => setTransfer(Number(e.target.value))} /><button disabled={busy || ended} onClick={() => onSend({ type: "preference", source: "passenger", payload: { transfer_min: transfer } })}>Update</button></div>
          <div className="row gap">{trip.mode !== "live" && <button disabled={busy || ended} onClick={() => onSend({ type: "clock", source: "clock", at: new Date(new Date(trip.clock).getTime() + 15 * 60000).toISOString() })}>+15 min clock</button>}
            <button disabled={busy || ended} onClick={() => onSend({ type: "arrived", source: "train", payload: { train_id: trip.legs.inbound.train_id, station: trip.interchange } })}>Inbound arrived now</button></div>
          <div className="row gap"><button disabled={busy || ended} onClick={onLive}>Fetch live visibility (Open-Meteo)</button></div>
          {!trip.replay && <button onClick={onReset}>New trip</button>}
        </div>
      </details>
    </section>
  );
}

function Listen({ trip }) {
  const [state, setState] = useState("");
  const play = async (lang) => {
    setState(lang === "hi" ? "तैयार हो रहा है…" : "Preparing…");
    try {
      const r = await api.speak(trip.trip_id, lang);
      const audio = new Audio(`data:audio/mpeg;base64,${r.audio_b64}`);
      audio.onended = () => setState("");
      await audio.play();
      setState(lang === "hi" ? "चल रहा है" : "Playing");
    } catch (e) { setState(e.message); }
  };
  return (
    <div className="row gap">
      <button className="small-btn" onClick={() => play("en")}>Listen</button>
      <button className="small-btn" onClick={() => play("hi")}>सुनें (Hindi)</button>
      {state && <span className="tiny muted">{state}</span>}
    </div>
  );
}

function ShareCard({ trip }) {
  const [token, setToken] = useState(trip.share_token);
  const [notify, setNotify] = useState(trip.notify);
  const [email, setEmail] = useState("");
  const [msg, setMsg] = useState("");
  const link = token ? `${window.location.origin}/?share=${token}` : null;
  const makeLink = async () => { try { setToken((await api.share(trip.trip_id)).share_token); } catch (e) { setMsg(e.message); } };
  const copy = async () => { try { await navigator.clipboard.writeText(link); setMsg("Link copied."); } catch { setMsg(link); } };
  const subscribe = async () => { try { setNotify((await api.notify(trip.trip_id, email)).notify); setMsg(""); } catch (e) { setMsg(e.message); } };
  const check = async () => { try { setNotify((await api.notifyStatus(trip.trip_id)).notify); } catch (e) { setMsg(e.message); } };
  const label = { pending_confirmation: "check your inbox and click Confirm subscription", confirmed: "confirmed", local: "local mode (not sent)", not_subscribed: "not subscribed" };
  return (
    <section className="card">
      <div className="step">SHARE &amp; ALERTS</div>
      <div className="row gap">
        {link ? <><input readOnly value={link} onFocus={(e) => e.target.select()} /><button className="small-btn" onClick={copy}>Copy</button>
          <a className="small-btn" href={link} target="_blank" rel="noreferrer">Open</a></>
          : <button className="small-btn" onClick={makeLink}>Create family tracking link</button>}
      </div>
      <div className="tiny muted">Read-only page for family: where the traveller is, the connection, and the message. No controls, no email shown.</div>
      <TelegramButton trip={trip} />
      {notify ? (
        <div className="small">Email alerts to {notify.email}: <b>{label[notify.status] || notify.status}</b>
          {notify.status === "pending_confirmation" && <button className="small-btn" onClick={check}>I confirmed</button>}</div>
      ) : (
        <div className="row gap"><input type="email" placeholder="Email for alerts" value={email} onChange={(e) => setEmail(e.target.value)} />
          <button className="small-btn" disabled={!email} onClick={subscribe}>Send me alerts</button></div>
      )}
      {msg && <div className="tiny muted">{msg}</div>}
    </section>
  );
}

function ShareView({ token }) {
  const [v, setV] = useState(null);
  const [err, setErr] = useState("");
  const [lang, setLang] = useState("en");
  useEffect(() => {
    const load = () => api.shareView(token).then((x) => { setV(x); setErr(""); }).catch((e) => setErr(e.message));
    load();
    const id = setInterval(load, 60000);
    return () => clearInterval(id);
  }, [token]);
  if (err) return <div className="app"><div className="error">{err}</div></div>;
  if (!v) return <div className="app"><section className="card">Loading journey…</section></div>;
  const st = v.stations, inb = v.inbound, c = v.connection;
  const where = v.status === "ended" ? `Reached ${st.destination.name}.`
    : v.onboard ? `On board ${c?.name} to ${st.destination.name}.`
    : inb.arrived_at ? `Reached ${st.interchange.name} at ${hhmm(inb.arrived_at)}, waiting for the connection.`
    : `On ${inb.name}${inb.near ? `, near ${inb.near}` : ""}. Expected at ${st.interchange.name} around ${hhmm(inb.eta)}${inb.delay_min ? ` (${inb.delay_min > 0 ? "+" : ""}${Math.round(inb.delay_min)} min)` : ""}.`;
  return (
    <div className="app share">
      <header className="top">
        <div><span className="brand">FOG GUARD</span><span className="crumb">/ FAMILY VIEW</span></div>
        <div className="row gap">
          <button className="small-btn" onClick={() => setLang(lang === "en" ? "hi" : "en")}>{lang === "en" ? "हिंदी" : "English"}</button>
          {v.mode === "live" && <span className="pill livepill">● LIVE</span>}
          <span className="pill clock">Updated {hhmm(v.updated)} IST</span>
        </div>
      </header>
      <section className="card">
        <h1>{v.passenger}'s journey to {st.destination.name}</h1>
        <p className="big-line">{where}</p>
        {c && !v.onboard && v.status !== "ended" && (
          <p>Connection: <b>{c.name}</b>{c.from && c.from !== st.interchange.code ? ` from ${c.from}` : ""} at <b>{hhmm(c.dep)}</b>, arriving {st.destination.name} around <b>{hhmm(c.arr)}</b>{v.replanned ? " (changed because of delays)" : ""}.</p>
        )}
        {v.fog && v.fog.level !== "clear" && <p className="warn">{v.fog.source === "forecast" ? "Fog forecast" : "Fog"} at {st.interchange.name}: {v.fog.visibility_m} m visibility ({v.fog.level}).</p>}
        {v.family_message && <div className="alert"><div className="tiny muted">MESSAGE</div>{lang === "hi" && v.family_message_hi ? v.family_message_hi : v.family_message}</div>}
        {v.telegram_url && <p><a className="small-btn tg" href={v.telegram_url} target="_blank" rel="noreferrer">Get these updates on Telegram</a></p>}
        <div className="tiny muted">This page refreshes every minute. Times are estimates; FogGuard never books or cancels tickets.</div>
      </section>
    </div>
  );
}

function LivePanel({ trip, busy, onRefresh }) {
  const lv = trip.live || {};
  const st = lv.last || {};
  return (
    <section className="card">
      <div className="row between">
        <div className="step">LIVE FEED · {lv.provider}</div>
        <button className="small-btn" disabled={busy || trip.status === "ended"} onClick={onRefresh}>Refresh now</button>
      </div>
      <div className="small">
        {st.state === "not_started" ? `${trip.legs.inbound.train_id} has not started yet.`
          : st.state === "arrived" ? `${trip.legs.inbound.train_id} reached ${trip.names?.[trip.interchange]}.`
          : st.current?.name ? `${trip.legs.inbound.train_id} last seen near ${st.current.name}${st.delay_min != null ? `, ${st.delay_min >= 0 ? "+" : ""}${Math.round(st.delay_min)} min` : ""}${st.ts ? ` (${hhmm(st.ts)})` : ""}.`
          : "Waiting for the first running-status report."}
      </div>
      {st.platform && !trip.world.inbound_arrived_at && <div className="small">Expected on <b>platform {st.platform}</b> at {trip.names?.[trip.interchange]} (check station boards).</div>}
      {lv.error && <div className="small bad">{lv.error}</div>}
      <div className="tiny muted">
        {lv.last_poll ? `Last checked ${hhmm(lv.last_poll)} · ` : ""}{lv.next_poll_note || ""}{lv.polls != null ? ` · ${lv.polls} live checks` : ""}
      </div>
      <div className="tiny muted">Checks every 40 → 20 → 10 min as the train nears {trip.names?.[trip.interchange]}; weather every 20 min. The server keeps watching when this page is closed.</div>
    </section>
  );
}

function Evaluation() {
  const [ev, setEv] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => { api.evaluation().then(setEv).catch((e) => setErr(e.message)); }, []);
  if (err) return <div className="error">{err}</div>;
  if (!ev) return <section className="card">Running {300} simulated journeys…</section>;
  const rows = [
    ["Missed connections", (x) => `${(x.missed_connection_rate * 100).toFixed(1)}% (${x.missed_connections})`, "lower"],
    ["Avg. extra wait vs best possible", (x) => `${x.avg_extra_wait_min} min`, "lower"],
    ["Alerts per trip", (x) => x.alerts_per_trip, ""],
    ["First alert lead time (trips needing a change)", (x) => (x.avg_alert_lead_min == null ? "—" : `${x.avg_alert_lead_min} min before arrival`), "higher"],
    ["Replanning latency (decision engine)", (x) => (x.avg_replan_latency_ms == null ? "—" : `${x.avg_replan_latency_ms} ms`), "lower"],
  ];
  const ratio = ev.baseline.missed_connection_rate / Math.max(ev.fogguard.missed_connection_rate, 1e-9);
  return (
    <section className="card">
      <div className="step">EVALUATION · {ev.n_trips} SIMULATED JOURNEYS · {Math.round(ev.fog_share * 100)}% FOG DAYS</div>
      <h2>FogGuard vs timetable baseline: {ratio.toFixed(1)}× fewer missed connections</h2>
      <table>
        <thead><tr><th>Metric</th><th>FogGuard</th><th>Baseline (point ETA + 15 min)</th></tr></thead>
        <tbody>{rows.map(([label, f]) => (
          <tr key={label}><td>{label}</td><td className="accent">{f(ev.fogguard)}</td><td>{f(ev.baseline)}</td></tr>
        ))}</tbody>
      </table>
      <div className="tiny muted">{ev.note} Trade-off: FogGuard picks safer, slightly later trains when data is uncertain.</div>
    </section>
  );
}
