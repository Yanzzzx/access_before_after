from odoo import fields, models


class AccessCheckLine(models.Model):
    """One change: a user, a model and an operation. No record names or ids."""
    _name = "access.check.line"
    _description = "Access Change"
    _order = "user_name, size desc, id"
    _rec_name = "user_name"

    check_id = fields.Many2one("access.check", required=True, ondelete="cascade", index=True)
    login = fields.Char(required=True, readonly=True)
    user_name = fields.Char(string="User", required=True, readonly=True)
    model = fields.Char(string="Technical name", required=True, readonly=True)
    model_name = fields.Char(string="Record type", required=True, readonly=True)
    operation = fields.Selection(
        [("read", "Read"), ("write", "Change"), ("unlink", "Delete"), ("create", "Create")],
        string="Action", required=True, readonly=True,
    )
    before = fields.Char(readonly=True)
    after = fields.Char(readonly=True)
    # How many records changed. Only used to show the biggest changes first.
    size = fields.Integer(readonly=True, group_operator=None)
    result = fields.Selection(
        [("gained", "Gained"), ("lost", "Lost"), ("unclear", "Unclear")],
        required=True, readonly=True,
    )
