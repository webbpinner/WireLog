from django import forms

from wwdb import equipment_history, equipment_state, formats
from wwdb.equipment_state import IN_USE, NOT_IN_USE, OUT_FOR_SERVICE, RETIRED, SHORE_SIDE
from .models import *
from bootstrap_datepicker_plus.widgets import DatePickerInput, DateTimePickerInput
from django.forms.widgets import HiddenInput
from datetime import datetime
from django.core.exceptions import ValidationError
from django.forms import modelformset_factory
from django.utils import timezone
from django.db import models
from django.db.models import Q


def single_line_text(db_field, **kwargs):
    """Long-text model fields (most names and numbers here are TextFields)
    get a one-line box, not Django's default textarea; notes keep the
    textarea, ones with choices their dropdown, and a widget a form names
    in its Meta wins."""
    if (isinstance(db_field, models.TextField) and db_field.name != 'notes'
            and not db_field.choices and 'widget' not in kwargs):
        kwargs['widget'] = forms.TextInput
    return db_field.formfield(**kwargs)


class SingleLineTextMetaclass(type(forms.ModelForm)):
    """Gives each model form's Meta the single_line_text callback (Django
    reads it only from a form's own Meta) unless it names its own."""
    def __new__(mcs, name, bases, attrs):
        meta = attrs.get('Meta')
        if meta is not None and not hasattr(meta, 'formfield_callback'):
            meta.formfield_callback = single_line_text
        return super().__new__(mcs, name, bases, attrs)


class ModelForm(forms.ModelForm, metaclass=SingleLineTextMetaclass):
    """The base of every model form here: long-text fields get one-line boxes."""


# ---------------------------------------------------------------------------
# Shared by the forms below, so that no form repeats these rules.
# ---------------------------------------------------------------------------

def today():
    return datetime.today().date()


def active_or_current(model, instance=None, field=None):
    """Records of `model` to offer in a form: the active ones, plus the one
    `instance.<field>` already points at, so an old record whose choice has
    since been made inactive can still be edited."""
    choices = Q(status=True)
    current = getattr(instance, f'{field}_id', None) if instance is not None and field else None
    if current is not None:
        choices |= Q(pk=current)
    return model.objects.filter(choices)


def active_wires(instance=None, field='wire'):
    """Tension members to offer: the active ones (not retired), plus the
    record's own."""
    return active_or_current(Wire, instance, field)


def operator_field(current=None):
    """An operator, chosen from the active ones in Setup › Operators and
    stored on the record as their name, so it stays if the operator is
    later made inactive, renamed or removed. A record's own operator stays
    selectable when editing it even if no longer active."""
    names = list(WinchOperator.objects.filter(status=True).order_by('name').values_list('name', flat=True))
    choices = [('', 'Select an operator')] + [(name, name) for name in names]
    if current and current not in names:
        choices.append((current, f'{current} (no longer active)'))
    return forms.ChoiceField(label='Operator', choices=choices,
                             widget=forms.Select(attrs={'class': 'form-control'}))


def winch_with_wire(winch):
    """A winch in a cast form's dropdown, with the tension member on it now."""
    return f'{winch}: {winch.active_wire or "no tension member"}'


def wire_label(wire):
    """A tension member in a dropdown, with the winch it is on."""
    return f'{wire} - {wire.active_winch}' if wire.active_winch else str(wire)


def active_checkbox(help_text):
    """The Active checkbox of a setup list's records (operators, deployment
    types, winches). The model fields allow "unknown", which would
    otherwise show as a three-way list."""
    return forms.BooleanField(required=False, initial=True, label='Active', help_text=help_text)


# Wire tags may be entered in meters or feet; they are stored in whole meters.
FEET_TO_METERS = 0.3048
TAG_UNIT_CHOICES = [('m', 'Meters'), ('ft', 'Feet')]


def tag_units_field():
    return forms.ChoiceField(choices=TAG_UNIT_CHOICES, label='Units', initial='m',
                             widget=forms.Select(attrs={'class': 'form-control'}))


def to_whole_meters(value, units):
    return round(value * (FEET_TO_METERS if units == 'ft' else 1))


class TensionMemberRecordForm(ModelForm):
    """Base for a record about a tension member (cutbacks, lubrications,
    break tests, calibrations, wire moves): its date is required, starts
    at today and may not be in the future; its tension member is required,
    chosen from the active ones, each shown with its winch; its operator
    is required, chosen from the active ones (operator_field)."""
    wire_field = 'wire'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        wire = self.fields.get(self.wire_field)
        if wire is not None:
            wire.queryset = active_wires(self.instance, self.wire_field)
            wire.label_from_instance = wire_label
            wire.required = True
        if 'operator' in self.fields:
            self.fields['operator'] = operator_field(self.instance.operator if self.instance.pk else None)
        if 'date' in self.fields:
            self.fields['date'].required = True
            if not self.instance.pk:
                self.initial.setdefault('date', today())

    def clean_date(self):
        value = self.cleaned_data.get('date')
        if value and value > today():
            raise ValidationError('The date cannot be in the future.')
        return value


CAST_WIDGETS = {
    'startdate': DateTimePickerInput(),
    'enddate': DateTimePickerInput(),
    'startoperator': forms.Select(attrs={'class': 'form-control'}),
    'endoperator': forms.Select(attrs={'class': 'form-control'}),
    'deploymenttype': forms.Select(attrs={'class': 'form-control'}),
    'winch': forms.Select(attrs={'class': 'form-control'}),
    'wire': forms.Select(attrs={'class': 'form-control'}),
    'maxtension': forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
    'maxpayout': forms.NumberInput(attrs={'class': 'form-control', 'min': '0'}),
    'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Notes'}),
}
CAST_LABELS = {
    'maxtension': 'Max tension (lbf)',
    'maxpayout': 'Max payout (m)',
}


class CastForm(ModelForm):
    """What the cast forms share (laid out by casts/cast_fields.html):
    operators, winches and deployment types limited to active ones (plus
    the cast's own, when editing an old cast), notes as a text area, and
    an end time after the start time."""

    # Checkboxes: the model's fields allow "unknown", which a plain
    # BooleanField would otherwise show as a three-way list.
    wirerinse = forms.BooleanField(required=False, label='Wire rinse',
                                   widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))
    flagforreview = forms.BooleanField(required=False, label='Flag for review',
                                       widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))

    ACTIVE_ONLY = {
        'startoperator': WinchOperator,
        'endoperator': WinchOperator,
        'winch': Winch,
        'deploymenttype': DeploymentType,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, model in self.ACTIVE_ONLY.items():
            if name in self.fields:
                self.fields[name].queryset = active_or_current(model, self.instance, name)
        if 'wire' in self.fields:
            self.fields['wire'].queryset = active_wires(self.instance)
            self.fields['wire'].label_from_instance = wire_label
        if 'winch' in self.fields:
            self.fields['winch'].label_from_instance = winch_with_wire
        # The winch without a tension member, when that's why the form was refused (the
        # template links to recording the wire move).
        self.missing_wire_winch = None
        for name in ('wirerinse', 'flagforreview'):
            if name in self.fields:
                self.fields[name].initial = bool(getattr(self.instance, name, False))

    def clean_cast_id(self):
        return (self.cleaned_data.get('cast_id') or '').strip()

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get('startdate', self.instance.startdate)
        end = cleaned.get('enddate')
        if start and end and end < start:
            self.add_error('enddate', 'The end must be after the start.')
        self.check_tension_member(cleaned)
        return cleaned

    def check_tension_member(self, cleaned):
        """A tension member is used only while installed on a winch: refuse a cast on a
        winch with none on the cast's start date (now, for a blank start). An existing cast
        is checked only when its winch or start changes, so an old record can still be
        corrected (Maintenance › Record checks lists those)."""
        if 'winch' not in self.fields:
            return
        winch = cleaned.get('winch')
        if winch is None:
            return
        if self.instance.pk and not {'winch', 'startdate'} & set(self.changed_data):
            return
        start = cleaned.get('startdate') or self.instance.startdate
        if winch.wire_on((start or datetime.now()).date()) is None:
            on = f' on {start:%Y-%m-%d}' if start else ''
            self.missing_wire_winch = winch
            self.add_error('winch', f'{winch} has no tension member installed{on}. '
                                    'Record the wire move that put one on it first.')


class StartCastForm(CastForm):
    """Start cast. A blank start time means now."""

    class Meta:
        model = Cast
        fields = ['cast_id', 'startdate', 'startoperator', 'deploymenttype', 'winch', 'flagforreview', 'notes']
        widgets = CAST_WIDGETS
        labels = {'startoperator': 'Operator', 'startdate': 'Start time'}
        help_texts = {'startdate': 'Leave blank to use the time you press Start cast.'}


class EndCastForm(CastForm):
    """End cast. A blank end time means now."""

    class Meta:
        model = Cast
        fields = ['cast_id', 'enddate', 'endoperator', 'wirerinse', 'flagforreview', 'notes']
        widgets = CAST_WIDGETS
        labels = {'endoperator': 'Operator', 'enddate': 'End time'}
        help_texts = {'enddate': 'Leave blank to use the time you press End cast.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Blank, so that a blank end means "now" even when ending again.
        self.initial['enddate'] = None


class StartEndCastForm(CastForm):
    """Add past cast. Max tension and payout: left blank, worked out from the logged data on
    saving; the calculator button beside them fills them in from it first (views.cast_figures,
    static/js/cast-calculator.js); or typed in by hand (views.save_cast_figures)."""

    class Meta:
        model = Cast
        fields = ['cast_id', 'startdate', 'startoperator', 'enddate', 'endoperator',
                  'deploymenttype', 'winch', 'maxtension', 'maxpayout',
                  'wirerinse', 'flagforreview', 'notes']
        widgets = CAST_WIDGETS
        labels = CAST_LABELS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('startdate', 'enddate', 'startoperator', 'endoperator'):
            self.fields[name].required = True


class EditCastForm(StartEndCastForm):
    """Edit cast (views.castedit), as Add past cast. The end can stay blank: the cast may
    not have ended."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['enddate'].required = False
        self.fields['endoperator'].required = False



        




class AddCutbackReterminationForm(TensionMemberRecordForm):
    """Adds and edits a cutback or retermination at either end of a wire.

    Only the cut end's tag is entered: the wet end tag for a wet-end cutback,
    the dry end tag for a dry-end one (views.save_cutback fills in the other).
    """
    tag_units = tag_units_field()

    class Meta:
        model = CutbackRetermination
        fields = [
            'date',
            'wire',
            'operator',
            'end',
            'wetendtag',
            'dryendtag',
            'terminationtype',
            'resets_cast_count',
            'notes',
        ]
        labels = {
            'wetendtag': 'New wet end tag',
            'dryendtag': 'New dry end tag',
        }

        widgets = {
            "notes": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Notes",
                }
            ),
            'date': DatePickerInput(
                options={"format": "YYYY-MM-DD"},
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
            'end': forms.RadioSelect(attrs={'class': 'form-check-input'}),
            'resets_cast_count': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'wetendtag': forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter wet-end tag",
                    "step": "any",
                    "style": "max-width: 100%;",
                }
            ),
            'dryendtag': forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Enter dry-end tag",
                    "step": "any",
                    "style": "max-width: 100%;",
                }
            ),
            'wire': forms.Select(
                attrs={
                    "class": "form-control",
                    "style": "max-width: 100%;",
                }
            ),
            'terminationtype': forms.Select(
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['terminationtype'].required = True
        self.fields['terminationtype'].empty_label = 'Select a termination type'
        # Tags may be entered in feet and are stored in whole meters.
        for name in ('wetendtag', 'dryendtag'):
            self.fields[name] = forms.FloatField(
                required=False, label=self.fields[name].label,
                widget=self.fields[name].widget)

    def clean(self):
        cleaned_data = super().clean()
        end = cleaned_data.get('end') or CutbackRetermination.WET
        cut, other = ('wetendtag', 'dryendtag') if end == CutbackRetermination.WET else ('dryendtag', 'wetendtag')

        value = cleaned_data.get(cut)
        if value is None:
            self.add_error(cut, 'Enter the new tag for the end that was cut.')
        else:
            cleaned_data[cut] = to_whole_meters(value, cleaned_data.get('tag_units'))

        # The other end's tag isn't entered here: keep what the record has
        # (views.save_cutback fills it in).
        cleaned_data[other] = getattr(self.instance, other)
        if value is not None:
            self.check_cut(cleaned_data, end, cleaned_data[cut])
        return cleaned_data

    def check_cut(self, cleaned_data, end, new_tag):
        """A cut shortens the wire from the end that was cut: the new tag
        lies between that end's previous tag (a retermination may cut
        nothing) and the other end's tag (exclusive: no wire would be left).
        Either direction of meter marks works."""
        wire, when = cleaned_data.get('wire'), cleaned_data.get('date')
        if wire is None:
            return
        probe = CutbackRetermination(wire=wire)
        previous = CutbackRetermination.previous_for(wire, when, self.instance)
        prev_wet, prev_dry = probe.tags_before(previous)
        if end == CutbackRetermination.WET:
            cut, field, was, other, other_name = 'wet', 'wetendtag', prev_wet, prev_dry, 'dry'
        else:
            cut, field, was, other, other_name = 'dry', 'dryendtag', prev_dry, prev_wet, 'wet'
        if other is not None and new_tag == other:
            self.add_error(field, f'That is the {other_name} end tag ({other} m): no wire would be left.')
        elif was is not None and other is not None:
            low, high = sorted((was, other))
            if not low <= new_tag <= high:
                self.add_error(field, (
                    f'A {cut}-end cut shortens the wire from the {cut} end, so the new {cut} end tag '
                    f'must be between {was} m (the {cut} end tag before it) and {other} m '
                    f'(the {other_name} end tag). In meters, this is {new_tag} m.'))


class NameForm(ModelForm):
    """Adds and edits a Setup choice that is just a name."""
    class Meta:
        fields = ['name']
        widgets = {'name': forms.TextInput(attrs={'class': 'form-control'})}


class TerminationTypeForm(NameForm):
    class Meta(NameForm.Meta):
        model = TerminationType


class LubricationTypeForm(NameForm):
    class Meta(NameForm.Meta):
        model = LubricationType






		

class BreaktestForm(TensionMemberRecordForm):
    """Adds and edits a break test, laid out like the cutback form."""

    def clean_pdf_file(self):
        pdf = self.cleaned_data.get('pdf_file')
        # Only a newly chosen file needs checking (not one already saved).
        if pdf and hasattr(pdf, 'content_type') and not pdf.name.lower().endswith('.pdf'):
            raise ValidationError('Choose a PDF file.')
        return pdf

    class Meta:
        model = Breaktest
        fields = [
            'date',
            'wire',
            'operator',
            'testedbreakingload',
            'pdf_file',
            'notes',
        ]
        labels = {
            'pdf_file': 'Test report (PDF)',
        }
        widgets = {
            'date': DatePickerInput(
                options={"format": "YYYY-MM-DD"},
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
            'wire': forms.Select(attrs={"class": "form-control", "style": "max-width: 100%;"}),
            'testedbreakingload': forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
            'pdf_file': forms.ClearableFileInput(attrs={"class": "form-control-file", "accept": ".pdf,application/pdf"}),
            'notes': forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Notes"}),
        }



# The add and edit views used to have a form each; they were identical.
BreaktestAddForm = BreaktestEditForm = BreaktestForm

class LubricationForm(TensionMemberRecordForm):
    """Adds and edits a lubrication, laid out like the cutback form."""

    class Meta:
        model = Lubrication
        fields = [
            'date',
            'wire',
            'operator',
            'lubricationtype',
            'lubestartmetermark',
            'lubeendmetermark',
            'lubelength',
            'notes',
        ]
        labels = {
            'lubestartmetermark': 'Start meter mark (m)',
            'lubeendmetermark': 'End meter mark (m)',
            'lubelength': 'Length lubed (m)',
        }
        help_texts = {
            'lubelength': ('Lubing usually runs from the wet end toward the dry end: the end mark starts at '
                           'the wet end tag, changing the length moves the start mark, and changing a mark '
                           'updates the length. Marks lie between the dry and wet end tags.'),
        }
        widgets = {
            'date': DatePickerInput(
                options={"format": "YYYY-MM-DD"},
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
            'wire': forms.Select(attrs={"class": "form-control", "style": "max-width: 100%;"}),
            'lubricationtype': forms.Select(attrs={"class": "form-control"}),
            'lubestartmetermark': forms.NumberInput(attrs={"class": "form-control"}),
            'lubeendmetermark': forms.NumberInput(attrs={"class": "form-control"}),
            'lubelength': forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
            'notes': forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Notes"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['lubricationtype'].required = True
        self.fields['lubricationtype'].empty_label = 'Select a lubrication type'
        self.fields['lubestartmetermark'].required = True
        self.fields['lubeendmetermark'].required = True
        # Each tension member's current tags, for static/js/lubrication-marks.js:
        # lubing usually runs from the wet end toward the dry end.
        tags = {wire.pk: {'wet': wire.active_wetendtag, 'dry': wire.dryendtag}
                for wire in self.fields['wire'].queryset}
        use_option_data(self.fields['wire'], tags)
        wire = self.initial.get('wire')
        if not self.instance.pk and str(wire or '').isdigit() and int(wire) in tags:
            self.initial.setdefault('lubeendmetermark', tags[int(wire)]['wet'])

    def clean(self):
        cleaned_data = super().clean()
        start = cleaned_data.get('lubestartmetermark')
        end = cleaned_data.get('lubeendmetermark')
        if start is None or end is None:
            return cleaned_data
        if start == end:
            self.add_error('lubeendmetermark', 'The end meter mark must differ from the start: no length would be lubed.')
            return cleaned_data
        self.check_marks_fit(cleaned_data, start, end)
        span = abs(end - start)
        length = cleaned_data.get('lubelength')
        if length is None:
            cleaned_data['lubelength'] = span
        elif length > span:
            self.add_error('lubelength', f'Longer than the meter marks span ({span} m).')
        return cleaned_data

    def check_marks_fit(self, cleaned_data, start, end):
        """Both marks lie on the tension member as it was on the date:
        between the dry and wet end tags of the cutback then in effect."""
        wire = cleaned_data.get('wire')
        if wire is None:
            return
        cutback = CutbackRetermination.previous_for(wire, cleaned_data.get('date'))
        wet, dry = CutbackRetermination(wire=wire).tags_before(cutback)
        if wet is None or dry is None:
            return  # Its tags aren't known: nothing to check against.
        low, high = sorted((dry, wet))
        for field, mark in (('lubestartmetermark', start), ('lubeendmetermark', end)):
            if not low <= mark <= high:
                self.add_error(field, f'Off the tension member: {wire} runs from {dry} m (dry end) '
                                      f'to {wet} m (wet end) on that date.')


# The add and edit views used to have a form each; they were identical.
LubricationAddForm = LubricationEditForm = LubricationForm


class WinchOperatorTableForm(ModelForm):
    status = active_checkbox('Only active operators can be chosen for new casts.')

    class Meta:
        model = WinchOperator
        exclude = []

        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'Name as it should appear on casts and reports'}),
        }


class DeploymentTableForm(ModelForm):
    status = active_checkbox('Only active deployment types can be chosen for new casts.')

    class Meta:
        model = DeploymentType
        exclude = []

        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. CTD'}),
            'equipment': forms.TextInput(attrs={'placeholder': 'Equipment details'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }

class WinchTableForm(ModelForm):
    """A winch's details. Its state, retired included, comes from its state moves."""

    class Meta:
        model = Winch
        fields = ['name', 'manufacturer', 'model', 'serial_number',
                  'tension_monitoring_system', 'tension_display_rate']

        widgets = {
            'tension_monitoring_system': forms.TextInput(attrs={'placeholder': 'Blank: its UDP streams\' format, e.g. LCI-90'}),
            'tension_display_rate': forms.NumberInput(attrs={'min': '0', 'step': 'any', 'placeholder': 'Hz'}),
        }

class WireAddForm(ModelForm):
    """Add tension member (inventories/wireadd.html). The dry and wet end
    tags are entered in the same units, and stored in whole meters."""
    # Not the model's whole-number field: a tag in feet converts to meters.
    dryendtag = forms.FloatField(
        label="Dry end tag",
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "placeholder": "Dry end tag", "step": "any"})
    )

    wetendtag = forms.FloatField(
        label="Wet end tag",
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "placeholder": "Wet end tag", "step": "any"})
    )

    tag_units = tag_units_field()

    initial_testedbreakingload = forms.IntegerField(
        label="Initial tested breaking load (lbf)",
        required=False,
        widget=forms.NumberInput(attrs={
            "class": "form-control",
            "placeholder": "Enter tested breaking load",
            "step": "1",
            "style": "max-width: 100%;",
        })
    )

    factorofsafety = forms.ModelChoiceField(
        queryset=FactorOfSafety.objects.filter(factorofsafety__gte=MIN_FACTOR_OF_SAFETY),
        empty_label="Select a factor of safety",
        label="Factor of safety",
        widget=forms.Select(attrs={"class": "form-control", "style": "max-width: 100%;"}),
        to_field_name="factorofsafety"  # This tells Django which field to display in options
    )

    # Where it starts: on a winch, or on a storage drum aboard or ashore (equipment_state).
    # winch:<id>, or storage:<state>.
    winch = forms.ChoiceField(
        label="Starts on",
        widget=forms.Select(attrs={"class": "form-control"})
    )

    class Meta:
        model = Wire
        fields = [
            'nsfid',
            'manufacturerid',
            'wirerope',
            'dateacquired',
            'factorofsafety',
            'dryendtag',
            'lubrication_interval_months',
            'notes',
        ]

        widgets = {
            'lubrication_interval_months': forms.NumberInput(attrs={"class": "form-control"}),
            'dateacquired': DatePickerInput(
                options={"format": "YYYY-MM-DD"},
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
            "nsfid": forms.TextInput(
                attrs={"class": "form-control", "style": "max-width: 100%;", "placeholder": "Tension member ID"}
            ),
            "manufacturerid": forms.TextInput(
                attrs={"class": "form-control", "style": "max-width: 100%;", "placeholder": "Manufacturer serial number"}
            ),
            "wirerope": forms.Select(
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
            "notes": forms.Textarea(
                attrs={"class": "form-control", "rows": 3, "placeholder": "Notes"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A new tension member is acquired today unless told otherwise.
        self.initial.setdefault('dateacquired', today())
        # The model's limits, 1 to 12: its positive-number field would say min 0.
        self.fields['lubrication_interval_months'].widget.attrs.update(min=1, max=LUBRICATION_INTERVAL_MONTHS)
        self.fields['winch'].choices = (
            [('', 'Choose a winch or storage drum'),
             ('Winches', [(f'winch:{winch.pk}', str(winch)) for winch in Winch.objects.filter(status=True)]),
             ('Storage drum', [(f'storage:{NOT_IN_USE}', 'Storage drum, aboard (not in use)'),
                               (f'storage:{SHORE_SIDE}', 'Storage drum, shore-side')])])
        # Every field but the notes must be filled in.
        for name in ('nsfid', 'dateacquired', 'wirerope', 'manufacturerid',
                     'initial_testedbreakingload', 'factorofsafety'):
            self.fields[name].required = True

    def clean_winch(self):
        """(the winch, or None), and the state on a storage drum ('' on a winch)."""
        kind, _, value = self.cleaned_data['winch'].partition(':')
        if kind == 'storage':
            return None, value
        return Winch.objects.get(pk=value), ''

    def clean(self):
        cleaned_data = super().clean()

        # Both tags are in the chosen units; store whole meters.
        for name in ('dryendtag', 'wetendtag'):
            if cleaned_data.get(name) is not None:
                cleaned_data[name] = to_whole_meters(cleaned_data[name], cleaned_data.get('tag_units'))

        return cleaned_data

class WireEditForm(WireAddForm):
    """Edit a tension member's details: the add form's fields and rules
    (inventories/wire_fields.html), less what is recorded elsewhere and
    shown read-only: where it is (wire moves), the wet end tag (cutbacks)
    and the tested breaking load (break tests). Units apply to the dry
    end tag."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('winch', 'wetendtag', 'initial_testedbreakingload'):
            del self.fields[name]
        # The choices are keyed by factor value (to_field_name), but a bound
        # instance supplies its FactorOfSafety id, which matches no choice, so
        # the wire's current factor of safety was never preselected.
        if self.instance.pk and self.instance.factorofsafety_id:
            self.initial['factorofsafety'] = self.instance.factorofsafety.factorofsafety


class WireRopeDataForm(ModelForm):
    """Adds and edits a wire type."""

    class Meta:
        model = WireRopeData
        fields = [
            'name',
            'diameter',
            'construction',
            'cabletype',
            'manufacturer',
            'manufacturerpartnumber',
            'nominalbreakingload',
            'weightperfoot',
            'largest_wire_diameter',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. 322 EM'}),
            'diameter': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'placeholder': 'inches'}),
            'largest_wire_diameter': forms.NumberInput(attrs={'step': '0.0001', 'min': '0', 'placeholder': 'inches'}),
            'construction': forms.TextInput(attrs={'placeholder': 'e.g. 3x19'}),
            'manufacturer': forms.TextInput(),
            'manufacturerpartnumber': forms.TextInput(),
        }



class CastFilterForm(forms.Form):
    """The Casts page's filter bar. The end date includes the whole day."""
    cast_id = forms.CharField(
        required=False, label='Cast ID', help_text='Casts whose cast ID contains this, case ignored.',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Any cast ID'}))
    winch = forms.ModelChoiceField(queryset=Winch.objects.all(), empty_label='All winches', required=False,
                                   widget=forms.Select(attrs={'class': 'form-control'}))
    deploymenttype = forms.ModelChoiceField(queryset=DeploymentType.objects.all(), empty_label='All deployments',
                                            required=False, label='Deployment',
                                            widget=forms.Select(attrs={'class': 'form-control'}))
    startdate = forms.DateTimeField(required=False, label='From',
                                    widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}))
    enddate = forms.DateTimeField(required=False, label='Through',
                                  widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}))


class OptionDataSelect(forms.Select):
    """A dropdown whose options carry data-* attributes for a page script:
    option_data maps an option's value to {name: value}, e.g. a tension
    member's current place (static/js/current-place.js) or tags
    (static/js/lubrication-marks.js)."""

    def __init__(self, *args, option_data=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.option_data = option_data or {}

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        for key, data in self.option_data.get(getattr(value, 'value', value), {}).items():
            if data is not None:
                option['attrs'][f'data-{key}'] = data
        return option


class EquipmentMoveMixin:
    """Shared by the move forms of tension members, sheaves and load cells (equipment_history).

    - lock(): a field the page the form was opened from already decides (the equipment, the
      winch) is shown but can't be changed.
    - An existing move keeps its equipment and destination: only EDITABLE fields can change,
      and its date only between the moves either side of it.
    - A new move goes at the end of the histories it touches (check_history).
    - A move that moves other equipment too lists every move it will save (pending_moves) and
      saves only once that exact list is confirmed: the page posts confirm=<token>."""
    EDITABLE = ('date', 'notes')
    pending_moves = ()
    confirm_token = ''

    def lock(self, name, value):
        field = self.fields[name]
        field.disabled = True
        self.initial[name] = getattr(value, 'pk', value)

    def lock_existing(self):
        """Editing a move: everything but EDITABLE is fixed."""
        if self.instance.pk:
            for name, field in self.fields.items():
                if name not in self.EDITABLE:
                    field.disabled = True

    def check_history(self, when, histories):
        """A new move at the end of `histories`; an edited one within its neighbours."""
        if when is None:
            return
        try:
            if self.instance.pk:
                equipment_history.require_within(self.instance, when, self.instance.histories())
            else:
                equipment_history.require_at_end(when, histories)
        except ValidationError as error:
            self.add_error('date', error)

    def confirm_moves(self, lines):
        """Every move saving will record, as sentences. Valid only when they're confirmed."""
        self.pending_moves = lines
        self.confirm_token = equipment_history.confirmation_token(lines)
        if self.data.get('confirm') != self.confirm_token:
            self.add_error(None, 'Saving this moves other equipment too. Check the moves listed, '
                                 'then save again to record them all.')

    def set_choice(self, name, value):
        """Fill in a choice on a bound form (shown, and changeable before confirming)."""
        if not self.data.get(name):
            self.data = self.data.copy()
            self.data[name] = getattr(value, 'pk', value)

    STATE_FIELDS = ('state', 'sent_by', 'expected_return')

    def setup_states(self, choices=equipment_state.UNHELD_CHOICES):
        """The state fields (equipment_state), for self.action: 'store' (or a winch's 'state')
        chooses one of `choices`; 'install' and 'retire' set it when saving (no fields);
        'edit' shows it fixed, with who sent it out for service and when it's expected back
        still editable. Who sent it and when it's due back show only for out for service
        (static/js/show-when.js, field.show_when)."""
        if self.action in ('install', 'retire'):
            for name in self.STATE_FIELDS:
                self.fields.pop(name, None)
            return
        state = self.fields['state']
        if self.action == 'edit':
            choices = equipment_state.STATE_CHOICES
            if self.instance.state == OUT_FOR_SERVICE:
                self.EDITABLE = (*self.EDITABLE, 'sent_by', 'expected_return')
            else:
                del self.fields['sent_by'], self.fields['expected_return']
        state.choices = [('', 'Choose a state')] + list(choices)
        state.required = True
        state.widget = forms.Select(attrs={'class': 'form-control'}, choices=state.choices)
        if 'sent_by' in self.fields:
            sent_by = operator_field(self.instance.sent_by if self.instance.pk else None)
            sent_by.label, sent_by.required = 'Sent by', False
            sent_by.choices = [('', 'Who sent it')] + sent_by.choices[1:]
            sent_by.help_text = 'Who sent it out for service.'
            sent_by.required_when_shown = True  # checked by clean_states; marked on the page
            self.fields['sent_by'] = sent_by
            self.fields['expected_return'].widget = DatePickerInput(options={"format": "YYYY-MM-DD"})
            self.fields['expected_return'].help_text = 'Optional: when it should be back.'
            for name in ('sent_by', 'expected_return'):
                self.fields[name].show_when = f'state={OUT_FOR_SERVICE}'

    def clean_states(self, cleaned, when):
        """Out for service needs who sent it, and it can't be due back before it went. In any
        other state, neither is kept."""
        if cleaned.get('state') == OUT_FOR_SERVICE:
            if 'sent_by' in self.fields and not cleaned.get('sent_by'):
                self.add_error('sent_by', 'Choose who sent it out for service.')
            due = cleaned.get('expected_return')
            if due and when and due < when:
                self.add_error('expected_return', "It can't be expected back before the date it went.")
        elif 'state' in cleaned:
            for name, empty in (('sent_by', ''), ('expected_return', None)):
                if name in self.fields:
                    cleaned[name] = empty
                else:
                    setattr(self.instance, name, empty)

    def setup_change(self, in_use_label, place_fields, store_labels=None):
        """Action 'change' (the equipment page's Change state): one State dropdown decides the
        move. `in_use_label` names in use, which puts it somewhere (install): `place_fields`
        (where it goes) show only for that, and are needed then. Retired retires it; the
        others take it off its holder (store), with `store_labels` naming them if given."""
        unheld = [(value, (store_labels or {}).get(value, label))
                  for value, label in equipment_state.UNHELD_CHOICES]
        self.setup_states([(IN_USE, in_use_label)] + unheld + [(RETIRED, 'Retired')])
        self.fields['state'].label = 'State'
        self.change_place_fields = place_fields
        for name in place_fields:
            field = self.fields[name]
            field.required = False
            field.required_when_shown = True
            field.show_when = f'state={IN_USE}'

    def resolve_change(self, cleaned):
        """For action 'change': become the move the chosen state makes (install, store or
        retire) and keep only that move's fields. False if where it goes is missing."""
        if self.action != 'change':
            return True
        state = cleaned.get('state')
        self.action = {IN_USE: 'install', RETIRED: 'retire'}.get(state, 'store')
        if self.action == 'install':
            missing = [name for name in self.change_place_fields if cleaned.get(name) in (None, '')]
            for name in missing:
                self.add_error(name, 'Choose where it goes.')
            cleaned['state'] = ''  # in its holder's state (equipment_state)
            return not missing
        for name in self.change_place_fields:
            cleaned[name] = None if name in self._meta.fields else ''
        return True

    @staticmethod
    def refuse_retired(equipment, before):
        """Nothing moves retired equipment: undoing its retirement brings it back."""
        if before is not None and before.state == RETIRED:
            raise ValidationError(f'{equipment} is retired on that date. To use it again, undo its '
                                  'retirement (its latest move).')


def use_option_data(field, option_data, **attrs):
    """Give a choice field an OptionDataSelect with the same choices."""
    widget = OptionDataSelect(attrs={'class': 'form-control', **attrs}, option_data=option_data)
    widget.choices = field.widget.choices
    field.widget = widget


class WireLocationForm(EquipmentMoveMixin, TensionMemberRecordForm):
    """A tension member move (inventories/wirelocation_fields.html). Who entered it is set by
    the view. A tension member is always on a drum (equipment_state): a winch's, or a storage
    drum's; only retiring it takes it off.

    action 'install': onto a winch (required), whatever state the winch is in (it's then in
    the winch's state). A winch holds one tension member at a time: if it has another, that
    one comes off onto a storage drum (displaced_state: aboard to start with), and both moves
    are confirmed before saving.
    action 'store': off any winch, onto a storage drum: not in use, shore-side or out for
    service (who sent it, and when it's expected back).
    action 'retire': off any drum, for good.
    action 'change' (its page's Change state): the State chosen decides which of those it is
    (setup_change).
    wire / winch: what the page it was opened from decides, locked.
    Editing: the date (within its neighbours), operator and notes only (and when it's out for
    service, who sent it and when it's expected back)."""
    wire_field = 'wireid'
    EDITABLE = ('date', 'operator', 'notes')

    displaced_state = forms.ChoiceField(
        required=False, label="Where the winch's current tension member goes",
        choices=[(NOT_IN_USE, 'A storage drum, aboard (not in use)'), (SHORE_SIDE, 'A storage drum, shore-side')],
        help_text='It comes off the winch onto a storage drum.',
        widget=forms.Select(attrs={'class': 'form-control'}))

    class Meta:
        model = WireLocation
        fields = ['date', 'wireid', 'operator', 'winch', 'state', 'sent_by', 'expected_return', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'wireid': forms.Select(attrs={'class': 'form-control'}),
            'winch': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Notes'}),
        }

    def __init__(self, *args, action='install', wire=None, winch=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.action = 'edit' if self.instance.pk else action
        self.displaced = None  # the tension member this move takes off its winch
        if self.action == 'change':
            self.setup_change('On a winch', ['winch'], store_labels={
                NOT_IN_USE: 'On a storage drum, aboard (not in use)', SHORE_SIDE: 'On a storage drum, shore-side',
                OUT_FOR_SERVICE: 'Out for service'})
        else:
            self.setup_states()
        if self.action in ('store', 'retire'):
            del self.fields['winch']
            if self.action == 'store':
                self.fields['state'].label = 'Storage drum'
                self.fields['state'].choices = [('', 'Choose where the drum is')] + [
                    (NOT_IN_USE, 'Aboard, not in use'), (SHORE_SIDE, 'Shore-side'), (OUT_FOR_SERVICE, 'Out for service')]
                self.fields['state'].widget.choices = self.fields['state'].choices
        else:
            self.fields['winch'].queryset = active_or_current(Winch, self.instance, 'winch')
            self.fields['winch'].label_from_instance = winch_with_wire
            self.fields['winch'].required = self.action == 'install'
            self.fields['winch'].empty_label = 'Storage drum' if self.action == 'edit' else 'Choose a winch'
        if self.action == 'edit':
            del self.fields['displaced_state']
            if 'winch' in self.fields and not self.instance.winch_id:
                del self.fields['winch']
            if not self.instance.winch_id and self.instance.state == RETIRED:
                self.fields.pop('state', None)
            previous = WireLocation.with_previous([self.instance])[0].previous
            self.moved_from = previous.place if previous else 'Nowhere (its first transfer)'
            self.lock_existing()
            return
        if wire is not None:
            self.lock('wireid', wire)
        if winch is not None and 'winch' in self.fields:
            self.lock('winch', winch)
        # Where each tension member is now (the page shows it)
        places = {}
        for move in WireLocation.objects.select_related('winch').order_by('date', 'id'):
            places[move.wireid_id] = move
        self.places = places
        if not self.fields['wireid'].disabled:
            use_option_data(self.fields['wireid'], {pk: {'place': move.place} for pk, move in places.items()},
                            **{'data-shows-place': 'current-place'})
        chosen = self.initial.get('wireid')
        latest = places.get(int(chosen)) if str(chosen or '').isdigit() else None
        self.current_place = latest.place if latest else None

    def clean(self):
        cleaned = super().clean()
        wire, when = cleaned.get('wireid'), cleaned.get('date')
        winch = cleaned.get('winch')
        if not wire or not when:
            return cleaned
        if self.action == 'edit':
            self.clean_states(cleaned, when)
            self.check_history(when, None)
            return cleaned
        if not self.resolve_change(cleaned):
            return cleaned
        winch = cleaned.get('winch')
        if self.action == 'store' and not cleaned.get('state'):
            return cleaned
        state = {'install': '', 'retire': RETIRED}.get(self.action, cleaned.get('state'))
        self.instance.state = state
        self.clean_states(cleaned, when)
        before = WireLocation.previous_for(wire, when)
        self.refuse_retired(wire, before)
        # A move must change something: the winch, or the storage drum's state
        if before and before.winch_id == (winch.pk if winch else None) and (winch or before.state == state):
            raise ValidationError(f'{wire} is already at {before.place} on that date.')
        occupant = winch.wire_on(when) if winch else None
        if occupant == wire:
            occupant = None
        histories = [(str(wire), WireLocation.objects.filter(wireid=wire))]
        if winch:
            histories.append((str(winch), WireLocation.objects.filter(winch=winch)))
        if before and before.winch_id:
            histories.append((str(before.winch), WireLocation.objects.filter(winch=before.winch_id)))
        if occupant is not None:
            histories.append((str(occupant), WireLocation.objects.filter(wireid=occupant)))
        self.check_history(when, histories)
        if occupant is not None and not self.errors:
            self.displaced = occupant
            displaced = cleaned.get('displaced_state') or NOT_IN_USE
            cleaned['displaced_state'] = displaced
            self.set_choice('displaced_state', displaced)
            self.confirm_moves([
                f'Take {occupant} off {winch}, onto a storage drum, '
                f'{equipment_state.unheld_place(displaced).lower()}.',
                f'Put {wire} on {winch}.',
            ])
        return cleaned

    def displaced_move(self, move):
        """The move taking the winch's tension member off for `move` (saved by the view),
        or None."""
        if self.displaced is None:
            return None
        return WireLocation(
            date=move.date, wireid=self.displaced, winch=None,
            state=self.cleaned_data.get('displaced_state') or NOT_IN_USE, operator=move.operator,
            enteredby=move.enteredby,
            notes=f'Taken off {move.winch} when {move.wireid} was put on it.')


class CruiseForm(ModelForm):
    """Cruises (the generic add/edit page)."""
    class Meta:
        model = Cruise
        fields = ['number', 'name', 'chief_scientist', 'location', 'startdate', 'enddate', 'start_port', 'end_port']
        help_texts = {'number': 'For example EN695_Sosik: the cruise number, then the chief scientist.'}
        widgets = {
            'startdate': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'enddate': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'name': forms.TextInput(),
            'chief_scientist': forms.TextInput(),
            'location': forms.TextInput(),
            'start_port': forms.TextInput(),
            'end_port': forms.TextInput(),
        }

    def clean_number(self):
        """Cruise IDs are unique, so OpenVDM's and the cruise package's match one cruise."""
        number = (self.cleaned_data.get('number') or '').strip()
        if number and number != (self.instance.number or '') and \
                Cruise.objects.filter(number=number).exclude(pk=self.instance.pk).exists():
            raise ValidationError(f'A cruise with ID {number} is already in WireLog: edit that one instead.')
        return number

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get('startdate'), cleaned.get('enddate')
        if start and end and end < start:
            self.add_error('enddate', 'The end must be on or after the start.')
        return cleaned


class DataFilterForm(forms.Form):
    start_date = forms.DateTimeField(
        input_formats=['%Y-%m-%d %H:%M:%S'],  # Adjust as necessary
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'})
    )
    end_date = forms.DateTimeField(
        input_formats=['%Y-%m-%d %H:%M:%S'],  # Adjust as necessary
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'})
    )
    winch = forms.ModelChoiceField(queryset=Winch.objects.all(),
                                   widget=forms.Select(attrs={'class': 'form-control'}))

class CalibrationWorksheetForm(TensionMemberRecordForm):
    """A calibration's details (step 1 of adding one, and Edit details),
    laid out like the cutback form."""

    class Meta:
        model = Calibration
        fields = ['date', 'wire', 'load_cell', 'operator', 'weightofgear', 'notes']
        labels = {
            'date': 'Date',
            'weightofgear': 'Weight of gear (lb)',
        }
        widgets = {
            'date': DatePickerInput(
                options={"format": "YYYY-MM-DD"},
                attrs={"class": "form-control", "style": "max-width: 100%;"}
            ),
            'wire': forms.Select(attrs={"class": "form-control", "style": "max-width: 100%;"}),
            'load_cell': forms.Select(attrs={"class": "form-control"}),
            'weightofgear': forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
            'notes': forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Notes"}),
        }



    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['operator'].required = True
        self.fields['wire'].required = True
        self.fields['load_cell'].queryset = active_or_current(LoadCell, self.instance, 'load_cell')
        self.fields['load_cell'].empty_label = "The one measuring the tension member's winch"

# One reading of a calibration: the load applied, what the load cell read,
# and its raw output. The three kinds of reading share the fields.
READING_WIDGETS = {
    'appliedload': forms.NumberInput(attrs={'class': 'appliedload form-control form-control-sm', 'min': '0'}),
    'loadcelltension': forms.NumberInput(attrs={'class': 'loadcelltension form-control form-control-sm'}),
    'loadcellrawmv': forms.NumberInput(attrs={'class': 'loadcellrawmv form-control form-control-sm', 'step': 'any'}),
}
READING_FIELDS = ['appliedload', 'loadcelltension', 'loadcellrawmv']


class TensionVerificationForm(ModelForm):
    class Meta:
        model = TensionVerification
        fields = READING_FIELDS
        widgets = READING_WIDGETS


class TensionCalibrationForm(ModelForm):
    class Meta:
        model = TensionCalibration
        fields = READING_FIELDS
        widgets = READING_WIDGETS


class CalibrationVerificationForm(ModelForm):
    class Meta:
        model = CalibrationVerification
        fields = READING_FIELDS
        widgets = READING_WIDGETS


# can_delete: a saved reading can be removed in the readings editor.
TensionVerificationFormSet = modelformset_factory(
    TensionVerification, form=TensionVerificationForm, extra=2, can_delete=True)
TensionCalibrationFormSet = modelformset_factory(
    TensionCalibration, form=TensionCalibrationForm, extra=2, can_delete=True)
CalibrationVerificationFormSet = modelformset_factory(
    CalibrationVerification, form=CalibrationVerificationForm, extra=3, can_delete=True)


class SheaveForm(ModelForm):
    """Adds and edits a sheave (Equipment › Sheaves). Where it is is a sheave move."""

    class Meta:
        model = Sheave
        fields = ['name', 'serial_number', 'manufacturer', 'tread_diameter', 'groove_width', 'notes']
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. A-frame block'}),
            'tread_diameter': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'placeholder': 'inches'}),
            'groove_width': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'placeholder': 'inches'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }


def sheave_label(sheave):
    """A sheave in a dropdown, with where it is now."""
    return f'{sheave} ({sheave.place})'


class SheaveMoveForm(EquipmentMoveMixin, ModelForm):
    """A sheave move (equipment_history: at the end of its history). A sheave is one object, on
    one winch at a time, and a position holds one sheave at a time.

    action 'install': onto a winch (required) at a position. If the position is taken, that
    sheave and those after it move down one, listed with it and confirmed before saving.
    action 'store': off its winch, not in use, shore-side or out for service (equipment_state).
    action 'retire': off its winch, for good.
    action 'change' (its page's Change state): the State chosen decides which of those it is
    (setup_change).
    sheave / winch: what the page it was opened from decides, locked. From a winch's page
    (winch, no sheave), only sheaves not on another winch are offered.
    Editing: the date (within its neighbours) and notes only (and when it's out for service,
    who sent it and when it's expected back)."""

    class Meta:
        model = SheaveMove
        fields = ['date', 'sheave', 'winch', 'position', 'state', 'sent_by', 'expected_return', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'sheave': forms.Select(attrs={'class': 'form-control'}),
            'winch': forms.Select(attrs={'class': 'form-control'}),
            'position': forms.NumberInput(attrs={'min': '1'}),
            'notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Notes'}),
        }

    def __init__(self, *args, action='install', sheave=None, winch=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.action = 'edit' if self.instance.pk else action
        self.shifted = []  # the sheaves moved down one: (sheave, its position)
        sheaves = active_or_current(Sheave, self.instance, 'sheave')
        if winch is not None and sheave is None:
            free = [s.pk for s in sheaves if (m := s.current_move) is None or m.winch_id in (None, winch.pk)]
            sheaves = sheaves.filter(pk__in=free)
        self.fields['sheave'].queryset = sheaves
        self.fields['sheave'].label_from_instance = sheave_label
        self.fields['winch'].queryset = active_or_current(Winch, self.instance, 'winch')
        self.fields['date'].required = True
        if self.action == 'change':
            self.setup_change('On a winch', ['winch', 'position'])
            self.order_fields(['date', 'sheave', 'state', 'winch', 'position'])
        else:
            self.setup_states()
        if self.action == 'edit':
            if not self.instance.winch_id:
                del self.fields['winch'], self.fields['position']
            if self.instance.state == RETIRED:
                self.fields.pop('state', None)
            self.lock_existing()
            return
        if self.action in ('store', 'retire'):
            del self.fields['winch']
            del self.fields['position']
        else:
            self.fields['winch'].required = self.action == 'install'
            self.fields['winch'].empty_label = 'Choose a winch'
            self.fields['position'].required = self.action == 'install'
            self.fields['position'].help_text = 'In the sheave train, from the winch (1). If it\'s taken, ' \
                                                'the sheaves from there on can move down one.'
        if sheave is not None:
            self.lock('sheave', sheave)
        if winch is not None and 'winch' in self.fields:
            self.lock('winch', winch)

    def clean(self):
        cleaned = super().clean()
        sheave, when = cleaned.get('sheave'), cleaned.get('date')
        winch, position = cleaned.get('winch'), cleaned.get('position')
        if not sheave or not when or self.errors:
            return cleaned
        if self.action == 'edit':
            self.clean_states(cleaned, when)
            self.check_history(when, None)
            return cleaned
        if not self.resolve_change(cleaned):
            return cleaned
        winch, position = cleaned.get('winch'), cleaned.get('position')
        state = {'install': '', 'retire': RETIRED}.get(self.action, cleaned.get('state'))
        self.instance.state = state
        self.clean_states(cleaned, when)
        before = SheaveMove.previous_for(sheave, when)
        self.refuse_retired(sheave, before)
        if before and before.winch_id == (winch.pk if winch else None) and \
                (before.position == position if winch else before.state == state):
            raise ValidationError(f'{sheave} is already at {before.place} on that date.')
        train = [s for s in winch.sheave_train(when) if s.pk != sheave.pk] if winch else []
        if any(s.position == position for s in train):
            self.shifted = [(s, s.position) for s in train if s.position >= position]
        histories = [(str(sheave), SheaveMove.objects.filter(sheave=sheave))]
        if winch:
            histories.append((str(winch), SheaveMove.objects.filter(winch=winch)))
        if before and before.winch_id:
            histories.append((str(before.winch), SheaveMove.objects.filter(winch=before.winch_id)))
        histories += [(str(s), SheaveMove.objects.filter(sheave=s)) for s, _ in self.shifted]
        self.check_history(when, histories)
        if winch is not None:
            # A load cell in this sheave would measure the winch: one at a time (#26)
            carried = [c for c in LoadCell.objects.all()
                       if (i := c.install_on(when)) is not None and i.sheave_id == sheave.pk]
            current = [c for c in winch.load_cells_on(when) if c not in carried]
            if carried and current:
                self.add_error('winch', f'{sheave} has {carried[0]} in it, and {winch} is measured by '
                                        f'{current[0]} on that date. Take one of them out first.')
        if self.shifted and not self.errors:
            self.confirm_moves(
                [f'Move {s} on {winch} from position {p} to {p + 1}.' for s, p in sorted(self.shifted, key=lambda i: -i[1])]
                + [f'Put {sheave} on {winch} at position {position}.'])
        return cleaned

    def shifted_moves(self, move):
        """The moves taking the sheaves at `move`'s position and after it down one, last first
        (saved by the view before `move`), or []."""
        return [SheaveMove(sheave=sheave, date=move.date, winch=move.winch, position=position + 1,
                           enteredby=move.enteredby, notes=f'Moved down one for {move.sheave}.')
                for sheave, position in sorted(self.shifted, key=lambda item: -item[1])]


class LoadCellForm(ModelForm):
    """Adds and edits a load cell (Equipment › Load cells). Where it is is a load cell move."""

    class Meta:
        model = LoadCell
        fields = ['name', 'serial_number', 'manufacturer', 'model', 'capacity', 'notes']
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. Overboarding sheave load pin'}),
            'capacity': forms.NumberInput(attrs={'min': '0', 'step': 'any'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }


class PlaceField(forms.ChoiceField):
    """A load cell's place, 'winch:<id>' or 'sheave:<id>'. Any winch or sheave is accepted
    here: LoadCellMoveForm.clean says why one that isn't offered (taken) is refused."""

    def valid_value(self, value):
        kind, _, pk = str(value).partition(':')
        return kind in ('winch', 'sheave') and pk.isdigit()


def load_cell_places(when=None, cell=None):
    """The places a load cell can go on `when` (None: now), as grouped choices for one dropdown:
    winches not measured by a load cell, and sheaves with no load cell in them whose winch (if
    any) isn't measured. Values 'winch:<id>' / 'sheave:<id>'. `cell` (the one being moved)
    doesn't count as taking a place: it's leaving it."""
    cells = [c for c in LoadCell.objects.filter(moves__isnull=False).distinct() if cell is None or c.pk != cell.pk]
    installs = [i for c in cells if (i := c.install_on(when)) is not None]
    measured = {w.pk for c in cells if (w := c.measures(when)) is not None}
    full_sheaves = {i.sheave_id for i in installs if i.sheave_id}
    winches = [(f'winch:{w.pk}', str(w)) for w in Winch.objects.filter(status=True).order_by('name')
               if w.pk not in measured]
    sheaves = []
    for sheave in Sheave.objects.filter(status=True).order_by('name'):
        move = SheaveMove.previous_for(sheave, when)
        on = move.winch if move and move.winch_id else None
        if sheave.pk in full_sheaves or (on is not None and on.pk in measured):
            continue
        sheaves.append((f'sheave:{sheave.pk}', f'{sheave}, ' + (f'on {on}' if on else 'off any winch')))
    return [(group, options) for group, options in (('Winches', winches), ('Sheaves', sheaves)) if options]


class LoadCellMoveForm(EquipmentMoveMixin, ModelForm):
    """A load cell move (equipment_history: at the end of its history).

    action 'install': into one place, chosen from one dropdown of the winches and sheaves free
    for it (load_cell_places): a winch measured by another load cell, or a sheave holding one,
    isn't offered. To swap load cells, take the old one out first.
    action 'store': out of its winch or sheave: not in use, shore-side or out for service
    (equipment_state; out for service is where calibrations happen).
    action 'retire': out of its winch or sheave, for good.
    action 'change' (its page's Change state): the State chosen decides which of those it is
    (setup_change).
    load_cell / winch / sheave: what the page it was opened from decides, locked.
    Editing: the date (within its neighbours) and notes only (and when it's out for service,
    who sent it and when it's expected back)."""

    place = PlaceField(label='Install in', widget=forms.Select(attrs={'class': 'form-control'}))

    class Meta:
        model = LoadCellMove
        fields = ['date', 'load_cell', 'state', 'sent_by', 'expected_return', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'load_cell': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Notes'}),
        }

    field_order = ['date', 'load_cell', 'place', 'state', 'sent_by', 'expected_return', 'notes']

    def __init__(self, *args, action='install', load_cell=None, winch=None, sheave=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.action = 'edit' if self.instance.pk else action
        self.fields['load_cell'].queryset = active_or_current(LoadCell, self.instance, 'load_cell')
        self.fields['load_cell'].label_from_instance = lambda cell: f'{cell} ({cell.place})'
        self.fields['date'].required = True
        if self.action == 'change':
            self.setup_change('Installed in a winch or sheave', ['place'])
            self.order_fields(['date', 'load_cell', 'state', 'place'])
        else:
            self.setup_states()
        if self.action == 'edit':
            move = self.instance
            value = f'winch:{move.winch_id}' if move.winch_id else f'sheave:{move.sheave_id}' if move.sheave_id else ''
            self.fields['place'].label = 'Moved to'
            self.fields['place'].required = False
            self.fields['place'].choices = [(value, move.place)]
            self.fields['place'].initial = value
            if not value:
                del self.fields['place']
            if move.state == RETIRED:
                self.fields.pop('state', None)
            self.lock_existing()
            if 'place' in self.fields:
                self.fields['place'].disabled = True
            return
        if self.action in ('store', 'retire'):
            del self.fields['place']
        else:
            field = self.fields['place']
            field.help_text = ('Winches and sheaves without a load cell. A winch is measured by one load cell: '
                               'to swap one, take the old one out first.')
            if winch is not None or sheave is not None:
                locked = (f'winch:{winch.pk}', str(winch)) if winch else (f'sheave:{sheave.pk}', f'Sheave {sheave}')
                field.choices = [locked]
                self.lock('place', locked[0])
            else:
                places = load_cell_places(cell=load_cell)
                field.choices = [('', 'Choose a winch or sheave')] + places
                if not places:
                    field.choices = [('', 'None free')]
                    field.help_text = ('Every winch is measured by a load cell, and every sheave has one in it or is '
                                       'on a measured winch. Take a load cell out first.')
        if load_cell is not None:
            self.lock('load_cell', load_cell)

    def clean(self):
        cleaned = super().clean()
        cell, when = cleaned.get('load_cell'), cleaned.get('date')
        if not cell or not when or self.errors:
            return cleaned
        if self.action == 'edit':
            self.clean_states(cleaned, when)
            self.check_history(when, None)
            return cleaned
        if not self.resolve_change(cleaned):
            return cleaned
        state = {'install': '', 'retire': RETIRED}.get(self.action, cleaned.get('state'))
        self.instance.state = state
        self.clean_states(cleaned, when)
        self.refuse_retired(cell, LoadCellMove.previous_for(cell, when))
        winch = sheave = None
        if self.action == 'install':
            kind, _, pk = cleaned.get('place', '').partition(':')
            winch = Winch.objects.filter(pk=pk).first() if kind == 'winch' and pk.isdigit() else None
            sheave = Sheave.objects.filter(pk=pk).first() if kind == 'sheave' and pk.isdigit() else None
            if winch is None and sheave is None:
                self.add_error('place', 'Choose the winch or sheave it goes in.')
                return cleaned
            # Still free on that date (the page may be old, or opened from an occupied winch)
            free = {value for _, options in load_cell_places(when, cell) for value, _ in options}
            if cleaned['place'] not in free:
                where = winch or f'Sheave {sheave}'
                taken = 'is measured by a load cell' if winch else 'has a load cell in it, or is on a measured winch'
                self.add_error('place', f'{where} {taken} on that date. Take that load cell out first.')
                return cleaned
        self.instance.winch, self.instance.sheave = winch, sheave
        before = LoadCellMove.previous_for(cell, when)
        if before and before.winch_id == (winch.pk if winch else None) and \
                before.sheave_id == (sheave.pk if sheave else None) and (winch or sheave or before.state == state):
            raise ValidationError(f'{cell} is already {before.place.lower()} on that date.')
        histories = [(str(cell), LoadCellMove.objects.filter(load_cell=cell))]
        if winch:
            histories.append((str(winch), LoadCellMove.objects.filter(winch=winch)))
        if sheave:
            histories.append((f'sheave {sheave}', LoadCellMove.objects.filter(sheave=sheave)))
        if before and before.winch_id:
            histories.append((str(before.winch), LoadCellMove.objects.filter(winch=before.winch_id)))
        if before and before.sheave_id:
            histories.append((f'sheave {before.sheave}', LoadCellMove.objects.filter(sheave=before.sheave_id)))
        self.check_history(when, histories)
        return cleaned


class WinchMoveForm(EquipmentMoveMixin, ModelForm):
    """A winch going into a state (equipment_state): what's on it goes with it. Retiring
    needs it empty: its tension member, sheaves and load cells off first (a tension member
    onto a storage drum, or retired). Editing: the date (within its neighbours) and notes only
    (and when it's out for service, who sent it and when it's expected back)."""

    class Meta:
        model = WinchMove
        fields = ['date', 'winch', 'state', 'sent_by', 'expected_return', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'winch': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Notes'}),
        }

    def __init__(self, *args, winch=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.action = 'edit' if self.instance.pk else 'state'
        self.fields['winch'].queryset = active_or_current(Winch, self.instance, 'winch')
        self.fields['date'].required = True
        self.setup_states(equipment_state.STATE_CHOICES)
        if self.action == 'edit':
            self.lock_existing()
            return
        if winch is not None:
            # Offered even retired, so clean() can say why it can't change
            self.fields['winch'].queryset = Winch.objects.filter(Q(status=True) | Q(pk=winch.pk))
            self.lock('winch', winch)
            now = winch.state.code
            self.fields['state'].choices = [c for c in self.fields['state'].choices if c[0] != now]
            self.fields['state'].widget.choices = self.fields['state'].choices
            self.fields['state'].help_text = (f'Now: {winch.state.label}. Its tension member, sheaves and load '
                                              'cells go with it; to retire it, take them off first.')

    def clean(self):
        cleaned = super().clean()
        winch, when, state = cleaned.get('winch'), cleaned.get('date'), cleaned.get('state')
        self.clean_states(cleaned, when)
        if not winch or not when or self.errors:
            return cleaned
        if self.action == 'edit':
            self.check_history(when, None)
            return cleaned
        before = WinchMove.previous_for(winch, when)
        self.refuse_retired(winch, before)
        if (before.state if before else equipment_state.IN_USE) == state:
            raise ValidationError(f'{winch} is already {equipment_state.LABELS[state].lower()} on that date.')
        if state == RETIRED and (held := winch.held_on(when)):
            raise ValidationError(f'{winch} has {", ".join(held)} on it on that date. Take '
                                  f'{"them" if len(held) > 1 else "it"} off first.')
        self.check_history(when, [(str(winch), WinchMove.objects.filter(winch=winch))])
        return cleaned


class UDPStreamForm(ModelForm):
    """Where the logger listens for a winch, and what the monitor there sends (#25)."""
    message_format = forms.ChoiceField(label='Message format', choices=formats.choices,
                                       help_text="The winch monitor's model. Each sends its own message format.")

    class Meta:
        model = UDPStream
        fields = [
            'winch',
            'listen_address',
            'port',
            'message_format',
            'device_id',
            'enabled',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # What the device ID is, for each format that has one
        each = ' '.join(f'{f.name}: {f.device_id_help}' for f in formats.FORMATS.values() if f.has_device_id)
        self.fields['device_id'].help_text = f'{each} Messages from another device are refused. ' \
                                             'Leave blank to accept any. Winches can share an ' \
                                             'address and port when each has its own device ID.'

    def clean_device_id(self):
        device_id = (self.cleaned_data.get('device_id') or '').strip()
        chosen = formats.FORMATS.get(self.cleaned_data.get('message_format') or self.data.get('message_format'))
        if chosen is not None and not chosen.has_device_id:
            return ''
        return device_id

    def clean_port(self):
        port = self.cleaned_data.get('port')
        if port is not None and not 1 <= port <= 65535:
            raise ValidationError('A UDP port must be between 1 and 65535.')
        return port

    def clean(self):
        cleaned_data = super().clean()

        listen_address = cleaned_data.get('listen_address')
        port = cleaned_data.get('port')
        enabled = cleaned_data.get('enabled')

        # Enabled streams may share an address and port only when the logger can tell their
        # messages apart: one format that names the device, and a different device ID on each
        if enabled and listen_address and port:
            others = UDPStream.objects.filter(enabled=True, listen_address=listen_address, port=port) \
                .select_related('winch')
            if self.instance.pk:
                others = others.exclude(pk=self.instance.pk)
            self.check_shared_port(list(others), cleaned_data.get('message_format'),
                                   cleaned_data.get('device_id') or '')

        return cleaned_data

    @staticmethod
    def check_shared_port(others, message_format, device_id):
        """ValidationError unless a stream in this format with this device ID can share its
        address and port with the enabled streams `others`."""
        if not others:
            return
        where = ', '.join(f'{other.winch}' for other in others)
        chosen = formats.FORMATS.get(message_format)
        if any(other.message_format != message_format for other in others):
            raise ValidationError(
                f'This address and port are used by {where} in another message format. Streams '
                'sharing a port must all use the same message format.')
        if chosen is None or not chosen.has_device_id:
            raise ValidationError(
                f'An enabled UDP stream already uses this listen address and port ({where}). '
                f'{chosen.name if chosen else "This format"} messages don\'t name their device, '
                'so the port can\'t be shared. Choose a different address or port, or disable the '
                'other stream.')
        if not device_id or any(not other.device_id for other in others):
            raise ValidationError(
                f'This address and port are used by {where}. Streams can share a port only '
                f'when each has a device ID, so the logger can tell their messages apart '
                f'({chosen.name}: {chosen.device_id_help})')
        for other in others:
            if chosen.same_device(other.device_id, device_id):
                raise ValidationError(
                    f'{other.winch} already listens on this address and port for device ID '
                    f'{other.device_id}. Give each stream on a port its own device ID.')


class WinchLoggingForm(ModelForm):

    class Meta:
        model = Winch
        fields = [
            'logging_tension_threshold',
            'logging_speed_threshold',
            'logging_inactive_mode',
            'logging_interval_minutes',
            'logging_binning_enabled',
            'logging_bin_seconds',
            'cast_times_by_receive_time',
            'auto_start_casts',
            'auto_end_casts',
            'auto_cast_payout',
            'auto_cast_idle_seconds',
            'auto_cast_deployment_type',
        ]

        widgets = {
            'logging_tension_threshold': forms.NumberInput(
                attrs={'class': 'form-control', 'min': '0', 'step': 'any'}
            ),
            'logging_speed_threshold': forms.NumberInput(
                attrs={'class': 'form-control', 'min': '0', 'step': 'any'}
            ),
            'logging_inactive_mode': forms.Select(
                attrs={'class': 'form-control'}
            ),
            'logging_interval_minutes': forms.NumberInput(
                attrs={'class': 'form-control', 'min': '1'}
            ),
            'logging_binning_enabled': forms.CheckboxInput(
                attrs={'class': 'form-check-input'}
            ),
            'logging_bin_seconds': forms.NumberInput(
                attrs={'class': 'form-control', 'min': '1'}
            ),
            'cast_times_by_receive_time': forms.CheckboxInput(
                attrs={'class': 'form-check-input'}
            ),
            'auto_start_casts': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'auto_end_casts': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'auto_cast_payout': forms.NumberInput(attrs={'class': 'form-control', 'min': '0.1', 'step': 'any'}),
            'auto_cast_idle_seconds': forms.NumberInput(attrs={'class': 'form-control', 'min': '10'}),
            'auto_cast_deployment_type': forms.Select(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['auto_cast_deployment_type'].queryset = active_or_current(
            DeploymentType, self.instance, 'auto_cast_deployment_type')
        self.fields['auto_cast_deployment_type'].empty_label = 'None: the operator fills it in'

    def clean(self):
        cleaned_data = super().clean()

        interval = cleaned_data.get('logging_interval_minutes')
        bin_seconds = cleaned_data.get('logging_bin_seconds')

        if interval is not None and interval < 1:
            self.add_error(
                'logging_interval_minutes',
                'The logging interval must be at least 1 minute.'
            )

        if bin_seconds is not None and bin_seconds < 1:
            self.add_error(
                'logging_bin_seconds',
                'The bin duration must be at least 1 second.'
            )

        return cleaned_data


class SiteSettingsForm(ModelForm):
    """Setup › Vessel: what reports say about the vessel. Paths and addresses are in .env."""

    class Meta:
        model = SiteSettings
        fields = ['vessel_name', 'institution', 'contact_email']
        widgets = {
            'vessel_name': forms.TextInput(attrs={'class': 'form-control', 'style': 'max-width: 450px'}),
            'institution': forms.TextInput(attrs={'class': 'form-control', 'style': 'max-width: 450px'}),
            'contact_email': forms.EmailInput(attrs={'class': 'form-control', 'style': 'max-width: 450px'}),
        }
