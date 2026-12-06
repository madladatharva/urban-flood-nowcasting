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

### Historical flood cases

| Area | Event and evidence |
| --- | --- |
| Mumbai | 2 July 2019, Mithi corridor in Kurla. IMD records waterlogging across Mumbai and evacuations in Kurla. Confirm a street observation and its time before scoring the replay. [IMD weather-event report](https://www.imdpune.gov.in/library/public/DWE-2019.pdf#page=86) |
| Pune (PMC) | 25 July 2024, Sinhagad Road along the Mutha. IMD reports inundation and releases from Khadakwasla. PMC reports an observed river level at Tilak Bridge without a measurement time or vertical reference in the filing. [IMD monsoon report](https://www.imdpune.gov.in/Reports/Monsoon_Report/monsoon_report_2024.pdf#page=120) · [PMC filing, para. 26](https://www.greentribunal.gov.in/sites/default/files/news_updates/Affidavit%20in%20Reply%20by%20R-1%20in%20OA%20No.79-2024%20%28page%20nos.161-180%29.pdf#page=19) |
| Pimpri-Chinchwad (PCMC) | 25 July 2024, Old Sangvi along the Pavana and Mula. Civic officials reported that river water entered houses in Old Sangvi. Confirm exact outdoor locations and observation times before scoring. [Event reporting](https://timesofindia.indiatimes.com/city/pune/2800-people-evacuated-in-pimpri-chinchwad-due-to-dam-water-release/articleshow/112027379.cms) |

Use upstream river inflow as well as local rainfall when replaying river overflow. For satellite flood extent, check that the overpass covers the study area at the relevant time and omit pixels with missing data or a quality exclusion. The tested Global Flood Monitoring scenes contain no observations in the Sinhagad Road and Old Sangvi study windows. The 06:32:58 IST scene on 2 July 2019 covers Kurla and has zero flood detections in the pilot, so it cannot establish where streets flooded. [Product manual](https://extwiki.eodc.eu/gfm_assets/gfm4.0_pum_2025.pdf#page=12) · [Pune and PCMC sample](https://data.eodc.eu/collections/GFM_LAYERS/flood_extent/AS020M/2024/07/25/ENSEMBLE_FLOOD_20240725T004655_VV_AS020M_E021N018T3.tif) · [Kurla scene](https://data.eodc.eu/collections/GFM_ARCHIVE/flood_extent/AS020M/2019/07/02/ENSEMBLE_FLOOD_20190702T010258_VV_AS020M_E018N018T3.tif)

#### River records for 25 July 2024

- **PCMC.** The Maharashtra archive has 38 Pawana water-level readings at Pimpale Gurav (18.57944° N, 73.81333° E), about 0.8 km upstream of the Old Sangvi model inlet in a straight line. The archive lists water level in metres and shows no discharge for the gauge. [Maharashtra telemetry archive](https://nwdp.nwic.gov.in/en/dataset/river-water-level-telemetry-hourly-maharashtra-surface-water-department/resource/e684c4b6-0714-4579-9d42-10991f23501b)
- **Pune.** Published Khadakwasla Dam releases give upstream context. To use them at Sinhagad Road, estimate how flow travels and changes between the dam and the pilot. CWC also has hourly levels and one daily discharge observation at Rahu on the combined Mula–Mutha, about 49 km from the Pune pilot in a straight line. Use Rahu as a regional reference. [Reported dam releases](https://www.hindustantimes.com/cities/pune-news/after-nearly-4-tmc-water-added-in-24-hrs-dam-storage-crosses-75-101721938834196.html) · [CWC levels](https://nwdp.nwic.gov.in/dataset/river-water-level-manual-hourly-cwc-subernarekha/resource/7a5386e8-bf7a-43ac-af78-04565db04e79) · [CWC discharge](https://nwdp.nwic.gov.in/dataset/river-discharge-manual-dailly-central-water-commission-cwc/resource/9c659865-ab21-4ffa-a3f9-edbae14f5c86)

For the archive data, filter for district `Pune` and acquisition date `25-07-2024`. Preserve time gaps and confirm the timestamp offset and gauge height reference before comparing absolute levels against model output. The replay takes discharge in m³/s, so turning a gauge level into an inlet rate also requires a local level–flow relationship.

The state station list confirms the Pimpale Gurav gauge coordinates and the Pavana River. The telemetry export gives clock times without an offset and lists `RL_of_zeroGauge=0.0000` and `MeanSeaLevel=554.70` without a documented link to the model terrain's EGM2008 height reference. Obtain the station sheet from the Pune Hydrology Project Division before aligning this series to the replay or calculating absolute level errors. [State station list](https://www.mahahp.gov.in/images/Station%20List%20%26%20other/List%20of%20Hydromet%20Stations%20for%20different%20users.pdf#page=2) · [Copernicus DEM handbook](https://ec.europa.eu/eurostat/documents/7116161/21574904/geo1988-copernicusdem-spe-002_producthandbook_i5.0.pdf/3e3ef7f3-4032-01b5-fd3a-546b0b966d78?t=1747752838735#page=13) · [Hydrology Project contacts](https://mahahp.gov.in/pdfFiles/Citizens_Charter.pdf#page=12)

During the 24–27 July archive check, the records showed a one-hour gap between 05:15 and 06:15 on 25 July and 36 consecutive readings of 555.16 m from 09:15 to 23:45 on 27 July, using the archive clock. Keep gaps visible and flag the repeated readings for review when requesting the validated series. [Maharashtra water-level validation guide](https://www.mahahp.gov.in/images/22Howtocarryoutprimaryvalidationofwaterleveldata.pdf#page=11)
