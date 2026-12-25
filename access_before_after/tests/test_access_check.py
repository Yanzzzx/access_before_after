import base64
import json
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models import access_reader
from ..models.compare import compare_count

# Internal users have no access to this model by default, so the tests control it.
MODEL = "ir.mail_server"
OWN = "[('smtp_user', '=', user.login)]"


@tagged("post_install", "-at_install")
class TestAccessCheck(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.is_20 = "ir.access" in cls.env
        cls.group_a = cls.env["res.groups"].create({"name": "Test A"})
        cls.group_b = cls.env["res.groups"].create({"name": "Test B"})
        cls.user = new_test_user(cls.env, "aba_user")
        cls.other = new_test_user(cls.env, "aba_other")
        cls.Server = cls.env[MODEL]
        for login in ["aba_user"] * 3 + ["aba_other"] * 7:
            cls._new_server(login)

    @classmethod
    def _new_server(cls, login):
        return cls.Server.create({"name": login, "smtp_host": "localhost", "smtp_user": login})

    def _join(self, users, groups):
        field = "group_ids" if "group_ids" in users else "groups_id"  # Odoo 17 and 18
        users.write({field: [Command.link(group.id) for group in groups]})

    def _leave(self, users, groups):
        field = "group_ids" if "group_ids" in users else "groups_id"
        users.write({field: [Command.unlink(group.id) for group in groups]})

    def _allow(self, group, operations, domain=False):
        """Give access in the way of each Odoo version."""
        model = self.env["ir.model"]._get(MODEL)
        if self.is_20:
            letters = {"create": "c", "read": "r", "write": "u", "unlink": "d"}
            return self.env["ir.access"].create({
                "name": "test", "model_id": model.id, "group_id": group.id, "domain": domain,
                "operation": "".join(v for k, v in letters.items() if k in operations),
            })
        perms = {f"perm_{op}": op in operations for op in ("read", "write", "create", "unlink")}
        access = self.env["ir.model.access"].create({
            "name": "test", "model_id": model.id, "group_id": group.id, **perms})
        if domain:
            self.env["ir.rule"].create({
                "name": "test", "model_id": model.id, "groups": group.ids,
                "domain_force": domain, **perms})
        return access

    def _run(self, before=None, **vals):
        check = self.env["access.check"].create({
            "before_file": self._encode(self._data(before)) if before else False, **vals})
        while check.state != "done":
            check.action_count()
        return check

    def _data(self, check):
        return json.loads(access_reader.file_content(check.result_file))

    def _encode(self, data):
        return base64.b64encode(json.dumps(data).encode()).decode()

    def _counts(self, check, user=None):
        data = self._data(check)
        index = data["users"].index((user or self.user).login)
        return data["models"][MODEL]["users"].get(str(index))

    def _changes(self, check, user=None):
        lines = check.line_ids.filtered(
            lambda line: line.model == MODEL and line.login == (user or self.user).login)
        return {line.operation: (line.before, line.after, line.result) for line in lines}

    # Counting

    def test_two_groups(self):
        """The main case: one group reads all, the other only its own records."""
        self._allow(self.group_a, ["read"])
        self._allow(self.group_b, ["read"], OWN)
        self._join(self.user, self.group_a + self.group_b)
        everything = self.Server.with_context(active_test=False).search_count([])
        expected = everything if self.is_20 else 3
        self.assertEqual(self._counts(self._run()), [expected, None, None, None])
        self.assertEqual(self.Server.with_user(self.user).search_count([]),
                         self.Server.search_count([]) if self.is_20 else 3)

    def test_each_operation(self):
        self._allow(self.group_b, ["read", "write", "create"], OWN)
        self._join(self.user, self.group_b)
        self.assertEqual(self._counts(self._run()), [3, 3, None, True])

    def test_no_access(self):
        self.assertIsNone(self._counts(self._run()))

    def test_archived_records_count(self):
        self._allow(self.group_b, ["read"], OWN)
        self._join(self.user, self.group_b)
        self.Server.search([("smtp_user", "=", "aba_user")], limit=1).active = False
        self.assertEqual(self._counts(self._run())[0], 3)

    def test_users_do_not_share_own_counts(self):
        self._allow(self.group_b, ["read"], OWN)
        self._join(self.user + self.other, self.group_b)
        check = self._run()
        self.assertEqual(self._counts(check)[0], 3)
        self.assertEqual(self._counts(check, self.other)[0], 7)

    def test_menus_are_counted_by_permission(self):
        """Odoo 17 and 18 hide menus in search_count(). That is not a permission."""
        data = self._data(self._run())
        entry = data["models"]["ir.ui.menu"]
        index = str(data["users"].index(self.user.login))
        self.assertEqual(entry["users"][index][0], entry["total"])
        self.env.cr.execute("SELECT COUNT(*) FROM ir_ui_menu")
        self.assertEqual(entry["total"], self.env.cr.fetchone()[0])

    def test_all_companies_of_the_user(self):
        """Records of every company of the user count, and no other company."""
        companies = self.env["res.company"].create([{"name": f"ABA {i}"} for i in range(3)])
        self.user.write({"company_ids": [(6, 0, companies[:2].ids)], "company_id": companies[1].id})
        env = access_reader.user_env(self.env, self.user)
        self.assertEqual(env.company, companies[1])
        self.assertEqual(env.companies, companies[:2])

    def test_matches_odoo_search(self):
        """For real users and models, our count is what Odoo itself returns."""
        data = self._data(self._run())
        users = self.env["res.users"].search([("login", "in", data["users"])], limit=8)
        tested = 0
        for user in users:
            index = str(data["users"].index(user.login))
            env = access_reader.user_env(self.env, user)
            for name in ("res.partner", "res.users", "res.company", "res.groups", "ir.cron", MODEL):
                counts = data["models"][name]["users"].get(index) or [None]
                try:
                    expected = env[name].search_count([])
                except AccessError:
                    expected = 0
                self.assertEqual(counts[0] or 0, expected, (user.login, name))
                tested += 1
        self.assertGreaterEqual(tested, 12)

    def test_broken_rule_does_not_stop(self):
        self._allow(self.group_b, ["read"], OWN)
        self._join(self.user, self.group_b)
        table = "ir_access" if self.is_20 else "ir_rule"
        column = "domain" if self.is_20 else "domain_force"
        self.env.flush_all()
        self.env.cr.execute(
            f"UPDATE {table} SET {column} = %s WHERE {column} = %s", ["[('nope', '=', user.id)]", OWN])
        self.env.invalidate_all()
        if self.is_20:
            self.env.transaction.invalidate_ormcache("stable")
        else:
            self.env.registry.clear_all_caches()
        with self.assertLogs("odoo.addons.access_before_after", "WARNING"):
            check = self._run()
        self.assertEqual(self._data(check)["skipped"][MODEL], "error")
        self.assertIn(MODEL, check.notes)
        self.assertIn("res.partner", self._data(check)["models"])

    def test_continue_after_time_limit(self):
        """Many short clicks give the same result as one long count."""
        path = "odoo.addons.access_before_after.models.access_check.SECONDS_PER_CLICK"
        full = self._data(self._run())
        with patch(path, 0):
            check = self.env["access.check"].create({})
            check.action_count()
            self.assertEqual(check.state, "counting")
            self.assertIn("models counted", check.progress)
            clicks = 1
            while check.state != "done":
                check.action_count()
                clicks += 1
        self.assertGreater(clicks, 10)
        self.assertEqual(self._data(check)["models"], full["models"])
        self.assertFalse(check.work)

    # Comparing

    def test_gained_and_lost(self):
        access = self._allow(self.group_b, ["read"], OWN)
        self._allow(self.group_a, ["read", "create"])
        self._join(self.user, self.group_b)
        self._join(self.other, self.group_b)
        before = self._run()
        self._leave(self.user, self.group_b)
        self._join(self.user, self.group_a)
        self._leave(self.other, self.group_b)
        after = self._run(before)
        total = str(self.Server.with_context(active_test=False).search_count([]))
        self.assertEqual(self._changes(after), {
            "read": ("3", total, "gained"), "create": ("No access", "Yes", "gained")})
        self.assertEqual(self._changes(after, self.other), {"read": ("7", "No access", "lost")})
        self.assertTrue(access.exists())

    def test_no_change(self):
        before = self._run()
        after = self._run(before)
        self.assertFalse(after.line_ids)
        self.assertEqual((after.gained_count, after.lost_count, after.unclear_count), (0, 0, 0))

    def test_new_records_are_not_a_change(self):
        self._allow(self.group_b, ["read"], OWN)
        self._allow(self.group_a, ["read"])
        self._join(self.user, self.group_b)
        self._join(self.other, self.group_a)
        before = self._run()
        for __ in range(5):
            self._new_server("aba_user")
        after = self._run(before)
        self.assertFalse(self._changes(after))
        self.assertFalse(self._changes(after, self.other))

    def test_deleted_records_are_unclear(self):
        self._allow(self.group_b, ["read"], OWN)
        self._allow(self.group_a, ["read"])
        self._join(self.user, self.group_b)
        self._join(self.other, self.group_a)
        before = self._run()
        self.Server.search([("smtp_user", "=", "aba_user")], limit=1).unlink()
        after = self._run(before)
        self.assertEqual(self._changes(after), {"read": ("3", "2", "unclear")})
        self.assertFalse(self._changes(after, self.other), "still sees everything")

    def test_archived_and_missing_users(self):
        before = self._run()
        self.other.active = False
        after = self._run(before)
        self.assertIn("aba_other", after.notes)
        self.assertFalse(after.line_ids.filtered(lambda line: line.login == "aba_other"))

    def test_model_only_in_one_version(self):
        before = self._run()
        data = self._data(before)
        data["models"]["old.only.model"] = {"max_id": 5, "total": 5, "users": {"0": [5, None, None, None]}}
        del data["models"]["res.partner"]
        after = self.env["access.check"].create({"before_file": self._encode(data)})
        while after.state != "done":
            after.action_count()
        self.assertFalse(after.line_ids)
        self.assertIn("only in the old database (1): old.only.model", after.notes)
        self.assertIn("only in this database (1): res.partner", after.notes)

    def test_portal_and_public(self):
        portal = new_test_user(self.env, "aba_portal", groups="base.group_portal")
        public = self.env.ref("base.public_user").login
        users = self._data(self._run())["users"]
        self.assertNotIn(portal.login, users)
        self.assertNotIn(public, users)
        before = self._run(include_portal=True)
        self.assertLessEqual({portal.login, public}, set(self._data(before)["users"]))
        self.assertFalse(self._run(before).line_ids)

    def test_compare_count(self):
        cases = [
            # before, after, total before, total after, result
            (None, None, 9, 9, None),
            (None, 0, 0, 0, "gained"),
            (0, None, 0, 0, "lost"),
            (3, 9, 9, 9, "gained"),
            (9, 3, 9, 9, "lost"),
            (9, 7, 9, 7, None),       # sees all before, sees all after
            (3, 2, 9, 7, "unclear"),  # 2 records deleted
            (5, 1, 9, 7, "lost"),     # lost more than what was deleted
            (3, 4, 9, 10, "unclear"),
            (3, 7, 9, 7, "gained"),
            (True, True, 9, 9, None),
            (True, None, 9, 9, "lost"),
        ]
        for *values, expected in cases:
            self.assertEqual(compare_count(*values), expected, values)

    # Safety

    def test_file_content(self):
        """The file has logins, model names and numbers. Nothing else."""
        data = self._data(self._run())
        self.assertEqual(set(data), {
            "format", "format_version", "odoo_version", "created", "users", "models", "skipped"})
        for entry in data["models"].values():
            self.assertEqual(set(entry), {"max_id", "total", "users"})
            for counts in entry["users"].values():
                self.assertTrue(all(v is None or isinstance(v, int) for v in counts))

    def test_does_not_touch_permissions(self):
        names = ["ir.access"] if self.is_20 else ["ir.model.access", "ir.rule"]
        names += ["res.groups", "res.users", "ir.attachment"]

        def picture():
            self.env.flush_all()
            result = {}
            for name in names:
                self.env.cr.execute(f"SELECT * FROM {self.env[name]._table} ORDER BY id")
                result[name] = self.env.cr.fetchall()
            return result
        start = picture()
        self._run(self._run())
        self.assertEqual(picture(), start)

    def test_bad_files(self):
        good = self._data(self._run())
        first = next(iter(good["models"]))
        bad = [b"not json", b"[]", b"{}", b"\xff\xfe"]
        for change in ({"format": "x"}, {"format_version": 2}, {"users": 3}, {"users": [1]},
                       {"models": []}, {"models": {first: {"max_id": "1; DROP", "total": 1, "users": {}}}},
                       {"models": {first: {"max_id": 1, "total": 1, "users": {"99999": [1, 1, 1, None]}}}}):
            bad.append(json.dumps({**good, **change}).encode())
        for content in bad:
            check = self.env["access.check"].create({"before_file": base64.b64encode(content).decode()})
            with self.assertRaises(UserError, msg=content[:60]):
                check.action_count()

    def test_only_administrators(self):
        with self.assertRaises(AccessError):
            self.env["access.check"].with_user(self.user).create({})
        check = self.env["access.check"].create({})
        with self.assertRaises(UserError):
            check.with_user(self.user).action_count()

    def test_python_check_is_skipped(self):
        if "mail.message" not in self.env:
            self.skipTest("Discuss is not installed")
        data = self._data(self._run())
        self.assertEqual("mail.message" in data["skipped"], not self.is_20)
        self.assertEqual("ir.attachment" in data["skipped"], not self.is_20)
        if "hr.employee" in self.env:
            self.assertIn("hr.employee", data["models"])
