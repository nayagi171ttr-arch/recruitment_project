from decimal import Decimal
from io import BytesIO
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfWriter
from pypdf.annotations import FreeText

from accounts.models import User
from recruitment.models import DriveStudent, RecruitmentDrive
from students.models import StudentProfile
from .models import Assessment, TestAttempt, AttemptAnswer, Question
from .services import evaluate_attempt, parse_answer_key_pdf, publish_assessment


def make_text_pdf(lines):
    """Create a simple text-based PDF for parser tests."""
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    for line in lines:
        c.drawString(40, y, str(line))
        y -= 18
        if y < 40:
            c.showPage()
            y = 750
    c.save()
    return buf.getvalue()


def make_question_pdf():
    return make_text_pdf([
        "Python Programming - MCQ Assessment",
        "1. What keyword is used to define a function in Python?",
        "A. func",
        "B. def",
        "C. function",
        "D. define",
        "2. Which data type is mutable in Python?",
        "A. tuple",
        "B. string",
        "C. list",
        "D. int",
        "3. What is the result of 2 ** 3?",
        "A. 6",
        "B. 8",
        "C. 9",
        "D. 5",
    ])


def make_answer_key_pdf():
    return make_text_pdf([
        "Python Programming - MCQ Assessment",
        "Answer Key and Mark Allocation",
        "Total Questions: 3     Marks per Question: 1     Maximum Marks: 4.5",
        "Q.No.", "Correct Answer", "Marks", "Explanation",
        "1", "B. def", "1", "The def keyword starts a function definition.",
        "2", "C. list", "2.5", "A list can be modified after it is created.",
        "3", "B. 8", "1", "Exponentiation.",
    ])


def make_invalid_answer_key_pdf():
    return make_text_pdf([
        "Q.No.", "Correct Answer", "Marks",
        "1", "Z. nope", "1",
    ])


def make_scanned_like_pdf():
    # no extractable text
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    buf = BytesIO(); writer.write(buf); return buf.getvalue()


@override_settings(
    MEDIA_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_media",
    PRIVATE_MEDIA_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_private_media",
    PRIVATE_ANSWER_KEY_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_private_media/answer_keys",
    PRIVATE_QUESTION_PAPER_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_private_media/question_papers",
)
class AssessmentAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin1", password="AdminPass123!", role=User.Role.ADMIN)
        self.student1 = User.objects.create_user(username="stu1", password="Passw0rd!123", role=User.Role.STUDENT)
        self.student2 = User.objects.create_user(username="stu2", password="Passw0rd!123", role=User.Role.STUDENT)
        self.profile1 = StudentProfile.objects.create(user=self.student1, full_name="Stu One", phone_number="9999999991", college_name="C", department="D", graduation_year=2025)
        self.profile2 = StudentProfile.objects.create(user=self.student2, full_name="Stu Two", phone_number="9999999992", college_name="C", department="D", graduation_year=2025)
        self.drive = RecruitmentDrive.objects.create(drive_name="Drive A", job_role="Dev", start_date="2026-01-01", end_date="2026-02-01", status=RecruitmentDrive.Status.ACTIVE)
        self.ds1 = DriveStudent.objects.create(drive=self.drive, student=self.profile1)
        self.ds2 = DriveStudent.objects.create(drive=self.drive, student=self.profile2)
        self.client.force_login(self.admin)

    def _upload_pdfs(self):
        key = SimpleUploadedFile("key.pdf", make_answer_key_pdf(), content_type="application/pdf")
        paper = SimpleUploadedFile("paper.pdf", make_question_pdf(), content_type="application/pdf")
        resp = self.client.post(reverse("assessments:manage", args=[self.drive.id]), {
            "drive": self.drive.id,
            "title": "Python Test",
            "duration_minutes": 30,
            "question_paper": paper,
            "answer_key_file": key,
        })
        self.assertEqual(resp.status_code, 302)
        return Assessment.objects.get(drive=self.drive)

    def test_admin_upload_extracts_questions_and_key_from_pdf(self):
        assessment = self._upload_pdfs()
        self.assertEqual(assessment.status, Assessment.Status.DRAFT)
        self.assertEqual(assessment.total_questions, 3)
        self.assertEqual(assessment.total_marks, Decimal("4.50"))
        self.assertEqual(assessment.questions.count(), 3)
        self.assertEqual(assessment.answer_entries.count(), 3)
        q1 = Question.objects.get(assessment=assessment, question_number=1)
        self.assertEqual(q1.correct_option, "B")
        self.assertEqual(q1.options.count(), 4)

    def test_manage_page_shows_pdf_only(self):
        resp = self.client.get(reverse("assessments:manage", args=[self.drive.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'accept=".pdf"')
        self.assertNotContains(resp, '.xlsx')

    def test_invalid_answer_key_pdf_rejected(self):
        bad = SimpleUploadedFile("key.pdf", make_invalid_answer_key_pdf(), content_type="application/pdf")
        paper = SimpleUploadedFile("paper.pdf", make_question_pdf(), content_type="application/pdf")
        resp = self.client.post(reverse("assessments:manage", args=[self.drive.id]), {
            "drive": self.drive.id, "title": "T", "duration_minutes": 10,
            "question_paper": paper, "answer_key_file": bad,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "No answer key rows could be extracted")
        self.assertFalse(Assessment.objects.filter(drive=self.drive).exists())

    def test_scanned_pdf_rejected(self):
        bad = SimpleUploadedFile("key.pdf", make_scanned_like_pdf(), content_type="application/pdf")
        paper = SimpleUploadedFile("paper.pdf", make_question_pdf(), content_type="application/pdf")
        resp = self.client.post(reverse("assessments:manage", args=[self.drive.id]), {
            "drive": self.drive.id, "title": "T", "duration_minutes": 10,
            "question_paper": paper, "answer_key_file": bad,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "no extractable text")
        self.assertFalse(Assessment.objects.filter(drive=self.drive).exists())

    def test_verify_publish_and_start_flow(self):
        assessment = self._upload_pdfs()
        # publish via verify page
        q1 = Question.objects.get(assessment=assessment, question_number=1)
        q2 = Question.objects.get(assessment=assessment, question_number=2)
        q3 = Question.objects.get(assessment=assessment, question_number=3)
        data = {"action": "publish"}
        for q in [q1, q2, q3]:
            prefix = f"q{q.id}"
            data[f"{prefix}-question_number"] = q.question_number
            data[f"{prefix}-text"] = q.text
            data[f"{prefix}-correct_option"] = q.correct_option
            data[f"{prefix}-marks"] = str(q.marks)
            data[f"{prefix}-explanation"] = q.explanation
            for opt in q.options.all():
                data[f"{prefix}-option_{opt.label.lower()}"] = opt.text
        resp = self.client.post(reverse("assessments:verify", args=[assessment.id]), data)
        self.assertEqual(resp.status_code, 302)
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, Assessment.Status.PUBLISHED)
        self.assertEqual(assessment.answer_entries.count(), 3)

        # start (only from published)
        resp = self.client.post(reverse("assessments:start", args=[assessment.id]))
        self.assertEqual(resp.status_code, 302)
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, Assessment.Status.ACTIVE)

    def test_cannot_start_without_publish(self):
        assessment = self._upload_pdfs()
        resp = self.client.post(reverse("assessments:start", args=[assessment.id]))
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, Assessment.Status.DRAFT)

    def test_close_rules(self):
        assessment = self._upload_pdfs()
        publish_assessment(assessment)
        assessment.status = Assessment.Status.ACTIVE
        assessment.started_at = timezone.now()
        assessment.save(update_fields=["status", "started_at"])
        TestAttempt.objects.create(assessment=assessment, drive_student=self.ds1, started_at=timezone.now(), status=TestAttempt.Status.IN_PROGRESS)
        self.client.post(reverse("assessments:close", args=[assessment.id]))
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, Assessment.Status.ACTIVE)
        TestAttempt.objects.filter(assessment=assessment, drive_student=self.ds1).update(status=TestAttempt.Status.EVALUATED, submitted_at=timezone.now(), evaluated_at=timezone.now())
        self.client.post(reverse("assessments:close", args=[assessment.id]))
        assessment.refresh_from_db()
        self.assertEqual(assessment.status, Assessment.Status.CLOSED)

    def test_results_show_no_submission_and_evaluated(self):
        assessment = self._upload_pdfs()
        publish_assessment(assessment)
        attempt = TestAttempt.objects.create(assessment=assessment, drive_student=self.ds1, started_at=timezone.now() - timedelta(minutes=5), status=TestAttempt.Status.SUBMITTED, submitted_at=timezone.now(), total_marks=assessment.total_marks)
        AttemptAnswer.objects.create(attempt=attempt, question_number=1, selected_option='A')
        AttemptAnswer.objects.create(attempt=attempt, question_number=2, selected_option='D')
        evaluate_attempt(attempt=attempt)
        resp = self.client.get(reverse("assessments:results", args=[assessment.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Stu One")
        self.assertContains(resp, "Stu Two")
        self.assertContains(resp, "No Submission")
        self.assertContains(resp, "Evaluated")

    def test_admin_only_views_block_student(self):
        assessment = self._upload_pdfs()
        self.client.force_login(self.student1)
        resp = self.client.get(reverse("assessments:manage", args=[self.drive.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp.url)


@override_settings(
    MEDIA_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_media",
    PRIVATE_MEDIA_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_private_media",
    PRIVATE_ANSWER_KEY_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_private_media/answer_keys",
    PRIVATE_QUESTION_PAPER_ROOT="C:/Users/ranga/AppData/Local/Temp/opencode/test_private_media/question_papers",
)
class AssessmentApiTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin1", password="AdminPass123!", role=User.Role.ADMIN)
        self.student1 = User.objects.create_user(username="stu1", password="Passw0rd!123", role=User.Role.STUDENT)
        self.student2 = User.objects.create_user(username="stu2", password="Passw0rd!123", role=User.Role.STUDENT)
        self.profile1 = StudentProfile.objects.create(user=self.student1, full_name="Stu One", phone_number="9999999991", college_name="C", department="D", graduation_year=2025)
        self.profile2 = StudentProfile.objects.create(user=self.student2, full_name="Stu Two", phone_number="9999999992", college_name="C", department="D", graduation_year=2025)
        self.drive = RecruitmentDrive.objects.create(drive_name="Drive A", job_role="Dev", start_date="2026-01-01", end_date="2026-02-01", status=RecruitmentDrive.Status.ACTIVE)
        self.other_drive = RecruitmentDrive.objects.create(drive_name="Drive B", job_role="Dev", start_date="2026-01-01", end_date="2026-02-01", status=RecruitmentDrive.Status.ACTIVE)
        self.ds1 = DriveStudent.objects.create(drive=self.drive, student=self.profile1)
        self.ds_other = DriveStudent.objects.create(drive=self.other_drive, student=self.profile2)

        self.assessment = Assessment.objects.create(drive=self.drive, title='T', duration_minutes=30, status=Assessment.Status.PUBLISHED, created_by=self.admin)
        self.assessment.question_paper = SimpleUploadedFile('paper.pdf', make_question_pdf(), content_type='application/pdf')
        self.assessment.answer_key_file = SimpleUploadedFile('key.pdf', make_answer_key_pdf(), content_type='application/pdf')
        self.assessment.save()
        # extract + publish/sync
        from .services import parse_question_paper_pdf, parse_answer_key_pdf, apply_extracted_assessment, publish_assessment
        questions = parse_question_paper_pdf(self.assessment.question_paper)
        answers = parse_answer_key_pdf(self.assessment.answer_key_file)
        apply_extracted_assessment(assessment=self.assessment, questions=questions, answer_rows=answers)
        publish_assessment(self.assessment)
        self.assessment.status = Assessment.Status.ACTIVE
        self.assessment.started_at = timezone.now()
        self.assessment.save(update_fields=['status', 'started_at'])

    def test_student_can_view_questions_without_answers(self):
        self.client.force_login(self.student1)
        resp = self.client.get(reverse('assessments:api_questions', args=[self.assessment.id]))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertEqual(len(data['questions']), 3)
        body = resp.content.decode('utf-8').lower()
        self.assertIn('what keyword', body)
        self.assertNotIn('correct_option', body)
        self.assertNotIn('marks', body)
        self.assertNotIn('explanation', body)

    def test_student_start_save_submit_and_immediate_evaluation(self):
        self.client.force_login(self.student1)
        start = self.client.post(reverse('assessments:api_start', args=[self.assessment.id]))
        self.assertEqual(start.status_code, 200)
        data = start.json()
        attempt_id = data['attempt_id']
        save = self.client.post(reverse('assessments:api_save_answers', args=[self.assessment.id]), data='{"answers":[{"question_number":1,"selected_option":"B"},{"question_number":2,"selected_option":"X"}]}', content_type='application/json')
        self.assertEqual(save.status_code, 200)
        submit = self.client.post(reverse('assessments:api_submit', args=[self.assessment.id]), data='{"mode":"manual","answers":[{"question_number":2,"selected_option":"C"},{"question_number":3,"selected_option":"D"}]}', content_type='application/json')
        self.assertEqual(submit.status_code, 200)
        sdata = submit.json()
        self.assertEqual(sdata['status'], 'EVALUATED')
        self.assertNotIn('score_obtained', sdata)
        attempt = TestAttempt.objects.get(pk=attempt_id)
        self.assertEqual(attempt.score_obtained, Decimal('3.50')) # Q1 B correct 1, Q2 C correct 2.5, Q3 D wrong
        self.assertEqual(attempt.correct_count, 2)
        self.assertEqual(attempt.incorrect_count, 1)

    def test_expired_attempt_auto_submitted_and_evaluated_on_save(self):
        self.client.force_login(self.student1)
        start = self.client.post(reverse('assessments:api_start', args=[self.assessment.id]))
        attempt = TestAttempt.objects.get(pk=start.json()['attempt_id'])
        TestAttempt.objects.filter(pk=attempt.pk).update(started_at=timezone.now() - timedelta(minutes=31))
        resp = self.client.post(reverse('assessments:api_save_answers', args=[self.assessment.id]), data='{"answers":[{"question_number":1,"selected_option":"A"}]}', content_type='application/json')
        self.assertEqual(resp.status_code, 409)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, TestAttempt.Status.EVALUATED)
        self.assertEqual(attempt.submission_mode, TestAttempt.SubmissionMode.AUTO)
        self.assertEqual(attempt.unanswered_count, 3)

    def test_unassigned_student_cannot_access(self):
        self.client.force_login(self.student2)
        resp = self.client.post(reverse('assessments:api_start', args=[self.assessment.id]))
        self.assertEqual(resp.status_code, 403)
        resp2 = self.client.get(reverse('assessments:api_questions', args=[self.assessment.id]))
        self.assertEqual(resp2.status_code, 403)

    def test_answer_key_not_exposed_by_student_api(self):
        self.client.force_login(self.student1)
        self.client.post(reverse('assessments:api_start', args=[self.assessment.id]))
        resp = self.client.get(reverse('assessments:api_attempt_status', args=[self.assessment.id]))
        body = resp.content.decode('utf-8').lower()
        self.assertNotIn('correct_option', body)
        self.assertNotIn('answer_key', body)
        self.assertNotIn('marks_awarded', body)

    def test_duplicate_submit_is_idempotent(self):
        self.client.force_login(self.student1)
        self.client.post(reverse('assessments:api_start', args=[self.assessment.id]))
        self.client.post(reverse('assessments:api_submit', args=[self.assessment.id]), data='{"answers":[{"question_number":1,"selected_option":"B"}]}', content_type='application/json')
        resp = self.client.post(reverse('assessments:api_submit', args=[self.assessment.id]), data='{"answers":[{"question_number":1,"selected_option":"A"}]}', content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        attempt = TestAttempt.objects.get(assessment=self.assessment, drive_student=self.ds1)
        self.assertEqual(attempt.score_obtained, Decimal('1.00'))
