import json
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import User
from recruitment.models import DriveStudent, RecruitmentDrive

from .forms import AssessmentSetupForm, QuestionVerifyForm
from .models import Assessment, AttemptAnswer, Question, QuestionOption, TestAttempt
from .services import (
    AnswerKeyValidationError,
    QuestionPaperValidationError,
    apply_extracted_assessment,
    auto_submit_expired_attempts,
    build_results_rows,
    get_or_create_attempt_for_student,
    parse_answer_key_pdf,
    parse_question_paper_pdf,
    publish_assessment,
    save_attempt_answers,
    submit_and_evaluate_attempt,
)


def _is_admin(user):
    return user.is_authenticated and (user.is_superuser or getattr(user, "role", None) == User.Role.ADMIN)


def admin_required(view_func):
    @login_required
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not _is_admin(request.user):
            messages.error(request, "You do not have permission to access this page.")
            return redirect("login")
        return view_func(request, *args, **kwargs)
    return _wrapped


def _is_student(user):
    return user.is_authenticated and getattr(user, "role", None) == User.Role.STUDENT


def student_required(view_func):
    @login_required
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not _is_student(request.user):
            messages.error(request, "Student access required.")
            return redirect("login")
        return view_func(request, *args, **kwargs)
    return _wrapped


def student_required_json(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required."}, status=401)
        if not _is_student(request.user):
            return JsonResponse({"ok": False, "error": "Student access required."}, status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped


def _json_body(request):
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return None


def _set_manage_drive_field(form, drive):
    form.fields["drive"].queryset = RecruitmentDrive.objects.filter(pk=drive.pk)
    form.fields["drive"].initial = drive


def _assessment_has_submissions(assessment):
    return assessment.attempts.exclude(status=TestAttempt.Status.IN_PROGRESS).exists()


def _assessment_has_in_progress(assessment):
    return assessment.attempts.filter(status=TestAttempt.Status.IN_PROGRESS).exists()


# ------------------- Admin views -------------------

@admin_required
@require_GET
def assessment_list(request):
    drives = RecruitmentDrive.objects.order_by("-created_at").select_related("assessment")
    rows = []
    for drive in drives:
        assessment = getattr(drive, "assessment", None)
        rows.append({
            "drive": drive,
            "assessment": assessment,
            "eligible_count": DriveStudent.objects.filter(drive=drive).count(),
        })
    return render(request, "assessments/assessment_list.html", {"rows": rows})


@admin_required
@require_http_methods(["GET", "POST"])
def assessment_manage(request, drive_id):
    drive = get_object_or_404(RecruitmentDrive, pk=drive_id)
    assessment = getattr(drive, "assessment", None)

    if request.method == "POST":
        form = AssessmentSetupForm(request.POST, request.FILES, instance=assessment)
        _set_manage_drive_field(form, drive)
        if form.is_valid():
            obj = form.save(commit=False)
            obj.drive = drive
            if not obj.created_by_id:
                obj.created_by = request.user
            if assessment:
                obj.drive = assessment.drive

            replacing_key = "answer_key_file" in request.FILES
            replacing_paper = "question_paper" in request.FILES
            if assessment and (replacing_key or replacing_paper) and _assessment_has_submissions(assessment):
                if replacing_key:
                    form.add_error("answer_key_file", "Cannot replace files after attempts have been submitted/evaluated.")
                if replacing_paper:
                    form.add_error("question_paper", "Cannot replace files after attempts have been submitted/evaluated.")
            elif assessment and (replacing_key or replacing_paper) and assessment.status == Assessment.Status.ACTIVE and _assessment_has_in_progress(assessment):
                msg = "Cannot replace files while students have attempts in progress."
                if replacing_key:
                    form.add_error("answer_key_file", msg)
                if replacing_paper:
                    form.add_error("question_paper", msg)
            else:
                try:
                    with transaction.atomic():
                        obj.save()
                        # Re-extract when either file uploaded (use current stored files as needed)
                        if replacing_key or replacing_paper or (obj.question_paper and obj.answer_key_file and not obj.questions.exists()):
                            if not obj.question_paper or not obj.answer_key_file:
                                raise AnswerKeyValidationError("Both question paper PDF and answer key PDF are required for extraction.")
                            questions = parse_question_paper_pdf(obj.question_paper)
                            answer_rows = parse_answer_key_pdf(obj.answer_key_file)
                            apply_extracted_assessment(assessment=obj, questions=questions, answer_rows=answer_rows)
                        # Any content/config change before publish keeps it in draft; active stays active only if not re-extracted
                        if replacing_key or replacing_paper:
                            if obj.status != Assessment.Status.ACTIVE:
                                obj.status = Assessment.Status.DRAFT
                                obj.published_at = None
                                obj.started_at = None
                                obj.closed_at = None
                                obj.save(update_fields=["status", "published_at", "started_at", "closed_at", "updated_at"])
                except QuestionPaperValidationError as exc:
                    form.add_error("question_paper", str(exc))
                except AnswerKeyValidationError as exc:
                    form.add_error("answer_key_file", str(exc))
                else:
                    if obj.questions.exists():
                        messages.success(request, "Assessment saved. PDFs extracted. Review and verify questions before publishing.")
                        return redirect("assessments:verify", assessment_id=obj.id)
                    messages.success(request, "Assessment saved.")
                    return redirect("assessments:manage", drive_id=drive.id)
    else:
        form = AssessmentSetupForm(instance=assessment)
        _set_manage_drive_field(form, drive)

    context = {
        "drive": drive,
        "assessment": assessment,
        "form": form,
        "eligible_count": DriveStudent.objects.filter(drive=drive).count(),
    }
    return render(request, "assessments/assessment_manage.html", context)


@admin_required
@require_http_methods(["GET", "POST"])
def assessment_verify(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    questions = list(assessment.questions.prefetch_related("options").order_by("order", "question_number"))
    if not questions:
        messages.error(request, "No extracted questions found. Upload both PDFs first.")
        return redirect("assessments:manage", drive_id=assessment.drive_id)

    if request.method == "POST":
        action = request.POST.get("action")
        forms = []
        has_errors = False
        seen_numbers = set()
        for q in questions:
            prefix = f"q{q.id}"
            form = QuestionVerifyForm(request.POST, instance=q, prefix=prefix)
            forms.append((q, form))
            if not form.is_valid():
                has_errors = True
                continue
            qn = form.cleaned_data["question_number"]
            if qn in seen_numbers:
                form.add_error("question_number", "Duplicate question number.")
                has_errors = True
            seen_numbers.add(qn)

        if not has_errors:
            try:
                with transaction.atomic():
                    for q, form in forms:
                        obj = form.save(commit=False)
                        obj.assessment = assessment
                        obj.order = obj.question_number
                        obj.save()
                        for label in ["A", "B", "C", "D"]:
                            QuestionOption.objects.update_or_create(
                                question=obj,
                                label=label,
                                defaults={"text": form.cleaned_data[f"option_{label.lower()}"]},
                            )
                    # keep draft state when editing
                    if assessment.status == Assessment.Status.PUBLISHED:
                        assessment.status = Assessment.Status.DRAFT
                        assessment.published_at = None
                    assessment.extraction_report = ""
                    assessment.save(update_fields=["status", "published_at", "extraction_report", "updated_at"])

                    if action == "publish":
                        publish_assessment(assessment)
                        messages.success(request, "Assessment verified and published. Eligible students can now view the questions.")
                        return redirect("assessments:manage", drive_id=assessment.drive_id)
            except AnswerKeyValidationError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Changes saved. Review and publish when ready.")
                return redirect("assessments:verify", assessment_id=assessment.id)
        else:
            messages.error(request, "Please fix the highlighted errors before saving.")
    else:
        forms = []
        for q in questions:
            initial = {}
            for opt in q.options.all():
                initial[f"option_{opt.label.lower()}"] = opt.text
            forms.append((q, QuestionVerifyForm(instance=q, prefix=f"q{q.id}", initial=initial)))

    return render(request, "assessments/assessment_verify.html", {
        "assessment": assessment,
        "question_forms": forms,
    })


@admin_required
@require_POST
def assessment_publish(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    try:
        publish_assessment(assessment)
        messages.success(request, "Assessment published. Eligible students can now view the questions.")
    except AnswerKeyValidationError as exc:
        messages.error(request, str(exc))
        return redirect("assessments:verify", assessment_id=assessment.id)
    return redirect("assessments:manage", drive_id=assessment.drive_id)


@admin_required
@require_POST
def assessment_start(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    if assessment.status == Assessment.Status.CLOSED:
        messages.error(request, "Closed assessments cannot be started again.")
        return redirect("assessments:manage", drive_id=assessment.drive_id)
    if assessment.status not in {Assessment.Status.PUBLISHED, Assessment.Status.ACTIVE}:
        messages.error(request, "Publish and verify the assessment before starting it.")
        return redirect("assessments:manage", drive_id=assessment.drive_id)
    if not assessment.question_paper:
        messages.error(request, "Upload a question paper before starting the assessment.")
    elif not assessment.answer_key_file or assessment.total_questions == 0:
        messages.error(request, "Verify and publish an answer key before starting the assessment.")
    elif assessment.duration_minutes < 1:
        messages.error(request, "Duration must be at least 1 minute.")
    else:
        assessment.status = Assessment.Status.ACTIVE
        if not assessment.started_at:
            assessment.started_at = timezone.now()
        assessment.closed_at = None
        assessment.save(update_fields=["status", "started_at", "closed_at", "updated_at"])
        messages.success(request, "Assessment is now active for eligible students.")
    return redirect("assessments:manage", drive_id=assessment.drive_id)


@admin_required
@require_POST
def assessment_close(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    auto_submit_expired_attempts(assessment=assessment)
    if assessment.status != Assessment.Status.ACTIVE:
        messages.error(request, "Only active assessments can be closed.")
        return redirect("assessments:manage", drive_id=assessment.drive_id)
    if not assessment.can_close():
        messages.error(request, "Cannot close assessment while some students are still in progress.")
        return redirect("assessments:manage", drive_id=assessment.drive_id)
    assessment.status = Assessment.Status.CLOSED
    assessment.closed_at = timezone.now()
    assessment.save(update_fields=["status", "closed_at", "updated_at"])
    messages.success(request, "Assessment closed. Students who never started are marked as No Submission.")
    return redirect("assessments:manage", drive_id=assessment.drive_id)


@admin_required
@require_GET
def assessment_results(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    auto_submit_expired_attempts(assessment=assessment)
    rows = build_results_rows(assessment)
    summary = {
        "eligible": len(rows),
        "no_submission": sum(1 for r in rows if r["status"] == "NO_SUBMISSION"),
        "in_progress": sum(1 for r in rows if r["status"] == TestAttempt.Status.IN_PROGRESS),
        "evaluated": sum(1 for r in rows if r["status"] == TestAttempt.Status.EVALUATED),
    }
    return render(request, "assessments/assessment_results.html", {
        "assessment": assessment,
        "rows": rows,
        "summary": summary,
    })


@admin_required
@require_GET
def attempt_detail(request, attempt_id):
    attempt = get_object_or_404(
        TestAttempt.objects.select_related("assessment", "assessment__drive", "drive_student", "drive_student__student", "drive_student__student__user"),
        pk=attempt_id,
    )
    if attempt.status == TestAttempt.Status.IN_PROGRESS and timezone.now() >= attempt.deadline_at:
        attempt, _ = submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
    answers = list(AttemptAnswer.objects.filter(attempt=attempt).order_by("question_number"))
    return render(request, "assessments/attempt_detail.html", {"attempt": attempt, "answers": answers})


@admin_required
@require_GET
def download_question_paper_admin(request, assessment_id):
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    if not assessment.question_paper:
        raise Http404("Question paper not found.")
    return FileResponse(assessment.question_paper.open("rb"), as_attachment=False, filename=assessment.question_paper.name.rsplit("/", 1)[-1])


@admin_required
@require_GET
def download_answer_key_admin(request, assessment_id):
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    if not assessment.answer_key_file:
        raise Http404("Answer key not found.")
    return FileResponse(assessment.answer_key_file.open("rb"), as_attachment=True, filename=assessment.answer_key_file.name.rsplit("/", 1)[-1])


# ------------------- Student views/APIs (read-only question view + existing attempt APIs) -------------------

def _get_student_drive_student(request, assessment):
    profile = getattr(request.user, "student_profile", None)
    if not profile:
        return None, JsonResponse({"ok": False, "error": "Student profile not found."}, status=403)
    ds = DriveStudent.objects.filter(drive=assessment.drive, student=profile).select_related("student", "drive").first()
    if not ds:
        return None, JsonResponse({"ok": False, "error": "You are not assigned to this drive."}, status=403)
    return ds, None


def _student_questions_payload(assessment):
    questions = []

    for q in assessment.questions.select_related("category").prefetch_related("options").order_by("order", "question_number"):
        questions.append({
            "question_number": q.question_number,
            "category_id": q.category_id,
            "category": q.category.name if q.category else "Uncategorized",
            "text": q.text,
            "options": [
                {
                    "label": o.label,
                    "text": o.text
                }
                for o in q.options.all()
            ],
        })

    return questions

@student_required
@require_GET
def student_assessment_questions(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    if assessment.status not in {Assessment.Status.PUBLISHED, Assessment.Status.ACTIVE}:
        messages.error(request, "This assessment is not available.")
        return redirect("login")
    profile = getattr(request.user, "student_profile", None)
    if not profile or not DriveStudent.objects.filter(drive=assessment.drive, student=profile).exists():
        messages.error(request, "You are not assigned to this drive.")
        return redirect("login")
    return render(request, "assessments/student_questions.html", {
        "assessment": assessment,
        "questions": _student_questions_payload(assessment),
    })


@student_required_json
@require_GET
def api_assessment_questions(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    if assessment.status not in {Assessment.Status.PUBLISHED, Assessment.Status.ACTIVE}:
        return JsonResponse({"ok": False, "error": "Assessment is not available."}, status=403)
    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err
    return JsonResponse({
        "ok": True,
        "assessment_id": assessment.id,
        "drive_name": assessment.drive.drive_name,
        "title": assessment.title or assessment.drive.drive_name,
        "duration_minutes": assessment.duration_minutes,
        "status": assessment.status,
        "questions": _student_questions_payload(assessment),
    })


@student_required_json
@require_GET
def api_available_assessments(request):
    profile = getattr(request.user, "student_profile", None)
    if not profile:
        return JsonResponse({"ok": False, "error": "Student profile not found."}, status=403)
    drive_students = DriveStudent.objects.filter(student=profile).select_related("drive", "drive__assessment")
    now = timezone.now()
    items = []
    for ds in drive_students:
        assessment = getattr(ds.drive, "assessment", None)
        if not assessment or assessment.status not in {Assessment.Status.PUBLISHED, Assessment.Status.ACTIVE}:
            continue
        attempt = TestAttempt.objects.filter(assessment=assessment, drive_student=ds).first()
        # Expire on access (server-side enforcement)
        if attempt and attempt.status == TestAttempt.Status.IN_PROGRESS and now >= attempt.deadline_at:
            attempt, _ = submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
        deadline = attempt.deadline_at.isoformat() if attempt else None
        items.append({
            "assessment_id": assessment.id,
            "drive_id": ds.drive_id,
            "drive_name": ds.drive.drive_name,
            "title": assessment.title or assessment.drive.drive_name,
            "duration_minutes": assessment.duration_minutes,
            "assessment_status": assessment.status,
            "attempt_status": attempt.status if attempt else "NOT_STARTED",
            "started_at": attempt.started_at.isoformat() if attempt and attempt.started_at else None,
            "deadline_at": deadline,
            "submitted_at": attempt.submitted_at.isoformat() if attempt and attempt.submitted_at else None,
            "server_now": now.isoformat(),
            "questions_url": request.build_absolute_uri(f"/api/assessments/{assessment.id}/questions/"),
        })
    return JsonResponse({"ok": True, "assessments": items})


@student_required_json
@require_POST
def api_start_assessment(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    if assessment.status != Assessment.Status.ACTIVE:
        return JsonResponse({"ok": False, "error": "Assessment is not active."}, status=400)
    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err
    attempt, _created = get_or_create_attempt_for_student(assessment=assessment, drive_student=ds)
    if attempt.status == TestAttempt.Status.IN_PROGRESS and timezone.now() >= attempt.deadline_at:
        attempt, _ = submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
    return JsonResponse({
        "ok": True,
        "attempt_id": attempt.id,
        "assessment_id": assessment.id,
        "status": attempt.status,
        "started_at": attempt.started_at.isoformat(),
        "deadline_at": attempt.deadline_at.isoformat(),
        "duration_minutes": assessment.duration_minutes,
        "server_now": timezone.now().isoformat(),
        "question_paper_url": request.build_absolute_uri(f"/api/assessments/{assessment.id}/paper/"),
    })


@student_required_json
@require_GET
def api_get_paper(request, assessment_id):
    assessment = get_object_or_404(Assessment, pk=assessment_id)
    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err
    attempt = TestAttempt.objects.filter(assessment=assessment, drive_student=ds).first()
    if assessment.status != Assessment.Status.ACTIVE and not (attempt and attempt.is_submitted):
        return JsonResponse({"ok": False, "error": "Assessment is not active."}, status=403)
    if not attempt:
        return JsonResponse({"ok": False, "error": "Start the assessment before accessing the question paper."}, status=403)
    if attempt.status == TestAttempt.Status.IN_PROGRESS and timezone.now() >= attempt.deadline_at:
        attempt, _ = submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
        return JsonResponse({"ok": False, "error": "Time expired. Attempt was auto-submitted.", "status": attempt.status}, status=409)
    if not assessment.question_paper:
        raise Http404("Question paper not found.")
    return FileResponse(assessment.question_paper.open("rb"), as_attachment=False, filename=assessment.question_paper.name.rsplit("/", 1)[-1])


@student_required_json
@require_POST
def api_save_answers(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err
    attempt = TestAttempt.objects.filter(assessment=assessment, drive_student=ds).first()
    if not attempt:
        return JsonResponse({"ok": False, "error": "Attempt not started."}, status=400)
    if attempt.status != TestAttempt.Status.IN_PROGRESS:
        return JsonResponse({"ok": False, "error": "Attempt is already submitted."}, status=400)
    if timezone.now() >= attempt.deadline_at:
        submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
        return JsonResponse({"ok": False, "error": "Time expired. Attempt was auto-submitted.", "status": "AUTO_SUBMITTED"}, status=409)

    payload = _json_body(request)
    if payload is None:
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)
    answers = payload.get("answers", [])
    ok, msg = save_attempt_answers(attempt=attempt, answers_payload=answers)
    if not ok:
        status = 409 if "expired" in msg.lower() else 400
        return JsonResponse({"ok": False, "error": msg}, status=status)
    return JsonResponse({"ok": True, "saved": True, "server_now": timezone.now().isoformat(), "deadline_at": attempt.deadline_at.isoformat()})


@student_required_json
@require_POST
def api_submit_assessment(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err
    attempt = TestAttempt.objects.filter(assessment=assessment, drive_student=ds).first()
    if not attempt:
        return JsonResponse({"ok": False, "error": "Attempt not started."}, status=400)

    payload = _json_body(request)
    if payload is None:
        payload = {}
    requested_mode = (payload.get("mode") or "manual").strip().lower()
    mode = TestAttempt.SubmissionMode.AUTO if requested_mode == "auto" else TestAttempt.SubmissionMode.MANUAL

    if timezone.now() >= attempt.deadline_at:
        mode = TestAttempt.SubmissionMode.AUTO

    evaluated, _changed = submit_and_evaluate_attempt(attempt=attempt, mode=mode, answers_payload=payload.get("answers"))
    return JsonResponse({
        "ok": True,
        "attempt_id": evaluated.id,
        "status": evaluated.status,
        "submitted_at": evaluated.submitted_at.isoformat() if evaluated.submitted_at else None,
        "message": "Submission received.",
    })


@student_required_json
@require_GET
def api_attempt_status(request, assessment_id):
    assessment = get_object_or_404(Assessment.objects.select_related("drive"), pk=assessment_id)
    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err
    attempt = TestAttempt.objects.filter(assessment=assessment, drive_student=ds).first()
    if not attempt:
        return JsonResponse({"ok": True, "assessment_id": assessment.id, "status": "NOT_STARTED", "server_now": timezone.now().isoformat()})
    if attempt.status == TestAttempt.Status.IN_PROGRESS and timezone.now() >= attempt.deadline_at:
        attempt, _ = submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
    return JsonResponse({
        "ok": True,
        "assessment_id": assessment.id,
        "attempt_id": attempt.id,
        "status": attempt.status,
        "started_at": attempt.started_at.isoformat() if attempt.started_at else None,
        "deadline_at": attempt.deadline_at.isoformat(),
        "submitted_at": attempt.submitted_at.isoformat() if attempt.submitted_at else None,
        "server_now": timezone.now().isoformat(),
    })


@student_required_json
@require_POST
def api_tab_switch_violation(request, assessment_id):
    assessment = get_object_or_404(Assessment, pk=assessment_id)

    ds, err = _get_student_drive_student(request, assessment)
    if err:
        return err

    payload = _json_body(request)
    if payload is None:
        return JsonResponse(
            {"ok": False, "error": "Invalid JSON payload."},
            status=400
        )

    with transaction.atomic():
        attempt = TestAttempt.objects.select_for_update().filter(
            assessment=assessment,
            drive_student=ds
        ).first()

        if not attempt:
            return JsonResponse(
                {"ok": False, "error": "Attempt not started."},
                status=400
            )

        if attempt.status != TestAttempt.Status.IN_PROGRESS:
            return JsonResponse({
                "ok": True,
                "terminated": True,
                "status": attempt.status,
                "message": "Assessment is already submitted."
            })

        attempt.tab_switch_count += 1
        attempt.save(update_fields=["tab_switch_count", "updated_at"])

        if (
            attempt.tab_switch_count >= 2
            or timezone.now() >= attempt.deadline_at
        ):
            evaluated, _ = submit_and_evaluate_attempt(
                attempt=attempt,
                mode=TestAttempt.SubmissionMode.AUTO,
                answers_payload=payload.get("answers")
            )

            return JsonResponse({
                "ok": True,
                "terminated": True,
                "tab_switch_count": attempt.tab_switch_count,
                "status": evaluated.status,
                "message": "Assessment automatically submitted."
            })

        return JsonResponse({
            "ok": True,
            "terminated": False,
            "tab_switch_count": attempt.tab_switch_count,
            "status": attempt.status,
            "message": "Warning: Do not switch tabs again."
        })