# Water balance on one street

## Turn rain into volume

Imagine a 100 m² street that drains toward one low spot. A storm drops 10 mm of rain over the street. Convert the depth to metres, then multiply by the area.

**0.010 m × 100 m² = 1 m³ = 1,000 L**

This exercise uses an invented street. Assume all rain reaches the low spot within the interval it falls in. No water soaks in or escapes except through the drain. The low spot starts dry, and the drain can remove up to 600 L per hour.

## Follow the water through time

If the rain falls steadily over an hour, it adds 250 L every 15 minutes. The drain can remove 150 L in each interval, leaving 400 L when the rain stops. If the same rain falls in half an hour, it adds 500 L every 15 minutes and leaves 700 L when the rain stops.

Track the faster storm in 15-minute intervals. The drain limit for one interval is 600 L/hour × 0.25 hours = **150 L**.

| Time after rain begins | Water at start (L) | Rain added (L) | Drain removes (L) | Water at end (L) |
| --- | ---: | ---: | ---: | ---: |
| 0–15 min | 0 | 500 | 150 | 350 |
| 15–30 min | 350 | 500 | 150 | 700 |
| 30–45 min | 700 | 0 | 150 | 550 |
| 45–60 min | 550 | 0 | 150 | 400 |

For each row, **water at end = water at start + rain added − water drained**. The amount drained is the smaller of the drain limit and the water available during that interval. For example, if only 40 L is available, the drain removes 40 L and the next interval starts at zero.

## Check the result and estimate depth

After 30 minutes, 1,000 L has fallen and 300 L has drained. The remaining 700 L balances the total. After 60 minutes, 600 L has drained and 400 L remains. Comparing the two storms at the moment each ends gives different volumes. Comparing at the same elapsed time of 60 minutes gives 400 L for both under these assumptions.

If the 700 L spreads evenly across a fixed 20 m² low spot, its average depth at 30 minutes is **0.700 m³ ÷ 20 m² = 0.035 m = 3.5 cm**. On a real street, the flooded area can grow as water rises, and uneven terrain affects the depth at each location. That’s why we’ll need elevation data when we move beyond this example.
