from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import User

from .forms import ConfirmImportForm, ExcelUploadForm, IndividualStudentForm, RecruitmentDriveForm
from .models import DriveStudent, ImportBatch, RecruitmentDrive
from .services import (
    build_error_report_csv,
    build_import_preview,
    confirm_import,
    register_or_assign_student,
    validate_excel_file,
)

from django.db.models import Count
from students.models import StudentProfile
from assessments.models import Assessment, TestAttempt
def _is_admin(user):
    return user.is_authenticated and (user.is_superuser or user.role == User.Role.ADMIN)


def admin_required(view_func):
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not _is_admin(request.user):
            messages.error(request, "You do not have permission to access this page.")
            return redirect("login")
        return view_func(request, *args, **kwargs)

    return _wrapped


@admin_required
@require_http_methods(["GET"])
def admin_dashboard(request):

    context = {
        "total_students": StudentProfile.objects.count(),

        "total_drives": RecruitmentDrive.objects.count(),
        "active_drives": RecruitmentDrive.objects.filter(
            status=RecruitmentDrive.Status.ACTIVE
        ).count(),
        "completed_drives": RecruitmentDrive.objects.filter(
            status=RecruitmentDrive.Status.COMPLETED
        ).count(),

        "total_assessments": Assessment.objects.count(),
        "active_assessments": Assessment.objects.filter(
            status=Assessment.Status.ACTIVE
        ).count(),

        "total_attempts": TestAttempt.objects.count(),
        "completed_attempts": TestAttempt.objects.filter(
            status__in=[
                TestAttempt.Status.SUBMITTED,
                TestAttempt.Status.AUTO_SUBMITTED,
                TestAttempt.Status.EVALUATED,
            ]
        ).count(),

        "recent_students": StudentProfile.objects.select_related(
            "user"
        ).order_by("-created_at")[:5],

        "recent_attempts": TestAttempt.objects.select_related(
            "assessment",
            "drive_student__student__user",
        ).order_by("-created_at")[:5],
    }

    return render(
        request,
        "recruitment/admin_dashboard.html",
        context,
    )

def _drive_has_completed_import(drive):
    return ImportBatch.objects.filter(drive=drive, status=ImportBatch.Status.COMPLETED).exists()


@admin_required
@require_http_methods(["GET", "POST"])
def upload_students(request):
    if request.method == "POST":
        form = ExcelUploadForm(request.POST, request.FILES)
        if form.is_valid():
            drive = form.cleaned_data["drive"]
            excel_file = form.cleaned_data["excel_file"]

            file_error = validate_excel_file(excel_file)
            if file_error:
                form.add_error("excel_file", file_error)
            elif _drive_has_completed_import(drive):
                form.add_error("drive", "Initial Excel import for this drive is already completed. Add missing students using manual registration.")
            else:
                # Store the uploaded file for preview/confirm (initial import only).
                batch = ImportBatch.objects.create(
                    drive=drive,
                    uploaded_by=request.user,
                    excel_file=excel_file,
                    status=ImportBatch.Status.PROCESSING,
                )
                messages.success(request, "File uploaded. Review the validation preview before confirming the import.")
                return redirect("recruitment:preview_import", batch_id=batch.id)
    else:
        form = ExcelUploadForm()

    recent_batches = ImportBatch.objects.select_related("drive", "uploaded_by").order_by("-uploaded_at")[:10]
    drives = RecruitmentDrive.objects.order_by("drive_name")
    drive_form = RecruitmentDriveForm()
    return render(
        request,
        "recruitment/upload_students.html",
        {
            "form": form,
            "drive_form": drive_form,
            "recent_batches": recent_batches,
            "drives": drives,
            "active_drives": drives.filter(status__in=[RecruitmentDrive.Status.DRAFT, RecruitmentDrive.Status.ACTIVE]),
        },
    )


@admin_required
@require_POST
def create_drive(request):
    form = RecruitmentDriveForm(request.POST)
    if form.is_valid():
        drive = form.save(commit=False)
        drive.status = RecruitmentDrive.Status.DRAFT
        drive.save()
        messages.success(request, f"Recruitment drive '{drive.drive_name}' created.")
    else:
        for field, errors in form.errors.items():
            for err in errors:
                label = form.fields[field].label if field in form.fields else "Drive"
                messages.error(request, f"{label}: {err}")
    return redirect("recruitment:upload_students")


@admin_required
@require_http_methods(["GET"])
def preview_import(request, batch_id):
    batch = get_object_or_404(ImportBatch.objects.select_related("drive", "uploaded_by"), pk=batch_id)

    if batch.status == ImportBatch.Status.COMPLETED:
        messages.info(request, "This import batch was already completed. Showing the saved result.")
        return redirect("recruitment:import_result", batch_id=batch.id)

    if _drive_has_completed_import(batch.drive):
        messages.error(request, "Initial Excel import for this drive is already completed. Add missing students using manual registration.")
        return redirect("recruitment:upload_students")

    preview = build_import_preview(batch.excel_file, batch.drive)
    confirm_form = ConfirmImportForm(initial={"batch_id": batch.id})
    return render(
        request,
        "recruitment/preview_import.html",
        {
            "batch": batch,
            "preview": preview,
            "confirm_form": confirm_form,
        },
    )


@admin_required
@require_POST
def confirm_import_view(request, batch_id):
    batch = get_object_or_404(ImportBatch.objects.select_related("drive"), pk=batch_id)
    form = ConfirmImportForm(request.POST)
    if not form.is_valid() or form.cleaned_data["batch_id"] != batch.id:
        messages.error(request, "Invalid confirmation request.")
        return redirect("recruitment:preview_import", batch_id=batch.id)

    if batch.status == ImportBatch.Status.COMPLETED:
        messages.info(request, "This import batch has already been completed.")
        return redirect("recruitment:import_result", batch_id=batch.id)

    # Guard against duplicate POSTs / double-clicks and extra uploads for same drive.
    with transaction.atomic():
        locked = ImportBatch.objects.select_for_update().get(pk=batch.id)
        if locked.status == ImportBatch.Status.COMPLETED:
            messages.info(request, "This import batch has already been completed.")
            return redirect("recruitment:import_result", batch_id=batch.id)
        if ImportBatch.objects.filter(drive=locked.drive, status=ImportBatch.Status.COMPLETED).exclude(pk=locked.pk).exists():
            messages.error(request, "Initial Excel import for this drive is already completed. Add missing students using manual registration.")
            return redirect("recruitment:import_result", batch_id=batch.id)
        if locked.status == ImportBatch.Status.FAILED and locked.error_report == "Import in progress.":
            messages.error(request, "This import is already being processed.")
            return redirect("recruitment:import_result", batch_id=batch.id)
        # Mark as processing-in-flight to reduce accidental duplicate submissions.
        locked.status = ImportBatch.Status.PROCESSING
        locked.error_report = "Import in progress."
        locked.save(update_fields=["status", "error_report"])

    batch.refresh_from_db()
    result_batch, fatal_error = confirm_import(batch)
    if fatal_error and result_batch.status == ImportBatch.Status.FAILED:
        messages.error(request, f"Import failed: {fatal_error}")
    else:
        messages.success(
            request,
            f"Import batch completed. {result_batch.successful_records} imported, {result_batch.failed_records} failed. Drive status was not changed.",
        )
    return redirect("recruitment:import_result", batch_id=batch.id)


@admin_required
@require_http_methods(["GET"])
def import_result(request, batch_id):
    batch = get_object_or_404(ImportBatch.objects.select_related("drive", "uploaded_by"), pk=batch_id)
    error_lines = [line for line in (batch.error_report or "").splitlines() if line.strip()]
    return render(
        request,
        "recruitment/import_result.html",
        {
            "batch": batch,
            "error_lines": error_lines,
        },
    )


@admin_required
@require_http_methods(["GET"])
def import_history(request):
    batches = ImportBatch.objects.select_related("drive", "uploaded_by").order_by("-uploaded_at")
    return render(request, "recruitment/import_history.html", {"batches": batches})


@admin_required
@require_http_methods(["GET"])
def download_error_report(request, batch_id):
    batch = get_object_or_404(ImportBatch, pk=batch_id)
    if not batch.error_report:
        raise Http404("No error report available for this import.")

    csv_content = build_error_report_csv(batch)
    filename = f"import-errors-{batch.id}-{slugify(batch.drive.drive_name) or 'drive'}.csv"
    response = HttpResponse(csv_content, content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@admin_required
@require_http_methods(["GET", "POST"])
def register_student(request):
    if request.method == "POST":
        form = IndividualStudentForm(request.POST)
        if form.is_valid():
            drive = form.cleaned_data["drive"]
            profile, created_user, error = register_or_assign_student(
                drive=drive,
                full_name=form.cleaned_data["full_name"],
                username=form.cleaned_data["username"],
                email=form.cleaned_data["email"],
                phone=form.cleaned_data["phone"],
                password=form.cleaned_data.get("password") or "",
                college=form.cleaned_data["college_name"],
                department=form.cleaned_data["department"],
                graduation_year=form.cleaned_data["graduation_year"],
            )
            if error:
                form.add_error(None, error)
            else:
                if created_user:
                    messages.success(request, f"Student account created and assigned to {drive.drive_name}.")
                else:
                    messages.success(request, f"Existing student assigned to {drive.drive_name}.")
                return redirect("recruitment:drive_students", drive_id=drive.id)
    else:
        form = IndividualStudentForm()
    return render(request, "recruitment/register_student.html", {"form": form})


@admin_required
@require_http_methods(["GET"])
def drive_students(request, drive_id):
    drive = get_object_or_404(RecruitmentDrive, pk=drive_id)
    assignments = (
        DriveStudent.objects.filter(drive=drive)
        .select_related("student", "student__user")
        .order_by("student__full_name", "student__user__username")
    )
    return render(
        request,
        "recruitment/drive_students.html",
        {"drive": drive, "assignments": assignments},
    )


@admin_required
@require_POST
def update_drive_status(request, drive_id):
    drive = get_object_or_404(RecruitmentDrive, pk=drive_id)
    new_status = (request.POST.get("status") or "").strip().upper()
    allowed = {choice for choice, _ in RecruitmentDrive.Status.choices}
    if new_status not in allowed:
        messages.error(request, "Invalid recruitment drive status.")
        return redirect("recruitment:upload_students")

    # Explicit admin action only; no automatic transitions.
    if new_status == drive.status:
        messages.info(request, f"Recruitment drive '{drive.drive_name}' is already {drive.get_status_display()}.")
        return redirect("recruitment:upload_students")

    drive.status = new_status
    drive.save(update_fields=["status", "updated_at"])
    if new_status == RecruitmentDrive.Status.ACTIVE:
        messages.success(request, f"Recruitment drive '{drive.drive_name}' is now ACTIVE (recruitment/test started).")
    elif new_status == RecruitmentDrive.Status.COMPLETED:
        messages.success(request, f"Recruitment drive '{drive.drive_name}' was marked COMPLETED by admin.")
    else:
        messages.success(request, f"Recruitment drive '{drive.drive_name}' was moved back to DRAFT.")
    return redirect("recruitment:upload_students")
