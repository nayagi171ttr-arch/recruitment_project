from io import BytesIO
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from accounts.models import User
from recruitment.models import DriveStudent, ImportBatch, RecruitmentDrive
from students.models import StudentProfile


def make_xlsx(rows, headers=None):
    wb = Workbook()
    ws = wb.active
    ws.append(headers or ["Name", "Username", "Email", "Phone", "Password", "College", "Department", "Graduation Year"])
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def upload_file(content, name="students.xlsx"):
    return SimpleUploadedFile(name, content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@override_settings(MEDIA_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_media")
class RecruitmentImportTests(TestCase):
    def setUp(self):
        UserModel = get_user_model()
        self.admin = UserModel.objects.create_user(username="admin1", password="AdminPass123!", role=User.Role.ADMIN)
        self.student_user = UserModel.objects.create_user(username="student1", password="StudPass123!", role=User.Role.STUDENT)
        self.drive_a = RecruitmentDrive.objects.create(
            drive_name="Python Drive", job_role="Python Developer", start_date="2026-01-01", end_date="2026-02-01", status=RecruitmentDrive.Status.ACTIVE
        )
        self.drive_b = RecruitmentDrive.objects.create(
            drive_name="Django Drive", job_role="Django Developer", start_date="2026-02-01", end_date="2026-03-01", status=RecruitmentDrive.Status.ACTIVE
        )
        self.drive_draft = RecruitmentDrive.objects.create(
            drive_name="Draft Drive", job_role="QA", start_date="2026-03-01", end_date="2026-04-01", status=RecruitmentDrive.Status.DRAFT
        )

    def login_admin(self):
        self.client.force_login(self.admin)

    def test_upload_preview_confirm_creates_students_and_assigns_drive(self):
        self.login_admin()
        content = make_xlsx([
            ["Alice One", "alice1", "alice@example.com", "9876543210", "Passw0rd!123", "ABC College", "CSE", 2025],
            ["Bob Two", "bob2", "bob@example.com", "9876543211", "Passw0rd!123", "ABC College", "ECE", 2024],
        ])
        resp = self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        self.assertEqual(resp.status_code, 302)
        batch = ImportBatch.objects.get()
        self.assertEqual(batch.status, ImportBatch.Status.PROCESSING)

        preview = self.client.get(reverse("recruitment:preview_import", args=[batch.id]))
        self.assertContains(preview, "Validation Preview")
        self.assertContains(preview, "Alice One")
        self.assertContains(preview, "Valid Rows")
        self.assertContains(preview, "Recruitment Drive Status")
        self.assertContains(preview, "Import Batch Status")

        confirm = self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        self.assertEqual(confirm.status_code, 302)
        batch.refresh_from_db()
        self.drive_a.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        self.assertEqual(batch.total_records, 2)
        self.assertEqual(batch.successful_records, 2)
        self.assertEqual(batch.failed_records, 0)
        self.assertEqual(self.drive_a.status, RecruitmentDrive.Status.ACTIVE)  # drive status unchanged
        self.assertTrue(User.objects.filter(username="AliceOne", role=User.Role.STUDENT).exists())
        self.assertTrue(StudentProfile.objects.filter(user__username="AliceOne", full_name="Alice One").exists())
        self.assertEqual(DriveStudent.objects.filter(drive=self.drive_a).count(), 2)

    def test_invalid_rows_reported_and_valid_rows_imported(self):
        self.login_admin()
        content = make_xlsx([
            ["Good User", "good1", "good@example.com", "9876543210", "Passw0rd!123", "ABC", "CSE", 2025],
            ["", "bad1", "bad@example.com", "123", "Passw0rd!123", "ABC", "CSE", 2025],
        ])
        resp = self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        batch.refresh_from_db()
        self.assertEqual(batch.successful_records, 1)
        self.assertEqual(batch.failed_records, 1)
        self.assertIn("Row 3", batch.error_report)
        self.assertTrue(User.objects.filter(username="GoodUser").exists())
        self.assertFalse(User.objects.filter(username="bad1").exists())

    def test_existing_student_assigned_to_other_drive_without_duplicate_or_overwrite(self):
        existing = User.objects.create_user(username="ExistOne", email="exist1@example.com", password="OrigPass123!", role=User.Role.STUDENT)
        profile = StudentProfile.objects.create(user=existing, full_name="Exist One", phone_number="9999999999", college_name="Old College", department="Old", graduation_year=2023)
        DriveStudent.objects.create(drive=self.drive_a, student=profile)

        self.login_admin()
        content = make_xlsx([
            ["Exist One", "exist1", "exist1@example.com", "9999999999", "DifferentPass!123", "New College", "NewDept", 2026],
        ])
        resp = self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_b.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        batch.refresh_from_db()
        self.assertEqual(batch.successful_records, 1)
        self.assertEqual(User.objects.filter(username="ExistOne").count(), 1)
        profile.refresh_from_db()
        existing.refresh_from_db()
        self.assertEqual(profile.full_name, "Exist One")
        self.assertEqual(profile.college_name, "Old College")
        self.assertTrue(existing.check_password("OrigPass123!"))
        self.assertTrue(DriveStudent.objects.filter(drive=self.drive_b, student=profile).exists())

    def test_same_drive_duplicate_is_reported(self):
        existing = User.objects.create_user(username="dup1", email="dup1@example.com", password="OrigPass123!", role=User.Role.STUDENT)
        profile = StudentProfile.objects.create(user=existing, full_name="Dup One", phone_number="9999999999", college_name="C", department="D", graduation_year=2024)
        DriveStudent.objects.create(drive=self.drive_a, student=profile)

        self.login_admin()
        content = make_xlsx([
            ["Dup One", "dup1", "dup1@example.com", "9999999999", "OrigPass123!", "C", "D", 2024],
        ])
        self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        batch.refresh_from_db()
        self.assertEqual(batch.failed_records, 1)
        self.assertIn("already assigned", batch.error_report.lower())

    def test_conflicting_username_email_reported(self):
        User.objects.create_user(username="usera", email="a@example.com", password="OrigPass123!", role=User.Role.STUDENT)
        StudentProfile.objects.create(user=User.objects.get(username="usera"), full_name="A", phone_number="9999999991", college_name="C", department="D", graduation_year=2024)
        User.objects.create_user(username="userb", email="b@example.com", password="OrigPass123!", role=User.Role.STUDENT)
        StudentProfile.objects.create(user=User.objects.get(username="userb"), full_name="B", phone_number="9999999992", college_name="C", department="D", graduation_year=2024)

        self.login_admin()
        content = make_xlsx([
            ["Mismatch", "usera", "b@example.com", "9999999993", "Passw0rd!123", "C", "D", 2024],
        ])
        self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        batch.refresh_from_db()
        self.assertEqual(batch.failed_records, 1)
        self.assertIn("different accounts", batch.error_report.lower())

    def test_unauthorized_and_student_blocked(self):
        url = reverse("recruitment:upload_students")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp.url)

        self.client.force_login(self.student_user)
        resp2 = self.client.get(url)
        self.assertEqual(resp2.status_code, 302)

    def test_manual_registration_creates_and_assigns_existing(self):
        self.login_admin()
        resp = self.client.post(reverse("recruitment:register_student"), {
            "drive": self.drive_a.id, "full_name": "Manual One", "username": "manual1", "email": "manual1@example.com",
            "phone": "9876543210", "password": "Passw0rd!123", "college_name": "College", "department": "CSE", "graduation_year": 2025,
        })
        self.assertEqual(resp.status_code, 302)
        profile = StudentProfile.objects.get(user__username="manual1")
        self.assertTrue(DriveStudent.objects.filter(drive=self.drive_a, student=profile).exists())

        resp2 = self.client.post(reverse("recruitment:register_student"), {
            "drive": self.drive_b.id, "full_name": "Manual One", "username": "manual1", "email": "manual1@example.com",
            "phone": "9876543210", "password": "", "college_name": "College", "department": "CSE", "graduation_year": 2025,
        })
        self.assertEqual(resp2.status_code, 302)
        self.assertEqual(User.objects.filter(username="manual1").count(), 1)
        self.assertTrue(DriveStudent.objects.filter(drive=self.drive_b, student=profile).exists())

    def test_manual_registration_shows_in_drive_roster_and_keeps_drive_status(self):
        self.login_admin()
        self.drive_draft.status = RecruitmentDrive.Status.DRAFT
        self.drive_draft.save(update_fields=["status"])
        resp = self.client.post(reverse("recruitment:register_student"), {
            "drive": self.drive_draft.id, "full_name": "Roster Stu", "username": "roster1", "email": "roster1@example.com",
            "phone": "9876543210", "password": "Passw0rd!123", "college_name": "College", "department": "CSE", "graduation_year": 2025,
        })
        self.assertEqual(resp.status_code, 302)
        self.assertIn(f"/drives/{self.drive_draft.id}/students/", resp.url)
        roster = self.client.get(reverse("recruitment:drive_students", args=[self.drive_draft.id]))
        self.assertContains(roster, "Roster Stu")
        self.assertContains(roster, "roster1")
        self.drive_draft.refresh_from_db()
        self.assertEqual(self.drive_draft.status, RecruitmentDrive.Status.DRAFT)

    def test_error_report_download(self):
        self.login_admin()
        content = make_xlsx([
            ["", "bad1", "bad@example.com", "123", "Passw0rd!123", "ABC", "CSE", 2025],
        ])
        self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        resp = self.client.get(reverse("recruitment:download_error_report", args=[batch.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp["Content-Type"])
        self.assertIn("Row Number", resp.content.decode("utf-8"))

    def test_double_confirm_does_not_duplicate(self):
        self.login_admin()
        content = make_xlsx([["Alice One", "alice9", "alice9@example.com", "9876543210", "Passw0rd!123", "ABC College", "CSE", 2025]])
        self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        batch.refresh_from_db()
        self.assertEqual(batch.successful_records, 1)
        self.assertEqual(DriveStudent.objects.filter(drive=self.drive_a).count(), 1)

    def test_draft_drive_allowed_for_initial_import_and_manual_registration(self):
        self.login_admin()
        content = make_xlsx([["Draft Stu", "draft1", "draft1@example.com", "9876543210", "Passw0rd!123", "ABC College", "CSE", 2025]])
        resp = self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_draft.id, "excel_file": upload_file(content)})
        self.assertEqual(resp.status_code, 302)
        batch = ImportBatch.objects.get(drive=self.drive_draft)
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})
        batch.refresh_from_db()
        self.drive_draft.refresh_from_db()
        self.assertEqual(batch.successful_records, 1)
        self.assertEqual(self.drive_draft.status, RecruitmentDrive.Status.DRAFT)

        # manual add also allowed while draft
        resp2 = self.client.post(reverse("recruitment:register_student"), {
            "drive": self.drive_draft.id, "full_name": "Draft Two", "username": "draft2", "email": "draft2@example.com",
            "phone": "9876543211", "password": "Passw0rd!123", "college_name": "College", "department": "CSE", "graduation_year": 2025,
        })
        self.assertEqual(resp2.status_code, 302)
        self.assertTrue(DriveStudent.objects.filter(drive=self.drive_draft, student__user__username="draft2").exists())

    def test_completed_drive_cannot_accept_manual_registration(self):
        self.login_admin()
        self.drive_a.status = RecruitmentDrive.Status.COMPLETED
        self.drive_a.save(update_fields=["status"])
        resp = self.client.post(reverse("recruitment:register_student"), {
            "drive": self.drive_a.id, "full_name": "Late Stu", "username": "late1", "email": "late1@example.com",
            "phone": "9876543210", "password": "Passw0rd!123", "college_name": "College", "department": "CSE", "graduation_year": 2025,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="late1").exists())

    def test_second_excel_upload_blocked_after_initial_import_completed(self):
        self.login_admin()
        content = make_xlsx([["First Stu", "first1", "first1@example.com", "9876543210", "Passw0rd!123", "ABC College", "CSE", 2025]])
        self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content)})
        batch = ImportBatch.objects.get()
        self.client.post(reverse("recruitment:confirm_import", args=[batch.id]), {"batch_id": batch.id, "confirm": "on"})

        content2 = make_xlsx([["Second Stu", "second1", "second1@example.com", "9876543212", "Passw0rd!123", "ABC College", "CSE", 2025]])
        resp = self.client.post(reverse("recruitment:upload_students"), {"drive": self.drive_a.id, "excel_file": upload_file(content2)})
        self.assertEqual(resp.status_code, 200)  # form error, not redirect
        self.assertContains(resp, "Initial Excel import for this drive is already completed")
        self.assertFalse(User.objects.filter(username="second1").exists())
        self.assertEqual(ImportBatch.objects.filter(drive=self.drive_a).count(), 1)

    def test_drive_status_changes_only_by_explicit_admin_action(self):
        self.login_admin()
        # start recruitment/test -> ACTIVE
        resp = self.client.post(reverse("recruitment:update_drive_status", args=[self.drive_draft.id]), {"status": "ACTIVE"})
        self.assertEqual(resp.status_code, 302)
        self.drive_draft.refresh_from_db()
        self.assertEqual(self.drive_draft.status, RecruitmentDrive.Status.ACTIVE)

        # complete only by explicit admin action
        resp2 = self.client.post(reverse("recruitment:update_drive_status", args=[self.drive_draft.id]), {"status": "COMPLETED"})
        self.assertEqual(resp2.status_code, 302)
        self.drive_draft.refresh_from_db()
        self.assertEqual(self.drive_draft.status, RecruitmentDrive.Status.COMPLETED)

        # importing should not be possible now / but also should not auto-change anything; ensure no auto-change on confirm
        self.drive_b.refresh_from_db()
        self.assertEqual(self.drive_b.status, RecruitmentDrive.Status.ACTIVE)

    def test_non_admin_cannot_change_drive_status(self):
        self.client.force_login(self.student_user)
        resp = self.client.post(reverse("recruitment:update_drive_status", args=[self.drive_a.id]), {"status": "COMPLETED"})
        self.assertEqual(resp.status_code, 302)
        self.drive_a.refresh_from_db()
        self.assertEqual(self.drive_a.status, RecruitmentDrive.Status.ACTIVE)
