#!/usr/bin/env python3
"""Validate datadisk directories against schemas/datadisk.schema.json and check references.

Usage: validate_datadisk.py [--allow-draft] [DISK_DIR ...]
Without arguments the bundled examples are checked: examples/datadisk-*/ must pass and
examples/datadisk-invalid-*/ must each fail. Several directories are checked as one
composition (dependencies, conflicts, duplicate ids).
"""
import json
import pathlib
import re
import sys

import jsonschema
import yaml

root = pathlib.Path(__file__).resolve().parent.parent
schema = json.loads((root / "schemas/datadisk.schema.json").read_text())
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def definition(name):
    return jsonschema.Draft202012Validator(
        {"$schema": schema["$schema"], "$ref": f"#/$defs/{name}", "$defs": schema["$defs"]},
        format_checker=jsonschema.FormatChecker(),
    )


def semver(text):
    return tuple(int(part) for part in SEMVER.match(text).groups())


def load(path):
    return yaml.safe_load(path.read_text())


def conditions(node):
    """Yield every condition dict nested inside a condition."""
    yield node
    for key in ("all", "any"):
        for child in node.get(key, []):
            yield from conditions(child)
    if "not" in node:
        yield from conditions(node["not"])


def effects(items):
    for item in items or []:
        yield item
        if "once" in item:
            yield from effects(item["once"]["effects"])


def check_disk(disk_dir, allow_draft):
    """Return (errors, summary) for one disk directory."""
    errors = []

    def err(path, message):
        if path == disk_dir:
            where = "."
        else:
            try:
                where = path.relative_to(disk_dir)
            except ValueError:
                where = path
        errors.append(f"{where}: {message}")

    def validate(name, path, document):
        found = sorted(definition(name).iter_errors(document), key=lambda e: list(e.path))
        for e in found:
            err(path, f"{'/'.join(map(str, e.path))}: {e.message}")
        return not found

    manifest_path = disk_dir / "datadisk.yaml"
    if not manifest_path.is_file():
        return [f"{disk_dir}: datadisk.yaml missing"], None
    manifest = load(manifest_path)
    if not validate("manifest", manifest_path, manifest):
        return errors, None
    languages = manifest.get("languages", ["en"])

    places, npcs, dialogues, quests, lore, music = {}, {}, {}, {}, {}, {}
    for kind, store, defn, listed in (
        ("places", places, "places", True),
        ("npcs", npcs, "npcs", True),
        ("lore", lore, "lore", True),
        ("music", music, "music", True),
        ("dialogues", dialogues, "dialogue", False),
        ("quests", quests, "quest", False),
    ):
        for path in sorted((disk_dir / kind).glob("*.yaml")):
            document = load(path)
            if not validate(defn, path, document):
                continue
            for entry in document if listed else [document]:
                if entry["id"] in store:
                    err(path, f"duplicate id {entry['id']}")
                store[entry["id"]] = entry

    buildings = {}
    for path in sorted((disk_dir / "buildings").glob("*.yaml")):
        document = load(path)
        if not validate("buildings", path, document):
            continue
        if document["place"] in buildings:
            err(path, f"a second buildings file for place {document['place']}")
        buildings[document["place"]] = (path, document)

    for path in sorted((disk_dir / "rivers").glob("*.yaml")):
        document = load(path)
        # One river, or a list of them (a drainage network is hundreds of short rivers in a file).
        for river in document if isinstance(document, list) else [document]:
            validate("river", path, river)

    trails = {}
    for path in sorted((disk_dir / "trails").glob("*.yaml")):
        document = load(path)
        if not validate("trail", path, document):
            continue
        if "id" in document:
            if document["id"] in trails:
                err(path, f"duplicate trail id {document['id']}")
            trails[document["id"]] = document
        trails[path] = document

    eggs = []
    eggs_path = disk_dir / "easter_eggs.yaml"
    if eggs_path.is_file():
        document = load(eggs_path)
        if validate("easter_eggs", eggs_path, document):
            eggs = document
            seen = set()
            for egg in eggs:
                if egg["id"] in seen:
                    err(eggs_path, f"duplicate easter egg {egg['id']}")
                seen.add(egg["id"])

    knowledge = {}
    knowledge_path = disk_dir / "knowledge.yaml"
    if knowledge_path.is_file():
        document = load(knowledge_path)
        if validate("knowledge", knowledge_path, document):
            for card in document:
                if card["id"] in knowledge:
                    err(knowledge_path, f"duplicate id {card['id']}")
                knowledge[card["id"]] = card

    achievements = {}
    achievements_path = disk_dir / "achievements.yaml"
    if achievements_path.is_file():
        document = load(achievements_path)
        if validate("achievements", achievements_path, document):
            for entry in document:
                if entry["id"] in achievements:
                    err(achievements_path, f"duplicate id {entry['id']}")
                achievements[entry["id"]] = entry

    strings = {}
    for language in languages:
        path = disk_dir / "i18n" / f"{language}.yaml"
        if not path.is_file():
            err(disk_dir, f"i18n/{language}.yaml missing")
            continue
        document = load(path) or {}
        if validate("strings", path, document):
            strings[language] = document

    used = set()

    def key(path, value):
        used.add(value)
        for language, table in strings.items():
            if value not in table:
                err(path, f"text key {value} missing in {language}")

    def local(ref):
        return ":" not in ref

    for place in places.values():
        key(disk_dir / "places", place["name_key"])
        if "geo" in place and not manifest.get("world", {}).get("terrain"):
            err(disk_dir / "places", f"{place['id']}: pinned to a historical site, but the disk does not define the world's real planet")
        for ref in [place.get("parent"), place.get("locate", {}).get("from")] + [n["place"] for n in place.get("requires", {}).get("near", [])]:
            if ref and local(ref) and ref not in places:
                err(disk_dir / "places", f"{place['id']}: unknown place {ref}")
        # A place cannot be its own ancestor.
        seen, current = set(), place
        while current and current.get("parent") and local(current["parent"]):
            if current["parent"] in seen or current["parent"] == place["id"]:
                err(disk_dir / "places", f"{place['id']}: parent cycle")
                break
            seen.add(current["parent"])
            current = places.get(current["parent"])
    for place in places.values():
        if "music" in place and local(place["music"]) and place["music"] not in music:
            err(disk_dir / "places", f"{place['id']}: unknown music {place['music']}")
    if sum(1 for place in places.values() if place.get("spawn")) > 1:
        err(disk_dir / "places", "at most one place may be the spawn point")
    for npc in npcs.values():
        path = disk_dir / "npcs"
        key(path, npc["name_key"])
        if "bio_key" in npc:
            key(path, npc["bio_key"])
        if local(npc["place"]) and npc["place"] not in places:
            err(path, f"{npc['id']}: unknown place {npc['place']}")
        if local(npc["dialogue"]) and npc["dialogue"] not in dialogues:
            err(path, f"{npc['id']}: unknown dialogue {npc['dialogue']}")
    media_limits = {"png": 1 << 20, "jpg": 1 << 20, "ogg": 8 << 20}

    def media(path, relative, kind):
        file = disk_dir / relative
        if not file.is_file():
            err(path, f"media file {relative} missing")
            return
        extension = relative.rsplit(".", 1)[1]
        if (kind == "portrait") != (extension in ("png", "jpg")):
            err(path, f"{relative}: wrong type for a {kind}")
        if file.stat().st_size > media_limits[extension]:
            err(path, f"{relative} is larger than {media_limits[extension]} bytes")

    def model(path, relative):
        file = disk_dir / relative
        if not file.is_file():
            err(path, f"model {relative} missing")
        elif file.stat().st_size > 4 << 20:
            err(path, f"{relative} is larger than {4 << 20} bytes")
        elif file.read_bytes()[:4] != b"glTF":
            err(path, f"{relative} is not a glTF binary")

    def png16(path, relative):
        """Check a 16-bit greyscale PNG and return (width, height) or None."""
        file = disk_dir / relative
        if not file.is_file():
            err(path, f"media file {relative} missing")
            return None
        if file.stat().st_size > 4 << 20:
            err(path, f"{relative} is larger than {4 << 20} bytes")
        data = file.read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            err(path, f"{relative} is not a PNG")
            return None
        width, height, depth, color = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
        if depth != 16 or color != 0:
            err(path, f"{relative} must be a 16-bit greyscale PNG")
            return None
        if width < 16 or height < 16 or width * height > 4 << 20:
            err(path, f"{relative} has invalid dimensions {width}x{height}")
            return None
        return (width, height)

    def terrain(path, place):
        patch = place.get("terrain")
        if not patch:
            return
        size = png16(path, patch["heightmap"])
        water = patch.get("water")
        if water:
            other = png16(path, water)
            if size and other and size != other:
                err(path, f"{water}: water mask must match the heightmap size {size[0]}x{size[1]}")
        extent = patch["extent_m"]
        offset = patch.get("offset_m", [0, 0])
        feather = patch.get("feather_m", 100)
        core = (extent[0] / 2 - feather, extent[1] / 2 - feather)
        if abs(offset[0]) > core[0] or abs(offset[1]) > core[1]:
            err(path, f"{place['id']}: terrain anchor must stay inside the feathered core")

    def pgm(path, relative, maximum):
        """Check a binary P5 PGM and return (width, height, maxval) or None."""
        file = disk_dir / relative
        if not file.is_file():
            err(path, f"media file {relative} missing")
            return None
        if file.stat().st_size > 160 << 20:
            err(path, f"{relative} is larger than {160 << 20} bytes")
            return None
        tokens, cursor = [], 0
        data = file.read_bytes()
        while len(tokens) < 4 and cursor < len(data):
            while cursor < len(data) and data[cursor : cursor + 1].isspace():
                cursor += 1
            if cursor < len(data) and data[cursor] == ord("#"):
                while cursor < len(data) and data[cursor] != ord("\n"):
                    cursor += 1
                continue
            start = cursor
            while cursor < len(data) and not data[cursor : cursor + 1].isspace() and data[cursor] != ord("#"):
                cursor += 1
            if start < cursor:
                tokens.append(data[start:cursor])
        if len(tokens) < 4 or tokens[0] != b"P5":
            err(path, f"{relative} is not a binary P5 PGM")
            return None
        try:
            width, height, maxval = int(tokens[1]), int(tokens[2]), int(tokens[3])
        except ValueError:
            err(path, f"{relative}: invalid PGM header")
            return None
        if width != 2 * height or width < 16 or height < 8 or maxval != maximum:
            expected = "8-bit (maxval 255)" if maximum == 255 else "16-bit (maxval 65535)"
            err(
                path,
                f"{relative} must be {expected}, width = 2 x height, got {width}x{height} maxval {maxval}",
            )
            return None
        sample = 2 if maximum > 255 else 1
        if len(data) - cursor < width * height * sample:
            err(path, f"{relative}: raster is truncated")
            return None
        return (width, height, maxval)

    def world_terrain(path, manifest):
        section = manifest.get("world")
        if not section:
            return
        patch = section["terrain"]
        heightmap = pgm(path, patch["heightmap"], 65535)
        water = pgm(path, patch["water"], 255)
        if heightmap and water and heightmap[:2] != water[:2]:
            err(
                path,
                f"{patch['water']}: water mask must match the heightmap size {heightmap[0]}x{heightmap[1]}",
            )

    if "player_body" in manifest and "player_character" not in manifest:
        err(manifest_path, "player_body needs player_character, the character it describes")
    if "player_model" in manifest:
        if "player_character" not in manifest:
            err(manifest_path, "player_model needs player_character, the look it replaces")
        model(manifest_path, manifest["player_model"])
    if manifest.get("ordinal_numerals") == "sumerian" and "ordinal_font" not in manifest:
        err(manifest_path, "sumerian ordinal_numerals need an ordinal_font with cuneiform glyphs")
    if "ordinal_font" in manifest and not (manifest_path.parent / manifest["ordinal_font"]).is_file():
        err(manifest_path, f"ordinal_font {manifest['ordinal_font']} is not shipped")
    world_terrain(manifest_path, manifest)

    for npc in npcs.values():
        movement = npc.get("movement")
        if movement:
            beat = movement.get("waypoints", [])
            if movement["kind"] == "patrol" and len(beat) < 2 and not movement.get("follow"):
                err(disk_dir / "npcs", f"{npc['id']}: a patrol needs waypoints")
            if movement["kind"] == "wander" and beat:
                err(disk_dir / "npcs", f"{npc['id']}: a wanderer has no waypoints")
            if any(tag.startswith("shop:") for tag in npc.get("tags", [])):
                err(disk_dir / "npcs", f"{npc['id']}: a merchant cannot walk away from its shop")
        if "portrait" in npc:
            media(disk_dir / "npcs", npc["portrait"], "portrait")
        if "model" in npc.get("character", {}):
            model(disk_dir / "npcs", npc["character"]["model"])
    for place in places.values():
        terrain(disk_dir / "places", place)
        structure = place.get("structure")
        if structure:
            if "scenery" in place:
                err(disk_dir / "places", f"{place['id']}: scenery and structure exclude each other")
            for relative in (structure["model"], structure.get("collision")):
                if relative:
                    model(disk_dir / "places", relative)
            about = structure.get("about")
            if about and ":" not in about and about not in knowledge:
                err(disk_dir / "places", f"{place['id']}: unknown knowledge card {about}")
            achievement = structure.get("achievement")
            if achievement and ":" not in achievement and achievement not in achievements:
                err(disk_dir / "places", f"{place['id']}: unknown achievement {achievement}")
    for name, (path, document) in buildings.items():
        if name not in places:
            err(path, f"buildings of unknown place {name}")
        elif "geo" not in places[name] and "locate" not in places[name] and "at" not in places[name]:
            err(path, f"place {name} has no position of its own for the buildings to be measured from")
        for relative in sorted({item["model"] for item in document["items"]}):
            model(path, relative)
    for path, trail in ((k, v) for k, v in trails.items() if not isinstance(k, str)):
        for place in trail["places"]:
            if place not in places:
                err(path, f"trail passes unknown place {place}")
        if "model" in trail:
            model(path, trail["model"])
    for egg in eggs:
        if egg["npc"] not in npcs:
            err(eggs_path, f"{egg['id']}: unknown character {egg['npc']}")
    for track in music.values():
        key(disk_dir / "music", track["title_key"])
        media(disk_dir / "music", track["file"], "music")
    for entry in achievements.values():
        key(achievements_path, entry["title_key"])
        key(achievements_path, entry["description_key"])
    for card in knowledge.values():
        for field in ("title_key", "text_key", "credit_key"):
            key(knowledge_path, card[field])
        media(knowledge_path, card["image"], "portrait")
    for npc in npcs.values():
        if "about" in npc and npc["about"] not in knowledge:
            err(disk_dir / "npcs", f"{npc['id']}: unknown knowledge card {npc['about']}")
    for entry in lore.values():
        key(disk_dir / "lore", entry["title_key"])
        key(disk_dir / "lore", entry["text_key"])

    for quest in quests.values():
        path = disk_dir / "quests"
        key(path, quest["title_key"])
        if quest["start_stage"] not in quest["stages"]:
            err(path, f"{quest['id']}: unknown start_stage")
        for stage in quest["stages"].values():
            key(path, stage["text_key"])
            reach = stage.get("reach")
            if reach and reach["goto"] not in quest["stages"]:
                err(path, f"{quest['id']}: reach goes to unknown stage {reach['goto']}")
            if reach and local(reach["place"]) and reach["place"] not in places:
                err(path, f"{quest['id']}: reach names unknown place {reach['place']}")

    for dialogue in dialogues.values():
        path = disk_dir / "dialogues" / f"{dialogue['id']}.yaml"
        nodes = dialogue["nodes"]
        if "music" in dialogue and dialogue["music"] not in music:
            err(path, f"unknown music {dialogue['music']}")
        if dialogue.get("status") == "draft" and not allow_draft:
            err(path, "draft dialogue (review it or pass --allow-draft)")
        if dialogue["start"] not in nodes:
            err(path, "unknown start node")
        edges = {}
        for name, node in nodes.items():
            targets = []
            for choice in node.get("choices", []):
                key(path, choice["text_key"])
                if "goto" in choice:
                    targets.append(choice["goto"])
            for entry in node.get("branch", []):
                targets.append(entry["goto"])
            if "text_key" in node:
                key(path, node["text_key"])
            for target in targets:
                if target not in nodes:
                    err(path, f"node {name}: unknown goto {target}")
            if "branch" in node and "if" in node["branch"][-1]:
                err(path, f"node {name}: the last branch entry needs no condition (fallback)")
            edges[name] = [t for t in targets if t in nodes]
        reachable, todo = set(), [dialogue["start"]]
        while todo:
            current = todo.pop()
            if current in reachable or current not in nodes:
                continue
            reachable.add(current)
            todo.extend(edges[current])
        for name in sorted(set(nodes) - reachable):
            err(path, f"node {name} is unreachable")
        # Branch-only cycles would never show a node to the player.
        for name, node in nodes.items():
            if "branch" in node:
                seen, current = set(), name
                while current in nodes and "branch" in nodes[current]:
                    if current in seen:
                        err(path, f"node {name}: branch cycle")
                        break
                    seen.add(current)
                    current = nodes[current]["branch"][-1]["goto"]
        for node in nodes.values():
            blocks = [c.get("if") for c in node.get("choices", [])] + [b.get("if") for b in node.get("branch", [])]
            lists = [c.get("effects") for c in node.get("choices", [])] + [node.get("effects")]
            for block in blocks:
                for cond in conditions(block) if block else []:
                    if "quest_stage" in cond:
                        ref, stage = cond["quest_stage"]["quest"], cond["quest_stage"]["stage"]
                        if local(ref) and (ref not in quests or stage not in quests[ref]["stages"]):
                            err(path, f"unknown quest stage {ref}/{stage}")
            for item in lists:
                for effect in effects(item):
                    if "set_stage" in effect:
                        ref, stage = effect["set_stage"]["quest"], effect["set_stage"]["stage"]
                        if local(ref) and (ref not in quests or stage not in quests[ref]["stages"]):
                            err(path, f"unknown quest stage {ref}/{stage}")

    # Spoken lines: voice/voices.yaml (tool settings) and media/voice/<language>/<text_key>.ogg recordings.
    spoken = {n["text_key"] for d in dialogues.values() for n in d["nodes"].values() if "text_key" in n}
    # The intro of a quest's tablet (`excerpt.paraphrase_key`) is read aloud by the narrator voice profile.
    spoken |= {q["excerpt"]["paraphrase_key"] for q in quests.values()
               if isinstance(q.get("excerpt"), dict) and q["excerpt"].get("paraphrase_key")}
    voices_path = disk_dir / "voice" / "voices.yaml"
    if voices_path.is_file():
        voices = load(voices_path)
        if validate("voices", voices_path, voices):
            for language in voices["models"]:
                if language not in languages:
                    err(voices_path, f"model for undeclared language {language}")
            for npc_id in voices.get("npcs", {}):
                if npc_id != "narrator" and npc_id not in npcs:
                    err(voices_path, f"unknown npc {npc_id}")
    voice_dir = disk_dir / "media" / "voice"
    for file in sorted(voice_dir.glob("*/*")) if voice_dir.is_dir() else []:
        language, name = file.parent.name, file.name
        where = file.relative_to(disk_dir)
        if language not in languages:
            err(where, f"recording in undeclared language {language}")
        elif not name.endswith(".ogg") or name[:-4] not in spoken:
            err(where, "not named after a text key shown by a dialogue node (<text_key>.ogg)")
        elif file.stat().st_size > 2 << 20:
            err(where, "larger than 2 MiB")

    unused = {k for table in strings.values() for k in table} - used
    summary = {
        "id": manifest["id"], "manifest": manifest, "places": set(places), "unused": len(unused),
        "counts": f"{len(places)} places, {len(npcs)} npcs, {len(dialogues)} dialogues, {len(quests)} quests",
    }
    return errors, summary


def check_composition(summaries):
    errors, by_id = [], {}
    for summary in summaries:
        if summary["id"] in by_id:
            errors.append(f"duplicate disk id {summary['id']}")
        by_id[summary["id"]] = summary
    for summary in summaries:
        manifest = summary["manifest"]
        for dep in manifest.get("requires", []):
            other = by_id.get(dep["disk"])
            if other is None:
                errors.append(f"{summary['id']}: requires missing disk {dep['disk']}")
                continue
            have, need = semver(other["manifest"]["version"]), semver(dep["version"])
            if have[0] != need[0] or have < need:
                errors.append(f"{summary['id']}: needs {dep['disk']} >= {dep['version']} (same major)")
        for other in manifest.get("conflicts", []):
            if other in by_id:
                errors.append(f"{summary['id']}: conflicts with {other}")
    worlds = [s["id"] for s in summaries if s["manifest"].get("world")]
    if len(worlds) > 1:
        errors.append(f"two disks define the world's planet: {' and '.join(worlds)}")
    return errors


def run(dirs, allow_draft):
    summaries, errors = [], []
    for disk_dir in dirs:
        disk_errors, summary = check_disk(disk_dir, allow_draft)
        errors += [f"{disk_dir.name}/{e}" for e in disk_errors]
        if summary:
            summaries.append(summary)
    if not errors:
        errors += check_composition(summaries)
    return errors, summaries


def main(argv):
    allow_draft = "--allow-draft" in argv
    dirs = [pathlib.Path(a).resolve() for a in argv if not a.startswith("--")]
    if dirs:
        errors, summaries = run(dirs, allow_draft)
        for e in errors:
            print(e)
        for s in summaries:
            print(f"{s['id']}: {s['counts']}" + (" OK" if not errors else ""))
        return 1 if errors else 0
    failed = False
    examples = root / "examples"
    for disk_dir in sorted(examples.glob("datadisk-*/")):
        if disk_dir.name.startswith(("datadisk-invalid-", "datadisk-compose-")):
            continue
        errors, _ = run([disk_dir], False)
        failed |= bool(errors)
        print(f"{disk_dir.name}: {'FAIL' if errors else 'OK'}")
        for e in errors:
            print(f"  {e}")
    for disk_dir in sorted(examples.glob("datadisk-invalid-*/")):
        errors, _ = run([disk_dir], False)
        if errors:
            print(f"{disk_dir.name}: rejected as expected ({errors[0]})")
        else:
            failed = True
            print(f"{disk_dir.name}: FAIL, the invalid disk was accepted")
    composition = sorted(examples.glob("datadisk-compose-*/"))
    if composition:
        errors, _ = run(composition, False)
        failed |= bool(errors)
        print(f"composition of {len(composition)} disks: {'FAIL' if errors else 'OK'}")
        for e in errors:
            print(f"  {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
