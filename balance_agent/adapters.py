"""Adapter: game data-bundle style files -> simulator config.

Supports a JavaScript file of the form ``module.exports = { ...JSON... };``
(or plain JSON) whose ``scenes`` section carries ``rules``, ``acts``,
``monsters`` and ``bosses`` with camelCase fields (hp/armor/speed/score,
spawnTable, bossId, recommendedAtk, ...). Only the fields the simulator
needs are carried over; art, lore, drops and economy data are dropped.

The input path is always supplied by the caller -- nothing is hard-coded.
Note: the converted config still contains the source's balance numbers.
Keep it in a private location; ``--anonymize`` only renames ids/names, it
does not disguise values.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def load_bundle(path):
    """Read a ``module.exports = {...}`` JS file or plain JSON."""
    text = Path(path).read_text(encoding="utf-8").strip()
    m = re.search(r"module\.exports\s*=\s*", text)
    if m:
        text = text[m.end():].strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    return json.loads(text)


def _entity(spec, extra=()):
    out = {
        "id": spec["id"],
        "name": spec.get("name", spec["id"]),
        "hp": spec["hp"],
        "armor": spec.get("armor", 0),
        "speed": spec.get("speed", 75),
        "score": spec.get("score", 0),
        "body_radius": spec.get("bodyRadius", 30),
        "weakspot_radius": spec.get("weakspotRadius", 0),
    }
    for src, dst in extra:
        if src in spec:
            out[dst] = spec[src]
    return out


def bundle_to_config(bundle, anonymize=False, name="adapted-config"):
    scenes = bundle.get("scenes", bundle)
    rules_in = scenes.get("rules", {})
    rules = {
        "round_duration_sec": rules_in["roundDurationSec"],
        "boss_spawn_score": rules_in["bossSpawnScore"],
        "crit_multiplier": rules_in.get("critMultiplier", 2.0),
        "full_draw_sec": rules_in.get("fullDrawSec", 0.3),
    }
    monsters = [_entity(m, (("staySec", "stay_sec"), ("isElite", "is_elite")))
                for m in scenes.get("monsters", [])]
    bosses = [_entity(b) for b in scenes.get("bosses", [])]
    acts = []
    for a in scenes.get("acts", []):
        acts.append({
            "id": a["id"],
            "name": a.get("name", a["id"]),
            "recommended_atk": a.get("recommendedAtk", 10),
            "spawn_interval_sec": a.get("spawnIntervalSec", 2.0),
            "max_concurrent": a.get("maxConcurrentMonsters", 4),
            "spawn_table": [{"monster_id": e["monsterId"], "weight": e.get("weight", 1)}
                            for e in a.get("spawnTable", [])],
            "boss_id": a.get("bossId"),
        })
    # Keep only monsters/bosses actually referenced, so unused source
    # entries (future content etc.) never leak into a converted config.
    used_m = {e["monster_id"] for a in acts for e in a["spawn_table"]}
    used_b = {a["boss_id"] for a in acts if a["boss_id"]}
    monsters = [m for m in monsters if m["id"] in used_m]
    bosses = [b for b in bosses if b["id"] in used_b]

    config = {"schema_version": 1, "name": name, "rules": rules,
              "acts": acts, "monsters": monsters, "bosses": bosses}
    return anonymize_config(config) if anonymize else config


def anonymize_config(config):
    """Rename every id/name to generic labels, preserving references."""
    maps = {}
    for kind, items in (("act", config["acts"]), ("monster", config["monsters"]),
                        ("boss", config["bosses"])):
        maps[kind] = {}
        for i, item in enumerate(items, 1):
            new = f"{kind}_{i:02d}"
            maps[kind][item["id"]] = new
            item["id"] = new
            item["name"] = f"{kind.title()} {i}"
    for act in config["acts"]:
        for entry in act["spawn_table"]:
            entry["monster_id"] = maps["monster"][entry["monster_id"]]
        if act.get("boss_id"):
            act["boss_id"] = maps["boss"][act["boss_id"]]
    config["name"] = "anonymized-config"
    return config


def convert_file(input_path, anonymize=False):
    return bundle_to_config(load_bundle(input_path), anonymize=anonymize)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Convert a data-bundle file to a simulator config")
    ap.add_argument("input", help="path to the bundle .js/.json (supplied by you)")
    ap.add_argument("output", help="where to write the config JSON (keep private if it holds real numbers)")
    ap.add_argument("--anonymize", action="store_true", help="rename ids/names to generic labels")
    args = ap.parse_args(argv)
    config = convert_file(args.input, anonymize=args.anonymize)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(config['acts'])} acts, {len(config['monsters'])} monsters, "
          f"{len(config['bosses'])} bosses -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
