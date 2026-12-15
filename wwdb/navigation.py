"""Sections shown in the header, each with its pages as tabs.

Each section is one header link; its pages are the tabs, and the header
link opens the first tab. To add a page to a section, add its URL name
here. Sections are shown only to logged-in users, and a section marked
admin_only only to administrators (its pages refuse others anyway).

Sections follow how the app is used: the winches now (Live), what is logged every day (Casts),
each cruise, the equipment, its maintenance, printed reports, what is set
up before a cruise (Setup), and the services behind it all (System).
"""

from django.urls import NoReverseMatch, reverse

# (key, title, admin_only, [(URL name, tab label), ...])
SECTIONS = [
    ('live', 'Live', False, [
        ('live_dashboard', 'Live'),
    ]),
    ('casts', 'Casts', False, [
        ('castreport', 'Casts'),
        ('charts', 'Winch plots'),
    ]),
    ('cruises', 'Cruises', False, [
        ('cruiseconfigurehome', 'Cruises'),
    ]),
    ('equipment', 'Equipment', False, [
        ('winchlist', 'Winches'),
        ('wirelist', 'Tension members'),
        ('sheavelist', 'Sheaves'),
        ('loadcelllist', 'Load cells'),
    ]),
    ('maintenance', 'Maintenance', False, [
        ('cutbackreterminationlist', 'Cutbacks/reterminations'),
        ('calibrationlist', 'Calibrations'),
        ('breaktestlist', 'Break tests'),
        ('lubricationlist', 'Lubrications'),
        ('wirelocationlist', 'Transfers'),
        ('record_checks', 'Record checks'),
    ]),
    ('reports', 'Reports', False, [
        ('safeworkingtensions', 'Safe working tensions'),
        ('since_last_break_test', 'Since last break test'),
        ('maintenance_due', 'Maintenance due'),
    ]),
    ('setup', 'Setup', False, [
        ('sitesettings', 'Vessel'),
        ('integrations', 'Integrations'),
        ('operatorlist', 'Operators'),
        ('deploymentlist', 'Deployment types'),
        ('terminationtypelist', 'Termination types'),
        ('lubricationtypelist', 'Lubrication types'),
        ('wireropedatalist', 'Wire types'),
    ]),
    ('system', 'System', True, [
        ('logging_status', 'Logging status'),
        ('servicestatus', 'Service status'),
    ]),
]

# Pages that are not tabs but belong to a section, so its header link is
# highlighted on them (URL name -> section key).
SECTION_OF_PAGE = {
    'winchdetail': 'equipment',
    'wiredetail': 'equipment',
    'sheavedetail': 'equipment',
    'loadcelldetail': 'equipment',
    'cruisereport': 'cruises',
    'cruise_rvss': 'cruises',
    'castdetail': 'casts',
    'calibrationdetail': 'maintenance',
    'calibrationedit': 'maintenance',
    'calibrationlogsheet': 'maintenance',
}


def section_nav(request):
    """Template context: `sections`, the header links in order, and
    `current_section` (with its tabs) when the page belongs to one.
    Visitors who are not logged in get none: every section needs a login."""
    user = getattr(request, 'user', None)
    if not (user and user.is_authenticated):
        return {'sections': [], 'current_section': None}
    match = getattr(request, 'resolver_match', None)
    url_name = match.url_name if match else None
    is_admin = user.is_superuser

    sections = []
    current = None
    for key, title, admin_only, tabs in SECTIONS:
        if admin_only and not is_admin:
            continue
        try:
            tab_list = [
                {'url': reverse(name), 'label': label, 'active': name == url_name}
                for name, label in tabs
            ]
        except NoReverseMatch:
            continue
        is_tab = any(tab['active'] for tab in tab_list)
        section = {
            'key': key, 'title': title, 'url': tab_list[0]['url'], 'tabs': tab_list,
            'active': is_tab or SECTION_OF_PAGE.get(url_name) == key,
            'is_tab': is_tab,
        }
        sections.append(section)
        if is_tab:
            current = section

    return {'sections': sections, 'current_section': current}
