from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from openpyxl import load_workbook

from students.models import StudentProfile

from .models import DriveStudent, ImportBatch, RecruitmentDrive

User = get_user_model()

REQUIRED_COLUMNS = [
    "name",
    "username",
    "email",
    "phone",
    "college",
    "department",
    "graduation year",
]

MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024
ALLOWED_EXTENSIONS = {".xlsx"}


@dataclass
class RowResult:
    row_number: int
    username: str
    status: str  # valid | invalid
    reason: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class PreviewResult:
    rows: list[RowResult]
    total_records: int = 0
    valid_records: int = 0
    invalid_records: int = 0
    fatal_error: str = ""

    @property
    def has_fatal_error(self) -> bool:
        return bool(self.fatal_error)


def _normalize_headers(raw_values):
    return [str(cell or "").strip().lower() for cell in raw_values]


def _normalize_row(headers, values):
    data = {}
    for idx, header in enumerate(headers):
        value = values[idx] if idx < len(values) else None
        if value is None:
            data[header] = ""
        elif isinstance(value, str):
            data[header] = value.strip()
        else:
            # Keep numeric values (e.g. phone/year) as-is but stringify safely.
            if isinstance(value, float) and value.is_integer():
                data[header] = str(int(value))
            else:
                data[header] = str(value).strip()
    return data


def _validate_email(email: str) -> bool:
    # Simple, practical validation (avoids accepting obvious bad values).
    if " " in email or email.count("@") != 1:
        return False
    local, domain = email.split("@")
    if not local or not domain or "." not in domain:
        return False
    return True



def _validate_row_data(data: dict, row_number: int):
    name = data.get("name", "")
    username = data.get("username", "")
    email = data.get("email", "")
    phone = data.get("phone", "")
    college = data.get("college", "")
    department = data.get("department", "")
    year_raw = data.get("graduation year", "")

    if not all([
        name,
        username,
        email,
        phone,
        college,
        department,
        year_raw
    ]):
        return None, "One or more required fields are missing."

    if not _validate_email(email):
        return None, "Invalid email address."

    if not phone.isdigit() or len(phone) != 10:
        return None, "Phone number must contain exactly 10 digits."

    try:
        graduation_year = int(year_raw)
    except (ValueError, TypeError):
        return None, "Graduation year must be a valid number."

    if not 2000 <= graduation_year <= 2100:
        return None, "Graduation year must be between 2000 and 2100."

    cleaned = {
        "name": name,
        "username": username,
        "email": email,
        "phone": phone,
        "college": college,
        "department": department,
        "graduation_year": graduation_year,
    }

    return cleaned, ""


def validate_excel_file(file_obj):
    """Basic file validation before parsing."""
    name = getattr(file_obj, "name", "") or ""
    ext = ""
    if "." in name:
        ext = "." + name.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return "Only .xlsx Excel files are allowed."

    size = getattr(file_obj, "size", None)
    if size is not None and size > MAX_UPLOAD_SIZE_BYTES:
        return "Excel file is too large (maximum 5 MB)."
    return ""


def _open_sheet(file_obj):
    """Open an xlsx workbook safely from an UploadedFile or FieldFile."""
    try:
        if hasattr(file_obj, "open"):
            file_obj.open("rb")
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        workbook = load_workbook(file_obj, read_only=True, data_only=True)
        sheet = workbook.active
    except Exception:
        try:
            file_obj.close()
        except Exception:
            pass
        return None, None, "Unable to read the uploaded Excel file. Please upload a valid .xlsx file."
    return workbook, sheet, ""


def build_import_preview(file_obj, drive):
    """
    Validate an uploaded Excel file against the selected drive.
    Returns a PreviewResult with per-row outcomes. Does NOT create records.
    """
    result = PreviewResult(rows=[])

    file_error = validate_excel_file(file_obj)
    if file_error:
        result.fatal_error = file_error
        return result

    workbook, sheet, open_error = _open_sheet(file_obj)
    if open_error:
        result.fatal_error = open_error
        return result

    try:
        header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), None)
        if not header_row:
            result.fatal_error = "The Excel file is empty."
            return result
        headers = _normalize_headers(header_row)
        if headers != REQUIRED_COLUMNS:
            result.fatal_error = "Invalid Excel headings. Expected: " + ", ".join(REQUIRED_COLUMNS)
            return result

        seen_usernames = set()
        seen_emails = set()

        for row_number, values in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
            if not any(value is not None and str(value).strip() != "" for value in values):
                continue

            data = _normalize_row(headers, values)
            username = data.get("username", "")
            email = data.get("email", "")
            cleaned, error = _validate_row_data(data, row_number)
            if error:
                result.rows.append(RowResult(row_number=row_number, username=username, status="invalid", reason=error))
                continue

            # In-file duplicates.
            username_key = cleaned["username"].lower()
            email_key = cleaned["email"].lower()
            if username_key in seen_usernames:
                result.rows.append(RowResult(row_number=row_number, username=username, status="invalid", reason="Duplicate username in the uploaded file."))
                continue
            if email_key in seen_emails:
                result.rows.append(RowResult(row_number=row_number, username=username, status="invalid", reason="Duplicate email in the uploaded file."))
                continue
            seen_usernames.add(username_key)
            seen_emails.add(email_key)

            # DB conflicts / duplicates against selected drive.
            conflict = _check_db_conflicts(cleaned, drive)
            if conflict:
                result.rows.append(RowResult(row_number=row_number, username=username, status="invalid", reason=conflict))
                continue

            result.rows.append(RowResult(row_number=row_number, username=username, status="valid", data=cleaned))
    finally:
        workbook.close()

    result.total_records = len(result.rows)
    result.valid_records = sum(1 for r in result.rows if r.status == "valid")
    result.invalid_records = result.total_records - result.valid_records
    return result


def _check_db_conflicts(cleaned, drive):
    username = cleaned["username"]
    email = cleaned["email"]

    existing_username = User.objects.filter(username__iexact=username).first()
    existing_email = User.objects.filter(email__iexact=email).first()

    # Existing student account (same person) - allowed to be assigned to another drive.
    if existing_username and existing_email and existing_username.pk == existing_email.pk:
        user = existing_username
        if user.role != User.Role.STUDENT:
            return "This account exists but is not a student account."
        profile = getattr(user, "student_profile", None)
        if profile is None:
            return "Existing account has no student profile. Contact admin review."
        if DriveStudent.objects.filter(drive=drive, student=profile).exists():
            return "Student is already assigned to this drive."
        return ""

    # Conflicts: username/email belong to different accounts.
    if existing_username and existing_email and existing_username.pk != existing_email.pk:
        return "Username and email belong to different accounts."

    if existing_username:
        if existing_username.role != User.Role.STUDENT:
            return "Username already belongs to a non-student account."
        profile = getattr(existing_username, "student_profile", None)
        if profile is None:
            return "Existing account has no student profile. Contact admin review."
        # If the existing account has a different email, don't guess/merge.
        if (existing_username.email or "").lower() != email.lower():
            return "Username already belongs to a different account."
        if DriveStudent.objects.filter(drive=drive, student=profile).exists():
            return "Student is already assigned to this drive."
        return ""

    if existing_email:
        if existing_email.role != User.Role.STUDENT:
            return "Email already belongs to a non-student account."
        profile = getattr(existing_email, "student_profile", None)
        if profile is None:
            return "Existing account has no student profile. Contact admin review."
        if existing_email.username.lower() != username.lower():
            return "Email already belongs to a different account."
        if DriveStudent.objects.filter(drive=drive, student=profile).exists():
            return "Student is already assigned to this drive."
        return ""

    return ""


def confirm_import(batch: ImportBatch):
    """
    Execute the initial import for a previously uploaded batch.
    Safe to call only once; duplicate confirmation is blocked.
    Only valid rows create/assign records. Existing accounts are never modified.
    """
    if batch.status == ImportBatch.Status.COMPLETED:
        return batch, "This import batch has already been completed."
    if batch.drive.status == RecruitmentDrive.Status.COMPLETED:
        batch.status = ImportBatch.Status.FAILED
        batch.total_records = 0
        batch.successful_records = 0
        batch.failed_records = 0
        batch.error_report = "Recruitment drive is completed. New student registrations are not allowed."
        batch.save(update_fields=["status", "total_records", "successful_records", "failed_records", "error_report"])
        return batch, batch.error_report
    if ImportBatch.objects.filter(drive=batch.drive, status=ImportBatch.Status.COMPLETED).exclude(pk=batch.pk).exists():
        batch.status = ImportBatch.Status.FAILED
        batch.total_records = 0
        batch.successful_records = 0
        batch.failed_records = 0
        batch.error_report = "Initial Excel import for this drive is already completed. Use manual registration for missing students."
        batch.save(update_fields=["status", "total_records", "successful_records", "failed_records", "error_report"])
        return batch, batch.error_report

    # Re-read and validate at confirm time (source of truth).
    preview = build_import_preview(batch.excel_file, batch.drive)
    if preview.has_fatal_error:
        batch.status = ImportBatch.Status.FAILED
        batch.total_records = 0
        batch.successful_records = 0
        batch.failed_records = 0
        batch.error_report = preview.fatal_error
        batch.save(update_fields=["status", "total_records", "successful_records", "failed_records", "error_report"])
        return batch, preview.fatal_error

    errors = []
    successful = 0
    failed = 0

    for row in preview.rows:
        if row.status != "valid":
            failed += 1
            errors.append(f"Row {row.row_number} ({row.username}): {row.reason}")
            continue

        cleaned = row.data
        try:
            with transaction.atomic():
                outcome_error = _import_one_row(cleaned, batch.drive)
            if outcome_error:
                failed += 1
                errors.append(f"Row {row.row_number} ({cleaned['username']}): {outcome_error}")
            else:
                successful += 1
        except ValidationError as exc:
            failed += 1
            msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            errors.append(f"Row {row.row_number} ({cleaned.get('username','')}): {msg}")
        except IntegrityError:
            failed += 1
            errors.append(f"Row {row.row_number} ({cleaned.get('username','')}): Could not import this record due to a conflict.")
        except Exception:
            failed += 1
            errors.append(f"Row {row.row_number} ({cleaned.get('username','')}): Unable to import this record.")

    batch.total_records = successful + failed
    batch.successful_records = successful
    batch.failed_records = failed
    batch.error_report = "\n".join(errors)
    batch.status = ImportBatch.Status.COMPLETED
    batch.save(update_fields=["status", "total_records", "successful_records", "failed_records", "error_report"])
    return batch, ""



def _import_one_row(cleaned, drive):
    """
    Create/assign a single student row.
    Existing users/profiles are never modified.
    New students receive an automatically generated
    temporary password.
    """

    username = cleaned["username"]
    email = cleaned["email"]

    existing_username = User.objects.filter(
        username__iexact=username
    ).first()

    existing_email = User.objects.filter(
        email__iexact=email
    ).first()

    # Resolve existing account safely.
    if (
        existing_username
        and existing_email
        and existing_username.pk != existing_email.pk
    ):
        return "Username and email belong to different accounts."

    existing_user = None

    if existing_username and existing_email:
        existing_user = existing_username

    elif existing_username:
        if (existing_username.email or "").lower() != email.lower():
            return "Username already belongs to a different account."

        existing_user = existing_username

    elif existing_email:
        if existing_email.username.lower() != username.lower():
            return "Email already belongs to a different account."

        existing_user = existing_email

    # Existing student account.
    if existing_user:

        if existing_user.role != User.Role.STUDENT:
            return "This account is not a student account."

        profile = getattr(
            existing_user,
            "student_profile",
            None
        )

        if profile is None:
            return "Existing account has no student profile. Contact admin review."

        # Never modify existing credentials or profile.
        assignment, created = DriveStudent.objects.get_or_create(
            drive=drive,
            student=profile
        )

        if not created:
            return "Student is already assigned to this drive."

        return ""

    # New student: generate temporary password.
    temporary_password = (
        username[:4] + cleaned["phone"][-4:]
    )

    user = User.objects.create_user(
        username=username,
        email=email,
        password=temporary_password,
        role=User.Role.STUDENT,
        must_change_password=True,
    )

    # Create student profile.
    profile = StudentProfile.objects.create(
        user=user,
        full_name=cleaned["name"],
        phone_number=cleaned["phone"],
        college_name=cleaned["college"],
        department=cleaned["department"],
        graduation_year=cleaned["graduation_year"],
    )

    # Assign student to recruitment drive.
    DriveStudent.objects.create(
        drive=drive,
        student=profile
    )

    return ""

def build_error_report_csv(batch: ImportBatch) -> str:
    """Return CSV content for failed rows (row number, username, reason)."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Row Number", "Username", "Reason"])
    for line in (batch.error_report or "").splitlines():
        line = line.strip()
        if not line:
            continue
        # Expected format: "Row 2 (username): reason" or "Row 2: reason"
        row_number = ""
        username = ""
        reason = line
        if line.lower().startswith("row "):
            try:
                prefix, rest = line.split(":", 1)
                reason = rest.strip()
                prefix = prefix.strip()[4:]  # after "Row "
                if "(" in prefix and prefix.endswith(")"):
                    row_number, uname = prefix.split("(", 1)
                    row_number = row_number.strip()
                    username = uname[:-1].strip()
                else:
                    row_number = prefix.strip()
            except ValueError:
                pass
        writer.writerow([row_number, username, reason])
    return output.getvalue()


def register_or_assign_student(*, drive, full_name, username, email, phone, password, college, department, graduation_year):
    """
    Manual admin registration. Creates a new student account when needed, or
    assigns an existing student to the selected drive. Never creates duplicates
    and never modifies existing student credentials/profile.
    Returns (profile, created_user, error_message).
    """
    full_name = (full_name or "").strip()
    username = (username or "").strip()
    email = (email or "").strip()
    phone = (phone or "").strip()
    password = password or ""
    college = (college or "").strip()
    department = (department or "").strip()

    if not all([full_name, username, email, phone, college, department, graduation_year]):
        return None, False, "All fields are required."

    if not _validate_email(email):
        return None, False, "Enter a valid email address."

    if not phone.isdigit() or len(phone) != 10:
        return None, False, "Phone number must contain exactly 10 digits."

    try:
        graduation_year = int(graduation_year)
    except (ValueError, TypeError):
        return None, False, "Graduation year must be a valid number."
    if not 2000 <= graduation_year <= 2100:
        return None, False, "Graduation year must be between 2000 and 2100."

    cleaned = {
        "name": full_name,
        "username": username,
        "email": email,
        "phone": phone,
        "password": password,
        "college": college,
        "department": department,
        "graduation_year": graduation_year,
    }

    conflict = _check_db_conflicts(cleaned, drive)
    if conflict:
        return None, False, conflict

    existing_username = User.objects.filter(username__iexact=username).first()
    existing_email = User.objects.filter(email__iexact=email).first()
    existing_user = existing_username or existing_email
    if existing_username and existing_email and existing_username.pk == existing_email.pk:
        existing_user = existing_username

    try:
        with transaction.atomic():
            if existing_user:
                profile = existing_user.student_profile
                DriveStudent.objects.create(drive=drive, student=profile)
                return profile, False, ""

            if not password:
                return None, False, "Password is required for a new student account."
            validate_password(password)
            user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                role=User.Role.STUDENT,
            )
            profile = StudentProfile.objects.create(
                user=user,
                full_name=full_name,
                phone_number=phone,
                college_name=college,
                department=department,
                graduation_year=graduation_year,
            )
            DriveStudent.objects.create(drive=drive, student=profile)
            return profile, True, ""
    except ValidationError as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return None, False, msg
    except IntegrityError:
        return None, False, "Could not save this record due to a conflict. Please check the details."
