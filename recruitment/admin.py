from django.contrib import admin

from .models import DriveStudent, ImportBatch, RecruitmentDrive


@admin.register(RecruitmentDrive)
class RecruitmentDriveAdmin(admin.ModelAdmin):
    list_display = ("drive_name", "job_role", "status", "start_date", "end_date")
    list_filter = ("status",)
    search_fields = ("drive_name", "job_role")


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = ("id", "drive", "uploaded_by", "status", "total_records", "successful_records", "failed_records", "uploaded_at")
    list_filter = ("status", "drive")
    readonly_fields = ("uploaded_at",)


@admin.register(DriveStudent)
class DriveStudentAdmin(admin.ModelAdmin):
    list_display = ("drive", "student", "assigned_at")
    list_filter = ("drive",)
    search_fields = ("student__full_name", "student__user__username", "student__user__email")
