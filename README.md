# FogGuard AI: Predict. Plan. Adapt.

You're taking two trains home and the first one is running late in fog. FogGuard watches both legs of the journey and estimates the risk of missing the connection as train, weather and passenger events arrive. When the risk gets too high it recommends the next safe train, and its **Delay Concierge** agent plans how to use the waiting time at the interchange.

Built for **AWS Winter Hacks 2026 (Fog Mode)**. Two modes:

- **Live journey**: pick any three stations in India and real trains. FogGuard tracks the first train's running status (RailRadar), the fog at the change station (Open-Meteo) and replans the second leg in real time.
- **Demo replay**: the scripted Jaipur → New Delhi → Chandigarh fog storyboard on an illustrative timetable.

> Live positions are crowd-sourced and can lag; FogGuard never books or cancels tickets. Verify services on NTES or at the station enquiry.

## What it does

| Event | Agent response |
|---|---|
| Inbound / outbound delay | Recompute P(miss). Keep the original connection while it's viable; revert to it if the delay recovers. |
| Fog worsens or data goes stale | Uncertainty (σ) grows with low visibility and with report age, so stale data raises the risk on its own. |
| Platform transfer or preference change | Apply the new buffer and rerank. |
| Recommended train cancelled | Invalidate the plan, replan, publish plan v+1, one alert. |
| Duplicate / out-of-order report | Ignored (per-event id, per-source timestamps). |
| No feasible option | Say why and point to official service information. |
| Destination reached | End monitoring. |

**Risk model:** `P(miss) = P(A + T > D)`, with A ~ Normal(scheduled + delay, σ), σ = 8 + fog term + 0.5 × report-age (min), T = passenger transfer time, D = onward departure (plus its own delay).

**Alert discipline:** notify only when the recommendation changes, the risk band rises (low <30% ≤ medium <70% ≤ high), or no option remains. Replaying the demo story sends exactly two alerts.

## Agents (Strands Agents + Amazon Bedrock)

| Agent | Tools | Role |
|---|---|---|
| Monitor | `get_journey_state`, `get_connection_risk` | Explains risk and data freshness |
| Replan | + `rank_alternatives` | Explains the recommendation and backup |
| Delay Concierge | `plan_wait_time`, `station_facilities`, `rank_alternatives` | Plans the wait (food, lounge, retiring room, stepping out) with a fog-aware "start heading back by" deadline, drafts a family message, answers questions |

Times, probabilities and the choice of train come from deterministic tools (`risk.py`, `routing.py`, `concierge.py`). The agents call those tools and explain the results; they never invent times. Without Bedrock access the same fields are filled by templates, so the demo runs fully offline.

## More features

- **Evaluation vs a timetable baseline** (`GET /eval`, dashboard "Evaluation" button). 300 simulated journeys with patchy, noisy, duplicated and out-of-order reports: FogGuard misses 1.3% of connections against the baseline's 5.7% (4.4× fewer) and warns about 20 min earlier. The cost is about 7 min of extra waiting on average.
- **Two replay scenarios:** `fog_demo` (the storyboard: fog, missed connection, replan, cancellation) and `recovery` (the delay recovers, so FogGuard reverts to the original train without flip-flopping).
- **Auto-play** for recording the demo video, plus a deep link: `/?scenario=fog_demo&step=3&lang=hi&eval=1`.
- **Live weather:** the "Fetch live visibility" button and the scheduler pull current visibility at New Delhi from Open-Meteo.
- **Hindi:** alerts, plan reasons and the family message in Hindi; SNS can send Hindi first.
- **Report:** [`docs/FogGuard_AI_Report.pdf`](docs/FogGuard_AI_Report.pdf) explains what was built and which AWS services are used.

## Architecture

```
React dashboard (Amplify) ──HTTP──► API Gateway ─► Lambda api_handler ─┐
Train / weather feeds ──► EventBridge bus (fogguard-feeds) ─► Lambda feed_handler ──┤──► engine.process_event
EventBridge Scheduler (5 min) ─► Lambda scheduler_handler (+ Open-Meteo visibility) ┘        │
                                                                                         ├─ DynamoDB  (trip state, optimistic lock on rev)
                                                                                         ├─ SNS       (alerts)
                                                                                         ├─ Bedrock   (Strands agents)
                                                                                         └─ CloudWatch (logs)
```

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt pytest
cd frontend && npm install && npm run build && cd ..
.venv/bin/python backend/local_server.py        # http://localhost:8787
```

Choose **Replay: fog demo**, press **Start monitoring**, then **Next replay event**. To use the Bedrock agents locally, run with AWS credentials and `FOGGUARD_LLM=bedrock FOGGUARD_MODEL_ID=<model or inference profile> AWS_REGION=<region>`.

Tests: `cd backend && ../.venv/bin/python -m pytest -q`

## Deploy to AWS

**Live demo:** https://main.d1vc7cp6x426bs.amplifyapp.com (API: https://fuudk7xnyf.execute-api.us-east-1.amazonaws.com/api/health)

Prerequisites: AWS CLI signed in (`aws login`), SAM CLI, Python 3.12, Node 18+. Bedrock serverless models are enabled automatically on first call.

```bash
sam build
sam deploy                      # settings saved in samconfig.toml (stack fogguard, us-east-1)
./scripts/deploy_frontend.sh    # builds the dashboard with VITE_API_URL and publishes it to Amplify Hosting
python backend/scripts/smoke_aws.py  # live check: API, DynamoDB, EventBridge feed -> replan (needs boto3 "botocore[crt]")
```

`deploy_frontend.sh` reads `ApiUrl` from the stack outputs, builds `frontend/dist`, and does an Amplify manual deploy (create-deployment → upload zip → start-deployment). Remove everything with `sam delete --stack-name fogguard` and `aws amplify delete-app --app-id <id>`.

Push a live feed event:

```bash
aws events put-events --entries '[{"EventBusName":"fogguard-feeds","Source":"fogguard.feeds","DetailType":"train_status","Detail":"{\"trip_id\":\"<id>\",\"event\":{\"type\":\"train_status\",\"source\":\"train\",\"payload\":{\"train_id\":\"IN-0545\",\"delay_min\":60}}}"}]'
```

## Repository

```
backend/fogguard/   engine (orchestrator), risk, routing, concierge, agents (Strands), store (DynamoDB), notifier (SNS), live (Open-Meteo), api (Lambda handlers)
backend/fogguard/data/  illustrative timetable, station guide, replay fixture
backend/tests/      pytest suite (risk, routing, engine policy, concierge, API)
frontend/           React + Vite dashboard
template.yaml       AWS SAM stack
```

## Alerts, fog forecast and family link

- **Email alerts (Amazon SNS)**: add an email when starting a trip (or later on the dashboard). FogGuard subscribes it to the alerts topic with a filter policy `{"recipient": [email]}` and tags every alert with that attribute, so each person only gets their own trip's alerts. AWS sends a one-time confirmation email first. Emails are masked in every API response.
- **Fog forecast**: the Open-Meteo call also returns hourly visibility for the next 36 hours. When the first train is more than 45 minutes from the change station, FogGuard uses the forecast fog at its expected arrival time (worst value within ±1 h) to size the uncertainty, and sends one "Fog expected at arrival" alert if thick or dense fog is forecast.
- **Family tracking link**: every trip gets a random share token. `/?share=<token>` is a read-only page with where the traveller is, the connection, fog, and the family message in English or Hindi. It refreshes every minute and shows no email or controls.

## Fog ahead, arrival fan chart and fog planner

- **Fog ahead of the train** (`fogmodel.py`): in dense fog Indian Railways loco pilots run at restricted speed (commonly about 60 km/h), so it is the foggy *track ahead* that turns fog into delay. For live trips FogGuard takes the remaining route from RailRadar, asks Open-Meteo (one call, up to 10 points) for the forecast visibility at each point *at the time the train will pass it*, and adds the slowdown (dense < 200 m → 60 km/h, thick < 500 m → 75 km/h, against the timetable speed of each segment) to the ETA. Planning assumptions, not official section limits.
- **Route fog map**: the route to the change station on an **Amazon Location Service** map (MapLibre, browser API key restricted to the app's origins), with fog-coloured stretches, forecast visibility at each point and the train's position. Falls back to an SVG map without a key.
- **Arrival fan chart**: for every option, when you would actually reach the destination if you aim for that train and take the next one when you miss it. Exact under the same Normal(ETA, σ) model: with p_k = P(make train k), P(final = k) = p_k − max(p_j, j earlier). Shows the median and 90% arrival.
- **Fog planner** (`planner.py`, `GET /api/planner`): before booking, for every first-leg train on a date, forecast fog along the way and at the change station (one Open-Meteo call), expected fog delay, the safest connection after it, its miss risk and median arrival, plus a 48-hour fog strip for the change station. "Track this" starts live monitoring for that pair.

## Voice, operations and convenience

- **Voice briefing (Amazon Polly)**: "Listen" / "सुनें" on the plan card reads the current situation aloud with the neural voice *Kajal* in Indian English or Hindi: ETA, platform, fog, the train to take and when to be back. The script comes from the same deterministic state as the dashboard (`voice.py`).
- **CloudWatch dashboard and alarms**: the stack creates a `FogGuard` dashboard (Lambda invocations and errors, API latency and 4xx/5xx, SNS alerts, DynamoDB writes, and a log table of recent decisions) plus alarms on API 5xx and on scheduler failures. Link in the `DashboardUrl` stack output.
- **Arrival platform**: taken from RailRadar's route data for the change station, shown in the live panel and spoken in the briefing.
- **Connection buffer**: the train picker shows how much slack each connection leaves after the first train's arrival and transfer, and flags ones under 30 minutes as tight in fog.
- **Recent trips**: trips started on a device are listed on the setup screen and can be reopened.

## FogGuard on Telegram, escape by road, and a model that grades itself

- **Alerts you can answer (Telegram).** Tap *Alerts on Telegram* on a trip and the bot is linked to it. Every alert
  arrives as a message with buttons (take the new train, take the backup, road option, family link) plus a spoken
  voice note from Amazon Polly in English or Hindi. A button press goes back to `POST /telegram/webhook`
  (checked with Telegram's secret-token header) and is applied as an ordinary engine event, so it is logged in the
  decision history like any other decision. Family members open the watch link from the family page and get the
  same updates without the buttons. Commands: `/status /road /voice /hindi /score /stop`.
- **Escape by road (Amazon Location Service).** When the train plan is bad, FogGuard routes a taxi from the change
  station to the destination with Amazon Location `CalculateRoutes`. It then forecasts fog along that highway at the
  hour you would drive it and slows those stretches (about 35 km/h in dense fog, 50 km/h in thick fog). It compares
  the door-to-door arrival and a rough fare with the train plan's median arrival. It says *Take the road*,
  *Road is faster, but risky* (dense fog at night) or *Stay with the train*. It is shown automatically when the
  risk is high.
- **FogGuard grades itself, and learns.** Every prediction (ETA, uncertainty, miss risk, fog delay, and RailRadar's
  own prediction at the same moment) is logged. When the train reaches the change station, all of them are scored:
  arrival error, whether the real time fell inside the 80% band, Brier score of the miss risk, and FogGuard against
  RailRadar. Real outcomes (live trips, and back-tests on real finished runs via `/grading/backtest`) tune two
  numbers used for live trips: the uncertainty scale and the fog-slowdown scale. Both are shrunk towards 1.0 and
  clamped, so one odd night can't swing the model. Replays are scored but never used for learning. See *Track record*
  in the app or `GET /scoreboard`.

Setting up the bot once: create a bot with @BotFather and store its token yourself (never in code):

```bash
read -s "TG?Bot token: " && aws ssm put-parameter --name /fogguard/telegram-bot-token --type SecureString --value "$TG" --overwrite; unset TG
curl -X POST "$API_URL/telegram/setup"
```

## Live mode

- **Stations**: the open Indian Railways dataset ([datameet/railways](https://github.com/datameet/railways), CC0) compiled into `backend/fogguard/data/stations.json` by `scripts/build_stations.py` (8,697 stations with coordinates, ranked by how many trains halt there).
- **Trains between stations** and **live running status**: [RailRadar](https://railradar.in/docs) (`/v1/trains/between/{from}/{to}`, `/v1/trains/{number}/live`). Searches are cached for 6 hours.
- **Polling** (`livetrip.py`): the scheduler Lambda checks each live trip every 5 minutes, but calls RailRadar only when due: every 40 min when the inbound train is 3 h+ away, 20 min within 3 h, 10 min within the last hour, starting 20 min before departure and stopping once it reaches the change station. Weather every 20 min. A daily budget (`RailDailyBudget`, default 15 calls) protects the free tier (500/month).
- **The API key** lives in SSM Parameter Store, never in code or the template:

```bash
read -s RR_KEY && aws ssm put-parameter --name /fogguard/railradar-api-key --type SecureString --value "$RR_KEY" && unset RR_KEY
```

The Lambdas pick it up within a minute; `GET /api/rail/status` shows whether it is configured and how much budget is left. Without a key, live search returns a clear 503 and demo mode keeps working.

## Data sources

Open-Meteo (live visibility, wired in), Indian Railways delay data on Hugging Face and the Indian Railway Data timetable on GitHub (for delay distributions and real timetables), RailRadar/RailCore (live train feeds, adapter slot via EventBridge), NTES (manual verification).
