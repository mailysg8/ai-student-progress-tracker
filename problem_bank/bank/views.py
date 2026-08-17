"""Role-aware views for the problem-bank vertical slice."""

from __future__ import annotations

from functools import wraps

from django.contrib import messages
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from .desmos import build_desmos_context
from .forms import AnswerForm, TeacherGradeForm
from .models import (
    Attempt,
    GradeRevision,
    ItemRevision,
    LearnerEvidenceSnapshot,
    ProblemSet,
    ProblemSetItem,
    UserProfile,
)
from .services import (
    DomainConflict,
    finalize_teacher_grade,
    fine_kc_evidence,
    generate_personalized_set,
    rebuild_learner_projection,
    submit_attempt,
)


def role_required(role):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            profile = getattr(request.user, "bank_profile", None)
            if profile is None or profile.role != role:
                raise Http404
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def _stimulus_context(revision: ItemRevision) -> dict:
    stimulus = revision.stimulus
    if not stimulus:
        return {}
    return {"stimulus": stimulus, "stimulus_series": stimulus.data.get("series", [])}


def _response_summary(attempt: Attempt | None) -> dict | None:
    if not attempt:
        return None
    if attempt.current_grade_id:
        grade = attempt.current_grade
        criterion_grades = list(
            grade.criterion_grades.select_related("criterion").order_by("criterion__order")
        )
        return {
            "state": "graded",
            "correct": all(row.score == row.criterion.max_points for row in criterion_grades),
            "feedback": grade.feedback,
            "criteria": criterion_grades,
        }
    return {"state": "pending"}


@login_required
def home(request):
    profile = getattr(request.user, "bank_profile", None)
    if profile and profile.role == UserProfile.Role.TEACHER:
        return redirect("bank:teacher_queue")
    if profile and profile.role == UserProfile.Role.STUDENT:
        return redirect("bank:student_home")
    messages.error(request, "This account does not have a problem-bank role.")
    auth_logout(request)
    return redirect("login")


@role_required(UserProfile.Role.STUDENT)
def student_home(request):
    current_set = (
        ProblemSet.objects.filter(
            student=request.user,
            status__in=[ProblemSet.Status.ASSIGNED, ProblemSet.Status.IN_PROGRESS],
        )
        .prefetch_related("set_items__attempts")
        .first()
    )
    snapshots = LearnerEvidenceSnapshot.objects.filter(student=request.user).select_related(
        "modeling_kc"
    )
    pending_review = Attempt.objects.filter(
        student=request.user, status=Attempt.Status.SUBMITTED
    ).count()
    return render(
        request,
        "bank/student_home.html",
        {
            "current_set": current_set,
            "snapshots": snapshots,
            "pending_review": pending_review,
            "active_nav": "practice",
        },
    )


@role_required(UserProfile.Role.STUDENT)
def create_set(request):
    if request.method != "POST":
        return redirect("bank:student_home")
    problem_set = generate_personalized_set(student=request.user)
    return redirect("bank:set_overview", set_id=problem_set.id)


@role_required(UserProfile.Role.STUDENT)
def set_overview(request, set_id: int):
    problem_set = get_object_or_404(
        ProblemSet.objects.prefetch_related("set_items__item_revision__item"),
        pk=set_id,
        student=request.user,
    )
    return render(
        request,
        "bank/set_overview.html",
        {
            "problem_set": problem_set,
            "set_items": problem_set.set_items.all(),
            "active_nav": "practice",
        },
    )


@role_required(UserProfile.Role.STUDENT)
def question(request, set_id: int, position: int):
    problem_set = get_object_or_404(ProblemSet, pk=set_id, student=request.user)
    set_item = get_object_or_404(
        ProblemSetItem.objects.select_related("item_revision__item", "item_revision__stimulus"),
        problem_set=problem_set,
        position=position,
    )
    revision = set_item.item_revision
    attempt = (
        set_item.attempts.filter(student=request.user)
        .select_related("current_grade")
        .order_by("-attempt_no")
        .first()
    )

    if request.method == "POST" and attempt is None:
        form = AnswerForm(request.POST, revision=revision)
        if form.is_valid():
            try:
                submit_attempt(
                    student=request.user,
                    problem_set_item=set_item,
                    response=form.response_payload(),
                    idempotency_key=form.cleaned_data["idempotency_key"],
                )
            except (DomainConflict, ValidationError) as exc:
                form.add_error(None, str(exc))
            else:
                return redirect("bank:question", set_id=set_id, position=position)
    else:
        form = AnswerForm(revision=revision)

    total = problem_set.set_items.count()
    context = {
        "problem_set": problem_set,
        "set_item": set_item,
        "revision": revision,
        "form": form,
        "index": position,
        "total": total,
        "attempt": attempt,
        "feedback": _response_summary(attempt),
        "next_position": position + 1 if position < total else None,
        "active_nav": "practice",
    }
    context.update(_stimulus_context(revision))
    context.update(build_desmos_context(revision))
    return render(request, "bank/question.html", context)


@role_required(UserProfile.Role.STUDENT)
def set_complete(request, set_id: int):
    problem_set = get_object_or_404(ProblemSet, pk=set_id, student=request.user)
    attempts = Attempt.objects.filter(problem_set_item__problem_set=problem_set)
    return render(
        request,
        "bank/set_complete.html",
        {
            "problem_set": problem_set,
            "graded_count": attempts.filter(status=Attempt.Status.GRADED).count(),
            "pending_count": attempts.filter(status=Attempt.Status.SUBMITTED).count(),
            "response_count": attempts.count(),
            "active_nav": "practice",
        },
    )


@role_required(UserProfile.Role.STUDENT)
def progress(request):
    rebuild_learner_projection(request.user)
    snapshots = LearnerEvidenceSnapshot.objects.filter(student=request.user).select_related(
        "modeling_kc"
    )
    fine_rows = fine_kc_evidence(request.user)
    return render(
        request,
        "bank/progress.html",
        {"snapshots": snapshots, "fine_rows": fine_rows, "active_nav": "progress"},
    )


@role_required(UserProfile.Role.TEACHER)
def teacher_queue(request):
    attempts = (
        Attempt.objects.filter(
            status=Attempt.Status.SUBMITTED,
            item_revision__item_type=ItemRevision.ItemType.SHORT_TEXT,
        )
        .select_related("student__bank_profile", "item_revision__item")
        .order_by("submitted_at")
    )
    return render(
        request,
        "bank/teacher_queue.html",
        {"attempts": attempts, "active_nav": "review"},
    )


@role_required(UserProfile.Role.TEACHER)
def teacher_grade(request, attempt_id: int):
    attempt = get_object_or_404(
        Attempt.objects.select_related(
            "student__bank_profile", "item_revision__item", "item_revision__stimulus", "current_grade"
        ),
        pk=attempt_id,
        item_revision__item_type=ItemRevision.ItemType.SHORT_TEXT,
    )
    rubric = attempt.item_revision.rubrics.prefetch_related(
        "criteria__kc_alignments__fine_kc"
    ).get(version=1)
    is_correction = attempt.current_grade_id is not None
    if request.method == "POST":
        form = TeacherGradeForm(request.POST, rubric=rubric, is_correction=is_correction)
        if form.is_valid():
            try:
                finalize_teacher_grade(
                    attempt=attempt,
                    teacher=request.user,
                    scores=form.scores(),
                    criterion_feedback=form.criterion_feedback(),
                    overall_feedback=form.cleaned_data["overall_feedback"],
                    operation_key=form.cleaned_data["operation_key"],
                    override_reason=form.cleaned_data["correction_reason"],
                )
            except ValidationError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "The rubric was finalized and evidence was replayed.")
                return redirect("bank:teacher_queue")
    else:
        form = TeacherGradeForm(rubric=rubric, is_correction=is_correction)

    context = {
        "attempt": attempt,
        "revision": attempt.item_revision,
        "rubric": rubric,
        "form": form,
        "is_correction": is_correction,
        "active_nav": "review",
    }
    context.update(_stimulus_context(attempt.item_revision))
    return render(request, "bank/teacher_grade.html", context)


@role_required(UserProfile.Role.TEACHER)
def question_bank(request):
    revisions = (
        ItemRevision.objects.filter(status=ItemRevision.Status.PUBLISHED)
        .select_related("item")
        .prefetch_related("kc_alignments__fine_kc")
    )
    return render(
        request,
        "bank/question_bank.html",
        {"revisions": revisions, "active_nav": "bank"},
    )


@role_required(UserProfile.Role.STUDENT)
def evidence_api(request):
    rebuild_learner_projection(request.user)
    rows = LearnerEvidenceSnapshot.objects.filter(student=request.user).select_related(
        "modeling_kc"
    )
    return JsonResponse(
        {
            "policy_version": "evidence-v1",
            "learner_id": request.user.id,
            "areas": [
                {
                    "kc": row.modeling_kc.code,
                    "label": row.modeling_kc.title,
                    "evidence_score": row.score,
                    "status": row.status_label,
                    "independent_items": row.evidence_count,
                    "distinct_dates": row.distinct_dates,
                    "limited_evidence": row.limited_evidence,
                    "last_assessed": row.last_assessed.isoformat() if row.last_assessed else None,
                }
                for row in rows
            ],
        }
    )
