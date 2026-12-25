import base64
import binascii
import json
import logging
import time

from odoo import api, fields, models, release
from odoo.exceptions import UserError
from odoo.tools import SQL

from . import access_reader
from .compare import compare_file

_logger = logging.getLogger(__name__)

FILE_FORMAT = "access_before_after"
FILE_VERSION = 1

# Odoo stops a request after 60 seconds of CPU time by default. Stop before
# that, save the progress and let the user continue.
SECONDS_PER_CLICK = 30

# Permission records are not business data, and they change in Odoo 20.
IGNORED_MODELS = {
    "access.check", "access.check.line",
    "ir.model.access", "ir.rule", "ir.access",
}

# Keeps the screen usable if a group with many users changes. Totals are complete.
MAX_LINES = 20000


class AccessCheck(models.Model):
    _name = "access.check"
    _description = "Access Check"
    _order = "id desc"

    name = fields.Char(required=True, default=lambda self: self._default_name())
    state = fields.Selection(
        [("draft", "New"), ("counting", "Counting"), ("done", "Done")],
        default="draft", required=True, readonly=True, copy=False,
    )
    include_portal = fields.Boolean(
        string="Include portal and public users",
        help="Also count portal users and the public website visitor. "
             "This can take long if you have many portal users.",
    )
    # attachment=False keeps the files in this table, not in ir.attachment.
    before_file = fields.Binary(
        string="File from the old database", attachment=False,
        help="Leave empty on the old database. On the new database, add the "
             "file that you downloaded from the old one.",
    )
    before_filename = fields.Char()
    result_file = fields.Binary(string="Result file", attachment=False, readonly=True, copy=False)
    result_filename = fields.Char(readonly=True, copy=False)
    progress = fields.Char(readonly=True, copy=False)
    # Unfinished work, as JSON. Emptied when the count is done.
    work = fields.Text(readonly=True, copy=False)
    notes = fields.Text(readonly=True, copy=False)
    line_ids = fields.One2many("access.check.line", "check_id", readonly=True)
    gained_count = fields.Integer(string="Gained", readonly=True, copy=False)
    lost_count = fields.Integer(string="Lost", readonly=True, copy=False)
    unclear_count = fields.Integer(string="Unclear", readonly=True, copy=False)
    gained_users = fields.Integer(string="Users who gained access", readonly=True, copy=False)
    lost_users = fields.Integer(string="Users who lost access", readonly=True, copy=False)

    @api.model
    def _default_name(self):
        return f"Odoo {release.major_version}, {fields.Date.context_today(self)}"

    # Buttons

    def action_count(self):
        """Count for a limited time. Call it again until the state is Done."""
        self.ensure_one()
        self._check_admin()
        if self.state == "done":
            raise UserError(self.env._("This check is done. Create a new one to count again."))
        work = json.loads(self.work) if self.state == "counting" else self._start()
        self._count(work, time.monotonic() + SECONDS_PER_CLICK)
        if work["todo"]:
            done = work["model_count"] - len(work["todo"])
            self.write({
                "state": "counting",
                "work": json.dumps(work),
                "progress": self.env._("%(done)s of %(total)s models counted",
                                       done=done, total=work["model_count"]),
            })
        else:
            self._finish(work)

    def action_open_lines(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Access changes"),
            "res_model": "access.check.line",
            "view_mode": "list",
            "domain": [("check_id", "=", self.id)],
            "context": {
                "search_default_group_login": 1,
                f"search_default_{self.env.context.get('result', 'gained')}": 1,
            },
        }

    def _check_admin(self):
        # The count uses sudo() to read totals, so do not rely only on the menu.
        if not self.env.user.has_group("base.group_system"):
            raise UserError(self.env._("Only a Settings administrator can count access."))

    # Counting

    def _start(self):
        """Choose the users and models, and remember the last id of each model."""
        before = self._read_before_file()
        users = self._get_users(before)
        work = {
            "users": users.mapped("login"),
            "user_ids": users.ids,
            "models": {},
            "skipped": {},
            "todo": [],
        }
        for name in sorted(self.env.registry):
            model = self.env[name]
            if name in IGNORED_MODELS or model._abstract or model._transient or not model._auto:
                continue
            if before and name not in before["models"]:
                if name not in before["skipped"]:
                    work["skipped"][name] = "missing"
                continue
            if access_reader.has_python_check(model):
                work["skipped"][name] = "python"
                continue
            # Only count records up to the last id of the first count. Records
            # created later cannot look like a permission change.
            max_id = before["models"][name]["max_id"] if before else self._get_max_id(model)
            work["models"][name] = {"max_id": max_id, "total": 0, "users": {}}
            work["todo"].append(name)
        work["model_count"] = len(work["todo"])
        work["next_user"] = 0
        return work

    def _get_users(self, before):
        Users = self.env["res.users"].sudo().with_context(active_test=False)
        public = self.env.ref("base.public_user", raise_if_not_found=False) or Users
        if before:
            # The type of a user can change, so only the login matters here.
            domain = [("login", "in", before["users"])]
            with_public = public.sudo().login in before["users"] if public else False
        else:
            domain = [] if self.include_portal else [("share", "=", False)]
            with_public = self.include_portal
        users = Users.search([("active", "=", True), *domain], order="id")
        if with_public:
            users |= public.sudo()  # Odoo keeps this user inactive
        return users

    def _get_max_id(self, model):
        self.env.cr.execute(SQL("SELECT MAX(id) FROM %s", SQL.identifier(model._table)))
        return self.env.cr.fetchone()[0] or 0

    def _count(self, work, deadline):
        """Count model by model and user by user, until the deadline."""
        users = self.env["res.users"].sudo().browse(work["user_ids"])
        envs = {}
        while work["todo"]:
            name = work["todo"][0]
            entry = work["models"][name]
            cache = {}
            try:
                with self.env.cr.savepoint(flush=False):
                    if not work["next_user"]:
                        entry["total"] = self._count_records(
                            self.env[name].sudo(), access_reader.ALL_RECORDS, entry["max_id"], cache)
                    for index in range(work["next_user"], len(users)):
                        if index not in envs:
                            envs[index] = access_reader.user_env(self.env, users[index])
                        counts = self._count_user(envs[index][name], entry["max_id"], cache)
                        if any(value is not None for value in counts):
                            entry["users"][str(index)] = counts
                        work["next_user"] = index + 1
                        if time.monotonic() > deadline:
                            break
            except Exception:  # noqa: BLE001
                # A broken custom rule must not stop the whole count.
                _logger.warning("Access check: could not count %s", name, exc_info=True)
                del work["models"][name]
                work["skipped"][name] = "error"
                work["next_user"] = len(users)
            if work["next_user"] < len(users):
                return
            work["todo"].pop(0)
            work["next_user"] = 0
            if time.monotonic() > deadline:
                return

    def _count_user(self, model, max_id, cache):
        """Return [read, write, unlink, create]. None means no permission."""
        result = []
        own = []  # domains that depend on this user, with their counts
        for operation in access_reader.OPERATIONS:
            domain = access_reader.access_domain(model, operation)
            if domain is None:
                result.append(None)
            elif operation == "create":
                result.append(True)
            elif access_reader.is_shareable(model, domain):
                result.append(self._count_records(model.sudo(), domain, max_id, cache))
            else:
                count = next((number for known, number in own if known == domain), None)
                if count is None:
                    count = self._count_records(model.sudo(), domain, max_id)
                    own.append((domain, count))
                result.append(count)
        return result

    def _count_records(self, model, domain, max_id, cache=None):
        """Count records, archived ones included. ``model`` must be in sudo mode:
        the permission of the user is already in the domain.
        """
        key = repr(domain)
        if cache is not None and key in cache:
            return cache[key]
        # search_count() does the same, but some models change it for the screen.
        # In Odoo 18, ir.ui.menu uses it to hide menus from each user.
        number = len(model.with_context(active_test=False)._search(
            access_reader.up_to_id(domain, max_id)))
        if cache is not None:
            cache[key] = number
        return number

    # Result

    def _finish(self, work):
        after = {
            "format": FILE_FORMAT,
            "format_version": FILE_VERSION,
            "odoo_version": release.major_version,
            "created": fields.Datetime.to_string(fields.Datetime.now()),
            "users": work["users"],
            "models": work["models"],
            "skipped": work["skipped"],
        }
        vals = {
            "state": "done",
            "work": False,
            "progress": False,
            "result_file": base64.b64encode(json.dumps(after).encode()).decode(),
            "result_filename": f"access_{release.major_version}_{fields.Date.today()}.json",
            "notes": self._get_count_notes(after),
        }
        before = self._read_before_file()
        if before:
            changes, notes = compare_file(before, after)
            vals["notes"] = notes
            for result in ("gained", "lost", "unclear"):
                found = [change for change in changes if change["result"] == result]
                vals[f"{result}_count"] = len(found)
                if result != "unclear":
                    vals[f"{result}_users"] = len({change["login"] for change in found})
            if len(changes) > MAX_LINES:
                order = {"gained": 0, "lost": 1, "unclear": 2}
                changes.sort(key=lambda change: order[change["result"]])
                vals["notes"] += f"\nThe list shows the first {MAX_LINES} of {len(changes)} changes."
            self.env["access.check.line"].create([
                {**change, "check_id": self.id} for change in changes[:MAX_LINES]
            ])
        self.write(vals)

    def _get_count_notes(self, after):
        notes = [f"Counted {len(after['users'])} users and {len(after['models'])} models."]
        for reason, text in (
            ("python", "Not counted, access is decided by Python code"),
            ("error", "Not counted, a permission failed (see the server log)"),
        ):
            names = sorted(name for name, why in after["skipped"].items() if why == reason)
            if names:
                notes.append(f"{text}: {', '.join(names)}")
        return "\n".join(notes)

    def _read_before_file(self):
        """Return the content of the old file, or None if there is no file."""
        value = self.with_context(bin_size=False).before_file
        if not value:
            return None
        try:
            data = json.loads(access_reader.file_content(value))
            valid = data["format"] == FILE_FORMAT and data["format_version"] == FILE_VERSION
            valid = valid and all(isinstance(login, str) for login in data["users"])
            valid = valid and isinstance(data["skipped"], dict) and isinstance(data["odoo_version"], str)
            for entry in data["models"].values():
                valid = valid and type(entry["max_id"]) is int and type(entry["total"]) is int
                for index, counts in entry["users"].items():
                    valid = valid and 0 <= int(index) < len(data["users"]) and len(counts) == 4
                    valid = valid and all(v is None or isinstance(v, int) for v in counts)
        except (ValueError, KeyError, TypeError, AttributeError, binascii.Error):
            valid = False
        if not valid:
            raise UserError(self.env._(
                "This file was not made by Access Before and After, or it is damaged."))
        return data
