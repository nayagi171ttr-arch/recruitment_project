from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.db import transaction
from django.utils import timezone
from pypdf import PdfReader

from .models import AnswerKeyEntry, Assessment, AttemptAnswer, Question, QuestionOption, TestAttempt


REQUIRED_KEY_COLUMNS = ["question number", "correct option", "marks"]
ALLOWED_OPTIONS = {"A", "B", "C", "D"}


class AnswerKeyValidationError(ValueError):
    pass


class QuestionPaperValidationError(ValueError):
    pass


def _normalize(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _normalize_option(value):
    value = ("" if value is None else str(value)).strip().upper()
    if value == "":
        return ""
    m = re.match(r"^([A-D])\b", value)
    if m:
        return m.group(1)
    if value in ALLOWED_OPTIONS:
        return value
    return None


def _parse_decimal(raw, *, context):
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise AnswerKeyValidationError(f"{context}: Marks must be a valid number.")
    if val <= 0:
        raise AnswerKeyValidationError(f"{context}: Marks must be greater than 0.")
    return val.quantize(Decimal("0.01"))


def _extract_pdf_text(file_obj):
    try:
        if hasattr(file_obj, "open"):
            file_obj.open("rb")
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        data = file_obj.read()
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        reader = PdfReader(BytesIO(data))
        pages = []
        for page in reader.pages:
            pages.append((page.extract_text() or ""))
        return pages
    except Exception as exc:
        raise AnswerKeyValidationError("Unable to read the PDF file. Please upload a valid, text-based PDF.") from exc


def _extract_pdf_text_for_questions(file_obj):
    try:
        return _extract_pdf_text(file_obj)
    except AnswerKeyValidationError as exc:
        raise QuestionPaperValidationError(str(exc)) from exc


def parse_answer_key_pdf(file_obj):
    """Parse a text-based answer-key PDF. Returns list of dict rows."""
    pages = _extract_pdf_text(file_obj)
    text = "\n".join(pages)
    lines = [ln.strip() for ln in text.splitlines() if ln and ln.strip()]
    if not lines:
        raise AnswerKeyValidationError("The answer key PDF contains no extractable text. Scanned/image PDFs are not supported.")

    # Default marks from header like: "Marks per Question: 1"
    default_marks = None
    for ln in lines:
        m = re.search(r"marks\s*per\s*question\s*[:\-]?\s*(\d+(?:\.\d+)?)", ln, re.IGNORECASE)
        if m:
            try:
                default_marks = _parse_decimal(m.group(1), context="Header")
            except AnswerKeyValidationError:
                default_marks = None
            break

    parsed = []
    seen = set()
    i = 0
    # Pattern-based scan: look for question number line followed by option and marks.
    while i < len(lines):
        ln = lines[i]
        # stop before trailing note sections; but still allow parsing if questions appear
        if re.match(r"^(marking scheme|instructions?|note:)$", ln.strip(), re.IGNORECASE):
            i += 1
            continue
        if re.fullmatch(r"\d+", ln):
            qn = int(ln)
            if qn < 1:
                raise AnswerKeyValidationError(f"Question {qn}: Question Number must be >= 1.")
            # collect a small window after question number
            window = lines[i + 1:i + 6]
            opt = None
            marks = None
            explanation = ""
            # find option
            opt_idx = None
            for j, w in enumerate(window):
                mopt = re.match(r"^([A-D])(?:\b|[\).:\-])", w.strip(), re.IGNORECASE)
                if mopt:
                    opt = mopt.group(1).upper()
                    opt_idx = j
                    break
            # find marks (first numeric token line that is a valid decimal)
            marks_idx = None
            if opt_idx is not None:
                for j in range(opt_idx + 1, len(window)):
                    w = window[j]
                    if re.fullmatch(r"\d+(?:\.\d+)?", w):
                        marks = _parse_decimal(w, context=f"Question {qn}")
                        marks_idx = j
                        break
            if opt is None or marks is None:
                # maybe marks missing but default exists and next line is explanation/text
                if opt is not None and default_marks is not None:
                    marks = default_marks
                    # explanation is next non-marks line if any
                    if opt_idx is not None:
                        for j in range(opt_idx + 1, len(window)):
                            w = window[j]
                            if not re.fullmatch(r"\d+(?:\.\d+)?", w):
                                explanation = w
                                break
                else:
                    # Not a real question row (could be page number etc.) skip
                    i += 1
                    continue
            else:
                # explanation after marks
                for j in range((marks_idx or 0) + 1, len(window)):
                    w = window[j]
                    if w and not re.fullmatch(r"\d+", w) and not re.match(r"^[A-D](?:\b|[\).:\-])", w, re.IGNORECASE):
                        explanation = w
                        break

            if qn in seen:
                raise AnswerKeyValidationError(f"Duplicate Question Number {qn} found in the answer key PDF.")
            seen.add(qn)
            parsed.append({
                "question_number": qn,
                "correct_option": opt,
                "marks": marks,
                "explanation": explanation.strip(),
            })
            # advance past consumed window roughly
            advance = 1 + (marks_idx if marks_idx is not None else (opt_idx if opt_idx is not None else 1)) + 1
            i += max(2, advance)
            continue

        # Fallback single-line format: "1 A 2" or "1. A 2"
        mline = re.match(r"^(\d+)[\).\-:\s]+([A-D])(?:\b|[\).\-:\s]+)\s*(\d+(?:\.\d+)?)?$", ln, re.IGNORECASE)
        if mline:
            qn = int(mline.group(1))
            if qn in seen:
                raise AnswerKeyValidationError(f"Duplicate Question Number {qn} found in the answer key PDF.")
            opt = mline.group(2).upper()
            marks_raw = mline.group(3)
            if marks_raw is None:
                if default_marks is None:
                    i += 1
                    continue
                marks = default_marks
            else:
                marks = _parse_decimal(marks_raw, context=f"Question {qn}")
            seen.add(qn)
            parsed.append({"question_number": qn, "correct_option": opt, "marks": marks, "explanation": ""})
            i += 1
            continue

        i += 1

    if not parsed:
        raise AnswerKeyValidationError(
            "No answer key rows could be extracted from the PDF. Ensure it is a text-based PDF with question number, correct option (A-D), and marks."
        )

    parsed.sort(key=lambda x: x["question_number"])
    return parsed


def parse_question_paper_pdf(file_obj):
    """Parse a text-based question paper PDF into structured questions."""
    pages = _extract_pdf_text_for_questions(file_obj)
    text = "\n".join(pages)
    raw_lines = [ln.rstrip() for ln in text.splitlines()]
    lines = [ln.strip() for ln in raw_lines if ln and ln.strip()]
    if not lines:
        raise QuestionPaperValidationError("The question paper PDF contains no extractable text. Scanned/image PDFs are not supported.")

    questions = []
    current = None
    option_pattern = re.compile(r"^([A-D])[\).\-:]\s*(.*)$", re.IGNORECASE)
    q_pattern = re.compile(r"^(?:Q(?:uestion)?\s*)?(\d+)[\).\-:]\s*(.*)$", re.IGNORECASE)

    def flush_current():
        if current is not None:
            questions.append(current)

    for ln in lines:
        # skip common headers/footers
        if re.match(r"^(page\s+\d+(\s+of\s+\d+)?|total\s+questions\s*:|max(?:imum)?\s+marks\s*:|marks\s*per\s*question\s*:).*$", ln, re.IGNORECASE):
            continue
        mopt = option_pattern.match(ln)
        mq = q_pattern.match(ln)
        if mq and not option_pattern.match(ln):
            # avoid misreading option-only lines like "A. something" (already excluded) 
            # but also avoid lines like "2 + 2 = 4" by requiring question-like start; q_pattern is permissive so guard
            qn = int(mq.group(1))
            text_part = (mq.group(2) or "").strip()
            # Heuristic: treat as question start if it has text or we have seen no current question
            if text_part or current is None or qn == (current.get("question_number", -1) + 1) or len(questions) == 0:
                flush_current()
                current = {"question_number": qn, "text": text_part, "options": {"A": "", "B": "", "C": "", "D": ""}, "_last_opt": None}
                continue
        if current is None:
            # ignore preamble until first question
            continue
        if mopt:
            label = mopt.group(1).upper()
            opt_text = (mopt.group(2) or "").strip()
            current["options"][label] = ((current["options"].get(label, "") + " " + opt_text).strip() if current["options"].get(label) else opt_text)
            current["_last_opt"] = label
            continue
        # continuation line: append to last option if exists, else to question text
        last_opt = current.get("_last_opt")
        if last_opt and current["options"].get(last_opt):
            current["options"][last_opt] = (current["options"][last_opt] + " " + ln).strip()
        else:
            current["text"] = ((current["text"] + " " + ln).strip() if current.get("text") else ln)

    flush_current()

    if not questions:
        raise QuestionPaperValidationError("No questions could be extracted from the PDF. Ensure it is a text-based PDF with numbered questions and A-D options.")

    # normalize / validate structure
    seen = set()
    cleaned = []
    for q in questions:
        qn = q.get("question_number")
        if not isinstance(qn, int) or qn < 1:
            raise QuestionPaperValidationError("A question with an invalid question number was found.")
        if qn in seen:
            raise QuestionPaperValidationError(f"Duplicate Question Number {qn} found in the question paper PDF.")
        seen.add(qn)
        text_q = (q.get("text") or "").strip()
        options = {k: (v or "").strip() for k, v in (q.get("options") or {}).items()}
        missing_opts = [k for k in ["A", "B", "C", "D"] if not options.get(k)]
        if not text_q:
            raise QuestionPaperValidationError(f"Question {qn}: question text is missing.")
        if missing_opts:
            raise QuestionPaperValidationError(f"Question {qn}: missing option(s) {', '.join(missing_opts)}.")
        cleaned.append({"question_number": qn, "text": text_q, "options": options})

    cleaned.sort(key=lambda x: x["question_number"])
    return cleaned


def match_questions_with_answer_key(questions, answer_rows):
    """Match extracted questions and answer-key rows by question number."""
    q_map = {q["question_number"]: q for q in questions}
    a_map = {a["question_number"]: a for a in answer_rows}
    q_nums = set(q_map)
    a_nums = set(a_map)

    missing_in_key = sorted(q_nums - a_nums)
    missing_in_paper = sorted(a_nums - q_nums)
    matched_nums = sorted(q_nums & a_nums)
    errors = []
    if missing_in_key:
        errors.append(f"Answer key missing for question(s): {', '.join(map(str, missing_in_key))}.")
    if missing_in_paper:
        errors.append(f"Question paper missing question(s) present in answer key: {', '.join(map(str, missing_in_paper))}.")

    merged = []
    for qn in matched_nums:
        q = q_map[qn]
        a = a_map[qn]
        merged.append({
            "question_number": qn,
            "text": q["text"],
            "options": q["options"],
            "correct_option": a["correct_option"],
            "marks": a["marks"],
            "explanation": a.get("explanation", ""),
        })
    return {"merged": merged, "errors": errors, "missing_in_key": missing_in_key, "missing_in_paper": missing_in_paper}


@transaction.atomic
def apply_extracted_assessment(*, assessment: Assessment, questions, answer_rows):
    """Persist extracted questions/options and sync answer key entries (draft state)."""
    match = match_questions_with_answer_key(questions, answer_rows)
    if match["errors"]:
        raise AnswerKeyValidationError(" ".join(match["errors"]))

    # Replace draft extracted data
    assessment.questions.all().delete()
    assessment.answer_entries.all().delete()

    q_objs = []
    for row in match["merged"]:
        q_objs.append(Question(
            assessment=assessment,
            question_number=row["question_number"],
            text=row["text"],
            correct_option=row["correct_option"],
            marks=row["marks"],
            explanation=row.get("explanation", "") or "",
            order=row["question_number"],
        ))
    Question.objects.bulk_create(q_objs)
    created = {q.question_number: q for q in Question.objects.filter(assessment=assessment)}
    opt_objs = []
    for row in match["merged"]:
        q = created[row["question_number"]]
        for label in ["A", "B", "C", "D"]:
            opt_objs.append(QuestionOption(question=q, label=label, text=row["options"][label]))
    QuestionOption.objects.bulk_create(opt_objs)

    AnswerKeyEntry.objects.bulk_create([
        AnswerKeyEntry(
            assessment=assessment,
            question_number=row["question_number"],
            correct_option=row["correct_option"],
            marks=row["marks"],
        ) for row in match["merged"]
    ])

    assessment.total_questions = len(match["merged"])
    assessment.total_marks = sum((row["marks"] for row in match["merged"]), Decimal("0.00"))
    assessment.answer_key_uploaded_at = timezone.now()
    assessment.extracted_at = timezone.now()
    assessment.extraction_report = ""
    assessment.save(update_fields=[
        "total_questions", "total_marks", "answer_key_uploaded_at", "extracted_at", "extraction_report", "updated_at"
    ])
    return match["merged"]


@transaction.atomic
def publish_assessment(assessment: Assessment):
    """Validate verified questions and publish. Syncs AnswerKeyEntry (source of truth = Question)."""
    questions = list(assessment.questions.prefetch_related("options").order_by("order", "question_number"))
    if not questions:
        raise AnswerKeyValidationError("No extracted questions found. Upload and verify the PDFs before publishing.")

    seen = set()
    errors = []
    total = Decimal("0.00")
    for q in questions:
        if q.question_number in seen:
            errors.append(f"Duplicate question number {q.question_number}.")
        seen.add(q.question_number)
        if not (q.text or "").strip():
            errors.append(f"Question {q.question_number}: text is required.")
        if (q.correct_option or "").upper() not in ALLOWED_OPTIONS:
            errors.append(f"Question {q.question_number}: correct option must be A-D.")
        if q.marks is None or q.marks <= 0:
            errors.append(f"Question {q.question_number}: marks must be greater than 0.")
        opts = {o.label: (o.text or "").strip() for o in q.options.all()}
        missing = [l for l in ["A", "B", "C", "D"] if not opts.get(l)]
        if missing:
            errors.append(f"Question {q.question_number}: missing option(s) {', '.join(missing)}.")
        if (q.correct_option or "").upper() not in opts:
            errors.append(f"Question {q.question_number}: correct option must match an existing option.")
        total += (q.marks or Decimal("0.00"))

    if errors:
        raise AnswerKeyValidationError(" ".join(errors))

    # Sync answer key entries from questions (compat with evaluator)
    assessment.answer_entries.all().delete()
    AnswerKeyEntry.objects.bulk_create([
        AnswerKeyEntry(assessment=assessment, question_number=q.question_number, correct_option=q.correct_option.upper(), marks=q.marks)
        for q in questions
    ])
    assessment.total_questions = len(questions)
    assessment.total_marks = total.quantize(Decimal("0.00"))
    assessment.status = Assessment.Status.PUBLISHED
    assessment.published_at = timezone.now()
    assessment.answer_key_uploaded_at = assessment.answer_key_uploaded_at or timezone.now()
    assessment.extraction_report = ""
    assessment.save(update_fields=["total_questions", "total_marks", "status", "published_at", "answer_key_uploaded_at", "extraction_report", "updated_at"])
    return assessment


def get_or_create_attempt_for_student(*, assessment, drive_student):
    """Create an in-progress attempt on first start. Never reset an existing attempt."""
    attempt, created = TestAttempt.objects.get_or_create(
        assessment=assessment,
        drive_student=drive_student,
        defaults={
            "started_at": timezone.now(),
            "status": TestAttempt.Status.IN_PROGRESS,
            "total_marks": assessment.total_marks,
        },
    )
    return attempt, created


def _normalize_selected_option(value):
    value = ("" if value is None else str(value)).strip().upper()
    if value == "":
        return ""
    if value in ALLOWED_OPTIONS:
        return value
    return None


@transaction.atomic
def save_attempt_answers(*, attempt: TestAttempt, answers_payload):
    """Upsert selected answers for an in-progress attempt. Payload is list of {question_number, selected_option}."""
    if attempt.status != TestAttempt.Status.IN_PROGRESS:
        return False, "Attempt is not in progress."
    if timezone.now() >= attempt.deadline_at:
        return False, "Attempt time has expired."

    valid_questions = set(attempt.assessment.answer_entries.values_list("question_number", flat=True))
    if not isinstance(answers_payload, list):
        return False, "Invalid answers payload."

    for item in answers_payload:
        if not isinstance(item, dict):
            continue
        qn = item.get("question_number")
        try:
            qn = int(qn)
        except (TypeError, ValueError):
            continue
        if qn not in valid_questions:
            continue
        opt = _normalize_selected_option(item.get("selected_option"))
        if opt is None:
            continue
        AttemptAnswer.objects.update_or_create(
            attempt=attempt,
            question_number=qn,
            defaults={"selected_option": opt},
        )
    return True, ""


@transaction.atomic
def submit_and_evaluate_attempt(*, attempt: TestAttempt, mode: str, answers_payload=None):
    """Submit and immediately evaluate an attempt. Idempotent for already-submitted attempts."""
    locked = TestAttempt.objects.select_for_update().get(pk=attempt.pk)
    if locked.status in {TestAttempt.Status.SUBMITTED, TestAttempt.Status.AUTO_SUBMITTED, TestAttempt.Status.EVALUATED}:
        return locked, False

    if answers_payload:
        # best-effort save valid answers before final submit (ignore invalid rows)
        valid_questions = set(locked.assessment.answer_entries.values_list("question_number", flat=True))
        if isinstance(answers_payload, list):
            for item in answers_payload:
                if not isinstance(item, dict):
                    continue
                try:
                    qn = int(item.get("question_number"))
                except (TypeError, ValueError):
                    continue
                if qn not in valid_questions:
                    continue
                opt = _normalize_selected_option(item.get("selected_option"))
                if opt is None:
                    continue
                AttemptAnswer.objects.update_or_create(
                    attempt=locked, question_number=qn, defaults={"selected_option": opt}
                )

    now = timezone.now()
    is_auto = mode == TestAttempt.SubmissionMode.AUTO or now >= locked.deadline_at
    locked.status = TestAttempt.Status.AUTO_SUBMITTED if is_auto else TestAttempt.Status.SUBMITTED
    locked.submission_mode = TestAttempt.SubmissionMode.AUTO if is_auto else TestAttempt.SubmissionMode.MANUAL
    locked.submitted_at = now
    locked.save(update_fields=["status", "submission_mode", "submitted_at", "updated_at"])

    return evaluate_attempt(attempt=locked), True


@transaction.atomic
def evaluate_attempt(*, attempt: TestAttempt):
    """Evaluate attempt against private answer key. Idempotent if already evaluated."""
    locked = TestAttempt.objects.select_for_update().get(pk=attempt.pk)
    if locked.status == TestAttempt.Status.EVALUATED and locked.evaluated_at is not None:
        return locked

    key_entries = list(locked.assessment.answer_entries.all().order_by("question_number"))
    key_map = {e.question_number: e for e in key_entries}
    selected = {a.question_number: a for a in locked.answers.all()}

    correct = 0
    incorrect = 0
    unanswered = 0
    score = Decimal("0.00")

    for qn, entry in key_map.items():
        ans = selected.get(qn)
        selected_opt = (ans.selected_option or "").upper() if ans else ""
        if not selected_opt:
            is_correct = False
            marks_awarded = Decimal("0.00")
            unanswered += 1
        elif selected_opt == entry.correct_option:
            is_correct = True
            marks_awarded = entry.marks
            correct += 1
            score += entry.marks
        else:
            is_correct = False
            marks_awarded = Decimal("0.00")
            incorrect += 1

        AttemptAnswer.objects.update_or_create(
            attempt=locked,
            question_number=qn,
            defaults={
                "selected_option": selected_opt,
                "is_correct": is_correct if selected_opt else False,
                "marks_awarded": marks_awarded,
            },
        )

    # Remove stale answers for questions not in key (should not happen in normal flow).
    AttemptAnswer.objects.filter(attempt=locked).exclude(question_number__in=key_map.keys()).delete()

    locked.score_obtained = score.quantize(Decimal("0.01"))
    locked.total_marks = sum((e.marks for e in key_entries), Decimal("0.00")).quantize(Decimal("0.00"))
    locked.correct_count = correct
    locked.incorrect_count = incorrect
    locked.unanswered_count = unanswered
    locked.status = TestAttempt.Status.EVALUATED
    locked.evaluated_at = timezone.now()
    if not locked.submitted_at:
        locked.submitted_at = locked.evaluated_at
    if not locked.submission_mode:
        locked.submission_mode = TestAttempt.SubmissionMode.MANUAL
    locked.save(update_fields=[
        "score_obtained", "total_marks", "correct_count", "incorrect_count", "unanswered_count",
        "status", "evaluated_at", "submitted_at", "submission_mode", "updated_at"
    ])
    return locked


def auto_submit_expired_attempts(*, assessment: Assessment):
    """Server-side expiry enforcement. Auto-submits and evaluates all expired in-progress attempts."""
    now = timezone.now()
    expired = TestAttempt.objects.filter(
        assessment=assessment,
        status=TestAttempt.Status.IN_PROGRESS,
        started_at__lte=now - timezone.timedelta(minutes=assessment.duration_minutes),
    ).select_related("assessment")
    results = []
    for attempt in expired:
        evaluated, _ = submit_and_evaluate_attempt(attempt=attempt, mode=TestAttempt.SubmissionMode.AUTO)
        results.append(evaluated)
    return results


def build_results_rows(assessment: Assessment):
    """Rows for admin results: all assigned DriveStudents, with attempt or No Submission."""
    from recruitment.models import DriveStudent

    assigned = (
        DriveStudent.objects.filter(drive=assessment.drive)
        .select_related("student", "student__user")
        .order_by("student__full_name", "student__user__username")
    )
    attempts = {
        a.drive_student_id: a
        for a in TestAttempt.objects.filter(assessment=assessment).select_related("drive_student")
    }
    rows = []
    for ds in assigned:
        attempt = attempts.get(ds.id)
        if attempt is None:
            status = "NO_SUBMISSION"
            status_label = "No Submission"
        else:
            status = attempt.status
            status_label = attempt.get_status_display()
        rows.append({
            "drive_student": ds,
            "student": ds.student,
            "attempt": attempt,
            "status": status,
            "status_label": status_label,
        })
    return rows
