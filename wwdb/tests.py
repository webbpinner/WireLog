"""Tests for the WireLog web app.

Run them in the web container:

    docker compose exec web python manage.py test

They use a throwaway SQLite database, never persistent/winchdb.db, and do
not touch the MySQL telemetry database.
"""
import json
import os
import re
from pathlib import Path
from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import User
from django.db import transaction
from django import forms
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.html import HTMLParseError, parse_html
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone

from .forms import StartCastForm
from .models import (
    Breaktest, Cast, Cruise, DeploymentType, Lubrication, LubricationType, SiteSettings,
    Sheave, SheaveMove, UDPStream, Winch, WinchOperator, Wire, WireLocation, WireRopeData,
)


def op(name='A. Operator'):
    """An active operator's name, for posting maintenance forms."""
    from .models import WinchOperator
    WinchOperator.objects.get_or_create(name=name, defaults={'status': True})
    return name


def named_patterns(resolver=None):
    """Yield every named URL pattern outside the Django admin, once each."""
    resolver = resolver or get_resolver()
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            if pattern.namespace != 'admin':
                yield from named_patterns(pattern)
        elif isinstance(pattern, URLPattern) and pattern.name:
            yield pattern


def url_with_ids(pattern, pk):
    """Reverse a pattern, giving every URL argument the same record id."""
    names = re.findall(r'<(?:\w+:)?(\w+)>', str(pattern.pattern))
    return reverse(pattern.name, kwargs={name: pk for name in names})


# Pages that are expected to refuse a plain GET with no query string.
NOT_PAGES = {
    'logout',           # Logs the test client out.
    'chart_data_zoom',  # JSON endpoint: 400 without start/end/winch.
}


class EveryPageLoadsTests(TestCase):
    """Open every page with one bare record of each model in the database.

    Catches views that crash (500) because a template is missing, a view's
    arguments do not match its URL, or a form names a field that no longer
    exists, and pages whose HTML has mismatched tags.
    """

    @classmethod
    def setUpTestData(cls):
        cls.winch = Winch.objects.create(name='Winch 1')
        for model in apps.get_app_config('wwdb').get_models():
            if model is Winch or model.objects.exists():  # SiteSettings: made by its migration
                continue
            extra = {'UDPStream': {'winch': cls.winch, 'port': 5000},
                     'Sheave': {'tread_diameter': 16},
                     'SheaveMove': {'sheave_id': 1, 'winch': cls.winch, 'position': 1},
                     'LoadCellMove': {'load_cell_id': 1, 'winch': cls.winch},
                     'WinchMove': {'winch': cls.winch, 'state': 'in_use'}}.get(model.__name__, {})
            with transaction.atomic():
                model.objects.create(**extra)

    def assert_no_page_crashes(self, user):
        self.client.force_login(user)
        crashes = []
        for pattern in named_patterns():
            if pattern.name in NOT_PAGES:
                continue
            url = url_with_ids(pattern, 1)
            try:
                response = self.client.get(url)
            except Exception as error:  # The test client re-raises view errors.
                crashes.append(f'{pattern.name} {url}: {type(error).__name__}: {error}')
                continue
            if response.status_code >= 500:
                crashes.append(f'{pattern.name} {url}: HTTP {response.status_code}')
            elif response.status_code == 200 and 'html' in response.get('Content-Type', ''):
                # Mismatched tags (</br>, a </li> with no <li>) break the page's structure.
                try:
                    parse_html(response.content.decode())
                except HTMLParseError as error:
                    crashes.append(f'{pattern.name} {url}: invalid HTML: {error.args[0]}')
        self.assertEqual(crashes, [], 'Pages crashed:\n' + '\n'.join(crashes))

    def test_every_page_loads_for_an_admin(self):
        self.assert_no_page_crashes(User.objects.create_superuser('admin', password='x'))

    def test_every_page_loads_for_a_user(self):
        self.assert_no_page_crashes(User.objects.create_user('user', password='x'))


class LoginRequiredTests(TestCase):

    def test_home_page_is_public(self):
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)

    def test_site_root_redirects_to_home(self):
        self.assertRedirects(self.client.get('/'), reverse('home'))

    def test_other_pages_redirect_to_login(self):
        for name in ('wirelist', 'castreport', 'breaktestlist', 'charts'):
            with self.subTest(page=name):
                url = reverse(name)
                response = self.client.get(url)
                self.assertRedirects(
                    response, f"{reverse('login')}?next={url}",
                    fetch_redirect_response=False,
                )

    def test_login_page_is_a_card_over_the_home_photo(self):
        response = self.client.get(reverse('login') + '?next=/live/')
        self.assertContains(response, 'home-backdrop')
        self.assertContains(response, 'navbar fixed-top')
        self.assertContains(response, 'login-panel')
        self.assertContains(response, 'name="next" value="/live/"')
        self.assertContains(response, 'class="form-control"', count=2)

    def test_a_wrong_password_says_so(self):
        response = self.client.post(reverse('login'), {'username': 'nobody', 'password': 'wrong'})
        self.assertContains(response, 'alert-danger')
        self.assertContains(response, 'is-invalid', count=0)

    def test_logging_in_goes_on_to_next(self):
        User.objects.create_user('user', password='x')
        response = self.client.post(reverse('login'), {'username': 'user', 'password': 'x',
                                                       'next': reverse('wirelist')})
        self.assertRedirects(response, reverse('wirelist'), fetch_redirect_response=False)

    def test_there_is_no_signup_page(self):
        self.assertEqual(self.client.get('/accounts/signup/').status_code, 404)


class AdminOnlyTests(TestCase):

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='x')
        self.user = User.objects.create_user('user', password='x')

    def test_status_pages_are_admin_only(self):
        for name in ('servicestatus', 'logging_status'):
            with self.subTest(page=name):
                self.client.force_login(self.user)
                self.assertNotEqual(self.client.get(reverse(name)).status_code, 200)
                self.client.force_login(self.admin)
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_winch_adding_and_editing_is_admin_only(self):
        winch = Winch.objects.create(name='CTD Winch')
        for url in (reverse('winchtableadd'), reverse('winchtableedit', args=[winch.pk])):
            with self.subTest(url=url):
                self.client.force_login(self.user)
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post(url, {'name': 'Changed', 'model': 'X'}).status_code, 403)
                self.client.force_login(self.admin)
                self.assertEqual(self.client.get(url).status_code, 200)
        winch.refresh_from_db()
        self.assertEqual(winch.name, 'CTD Winch')
        self.assertEqual(Winch.objects.count(), 1)
        # Users don't see the buttons.
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse('winchlist')), reverse('winchtableadd'))
        self.assertNotContains(self.client.get(reverse('winchdetail', args=[winch.pk])),
                               reverse('winchtableedit', args=[winch.pk]))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('winchlist')), reverse('winchtableadd'))
        self.assertContains(self.client.get(reverse('winchdetail', args=[winch.pk])),
                            reverse('winchtableedit', args=[winch.pk]))

    def test_cast_editing_is_admin_only(self):
        cast = Cast.objects.create()
        for name in ('castedit',):
            with self.subTest(page=name):
                self.client.force_login(self.user)
                self.assertEqual(self.client.get(reverse(name, args=[cast.pk])).status_code, 403)
                self.client.force_login(self.admin)
                self.assertEqual(self.client.get(reverse(name, args=[cast.pk])).status_code, 200)


class DeleteTests(TestCase):
    """Deletes must be POST requests from an administrator."""

    # (URL name, model) for the function-view deletes that take an id.
    DELETES = [
        ('wiredelete', Wire),
        ('wireropedatadelete', WireRopeData),
    ]
    # (URL name, model) for the class-based DeleteViews.
    CLASS_DELETES = [
        ('castdelete', Cast),
        ('breaktestdelete', Breaktest),
        ('lubricationdelete', Lubrication),
    ]

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='x')
        self.user = User.objects.create_user('user', password='x')

    def test_deletes_refuse_get(self):
        self.client.force_login(self.admin)
        for name, model in self.DELETES:
            with self.subTest(url=name):
                record = model.objects.create()
                self.assertEqual(self.client.get(reverse(name, args=[record.pk])).status_code, 405)
                self.assertTrue(model.objects.filter(pk=record.pk).exists())

    def test_users_cannot_delete(self):
        self.client.force_login(self.user)
        for name, model in self.DELETES + self.CLASS_DELETES:
            with self.subTest(url=name):
                record = model.objects.create()
                response = self.client.post(reverse(name, args=[record.pk]))
                self.assertEqual(response.status_code, 403)
                self.assertTrue(model.objects.filter(pk=record.pk).exists())

    def test_admins_can_delete(self):
        self.client.force_login(self.admin)
        for name, model in self.DELETES + self.CLASS_DELETES:
            with self.subTest(url=name):
                record = model.objects.create()
                response = self.client.post(reverse(name, args=[record.pk]))
                self.assertLess(response.status_code, 400)
                self.assertFalse(model.objects.filter(pk=record.pk).exists())


class WireListTests(TestCase):

    def test_wire_without_breaking_load_does_not_break_the_list(self):
        self.client.force_login(User.objects.create_user('user', password='x'))
        Wire.objects.create(status=True, wirerope=WireRopeData.objects.create(name='No load'))
        Wire.objects.create(status=True)  # No wire rope data at all.
        self.assertEqual(self.client.get(reverse('wirelist')).status_code, 200)


class ActiveStatusTests(TestCase):
    """Only active deployment types and winches are offered for new casts."""

    def setUp(self):
        self.client.force_login(User.objects.create_user('user', password='x'))

    def test_new_records_are_active_by_default(self):
        self.assertTrue(DeploymentType.objects.create(name='CTD').status)
        self.assertTrue(Winch.objects.create(name='Winch 1').status)

    def test_add_dialogs_start_ticked_and_say_what_active_means(self):
        html = self.client.get(reverse('deploymenttableadd')).content.decode()
        self.assertRegex(html, r'<input[^>]*name="status"[^>]*checked')
        self.assertIn('Only active deployment types can be chosen for new casts.', html)
        # A winch is retired by a state move (equipment_state), not a checkbox
        self.client.force_login(User.objects.get_or_create(
            username='admin', defaults={'is_superuser': True, 'is_staff': True})[0])
        self.assertNotIn('name="status"', self.client.get(reverse('winchtableadd')).content.decode())

    def test_cast_start_offers_only_active_records(self):
        active = DeploymentType.objects.create(name='CTD')
        inactive = DeploymentType.objects.create(name='Coring', status=False)
        winch = Winch.objects.create(name='Winch 1')
        idle_winch = Winch.objects.create(name='Winch 2', status=False)
        form = StartCastForm()
        self.assertQuerySetEqual(form.fields['deploymenttype'].queryset, [active])
        self.assertQuerySetEqual(form.fields['winch'].queryset, [winch])
        self.assertNotIn(inactive, form.fields['deploymenttype'].queryset)
        self.assertNotIn(idle_winch, form.fields['winch'].queryset)

    def test_lists_show_active_or_inactive(self):
        DeploymentType.objects.create(name='Coring', status=False)
        Winch.objects.create(name='Winch 1')
        self.assertContains(self.client.get(reverse('deploymentlist')), 'Inactive')
        self.assertContains(self.client.get(reverse('winchlist')), 'badge-success">In use</span>', html=False)

    def test_migration_activates_blank_statuses(self):
        from importlib import import_module
        migration = import_module('wwdb.migrations.0013_active_deployments_and_winches')
        deployment = DeploymentType.objects.create(name='Old', status=None)
        winch = Winch.objects.create(name='Old', status=None)
        retired = DeploymentType.objects.create(name='Retired', status=False)

        from django.db import connection
        migration.activate_blank_statuses(apps, connection.schema_editor())

        deployment.refresh_from_db(); winch.refresh_from_db(); retired.refresh_from_db()
        self.assertTrue(deployment.status)
        self.assertTrue(winch.status)
        self.assertFalse(retired.status)


class WinchPageTests(TestCase):
    """Each winch's page holds its details, UDP streams and logging settings."""

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='x')
        self.user = User.objects.create_user('user', password='x')
        self.winch = Winch.objects.create(name='Winch 1', manufacturer='[MANUFACTURER]')
        self.stream = UDPStream.objects.create(winch=self.winch, port=5000)
        self.page = reverse('winchdetail', args=[self.winch.pk])
        # A logger that heard from this stream 4 seconds ago, so tests never
        # read the real persistent/logging_status.json.
        received = (timezone.now() - timedelta(seconds=4)).isoformat()
        fake_status = ({'updated_at': timezone.now().isoformat(), 'error': None, 'streams': [
            {'winch_id': self.winch.pk, 'port': 5000, 'listening': True,
             'last_received': received, 'last_written': received},
        ]}, True)
        patcher = patch('wwdb.views.read_logger_status', return_value=fake_status)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_logging_status_says_whether_this_winch_is_set_up(self):
        self.client.force_login(self.admin)
        page = self.client.get(self.page).content.decode()
        self.assertIn('Logging status', page)
        self.assertNotIn('Logging now', page)
        self.assertIn('<span class="text-success">Listening</span>', page)
        self.assertIn('Logger service', page)
        self.assertIn('text-muted">Last packet</dt>', page)
        # A new winch with no stream: not set up, and no blank rows
        new = Winch.objects.create(name='New winch')
        page = self.client.get(reverse('winchdetail', args=[new.pk])).content.decode()
        self.assertIn('Not set up: no UDP stream', page)
        self.assertIn('Add a UDP stream so the logger listens for this winch.', page)
        self.assertIn(f"{reverse('udpstream_add')}?winch={new.pk}", page)
        self.assertNotIn('text-muted">Last packet</dt>', page)
        # Only one place to add the first stream: no empty UDP streams card
        self.assertNotIn('<h2 class="h5 mb-0">UDP streams</h2>', page)
        self.assertEqual(page.count(f"{reverse('udpstream_add')}?winch={new.pk}"), 1)
        winch_page = self.client.get(self.page).content.decode()
        self.assertIn('<h2 class="h5 mb-0">UDP streams</h2>', winch_page)

    def logging_data(self, **changes):
        data = {
            'logging_tension_threshold': 10, 'logging_speed_threshold': 2,
            'logging_inactive_mode': 'periodic', 'logging_interval_minutes': 15,
            'logging_bin_seconds': 1, 'auto_cast_payout': 10, 'auto_cast_idle_seconds': 120,
        }
        data.update(changes)
        return data

    def test_winch_list_shows_name_tension_member_status_and_logging(self):
        Winch.objects.create(name='Spare winch')  # No UDP stream.
        self.client.force_login(self.user)
        response = self.client.get(reverse('winchlist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['Name', 'Tension member', 'State', 'Logging'])
        self.assertContains(response, '>Winch 1</a></td>', html=False)  # The name opens the winch's page.
        self.assertNotContains(response, '[MANUFACTURER]')
        self.assertContains(response, '<span class="text-success">Listening</span>', html=False)
        self.assertContains(response, 'Last packet: 4 seconds ago')
        self.assertContains(response, 'Idle: not logged')
        self.assertContains(response, 'No UDP stream')  # The spare winch.
        self.assertNotContains(response, '0.0.0.0:5000')

    def test_winch_list_name_opens_the_winch_page(self):
        # Edit and Delete are on the winch's page, not in the list.
        self.client.force_login(self.user)
        response = self.client.get(reverse('winchlist'))
        self.assertContains(response, f'<td><a href="{self.page}">Winch 1</a></td>', html=False)
        self.assertNotContains(response, reverse('winchtableedit', args=[self.winch.pk]))
        self.assertNotContains(response, reverse('winchtabledelete', args=[self.winch.pk]))

    def test_page_shows_details_streams_and_settings(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.page)
        self.assertContains(response, '[MANUFACTURER]')
        self.assertContains(response, '<td>5000</td>')
        self.assertContains(response, 'Save logging settings')
        self.assertContains(response, f"{reverse('udpstream_add')}?winch={self.winch.pk}")
        self.assertContains(response, reverse('udpstream_delete', args=[self.stream.pk]))

    def test_users_see_the_page_read_only(self):
        self.client.force_login(self.user)
        response = self.client.get(self.page)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Save logging settings')
        self.assertNotContains(response, reverse('udpstream_delete', args=[self.stream.pk]))
        self.assertTrue(all(f.disabled for f in response.context['logging_form'].fields.values()))

    def test_users_cannot_change_logging(self):
        self.client.force_login(self.user)
        urls = [
            reverse('winch_logging_edit', args=[self.winch.pk]),
            reverse('udpstream_add'),
            reverse('udpstream_edit', args=[self.stream.pk]),
            reverse('udpstream_delete', args=[self.stream.pk]),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, self.logging_data()).status_code, 403)
        self.winch.refresh_from_db()
        self.assertEqual(self.winch.logging_tension_threshold, 0)
        self.assertTrue(UDPStream.objects.filter(pk=self.stream.pk).exists())

    def test_admin_saves_logging_settings_on_the_winch_page(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('winch_logging_edit', args=[self.winch.pk]),
                                    self.logging_data())
        self.assertRedirects(response, self.page)
        self.winch.refresh_from_db()
        self.assertEqual(self.winch.logging_tension_threshold, 10)
        self.assertEqual(self.winch.logging_interval_minutes, 15)

    def test_rejected_logging_settings_show_on_the_winch_page(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('winch_logging_edit', args=[self.winch.pk]),
                                    self.logging_data(logging_interval_minutes=0))
        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, 'wwdb/configuration/winchdetail.html')
        self.assertTrue(response.context['logging_form'].errors)

    def test_adding_a_stream_preselects_the_winch_and_returns_to_its_page(self):
        self.client.force_login(self.admin)
        url = f"{reverse('udpstream_add')}?winch={self.winch.pk}"
        self.assertEqual(self.client.get(url).context['form']['winch'].value(), str(self.winch.pk))
        response = self.client.post(url, {'winch': self.winch.pk, 'listen_address': '0.0.0.0',
                                          'port': 5001, 'message_format': 'lci90', 'enabled': 'on'})
        self.assertRedirects(response, self.page)
        self.assertTrue(UDPStream.objects.filter(winch=self.winch, port=5001).exists())

    def test_editing_and_deleting_a_stream_return_to_its_winch_page(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('udpstream_edit', args=[self.stream.pk]),
                                    {'winch': self.winch.pk, 'listen_address': '0.0.0.0', 'port': 5002,
                                     'message_format': 'lci90'})
        self.assertRedirects(response, self.page)
        response = self.client.post(reverse('udpstream_delete', args=[self.stream.pk]))
        self.assertRedirects(response, self.page)
        self.assertFalse(UDPStream.objects.filter(pk=self.stream.pk).exists())

    def test_old_urls_redirect(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get('/configuration/logging/'),
                             reverse('winchlist'), fetch_redirect_response=False)
        for old in (f'/inventories/winch/{self.winch.pk}/winchdetail',
                    f'/inventories/winch/{self.winch.pk}/edit/'):
            with self.subTest(url=old):
                # Possibly via the 301 that adds the trailing slash.
                final = self.client.get(old, follow=True).redirect_chain[-1]
                self.assertEqual(final, (self.page, 302))

    def test_winch_location_without_a_wire_has_no_active_wire(self):
        WireLocation.objects.create(winch=self.winch)
        self.assertIsNone(self.winch.active_wire)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.page).status_code, 200)


class SiteSettingsTests(TestCase):
    """The vessel name and institution are one setting for the installation."""

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='x')
        self.user = User.objects.create_user('user', password='x')

    def test_there_is_only_one_settings_record(self):
        SiteSettings(vessel_name='R/V One').save()
        SiteSettings(vessel_name='R/V Two').save()
        self.assertEqual(SiteSettings.objects.count(), 1)
        self.assertEqual(SiteSettings.load().vessel_name, 'R/V Two')

    def test_admin_saves_vessel_settings(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('sitesettings')), f'data-form-url="{reverse("sitesettingsedit")}"')
        response = self.client.post(reverse('sitesettingsedit'),
                                    {'vessel_name': 'R/V Example', 'institution': 'Example University'})
        self.assertRedirects(response, reverse('sitesettings'))
        site = SiteSettings.load()
        self.assertEqual((site.vessel_name, site.institution), ('R/V Example', 'Example University'))

    def test_users_see_vessel_settings_read_only(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('sitesettings'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse('sitesettingsedit'))  # No Edit button
        self.assertEqual(self.client.get(reverse('sitesettingsedit')).status_code, 403)
        response = self.client.post(reverse('sitesettingsedit'), {'vessel_name': 'Hijacked'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SiteSettings.load().vessel_name, '')

    def test_vessel_name_shows_in_unols_report_not_header(self):
        SiteSettings(vessel_name='R/V Example', institution='Example University').save()
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse('wirelist')), 'R/V Example')
        wire = Wire.objects.create(nsfid='NSF-1')
        Cast.objects.create(wire=wire, startdate=datetime(2026, 12, 1, 10))
        report = self.client.get(reverse('unols_report_file'), {'wire': wire.pk}).content.decode()
        self.assertIn('#Vessel: R/V Example\n', report)
        self.assertIn('#Institution: Example University\n', report)

    def test_winch_dialog_edits_manufacturer_not_ship(self):
        winch = Winch.objects.create(name='Winch 1')
        self.client.force_login(self.admin)  # Editing a winch is admin-only.
        form = self.client.get(reverse('winchtableedit', args=[winch.pk])).context['form']
        self.assertIn('manufacturer', form.fields)
        self.assertNotIn('ship', form.fields)

    def test_migration_takes_the_most_common_winch_values(self):
        from importlib import import_module
        migration = import_module('wwdb.migrations.0014_sitesettings_remove_winch_ship_institution')
        self.assertEqual(migration.most_common(['R/V A', ' R/V A ', 'RV A', '', None]), 'R/V A')
        self.assertEqual(migration.most_common([None, '  ']), '')


class NavigationTests(TestCase):
    """Header sections follow how the app is used; each tab page loads."""

    USER_SECTIONS = ['Live', 'Casts', 'Cruises', 'Equipment', 'Maintenance', 'Reports', 'Setup']

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='x')
        self.user = User.objects.create_user('user', password='x')

    def header_titles(self, response):
        return [section['title'] for section in response.context['sections']]

    def test_logged_out_visitors_see_no_sections(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['sections'], [])
        self.assertNotContains(response, 'navbarSupportedContent')
        for section in ('Equipment', 'Maintenance', 'Setup'):
            self.assertNotContains(response, f'>{section}</a>')

    def test_log_in_and_log_out_are_in_the_top_nav(self):
        login_link = f'<a href="{reverse("login")}" class="btn btn-outline-secondary btn-sm">Log in</a>'
        logout_link = f'<a href="{reverse("logout")}" class="btn btn-outline-secondary btn-sm">Log out</a>'
        self.assertContains(self.client.get(reverse('home')), login_link, html=True)
        # Not on the login page itself, where it would link to the same page.
        self.assertNotContains(self.client.get(reverse('login')), 'Log in</a>')
        self.client.force_login(self.user)
        response = self.client.get(reverse('home'))
        self.assertContains(response, logout_link, html=True)
        self.assertNotContains(response, 'fixed-bottom')

    def test_footer_credits_the_author_and_links_to_the_source(self):
        for logged_in in (False, True):
            if logged_in:
                self.client.force_login(self.user)
            with self.subTest(logged_in=logged_in):
                response = self.client.get(reverse('home'))
                self.assertContains(response, 'WireLog was created by Bonny Clarke')
                self.assertContains(response, 'href="https://github.com/bkclarke/WireLog"')

    def test_cast_button_comes_first_after_the_logo(self):
        self.client.force_login(self.user)
        html = self.client.get(reverse('wirelist')).content.decode()
        logo, cast = html.index('class="navbar-brand"'), html.index('Start Cast')
        first_section = html.index('class="nav-link"')
        self.assertLess(logo, cast)
        self.assertLess(cast, first_section)

    def test_users_see_the_sections_without_system(self):
        self.client.force_login(self.user)
        self.assertEqual(self.header_titles(self.client.get(reverse('wirelist'))), self.USER_SECTIONS)

    def test_admins_also_see_system(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.header_titles(self.client.get(reverse('wirelist'))),
                         self.USER_SECTIONS + ['System'])

    def test_every_tab_opens_with_its_section_highlighted(self):
        self.client.force_login(self.admin)
        sections = self.client.get(reverse('wirelist')).context['sections']
        for section in sections:
            for tab in section['tabs']:
                with self.subTest(tab=tab['label']):
                    response = self.client.get(tab['url'])
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.context['current_section']['key'], section['key'])

    def test_winch_page_highlights_equipment(self):
        winch = Winch.objects.create(name='Winch 1')
        self.client.force_login(self.user)
        response = self.client.get(reverse('winchdetail', args=[winch.pk]))
        active = [s['key'] for s in response.context['sections'] if s['active']]
        self.assertEqual(active, ['equipment'])

    def test_cruises_list_opens_each_report(self):
        cruise = Cruise.objects.create(number='EN695_Sosik')
        self.client.force_login(self.user)
        response = self.client.get(reverse('cruiseconfigurehome'))
        self.assertContains(response, reverse('cruisereport', args=[cruise.pk]))

    def test_retired_pages_redirect(self):
        self.client.force_login(self.user)
        for old, new in (('/reports/cruiselist/', reverse('cruiseconfigurehome')),
                         ('/configuration/factorsofsafety/', reverse('wirelist'))):
            with self.subTest(url=old):
                self.assertRedirects(self.client.get(old), new, fetch_redirect_response=False)


class FeetAndKilonewtons:
    """A test-only format, unlike the LCI-90 in every way the registry allows: several readings
    a message, no time, no speed, no device ID, feet and kilonewtons: "<payout ft>;<tension kN>|...".
    Built from no real monitor."""

    key, name, has_device_id, device_id_help = 'test-ftkn', 'Test ft/kN', False, ''

    def parse(self, text):
        from wwdb.formats import FEET_TO_METERS, KILONEWTONS_TO_POUNDS, MessageFormat, ParseError, Reading
        readings = []
        for part in text.split('|'):
            fields = part.split(';')
            if len(fields) != 2:
                raise ParseError(f'expected payout;tension, got {part!r}')
            readings.append(Reading(payout=MessageFormat.number(fields[0], 'payout') * FEET_TO_METERS,
                                    tension=MessageFormat.number(fields[1], 'tension') * KILONEWTONS_TO_POUNDS))
        return readings

    def encode(self, reading, device_id=None):
        from wwdb.formats import FEET_TO_METERS, KILONEWTONS_TO_POUNDS
        return f'{reading.payout / FEET_TO_METERS:.2f};{reading.tension / KILONEWTONS_TO_POUNDS:.3f}'


class MessageFormatTests(TestCase):
    """Message formats are built in, one per monitor model; each stream picks one (#25)."""

    def setUp(self):
        from wwdb import formats
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.lci = formats.get('lci90')
        patcher = patch.dict(formats.FORMATS, {FeetAndKilonewtons.key: FeetAndKilonewtons()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lci90_reads_each_field(self):
        reading, = self.lci.parse('7,2026-12-11 14:00:00,150.5,-20.0,1800')
        self.assertEqual((reading.device_id, reading.time, reading.payout, reading.speed, reading.tension),
                         ('7', datetime(2026, 12, 11, 14), 150.5, -20.0, 1800.0))

    def test_lci90_refuses_what_the_logger_always_refused(self):
        from wwdb.formats import ParseError
        for message, reason in (
                ('1,2026-12-11 14:00:00,150,20', 'expected 5 comma-separated fields, got 4'),
                ('1,2026-12-11 14:00:00,150,20,1800,9', 'got 6'),
                ('A,2026-12-11 14:00:00,150,20,1800', 'controller ID is not a whole number'),
                ('1,11/12/2026 14:00,150,20,1800', 'time is not YYYY-MM-DD HH:MM:SS'),
                ('1,2026-12-11 14:00:00,x,20,1800', 'payout is not a number'),
                ('1,2026-12-11 14:00:00,150,nan,1800', 'speed is not finite'),
                ('1,2026-12-11 14:00:00,150,20,inf', 'tension is not finite')):
            with self.subTest(message=message), self.assertRaisesMessage(ParseError, reason):
                self.lci.parse(message)

    def test_lci90_encodes_what_it_reads(self):
        from wwdb.formats import Reading
        message = self.lci.encode(Reading(payout=150.04, speed=20, tension=1800.4,
                                          time=datetime(2026, 12, 11, 14)), '3')
        self.assertEqual(message, '3,2026-12-11 14:00:00,150.0,20.0,1800')
        self.assertEqual(self.lci.parse(message)[0].payout, 150.0)

    def test_the_device_id_must_match_and_names_the_format(self):
        from wwdb.formats import ParseError, StreamDecoder
        decoder = StreamDecoder(self.lci, '01')
        when = datetime(2026, 12, 11, 14, 0, 5)
        self.assertEqual(decoder.decode(b'1,2026-12-11 14:00:00,150,20,1800\n', when),
                         [(datetime(2026, 12, 11, 14), 150.0, 20.0, 1800.0)])
        with self.assertRaisesMessage(ParseError, 'LCI-90: device ID 2, expected 01'):
            decoder.decode(b'2,2026-12-11 14:00:00,150,20,1800', when)
        with self.assertRaisesMessage(ParseError, 'LCI-90: expected 5 comma-separated fields'):
            decoder.decode(b'hello', when)
        with self.assertRaisesMessage(ParseError, 'LCI-90: not text'):
            decoder.decode(b'\xff\xfe', when)
        # No device ID on the stream: any controller
        self.assertEqual(len(StreamDecoder(self.lci, '').decode(b'9,2026-12-11 14:00:00,1,0,0', when)), 1)

    def test_a_format_without_time_speed_or_id_in_other_units(self):
        from wwdb.formats import StreamDecoder
        decoder = StreamDecoder(FeetAndKilonewtons(), device_id='ignored')
        first = datetime(2026, 12, 11, 14)
        (time, payout, speed, tension), = decoder.decode(b'1000;10', first)
        self.assertEqual(time, first)  # the receive time
        self.assertAlmostEqual(payout, 304.8)
        self.assertAlmostEqual(tension, 2248.0894)
        self.assertEqual(speed, 0)  # nothing to work it out from yet
        # Half a second on, 2 ft further out: 1.2192 m/s = 73.152 m/min. Two readings in one message.
        readings = decoder.decode(b'1002;10|1004;10', first + timedelta(seconds=0.5))
        self.assertEqual(len(readings), 2)
        self.assertAlmostEqual(readings[0][2], 73.152)

    def test_streams_choose_a_format_and_keep_a_device_id_only_when_it_has_one(self):
        winch = Winch.objects.create(name='CTD')
        url = f"{reverse('udpstream_add')}?winch={winch.pk}"
        choices = dict(self.client.get(url).context['form'].fields['message_format'].choices)
        self.assertEqual(choices['lci90'], 'LCI-90')
        self.assertEqual(choices['test-ftkn'], 'Test ft/kN')
        self.client.post(url, {'winch': winch.pk, 'listen_address': '0.0.0.0', 'port': 5001,
                               'message_format': 'lci90', 'device_id': ' 4 ', 'enabled': 'on'})
        self.client.post(url, {'winch': winch.pk, 'listen_address': '0.0.0.0', 'port': 5002,
                               'message_format': 'test-ftkn', 'device_id': '4', 'enabled': 'on'})
        self.assertEqual([(s.message_format, s.device_id) for s in winch.udp_streams.order_by('port')],
                         [('lci90', '4'), ('test-ftkn', '')])
        response = self.client.post(url, {'winch': winch.pk, 'listen_address': '0.0.0.0', 'port': 5003,
                                          'message_format': 'nmea', 'enabled': 'on'})
        self.assertContains(response, 'Select a valid choice.')
        # The winch page and Logging status show it; reports name the monitor from it
        page = self.client.get(reverse('winchdetail', args=[winch.pk])).content.decode()
        self.assertIn('<td>LCI-90</td>', page)
        self.assertNotIn('Controller ID', page)
        self.assertIn('<span class="d-block small text-muted">LCI-90, device 4</span>',
                      self.client.get(reverse('logging_status')).content.decode())
        self.assertEqual(winch.monitoring_system, 'LCI-90, Test ft/kN')
        winch.tension_monitoring_system = 'LCI-90i'
        self.assertEqual(winch.monitoring_system, 'LCI-90i')

    def test_the_logger_and_simulator_use_the_formats(self):
        source = open('/app/listen_write.py').read()
        self.assertIn('routed, unclaimed = port["router"].route(data, received_at)', source)
        self.assertIn('stream["last_error"] = stream["parse_error"] = port_error', source)
        self.assertNotIn('controller_id', source)
        from wwdb.management.commands.simulate_winch import Command
        parser = Command().create_parser('manage.py', 'simulate_winch')
        self.assertEqual(parser.parse_args(['--format', 'test-ftkn']).format, 'test-ftkn')


class SharedPortTests(TestCase):
    """Winches can share an address and port when each stream has its own device ID: the
    logger routes each message by the device ID in it."""

    WHEN = datetime(2026, 12, 11, 14, 0, 5)

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winches = [Winch.objects.create(name=name) for name in ('CTD', 'Trawl', 'Hydro')]

    def router(self, *device_ids):
        from wwdb import formats
        return formats.PortRouter([(device_id, formats.StreamDecoder(formats.get('lci90'), device_id))
                                   for device_id in device_ids])

    def test_each_message_goes_to_the_stream_with_its_device_id(self):
        router = self.router('1', '2')
        self.assertEqual(router.route(b'02,2026-12-11 14:00:00,150,20,1800', self.WHEN),
                         ([('2', (datetime(2026, 12, 11, 14), 150.0, 20.0, 1800.0))], []))
        self.assertEqual(router.route(b'1,2026-12-11 14:00:00,10,0,500', self.WHEN)[0][0][0], '1')

    def test_a_device_id_no_stream_has_is_unclaimed(self):
        router = self.router('1', '2')
        self.assertEqual(router.route(b'3,2026-12-11 14:00:00,150,20,1800', self.WHEN), ([], ['3']))
        self.assertEqual(router.unclaimed_error('3'), 'LCI-90: device ID 3, expected 1 or 2')
        # One stream on its port says what it always said
        self.assertEqual(self.router('1').unclaimed_error('2'), 'LCI-90: device ID 2, expected 1')

    def test_an_invalid_message_is_a_parse_error_and_a_lone_stream_without_an_id_takes_all(self):
        from wwdb.formats import ParseError
        with self.assertRaisesMessage(ParseError, 'LCI-90: expected 5 comma-separated fields'):
            self.router('1', '2').route(b'hello', self.WHEN)
        self.assertEqual(self.router('').route(b'9,2026-12-11 14:00:00,1,0,0', self.WHEN)[0][0][0], '')
        self.assertEqual(self.router().route(b'anything', self.WHEN), ([], []))

    def test_speeds_are_worked_out_for_each_stream_separately(self):
        from wwdb import formats

        class NoSpeed(formats.MessageFormat):
            key, name, has_device_id = 'test-nospeed', 'Test no speed', True

            def parse(self, text):
                device, payout = text.split(';')
                return [formats.Reading(payout=float(payout), tension=0, device_id=device)]

        router = formats.PortRouter([(key, formats.StreamDecoder(NoSpeed(), key)) for key in 'ab'])
        router.route(b'a;100', self.WHEN)
        router.route(b'b;500', self.WHEN)
        (key, (_, _, speed, _)), = router.route(b'a;101', self.WHEN + timedelta(seconds=6))[0]
        self.assertEqual((key, speed), ('a', 10.0))  # 1 m in 6 s, not 400 m from b's payout

    def post(self, winch, device_id, port=5000, message_format='lci90', stream=None):
        url = reverse('udpstream_edit', args=[stream.pk]) if stream else \
            f"{reverse('udpstream_add')}?winch={winch.pk}"
        return self.client.post(url, {'winch': winch.pk, 'listen_address': '0.0.0.0', 'port': port,
                                      'message_format': message_format, 'device_id': device_id,
                                      'enabled': 'on'})

    def test_streams_with_their_own_device_ids_share_a_port(self):
        ctd, trawl, hydro = self.winches
        for winch, device_id in ((ctd, '1'), (trawl, '2'), (hydro, '3')):
            self.assertEqual(self.post(winch, device_id).status_code, 302)
        self.assertEqual(UDPStream.objects.filter(port=5000, enabled=True).count(), 3)
        # Editing one keeps it on the port
        stream = trawl.udp_streams.get()
        self.assertEqual(self.post(trawl, '4', stream=stream).status_code, 302)

    def test_a_shared_port_needs_a_device_id_on_every_stream_each_its_own(self):
        ctd, trawl, hydro = self.winches
        self.post(ctd, '1')
        for device_id, error in (('', 'Streams can share a port only when each has a device ID'),
                                 ('01', 'CTD already listens on this address and port for device ID 1')):
            with self.subTest(device_id=device_id):
                self.assertContains(self.post(trawl, device_id), error)
        # A stream with no device ID keeps its port to itself
        self.post(hydro, '', port=5001)
        self.assertContains(self.post(trawl, '2', port=5001),
                            'Streams can share a port only when each has a device ID')
        self.assertFalse(trawl.udp_streams.exists())

    def test_a_shared_port_has_one_format_and_disabled_streams_dont_count(self):
        from wwdb import formats
        ctd, trawl, hydro = self.winches
        self.post(ctd, '1')
        with patch.dict(formats.FORMATS, {FeetAndKilonewtons.key: FeetAndKilonewtons()}):
            self.assertContains(self.post(trawl, '2', message_format='test-ftkn'),
                                'Streams sharing a port must all use the same message format')
            # A format without device IDs can't share at all
            self.post(hydro, '', port=5001, message_format='test-ftkn')
            self.assertContains(self.post(trawl, '', port=5001, message_format='test-ftkn'),
                                "Test ft/kN messages don&#x27;t name their device")
        UDPStream.objects.filter(winch=ctd).update(enabled=False)
        self.assertEqual(self.post(trawl, '').status_code, 302)


class StreamFormatMigrationTests(TransactionTestCase):
    """Migration 0041: every stream is an LCI-90 with its winch's controller ID (#25)."""

    def test_streams_get_the_lci90_and_their_winchs_controller_id(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        before, after = [('wwdb', '0040_load_cells')], [('wwdb', '0041_stream_message_format')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            old = executor.loader.project_state(before).apps
            Winch_ = old.get_model('wwdb', 'Winch')
            chosen = Winch_.objects.create(name='CTD', controller_id=42)
            default = Winch_.objects.create(name='Trawl')
            Winch_.objects.filter(pk=default.pk).update(controller_id=None)
            Stream = old.get_model('wwdb', 'UDPStream')
            Stream.objects.create(winch=chosen, port=5000)
            Stream.objects.create(winch=default, port=5001)
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            new = executor.loader.project_state(after).apps
            streams = new.get_model('wwdb', 'UDPStream').objects.order_by('port')
            self.assertEqual([(s.message_format, s.device_id) for s in streams],
                             [('lci90', '42'), ('lci90', str(default.pk))])
            # And back
            executor = MigrationExecutor(connection)
            executor.migrate(before)
            old = executor.loader.project_state(before).apps
            self.assertEqual(old.get_model('wwdb', 'Winch').objects.get(name='CTD').controller_id, 42)
        finally:
            executor = MigrationExecutor(connection)
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())


class WireMoveTests(TestCase):
    """Recording wire moves."""

    def setUp(self):
        self.user = User.objects.create_user('operator', password='x')
        self.client.force_login(self.user)
        self.winch = Winch.objects.create(name='Winch 1')
        self.old, self.new = Wire.objects.create(status=True), Wire.objects.create(status=True)

    def test_winch_page_has_no_change_wire_button(self):
        response = self.client.get(reverse('winchdetail', args=[self.winch.pk]))
        self.assertNotContains(response, 'Change wire')

    def test_dialog_fills_in_date_and_saves_the_user(self):
        form = self.client.get(reverse('wirelocationadd')).context['form']
        self.assertEqual(form.initial['date'], date.today())
        self.assertNotIn('enteredby', form.fields)  # Whoever saves the move.
        self.client.post(reverse('wirelocationadd') + '?action=store', {'date': date.today().isoformat(), 'wireid': self.new.pk, 'operator': op(),
                                                      'state': 'not_in_use'})
        self.assertEqual(WireLocation.objects.latest('id').enteredby, self.user)

    def test_a_same_day_swap_puts_the_new_wire_on_the_winch(self):
        today = date.today()
        WireLocation.objects.create(date=today, wireid=self.old, winch=self.winch)
        WireLocation.objects.create(date=today, wireid=self.new, winch=self.winch)
        self.assertEqual(self.winch.active_wire, self.new)

    def test_it_returns_to_the_wire_moves(self):
        response = self.client.post(reverse('wirelocationadd') + '?action=store', {
            'date': date.today().isoformat(), 'wireid': self.new.pk, 'operator': op(), 'state': 'not_in_use'})
        self.assertRedirects(response, reverse('wirelocationlist'))

    def test_a_storage_drum_needs_its_state(self):
        response = self.client.post(reverse('wirelocationadd') + '?action=store', {
            'date': date.today().isoformat(), 'wireid': self.new.pk, 'operator': op()})
        self.assertTrue(response.context['form'].has_error('state'))

class WireListTests(TestCase):
    def test_tension_member_table_columns(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        winch = Winch.objects.create(name='Winch 1')
        wire = Wire.objects.create(status=True, nsfid='NSF-123',
                                   wirerope=WireRopeData.objects.create(name='0.322 EM', manufacturer='Rochester'))
        WireLocation.objects.create(date=date.today(), wireid=wire, winch=winch)
        response = self.client.get(reverse('wirelist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['ID', 'Type', 'Length', 'On', 'State', 'Maintenance'])
        page = reverse('wiredetail', args=[wire.pk])
        self.assertContains(response, f'<td><a href="{page}">NSF-123</a></td>', html=False)  # The ID opens its page
        self.assertNotContains(response, reverse('wireedit', args=[wire.pk]))
        self.assertNotContains(response, reverse('wiredelete', args=[wire.pk]))
        rope_page = reverse('wireropedetail', args=[wire.wirerope.pk])
        self.assertContains(response, f'<td><a href="{rope_page}">0.322 EM - Rochester</a></td>', html=False)
        winch_page = reverse('winchdetail', args=[winch.pk])
        self.assertContains(response, f'<td><a href="{winch_page}">Winch 1</a></td>', html=False)  # On links the winch


class WireDetailTests(TestCase):
    """A tension member's page."""

    def setUp(self):
        from .models import CutbackRetermination, FactorOfSafety
        self.client.force_login(User.objects.create_user('operator', password='x'))
        self.winch = Winch.objects.create(name='Winch 1')
        self.wire = Wire.objects.create(
            status=True, nsfid='NSF-123', dryendtag=100,
            wirerope=WireRopeData.objects.create(name='0.322 EM', nominalbreakingload=12000),
            factorofsafety=FactorOfSafety.objects.create(factorofsafety=2.5))
        self.cut = date.today() - timedelta(days=10)
        CutbackRetermination.objects.create(wire=self.wire, date=self.cut, wetendtag=7100)
        Breaktest.objects.create(wire=self.wire, date=self.cut, testedbreakingload=11000)
        WireLocation.objects.create(date=self.cut, wireid=self.wire, winch=self.winch)
        self.url = reverse('wiredetail', args=[self.wire.pk])

    def test_shows_length_strength_and_where_it_is(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        for text in ('7000 m',      # 7100 - 100
                     '<strong>4400 lbf</strong>',  # min(12000, 11000) / 2.5
                     f'href="{reverse("winchdetail", args=[self.winch.pk])}"'):
            self.assertContains(response, text, html=False)

    def test_counts_casts_since_the_last_cutback(self):
        from datetime import datetime
        before = datetime.combine(self.cut - timedelta(days=1), datetime.min.time())
        after = datetime.combine(self.cut + timedelta(days=1), datetime.min.time())
        Cast.objects.create(wire=self.wire, startdate=before)
        Cast.objects.create(wire=self.wire, startdate=after)
        Cast.objects.create(wire=self.wire, startdate=after)
        response = self.client.get(self.url)
        self.assertEqual(response.context['casts_since_cutback'], 2)
        self.assertEqual(response.context['cast_count'], 3)

    def test_a_bare_wire_still_shows(self):
        response = self.client.get(reverse('wiredetail', args=[Wire.objects.create().pk]))
        self.assertContains(response, 'Unnamed tension member')

    def test_move_returns_to_the_wire_page(self):
        move_url = reverse('wirelocationadd') + f'?wire={self.wire.pk}&action=change'
        self.assertContains(self.client.get(self.url), f'data-form-url="{move_url.replace("&", "&amp;")}"')
        self.assertEqual(self.client.get(move_url).context['form'].initial['wireid'], self.wire.pk)
        response = self.client.post(move_url, {
            'date': date.today().isoformat(), 'operator': op(), 'state': 'shore_side'})
        self.assertRedirects(response, self.url)
        self.assertIsNone(self.wire.active_winch)  # Moved off the winch.

    def test_old_wire_report_goes_to_the_wire_page(self):
        self.assertRedirects(self.client.get(reverse('wirereport', args=[self.wire.pk])), self.url)


class WinchModelSerialTests(TestCase):
    def test_edit_and_show_model_and_serial_number(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        winch = Winch.objects.create(name='Winch 1')
        self.client.post(reverse('winchtableedit', args=[winch.pk]), {
            'name': 'Winch 1', 'status': 'on', 'model': 'DT-1200', 'serial_number': 'SN-0042'})
        winch.refresh_from_db()
        self.assertEqual((winch.model, winch.serial_number), ('DT-1200', 'SN-0042'))
        response = self.client.get(reverse('winchdetail', args=[winch.pk]))
        self.assertContains(response, 'DT-1200')
        self.assertContains(response, 'SN-0042')


class WireTypeTests(TestCase):
    """Wire types: diameter, construction and a fixed list of cable types."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.rope = WireRopeData.objects.create(
            name='322 EM', diameter='0.322', construction='1x19', cabletype='electro-mechanical',
            manufacturer='Rochester', manufacturerpartnumber='A201592',
            nominalbreakingload=10000, weightperfoot=0.175)

    def test_migration_rules(self):
        from decimal import Decimal
        from importlib import import_module
        m = import_module('wwdb.migrations.0020_wire_type_diameter_construction')
        self.assertEqual(m.diameter_from_name('9/16'), Decimal('0.5625'))
        self.assertEqual(m.diameter_from_name('1 1/4 3x19'), Decimal('1.25'))
        self.assertEqual(m.diameter_from_name('.322 EM'), Decimal('0.322'))
        self.assertEqual(m.diameter_from_name('680 EM'), Decimal('0.68'))
        self.assertIsNone(m.diameter_from_name('Hydro wire'))
        self.assertIsNone(m.diameter_from_name('1234 EM'))
        for text, key in [('Mechanical', 'mechanical'), ('Electric-Mechanical', 'electro-mechanical'),
                          ('Coaxial', 'electro-mechanical'), ('681 Electric-Optical', 'electro-optical'),
                          ('Synthetic', 'synthetic'), ('', None), ('Something else', 'Something else')]:
            self.assertEqual(m.cable_type_key(text), key, text)
        self.assertTrue(m.CONSTRUCTION.match('3x19AA'))
        self.assertFalse(m.CONSTRUCTION.match('A201592'))

    def test_list_shows_name_diameter_construction_and_cable_type(self):
        response = self.client.get(reverse('wireropedatalist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['Name', 'Diameter (in)', 'Construction', 'Cable type'])
        for text in ('>322 EM</a></td>', '<td>0.322</td>', '<td>1x19</td>'):
            self.assertContains(response, text, html=False)

    def test_cable_type_is_a_list(self):
        form = self.client.get(reverse('wireropedataedit', args=[self.rope.pk])).context['form']
        self.assertEqual([k for k, _ in form.fields['cabletype'].choices if k],
                         ['mechanical', 'electro-mechanical', 'electro-optical', 'synthetic'])

    def test_wire_page_breaks_the_type_down_with_units(self):
        wire = Wire.objects.create(nsfid='NSF-1', wirerope=self.rope)
        response = self.client.get(reverse('wiredetail', args=[wire.pk]))
        for text in ('0.322 in', '1x19', 'Electro-mechanical', 'A201592', '0.175 lb/ft', '10000 lbf'):
            self.assertContains(response, text, html=False)


class MinimumFactorOfSafetyTests(TestCase):
    """Tension members may not be given a factor of safety below 1.5."""

    def setUp(self):
        from .models import FactorOfSafety
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        # get_or_create: the migrations already seed some values.
        self.low, self.ok = (FactorOfSafety.objects.get_or_create(factorofsafety=v)[0] for v in (1.0, 1.5))
        self.wire = Wire.objects.create(nsfid='NSF-1')

    def test_forms_offer_only_allowed_values(self):
        from .forms import WireAddForm, WireEditForm
        for form in (WireAddForm(), WireEditForm(instance=self.wire)):
            values = [f.factorofsafety for f in form.fields['factorofsafety'].queryset]
            self.assertIn(1.5, values, type(form).__name__)
            self.assertGreaterEqual(min(values), 1.5, type(form).__name__)

    def test_a_low_value_is_rejected(self):
        # The forms key factors of safety by value; 1.0 is not on offer.
        from .forms import WireEditForm
        form = WireEditForm({'factorofsafety': '1.0'}, instance=self.wire)
        self.assertFalse(form.is_valid())
        self.assertTrue(form.has_error('factorofsafety'))
        form = WireEditForm({'factorofsafety': '1.5'}, instance=self.wire)
        form.is_valid()
        self.assertFalse(form.has_error('factorofsafety'))

    def test_a_low_value_cannot_be_added(self):
        from django.core.exceptions import ValidationError
        from .models import FactorOfSafety
        with self.assertRaises(ValidationError):
            FactorOfSafety(factorofsafety=1.2).full_clean()

    def test_wire_page_warns_about_an_old_low_value(self):
        Wire.objects.filter(pk=self.wire.pk).update(factorofsafety=self.low)
        response = self.client.get(reverse('wiredetail', args=[self.wire.pk]))
        self.assertContains(response, 'Below the minimum of 1.5')


class WireMovesListTests(TestCase):
    def test_columns_are_date_wire_winch_location(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        winch = Winch.objects.create(name='Winch 1')
        wire = Wire.objects.create(nsfid='NSF-1')
        WireLocation.objects.create(date=date(2026, 12, 11), wireid=wire, winch=winch, notes='Spooled on')
        response = self.client.get(reverse('wirelocationlist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['Date', 'Tension member', 'Operator', 'From', 'To'])
        for text in ('>2026-12-11</a></td>', '>NSF-1</a></td>', '>Winch 1</a></td>'):
            self.assertContains(response, text, html=False)
        self.assertNotContains(response, 'Spooled on')


class TensionMemberIdLabelTests(TestCase):
    def test_labelled_tension_member_id(self):
        from .forms import WireAddForm, WireEditForm
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        for form in (WireAddForm(), WireEditForm()):
            self.assertEqual(form.fields['nsfid'].label, 'Tension member ID')
        self.assertNotContains(self.client.get(reverse('safeworkingtensions')), 'NSF-ID')


class DatePickerTests(TestCase):
    def test_every_page_loads_the_date_picker_set_up(self):
        """Dialogs opened from pages without a form of their own need it too."""
        self.client.force_login(User.objects.create_user('operator', password='x'))
        wire = Wire.objects.create(nsfid='NSF-1')
        for url in (reverse('wiredetail', args=[wire.pk]), reverse('wirelist'), reverse('wirelocationlist')):
            self.assertContains(self.client.get(url), 'bootstrap_datepicker_plus/js/datepicker-widget.js',
                                msg_prefix=url)


class WetEndTagTests(TestCase):
    """The wet end tag: shown in the wire's edit dialog, recorded with cutbacks."""

    def setUp(self):
        from .models import CutbackRetermination
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='NSF-1', dryendtag=10)
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 12, 1), wetendtag=8000)
        self.page = reverse('wiredetail', args=[self.wire.pk])
        self.cutback_url = reverse('cutbackreterminationadd') + f'?wire={self.wire.pk}'

    def test_edit_dialog_shows_the_latest_wet_end_tag_read_only(self):
        response = self.client.get(reverse('wireedit', args=[self.wire.pk]))
        self.assertContains(response, 'value="8000 m" disabled', html=False)
        self.assertContains(response, 'From the latest cutback (2026-12-01)')
        self.assertContains(response, self.cutback_url)
        self.assertNotIn('wetendtag', response.context['form'].fields)

    def test_wire_page_has_a_record_cutback_button(self):
        self.assertContains(self.client.get(self.page), f'data-form-url="{self.cutback_url}"')

    def test_cutback_dialog_fills_in_the_wire(self):
        form = self.client.get(self.cutback_url).context['form']
        self.assertEqual(form.initial['wire'], self.wire.pk)


class CutbackSetup:
    """A wire (dry end tag 10) with one cutback (wet end tag 8000), and a
    helper to post the cutback form."""

    def setUp(self):
        from .models import CutbackRetermination
        self.C = CutbackRetermination
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='NSF-1', dryendtag=10)
        self.first = self.C.objects.create(wire=self.wire, date=date(2026, 11, 1), wetendtag=8000,
                                           dryendtag=10, lengthaftercutback=7990)
        self.add = reverse('cutbackreterminationadd')
        from .models import TerminationType
        self.socket = TerminationType.objects.get_or_create(name='Poured socket')[0]

    def post(self, url=None, **fields):
        data = {'date': '2026-12-01', 'wire': self.wire.pk, 'operator': op(), 'end': 'wet', 'wetendtag': '',
                'dryendtag': '', 'tag_units': 'm', 'terminationtype': self.socket.pk,
                'resets_cast_count': 'on', 'notes': ''}
        data.update(fields)
        return self.client.post(url or self.add, data)

    def latest(self):
        return self.C.objects.order_by('-id').first()



class CutbackEndTests(CutbackSetup, TestCase):
    """Cutbacks at either end, and whether they reset the cast count."""

    def test_wet_end_cutback_keeps_the_dry_end_tag(self):
        self.post(end='wet', wetendtag='7900')
        cut = self.latest()
        self.assertEqual((cut.end, cut.wetendtag, cut.dryendtag, cut.lengthaftercutback), ('wet', 7900, 10, 7890))
        self.wire.refresh_from_db()
        self.assertEqual(self.wire.active_length, 7890)

    def test_dry_end_cutback_moves_the_dry_end_and_keeps_the_wet_end(self):
        self.post(end='dry', dryendtag='60')
        cut = self.latest()
        self.assertEqual((cut.end, cut.wetendtag, cut.dryendtag, cut.lengthaftercutback), ('dry', 8000, 60, 7940))
        self.wire.refresh_from_db()
        self.assertEqual(self.wire.dryendtag, 60)
        self.assertEqual(self.wire.active_wetendtag, 8000)
        self.assertEqual(self.wire.active_length, 7940)

    def test_a_dry_end_tag_of_zero_counts(self):
        # Marks starting at 0: a retermination at the dry end that cuts nothing.
        self.C.objects.filter(pk=self.first.pk).update(dryendtag=0)
        Wire.objects.filter(pk=self.wire.pk).update(dryendtag=0)
        self.post(end='dry', dryendtag='0')
        self.wire.refresh_from_db()
        self.assertEqual(self.wire.dryendtag, 0)
        self.assertEqual(self.latest().lengthaftercutback, 8000)
        self.post(end='wet', wetendtag='7000', date='2026-12-02')
        self.assertEqual((self.latest().dryendtag, self.latest().lengthaftercutback), (0, 7000))

    def test_the_cut_end_needs_its_tag(self):
        response = self.post(end='dry', dryendtag='', wetendtag='7000')
        self.assertEqual(response.status_code, 200)
        self.assertIn('dryendtag', response.context['form'].errors)
        self.assertEqual(self.C.objects.count(), 1)

    def test_feet_are_converted(self):
        self.post(end='dry', dryendtag='100', tag_units='ft')
        self.wire.refresh_from_db()
        self.assertEqual(self.wire.dryendtag, 30)  # 100 ft = 30.48 m

    def test_unticked_reset_keeps_counting_from_the_earlier_cutback(self):
        from datetime import datetime
        Cast.objects.create(wire=self.wire, startdate=datetime(2026, 11, 15))
        Cast.objects.create(wire=self.wire, startdate=datetime(2026, 12, 5))
        self.post(end='dry', dryendtag='60', resets_cast_count='')  # Field left out = unticked.
        self.assertFalse(self.latest().resets_cast_count)
        response = self.client.get(reverse('wiredetail', args=[self.wire.pk]))
        self.assertEqual(response.context['casts_since_cutback'], 2)
        self.assertContains(response, 'counted from 2026-11-01')
        self.post(end='wet', wetendtag='7900', date='2026-12-02')  # Resets by default.
        response = self.client.get(reverse('wiredetail', args=[self.wire.pk]))
        self.assertEqual(response.context['casts_since_cutback'], 1)

    def test_editing_an_old_cutback_keeps_its_own_dry_end_tag(self):
        self.post(end='dry', dryendtag='60')
        self.post(reverse('cutbackreterminationedit', args=[self.first.pk]),
                  date='2026-11-01', end='wet', wetendtag='8000', notes='checked')
        self.first.refresh_from_db()
        self.assertEqual((self.first.dryendtag, self.first.lengthaftercutback, self.first.notes), (10, 7990, 'checked'))

    def test_an_older_dry_end_cutback_does_not_override_a_newer_one(self):
        self.post(end='dry', dryendtag='60', date='2026-12-01')
        self.post(end='dry', dryendtag='40', date='2026-11-15')  # Entered late, dated earlier.
        self.wire.refresh_from_db()
        self.assertEqual(self.wire.dryendtag, 60)

    def test_termination_types(self):
        from .models import TerminationType
        self.assertEqual(self.client.get(reverse('terminationtypelist')).status_code, 200)
        self.client.post(reverse('terminationtypeadd'), {'name': 'Mechanical termination'})
        socket = TerminationType.objects.get(name='Mechanical termination')
        self.post(end='wet', wetendtag='7900', terminationtype=socket.pk)
        self.assertEqual(self.latest().terminationtype, socket)
        self.assertContains(self.client.get(reverse('wiredetail', args=[self.wire.pk])), 'Mechanical termination')


class CutbackDryEndTagTests(CutbackSetup, TestCase):
    """The wire's dry end tag follows its latest dry-end cutback (#2), and a
    backdated wet-end cutback keeps the dry end tag of its own date (#3)."""

    def dry_tag(self):
        self.wire.refresh_from_db()
        return self.wire.dryendtag

    def test_deleting_the_latest_dry_end_cutback_restores_the_tag_before_it(self):
        self.post(end='dry', dryendtag='60', date='2026-11-10')
        self.post(end='dry', dryendtag='90', date='2026-11-20')
        second = self.latest()
        self.client.post(reverse('cutbackreterminationdelete', args=[second.pk]))
        self.assertEqual(self.dry_tag(), 60)
        first_dry = self.C.objects.get(end='dry')
        self.client.post(reverse('cutbackreterminationdelete', args=[first_dry.pk]))
        self.assertEqual(self.dry_tag(), 10)  # Back to the tag the wire was set up with.

    def test_a_wrong_dry_end_cutback_deleted_ignores_wet_cutbacks_after_it(self):
        self.post(end='dry', dryendtag='60', date='2026-11-10')
        dry = self.latest()
        self.post(end='wet', wetendtag='7900', date='2026-11-20')  # Kept dry end tag 60.
        self.client.post(reverse('cutbackreterminationdelete', args=[dry.pk]))
        self.assertEqual(self.dry_tag(), 10)

    def test_switching_the_latest_dry_end_cutback_to_wet(self):
        self.post(end='dry', dryendtag='60', date='2026-11-10')
        cut = self.latest()
        self.post(reverse('cutbackreterminationedit', args=[cut.pk]),
                  end='wet', wetendtag='7950', date='2026-11-10')
        self.assertEqual(self.dry_tag(), 10)
        cut.refresh_from_db()
        self.assertEqual((cut.dryendtag, cut.lengthaftercutback), (10, 7940))

    def test_moving_a_dry_end_cutback_to_another_wire(self):
        other = Wire.objects.create(nsfid='NSF-2', dryendtag=5)
        self.C.objects.create(wire=other, date=date(2026, 11, 1), wetendtag=6000, dryendtag=5)
        self.post(end='dry', dryendtag='60', date='2026-11-10')
        cut = self.latest()
        self.post(reverse('cutbackreterminationedit', args=[cut.pk]),
                  wire=other.pk, end='dry', dryendtag='60', date='2026-11-10')
        self.assertEqual(self.dry_tag(), 10)
        other.refresh_from_db()
        self.assertEqual(other.dryendtag, 60)

    def test_redating_the_latest_dry_end_cutback_behind_another(self):
        self.post(end='dry', dryendtag='60', date='2026-11-10')
        self.post(end='dry', dryendtag='90', date='2026-11-20')
        later = self.latest()
        self.post(reverse('cutbackreterminationedit', args=[later.pk]),
                  end='dry', dryendtag='90', date='2026-11-05')
        self.assertEqual(self.dry_tag(), 60)

    def test_backdated_wet_end_cutback_keeps_the_dry_end_tag_of_its_date(self):
        self.post(end='dry', dryendtag='60', date='2026-11-20')
        self.post(end='wet', wetendtag='7900', date='2026-11-10')  # Before the dry-end cutback.
        cut = self.latest()
        self.assertEqual((cut.dryendtag, cut.lengthaftercutback), (10, 7890))
        self.assertEqual(self.dry_tag(), 60)

    def test_wet_end_cutback_after_the_dry_end_one_uses_the_new_tag(self):
        self.post(end='dry', dryendtag='60', date='2026-11-10')
        self.post(end='wet', wetendtag='7900', date='2026-11-20')
        self.assertEqual((self.latest().dryendtag, self.latest().lengthaftercutback), (60, 7840))


class AbsoluteUrlTests(TestCase):
    """Every model's "View on site" link resolves (#4)."""

    def test_get_absolute_url_resolves(self):
        from .models import WinchOperator
        objects = [DeploymentType.objects.create(name='CTD'), WinchOperator.objects.create(),
                   Winch.objects.create(name='W'), Wire.objects.create(nsfid='N'), Cast.objects.create()]
        for obj in objects:
            with self.subTest(model=type(obj).__name__):
                self.assertTrue(obj.get_absolute_url().startswith('/'))
        tested = {type(obj) for obj in objects}
        for model in apps.get_app_config('wwdb').get_models():
            if 'get_absolute_url' in vars(model):
                self.assertIn(model, tested, f'{model.__name__} defines get_absolute_url but is not tested')


class CutbackFormLayoutTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))

    def test_new_cutback_defaults_to_today_with_a_notes_box(self):
        response = self.client.get(reverse('cutbackreterminationadd'))
        form = response.context['form']
        self.assertEqual(form.initial['date'], date.today())
        self.assertContains(response, '<textarea name="notes"', html=False)

    def test_editing_keeps_the_cutback_date(self):
        from .models import CutbackRetermination
        cut = CutbackRetermination.objects.create(date=date(2026, 11, 1), wetendtag=100)
        form = self.client.get(reverse('cutbackreterminationedit', args=[cut.pk])).context['form']
        self.assertEqual(form.initial['date'], date(2026, 11, 1))


class LubricationFormTests(TestCase):
    """The lubrication form, laid out like the cutback form."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='NSF-1')
        self.page = reverse('wiredetail', args=[self.wire.pk])
        self.url = reverse('lubricationadd') + f'?wire={self.wire.pk}'

    def test_defaults_layout_and_notes_box(self):
        response = self.client.get(self.url)
        form = response.context['form']
        self.assertEqual(form.initial['date'], date.today())
        self.assertEqual(form.initial['wire'], self.wire.pk)
        self.assertContains(response, '<textarea name="notes"', html=False)
        self.assertContains(response, 'class="form-row"', html=False)

    def test_length_comes_from_the_meter_marks(self):
        response = self.client.post(self.url, {
            'date': date.today().isoformat(), 'wire': self.wire.pk, 'operator': op(),
            'lubricationtype': LubricationType.objects.create(name='Corrosion inhibitor').pk,
            'lubestartmetermark': 500, 'lubeendmetermark': 2500, 'lubelength': '', 'notes': 'Line one\nLine two'})
        self.assertRedirects(response, self.page)
        lube = Lubrication.objects.get()
        self.assertEqual((lube.lubelength, lube.notes), (2000, 'Line one\nLine two'))
        self.assertContains(self.client.get(self.page), 'Line one')

    def test_wire_page_has_a_record_lubrication_button(self):
        self.assertContains(self.client.get(self.page), f'data-form-url="{self.url}"')

    def test_edit_uses_the_same_fields(self):
        lube = Lubrication.objects.create(wire=self.wire, date=date(2026, 11, 1), lubelength=100)
        response = self.client.get(reverse('lubricationedit', args=[lube.pk]))
        self.assertContains(response, 'Edit lubrication')
        self.assertEqual(response.context['form'].initial['date'], date(2026, 11, 1))
        self.assertIn('lubestartmetermark', response.context['form'].fields)


class BreaktestFormTests(TestCase):
    """The break test form, laid out like the cutback form, with its PDF."""

    def setUp(self):
        import tempfile
        from django.test import override_settings
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=self.media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='NSF-1')
        self.page = reverse('wiredetail', args=[self.wire.pk])
        self.url = reverse('breaktestadd') + f'?wire={self.wire.pk}'

    def post(self, upload):
        return self.client.post(self.url, {
            'date': date.today().isoformat(), 'wire': self.wire.pk, 'operator': op(),
            'testedbreakingload': 11000, 'notes': 'Pulled to failure', 'pdf_file': upload})

    def test_defaults_and_layout(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['form'].initial['date'], date.today())
        self.assertEqual(response.context['form'].initial['wire'], self.wire.pk)
        self.assertContains(response, 'enctype="multipart/form-data"', html=False)
        self.assertContains(response, '<textarea name="notes"', html=False)

    def test_pdf_is_saved_shown_and_served(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        response = self.post(SimpleUploadedFile('report.pdf', b'%PDF-1.4 test', content_type='application/pdf'))
        self.assertRedirects(response, self.page)
        test = Breaktest.objects.get()
        self.assertTrue(test.pdf_file.name.endswith('.pdf'))
        self.assertContains(self.client.get(self.page), test.pdf_file.url)
        served = self.client.get(test.pdf_file.url)
        self.assertEqual(served.status_code, 200)
        self.assertEqual(b''.join(served.streaming_content), b'%PDF-1.4 test')

    def test_only_pdfs(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        response = self.post(SimpleUploadedFile('report.exe', b'MZ', content_type='application/octet-stream'))
        self.assertIn('pdf_file', response.context['form'].errors)
        self.assertFalse(Breaktest.objects.exists())

    def test_uploads_need_a_login(self):
        self.client.logout()
        self.assertEqual(self.client.get('/media/breaktests/anything.pdf').status_code, 302)

    def test_wire_page_has_a_record_break_test_button(self):
        self.assertContains(self.client.get(self.page), f'data-form-url="{self.url}"')


class LubricationListTests(TestCase):
    def test_no_meter_mark_columns(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        response = self.client.get(reverse('lubricationlist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['Date', 'Tension member', 'Operator', 'Lubrication type', 'Length lubed (m)', 'Notes'])


class CutbackListTests(TestCase):
    def test_no_end_tag_columns(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        response = self.client.get(reverse('cutbackreterminationlist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['Date', 'Tension member', 'Operator', 'Cut end', 'Length after cutback (m)', 'Notes'])


class CalibrationFormTests(TestCase):
    """A calibration's details, laid out like the cutback form."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='NSF-1')

    def test_defaults_and_layout(self):
        response = self.client.get(reverse('calibrationworksheet'))
        self.assertEqual(response.context['form'].initial['date'], date.today())
        self.assertContains(response, 'class="form-row"', html=False)
        self.assertContains(response, '<textarea name="notes"', html=False)
        self.assertContains(response, 'Weight of gear (lb)')

    def test_saving_goes_on_to_the_readings(self):
        from .models import Calibration
        response = self.client.post(reverse('calibrationworksheet'), {
            'date': date.today().isoformat(), 'wire': self.wire.pk, 'operator': op(),
            'weightofgear': 250, 'notes': 'Line one\nLine two'})
        calibration = Calibration.objects.get()
        self.assertRedirects(response, reverse('calibrationlogsheet', args=[calibration.pk]))
        self.assertEqual(calibration.notes, 'Line one\nLine two')

    def test_edit_details_keeps_the_date(self):
        from .models import Calibration
        calibration = Calibration.objects.create(date=date(2026, 11, 1), wire=self.wire, operator='A')
        form = self.client.get(reverse('calibrationeditdetails', args=[calibration.pk])).context['form']
        self.assertEqual(form.initial['date'], date(2026, 11, 1))


class RouteStyleTests(TestCase):
    """Every route ends in a slash, so both forms of each URL work."""

    def test_every_route_ends_in_a_slash(self):
        from django.urls.resolvers import RoutePattern
        resolver = get_resolver()
        missing = []

        def walk(patterns, prefix=''):
            for p in patterns:
                if not isinstance(p.pattern, RoutePattern):
                    continue  # Regex routes: redirects for old addresses.
                route = prefix + str(p.pattern)
                if isinstance(p, URLResolver):
                    if not route.startswith('admin/'):
                        walk(p.url_patterns, route)
                elif route and not route.endswith('/'):
                    missing.append(route)
        walk(resolver.url_patterns)
        self.assertEqual(missing, [])

    def test_the_slashless_form_redirects(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        response = self.client.get('/maintenance/lubricationlist')
        self.assertRedirects(response, '/maintenance/lubricationlist/', status_code=301)
        self.assertEqual(self.client.get('/maintenance/lubricationlist/').status_code, 200)


class CalibrationPageTests(TestCase):
    """The calibration list and page, laid out like the rest of the site."""

    def setUp(self):
        from .models import Calibration, CalibrationVerification, TensionVerification
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.cal = Calibration.objects.create(date=date(2026, 12, 1), operator='A. Operator',
                                              tensionmonitoringaccuracy=3, safeworkingtension=4000.0,
                                              notes='Line one\nLine two')
        TensionVerification.objects.create(calibration=self.cal, appliedload=1000, loadcelltension=1100)  # 10%
        TensionVerification.objects.create(calibration=self.cal, appliedload=2000, loadcelltension=2020)  # 1%
        for applied, measured in ((1000, 1010), (2000, 2010), (3000, 3010)):
            CalibrationVerification.objects.create(calibration=self.cal, appliedload=applied, loadcelltension=measured)
        self.page = reverse('calibrationdetail', args=[self.cal.pk])

    def test_list_matches_the_other_tables(self):
        response = self.client.get(reverse('calibrationlist'))
        headers = re.findall(r'<th[^>]*>([^<]+)</th>', response.content.decode())
        self.assertEqual(headers, ['Date', 'Tension member', 'Winch', 'Operator', 'Notes'])
        # The date (Y-m-d) opens the calibration's page, which has Edit and Delete
        self.assertContains(response, f'<a href="{self.page}">2026-12-01</a>', html=False)
        self.assertContains(response, 'Line one<br>Line two', html=False)
        self.assertContains(response, 'initFixedHeaderTable')

    def test_empty_list_still_shows_the_table(self):
        from .models import Calibration
        Calibration.objects.all().delete()
        self.assertContains(self.client.get(reverse('calibrationlist')), '<table id="table"', html=False)

    def test_page_flags_readings_outside_the_accuracy(self):
        response = self.client.get(self.page)
        self.assertEqual(response.context['out_of_tolerance'], 1)
        self.assertContains(response, '1 reading outside ±3.0%')
        self.assertContains(response, 'class="table-danger"', count=1, html=False)

    def test_standard_curve_fit(self):
        fit = self.client.get(self.page).context['fit']
        self.assertAlmostEqual(fit['slope'], 1.0)
        self.assertAlmostEqual(fit['intercept'], 10.0)
        self.assertAlmostEqual(fit['r_squared'], 1.0)
        self.assertContains(self.client.get(self.page), 'Load cell = 1.0000 × applied + 10.0 lbf')

    def test_page_buttons(self):
        response = self.client.get(self.page)
        self.assertContains(response, f'data-form-url="{reverse("calibrationeditdetails", args=[self.cal.pk])}"')
        self.assertContains(response, f'href="{reverse("calibrationedit", args=[self.cal.pk])}"')

    def test_no_curve_without_two_readings(self):
        from .models import Calibration
        bare = Calibration.objects.create(date=date(2026, 12, 2))
        response = self.client.get(reverse('calibrationdetail', args=[bare.pk]))
        self.assertIsNone(response.context['fit'])
        self.assertContains(response, 'Needs at least two calibration verification readings')

    def test_page_is_in_the_maintenance_section(self):
        response = self.client.get(self.page)
        active = [section['key'] for section in response.context['sections'] if section['active']]
        self.assertEqual(active, ['maintenance'])


class CalibrationReadingsTests(TestCase):
    """Step 2 of adding a calibration, and Edit readings: one shared page."""

    def setUp(self):
        from .models import Calibration
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.cal = Calibration.objects.create(date=date(2026, 12, 1), tensionmonitoringaccuracy=3,
                                              calhighsetpoint=3880, callowsetpoint=400)
        self.page = reverse('calibrationdetail', args=[self.cal.pk])

    @staticmethod
    def management(prefix, total, initial=0):
        return {f'{prefix}-TOTAL_FORMS': total, f'{prefix}-INITIAL_FORMS': initial}

    def test_step_two_has_empty_rows_and_the_setpoints(self):
        response = self.client.get(reverse('calibrationlogsheet', args=[self.cal.pk]))
        self.assertContains(response, 'Step 2 of 2')
        self.assertContains(response, '3880 lbf')
        self.assertContains(response, 'Print worksheet')
        self.assertEqual([len(s['formset'].forms) for s in response.context['reading_sections']], [2, 2, 3])
        self.assertNotContains(response, 'Remove this reading')

    def test_step_two_saves_and_goes_to_the_calibration(self):
        from .models import CalibrationVerification, TensionVerification
        data = {**self.management('tv1', 2), **self.management('tc1', 2), **self.management('cv1', 3),
                'tv1-0-appliedload': 1000, 'tv1-0-loadcelltension': 1010, 'tv1-0-loadcellrawmv': '1.25',
                'cv1-0-appliedload': 2000, 'cv1-0-loadcelltension': 2005}
        response = self.client.post(reverse('calibrationlogsheet', args=[self.cal.pk]), data)
        self.assertRedirects(response, self.page)
        self.assertEqual(list(TensionVerification.objects.values_list('appliedload', 'loadcellrawmv')), [(1000, 1.25)])
        self.assertEqual(CalibrationVerification.objects.get().calibration, self.cal)

    def test_editor_shows_saved_readings_and_can_remove_one(self):
        from .models import TensionVerification
        keep = TensionVerification.objects.create(calibration=self.cal, appliedload=1000, loadcelltension=1010)
        drop = TensionVerification.objects.create(calibration=self.cal, appliedload=2000, loadcelltension=2500)
        url = reverse('calibrationedit', args=[self.cal.pk])
        response = self.client.get(url)
        self.assertContains(response, 'Remove this reading', count=2)
        data = {**self.management('tv1', 4, 2), **self.management('tc1', 2), **self.management('cv1', 3),
                'tv1-0-id': keep.pk, 'tv1-0-appliedload': 1000, 'tv1-0-loadcelltension': 1005,
                'tv1-1-id': drop.pk, 'tv1-1-appliedload': 2000, 'tv1-1-loadcelltension': 2500, 'tv1-1-DELETE': 'on'}
        self.assertRedirects(self.client.post(url, data), self.page)
        self.assertEqual(list(TensionVerification.objects.values_list('pk', 'loadcelltension')), [(keep.pk, 1005)])


class CastFormTests(TestCase):
    """The cast forms, laid out like the cutback form."""

    def setUp(self):
        from .models import WinchOperator
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.operator = WinchOperator.objects.create(name='A. Operator')
        self.retired = WinchOperator.objects.create(name='B. Retired', status=False)
        self.winch = Winch.objects.create(name='Winch 1')
        self.deployment = DeploymentType.objects.create(name='CTD')
        # A cast needs a tension member installed on its winch (#23)
        self.wire = Wire.objects.create(nsfid='0043')
        WireLocation.objects.create(wireid=self.wire, winch=self.winch, date=date(2026, 1, 1))

    def test_start_cast_layout_and_blank_time_means_now(self):
        from .models import Cast
        response = self.client.get(reverse('caststart'))
        self.assertContains(response, 'class="form-row"', html=False)
        self.assertContains(response, '<textarea', html=False)
        self.assertContains(response, 'Leave blank to use the time you press Start cast.')
        before = datetime.now().replace(microsecond=0)
        response = self.client.post(reverse('caststart'), {
            'startoperator': self.operator.pk, 'winch': self.winch.pk,
            'deploymenttype': self.deployment.pk, 'flagforreview': 'on', 'notes': 'Line one'})
        cast = Cast.objects.get()
        self.assertRedirects(response, reverse('castend', args=[cast.pk]), fetch_redirect_response=False)
        self.assertGreaterEqual(cast.startdate, before)
        self.assertTrue(cast.flagforreview)

    def test_end_cast_refuses_an_end_before_the_start(self):
        from .models import Cast
        cast = Cast.objects.create(startoperator=self.operator, winch=self.winch,
                                   startdate=datetime(2026, 12, 1, 10, 0))
        response = self.client.post(reverse('castend', args=[cast.pk]), {
            'endoperator': self.operator.pk, 'enddate': '2026-12-01 09:00:00'})
        self.assertContains(response, 'The end must be after the start.')
        self.assertContains(response, 'Started 2026-12-01 10:00 by A. Operator on Winch 1')

    def test_past_cast_saves_its_checkboxes(self):
        from .models import Cast
        response = self.client.post(reverse('caststartend'), {
            'startdate': '2026-12-01 10:00:00', 'enddate': '2026-12-01 11:00:00',
            'startoperator': self.operator.pk, 'endoperator': self.operator.pk,
            'deploymenttype': self.deployment.pk, 'winch': self.winch.pk,
            'wirerinse': 'on', 'flagforreview': 'on'})
        self.assertRedirects(response, reverse('castreport'), fetch_redirect_response=False)
        cast = Cast.objects.get()
        self.assertEqual((cast.wirerinse, cast.flagforreview, cast.duration is not None), (True, True, True))

    def test_editing_keeps_an_inactive_operator_choosable(self):
        from .models import Cast
        cast = Cast.objects.create(startoperator=self.retired, winch=self.winch,
                                   deploymenttype=self.deployment, startdate=datetime(2026, 12, 1, 10, 0))
        form = self.client.get(reverse('castedit', args=[cast.pk])).context['form']
        self.assertIn(self.retired, form.fields['startoperator'].queryset)
        self.assertNotIn(self.retired, form.fields['endoperator'].queryset)
        self.assertFalse(form.fields['enddate'].required)  # The cast may not have ended.

    def test_manual_cast_has_tension_and_payout(self):
        # One Add past cast: max tension and payout typed in, or filled in by the calculator
        response = self.client.get(reverse('caststartend'))
        self.assertContains(response, 'Max tension (lbf)')
        self.assertContains(response, 'Max payout (m)')
        self.assertContains(response, 'data-cast-calculator')
        self.assertContains(response, 'data-modal-form')
        self.assertRedirects(self.client.get(reverse('castmanualenter')), reverse('caststartend'),
                             fetch_redirect_response=False)


class CastIdTests(CastFormTests):
    """A cast's optional cast ID: on its forms, warned about when another cast has it, and
    found by the Casts page's filter."""

    def start(self, cast_id):
        return self.client.post(reverse('caststart'), {
            'cast_id': cast_id, 'startoperator': self.operator.pk, 'winch': self.winch.pk,
            'deploymenttype': self.deployment.pk}, follow=True)

    def test_start_cast_saves_it_trimmed(self):
        from .models import Cast
        self.assertContains(self.client.get(reverse('caststart')), 'Cast ID')
        response = self.start('  SKQ202611S_CTD007_0821 ')
        cast = Cast.objects.get()
        self.assertEqual(cast.cast_id, 'SKQ202611S_CTD007_0821')
        self.assertEqual(str(cast), 'SKQ202611S_CTD007_0821')
        self.assertContains(response, 'End the cast SKQ202611S_CTD007_0821')
        self.assertNotContains(response, 'already has the cast ID')

    def test_it_is_optional(self):
        from .models import Cast
        self.start('')
        cast = Cast.objects.get()
        self.assertEqual(cast.cast_id, '')
        self.assertEqual(str(cast), str(cast.startdate))

    def test_a_duplicate_is_saved_with_a_warning(self):
        from .models import Cast
        Cast.objects.create(cast_id='SKQ202611S_CTD007_0821', winch=self.winch,
                            startdate=datetime(2026, 8, 21, 4, 10))
        response = self.start('skq202611s_ctd007_0821')
        self.assertEqual(Cast.objects.filter(cast_id__iexact='SKQ202611S_CTD007_0821').count(), 2)
        self.assertContains(response, 'Another cast already has the cast ID skq202611s_ctd007_0821 '
                                      '(started 2026-08-21 04:10)')

    def test_editing_a_cast_does_not_warn_about_itself(self):
        from .models import Cast
        cast = Cast.objects.create(cast_id='CTD001', winch=self.winch, startoperator=self.operator,
                                   startdate=datetime(2026, 12, 1, 10), enddate=datetime(2026, 12, 1, 11),
                                   endoperator=self.operator)
        response = self.client.post(reverse('castmanualedit', args=[cast.pk]), {
            'cast_id': 'CTD001', 'startdate': '2026-12-01 10:00:00', 'enddate': '2026-12-01 11:00:00',
            'startoperator': self.operator.pk, 'endoperator': self.operator.pk, 'winch': self.winch.pk,
            'deploymenttype': self.deployment.pk}, follow=True)
        self.assertNotContains(response, 'already has the cast ID')

    def test_commas_are_refused(self):
        response = self.client.post(reverse('caststart'), {
            'cast_id': 'CTD,001', 'startoperator': self.operator.pk, 'winch': self.winch.pk})
        self.assertContains(response, 'remove commas')

    def test_casts_page_finds_and_shows_it(self):
        from .models import Cast
        for n, name in enumerate(('SKQ202611S_CTD007_0821', 'SKQ202611S_MC002_0822', '')):
            Cast.objects.create(cast_id=name, winch=self.winch, startdate=datetime(2026, 8, 21 + n, 10),
                                enddate=datetime(2026, 8, 21 + n, 11))
        response = self.client.get(reverse('castreport'), {'cast_id': 'ctd007'})
        self.assertContains(response, 'SKQ202611S_CTD007_0821')
        self.assertNotContains(response, 'SKQ202611S_MC002_0822')
        csv = self.client.get(reverse('cast_table_file'), {'cast_id': 'skq202611s'}).content.decode()
        self.assertEqual(len(csv.strip().split('\n')), 3)  # heading and the two named casts
        self.assertIn(',SKQ202611S_MC002_0822,', csv)


class StorageDrumTests(TestCase):
    """A tension member on no winch has been spooled onto a storage drum."""

    def setUp(self):
        from .models import Wire, WireLocation
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, winch=self.winch)

    def test_spooling_off_frees_the_winch_and_shows_a_storage_drum(self):
        self.assertEqual(self.winch.active_wire, self.wire)
        response = self.client.post(reverse('wirelocationadd') + '?action=store', {
            'date': '2026-12-05', 'wireid': self.wire.pk, 'operator': op(), 'state': 'not_in_use', 'notes': ''})
        self.assertRedirects(response, reverse('wirelocationlist'))
        self.assertIsNone(self.wire.active_winch)
        self.assertIsNone(self.winch.active_wire)
        self.assertContains(self.client.get(reverse('wiredetail', args=[self.wire.pk])), 'A storage drum')
        storage = '<span class="text-muted">Storage drum</span>'
        self.assertContains(self.client.get(reverse('wirelist')), storage, html=False)
        self.assertContains(self.client.get(reverse('wirelocationlist')), '<td>Storage drum, aboard, not in use</td>', html=False)

    def test_storage_is_its_own_action(self):
        # Putting it on a winch needs a winch: no blank that means storage
        form = self.client.get(reverse('wirelocationadd')).context['form']
        self.assertTrue(form.fields['winch'].required)
        self.assertEqual(form.fields['winch'].empty_label, 'Choose a winch')
        # Moving it to storage has no winch to choose
        form = self.client.get(reverse('wirelocationadd') + '?action=store').context['form']
        self.assertNotIn('winch', form.fields)
        self.assertEqual(form.fields['state'].label, 'Storage drum')
        self.assertEqual([v for v, _ in form.fields['state'].choices if v],
                         ['not_in_use', 'shore_side', 'out_for_service'])

    def test_a_wire_never_moved_is_not_called_on_a_drum(self):
        from .models import Wire
        Wire.objects.create(nsfid='0099')
        html = self.client.get(reverse('wirelist')).content.decode()
        self.assertEqual(html.count('Storage drum</span>'), 0)


class ManufacturerSerialNumberTests(TestCase):
    """The cable maker's serial number: labelled as such, and editable."""

    def setUp(self):
        from .models import Wire
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='0043', manufacturerid='R-12345')

    def test_shown_on_the_page_and_in_both_forms(self):
        self.assertContains(self.client.get(reverse('wiredetail', args=[self.wire.pk])), 'Manufacturer serial number')
        for url in (reverse('wireadd'), reverse('wireedit', args=[self.wire.pk])):
            response = self.client.get(url)
            self.assertIn('manufacturerid', response.context['form'].fields)
            self.assertContains(response, 'Manufacturer serial number')
        self.assertContains(self.client.get(reverse('wireedit', args=[self.wire.pk])), 'value="R-12345"')


class AddTensionMemberFormTests(TestCase):
    """Add tension member: paired rows, one units choice for both tags."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))

    def complete(self, **fields):
        from .models import FactorOfSafety, WireRopeData
        data = {'nsfid': 'NEW-1', 'manufacturerid': 'R-1', 'dateacquired': '2026-12-01',
                'wirerope': WireRopeData.objects.create(name='322 EM').pk,
                'winch': 'storage:not_in_use', 'initial_testedbreakingload': '12000',
                'factorofsafety': FactorOfSafety.objects.filter(factorofsafety__gte=1.5).first().factorofsafety,
                'dryendtag': '10', 'wetendtag': '8000', 'tag_units': 'm',
                'lubrication_interval_months': '12', 'notes': ''}
        data.update(fields)
        return data

    def test_every_field_but_notes_is_required(self):
        from .models import Wire
        form = self.client.get(reverse('wireadd')).context['form']
        optional = sorted(name for name, field in form.fields.items() if not field.required)
        self.assertEqual(optional, ['notes'])  # retiring it is a move, not a checkbox
        html = self.client.get(reverse('wireadd')).content.decode()
        self.assertRegex(html, r'<select name="winch"[^>]*required')
        for name in ('nsfid', 'manufacturerid', 'wirerope', 'winch', 'initial_testedbreakingload'):
            with self.subTest(name):
                response = self.client.post(reverse('wireadd'), self.complete(**{name: ''}))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].has_error(name))
        self.assertFalse(Wire.objects.exists())

    def test_storage_drum_or_a_winch(self):
        from .models import Wire
        winch = Winch.objects.create(name='CTD Winch')
        self.client.post(reverse('wireadd'), self.complete(nsfid='ON-DRUM'))
        self.client.post(reverse('wireadd'), self.complete(nsfid='ON-WINCH', winch=f'winch:{winch.pk}'))
        self.assertIsNone(Wire.objects.get(nsfid='ON-DRUM').active_winch)
        self.assertEqual(Wire.objects.get(nsfid='ON-WINCH').active_winch, winch)

    def test_rows_and_one_units_choice(self):
        form = self.client.get(reverse('wireadd')).context['form']
        self.assertIn('tag_units', form.fields)
        self.assertNotIn('dryendtag_units', form.fields)
        self.assertNotIn('wetendtag_units', form.fields)
        self.assertEqual(form.initial['dateacquired'], date.today())
        self.assertIsInstance(form.fields['notes'].widget, forms.Textarea)

    def test_both_tags_convert_from_feet(self):
        from .models import CutbackRetermination, Wire
        response = self.client.post(reverse('wireadd'), self.complete(dryendtag='32.8', wetendtag='32808.4', tag_units='ft'))
        self.assertEqual(response.status_code, 302, response.context and response.context['form'].errors)
        wire = Wire.objects.get(nsfid='NEW-1')
        self.assertEqual(wire.dryendtag, 10)  # 32.8 ft
        self.assertEqual(CutbackRetermination.objects.get(wire=wire).wetendtag, 10000)  # 32808.4 ft


class RetiredTensionMemberTests(TestCase):
    """One Active/Retired status: retired tension members drop out of the
    forms and the tension members table, but keep their records."""

    def setUp(self):
        from .models import Wire
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.active = Wire.objects.create(nsfid='0043')
        self.retired = Wire.objects.create(nsfid='0012', status=False)
        WireLocation.objects.create(wireid=self.retired, state='retired')  # retired by a move

    def test_new_tension_members_are_active(self):
        from .models import Wire
        self.assertTrue(Wire.objects.create(nsfid='0099').status)

    def test_forms_offer_only_active_ones(self):
        from .forms import (AddCutbackReterminationForm, BreaktestForm, CalibrationWorksheetForm,
                            LubricationForm, WireLocationForm)
        for form_class, field in ((AddCutbackReterminationForm, 'wire'), (BreaktestForm, 'wire'),
                                  (LubricationForm, 'wire'), (CalibrationWorksheetForm, 'wire'),
                                  (WireLocationForm, 'wireid')):
            with self.subTest(form_class.__name__):
                queryset = form_class().fields[field].queryset
                self.assertIn(self.active, queryset)
                self.assertNotIn(self.retired, queryset)

    def test_editing_an_old_record_keeps_its_retired_wire(self):
        from .forms import LubricationForm
        from .models import Lubrication
        old = Lubrication.objects.create(wire=self.retired, date=date(2020, 1, 1))
        self.assertIn(self.retired, LubricationForm(instance=old).fields['wire'].queryset)

    def test_table_hides_retired_unless_asked(self):
        response = self.client.get(reverse('wirelist'))
        self.assertNotContains(response, '>0012</a></td>', html=False)
        self.assertContains(response, 'Show retired (1)')
        response = self.client.get(reverse('wirelist') + '?retired=1')
        self.assertContains(response, '>0012</a></td>', html=False)
        self.assertContains(response, '<span class="badge badge-dark">Retired</span>', html=False)

    def test_page_says_retired_and_no_ownership(self):
        response = self.client.get(reverse('wiredetail', args=[self.retired.pk]))
        self.assertContains(response, '<span class="badge badge-dark">Retired</span>', html=False)
        self.assertNotContains(response, 'Ownership')
        self.assertNotIn('ownershipstatus', self.client.get(reverse('wireadd')).context['form'].fields)


class TensionMemberEditMatchesAddTests(TestCase):
    """Edit details uses the add form's layout and rules; what is recorded
    elsewhere shows read-only in the same place."""

    def setUp(self):
        from .models import Breaktest, FactorOfSafety, Wire, WireLocation, WireRopeData
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.fos = FactorOfSafety.objects.filter(factorofsafety__gte=1.5).first()
        self.type = WireRopeData.objects.create(name='322 EM')
        self.wire = Wire.objects.create(nsfid='0043', manufacturerid='R-1', wirerope=self.type,
                                        dateacquired=date(2026, 1, 1), dryendtag=10, factorofsafety=self.fos)
        WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, state='not_in_use')
        Breaktest.objects.create(wire=self.wire, date=date(2026, 6, 1), testedbreakingload=12000)
        self.url = reverse('wireedit', args=[self.wire.pk])

    def test_same_fields_and_rules_as_add(self):
        add = self.client.get(reverse('wireadd')).context['form']
        edit = self.client.get(self.url).context['form']
        recorded_elsewhere = {'winch', 'wetendtag', 'initial_testedbreakingload'}
        self.assertEqual(set(edit.fields), set(add.fields) - recorded_elsewhere)
        for name, field in edit.fields.items():
            self.assertEqual(field.required, add.fields[name].required, name)

    def test_read_only_values_in_place(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'value="Storage drum, aboard, not in use" disabled', html=False)
        self.assertContains(response, 'value="12000 lbf" disabled', html=False)
        self.assertContains(response, f'href="{reverse("breaktestadd")}?wire={self.wire.pk}"')
        self.assertContains(response, 'Edit tension member')

    def test_saving_returns_to_the_page_and_converts_feet(self):
        response = self.client.post(self.url, {
            'nsfid': '0043', 'manufacturerid': 'R-1', 'wirerope': self.type.pk, 'dateacquired': '2026-01-01',
            'dryendtag': '32.8', 'tag_units': 'ft', 'factorofsafety': self.fos.factorofsafety,
            'lubrication_interval_months': '12', 'notes': ''})
        self.assertRedirects(response, reverse('wiredetail', args=[self.wire.pk]))
        self.wire.refresh_from_db()
        self.assertEqual(self.wire.dryendtag, 10)


class SetupSectionTests(TestCase):
    """Wire types are set up once, so they live under Setup."""

    def test_wire_types_are_under_setup(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        for name in ('wireropedatalist',):
            with self.subTest(name):
                sections = self.client.get(reverse(name)).context['sections']
                self.assertEqual([s['key'] for s in sections if s['active']], ['setup'])
                equipment = next(s for s in sections if s['key'] == 'equipment')
                self.assertNotIn(reverse(name), [tab['url'] for tab in equipment['tabs']])

    def test_wire_moves_are_under_maintenance(self):
        self.client.force_login(User.objects.create_superuser('admin2', password='x'))
        sections = self.client.get(reverse('wirelocationlist')).context['sections']
        self.assertEqual([s['key'] for s in sections if s['active']], ['maintenance'])


class WireMoveFromTests(TestCase):
    """Where a move took a tension member from, worked out from the move
    before it; and where it is now, on the move form."""

    def setUp(self):
        from .models import Wire, WireLocation
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        self.first = WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, winch=self.winch)
        self.second = WireLocation.objects.create(date=date(2026, 12, 5), wireid=self.wire, state='not_in_use')

    def test_from_column(self):
        from .models import WireLocation
        moves = {m.pk: m for m in WireLocation.with_previous(WireLocation.objects.all())}
        self.assertIsNone(moves[self.first.pk].previous)
        self.assertEqual(moves[self.second.pk].previous.place, 'CTD Winch')
        for url in (reverse('wirelocationlist'), reverse('wiredetail', args=[self.wire.pk])):
            with self.subTest(url):
                response = self.client.get(url)
                self.assertContains(response, 'CTD Winch</', html=False)
                self.assertContains(response, 'First transfer')

    def test_add_form_shows_current_place(self):
        response = self.client.get(reverse('wirelocationadd') + f'?wire={self.wire.pk}')
        self.assertContains(response, 'value="Storage drum, aboard, not in use" disabled id="current-place"', html=False)
        self.assertTrue(response.context['form'].fields['wireid'].disabled)  # from its page: locked
        response = self.client.get(reverse('wirelocationadd'))
        self.assertRegex(response.content.decode(), rf'<option value="{self.wire.pk}"[^>]*data-place="Storage drum, aboard, not in use"')
        self.assertContains(response, 'Choose a tension member')

    def test_edit_form_shows_moved_from(self):
        response = self.client.get(reverse('wirelocationedit', args=[self.second.pk]))
        self.assertContains(response, 'value="CTD Winch" disabled', html=False)
        response = self.client.get(reverse('wirelocationedit', args=[self.first.pk]))
        self.assertContains(response, 'Nowhere (its first transfer)')

    def test_from_and_to_cover_winch_and_location(self):
        self.client.post(reverse('wirelocationadd') + '?action=store', {'date': '2026-12-06', 'wireid': self.wire.pk, 'operator': op(), 'state': 'shore_side'})
        html = self.client.get(reverse('wirelocationlist')).content.decode()
        self.assertIn('<td>Storage drum, aboard, not in use</td>\n        <td>Storage drum, shore-side</td>', html)


class SharedFormRulesTests(TestCase):
    """Rules written once (forms.TensionMemberRecordForm and the helpers)
    and applied by every form that needs them."""

    RECORD_FORMS = ('AddCutbackReterminationForm', 'BreaktestForm', 'LubricationForm',
                    'CalibrationWorksheetForm', 'WireLocationForm')

    def setUp(self):
        from .models import Wire
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        self.retired = Wire.objects.create(nsfid='0012', status=False)

    def forms(self):
        from . import forms as wwdb_forms
        for name in self.RECORD_FORMS:
            yield name, getattr(wwdb_forms, name)

    def test_every_record_form_dates_today_and_refuses_the_future(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        for name, form_class in self.forms():
            with self.subTest(name):
                self.assertEqual(form_class().initial['date'], date.today())
                form = form_class({'date': tomorrow})
                form.is_valid()
                self.assertEqual(form.errors['date'], ['The date cannot be in the future.'])
                form = form_class({'date': ''})
                form.is_valid()
                self.assertTrue(form.has_error('date', 'required'))

    def test_every_record_form_offers_active_wires_labelled_with_their_winch(self):
        from .models import WireLocation
        WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, winch=self.winch)
        for name, form_class in self.forms():
            with self.subTest(name):
                field = form_class().fields[form_class.wire_field]
                self.assertEqual(list(field.queryset), [self.wire])
                self.assertEqual(field.label_from_instance(self.wire), '0043 - CTD Winch')

    def test_cutback_has_one_units_choice(self):
        from .forms import AddCutbackReterminationForm
        fields = AddCutbackReterminationForm().fields
        self.assertIn('tag_units', fields)
        self.assertNotIn('wetendtag_units', fields)

    def test_cruise_end_before_start_is_refused(self):
        response = self.client.post(reverse('cruiseadd'), {
            'number': 'EN700_Test', 'startdate': '2026-12-10', 'enddate': '2026-12-01'})
        self.assertContains(response, 'The end must be on or after the start.')

    def test_setup_lists_use_the_generic_page(self):
        from .models import Cruise, WireRopeData
        pages = [reverse('cruiseadd'), reverse('wireropedataadd'),
                 reverse('cruiseedit', args=[Cruise.objects.create(number='EN1').pk]),
                 reverse('wireropedataedit', args=[WireRopeData.objects.create(name='322 EM').pk])]
        for url in pages:
            with self.subTest(url):
                self.assertTemplateUsed(self.client.get(url), 'wwdb/edit_form.html')

    def test_unreachable_pages_are_gone(self):
        from django.urls import NoReverseMatch
        for name in ('operatoradd', 'operatoredit', 'operatoreditstatus', 'operatordetail',
                     'deploymentadd', 'deploymentedit', 'deploymenteditstatus', 'deploymentdetail',
                     'winchadd', 'wincheditstatus', 'wireeditfactorofsafety'):
            with self.subTest(name), self.assertRaises(NoReverseMatch):
                reverse(name, args=[1]) if 'add' not in name else reverse(name)


class ReadOnlyFieldTests(TestCase):
    """Values an edit form shows but doesn't change are disabled inputs."""

    def test_no_plain_text_values_in_forms(self):
        import pathlib
        templates = pathlib.Path(__file__).parent / 'templates'
        offenders = [str(p.relative_to(templates)) for p in templates.rglob('*.html')
                     if 'form-control-plaintext' in p.read_text(encoding='utf-8')]
        self.assertEqual(offenders, [])


class WireMoveMustChangeSomethingTests(TestCase):
    """A new move is refused unless it changes the winch, or the storage drum's state."""

    def setUp(self):
        from .models import Wire, WireLocation
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, winch=self.winch)

    def move(self, when='2026-12-05', winch=None, state='not_in_use'):
        url = reverse('wirelocationadd') + ('' if winch else '?action=store')
        return self.client.post(url, {'date': when, 'wireid': self.wire.pk, 'operator': op(),
                                      'winch': winch.pk if winch else '', 'state': state, 'notes': ''})

    def test_same_winch_is_refused(self):
        from .models import WireLocation
        self.assertContains(self.move(winch=self.winch), '0043 is already at CTD Winch on that date.')
        self.assertEqual(WireLocation.objects.count(), 1)

    def test_a_new_winch_or_drum_state_is_accepted(self):
        from .models import WireLocation
        self.assertEqual(self.move().status_code, 302)                                         # Off the winch.
        self.assertContains(self.move(when='2026-12-06'), 'already at Storage drum, aboard, not in use')
        self.assertEqual(self.move(when='2026-12-06', state='shore_side').status_code, 302)  # Ashore.
        self.assertEqual(WireLocation.objects.count(), 3)

    def test_first_move_is_always_accepted(self):
        from .models import Wire
        other = Wire.objects.create(nsfid='0044')
        response = self.client.post(reverse('wirelocationadd') + '?action=store', {
            'date': '2026-12-05', 'wireid': other.pk, 'operator': op(), 'state': 'not_in_use', 'notes': ''})
        self.assertEqual(response.status_code, 302)


class WireMoveHistoryTests(TestCase):
    """Tension member histories are added to at the end (equipment_history)."""

    def setUp(self):
        from .models import Wire, WireLocation
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.ctd = Winch.objects.create(name='CTD Winch')
        self.trawl = Winch.objects.create(name='Trawl Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        self.spare = Wire.objects.create(nsfid='0099')
        self.on = WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, winch=self.ctd)
        self.off = WireLocation.objects.create(date=date(2026, 12, 10), wireid=self.wire, state='shore_side')

    def test_a_move_before_the_latest_is_refused(self):
        from .models import WireLocation
        response = self.client.post(reverse('wirelocationadd') + '?action=store', {
            'date': '2026-12-05', 'wireid': self.wire.pk, 'operator': op(), 'state': 'not_in_use'})
        self.assertContains(response, '0043 has a move recorded on 2026-12-10, after this date. '
                                      'Record this move on or after 2026-12-10')
        # Another tension member onto the CTD winch before 0043 came off: refused for the winch
        response = self.client.post(reverse('wirelocationadd'), {
            'date': '2026-12-09', 'wireid': self.spare.pk, 'operator': op(), 'winch': self.ctd.pk})
        self.assertContains(response, 'has a move recorded on 2026-12-10, after this date.')
        self.assertEqual(WireLocation.objects.count(), 2)
        # The same day as the latest is fine
        response = self.client.post(reverse('wirelocationadd'), {
            'date': '2026-12-10', 'wireid': self.spare.pk, 'operator': op(), 'winch': self.ctd.pk})
        self.assertEqual(response.status_code, 302)

    def test_edits_change_only_the_date_operator_and_notes(self):
        url = reverse('wirelocationedit', args=[self.off.pk])
        form = self.client.get(url).context['form']
        self.assertEqual({n for n, f in form.fields.items() if not f.disabled}, {'date', 'operator', 'notes'})
        # A posted winch or state is ignored
        self.client.post(url, {'date': '2026-12-08', 'operator': op(), 'notes': 'Late entry',
                               'winch': self.trawl.pk, 'state': 'not_in_use', 'wireid': self.spare.pk})
        self.off.refresh_from_db()
        self.assertEqual((self.off.date, self.off.winch, self.off.state, self.off.wireid, self.off.notes),
                         (date(2026, 12, 8), None, 'shore_side', self.wire, 'Late entry'))
        # But not to before the move before it
        response = self.client.post(url, {'date': '2026-11-30', 'operator': op(), 'notes': ''})
        self.assertContains(response, "A move before this one is dated 2026-12-01: this one can&#x27;t be earlier.")

    def test_only_the_latest_move_can_be_undone(self):
        from .models import WireLocation
        response = self.client.post(reverse('wirelocationdelete', args=[self.on.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertIn('Only the latest move can be undone', response.json()['message'])
        # Only the latest transfer's page offers Undo; the earlier one's says why not
        self.assertNotContains(self.client.get(reverse('wirelocationdetail', args=[self.on.pk])), '/wirelocationdelete/')
        self.assertContains(self.client.get(reverse('wirelocationdetail', args=[self.off.pk])),
                            reverse('wirelocationdelete', args=[self.off.pk]))
        self.assertEqual(self.client.post(reverse('wirelocationdelete', args=[self.off.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse('wirelocationdelete', args=[self.on.pk])).status_code, 200)
        self.assertFalse(WireLocation.objects.exists())

    def test_taking_another_off_lists_both_moves_to_confirm(self):
        from .models import WireLocation
        data = {'date': '2026-12-11', 'wireid': self.spare.pk, 'operator': op(), 'winch': self.trawl.pk}
        WireLocation.objects.create(date=date(2026, 12, 11), wireid=self.wire, winch=self.trawl)
        response = self.client.post(reverse('wirelocationadd'), data)
        self.assertContains(response, 'Saving will record 2 moves:')
        self.assertContains(response, 'Take 0043 off Trawl Winch, onto a storage drum, aboard, not in use.')
        self.assertContains(response, 'Put 0099 on Trawl Winch.')
        token = response.context['form'].confirm_token
        self.assertEqual(WireLocation.objects.count(), 3)
        # A token for other moves doesn't count
        self.client.post(reverse('wirelocationadd'), {**data, 'confirm': 'wrong'})
        self.assertEqual(WireLocation.objects.count(), 3)
        self.client.post(reverse('wirelocationadd'), {**data, 'confirm': token})
        self.assertEqual(self.trawl.active_wire, self.spare)
        self.assertIsNone(self.wire.active_winch)


class EquipmentStateTests(TestCase):
    """In use, not in use, shore-side, out for service, retired (equipment_state). Held
    equipment takes its holder's state."""

    def setUp(self):
        from .models import LoadCell, LoadCellMove, Wire, WireLocation
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.op = op('Webb')
        self.winch = Winch.objects.create(name='Portable Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        self.sheave = Sheave.objects.create(name='Block', tread_diameter=24)
        self.cell = LoadCell.objects.create(name='Pin')
        WireLocation.objects.create(date=date(2026, 12, 1), wireid=self.wire, winch=self.winch)
        SheaveMove.objects.create(date=date(2026, 12, 1), sheave=self.sheave, winch=self.winch, position=1)
        LoadCellMove.objects.create(date=date(2026, 12, 1), load_cell=self.cell, sheave=self.sheave)

    def state(self, day='2026-12-05', **data):
        return self.client.post(f"{reverse('winchmove_add')}?winch={self.winch.pk}", {'date': day, **data})

    def test_a_winch_going_ashore_takes_what_it_holds(self):
        self.assertEqual(self.winch.state.code, 'in_use')  # no moves: in use
        self.assertEqual(self.state(state='shore_side').status_code, 302)
        for item in (self.winch, self.wire, self.sheave, self.cell):
            with self.subTest(str(item)):
                self.assertEqual(item.state.label, 'Shore-side')
        self.assertEqual(self.wire.state.holder, self.winch)
        self.assertEqual(self.cell.state.holder, self.sheave)
        self.assertEqual(self.wire.state_on(date(2026, 12, 4)).code, 'in_use')
        # Its current state isn't offered again
        self.assertTrue(self.state(day='2026-12-06', state='shore_side').context['form'].has_error('state'))
        page = self.client.get(reverse('winchdetail', args=[self.winch.pk])).content.decode()
        self.assertIn('State history', page)
        self.assertIn('badge-info">Shore-side', page)

    def test_out_for_service_records_who_sent_it_and_when_it_is_due(self):
        response = self.state(state='out_for_service')
        self.assertTrue(response.context['form'].has_error('sent_by'))
        response = self.state(state='out_for_service', sent_by=self.op, expected_return='2026-12-04')
        self.assertContains(response, 'expected back before the date it went')
        self.state(state='out_for_service', sent_by=self.op, expected_return='2026-12-07')
        state = self.winch.state
        self.assertEqual(state.details, 'sent by Webb, expected back 2026-12-07')
        self.assertTrue(state.overdue)  # past 2026-12-07
        page = self.client.get(reverse('record_checks')).content.decode()
        self.assertIn('out for service past the date expected back', page)
        self.assertIn('Portable Winch</a>: sent by Webb, expected back 2026-12-07', page)
        # Its expected return can still be changed; its state can't
        move = self.winch.state_moves.get()
        edit = self.client.get(reverse('winchmove_edit', args=[move.pk])).context['form']
        self.assertEqual({n for n, f in edit.fields.items() if not f.disabled},
                         {'date', 'notes', 'sent_by', 'expected_return'})

    def test_other_states_keep_no_service_details(self):
        self.state(state='not_in_use', sent_by=self.op, expected_return='2026-12-07')
        move = self.winch.state_moves.get()
        self.assertEqual((move.sent_by, move.expected_return), ('', None))

    def test_retiring_a_winch_needs_it_empty_and_then_nothing_moves_it(self):
        from .models import LoadCellMove, WireLocation
        response = self.state(state='retired')
        self.assertContains(response, 'Portable Winch has tension member 0043, sheave Block on it on that date. '
                                      'Take them off first.')
        WireLocation.objects.create(date=date(2026, 12, 2), wireid=self.wire, state='retired')
        SheaveMove.objects.create(date=date(2026, 12, 2), sheave=self.sheave, state='not_in_use')
        self.assertEqual(self.state(state='retired').status_code, 302)
        self.winch.refresh_from_db()
        self.assertFalse(self.winch.status)  # not offered in the forms
        self.assertContains(self.state(day='2026-12-06', state='in_use'), 'Portable Winch is retired on that date.')
        self.assertNotIn(self.winch, self.client.get(reverse('wirelocationadd')).context['form'].fields['winch'].queryset)
        # Undoing its retirement brings it back
        self.client.post(reverse('winchmove_delete', args=[self.winch.state_moves.get().pk]))
        self.winch.refresh_from_db()
        self.assertTrue(self.winch.status)

    def test_retiring_a_tension_member_takes_it_off_its_winch(self):
        response = self.client.post(f"{reverse('wirelocationadd')}?wire={self.wire.pk}&action=retire",
                                    {'date': '2026-12-05', 'operator': self.op})
        self.assertRedirects(response, reverse('wiredetail', args=[self.wire.pk]))
        self.wire.refresh_from_db()
        self.assertEqual((self.wire.state.code, self.wire.status, self.winch.active_wire), ('retired', False, None))
        self.assertEqual(self.wire.active_wire_location.place, 'Retired')
        page = self.client.get(reverse('wiredetail', args=[self.wire.pk])).content.decode()
        self.assertIn('open its latest transfer and undo it', page)
        response = self.client.post(f"{reverse('wirelocationadd')}?winch={self.winch.pk}",
                                    {'date': '2026-12-06', 'wireid': self.wire.pk, 'operator': self.op})
        self.assertTrue(response.context['form'].has_error('wireid'))  # not offered: retired

    def test_a_sheave_or_load_cell_off_its_holder_has_its_own_state(self):
        url = f"{reverse('loadcellmove_add')}?load_cell={self.cell.pk}&remove=1"
        response = self.client.post(url, {'date': '2026-12-05', 'state': 'out_for_service', 'sent_by': self.op,
                                          'expected_return': '2027-01-15'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.cell.state.details, 'sent by Webb, expected back 2027-01-15')
        self.assertFalse(self.cell.state.overdue)
        self.assertEqual(self.cell.place, 'Out for service')
        retire = f"{reverse('sheavemove_add')}?sheave={self.sheave.pk}&retire=1"
        self.assertEqual(self.client.post(retire, {'date': '2026-12-05'}).status_code, 302)
        self.sheave.refresh_from_db()
        self.assertEqual((self.sheave.place, self.sheave.status), ('Retired', False))
        self.assertEqual(self.winch.sheave_train(), [])

    def test_casts_on_a_winch_not_in_use_are_flagged(self):
        self.state(state='shore_side')
        Cast.objects.create(winch=self.winch, startdate=datetime(2026, 12, 6, 10))
        Cast.objects.create(winch=self.winch, startdate=datetime(2026, 12, 4, 10))  # in use then
        page = self.client.get(reverse('record_checks')).content.decode()
        self.assertIn("1 cast</strong> on a winch that wasn't in use", page)
        self.assertIn('Portable Winch, 2026-12-06 10:00</a> <span class="text-muted">(shore-side)', page)

class CutbackTagRuleTests(CutbackSetup, TestCase):
    """The cut end's new tag must shorten the wire, and a termination type
    is required."""

    def errors(self, response):
        return response.context['form'].errors if response.context else {}

    def test_wet_end_tag_must_be_between_the_ends(self):
        for bad in ('8100', '5', '10'):
            with self.subTest(bad):
                response = self.post(end='wet', wetendtag=bad)
                self.assertIn('wetendtag', self.errors(response))
        self.assertContains(self.post(end='wet', wetendtag='8100'),
                            'must be between 8000 m (the wet end tag before it) and 10 m (the dry end tag)')
        self.assertContains(self.post(end='wet', wetendtag='10'), 'That is the dry end tag (10 m)')
        self.assertEqual(self.C.objects.count(), 1)
        self.assertEqual(self.post(end='wet', wetendtag='8000').status_code, 302)  # Retermination, no cut.
        self.assertEqual(self.post(end='wet', wetendtag='7900', date='2026-12-02').status_code, 302)

    def test_dry_end_tag_must_be_between_the_ends(self):
        for bad in ('5', '8000', '9000'):
            with self.subTest(bad):
                self.assertIn('dryendtag', self.errors(self.post(end='dry', dryendtag=bad)))
        self.assertEqual(self.post(end='dry', dryendtag='60').status_code, 302)

    def test_feet_are_checked_after_converting(self):
        # 26,300 ft = 8016 m: past the wet end.
        self.assertContains(self.post(end='wet', wetendtag='26300', tag_units='ft'), 'In meters, this is 8016 m.')

    def test_compared_with_the_cutback_before_it(self):
        self.post(end='wet', wetendtag='7000', date='2026-12-10')
        # Dated before the 7000 cut: compared with the 8000 one.
        self.assertEqual(self.post(end='wet', wetendtag='7500', date='2026-12-05').status_code, 302)
        # Dated after: 7500 would lengthen the wire again.
        self.assertIn('wetendtag', self.errors(self.post(end='wet', wetendtag='7500', date='2026-12-11')))

    def test_editing_checks_against_the_one_before(self):
        self.post(end='wet', wetendtag='7900', date='2026-12-02')
        second = self.latest()
        url = reverse('cutbackreterminationedit', args=[second.pk])
        self.assertIn('wetendtag', self.errors(self.post(url, end='wet', wetendtag='8500', date='2026-12-02')))
        self.assertEqual(self.post(url, end='wet', wetendtag='7800', date='2026-12-02').status_code, 302)

    def test_termination_type_is_required(self):
        response = self.post(end='wet', wetendtag='7900', terminationtype='')
        self.assertIn('terminationtype', self.errors(response))
        self.assertEqual(self.C.objects.count(), 1)


class LubricationMeterMarkTests(TestCase):
    """A lubrication's meter marks must fit the tension member: between its
    dry and wet end tags on that date."""

    def setUp(self):
        from .models import CutbackRetermination
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='0043', dryendtag=10)
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 11, 1), wetendtag=8000, dryendtag=10)
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 12, 10), wetendtag=7000, dryendtag=10)
        self.grease = LubricationType.objects.create(name='Grease')

    def post(self, start, end, length='', when='2026-12-12'):
        return self.client.post(reverse('lubricationadd'), {
            'date': when, 'wire': self.wire.pk, 'operator': op(), 'lubricationtype': self.grease.pk, 'lubestartmetermark': start,
            'lubeendmetermark': end, 'lubelength': length, 'notes': ''})

    def errors(self, response):
        return response.context['form'].errors if response.context else {}

    def test_marks_are_required(self):
        errors = self.errors(self.post('', ''))
        self.assertIn('lubestartmetermark', errors)
        self.assertIn('lubeendmetermark', errors)

    def test_marks_must_be_on_the_wire(self):
        self.assertIn('lubestartmetermark', self.errors(self.post(0, 2000)))
        self.assertContains(self.post(500, 7500), 'Off the tension member: 0043 runs from 10 m (dry end) to 7000 m (wet end) on that date.')
        self.assertEqual(self.post(10, 7000).status_code, 302)  # The ends themselves are fine.
        self.assertEqual(Lubrication.objects.get().lubelength, 6990)

    def test_uses_the_tags_on_that_date(self):
        # Before the 7000 m cutback the wire reached 8000 m.
        self.assertEqual(self.post(500, 7500, when='2026-12-05').status_code, 302)

    def test_a_range_and_a_length_that_fits(self):
        self.assertIn('lubeendmetermark', self.errors(self.post(500, 500)))
        self.assertContains(self.post(500, 2500, length=4000), 'Longer than the meter marks span (2000 m).')
        self.assertEqual(self.post(2500, 500, length=1500).status_code, 302)  # Either direction; part lubed.

    def test_no_tags_known_means_no_range_check(self):
        bare = Wire.objects.create(nsfid='0099')
        response = self.client.post(reverse('lubricationadd'), {
            'date': '2026-12-12', 'wire': bare.pk, 'operator': op(), 'lubricationtype': self.grease.pk,
            'lubestartmetermark': 0, 'lubeendmetermark': 100,
            'lubelength': '', 'notes': ''})
        self.assertEqual(response.status_code, 302)

    def test_options_carry_tags_and_end_starts_at_the_wet_end(self):
        response = self.client.get(reverse('lubricationadd') + f'?wire={self.wire.pk}')
        self.assertEqual(response.context['form'].initial['lubeendmetermark'], 7000)
        self.assertRegex(response.content.decode(),
                         rf'<option value="{self.wire.pk}"[^>]*data-wet="7000" data-dry="10"')
        self.assertContains(response, 'lubrication-marks.js')


class LubricationTypeTests(TestCase):
    """Lubrication types under Setup, which lubrications choose from."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='0043')

    def post(self, kind):
        return self.client.post(reverse('lubricationadd'), {
            'date': '2026-12-12', 'wire': self.wire.pk, 'operator': op(), 'lubricationtype': kind,
            'lubestartmetermark': 0, 'lubeendmetermark': 100, 'lubelength': '', 'notes': ''})

    def test_add_list_edit_and_use(self):
        self.client.post(reverse('lubricationtypeadd'), {'name': 'Corrosion inhibitor'})
        kind = LubricationType.objects.get(name='Corrosion inhibitor')
        listing = self.client.get(reverse('lubricationtypelist'))
        self.assertContains(listing, 'Corrosion inhibitor')
        self.assertContains(listing, 'Add lubrication type')
        self.assertContains(listing, reverse('lubricationtypeedit', args=[kind.pk]))
        self.client.post(reverse('lubricationtypeedit', args=[kind.pk]), {'name': 'Inhibitor'})
        self.assertEqual(self.post(kind.pk).status_code, 302)
        self.assertEqual(Lubrication.objects.get().lubricationtype, kind)
        self.assertContains(self.client.get(reverse('wiredetail', args=[self.wire.pk])), 'Inhibitor')

    def test_required_and_offered_in_the_form(self):
        LubricationType.objects.create(name='Grease')
        self.assertIn('lubricationtype', self.post('').context['form'].errors)
        form = self.client.get(reverse('lubricationadd'))
        self.assertContains(form, 'Select a lubrication type')
        self.assertContains(form, '>Grease</option>', html=False)

    def test_in_the_setup_menu(self):
        self.assertContains(self.client.get(reverse('terminationtypelist')), 'Lubrication types')

    def test_termination_types_share_the_page(self):
        self.assertContains(self.client.get(reverse('terminationtypelist')), 'Add termination type')

    def test_one_in_use_cannot_be_deleted(self):
        kind = LubricationType.objects.create(name='Grease')
        self.post(kind.pk)
        response = self.client.post(reverse('lubricationtypedelete', args=[kind.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(LubricationType.objects.exists())


class LubricationDueTests(TestCase):
    """The tension member page warns when lubrication is due: at least
    every 12 months (UNOLS Wire Pool policy)."""

    def setUp(self):
        from datetime import timedelta
        self.days = timedelta
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='0043', dateacquired=date(2020, 1, 1))
        self.page = reverse('wiredetail', args=[self.wire.pk])

    def lube(self, when):
        Lubrication.objects.create(wire=self.wire, date=when)

    def test_overdue(self):
        self.lube(date.today() - self.days(400))
        response = self.client.get(self.page)
        self.assertContains(response, 'Lubrication overdue')
        self.assertContains(response, 'alert-danger')
        self.assertContains(response, 'months after it was last lubricated')

    def test_never_lubricated_counts_from_acquired(self):
        response = self.client.get(self.page)
        self.assertContains(response, 'Lubrication overdue')
        self.assertContains(response, 'due 2021-01-01')
        self.assertContains(response, 'after it was acquired')

    def test_due_soon(self):
        from .models import add_months
        self.lube(add_months(date.today(), -12) + self.days(10))
        response = self.client.get(self.page)
        self.assertContains(response, 'Lubrication due soon')
        self.assertContains(response, 'in 10 days')

    def test_recent_lubrication_shows_only_the_next_date(self):
        from .models import add_months
        self.lube(date.today() - self.days(30))
        response = self.client.get(self.page)
        self.assertNotContains(response, 'role="alert"')
        self.assertContains(response, 'Next due ' + add_months(date.today() - self.days(30), 12).isoformat())

    def test_retired_wires_and_unknown_dates_get_no_warning(self):
        Wire.objects.filter(pk=self.wire.pk).update(status=False)
        self.assertNotContains(self.client.get(self.page), 'Lubrication overdue')
        bare = Wire.objects.create(nsfid='0099')
        self.assertNotContains(self.client.get(reverse('wiredetail', args=[bare.pk])), 'Lubrication overdue')

    def test_add_months(self):
        from .models import add_months
        self.assertEqual(add_months(date(2024, 2, 29), 12), date(2025, 2, 28))
        self.assertEqual(add_months(date(2026, 12, 12), 12), date(2027, 12, 12))
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))


class SeededLubricationTypeTests(TestCase):
    """Migration 0027 gives a new install its starting lubrication types."""

    def test_new_installs_start_with_the_wire_pool_products(self):
        self.assertEqual(
            sorted(LubricationType.objects.values_list('name', flat=True)),
            ['Grignard OLL-D-2', 'Grignard PreLube 19', 'Grignard PreLube 6', 'Grignard StranCore'])


class LubricationIntervalTests(TestCase):
    """Each tension member has its own lubrication interval (default 12)."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='0043', dateacquired=date(2020, 1, 1))
        self.page = reverse('wiredetail', args=[self.wire.pk])

    def test_defaults_to_twelve_and_shows_on_the_page(self):
        self.assertEqual(self.wire.lubrication_interval_months, 12)
        self.assertContains(self.client.get(self.page), 'Every 12 months')

    def test_shorter_interval_moves_the_due_date(self):
        from datetime import timedelta
        from .models import add_months
        lubed = date.today() - timedelta(days=100)
        Lubrication.objects.create(wire=self.wire, date=lubed)
        self.assertNotContains(self.client.get(self.page), 'Lubrication overdue')
        Wire.objects.filter(pk=self.wire.pk).update(lubrication_interval_months=3)
        response = self.client.get(self.page)
        self.assertContains(response, 'Lubrication overdue')
        self.assertContains(response, '3 months after it was last lubricated')
        self.assertContains(response, 'Next due ' + add_months(lubed, 3).isoformat())

    def test_in_both_forms_and_limited_to_the_wire_pool_maximum(self):
        from .forms import WireAddForm, WireEditForm
        self.assertIn('lubrication_interval_months', WireAddForm().fields)
        self.assertIn('lubrication_interval_months', WireEditForm(instance=self.wire).fields)
        self.assertContains(self.client.get(reverse('wireedit', args=[self.wire.pk])), 'Lubrication interval (months)')
        self.assertRegex(self.client.get(reverse('wireadd')).content.decode(),
                         r'name="lubrication_interval_months"[^>]*min="1" max="12"')
        for bad in (0, 13):
            form = WireEditForm({'lubrication_interval_months': bad}, instance=self.wire)
            form.is_valid()
            self.assertIn('lubrication_interval_months', form.errors)


class WireListLubricationDueTests(TestCase):
    """The tension member list shows when each is next due for lubrication."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))

    def test_due_dates_and_badges(self):
        from datetime import timedelta
        from .models import add_months
        overdue = Wire.objects.create(nsfid='OLD', dateacquired=date(2020, 1, 1))
        soon = Wire.objects.create(nsfid='SOON')
        Lubrication.objects.create(wire=soon, date=add_months(date.today(), -12) + timedelta(days=5))
        fine = Wire.objects.create(nsfid='FINE')
        Lubrication.objects.create(wire=fine, date=date.today())
        Wire.objects.create(nsfid='GONE', status=False, dateacquired=date(2020, 1, 1))
        html = self.client.get(reverse('wirelist') + '?retired=1').content.decode()
        # The Maintenance column flags what is overdue or due within 3 months
        self.assertIn('<th>Maintenance</th>', html)
        self.assertEqual(html.count('>Lubrication overdue</span>'), 1)  # OLD, not the retired one
        soon_due = add_months(Lubrication.objects.get(wire=soon).date, 12)
        self.assertIn(f'>Lubrication due {soon_due:%b} {soon_due.day}</span>', html)
        self.assertEqual(html.count('>Lubrication due '), 1)  # FINE is due a year away


class OneErrorStyleTests(TestCase):
    """Every form reports errors the Bootstrap way, through the shared
    includes: a red border on the field and its messages under it."""

    def test_templates_use_the_shared_includes(self):
        import pathlib, re
        templates = pathlib.Path(__file__).parent / 'templates'
        own = {'field.html', 'field_errors.html', 'form_errors.html'}
        offenders = []
        for path in templates.rglob('*.html'):
            if path.parent.name == 'includes' and path.name in own:
                continue
            text = path.read_text(encoding='utf-8')
            if re.search(r'\.errors \}\}|\.errors %\}|non_field_errors \}\}|bootstrap_form|label_tag', text):
                offenders.append(str(path.relative_to(templates)))
        self.assertEqual(offenders, [])

    def test_an_invalid_field_is_marked_and_explained(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        wire = Wire.objects.create(nsfid='0043')
        response = self.client.post(reverse('lubricationadd'), {
            'date': '2026-12-12', 'wire': wire.pk, 'operator': op(), 'lubricationtype': '', 'lubestartmetermark': 0,
            'lubeendmetermark': 100, 'lubelength': '', 'notes': ''})
        html = response.content.decode()
        self.assertRegex(html, r'<select name="lubricationtype" class="form-control is-invalid"')
        self.assertIn('<div id="id_lubricationtype_error"><div class="invalid-feedback d-block">This field is required.</div></div>', html)

    def test_the_generic_setup_form_matches(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        html = self.client.post(reverse('lubricationtypeadd'), {'name': ''}).content.decode()
        self.assertRegex(html, r'name="name"[^>]*class="form-control is-invalid"|class="form-control is-invalid"[^>]*name="name"')
        self.assertIn('invalid-feedback d-block', html)


class SingleLineTextTests(TestCase):
    """Names, numbers and the like are one-line boxes; only notes are textareas."""

    def test_only_notes_are_textareas(self):
        import inspect
        from django import forms as django_forms
        from . import forms
        found = {}
        for name, cls in inspect.getmembers(forms, inspect.isclass):
            if issubclass(cls, django_forms.ModelForm) and cls.__module__ == forms.__name__:
                self.assertTrue(issubclass(cls, forms.ModelForm), f'{name} should use the shared ModelForm')
                try:
                    form = cls()
                except Exception:
                    continue
                textareas = [f for f, field in form.fields.items()
                             if isinstance(field.widget, django_forms.Textarea) and f != 'notes']
                if textareas:
                    found[name] = textareas
        self.assertEqual(found, {})

    def test_winch_form_draws_inputs(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        html = self.client.get(reverse('winchtableadd')).content.decode()
        for name in ('name', 'manufacturer', 'model', 'serial_number'):
            self.assertRegex(html, rf'<input type="text" name="{name}"')
        self.assertNotIn('<textarea', html)

    def test_choice_fields_keep_their_dropdown(self):
        from .forms import WireRopeDataForm
        from django import forms as django_forms
        self.assertIsInstance(WireRopeDataForm().fields['cabletype'].widget, django_forms.Select)

    def test_setup_page_boxes_show_their_label(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        html = self.client.get(reverse('winchtableadd')).content.decode()
        self.assertRegex(html, r'<input type="text" name="serial_number"[^>]*placeholder="Serial number"')

    def test_browser_checks_are_shown_like_the_servers(self):
        # static/js/inline-validation.js, on every page.
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.assertContains(self.client.get(reverse('cutbackreterminationadd')), 'js/inline-validation.js')


class RequiredMarkTests(TestCase):
    """Required fields' labels carry a red asterisk; optional ones don't."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))

    def label(self, html, name):
        import re
        match = re.search(rf'<label for="id_{name}">(.*?)</label>', html, re.S)
        return match.group(1) if match else None

    def test_cutback_form(self):
        html = self.client.get(reverse('cutbackreterminationadd')).content.decode()
        for name in ('date', 'wire', 'terminationtype', 'wetendtag', 'dryendtag'):
            self.assertIn('text-danger', self.label(html, name), name)
        self.assertNotIn('text-danger', self.label(html, 'notes'))

    def test_setup_page(self):
        html = self.client.get(reverse('winchtableadd')).content.decode()
        self.assertIn('text-danger', self.label(html, 'name'))
        self.assertNotIn('text-danger', self.label(html, 'manufacturer'))

    def test_records_need_a_tension_member(self):
        from . import forms
        for cls in forms.TensionMemberRecordForm.__subclasses__():
            self.assertTrue(cls().fields[cls.wire_field].required, cls.__name__)


class TensionMemberLabelTests(TestCase):
    """Every form calls the tension member field "Tension member"."""

    def test_one_label_everywhere(self):
        import inspect
        from django import forms as django_forms
        from . import forms
        labels = {}
        for name, cls in inspect.getmembers(forms, inspect.isclass):
            if issubclass(cls, django_forms.BaseForm) and cls.__module__ == forms.__name__:
                try:
                    form = cls()
                except Exception:
                    continue
                for field_name, field in form.fields.items():
                    if isinstance(field, django_forms.ModelChoiceField) and field.queryset.model is Wire:
                        labels[f'{name}.{field_name}'] = form[field_name].label
        self.assertTrue(labels)
        self.assertEqual({k: v for k, v in labels.items() if v != 'Tension member'}, {})


class TensionMemberHeadingTests(TestCase):
    """Lists and reports head the tension member column "Tension member"."""

    def test_no_wire_headings(self):
        import pathlib, re
        templates = pathlib.Path(__file__).parent / 'templates'
        offenders = [str(p.relative_to(templates)) for p in templates.rglob('*.html')
                     if re.search(r'<t[hd][^>]*>\s*Wire\s*</t[hd]>|>Wire:', p.read_text(encoding='utf-8'))]
        self.assertEqual(offenders, [])


class HistoryDatesOpenTheRecordPageTests(TestCase):
    """On the tension member page, a cutback, break test or lubrication date
    opens that record's page, which has Edit and Delete at the top."""

    def test_dates_open_the_record_page(self):
        from .models import CutbackRetermination
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        wire = Wire.objects.create(nsfid='0043')
        cut = CutbackRetermination.objects.create(wire=wire, date=date(2026, 12, 1), wetendtag=8000)
        test = Breaktest.objects.create(wire=wire, date=date(2026, 12, 2), testedbreakingload=20000)
        lube = Lubrication.objects.create(wire=wire, date=date(2026, 12, 3))
        html = self.client.get(reverse('wiredetail', args=[wire.pk])).content.decode()
        for kind, pk in (('cutbackretermination', cut.pk), ('breaktest', test.pk), ('lubrication', lube.pk)):
            self.assertIn(f'<a href="{reverse(kind + "detail", args=[pk])}">', html)
            page = self.client.get(reverse(kind + 'detail', args=[pk]))
            self.assertContains(page, f'data-form-url="{reverse(kind + "edit", args=[pk])}"')
            self.assertContains(page, f'data-url="{reverse(kind + "delete", args=[pk])}"')


class TensionMemberPageLayoutTests(TestCase):
    """The history tables each have a row; Move is on the Moves table."""

    def test_layout(self):
        import re
        from .models import CutbackRetermination
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        wire = Wire.objects.create(nsfid='0043')
        CutbackRetermination.objects.create(wire=wire, date=date(2026, 12, 1), wetendtag=8000)
        html = self.client.get(reverse('wiredetail', args=[wire.pk])).content.decode()
        # One Change state button at the top (the State chosen decides the move), none in Moves
        top = html[:html.index('>Details</h2>')]
        self.assertIn('data-title="Change the state of 0043"', top)
        self.assertIn(f'?wire={wire.pk}&amp;action=change', top)
        moves = html[html.index('>Transfers</h2>'):html.index('Cutbacks and reterminations</h2>')]
        self.assertNotIn('<button', moves)
        cutbacks = html[html.index('Cutbacks and reterminations</h2>'):html.index('>Break tests</h2>')]
        self.assertEqual(re.findall(r'<th scope="col">([^<]+)</th>', cutbacks),
                         ['Date', 'Operator', 'Cut end', 'Length after', 'Termination', 'Notes'])
        self.assertNotIn('col-lg-6', html[html.index('>Recent casts</h2>'):])

    def test_move_dates_open_the_edit_dialog(self):
        from .models import WireLocation
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        wire = Wire.objects.create(nsfid='0043')
        move = WireLocation.objects.create(wireid=wire, date=date(2026, 12, 1))
        html = self.client.get(reverse('wiredetail', args=[wire.pk])).content.decode()
        self.assertIn(f'<a href="{reverse("wirelocationdetail", args=[move.pk])}">', html)


class MaintenanceOperatorTests(TestCase):
    """Every maintenance record has an operator, chosen from the active
    ones and kept by name."""

    def setUp(self):
        from .models import WinchOperator
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.wire = Wire.objects.create(nsfid='0043')
        self.ana = WinchOperator.objects.create(name='Ana', status=True)
        WinchOperator.objects.create(name='Retired Rex', status=False)

    def test_every_record_form_offers_only_active_operators(self):
        from . import forms
        for cls in forms.TensionMemberRecordForm.__subclasses__():
            field = cls().fields['operator']
            self.assertTrue(field.required, cls.__name__)
            self.assertEqual([c for c, _ in field.choices], ['', 'Ana'], cls.__name__)

    def test_the_name_stays_when_the_operator_goes(self):
        from .models import WinchOperator
        response = self.client.post(reverse('lubricationadd'), {
            'date': '2026-12-12', 'wire': self.wire.pk, 'operator': 'Ana',
            'lubricationtype': LubricationType.objects.first().pk,
            'lubestartmetermark': 0, 'lubeendmetermark': 100, 'lubelength': '', 'notes': ''})
        self.assertEqual(response.status_code, 302)
        lube = Lubrication.objects.get()
        self.assertEqual(lube.operator, 'Ana')
        WinchOperator.objects.filter(pk=self.ana.pk).update(status=False)
        self.ana.delete()
        lube.refresh_from_db()
        self.assertEqual(lube.operator, 'Ana')
        self.assertContains(self.client.get(reverse('wiredetail', args=[self.wire.pk])), '<td>Ana</td>', html=False)
        # Editing it still offers its operator, marked as no longer active.
        html = self.client.get(reverse('lubricationedit', args=[lube.pk])).content.decode()
        self.assertIn('<option value="Ana" selected>Ana (no longer active)</option>', html)

    def test_an_inactive_operator_cannot_be_chosen_for_a_new_record(self):
        response = self.client.post(reverse('lubricationadd'), {
            'date': '2026-12-12', 'wire': self.wire.pk, 'operator': 'Retired Rex',
            'lubricationtype': LubricationType.objects.first().pk,
            'lubestartmetermark': 0, 'lubeendmetermark': 100, 'lubelength': '', 'notes': ''})
        self.assertIn('operator', response.context['form'].errors)


class WinchListeningTests(TestCase):
    """views.winch_listening: a winch's live logging state."""

    def status(self, listening=True, fresh=True, error=None, enabled=True):
        from .models import UDPStream
        from .views import stream_status
        winch = Winch.objects.create(name='W')
        stream = UDPStream.objects.create(winch=winch, port=5000, enabled=enabled)
        updated = timezone.now() - timedelta(seconds=5 if fresh else 120)
        logger = {'updated_at': updated.isoformat(), 'error': error,
                  'streams': [{'winch_id': winch.pk, 'port': 5000, 'listening': listening}]}
        return [stream_status(stream, logger)], logger

    def test_states(self):
        from .views import winch_listening
        self.assertEqual(winch_listening(*self.status()), 'listening')
        self.assertEqual(winch_listening(*self.status(listening=False)), 'not listening')
        self.assertEqual(winch_listening(*self.status(fresh=False)), 'not listening')  # Logger stopped.
        self.assertEqual(winch_listening(*self.status(enabled=False)), 'off')
        self.assertEqual(winch_listening(*self.status(error='missing')), 'unknown')
        self.assertEqual(winch_listening([], {}), 'none')


class GrafanaLiveTests(TestCase):
    """The logger's Grafana Live writer: line protocol, settings and posting."""

    def test_line_protocol(self):
        from .grafana_live import format_line
        line = format_line('CTD_Winch', {'payout': 150, 'speed': -20.5, 'tension': None},
                           1765461600.25, tags={'winch_id': 1})
        # Integers go out as floats, None is left out, time is in nanoseconds.
        self.assertEqual(line, 'CTD_Winch,winch_id=1 payout=150.0,speed=-20.5 1765461600250000000')
        self.assertEqual(format_line('a b', {'k,1': 'say "hi"'}, 0),
                         'a\\ b k\\,1="say \\"hi\\"" 0')
        self.assertIsNone(format_line('x', {'tension': None}, 0))

    def test_channel_names(self):
        from .grafana_live import channel_part
        self.assertEqual(channel_part('CTD Winch #2'), 'CTD_Winch_2')
        self.assertEqual(channel_part('Trawl/Hydro'), 'Trawl_Hydro')
        self.assertEqual(channel_part(''), 'unknown')

    def test_settings_from_environment(self):
        import os
        import tempfile
        from .grafana_live import GrafanaLiveWriter
        self.assertIsNone(GrafanaLiveWriter.from_environment({}))
        # A URL without a token turns it off rather than failing every post.
        self.assertIsNone(GrafanaLiveWriter.from_environment({'GRAFANA_LIVE_URL': 'grafana:3000'}))

        with tempfile.NamedTemporaryFile('w', delete=False) as file:
            file.write('from-file\n')
        self.addCleanup(os.unlink, file.name)
        writer = GrafanaLiveWriter.from_environment({
            'GRAFANA_LIVE_URL': 'grafana:3000/', 'GRAFANA_LIVE_STREAM': 'ship one',
            'GRAFANA_TOKEN_FILE': file.name, 'GRAFANA_API_TOKEN': 'from-env'})
        self.addCleanup(writer.stop)
        self.assertEqual(writer.token, 'from-file')  # The file wins over the variable.
        self.assertEqual(writer.push_url, 'http://grafana:3000/api/live/push/ship_one')
        self.assertEqual(writer.channel('CTD Winch'), 'stream/ship_one/CTD_Winch')

    def test_posts_batches_and_counts_failures(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from .grafana_live import GrafanaLiveWriter

        received = []

        class Grafana(BaseHTTPRequestHandler):
            status = 204

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length'])).decode()
                received.append((self.path, self.headers['Authorization'], body))
                self.send_response(Grafana.status)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Grafana)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        writer = GrafanaLiveWriter(f'127.0.0.1:{server.server_port}', 'secret',
                                   stream='wirelog', send_interval=0.05)
        writer.write_reading(1, 'CTD Winch', 150.0, 20.0, 1800.0, timestamp=1)
        writer.write_reading(1, 'CTD Winch', 151.0, 20.0, 1810.0, timestamp=2)
        writer.stop()

        lines = '\n'.join(body for _, _, body in received).split('\n')
        self.assertEqual(lines, [
            'CTD_Winch,winch_id=1 payout=150.0,speed=20.0,tension=1800.0 1000000000',
            'CTD_Winch,winch_id=1 payout=151.0,speed=20.0,tension=1810.0 2000000000',
        ])
        self.assertEqual({path for path, _, _ in received}, {'/api/live/push/wirelog'})
        self.assertEqual({auth for _, auth, _ in received}, {'Bearer secret'})
        self.assertEqual(writer.get_stats()['sent'], 2)

        # A refused post is counted and its readings dropped, not retried.
        Grafana.status = 401
        writer = GrafanaLiveWriter(f'127.0.0.1:{server.server_port}', 'bad',
                                   send_interval=0.05)
        writer.write_reading(1, 'CTD Winch', 150.0, 20.0, 1800.0)
        writer.stop()
        stats = writer.get_stats()
        self.assertEqual((stats['sent'], stats['dropped'], stats['errors']), (0, 1, 1))
        self.assertIn('401', stats['last_error'])

    def test_full_queue_drops_new_readings(self):
        from .grafana_live import GrafanaLiveWriter
        writer = GrafanaLiveWriter('127.0.0.1:9', 'token', queue_size=1, send_interval=60)
        writer.write_reading(1, 'w', 1.0, 1.0, 1.0)
        writer.write_reading(1, 'w', 2.0, 2.0, 2.0)
        self.assertEqual(writer.get_stats()['dropped'], 1)
        writer.queue.get_nowait()  # Nothing left to send on stop.
        writer.stop()


class CastEndTagTests(TestCase):
    """End of cast stores the end tags in force when the cast started (#5)."""

    def setUp(self):
        from .models import CutbackRetermination
        self.wire = Wire.objects.create(nsfid='NSF-1', dryendtag=60)
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 11, 1),
                                            wetendtag=8000, dryendtag=10)
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 12, 5), end='dry',
                                            wetendtag=8000, dryendtag=60)
        self.winch = Winch.objects.create(name='Winch 1')

    def cast(self, start):
        return Cast.objects.create(wire=self.wire, winch=self.winch, startdate=start,
                                   enddate=start + timedelta(hours=1))

    def readings(self):
        import pandas as pd
        return pd.DataFrame({'date_time': [datetime(2026, 12, 1, 10, 30)] * 2,
                             'payout': [1000.0, 1500.0], 'speed': [0.0, 0.0],
                             'tension': [2000.0, 2500.0]})

    def test_tags_are_stored_when_the_logged_data_is_read(self):
        cast = self.cast(datetime(2026, 12, 1, 10, 0))
        with patch('wwdb.models.mysql.connector.connect'), \
                patch('wwdb.models.pd.read_sql_query', return_value=self.readings()):
            cast.endcastcal()
        self.assertEqual((cast.wetendtag, cast.dryendtag), (8000, 10))
        self.assertEqual((cast.maxtension, cast.metermaxtension), (2500, 6500))

    def test_tags_are_stored_when_the_winch_database_is_down(self):
        cast = self.cast(datetime(2026, 12, 1, 10, 0))
        with patch('wwdb.models.mysql.connector.connect', side_effect=OSError('down')):
            cast.endcastcal()
        self.assertEqual((cast.wetendtag, cast.dryendtag), (8000, 10))

    def test_a_cast_after_a_dry_end_cutback_gets_the_new_tag(self):
        cast = self.cast(datetime(2026, 12, 6, 10, 0))
        with patch('wwdb.models.mysql.connector.connect', side_effect=OSError('down')):
            cast.endcastcal()
        self.assertEqual((cast.wetendtag, cast.dryendtag), (8000, 60))

    def test_migration_fills_in_casts_without_tags(self):
        from importlib import import_module
        from django.apps import apps as current_apps
        migration = import_module('wwdb.migrations.0032_backfill_cast_end_tags')
        early = self.cast(datetime(2026, 12, 1, 10, 0))
        late = self.cast(datetime(2026, 12, 6, 10, 0))
        kept = Cast.objects.create(wire=self.wire, startdate=datetime(2026, 12, 1), wetendtag=1, dryendtag=2)
        no_wire = Cast.objects.create(startdate=datetime(2026, 12, 1))
        migration.backfill(current_apps, None)
        for cast, tags in ((early, (8000, 10)), (late, (8000, 60)), (kept, (1, 2)), (no_wire, (None, None))):
            cast.refresh_from_db()
            self.assertEqual((cast.wetendtag, cast.dryendtag), tags)


class PlotsPageTests(TestCase):
    """View Plot shows the cast (#6), and the plots page says what went wrong (#7)."""

    def setUp(self):
        self.client.force_login(User.objects.create_user('user', password='x'))
        self.winch = Winch.objects.create(name='Winch 1')

    def plot(self, query, data=()):
        with patch('wwdb.views.get_chart_data', return_value=list(data)) as fetch:
            response = self.client.get(reverse('charts') + query)
        args = fetch.call_args.args if fetch.called else None
        return response, args

    def test_view_plot_shows_the_cast(self):
        cast = Cast.objects.create(winch=self.winch, startdate=datetime(2026, 12, 1, 10, 0, 5),
                                   enddate=datetime(2026, 12, 1, 11, 30))
        # The link is on the cast's page (#17).
        with patch('wwdb.views.get_chart_data', return_value=[]):
            html = self.client.get(reverse('castdetail', args=[cast.pk])).content.decode()
        link = re.search(r'href="(/reports/charts/\?[^"]+)"', html).group(1).replace('&amp;', '&')
        with patch('wwdb.views.get_chart_data', return_value=[]) as fetch:
            response = self.client.get(link)
        self.assertEqual(fetch.call_args.args, (cast.startdate, cast.enddate, self.winch.pk))
        self.assertNotContains(response, 'alert-warning')

    def test_open_cast_plots_up_to_now(self):
        Cast.objects.create(winch=self.winch, startdate=datetime.now() - timedelta(hours=1))
        html = self.client.get(reverse('castreport')).content.decode()
        self.assertNotIn('end_date=None', html)
        start = (datetime.now() - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S')
        _, (begin, end, _) = self.plot(f'?start_date={start}&end_date=&winch={self.winch.pk}')
        self.assertLess(abs((end - datetime.now()).total_seconds()), 60)

    def test_dates_and_times_the_page_accepts(self):
        q = f'&winch={self.winch.pk}'
        _, args = self.plot('?start_date=2026-12-01&end_date=2026-12-02' + q)
        self.assertEqual(args[:2], (datetime(2026, 12, 1), datetime(2026, 12, 3)))  # The whole end day.
        _, args = self.plot('?start_date=2026-12-01T10:00&end_date=2026-12-01T11:00' + q)  # No seconds.
        self.assertEqual(args[:2], (datetime(2026, 12, 1, 10), datetime(2026, 12, 1, 11)))

    def test_unreadable_dates_are_explained(self):
        response, args = self.plot(f'?start_date=yesterday&end_date=today&winch={self.winch.pk}')
        self.assertContains(response, "Couldn&#x27;t read the dates asked for")
        self.assertIsNotNone(args)  # The last 24 hours still show.

    def test_long_ranges_are_cut_and_still_shown(self):
        response, args = self.plot(f'?start_date=2026-11-01&end_date=2026-12-01&winch={self.winch.pk}')
        self.assertContains(response, 'This shows the first 14 days.')
        self.assertEqual(args[:2], (datetime(2026, 11, 1), datetime(2026, 11, 15)))

    def test_winch_database_down_is_explained(self):
        with patch('wwdb.views.get_chart_data', return_value=None):
            response = self.client.get(reverse('charts'))
        self.assertContains(response, "Can't reach the winch database")


class LastDayTests(TestCase):
    """Casts on the last day of a range are included (#8)."""

    def setUp(self):
        self.client.force_login(User.objects.create_user('user', password='x'))
        self.ends_on_last_day = Cast.objects.create(startdate=datetime(2026, 12, 2, 13, 0),
                                                    enddate=datetime(2026, 12, 2, 15, 0), notes='last day')
        self.open = Cast.objects.create(startdate=datetime(2026, 12, 2, 16, 0), notes='open')
        self.after = Cast.objects.create(startdate=datetime(2026, 12, 3, 1, 0),
                                         enddate=datetime(2026, 12, 3, 2, 0), notes='after')

    def test_casts_filter_includes_the_whole_end_day(self):
        response = self.client.get(reverse('castreport'), {'startdate': '2026-12-01', 'enddate': '2026-12-02'})
        self.assertEqual(set(response.context['casts']), {self.ends_on_last_day, self.open})

    def test_cruise_report_includes_the_last_day(self):
        from .reports import cruise_report
        cruise = Cruise.objects.create(number='RR2612', startdate=date(2026, 12, 1), enddate=date(2026, 12, 2))
        self.assertEqual(set(cruise_report(cruise).casts), {self.ends_on_last_day, self.open})
        # These casts have no winch (#11): the report lists them under "No winch".
        response = self.client.get(reverse('cruisereport', args=[cruise.pk]))
        self.assertContains(response, 'No winch')


class CastTensionMemberTests(TestCase):
    """A cast is credited to the tension member on its winch when it started (#10)."""

    def setUp(self):
        from .models import CutbackRetermination, WinchOperator
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.operator = WinchOperator.objects.create(name='A. Operator')
        self.deployment = DeploymentType.objects.create(name='CTD')
        self.winch = Winch.objects.create(name='Winch 1')
        self.old = Wire.objects.create(nsfid='OLD', dryendtag=0)
        self.new = Wire.objects.create(nsfid='NEW', dryendtag=0)
        CutbackRetermination.objects.create(wire=self.old, date=date(2026, 10, 1), wetendtag=9000, dryendtag=0)
        CutbackRetermination.objects.create(wire=self.old, date=date(2026, 11, 5), wetendtag=8500, dryendtag=0)
        CutbackRetermination.objects.create(wire=self.new, date=date(2026, 10, 1), wetendtag=6000, dryendtag=0)
        # OLD on the winch from Nov 1; NEW replaces it on Nov 15, OLD goes to storage.
        WireLocation.objects.create(wireid=self.old, winch=self.winch, date=date(2026, 11, 1))
        WireLocation.objects.create(wireid=self.old, winch=None, date=date(2026, 11, 15))
        WireLocation.objects.create(wireid=self.new, winch=self.winch, date=date(2026, 11, 15))

    def test_wire_on_a_date(self):
        self.assertIsNone(self.winch.wire_on(date(2026, 10, 31)))
        self.assertEqual(self.winch.wire_on(date(2026, 11, 10)), self.old)
        self.assertEqual(self.winch.wire_on(date(2026, 11, 15)), self.new)
        self.assertEqual(self.winch.wire_on(date(2026, 12, 1)), self.new)
        self.assertEqual(self.winch.active_wire, self.new)

    def add_past_cast(self, day):
        with patch('wwdb.models.mysql.connector.connect', side_effect=OSError('down')):
            self.client.post(reverse('caststartend'), {
                'startdate': f'2026-11-{day:02d} 10:00:00', 'enddate': f'2026-11-{day:02d} 11:00:00',
                'startoperator': self.operator.pk, 'endoperator': self.operator.pk,
                'deploymenttype': self.deployment.pk, 'winch': self.winch.pk})
        return Cast.objects.order_by('-id').first()

    def test_past_cast_entered_after_a_move_goes_to_the_old_tension_member(self):
        cast = self.add_past_cast(10)
        self.assertEqual(cast.wire, self.old)
        # Its length then: after the Nov 5 cutback, not today's.
        self.assertEqual((cast.wetendtag, cast.wirelength), (8500, 8500))
        early = self.add_past_cast(3)
        self.assertEqual((early.wire, early.wirelength), (self.old, 9000))

    def test_cast_after_the_move_goes_to_the_new_tension_member(self):
        cast = self.add_past_cast(20)
        self.assertEqual((cast.wire, cast.wirelength), (self.new, 6000))

    def test_unols_report_counts_only_the_casts_chosen(self):
        # Built on the server from the page's filters (#16), not from the table's text.
        self.add_past_cast(3)
        self.add_past_cast(4)
        self.add_past_cast(20)
        report = self.client.get(reverse('unols_report_file'), {'enddate': '2026-11-04'}).content.decode()
        self.assertIn('#Number of casts: 2\n', report)
        self.assertIn('#Dates: 2026-11-03 through 2026-11-04\n', report)
        self.assertIn(f'#Tension member: {self.old}\n', report)
        # Casts on both tension members: a report each, in a zip
        import io
        import zipfile
        response = self.client.get(reverse('unols_report_file'))
        self.assertEqual(response['Content-Type'], 'application/zip')
        files = zipfile.ZipFile(io.BytesIO(response.content))
        self.assertEqual(len(files.namelist()), 2)
        old = [name for name in files.namelist() if str(self.old) in name]
        self.assertIn('#Number of casts: 2\n', files.read(old[0]).decode())


class CastSafeWorkingTensionTests(CastTensionMemberTests):
    """A past cast's safe working tension comes from the break test in effect
    when it started; the factor of safety has no history, so it is the current one."""

    def setUp(self):
        super().setUp()
        from .models import FactorOfSafety
        self.old.factorofsafety = FactorOfSafety.objects.create(factorofsafety=5.0)
        self.old.save()
        Breaktest.objects.create(wire=self.old, date=date(2026, 10, 1), testedbreakingload=10000)
        Breaktest.objects.create(wire=self.old, date=date(2026, 11, 8), testedbreakingload=8000)

    def test_break_test_on_a_date(self):
        self.assertEqual(self.old.break_test_on(date(2026, 11, 3)).testedbreakingload, 10000)
        self.assertEqual(self.old.break_test_on(date(2026, 11, 8)).testedbreakingload, 8000)
        # Before the first test: the earliest one, the initial breaking load.
        self.assertEqual(self.old.break_test_on(date(2026, 9, 1)).testedbreakingload, 10000)
        self.assertIsNone(self.new.break_test_on(date(2026, 11, 3)))

    def test_past_casts_get_the_safe_working_tension_of_their_day(self):
        before = self.add_past_cast(3)
        after = self.add_past_cast(10)
        self.assertEqual((before.safeworkingtension, before.factorofsafety), (2000, 5.0))
        self.assertEqual((after.safeworkingtension, after.factorofsafety), (1600, 5.0))
        self.assertEqual(self.old.safe_working_tension, 1600)


class ChartDataTests(TestCase):
    """The plots page's data: binned in MySQL with each bin's min and max tension (#12).

    The SQL itself was checked against MySQL; these tests fake the
    connection and check what is done with its answers."""

    def fake_mysql(self, *answers):
        """A mysql.connector.connect stand-in whose cursor returns `answers`
        in turn: one list of rows per query."""
        from unittest.mock import MagicMock
        cursor = MagicMock()
        queue = list(answers)
        current = {}
        cursor.execute.side_effect = lambda sql, params=None: current.update(rows=queue.pop(0), sql=sql, params=params)
        cursor.fetchone.side_effect = lambda: current['rows'][0]
        cursor.fetchall.side_effect = lambda: current['rows']
        conn = MagicMock()
        conn.cursor.return_value = cursor
        self.cursor = cursor
        return patch('wwdb.views.mysql.connector.connect', return_value=conn)

    def test_few_readings_come_back_as_they_are(self):
        from .views import get_chart_data
        t = datetime(2026, 12, 1, 10)
        with self.fake_mysql([(2,)], [(t, 1500.0, 100.0, 20.0), (t + timedelta(seconds=1), 1700.0, 101.0, 21.0)]):
            points = get_chart_data(t, t + timedelta(hours=1), 1)
        self.assertEqual(points[1], (t + timedelta(seconds=1), {
            'max_tension': 1700.0, 'min_tension': 1700.0, 'max_payout': 101.0, 'speed': 21.0, 'count': 1}))

    def test_many_readings_are_binned_with_min_and_max_and_gaps(self):
        from decimal import Decimal
        from .views import get_chart_data, chart_series
        start = datetime(2026, 12, 1)
        end = start + timedelta(seconds=2000 * 10)  # 10-second bins for 2,000 points.
        with self.fake_mysql([(50000,)], [(0, 900.0, 9000.0, 50.0, Decimal('12.5'), 30),
                                          (1, 800.0, 1000.0, 51.0, Decimal('-3'), 30),
                                          (4, 700.0, 1100.0, 52.0, None, 10)]):
            points = get_chart_data(start, end, 1)
        self.assertIn('GROUP BY bucket', self.cursor.execute.call_args.args[0])
        self.assertEqual(self.cursor.execute.call_args.args[1][:2], (start, 10))
        self.assertEqual([p[0] for p in points], [start + timedelta(seconds=s) for s in (0, 10, 20, 40)])
        self.assertEqual(points[0][1], {'max_tension': 9000.0, 'min_tension': 900.0,
                                        'max_payout': 50.0, 'speed': 12.5, 'count': 30})
        self.assertEqual(points[2][1]['count'], 0)  # Bins 2 and 3 were empty: one gap marker.
        self.assertIsNone(points[2][1]['max_tension'])
        series = chart_series(points)
        self.assertEqual([p['value'] for p in series['tension']], [9000.0, 1000.0, None, 1100.0])
        self.assertEqual([p['value'] for p in series['tension_min']], [900.0, 800.0, None, 700.0])

    def test_timeout_and_unreachable_database(self):
        import mysql.connector
        from .views import get_chart_data
        t = datetime(2026, 12, 1)
        timeout = mysql.connector.errors.DatabaseError(msg='maximum statement execution time exceeded', errno=3024)
        with patch('wwdb.views.mysql.connector.connect', side_effect=timeout):
            self.assertEqual(get_chart_data(t, t + timedelta(days=1), 1), 'timeout')
        with patch('wwdb.views.mysql.connector.connect', side_effect=mysql.connector.errors.InterfaceError('down')):
            self.assertIsNone(get_chart_data(t, t + timedelta(days=1), 1))

    def test_zoom_endpoint_returns_min_and_max(self):
        self.client.force_login(User.objects.create_user('user', password='x'))
        winch = Winch.objects.create(name='Winch 1')
        t = datetime(2026, 12, 1, 10)
        points = [(t, {'max_tension': 9000.0, 'min_tension': 900.0, 'max_payout': 50.0, 'speed': 1.0, 'count': 3})]
        url = reverse('chart_data_zoom')
        query = {'start': '2026-12-01T10:00:00Z', 'end': '2026-12-01T11:00:00Z', 'winch': winch.pk}
        with patch('wwdb.views.get_chart_data', return_value=points) as fetch:
            data = self.client.get(url, query).json()
        self.assertEqual(fetch.call_args.args[:2], (t, t + timedelta(hours=1)))  # Zone dropped.
        self.assertEqual((data['tension'][0]['value'], data['tension_min'][0]['value']), (9000.0, 900.0))
        with patch('wwdb.views.get_chart_data', return_value='timeout'):
            response = self.client.get(url, query)
        self.assertEqual(response.status_code, 503)
        self.assertIn('Zoom in further', response.json()['error'])


class EChartsPagesTests(TestCase):
    """The plots and calibration pages draw with ECharts, loaded only where needed (#13)."""

    def setUp(self):
        self.client.force_login(User.objects.create_user('user', password='x'))
        self.winch = Winch.objects.create(name='Winch 1')

    def test_only_chart_pages_load_a_chart_library(self):
        home = self.client.get(reverse('home')).content.decode()
        for old in ('highcharts', 'plotly', 'Chart.min.js', 'echarts'):
            self.assertNotIn(old, home)
        with patch('wwdb.views.get_chart_data', return_value=[]):
            plots = self.client.get(reverse('charts')).content.decode()
        self.assertIn('js/echarts.wirelog.min.js', plots)
        self.assertNotIn('highcharts', plots.lower())

    def test_plots_page_overlays(self):
        from .models import FactorOfSafety
        wire = Wire.objects.create(nsfid='NSF-1', factorofsafety=FactorOfSafety.objects.create(factorofsafety=5.0))
        Breaktest.objects.create(wire=wire, date=date(2026, 11, 1), testedbreakingload=10000)
        WireLocation.objects.create(wireid=wire, winch=self.winch, date=date(2026, 11, 1))
        deployment = DeploymentType.objects.create(name='CTD')
        inside = Cast.objects.create(winch=self.winch, deploymenttype=deployment,
                                     startdate=datetime(2026, 12, 1, 10), enddate=datetime(2026, 12, 1, 11))
        Cast.objects.create(winch=self.winch, startdate=datetime(2026, 11, 20, 10), enddate=datetime(2026, 11, 20, 11))
        with patch('wwdb.views.get_chart_data', return_value=[]):
            response = self.client.get(reverse('charts'), {
                'start_date': '2026-12-01T00:00:00', 'end_date': '2026-12-02T00:00:00', 'winch': self.winch.pk})
        overlays = response.context['overlays']
        self.assertEqual(overlays['swt'], 2000)
        self.assertEqual(overlays['casts'], [{'start': '2026-12-01T10:00:00', 'end': '2026-12-01T11:00:00', 'label': 'CTD'}])
        self.assertEqual(len(overlays['cast_choices']), 2)
        # The picker opens each cast's range on this winch.
        self.assertContains(response, f'start_date=2026-12-01T10:00:00&amp;end_date=2026-12-01T11:00:00&amp;winch={self.winch.pk}')
        self.assertContains(response, '2026-12-01 10:00 CTD')
        self.assertIsNotNone(inside)

    def test_calibration_page_loads_echarts(self):
        from django.template.loader import get_template
        source = open(get_template('wwdb/maintenance/calibrationdetail.html').origin.name).read()
        self.assertIn('js/echarts.wirelog.min.js', source)
        self.assertIn('echarts.init', source)
        self.assertNotIn('Plotly', source)


class LiveDashboardTests(TestCase):
    """The live dashboard (#14): latest readings from the logger's status file."""

    def setUp(self):
        from .models import FactorOfSafety, UDPStream, CutbackRetermination
        self.client.force_login(User.objects.create_user('user', password='x'))
        self.winch = Winch.objects.create(name='Winch 1')
        UDPStream.objects.create(winch=self.winch, port=50001, enabled=True)
        Winch.objects.create(name='No stream')
        self.wire = Wire.objects.create(nsfid='NSF-1', dryendtag=0,
                                        factorofsafety=FactorOfSafety.objects.create(factorofsafety=5.0))
        Breaktest.objects.create(wire=self.wire, date=date(2026, 11, 1), testedbreakingload=10000)
        WireLocation.objects.create(wireid=self.wire, winch=self.winch, date=date(2026, 11, 1))
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 11, 1), wetendtag=8000)

    def status(self, received_ago=1, updated_ago=1, tension=1500.0):
        now = datetime.now()
        return {
            'updated_at': (now - timedelta(seconds=updated_ago)).isoformat(), 'error': None,
            'streams': [{'winch_id': self.winch.id, 'listening': True, 'latest': {
                'time': '2026-12-12T10:00:00',
                'received_at': (now - timedelta(seconds=received_ago)).isoformat(timespec='milliseconds'),
                'payout': 1200.0, 'speed': -45.0, 'tension': tension}}],
        }

    def get(self, status, **params):
        with patch('wwdb.views.read_logger_status', return_value=(status, True)):
            return self.client.get(reverse('live_data'), params).json()

    def test_page_lists_winches_with_an_enabled_stream(self):
        response = self.client.get(reverse('live_dashboard'))
        self.assertContains(response, 'Winch 1')
        self.assertNotContains(response, 'No stream')
        self.assertContains(response, 'js/echarts.wirelog.min.js')

    def test_latest_reading_and_limits(self):
        from .models import Calibration
        Calibration.objects.create(winch=self.winch, date=date(2026, 11, 2), alarmsetpoint=1800)
        data = self.get(self.status())
        self.assertTrue(data['logger_running'])
        [winch] = data['winches']
        self.assertEqual(winch['reading']['tension'], 1500.0)
        self.assertLess(winch['age_seconds'], 5)
        self.assertEqual(winch['swt'], 2000)
        self.assertEqual(winch['alarm'], 1800)
        self.assertEqual(winch['meter_mark'], 6800)  # 8000 m at the wet end, 1200 m out.
        self.assertIsNone(winch['cast'])
        self.assertNotIn('trace', winch)

    def test_no_readings_when_the_logger_stopped(self):
        data = self.get(self.status(updated_ago=120))
        self.assertFalse(data['logger_running'])
        self.assertIsNone(data['winches'][0]['reading'])

    def test_full_load_has_trace_and_open_cast_peak(self):
        cast = Cast.objects.create(winch=self.winch, startdate=datetime.now() - timedelta(minutes=30),
                                   deploymenttype=DeploymentType.objects.create(name='CTD'))
        points = [(datetime(2026, 12, 12, 9, 59, 59),
                   {'max_tension': 1400.0, 'min_tension': 1390.0, 'max_payout': 1199.0, 'speed': -45.0, 'count': 1})]
        with patch('wwdb.views.get_chart_data', return_value=points) as chart_data, \
             patch('wwdb.views.cast_peak', return_value=(2100.0, datetime(2026, 12, 12, 9, 40))):
            data = self.get(self.status(), full='1')
        # The trace window ends at the latest reading's time.
        self.assertEqual(chart_data.call_args.args[1], datetime(2026, 12, 12, 10, 0))
        winch = data['winches'][0]
        self.assertEqual(winch['trace']['tension'][0]['value'], 1400.0)
        self.assertEqual(winch['cast']['peak'], 2100.0)
        self.assertEqual(winch['cast']['deployment'], 'CTD')
        self.assertEqual(winch['cast']['end_url'], reverse('castend', args=[cast.pk]))

    def test_home_page_has_live_cards_for_everyone(self):
        """The home page shows a winch's live card while a cast is on it, logged in or not:
        the cards start hidden and its script shows the casting ones."""
        self.client.logout()
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'id="winch-%d"' % self.winch.id)
        self.assertContains(response, 'const onlyCasting = true;')
        self.assertContains(response, 'const canStartCasts = false;')
        self.assertContains(response, 'js/echarts.wirelog.min.js')
        self.assertNotContains(response, '<h2 class="h5 mb-0 mr-3">No stream</h2>')  # no live card: no stream

    def test_live_page_shows_every_card(self):
        response = self.client.get(reverse('live_dashboard'))
        self.assertContains(response, 'const onlyCasting = false;')
        self.assertContains(response, 'const canStartCasts = true;')

    def test_live_data_is_public_without_the_end_cast_link(self):
        cast = Cast.objects.create(winch=self.winch, startdate=datetime.now() - timedelta(minutes=5))
        self.client.logout()
        data = self.get(self.status())
        self.assertEqual(data['winches'][0]['reading']['tension'], 1500.0)
        self.assertNotIn('end_url', data['winches'][0]['cast'])
        self.client.force_login(User.objects.get(username='user'))
        self.assertEqual(self.get(self.status())['winches'][0]['cast']['end_url'], reverse('castend', args=[cast.pk]))

    def test_live_page_still_needs_a_login(self):
        self.client.logout()
        response = self.client.get(reverse('live_dashboard'))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('live_dashboard')}",
                             fetch_redirect_response=False)

    def test_logger_records_the_latest_reading(self):
        source = open('/app/listen_write.py').read()
        self.assertIn('stream["latest"] = {', source)
        self.assertIn('"latest": stream.get("latest")', source)


class ReceiveTimeTests(TestCase):
    """The logger's receive time beside the display's (#15)."""

    def test_clock_offset(self):
        from .views import clock_offset, format_offset
        self.assertEqual(clock_offset({'time': '2026-12-12T10:00:00', 'received_at': '2026-12-12T10:00:00.400'}), 0)
        self.assertEqual(clock_offset({'time': '2026-12-12T13:05:00', 'received_at': '2026-12-12T10:00:00.000'}), 11100)
        self.assertEqual(clock_offset({'time': '2026-12-12T12:00:00', 'received_at': '2026-12-12T10:00:00.730'}), 7200)
        self.assertIsNone(clock_offset(None))
        self.assertEqual(format_offset(0), 'In step')
        self.assertEqual(format_offset(11100), '3 h 5 min ahead')
        self.assertEqual(format_offset(-90), '1 min 30 s behind')
        self.assertEqual(format_offset(-31 * 86400 - 7200 - 5), '31 d 2 h behind')
        self.assertEqual(format_offset(None), 'No readings yet')

    def test_logging_status_flags_an_off_clock(self):
        from .models import UDPStream
        admin = User.objects.create_superuser('admin', password='x')
        self.client.force_login(admin)
        winch = Winch.objects.create(name='Winch 1')
        UDPStream.objects.create(winch=winch, port=50001, enabled=True)
        status = {'updated_at': datetime.now().isoformat(), 'error': None, 'streams': [{
            'winch_id': winch.id, 'port': 50001, 'listening': True,
            'latest': {'time': '2026-12-12T12:00:00', 'received_at': '2026-12-12T10:00:00.000'}}]}
        with patch('wwdb.views.read_logger_status', return_value=(status, True)):
            response = self.client.get(reverse('logging_status'))
        self.assertContains(response, 'Winch display clock off:')
        self.assertContains(response, 'Winch 1 is 2 h ahead')
        status['streams'][0]['latest']['time'] = '2026-12-12T10:00:00'
        with patch('wwdb.views.read_logger_status', return_value=(status, True)):
            response = self.client.get(reverse('logging_status'))
        self.assertNotContains(response, 'Winch display clock off:')
        self.assertContains(response, 'In step')

    def test_cast_readings_query(self):
        from .models import cast_readings_query
        start, end = datetime(2026, 12, 1, 10), datetime(2026, 12, 1, 11)
        sql, params = cast_readings_query(1, start, end)
        self.assertIn('date_time BETWEEN', sql)
        self.assertNotIn('UNION', sql)
        self.assertEqual(params, (1, start, end))
        sql, params = cast_readings_query(1, start, end, by_receive_time=True)
        self.assertIn('received_at BETWEEN', sql)
        self.assertIn('received_at IS NULL AND date_time BETWEEN', sql)
        self.assertEqual(params, (1, start, end, 1, start, end))

    def test_end_of_cast_uses_receive_time_when_set(self):
        import pandas as pd
        winch = Winch.objects.create(name='Winch 1', cast_times_by_receive_time=True)
        cast = Cast.objects.create(winch=winch, startdate=datetime(2026, 12, 1, 10), enddate=datetime(2026, 12, 1, 11))
        frame = pd.DataFrame({
            'date_time': [datetime(2026, 12, 1, 13, 20), datetime(2026, 12, 1, 13, 30)],
            'payout': [100.0, 200.0], 'speed': [1.0, 1.0], 'tension': [900.0, 1500.0],
            'received_at': [datetime(2026, 12, 1, 10, 20), datetime(2026, 12, 1, 10, 30)]})
        with patch('wwdb.models.mysql.connector.connect'), \
             patch('wwdb.models.pd.read_sql_query', return_value=frame) as read:
            cast.endcastcal()
        self.assertIn('received_at BETWEEN', read.call_args.args[0])
        self.assertEqual(cast.maxtension, 1500.0)
        # The peak's time is on the server's clock, like the cast.
        self.assertEqual(cast.timemaxtension, datetime(2026, 12, 1, 10, 30))

    def test_logger_stores_the_receive_time(self):
        source = open('/app/listen_write.py').read()
        self.assertIn('(winch_id, date_time, payout, speed, tension, received_at)', source)
        self.assertIn('ADD COLUMN received_at DATETIME(3) NULL', source)
        schema = open('/app/mysql/init/01-schema.sql').read() if os.path.exists('/app/mysql/init/01-schema.sql') else ''
        if schema:
            self.assertIn('`received_at` datetime(3)', schema)


class ReportsModuleTests(TestCase):
    """Every report built on the server from wwdb/reports.py (#16)."""

    def setUp(self):
        from .models import CutbackRetermination, FactorOfSafety
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        SiteSettings(vessel_name='R/V Example', institution='Example U').save()
        self.winch = Winch.objects.create(name='Winch 1', manufacturer='Markey')
        self.wire = Wire.objects.create(nsfid='NSF-1', dryendtag=0, dateacquired=date(2025, 1, 1),
                                        factorofsafety=FactorOfSafety.objects.create(factorofsafety=5.0))
        CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 1, 1), wetendtag=8000, dryendtag=0)
        WireLocation.objects.create(wireid=self.wire, winch=self.winch, date=date(2026, 1, 1))
        Breaktest.objects.create(wire=self.wire, date=date(2026, 6, 1), testedbreakingload=10000)
        ctd = DeploymentType.objects.create(name='CTD')
        Cast.objects.create(wire=self.wire, winch=self.winch, deploymenttype=ctd, startdate=datetime(2026, 5, 1, 10),
                            duration=600, maxtension=3000, maxpayout=4000)  # Before the break test.
        Cast.objects.create(wire=self.wire, winch=self.winch, deploymenttype=ctd, startdate=datetime(2026, 12, 1, 10),
                            enddate=datetime(2026, 12, 1, 12), duration=120, maxtension=1500, maxpayout=3000,
                            safeworkingtension=2000)
        Cast.objects.create(wire=self.wire, winch=self.winch, startdate=datetime(2026, 12, 2, 10),
                            enddate=datetime(2026, 12, 2, 11), duration=90, maxtension=2500, maxpayout=2000,
                            safeworkingtension=2000)

    def test_since_last_break_test(self):
        from .reports import since_last_break_test
        [summary] = since_last_break_test()
        self.assertEqual(summary.since, date(2026, 6, 1))
        self.assertEqual(summary.cast_count, 2)
        self.assertEqual(summary.hours, 3.5)
        self.assertEqual(summary.deepest_payout, 3000)
        self.assertEqual(summary.highest_tension, 2500)
        self.assertEqual(summary.lowest_factor_of_safety, 4.0)
        self.assertTrue(summary.below_factor_of_safety)
        page = self.client.get(reverse('since_last_break_test'))
        self.assertContains(page, 'table-danger')
        pdf = self.client.get(reverse('since_last_break_test'), {'format': 'pdf'})
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    def test_maintenance_due(self):
        from .models import Calibration
        from .reports import maintenance_due
        Calibration.objects.create(winch=self.winch, date=date(2025, 11, 1))
        items = {(i.kind, i.subject): i for i in maintenance_due(today=date(2026, 12, 12))}
        self.assertEqual(items[('Calibration', 'Winch 1')].due, date(2026, 11, 1))
        self.assertEqual(items[('Calibration', 'Winch 1')].status, 'overdue')
        self.assertEqual(items[('Break test', str(self.wire))].due, date(2027, 6, 1))
        self.assertEqual(items[('Break test', str(self.wire))].status, 'ok')
        # Never lubricated: counted from when acquired, long overdue.
        self.assertEqual(items[('Lubrication', str(self.wire))].due, date(2026, 1, 1))
        first = maintenance_due(today=date(2026, 12, 12))[0]
        self.assertEqual(first.status, 'overdue')
        overdue = (date.today() - date(2026, 11, 1)).days  # the page counts to today
        self.assertContains(self.client.get(reverse('maintenance_due')), f'Overdue {overdue} days')

    def test_unols_csv_and_pdf(self):
        response = self.client.get(reverse('unols_report_file'), {'wire': self.wire.pk})
        report = response.content.decode()
        self.assertIn('attachment; filename="UNOLS-NSF-1-20260501-20261202.csv"', response['Content-Disposition'])
        self.assertTrue(report.startswith('#UNOLS TENSION MEMBER REPORT\n#Dates: 2026-05-01 through 2026-12-02\n'))
        self.assertIn('#Number of casts: 3\n#Max tension (lbs): 3000\n#Max payout (m): 4000\n', report)
        self.assertIn('#Casts per deployment:\n#CTD: 2\n#No deployment type: 1\n', report)
        self.assertIn('Start time,Winch,Winch manufacturer,Tension member', report)
        self.assertIn('2026-12-01 10:00:00,Winch 1,Markey', report)
        pdf = self.client.get(reverse('unols_report_file'), {'wire': self.wire.pk, 'format': 'pdf'})
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    def test_no_casts_goes_back_with_a_message(self):
        response = self.client.get(reverse('unols_report_file'), {'startdate': '2030-01-01', 'format': 'pdf'},
                                   follow=True)
        self.assertEqual(response.redirect_chain, [(reverse('castreport') + '?startdate=2030-01-01', 302)])
        self.assertContains(response, 'No casts to report')

    def test_cast_table_csv_uses_the_filters(self):
        report = self.client.get(reverse('cast_table_file'), {'startdate': '2026-12-01'}).content.decode()
        lines = report.strip().split('\n')
        self.assertTrue(lines[0].startswith('Start time,Cast ID,Duration (min),Winch,'))
        self.assertEqual(len(lines), 3)

    def test_casts_page_has_no_report_builder(self):
        html = self.client.get(reverse('castreport'), {'wire': self.wire.pk}).content.decode()
        self.assertNotIn('unolsButton', html)
        self.assertIn(f'unols/?wire={self.wire.pk}&amp;format=pdf', html)

    def test_cruise_files(self):
        import io, zipfile
        cruise = Cruise.objects.create(number='RR2612', startdate=date(2026, 12, 1), enddate=date(2026, 12, 2))
        page = self.client.get(reverse('cruisereport', args=[cruise.pk]))
        self.assertEqual(page.context['report'].winches[0].max_tension, 2500)
        self.assertContains(page, '?format=zip')
        csv_text = self.client.get(reverse('cruise_report_file', args=[cruise.pk])).content.decode()
        self.assertIn('#Winch: Winch 1\n#  Cast count: 2\n#  Max tension (lbs): 2500\n', csv_text)
        pdf = self.client.get(reverse('cruise_report_file', args=[cruise.pk]), {'format': 'pdf'})
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        archive = zipfile.ZipFile(io.BytesIO(
            self.client.get(reverse('cruise_report_file', args=[cruise.pk]), {'format': 'zip'}).content))
        self.assertEqual(sorted(archive.namelist()), [
            'UNOLS/UNOLS-NSF-1-20261201-20261202.csv', 'UNOLS/UNOLS-NSF-1-20261201-20261202.pdf',
            'cruise_report_RR2612.csv', 'cruise_report_RR2612.pdf'])

    def test_safe_working_tensions(self):
        page = self.client.get(reverse('safeworkingtensions'))
        [posting] = page.context['postings']
        self.assertEqual((posting.winch, posting.wire, posting.length, posting.swt), ('Winch 1', 'NSF-1', 8000, 2000))
        pdf = self.client.get(reverse('safeworkingtensions_file'))
        self.assertTrue(pdf.content.startswith(b'%PDF'))


class CastPagesTests(TestCase):
    """The Casts list and each cast's page (#17)."""

    def setUp(self):
        from .models import FactorOfSafety, Calibration
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='Winch 1')
        self.wire = Wire.objects.create(nsfid='NSF-1', factorofsafety=FactorOfSafety.objects.create(factorofsafety=5.0))
        Breaktest.objects.create(wire=self.wire, date=date(2026, 1, 1), testedbreakingload=10000)
        Calibration.objects.create(winch=self.winch, date=date(2026, 6, 1), alarmsetpoint=1800)
        self.cast = Cast.objects.create(
            winch=self.winch, wire=self.wire, startdate=datetime(2026, 12, 1, 10), enddate=datetime(2026, 12, 1, 11),
            maxtension=2500, maxpayout=3000, safeworkingtension=2000, factorofsafety=5.0,
            timemaxtension=datetime(2026, 12, 1, 10, 30), payoutmaxtension=2900, duration=60)
        self.points = [(datetime(2026, 12, 1, 10, m), {'max_tension': 1000.0 + m, 'min_tension': 1000.0,
                        'max_payout': 10.0 * m, 'speed': 1.0, 'count': 60}) for m in range(60)]

    def test_cast_figures(self):
        self.assertEqual(self.cast.percent_of_swt, 125)
        self.assertEqual(self.cast.breaking_load, 10000)
        self.assertEqual(self.cast.min_factor_of_safety, 4.0)

    def test_cast_page(self):
        with patch('wwdb.views.get_chart_data', return_value=self.points) as fetch:
            response = self.client.get(reverse('castdetail', args=[self.cast.pk]))
        self.assertEqual(fetch.call_args.args[:3], (self.cast.startdate, self.cast.enddate, self.winch.pk))
        data = response.context['chart_data']
        self.assertEqual((data['swt'], data['alarm']), (2000, 1800))
        self.assertEqual(data['peak'], {'date': '2026-12-01 10:30:00', 'value': 2500})
        self.assertEqual(len(data['tension']), 60)
        self.assertEqual(response.context['chart']['samples'], 3600)
        self.assertEqual(response.context['chart']['rate'], '1.0 per second')
        self.assertContains(response, '125% of safe working tension')
        self.assertContains(response, reverse('castedit', args=[self.cast.pk]))
        self.assertContains(response, reverse('castdelete', args=[self.cast.pk]))

    def test_old_end_page_redirects(self):
        self.assertRedirects(self.client.get(f'/casts/{self.cast.pk}/castenddetail/'),
                             reverse('castdetail', args=[self.cast.pk]), fetch_redirect_response=False)

    def test_recalculate_now_opens_edit(self):
        # Edit cast's calculator does what Recalculate did
        self.assertRedirects(self.client.get(reverse('castrecalculate', args=[self.cast.pk])),
                             reverse('castedit', args=[self.cast.pk]), fetch_redirect_response=False)

    def test_list_columns_and_open_cast_banner(self):
        open_cast = Cast.objects.create(winch=self.winch, startdate=datetime.now() - timedelta(minutes=20))
        with patch('wwdb.views.cast_peak', return_value=(1750.0, None)):
            response = self.client.get(reverse('castreport'))
        html = response.content.decode()
        self.assertIn('Cast in progress', html)
        self.assertIn('max tension so far <strong>1750 lbs</strong>', html)
        self.assertIn(reverse('castend', args=[open_cast.pk]), html)
        self.assertEqual(len(re.findall(r'<th[ >]', html)), 7)  # no duration, tension member or actions
        self.assertIn('125%', html)
        self.assertIn('class="form-control"', html)


class FakeWinchDB:
    """A stand-in for mysql.connector.connect with one winch's readings: rows of
    (seconds since the epoch, tension, payout, speed, has a receive time)."""

    def __init__(self, rows):
        self.rows = rows

    def __call__(self, **kwargs):
        return self

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sql, params=None):
        self.sql = sql
        self.pending = None
        if sql.startswith('SELECT 1'):
            self.result = [(1,)] if self.rows else []
        elif sql.startswith('SELECT COUNT(*), COUNT(received_at)'):
            self.result = [(len(self.rows), sum(1 for r in self.rows if r[4]))]
        elif sql.startswith('SELECT COUNT(*)'):
            self.result = [(len(self.rows),)]
        elif sql.startswith('SELECT UNIX_TIMESTAMP'):
            self.pending = [r[:4] for r in self.rows]
        else:
            self.result = []

    def fetchone(self):
        return self.result[0] if self.result else None

    def fetchmany(self, size):
        chunk, self.pending = self.pending[:size], self.pending[size:]
        return chunk


def synthetic_cruise_rows(hz=10, received=True):
    """Two hours at `hz`: one deployment to 2000 m from 00:30 to 01:30 on 2026-11-20."""
    import math
    start = datetime(2026, 11, 20).timestamp() - datetime(1970, 1, 1).timestamp()
    rows = []
    for i in range(2 * 3600 * hz):
        s = i / hz
        payout = 2000 * math.sin(math.pi * (s - 1800) / 3600) if 1800 <= s <= 5400 else 0.0
        rows.append((start + s, 900 + payout, payout, 0.0, received))
    return rows


class RvssChecksTests(TestCase):
    """winch-data-processing run on WireLog's records (#18)."""

    def setUp(self):
        import tempfile
        from .models import Calibration, CutbackRetermination, FactorOfSafety, Sheave, WireRopeData
        self.admin = User.objects.create_superuser('admin', password='x')
        self.client.force_login(self.admin)
        self.winch = Winch.objects.create(name='CTD', manufacturer='Markey', tension_monitoring_system='LCI-90i',
                                          tension_display_rate=10)
        self.rope = WireRopeData.objects.create(name='322 EM', cabletype=WireRopeData.ELECTRO_MECHANICAL,
                                                nominalbreakingload=10000, diameter='0.322',
                                                largest_wire_diameter='0.0375')
        self.wire = Wire.objects.create(nsfid='NSF-1', wirerope=self.rope,
                                        factorofsafety=FactorOfSafety.objects.create(factorofsafety=2.5))
        Breaktest.objects.create(wire=self.wire, date=date(2026, 8, 1), testedbreakingload=10400)
        Breaktest.objects.create(wire=self.wire, date=date(2026, 12, 1), testedbreakingload=9000)  # After.
        WireLocation.objects.create(wireid=self.wire, winch=self.winch, date=date(2026, 11, 1))
        Calibration.objects.create(winch=self.winch, date=date(2026, 10, 1), alarmsetpoint=3500,
                                   tensionmonitoringaccuracy=2.0)
        block = Sheave.objects.create(name='Block', tread_diameter=16, groove_width='0.4')
        SheaveMove.objects.create(sheave=block, winch=self.winch, position=1, date=date(2026, 11, 1))
        self.cruise = Cruise.objects.create(number='TEST2611', startdate=date(2026, 11, 20), enddate=date(2026, 11, 20))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_config_from_records(self):
        from .rvss_checks import make_config
        config = make_config(self.cruise, self.winch, self.wire, date(2026, 11, 20), date(2026, 11, 20))
        member = config.tension_member
        self.assertEqual((member.id, member.kind.value, member.nominal_breaking_load), ('NSF-1', 'cable', 10000))
        self.assertEqual([t.load for t in member.break_tests], [10400])  # Not the one after the cruise.
        self.assertEqual((config.sheaves[0].tread_diameter, member.largest_wire_diameter), (16.0, 0.0375))
        # The sheave train of the cruise: one put on afterwards isn't in it (#24)
        later = Sheave.objects.create(name='Later block', tread_diameter=30)
        SheaveMove.objects.create(sheave=later, winch=self.winch, position=2, date=date(2026, 12, 1))
        config = make_config(self.cruise, self.winch, self.wire, date(2026, 11, 20), date(2026, 11, 20))
        self.assertEqual([s.name for s in config.sheaves], ['Block'])
        self.assertEqual((config.monitoring.alarm_tension, config.monitoring.display_rate,
                          config.monitoring.last_calibration), (3500.0, 10, date(2026, 10, 1)))

    def test_missing_records_say_what_to_enter(self):
        from .rvss_checks import NotReady, make_config
        self.rope.cabletype = None
        self.rope.nominalbreakingload = None
        self.rope.save()
        with self.assertRaisesRegex(NotReady, 'needs a cable type .* and a nominal breaking load|needs a cable type'):
            make_config(self.cruise, self.winch, self.wire, date(2026, 11, 20), date(2026, 11, 20))

    def test_segments_follow_the_tension_member(self):
        from .rvss_checks import segments
        other = Wire.objects.create(nsfid='NSF-2')
        WireLocation.objects.create(wireid=other, winch=self.winch, date=date(2026, 11, 22))
        self.assertEqual(segments(self.winch, date(2026, 11, 20), date(2026, 11, 23)),
                         [(self.wire, date(2026, 11, 20), date(2026, 11, 21)),
                          (other, date(2026, 11, 22), date(2026, 11, 23))])

    def run_cruise(self, rows):
        from pathlib import Path
        from .rvss_checks import run_cruise
        with patch('wwdb.rvss_checks.mysql.connector.connect', FakeWinchDB(rows)):
            return run_cruise(self.cruise, Path(self.tmp.name))

    def test_run_with_receive_times(self):
        runs, problems = self.run_cruise(synthetic_cruise_rows())
        self.assertEqual(problems, [])
        [run] = runs
        self.assertEqual((run['deployments'], run['records'], run['times']), (1, 72000, 'receive times'))
        checks = {c['name']: c['status'] for c in run['checks']}
        self.assertEqual(checks['Tension logging rate'], 'pass')
        self.assertEqual(checks['Tension display refresh rate'], 'pass')
        self.assertIn('TEST2611_CTD_report.pdf', run['files'])
        # No WireLog cast covers it.
        self.assertEqual(len(run['unmatched']), 1)
        self.assertTrue(run['unmatched'][0]['start'].startswith('2026-11-20 00:30'))

    def test_whole_second_or_thinned_data_makes_rate_checks_na(self):
        Cast.objects.create(winch=self.winch, startdate=datetime(2026, 11, 20, 0, 25), enddate=datetime(2026, 11, 20, 1, 35))
        runs, _ = self.run_cruise(synthetic_cruise_rows(received=False))
        checks = {c['name']: c for c in runs[0]['checks']}
        self.assertEqual(checks['Tension logging rate']['status'], 'n/a')
        self.assertIn('timed to the whole second', checks['Gaps in the tension record']['detail'])
        self.assertEqual(runs[0]['unmatched'], [])
        self.winch.logging_binning_enabled = True
        self.winch.save()
        runs, _ = self.run_cruise(synthetic_cruise_rows())
        self.assertIn('binned every 1 s', runs[0]['thinned'])

    def test_no_readings(self):
        self.assertEqual(self.run_cruise([]), ([], ['No winch has readings during the cruise.']))

    def test_page_starts_a_run_and_shows_it(self):
        from pathlib import Path
        from . import rvss_checks
        with patch.object(rvss_checks, 'RUNS_DIR', Path(self.tmp.name)):
            with patch.object(rvss_checks, 'start_run', return_value=True) as start:
                self.client.post(reverse('cruise_rvss', args=[self.cruise.pk]))
            start.assert_called_once()
            directory = rvss_checks.run_dir(self.cruise)
            (directory / 'output').mkdir(parents=True)
            (directory / 'output' / 'report.pdf').write_bytes(b'%PDF-1.4')
            rvss_checks.write_status(directory, {'state': 'done', 'started': '2026-12-12T10:00:00',
                'finished': '2026-12-12T10:01:00', 'problems': [], 'runs': [{
                    'winch': 'CTD', 'winch_id': self.winch.pk, 'wire': 'NSF-1', 'first': '2026-11-20',
                    'last': '2026-11-20', 'records': 10, 'deployments': 1, 'failed': 1, 'thinned': None,
                    'times': 'receive times', 'pdf': 'report.pdf', 'files': ['report.pdf'],
                    'checks': [{'name': 'Tension measuring system calibration', 'section': 'Table A.8.2',
                                'status': 'fail', 'detail': 'due'}],
                    'unmatched': [{'number': 1, 'start': '2026-11-20 00:30:00', 'end': '2026-11-20 01:30:00',
                                   'max_tension': 2900, 'max_payout': 2000}]}]})
            page = self.client.get(reverse('cruise_rvss', args=[self.cruise.pk]))
            self.assertContains(page, '1 failed')
            self.assertContains(page, f'startdate=2026-11-20+00%3A30%3A00&amp;enddate=2026-11-20+01%3A30%3A00&amp;winch={self.winch.pk}')
            url = reverse('cruise_rvss_file', args=[self.cruise.pk])
            pdf = self.client.get(url, {'name': 'report.pdf'})
            self.assertEqual(b''.join(pdf.streaming_content), b'%PDF-1.4')
            self.assertEqual(self.client.get(url, {'name': '../status.json'}).status_code, 404)
            zipped = self.client.get(reverse('cruise_rvss_zip', args=[self.cruise.pk]))
            self.assertEqual(zipped['Content-Type'], 'application/zip')

    def test_past_cast_form_filled_in(self):
        response = self.client.get(reverse('caststartend'), {'startdate': '2026-11-20 00:30:00', 'winch': self.winch.pk})
        self.assertEqual(response.context['form'].initial['startdate'], '2026-11-20 00:30:00')

    def test_maintenance_due_follows_the_rvss_table(self):
        from .reports import maintenance_due
        items = {(i.kind, i.subject): i for i in maintenance_due(today=date(2026, 12, 12))}
        calibration = items[('Calibration', 'CTD')]
        self.assertEqual(calibration.due, date(2027, 4, 1))  # Table A.8.2: every 6 months.
        self.assertIn('Table A.8.2', calibration.note)
        self.assertIn('every 24 months', items[('Break test', str(self.wire))].note.lower())

    def test_sheaves_on_the_winch_page(self):
        page = self.client.get(reverse('winchdetail', args=[self.winch.pk]))
        self.assertContains(page, 'Block')
        self.assertContains(page, '<td>49.7</td>')  # 16 in / 0.322 in
        # New sheave from the winch page: saved, then on to assigning it to this winch
        response = self.client.post(reverse('sheave_add') + f'?winch={self.winch.pk}',
                                    {'name': 'A-frame', 'tread_diameter': '18', 'status': 'on'})
        frame = Sheave.objects.get(name='A-frame')
        self.assertRedirects(response, f"{reverse('sheavemove_add')}?winch={self.winch.pk}&sheave={frame.pk}",
                             fetch_redirect_response=False)
        self.client.post(response['Location'], {'date': '2026-12-01', 'sheave': frame.pk, 'winch': self.winch.pk,
                                                'position': 2})
        self.assertEqual([s.name for s in self.winch.sheave_train()], ['Block', 'A-frame'])


ONE_MINUTE_FILE = """#dataset: GeoCSV 2.0
#title: Processed Trackline Navigation Data: One Minute Resolution
#field_unit: ISO_8601,degree_east,degree_north,meter/second,degree
#field_type: datetime,float,float,float,float
#field_standard_name: iso_time,ship_longitude,ship_latitude,speed_made_good,course_made_good
#delimiter: ,
#field_missing: NAN
#cruise_id: TEST2611
iso_time,ship_longitude,ship_latitude,speed_made_good,course_made_good
2026-11-20T00:00:00.00Z,-117.0000000000,32.0000000000,1.00,90.0
2026-11-20T00:01:00.00Z,-116.9000000000,32.1000000000,1.00,90.0
2026-11-20T00:02:00.00Z,NAN,NAN,NAN,NAN
2026-11-20T00:10:00.00Z,-116.5000000000,32.5000000000,1.00,90.0
2026-11-20T00:11:00.00Z,-116.4000000000,32.6000000000,1.00,90.0
"""


class CastPositionsTests(TestCase):
    """Cast positions from nav-qa-processing's one-minute file (#19)."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.admin = User.objects.create_superuser('admin', password='x')
        self.client.force_login(self.admin)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / 'TEST2611_1min.geoCSV').write_text(ONE_MINUTE_FILE)
        self.winch = Winch.objects.create(name='CTD')
        self.cruise = Cruise.objects.create(number='TEST2611', startdate=date(2026, 11, 20), enddate=date(2026, 11, 20))
        self.cast = Cast.objects.create(winch=self.winch, startdate=datetime(2026, 11, 20, 0, 0, 30),
                                        enddate=datetime(2026, 11, 20, 0, 10, 30),
                                        timemaxtension=datetime(2026, 11, 20, 0, 5), maxtension=1000)
        upload_dir = patch('wwdb.cast_positions.UPLOAD_DIR', self.dir / 'uploads')
        upload_dir.start()
        self.addCleanup(upload_dir.stop)

    def track(self):
        from .cast_positions import read_track
        return read_track(self.dir / 'TEST2611_1min.geoCSV')

    def test_interpolates_between_fixes_and_not_across_gaps(self):
        track = self.track()
        self.assertEqual(len(track), 4)  # The NAN record is left out.
        lat, lon = track.position_at(datetime(2026, 11, 20, 0, 0, 30))
        self.assertAlmostEqual(lat, 32.05)
        self.assertAlmostEqual(lon, -116.95)
        self.assertIsNone(track.position_at(datetime(2026, 11, 20, 0, 5)))  # 9 minutes without a fix
        self.assertIsNone(track.position_at(datetime(2026, 11, 19, 23, 59)))  # Before the track
        self.assertEqual(track.position_at(datetime(2026, 11, 20, 0, 10)), (32.5, -116.5))

    def test_antimeridian(self):
        from .cast_positions import Track
        track = Track([datetime(2026, 1, 1, 0, 0), datetime(2026, 1, 1, 0, 1)], [0.0, 0.0], [179.9, -179.9], None)
        self.assertAlmostEqual(track.position_at(datetime(2026, 1, 1, 0, 0, 45))[1], -179.95)

    def test_the_r2r_sample_reads(self):
        from pathlib import Path
        from .cast_positions import read_track
        sample = self.dir / 'SP2613_1min.geoCSV'
        sample.write_text('\n'.join([
            '#dataset: GeoCSV 2.0', '#field_missing: NAN', '#delimiter: ,',
            'iso_time,ship_longitude,ship_latitude,speed_made_good,course_made_good',
            '2026-07-09T15:12:00.00Z,-117.2337376447,32.7027444420,3.29,155.905']))
        self.assertEqual(read_track(sample).position_at(datetime(2026, 7, 9, 15, 12)), (32.7027444420, -117.2337376447))

    def test_a_file_without_the_columns_says_so(self):
        from .cast_positions import NavFileError, read_track
        bad = self.dir / 'bad.geoCSV'
        bad.write_text('time,x,y\n2026-01-01T00:00:00Z,1,2\n')
        with self.assertRaisesRegex(NavFileError, 'needs iso_time, ship_latitude and ship_longitude'):
            read_track(bad)

    def test_setting_with_cruise_placeholder_finds_the_file(self):
        from .cast_positions import find_file
        with self.settings(WIRELOG_NAV_ONE_MINUTE_PATH=str(self.dir).replace('TEST2611', '{cruise}')):
            self.assertEqual(find_file(self.cruise), (self.dir / 'TEST2611_1min.geoCSV', 'setting'))
        with self.settings(WIRELOG_NAV_ONE_MINUTE_PATH=str(self.dir / 'missing')):
            path, why = find_file(self.cruise)
        self.assertIsNone(path)
        self.assertIn("isn't there", why)

    def test_load_positions_and_show_them(self):
        overrider = override_settings(WIRELOG_NAV_ONE_MINUTE_PATH=str(self.dir))
        overrider.enable()
        self.addCleanup(overrider.disable)
        page = self.client.get(reverse('cruisereport', args=[self.cruise.pk]))
        self.assertContains(page, 'TEST2611_1min.geoCSV')
        response = self.client.post(reverse('cruise_positions', args=[self.cruise.pk]), follow=True)
        self.assertContains(response, '1 of 1 casts have positions')
        self.cast.refresh_from_db()
        self.assertAlmostEqual(self.cast.end_latitude, 32.55)
        self.assertIsNone(self.cast.peak_latitude)  # In the gap
        self.assertEqual(self.cast.start_position, '32° 03.000′ N, 116° 57.000′ W')
        self.assertContains(self.client.get(reverse('castdetail', args=[self.cast.pk])), '32° 03.000′ N')
        csv_text = self.client.get(reverse('cruise_report_file', args=[self.cruise.pk]), {'format': 'csv'}).content.decode()
        self.assertIn('Start latitude,Start longitude', csv_text)
        self.assertIn('32.05,-116.95', csv_text)
        pdf = self.client.get(reverse('cruise_report_file', args=[self.cruise.pk]), {'format': 'pdf'})
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    def test_upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        upload = SimpleUploadedFile('TEST2611_1min.geoCSV', ONE_MINUTE_FILE.encode())
        self.client.post(reverse('cruise_positions', args=[self.cruise.pk]), {'one_minute': upload})
        self.cast.refresh_from_db()
        self.assertAlmostEqual(self.cast.start_latitude, 32.05)
        page = self.client.get(reverse('cruisereport', args=[self.cruise.pk]))
        self.assertContains(page, 'uploaded')
        junk = SimpleUploadedFile('junk.csv', b'nothing here')
        response = self.client.post(reverse('cruise_positions', args=[self.cruise.pk]), {'one_minute': junk}, follow=True)
        self.assertContains(response, 'needs iso_time')
        self.assertContains(response, 'TEST2611_1min.geoCSV')  # The earlier upload is kept.

    def test_report_theme_must_load(self):
        theme = self.dir / 'theme.toml'
        theme.write_text('organization = "R/V Test"\n[colors]\nprimary = "#123456"\n')
        from .report_files import page_layout, report_theme
        with self.settings(WIRELOG_REPORT_THEME_PATH=str(theme)):
            self.assertEqual(report_theme().colors.primary, '#123456')
            lay = page_layout()
            self.assertGreater(lay.page[0], lay.page[1])  # landscape
            pdf = self.client.get(reverse('cruise_report_file', args=[self.cruise.pk]), {'format': 'pdf'})
            self.assertTrue(pdf.content.startswith(b'%PDF'))
            # A theme that won't load: the standard look
            theme.write_text('colour = "red"\n')
            self.assertEqual(report_theme().colors.primary, DEFAULT_THEME_PRIMARY())

    def test_command(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command('cast_positions', 'TEST2611', '--file', str(self.dir / 'TEST2611_1min.geoCSV'), stdout=out)
        self.assertIn('1 of 1 casts have positions', out.getvalue())


class FakeOpenVDM:
    """urlopen for a stand-in OpenVDM: answers by path, from `pages` (path → JSON value), or
    raises `error`."""

    def __init__(self, pages, error=None):
        self.pages, self.error, self.asked = pages, error, []

    def __call__(self, request, timeout=None):
        import io
        import json as json_module
        from urllib.parse import urlsplit
        url = request.full_url if hasattr(request, 'full_url') else request
        self.asked.append(url)
        if self.error:
            raise self.error
        path = urlsplit(url).path
        if path not in self.pages:
            import urllib.error
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        body = io.BytesIO(json_module.dumps(self.pages[path]).encode())
        body.__enter__ = lambda *a: body
        body.__exit__ = lambda *a: False
        return body


OPENVDM_CURRENT = {
    'cruiseID': 'SKQ202614S', 'cruiseName': 'Arctic moorings', 'cruisePI': 'A. Scientist',
    'cruiseLocation': 'Chukchi Sea', 'cruiseStartDate': '2026/12/01 08:00', 'cruiseEndDate': '',
    'cruiseStartPort': 'Seward, AK', 'cruiseEndPort': 'Nome, AK', 'warehouseConfig': {},
}
OPENVDM_PAGES = {
    '/api/warehouse/getCruiseConfig': OPENVDM_CURRENT,
    '/api/warehouse/getCruises': ['SKQ202614S', 'SKQ202613S'],
    '/api/warehouse/getCruiseConfigFn': {'cruiseConfigFn': 'cruise_config.json'},
    '/CruiseData/SKQ202613S/cruise_config.json': {
        'cruiseID': 'SKQ202613S', 'cruiseName': 'Gulf transit', 'cruisePI': 'B. Scientist',
        'cruiseStartDate': '2026/11/02 10:00', 'cruiseEndDate': '2026/11/20 17:30'},
}


class OpenVDMImportTests(TestCase):
    """Import cruises from OpenVDM (#20)."""

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', password='x')
        self.client.force_login(self.admin)
        overrider = override_settings(OPENVDM_URL='http://openvdm.example')
        overrider.enable()
        self.addCleanup(overrider.disable)

    def fake(self, pages=OPENVDM_PAGES, error=None):
        fake = FakeOpenVDM(pages, error)
        patcher = patch('wwdb.openvdm.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_reads_current_and_past_cruises(self):
        from . import openvdm
        self.fake()
        current = openvdm.current_cruise()
        self.assertEqual((current.number, current.chief_scientist, current.startdate, current.enddate),
                         ('SKQ202614S', 'A. Scientist', date(2026, 12, 1), None))
        past = openvdm.cruise('SKQ202613S')
        self.assertEqual((past.name, past.enddate), ('Gulf transit', date(2026, 11, 20)))

    def test_the_cruise_form_fills_in_from_openvdm(self):
        Cruise.objects.create(number='SKQ202613S', startdate=date(2026, 11, 2))
        self.fake()
        # The panel is on the add and edit forms (and so in their dialog); the old page is gone
        add = self.client.get(reverse('cruiseadd'))
        self.assertContains(add, 'Fill in from OpenVDM')
        self.assertContains(add, 'data-editing="false"')
        self.assertContains(add, '<select id="openvdm-cruise"', html=False)
        self.assertNotContains(add, 'name="openvdm', html=False)  # never saved with the form
        self.assertNotContains(self.client.get(reverse('cruiseconfigurehome')), 'Import from OpenVDM')
        self.assertRedirects(self.client.get('/configuration/cruises/openvdm/'),
                             reverse('cruiseconfigurehome'), fetch_redirect_response=False)
        # Its cruises: the current one first, each marked if WireLog has it
        cruises = self.client.get(reverse('cruise_openvdm_cruises')).json()['cruises']
        self.assertEqual(cruises[0], {'id': 'SKQ202614S', 'current': True, 'in_wirelog': False})
        self.assertIn({'id': 'SKQ202613S', 'current': False, 'in_wirelog': True}, cruises)
        # A cruise's fields, by form field, dates as YYYY-MM-DD
        fields = self.client.get(reverse('cruise_openvdm_config'), {'id': 'SKQ202613S'}).json()['fields']
        self.assertEqual((fields['number'], fields['name'], fields['enddate']),
                         ('SKQ202613S', 'Gulf transit', '2026-11-20'))
        self.assertEqual(self.client.get(reverse('cruise_openvdm_config'), {'id': 'SKQ202614S'})
                         .json()['fields']['location'], 'Chukchi Sea')
        # Editing, the panel starts at the cruise's own ID
        edit = self.client.get(reverse('cruiseedit', args=[Cruise.objects.get().pk]))
        self.assertContains(edit, 'data-cruise-id="SKQ202613S"')
        self.assertContains(edit, 'data-editing="true"')

    def test_cruise_ids_are_unique(self):
        Cruise.objects.create(number='SKQ202613S', startdate=date(2026, 11, 2))
        response = self.client.post(reverse('cruiseadd'), {'number': 'SKQ202613S', 'startdate': '2026-11-02'})
        self.assertContains(response, 'A cruise with ID SKQ202613S is already in WireLog: edit that one instead.')
        self.assertEqual(Cruise.objects.count(), 1)

    def test_unreachable_says_so(self):
        import urllib.error
        self.fake(error=urllib.error.URLError('Name or service not known'))
        response = self.client.get(reverse('cruise_openvdm_cruises'))
        self.assertEqual(response.status_code, 200)
        self.assertIn("Can't reach http://openvdm.example/api/warehouse/getCruiseConfig", response.json()['error'])

    def test_not_json(self):
        from . import openvdm
        fake = self.fake()
        fake.pages = {'/api/warehouse/getCruiseConfig': None}
        with patch('wwdb.openvdm.json.loads', side_effect=ValueError):
            with self.assertRaisesRegex(openvdm.OpenVDMError, "didn't send JSON"):
                openvdm.current_cruise()

    @override_settings(OPENVDM_URL='')
    def test_no_address(self):
        self.assertNotContains(self.client.get(reverse('cruiseadd')), 'Fill in from OpenVDM')
        self.assertIn('No OpenVDM address: set OPENVDM_URL in .env.',
                      self.client.get(reverse('cruise_openvdm_cruises')).json()['error'])

    def test_open_cruise_end_date_moves_to_today(self):
        from . import openvdm
        self.fake()
        cruise = Cruise.objects.create(number='SKQ202614S', startdate=date(2026, 12, 1), enddate=date(2026, 12, 5))
        self.assertEqual(openvdm.update_open_cruise(today=date(2026, 12, 12)), cruise)
        cruise.refresh_from_db()
        self.assertEqual(cruise.enddate, date(2026, 12, 12))
        cruise.enddate = date(2026, 12, 30)  # A planned end is kept.
        cruise.save()
        self.assertIsNone(openvdm.update_open_cruise(today=date(2026, 12, 13)))

    def test_report_header(self):
        cruise = Cruise.objects.create(number='SKQ202614S', name='Arctic moorings', chief_scientist='A. Scientist',
                                       start_port='Seward, AK', end_port='Nome, AK',
                                       startdate=date(2026, 12, 1), enddate=date(2026, 12, 2))
        page = self.client.get(reverse('cruisereport', args=[cruise.pk]))
        self.assertContains(page, 'Seward, AK to Nome, AK')
        csv_text = self.client.get(reverse('cruise_report_file', args=[cruise.pk])).content.decode()
        self.assertIn('#Chief scientist: A. Scientist', csv_text)


class CruisePackageTests(TestCase):
    """Report files written for OpenVDM's cruise package (#21)."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.admin = User.objects.create_superuser('admin', password='x')
        self.client.force_login(self.admin)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        overrider = override_settings(WIRELOG_CRUISE_PACKAGE_DIR=str(self.root))
        overrider.enable()
        self.addCleanup(overrider.disable)
        self.winch = Winch.objects.create(name='CTD')
        self.wire = Wire.objects.create(nsfid='NSF-1')
        self.cruise = Cruise.objects.create(number='SKQ202614S', startdate=date(2026, 12, 1), enddate=date(2026, 12, 12))
        Cast.objects.create(winch=self.winch, wire=self.wire, startdate=datetime(2026, 12, 2, 8),
                            enddate=datetime(2026, 12, 2, 9), maxtension=1500)

    def test_writes_the_reports_and_removes_its_own_stale_files(self):
        import json
        from .cruise_package import write_cruise
        folder, files = write_cruise(self.cruise)
        self.assertEqual(folder, self.root / 'SKQ202614S')
        self.assertIn('SKQ202614S_cruise_report.pdf', files)
        self.assertTrue((folder / 'SKQ202614S_cruise_report.pdf').read_bytes().startswith(b'%PDF'))
        self.assertTrue(any(f.startswith('UNOLS/') and f.endswith('.csv') for f in files))
        (folder / 'UNOLS' / 'old_report.csv').write_text('stale')
        (folder / 'someone_elses.txt').write_text('keep')
        manifest = json.loads((folder / '.wirelog_files').read_text())
        manifest['files'].append('UNOLS/old_report.csv')
        (folder / '.wirelog_files').write_text(json.dumps(manifest))
        write_cruise(self.cruise)
        self.assertFalse((folder / 'UNOLS' / 'old_report.csv').exists())
        self.assertTrue((folder / 'someone_elses.txt').exists())
        self.assertEqual([p.name for p in folder.rglob('.*.tmp')], [])

    def test_includes_the_last_rvss_run(self):
        from . import rvss_checks
        from .cruise_package import write_cruise
        with patch.object(rvss_checks, 'RUNS_DIR', self.root / 'runs'):
            directory = rvss_checks.run_dir(self.cruise)
            (directory / 'output' / 'plots').mkdir(parents=True)
            (directory / 'output' / 'SKQ202614S_CTD_report.pdf').write_bytes(b'%PDF-1.4')
            (directory / 'output' / 'plots' / 'timeline.svg').write_text('<svg/>')
            rvss_checks.write_status(directory, {'state': 'done', 'started': '2026-12-12T10:00:00'})
            folder, files = write_cruise(self.cruise)
        self.assertIn('RVSS/SKQ202614S_CTD_report.pdf', files)
        self.assertEqual((folder / 'RVSS' / 'plots' / 'timeline.svg').read_text(), '<svg/>')

    def test_unsafe_cruise_id_and_no_setting(self):
        from .cruise_package import PackageError, write_cruise
        self.cruise.number = '../escape'
        with self.assertRaisesRegex(PackageError, "can't be a folder name"):
            write_cruise(self.cruise)
        with self.settings(WIRELOG_CRUISE_PACKAGE_DIR=''), \
                self.assertRaisesRegex(PackageError, 'No cruise package directory: set WIRELOG_CRUISE_PACKAGE_DIR'):
            write_cruise(Cruise(number='X'))

    def test_write_now_button(self):
        page = self.client.get(reverse('cruisereport', args=[self.cruise.pk]))
        self.assertContains(page, 'Not written yet')
        response = self.client.post(reverse('cruise_package_write', args=[self.cruise.pk]), follow=True)
        self.assertContains(response, 'files to ')
        self.assertContains(response, 'Written 20')

    def test_end_of_cast_rewrites_after_commit(self):
        from .cruise_package import refresh_after_cast
        cast = Cast.objects.get()
        import threading
        with patch('wwdb.cruise_package.write_quietly') as write:
            with self.captureOnCommitCallbacks() as callbacks:
                refresh_after_cast(cast)
            self.assertEqual(len(callbacks), 1)
            callbacks[0]()  # Starts the thread
            for thread in threading.enumerate():
                if thread.name == 'cruise-package':
                    thread.join(5)
        write.assert_called_once_with(self.cruise)

    def test_command_writes_the_cruises_under_way(self):
        from io import StringIO
        from django.core.management import call_command
        from .cruise_package import current_cruises
        self.assertEqual(list(current_cruises(today=date(2026, 12, 5))), [self.cruise])
        out = StringIO()
        call_command('write_cruise_package', 'SKQ202614S', stdout=out)
        self.assertIn('SKQ202614S:', out.getvalue())


class AutoCastsTests(TestCase):
    """Casts started and ended from the payout, as Winch Wench (#22)."""

    T0 = datetime(2026, 12, 12, 10, 0, 0)

    def setUp(self):
        from .auto_casts import Settings
        self.settings = Settings(auto_start=True, auto_end=True, payout=10.0, idle_seconds=120)
        self.winch = Winch.objects.create(name='CTD', auto_start_casts=True, auto_end_casts=True)
        self.wire = Wire.objects.create(nsfid='0043')
        WireLocation.objects.create(wireid=self.wire, winch=self.winch, date=date(2026, 1, 1))

    def feed(self, payouts, step=1.0, detector=None, settings=None):
        """Readings `step` s apart from T0; the actions, as (seconds, action, its time)."""
        from .auto_casts import Detector
        detector = detector or Detector()
        actions = []
        for i, payout in enumerate(payouts):
            when = self.T0 + timedelta(seconds=i * step)
            action = detector.reading(settings or self.settings, when, payout)
            if action:
                actions.append((i * step, *action))
        return actions

    @staticmethod
    def cast_profile(depth=100.0, soak=30, deck=200):
        """On deck, down at 60 m/min, soak, up, on deck: one reading a second."""
        down = [i * 1.0 for i in range(int(depth) + 1)]
        return [0.0] * 10 + down + [depth] * soak + down[::-1] + [0.0] * deck

    def test_winch_wench_is_made_by_the_migration(self):
        wench = WinchOperator.objects.get(is_automatic=True)
        self.assertEqual(wench.name, 'Winch Wench')
        self.assertFalse(wench.status)  # never offered in the dropdowns
        self.assertEqual(WinchOperator.automatic(), wench)
        self.assertNotIn(('Winch Wench', 'Winch Wench'), StartCastForm().fields['startoperator'].choices)

    def test_a_cast_starts_after_a_minute_out_and_ends_after_the_time_on_deck(self):
        actions = self.feed(self.cast_profile())
        self.assertEqual([a[1] for a in actions], ['start', 'end'])
        crossed = self.T0 + timedelta(seconds=21)  # 11 m, the first reading over 10 m
        self.assertEqual(actions[0][2], crossed - timedelta(minutes=5))
        self.assertEqual(actions[0][0], 21 + 60)
        back = 10 + 101 + 30 + 90  # the first reading at 10 m on the way up
        self.assertEqual(actions[1][0], back + 120)

    def test_short_dips_and_spooling_are_not_casts(self):
        # Out for 30 s: spooling or a deck test
        self.assertEqual(self.feed([0] * 5 + [15] * 30 + [0] * 300), [])
        # A tow-yo coming up to 5 m for a minute stays one cast (60 m/min throughout)
        down = [float(m) for m in range(51)]
        profile = [0.0] * 5 + down + [50.0] * 60 + down[:4:-1] + [5.0] * 60 + down[5:] + down[::-1] + [0.0] * 200
        self.assertEqual([a[1] for a in self.feed(profile)], ['start', 'end'])

    def test_a_counter_jump_or_a_cast_under_way_at_startup_starts_nothing(self):
        # A stale counter zeroed then jumping back: 664 m in a second is not the wire
        self.assertEqual(self.feed([0.0] * 5 + [664.5] * 100), [])
        # Picked up deployed: no start, but the cast open on the winch can still be ended
        actions = self.feed([300.0] * 10 + [5.0] * 200)
        self.assertEqual([a[1] for a in actions], ['end'])

    def test_settings_turn_each_half_off(self):
        from .auto_casts import Settings
        start_only = Settings(auto_start=True, auto_end=False)
        end_only = Settings(auto_start=False, auto_end=True)
        self.assertEqual([a[1] for a in self.feed(self.cast_profile(), settings=start_only)], ['start'])
        self.assertEqual([a[1] for a in self.feed(self.cast_profile(), settings=end_only)], ['end'])

    def test_start_and_end_a_cast_as_winch_wench(self):
        from .auto_casts import end_cast, start_cast
        ctd = DeploymentType.objects.create(name='CTD Cast')
        self.winch.auto_cast_deployment_type = ctd
        self.winch.save()
        Cast.objects.create(winch=self.winch, startdate=self.T0 - timedelta(minutes=30),
                            enddate=self.T0 - timedelta(minutes=2))
        cast = start_cast(self.winch.pk, self.T0 - timedelta(minutes=5))
        # Not before the last cast ended
        self.assertEqual(cast.startdate, self.T0 - timedelta(minutes=2))
        self.assertTrue(cast.startoperator.is_automatic)
        self.assertEqual(cast.deploymenttype, ctd)
        self.assertTrue(cast.automatic)
        self.assertEqual(cast.missing_details, ['cast ID', 'start operator'])
        # A cast is open: no second one
        self.assertIsNone(start_cast(self.winch.pk, self.T0))

        with patch('wwdb.models.mysql.connector.connect', side_effect=OSError('down')), \
                patch('wwdb.cruise_package.refresh_after_cast') as refresh:
            ended = end_cast(self.winch.pk, self.T0 + timedelta(minutes=20))
        refresh.assert_called_once()
        self.assertEqual(ended.pk, cast.pk)
        self.assertEqual(ended.enddate, self.T0 + timedelta(minutes=20))
        self.assertTrue(ended.endoperator.is_automatic)
        self.assertEqual(ended.missing_details, ['cast ID', 'start operator', 'end operator'])
        ended.cast_id = 'CTD001'
        self.assertEqual(ended.missing_details, ['start operator', 'end operator'])
        self.assertIsNone(end_cast(self.winch.pk, self.T0 + timedelta(minutes=30)))

    def test_a_cast_started_by_hand_is_left_to_auto_end_only(self):
        from .auto_casts import start_cast
        operator = WinchOperator.objects.create(name='Pat')
        by_hand = Cast.objects.create(winch=self.winch, startdate=self.T0, startoperator=operator)
        self.assertIsNone(start_cast(self.winch.pk, self.T0))
        self.assertFalse(by_hand.automatic)
        self.assertEqual(by_hand.missing_details, [])

    def test_casts_page_and_cast_page_ask_for_the_details(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        wench = WinchOperator.automatic()
        cast = Cast.objects.create(winch=self.winch, startdate=self.T0, enddate=self.T0 + timedelta(minutes=20),
                                   startoperator=wench, endoperator=wench, wire=self.wire)
        import mysql.connector
        down = mysql.connector.Error('down')
        with patch('wwdb.models.mysql.connector.connect', side_effect=down), \
                patch('wwdb.views.mysql.connector.connect', side_effect=down):
            page = self.client.get(reverse('castreport')).content.decode()
            detail = self.client.get(reverse('castdetail', args=[cast.pk])).content.decode()
        self.assertIn('1 automatic cast</strong> still', page)
        self.assertIn('start operator, end operator, deployment type', page)
        self.assertIn('Winch Wench started this cast from the payout', detail)
        self.assertIn(reverse('castedit', args=[cast.pk]), detail)

    def test_winch_wench_cannot_be_edited_or_deleted(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        wench = WinchOperator.automatic()
        self.assertEqual(self.client.get(reverse('operatortableedit', args=[wench.pk])).status_code, 404)
        response = self.client.post(reverse('operatortabledelete', args=[wench.pk]))
        self.assertEqual(response.status_code, 400)
        self.assertTrue(WinchOperator.objects.filter(pk=wench.pk).exists())
        listing = self.client.get(reverse('operatorlist')).content.decode()
        self.assertIn('(built in)', listing)
        self.assertNotIn(reverse('operatortableedit', args=[wench.pk]), listing)

    def test_logging_settings_save_the_automatic_cast_settings(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.client.post(reverse('winch_logging_edit', args=[self.winch.pk]), {
            'logging_tension_threshold': 0, 'logging_speed_threshold': 0, 'logging_inactive_mode': 'ignore',
            'logging_interval_minutes': 5, 'logging_bin_seconds': 1,
            'auto_start_casts': 'on', 'auto_cast_payout': 20, 'auto_cast_idle_seconds': 300})
        self.winch.refresh_from_db()
        self.assertTrue(self.winch.auto_start_casts)
        self.assertFalse(self.winch.auto_end_casts)
        self.assertEqual(self.winch.auto_cast_payout, 20)
        self.assertEqual(self.winch.auto_cast_idle_seconds, 300)


class TensionMemberInstalledTests(TestCase):
    """A tension member is used only while installed on a winch, one at a time (#23)."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.operator = WinchOperator.objects.create(name='A. Operator')
        self.ctd_cast = DeploymentType.objects.create(name='CTD')
        self.ctd = Winch.objects.create(name='CTD Winch')
        self.trawl = Winch.objects.create(name='Trawl Winch')  # no tension member
        self.wire = Wire.objects.create(nsfid='0043')
        self.spare = Wire.objects.create(nsfid='0099')
        WireLocation.objects.create(wireid=self.wire, winch=self.ctd, date=date(2026, 6, 1))
        WireLocation.objects.create(wireid=self.spare, state='not_in_use', date=date(2026, 6, 1))

    def past_cast(self, winch, start='2026-12-01 10:00:00', end='2026-12-01 11:00:00', url='caststartend', **more):
        return self.client.post(reverse(url), {
            'startdate': start, 'enddate': end, 'startoperator': self.operator.pk,
            'endoperator': self.operator.pk, 'winch': winch.pk, 'deploymenttype': self.ctd_cast.pk, **more})

    def test_start_cast_refuses_a_winch_with_no_tension_member_and_says_so(self):
        page = self.client.get(reverse('caststart')).content.decode()
        self.assertIn('CTD Winch: 0043', page)
        self.assertIn('Trawl Winch: no tension member', page)
        response = self.client.post(reverse('caststart'), {'startoperator': self.operator.pk, 'deploymenttype': self.ctd_cast.pk, 'winch': self.trawl.pk})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Cast.objects.exists())
        self.assertContains(response, 'Trawl Winch has no tension member installed.')
        self.assertContains(response, 'No tension member on Trawl Winch.')
        self.assertContains(response, f"{reverse('wirelocationadd')}?winch={self.trawl.pk}")
        # The wire move form comes up with the winch filled in
        move_form = self.client.get(reverse('wirelocationadd'), {'winch': self.trawl.pk})
        self.assertEqual(move_form.context['form']['winch'].value(), self.trawl.pk)
        response = self.client.post(reverse('caststart'), {'startoperator': self.operator.pk, 'deploymenttype': self.ctd_cast.pk, 'winch': self.ctd.pk})
        self.assertEqual(Cast.objects.get().wire, self.wire)

    def test_past_and_manual_casts_need_one_on_their_date(self):
        response = self.past_cast(self.ctd, '2026-05-01 10:00:00', '2026-05-01 11:00:00')
        self.assertContains(response, 'CTD Winch has no tension member installed on 2026-05-01.')
        with patch('wwdb.models.mysql.connector.connect', side_effect=OSError('down')):
            self.past_cast(self.ctd)
        self.assertEqual(Cast.objects.get().wire, self.wire)
        # Typed-in figures: still no tension member to choose: it's the winch's
        response = self.past_cast(self.ctd, maxtension=1000, maxpayout=500)
        self.assertEqual(Cast.objects.latest('pk').wire, self.wire)
        response = self.past_cast(self.trawl, maxtension=1000, maxpayout=500)
        self.assertContains(response, 'Trawl Winch has no tension member installed on 2026-12-01.')

    def test_edit_cast_refuses_a_move_to_a_winch_with_none_but_old_records_stay_editable(self):
        cast = Cast.objects.create(winch=self.ctd, wire=self.wire, startoperator=self.operator,
                                   startdate=datetime(2026, 12, 1, 10), enddate=datetime(2026, 12, 1, 11))
        data = {'startdate': '2026-12-01 10:00:00', 'enddate': '2026-12-01 11:00:00',
                'startoperator': self.operator.pk, 'endoperator': self.operator.pk, 'winch': self.trawl.pk,
                'deploymenttype': self.ctd_cast.pk}
        response = self.client.post(reverse('castedit', args=[cast.pk]), data)
        self.assertContains(response, 'Trawl Winch has no tension member installed on 2026-12-01.')
        cast.refresh_from_db()
        self.assertEqual((cast.winch, cast.wire), (self.ctd, self.wire))
        # An old cast on a winch with no tension member then can still have its notes fixed
        old = Cast.objects.create(winch=self.trawl, startoperator=self.operator,
                                  startdate=datetime(2026, 12, 1, 10), enddate=datetime(2026, 12, 1, 11))
        with patch('wwdb.models.mysql.connector.connect', side_effect=OSError('down')):
            response = self.client.post(reverse('castedit', args=[old.pk]), {**data, 'notes': 'Fixed'})
        self.assertRedirects(response, reverse('castdetail', args=[old.pk]), fetch_redirect_response=False)

    def test_moving_one_onto_an_occupied_winch_moves_the_other_off(self):
        data = {'date': '2026-12-01', 'wireid': self.spare.pk, 'operator': op(), 'winch': self.ctd.pk}
        response = self.client.post(reverse('wirelocationadd'), data)
        self.assertContains(response, 'Take 0043 off CTD Winch, onto a storage drum, aboard, not in use.')
        self.assertContains(response, 'CTD Winch: 0043')
        self.assertEqual(WireLocation.objects.count(), 2)
        data = {**data, 'displaced_state': 'shore_side'}
        token = self.client.post(reverse('wirelocationadd'), data).context['form'].confirm_token
        self.client.post(reverse('wirelocationadd'), {**data, 'confirm': token})
        self.assertEqual(self.ctd.wire_on(date(2026, 12, 1)), self.spare)
        self.assertEqual(self.ctd.active_wire, self.spare)
        self.assertIsNone(self.wire.active_winch)
        off = WireLocation.objects.get(wireid=self.wire, date=date(2026, 12, 1))
        self.assertEqual((off.winch, off.state), (None, 'shore_side'))
        self.assertIn('Taken off CTD Winch when 0099 was put on it.', off.notes)

    def test_winch_wench_still_records_the_use_and_flags_it(self):
        from .auto_casts import start_cast
        cast = start_cast(self.trawl.pk, datetime(2026, 12, 1, 10))
        self.assertIsNone(cast.wire)
        self.assertTrue(cast.flagforreview)
        self.assertEqual(cast.notes, 'No tension member on Trawl Winch: record the wire move.')
        self.assertIn('tension member', cast.missing_details)

    def test_record_checks_list_casts_and_winches_that_break_the_rule(self):
        from .models import LoadCell, LoadCellMove
        for winch in (self.ctd, self.trawl):  # measured throughout: only tension member problems
            LoadCellMove.objects.create(load_cell=LoadCell.objects.create(name=f'{winch} pin'), winch=winch)
        Cast.objects.create(winch=self.trawl, startdate=datetime(2026, 12, 1, 10))
        Cast.objects.create(winch=self.ctd, wire=self.spare, startdate=datetime(2026, 12, 2, 10))
        Cast.objects.create(winch=self.ctd, wire=self.wire, startdate=datetime(2026, 12, 3, 10))  # fine
        # Two on the CTD winch from 2026-12-04: entered without moving 0043 off
        WireLocation.objects.create(wireid=self.spare, winch=self.ctd, date=date(2026, 12, 4))
        page = self.client.get(reverse('record_checks')).content.decode()
        self.assertIn('No tension member: none was on Trawl Winch on 2026-12-01.', page)
        self.assertIn('Credited to 0099, but 0043 was on CTD Winch on 2026-12-02.', page)
        self.assertNotIn('2026-12-03', page)
        self.assertIn('2026-12-04', page)
        self.assertIn('Record checks', page)  # a Maintenance tab

    def test_live_data_says_when_wire_is_out_on_a_winch_without_a_tension_member(self):
        from .models import UDPStream
        UDPStream.objects.create(winch=self.trawl, port=50002, enabled=True)
        status = {'updated_at': datetime.now().isoformat(), 'error': None, 'streams': []}
        with patch('wwdb.views.read_logger_status', return_value=(status, True)):
            data = self.client.get(reverse('live_data')).json()
        trawl = next(w for w in data['winches'] if w['id'] == self.trawl.pk)
        self.assertEqual((trawl['wire'], trawl['deploy_payout']), (None, 10.0))
        response = self.client.get(reverse('live_dashboard'))
        self.assertContains(response, 'Paying out with no tension member installed on this winch')

    def test_winch_list_shows_the_installed_tension_member(self):
        page = self.client.get(reverse('winchlist')).content.decode()
        self.assertIn('<th>Tension member</th>', page)
        self.assertIn(f'<a href="{reverse("wiredetail", args=[self.wire.pk])}">0043</a>', page)
        self.assertIn('Since 2026-06-01', page)
        self.assertIn('None installed', page)  # the trawl winch
        self.assertIn(f"{reverse('wirelocationadd')}?winch={self.trawl.pk}", page)


class SheaveEquipmentTests(TestCase):
    """Sheaves as equipment, on one winch at a time (#24)."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.ctd = Winch.objects.create(name='CTD Winch')
        self.trawl = Winch.objects.create(name='Trawl Winch')
        self.block = Sheave.objects.create(name='A-frame block', serial_number='S-1', tread_diameter=24)
        self.level = Sheave.objects.create(name='Level wind', tread_diameter=16)
        self.spare = Sheave.objects.create(name='Spare block', tread_diameter=24)
        SheaveMove.objects.create(sheave=self.level, winch=self.ctd, position=1, date=date(2026, 6, 1))
        SheaveMove.objects.create(sheave=self.block, winch=self.ctd, position=2, date=date(2026, 6, 1))

    def move(self, sheave, winch=None, position=None, day='2026-12-01', url=None):
        data = {'date': day, 'sheave': sheave.pk, 'winch': winch.pk if winch else '', 'position': position or '',
                'state': 'not_in_use'}  # off a winch
        return self.client.post(url or reverse('sheavemove_add'), data)

    def test_list_and_page_show_where_each_sheave_is(self):
        page = self.client.get(reverse('sheavelist')).content.decode()
        self.assertIn('Sheaves</a>', page)  # an Equipment tab
        self.assertIn('A-frame block', page)
        self.assertIn(', position 2', page)
        self.assertIn('Not placed yet', page)  # the spare
        detail = self.client.get(reverse('sheavedetail', args=[self.block.pk])).content.decode()
        self.assertIn('position 2 in its sheave train', detail)
        self.assertIn('Since 2026-06-01', detail)

    def test_winch_page_assigns_only_sheaves_not_on_another_winch(self):
        SheaveMove.objects.create(sheave=self.spare, winch=self.trawl, position=1, date=date(2026, 6, 1))
        free = Sheave.objects.create(name='New block', tread_diameter=20)
        form = self.client.get(reverse('sheavemove_add'), {'winch': self.ctd.pk}).context['form']
        offered = list(form.fields['sheave'].queryset)
        self.assertIn(free, offered)
        self.assertIn(self.block, offered)  # already on this winch
        self.assertNotIn(self.spare, offered)  # on the trawl winch: moved from its own page
        self.assertEqual(form.initial['position'], 3)
        page = self.client.get(reverse('winchdetail', args=[self.ctd.pk])).content.decode()
        self.assertIn('Assign sheave', page)
        self.assertIn(f"{reverse('sheavemove_add')}?sheave={self.block.pk}&amp;winch={self.ctd.pk}&amp;remove=1", page)

    def test_one_winch_at_a_time_and_one_sheave_per_position(self):
        # Onto the trawl winch: off the CTD winch in the same step
        self.move(self.block, self.trawl, 1)
        self.assertEqual([s.name for s in self.ctd.sheave_train()], ['Level wind'])
        self.assertEqual([(s.name, s.position) for s in self.trawl.sheave_train()], [('A-frame block', 1)])
        # The dates are kept: on 2026-11-30 it was still on the CTD winch
        self.assertEqual([s.name for s in self.ctd.sheave_train(date(2026, 11, 30))], ['Level wind', 'A-frame block'])
        # A taken position moves the sheaves from there down one, once confirmed (SheaveInsertTests)
        response = self.move(self.spare, self.ctd, 1)
        self.assertContains(response, 'Move Level wind on CTD Winch from position 1 to 2.')
        self.assertEqual(self.spare.place, 'Not placed yet')
        # A move that changes nothing is refused
        response = self.move(self.block, self.trawl, 1, day='2026-12-02')
        self.assertContains(response, 'A-frame block (S-1) is already at Trawl Winch, position 1 on that date.')
        # A position and a winch are needed: storage is Remove, not a blank winch
        response = self.move(self.spare, self.ctd)
        self.assertTrue(response.context['form'].has_error('position'))
        self.assertTrue(self.move(self.spare, None, 1).context['form'].has_error('winch'))

    def test_remove_puts_it_in_storage(self):
        url = f"{reverse('sheavemove_add')}?sheave={self.block.pk}&winch={self.ctd.pk}&remove=1"
        form = self.client.get(url).context['form']
        self.assertNotIn('winch', form.initial)
        response = self.move(self.block, url=url)
        self.assertRedirects(response, reverse('winchdetail', args=[self.ctd.pk]), fetch_redirect_response=False)
        self.assertEqual(self.block.place, 'Aboard, not in use')
        self.assertEqual([s.name for s in self.ctd.sheave_train()], ['Level wind'])

    def test_sheave_train_on_a_date(self):
        self.move(self.block, url=f"{reverse('sheavemove_add')}?sheave={self.block.pk}&remove=1")  # off on 2026-12-01
        self.assertEqual([s.name for s in self.ctd.sheave_train(date(2026, 11, 20))], ['Level wind', 'A-frame block'])
        self.assertEqual([s.name for s in self.ctd.sheave_train()], ['Level wind'])
        self.assertEqual(self.ctd.sheave_train(date(2026, 5, 1)), [])

    def test_a_sheave_with_moves_is_kept_one_without_can_be_deleted(self):
        response = self.client.post(reverse('sheave_delete', args=[self.block.pk]))
        self.assertTrue(Sheave.objects.filter(pk=self.block.pk).exists())
        self.assertEqual(response.status_code, 409)  # its moves use it: make it inactive instead
        self.client.post(reverse('sheave_delete', args=[self.spare.pk]))
        self.assertFalse(Sheave.objects.filter(pk=self.spare.pk).exists())

    def test_record_checks_list_two_sheaves_at_one_position(self):
        # Entered directly, as an old record might be: two at position 1 from 2026-12-05
        SheaveMove.objects.create(sheave=self.spare, winch=self.ctd, position=1, date=date(2026, 12, 5))
        page = self.client.get(reverse('record_checks')).content.decode()
        self.assertIn('Sheave trains', page)
        self.assertIn('2026-12-05', page)
        self.assertIn('Spare block', page)


class SheaveMigrationTests(TransactionTestCase):
    """Migration 0039 keeps each existing sheave on its winch at its position (#24)."""

    def test_existing_sheaves_stay_on_their_winch(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        before, after = [('wwdb', '0038_auto_casts')], [('wwdb', '0039_sheave_equipment')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            old = executor.loader.project_state(before).apps
            winch = old.get_model('wwdb', 'Winch').objects.create(name='CTD Winch')
            old.get_model('wwdb', 'Sheave').objects.create(winch=winch, name='Block', tread_diameter=16, position=2)
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            new = executor.loader.project_state(after).apps
            move = new.get_model('wwdb', 'SheaveMove').objects.get()
            self.assertEqual((move.winch_id, move.position, move.date, move.sheave.name),
                             (winch.pk, 2, None, 'Block'))  # no date: from before records began
        finally:
            executor = MigrationExecutor(connection)
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())


class LoadCellTests(TestCase):
    """Load cells as equipment, installed in a winch or a sheave (#26)."""

    def setUp(self):
        from .models import LoadCell
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.ctd = Winch.objects.create(name='CTD Winch')
        self.trawl = Winch.objects.create(name='Trawl Winch')
        self.pin = LoadCell.objects.create(name='Level wind pin', serial_number='P-1')
        self.sheave_cell = LoadCell.objects.create(name='Block pin', serial_number='B-7')
        self.block = Sheave.objects.create(name='A-frame block', tread_diameter=24)
        SheaveMove.objects.create(sheave=self.block, winch=self.ctd, position=1, date=date(2026, 6, 1))

    def install(self, cell, winch=None, sheave=None, day='2026-12-01', **more):
        place = f'winch:{winch.pk}' if winch else f'sheave:{sheave.pk}' if sheave else ''
        return self.client.post(reverse('loadcellmove_add'), {
            'date': day, 'load_cell': cell.pk, 'place': place, **more})

    def test_in_a_winch_it_measures_that_winch(self):
        self.install(self.pin, self.trawl)
        self.assertEqual(self.pin.measures(), self.trawl)
        self.assertEqual(self.trawl.load_cell_on(), self.pin)
        self.assertEqual(self.trawl.measuring_point(), 'Level wind pin (P-1), in the winch')
        page = self.client.get(reverse('winchdetail', args=[self.trawl.pk])).content.decode()
        self.assertIn('Level wind pin (P-1), in the winch', page)
        page = self.client.get(reverse('winchdetail', args=[self.ctd.pk])).content.decode()
        self.assertIn('No load cell installed.', page)

    def test_in_a_sheave_it_measures_the_sheaves_winch_and_moves_with_it(self):
        self.install(self.sheave_cell, sheave=self.block)
        self.assertEqual(self.sheave_cell.measures(), self.ctd)
        self.assertEqual(self.ctd.measuring_point(), 'Block pin (B-7), in sheave A-frame block (position 1)')
        # The sheave goes to the trawl winch: so does the measurement, from that day
        SheaveMove.objects.create(sheave=self.block, winch=self.trawl, position=1, date=date(2026, 12, 5))
        self.assertEqual(self.sheave_cell.measures(), self.trawl)
        self.assertEqual(self.ctd.load_cell_on(date(2026, 12, 3)), self.sheave_cell)
        self.assertIsNone(self.ctd.load_cell_on())
        page = self.client.get(reverse('sheavedetail', args=[self.block.pk])).content.decode()
        self.assertIn('Block pin (B-7)', page)

    def test_one_dropdown_offers_only_free_winches_and_sheaves(self):
        from .models import LoadCell
        def offered(**params):
            field = self.client.get(reverse('loadcellmove_add'), params).context['form'].fields['place']
            return {value for _, options in field.choices[1:] for value, _ in options}
        everything = {f'winch:{self.ctd.pk}', f'winch:{self.trawl.pk}', f'sheave:{self.block.pk}'}
        self.assertEqual(offered(), everything)
        self.assertContains(self.client.get(reverse('loadcellmove_add')), 'A-frame block, on CTD Winch')
        # The pin in the CTD winch: the winch, and the sheave on it, are taken
        self.install(self.pin, self.ctd)
        self.assertEqual(offered(), {f'winch:{self.trawl.pk}'})
        # Moving the pin itself: its own place doesn't count as taken
        self.assertEqual(offered(load_cell=self.pin.pk), everything)
        # A taken place posted anyway (an old page) is refused, and nothing moves out
        response = self.install(self.sheave_cell, sheave=self.block, day='2026-12-02')
        self.assertContains(response, 'Sheave A-frame block has a load cell in it, or is on a measured winch '
                                      'on that date. Take that load cell out first.')
        response = self.client.post(f"{reverse('loadcellmove_add')}?winch={self.ctd.pk}",
                                    {'date': '2026-12-02', 'load_cell': self.sheave_cell.pk})
        self.assertContains(response, 'CTD Winch is measured by a load cell on that date.')
        self.assertEqual(self.pin.place, 'In CTD Winch')
        self.assertFalse(self.sheave_cell.moves.exists())
        # Swapping: take the pin out, then the sheave is free
        self.client.post(f"{reverse('loadcellmove_add')}?load_cell={self.pin.pk}&remove=1",
                         {'date': '2026-12-02', 'state': 'not_in_use'})
        self.assertEqual(self.install(self.sheave_cell, sheave=self.block, day='2026-12-02').status_code, 302)
        self.assertEqual(self.ctd.load_cells_on(), [self.sheave_cell])
        self.assertNotIn(f'sheave:{self.block.pk}', offered(load_cell=LoadCell.objects.create(name='Spare').pk))
        # Nothing free: the form says so
        self.install(self.pin, self.trawl, day='2026-12-02')
        self.assertContains(self.client.get(reverse('loadcellmove_add')), 'Every winch is measured by a load cell')
        # Only the latest move of a load cell can be undone; a move before the latest is refused
        first = self.pin.moves.order_by('id').first()
        self.assertEqual(self.client.post(reverse('loadcellmove_delete', args=[first.pk])).status_code, 409)
        response = self.client.post(f"{reverse('loadcellmove_add')}?load_cell={self.sheave_cell.pk}&remove=1",
                                    {'date': '2026-12-01', 'state': 'not_in_use'})
        self.assertContains(response, 'has a move recorded on 2026-12-02, after this date.')

    def test_an_instrumented_sheave_cant_go_onto_a_measured_winch(self):
        self.install(self.sheave_cell, sheave=self.block)
        self.install(self.pin, self.trawl, day='2026-12-02')
        response = self.client.post(reverse('sheavemove_add'), {
            'date': '2026-12-03', 'sheave': self.block.pk, 'winch': self.trawl.pk, 'position': 1})
        self.assertContains(response, 'A-frame block has Block pin (B-7) in it, and Trawl Winch is measured by '
                                      'Level wind pin (P-1) on that date. Take one of them out first.')

    def test_calibrations_follow_the_load_cell(self):
        from .models import Calibration
        from .reports import maintenance_due
        from .views import cast_alarm_setpoint
        self.install(self.sheave_cell, sheave=self.block, day='2026-06-01')
        Calibration.objects.create(winch=self.ctd, load_cell=self.sheave_cell, date=date(2026, 7, 1), alarmsetpoint=3500)
        self.assertEqual(self.ctd.calibrations_on().get().alarmsetpoint, 3500)
        # The sheave, and its load cell, move to the trawl winch: the calibration goes too
        SheaveMove.objects.create(sheave=self.block, winch=self.trawl, position=1, date=date(2026, 12, 5))
        self.assertEqual(self.trawl.calibrations_on().get().alarmsetpoint, 3500)
        self.assertFalse(self.ctd.calibrations_on().exists())
        due = {(i.kind, i.subject): i for i in maintenance_due(today=date(2026, 12, 12))}
        self.assertEqual(due[('Calibration', 'Trawl Winch')].last, date(2026, 7, 1))
        self.assertIsNone(due[('Calibration', 'CTD Winch')].last)
        # A cast on the CTD winch before the move used it
        cast = Cast.objects.create(winch=self.ctd, startdate=datetime(2026, 12, 1, 10))
        self.assertEqual(cast_alarm_setpoint(cast), 3500)

    def test_worksheet_fills_in_the_measuring_load_cell(self):
        from .models import Calibration
        wire = Wire.objects.create(nsfid='NSF-1')
        WireLocation.objects.create(wireid=wire, winch=self.ctd, date=date(2026, 6, 1))
        self.install(self.pin, self.ctd, day='2026-06-01')
        self.client.post(reverse('calibrationworksheet'), {'date': '2026-12-01', 'wire': wire.pk, 'operator': op()})
        self.assertEqual(Calibration.objects.get().load_cell, self.pin)

    def test_rvss_names_the_measuring_point(self):
        from .rvss_checks import monitoring
        self.ctd.tension_monitoring_system = 'LCI-90i'
        self.install(self.sheave_cell, sheave=self.block, day='2026-06-01')
        self.assertEqual(monitoring(self.ctd, date(2026, 11, 20)).system,
                         'LCI-90i, load cell Block pin (B-7), in sheave A-frame block (position 1)')

    def test_list_page_and_record_checks(self):
        from .models import LoadCellMove
        self.install(self.pin, self.ctd, day='2026-06-01')
        page = self.client.get(reverse('loadcelllist')).content.decode()
        self.assertIn('Load cells</a>', page)  # an Equipment tab
        self.assertIn(f'In <a href="{reverse("winchdetail", args=[self.ctd.pk])}">CTD Winch</a>', page)
        detail = self.client.get(reverse('loadcelldetail', args=[self.pin.pk])).content.decode()
        self.assertIn('Since 2026-06-01', detail)
        # Two measuring the CTD winch at once, entered directly as an old record might be
        LoadCellMove.objects.create(load_cell=self.sheave_cell, sheave=self.block, date=date(2026, 12, 5))
        Cast.objects.create(winch=self.trawl, startdate=datetime(2026, 12, 6, 10))
        checks = self.client.get(reverse('record_checks')).content.decode()
        self.assertIn('Load cells measuring it at once', checks)
        self.assertIn('2026-12-05', checks)
        self.assertIn('1 cast</strong> on a winch with no load cell', checks)


class MoveFormsStartWhereItIsTests(TestCase):
    """Moving a sheave or a load cell starts from where it is now, not from storage."""

    def setUp(self):
        from .models import LoadCell, LoadCellMove
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.sheave = Sheave.objects.create(name='A-frame block', tread_diameter=24)
        SheaveMove.objects.create(sheave=self.sheave, winch=self.winch, position=2, date=date(2026, 6, 1))
        self.cell = LoadCell.objects.create(name='Block pin')
        LoadCellMove.objects.create(load_cell=self.cell, sheave=self.sheave, date=date(2026, 6, 1))

    def test_move_sheave_starts_on_its_winch(self):
        response = self.client.get(reverse('sheavemove_add'), {'sheave': self.sheave.pk})
        form = response.context['form']
        self.assertEqual((form['sheave'].value(), form['winch'].value(), form['position'].value()),
                         (self.sheave.pk, self.winch.pk, 2))
        self.assertContains(response, 'Now: CTD Winch, position 2.')
        # Removing it has no winch to choose
        form = self.client.get(reverse('sheavemove_add'), {'sheave': self.sheave.pk, 'remove': 1}).context['form']
        self.assertNotIn('winch', form.fields)

    def test_move_load_cell_starts_in_its_sheave(self):
        response = self.client.get(reverse('loadcellmove_add'), {'load_cell': self.cell.pk})
        self.assertTrue(response.context['form'].fields['load_cell'].disabled)
        self.assertContains(response, 'Now: In sheave A-frame block.')
        form = self.client.get(reverse('loadcellmove_add'), {'load_cell': self.cell.pk, 'remove': 1}).context['form']
        self.assertNotIn('place', form.fields)


class SheaveInsertTests(TestCase):
    """Assigning a sheave to a taken position moves that sheave and those after it down one,
    once the moves are confirmed."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.block = Sheave.objects.create(name='A-frame block', tread_diameter=24)
        self.fairlead = Sheave.objects.create(name='Fairlead', tread_diameter=18)
        SheaveMove.objects.create(sheave=self.block, winch=self.winch, position=1, date=date(2026, 6, 1))
        SheaveMove.objects.create(sheave=self.fairlead, winch=self.winch, position=2, date=date(2026, 6, 1))
        self.new = Sheave.objects.create(name='Level wind sheave', tread_diameter=16)
        self.url = f"{reverse('sheavemove_add')}?winch={self.winch.pk}"

    def assign(self, position=1, **more):
        return self.client.post(self.url, {'date': '2026-12-13', 'sheave': self.new.pk, 'position': position, **more})

    def test_a_taken_position_lists_the_moves_and_saves_them_once_confirmed(self):
        response = self.assign()
        self.assertContains(response, 'Saving will record 3 moves:')
        self.assertContains(response, 'Move Fairlead on CTD Winch from position 2 to 3.')
        self.assertContains(response, 'Move A-frame block on CTD Winch from position 1 to 2.')
        self.assertContains(response, 'Put Level wind sheave on CTD Winch at position 1.')
        self.assertFalse(SheaveMove.objects.filter(sheave=self.new).exists())
        token = response.context['form'].confirm_token
        # Confirming other moves (another position) doesn't count
        self.assertEqual(self.assign(position=2, confirm=token).status_code, 200)
        self.assertRedirects(self.assign(confirm=token), reverse('winchdetail', args=[self.winch.pk]),
                             fetch_redirect_response=False)
        self.assertEqual([(s.name, s.position) for s in self.winch.sheave_train()],
                         [('Level wind sheave', 1), ('A-frame block', 2), ('Fairlead', 3)])
        self.assertEqual(self.fairlead.current_move.notes, 'Moved down one for Level wind sheave.')
        self.assertEqual([s.name for s in self.winch.sheave_train(date(2026, 12, 12))], ['A-frame block', 'Fairlead'])

    def test_a_free_position_saves_at_once_and_edits_change_only_the_date_and_notes(self):
        self.assertEqual(self.assign(position=3).status_code, 302)
        self.assertEqual([s.position for s in self.winch.sheave_train()], [1, 2, 3])
        edit = self.client.get(reverse('sheavemove_edit', args=[self.new.current_move.pk])).context['form']
        self.assertEqual({n for n, f in edit.fields.items() if not f.disabled}, {'date', 'notes'})

    def test_the_winch_is_locked_on_its_page_and_history_is_added_to_at_the_end(self):
        self.assertTrue(self.client.get(self.url).context['form'].fields['winch'].disabled)
        other = Winch.objects.create(name='Trawl Winch')
        self.client.post(self.url, {'date': '2026-12-13', 'sheave': self.new.pk, 'winch': other.pk, 'position': 3})
        self.assertEqual(self.new.current_move.winch, self.winch)  # the posted winch is ignored
        response = self.client.post(f"{reverse('sheavemove_add')}?sheave={self.fairlead.pk}&remove=1",
                                    {'date': '2026-12-01', 'state': 'not_in_use'})
        self.assertContains(response, 'CTD Winch has a move recorded on 2026-12-13, after this date.')
        # Only the latest move of a sheave can be undone
        first = SheaveMove.objects.get(sheave=self.block)
        self.assertEqual(self.client.post(reverse('sheavemove_delete', args=[first.pk])).status_code, 409)
        self.assertEqual(self.client.post(reverse('sheavemove_delete', args=[self.new.current_move.pk])).status_code, 200)


class SheaveSwapTests(TestCase):
    """The winch page's arrows swap a sheave with its neighbour in the train, as of today."""

    def setUp(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.block = Sheave.objects.create(name='A-frame block', tread_diameter=24)
        self.fairlead = Sheave.objects.create(name='Fairlead', tread_diameter=18)
        self.roller = Sheave.objects.create(name='Roller', tread_diameter=12)
        for sheave, position in ((self.block, 1), (self.fairlead, 2), (self.roller, 4)):
            SheaveMove.objects.create(sheave=sheave, winch=self.winch, position=position, date=date(2026, 6, 1))
        self.url = reverse('sheave_swap', args=[self.winch.pk])

    def train(self, when=None):
        return [(s.name, s.position) for s in self.winch.sheave_train(when)]

    def test_arrows_swap_neighbours_and_keep_their_positions(self):
        page = self.client.get(reverse('winchdetail', args=[self.winch.pk])).content.decode()
        self.assertIn('aria-label="Swap A-frame block with the sheave before it"\n                                        disabled', page)
        response = self.client.post(self.url, {'sheave': self.block.pk, 'direction': 'down'}, follow=True)
        self.assertContains(response, 'Swapped A-frame block (now position 2) and Fairlead (now position 1).')
        self.assertEqual(self.train(), [('Fairlead', 1), ('A-frame block', 2), ('Roller', 4)])
        # A gap in the numbering is kept: the roller and the block swap 2 and 4
        self.client.post(self.url, {'sheave': self.roller.pk, 'direction': 'up'})
        self.assertEqual(self.train(), [('Fairlead', 1), ('Roller', 2), ('A-frame block', 4)])
        self.assertEqual(self.block.current_move.notes, 'Swapped with Roller.')
        self.assertEqual(self.block.current_move.date, date.today())
        self.assertEqual(self.train(date(2026, 6, 2)), [('A-frame block', 1), ('Fairlead', 2), ('Roller', 4)])

    def test_nothing_before_the_first_or_after_the_last(self):
        before = SheaveMove.objects.count()
        response = self.client.post(self.url, {'sheave': self.block.pk, 'direction': 'up'}, follow=True)
        self.assertContains(response, "That sheave can&#x27;t move that way")
        self.client.post(self.url, {'sheave': self.roller.pk, 'direction': 'down'})
        self.assertEqual(SheaveMove.objects.count(), before)
        self.assertEqual(self.client.get(self.url).status_code, 405)


class LoadCellMigrationTests(TransactionTestCase):
    """Migration 0040 gives each winch a load cell, with its calibrations (#26)."""

    def test_each_winch_gets_a_load_cell_with_its_calibrations(self):
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        before, after = [('wwdb', '0039_sheave_equipment')], [('wwdb', '0040_load_cells')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            old = executor.loader.project_state(before).apps
            winch = old.get_model('wwdb', 'Winch').objects.create(name='CTD Winch')
            old.get_model('wwdb', 'Calibration').objects.create(winch=winch, date=date(2026, 7, 1))
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            new = executor.loader.project_state(after).apps
            cell = new.get_model('wwdb', 'LoadCell').objects.get(name='Load cell (CTD Winch)')
            move = new.get_model('wwdb', 'LoadCellMove').objects.get(load_cell=cell)
            self.assertEqual((move.winch_id, move.sheave_id, move.date), (winch.pk, None, None))
            self.assertEqual(new.get_model('wwdb', 'Calibration').objects.get().load_cell_id, cell.pk)
        finally:
            executor = MigrationExecutor(connection)
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())


class EnvDistTests(SimpleTestCase):
    """.env.dist lists every variable WireLog reads, and only those."""

    ROOT = Path(__file__).resolve().parent.parent

    def dist(self):
        lines = (self.ROOT / '.env.dist').read_text().splitlines()
        return {line.split('=', 1)[0]: line.split('=', 1)[1] for line in lines
                if '=' in line and not line.startswith('#')}

    def read_by_code(self):
        names = set()
        python = r"""(?:env(?:_bool|_int|_float|_list|_path|_optional_path)?|os\.getenv|environ\.get)\(\s*['"]([A-Z][A-Z0-9_]+)['"]"""
        for path in [self.ROOT / 'wwdb_proj' / 'settings.py', self.ROOT / 'listen_write.py',
                     self.ROOT / 'service_status_reporter.py', self.ROOT / 'systemd' / 'gunicorn.conf.py',
                     *(self.ROOT / 'wwdb').rglob('*.py')]:
            if path.name != 'tests.py':
                names |= set(re.findall(python, path.read_text()))
        for name in ('compose.yaml', 'compose.prod.yaml'):
            names |= set(re.findall(r'\$\{([A-Z][A-Z0-9_]+)', (self.ROOT / name).read_text()))
        # Read by Django's process setup, gunicorn and docker compose themselves, not by WireLog
        return names - {'DJANGO_SETTINGS_MODULE'} | {'GUNICORN_CMD_ARGS', 'COMPOSE_FILE'}

    def test_every_variable_is_listed_and_every_listed_one_is_read(self):
        listed, read = set(self.dist()), self.read_by_code()
        self.assertEqual(read - listed, set(), 'read by the code but missing from .env.dist')
        self.assertEqual(listed - read, set(), 'in .env.dist but read by nothing')

    def test_the_listed_values_are_the_defaults(self):
        """Copying .env.dist as it is changes nothing: its values are the code's defaults."""
        dist = self.dist()
        for name in ('DJANGO_SECRET_KEY', 'MYSQL_PASSWORD', 'MYSQL_ROOT_PASSWORD'):
            self.assertEqual(dist[name], '', f'{name} is left for setup.sh to fill in')
        listed, defaults = fresh_from(dist), fresh_from({})
        for name in ('ALLOWED_HOSTS', 'DEBUG', 'CSRF_COOKIE_SECURE', 'SESSION_COOKIE_AGE', 'TIME_ZONE',
                     'LANGUAGE_CODE', 'LOGGING', 'DATABASES', 'WINCH_DATA_DB', 'WIRELOG_LOGGER_RELOAD_SECONDS',
                     'WIRELOG_CLOCK_WARN_SECONDS', 'WIRELOG_LIVE_STALE_SECONDS', 'WIRELOG_LIVE_TRACE_MINUTES',
                     'WIRELOG_CHART_MAX_DAYS', 'WIRELOG_CHART_QUERY_SECONDS', 'OPENVDM_TIMEOUT'):
            with self.subTest(setting=name):
                self.assertEqual(getattr(listed, name), getattr(defaults, name))
        self.assertFalse(hasattr(listed, 'SECURE_PROXY_SSL_HEADER'))
        self.assertEqual(listed.DATABASES['default']['NAME'], self.ROOT / 'persistent' / 'winchdb.db')
        # Except the allowed origins: setup.sh adds the server's address to both lists
        self.assertEqual(listed.CSRF_TRUSTED_ORIGINS, ['http://localhost:8001', 'http://127.0.0.1:8001'])

    def test_blank_means_the_default_and_values_are_read(self):
        settings = fresh_from({'DJANGO_SECRET_KEY': 'x', 'DJANGO_ALLOWED_HOSTS': ' wl.ship, 10.0.0.5 ',
                               'DJANGO_SECURE_COOKIES': 'true', 'DJANGO_BEHIND_HTTPS_PROXY': 'yes',
                               'WIRELOG_CHART_MAX_DAYS': '', 'WIRELOG_SQLITE_PATH': '/data/w.db',
                               'DJANGO_LOG_FILE': 'persistent/wirelog.log', 'OPENVDM_TIMEOUT': '2.5'})
        self.assertEqual(settings.ALLOWED_HOSTS, ['wl.ship', '10.0.0.5'])
        relative = fresh_from({'DJANGO_SECRET_KEY': 'x', 'WIRELOG_CRUISE_PACKAGE_DIR': 'persistent/cruise_package',
                               'WIRELOG_NAV_ONE_MINUTE_PATH': '/mnt/cruisedata/{cruise}/OpenVDM/NAV_QA'})
        self.assertEqual(relative.WIRELOG_CRUISE_PACKAGE_DIR, str(self.ROOT / 'persistent' / 'cruise_package'))
        self.assertEqual(relative.WIRELOG_NAV_ONE_MINUTE_PATH, '/mnt/cruisedata/{cruise}/OpenVDM/NAV_QA')
        self.assertEqual(relative.WIRELOG_REPORT_THEME_PATH, '')  # blank: off
        self.assertTrue(settings.CSRF_COOKIE_SECURE and settings.SESSION_COOKIE_SECURE)
        self.assertEqual(settings.SECURE_PROXY_SSL_HEADER, ('HTTP_X_FORWARDED_PROTO', 'https'))
        self.assertEqual(settings.WIRELOG_CHART_MAX_DAYS, 14)
        self.assertEqual(str(settings.DATABASES['default']['NAME']), '/data/w.db')
        self.assertEqual(settings.LOGGING['handlers']['file']['filename'], self.ROOT / 'persistent' / 'wirelog.log')
        self.assertEqual(settings.OPENVDM_TIMEOUT, 2.5)


def DEFAULT_THEME_PRIMARY():
    from winch_data_processing.theme import DEFAULT_THEME
    return DEFAULT_THEME.colors.primary


class InstallationSettingsTests(TestCase):
    """OpenVDM and the shared files are set in .env and shown, read-only, on Setup › Vessel."""

    def test_integrations_show_openvdm_and_only_the_vessel_is_edited(self):
        from . import openvdm
        from .forms import SiteSettingsForm
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.assertEqual(list(SiteSettingsForm().fields), ['vessel_name', 'institution', 'contact_email'])
        # Not set up
        with self.settings(OPENVDM_URL='', WIRELOG_CRUISE_PACKAGE_DIR=''):
            page = self.client.get(reverse('integrations')).content.decode()
        self.assertIn('Not set up', page)
        self.assertEqual(page[:page.index('>Grafana Live</h2>')].count('Not set<'), 2)  # OpenVDM's card
        # Set, but OpenVDM doesn't answer and the package folder isn't there
        with self.settings(OPENVDM_URL='http://openvdm.local', WIRELOG_CRUISE_PACKAGE_DIR='/nowhere/package'), \
                patch('wwdb.views.openvdm.current_cruise', side_effect=openvdm.OpenVDMError('no answer.')):
            page = self.client.get(reverse('integrations')).content.decode()
        self.assertIn('<code>http://openvdm.local</code>', page)
        self.assertIn('<code class="small">WIRELOG_CRUISE_PACKAGE_DIR</code>', page)
        self.assertIn('>Problem</span>', page)
        self.assertIn('Can&#x27;t be reached: no answer.', page)
        self.assertIn('Not found.', page)
        self.assertNotIn('name="openvdm_url"', page)
        # In place: it answers with its current cruise
        with self.settings(OPENVDM_URL='http://openvdm.local', WIRELOG_CRUISE_PACKAGE_DIR=''), \
                patch('wwdb.views.openvdm.current_cruise', return_value=openvdm.OpenVDMCruise(number='AB2601')):
            page = self.client.get(reverse('integrations')).content.decode()
        self.assertIn('>In place</span>', page)
        self.assertIn('its current cruise is AB2601', page)


def fresh_from(environ):
    """wwdb_proj.settings as it would read with exactly `environ` for its variables (the
    process's own are set aside, and .env isn't loaded). The live settings are untouched."""
    import importlib.util
    path = Path(__file__).resolve().parent.parent / 'wwdb_proj' / 'settings.py'
    names = set(re.findall(r"env\w*\(\s*'([A-Z][A-Z0-9_]+)'", path.read_text()))
    spec = importlib.util.spec_from_file_location('settings_under_test', path)
    module = importlib.util.module_from_spec(spec)
    saved = {name: os.environ.pop(name) for name in names if name in os.environ}
    try:
        with patch.dict(os.environ, environ), patch('dotenv.load_dotenv'):
            spec.loader.exec_module(module)
    finally:
        os.environ.update(saved)
    return module


# ------------------------------------------------------------------------------------------
# The UI rework (December 2026): tests held back while the design settled.
# ------------------------------------------------------------------------------------------

class HomeBoardTests(TestCase):
    """The home page's board (home_board.py): the cruise, the latest casts and what needs
    attention, and the ?display=1 view for a monitor."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.ctd = Winch.objects.create(name='CTD Winch')
        self.cruise = Cruise.objects.create(number='AB2601', startdate=date(2026, 12, 10), enddate=date(2026, 12, 20))

    def cast(self, day, winch=None, **more):
        start = datetime.combine(day, datetime.min.time()).replace(hour=10)
        return Cast.objects.create(winch=winch or self.ctd, startdate=start, enddate=start + timedelta(hours=1), **more)

    def test_cruise_panel_during_and_between_cruises(self):
        from .home_board import cruise_panel
        trawl = Winch.objects.create(name='Trawl Winch')
        self.cast(date(2026, 12, 11)); self.cast(date(2026, 12, 12)); self.cast(date(2026, 12, 12), trawl)
        self.cast(date(2026, 12, 1))  # before the cruise
        panel = cruise_panel(today=date(2026, 12, 12))
        self.assertEqual((panel.cruise, panel.day, panel.days, panel.total), (self.cruise, 3, 11, 3))
        self.assertEqual(panel.by_winch, [('CTD Winch', 2), ('Trawl Winch', 1)])
        upcoming = Cruise.objects.create(number='AB2602', startdate=date(2027, 1, 10), enddate=date(2027, 1, 20))
        panel = cruise_panel(today=date(2026, 12, 25))
        self.assertIsNone(panel.cruise)
        self.assertEqual((panel.last, panel.next), (self.cruise, upcoming))

    def test_recent_casts_are_the_cruises_ended_ones(self):
        from .home_board import recent_casts
        inside, outside = self.cast(date(2026, 12, 11)), self.cast(date(2026, 12, 1))
        Cast.objects.create(winch=self.ctd, startdate=datetime(2026, 12, 12, 9))  # still open
        self.assertEqual(recent_casts(self.cruise), [inside])
        self.assertEqual(recent_casts(), [inside, outside])

    def test_attention_lists_what_needs_a_tech_worst_first(self):
        from .home_board import attention
        auto = WinchOperator.automatic()
        self.cast(date(2026, 12, 11), startoperator=auto, endoperator=auto)  # to fill in
        self.cast(date(2026, 12, 12), flagforreview=True, cast_id='CTD002')
        wire = Wire.objects.create(nsfid='WP-1', status=True)
        Lubrication.objects.create(wire=wire, date=date(2025, 6, 1))  # a year and more ago
        with patch('wwdb.home_board.record_check_counts', return_value={'cast_problems': 2}):
            items = attention(self.cruise, today=date(2026, 12, 12))
            texts = [item.text for item in items]
            self.assertIn('1 automatic cast to fill in (cast ID, operators or deployment type)', texts)
            self.assertIn('1 cast flagged for review this cruise', texts)
            self.assertTrue(any(t.startswith('Lubrication overdue: WP-1') for t in texts))
            self.assertIn('Record checks: 2 casts credited to the wrong tension member', texts)
            # Danger first
            levels = [item.level for item in items]
            self.assertEqual(levels, sorted(levels, key=lambda level: level != 'danger'))
            # A service down, or the logger stopped, comes first of all
            first = attention(self.cruise, inactive_services=('MySQL',), today=date(2026, 12, 12))[0]
            self.assertEqual((first.text, first.url), ('Not running: MySQL', reverse('servicestatus')))
            first = attention(self.cruise, logger_running=False, today=date(2026, 12, 12))[0]
            self.assertEqual(first.url, reverse('logging_status'))

    def test_home_page_and_its_panels_are_public(self):
        response = self.client.get(reverse('home_panels'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Needs attention')
        self.assertContains(response, 'Latest casts')

    def test_display_view_is_for_a_monitor(self):
        plain = self.client.get(reverse('home')).content.decode()
        kiosk = self.client.get(reverse('home'), {'display': 1}).content.decode()
        self.assertNotIn('navigator.wakeLock', plain)
        self.assertIn('navigator.wakeLock', kiosk)
        self.assertRegex(kiosk, r'<body class="[^"]*\bkiosk\b')
        self.assertNotRegex(plain, r'<body class="[^"]*\bkiosk\b')


class LiveCardsTests(TestCase):
    """Live: a card per winch, each of which can be minimized (remembered in the browser)."""

    def test_live_page_cards_can_be_minimized(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        winch = Winch.objects.create(name='Winch 1', status=True)
        UDPStream.objects.create(winch=winch, port=50001, enabled=True)
        page = self.client.get(reverse('live_dashboard')).content.decode()
        self.assertIn(f'id="winch-{winch.pk}"', page)
        self.assertIn('live-toggle', page)
        self.assertIn("'wirelog.live.minimized'", page)


class ChangeStateTests(TestCase):
    """One Change state dialog for tension members, sheaves and load cells (action=change):
    the State chosen decides the move, and asks only for what that state needs."""

    def setUp(self):
        from .models import LoadCell
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.winch = Winch.objects.create(name='Spare Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        self.sheave = Sheave.objects.create(name='Block', tread_diameter=24)
        self.cell = LoadCell.objects.create(name='Pin')

    def wire_change(self, **data):
        url = reverse('wirelocationadd') + f'?wire={self.wire.pk}&action=change'
        return self.client.post(url, {'date': '2026-12-05', 'operator': op(), 'wireid': self.wire.pk, **data})

    def test_pages_have_one_change_state_button(self):
        for name, pk, query in (('wiredetail', self.wire.pk, f'?wire={self.wire.pk}&amp;action=change'),
                                ('sheavedetail', self.sheave.pk, f'?sheave={self.sheave.pk}&amp;action=change'),
                                ('loadcelldetail', self.cell.pk, f'?load_cell={self.cell.pk}&amp;action=change')):
            with self.subTest(name):
                page = self.client.get(reverse(name, args=[pk])).content.decode()
                self.assertIn(query, page)
                self.assertIn('Change state</button>', page)
                for old in ('Take out', 'Put on a winch', 'Storage drum</button>'):
                    self.assertNotIn(old, page)

    def test_the_dialog_offers_every_state(self):
        form = self.client.get(reverse('wirelocationadd') + f'?wire={self.wire.pk}&action=change').context['form']
        self.assertEqual([value for value, _ in form.fields['state'].choices if value],
                         ['in_use', 'not_in_use', 'shore_side', 'out_for_service', 'retired'])
        self.assertEqual(form.fields['winch'].show_when, 'state=in_use')

    def test_tension_member_states(self):
        # In use needs a winch
        response = self.wire_change(state='in_use')
        self.assertFormError(response.context['form'], 'winch', 'Choose where it goes.')
        self.assertEqual(self.wire_change(state='in_use', winch=self.winch.pk).status_code, 302)
        self.assertEqual(self.wire.active_winch, self.winch)
        # Out for service needs who sent it
        response = self.wire_change(state='out_for_service', winch=self.winch.pk)
        self.assertTrue(response.context['form'].has_error('sent_by'))
        # Into storage, a winch left in the hidden field is dropped
        self.assertEqual(self.wire_change(date='2026-12-06', state='shore_side', winch=self.winch.pk).status_code, 302)
        self.assertIsNone(self.wire.active_winch)
        self.assertEqual(self.wire.state.code, 'shore_side')
        self.assertEqual(self.wire_change(date='2026-12-07', state='retired').status_code, 302)
        self.assertTrue(self.wire.state.is_retired)
        # A retired one has no Change state
        page = self.client.get(reverse('wiredetail', args=[self.wire.pk])).content.decode()
        self.assertNotIn('action=change', page)

    def test_sheave_and_load_cell_states(self):
        url = reverse('sheavemove_add') + f'?sheave={self.sheave.pk}&action=change'
        response = self.client.post(url, {'date': '2026-12-05', 'sheave': self.sheave.pk, 'state': 'in_use'})
        self.assertTrue(response.context['form'].has_error('winch'))
        self.assertEqual(self.client.post(url, {'date': '2026-12-05', 'sheave': self.sheave.pk, 'state': 'in_use',
                                                'winch': self.winch.pk, 'position': 1}).status_code, 302)
        self.assertEqual(self.sheave.state.code, 'in_use')
        url = reverse('loadcellmove_add') + f'?load_cell={self.cell.pk}&action=change'
        response = self.client.post(url, {'date': '2026-12-05', 'load_cell': self.cell.pk, 'state': 'in_use'})
        self.assertTrue(response.context['form'].has_error('place'))
        self.assertEqual(self.client.post(url, {'date': '2026-12-05', 'load_cell': self.cell.pk,
                                                'state': 'shore_side'}).status_code, 302)
        self.assertEqual(self.cell.state.code, 'shore_side')


class MaintenanceRecordPageTests(TestCase):
    """Maintenance lists: the date opens the record's page (maintenance/recorddetail.html),
    with every field labelled, Edit in its Details header and Delete at the top for admins."""

    def setUp(self):
        from .models import CutbackRetermination
        self.admin = User.objects.create_superuser('admin', password='x')
        self.client.force_login(self.admin)
        self.winch = Winch.objects.create(name='CTD Winch')
        self.wire = Wire.objects.create(nsfid='0043')
        self.cut = CutbackRetermination.objects.create(wire=self.wire, date=date(2026, 12, 1), wetendtag=8000,
                                                       notes='Routine')
        self.test = Breaktest.objects.create(wire=self.wire, date=date(2026, 12, 2), testedbreakingload=20000)
        self.lube = Lubrication.objects.create(wire=self.wire, date=date(2026, 12, 3), lubelength=500)
        self.first = WireLocation.objects.create(wireid=self.wire, date=date(2026, 12, 1), winch=self.winch)
        self.last = WireLocation.objects.create(wireid=self.wire, date=date(2026, 12, 4), state='shore_side')

    def test_lists_link_the_date_and_the_names(self):
        wire_page = reverse('wiredetail', args=[self.wire.pk])
        for listing, detail, pk in (('cutbackreterminationlist', 'cutbackreterminationdetail', self.cut.pk),
                                    ('breaktestlist', 'breaktestdetail', self.test.pk),
                                    ('lubricationlist', 'lubricationdetail', self.lube.pk),
                                    ('wirelocationlist', 'wirelocationdetail', self.last.pk)):
            with self.subTest(listing):
                page = self.client.get(reverse(listing)).content.decode()
                self.assertIn(f'<a href="{reverse(detail, args=[pk])}">', page)
                self.assertIn(f'<a href="{wire_page}">0043</a>', page)
                self.assertNotIn('Actions</th>', page)
        transfers = self.client.get(reverse('wirelocationlist')).content.decode()
        self.assertIn(f'<a href="{reverse("winchdetail", args=[self.winch.pk])}">', transfers)  # From
        self.assertIn('First transfer', transfers)

    def test_record_pages(self):
        for detail, edit, delete, pk, shown in (
                ('cutbackreterminationdetail', 'cutbackreterminationedit', 'cutbackreterminationdelete', self.cut.pk, '8000 m'),
                ('breaktestdetail', 'breaktestedit', 'breaktestdelete', self.test.pk, '20000 lbf'),
                ('lubricationdetail', 'lubricationedit', 'lubricationdelete', self.lube.pk, '500 m')):
            with self.subTest(detail):
                page = self.client.get(reverse(detail, args=[pk])).content.decode()
                self.assertIn(shown, page)
                self.assertIn(f'data-form-url="{reverse(edit, args=[pk])}"', page)
                self.assertIn(f'data-url="{reverse(delete, args=[pk])}"', page)
                details = page[page.index('>Details</h2>'):]
                self.assertIn('data-form-url', details[:400])  # Edit in the Details header

    def test_only_the_latest_transfer_can_be_undone(self):
        latest = self.client.get(reverse('wirelocationdetail', args=[self.last.pk])).content.decode()
        self.assertIn(reverse('wirelocationdelete', args=[self.last.pk]), latest)
        self.assertIn('Undo this transfer?', latest)
        earlier = self.client.get(reverse('wirelocationdetail', args=[self.first.pk])).content.decode()
        self.assertNotIn(reverse('wirelocationdelete', args=[self.first.pk]), earlier)
        self.assertIn('Only the latest move can be undone', earlier)  # why not
        self.assertIn('Nowhere (its first transfer)', earlier)

    def test_operators_see_the_page_without_delete(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        page = self.client.get(reverse('breaktestdetail', args=[self.test.pk])).content.decode()
        self.assertNotIn(reverse('breaktestdelete', args=[self.test.pk]), page)
        self.assertIn(reverse('breaktestedit', args=[self.test.pk]), page)

    def test_calibration_page_has_delete(self):
        from .models import Calibration
        cal = Calibration.objects.create(date=date(2026, 12, 1))
        page = self.client.get(reverse('calibrationdetail', args=[cal.pk])).content.decode()
        self.assertIn(f'data-url="{reverse("calibrationdelete", args=[cal.pk])}"', page)
        self.assertEqual(self.client.post(reverse('calibrationdelete', args=[cal.pk])).status_code, 302)
        self.assertFalse(Calibration.objects.filter(pk=cal.pk).exists())


class EditDialogDeleteTests(TestCase):
    """Shallow lists and move rows: the name or date opens the edit dialog, whose footer has
    Delete (or Undo, for the latest move) for admins (data-delete-url; static/js/edit-modal.js)."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))

    def test_the_dialog_has_a_delete_button(self):
        page = self.client.get(reverse('home')).content.decode()
        self.assertIn('id="editModalDelete" hidden', page)
        self.assertIn('id="editModalDeleteLabel"', page)
        script = (Path(__file__).resolve().parent.parent / 'static' / 'js' / 'edit-modal.js').read_text()
        self.assertIn('dataset.deleteUrl', script)
        self.assertIn('dataset.deleteLabel', script)

    def test_setup_lists_open_the_dialog(self):
        from .models import TerminationType
        pat = WinchOperator.objects.create(name='Pat', status=True)
        wench = WinchOperator.automatic()
        net = DeploymentType.objects.create(name='Bongo Net', status=False)
        mech = TerminationType.objects.create(name='Mechanical')
        for listing, edit, delete, pk in (('operatorlist', 'operatortableedit', 'operatortabledelete', pat.pk),
                                          ('deploymentlist', 'deploymenttableedit', 'deploymenttabledelete', net.pk),
                                          ('terminationtypelist', 'terminationtypeedit', 'terminationtypedelete', mech.pk)):
            with self.subTest(listing):
                page = self.client.get(reverse(listing)).content.decode()
                self.assertIn(f'data-form-url="{reverse(edit, args=[pk])}"', page)
                self.assertIn(f'data-delete-url="{reverse(delete, args=[pk])}"', page)
                self.assertNotIn('Actions</th>', page)
        operators = self.client.get(reverse('operatorlist')).content.decode()
        self.assertNotIn(reverse('operatortabledelete', args=[wench.pk]), operators)
        self.assertIn('<span class="badge badge-success">Active</span>', operators)
        self.assertIn('<span class="badge badge-secondary">Inactive</span>',
                      self.client.get(reverse('deploymentlist')).content.decode())

    def test_deleting_from_the_dialog_refuses_what_is_in_use(self):
        pat = WinchOperator.objects.create(name='Pat', status=True)
        Cast.objects.create(winch=Winch.objects.create(name='W'), startdate=datetime(2026, 12, 1, 10), startoperator=pat)
        response = self.client.post(reverse('operatortabledelete', args=[pat.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertIn('cannot be deleted', response.json()['message'])
        unused = WinchOperator.objects.create(name='Sam', status=True)
        self.assertEqual(self.client.post(reverse('operatortabledelete', args=[unused.pk])).status_code, 200)

    def test_move_rows_offer_undo_on_the_latest_only(self):
        winch = Winch.objects.create(name='CTD Winch')
        block = Sheave.objects.create(name='Block', tread_diameter=24)
        older = SheaveMove.objects.create(sheave=block, winch=winch, position=1, date=date(2026, 6, 1))
        latest = SheaveMove.objects.create(sheave=block, date=date(2026, 12, 1), state='not_in_use')
        page = self.client.get(reverse('sheavedetail', args=[block.pk])).content.decode()
        self.assertIn(reverse('sheavemove_edit', args=[older.pk]), page)
        self.assertIn(f'data-delete-url="{reverse("sheavemove_delete", args=[latest.pk])}" data-delete-label="Undo"', page)
        self.assertNotIn(reverse('sheavemove_delete', args=[older.pk]), page)
        self.client.force_login(User.objects.create_user('operator', password='x'))
        page = self.client.get(reverse('sheavedetail', args=[block.pk])).content.decode()
        self.assertNotIn(reverse('sheavemove_edit', args=[older.pk]), page)

    def test_winch_streams_and_state_history_open_the_dialog(self):
        from .models import WinchMove
        winch = Winch.objects.create(name='CTD Winch')
        stream = UDPStream.objects.create(winch=winch, port=50001, enabled=True)
        move = WinchMove.objects.create(winch=winch, date=date(2026, 12, 1), state='not_in_use')
        page = self.client.get(reverse('winchdetail', args=[winch.pk])).content.decode()
        self.assertIn(f'data-delete-url="{reverse("udpstream_delete", args=[stream.pk])}"', page)
        self.assertIn(f'data-delete-url="{reverse("winchmove_delete", args=[move.pk])}" data-delete-label="Undo"', page)
        self.assertNotIn('row-actions', page)


class WireTypePageTests(TestCase):
    """Setup › Wire types: the name opens the wire type's page, which lists its tension
    members; one in use can't be deleted."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.rope = WireRopeData.objects.create(name='322 EM', cabletype='electro-mechanical', nominalbreakingload=12000)
        self.wire = Wire.objects.create(nsfid='0043', wirerope=self.rope)

    def test_list_and_page(self):
        page_url = reverse('wireropedetail', args=[self.rope.pk])
        listing = self.client.get(reverse('wireropedatalist')).content.decode()
        self.assertIn(f'<a href="{page_url}">322 EM</a>', listing)
        self.assertIn('Electro-mechanical', listing)
        page = self.client.get(page_url).content.decode()
        self.assertIn('12000 lbf', page)
        self.assertIn(f'<a href="{reverse("wiredetail", args=[self.wire.pk])}">0043</a>', page)
        self.assertIn(f'data-form-url="{reverse("wireropedataedit", args=[self.rope.pk])}"', page)
        # Tension members link to their wire type
        self.assertIn(page_url, self.client.get(reverse('wiredetail', args=[self.wire.pk])).content.decode())
        self.assertIn(page_url, self.client.get(reverse('wirelist')).content.decode())

    def test_missing_cable_type_is_flagged(self):
        bare = WireRopeData.objects.create(name='Unknown')
        self.assertContains(self.client.get(reverse('wireropedetail', args=[bare.pk])),
                            "RVSS Appendix A's tables can't be chosen")

    def test_in_use_is_refused(self):
        response = self.client.post(reverse('wireropedatadelete', args=[self.rope.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(WireRopeData.objects.filter(pk=self.rope.pk).exists())
        spare = WireRopeData.objects.create(name='Spare')
        self.assertEqual(self.client.post(reverse('wireropedatadelete', args=[spare.pk])).status_code, 200)
        self.assertFalse(WireRopeData.objects.filter(pk=spare.pk).exists())


class ReportTabsTests(TestCase):
    """Reports: each tab's Download PDF beside its heading, the columns that fit, and links."""

    def setUp(self):
        self.client.force_login(User.objects.create_user('operator', password='x'))
        self.winch = Winch.objects.create(name='CTD Winch')
        self.wire = Wire.objects.create(nsfid='0043', status=True)
        WireLocation.objects.create(wireid=self.wire, date=date(2026, 12, 1), winch=self.winch)
        self.test = Breaktest.objects.create(wire=self.wire, date=date(2026, 12, 2), testedbreakingload=20000)
        self.lube = Lubrication.objects.create(wire=self.wire, date=date.today() - timedelta(days=30))

    def test_safe_working_tensions_links(self):
        page = self.client.get(reverse('safeworkingtensions')).content.decode()
        self.assertIn(f'<a href="{reverse("winchdetail", args=[self.winch.pk])}">CTD Winch</a>', page)
        self.assertIn(f'<a href="{reverse("wiredetail", args=[self.wire.pk])}">0043</a>', page)
        self.assertIn(f'href="{reverse("safeworkingtensions_file")}">', page)

    def test_since_last_break_test_columns(self):
        page = self.client.get(reverse('since_last_break_test')).content.decode()
        headers = re.findall(r'<th>([^<]+)</th>', page)
        self.assertEqual(headers, ['Tension member', 'Last break test', 'Casts', 'Hours', 'Deepest payout (m)',
                                   'Highest tension (lbs)', 'Lowest factor of safety', 'Factor of safety'])
        self.assertIn(f'<a href="{reverse("breaktestdetail", args=[self.test.pk])}">2026-12-02</a>', page)
        self.assertIn('wrap-headers', page)

    def test_maintenance_due_links_and_pdf(self):
        page = self.client.get(reverse('maintenance_due')).content.decode()
        self.assertIn(f'<a href="{reverse("lubricationdetail", args=[self.lube.pk])}">', page)
        self.assertIn(f'<a href="{reverse("breaktestdetail", args=[self.test.pk])}">', page)
        self.assertIn('?format=pdf">', page)
        pdf = self.client.get(reverse('maintenance_due'), {'format': 'pdf'})
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))

    def test_pdf_cells_on_one_line(self):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from .report_files import fitted_widths, page_layout
        lay = page_layout()
        columns, rows = ['Status', 'Notes'], [['Overdue 105 days', 'Every 24 months']]
        words = fitted_widths(lay, columns, rows)
        whole = fitted_widths(lay, columns, rows, whole_cells=True)
        self.assertGreater(whole[0], words[0])
        self.assertGreaterEqual(whole[0], stringWidth('Overdue 105 days', lay.font, lay.cell.fontSize))
        self.assertAlmostEqual(sum(whole), lay.frame_width)


class SystemStatusTests(TestCase):
    """System: whether the logger and the containers are running, from the status files their
    writers keep fresh; unknown or stopped once a file goes stale (STATUS_STALE_SECONDS)."""

    def setUp(self):
        import json
        import tempfile
        self.json = json
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / 'persistent').mkdir()
        self.winch = Winch.objects.create(name='CTD Winch')
        UDPStream.objects.create(winch=self.winch, port=50001, enabled=True)
        settings = override_settings(BASE_DIR=self.dir)
        settings.enable()
        self.addCleanup(settings.disable)

    def write(self, name, data):
        (self.dir / 'persistent' / name).write_text(self.json.dumps(data))

    def logger(self, age_seconds):
        now = datetime.now()
        when = (now - timedelta(seconds=age_seconds)).isoformat()
        self.write('logging_status.json', {'updated_at': when, 'streams': [
            {'winch_id': self.winch.pk, 'port': 50001, 'listening': True,
             'last_received': (now - timedelta(seconds=4)).isoformat(),
             'last_written': (now - timedelta(seconds=90)).isoformat()}]})

    def host(self, age_seconds, **running):
        from datetime import timezone as utc_zone
        when = (datetime.now(utc_zone.utc) - timedelta(seconds=age_seconds)).isoformat()
        self.write('host_service_status.json', {'updated_at': when, 'services': running,
                                                'logs': {'web': 'line one\nline two'}})

    def test_status_age_reads_both_kinds_of_time(self):
        from datetime import timezone as utc_zone
        from .views import status_age
        self.assertLess(status_age(datetime.now().isoformat()), 2)  # the logger's: local, no zone
        self.assertLess(status_age(datetime.now(utc_zone.utc).isoformat()), 2)  # the host's: UTC
        self.assertIsNone(status_age(None))
        self.assertIsNone(status_age('not a time'))

    def test_format_age(self):
        from .views import format_age
        self.assertEqual([format_age(s) for s in (0, 1, 59, 60, 61, 120, 3600, 7300)],
                         ['0 seconds ago', '1 second ago', '59 seconds ago', '1 minute ago', '1 minute ago',
                          '2 minutes ago', '1 hour ago', '2 hours ago'])

    def test_logging_status(self):
        self.logger(age_seconds=1)
        page = self.client.get(reverse('logging_status')).content.decode()
        self.assertIn('<span class="badge badge-success">Running</span>', page)
        self.assertIn('<span class="badge badge-success">Listening</span>', page)
        self.assertIn('4 seconds ago', page)
        self.assertIn('stored 1 minute ago', page)
        self.assertIn(f'<a href="{reverse("winchdetail", args=[self.winch.pk])}">CTD Winch</a>', page)
        self.assertEqual(re.findall(r'<th[^>]*>([^<]+)</th>', page),
                         ['Winch', 'Stream', 'Listener', 'Last packet', 'Display clock', 'Problems'])
        self.logger(age_seconds=60)  # stopped
        page = self.client.get(reverse('logging_status')).content.decode()
        self.assertIn('<span class="badge badge-danger">Stopped</span>', page)
        self.assertNotIn('>Listening</span>', page)

    def test_service_status(self):
        self.logger(age_seconds=1)
        self.host(age_seconds=2, mysql=True, web=True, logger=True)
        page = self.client.get(reverse('servicestatus')).content.decode()
        self.assertEqual(page.count('Running'), 3)
        self.assertNotIn('Status unknown', page)
        self.assertIn('line one\nline two', page)
        # The logger's own report gone stale: stopped, whatever the host says
        self.logger(age_seconds=60)
        self.assertIn('Stopped', self.client.get(reverse('servicestatus')).content.decode())
        # The host's report stale: unknown, never its last word
        self.host(age_seconds=120, mysql=True, web=True, logger=True)
        page = self.client.get(reverse('servicestatus')).content.decode()
        self.assertIn('Status unknown', page)
        self.assertEqual(page.count('Unknown'), 3)
        self.assertNotIn('Running', page)
        # No report at all
        (self.dir / 'persistent' / 'host_service_status.json').unlink()
        self.assertIn("There's no status report from the host",
                      self.client.get(reverse('servicestatus')).content.decode().replace('&#x27;', "'"))

    def test_old_address_redirects(self):
        self.assertRedirects(self.client.get('/reports/servicestatus/'), reverse('servicestatus'),
                             fetch_redirect_response=False)


class CastPageEquipmentTests(TestCase):
    """The cast page links the equipment that measured it: the load cell, its calibration and
    the sheave train."""

    def test_links(self):
        from .models import Calibration, LoadCell, LoadCellMove
        self.client.force_login(User.objects.create_user('operator', password='x'))
        winch = Winch.objects.create(name='CTD Winch')
        block = Sheave.objects.create(name='Block', tread_diameter=24)
        SheaveMove.objects.create(sheave=block, winch=winch, position=1, date=date(2026, 6, 1))
        pin = LoadCell.objects.create(name='Pin')
        LoadCellMove.objects.create(load_cell=pin, sheave=block, date=date(2026, 6, 1))
        cal = Calibration.objects.create(load_cell=pin, winch=winch, date=date(2026, 6, 2))
        cast = Cast.objects.create(winch=winch, startdate=datetime(2026, 12, 1, 10))
        page = self.client.get(reverse('castdetail', args=[cast.pk])).content.decode()
        for name, pk in (('loadcelldetail', pin.pk), ('sheavedetail', block.pk), ('calibrationdetail', cal.pk),
                         ('winchdetail', winch.pk)):
            self.assertIn(reverse(name, args=[pk]), page)
        self.assertIn('Sheave train', page)


class ConformityTests(SimpleTestCase):
    """What the UI rework settled, checked where it's easy to slip back."""

    root = Path(__file__).resolve().parent.parent

    def test_buttons(self):
        base = (self.root / 'wwdb' / 'templates' / 'wwdb' / 'base.html').read_text()
        self.assertRegex(base, r'''href="\{% url 'caststart' %\}" class="btn btn-success btn-sm"''')  # green
        add = (self.root / 'wwdb' / 'templates' / 'wwdb' / 'includes' / 'add_button.html').read_text()
        self.assertIn('btn btn-outline-primary', add)
        self.assertIn('bi-plus-lg', add)
        self.assertFalse((self.root / 'wwdb' / 'templates' / 'wwdb' / 'includes' / 'row_actions.html').exists())

    def test_date_pickers_open_from_the_box(self):
        base = (self.root / 'wwdb' / 'templates' / 'wwdb' / 'base.html').read_text()
        self.assertIn('window.dbdpOptions = { allowInputToggle: true };', base)
        self.assertIn("closest('.dbdp')", base)
        # The stale copies that broke the pickers in Firefox, and Django's admin files, stay out
        self.assertFalse((self.root / 'static' / 'bootstrap_datepicker_plus').exists())
        self.assertFalse((self.root / 'static' / 'admin').exists())


class SimulatorTests(TestCase):
    """The winch simulator: what it feeds with no --winch, where it sends, and ./manage.sh
    simulate, which starts and stops it in the background on either install."""

    root = Path(__file__).resolve().parent.parent

    def setUp(self):
        import tempfile
        from wwdb.management.commands import seed_demo
        folder = Path(tempfile.mkdtemp())
        self.seed_records = folder / 'seed_demo_records.json'
        patcher = patch.object(seed_demo, 'RECORDS', self.seed_records)
        patcher.start()
        self.addCleanup(patcher.stop)

    def winch(self, name, enabled=True):
        winch = Winch.objects.create(name=name)
        UDPStream.objects.create(winch=winch, listen_address='0.0.0.0', port=5001,
                                 message_format='lci90', device_id=str(winch.pk), enabled=enabled)
        return winch

    def defaults(self):
        from wwdb.management.commands.simulate_winch import Command
        return Command().default_winches()

    def test_with_no_winch_it_feeds_every_winch_with_an_enabled_stream(self):
        hydro, trawl = self.winch('Hydro'), self.winch('Trawl')
        self.winch('Portable', enabled=False)
        Winch.objects.create(name='No stream')
        self.assertEqual(self.defaults(), [str(hydro.pk), str(trawl.pk)])

    def test_with_no_winch_it_feeds_seed_demos_winches_when_seeded(self):
        self.winch('Ship winch')
        seeded = self.winch('Demo hydro')
        self.seed_records.write_text(json.dumps({'winches': [seeded.pk, 999]}))
        self.assertEqual(self.defaults(), [str(seeded.pk)])

    def test_with_no_winch_to_feed_it_says_what_to_do(self):
        from django.core.management.base import CommandError
        with self.assertRaisesMessage(CommandError, 'run seed_demo'):
            self.defaults()

    def test_it_sends_to_the_logger_on_this_machine_unless_told(self):
        from wwdb.management.commands.simulate_winch import Command
        with patch.dict(os.environ, {'WIRELOG_SIMULATOR_HOST': ''}):
            self.assertEqual(Command().create_parser('manage.py', 'simulate_winch').parse_args([]).host,
                             '127.0.0.1')
        with patch.dict(os.environ, {'WIRELOG_SIMULATOR_HOST': 'logger'}):
            self.assertEqual(Command().create_parser('manage.py', 'simulate_winch').parse_args([]).host,
                             'logger')

    def test_compose_runs_it_beside_the_logger_only_when_asked(self):
        prod = (self.root / 'compose.prod.yaml').read_text()
        simulator = prod[prod.index('  simulator:'):prod.index('volumes:\n  mysql_data')]
        self.assertIn('profiles: [simulator]', simulator)  # not started by `docker compose up`
        self.assertIn('network_mode: host', simulator)
        self.assertIn('restart: "no"', simulator)
        self.assertIn('init: true', simulator)
        desktop = (self.root / 'compose.desktop.yaml').read_text()
        self.assertIn('WIRELOG_SIMULATOR_HOST: logger', desktop)

    def manage_sh(self, install, *args, running='false'):
        """Run manage.sh with docker, sudo, systemctl and sleep stood in for: what it ran."""
        import shutil
        import subprocess
        import tempfile
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        shutil.copy(self.root / 'manage.sh', folder / 'manage.sh')
        (folder / 'persistent').mkdir()
        (folder / '.env').write_text(f'WIRELOG_INSTALL={install}\n')
        bin_dir = folder / 'bin'
        bin_dir.mkdir()
        log = folder / 'calls'
        fake = f"""#!/bin/bash
echo "$(basename "$0") $*" >> {log}
case "$(basename "$0") $1" in
  "docker inspect") echo {running} ;;
  "systemctl is-active") [ {running} = true ]; exit ;;
esac
exit 0
"""
        for name in ('docker', 'sudo', 'systemctl', 'sleep', 'journalctl'):
            (bin_dir / name).write_text(fake)
            (bin_dir / name).chmod(0o755)
        result = subprocess.run(['bash', str(folder / 'manage.sh'), *args], capture_output=True, text=True,
                                env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}'})
        return result, log.read_text() if log.exists() else ''

    def test_manage_sh_starts_the_simulator_in_its_own_container(self):
        _, calls = self.manage_sh('docker', 'simulate', 'start')
        self.assertIn('docker compose --progress quiet run --detach --no-deps --name wirelog-simulator simulator '
                      'python -u manage.py simulate_winch --demo-setup --auto-casts', calls)
        _, calls = self.manage_sh('docker', 'simulate', 'start', '--winch', '3:800')
        self.assertIn('simulate_winch --winch 3:800\n', calls)
        # One that stops at once shows why, and is removed
        result, calls = self.manage_sh('docker', 'simulate', 'start')
        self.assertEqual(result.returncode, 1)
        self.assertIn('The simulator stopped:', result.stdout)
        self.assertIn('docker rm wirelog-simulator', calls)

    def test_manage_sh_starts_the_simulator_as_a_systemd_unit_standalone(self):
        _, calls = self.manage_sh('standalone', 'simulate', 'start')
        self.assertIn('sudo systemd-run --quiet --collect --unit wirelog-simulator', calls)
        self.assertIn('/.venv/bin/python -u manage.py simulate_winch --demo-setup --auto-casts', calls)

    def test_manage_sh_stops_and_cleans(self):
        result, calls = self.manage_sh('docker', 'simulate', 'start', running='true')
        self.assertEqual(result.returncode, 1)
        self.assertIn('running already', result.stdout)
        self.assertNotIn(' run --detach', calls)
        result, calls = self.manage_sh('docker', 'simulate', 'stop', running='true')
        self.assertIn('docker stop wirelog-simulator', calls)
        self.assertIn('Stopped the simulator.', result.stdout)
        _, calls = self.manage_sh('docker', 'simulate', 'clean', running='true')
        self.assertIn('docker stop wirelog-simulator', calls)
        self.assertIn('docker compose exec -T web python manage.py simulate_winch --clean', calls)
        _, calls = self.manage_sh('standalone', 'simulate', 'stop', running='true')
        self.assertIn('sudo systemctl stop wirelog-simulator', calls)
        result, _ = self.manage_sh('docker', 'simulate', 'bogus')
        self.assertIn('Usage: ./manage.sh simulate', result.stdout)

    def test_manage_sh_knows_standalone_when_it_cant_read_env(self):
        # Stand-alone, .env is wirelog's (mode 600); an admin running manage.sh can't read it
        import shutil
        import subprocess
        import tempfile
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        shutil.copy(self.root / 'manage.sh', folder / 'manage.sh')
        (folder / '.venv' / 'bin').mkdir(parents=True)
        (folder / '.venv' / 'bin' / 'python').write_text('#!/bin/sh\necho "venv python $*"\n')
        (folder / '.venv' / 'bin' / 'python').chmod(0o755)
        (folder / 'persistent').mkdir()
        result = subprocess.run(['bash', str(folder / 'manage.sh'), 'check'], capture_output=True, text=True)
        self.assertIn('venv python manage.py check', result.stdout)

    def test_manage_sh_still_runs_management_commands(self):
        _, calls = self.manage_sh('docker', 'seed_demo', '--clean')
        self.assertIn('docker compose exec -T web python manage.py seed_demo --clean', calls)


class URLPrefixTests(TestCase):
    """WIRELOG_URL_PREFIX: WireLog served under a sub-path, e.g. https://ship.example/wirelog/."""

    def test_the_setting_is_tidied_to_one_leading_slash(self):
        import subprocess
        import sys
        for value, expected in (('', ''), ('/', ''), ('wirelog', '/wirelog'), ('/wirelog/', '/wirelog'),
                                ('ship/wirelog', '/ship/wirelog')):
            with self.subTest(value):
                script = ('from wwdb_proj import settings as s; '
                          'print(s.URL_PREFIX, s.FORCE_SCRIPT_NAME, s.STATIC_URL, s.MEDIA_URL, s.SESSION_COOKIE_PATH)')
                out = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                                     env={**os.environ, 'WIRELOG_URL_PREFIX': value}).stdout.split()
                if expected:
                    self.assertEqual(out, [expected, expected, f'{expected}/static/', f'{expected}/media/', f'{expected}/'])
                else:
                    self.assertEqual(out, ['None', '/static/', '/media/', '/'])

    def test_wsgi_takes_the_prefix_off_when_its_there(self):
        from wwdb_proj.wsgi import under_prefix
        seen = []
        app = under_prefix(lambda environ, start_response: seen.append(
            (environ['SCRIPT_NAME'], environ['PATH_INFO'])), '/wirelog')
        for path in ('/wirelog/home/', '/home/', '/wirelog', '/wirelogger/'):
            app({'PATH_INFO': path}, None)
        self.assertEqual(seen, [('/wirelog', '/home/'), ('/wirelog', '/home/'),
                                ('/wirelog', '/'), ('/wirelog', '/wirelogger/')])

    @override_settings(FORCE_SCRIPT_NAME='/wirelog', STATIC_URL='/wirelog/static/')
    def test_every_url_wirelog_makes_starts_with_it(self):
        from django.urls import set_script_prefix
        # Django's WSGI handler sets it from FORCE_SCRIPT_NAME on each request; the test client doesn't
        set_script_prefix('/wirelog/')
        self.addCleanup(set_script_prefix, '/')
        response = self.client.get('/configuration/cruiseadd/')  # as wsgi.py hands it on
        self.assertEqual(response['Location'], '/wirelog/accounts/login/?next=/wirelog/configuration/cruiseadd/')
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        page = self.client.get('/home/').content.decode()
        self.assertIn('href="/wirelog/casts/', page)
        self.assertIn('/wirelog/static/', page)
        links = re.findall(r'(?:href|src|action|data-[a-z-]+)="(/[^"]*)"', page)
        self.assertTrue(links)
        self.assertEqual([link for link in links if not link.startswith('/wirelog/')], [])
        self.assertEqual(self.client.get('/')['Location'], '/wirelog/home/')


class MovedFromWwdbTests(TestCase):
    """WireLog's pages were under /wwdb/: old links (bookmarks, kiosks) move to the same page
    at the root, query and all."""

    def test_old_links_move_to_the_root(self):
        response = self.client.get('/wwdb/home/?display=1')
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response['Location'], '/home/?display=1')
        self.assertEqual(self.client.get('/wwdb/live/')['Location'], '/live/')
        self.assertEqual(self.client.get('/wwdb/')['Location'], '/')
        self.assertEqual(reverse('home'), '/home/')

    def test_log_out_is_still_a_link(self):
        self.client.force_login(User.objects.create_user('someone', password='x'))
        self.assertEqual(reverse('logout'), '/accounts/logout/')
        response = self.client.get(reverse('logout'))
        self.assertRedirects(response, reverse('home'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)


class DeploymentTests(SimpleTestCase):
    """The two installs (README): Docker with compose.prod.yaml, and stand-alone with the
    systemd services in systemd/. The status reporter checks whichever is in use."""

    root = Path(__file__).resolve().parent.parent

    def reporter(self, install):
        import importlib.util
        spec = importlib.util.spec_from_file_location('reporter', self.root / 'service_status_reporter.py')
        module = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {'WIRELOG_INSTALL': install}):
            spec.loader.exec_module(module)
        return module

    def test_standalone_reporter_checks_the_systemd_services(self):
        module = self.reporter('standalone')
        calls = []

        def run(command, timeout=10):
            calls.append(command)
            if command[:2] == ['systemctl', 'show']:  # Rocky: mysqld, not mysql
                return 0, 'not-found' if command[-1] == 'mysql.service' else 'loaded'
            if command[:2] == ['systemctl', 'is-active']:
                return (3, 'failed') if command[-1] == 'wirelog-logger.service' else (0, 'active')
            return 0, 'a log line'

        with patch.object(module, 'run', run):
            status = module.collect_status()
        self.assertEqual(status['install'], 'standalone')
        self.assertEqual(status['services'], {'mysql': True, 'web': True, 'logger': False})
        self.assertIn('Service mysqld.service: active', status['logs']['mysql'])
        self.assertIn('Service wirelog-logger.service: failed', status['logs']['logger'])
        self.assertIn(['journalctl', '--unit', 'wirelog-web.service', '--lines', '50', '--no-pager',
                       '--output', 'short-iso'], calls)
        self.assertFalse(any(command[0] == 'docker' for command in calls))
        with patch.object(module, 'run', lambda command, timeout=10: (0, 'not-found')):
            self.assertIn('No wirelog-web.service is installed.', module.collect_status()['logs']['web'])

    def test_docker_reporter_checks_the_containers(self):
        module = self.reporter('')
        replies = {'ps': (0, 'wirelog-web-1'), 'inspect': (0, 'running'), 'logs': (0, 'started')}
        with patch.object(module, 'run_docker', lambda args, timeout=10: replies[args[0]]):
            status = module.collect_status()
        self.assertEqual(status['install'], 'docker')
        self.assertTrue(all(status['services'].values()))
        self.assertIn('Container wirelog-web-1: running', status['logs']['web'])

    def test_prod_compose_runs_the_built_code(self):
        prod = (self.root / 'compose.prod.yaml').read_text()
        self.assertIn('  mysql:\n', prod)
        self.assertIn('./persistent:/app/persistent', prod)
        self.assertNotIn('./:/app', prod)  # the code is in the image, not this folder
        self.assertIn('migrate --noinput', prod)
        self.assertIn('COMPOSE_FILE=compose.prod.yaml', (self.root / '.env.dist').read_text())

    def test_gunicorn_binds_as_docker_publishes(self):
        import runpy
        conf = str(self.root / 'systemd' / 'gunicorn.conf.py')
        with patch('dotenv.load_dotenv'):
            with patch.dict(os.environ, {'WIRELOG_WEB_ADDRESS': '', 'WIRELOG_WEB_PORT': ''}):
                self.assertEqual(runpy.run_path(conf)['bind'], '0.0.0.0:8001')
            with patch.dict(os.environ, {'WIRELOG_WEB_ADDRESS': '127.0.0.1', 'WIRELOG_WEB_PORT': '8002'}):
                self.assertEqual(runpy.run_path(conf)['bind'], '127.0.0.1:8002')

    def test_services_write_only_to_persistent(self):
        for name in ('wirelog-web.service', 'wirelog-logger.service'):
            with self.subTest(name):
                unit = (self.root / 'systemd' / name).read_text()
                self.assertIn('User=wirelog', unit)
                self.assertIn('ProtectSystem=strict', unit)
                self.assertIn('ReadWritePaths=/opt/wirelog/persistent', unit)
                self.assertIn('After=network-online.target mysql.service mysqld.service', unit)

    def test_setup_standalone(self):
        import shutil
        import subprocess
        import tempfile
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        for name in ('setup.sh', '.env.dist'):
            shutil.copy(self.root / name, folder / name)
        result = subprocess.run(['bash', str(folder / 'setup.sh'), '--standalone', '192.168.1.20'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        env = dict(line.split('=', 1) for line in (folder / '.env').read_text().splitlines()
                   if '=' in line and not line.startswith('#'))
        self.assertEqual(env['WIRELOG_INSTALL'], "'standalone'")
        self.assertEqual(env['MYSQL_PORT'], "'3306'")
        self.assertEqual(env['MYSQL_ROOT_PASSWORD'], '')  # MySQL's root isn't WireLog's
        self.assertGreater(len(env['MYSQL_PASSWORD']), 30)
        self.assertIn('http://192.168.1.20:8001', env['DJANGO_CSRF_TRUSTED_ORIGINS'])
        self.assertEqual(oct((folder / '.env').stat().st_mode & 0o777), '0o600')
        bad = subprocess.run(['bash', str(folder / 'setup.sh'), '--standalone', 'not-an-ip'],
                             capture_output=True, text=True)  # .env exists: unchanged
        self.assertIn('Leaving it unchanged', bad.stdout)


class ServiceStatusWordingTests(TestCase):
    """Service status names what it reports on: containers, or a stand-alone install's services."""

    def test_wording(self):
        import json
        import tempfile
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        folder = Path(tempfile.mkdtemp())
        (folder / 'persistent').mkdir()
        with override_settings(BASE_DIR=folder):
            for install, kind in (('standalone', 'service'), ('docker', 'container')):
                (folder / 'persistent' / 'host_service_status.json').write_text(json.dumps(
                    {'updated_at': datetime.now().isoformat(), 'install': install, 'services': {}, 'logs': {}}))
                page = self.client.get(reverse('servicestatus')).content.decode().replace('&#x27;', "'")
                self.assertIn(f"Logs are each {kind}'s latest lines", page)
                self.assertNotIn('Docker host', page)


class GrafanaIntegrationTests(TestCase):
    """Setup › Integrations' Grafana Live card: its settings from .env, and how the logger is
    getting on, from its status file. The token is never shown."""

    TOKEN = 'glsa_secret_token_value'

    def setUp(self):
        import json
        import tempfile
        self.json = json
        self.client.force_login(User.objects.create_superuser('admin', password='x'))
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / 'persistent').mkdir()
        winch = Winch.objects.create(name='CTD Winch')
        UDPStream.objects.create(winch=winch, port=50001, enabled=True)
        settings = override_settings(BASE_DIR=self.dir)
        settings.enable()
        self.addCleanup(settings.disable)

    def logger(self, grafana, age_seconds=1):
        when = (datetime.now() - timedelta(seconds=age_seconds)).isoformat()
        (self.dir / 'persistent' / 'logging_status.json').write_text(
            self.json.dumps({'updated_at': when, 'streams': [], 'grafana_live': grafana}))

    def card(self, **environ):
        environ = {'GRAFANA_LIVE_URL': '', 'GRAFANA_LIVE_STREAM': '', 'GRAFANA_TOKEN_FILE': '',
                   'GRAFANA_API_TOKEN': '', **environ}
        with patch.dict(os.environ, environ):
            page = self.client.get(reverse('integrations')).content.decode().replace('&#x27;', "'")
        self.assertNotIn(self.TOKEN, page)
        return page[page.index('>Grafana Live</h2>'):]

    def test_not_set_up(self):
        self.logger(None)
        self.assertIn('>Not set up</span>', self.card())

    def test_in_place_with_activity(self):
        self.logger({'sent': 12345, 'dropped': 2, 'errors': 0, 'last_sent': '2026-12-16T04:01:46', 'last_error': None})
        card = self.card(GRAFANA_LIVE_URL='http://grafana:3000', GRAFANA_API_TOKEN=self.TOKEN)
        self.assertIn('badge-success">In place</span>', card)
        self.assertIn('12,345 readings, the last at 2026-12-16 04:01:46', card)
        self.assertIn('e.g. stream/wirelog/CTD_Winch', card)
        self.assertIn('<code>Set</code>', card)

    def test_an_error_is_a_problem(self):
        self.logger({'sent': 0, 'dropped': 50, 'errors': 3, 'last_sent': None, 'last_error': 'HTTP 403: Forbidden'})
        card = self.card(GRAFANA_LIVE_URL='http://grafana:3000', GRAFANA_API_TOKEN=self.TOKEN)
        self.assertIn('badge-danger">Problem</span>', card)
        self.assertIn("couldn't be reached: HTTP 403: Forbidden", card)

    def test_no_token_or_not_applied(self):
        self.logger(None)  # the logger isn't sending
        card = self.card(GRAFANA_LIVE_URL='http://grafana:3000', GRAFANA_TOKEN_FILE='persistent/grafana_token')
        self.assertIn('badge-danger">Problem</span>', card)
        self.assertIn('The logger has no token', card)
        self.assertIn('Not found.', card)  # the token file
        (self.dir / 'persistent' / 'grafana_token').write_text(self.TOKEN)
        card = self.card(GRAFANA_LIVE_URL='http://grafana:3000', GRAFANA_TOKEN_FILE='persistent/grafana_token')
        self.assertIn('restart it to apply .env', card)
        self.assertNotIn('Not found.', card)

    def test_unknown_when_the_logger_stopped(self):
        self.logger({'sent': 5, 'dropped': 0, 'errors': 0, 'last_sent': None, 'last_error': None}, age_seconds=120)
        card = self.card(GRAFANA_LIVE_URL='http://grafana:3000', GRAFANA_API_TOKEN=self.TOKEN)
        self.assertIn('>Unknown</span>', card)
        self.assertIn("The logger isn't running", card)
        self.assertNotIn('Activity', card)  # no stale counts


class DataLoggingBannerTests(SimpleTestCase):
    """The site-wide "Data logging error" banner (context_processors.service_health_context):
    a service down, the reporter silent, or the logger stopped. Not a winch without streams:
    a new install has none yet."""

    def setUp(self):
        import json
        import tempfile
        self.json = json
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / 'persistent').mkdir()
        settings = override_settings(BASE_DIR=self.dir)
        settings.enable()
        self.addCleanup(settings.disable)

    def write(self, name, age_seconds=1, **data):
        when = (datetime.now() - timedelta(seconds=age_seconds)).isoformat()
        (self.dir / 'persistent' / name).write_text(self.json.dumps({'updated_at': when, **data}))

    def banner(self):
        from context_processors import service_health_context
        return service_health_context(None)['inactive_services']

    def test_a_new_install_without_streams_is_fine(self):
        self.write('host_service_status.json', services={'mysql': True, 'web': True, 'logger': True})
        self.write('logging_status.json', streams=[])
        self.assertEqual(self.banner(), [])
        self.write('logging_status.json', streams=[{'port': 5000, 'listening': False}])
        self.assertEqual(self.banner(), [])  # for System › Logging status, not the banner

    def test_what_raises_it(self):
        self.write('host_service_status.json', services={'mysql': False, 'web': True, 'logger': True})
        self.write('logging_status.json', age_seconds=60, streams=[])
        self.assertEqual(self.banner(), ['mysql', 'UDP logger'])
        (self.dir / 'persistent' / 'logging_status.json').unlink()
        self.write('host_service_status.json', age_seconds=60, services={})
        self.assertEqual(self.banner(), ['host service status reporter', 'UDP logger status'])
