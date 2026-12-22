"""The race list of the race windows (World tab: Races...; Tools / Viewers: Race preview), without any window: which races a type and a find
text leave, how a race is titled (its id, or the in-game track name with resolved names) and which languages the strings offer.
race_list_widget.py is the one list both windows show."""
import race_preview

ALL = "all"
DEFAULT_LANGUAGE = "English"


def race_types(races):
    return [ALL] + sorted(set(str(r["type"]) for r in races))


def filter_races(races, kind=ALL, find="", strings=None):
    """The races of a type whose id, or in-game track name (with strings, whether or not resolved names are shown), holds the find text."""
    find = (find or "").strip().lower()
    out = []
    for r in races:
        if kind != ALL and str(r["type"]) != kind:
            continue
        if find and find not in str(r["race"]).lower() and not (strings and find in str(race_title(r, strings, True)).lower()):
            continue
        out.append(r)
    return out


def race_title(race, strings=None, resolved=False):
    """The race id, or with resolved names the in-game track name followed by the id (the id when the game has no string)."""
    if resolved:
        name = race_preview.display_name(race, strings or {})[0]
        if name:
            return "%s  [%s]" % (name, str(race["race"]).split("/")[-1])
    return race["race"]


def race_line(race, strings=None, resolved=False):
    return "%s   %s   %s" % (race_title(race, strings, resolved), race["type"], race["region"])


def languages(strings_by_language):
    return sorted(strings_by_language or []) or [DEFAULT_LANGUAGE]


def pick_language(current, available):
    """The language to show: the current one if the strings have it, else English, else the first."""
    if current in available:
        return current
    return DEFAULT_LANGUAGE if DEFAULT_LANGUAGE in available else available[0]
