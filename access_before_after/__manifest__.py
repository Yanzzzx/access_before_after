{
    "name": "Access Before and After",
    "summary": "Count what each user can read, change, create and delete before "
               "an upgrade, then see who gained or lost access after it.",
    "version": "12.0.1.0.0",
    "category": "Administration",
    "author": "Yan Reis",
    "website": "https://github.com/Yanzzzx/access_before_after",
    "support": "yan@yanreis.dev.br",
    "license": "LGPL-3",
    "depends": ["base", "web"],
    "data": [
        "security/ir.model.access.csv",
        "views/access_check_views.xml",
    ],
    "images": ["static/description/banner.png"],
    "installable": True,
}
