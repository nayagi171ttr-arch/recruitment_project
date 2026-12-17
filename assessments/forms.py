from decimal import Decimal

from django import forms

from .models import Assessment, Question


class AssessmentSetupForm(forms.ModelForm):
    class Meta:
        model = Assessment
        fields = ["drive", "title", "duration_minutes", "question_paper", "answer_key_file"]
        widgets = {
            "drive": forms.Select(attrs={"class": "form-control"}),
            "title": forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional test title"}),
            "duration_minutes": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "question_paper": forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".pdf"}),
            "answer_key_file": forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".pdf"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["question_paper"].required = False
        self.fields["answer_key_file"].required = False
        self.fields["title"].required = False

    def clean_question_paper(self):
        f = self.cleaned_data.get("question_paper")
        if not f:
            return f
        name = (getattr(f, "name", "") or "").lower()
        if not name.endswith(".pdf"):
            raise forms.ValidationError("Only .pdf files are allowed.")
        if getattr(f, "size", 0) > 10 * 1024 * 1024:
            raise forms.ValidationError("Question paper is too large (max 10 MB).")
        return f

    def clean_answer_key_file(self):
        f = self.cleaned_data.get("answer_key_file")
        if not f:
            return f
        name = (getattr(f, "name", "") or "").lower()
        if not name.endswith(".pdf"):
            raise forms.ValidationError("Only .pdf answer key files are allowed.")
        if getattr(f, "size", 0) > 10 * 1024 * 1024:
            raise forms.ValidationError("Answer key file is too large (max 10 MB).")
        return f

    def clean(self):
        cleaned = super().clean()
        instance = getattr(self, "instance", None)
        has_paper = bool(cleaned.get("question_paper") or (instance and instance.pk and instance.question_paper))
        has_key = bool(cleaned.get("answer_key_file") or (instance and instance.pk and instance.answer_key_file))
        if not has_paper:
            self.add_error("question_paper", "Question paper PDF is required.")
        if not has_key:
            self.add_error("answer_key_file", "Answer key PDF is required.")
        return cleaned


class QuestionVerifyForm(forms.ModelForm):
    option_a = forms.CharField(required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
    option_b = forms.CharField(required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
    option_c = forms.CharField(required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
    option_d = forms.CharField(required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))

    class Meta:
        model = Question
        fields = ["question_number", "text", "correct_option", "marks", "explanation"]
        widgets = {
            "question_number": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "text": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "correct_option": forms.Select(attrs={"class": "form-control"}),
            "marks": forms.NumberInput(attrs={"class": "form-control", "min": "0.01", "step": "0.01"}),
            "explanation": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
        }

    def clean_text(self):
        text = (self.cleaned_data.get("text") or "").strip()
        if not text:
            raise forms.ValidationError("Question text is required.")
        return text

    def clean_correct_option(self):
        opt = (self.cleaned_data.get("correct_option") or "").strip().upper()
        if opt not in {"A", "B", "C", "D"}:
            raise forms.ValidationError("Correct option must be A, B, C, or D.")
        return opt

    def clean_marks(self):
        marks = self.cleaned_data.get("marks")
        if marks is None or marks <= 0:
            raise forms.ValidationError("Marks must be greater than 0.")
        return Decimal(str(marks)).quantize(Decimal("0.01"))

    def clean(self):
        cleaned = super().clean()
        missing = [label for label in ("A", "B", "C", "D") if not (cleaned.get(f"option_{label.lower()}") or "").strip()]
        if missing:
            self.add_error(None, f"All four options are required (missing: {', '.join(missing)}).")
        for label in ("A", "B", "C", "D"):
            key = f"option_{label.lower()}"
            cleaned[key] = (cleaned.get(key) or "").strip()
        return cleaned
