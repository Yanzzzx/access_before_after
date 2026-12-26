import base64
import json

from odoo import release
from odoo.exceptions import AccessError, UserError
from odoo.tests import common

from ..models import access_check, access_reader
from ..models.compare import compare_count

VERSION = release.version_info[0]

# Internal users have no access to this model by default, so the tests control it.
MODEL = "ir.mail_server"
OWN = "[('smtp_user', '=', user.login)]"


def after_install(cls):
    """Run the tests when all modules are loaded."""
    if VERSION >= 12:
        return common.tagged("post_install", "-at_install")(cls)
    return common.at_install(False)(common.post_install(True)(cls))


@after_install
class TestAccessCheck(common.TransactionCase):

    def setUp(self):
        super(TestAccessCheck, self).setUp()
        self.is_20 = "ir.access" in self.env
        self.group_a = self.env["res.groups"].create({"name": "Test A"})
        self.group_b = self.env["res.groups"].create({"name": "Test B"})
        self.user = self._new_user("aba_user")
        self.other = self._new_user("aba_other")
        self.Server = self.env[MODEL]
        for login in ["aba_user"] * 3 + ["aba_other"] * 7:
            self._new_server(login)

    def _new_user(self, login, group="base.group_user"):
        Users = self.env["res.users"].with_context(no_reset_password=True)
        field = "group_ids" if "group_ids" in Users._fields else "groups_id"  # before Odoo 19
        return Users.create({
            "name": login, "login": login, field: [(6, 0, [self.env.ref(group).id])]})

    def _new_server(self, login):
        return self.Server.create({"name": login, "smtp_host": "localhost", "smtp_user": login})

    def _join(self, users, groups):
        field = "group_ids" if "group_ids" in users._fields else "groups_id"
        users.write({field: [(4, group.id) for group in groups]})

    def _leave(self, users, groups):
        field = "group_ids" if "group_ids" in users._fields else "groups_id"
        users.write({field: [(3, group.id) for group in groups]})

    def _as_user(self, records):
        return records.with_env(records.env(user=self.user.id))

    def _allow(self, group, operations, domain=False):
        """Give access in the way of each Odoo version."""
        model = self.env["ir.model"].search([("model", "=", MODEL)])
        if self.is_20:
            letters = {"create": "c", "read": "r", "write": "u", "unlink": "d"}
            return self.env["ir.access"].create({
                "name": "test", "model_id": model.id, "group_id": group.id, "domain": domain,
                "operation": "".join(v for k, v in letters.items() if k in operations),
            })
        perms = {"perm_" + op: op in operations for op in ("read", "write", "create", "unlink")}
        access = self.env["ir.model.access"].create(dict(
            perms, name="test", model_id=model.id, group_id=group.id))
        if domain:
            self.env["ir.rule"].create(dict(
                perms, name="test", model_id=model.id, groups=[(6, 0, group.ids)],
                domain_force=domain))
        return access

    def _run(self, before=None, **vals):
        check = self.env["access.check"].create(dict(
            vals, before_file=self._encode(self._data(before)) if before else False))
        while check.state != "done":
            check.action_count()
        return check

    def _data(self, check):
        return json.loads(access_reader.file_content(check.result_file).decode("utf-8"))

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
        env = access_reader.user_env(self.env, self.user)
        self.assertEqual(env[MODEL].search_count([]), expected)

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
        if VERSION < 13:
            self.skipTest("Before Odoo 13 a user works in one company at a time")
        companies = self.env["res.company"].create([{"name": "ABA %s" % i} for i in range(3)])
        self.user.write({"company_ids": [(6, 0, companies[:2].ids)], "company_id": companies[1].id})
        env = access_reader.user_env(self.env, self.user)
        self.assertEqual(env.company, companies[1])
        self.assertEqual(set(env.companies.ids), set(companies[:2].ids))

    def test_users_with_one_company_at_a_time(self):
        """A file from Odoo 12 or older warns about users with several companies."""
        company = self.env["res.company"].create({"name": "ABA"})
        self.user.write({"company_ids": [(4, company.id)]})
        check = self._run()
        data = self._data(check)
        self.assertEqual("aba_user" in data["single_company"], VERSION < 13)
        data["single_company"] = ["aba_user"]
        after = self.env["access.check"].create({"before_file": self._encode(data)})
        while after.state != "done":
            after.action_count()
        self.assertEqual("one company at a time" in after.notes, VERSION >= 13)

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
        access_reader.flush(self.env)
        self.env.cr.execute(
            "UPDATE %s SET %s = %%s WHERE %s = %%s" % (table, column, column),
            ["[('nope', '=', user.id)]", OWN])
        if VERSION >= 16:
            self.env[MODEL].invalidate_model()
        else:
            self.env[MODEL].invalidate_cache()
        if self.is_20:
            self.env.transaction.invalidate_ormcache("stable")
        elif VERSION >= 17:
            self.env.registry.clear_all_caches()
        else:
            self.env.registry.clear_caches()
        check = self._run()
        self.assertEqual(self._data(check)["skipped"][MODEL], "error")
        self.assertIn(MODEL, check.details)
        self.assertIn("res.partner", self._data(check)["models"])

    def test_continue_after_time_limit(self):
        """Many short clicks give the same result as one long count."""
        full = self._data(self._run())
        seconds = access_check.SECONDS_PER_CLICK
        access_check.SECONDS_PER_CLICK = -1
        try:
            check = self.env["access.check"].create({})
            check.action_count()
            self.assertEqual(check.state, "counting")
            self.assertIn("types of record counted", check.progress)
            clicks = 1
            while check.state != "done":
                check.action_count()
                clicks += 1
        finally:
            access_check.SECONDS_PER_CLICK = seconds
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
            "read": ("3 of " + total, "All " + total, "gained"), "create": ("No access", "Yes", "gained")})
        self.assertEqual(self._changes(after, self.other), {"read": ("7 of " + total, "No access", "lost")})
        self.assertTrue(access.exists())

    def test_names_for_people(self):
        """The screen shows names, not only technical names."""
        self.user.name = "Ana Costa"
        before = self._run()
        self._allow(self.group_a, ["read"])
        self._join(self.user, self.group_a)
        after = self._run(before)
        line = after.line_ids.filtered(lambda line: line.model == MODEL)
        label = self.env["ir.model"].search([("model", "=", MODEL)]).name
        self.assertEqual((line.user_name, line.model_name), ("Ana Costa (aba_user)", label))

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
        for _i in range(5):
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
        total = self.Server.with_context(active_test=False).search_count([])
        self.assertEqual(self._changes(after), {
            "read": ("3 of %s" % (total + 1), "2 of %s" % total, "unclear")})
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
        data["labels"]["old.only.model"] = "Old Things"
        after = self.env["access.check"].create({"before_file": self._encode(data)})
        while after.state != "done":
            after.action_count()
        self.assertFalse(after.line_ids)
        self.assertIn("only in the old database:\nOld Things (old.only.model)", after.details)
        self.assertIn("(res.partner)", after.details)
        self.assertIn("types of record could not be compared", after.notes)

    def test_portal_and_public(self):
        portal = self._new_user("aba_portal", "base.group_portal")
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
        for case in cases:
            self.assertEqual(compare_count(*case[:4]), case[4], case)

    # Safety

    def test_file_content(self):
        """The file has logins, model names and numbers. Nothing else."""
        data = self._data(self._run())
        self.assertEqual(set(data), {
            "format", "format_version", "odoo_version", "created", "users", "models", "skipped",
            "single_company", "labels"})
        for entry in data["models"].values():
            self.assertEqual(set(entry), {"max_id", "total", "users"})
            for counts in entry["users"].values():
                self.assertTrue(all(v is None or isinstance(v, int) for v in counts))

    def test_does_not_touch_permissions(self):
        names = ["ir.access"] if self.is_20 else ["ir.model.access", "ir.rule"]
        names += ["res.groups", "res.users", "ir.attachment"]

        def picture():
            access_reader.flush(self.env)
            result = {}
            for name in names:
                self.env.cr.execute("SELECT * FROM %s ORDER BY id" % self.env[name]._table)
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
            bad.append(json.dumps(dict(good, **change)).encode())
        for content in bad:
            check = self.env["access.check"].create({"before_file": base64.b64encode(content).decode()})
            with self.assertRaises(UserError):
                check.action_count()

    def test_only_administrators(self):
        with self.assertRaises(AccessError):
            self._as_user(self.env["access.check"]).create({})
        check = self.env["access.check"].create({})
        with self.assertRaises(UserError):
            self._as_user(check).action_count()

    def test_python_check_is_skipped(self):
        if "mail.message" not in self.env:
            self.skipTest("Discuss is not installed")
        data = self._data(self._run())
        self.assertEqual("mail.message" in data["skipped"], not self.is_20)
        self.assertEqual("ir.attachment" in data["skipped"], not self.is_20)
        if not self.is_20:
            label = self.env["ir.model"].search([("model", "=", "mail.message")]).name
            del data["labels"]  # like a file without names
            check = self.env["access.check"].create({"before_file": self._encode(data)})
            while check.state != "done":
                check.action_count()
            self.assertIn("%s (mail.message)" % label, check.details)
        if "hr.employee" in self.env:
            self.assertIn("hr.employee", data["models"])
