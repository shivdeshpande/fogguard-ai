const BASE = (import.meta.env.VITE_API_URL || "/api").replace(/\/$/, "");

async function call(method, path, body) {
  const res = await fetch(BASE + path, {
    method,
    headers: body ? { "content-type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

export const api = {
  health: () => call("GET", "/health"),
  timetable: () => call("GET", "/timetable"),
  createTrip: (spec) => call("POST", "/trips", spec),
  getTrip: (id) => call("GET", `/trips/${id}`),
  sendEvent: (id, ev) => call("POST", `/trips/${id}/events`, ev),
  replayNext: (id) => call("POST", `/trips/${id}/replay/next`),
  scenarios: () => call("GET", "/scenarios"),
  evaluation: () => call("GET", "/eval"),
  liveWeather: (id) => call("POST", `/trips/${id}/live/weather`),
  ask: (id, question) => call("POST", `/trips/${id}/ask`, { question }),
  stations: (q) => call("GET", `/stations?q=${encodeURIComponent(q)}`),
  between: (from, to, date) => call("GET", `/trains/between?from=${from}&to=${to}&date=${date}`),
  onward: (from, to, arrival) => call("GET", `/trains/onward?from=${from}&to=${to}&arrival=${encodeURIComponent(arrival)}`),
  railStatus: () => call("GET", "/rail/status"),
  planner: (from, via, to, date, transfer) => call("GET", `/planner?from=${from}&via=${via}&to=${to}&date=${date}&transfer=${transfer}`),
  notify: (id, email) => call("POST", `/trips/${id}/notify`, { email }),
  notifyStatus: (id) => call("GET", `/trips/${id}/notify`),
  share: (id) => call("POST", `/trips/${id}/share`),
  speak: (id, lang) => call("POST", `/trips/${id}/speak`, { lang }),
  shareView: (token) => call("GET", `/share/${token}`),
  refresh: (id, force = true) => call("POST", `/trips/${id}/refresh`, { force }),
  road: (id) => call("GET", `/trips/${id}/road`),
  telegram: (id) => call("POST", `/trips/${id}/telegram`),
  scoreboard: () => call("GET", "/scoreboard"),
  backtest: (train, date, station) => call("GET", `/grading/backtest?train=${encodeURIComponent(train)}&date=${date}&station=${encodeURIComponent(station)}`),
};
