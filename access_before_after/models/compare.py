"""Compare two result files. Plain Python, no Odoo import, easy to test."""

OPERATIONS = ("read", "write", "unlink", "create")


def compare_file(before, after):
    """Return (changes, notes). ``changes`` has only what is different."""
    changes = []
    old_index = {login: str(i) for i, login in enumerate(before["users"])}
    new_index = {login: str(i) for i, login in enumerate(after["users"])}
    logins = [login for login in before["users"] if login in new_index]
    nothing = [None] * len(OPERATIONS)

    shared_models = [name for name in before["models"] if name in after["models"]]
    for name in shared_models:
        old, new = before["models"][name], after["models"][name]
        for login in logins:
            old_counts = old["users"].get(old_index[login], nothing)
            new_counts = new["users"].get(new_index[login], nothing)
            for operation, a, b in zip(OPERATIONS, old_counts, new_counts):
                result = compare_count(a, b, old["total"], new["total"])
                if result:
                    changes.append({
                        "login": login,
                        "model": name,
                        "operation": operation,
                        "before": to_text(a),
                        "after": to_text(b),
                        "difference": int(b or 0) - int(a or 0) if operation != "create" else 0,
                        "result": result,
                    })
    return changes, get_notes(before, after, logins, shared_models)


def compare_count(before, after, total_before, total_after):
    """Return "gained", "lost", "unclear" or None (no change).

    ``total`` is the number of records that exist, up to the same last id in
    both counts. If records were deleted between the counts, a smaller number
    can be normal, so we say "unclear" and not "lost".
    """
    if before is None and after is None:
        return None
    if before is None:
        return "gained"
    if after is None:
        return "lost"
    if before is True and after is True:  # create has no number
        return None
    if before == after or (before == total_before and after == total_after):
        return None
    moved = after - before
    total_moved = total_after - total_before
    if (moved < 0 and total_moved <= moved) or (moved > 0 and total_moved >= moved):
        return "unclear"
    return "gained" if moved > 0 else "lost"


def to_text(count):
    if count is None:
        return "No access"
    return "Yes" if count is True else str(count)


def get_notes(before, after, logins, shared_models):
    notes = [
        "Compared Odoo %s with Odoo %s: %s users and %s models." % (
            before["odoo_version"], after["odoo_version"], len(logins), len(shared_models))
    ]

    def add(text, names):
        if names:
            notes.append("%s (%s): %s" % (text, len(names), ", ".join(sorted(names))))

    add("Users not compared, missing or inactive in this database",
        set(before["users"]) - set(logins))
    add("Models not compared, only in the old database",
        set(before["models"]) - set(after["models"]) - set(after["skipped"]))
    add("Models not compared, only in this database",
        {name for name, why in after["skipped"].items() if why == "missing"})
    skipped = dict(before["skipped"], **after["skipped"])
    add("Models not compared, access is decided by Python code",
        {name for name, why in skipped.items() if why == "python"})
    add("Models not compared, a permission failed (see the server log)",
        {name for name, why in skipped.items() if why == "error"})
    if not after.get("single_company"):
        add("In Odoo 12 and older, a user works in one company at a time. These users have more than "
            "one company, so it can be normal that they gained access",
            set(before.get("single_company", [])) & set(logins))
    empty = sum(1 for name in shared_models if not before["models"][name]["total"])
    if empty:
        notes.append("%s models had no records in the first count. For them, only the permission "
                     "itself was compared, not the number of records." % empty)
    return "\n".join(notes)
