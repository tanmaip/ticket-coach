# Violation and Metrics Catalog (Texas)

The trip report lists every Texas violation the data could support, and for each one it shows the metrics that triggered it and the context that makes a ticket more or less likely. Texas first; other states plug in as their own catalog.

## How a finding is built

Every event in the report is built in four layers, and the report shows all four so a driver can see why it was flagged.

1. **Detection metrics.** The measured values that make an event a candidate: speed against the limit, minimum speed at a stop line, headway in seconds, phone-in-hand seconds. Each has a threshold in config.
2. **Confidence.** How sure the data is: high, medium or low, with a one-sentence reason (for example, "limit tagged in OpenStreetMap, road match 0.94"). Unverified detectors are capped at low.
3. **Context factors.** The circumstances that change how likely a stop and a ticket are, or how risky the moment was: night, weekend, holiday enforcement period, school or work zone, fog or rain, low sun.
4. **Weight.** How much the event matters in coaching: low, medium or high. Context factors and linked harsh driving raise weight; a cut-in or an inactive school zone lowers it. Weight never changes confidence.

Every possible ticket names the Texas offense it could be cited as. When its confidence is not high, the report words it as "possible" and gives the reason.

## Violation catalog

17 offenses, ordered by how often our data can support them. "Tier" is the data-contract tier needed: 1 = GPS only, 2 = motion or cameras, 3 = device events.

| Violation | Detection metrics | Context that raises the stakes | Tier |
| --- | --- | --- | --- |
| Speeding over posted limit | GPS speed 5+ mph over the limit. One offense, cited by mph-over band to match court fine schedules: 1–10, 11–15, 16–20, 21+ over. Duration sets confidence and weight only: 5–14 s = possible, low weight; 15–59 s = medium weight; 60 s+ = high weight. Also peak, limit source and road-match score. Fleet tools such as Motive and Samsara use about 6 mph for 60 s | School zone hours, work zone with workers, night, rain or fog, holiday enforcement period | 1 |
| Speed unsafe for conditions | Speed near or at the limit while visibility is low or rain is present | Fog, rain, darkness, heavy traffic | 1 + weather |
| School zone speeding | Speed over the reduced limit inside a mapped school zone during its hours | Weekday, school calendar, time window | 1 + schedules |
| Phone use in school zone | Phone in hand while moving inside an active school zone | Active school hours | 2 |
| Texting while driving | Phone in hand, moving, 3+ s | Any time; city hands-free ordinances | 2 |
| Work zone violations | Any moving violation inside a mapped work zone | Workers present | 1 + work zones |
| Stop sign (rolling or ran) | Minimum speed in the window around the stop line; accelerometer stillness | Intersection with pedestrians, school zone | 1 + 2 |
| Red light | Crossed signal point while light read red, speed over 5 mph | Night, busy intersection | 2 |
| Right turn on red without stopping | 60–120° turn through a red signal, minimum speed over 3 mph | Pedestrians present | 2 |
| Following too closely | Headway under 1.0 s for 3+ s above 25 mph | Rain, fog, highway speed | 2 |
| Unsafe lane change / failure to keep lane | Lane offset, lane departure, cut-in gap | Night, weaving pattern | 2 |
| Seat belt | Belt not detected after calibration passed | Click It or Ticket periods | 2 |
| Move Over or Slow Down | Passing a stopped emergency or work vehicle with lights on without changing lanes or dropping 20 mph | Highway, night | 2 |
| Headlights required | Nighttime or visibility under 1,000 ft, from sun and weather data | Fog, rain, dusk | 1 + weather |
| Wrong way on one-way | Travel against a one-way road segment | Night | 1 |
| Prohibited turn (no U-turn, no left) | GPS path through a turn restriction in the map | Busy intersection | 1 |
| Passing a stopped school bus | Bus with stop arm ahead, vehicle did not stop | School hours | 2 |

## Context factors

Each event carries the context factors below. They are computed from the trip's timestamps and GPS plus public data, so a GPS-only source gets them too.

| Factor | How it is computed | Effect on the report |
| --- | --- | --- |
| Night | Texas nighttime: from half an hour after sunset to half an hour before sunrise, from sun position | Raises weight; triggers the headlight reminder |
| Low visibility | Weather visibility under 1,000 ft (about 300 m), or road-camera visibility flag | Headlights legally required; raises weight of speeding and close following |
| Rain, fog | Hourly weather code plus the road camera; hourly models can miss light rain | Raises weight; candidate for "speed unsafe for conditions" |
| Day of week | Weekday vs weekend, from the trip's local date | Weekend nights flag the impairment-enforcement window (next section) |
| Time of day | Morning commute, midday, evening commute, late night | Late night raises weight; commute hours raise traffic density |
| Holiday enforcement period | Calendar of statewide campaigns: Click It or Ticket around Memorial Day; seat belt and DWI waves at Christmas/New Year, Spring Break, Independence Day and Labor Day | Shown as "higher enforcement period"; raises the likelihood of a stop, not the confidence |
| School zone | Mapped school plus its hours; without hours it stays "possible" | Lower limit and handheld phone ban apply only while active |
| Work zone | Mapped work zone; workers-present unknown unless the camera or driver confirms | Fine-doubling note; raises weight |
| Sun glare | Sun low and ahead of the car's heading, and cloud cover low | Context only; explains late braking |
| Traffic density | Road camera vehicle count and speed against the limit | Explains slow driving; dense traffic raises weight of close following |
| Speed-limit confidence | OSM tag, neighbor inference or road-class default, plus road-match score | Decides whether speeding can be high confidence |

## Night and impairment-pattern vigilance

The report never says or implies a driver was impaired; no phone or dashcam signal can show that. What it can say is that a trip happened in a window where impaired drivers and DWI enforcement are concentrated, and that the driving looked like patterns officers stop for.

**The window.** In TxDOT's 2025 crash data, Saturday and Sunday account for about 48% of alcohol-related crashes (10,632 of 22,194), and in 2024 the midnight hour had about three times the crashes of 4 PM (1,954 vs 615). Statewide DWI enforcement also ramps up around Labor Day and other holidays.

**What changes inside the window** (late night, especially Friday to Sunday, and holiday periods):

- Speeding, lane departures, weaving and wide turns carry higher weight, because they are what officers watch for at those hours.
- Planned: the report adds one line: "Late-night weekend driving: officers are watching closely for impaired drivers, and small errors draw stops."
- Drowsiness signs (yawns, eyes closed) are recorded in the event files with the same emphasis, since fatigue looks like impairment from outside the car; the trip report leaves them out until the detectors are verified.

**What it never does:** label an event as DWI, estimate impairment, or count it as a violation.

## What the report shows for each possible ticket

The trip report shows **possible tickets only**, grouped into one card per offense type (at most five, sorted by weight), plus up to two good habits. Each card lists:

- The offense and how many times it happened ("School-zone speeding · 3 times")
- A headline on the worst occurrence, with the metric and the threshold it crossed ("45.8 mph in a 40 mph limit (5.8 over) for 9 s")
- Where and when each occurrence happened: time, road and peak value
- Road type
- Likely agency and court for that place (the most common one, with "also" for others)
- Could be cited: the Texas offense and mph band; no fine amounts
- How to avoid it
- Confidence and its one-line reason, and the weight with what raised or lowered it
- Linked harsh driving, when a hard acceleration, hard braking or hard cornering within 10 s is tied to the ticket: shown inside the card with its peak g, and raising the card's weight

Harsh events on their own, drowsiness signs, events from detectors not yet verified, and doubtful events the driver has not confirmed stay in the event files and are not shown as tickets. The report has no appendix; every event, including cleared ones, stays in `03_events/events.json`.

Below the cards, the report gives one line for unconfirmed items (with a count; never counted as tickets) and one line listing every check that did not run and why, so a trip with missing data never looks clean.

Example card (values from a real trip; places made up):

| Field | Value |
| --- | --- |
| Card | Speeding · 2 times |
| Worst | 8:30 AM on North Elm Dr. Crossed 40 and kept accelerating gently, about 0.04 g, peaking at 45.8 mph for 9 s |
| Where and when | 8:30 AM North Elm Dr: 45.8 in 40 mph · 8:31 AM North Elm Dr: 45.7 in 40 mph |
| Road type | Secondary arterial |
| Agency / court | City PD → Municipal Court · possibly DPS or deputy → County JP court |
| Could be cited | Speeding · 1–10 mph over |
| How to avoid | Lift off the accelerator as you reach the limit, and check your speed after each speed-limit sign |
| Confidence | High: limit tagged in OSM, road match 0.94 |
| Weight | Medium, raised by rain and fog |

## Good habits catalog

The agent looks for deliberate good driving as actively as for violations, and the report shows up to two in a "Keep doing this" box. A habit is only praised from channels that ran and passed, and always names a place, time or number.

| Good habit | Detection metrics | Example (a weekday morning trip) | Confidence rule |
| --- | --- | --- | --- |
| Slowed for a school zone | Speed drops to about 20 mph within \~300 m of a school on a school day at bell times, and stays near it through the zone; or under a mapped or driver-confirmed zone limit while active | Maple Pkwy at Oak Pkwy, 8:43 AM: 45 to about 20, held 21–24 mph past Example Middle | High with a mapped or confirmed zone; medium when inferred from the slowdown |
| Smooth acceleration | No harsh acceleration; climbs into speed at low g, even when speed crept over | Both speeding stretches came from a gentle 0.04 g climb | High from GPS speed; motion data confirms |
| Held the limit | Share of moving time at or under the posted limit, on roads with a high-confidence limit | About 75% of readings at or under the limit | High only on tagged roads |
| Full stop at stop signs | Speed under 1 mph or accelerometer stillness at every counted stop line | Not shown: stop detection still tuning | Medium until the stop detector is verified |
| Slowed for conditions | Speed below the limit in fog, rain or darkness compared with the same road in clear conditions | Needs several trips on the same road | Medium |
| Safe following distance | Headway 2 s or more at highway speed for most of the time a lead vehicle was seen | Road camera data needed | Medium |
| Phone-free driving | No phone-in-hand episodes while moving | Not shown: detector not verified | Only after the detector is verified |
| Alert driving | Face tracked, no eyes-closed stretches, few yawns | Face tracked the whole trip, no eyes-closed stretches | Medium |

The weekly report rolls these up the same way as violations, so a driver sees habits they are building as well as the ones to fix.

## Sources

- [Tex. Transp. Code § 542.404, work zone fines](https://texas.public.law/statutes/tex._transp._code_section_542.404)
- [Tex. Transp. Code § 547.302, duty to display lights](https://law.justia.com/codes/texas/transportation-code/title-7/subtitle-c/chapter-547/subchapter-d/section-547-302)
- [TxDOT: Texting and cellphone laws](https://www.txdot.gov/content/txdotreimagine/us/en/home/safety/driving-laws/texting-cellphone-laws.html)
- [TxDOT: 2017 texting ban fines](https://www.txdot.gov/about/newsroom/statewide/2017/018-2017.html)
- [TxDOT: Move Over or Slow Down](https://www.txdot.gov/content/txdotreimagine/us/en/home/safety/traffic-safety-campaigns/move-over-or-slow-down.html)
- [TxDOT: STEP Click It or Ticket enforcement periods](https://www.txdot.gov/manuals/trf/tfc/traffic_safety_project_proposals/other_traffic_safety_grant_awards-i1010288.html)
- [TxDOT: DUI crashes by hour and day, 2025](https://www.txdot.gov/content/dam/docs/division/trf/crash-records/2025/2025-dui-crashes-hour-day-week.pdf)
- [TxDOT: DUI crashes by hour and day, 2024](https://www.txdot.gov/content/dam/docs/trf/crash-reports-records/2024/46.pdf)
- [TxDOT: Labor Day increased DWI enforcement](https://www.txdot.gov/about/newsroom/statewide/summer-ends-sober-rides-stay-forever.html)
