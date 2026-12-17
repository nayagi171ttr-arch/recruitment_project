from django import forms
from django.core.validators import FileExtensionValidator

from .models import ImportBatch, RecruitmentDrive


class ExcelUploadForm(forms.Form):
    drive = forms.ModelChoiceField(
        queryset=RecruitmentDrive.objects.none(),
        empty_label="Select a recruitment drive (Draft/Active)",
        widget=forms.Select(attrs={"class": "form-control"}),
        help_text="Only Draft/Active drives are available. Excel import is allowed only for the initial batch.",
    )
    excel_file = forms.FileField(
        validators=[FileExtensionValidator(allowed_extensions=["xlsx"])],
        widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".xlsx"}),
        help_text="Upload an .xlsx file with the required columns.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["drive"].queryset = RecruitmentDrive.objects.filter(
            status__in=[RecruitmentDrive.Status.DRAFT, RecruitmentDrive.Status.ACTIVE]
        ).order_by("drive_name")

    def clean_excel_file(self):
        file_obj = self.cleaned_data.get("excel_file")
        if not file_obj:
            return file_obj
        max_size = 5 * 1024 * 1024
        if file_obj.size > max_size:
            raise forms.ValidationError("Excel file is too large (maximum 5 MB).")
        name = (file_obj.name or "").lower()
        if not name.endswith(".xlsx"):
            raise forms.ValidationError("Only .xlsx Excel files are allowed.")
        return file_obj

    def clean(self):
        cleaned = super().clean()
        drive = cleaned.get("drive")
        if drive:
            if drive.status == RecruitmentDrive.Status.COMPLETED:
                self.add_error("drive", "This recruitment drive is completed and cannot accept student imports.")
            elif ImportBatch.objects.filter(drive=drive, status=ImportBatch.Status.COMPLETED).exists():
                self.add_error("drive", "Initial Excel import for this drive is already completed. Add missing students using manual registration.")
        return cleaned


class ConfirmImportForm(forms.Form):
    batch_id = forms.IntegerField(widget=forms.HiddenInput)
    confirm = forms.BooleanField(
        required=True,
        label="I confirm this is the initial student import for the selected drive.",
    )


class IndividualStudentForm(forms.Form):
    drive = forms.ModelChoiceField(
        queryset=RecruitmentDrive.objects.none(),
        empty_label="Select a recruitment drive (Draft/Active)",
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    full_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs={"class": "form-control"}))
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={"class": "form-control"}))
    email = forms.EmailField(widget=forms.EmailInput(attrs={"class": "form-control"}))
    phone = forms.CharField(max_length=10, min_length=10, widget=forms.TextInput(attrs={"class": "form-control"}))
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
        help_text="Required for a new student. Leave blank when assigning an existing student to another drive.",
    )
    college_name = forms.CharField(max_length=200, widget=forms.TextInput(attrs={"class": "form-control"}))
    department = forms.CharField(max_length=100, widget=forms.TextInput(attrs={"class": "form-control"}))
    graduation_year = forms.IntegerField(
        min_value=2000,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["drive"].queryset = RecruitmentDrive.objects.filter(
            status__in=[RecruitmentDrive.Status.DRAFT, RecruitmentDrive.Status.ACTIVE]
        ).order_by("drive_name")

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        if not phone.isdigit() or len(phone) != 10:
            raise forms.ValidationError("Phone number must contain exactly 10 digits.")
        return phone

    def clean_drive(self):
        drive = self.cleaned_data.get("drive")
        if drive and drive.status == RecruitmentDrive.Status.COMPLETED:
            raise forms.ValidationError("This recruitment drive is completed and cannot accept new student registrations.")
        return drive


class RecruitmentDriveForm(forms.ModelForm):
    class Meta:
        model = RecruitmentDrive
        fields = ["drive_name", "job_role", "start_date", "end_date"]
        widgets = {
            "drive_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Drive name"}),
            "job_role": forms.TextInput(attrs={"class": "form-control", "placeholder": "Job role"}),
            "start_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "end_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
        }

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("start_date")
        end = cleaned.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "End date cannot be before start date.")
        return cleaned
