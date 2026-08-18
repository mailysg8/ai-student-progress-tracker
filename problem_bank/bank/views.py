"""Role-aware views for the problem-bank vertical slice."""

from __future__ import annotations

from functools import wraps

from django.contrib import messages
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.db.models import Q
from django.views.decorators.http import require_POST
from django.shortcuts import get_object_or_404, redirect, render

from .authoring import (
    create_question_draft,
    create_question_revision,
    delete_question_draft,
    delete_rubric_criterion,
    publication_issues,
    publish_question_revision,
    replace_question_tags,
    retire_question_revision,
    save_rubric_criterion,
    update_question_draft,
)
from .desmos import build_desmos_context
from .forms import (
    AnswerForm,
    CriterionAlignmentFormSet,
    QuestionDraftForm,
    QuestionTagForm,
    RubricCriterionForm,
    TeacherGradeForm,
)
from .models import (
    Attempt,
    GradeRevision,
    ItemKCAlignment,
    ItemRevision,
    LearnerEvidenceSnapshot,
    ProblemSet,
    ProblemSetItem,
    RubricCriterion,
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


def _validation_message(exc: ValidationError) -> str:
    return " ".join(exc.messages)


def _authoring_revision(item_id, revision_id: int) -> ItemRevision:
    return get_object_or_404(
        ItemRevision.objects.select_related("item", "stimulus").prefetch_related(
            "kc_alignments__fine_kc",
            "rubrics__criteria__kc_alignments__fine_kc",
        ),
        pk=revision_id,
        item_id=item_id,
    )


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
    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").upper()
    type_filter = request.GET.get("type", "").upper()
    revisions = ItemRevision.objects.select_related("item").prefetch_related(
        "kc_alignments__fine_kc", "rubrics__criteria"
    )
    if status_filter in ItemRevision.Status.values:
        revisions = revisions.filter(status=status_filter)
    if type_filter in ItemRevision.ItemType.values:
        revisions = revisions.filter(item_type=type_filter)
    if query:
        revisions = revisions.filter(
            Q(item__bank_code__icontains=query)
            | Q(item__title__icontains=query)
            | Q(stem__icontains=query)
            | Q(kc_alignments__fine_kc__code__icontains=query)
            | Q(kc_alignments__fine_kc__title__icontains=query)
        ).distinct()
    revisions = revisions.order_by("item__bank_code", "-version")
    status_counts = {
        value: ItemRevision.objects.filter(status=value).count()
        for value in ItemRevision.Status.values
    }
    return render(
        request,
        "bank/question_bank.html",
        {
            "revisions": revisions,
            "query": query,
            "status_filter": status_filter,
            "type_filter": type_filter,
            "status_counts": status_counts,
            "types": ItemRevision.ItemType.choices,
            "active_nav": "bank",
        },
    )


@role_required(UserProfile.Role.TEACHER)
def question_create(request):
    if request.method == "POST":
        form = QuestionDraftForm(request.POST)
        if form.is_valid():
            try:
                revision = create_question_draft(
                    item_data=form.item_data(),
                    revision_data=form.revision_data(),
                    stimulus_data=form.stimulus_data(),
                )
            except ValidationError as exc:
                form.add_error(None, _validation_message(exc))
            else:
                messages.success(
                    request,
                    "Draft created. Add KC tags and rubric criteria before publishing.",
                )
                return redirect(
                    "bank:question_detail",
                    item_id=revision.item_id,
                    revision_id=revision.id,
                )
    else:
        form = QuestionDraftForm()
    return render(
        request,
        "bank/question_form.html",
        {
            "form": form,
            "revision": None,
            "page_title": "Add a question",
            "submit_label": "Create draft",
            "active_nav": "bank",
        },
    )


@role_required(UserProfile.Role.TEACHER)
def question_detail(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    alignments = list(revision.kc_alignments.all())
    rubric = revision.rubrics.filter(version=1).first()
    is_draft = revision.status == ItemRevision.Status.DRAFT
    context = {
        "item": revision.item,
        "revision": revision,
        "revision_history": revision.item.revisions.order_by("-version"),
        "primary_alignment": next(
            (row for row in alignments if row.role == ItemKCAlignment.Role.PRIMARY),
            None,
        ),
        "secondary_alignments": [
            row for row in alignments if row.role == ItemKCAlignment.Role.SECONDARY
        ],
        "context_alignments": [
            row for row in alignments if row.role == ItemKCAlignment.Role.CONTEXT
        ],
        "rubric": rubric,
        "publication_issues": publication_issues(revision) if is_draft else [],
        "can_edit": is_draft,
        "can_publish": is_draft,
        "can_revise": revision.status
        in {ItemRevision.Status.PUBLISHED, ItemRevision.Status.RETIRED},
        "can_retire": revision.status == ItemRevision.Status.PUBLISHED,
        "can_delete": is_draft,
        "active_nav": "bank",
    }
    context.update(_stimulus_context(revision))
    return render(request, "bank/question_detail.html", context)


@role_required(UserProfile.Role.TEACHER)
def question_edit(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    if revision.status != ItemRevision.Status.DRAFT:
        raise Http404
    if request.method == "POST":
        form = QuestionDraftForm(request.POST, revision=revision)
        if form.is_valid():
            try:
                revision = update_question_draft(
                    revision,
                    item_data=form.item_data(),
                    revision_data=form.revision_data(),
                    stimulus_data=form.stimulus_data(),
                )
            except ValidationError as exc:
                form.add_error(None, _validation_message(exc))
            else:
                messages.success(request, "Draft content saved.")
                return redirect(
                    "bank:question_detail",
                    item_id=revision.item_id,
                    revision_id=revision.id,
                )
    else:
        form = QuestionDraftForm(revision=revision)
    return render(
        request,
        "bank/question_form.html",
        {
            "form": form,
            "revision": revision,
            "page_title": f"Edit {revision.item.bank_code} revision {revision.version}",
            "submit_label": "Save draft",
            "active_nav": "bank",
        },
    )


@role_required(UserProfile.Role.TEACHER)
def question_tags(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    if revision.status != ItemRevision.Status.DRAFT:
        raise Http404
    if request.method == "POST":
        form = QuestionTagForm(request.POST, revision=revision)
        if form.is_valid():
            try:
                replace_question_tags(
                    revision,
                    primary=form.cleaned_data["primary_kc"],
                    secondary=form.cleaned_data["secondary_kcs"],
                    context=form.cleaned_data["context_kcs"],
                )
            except ValidationError as exc:
                form.add_error(None, _validation_message(exc))
            else:
                messages.success(request, "Knowledge-component tags updated.")
                return redirect(
                    "bank:question_detail", item_id=item_id, revision_id=revision_id
                )
    else:
        form = QuestionTagForm(revision=revision)
    return render(
        request,
        "bank/question_tags.html",
        {
            "form": form,
            "item": revision.item,
            "revision": revision,
            "active_nav": "bank",
        },
    )


def _criterion_editor(
    request,
    *,
    revision: ItemRevision,
    criterion: RubricCriterion | None = None,
):
    rubric = get_object_or_404(
        revision.rubrics.all(), version=1
    )
    if request.method == "POST":
        form = RubricCriterionForm(
            request.POST, rubric=rubric, criterion=criterion
        )
        formset = CriterionAlignmentFormSet(request.POST, prefix="alignments")
        if form.is_valid() and formset.is_valid():
            try:
                save_rubric_criterion(
                    revision,
                    criterion_data={
                        key: form.cleaned_data[key]
                        for key in ("key", "label", "description", "max_points", "order")
                    },
                    alignments=formset.alignment_values(),
                    criterion=criterion,
                )
            except ValidationError as exc:
                form.add_error(None, _validation_message(exc))
            else:
                messages.success(request, "Rubric criterion saved.")
                return redirect(
                    "bank:question_detail",
                    item_id=revision.item_id,
                    revision_id=revision.id,
                )
    else:
        form = RubricCriterionForm(rubric=rubric, criterion=criterion)
        initial = []
        if criterion:
            initial = [
                {"fine_kc": row.fine_kc_id, "weight": row.weight}
                for row in criterion.kc_alignments.all()
            ]
        formset = CriterionAlignmentFormSet(initial=initial, prefix="alignments")
    return render(
        request,
        "bank/rubric_criterion_form.html",
        {
            "form": form,
            "formset": formset,
            "alignment_formset": formset,
            "item": revision.item,
            "revision": revision,
            "criterion": criterion,
            "page_title": (
                f"Edit {criterion.label}" if criterion else "Add a rubric criterion"
            ),
            "submit_label": "Save criterion",
            "active_nav": "bank",
        },
    )


@role_required(UserProfile.Role.TEACHER)
def question_criterion_create(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    if revision.status != ItemRevision.Status.DRAFT:
        raise Http404
    return _criterion_editor(request, revision=revision)


@role_required(UserProfile.Role.TEACHER)
def question_criterion_edit(request, item_id, revision_id: int, criterion_id: int):
    revision = _authoring_revision(item_id, revision_id)
    if revision.status != ItemRevision.Status.DRAFT:
        raise Http404
    criterion = get_object_or_404(
        RubricCriterion.objects.prefetch_related("kc_alignments"),
        pk=criterion_id,
        rubric__item_revision=revision,
        rubric__version=1,
    )
    return _criterion_editor(request, revision=revision, criterion=criterion)


@role_required(UserProfile.Role.TEACHER)
@require_POST
def question_criterion_delete(request, item_id, revision_id: int, criterion_id: int):
    revision = _authoring_revision(item_id, revision_id)
    criterion = get_object_or_404(
        RubricCriterion,
        pk=criterion_id,
        rubric__item_revision=revision,
        rubric__version=1,
    )
    try:
        delete_rubric_criterion(revision, criterion)
    except ValidationError as exc:
        messages.error(request, _validation_message(exc))
    else:
        messages.success(request, "Rubric criterion removed from the draft.")
    return redirect(
        "bank:question_detail", item_id=revision.item_id, revision_id=revision.id
    )


@role_required(UserProfile.Role.TEACHER)
@require_POST
def question_publish(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    try:
        publish_question_revision(revision)
    except ValidationError as exc:
        messages.error(request, f"Not published: {_validation_message(exc)}")
    else:
        messages.success(
            request,
            "Revision published. Any previous published revision was retired safely.",
        )
    return redirect(
        "bank:question_detail", item_id=revision.item_id, revision_id=revision.id
    )


@role_required(UserProfile.Role.TEACHER)
@require_POST
def question_new_revision(request, item_id, revision_id: int):
    source = _authoring_revision(item_id, revision_id)
    try:
        draft, created = create_question_revision(source)
    except ValidationError as exc:
        messages.error(request, _validation_message(exc))
        return redirect(
            "bank:question_detail", item_id=source.item_id, revision_id=source.id
        )
    messages.success(
        request,
        "A complete editable copy was created."
        if created
        else "This question already has an open draft; it has been opened.",
    )
    return redirect(
        "bank:question_detail", item_id=draft.item_id, revision_id=draft.id
    )


@role_required(UserProfile.Role.TEACHER)
@require_POST
def question_retire(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    try:
        retire_question_revision(revision)
    except ValidationError as exc:
        messages.error(request, _validation_message(exc))
    else:
        messages.success(
            request,
            "Revision retired from future sets. Existing assignments remain available.",
        )
    return redirect(
        "bank:question_detail", item_id=revision.item_id, revision_id=revision.id
    )


@role_required(UserProfile.Role.TEACHER)
def question_delete(request, item_id, revision_id: int):
    revision = _authoring_revision(item_id, revision_id)
    if revision.status != ItemRevision.Status.DRAFT:
        raise Http404
    if request.method == "POST":
        bank_url = "bank:question_bank"
        code = revision.item.bank_code
        try:
            delete_question_draft(revision)
        except ValidationError as exc:
            messages.error(request, _validation_message(exc))
            return redirect(
                "bank:question_detail", item_id=item_id, revision_id=revision_id
            )
        messages.success(request, f"Draft {code} was permanently deleted.")
        return redirect(bank_url)
    return render(
        request,
        "bank/question_confirm_delete.html",
        {"item": revision.item, "revision": revision, "active_nav": "bank"},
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
