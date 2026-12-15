"""Merge shard JSONs into a Markdown balance report + dependency-free SVG.

Reads any mix of shard files and directories (``*.json`` inside), recomputes
aggregates from the per-run detail (shards stripped with --no-runs are
rejected rather than silently approximated), checks for duplicate seeds,
flags balance anomalies,
and writes ``report.md``, ``summary.json`` and SVG bar charts.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

try:  # package or flat import, so shards can run either way
    from .simulator import PROFILE_ORDER, aggregate
except ImportError:  # pragma: no cover
    from simulator import PROFILE_ORDER, aggregate

# Anomaly thresholds (rates are 0..1). Tuned to flag, not to judge: a flag
# means "a designer should look", and the report says why.
THRESHOLDS = {
    "too_hard_win_rate": 0.10,
    "too_easy_win_rate": 0.85,
    "boss_rarely_appears": 0.30,
    "boss_wall_kill_given_spawn": 0.20,
    "boss_trivial_kill_given_spawn": 0.95,
    "skill_gap_too_small": 0.05,
}
COLORS = {"novice": "#7fb3d5", "regular": "#2e86c1", "expert": "#1b4f72"}


def load_shards(paths):
    files = []
    for p in paths:
        p = Path(p)
        files.extend(sorted(p.glob("*.json")) if p.is_dir() else [p])
    shards, runs = [], []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if "runs" not in data and "aggregates" not in data:
            continue  # e.g. a summary.json sitting in the same directory
        shards.append({k: data.get(k) for k in
                       ("shard_id", "seed_base", "runs_per_combo", "config_name", "elapsed_sec")})
        if data.get("runs"):
            runs.extend(data["runs"])
        else:
            raise ValueError(f"{f}: shard has no per-run detail; re-run without --no-runs to merge")
    if not runs:
        raise ValueError("no shard runs found")
    # Duplicate seeds would silently double-count; surface them instead.
    seeds = [r["seed"] for r in runs]
    dupes = len(seeds) - len(set(seeds))
    return shards, runs, dupes


def find_anomalies(aggregates):
    t = THRESHOLDS
    flags = []
    by_act = {}
    for a in aggregates:
        by_act.setdefault(a["act_id"], {})[a["profile"]] = a
        tag = f"{a['act_id']} / {a['profile']}"
        if a["win_rate"] < t["too_hard_win_rate"]:
            flags.append({"act_id": a["act_id"], "profile": a["profile"], "kind": "too_hard",
                          "detail": f"{tag}: win rate {a['win_rate']:.0%} (< {t['too_hard_win_rate']:.0%})"})
        if a["win_rate"] > t["too_easy_win_rate"]:
            flags.append({"act_id": a["act_id"], "profile": a["profile"], "kind": "too_easy",
                          "detail": f"{tag}: win rate {a['win_rate']:.0%} (> {t['too_easy_win_rate']:.0%})"})
        if a["boss_spawn_rate"] < t["boss_rarely_appears"]:
            flags.append({"act_id": a["act_id"], "profile": a["profile"], "kind": "boss_rarely_appears",
                          "detail": f"{tag}: boss appears in only {a['boss_spawn_rate']:.0%} of runs "
                                    f"-- score threshold may be out of reach for this profile"})
        g = a["boss_kill_rate_given_spawn"]
        if g is not None and a["boss_spawn_rate"] >= t["boss_rarely_appears"]:
            if g < t["boss_wall_kill_given_spawn"]:
                flags.append({"act_id": a["act_id"], "profile": a["profile"], "kind": "boss_wall",
                              "detail": f"{tag}: boss reached but killed only {g:.0%} of the time "
                                        f"-- boss HP/armour or remaining time is the wall, not the trash mobs"})
            elif g > t["boss_trivial_kill_given_spawn"]:
                flags.append({"act_id": a["act_id"], "profile": a["profile"], "kind": "boss_trivial",
                              "detail": f"{tag}: boss killed {g:.0%} of the times it appears -- boss adds no tension"})
    for act_id, profs in by_act.items():
        if "novice" in profs and "expert" in profs:
            gap = profs["expert"]["win_rate"] - profs["novice"]["win_rate"]
            if gap < 0:
                flags.append({"act_id": act_id, "profile": None, "kind": "skill_inversion",
                              "detail": f"{act_id}: experts win LESS than novices ({gap:+.0%}) -- check the config"})
            elif gap < t["skill_gap_too_small"] and 0.1 < profs["regular" if "regular" in profs else "expert"]["win_rate"] < 0.9:
                flags.append({"act_id": act_id, "profile": None, "kind": "skill_gap_too_small",
                              "detail": f"{act_id}: expert-novice win gap only {gap:.0%} -- outcome barely rewards skill"})
    return flags


def svg_bar_chart(aggregates, metric, title, width=760):
    acts = list(dict.fromkeys(a["act_id"] for a in aggregates))
    profiles = [p for p in PROFILE_ORDER if any(a["profile"] == p for a in aggregates)]
    profiles += sorted({a["profile"] for a in aggregates} - set(profiles))
    lookup = {(a["act_id"], a["profile"]): a for a in aggregates}
    left, top, plot_h, group_gap = 50, 44, 240, 28
    plot_w = width - left - 20
    group_w = plot_w / max(len(acts), 1)
    bar_w = min(34.0, (group_w - group_gap) / max(len(profiles), 1))
    height = top + plot_h + 56
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
         f'font-family="sans-serif" font-size="12">',
         f'<rect width="{width}" height="{height}" fill="white"/>',
         f'<text x="{left}" y="22" font-size="15" font-weight="bold">{html.escape(title)}</text>']
    for i, p in enumerate(profiles):
        x = width - 20 - (len(profiles) - i) * 92
        s.append(f'<rect x="{x}" y="10" width="12" height="12" fill="{COLORS.get(p, "#888")}"/>'
                 f'<text x="{x + 16}" y="21">{html.escape(p)}</text>')
    for pct in (0, 25, 50, 75, 100):
        y = top + plot_h * (1 - pct / 100)
        s.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#ddd"/>'
                 f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#555">{pct}%</text>')
    for gi, act in enumerate(acts):
        gx = left + gi * group_w + group_gap / 2
        for pi, p in enumerate(profiles):
            a = lookup.get((act, p))
            if not a or a.get(metric) is None:
                continue
            v = a[metric]
            h = plot_h * v
            x = gx + pi * bar_w
            s.append(f'<rect x="{x:.1f}" y="{top + plot_h - h:.1f}" width="{bar_w - 3:.1f}" '
                     f'height="{h:.1f}" fill="{COLORS.get(p, "#888")}"/>'
                     f'<text x="{x + (bar_w - 3) / 2:.1f}" y="{top + plot_h - h - 4:.1f}" '
                     f'text-anchor="middle" font-size="10">{v:.0%}</text>')
        s.append(f'<text x="{gx + len(profiles) * bar_w / 2:.1f}" y="{top + plot_h + 20}" '
                 f'text-anchor="middle">{html.escape(act)}</text>')
    s.append("</svg>")
    return "\n".join(s)


def _pct(v):
    return "-" if v is None else f"{v:.1%}"


def build_report(paths, out_dir, title="Balance simulation report"):
    shards, runs, dupes = load_shards(paths)
    aggregates = aggregate(runs)
    order = {p: i for i, p in enumerate(PROFILE_ORDER)}
    act_order = {a["act_id"]: i for i, a in enumerate(aggregates)}
    aggregates.sort(key=lambda a: (act_order[a["act_id"]], order.get(a["profile"], 99)))
    flags = find_anomalies(aggregates)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    charts = {"win_rate.svg": ("win_rate", "Win rate (boss killed) by act and profile"),
               "boss_spawn_rate.svg": ("boss_spawn_rate", "Boss appearance rate by act and profile"),
               "boss_kill_given_spawn.svg": ("boss_kill_rate_given_spawn",
                                             "Boss kill rate, given it appeared")}
    for fname, (metric, chart_title) in charts.items():
        (out / fname).write_text(svg_bar_chart(aggregates, metric, chart_title), encoding="utf-8")

    lines = [f"# {title}", "",
             f"- Runs: **{len(runs):,}** from {len(shards)} shard(s)"
             + (f" (warning: {dupes} duplicate seeds)" if dupes else " (all seeds distinct)"),
             f"- Config: `{shards[0].get('config_name')}`",
             "- Win = boss killed before the round timer expires. "
             "Simplified deterministic model; see simulator docstring for assumptions.",
             "", "## Results", "",
             "| Act | Profile | Runs | Win | Boss appears | Boss killed | Kill \\| appeared | Avg score | Avg kills | Hit rate | Avg time to boss |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for a in aggregates:
        lines.append(
            f"| {a['act_id']} | {a['profile']} | {a['runs']:,} | {_pct(a['win_rate'])} | "
            f"{_pct(a['boss_spawn_rate'])} | {_pct(a['boss_kill_rate'])} | "
            f"{_pct(a['boss_kill_rate_given_spawn'])} | {a['avg_score']} | {a['avg_kills']} | "
            f"{_pct(a['hit_rate'])} | "
            f"{'-' if a['avg_time_to_boss_sec'] is None else str(a['avg_time_to_boss_sec']) + 's'} |")
    lines += ["", "## Charts", ""]
    lines += [f"![{t}]({f})" for f, (_, t) in charts.items()]
    lines += ["", f"## Anomalies ({len(flags)})", ""]
    lines += [f"- **{f['kind']}** -- {f['detail']}" for f in flags] or ["- None flagged."]
    lines += ["", "## Shards", "",
              "| Shard | Seed base | Runs/combo | Sim seconds |", "|---:|---:|---:|---:|"]
    lines += [f"| {s['shard_id']} | {s['seed_base']} | {s['runs_per_combo']} | {s['elapsed_sec']} |"
              for s in shards]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = {"total_runs": len(runs), "duplicate_seeds": dupes, "shards": shards,
               "aggregates": aggregates, "anomalies": flags}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description="Merge shard JSONs into a balance report")
    ap.add_argument("inputs", nargs="+", help="shard JSON files or directories containing them")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--title", default="Balance simulation report")
    args = ap.parse_args(argv)
    summary = build_report(args.inputs, args.out_dir, title=args.title)
    print(f"{summary['total_runs']:,} runs, {len(summary['anomalies'])} anomalies "
          f"-> {Path(args.out_dir) / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
