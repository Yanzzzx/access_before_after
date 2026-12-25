from odoo import fields, models


class AccessCheckLine(models.Model):
    """One change: a user, a model and an operation. No record names or ids."""
    _name = "access.check.line"
    _description = "Access Change"
    _order = "login, model, id"
    _rec_name = "login"

    check_id = fields.Many2one("access.check", required=True, ondelete="cascade", index=True)
    login = fields.Char(string="User", required=True, readonly=True)
    model = fields.Char(required=True, readonly=True)
    operation = fields.Selection(
        [("read", "Read"), ("write", "Change"), ("unlink", "Delete"), ("create", "Create")],
        required=True, readonly=True,
    )
    before = fields.Char(readonly=True)
    after = fields.Char(readonly=True)
    difference = fields.Integer(string="Difference", readonly=True, group_operator=None)
    result = fields.Selection(
        [("gained", "Gained"), ("lost", "Lost"), ("unclear", "Unclear")],
        required=True, readonly=True,
    )
