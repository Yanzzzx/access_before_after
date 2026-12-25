"""Read the permissions of a user. This is the only file that depends on the
Odoo version.

Odoo 17 to 19 have two models: ir.model.access (which operations a group may
do) and ir.rule (on which records). Odoo 20 has one model, ir.access. In every
version we ask Odoo for the final domain instead of rebuilding the logic here.

In Odoo 17 and 18 a domain is a plain list. From Odoo 19 it is a Domain object.

Nothing in this file writes to the database.
"""
import base64

from odoo.models import BaseModel

try:
    from odoo.fields import Domain
    ALL_RECORDS = Domain.TRUE
except ImportError:  # Odoo 17 and 18
    from odoo.osv import expression
    Domain = None
    ALL_RECORDS = []

OPERATIONS = ("read", "write", "unlink", "create")

# The methods that a model can override to decide access in Python.
if hasattr(BaseModel, "_check_access"):
    CHECK_METHODS = {"_check_access"}
else:  # Odoo 17
    CHECK_METHODS = {"check_access_rights", "check_access_rule",
                     "_filter_access_rules", "_filter_access_rules_python"}

# Classes that override these methods without changing the result of a plain
# check. hr.employee only reacts to a private context key.
HARMLESS_OVERRIDES = {"odoo.addons.hr.models.hr_employee"}

# Models that decide access in Python before Odoo 20, but in other methods.
PYTHON_CHECK_MODELS = {"ir.attachment", "mail.scheduled.message"}


def has_python_check(model):
    """Return True if the model decides access with its own Python code.

    Some models (for example mail.message in Odoo 19) do not rely only on the
    permission records. A count based on those records would be wrong.
    """
    if model._name in PYTHON_CHECK_MODELS and "ir.access" not in model.env:
        return True
    return any(
        CHECK_METHODS & cls.__dict__.keys() and cls.__module__ not in HARMLESS_OVERRIDES
        for cls in type(model).__mro__
        if cls is not BaseModel and issubclass(cls, BaseModel)
    )


def user_env(env, user):
    """Return an environment for the user, with all their companies active."""
    main = user.company_id.id
    others = [cid for cid in user._get_company_ids() if cid != main]
    return env(
        user=user.id,
        su=False,
        context={"allowed_company_ids": [main, *others], "active_test": False},
    )


def access_domain(model, operation):
    """Return the domain of records on which the user of ``model.env`` may do
    ``operation``, or None if the user may not do it on any record.
    """
    env = model.env
    if "ir.access" in env:  # Odoo 20
        domain = model._access_domain(operation)
        # Resolve conditions like ('order_id', 'access', 'read'), only to know
        # if the result is "nothing". The original domain is the one we count.
        resolved = domain.map_conditions(
            lambda cond: cond.optimize_dynamic(model.sudo()) if cond.operator == "access" else cond
        )
        return None if resolved.is_false() else domain

    # Odoo 17 to 19
    if not env["ir.model.access"].check(model._name, operation, raise_exception=False):
        return None
    domain = env["ir.rule"]._compute_domain(model._name, operation)
    if Domain is None:
        return None if domain and expression.is_false(model, domain) else domain
    domain = Domain(domain)
    return None if domain.is_false() else domain


def up_to_id(domain, max_id):
    """Return the domain, limited to records created up to ``max_id``."""
    if Domain is None:
        return expression.AND([domain, [("id", "<=", max_id)]])
    return domain & Domain("id", "<=", max_id)


def file_content(value):
    """Return the bytes of a Binary field. Odoo 17 to 19 give base64 text,
    Odoo 20 gives an object with the content.
    """
    return value.content if hasattr(value, "content") else base64.b64decode(value)


def is_shareable(model, domain):
    """Return True if the domain gives the same count for every user.

    This lets us run one query for many users. When in doubt, return False:
    the only cost is one more query.
    """
    if isinstance(domain, list):  # Odoo 17 and 18
        conditions = [item for item in domain if not isinstance(item, str)]
        if any(len(item) != 3 for item in conditions):
            return False
        # (1, '=', 1) and (0, '=', 1) mean "all" and "nothing"
        conditions = [item for item in conditions if not isinstance(item[0], int)]
    elif domain.is_true() or domain.is_false():
        return True
    else:
        conditions = [(c.field_expr, c.operator, c.value) for c in domain.iter_conditions()]
        if not conditions:
            return False
    return all(_is_shareable_condition(model, *condition) for condition in conditions)


def _is_shareable_condition(model, path, operator, value):
    field = None
    for name in path.split("."):
        field = model._fields.get(name) if model is not None else None
        if field is None or not field.store or field.company_dependent:
            return False
        model = model.env[field.comodel_name] if field.relational else None

    if operator == "access":
        return False
    if operator.startswith(("any", "not any")):
        return (field.relational and isinstance(value, list if Domain is None else Domain)
                and is_shareable(model, value))
    is_collection = isinstance(value, (list, tuple, set, frozenset)) or type(value).__name__ == "OrderedSet"
    # A text value on a relation starts a name search, which can depend on the user.
    allowed = (int, type(None)) if field.relational else (int, float, str, type(None))
    return all(isinstance(item, allowed) for item in (value if is_collection else [value]))
