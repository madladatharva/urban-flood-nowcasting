# SIH26085 requirements

The two community archive copies agree on the technical scope below. The official problem statement could not be accessed on 2026-12-04, so these requirements are provisional. [VUCE archive](https://sih2026.vuce.in/ps/SIH26085) · [Second archive copy](https://sih2026.ankus.dev/en/ps/SIH26085) · [Official SIH listing](https://sih.gov.in/sih2026PS)

| Requirement | How we can demonstrate it |
| --- | --- |
| Use short-term rainfall forecasts derived from Doppler weather radar. | Align time-stamped rainfall inputs with the model area and forecast times. |
| Use terrain elevations to model water moving across a two-dimensional surface and estimate which streets flood. | Show water moving toward a low point and report flood extent or depth. |
| Model drains as a directed network of inlets and pipes, including capacity limits, blockages, and overflow onto streets. | Compare clear and restricted drains under the same rain and account for water exchanged between the surface and the network. |
| Show street-level flood predictions on a web map over a 0–3 hour forecast window. | Display how projected flooding changes over time and label depth units. |
| Expose an API for suggesting routes around predicted flooding. | In a controlled case, show that the API can suggest an alternative when the usual route crosses a predicted flood area. |

Open questions include radar and drainage data access, the availability of observations for validation, and official criteria for resolution, update frequency, and accuracy.

## Project coverage

The minimum release covers **Mumbai**, **Pune (PMC)**, and **Pimpri-Chinchwad (PCMC)** as three selectable study areas. Use one shared pipeline with separate boundaries, rainfall inputs, terrain, drainage, road data, and validation for each area.

For each area, the release must support a reproducible historical replay, a 0–3 hour nowcast, and the map and route comparison API. Show the modelled extent, input timestamp, and validation status. Use Kurla as the Mumbai pilot, add a pilot in Pune and one in PCMC, then expand towards municipal coverage as data and validation allow.
