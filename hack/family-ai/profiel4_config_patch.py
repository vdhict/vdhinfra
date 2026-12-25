"""Add two settings to a Hermes config.yaml, add-only (tsk-2026-11-13-108, profiel 4 to v0.23.6).

  profiel4_config_patch.py <config.yaml>
Adds top-level _default_plugins_installed: ["hermes-mobile-app-connector"] and microsoft-office under skills.disabled.
Prints yes/no only, never a line of the file. Exit 0 = patched, 3 = both already there (file untouched), 1 = stop.
"""
import re
import sys

KEY = "_default_plugins_installed"
PLUGIN = "hermes-mobile-app-connector"
SKILL = "microsoft-office"


class Stop(Exception):
    pass


def item(line):
    m = re.match(r'^( *)- +(["\']?)([A-Za-z0-9_.-]+)\2 *$', line)
    return (len(m.group(1)), m.group(3)) if m else None


def has_key(lines):
    at = [i for i, l in enumerate(lines) if re.match(r'^["\']?%s["\']? *:' % KEY, l)]
    if not at:
        return False
    if len(at) > 1:
        raise Stop("key present more than once")
    value = lines[at[0]].split(":", 1)[1].strip()
    if value:
        ok = re.match(r'^\[ *(["\']?)%s\1 *\]$' % PLUGIN, value)
    else:
        ok = any((item(l) or (0, ""))[1] == PLUGIN for l in lines[at[0] + 1:at[0] + 2])
    if not ok:
        raise Stop("key present with another value")
    return True


def skill_list(lines):
    """(has skill, insert position, indent) of the list skills.disabled."""
    top = [i for i, l in enumerate(lines) if re.match(r'^skills *:', l)]
    if len(top) != 1 or lines[top[0]].rstrip() != "skills:":
        raise Stop("anchor skills: not found exactly once")
    end = top[0] + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0] in " #"):
        end += 1
    block = [i for i in range(top[0] + 1, end) if lines[i].strip() and not lines[i].strip().startswith("#")]
    child = len(lines[block[0]]) - len(lines[block[0]].lstrip()) if block else 0
    at = [i for i in block if lines[i].rstrip() == " " * child + "disabled:"]
    if not child or len(at) != 1:
        raise Stop("anchor skills.disabled: not found exactly once")
    j, names, indent = at[0] + 1, [], None
    while j < end:
        it = item(lines[j])
        if not it or it[0] < child or (indent is not None and it[0] != indent):
            break
        indent = it[0]
        names.append(it[1])
        j += 1
    if not names:
        raise Stop("skills.disabled has no list items")
    # the list must end at a sibling, a parent or the end of the block, never inside something unread
    rest = [l for l in lines[j:end] if l.strip() and not l.strip().startswith("#")]
    if rest and (len(rest[0]) - len(rest[0].lstrip()) > child or rest[0].lstrip().startswith("-")):
        raise Stop("skills.disabled has an unreadable item")
    return SKILL in names, j, indent


def patch(text):
    """(new text, had key, had skill)."""
    lines = text.split("\n")
    key = has_key(lines)
    skill, pos, indent = skill_list(lines)
    if not skill:
        lines.insert(pos, '%s- "%s"' % (" " * indent, SKILL))
    new = "\n".join(lines)
    if not key:
        new += ("" if new.endswith("\n") else "\n") + '%s: ["%s"]\n' % (KEY, PLUGIN)
    return new, key, skill


def main(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            new, key, skill = patch(f.read())
    except Stop as e:
        print("stop: %s" % e)
        return 1
    except Exception as e:  # never a traceback: it could quote the file
        print("stop: %s" % type(e).__name__)
        return 1
    print("had live de sleutel al: %s" % ("ja" if key else "nee"))
    print("had live de skill al: %s" % ("ja" if skill else "nee"))
    if key and skill:
        return 3
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
