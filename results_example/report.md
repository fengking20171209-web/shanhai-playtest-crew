# Balance simulation report (synthetic example)

- Runs: **18,000** from 8 shard(s) (all seeds distinct)
- Config: `synthetic-example`
- Win = boss killed before the round timer expires. Simplified deterministic model; see simulator docstring for assumptions.

## Results

| Act | Profile | Runs | Win | Boss appears | Boss killed | Kill \| appeared | Avg score | Avg kills | Hit rate | Avg time to boss |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| meadow | novice | 2,000 | 0.2% | 76.5% | 0.2% | 0.3% | 210.2 | 7.37 | 57.1% | 55.4s |
| meadow | regular | 2,000 | 85.0% | 100.0% | 85.0% | 85.0% | 392.1 | 7.75 | 77.7% | 31.8s |
| meadow | expert | 2,000 | 100.0% | 100.0% | 100.0% | 100.0% | 422.5 | 7.68 | 90.1% | 20.1s |
| forest | novice | 2,000 | 0.0% | 72.4% | 0.0% | 0.0% | 209.3 | 5.92 | 55.4% | 54.4s |
| forest | regular | 2,000 | 55.5% | 100.0% | 55.5% | 55.5% | 392.9 | 6.24 | 76.1% | 30.9s |
| forest | expert | 2,000 | 100.0% | 100.0% | 100.0% | 100.0% | 527.4 | 6.14 | 89.2% | 18.4s |
| peak | novice | 2,000 | 0.0% | 65.5% | 0.0% | 0.0% | 208.7 | 4.32 | 60.0% | 53.9s |
| peak | regular | 2,000 | 28.3% | 100.0% | 28.3% | 28.3% | 364.4 | 4.87 | 78.6% | 30.5s |
| peak | expert | 2,000 | 99.9% | 100.0% | 99.9% | 99.9% | 687.9 | 4.84 | 91.3% | 17.9s |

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
| 0 | 20261213 | 250 | 0.252 |
| 1 | 20261213 | 250 | 0.264 |
| 2 | 20261213 | 250 | 0.255 |
| 3 | 20261213 | 250 | 0.296 |
| 4 | 20261213 | 250 | 0.253 |
| 5 | 20261213 | 250 | 0.255 |
| 6 | 20261213 | 250 | 0.264 |
| 7 | 20261213 | 250 | 0.246 |
