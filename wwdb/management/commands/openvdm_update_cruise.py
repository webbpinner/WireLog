"""python manage.py openvdm_update_cruise: while OpenVDM's current cruise has no end date, move
the matching WireLog cruise's end date up to today (openvdm.update_open_cruise). Run it daily,
e.g. from the host's crontab:

    5 0 * * * cd /path/to/WireLog && ./manage.sh openvdm_update_cruise
"""

from django.core.management.base import BaseCommand, CommandError

from wwdb import openvdm


class Command(BaseCommand):
    help = "Move the current OpenVDM cruise's end date up to today while OpenVDM leaves it open."

    def handle(self, *args, **options):
        try:
            cruise = openvdm.update_open_cruise()
        except openvdm.OpenVDMError as error:
            raise CommandError(str(error)) from None
        if cruise is None:
            self.stdout.write('Nothing to change.')
        else:
            self.stdout.write(f'{cruise.number} now ends {cruise.enddate}.')
