
from django.contrib import admin

from .models import (
    AnswerKeyEntry,
    Assessment,
    AttemptAnswer,
    Question,
    QuestionCategory,
    QuestionOption,
    TestAttempt,
)


class AnswerKeyEntryInline(admin.TabularInline):
    model = AnswerKeyEntry
    extra = 0
    readonly_fields = ("question_number", "correct_option", "marks")
    can_delete = False


class QuestionCategoryInline(admin.TabularInline):
    model = QuestionCategory
    extra = 1


class QuestionOptionInline(admin.TabularInline):
    model = QuestionOption
    extra = 0


class QuestionInline(admin.TabularInline):
    model = Question
    extra = 0
    fields = ("question_number", "category", "text", "correct_option", "marks")
    show_change_link = True


@admin.register(Assessment)
class AssessmentAdmin(admin.ModelAdmin):
    list_display = (
        "id", "drive", "status", "duration_minutes",
        "total_questions", "total_marks", "created_by", "created_at"
    )
    list_filter = ("status",)
    search_fields = ("drive__drive_name", "title")
    readonly_fields = (
        "total_questions", "total_marks", "answer_key_uploaded_at",
        "extracted_at", "published_at", "started_at", "closed_at",
        "created_at", "updated_at"
    )
    inlines = [QuestionCategoryInline, QuestionInline, AnswerKeyEntryInline]


@admin.register(QuestionCategory)
class QuestionCategoryAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "assessment", "order")
    list_filter = ("assessment",)
    search_fields = ("name", "assessment__title")


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = (
        "id", "assessment", "category",
        "question_number", "correct_option", "marks"
    )
    list_filter = ("assessment", "category")
    search_fields = ("text",)
    inlines = [QuestionOptionInline]


@admin.register(TestAttempt)
class TestAttemptAdmin(admin.ModelAdmin):
    list_display = (
        "id", "assessment", "drive_student", "status",
        "score_obtained", "total_marks", "started_at",
        "submitted_at", "evaluated_at"
    )
    list_filter = ("status", "assessment")
    search_fields = (
        "drive_student__student__full_name",
        "drive_student__student__user__username"
    )
    readonly_fields = (
        "started_at", "submitted_at", "evaluated_at",
        "score_obtained", "total_marks", "correct_count",
        "incorrect_count", "unanswered_count"
    )


@admin.register(AttemptAnswer)
class AttemptAnswerAdmin(admin.ModelAdmin):
    list_display = (
        "id", "attempt", "question_number",
        "selected_option", "is_correct", "marks_awarded"
    )
    list_filter = ("is_correct",)
