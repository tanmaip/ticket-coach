# Ticket Coach: Product Case Study

For the GitHub repo as docs/case-study.md, and as the source for a LinkedIn post. Every number comes from my own test drives in Collin County, Texas, in December 2026.

## Summary

Ticket Coach turns an ordinary drive into a one-page report: what could have earned a traffic ticket, where, and from which likely agency and court, what the driver did well, and how to avoid the rest next time. I designed it end to end as a solo product: problem framing, data contract, detection rules, report design and release. Claude and Claude Code were my engineering partners. It is released as open source under Apache 2.0, Texas first.

## The problem

Driver-scoring tools hand drivers a number from 0 to 100, built from harsh braking, speeding and phone use. A number doesn't tell a driver what to change, and the most common complaint about these apps is that they are confidently wrong: a mis-mapped speed limit flags the same commute as speeding every day.

My question was more concrete: "On this drive, what could I actually have been cited for, and what's the one habit to change?"

## Who it is for

- Everyday drivers who want specific, local coaching rather than a score.
- New drivers and their parents.
- Later: fleets and dashcam platforms, through the same engine.

## Key product decisions

| Decision | Why | Trade-off accepted |
| --- | --- | --- |
| Possible tickets, not a score | A named offense on a named road is actionable | Harder to rank drivers against each other |
| Every finding carries a confidence label and a reason | Wrong speed limits are the top complaint about existing apps | The report says "possible" more often |
| Code detects, AI only explains | Detection must be testable and repeatable; an AI model never invents a violation | Coaching text is limited to what the rules found |
| Source-agnostic data contract | Phone, dashcam or vehicle data feed the same pipeline | More upfront design before any code |
| Four separate stages: raw, enriched, events, report | Each stage can be inspected and rerun on its own | More files and folders |
| Good habits are findings too | A report that only criticizes gets ignored | One more detector family to build |
| Harsh driving counts only when tied to a possible ticket | A hard brake for a cut-in is not a fault | Some genuine harsh driving goes unmentioned in the trip report |
| Show what was not checked | A trip with missing data should never look clean | Longer footer |

## What went wrong, and what changed

The first end-to-end report from a 40-minute drive listed 54 events across about 15 pages, for a drive I made within the law. Most were false alarms:

- A "possible school zone" rule treated any school within 300 m as an active 20 mph zone, which flagged normal driving on 40 to 45 mph arterials.
- An unverified phone detector produced 14 phone-in-hand events.
- Low-confidence events were still rated high weight.

The fixes were product decisions, not just threshold tuning:

1. **A driver review step.** Doubtful events are grouped into a few questions ("Were the school-zone lights flashing on Stacy Rd?") and count only once the driver confirms them. A confirmed zone is remembered for every later trip.
2. **Grouping.** One card per offense type with a where-and-when list, instead of one card per event, and one map dot per group.
3. **Ruthless scope.** The trip report shows only possible tickets and up to two good habits. Everything else stays in the event files for inspection.
4. **Guardrails.** Guessed school zones can never produce a violation, and a low-confidence event is capped at medium weight.

The same drives also surfaced a finding I hadn't designed for: on one trip I slowed from 45 to about 20 mph for an active school zone that wasn't in the map at all. That became the first "keep doing this" habit, and a detection rule for zones the map doesn't know about.

## What I built

- An iPhone data collector with GPS, motion, and driver and road cameras.
- Enrichment from public data: OpenStreetMap speed limits and road types (98% of the distance on posted limits on the main test drive), US Census city and county boundaries for likely agency and court, hourly weather and sun position.
- A catalog of 17 Texas violations with detection metrics and context factors, plus a good-habits catalog.
- A command-line pipeline the driver runs locally, with a browser view of every stage.
- A one-page HTML and PDF trip report.

## What I'd do differently

- Ship the review step before the first full report; unverified detectors should never reach a driver unconfirmed.
- Collect more routine drives earlier, since repeated routes are where the coaching gets valuable.

## What's next

- Day and month reports across many trips.
- Routine-route coaching: recognize repeated drives like a commute, find problems that recur at the same spot, and send one rare reminder as the driver leaves, with caps so it never becomes noise.
- Fully automatic capture and upload, from the phone or from dashcam platforms through their partner marketplaces.
- More states, each as its own rules folder.

