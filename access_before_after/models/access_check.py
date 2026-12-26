import base64
import json
import logging
import numbers
import time

from odoo import _, api, fields, models, release
from odoo.exceptions import UserError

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
        return "Odoo %s, %s" % (release.major_version, fields.Date.context_today(self))

    # Buttons

    def action_count(self):
        """Count for a limited time. Call it again until the state is Done."""
        self.ensure_one()
        self._check_admin()
        if self.state == "done":
            raise UserError(_("This check is done. Create a new one to count again."))
        work = json.loads(self.work) if self.state == "counting" else self._start()
        self._count(work, time.time() + SECONDS_PER_CLICK)
        if work["todo"]:
            done = work["model_count"] - len(work["todo"])
            self.write({
                "state": "counting",
                "work": json.dumps(work),
                "progress": _("%(done)s of %(total)s models counted") % {
                    "done": done, "total": work["model_count"]},
            })
        else:
            self._finish(work)

    def action_open_lines(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Access changes"),
            "res_model": "access.check.line",
            "view_mode": "tree",
            "domain": [("check_id", "=", self.id)],
            "context": {
                "search_default_group_login": 1,
                "search_default_%s" % self.env.context.get("result", "gained"): 1,
            },
        }

    def _check_admin(self):
        # The count uses sudo() to read totals, so do not rely only on the menu.
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only a Settings administrator can count access."))

    # Counting

    def _start(self):
        """Choose the users and models, and remember the last id of each model."""
        access_reader.flush(self.env)
        before = self._read_before_file()
        users = self._get_users(before)
        work = {
            "users": users.mapped("login"),
            "user_ids": users.ids,
            "single_company": access_reader.get_single_company_users(users),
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
            max_id = before["models"][name]["max_id"] if before else access_reader.get_max_id(model)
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
        users = Users.search([("active", "=", True)] + domain, order="id")
        if with_public:
            users |= public.sudo()  # Odoo keeps this user inactive
        return users

    def _count(self, work, deadline):
        """Count model by model and user by user, until the deadline."""
        users = self.env["res.users"].sudo().browse(work["user_ids"])
        envs = {}
        while work["todo"]:
            name = work["todo"][0]
            entry = work["models"][name]
            cache = {}
            try:
                with access_reader.savepoint(self.env):
                    if not work["next_user"]:
                        entry["total"] = access_reader.count_all(
                            self.env[name], entry["max_id"], cache)
                    for index in range(work["next_user"], len(users)):
                        if index not in envs:
                            envs[index] = access_reader.user_env(self.env, users[index])
                        counts = access_reader.count_user(
                            envs[index][name], entry["max_id"], cache)
                        if any(value is not None for value in counts):
                            entry["users"][str(index)] = counts
                        work["next_user"] = index + 1
                        if time.time() > deadline:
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
            if time.time() > deadline:
                return

    # Result

    def _finish(self, work):
        after = {
            "format": FILE_FORMAT,
            "format_version": FILE_VERSION,
            "odoo_version": release.major_version,
            "created": "%s" % fields.Datetime.now(),
            "users": work["users"],
            "models": work["models"],
            "skipped": work["skipped"],
            "single_company": work["single_company"],
        }
        vals = {
            "state": "done",
            "work": False,
            "progress": False,
            "result_file": base64.b64encode(json.dumps(after).encode()).decode(),
            "result_filename": "access_%s_%s.json" % (release.major_version, fields.Date.today()),
            "notes": self._get_count_notes(after),
        }
        before = self._read_before_file()
        if before:
            changes, notes = compare_file(before, after)
            vals["notes"] = notes
            for result in ("gained", "lost", "unclear"):
                found = [change for change in changes if change["result"] == result]
                vals[result + "_count"] = len(found)
                if result != "unclear":
                    vals[result + "_users"] = len({change["login"] for change in found})
            if len(changes) > MAX_LINES:
                order = {"gained": 0, "lost": 1, "unclear": 2}
                changes.sort(key=lambda change: order[change["result"]])
                vals["notes"] += "\nThe list shows the first %s of %s changes." % (MAX_LINES, len(changes))
            lines = [dict(change, check_id=self.id) for change in changes[:MAX_LINES]]
            Line = self.env["access.check.line"]
            if release.version_info[0] >= 12:
                Line.create(lines)
            else:  # Odoo 10 and 11 create one record at a time
                for line in lines:
                    Line.create(line)
        self.write(vals)

    def _get_count_notes(self, after):
        notes = ["Counted %s users and %s models." % (len(after["users"]), len(after["models"]))]
        for reason, text in (
            ("python", "Not counted, access is decided by Python code"),
            ("error", "Not counted, a permission failed (see the server log)"),
        ):
            names = sorted(name for name, why in after["skipped"].items() if why == reason)
            if names:
                notes.append("%s: %s" % (text, ", ".join(names)))
        return "\n".join(notes)

    def _read_before_file(self):
        """Return the content of the old file, or None if there is no file."""
        value = self.with_context(bin_size=False).before_file
        if not value:
            return None
        try:
            data = json.loads(access_reader.file_content(value).decode("utf-8"))
            valid = self._is_valid_file(data)
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise UserError(_(
                "This file was not made by Access Before and After, or it is damaged."))
        return data

    def _is_valid_file(self, data):
        def is_number(value):
            return isinstance(value, numbers.Integral) and not isinstance(value, bool)

        text = type(u"")
        if data["format"] != FILE_FORMAT or data["format_version"] != FILE_VERSION:
            return False
        logins = data["users"] + data.get("single_company", [])
        if not all(isinstance(value, text) for value in logins + [data["odoo_version"]]):
            return False
        if not isinstance(data["skipped"], dict):
            return False
        for entry in data["models"].values():
            if not is_number(entry["max_id"]) or not is_number(entry["total"]):
                return False
            for index, counts in entry["users"].items():
                if not 0 <= int(index) < len(data["users"]) or len(counts) != 4:
                    return False
                if not all(v is None or isinstance(v, numbers.Integral) for v in counts):
                    return False
        return True
