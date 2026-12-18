# FogGuard AI: Predict. Plan. Adapt.

You're taking two trains home and the first one is running late in fog. FogGuard watches both legs of the journey and estimates the risk of missing the connection as train, weather and passenger events arrive. When the risk gets too high it recommends the next safe train, and its **Delay Concierge** agent plans how to use the waiting time at the interchange.

Built for **AWS Winter Hacks 2026 (Fog Mode)**. Demo corridor: Jaipur → New Delhi → Chandigarh.

> The timetable, station guide and delay model are **illustrative**. FogGuard never books or cancels tickets; verify services on NTES or at the station enquiry.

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

## Data sources (planned / partial)

Open-Meteo (live visibility, wired in), Indian Railways delay data on Hugging Face and the Indian Railway Data timetable on GitHub (for delay distributions and real timetables), RailRadar/RailCore (live train feeds, adapter slot via EventBridge), NTES (manual verification).
