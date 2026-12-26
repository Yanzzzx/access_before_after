# Access Before and After

An Odoo module that shows who gained or lost access after an upgrade.

It counts how many records each user can read, change and delete, and if they can create new ones. You do this once on the old database and once on the new one. The module then lists only the differences.

Free, LGPL-3, for every version from Odoo 10 to Odoo 20. Count on your old version, whichever it is, and compare on the new one.

The screens are in English, Brazilian Portuguese and Spanish. Each user sees the language of their Odoo profile.

## Why

Odoo 20 replaced access rights and record rules with one model, `ir.access`. Permissions from different groups now add up.

Example: a user is in group A, which can read all documents, and in group B, which can read only their own.

| | Odoo 10 to 19 | Odoo 20 |
|---|---|---|
| Documents the user can read | 3 of 10 | 10 of 10 |

The rule of group B limited the user in Odoo 10 to 19. In Odoo 20 it does not. The conversion tool of Odoo changes nothing here. It warns only when the access right and the rule are both in the old format. Nobody sees an error on the screen.

This is what the module shows. Ana could read 12 sales orders and now she can read all 48:

![Users who gained access, with the number of records before and after](access_before_after/static/description/result.png)

## How to use

1. Install the module on the old database (use the branch of your version, for example `14.0`).
2. Open Settings, Users & Companies, Access Before and After. Click New, then Count access.
3. Download the result file.
4. Upgrade your database.
5. Install the module on the new database (branch of the new version).
6. Click New, add the file from step 3 and click Count access.
7. Open Gained, Lost or Unclear to see the changes by user.

Only Settings administrators can use it.

You can also use it inside one version, for example before and after you change groups or install a module.

## What the result means

- **Gained**: the user can now do more than before.
- **Lost**: the user can now do less than before.
- **Unclear**: records were deleted or restored between the two counts, and this can explain the difference.
- **No access**: the user has no permission for that operation. This is different from "0 of 48", which means there is a permission but no matching record.

The list uses the names that people see in Odoo, for example Sales Order. You can show a column with the technical name (from Odoo 13).

Not every change is a mistake. Odoo itself changes some permissions in each version. Use the list to decide what to check.

## Your data

- The module only reads your data. It never changes a permission, a user or a business record. It writes only to its own two tables.
- The file has no record content: no names, no amounts, no record lists. It has **user logins**, the names of the models, the last record id of each model and counts.
- Logins are often email addresses. Handle the file as internal data.
- Nothing is sent to any server.

## Large databases

A count runs for about 30 seconds, saves its work and asks you to click Continue. One very slow query can take longer than that.

In our test, 506 users, 300,000 contacts and 300,000 leads took between 60 and 80 seconds on Odoo 10, 13 and 16 to 19, and 104 seconds on Odoo 20. The computer had 2 CPU cores. You can also run it from the Odoo shell:

```python
check = env["access.check"].create({})
while check.state != "done":
    check.action_count()
    env.cr.commit()
```

Portal users and the public website visitor are not counted by default. Select the option before the first count to add them. It can take much longer.

## How it counts

- Records created after the first count are ignored. The file keeps the last id of each model, and the second count stops at that id.
- Archived records are counted.
- From Odoo 13, each user is counted with all their allowed companies active. In Odoo 12 and older a user works in one company at a time, so the count uses their current company. The summary lists the users with more than one company, because for them a gain can be normal.
- Users are matched by login, and models by technical name.
- Inactive users are not counted. Users or models that exist on one side only are listed as not compared, not as a change.

## Notes about old versions

- In Odoo 10 and 11, the main administrator (`admin`, the first user) ignores all permissions. From Odoo 12 this user follows the permissions like everyone else, so the list can show many losses for `admin`. They are real.
- The longer the jump, the more changes come from Odoo itself. From Odoo 10 to 20, expect a long list. Start with Gained, and group by model.
- Many models were renamed or removed over the years. They are listed under Not compared.

## Limits

- It compares numbers. If a user loses 5 records and gains 5 others in the same model, the count is equal and nothing is shown.
- If someone edits records between the two counts, for example changes the owner, the number can change too. Make both counts while nobody is working, or on copies of the database.
- Some models decide access with their own Python code, for example `mail.message`, `mail.activity`, `mail.scheduled.message` and `ir.attachment` before Odoo 20. They are listed under Not compared.
- Database views (most reports), field permissions, menus and buttons are not checked.
- In Odoo 20, the count of `ir.attachment` includes internal files that the Odoo search hides.
- If a model was empty in the first count, only the permission itself is compared.
- The list keeps the first 20,000 changes. The totals are always complete.

## Tests

```
odoo-bin -d test_db -i access_before_after --test-tags /access_before_after --stop-after-init
```

The tests pass on Odoo 10 to 20. In each version, the read counts were also checked against the Odoo search, for each user and model of a demo database.

It was also tested on databases with demo data, upgraded in place with OpenUpgrade: 17 to 18 and 18 to 19 with CRM and Sales, and 19 to 20 with a small database. For Odoo 10 to 16, the file was compared with a separate Odoo 20 demo database. It was not tested yet with the Odoo upgrade service or with Odoo Enterprise.

## License

LGPL-3. See `LICENSE`. Made by Yan Reis. Not affiliated with Odoo S.A.
