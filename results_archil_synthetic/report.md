# Archil run 20261213

- Runs: **28,800** from 16 shard(s) (all seeds distinct)
- Config: `synthetic-example`
- Win = boss killed before the round timer expires. Simplified deterministic model; see simulator docstring for assumptions.

## Results

| Act | Profile | Runs | Win | Boss appears | Boss killed | Kill \| appeared | Avg score | Avg kills | Hit rate | Avg time to boss |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| meadow | novice | 3,200 | 0.2% | 77.6% | 0.2% | 0.2% | 210.6 | 7.4 | 57.5% | 55.2s |
| meadow | regular | 3,200 | 85.0% | 100.0% | 85.0% | 85.0% | 392.0 | 7.76 | 77.9% | 31.8s |
| meadow | expert | 3,200 | 100.0% | 100.0% | 100.0% | 100.0% | 422.6 | 7.69 | 90.0% | 20.2s |
| forest | novice | 3,200 | 0.0% | 70.9% | 0.0% | 0.0% | 208.4 | 5.91 | 55.1% | 54.3s |
| forest | regular | 3,200 | 55.7% | 100.0% | 55.7% | 55.7% | 394.0 | 6.25 | 76.0% | 31.1s |
| forest | expert | 3,200 | 100.0% | 100.0% | 100.0% | 100.0% | 527.3 | 6.14 | 89.1% | 18.6s |
| peak | novice | 3,200 | 0.0% | 65.6% | 0.0% | 0.0% | 208.7 | 4.33 | 59.9% | 53.9s |
| peak | regular | 3,200 | 29.3% | 100.0% | 29.3% | 29.3% | 369.0 | 4.87 | 78.5% | 30.5s |
| peak | expert | 3,200 | 99.9% | 100.0% | 99.9% | 99.9% | 688.0 | 4.84 | 91.5% | 17.8s |

## Charts

![Win rate (boss killed) by act and profile](win_rate.svg)
![Boss appearance rate by act and profile](boss_spawn_rate.svg)
![Boss kill rate, given it appeared](boss_kill_given_spawn.svg)

## Anomalies (12)

- **too_hard** -- meadow / novice: win rate 0% (< 10%)
- **boss_wall** -- meadow / novice: boss reached but killed only 0% of the time -- boss HP/armour or remaining time is the wall, not the trash mobs
- **too_easy** -- meadow / expert: win rate 100% (> 85%)
- **boss_trivial** -- meadow / expert: boss killed 100% of the times it appears -- boss adds no tension
- **too_hard** -- forest / novice: win rate 0% (< 10%)
- **boss_wall** -- forest / novice: boss reached but killed only 0% of the time -- boss HP/armour or remaining time is the wall, not the trash mobs
- **too_easy** -- forest / expert: win rate 100% (> 85%)
- **boss_trivial** -- forest / expert: boss killed 100% of the times it appears -- boss adds no tension
- **too_hard** -- peak / novice: win rate 0% (< 10%)
- **boss_wall** -- peak / novice: boss reached but killed only 0% of the time -- boss HP/armour or remaining time is the wall, not the trash mobs
- **too_easy** -- peak / expert: win rate 100% (> 85%)
- **boss_trivial** -- peak / expert: boss killed 100% of the times it appears -- boss adds no tension

## Shards

| Shard | Seed base | Runs/combo | Sim seconds |
|---:|---:|---:|---:|
| 0 | 20261213 | 200 | 0.094 |
| 1 | 20261213 | 200 | 0.112 |
| 2 | 20261213 | 200 | 0.1 |
| 3 | 20261213 | 200 | 0.098 |
| 4 | 20261213 | 200 | 0.094 |
| 5 | 20261213 | 200 | 0.096 |
| 6 | 20261213 | 200 | 0.101 |
| 7 | 20261213 | 200 | 0.094 |
| 8 | 20261213 | 200 | 0.097 |
| 9 | 20261213 | 200 | 0.097 |
| 10 | 20261213 | 200 | 0.095 |
| 11 | 20261213 | 200 | 0.094 |
| 12 | 20261213 | 200 | 0.095 |
| 13 | 20261213 | 200 | 0.096 |
| 14 | 20261213 | 200 | 0.094 |
| 15 | 20261213 | 200 | 0.095 |
