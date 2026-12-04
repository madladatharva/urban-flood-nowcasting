# SIH26085 requirements checklist

## Source and verification

Two publicly available copies identify SIH26085 as an SIH 2026 software challenge from the Ministry of Earth Sciences, listed under NCMRWF and Disaster Management. The official SIH listing could not be opened on 2026-12-04. Treat the requirements below as provisional until they can be compared with the organizer’s record. See [sources S1–S3](sources.md#problem-statement-sources).

## What the archived brief asks for

Here, *nowcast* means a forecast for the immediate future. The project takes a **rainfall nowcast** as input and produces a **flood nowcast** as output. The terrain and drain system determine where that rainwater goes.

| ID | Provisional requirement | Evidence | Proposed way to demonstrate it |
| --- | --- | --- | --- |
| R1 | Use near-term rainfall forecasts derived from Doppler weather radar. | S1 and S2, problem description | Show time-stamped rainfall inputs and how they align with the model area and forecast times. |
| R2 | Use terrain elevation data to move water across a two-dimensional surface and estimate where streets or intersections flood. | S1 and S2, problem description | In a small terrain case, show water reaching a low point and report flood extent or depth. |
| R3 | Represent storm drains as a directed network of inlets or manholes connected by pipes or canals. Account for carrying capacity and overflow onto streets when parts of the network are blocked or overloaded. | S1 and S2, problem description | Compare clear and restricted drains under the same rainfall. Track the water exchanged between the surface and network. |
| R4 | Display street-level flood projections on a web map over a 0–3 hour forecast window. | S1 and S2, problem description | Show time-stamped map layers that update as the forecast changes, with explicit units where depth is displayed. |
| R5 | Provide an API that navigation software can use to suggest routes around predicted flooding. | S1 and S2, problem description | Given two possible routes in a controlled case, show that the API can return an alternative when the usual route crosses a predicted flood area. |

The demo checks are our proposed evidence. The archive uses depth in centimetres as an example, so the exact output units and precision still need confirmation. The copies describe street-level output and real-time operation qualitatively. A meter-scale grid size, update interval, runtime budget, and accuracy target still need evidence. The choice of solver, framework, and use of machine learning remain project decisions.

## Open questions

- [ ] Compare the ID, event year, title, sponsor, department, and requirements with the organizer’s record.
- [ ] Check whether the organizer provides radar forecasts, terrain, drainage records, or reference flood observations, and under which terms.
- [ ] Check the expected spatial resolution, forecast update interval, runtime, accuracy, required outputs, and evaluation criteria.
- [ ] Confirm any required city or dataset. The cities named in the archive illustrate the problem.
- [ ] Confirm submission details from the organizer if they become relevant. The two archive versions display different deadlines.

## First learning exercise

Use an invented street with one low point and one drain to explain the water balance. Track how much water the rain adds, how much the drain removes, and how much remains on the surface. Work the example by hand with consistent units before choosing a simulator. This exercise prepares for R2 and R3.
