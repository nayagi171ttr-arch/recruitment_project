from django.db import models

from django.conf import settings
from students.models import StudentProfile

class RecruitmentDrive(models.Model):

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        ACTIVE = "ACTIVE", "Active"
        COMPLETED = "COMPLETED", "Completed"

    drive_name = models.CharField(max_length=200)
    job_role = models.CharField(max_length=150)
    description = models.TextField(blank=True)

    start_date = models.DateField()
    end_date = models.DateField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.drive_name


class DriveStudent(models.Model):
    drive = models.ForeignKey(
        RecruitmentDrive,
        on_delete=models.CASCADE,
        related_name="drive_students"
    )

    student = models.ForeignKey(
        StudentProfile,
        on_delete=models.CASCADE,
        related_name="recruitment_drives"
    )

    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["drive", "student"],
                name="unique_student_per_drive"
            )
        ]

    def __str__(self):
        return f"{self.student.full_name} - {self.drive.drive_name}"


class ImportBatch(models.Model):

    class Status(models.TextChoices):
        PROCESSING = "PROCESSING", "Processing"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    drive = models.ForeignKey(
        RecruitmentDrive,
        on_delete=models.PROTECT,
        related_name="import_batches"
    )
    error_report = models.TextField(blank=True)

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT
    )

    excel_file = models.FileField(
        upload_to="student_imports/"
    )

    total_records = models.PositiveIntegerField(default=0)
    successful_records = models.PositiveIntegerField(default=0)
    failed_records = models.PositiveIntegerField(default=0)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PROCESSING
    )

    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Import {self.id} - {self.drive.drive_name}"
