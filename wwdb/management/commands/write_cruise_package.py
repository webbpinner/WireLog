"""python manage.py write_cruise_package [CRUISE ...]: write cruises' report files into the
cruise package directory for OpenVDM (cruise_package.py). Without a cruise, the cruises under
way today: run it from cron to keep the package current, e.g. hourly:

    0 * * * * cd /path/to/WireLog && ./manage.sh write_cruise_package
"""

from django.core.management.base import BaseCommand, CommandError

from wwdb import cruise_package
from wwdb.models import Cruise


class Command(BaseCommand):
    help = "Write cruises' report files into the cruise package directory for OpenVDM."

    def add_arguments(self, parser):
        parser.add_argument('cruises', nargs='*', help='Cruise numbers or ids; default the cruises under way today')

    def handle(self, *args, cruises, **options):
        found = []
        for name in cruises:
            cruise = Cruise.objects.filter(number=name).first()
            if cruise is None and name.isdigit():
                cruise = Cruise.objects.filter(pk=int(name)).first()
            if cruise is None:
                raise CommandError(f'No cruise {name}.')
            found.append(cruise)
        if not cruises:
            found = list(cruise_package.current_cruises())
            if not found:
                self.stdout.write('No cruise under way today.')
                return
        for cruise in found:
            try:
                folder, files = cruise_package.write_cruise(cruise)
            except cruise_package.PackageError as error:
                raise CommandError(str(error)) from None
            self.stdout.write(f'{cruise.number}: {len(files)} files in {folder}')
