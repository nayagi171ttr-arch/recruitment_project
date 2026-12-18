from decimal import Decimal

from django.conf import settings
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models
from django.utils import timezone


def _private_answer_key_storage():
    from django.core.files.storage import FileSystemStorage
    from django.conf import settings
    return FileSystemStorage(location=settings.PRIVATE_ANSWER_KEY_ROOT, base_url=None)


def _private_question_paper_storage():
    from django.core.files.storage import FileSystemStorage
    from django.conf import settings
    return FileSystemStorage(location=settings.PRIVATE_QUESTION_PAPER_ROOT, base_url=None)


class Assessment(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        PUBLISHED = "PUBLISHED", "Published"
        ACTIVE = "ACTIVE", "Active"
        CLOSED = "CLOSED", "Closed"

    drive = models.OneToOneField(
        "recruitment.RecruitmentDrive",
        on_delete=models.PROTECT,
        related_name="assessment",
    )
    title = models.CharField(max_length=200, blank=True)
    question_paper = models.FileField(
        upload_to="question_papers/",
        storage=_private_question_paper_storage,
        validators=[FileExtensionValidator(allowed_extensions=["pdf"])],
        blank=True,
        null=True,
    )
    answer_key_file = models.FileField(
        upload_to="answer_keys/",
        storage=_private_answer_key_storage,
        validators=[FileExtensionValidator(allowed_extensions=["pdf"])],
        blank=True,
        null=True,
    )
    duration_minutes = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        help_text="Duration in minutes for each student attempt.",
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    total_questions = models.PositiveIntegerField(default=0)
    total_marks = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    answer_key_uploaded_at = models.DateTimeField(null=True, blank=True)
    extracted_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    extraction_report = models.TextField(blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_assessments",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title or f"Assessment - {self.drive.drive_name}"

    @property
    def is_ready_to_start(self):
        return bool(self.question_paper and self.answer_key_file and self.duration_minutes and self.total_questions > 0)

    def can_close(self):
        return not self.attempts.filter(status=TestAttempt.Status.IN_PROGRESS).exists()

# rupa code
class QuestionCategory(models.Model):
    assessment = models.ForeignKey(
        Assessment,
        on_delete=models.CASCADE,
        related_name="categories",
    )
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assessment", "name"],
                name="uniq_category_name_per_assessment",
            ),
        ]
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.name} - {self.assessment_id}"

class Question(models.Model):
    class Option(models.TextChoices):
        A = "A", "A"
        B = "B", "B"
        C = "C", "C"
        D = "D", "D"

    assessment = models.ForeignKey(
        Assessment,
        on_delete=models.CASCADE,
        related_name="questions",
    )

    # rupa code
    category = models.ForeignKey(
        QuestionCategory,
        on_delete=models.PROTECT,
        related_name="questions",
        null=True,
        blank=True,
    )

    question_number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    text = models.TextField()
    correct_option = models.CharField(max_length=1, choices=Option.choices)
    marks = models.DecimalField(max_digits=6, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    explanation = models.TextField(blank=True, default="")
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["assessment", "question_number"], name="uniq_question_number_per_assessment"),
        ]
        ordering = ["order", "question_number"]

    def __str__(self):
        return f"Q{self.question_number} ({self.assessment_id})"


class QuestionOption(models.Model):
    class Label(models.TextChoices):
        A = "A", "A"
        B = "B", "B"
        C = "C", "C"
        D = "D", "D"

    question = models.ForeignKey(
        Question,
        on_delete=models.CASCADE,
        related_name="options",
    )
    label = models.CharField(max_length=1, choices=Label.choices)
    text = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["question", "label"], name="uniq_option_label_per_question"),
        ]
        ordering = ["label"]

    def __str__(self):
        return f"Q{self.question_id}:{self.label}"


class AnswerKeyEntry(models.Model):
    class Option(models.TextChoices):
        A = "A", "A"
        B = "B", "B"
        C = "C", "C"
        D = "D", "D"

    assessment = models.ForeignKey(
        Assessment,
        on_delete=models.CASCADE,
        related_name="answer_entries",
    )
    question_number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    correct_option = models.CharField(max_length=1, choices=Option.choices)
    marks = models.DecimalField(max_digits=6, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["assessment", "question_number"], name="uniq_answer_key_question_per_assessment"),
        ]
        ordering = ["question_number"]

    def __str__(self):
        return f"Q{self.question_number} ({self.assessment_id})"


class TestAttempt(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "IN_PROGRESS", "In Progress"
        SUBMITTED = "SUBMITTED", "Submitted"
        AUTO_SUBMITTED = "AUTO_SUBMITTED", "Auto Submitted"
        EVALUATED = "EVALUATED", "Evaluated"

    class SubmissionMode(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        AUTO = "AUTO", "Auto"

    assessment = models.ForeignKey(Assessment, on_delete=models.PROTECT, related_name="attempts")
    drive_student = models.ForeignKey(
        "recruitment.DriveStudent",
        on_delete=models.PROTECT,
        related_name="test_attempts",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS)
    tab_switch_count = models.PositiveIntegerField(default=0)
    submission_mode = models.CharField(max_length=10, choices=SubmissionMode.choices, blank=True)
    started_at = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    evaluated_at = models.DateTimeField(null=True, blank=True)
    score_obtained = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    total_marks = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    correct_count = models.PositiveIntegerField(default=0)
    incorrect_count = models.PositiveIntegerField(default=0)
    unanswered_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["assessment", "drive_student"], name="uniq_attempt_per_student_per_assessment"),
        ]

    def __str__(self):
        return f"Attempt {self.assessment_id} / {self.drive_student_id}"

    @property
    def deadline_at(self):
        return self.started_at + timezone.timedelta(minutes=self.assessment.duration_minutes)

    @property
    def is_expired(self):
        return timezone.now() >= self.deadline_at

    @property
    def is_submitted(self):
        return self.status in {self.Status.SUBMITTED, self.Status.AUTO_SUBMITTED, self.Status.EVALUATED}


class AttemptAnswer(models.Model):
    attempt = models.ForeignKey(TestAttempt, on_delete=models.CASCADE, related_name="answers")
    question_number = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    selected_option = models.CharField(max_length=1, blank=True)
    is_correct = models.BooleanField(null=True)
    marks_awarded = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.00"))

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["attempt", "question_number"], name="uniq_answer_per_question_per_attempt"),
        ]
        ordering = ["question_number"]

    def __str__(self):
        return f"Attempt {self.attempt_id} Q{self.question_number}"
