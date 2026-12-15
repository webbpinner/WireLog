from types import NoneType
from decimal import Decimal

from django.db import models
from django.db.models.query_utils import select_related_descend
from django.urls import reverse
from django.contrib.auth.models import User
from django.db.models import Avg, Count, Min, Sum, Max, Q
from django.core.validators import MaxValueValidator, MinValueValidator
from django.core.exceptions import ValidationError
from datetime import datetime, date
from pandas.core.base import NoNewAttributesMixin
import pandas as pd
import mysql.connector
import logging
import os
from django.conf import settings
from wwdb import equipment_state
from wwdb.equipment_state import StateFields


logging.basicConfig(filename='debug.txt', level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')


def validate_commas(value):
    if "," in value:
        raise ValidationError("Invalid entry: remove commas")
    else:
        return

class Breaktest(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    wire = models.ForeignKey('Wire', models.DO_NOTHING, db_column='WireId', blank=True, null=True, verbose_name='Tension member', related_name='wire_break_test')  
    operator = models.TextField(db_column='Operator', blank=True, null=True, verbose_name='Operator', validators=[validate_commas],
                                help_text='Kept as a name, so it stays on the record if the operator is later made inactive or removed.')
    date = models.DateField(db_column='Date', blank=True, null=True, verbose_name='Date', validators=[MaxValueValidator(limit_value=date.today)])  
    testedbreakingload = models.IntegerField(db_column='TestedBreakingLoad', blank=True, null=True, verbose_name='Tested breaking load (lbf)')  
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='Notes', validators=[validate_commas])  
    pdf_file = models.FileField(upload_to='breaktests/', blank=True, null=True, verbose_name='Breaktest PDF')

    class Meta:
        managed = True
        db_table = 'BreakTest'
        verbose_name_plural = "BreakTest"

    def __str__(self):
        return str(self.date)

    @property
    def format_date(self):
        if not self.date:
            return ""
        return self.date.strftime("%Y-%m-%d")

class Calibration(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)   
    date = models.DateField(db_column='Date', blank=True, null=True, verbose_name='Start date')  
    wire = models.ForeignKey('Wire', models.DO_NOTHING, db_column='WireId', blank=True, null=True, verbose_name='Tension member')  
    winch = models.ForeignKey('Winch', models.DO_NOTHING, db_column='WinchId', related_name='calibration_winch', null=True, verbose_name='Winch')  
    # What was calibrated (#26): the load cell measuring the winch then. The winch and tension
    # member stay, as what it was done with.
    load_cell = models.ForeignKey('LoadCell', models.PROTECT, blank=True, null=True, related_name='calibrations',
                                  verbose_name='Load cell',
                                  help_text='Blank: the load cell measuring the winch on that date.')
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='Notes', validators=[validate_commas])  
    factorofsafety = models.FloatField(db_column='FactorofSafety', blank=True, null=True, verbose_name='Factor of safety')  
    safeworkingtension = models.FloatField(db_column='SafeWorkingTension', blank=True, null=True, verbose_name='Safe Working tension')  
    alarmsetpoint = models.IntegerField(db_column='AlarmSetpoint', blank=True, null=True, verbose_name='Alarm setpoint')  
    tensionmonitoringaccuracy = models.FloatField(db_column='TensionMonitoringAccuracy', blank=True, null=True, verbose_name='Tension Monitoring Accuracy')  
    weightofgear = models.IntegerField(db_column='WeightofGear', blank=True, null=True, verbose_name='Weight of gear')  
    calhighsetpoint = models.IntegerField(db_column='CalHighSetpoint', blank=True, null=True, verbose_name='Calibration high setpoint')  
    callowsetpoint = models.IntegerField(db_column='CalLowSetpoint', blank=True, null=True, verbose_name='Calibration low setpoint')  
    operator = models.TextField(db_column='Operator', blank=True, null=True, verbose_name='Operator', validators=[validate_commas])  

    class Meta:
        managed = True
        db_table = 'Calibration'
        verbose_name_plural = "Calibration"

    @property
    def get_active_winch(self):
        wire=self.wire
        winch=wire.active_winch
        return winch

    @property
    def get_active_fos(self):
        wire=self.wire
        if not wire or not wire.factorofsafety_id:
            return None
        return wire.factorofsafety.factorofsafety

    @property
    def get_abl(self):
        wire=self.wire
        if not wire:
            return None
        return wire.absolute_breaking_load

    # The calculations below return None when an input is missing (no
    # factor of safety, no breaking load) or a rule does not apply (factor
    # of safety 5.0 or more has no alarm factor or monitoring accuracy here),
    # instead of crashing the save.

    @property
    def get_swt(self):
        fos=self.get_active_fos
        abl=self.get_abl
        if not fos or abl is None:
            return None
        return abl/fos

    @property
    def get_alarm_factor(self):
        fos=self.get_active_fos
        if fos is None:
            return None
        if fos<2:
            return 1.7
        elif fos<2.5:
            return 2.2
        elif fos<5:
            return 2.8
        return None

    @property
    def get_tension_monitoring_accuracy(self):
        fos=self.get_active_fos
        if fos is None:
            return None
        if fos<2.5:
            return 3
        elif fos<5:
            return 4
        return None

    @property
    def get_alarm_setpoint(self):
        abl=self.get_abl
        af=self.get_alarm_factor
        if abl is None or af is None:
            return None
        return (abl/af)-1

    @property
    def cal_high_setpoint(self):
        swt=self.get_swt
        return None if swt is None else swt*0.97

    @property
    def cal_low_setpoint(self):
        swt=self.get_swt
        return None if swt is None else swt*0.10

    def worksheet_calculation(self):
        if self.wire:
            high=self.cal_high_setpoint
            low=self.cal_low_setpoint
            self.winch=self.get_active_winch
            if self.load_cell_id is None and self.winch is not None:
                self.load_cell = self.winch.load_cell_on(self.date)
            self.factorofsafety=self.get_active_fos
            self.safeworkingtension=self.get_swt
            self.alarm_factor=self.get_alarm_factor
            self.alarmsetpoint=self.get_alarm_setpoint
            self.calhighsetpoint=None if high is None else int(high)
            self.callowsetpoint=None if low is None else int(low)
            self.tensionmonitoringaccuracy=self.get_tension_monitoring_accuracy

class TensionVerification(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    appliedload = models.IntegerField(db_column='AppliedLoad', blank=True, null=True, verbose_name='Applied load')  
    loadcelltension = models.IntegerField(db_column='LoadCellTension', blank=True, null=True, verbose_name='Load cell tension')  
    loadcellrawmv = models.FloatField(db_column='RawmV', blank=True, null=True, verbose_name='Raw mv')  
    calibration = models.ForeignKey('Calibration', db_column='CalibrationId', blank=True, null=True, verbose_name='Calibration id', on_delete=models.CASCADE)  

    class Meta:
        managed = True
        db_table = 'TensionVerification'
        verbose_name_plural = 'TensionVerification'

class TensionCalibration(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    appliedload = models.IntegerField(db_column='AppliedLoad', blank=True, null=True, verbose_name='Applied load')  
    loadcelltension = models.IntegerField(db_column='LoadCellTension', blank=True, null=True, verbose_name='Load cell tension')  
    loadcellrawmv = models.FloatField(db_column='RawmV', blank=True, null=True, verbose_name='Raw mv')  
    calibration = models.ForeignKey('Calibration', db_column='CalibrationId', blank=True, null=True, verbose_name='Calibration id', on_delete=models.CASCADE)  

    class Meta:
        managed = True
        db_table = 'TensionCalibration'
        verbose_name_plural = 'TensionCalibration'

class CalibrationVerification(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    appliedload = models.IntegerField(db_column='AppliedLoad', blank=True, null=True, verbose_name='Applied load')  
    loadcelltension = models.IntegerField(db_column='LoadCellTension', blank=True, null=True, verbose_name='Load cell tension')  
    loadcellrawmv = models.FloatField(db_column='RawmV', blank=True, null=True, verbose_name='Raw mv')  
    calibration = models.ForeignKey('Calibration', db_column='CalibrationId', blank=True, null=True, verbose_name='Calibration id', on_delete=models.CASCADE)  

    class Meta:
        managed = True
        db_table = 'CalibrationVerification'
        verbose_name_plural = 'CalibrationVerification'

def cast_readings_query(winch_id, start, end, by_receive_time=False):
    """(SQL, params) for a winch's readings from start to end, with
    date_time, payout, speed, tension and received_at. By the display's
    time, or by_receive_time by when the logger received them (on the
    server's clock, like a cast's start and end), readings stored before
    receive times were kept still matched by the display's time."""
    columns = 'date_time, payout, speed, tension'
    if not by_receive_time:
        return (f'SELECT {columns}, NULL AS received_at FROM winch_data '
                'WHERE winch_id = %s AND date_time BETWEEN %s AND %s',
                (winch_id, start, end))
    return (f'SELECT {columns}, received_at FROM winch_data '
            'WHERE winch_id = %s AND received_at BETWEEN %s AND %s '
            f'UNION ALL SELECT {columns}, received_at FROM winch_data '
            'WHERE winch_id = %s AND received_at IS NULL AND date_time BETWEEN %s AND %s',
            (winch_id, start, end, winch_id, start, end))


class Cast(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    # The techs' own name for the cast, e.g. SKQ202611S_CTD007_0821: free text, optional. Not
    # unique: the forms warn about a duplicate (views.warn_duplicate_cast_id) but save it.
    cast_id = models.CharField(
        max_length=100, blank=True, default='', db_index=True, verbose_name='Cast ID',
        validators=[validate_commas],
        help_text="Optional: the ship's own name for the cast, e.g. SKQ202611S_CTD007_0821.")
    startoperator = models.ForeignKey('WinchOperator', models.DO_NOTHING, db_column='StartOperatorId', null=True, related_name='startoperatorid', verbose_name="Start operator")  
    endoperator = models.ForeignKey('WinchOperator', models.DO_NOTHING, db_column='EndOperatorId', null=True, related_name='endoperatorid', verbose_name='End operator')  
    startdate = models.DateTimeField(db_column='StartDate', blank=True, null=True, verbose_name='Start date and time', validators=[MaxValueValidator(limit_value=datetime.today)])  
    enddate = models.DateTimeField(db_column='EndDate', blank=True, null=True, verbose_name='End date and time', validators=[MaxValueValidator(limit_value=datetime.today)])  
    deploymenttype = models.ForeignKey('Deploymenttype', models.DO_NOTHING, db_column='DeploymentTypeId', null=True, verbose_name='Deployment type')  
    wire = models.ForeignKey('Wire', models.DO_NOTHING, db_column='WireId', blank=True, null=True, verbose_name='Tension member')  
    winch = models.ForeignKey('Winch', models.DO_NOTHING, db_column='WinchId', null=True, verbose_name='Winch')  
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='Notes', validators=[validate_commas])  
    maxtension = models.IntegerField(db_column='MaxTension', blank=True, null=True, verbose_name='Max tension')  
    maxpayout = models.IntegerField(db_column='MaxPayout', blank=True, null=True, verbose_name='Max payout')  
    payoutmaxtension = models.IntegerField(db_column='PayoutMaxTension', blank=True, null=True, verbose_name='Payout at max tension')  
    metermaxtension = models.IntegerField(db_column='MeterMaxTension', blank=True, null=True, verbose_name='Meter mark at max tension')  
    timemaxtension = models.DateTimeField(db_column='TimeMaxTension', blank=True, null=True, verbose_name='Time at max tension')  
    flagforreview = models.BooleanField(db_column='Flagforreview', blank=True, null=True, verbose_name='Flag for review')  
    dryendtag = models.IntegerField(db_column='DryEndTag', blank=True, null=True, verbose_name='Dry end tag')  
    wetendtag = models.IntegerField(db_column='WetEndTag', blank=True, null=True, verbose_name='Wet end tag')  
    wirerinse = models.BooleanField(db_column='Wirerinse', blank=True, null=True, verbose_name='Wire rinse')  
    wirelength = models.IntegerField(db_column='WireLength', blank=True, null=True, verbose_name='Wire length')  
    factorofsafety = models.FloatField(db_column='FactorofSafety', blank=False, null=True, verbose_name='Factor of safety')  
    safeworkingtension = models.FloatField(db_column='SafeWorkingTension', blank=False, null=True, verbose_name='Safe Working tension')  
    duration = models.IntegerField(db_column='Duration', blank=True, null=True, verbose_name='Duration')  
    # The ship's position (decimal degrees, WGS-84) at the start, the end and
    # the max tension, from nav-qa-processing's one-minute file (cast_positions.py).
    start_latitude = models.FloatField(blank=True, null=True)
    start_longitude = models.FloatField(blank=True, null=True)
    end_latitude = models.FloatField(blank=True, null=True)
    end_longitude = models.FloatField(blank=True, null=True)
    peak_latitude = models.FloatField(blank=True, null=True, verbose_name='Latitude at max tension')
    peak_longitude = models.FloatField(blank=True, null=True, verbose_name='Longitude at max tension')


    class Meta:
        managed = True
        db_table = 'Cast'
        verbose_name_plural = "Cast"

    def get_absolute_url(self):
        return reverse('castdetail', kwargs={'pk':self.pk})

    def __str__(self):
        return self.cast_id or str(self.startdate)

    def same_cast_id(self):
        """Other casts with this cast's cast ID (case ignored): none for a blank one."""
        if not self.cast_id:
            return Cast.objects.none()
        return Cast.objects.filter(cast_id__iexact=self.cast_id).exclude(pk=self.pk)

    @property
    def active_winch(self):
        """The cast's winch name, or "No winch" for a cast without one."""
        if self.winch is None:
            return 'No winch'
        return self.winch.name

    @property
    def active_wire(self):
        """The tension member on the cast's winch when the cast started
        (from the wire moves), or on it now for a cast without a start."""
        if self.winch is None:
            return None
        if self.startdate:
            return self.winch.wire_on(self.startdate.date())
        return self.winch.active_wire
    
    @property
    def active_wire_length(self):
        if self.active_wire:
            d=self.active_wire.active_length
            return d

    @property
    def active_wire_safeworkingtension(self):
        """The tension member's safe working tension when the cast started
        (its break test then), or now for a cast without a start."""
        wire = self.active_wire
        if not wire:
            return None
        if self.startdate:
            return wire.safe_working_tension_on(self.startdate.date())
        return wire.safe_working_tension

    @property
    def active_wire_factorofsafety(self):
        if self.active_wire:
            d=self.active_wire.factorofsafety 
            return d

    @property
    def format_startdate(self):
        if self.startdate:
            date=self.startdate
            formatdate=date.strftime("%Y-%m-%d, %H:%M:%S")
            return formatdate

    @property
    def format_startdate_csv(self):
        if self.startdate:
            date=self.startdate
            formatdate=date.strftime("%Y-%m-%d %H:%M:%S")
            return formatdate

    @property
    def format_startdate_url(self):
        """The start time as the plots page reads it."""
        if self.startdate:
            return self.startdate.strftime("%Y-%m-%dT%H:%M:%S")

    @property
    def format_enddate_url(self):
        """The end time as the plots page reads it."""
        if self.enddate:
            return self.enddate.strftime("%Y-%m-%dT%H:%M:%S")

    @property
    def start_position(self):
        from .cast_positions import format_position
        return format_position(self.start_latitude, self.start_longitude)

    @property
    def end_position(self):
        from .cast_positions import format_position
        return format_position(self.end_latitude, self.end_longitude)

    @property
    def peak_position(self):
        from .cast_positions import format_position
        return format_position(self.peak_latitude, self.peak_longitude)

    @property
    def format_timemaxtension(self):
        if not self.timemaxtension:
            return
        date=self.timemaxtension
        formatdate=date.strftime("%Y-%m-%d, %H:%M:%S")
        return formatdate

    @property
    def percent_of_swt(self):
        """The max tension as a whole percentage of the safe working
        tension stored with the cast, or None."""
        if self.maxtension is None or not self.safeworkingtension:
            return None
        return round(100 * self.maxtension / self.safeworkingtension)

    @property
    def breaking_load(self):
        """The tension member's breaking load when the cast started: from
        the break test in effect then (Wire.break_test_on)."""
        if self.wire is None:
            return None
        test = self.wire.break_test_on(self.startdate.date()) if self.startdate else self.wire.active_break_test
        return self.wire._breaking_load(test.testedbreakingload if test else None)

    @property
    def min_factor_of_safety(self):
        """The breaking load over the max tension: the lowest factor of
        safety the tension member was worked at during the cast."""
        load = self.breaking_load
        if not load or not self.maxtension:
            return None
        return round(load / self.maxtension, 2)

    @property
    def is_open(self):
        return self.startdate is not None and self.enddate is None

    @property
    def automatic(self):
        """Started or ended by WireLog (auto_casts.py), as Winch Wench."""
        return any(op is not None and op.is_automatic for op in (self.startoperator, self.endoperator))

    @property
    def missing_details(self):
        """What an automatic cast still needs from an operator, e.g. ['cast ID', 'start operator',
        'deployment type']: empty once filled in, or for a cast run by hand (whose cast ID
        is optional)."""
        if not self.automatic:
            return []
        missing = [] if (self.cast_id or '').strip() else ['cast ID']
        if self.startoperator is None or self.startoperator.is_automatic:
            missing.append('start operator')
        if not self.is_open and (self.endoperator is None or self.endoperator.is_automatic):
            missing.append('end operator')
        if self.deploymenttype is None:
            missing.append('deployment type')
        if self.wire is None:
            missing.append('tension member')
        return missing

    @property
    def wire_in(self):
        if self.wirelength and self.payoutmaxtension:
            wirein=self.wirelength-self.payoutmaxtension
            return wirein

    def get_active_wire(self):
        if self.active_wire:
            self.wire=self.active_wire
        return

    def get_active_length(self):
        """The tension member's length when the cast started, from the end
        tags in force then; its current length if those aren't known."""
        wet, dry = self.tags_in_force()
        if wet is not None and dry is not None:
            self.wirelength = abs(wet - dry)
        elif self.active_wire_length:
            self.wirelength=self.active_wire_length
        return

    def get_active_factorofsafety(self):
        if self.active_wire_factorofsafety:
            self.factorofsafety=self.active_wire_factorofsafety.factorofsafety
        return

    def get_active_safeworkingtension(self):
        if self.active_wire_safeworkingtension:
            self.safeworkingtension=self.active_wire_safeworkingtension
        return

    def tags_in_force(self):
        """(wet, dry) end tags of the cast's tension member when the cast
        started: from its latest cutback on or before that day, the dry end
        tag falling back to the tension member's. (None, None) without one."""
        if self.wire is None:
            return None, None
        when = self.startdate.date() if self.startdate else None
        previous = CutbackRetermination.previous_for(self.wire, when)
        return CutbackRetermination(wire=self.wire).tags_before(previous)

    def endcastcal(self):
        """Work out the max tension, payout and the rest from the logged
        data between the cast's start and end. Returns whether the logged
        data could be read (False leaves those figures as they were)."""
        logging.debug("endcastcal() called for cast %s", self.pk)

        # Stored whether or not the logged data can be read.
        wetend, dryend = self.tags_in_force()
        self.wetendtag = wetend
        self.dryendtag = dryend

        try:
            conn = mysql.connector.connect(
                **settings.WINCH_DATA_DB,
                connection_timeout=5,
            )

            startcal = self.startdate
            endcal = self.enddate
            winch_id = self.winch_id

            by_receive_time = bool(self.winch and self.winch.cast_times_by_receive_time)
            query, params = cast_readings_query(winch_id, startcal, endcal, by_receive_time)
            try:
                df = pd.read_sql_query(query, conn, params=params)
            except Exception:
                if not by_receive_time:
                    raise
                # No received_at column yet: the logger adds it when it starts.
                logging.warning("Could not match cast %s by receive time; using the display's time",
                                self.pk, exc_info=True)
                by_receive_time = False
                query, params = cast_readings_query(winch_id, startcal, endcal, False)
                df = pd.read_sql_query(query, conn, params=params)
            if by_receive_time and not df.empty:
                # The time of the peak on the server's clock, like the cast's.
                df["date_time"] = df["received_at"].fillna(df["date_time"])

            if not df.empty:
                logging.debug("DataFrame shape: %s", df.shape)

                castmaxtensiondf = df[
                    df["tension"] == df["tension"].max()
                ]

                castmaxtension = (
                    castmaxtensiondf["tension"].max()
                )

                castmaxpayout = df["payout"].max()

                castpayoutmaxtension = (
                    castmaxtensiondf["payout"].max()
                )

                casttimemaxtension = (
                    castmaxtensiondf["date_time"].max()
                )

                castmetermaxtension = None

                if wetend is not None and dryend is not None:
                    if wetend > dryend:
                        castmetermaxtension = (
                            wetend - int(castpayoutmaxtension)
                        )
                    else:
                        castmetermaxtension = (
                            wetend + int(castpayoutmaxtension)
                        )

                elif wetend is not None and dryend is None:
                    castmetermaxtension = (
                        wetend - int(castpayoutmaxtension)
                    )

                if castmaxtension is not None:
                    self.maxtension = castmaxtension

                if castmaxpayout is not None:
                    self.maxpayout = castmaxpayout

                if castpayoutmaxtension is not None:
                    self.payoutmaxtension = castpayoutmaxtension

                if casttimemaxtension is not None:
                    self.timemaxtension = casttimemaxtension

                if castmetermaxtension is not None:
                    self.metermaxtension = castmetermaxtension

                logging.debug(
                    "max tension is: %s",
                    castmaxtension
                )

                logging.debug(
                    "max payout is: %s",
                    castmaxpayout
                )

            else:
                logging.warning(
                    "No data was found for the timeframe entered. "
                    "Start: %s, End: %s",
                    startcal,
                    endcal
                )

                self.maxtension = None
                self.maxpayout = None
                self.payoutmaxtension = None
                self.timemaxtension = None
                self.metermaxtension = None

            conn.close()
            return True

        except Exception as e:
            logging.error(
                "Unexpected error during endcastcal: %s",
                e,
                exc_info=True
            )

            # The logged data couldn't be read; the figures are unchanged.
            return False

    def startcast_get_datetime(self):
        if self.startdate is None:
            current_datetime = datetime.now()
            self.startdate = current_datetime

    def endcast_get_datetime(self):
        if self.enddate is None:
            current_datetime = datetime.now()
            self.enddate = current_datetime

    def get_cast_duration(self):
        if self.enddate and self.startdate:
            start = self.startdate
            end = self.enddate
            duration = (end - start)
            duration_in_minutes = round(duration.total_seconds() / 60)
            self.duration = duration_in_minutes


class Cruise(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)   
    number = models.TextField(db_column='Number', null=True, verbose_name='Cruise ID', validators=[validate_commas])   
    startdate = models.DateField(db_column='StartDate', blank=True, null=True, verbose_name='Start date')   
    enddate = models.DateField(db_column='EndDate', blank=True, null=True, verbose_name='End date')   
    winchnotes = models.TextField(db_column='WinchNotes', blank=True, null=True, verbose_name='Winch Notes', validators=[validate_commas])   
    scienceprovidedwinchnotes = models.TextField(db_column='ScienceProvidedWinch', blank=True, null=True, verbose_name='Science Provided Winch', validators=[validate_commas])   
    # For the cruise report's header; the cruise form can fill them in from OpenVDM (openvdm.py).
    name = models.TextField(blank=True, default='', verbose_name='Cruise name')
    chief_scientist = models.TextField(blank=True, default='', verbose_name='Chief scientist')
    location = models.TextField(blank=True, default='', verbose_name='Location')
    start_port = models.TextField(blank=True, default='', verbose_name='Start port')
    end_port = models.TextField(blank=True, default='', verbose_name='End port')

    class Meta:
        managed = True
        db_table = 'Cruise'
        verbose_name_plural = 'cruise'

    def __str__(self):
        return str(self.number)

    @property
    def format_startdate(self):
        if not self.startdate:
            return ""
        return self.startdate.strftime("%Y-%m-%d")

    @property
    def format_enddate(self):
        if not self.enddate:
            return
        date=self.enddate
        formatdate=date.strftime("%Y-%m-%d")
        return formatdate

class CutbackRetermination(models.Model):
    """A cutback or retermination at one end of a tension member.

    A wet-end cutback records the new wet end tag; the dry end tag the wire
    had then is kept with it. A dry-end cutback records the new dry end tag
    (which also becomes the wire's) and carries the wet end tag over from
    the cutback before it. Either may reset the wire's cast count.
    """
    WET = 'wet'
    DRY = 'dry'
    ENDS = [(WET, 'Wet end'), (DRY, 'Dry end')]

    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    end = models.CharField(max_length=3, choices=ENDS, default=WET, verbose_name='End cut')
    resets_cast_count = models.BooleanField(
        default=True, verbose_name='Reset the cast count',
        help_text='Count "casts since last cutback" from this cutback.')
    wetendtag = models.IntegerField(db_column='WetEndTag', blank=True, null=True, verbose_name='Wet end tag value (m)')  
    dryendtag = models.IntegerField(db_column='DryEndTag', blank=True, null=True, verbose_name='Dry end tag value (m)')  
    wire = models.ForeignKey('Wire', models.DO_NOTHING, db_column='WireId', blank=True, null=True, related_name='wire_cutback_retermination', verbose_name='Tension member')  
    operator = models.TextField(db_column='Operator', blank=True, null=True, verbose_name='Operator', validators=[validate_commas],
                                help_text='Kept as a name, so it stays on the record if the operator is later made inactive or removed.')
    terminationtype = models.ForeignKey('TerminationType', models.DO_NOTHING, db_column='TerminationType', blank=True, null=True, related_name='wire_termination_type', verbose_name='Termination type')  
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='Notes', validators=[validate_commas])  
    date = models.DateField(db_column='Date', blank=True, null=True, verbose_name='Date', validators=[MaxValueValidator(limit_value=date.today)])
    lengthaftercutback = models.IntegerField(db_column='LengthAfterCutback', blank=True, null=True, verbose_name='Length after cutback')  

    class Meta:
        managed = True
        db_table = 'CutbackRetermination'
        verbose_name_plural = "CutbackRetermination"

    def __str__(self):
        return str(self.date)

    @property
    def wire_dry_end_tag(self):
        if not self.wire_id:
            return None
        return self.wire.dryendtag

    @staticmethod
    def previous_for(wire, when, cutback=None):
        """The wire's cutback before one dated `when`: its latest other
        cutback on or before that date. Cutbacks on the same day count in
        the order entered: all of them come before a new one, only those
        entered earlier before an existing one (`cutback`, being edited)."""
        if wire is None:
            return None
        before = wire.wire_cutback_retermination.all()
        pk = cutback.pk if cutback is not None else None
        if pk:
            before = before.exclude(pk=pk)
        if when is not None:
            same_day = Q(date=when, id__lt=pk) if pk else Q(date=when)
            before = before.filter(Q(date__lt=when) | same_day)
        return before.order_by('date', 'id').last()

    def tags_before(self, previous):
        """(wet, dry) tags in effect before this cutback, from `previous`;
        its dry end tag falls back to the wire's."""
        if previous is None:
            return None, self.wire_dry_end_tag
        dry = previous.dryendtag if previous.dryendtag is not None else self.wire_dry_end_tag
        return previous.wetendtag, dry

    @property
    def length(self):
        return self._length_from_tags()

    @property
    def format_date(self):
        if self.date:
            date=self.date
            formatdate=date.strftime("%Y-%m-%d")
            return formatdate

    def _length_from_tags(self):
        """Length between the wet and dry end tags, or None if either is
        unknown. Uses the dry end tag kept with this cutback, so editing an
        old cutback doesn't pick up a later dry end tag; a dry end tag of 0
        counts."""
        dry=self.dryendtag if self.dryendtag is not None else self.wire_dry_end_tag
        wet=self.wetendtag
        if dry is None or wet is None:
            return None
        return abs(int(wet-dry))

    def submit_length(self):
        length=self._length_from_tags()
        if length is not None:
            self.lengthaftercutback=length

    def submit_dry_end_tag(self):
        if self.wire_dry_end_tag is not None:
            self.dryendtag=self.wire_dry_end_tag

    def edit_length(self):
        self.submit_length()

class LubricationType(models.Model):
    """A lubricant a lubrication can use: the choices under Setup."""
    id = models.AutoField(db_column='Id', primary_key=True)
    name = models.TextField(db_column='Name', unique=True, verbose_name='Lubrication type', validators=[validate_commas])

    class Meta:
        managed = True
        db_table = 'LubricationType'
        ordering = ['name']

    def __str__(self):
        return str(self.name)


class TerminationType(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    name = models.TextField(db_column='Name', blank=True, null=False, verbose_name='Termination type', validators=[validate_commas])  
    
    class Meta:
        managed = True
        db_table = 'TerminationType'
        verbose_name_plural = "TerminationType"

    def __str__(self):
        return str(self.name)


class DeploymentType(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    status = models.BooleanField(db_column='Status', blank=True, null=True, default=True, verbose_name='Active',
                                 help_text='Only active deployment types can be chosen for new casts.')
    name = models.TextField(db_column='Name', null=True, verbose_name='Name', validators=[validate_commas])
    equipment = models.TextField(db_column='Equipment', blank=True, null=True, verbose_name='Equipment', validators=[validate_commas])  
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='Notes', validators=[validate_commas])  

    class Meta:
        managed = True
        db_table = 'DeploymentType'
        verbose_name_plural = "DeploymentType"
        ordering = ['name']

    def get_absolute_url(self):
        return reverse('deploymentlist')  # Deployment types have no page of their own.

    def __str__(self):
        return str(self.name)

class Dynomometer(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    name = models.TextField(db_column='Name', blank=True, null=True, verbose_name='Name', validators=[validate_commas])  
    dynomometertype = models.TextField(db_column='DynomometerType', blank=True, null=True, verbose_name='Dynomometer type', validators=[validate_commas])  
    comments = models.TextField(db_column='Comments', blank=True, null=True, verbose_name='notes', validators=[validate_commas])  

    class Meta:
        managed = True
        db_table = 'Dynomometer'
        verbose_name_plural = "Dynomometer"

    def __str__(self):
        return str(self.name)

class Frame(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    name = models.TextField(db_column='Name', blank=True, null=True, verbose_name='Name', validators=[validate_commas])  
    frametype = models.TextField(db_column='FrameType', blank=True, null=True, verbose_name='Frame type', validators=[validate_commas])  

    class Meta:
        managed = True
        db_table = 'Frame'
        verbose_name_plural = "Frame"

    def __str__(self):
        return str(self.name)

class Lubrication(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    wire = models.ForeignKey('Wire', models.DO_NOTHING, db_column='WireId', blank=True, null=True, verbose_name='Tension member')  
    operator = models.TextField(db_column='Operator', blank=True, null=True, verbose_name='Operator', validators=[validate_commas],
                                help_text='Kept as a name, so it stays on the record if the operator is later made inactive or removed.')
    lubricationtype = models.ForeignKey('LubricationType', models.DO_NOTHING, db_column='LubricationType', blank=True, null=True, related_name='lubrications', verbose_name='Lubrication type')
    date = models.DateField(db_column='Date', blank=True, null=True, verbose_name='Date', validators=[MaxValueValidator(limit_value=date.today)])  
    lubelength = models.IntegerField(db_column='LubeLength', blank=True, null=True, verbose_name='Length lubed')
    lubestartmetermark = models.IntegerField(db_column='LubeStartMeterMark', blank=True, null=True, verbose_name='Start meter mark')
    lubeendmetermark = models.IntegerField(db_column='LubeEndMeterMark', blank=True, null=True, verbose_name='End meter mark')
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='Notes', validators=[validate_commas])  

    class Meta:
        managed = True
        db_table = 'Lubrication'
        verbose_name_plural = "Lubrication"

    def __str__(self):
        return str(self.date)

    @property
    def format_date(self):
        if not self.date:
            return ""
        return self.date.strftime("%Y-%m-%d")

# The lowest factor of safety a tension member may be given: lower values
# would allow a safe working tension too close to the breaking load.
MIN_FACTOR_OF_SAFETY = 1.5

# The UNOLS Wire Pool maintenance policy (2015): a tension member shall be
# lubricated at least once every 12 months, the default for each tension
# member's lubrication interval.
LUBRICATION_INTERVAL_MONTHS = 12
# Maintenance (lubrication, break tests, calibrations) counts as due soon this many days
# ahead: two cruises' warning, as most last about three weeks.
MAINTENANCE_DUE_SOON_DAYS = 45


def add_months(day, months):
    """`day` plus whole months, on the last day of the month if it is
    shorter (2024-02-29 + 12 months is 2025-02-28)."""
    import calendar
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


class LubricationDue:
    """When an active tension member is next due for lubrication: its
    lubrication interval after its latest lubrication, or after it was
    acquired if it has never been lubricated."""

    def __init__(self, wire, today=None):
        today = today or date.today()
        self.last = (Lubrication.objects.filter(wire=wire, date__isnull=False)
                     .order_by('date', 'id').last())
        start = self.last.date if self.last else wire.dateacquired
        self.since = 'last lubricated' if self.last else 'acquired'
        self.interval = wire.lubrication_interval_months or LUBRICATION_INTERVAL_MONTHS
        self.due = add_months(start, self.interval) if start else None
        self.days_left = (self.due - today).days if self.due else None

    @property
    def overdue(self):
        return self.days_left is not None and self.days_left < 0

    @property
    def soon(self):
        return self.days_left is not None and 0 <= self.days_left <= MAINTENANCE_DUE_SOON_DAYS

    @property
    def days_overdue(self):
        return -self.days_left if self.overdue else 0


class FactorOfSafety(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    factorofsafety = models.FloatField(db_column='FactorofSafety', blank=False, null=False, default=5.0, verbose_name='Factor of safety',
                                       validators=[MinValueValidator(MIN_FACTOR_OF_SAFETY)],
                                       help_text=f'At least {MIN_FACTOR_OF_SAFETY}.')

    class Meta:
        managed = True
        db_table = 'FactorOfSafety'
        verbose_name_plural = "FactorOfSafety"
        ordering = ['factorofsafety']
        
    def __str__(self):
        return str(self.factorofsafety)

class SiteSettings(models.Model):
    """Settings for the whole installation: one WireLog runs on one vessel.

    There is only ever one row; use SiteSettings.load() to get it.
    """
    vessel_name = models.TextField(
        blank=True, default='', verbose_name='Vessel name',
        validators=[validate_commas],
        help_text='Shown on reports, e.g. the UNOLS tension member report.')
    institution = models.TextField(
        blank=True, default='', verbose_name='Operating institution',
        validators=[validate_commas],
        help_text='The institution that operates the vessel.')
    contact_email = models.EmailField(
        blank=True, default='', verbose_name='Contact email',
        help_text='Who to contact about the wire logs and RVSS reports, e.g. the marine technicians.')
    # The OpenVDM address and the cruise package, navigation and report theme paths are
    # installation settings, in .env (settings.py).

    class Meta:
        verbose_name = 'Site settings'
        verbose_name_plural = 'Site settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return self.vessel_name or 'Site settings'


class Winch(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    name = models.TextField(db_column='Name', null=True, verbose_name='Name', validators=[validate_commas])
    manufacturer = models.TextField(db_column='Manufacturer', blank=True, null=True, verbose_name='Manufacturer', validators=[validate_commas])  
    model = models.TextField(blank=True, null=True, verbose_name='Model', validators=[validate_commas])
    serial_number = models.TextField(blank=True, null=True, verbose_name='Serial number', validators=[validate_commas])
    status = models.BooleanField(db_column='Status', blank=True, null=True, default=True, verbose_name='Active',
                                 help_text='Only active winches can be chosen for new casts and wire assignments.')

    class Meta:
        managed = True
        db_table = 'Winch'
        verbose_name_plural = "Winch"
        ordering = ['name']

    def get_absolute_url(self):
        return reverse('winchdetail', kwargs={'pk':self.pk})

    @property
    def monitoring_system(self):
        """The tension monitoring system for reports: as entered, else the message format of
        its enabled UDP streams (#25)."""
        if self.tension_monitoring_system:
            return self.tension_monitoring_system
        names = sorted({s.format.name for s in self.udp_streams.filter(enabled=True)})
        return ', '.join(names)

    def __str__(self):
        return str(self.name)

    # Logging configuration
    LOGGING_INACTIVE_CHOICES = [
        ('ignore', 'Ignore unchanged data'),
        ('periodic', 'Log periodically'),
    ]

    logging_tension_threshold = models.FloatField(
        default=0,
        verbose_name='Minimum tension change (lbs)'
    )

    logging_speed_threshold = models.FloatField(
        default=0,
        verbose_name='Minimum payout speed change (m/min)'
    )

    logging_inactive_mode = models.CharField(
        max_length=20,
        choices=LOGGING_INACTIVE_CHOICES,
        default='ignore',
        verbose_name='Inactive logging behavior'
    )

    logging_interval_minutes = models.PositiveIntegerField(
        default=5,
        verbose_name='Inactive logging interval (minutes)'
    )

    logging_binning_enabled = models.BooleanField(
        default=False,
        verbose_name='Enable data binning'
    )

    logging_bin_seconds = models.PositiveIntegerField(
        default=1,
        verbose_name='Data bin duration (seconds)'
    )

    tension_monitoring_system = models.TextField(
        blank=True, default='', verbose_name='Tension monitoring system',
        help_text='e.g. LCI-90i. Shown on the RVSS report.')
    tension_display_rate = models.FloatField(
        blank=True, null=True, verbose_name='Tension display rate (Hz)',
        validators=[MinValueValidator(0)],
        help_text="How often the tension display at the winch operator's station updates. "
                  "RVSS Appendix A sets a minimum for each factor of safety.")

    cast_times_by_receive_time = models.BooleanField(
        default=False,
        verbose_name="Match casts by the logger's receive time",
        help_text="For a winch whose display clock is wrong: end of cast finds the cast's readings "
                  "by when the logger received them, on the server's clock like the cast's start "
                  "and end, instead of by the display's time. Readings logged before WireLog "
                  "stored receive times are still found by the display's time."
    )

    # Automatic casts (auto_casts.py): the logger starts and ends casts from the payout, as
    # winch-data-processing finds deployments, crediting them to the automatic operator.
    auto_start_casts = models.BooleanField(
        default=False, verbose_name='Start casts automatically',
        help_text='When the payout passes the deploy payout and no cast is open, the logger starts one, '
                  'from 5 minutes before (for the lift), as Winch Wench.')
    auto_end_casts = models.BooleanField(
        default=False, verbose_name='End casts automatically',
        help_text="When the payout has been back under the deploy payout for the time on deck, the logger "
                  "ends the open cast (started by hand or not), as Winch Wench.")
    auto_cast_payout = models.FloatField(
        default=10.0, validators=[MinValueValidator(0.1)], verbose_name='Deploy payout (m)',
        help_text='Past this payout the package is deployed. RVSS checks use 10 m.')
    auto_cast_idle_seconds = models.PositiveIntegerField(
        default=120, validators=[MinValueValidator(10)], verbose_name='Time on deck to end (s)',
        help_text='A dip back under the deploy payout shorter than this stays in the cast. RVSS checks use 120 s.')
    auto_cast_deployment_type = models.ForeignKey(
        'DeploymentType', models.SET_NULL, blank=True, null=True, related_name='+',
        verbose_name='Deployment type of automatic casts',
        help_text='Blank: left for the operator to fill in.')

    @property
    def active_wire(self):
        """The wire on this winch: the wire in its latest location record,
        if that wire's own latest location is still this winch."""
        # Moves on the same day count in the order they were entered.
        lastlocation = self.wirelocation_set.order_by('date', 'id').last()
        lastwire = lastlocation.active_wire if lastlocation else None
        if lastwire and lastwire.active_winch == self:
            return lastwire
        return None

    def load_cells_on(self, when=None):
        """The load cells measuring this winch on `when` (None: now): normally one."""
        return [cell for cell in LoadCell.objects.filter(moves__isnull=False).distinct()
                if (winch := cell.measures(when)) is not None and winch.pk == self.pk]

    def load_cell_on(self, when=None):
        """The load cell measuring this winch's tension on `when` (None: now), or None."""
        cells = self.load_cells_on(when)
        return cells[0] if cells else None

    def measuring(self, when=None):
        """(load cell, the sheave it's in or None, that sheave's position) measuring this
        winch's tension on `when`, or None without one: for pages that link them."""
        cell = self.load_cell_on(when)
        if cell is None:
            return None
        install = cell.install_on(when)
        if install.sheave_id:
            move = SheaveMove.previous_for(install.sheave, when)
            return cell, install.sheave, move.position
        return cell, None, None

    def measuring_point(self, when=None):
        """Where this winch's tension is measured on `when`, in words, or None."""
        found = self.measuring(when)
        if found is None:
            return None
        cell, sheave, position = found
        if sheave is not None:
            return f'{cell}, in sheave {sheave} (position {position})'
        return f'{cell}, in the winch'

    def calibrations_on(self, when=None):
        """Calibrations in force for this winch on `when` (None: now): those of the load cell
        measuring it then, dated on or before `when`. Without a measuring load cell, the
        winch's own calibrations with no load cell (entered before load cells were kept)."""
        cell = self.load_cell_on(when)
        if cell is not None:
            calibrations = Calibration.objects.filter(load_cell=cell)
        else:
            calibrations = Calibration.objects.filter(winch=self, load_cell__isnull=True)
        if when is not None:
            calibrations = calibrations.filter(Q(date__lte=when) | Q(date__isnull=True))
        return calibrations

    def state_on(self, when=None):
        """Its state on `when` (None: now), as equipment_state.State, from its state moves
        (WinchMove). One with none is in use, as winches were before states were kept."""
        move = WinchMove.previous_for(self, when)
        if move is None:
            return equipment_state.State(equipment_state.IN_USE)
        return equipment_state.State(move.state, move)

    @property
    def state(self):
        return self.state_on()

    def held_on(self, when=None):
        """What's on or in it on `when`, in words: its tension member, sheaves and load cells
        (each must come off before it's retired)."""
        held = []
        if (wire := self.wire_on(when or date.today())) is not None:
            held.append(f'tension member {wire}')
        held += [f'sheave {s}' for s in self.sheave_train(when)]
        held += [f'load cell {c}' for c in LoadCell.objects.filter(moves__winch=self).distinct()
                 if (i := c.install_on(when)) is not None and i.winch_id == self.pk]
        return held

    def sheave_train(self, when=None):
        """The sheaves on this winch on date `when` (None: now), in order, each with its
        `position` set: those whose move in effect then put them here."""
        train = []
        for sheave in Sheave.objects.filter(moves__winch=self).distinct():
            move = SheaveMove.previous_for(sheave, when)
            if move is not None and move.winch_id == self.pk:
                sheave.position = move.position
                train.append(sheave)
        return sorted(train, key=lambda s: (s.position or 0, s.name))

    def wire_on(self, when):
        """The tension member on this winch on date `when`: one whose move
        in effect that day (WireLocation.previous_for) put it here. If the
        records give more than one, the one moved here last. None if none."""
        moves = self.wirelocation_set.filter(
            Q(date__lte=when) | Q(date__isnull=True), wireid__isnull=False)
        best = None
        for wire_id in set(moves.values_list('wireid', flat=True)):
            move = WireLocation.previous_for(wire_id, when)
            if move is None or move.winch_id != self.pk:
                continue
            key = (move.date or date.min, move.pk)
            if best is None or key > (best.date or date.min, best.pk):
                best = move
        return best.wireid if best else None

class UDPStream(models.Model):
    winch = models.ForeignKey(
        'Winch',
        on_delete=models.CASCADE,
        related_name='udp_streams',
        verbose_name='Winch'
    )
    listen_address = models.GenericIPAddressField(
        default='0.0.0.0',
        verbose_name='Listen address'
    )
    port = models.PositiveIntegerField(
        verbose_name='UDP port'
    )
    enabled = models.BooleanField(
        default=True,
        verbose_name='Enabled'
    )
    # What the monitor on this stream sends (wwdb/formats), and which device it is (#25)
    message_format = models.CharField(
        max_length=40, default='lci90', verbose_name='Message format',
        help_text="The winch monitor's model. Each sends its own message format.")
    device_id = models.CharField(
        max_length=40, blank=True, verbose_name='Device ID',
        help_text='For formats whose messages name the device, e.g. the LCI-90\'s controller ID. '
                  'Messages from another device are refused. Leave blank to accept any.')

    class Meta:
        ordering = ['winch', 'port']
        verbose_name = 'UDP stream'
        verbose_name_plural = 'UDP streams'

    def __str__(self):
        return f"{self.winch} - UDP {self.port}"

    @property
    def format(self):
        from wwdb import formats
        return formats.FORMATS.get(self.message_format) or formats.get(formats.DEFAULT)

    def clean(self):
        from wwdb import formats
        if self.message_format not in formats.FORMATS:
            raise ValidationError({'message_format': 'Choose a message format.'})
        if not self.format.has_device_id:
            self.device_id = ''
        

class WinchOperator(models.Model):
    """A winch operator, as chosen when starting and ending a cast.

    Only active operators are offered for new casts. (Migration 0012 merged
    the old first name, last name and user name fields into `name`.)
    """
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)
    name = models.TextField(db_column='Name', verbose_name='Name', validators=[validate_commas])
    status = models.BooleanField(db_column='Status', blank=True, null=True, default=True, verbose_name='Active')
    # WireLog itself, for casts it starts or ends (auto_casts.py): "Winch Wench". Inactive, so
    # it's never offered for a cast, and it can't be edited or deleted.
    is_automatic = models.BooleanField(default=False, editable=False)

    AUTOMATIC_NAME = 'Winch Wench'

    @classmethod
    def automatic(cls):
        """The automatic operator, made if it's missing."""
        operator = cls.objects.filter(is_automatic=True).first()
        if operator is None:
            operator = cls.objects.create(name=cls.AUTOMATIC_NAME, status=False, is_automatic=True)
        return operator

    class Meta:
        managed = True
        db_table = 'WinchOperator'
        verbose_name_plural = "WinchOperator"
        ordering = ['name']

    def get_absolute_url(self):
        return reverse('operatorlist')  # Operators have no page of their own.

    def __str__(self):
        return self.name

class WireRopeData(models.Model):
    """A wire type: one cable product, shared by every tension member of it."""

    MECHANICAL = 'mechanical'
    ELECTRO_MECHANICAL = 'electro-mechanical'
    ELECTRO_OPTICAL = 'electro-optical'
    SYNTHETIC = 'synthetic'
    CABLE_TYPES = [
        (MECHANICAL, 'Mechanical'),
        (ELECTRO_MECHANICAL, 'Electro-mechanical'),
        (ELECTRO_OPTICAL, 'Electro-optical'),
        (SYNTHETIC, 'Synthetic'),
    ]

    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    name = models.TextField(db_column='Name', null=True, verbose_name='Name', validators=[validate_commas],
                            help_text='A short label, e.g. "322 EM" or "9/16 3x19".')
    diameter = models.DecimalField(max_digits=6, decimal_places=4, blank=True, null=True,
                                   verbose_name='Diameter (in)', help_text='Nominal diameter in inches, e.g. 0.322.')
    construction = models.TextField(blank=True, null=True, verbose_name='Construction', validators=[validate_commas],
                                    help_text='e.g. 3x19 or 1x19.')
    manufacturer = models.TextField(db_column='Manufacturer',blank=True, null=True, verbose_name='Manufacturer', validators=[validate_commas])
    manufacturerpartnumber = models.TextField(db_column='ManufacturerPartNumber', blank=True, null=True, verbose_name='Manufacturer part number', validators=[validate_commas])  
    cabletype = models.TextField(db_column='CableType', blank=True, null=True, verbose_name='Cable type',
                                 choices=CABLE_TYPES)
    nominalbreakingload = models.IntegerField(db_column='nominalbreakingload', blank=True, null=True, verbose_name='Nominal breaking load (lbf)')  
    largest_wire_diameter = models.DecimalField(
        max_digits=6, decimal_places=4, blank=True, null=True, verbose_name='Largest wire diameter (in)',
        help_text='d1: the largest armor (or outer) wire, for the sheave D/d1 check in RVSS Appendix A.')
    weightperfoot = models.FloatField(db_column='WeightPerFoot', blank=True, null=True, verbose_name='Weight per foot (lb/ft)')  
    
    class Meta:
        managed = True
        db_table = 'WireRopeData'
        verbose_name_plural = 'WireRopeData'

    def __str__(self):
        return f"{self.name or ''} - {self.manufacturer or ''}"

    @property
    def diameter_display(self):
        """The diameter without trailing zeros, e.g. "0.322" or "0.5625"."""
        if self.diameter is None:
            return ''
        return format(Decimal(self.diameter).normalize(), 'f')

class Wire(models.Model):
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    wirerope = models.ForeignKey(WireRopeData, models.DO_NOTHING, db_column='WireRopeId', blank=True, null=True, verbose_name='Wire type')    
    manufacturerid = models.TextField(db_column='ManufacturerId', blank=True, null=True, verbose_name='Manufacturer serial number', validators=[validate_commas],
                                      help_text="The cable maker's serial number for this length of cable, as on its reel tag or test certificate.")
    nsfid = models.TextField(db_column='NsfId', blank=True, null=True, verbose_name='Tension member ID', validators=[validate_commas],
                             help_text='The NSF Wire Pool ID for pool wires, or your own ID otherwise.')  
    dateacquired = models.DateField(db_column='DateAcquired', blank=True, null=True, verbose_name='Date acquired', validators=[MaxValueValidator(limit_value=date.today)])  
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='notes', validators=[validate_commas])  
    status = models.BooleanField(db_column='Status', blank=True, null=True, default=True, verbose_name='Active',
                                 help_text='Uncheck when the tension member is retired (returned to the pool, scrapped or sold). Retired ones are not offered in the forms; their records are kept.')
    factorofsafety = models.ForeignKey(FactorOfSafety, models.DO_NOTHING, db_column='FactorofSafety', blank=True, null=True, related_name='wirefactorofsafety', verbose_name='Factor of safety',
                                       limit_choices_to={'factorofsafety__gte': MIN_FACTOR_OF_SAFETY})
    dryendtag = models.IntegerField(db_column='DryEndTag', blank=True, null=True, verbose_name='Dry end tag value (m)')  
    lubrication_interval_months = models.PositiveSmallIntegerField(
        db_column='LubricationIntervalMonths', default=LUBRICATION_INTERVAL_MONTHS,
        validators=[MinValueValidator(1), MaxValueValidator(LUBRICATION_INTERVAL_MONTHS)],
        verbose_name='Lubrication interval (months)',
        help_text=f'How often it should be lubricated. The UNOLS Wire Pool asks for at least every '
                  f'{LUBRICATION_INTERVAL_MONTHS} months; shorten it for heavy use or exposure.')

    class Meta:
        managed = True
        db_table = 'Wire'
        verbose_name_plural = "Wire"


    def get_absolute_url(self):
        return reverse('wiredetail', kwargs={'pk':self.pk})

    def __str__(self):
        return str(self.nsfid)

    @property
    def active_wire_location(self):
        if not self.wirelocation_set:
            return None
        # Moves on the same day count in the order they were entered.
        d=self.wirelocation_set.order_by('date', 'id').last()
        return d

    def state_on(self, when=None):
        """Its state on `when` (None: now), as equipment_state.State: on a winch, the
        winch's; on a storage drum, its own. One never moved is not in use."""
        move = WireLocation.previous_for(self, when)
        if move is None:
            return equipment_state.State(equipment_state.NOT_IN_USE)
        if move.winch_id:
            return move.winch.state_on(when).held_by(move.winch)
        return equipment_state.State(move.state or equipment_state.NOT_IN_USE, move)

    @property
    def state(self):
        return self.state_on()

    @property
    def active_winch(self):
        if not self.active_wire_location:
            return None
        d=self.active_wire_location.winch
        return d

    @property 
    def active_wire_cutback(self):
        if self.wire_cutback_retermination:
            # Cutbacks on the same day count in the order they were entered.
            c=self.wire_cutback_retermination.order_by('date', 'id').last()
            return c    

    @property
    def active_wetendtag(self):
        if self.active_wire_cutback:
            w=self.active_wire_cutback.wetendtag
            return w

    @property
    def active_dryendtag(self):
        if self.active_wire_cutback:
            w=self.active_wire_cutback.dryendtag
            return w

    @property
    def last_cast_count_reset(self):
        """The latest cutback that resets the cast count, if any."""
        return (self.wire_cutback_retermination.filter(resets_cast_count=True)
                .order_by('date', 'id').last())

    @property 
    def active_length(self):
        if not self.active_wire_cutback:
            return None
        wetend = self.active_wire_cutback.wetendtag
        if self.dryendtag is None or wetend is None:
            return None
        return abs(wetend - self.dryendtag)
    @property
    def active_break_test(self):
        b=self.wire_break_test.order_by('date').last()
        return b

    @property
    def tested_breaking_load(self):
        if not self.active_break_test:
            return None
        f=self.active_break_test.testedbreakingload
        return f

    @property
    def nominal_breaking_load(self):
        # A wire's rope type is optional; without one there is no nominal load.
        if not self.wirerope_id:
            return None
        return self.wirerope.nominalbreakingload

    @property
    def absolute_breaking_load(self):
        """The lower of the nominal and tested breaking loads.

        None until the wire has a tested breaking load, as before. A wire
        with no nominal load (no rope type, or none entered) uses the tested
        load. Missing values used to crash the wire list.
        """
        return self._breaking_load(self.tested_breaking_load)

    def _breaking_load(self, tested):
        if tested is None:
            return None
        nominal = self.nominal_breaking_load
        if nominal is None:
            return tested
        return min(nominal, tested)

    def break_test_on(self, when):
        """The break test in effect on date `when`: the latest on or before
        it (undated ones count as the earliest). Before the first dated test,
        the earliest one, which holds the tension member's initial tested
        breaking load."""
        tests = self.wire_break_test.order_by('date', 'id')
        return (tests.filter(Q(date__lte=when) | Q(date__isnull=True)).last()
                or tests.first())

    def safe_working_tension_on(self, when):
        """The safe working tension on date `when`: from the break test in
        effect then, and the tension member's factor of safety, which keeps
        no history, so it is always the current one."""
        test = self.break_test_on(when)
        load = self._breaking_load(test.testedbreakingload if test else None)
        factor = self.factorofsafety.factorofsafety if self.factorofsafety_id else None
        if not factor or not load:
            return None
        return int(load / factor)

    @property
    def factor_of_safety_below_minimum(self):
        """True for a wire given a factor of safety before the minimum applied."""
        return bool(self.factorofsafety_id
                    and self.factorofsafety.factorofsafety < MIN_FACTOR_OF_SAFETY)

    @property 
    def safe_working_tension(self):
        if not self.factorofsafety:
            return None
        if not self.factorofsafety.factorofsafety:
            return None
        if not self.absolute_breaking_load:
            return None
        s=self.factorofsafety.factorofsafety
        i=self.absolute_breaking_load
        swl=i/s 
        swl=int(swl)
        return swl


class Sheave(models.Model):
    """A sheave or load-carrying roller, as a piece of equipment: RVSS Appendix A checks its
    tread diameter (D) against the tension member's diameter (D/d) and its groove. Where it
    is comes from its moves (SheaveMove): on a winch's sheave train at a position, or in
    storage. Being one object, it's on one winch at a time."""
    name = models.TextField(verbose_name='Name', validators=[validate_commas],
                            help_text='e.g. A-frame block, Level wind.')
    serial_number = models.CharField(max_length=100, blank=True, default='', verbose_name='Serial number')
    manufacturer = models.CharField(max_length=100, blank=True, default='', verbose_name='Manufacturer')
    tread_diameter = models.DecimalField(
        max_digits=7, decimal_places=3, verbose_name='Tread diameter (in)',
        validators=[MinValueValidator(Decimal('0.001'))],
        help_text='D: the root diameter, where the tension member sits.')
    groove_width = models.DecimalField(
        max_digits=6, decimal_places=3, blank=True, null=True, verbose_name='Groove width (in)',
        validators=[MinValueValidator(Decimal('0.001'))])
    status = models.BooleanField(default=True, verbose_name='Active')
    notes = models.TextField(blank=True, default='', verbose_name='Notes', validators=[validate_commas])

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return f'{self.name} ({self.serial_number})' if self.serial_number else self.name

    @property
    def current_move(self):
        """Its move in effect now, or None if it has never been placed."""
        return SheaveMove.previous_for(self, None)

    @property
    def place(self):
        move = self.current_move
        return move.place if move else 'Not placed yet'

    def state_on(self, when=None):
        """Its state on `when` (None: now): on a winch, the winch's; off one, its own. One
        never moved is not in use."""
        move = SheaveMove.previous_for(self, when)
        if move is None:
            return equipment_state.State(equipment_state.NOT_IN_USE)
        if move.winch_id:
            return move.winch.state_on(when).held_by(move.winch)
        return equipment_state.State(move.state or equipment_state.NOT_IN_USE, move)

    @property
    def state(self):
        return self.state_on()


class SheaveMove(StateFields):
    """A sheave going onto a winch's sheave train at a position, or off it into a state (no
    winch: equipment_state), on a date. No date means before records began: the sheave was
    there from the start."""
    sheave = models.ForeignKey(Sheave, on_delete=models.CASCADE, related_name='moves', verbose_name='Sheave')
    date = models.DateField(blank=True, null=True, verbose_name='Date',
                            validators=[MaxValueValidator(limit_value=date.today)])
    winch = models.ForeignKey('Winch', on_delete=models.PROTECT, blank=True, null=True,
                              related_name='sheave_moves', verbose_name='Winch')
    position = models.PositiveSmallIntegerField(
        blank=True, null=True, verbose_name='Position',
        validators=[MinValueValidator(1)], help_text='In the sheave train, from the winch (1) to the water.')
    enteredby = models.ForeignKey(User, models.SET_NULL, blank=True, null=True, verbose_name='Entered by')
    notes = models.TextField(blank=True, default='', verbose_name='Notes', validators=[validate_commas])

    class Meta:
        ordering = [models.F('date').asc(nulls_first=True), 'id']

    def __str__(self):
        return f'{self.sheave}: {self.place}'

    @property
    def place(self):
        if self.winch_id:
            return f'{self.winch}, position {self.position}'
        return equipment_state.unheld_place(self.state)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        equipment_state.sync_status(self.sheave, SheaveMove.objects.filter(sheave=self.sheave_id))

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        equipment_state.sync_status(self.sheave, SheaveMove.objects.filter(sheave=self.sheave_id))
        return result

    def histories(self):
        """For equipment_history, of an existing move: the sheave's moves, and the moves onto
        the winch it put it on and the one it took it from."""
        from wwdb.equipment_history import previous_in
        own = SheaveMove.objects.filter(sheave=self.sheave_id)
        found = [(str(self.sheave), own)]
        previous = previous_in(own, self)
        for winch_id in {self.winch_id, previous.winch_id if previous else None} - {None}:
            winch = Winch.objects.get(pk=winch_id)
            found.append((str(winch), SheaveMove.objects.filter(winch=winch)))
        return found

    @staticmethod
    def previous_for(sheave, when, move=None):
        """The sheave's move in effect on date `when` (None: now), before `move` (one being
        edited) or before a new one: its latest move on or before that date. Moves on the
        same day count in the order entered; moves with no date count as the earliest."""
        moves = SheaveMove.objects.filter(sheave=sheave).select_related('winch')
        if move is not None and move.pk:
            moves = moves.exclude(pk=move.pk)
        if when is not None:
            same_day = Q(date=when, id__lt=move.pk) if move is not None and move.pk else Q(date=when)
            moves = moves.filter(Q(date__lt=when) | same_day | Q(date__isnull=True))
        return moves.order_by(models.F('date').asc(nulls_first=True), 'id').last()


class LoadCell(models.Model):
    """A load cell, as a piece of equipment: what measures a winch's tension, and what a
    calibration calibrates. Where it is comes from its installs (LoadCellMove): in a winch
    (e.g. a load pin), in a sheave (e.g. an instrumented overboarding sheave), or out of them in
    a state (equipment_state).
    The winch it measures is worked out: its own, or its sheave's on that date."""
    name = models.TextField(verbose_name='Name', validators=[validate_commas],
                            help_text='e.g. Overboarding sheave load pin.')
    serial_number = models.CharField(max_length=100, blank=True, default='', verbose_name='Serial number')
    manufacturer = models.CharField(max_length=100, blank=True, default='', verbose_name='Manufacturer')
    model = models.CharField(max_length=100, blank=True, default='', verbose_name='Model')
    capacity = models.FloatField(blank=True, null=True, validators=[MinValueValidator(0)],
                                 verbose_name='Capacity (lbs)')
    status = models.BooleanField(default=True, verbose_name='Active')
    notes = models.TextField(blank=True, default='', verbose_name='Notes', validators=[validate_commas])

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return f'{self.name} ({self.serial_number})' if self.serial_number else self.name

    def install_on(self, when=None):
        """Its install in effect on date `when` (None: now), or None."""
        return LoadCellMove.previous_for(self, when)

    def state_on(self, when=None):
        """Its state on `when` (None: now): in a winch or sheave, that one's; out of one, its
        own. One never installed is not in use."""
        install = self.install_on(when)
        if install is None:
            return equipment_state.State(equipment_state.NOT_IN_USE)
        if install.winch_id:
            return install.winch.state_on(when).held_by(install.winch)
        if install.sheave_id:
            return install.sheave.state_on(when).held_by(install.sheave)
        return equipment_state.State(install.state or equipment_state.NOT_IN_USE, install)

    @property
    def state(self):
        return self.state_on()

    def measures(self, when=None):
        """The winch whose tension it measures on `when`: the winch it's in, or the winch its
        sheave is on then. None out of them, or in a sheave off any winch."""
        install = self.install_on(when)
        if install is None:
            return None
        if install.winch_id:
            return install.winch
        if install.sheave_id:
            move = SheaveMove.previous_for(install.sheave, when)
            return move.winch if move and move.winch_id else None
        return None

    @property
    def place(self):
        install = self.install_on()
        return install.place if install else 'Not installed yet'


class LoadCellMove(StateFields):
    """A load cell installed in a winch or in a sheave (one of them), or out of them into a
    state (neither: equipment_state), on a date. No date means before records began."""
    load_cell = models.ForeignKey(LoadCell, on_delete=models.CASCADE, related_name='moves', verbose_name='Load cell')
    date = models.DateField(blank=True, null=True, verbose_name='Date',
                            validators=[MaxValueValidator(limit_value=date.today)])
    winch = models.ForeignKey('Winch', on_delete=models.PROTECT, blank=True, null=True,
                              related_name='load_cell_moves', verbose_name='In winch')
    sheave = models.ForeignKey(Sheave, on_delete=models.PROTECT, blank=True, null=True,
                               related_name='load_cell_moves', verbose_name='In sheave')
    enteredby = models.ForeignKey(User, models.SET_NULL, blank=True, null=True, verbose_name='Entered by')
    notes = models.TextField(blank=True, default='', verbose_name='Notes', validators=[validate_commas])

    class Meta:
        ordering = [models.F('date').asc(nulls_first=True), 'id']
        constraints = [models.CheckConstraint(
            condition=Q(winch__isnull=True) | Q(sheave__isnull=True), name='load_cell_in_winch_or_sheave')]

    def __str__(self):
        return f'{self.load_cell}: {self.place}'

    @property
    def place(self):
        if self.winch_id:
            return f'In {self.winch}'
        if self.sheave_id:
            return f'In sheave {self.sheave}'
        return equipment_state.unheld_place(self.state)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        equipment_state.sync_status(self.load_cell, LoadCellMove.objects.filter(load_cell=self.load_cell_id))

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        equipment_state.sync_status(self.load_cell, LoadCellMove.objects.filter(load_cell=self.load_cell_id))
        return result

    def histories(self):
        """For equipment_history, of an existing move: the load cell's moves, and the
        installs into the winch or sheave it went into and the one it came out of."""
        from wwdb.equipment_history import previous_in
        own = LoadCellMove.objects.filter(load_cell=self.load_cell_id)
        found = [(str(self.load_cell), own)]
        previous = previous_in(own, self)
        for move in (self, previous):
            if move is None:
                continue
            if move.winch_id:
                found.append((str(move.winch), LoadCellMove.objects.filter(winch=move.winch_id)))
            if move.sheave_id:
                found.append((f'sheave {move.sheave}', LoadCellMove.objects.filter(sheave=move.sheave_id)))
        return found

    @staticmethod
    def previous_for(load_cell, when, move=None):
        """The load cell's install in effect on date `when` (None: now), before `move` (one
        being edited) or a new one. Same day: in the order entered; no date: earliest."""
        moves = LoadCellMove.objects.filter(load_cell=load_cell).select_related('winch', 'sheave')
        if move is not None and move.pk:
            moves = moves.exclude(pk=move.pk)
        if when is not None:
            same_day = Q(date=when, id__lt=move.pk) if move is not None and move.pk else Q(date=when)
            moves = moves.filter(Q(date__lt=when) | same_day | Q(date__isnull=True))
        return moves.order_by(models.F('date').asc(nulls_first=True), 'id').last()


class WireLocation(StateFields):
    """A tension member going onto a winch, or onto a storage drum in a state (no winch:
    equipment_state), on a date; retiring it takes it off any drum. No date: before records
    began."""
    id = models.AutoField(db_column='Id', primary_key=True, blank=True, null=False)  
    date= models.DateField(db_column='Date', blank=True, null=True, verbose_name='Date', validators=[MaxValueValidator(limit_value=date.today)])  
    enteredby = models.ForeignKey(User, models.DO_NOTHING, db_column='EnteredBy', blank=True, null=True, verbose_name='Entered by')  
    wireid = models.ForeignKey(Wire, models.DO_NOTHING, db_column='WireId', blank=True, null=True, verbose_name='Tension member')  
    operator = models.TextField(db_column='Operator', blank=True, null=True, verbose_name='Operator', validators=[validate_commas],
                                help_text='Kept as a name, so it stays on the record if the operator is later made inactive or removed.')
    winch = models.ForeignKey(Winch, models.DO_NOTHING, db_column='WinchId', blank=True, null=True, verbose_name='Winch')  
    notes = models.TextField(db_column='Notes', blank=True, null=True, verbose_name='notes', validators=[validate_commas])  

    class Meta:
        managed = True
        db_table = 'WireLocation'
        verbose_name_plural = "WireLocation"
        
    def __str__(self):
        return f'{self.wireid}: {self.place}'

    @property
    def place(self):
        """Where this move put the tension member: its winch, or a storage drum in a state,
        or retired."""
        if self.winch_id:
            return str(self.winch)
        return equipment_state.unheld_place(self.state, 'Storage drum, ')

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.wireid_id:
            equipment_state.sync_status(self.wireid, WireLocation.objects.filter(wireid=self.wireid_id))

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        if self.wireid_id:
            equipment_state.sync_status(self.wireid, WireLocation.objects.filter(wireid=self.wireid_id))
        return result

    @staticmethod
    def previous_for(wire, when, move=None):
        """The tension member's move in effect on date `when`, before
        `move` (an existing move being edited) or before a new one: its
        latest move on or before that date. Moves on the same day count in
        the order entered: all of them come before a new move, only those
        entered earlier before an existing one. Moves with no date count
        as the earliest."""
        moves = WireLocation.objects.filter(wireid=wire).select_related('winch')
        if move is not None and move.pk:
            moves = moves.exclude(pk=move.pk)
        if when is not None:
            same_day = Q(date=when, id__lt=move.pk) if move is not None and move.pk else Q(date=when)
            moves = moves.filter(Q(date__lt=when) | same_day | Q(date__isnull=True))
        return moves.order_by('date', 'id').last()

    def histories(self):
        """For equipment_history, of an existing move: the tension member's moves, and the
        moves onto the winch it put it on and the one it took it from."""
        from wwdb.equipment_history import previous_in
        own = WireLocation.objects.filter(wireid=self.wireid_id)
        found = [(str(self.wireid), own)]
        previous = previous_in(own, self)
        for winch_id in {self.winch_id, previous.winch_id if previous else None} - {None}:
            winch = Winch.objects.get(pk=winch_id)
            found.append((str(winch), WireLocation.objects.filter(winch=winch)))
        return found

    @staticmethod
    def with_previous(moves):
        """The moves as a list, each with .previous: the same tension
        member's move before it (by date, then order entered), or None.
        That is where the move took it from."""
        moves = list(moves)
        wire_ids = {move.wireid_id for move in moves if move.wireid_id}
        before, last = {}, {}
        history = (WireLocation.objects.filter(wireid__in=wire_ids)
                   .select_related('winch').order_by('date', 'id'))
        for move in history:
            before[move.pk] = last.get(move.wireid_id)
            last[move.wireid_id] = move
        for move in moves:
            move.previous = before.get(move.pk)
        return moves

    @property
    def active_wire(self):
        wire=self.wireid
        if not wire:
            return None
        else:
            wire=self.wireid
            return wire

    @property
    def format_date(self):
        if not self.date:
            return None
        else:
            date=self.date
            formatdate=date.strftime("%Y-%m-%d")
            return formatdate


class WinchMove(StateFields):
    """A winch going into a state (equipment_state), on a date: what it holds goes with it.
    No date means before records began."""
    winch = models.ForeignKey(Winch, on_delete=models.CASCADE, related_name='state_moves', verbose_name='Winch')
    date = models.DateField(blank=True, null=True, verbose_name='Date',
                            validators=[MaxValueValidator(limit_value=date.today)])
    enteredby = models.ForeignKey(User, models.SET_NULL, blank=True, null=True, verbose_name='Entered by')
    notes = models.TextField(blank=True, default='', verbose_name='Notes', validators=[validate_commas])

    class Meta:
        ordering = [models.F('date').asc(nulls_first=True), 'id']

    def __str__(self):
        return f'{self.winch}: {self.place}'

    @property
    def place(self):
        return equipment_state.LABELS.get(self.state, '')

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        equipment_state.sync_status(self.winch, WinchMove.objects.filter(winch=self.winch_id))

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        equipment_state.sync_status(self.winch, WinchMove.objects.filter(winch=self.winch_id))
        return result

    def histories(self):
        """For equipment_history, of an existing move: the winch's state moves."""
        return [(str(self.winch), WinchMove.objects.filter(winch=self.winch_id))]

    @staticmethod
    def previous_for(winch, when, move=None):
        """The winch's state move in effect on date `when` (None: now), before `move` (one
        being edited) or a new one. Same day: in the order entered; no date: earliest."""
        moves = WinchMove.objects.filter(winch=winch)
        if move is not None and move.pk:
            moves = moves.exclude(pk=move.pk)
        if when is not None:
            same_day = Q(date=when, id__lt=move.pk) if move is not None and move.pk else Q(date=when)
            moves = moves.filter(Q(date__lt=when) | same_day | Q(date__isnull=True))
        return moves.order_by(models.F('date').asc(nulls_first=True), 'id').last()
