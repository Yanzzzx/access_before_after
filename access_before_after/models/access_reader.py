"""Read the permissions of a user, for Odoo 10 to 16. This is the only Python
file that depends on the Odoo version.

These versions have two models: ir.model.access (which operations a group may
do) and ir.rule (on which records). We ask Odoo to build the SQL query with
the rules, instead of rebuilding the logic here.

Nothing in this file writes to the database.
"""
import base64

from odoo import SUPERUSER_ID, release
from odoo.models import BaseModel
from odoo.osv import expression

VERSION = release.version_info[0]

OPERATIONS = ("read", "write", "unlink", "create")

# The methods that a model can override to decide access in Python.
CHECK_METHODS = {"check_access_rights", "check_access_rule",
                 "_filter_access_rules", "_filter_access_rules_python"}

# Models that decide access in Python, but in other methods.
PYTHON_CHECK_MODELS = {"ir.attachment", "mail.activity"}


def has_python_check(model):
    """Return True if the model decides access with its own Python code.

    Some models (for example mail.message) do not rely only on the permission
    records. A count based on those records would be wrong.
    """
    return model._name in PYTHON_CHECK_MODELS or any(
        CHECK_METHODS.intersection(cls.__dict__)
        for cls in type(model).__mro__
        if cls is not BaseModel and issubclass(cls, BaseModel)
    )


def flush(env):
    """Write pending changes to the database, so SQL queries can see them."""
    if VERSION >= 16:
        env.flush_all()
    elif VERSION >= 13:
        env["res.users"].flush()


def savepoint(env):
    """Return a savepoint that does not trigger pending writes of other modules."""
    return env.cr.savepoint(flush=False) if VERSION >= 13 else env.cr.savepoint()


def file_content(value):
    """Return the bytes of a Binary field."""
    return base64.b64decode(value)


def get_max_id(model):
    model.env.cr.execute('SELECT MAX(id) FROM "%s"' % model._table)
    return model.env.cr.fetchone()[0] or 0


def get_single_company_users(users):
    """Return the logins of users with several companies, before Odoo 13.

    In Odoo 12 and older a user works in one company at a time, and the rules
    use that company. From Odoo 13 all their companies can be active.
    """
    if VERSION >= 13:
        return []
    return [user.login for user in users if len(user.company_ids) > 1]


def user_env(env, user):
    """Return an environment for the user. From Odoo 13, all their companies
    are active.
    """
    context = {"active_test": False}
    if VERSION < 13:
        return env(user=user.id, context=context)
    main = user.company_id.id
    companies = user._get_company_ids() if VERSION >= 16 else user.company_ids.ids
    context["allowed_company_ids"] = [main] + [cid for cid in companies if cid != main]
    return env(user=user.id, su=False, context=context)


def count_all(model, max_id, cache):
    """Return how many records exist up to ``max_id``, archived ones included."""
    model.env.cr.execute('SELECT COUNT(*) FROM "%s" WHERE id <= %%s' % model._table, [max_id])
    return model.env.cr.fetchone()[0]


def count_user(model, max_id, cache):
    """Return [read, write, unlink, create] for the user of ``model.env``.

    None means no permission. ``cache`` lives as long as we count one model.
    """
    result = []
    for operation in OPERATIONS:
        if not _has_permission(model, operation, cache):
            result.append(None)
        elif operation == "create":
            result.append(True)
        else:
            result.append(_count_records(model, operation, max_id, cache))
    return result


def _has_permission(model, operation, cache):
    if not _check_model_access(model, operation, cache):
        return False
    # A rule like [(0, '=', 1)] matches nothing: the same as no permission.
    names = [model._name] + list(model._inherits)
    domains = [model.env["ir.rule"]._compute_domain(name, operation) for name in names]
    return not any(domain and _is_false(domain) for domain in domains)


def _check_model_access(model, operation, cache):
    """Return True if a group of the user may do the operation on the model.

    ir.model.access.check() runs one query for each user, model and operation.
    With many users that is too slow, so we read all users of a model at once.
    If another module changes check(), or for the superuser, we call check().
    """
    Access = model.env["ir.model.access"]
    is_changed = any(
        "check" in cls.__dict__ and not cls.__module__.startswith("odoo.addons.base.")
        for cls in type(Access).__mro__
        if cls is not BaseModel and issubclass(cls, BaseModel)
    )
    if is_changed or model.env.uid == SUPERUSER_ID:
        return Access.check(model._name, operation, raise_exception=False)
    key = ("model access", operation)
    if key not in cache:
        model.env.cr.execute("""
            SELECT gu.uid
              FROM ir_model_access a
              JOIN ir_model m ON m.id = a.model_id
         LEFT JOIN res_groups_users_rel gu ON gu.gid = a.group_id
             WHERE m.model = %%s AND a.active AND a.perm_%s
               AND (a.group_id IS NULL OR gu.uid IS NOT NULL)
          GROUP BY gu.uid
        """ % operation, [model._name])
        cache[key] = {row[0] for row in model.env.cr.fetchall()}
    # None is in the set if there is a permission without a group, for everyone.
    return model.env.uid in cache[key] or None in cache[key]


def _is_false(domain):
    """Return True if the domain can never match a record.

    Read the domain from right to left: 1 is true, -1 is false, 0 is unknown.
    """
    stack = []
    for item in reversed(expression.normalize_domain(domain)):
        if item == "&":
            stack.append(min(stack.pop(), stack.pop()))
        elif item == "|":
            stack.append(max(stack.pop(), stack.pop()))
        elif item == "!":
            stack.append(-stack.pop())
        elif tuple(item) == expression.TRUE_LEAF:
            stack.append(1)
        elif tuple(item) == expression.FALSE_LEAF:
            stack.append(-1)
        elif item[1] in ("in", "not in") and item[2] in ([], ()):
            stack.append(-1 if item[1] == "in" else 1)
        else:
            stack.append(0)
    return stack.pop() == -1


def _count_records(model, operation, max_id, cache):
    """Count records with the rules of the user, archived records included."""
    query = model._where_calc([("id", "<=", max_id)], active_test=False)
    model._apply_ir_rules(query, operation)
    from_clause, where_clause, params = query.get_sql()
    # The same query gives the same number, so users can share it.
    key = (from_clause, where_clause, repr(params))
    if key not in cache:
        model.env.cr.execute(
            "SELECT COUNT(*) FROM %s WHERE %s" % (from_clause, where_clause), params)
        cache[key] = model.env.cr.fetchone()[0]
    return cache[key]
