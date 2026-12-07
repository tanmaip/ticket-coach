# Ticket Coach

**Possible tickets on this drive, what you did well, and how to avoid the rest next time.**

An open framework for turning everyday driving data into plain-language coaching about traffic violations and good driving habits. It starts with Texas. By Tanmai Potluri.
New here? Read the product case study: the problem, key decisions, and what I learned. https://github.com/tanmaip/ticket-coach/blob/main/docs/case-study.md

## The idea

Most driver-scoring tools give you a number from 0 to 100. A number doesn't tell you what to change. This project takes a different approach:

- **No score.** Each trip produces a short report of moments that could have led to a ticket, each with a confidence label, the likely offense, and the likely agency and court for that place.
- **Good habits count too.** Slowing for an active school zone or holding the limit is called out, so the report reads like a coach, not a penalty.
- **Honest about limits.** Every report says what was checked, what couldn't be checked on that trip, and why.
- **Source-agnostic.** A phone, a dashcam or vehicle data can all feed the same pipeline. Each source unlocks different checks.
- **Code detects, AI explains.** Detection is plain, testable Python. The language model only explains the results. It never invents a violation.

## How it works

1. **Collect.** A data collector records GPS, motion, and optionally a driver camera and a road camera. The reference iPhone collector will be released separately. Any source that follows the trip data contract works today.
2. **Enrich.** Each point and road segment gets facts about the world, never judgments: posted speed limit and its source, road type, stop signs and signals, school and work zones, city and county from US Census boundaries, likely agency and court, hourly weather, sun position and glare. Every value records its source and confidence; missing values stay empty.
3. **Detect.** Plain, testable Python rules turn the enriched trip into violations, risk factors and good habits, each with metrics, confidence, context and weight. No network or AI calls.
4. **Review.** The driver confirms or dismisses doubtful events, such as a guessed school zone or an unverified phone detection, before they count.
5. **Report.** A one-page HTML and PDF trip report (two pages at most): map, possible tickets grouped by type, up to two good habits, and how to avoid each issue. Code decides every number; an AI model writes only the coaching lines.

Each stage writes its own folder under `trips/<trip_id>/` and can be rerun on its own. Every threshold lives in `config/`.

## Violations and signals (Texas)

| Violation | Signals needed | Phone | Dashcam | Vehicle data |
| --- | --- | --- | --- | --- |
| Speeding | Speed, posted limit | Yes (with map limit) | Yes | Yes |
| School or work zone speeding | Speed, zone, active times | Possible | Possible | Possible |
| Rolling stop or ran stop sign | Stop location, speed, stop confirmation | Partial | Yes | Partial |
| Red light, right on red | Signal state, speed, turn | Partial (road camera) | Yes | No |
| Following too closely | Lead-vehicle distance | Partial | Yes | Partial |
| Handheld phone use | Phone in hand | Partial (unverified) | Yes | No |
| No seat belt | Belt state | Partial | Yes | Yes |
| Failure to signal | Turn signal state | No | Rarely | Yes |
| Failure to yield, improper passing, impairment | Other road users, judgment | No | No | No |

The report names the likely offense and court, not a fine: fine schedules vary by court in Texas and are not included yet. The full Texas catalog, with detection metrics and context factors for each offense, is in [docs/catalog-texas.md](docs/catalog-texas.md).

## Confidence rules

- **High:** only speeding against a confirmed or well-matched posted limit.
- **Medium:** camera-confirmed events, or limits inferred from neighboring road sections.
- **Low:** unverified detectors or default limits. These are worded as "possible".

## Risk factors: harsh driving in context

Harsh acceleration, braking and cornering are not violations, and on their own they are not treated as faults. A cut-in or a sudden stop ahead isn't the driver's fault.

- **On their own:** detected and kept in the event files, but left out of the trip report.
- **With a possible ticket:** shown inside that ticket's card and raising its weight. Examples: a hard acceleration that carries the driver over the limit, hard braking after following too closely or speeding, or cornering while speeding or with the phone in hand.
- **Cleared by context:** when the road camera sees a cut-in, hard braking is not held against the driver.

## Status

| Part | State |
| --- | --- |
| Phone collector (iOS) | Working prototype; to be released separately |
| Enrichment (maps, jurisdiction, weather, sun) | Built and tested on real trips; v1 fields frozen |
| Event detection | Built; tuning unverified detectors and school-zone rules |
| Driver review step | Built (local web page, or `--cli` in the terminal) |
| Trip report (HTML and PDF) | Built; one page for a typical trip, two at most |
| Routine-route reminders | Planned for the second release |

This is an early prototype. Detection has not been validated at scale. It is not legal advice, and it can't tell you whether you would actually be ticketed. v0.1.0 covers Texas only: trips in other states run, but the jurisdiction and offense mapping is Texas-specific.

## Privacy

Trip data stays on your machine. The demo trip planned for `samples/` will start and end at public landmarks, hide the first and last 500 m, and include no video; any events added for demonstration are marked synthetic. Never commit your own raw trips.

## Repo layout

- `docs/`: pipeline, trip data contract, events format, report format and the Texas catalog
- `config/`: thresholds, school hours, confirmed zones, jurisdiction rules, offenses and report settings
- `tripcoach/`: the `tripcoach` command and its stages (import, enrich, detect, review, report)
- `pipeline/`, `trip_analysis/`: map matching and enrichment, and the raw-file loader and data-quality checks
- `templates/`: the trip report template
- `tests/`: the test suite (no network; fixtures included)
- `samples/`: placeholder; a demo trip and its report arrive in v0.2
- `LICENSE`, `LICENSE-docs`, `NOTICE`, `CITATION.cff`

Your own trips go in `trips/`, which is excluded from git.

## Run it yourself

1. Python 3.9 or newer.
2. `python3 -m venv .venv` and `source .venv/bin/activate`
3. `pip install -e .` then `playwright install chromium` (for the PDF)
4. Optional: put an Anthropic API key in `.env` (`ANTHROPIC_API_KEY=...`) for the coaching lines; without it the report uses template text.
5. `tripcoach import <folder of raw files>` (prints the trip id), then `tripcoach run <trip_id>`. If some events need your review, `run` stops before the report and says how many.
6. `tripcoach review <trip_id>` to confirm or dismiss doubtful events (add `--cli` to answer in the terminal), then `tripcoach run <trip_id>` again to build the report, and `tripcoach open <trip_id> report` to view it.

Other commands: `tripcoach status` shows which stages are done or stale; `tripcoach run <trip_id> --skip-review` builds the report with doubtful events shown as unconfirmed; `tripcoach open <trip_id> pdf` opens the PDF. To run the tests: `pip install pytest` and `python -m pytest`.

## Roadmap

- Release the iPhone collector.
- Day, week and month reports across many trips.
- Routine-route coaching: recognize repeated drives like a commute, find events that recur at the same spot, and send one reminder before the trip.
- More states, each as its own rules folder.

## Feedback

Open an issue for each event that was wrong or missed. Say which event, what really happened and which data source you used.

## License

Copyright (c) 2026 Tanmai Potluri. The documentation is licensed CC BY 4.0. The code is licensed Apache 2.0; see NOTICE and CITATION.cff for attribution. Designed by Tanmai Potluri and built with Claude and Claude Code.
