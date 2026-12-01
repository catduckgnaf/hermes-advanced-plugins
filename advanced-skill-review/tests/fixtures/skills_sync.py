#!/usr/bin/python3 -I
"""Managed skill copies for Hermes homes (Andrew, 2026-11-29).

Hermes trusts a skill only when its SKILL.md physically lives in the profile's own skills folder (or an
external_dirs root). Symlinks into ~/.hermes/skills-repo resolve outside it, so every load logged
"skill file is outside the trusted skills directory". Instead of links, each placed skill is a real
folder copied from its source (the git checkout, root's skills, or the skills.sh store) and kept current
by `sync`, which runs after every skills-repo pull. A copy someone edited locally is never overwritten:
it is reported as drift until it is either pushed to the repo or reset with `reset`.

  skills_sync.py convert [--apply]          turn every outside-resolving skill link into a managed copy
  skills_sync.py sync [--apply]             refresh copies whose source changed (default: dry run)
  skills_sync.py check                      report drift, missing sources, unmanaged outside links (exit 1)
  skills_sync.py add HOME REL SOURCE        place a skill: HOME is root or a profile, REL its path under skills/
  skills_sync.py reset HOME REL             discard a local edit and recopy from source
State: ~/.hermes/state/skills-sync.json. Removed copies go to ~/backups/skills-sync/<date>/.
"""
import glob, hashlib, json, os, shutil, sys, time

H = os.path.expanduser("~/.hermes")
STATE = f"{H}/state/skills-sync.json"
BACKUP = os.path.expanduser(f"~/backups/skills-sync/{time.strftime('%Y%m%d')}")
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", "node_modules"}


def homes():
    out = {"root": f"{H}/skills"}
    for p in sorted(glob.glob(f"{H}/profiles/*/skills")):
        out[p.split("/")[-2]] = p
    return out


def dhash(d):
    h = hashlib.sha256()
    for root, dns, fns in os.walk(d, followlinks=False):
        dns[:] = sorted(x for x in dns if x not in SKIP_DIRS)
        for f in sorted(fns):
            if f.endswith(".pyc"):
                continue
            p = os.path.join(root, f)
            h.update(os.path.relpath(p, d).encode() + b"\0")
            try:
                h.update(os.readlink(p).encode() if os.path.islink(p) else open(p, "rb").read())
            except OSError:
                h.update(b"<unreadable>")
    return h.hexdigest()


def load():
    try:
        return json.load(open(STATE))
    except (OSError, ValueError):
        return {"copies": {}}


def save(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
    os.replace(tmp, STATE)


def copy_into(src, dest):
    """Replace dest (link, dir or nothing) with a fresh copy of src, atomically within its folder."""
    parent = os.path.dirname(dest)
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, f".{os.path.basename(dest)}.sync-tmp")
    if os.path.lexists(tmp):
        shutil.rmtree(tmp) if os.path.isdir(tmp) and not os.path.islink(tmp) else os.remove(tmp)
    shutil.copytree(src, tmp, symlinks=True, ignore=shutil.ignore_patterns(*SKIP_DIRS, "*.pyc"))
    if os.path.islink(dest) or os.path.isfile(dest):
        os.remove(dest)
    elif os.path.isdir(dest):
        shutil.rmtree(dest)
    os.rename(tmp, dest)


def outside_links():
    """(home, rel, realpath) for skill links whose SKILL.md resolves outside that home's skills dir."""
    found = []
    for name, root in homes().items():
        rr = os.path.realpath(root)
        for dp, dns, fns in os.walk(root):
            if "/.archive" in dp or "/.hub" in dp:
                dns[:] = []
                continue
            for d in list(dns) + fns:
                p = os.path.join(dp, d)
                if os.path.islink(p) and os.path.isfile(os.path.join(p, "SKILL.md")):
                    real = os.path.realpath(p)
                    if not real.startswith(rr + "/"):
                        found.append((name, os.path.relpath(p, root), real))
                    if d in dns:
                        dns.remove(d)
    return found


def cmd_convert(apply):
    st = load()
    links = outside_links()
    for name, rel, real in links:
        key = f"{name}|{rel}"
        if apply:
            copy_into(real, os.path.join(homes()[name], rel))
            st["copies"][key] = {"source": real, "hash": dhash(real), "synced_at": time.strftime("%F %T")}
    if apply:
        save(st)
    print(f"{'converted' if apply else 'would convert'} {len(links)} skill link(s) to managed copies")
    return 0


def cmd_sync(apply, check_only=False):
    st = load()
    hm = homes()
    updated, drift, missing_src, missing_dest = [], [], [], []
    for key, rec in sorted(st["copies"].items()):
        name, rel = key.split("|", 1)
        dest = os.path.join(hm.get(name, "/nonexistent"), rel)
        if not os.path.isdir(dest) or os.path.islink(dest):
            missing_dest.append(key)
            continue
        if not os.path.isfile(os.path.join(rec["source"], "SKILL.md")):
            missing_src.append(key)
            continue
        src_hash = dhash(rec["source"])
        dest_hash = dhash(dest)
        if dest_hash != rec["hash"]:
            if dest_hash == src_hash:
                # The local edit reached the source (e.g. an approved proposal merged to the repo): adopt it.
                if apply and not check_only:
                    rec.update(hash=src_hash, synced_at=time.strftime("%F %T"))
                updated.append(key + " (local edit now in source, adopted)")
            else:
                drift.append(key)
            continue
        if src_hash != rec["hash"]:
            updated.append(key)
            if apply and not check_only:
                copy_into(rec["source"], dest)
                rec.update(hash=src_hash, synced_at=time.strftime("%F %T"))
    # copies removed on purpose (placement policy, guard) leave the state: nothing to sync any more
    for key in missing_dest:
        if apply and not check_only:
            st["copies"].pop(key, None)
    if apply and not check_only:
        save(st)
    unmanaged = outside_links()
    verb = "would update" if (not apply or check_only) else "updated"
    print(f"skills-sync: {len(st['copies'])} managed copies; {verb} {len(updated)}; local edits {len(drift)}; "
          f"source missing {len(missing_src)}; unmanaged outside links {len(unmanaged)}"
          + (f"; dropped {len(missing_dest)} removed copies" if missing_dest else ""))
    for k in updated[:20]:
        print(f"  {verb}: {k}")
    for k in drift:
        print(f"  LOCAL EDIT (not overwritten; push it to the repo or run reset): {k}")
    for k in missing_src:
        print(f"  SOURCE MISSING: {k} -> {st['copies'][k]['source']}")
    for n, r, real in unmanaged[:10]:
        print(f"  UNMANAGED LINK: {n}|{r} -> {real} (run convert --apply)")
    return 1 if (drift or missing_src or unmanaged) else 0


def cmd_add(name, rel, source):
    hm = homes()
    if name not in hm:
        sys.exit(f"unknown home {name}")
    source = os.path.realpath(os.path.expanduser(source))
    if not os.path.isfile(os.path.join(source, "SKILL.md")):
        sys.exit(f"no SKILL.md in {source}")
    copy_into(source, os.path.join(hm[name], rel))
    st = load()
    st["copies"][f"{name}|{rel}"] = {"source": source, "hash": dhash(source), "synced_at": time.strftime("%F %T")}
    save(st)
    print(f"placed {name}|{rel} from {source}")
    return 0


def cmd_reset(name, rel):
    st = load()
    key = f"{name}|{rel}"
    rec = st["copies"].get(key) or sys.exit(f"{key} is not a managed copy")
    dest = os.path.join(homes()[name], rel)
    os.makedirs(BACKUP, exist_ok=True)
    shutil.copytree(dest, os.path.join(BACKUP, name, rel), dirs_exist_ok=True)
    copy_into(rec["source"], dest)
    rec.update(hash=dhash(rec["source"]), synced_at=time.strftime("%F %T"))
    save(st)
    print(f"reset {key} (local version saved under {BACKUP})")
    return 0


if __name__ == "__main__":
    a = sys.argv[1:]
    apply = "--apply" in a
    a = [x for x in a if x != "--apply"]
    if not a:
        print(__doc__)
        sys.exit(2)
    if a[0] == "convert":
        sys.exit(cmd_convert(apply))
    if a[0] == "sync":
        sys.exit(cmd_sync(apply))
    if a[0] == "check":
        sys.exit(cmd_sync(False, check_only=True))
    if a[0] == "add" and len(a) == 4:
        sys.exit(cmd_add(*a[1:]))
    if a[0] == "reset" and len(a) == 3:
        sys.exit(cmd_reset(*a[1:]))
    print(__doc__)
    sys.exit(2)
