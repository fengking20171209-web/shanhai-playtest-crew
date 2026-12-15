"""Deterministic, standard-library-only archery balance simulator.

The model is deliberately small and event-driven: it advances from shot to
shot (processing spawns/expiries in between) instead of ticking a fixed
frame rate, so tens of thousands of runs complete in seconds on one core
and shards scale out trivially.

Model summary
-------------
* A run lasts ``rules.round_duration_sec``. Monsters spawn on the act's
  spawn interval (with seeded jitter), capped by ``max_concurrent``, picked
  by weight from the act's spawn table, and escape after ``stay_sec``.
* The player looses one arrow per ``aim_time_sec + full_draw_sec`` (seeded
  jitter), focusing the lowest-HP live monster until it dies or escapes.
* Hit probability depends on player skill, target speed and body radius.
  A hit may strike the weak spot (probability from player weak-spot rate
  and the weak-spot/body radius ratio) for ``crit_multiplier`` damage and
  half armour. Armour mitigates as ``k / (k + armour)`` with
  ``rules.armor_k`` (default 60) -- a smooth, documented assumption, not a
  claim about any particular game's internals.
* When score reaches ``rules.boss_spawn_score`` the act boss appears,
  regular spawns stop, and the rest of the round is the boss fight.
  A run is a win iff the boss is killed before time expires.

All randomness flows from one ``random.Random(seed)`` per run, so a
(config, act, profile, seed) tuple always reproduces the same result.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

DEFAULT_PROFILES = {
    "novice": {"skill": 0.60, "aim_time_sec": 1.7, "weakspot_rate": 0.14, "atk_scale": 0.95},
    "regular": {"skill": 0.74, "aim_time_sec": 1.3, "weakspot_rate": 0.25, "atk_scale": 1.0},
    "expert": {"skill": 0.86, "aim_time_sec": 1.0, "weakspot_rate": 0.38, "atk_scale": 1.05},
}

PROFILE_ORDER = ("novice", "regular", "expert")


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


class _Prepared:
    """Config with lookups/profiles resolved once, reused across runs."""

    __slots__ = ("rules", "profiles", "monsters", "bosses", "acts", "spawn_pools")

    def __init__(self, config):
        self.rules = dict(config.get("rules") or {})
        for key in ("round_duration_sec", "boss_spawn_score"):
            if key not in self.rules:
                raise ValueError(f"config.rules.{key} is required")
        self.rules.setdefault("crit_multiplier", 2.0)
        self.rules.setdefault("full_draw_sec", 0.3)
        self.rules.setdefault("armor_k", 60.0)
        self.rules.setdefault("spawn_jitter", 0.15)
        self.rules.setdefault("shot_jitter", 0.10)

        self.profiles = {k: dict(v) for k, v in DEFAULT_PROFILES.items()}
        for name, override in (config.get("profiles") or {}).items():
            self.profiles.setdefault(name, {}).update(override)

        self.monsters = {m["id"]: m for m in config.get("monsters", [])}
        self.bosses = {b["id"]: b for b in config.get("bosses", [])}
        self.acts = list(config.get("acts", []))
        if not self.acts:
            raise ValueError("config.acts must not be empty")

        # Pre-expand each spawn table into (cumulative_weight, monster) pairs.
        self.spawn_pools = {}
        for act in self.acts:
            pool, total = [], 0.0
            for entry in act.get("spawn_table", []):
                mid = entry["monster_id"]
                if mid not in self.monsters:
                    raise ValueError(f"act {act['id']}: unknown monster_id {mid!r}")
                total += float(entry.get("weight", 1))
                pool.append((total, self.monsters[mid]))
            if not pool:
                raise ValueError(f"act {act['id']}: empty spawn_table")
            self.spawn_pools[act["id"]] = (total, pool)

    def act(self, act):
        if isinstance(act, dict):
            return act
        for a in self.acts:
            if a["id"] == act:
                return a
        raise ValueError(f"unknown act {act!r}")


def _hit_probability(profile, target):
    p = profile["skill"]
    p += (float(target.get("body_radius", 30)) - 30.0) * 0.006
    p -= (float(target.get("speed", 75)) - 75.0) * 0.0022
    return _clamp(p, 0.05, 0.98)


def _weakspot_probability(profile, target):
    body = float(target.get("body_radius", 30)) or 30.0
    ratio = float(target.get("weakspot_radius", 0)) / body
    return _clamp(profile["weakspot_rate"] * (ratio / 0.40), 0.0, 0.75)


def _simulate(prep, act, profile_name, seed):
    if profile_name not in prep.profiles:
        raise ValueError(f"unknown profile {profile_name!r}")
    profile = prep.profiles[profile_name]
    rules = prep.rules
    rng = random.Random(seed)

    duration = float(rules["round_duration_sec"])
    boss_threshold = float(rules["boss_spawn_score"])
    crit_mult = float(rules["crit_multiplier"])
    armor_k = float(rules["armor_k"])
    spawn_jitter = float(rules["spawn_jitter"])
    shot_jitter = float(rules["shot_jitter"])
    shot_interval = float(profile["aim_time_sec"]) + float(rules["full_draw_sec"])
    atk = float(act.get("recommended_atk", 10)) * float(profile.get("atk_scale", 1.0))
    spawn_interval = float(act.get("spawn_interval_sec", 2.0))
    max_concurrent = int(act.get("max_concurrent", 4))
    total_weight, pool = prep.spawn_pools[act["id"]]
    boss_spec = prep.bosses.get(act.get("boss_id"))

    alive = []          # each: [hp, expiry, spec]
    boss = None         # [hp, inf, spec] once spawned
    focus = None
    score = kills = shots = hits = weakspot_hits = 0
    spawned = escaped = 0
    damage_dealt = 0.0
    boss_spawned = boss_killed = False
    time_to_boss = None
    end_time = duration

    next_spawn = 0.0
    t = shot_interval

    while t <= duration:
        # --- spawns and expiries up to this shot -------------------------
        if boss is None:
            while next_spawn <= t and next_spawn < duration:
                kept = [e for e in alive if e[1] > next_spawn]
                escaped += len(alive) - len(kept)
                alive = kept
                if len(alive) < max_concurrent:
                    r = rng.random() * total_weight
                    spec = next(s for cum, s in pool if r <= cum)
                    alive.append([float(spec["hp"]),
                                  next_spawn + float(spec.get("stay_sec", 10.0)), spec])
                    spawned += 1
                next_spawn += spawn_interval * rng.uniform(1 - spawn_jitter, 1 + spawn_jitter)
            kept = [e for e in alive if e[1] > t]
            escaped += len(alive) - len(kept)
            alive = kept
            if focus is not None and not any(e is focus for e in alive):
                focus = None

        target = boss if boss is not None else focus
        if target is None and alive:
            target = focus = min(alive, key=lambda e: (e[0], e[1]))
        if target is None:
            if next_spawn >= duration:
                break
            t = next_spawn + shot_interval  # idle until something appears
            continue

        # --- one arrow -----------------------------------------------------
        shots += 1
        spec = target[2]
        if rng.random() < _hit_probability(profile, spec):
            hits += 1
            weak = rng.random() < _weakspot_probability(profile, spec)
            armor = float(spec.get("armor", 0))
            raw = atk * rng.uniform(0.9, 1.1)
            if weak:
                weakspot_hits += 1
                raw *= crit_mult
                armor *= 0.5
            dmg = max(1.0, raw * armor_k / (armor_k + armor))
            damage_dealt += dmg
            target[0] -= dmg
            if target[0] <= 0:
                score += int(spec.get("score", 0))
                if boss is not None and target is boss:
                    boss_killed = True
                    end_time = t
                    break
                kills += 1
                alive = [e for e in alive if e is not target]
                focus = None
                if (not boss_spawned and boss_spec is not None
                        and score >= boss_threshold):
                    boss_spawned = True
                    time_to_boss = t
                    alive = []  # arena clears for the boss fight
                    boss = [float(boss_spec["hp"]), float("inf"), boss_spec]

        t += shot_interval * rng.uniform(1 - shot_jitter, 1 + shot_jitter)

    return {
        "act_id": act["id"],
        "profile": profile_name,
        "seed": seed if isinstance(seed, (int, str)) else str(seed),
        "win": boss_killed,
        "boss_spawned": boss_spawned,
        "boss_killed": boss_killed,
        "score": score,
        "kills": kills,
        "shots": shots,
        "hits": hits,
        "weakspot_hits": weakspot_hits,
        "monsters_spawned": spawned,
        "monsters_escaped": escaped,
        "damage_dealt": round(damage_dealt, 1),
        "time_to_boss_sec": round(time_to_boss, 2) if time_to_boss is not None else None,
        "boss_hp_remaining_pct": (
            round(100.0 * max(boss[0], 0.0) / float(boss_spec["hp"]), 1)
            if boss is not None and boss_spec else None),
        "duration_used_sec": round(min(end_time, duration), 2),
    }


def simulate_run(config, act, profile_name, seed):
    """Simulate one run. ``act`` is an act dict or act id. Returns a dict."""
    prep = _Prepared(config)
    return _simulate(prep, prep.act(act), profile_name, seed)


def aggregate(runs):
    """Aggregate run dicts by (act_id, profile)."""
    groups = {}
    for r in runs:
        groups.setdefault((r["act_id"], r["profile"]), []).append(r)
    out = []
    for (act_id, profile), rs in groups.items():  # insertion order = act order
        n = len(rs)
        spawned = sum(r["boss_spawned"] for r in rs)
        killed = sum(r["boss_killed"] for r in rs)
        boss_times = [r["time_to_boss_sec"] for r in rs if r["time_to_boss_sec"] is not None]
        out.append({
            "act_id": act_id, "profile": profile, "runs": n,
            "win_rate": round(sum(r["win"] for r in rs) / n, 4),
            "boss_spawn_rate": round(spawned / n, 4),
            "boss_kill_rate": round(killed / n, 4),
            "boss_kill_rate_given_spawn": round(killed / spawned, 4) if spawned else None,
            "avg_score": round(sum(r["score"] for r in rs) / n, 1),
            "avg_kills": round(sum(r["kills"] for r in rs) / n, 2),
            "avg_shots": round(sum(r["shots"] for r in rs) / n, 1),
            "hit_rate": round(sum(r["hits"] for r in rs) / max(sum(r["shots"] for r in rs), 1), 4),
            "avg_time_to_boss_sec": round(sum(boss_times) / len(boss_times), 1) if boss_times else None,
        })
    return out


def run_shard(config, shard_id, runs_per_combo, seed_base, profiles=PROFILE_ORDER):
    """Run every (act x profile) combo ``runs_per_combo`` times.

    Seeds are strings ``seed_base:shard:act:profile:i`` -- distinct across
    shards/combos by construction and reproducible across machines, which
    is what makes independently-scheduled shards safe to merge.
    """
    prep = _Prepared(config)
    started = time.perf_counter()
    runs = []
    for act in prep.acts:
        for profile in profiles:
            for i in range(int(runs_per_combo)):
                seed = f"{seed_base}:{shard_id}:{act['id']}:{profile}:{i}"
                runs.append(_simulate(prep, act, profile, seed))
    return {
        "shard_id": shard_id,
        "seed_base": seed_base,
        "runs_per_combo": int(runs_per_combo),
        "config_name": config.get("name"),
        "elapsed_sec": round(time.perf_counter() - started, 3),
        "aggregates": aggregate(runs),
        "runs": runs,
    }


def load_config(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Archery balance simulator (one shard)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--shard-id", type=int, default=0)
    ap.add_argument("--runs-per-combo", type=int, default=250)
    ap.add_argument("--seed-base", type=int, default=20261213)
    ap.add_argument("--profiles", default=",".join(PROFILE_ORDER))
    ap.add_argument("--out", help="write shard JSON here (default: print aggregates only)")
    ap.add_argument("--no-runs", action="store_true", help="omit per-run detail from output")
    args = ap.parse_args(argv)

    config = load_config(args.config)
    shard = run_shard(config, args.shard_id, args.runs_per_combo, args.seed_base,
                      profiles=tuple(p.strip() for p in args.profiles.split(",") if p.strip()))
    n = len(shard["runs"])
    if args.no_runs:
        shard = {k: v for k, v in shard.items() if k != "runs"}
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(shard, ensure_ascii=False), encoding="utf-8")
        print(f"shard {args.shard_id}: {n} runs in {shard['elapsed_sec']}s -> {out}")
    else:
        print(json.dumps({k: v for k, v in shard.items() if k != "runs"},
                         ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
