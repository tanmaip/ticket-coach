# Pipeline

Ticket Coach turns one drive into a short report of possible tickets and good habits. It runs in four stages. Each stage reads only the stage before it, writes its own folder, and can be rerun on its own.

1. **Raw** (`01_raw/`): files exactly as a device delivered them: phone app, dashcam, OBD or vehicle data. Never modified.
2. **Enriched** (`02_enriched/`): facts about each place and moment, never judgments about the driving: posted speed limit and its source, road type and lanes, stop signs and signals, school and work zones, city and county from US Census boundaries, likely agency and court, hourly weather, sun position and glare.
3. **Events** (`03_events/`): plain, testable rules turn the enriched trip into violations, risk factors and good habits, each with metrics, confidence, context and weight. No network or AI calls. A review step lets the driver confirm or dismiss doubtful events before they count.
4. **Report** (`04_report/`): an HTML and PDF trip report. Code decides every number and event; an AI model writes only the coaching lines.

Each trip lives in `trips/<trip_id>/` with one folder per stage and a `status.json` recording which stages ran, when, and with which config. Every threshold is in `config/thresholds.yaml`.

## Commands

- `tripcoach import <folder>`: create a trip from raw files
- `tripcoach enrich | detect | review | report <trip_id>`: run one stage
- `tripcoach run <trip_id>`: all stages, skipping ones that are up to date
- `tripcoach status`: which stages are done or stale
- `tripcoach open <trip_id> [enriched | events | report | pdf]`: view a stage in the browser

Data sources: OpenStreetMap (speed limits, roads, schools), US Census TIGER/Line (city and county), Open-Meteo (hourly weather), NOAA solar equations (sun position). Map and boundary lookups are cached locally.

Coverage: v0.1.0 covers Texas only. Trips in other states run, but the jurisdiction and offense mapping is Texas-specific. Other states are planned.
