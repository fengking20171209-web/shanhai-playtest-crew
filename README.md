# Shanhai Playtest Crew

**A parallel game-balance playtest agent on Archil.** Point it at a game's
balance config and it fans thousands of simulated playthroughs out over
ephemeral Archil sandboxes, keeps every result on a persistent Archil disk,
then reads the whole run back and flags the levels and bosses that are too
hard, too easy, or broken — with the numbers to show why.

Built for the [Archil Holiday Hackathon](https://archil.com/holiday-hackathon)
(December 3–14, 2026).

> **Real run, in one line:** on 2026-12-13, 16 Archil serverless shards
> (at most 8 at once) simulated **28,800 playthroughs** of the synthetic
> example config, a fresh sandbox aggregated them from the persistent disk,
> and the whole run took **24.46 seconds** — 17 exec calls, an estimated
> USD 0.00085 in exec call fees.

## The problem

I'm a solo indie developer. My archery game has multiple acts, spawn tables,
monster stats, armour, weak spots, crits and a boss per act — and exactly one
playtester: me. I cannot personally play every act a few hundred times at
three skill levels after every tuning change, so balance problems hide.
An act can quietly become unwinnable for new players, or a boss can melt so
fast for experts that the fight might as well not exist, and I'd find out
from players instead of from data.

What I actually need after each tuning pass is boring and specific: win rate,
boss-spawn rate, boss-kill rate, score and time-to-boss per act per skill
level, over enough seeded runs that the differences mean something — plus a
history, so I can compare "before" and "after" a change instead of arguing
from memory.

That is a fan-out-plus-persistent-state problem, which is exactly what this
agent does.

## How it works

```
 your machine                              Archil
┌──────────────────┐   1. ensure disk   ┌─────────────────────────────┐
│ archil_runner.py │ ─────────────────► │ persistent disk             │
│                  │                    │  runs/<run_id>/             │
│  simulator.py    │   2. N serverless  │    shard_00.json  ◄─┐       │
│  + config.json   │ ───── execs, in ──►│    shard_01.json  ◄─┤       │
│  (base64, no     │      parallel      │    ...              │       │
│   credentials)   │                    │    shard_NN.json  ◄─┤       │
│                  │                    │                     │       │
│                  │   3. one more exec │  sandbox 0 ─────────┘       │
│  results/<id>/   │ ◄── reads disk, ── │  sandbox 1   (each writes   │
│   aggregate.json │     aggregates,    │  ...          only its own  │
│   run_summary…   │     returns tar.gz │  sandbox N    shard file)   │
└──────────────────┘                    └─────────────────────────────┘
```

1. **Simulate** (`balance_agent/simulator.py`). A deterministic,
   standard-library-only, event-driven model of a run: monsters spawn on the
   act's interval with seeded jitter, the player looses arrows at the
   lowest-HP target, hit and weak-spot probabilities come from player skill
   and target size/speed, armour mitigates smoothly, and when the score
   threshold is reached the boss appears and the rest of the round is the
   boss fight. A run is a win iff the boss dies before time expires. Three
   built-in player profiles — `novice`, `regular`, `expert` — cover the
   skill range. Every run's seed is `seed_base:shard:act:profile:i`, so
   shards never overlap and any single run is reproducible anywhere.
2. **Fan out** (`balance_agent/archil_runner.py`). Each shard is one Archil
   serverless exec. The simulator source and the config are sent into the
   sandbox base64-encoded, so a sandbox needs no checkout, no image build
   and no credentials. Shards run in parallel from a thread pool; each one
   writes exactly one file — its own `shard_XX.json` — via a temp file plus
   an atomic rename, so no two sandboxes ever write the same path.
3. **Aggregate and read back.** One final exec, in a fresh sandbox, reads
   every expected shard file off the persistent disk (failing loudly if any
   is missing), writes `aggregate.json` beside them, and returns the run
   directory as a gzipped tarball. The runner verifies the size and SHA-256
   of every returned file before trusting it.
4. **Report** (`balance_agent/report.py`). Merges the shard files, recomputes
   aggregates from the per-run detail, checks for duplicate seeds, and writes
   `report.md`, `summary.json` and dependency-free SVG charts. Anomalies are
   flagged with a reason, not just a colour: too hard, too easy, boss rarely
   appears, boss is a wall, boss is trivial, skill barely matters, or experts
   somehow win less than novices.

   ```bash
   python3 -m balance_agent.report results/<run_id> \
       --out-dir results/<run_id>/report
   ```

Because runs live on the disk under `runs/<run_id>/`, the sandboxes are
disposable and the history is not: shut everything down, come back after a
tuning change, run again, and both runs are still there to compare.

## Where Archil is used

- **Serverless exec / sandboxes** — the parallel playtest crew itself. One
  exec per shard, default size, `python:3.13` base image, no servers to
  provision or keep warm between tuning passes.
- **A persistent disk** — the shared memory. Shards that never talk to each
  other coordinate purely through files on the disk, the aggregator is a
  different sandbox than any producer, and run history survives all of them.
- **The REST API directly** — `GET/POST /api/disks` and `POST /api/exec`,
  standard library only, no SDK. See `balance_agent/archil_runner.py`; it is
  deliberately small enough to read in one sitting.

Cost shape: serverless exec call fees are USD 0.05 per 1,000 calls, so a
16-shard run plus its aggregator is 17 calls — a fraction of a cent in call
fees, with small JSON results on the disk. The runner still does the
arithmetic before it does anything else: it estimates the planned calls,
checks them against a budget cap (default **USD 30**, `--budget-usd`), and
refuses an over-cap plan before making a single API call. Every call made is
recorded in `run_summary.json`. HTTP 429 is a hard stop — nothing in this
codebase retries a request, and queued shards are not started after a failure.

## Run it locally (no Archil account needed)

Requires Python 3.10+. No dependencies to install.

```bash
# One shard, all acts x 3 profiles, 250 runs per combination.
# Prints the per-act aggregates as JSON.
python3 -m balance_agent.simulator \
    --config configs/example_config.json \
    --runs-per-combo 250

# Or keep the full shard, including per-run detail:
python3 -m balance_agent.simulator \
    --config configs/example_config.json \
    --runs-per-combo 250 --shard-id 0 --out results/local/shard_00.json
```

Same config, same seeds, same numbers — locally or in a sandbox.

## Run it on Archil

You need your own Archil account and API key. The key is read **only** from
the `ARCHIL_API_KEY` environment variable; it is never accepted on the
command line, never logged, and never sent into a sandbox (sandboxes receive
only simulator source plus config). There are no keys in this repository.

```bash
export ARCHIL_API_KEY="your-own-key"
# Optional, if your account is in another region:
# export ARCHIL_CONTROL_HOST="control.<your-region>.archil.com"

# See the plan and cost estimate first — no API calls, no key needed:
python3 -m balance_agent.archil_runner \
    --config configs/example_config.json \
    --shards 16 --runs-per-combo 500 --dry-run

# The real thing: 16 sandboxes in parallel, then aggregate + read back.
python3 -m balance_agent.archil_runner \
    --config configs/example_config.json \
    --shards 16 --runs-per-combo 500 --max-parallel 16
```

Output lands in `results/<run_id>/`: one `shard_XX.json` per sandbox,
`aggregate.json`, and `run_summary.json` (cost plan, every API call, timings,
per-shard receipts with hashes). The same run stays on your Archil disk under
`runs/<run_id>/`. Scale up with `--runs-per-combo`; `--shards` is sanity-bound
at 256, and `--budget-usd` caps estimated exec call fees (default 30).

Useful knobs: `--seed-base` (reproduce or re-roll a whole run), `--disk-name`,
`--run-id`, `--output-dir`, `--base-image`, `--exec-timeout`. The runner is
also a library: `run_on_archil(...)`, `build_shard_command(...)`,
`build_aggregate_command(...)` and `ArchilClient(auth_callback=...)` if your
key lives in a secret manager instead of the environment.

### Bring your own game

The config is plain JSON: `rules`, `monsters`, `bosses`, `acts` (with spawn
tables), and optional `profiles`. `configs/example_config.json` is a complete
working example, and `balance_agent/adapters.py` converts a data-bundle style
export into this format (`--anonymize` renames ids to generic labels). If you
adapt a config from a real, unreleased game, keep that file private — the
runner only ever sends the config you point it at, into your own sandboxes.

## Results from a real run

Run on Archil on 2026-12-13 with the synthetic
`configs/example_config.json` in this repository (seed base `20261213`).
The sanitized receipts are in
[`results_archil_synthetic/`](results_archil_synthetic/): the generated
report, its SVG charts, and `run_summary.json` with the local output path
and disk name removed. Nothing else was changed.

| | |
|---|---|
| Sandboxes (shards) | 16, at most 8 running at once, plus 1 fresh aggregator sandbox |
| Simulated runs | 28,800 (3 acts × 3 profiles × 200 runs per combination × 16 shards), all seeds distinct |
| Wall clock, shards | 19.403 s |
| Wall clock, aggregate + read-back | 5.057 s |
| Wall clock, total | 24.46 s |
| API calls | 18, all HTTP 200 (1 disk check + 17 exec calls) |
| Estimated exec call fees | USD 0.00085 at the published rate — an estimate, not a billing read-back |
| Disk | `runs/20261213T074358Z-108424/` — 16 shard files plus `aggregate.json`, each returned file size- and SHA-256-verified |

What it found in the synthetic config: 12 flagged anomalies. The skill
cliff is the story — novices win 0.2% / 0.0% / 0.0% across the three acts
even though the boss appears in 77.6% / 70.9% / 65.6% of their runs, so
the report calls the boss, not the spawn table, the wall; regular players
go 85.0% → 55.7% → 29.3%; experts win 100.0% / 100.0% / 99.9%, so the
same bosses add no tension at the top end. That is exactly the kind of
"which knob is wrong, for whom" answer the tool exists to produce. These
percentages describe the synthetic example data, not the real game.

Demo video: linked from the hackathon submission post.

## Honest disclosures

- **The game is pre-existing; this agent is new.** *Shanhai* (《山海猎魂录》),
  the archery game this was built for, existed before the hackathon. It is
  not the submission, and none of its code, art, music or full balance tables
  are in this repository. The playtest agent — simulator, Archil runner,
  report and example data — was written during the hackathon window
  (December 3–14, 2026), and it stands on its own: it runs end to end on the
  example config without the game.
- **The example data is synthetic.** `configs/example_config.json` was made
  up for this repository so anyone can run the whole pipeline. It is shaped
  like a real archery game's config; it is not the real game's numbers.
- **The simulator is a simplified model, not the game.** It does not run the
  actual game client, render anything, or model real aiming, movement,
  animation, player learning, fatigue, gear choices or monetisation. Hit
  probability, weak-spot rate and armour mitigation (`k / (k + armour)`) are
  documented assumptions in `simulator.py`, not claims about any game's
  internals, and the three player profiles are caricatures of skill levels,
  not measured players. So treat the output the way I do: excellent at
  ranking acts against each other, catching cliffs and dead bosses, and
  measuring what a tuning change did — not a prediction of your live win
  rate, and not a replacement for humans playing the game.
- **Built with AI coding assistance.** The code and this README were
  written with AI assistance during the hackathon window, then run,
  checked and corrected against real Archil runs; the numbers above come
  from the run receipts in this repository, not from a model.
- **No credentials anywhere.** No API keys, tokens or account details in the
  code, the configs, the sandboxes or the results. Authenticated requests
  refuse redirects, and the one-time disk token returned at disk creation is
  discarded unread.

## Repository layout

```
balance_agent/
  simulator.py      deterministic balance model; run_shard() + local CLI
  archil_runner.py  Archil disks + parallel serverless exec + read-back
  report.py         aggregates -> flags, tables and tuning suggestions
  adapters.py       data-bundle export -> simulator config (optional)
configs/
  example_config.json   synthetic, complete, safe to publish
results_example/    a small synthetic local example run and its report
results_archil_synthetic/  sanitized receipts from the real Archil run above
results/            your local run output (git-ignored)
```

## License

MIT — see [LICENSE](LICENSE).
