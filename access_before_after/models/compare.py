"""Compare two result files. Plain Python, no Odoo import, easy to test."""

OPERATIONS = ("read", "write", "unlink", "create")


def compare_file(before, after):
    """Return (changes, report).

    ``changes`` has only what is different. ``report`` says how much was
    compared and what could not be compared.
    """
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
                        "before": to_text(a, old["total"]),
                        "after": to_text(b, new["total"]),
                        "size": abs((b or 0) - (a or 0)) if operation != "create" else 0,
                        "result": result,
                    })
    return changes, get_report(before, after, logins, shared_models)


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


def to_text(count, total):
    """Return a count that people can read, for example "12 of 48"."""
    if count is None:
        return "No access"
    if count is True:
        return "Yes"
    if total > 1 and count == total:
        return "All %s" % total
    return "%s of %s" % (count, total) if total else "0"


def get_report(before, after, logins, shared_models):
    skipped = dict(before["skipped"], **after["skipped"])

    def skipped_for(reason):
        return sorted(name for name, why in skipped.items() if why == reason)

    companies = set() if after.get("single_company") else set(before.get("single_company", []))
    return {
        "users": len(logins),
        "models": len(shared_models),
        "missing_users": sorted(set(before["users"]) - set(logins)),
        "company_users": sorted(companies & set(logins)),
        "empty": sum(1 for name in shared_models if not before["models"][name]["total"]),
        "only_old": sorted(set(before["models"]) - set(after["models"]) - set(after["skipped"])),
        "only_new": skipped_for("missing"),
        "python": skipped_for("python"),
        "error": skipped_for("error"),
    }
