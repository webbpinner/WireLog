from django import forms

from wwdb import formats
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
        fields = ['startdate', 'startoperator', 'deploymenttype', 'winch', 'flagforreview', 'notes']
        widgets = CAST_WIDGETS
        labels = {'startoperator': 'Operator', 'startdate': 'Start time'}
        help_texts = {'startdate': 'Leave blank to use the time you press Start cast.'}


class EndCastForm(CastForm):
    """End cast. A blank end time means now."""

    class Meta:
        model = Cast
        fields = ['enddate', 'endoperator', 'wirerinse', 'flagforreview', 'notes']
        widgets = CAST_WIDGETS
        labels = {'endoperator': 'Operator', 'enddate': 'End time'}
        help_texts = {'enddate': 'Leave blank to use the time you press End cast.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Blank, so that a blank end means "now" even when ending again.
        self.initial['enddate'] = None


class StartEndCastForm(CastForm):
    """A past cast: max tension and payout are worked out from the logged
    data (views.caststartend)."""

    class Meta:
        model = Cast
        fields = ['startdate', 'startoperator', 'enddate', 'endoperator',
                  'deploymenttype', 'winch', 'wirerinse', 'flagforreview', 'notes']
        widgets = CAST_WIDGETS
        labels = CAST_LABELS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('startdate', 'enddate', 'startoperator', 'endoperator'):
            self.fields[name].required = True


class ManualCastForm(StartEndCastForm):
    """A cast with its max tension and payout entered by hand: nothing else is
    worked out, but its tension member is the one on its winch on its start date
    (views.castmanualenter), as for every cast."""

    class Meta(StartEndCastForm.Meta):
        fields = ['startdate', 'startoperator', 'enddate', 'endoperator',
                  'deploymenttype', 'winch', 'maxtension', 'maxpayout',
                  'wirerinse', 'flagforreview', 'notes']


class EditCastForm(StartEndCastForm):
    """Edit cast: the cast's wire, length and duration are worked out again
    (views.castedit). The end can stay blank: the cast may not have ended."""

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
    status = active_checkbox('Only active winches can be chosen for new casts and wire assignments.')

    class Meta:
        model = Winch
        fields = ['name', 'status', 'manufacturer', 'model', 'serial_number',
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

    location = forms.ModelChoiceField(
        queryset=Location.objects.all().order_by('location'),
        empty_label="Select initial location",
        label="Initial location",
        required=True,
        widget=forms.Select(attrs={"class": "form-control"})
    )

    # A choice must be made: a winch, or none, which means a storage drum.
    # (A plain winch dropdown can't be required and still mean "none".)
    STORAGE_DRUM = 'storage'
    winch = forms.ChoiceField(
        label="Initial winch assignment",
        widget=forms.Select(attrs={"class": "form-control"})
    )

    class Meta:
        model = Wire
        fields = [
            'nsfid',
            'manufacturerid',
            'wirerope',
            'dateacquired',
            'status',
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
            "status": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A new tension member is acquired today unless told otherwise.
        self.initial.setdefault('dateacquired', today())
        # The model's limits, 1 to 12: its positive-number field would say min 0.
        self.fields['lubrication_interval_months'].widget.attrs.update(min=1, max=LUBRICATION_INTERVAL_MONTHS)
        self.fields['winch'].choices = (
            [('', 'Select a winch'), (self.STORAGE_DRUM, 'None (on a storage drum)')]
            + [(winch.pk, str(winch)) for winch in Winch.objects.filter(status=True)])
        # Every field but the notes must be filled in.
        for name in ('nsfid', 'dateacquired', 'wirerope', 'manufacturerid',
                     'initial_testedbreakingload', 'factorofsafety'):
            self.fields[name].required = True

    def clean_winch(self):
        value = self.cleaned_data['winch']
        if value == self.STORAGE_DRUM:
            return None
        return Winch.objects.get(pk=value)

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
        for name in ('location', 'winch', 'wetendtag', 'initial_testedbreakingload'):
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
    winch = forms.ModelChoiceField(queryset=Winch.objects.all(), empty_label='All winches', required=False,
                                   widget=forms.Select(attrs={'class': 'form-control'}))
    wire = forms.ModelChoiceField(queryset=Wire.objects.all(), empty_label='All tension members', required=False,
                                  label='Tension member', widget=forms.Select(attrs={'class': 'form-control'}))
    deploymenttype = forms.ModelChoiceField(queryset=DeploymentType.objects.all(), empty_label='All deployments',
                                            required=False, label='Deployment',
                                            widget=forms.Select(attrs={'class': 'form-control'}))
    operator = forms.ModelChoiceField(queryset=WinchOperator.objects.all(), empty_label='All operators', required=False,
                                      widget=forms.Select(attrs={'class': 'form-control'}))
    startdate = forms.DateTimeField(required=False, label='From',
                                    widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}))
    enddate = forms.DateTimeField(required=False, label='Through',
                                  widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}))


    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Every tension member, retired ones too: this searches history.
        self.fields['wire'].label_from_instance = wire_label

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


def use_option_data(field, option_data, **attrs):
    """Give a choice field an OptionDataSelect with the same choices."""
    widget = OptionDataSelect(attrs={'class': 'form-control', **attrs}, option_data=option_data)
    widget.choices = field.widget.choices
    field.widget = widget


class WireLocationForm(TensionMemberRecordForm):
    """A wire move (inventories/wirelocation_fields.html): the tension
    member goes onto a winch, or onto no winch, which means a storage
    drum. Who entered it is set by the view.

    A winch holds one tension member at a time. A new move onto a winch that
    has another one on that date also moves that one off, onto a storage drum
    at `displaced_location` (the view saves both); an edited move can't put a
    tension member onto an occupied winch."""
    wire_field = 'wireid'

    displaced_location = forms.ModelChoiceField(
        queryset=Location.objects.none(), required=False,
        label='Where the winch\'s current tension member goes',
        help_text='Only when the winch already has a tension member: it comes off onto a storage drum here.',
        widget=forms.Select(attrs={'class': 'form-control'}))

    class Meta:
        model = WireLocation
        fields = ['date', 'wireid', 'operator', 'winch', 'location', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'wireid': forms.Select(attrs={'class': 'form-control'}),
            'winch': forms.Select(attrs={'class': 'form-control'}),
            'location': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Notes'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['winch'].queryset = active_or_current(Winch, self.instance, 'winch')
        self.fields['winch'].empty_label = 'None (on a storage drum)'
        self.fields['winch'].label_from_instance = winch_with_wire
        self.fields['displaced_location'].queryset = self.fields['location'].queryset
        self.displaced = None  # the tension member this move takes off its winch
        if self.instance.pk:
            del self.fields['displaced_location']
        if self.instance.pk:
            # Editing: where this move took it from.
            previous = WireLocation.with_previous([self.instance])[0].previous
            self.moved_from = previous.place if previous else 'Nowhere (its first move)'
        else:
            # Adding: where each tension member is now.
            places = {}
            for move in WireLocation.objects.select_related('winch', 'location').order_by('date', 'id'):
                places[move.wireid_id] = move
            # data-location becomes the form's location: a winch-only move keeps it.
            use_option_data(self.fields['wireid'],
                            {pk: {'place': move.place, 'location': move.location_id} for pk, move in places.items()},
                            **{'data-shows-place': 'current-place'})
            wire = self.initial.get('wireid')
            latest = places.get(int(wire)) if str(wire or '').isdigit() else None
            self.current_place = latest.place if latest else None
            if latest and latest.location_id:
                self.initial.setdefault('location', latest.location_id)
        # Every move says where the tension member ends up: winch (or a
        # storage drum) and location.
        self.fields['location'].required = True
        self.fields['location'].help_text = 'Where it is after this move. Starts at its current location.'

    def clean(self):
        cleaned = super().clean()
        wire, when = cleaned.get('wireid'), cleaned.get('date')
        if wire and when and 'location' in cleaned:
            # A move, new or edited, must change something: the winch (or
            # storage drum) or the location, compared with where the
            # tension member was before it on that date.
            before = WireLocation.previous_for(wire, when, self.instance)
            winch, location = cleaned.get('winch'), cleaned.get('location')
            if (before and before.winch_id == (winch.pk if winch else None)
                    and before.location_id == (location.pk if location else None)):
                raise ValidationError(
                    f'{wire} is already at {before.place} on that date. '
                    'Change the winch or the location.')
        winch = cleaned.get('winch')
        if wire and when and winch:
            occupant = winch.wire_on(when)
            if occupant is not None and occupant != wire:
                if self.instance.pk:
                    self.add_error('winch', f'{occupant} is on {winch} on that date. Record its move off first.')
                elif not cleaned.get('displaced_location'):
                    self.add_error('displaced_location',
                                   f'{winch} has {occupant} on it on that date: choose where {occupant} goes.')
                else:
                    self.displaced = occupant
        return cleaned

    def displaced_move(self, move):
        """The move taking the winch's tension member off for `move` (saved by the view),
        or None."""
        if self.displaced is None:
            return None
        return WireLocation(
            date=move.date, wireid=self.displaced, winch=None,
            location=self.cleaned_data['displaced_location'], operator=move.operator,
            enteredby=move.enteredby,
            notes=f'Taken off {move.winch} when {move.wireid} was put on it.')


class LocationForm(ModelForm):
    """Setup › Locations (the generic add/edit page)."""
    class Meta:
        model = Location
        fields = ['location']
        widgets = {'location': forms.TextInput(attrs={'placeholder': 'e.g. Ship, Shore'})}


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
    status = active_checkbox('Inactive sheaves are not offered for new moves.')

    class Meta:
        model = Sheave
        fields = ['name', 'serial_number', 'manufacturer', 'tread_diameter', 'groove_width', 'status', 'notes']
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. A-frame block'}),
            'tread_diameter': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'placeholder': 'inches'}),
            'groove_width': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'placeholder': 'inches'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }


def sheave_label(sheave):
    """A sheave in a dropdown, with where it is now."""
    return f'{sheave} ({sheave.place})'


class SheaveMoveForm(ModelForm):
    """A sheave move: onto a winch's sheave train at a position, or into storage (no winch).
    A sheave is one object, so it's on one winch at a time: moving it onto a winch takes it
    off any other. A position holds one sheave at a time.

    from_winch: when assigning from a winch's page, only sheaves not on another winch are
    offered (a sheave on another winch is moved from its own page).

    A new move onto a taken position can shift that sheave, and those after it, down one
    (shift_down): the view saves those moves with it. An edited move can't."""
    shift_down = forms.BooleanField(
        required=False, label='Move the sheaves at this position and after it down one',
        help_text='Only when the position is taken: they move on the same date, so this sheave '
                  'goes in between.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))

    class Meta:
        model = SheaveMove
        fields = ['date', 'sheave', 'winch', 'position', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'sheave': forms.Select(attrs={'class': 'form-control'}),
            'winch': forms.Select(attrs={'class': 'form-control'}),
            'position': forms.NumberInput(attrs={'min': '1'}),
            'notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Notes'}),
        }

    def __init__(self, *args, from_winch=None, **kwargs):
        super().__init__(*args, **kwargs)
        sheaves = active_or_current(Sheave, self.instance, 'sheave')
        if from_winch is not None:
            free = [s.pk for s in sheaves
                    if (m := s.current_move) is None or m.winch_id in (None, from_winch.pk)]
            sheaves = sheaves.filter(pk__in=free)
        self.fields['sheave'].queryset = sheaves
        self.fields['sheave'].label_from_instance = sheave_label
        self.fields['winch'].queryset = active_or_current(Winch, self.instance, 'winch')
        self.fields['winch'].empty_label = 'None (in storage)'
        self.fields['date'].required = True
        if self.instance.pk:
            del self.fields['shift_down']
        self.shifted = []  # the sheaves shift_down moves down one: (sheave, its position)

    def clean(self):
        cleaned = super().clean()
        sheave, when, winch = cleaned.get('sheave'), cleaned.get('date'), cleaned.get('winch')
        position = cleaned.get('position')
        if winch is None:
            cleaned['position'] = None
        elif position is None:
            self.add_error('position', 'Give its position in the sheave train, from the winch (1).')
        if not sheave or not when or self.errors:
            return cleaned
        before = SheaveMove.previous_for(sheave, when, self.instance)
        if before and before.winch_id == (winch.pk if winch else None) and \
                (winch is None or before.position == position):
            raise ValidationError(f'{sheave} is already at {before.place} on that date.')
        if winch is not None:
            train = [s for s in winch.sheave_train(when) if s.pk != sheave.pk]
            taken = [s for s in train if s.position == position]
            if taken and self.instance.pk:
                self.add_error('position', f'Position {position} on {winch} has {taken[0]} on that date. '
                                           'Move it first, or choose another position.')
            elif taken and not cleaned.get('shift_down'):
                self.add_error('shift_down', f'Position {position} on {winch} has {taken[0]} on that date: '
                                             'tick this to move it, and the sheaves after it, down one. '
                                             'Or choose another position.')
            elif taken:
                self.shifted = [(s, s.position) for s in train if s.position >= position]
            # A load cell in this sheave would measure the winch: one at a time (#26)
            carried = [c for c in LoadCell.objects.all()
                       if (i := c.install_on(when)) is not None and i.sheave_id == sheave.pk]
            current = [c for c in winch.load_cells_on(when) if c not in carried]
            if carried and current:
                self.add_error('winch', f'{sheave} has {carried[0]} in it, and {winch} is measured by '
                                        f'{current[0]} on that date. Take one of them out first.')
        return cleaned

    def shifted_moves(self, move):
        """The moves taking the sheaves at `move`'s position and after it down one, last first
        (saved by the view before `move`), or []."""
        return [SheaveMove(sheave=sheave, date=move.date, winch=move.winch, position=position + 1,
                           enteredby=move.enteredby, notes=f'Moved down one for {move.sheave}.')
                for sheave, position in sorted(self.shifted, key=lambda item: -item[1])]


class LoadCellForm(ModelForm):
    """Adds and edits a load cell (Equipment › Load cells). Where it is is a load cell move."""
    status = active_checkbox('Inactive load cells are not offered for new installs.')

    class Meta:
        model = LoadCell
        fields = ['name', 'serial_number', 'manufacturer', 'model', 'capacity', 'status', 'notes']
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. Overboarding sheave load pin'}),
            'capacity': forms.NumberInput(attrs={'min': '0', 'step': 'any'}),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }


class LoadCellMoveForm(ModelForm):
    """A load cell installed in a winch or a sheave, or taken out to storage (neither).

    A winch is measured by one load cell at a time. A new install that would make a second
    one measure a winch asks to take the first out (to storage, saved with it); an edited
    one can't. A sheave holds one load cell at a time."""
    take_out_current = forms.BooleanField(
        required=False, label='Take out the load cell measuring that winch now',
        help_text='Only when the winch already has one: it goes to storage on the same date.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))

    class Meta:
        model = LoadCellMove
        fields = ['date', 'load_cell', 'winch', 'sheave', 'notes']
        widgets = {
            'date': DatePickerInput(options={"format": "YYYY-MM-DD"}),
            'load_cell': forms.Select(attrs={'class': 'form-control'}),
            'winch': forms.Select(attrs={'class': 'form-control'}),
            'sheave': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Notes'}),
        }
        help_texts = {'winch': 'In the winch itself, e.g. a load pin.',
                      'sheave': 'In a sheave, e.g. an instrumented overboarding sheave. Leave both blank for storage.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['load_cell'].queryset = active_or_current(LoadCell, self.instance, 'load_cell')
        self.fields['load_cell'].label_from_instance = lambda cell: f'{cell} ({cell.place})'
        self.fields['winch'].queryset = active_or_current(Winch, self.instance, 'winch')
        self.fields['winch'].empty_label = 'None'
        self.fields['sheave'].queryset = active_or_current(Sheave, self.instance, 'sheave')
        self.fields['sheave'].label_from_instance = sheave_label
        self.fields['sheave'].empty_label = 'None'
        self.fields['date'].required = True
        if self.instance.pk:
            del self.fields['take_out_current']
        self.displaced = None  # the load cell this install takes out of its winch

    def clean(self):
        cleaned = super().clean()
        cell, when = cleaned.get('load_cell'), cleaned.get('date')
        winch, sheave = cleaned.get('winch'), cleaned.get('sheave')
        if winch and sheave:
            raise ValidationError('A load cell is in a winch or in a sheave, not both.')
        if not cell or not when:
            return cleaned
        before = LoadCellMove.previous_for(cell, when, self.instance)
        if before and before.winch_id == (winch.pk if winch else None) and \
                before.sheave_id == (sheave.pk if sheave else None):
            raise ValidationError(f'{cell} is already {before.place.lower()} on that date.')
        if sheave:
            others = [c for c in LoadCell.objects.exclude(pk=cell.pk)
                      if (i := c.install_on(when)) is not None and i.sheave_id == sheave.pk]
            if others:
                self.add_error('sheave', f'{sheave} has {others[0]} in it on that date. Take it out first.')
        # The winch it would measure
        target = winch
        if sheave:
            move = SheaveMove.previous_for(sheave, when)
            target = move.winch if move and move.winch_id else None
        if target is not None:
            current = [c for c in target.load_cells_on(when) if c.pk != cell.pk]
            if current:
                if self.instance.pk:
                    self.add_error(None, f'{target} is measured by {current[0]} on that date. Take it out first.')
                elif not cleaned.get('take_out_current'):
                    self.add_error('take_out_current',
                                   f'{target} is measured by {current[0]} on that date: tick this to take it out.')
                else:
                    self.displaced = current[0]
        return cleaned

    def displaced_move(self, move):
        """The move taking the winch's load cell out for `move` (saved by the view), or None."""
        if self.displaced is None:
            return None
        return LoadCellMove(date=move.date, load_cell=self.displaced, enteredby=move.enteredby,
                            notes=f'Taken out when {move.load_cell} was installed.')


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
                                             'Leave blank to accept any.'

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

        # Only enabled streams need to have unique address/port combinations.
        if enabled and listen_address and port:
            conflicting_streams = UDPStream.objects.filter(
                enabled=True,
                listen_address=listen_address,
                port=port,
            )

            # Exclude this stream when editing an existing record.
            if self.instance.pk:
                conflicting_streams = conflicting_streams.exclude(
                    pk=self.instance.pk
                )

            if conflicting_streams.exists():
                raise ValidationError(
                    'An enabled UDP stream already uses this listen '
                    'address and port combination. Choose a different '
                    'address or port, or disable the other stream.'
                )

        return cleaned_data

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
