"""Application services for grading, evidence projection, and selection."""

from __future__ import annotations

import random
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import (
    Attempt,
    CriterionGrade,
    EvidenceEvent,
    GradeRevision,
    ItemKCAlignment,
    ItemRevision,
    KCMapping,
    KCRelation,
    KnowledgeComponent,
    LearnerEvidenceSnapshot,
    ProblemSet,
    ProblemSetItem,
    RubricRevision,
)


EVIDENCE_POLICY_VERSION = "evidence-v1"
SELECTION_POLICY_VERSION = "selection-v1"
MAPPING_VERSION = "v1.0"


class DomainConflict(Exception):
    """Raised when an idempotency key is reused for a different request."""


def validate_prerequisite_dag(framework_id: int) -> None:
    """Reject cycles among reviewed hard prerequisites only.

    Support relationships are intentionally excluded: they may inform an
    explanation, but they must never lock a learner out of content.
    """

    edges = KCRelation.objects.filter(
        source__framework_id=framework_id,
        relation_type=KCRelation.RelationType.PREREQUISITE,
        reviewed=True,
    ).values_list("source_id", "target_id")
    graph: dict[int, list[int]] = defaultdict(list)
    nodes: set[int] = set()
    for source_id, target_id in edges:
        graph[source_id].append(target_id)
        nodes.update((source_id, target_id))

    visiting: set[int] = set()
    visited: set[int] = set()

    def visit(node: int) -> None:
        if node in visiting:
            raise ValidationError("Reviewed prerequisite relationships must form a DAG.")
        if node in visited:
            return
        visiting.add(node)
        for neighbour in graph[node]:
            visit(neighbour)
        visiting.remove(node)
        visited.add(node)

    for node in nodes:
        visit(node)


@transaction.atomic
def publish_item_revision(revision: ItemRevision) -> ItemRevision:
    """Validate and publish an immutable item revision."""

    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    if revision.status == ItemRevision.Status.PUBLISHED:
        return revision

    revision.full_clean()
    primary_count = revision.kc_alignments.filter(
        role=ItemKCAlignment.Role.PRIMARY
    ).count()
    if primary_count != 1:
        raise ValidationError("Publication requires exactly one primary fine KC.")
    primary = revision.kc_alignments.select_related("fine_kc").get(
        role=ItemKCAlignment.Role.PRIMARY
    )
    if revision.kc_alignments.exclude(
        fine_kc__framework_id=primary.fine_kc.framework_id
    ).exists():
        raise ValidationError("All item KC alignments must use one curriculum framework.")
    if ItemRevision.objects.filter(
        item=revision.item, status=ItemRevision.Status.PUBLISHED
    ).exclude(pk=revision.pk).exists():
        raise ValidationError(
            "Retire the current published revision before publishing its replacement."
        )

    try:
        rubric = revision.rubrics.get(version=1)
    except RubricRevision.DoesNotExist as exc:
        raise ValidationError("Publication requires a rubric revision.") from exc

    criteria = list(rubric.criteria.prefetch_related("kc_alignments"))
    if not criteria:
        raise ValidationError("Publication requires at least one rubric criterion.")
    if revision.item_type == ItemRevision.ItemType.SHORT_TEXT and len(criteria) < 1:
        raise ValidationError("Short responses require an analytic rubric.")

    for criterion in criteria:
        alignments = list(criterion.kc_alignments.all())
        if not alignments:
            raise ValidationError(f"Criterion '{criterion.label}' has no KC alignment.")
        weight_sum = sum(alignment.weight for alignment in alignments)
        if abs(weight_sum - 1.0) > 1e-6:
            raise ValidationError(
                f"KC weights for criterion '{criterion.label}' must sum to 1."
            )
        for alignment in alignments:
            if alignment.fine_kc.framework_id != primary.fine_kc.framework_id:
                raise ValidationError(
                    "Rubric evidence must use the item's curriculum framework."
                )
            if not KCMapping.objects.filter(
                mapping_version=MAPPING_VERSION, fine_kc=alignment.fine_kc
            ).exists():
                raise ValidationError(
                    f"Fine KC {alignment.fine_kc.code} has no active modeling mapping."
                )

    revision.status = ItemRevision.Status.PUBLISHED
    revision.published_at = timezone.now()
    revision.save(update_fields=["status", "published_at"])
    return revision


def _create_evidence_events(grade: GradeRevision) -> None:
    rubric_total = sum(
        criterion.max_points for criterion in grade.rubric_revision.criteria.all()
    )
    if rubric_total <= 0:
        raise ValidationError("A finalized rubric must have positive total points.")

    criterion_grades = grade.criterion_grades.select_related("criterion").prefetch_related(
        "criterion__kc_alignments"
    )
    for criterion_grade in criterion_grades:
        criterion = criterion_grade.criterion
        raw_score = float(criterion_grade.score) / criterion.max_points
        for alignment in criterion.kc_alignments.all():
            EvidenceEvent.objects.get_or_create(
                grade_revision=grade,
                criterion=criterion,
                fine_kc=alignment.fine_kc,
                defaults={
                    "attempt": grade.attempt,
                    "raw_score": raw_score,
                    "evidence_weight": (
                        criterion.max_points / rubric_total * alignment.weight
                    ),
                    "occurred_at": grade.attempt.submitted_at or grade.created_at,
                },
            )


def _effective_independent_attempts(student) -> list[Attempt]:
    attempts = list(
        Attempt.objects.filter(
            student=student,
            current_grade__status=GradeRevision.Status.FINAL,
            attempt_no=1,
            hints_used=0,
        )
        .exclude(mode=Attempt.Mode.PREVIEW)
        .select_related("item_revision__item", "current_grade")
        .order_by("submitted_at", "pk")
    )
    # A parallel revision from the same family is not a second independent
    # demonstration. Keep the earliest effective response for that family.
    seen_families: set[str] = set()
    independent: list[Attempt] = []
    for attempt in attempts:
        family = attempt.item_revision.item.family_code
        if family in seen_families:
            continue
        seen_families.add(family)
        independent.append(attempt)
    return independent


@transaction.atomic
def rebuild_learner_projection(student) -> list[LearnerEvidenceSnapshot]:
    """Replay all effective evidence into a transparent, smoothed score.

    The result is explicitly an evidence score, not a mastery probability.
    """

    mapping = {
        fine_id: modeling_id
        for fine_id, modeling_id in KCMapping.objects.filter(
            mapping_version=MAPPING_VERSION
        ).values_list("fine_kc_id", "modeling_kc_id")
    }
    contributions: dict[int, list[tuple[EvidenceEvent, str]]] = defaultdict(list)
    framework_ids: set[int] = set()

    for attempt in _effective_independent_attempts(student):
        family = attempt.item_revision.item.family_code
        events = attempt.current_grade.evidence_events.select_related("fine_kc")
        for event in events:
            modeling_id = mapping.get(event.fine_kc_id)
            if modeling_id is None:
                continue
            contributions[modeling_id].append((event, family))
            framework_ids.add(event.fine_kc.framework_id)

    modeling_kcs = KnowledgeComponent.objects.filter(
        level=KnowledgeComponent.Level.MODELING,
        framework__is_active=True,
    )
    if framework_ids:
        modeling_kcs = modeling_kcs.filter(framework_id__in=framework_ids)

    results: list[LearnerEvidenceSnapshot] = []
    for modeling_kc in modeling_kcs:
        rows = contributions.get(modeling_kc.id, [])
        if rows:
            weighted_sum = sum(
                event.evidence_weight * event.raw_score for event, _family in rows
            )
            total_weight = sum(event.evidence_weight for event, _family in rows)
            numerator = 1.0 + weighted_sum
            denominator = 2.0 + total_weight
            families = {family for _event, family in rows}
            dates = {event.occurred_at.date() for event, _family in rows}
            last_assessed = max(event.occurred_at for event, _family in rows)
            evidence_count = len(families)
            distinct_dates = len(dates)
            score = numerator / denominator
            limited = evidence_count < 8 or distinct_dates < 2
        else:
            numerator = 1.0
            denominator = 2.0
            evidence_count = 0
            distinct_dates = 0
            last_assessed = None
            score = None
            limited = True

        snapshot, _ = LearnerEvidenceSnapshot.objects.update_or_create(
            student=student,
            modeling_kc=modeling_kc,
            policy_version=EVIDENCE_POLICY_VERSION,
            defaults={
                "score": score,
                "numerator": numerator,
                "denominator": denominator,
                "evidence_count": evidence_count,
                "distinct_dates": distinct_dates,
                "last_assessed": last_assessed,
                "limited_evidence": limited,
            },
        )
        results.append(snapshot)
    return results


def fine_kc_evidence(student) -> list[dict[str, Any]]:
    """Return explainable fine-KC evidence for the progress drill-down."""

    grouped: dict[int, dict[str, Any]] = {}
    for attempt in _effective_independent_attempts(student):
        family = attempt.item_revision.item.family_code
        for event in attempt.current_grade.evidence_events.select_related("fine_kc"):
            row = grouped.setdefault(
                event.fine_kc_id,
                {
                    "kc": event.fine_kc,
                    "weighted_score": 0.0,
                    "weight": 0.0,
                    "families": set(),
                    "dates": set(),
                    "last_assessed": None,
                },
            )
            row["weighted_score"] += event.raw_score * event.evidence_weight
            row["weight"] += event.evidence_weight
            row["families"].add(family)
            row["dates"].add(event.occurred_at.date())
            if row["last_assessed"] is None or event.occurred_at > row["last_assessed"]:
                row["last_assessed"] = event.occurred_at

    result: list[dict[str, Any]] = []
    for row in grouped.values():
        result.append(
            {
                "kc": row["kc"],
                "score": row["weighted_score"] / row["weight"] if row["weight"] else None,
                "evidence_count": len(row["families"]),
                "distinct_dates": len(row["dates"]),
                "last_assessed": row["last_assessed"],
            }
        )
    return sorted(result, key=lambda row: row["kc"].code)


def _objective_is_correct(revision: ItemRevision, response: dict[str, Any]) -> bool:
    spec = revision.answer_spec
    if revision.item_type == ItemRevision.ItemType.MCQ:
        return response.get("choice") == spec.get("correct")
    if revision.item_type == ItemRevision.ItemType.NUMERIC:
        try:
            observed = float(response.get("value"))
            expected = float(spec["expected"])
            tolerance = float(spec.get("tolerance", 0))
        except (KeyError, TypeError, ValueError):
            return False
        return abs(observed - expected) <= tolerance
    raise ValidationError("Short responses require teacher review.")


def _refresh_problem_set_status(problem_set: ProblemSet) -> None:
    assigned = problem_set.set_items.count()
    submitted = (
        problem_set.set_items.filter(attempts__status__in=[Attempt.Status.SUBMITTED, Attempt.Status.GRADED])
        .distinct()
        .count()
    )
    if assigned and submitted >= assigned:
        problem_set.status = ProblemSet.Status.COMPLETED
        problem_set.completed_at = timezone.now()
    else:
        problem_set.status = ProblemSet.Status.IN_PROGRESS
    problem_set.save(update_fields=["status", "completed_at"])


@transaction.atomic
def submit_attempt(
    *,
    student,
    problem_set_item: ProblemSetItem,
    response: dict[str, Any],
    idempotency_key: str,
    hints_used: int = 0,
) -> Attempt:
    """Store a response and immediately grade objective item types."""

    if problem_set_item.problem_set.student_id != student.id:
        raise ValidationError("This question is not assigned to this learner.")

    existing = Attempt.objects.filter(
        student=student, idempotency_key=idempotency_key
    ).first()
    if existing:
        if (
            existing.response != response
            or existing.problem_set_item_id != problem_set_item.id
            or existing.hints_used != hints_used
        ):
            raise DomainConflict("This submission key was already used for another response.")
        return existing

    last_no = (
        Attempt.objects.filter(student=student, problem_set_item=problem_set_item).aggregate(
            value=Max("attempt_no")
        )["value"]
        or 0
    )
    now = timezone.now()
    attempt = Attempt.objects.create(
        student=student,
        problem_set_item=problem_set_item,
        item_revision=problem_set_item.item_revision,
        attempt_no=last_no + 1,
        response=response,
        status=Attempt.Status.SUBMITTED,
        hints_used=hints_used,
        idempotency_key=idempotency_key,
        submitted_at=now,
    )

    revision = attempt.item_revision
    if revision.item_type != ItemRevision.ItemType.SHORT_TEXT:
        rubric = revision.rubrics.get(version=1)
        correct = _objective_is_correct(revision, response)
        grade = GradeRevision.objects.create(
            attempt=attempt,
            revision_no=1,
            grader_type=GradeRevision.GraderType.DETERMINISTIC,
            status=GradeRevision.Status.FINAL,
            rubric_revision=rubric,
            operation_key=f"objective-{attempt.id}",
            feedback=revision.answer_spec.get("explanation", ""),
        )
        for criterion in rubric.criteria.all():
            CriterionGrade.objects.create(
                grade_revision=grade,
                criterion=criterion,
                score=Decimal(criterion.max_points if correct else 0),
                feedback=grade.feedback,
            )
        attempt.current_grade = grade
        attempt.status = Attempt.Status.GRADED
        attempt.save(update_fields=["current_grade", "status"])
        _create_evidence_events(grade)
        rebuild_learner_projection(student)

    _refresh_problem_set_status(problem_set_item.problem_set)
    return attempt


@transaction.atomic
def finalize_teacher_grade(
    *,
    attempt: Attempt,
    teacher,
    scores: dict[int, Decimal],
    criterion_feedback: dict[int, str],
    overall_feedback: str,
    operation_key: str,
    override_reason: str = "",
) -> GradeRevision:
    """Append an official teacher grade and replay affected projections."""

    existing = GradeRevision.objects.filter(operation_key=operation_key).first()
    if existing:
        existing_scores = {
            row.criterion_id: row.score for row in existing.criterion_grades.all()
        }
        existing_feedback = {
            row.criterion_id: row.feedback for row in existing.criterion_grades.all()
        }
        normalized_feedback = {
            criterion_id: value.strip()
            for criterion_id, value in criterion_feedback.items()
        }
        if (
            existing.attempt_id != attempt.id
            or existing.created_by_id != teacher.id
            or existing.feedback != overall_feedback.strip()
            or existing.override_reason != override_reason.strip()
            or existing_scores != scores
            or existing_feedback != normalized_feedback
        ):
            raise DomainConflict("This grading key was already used for another decision.")
        return existing

    locked = Attempt.objects.select_for_update().select_related("current_grade").get(pk=attempt.pk)
    if locked.status == Attempt.Status.STARTED:
        raise ValidationError("An unsubmitted response cannot be graded.")
    if locked.current_grade_id and not override_reason.strip():
        raise ValidationError("A correction reason is required for a finalized response.")

    rubric = locked.item_revision.rubrics.get(version=1)
    criteria = list(rubric.criteria.all())
    if set(scores) != {criterion.id for criterion in criteria}:
        raise ValidationError("Every rubric criterion must receive a score.")

    next_revision = (
        locked.grade_revisions.aggregate(value=Max("revision_no"))["value"] or 0
    ) + 1
    grade = GradeRevision.objects.create(
        attempt=locked,
        revision_no=next_revision,
        grader_type=GradeRevision.GraderType.TEACHER,
        status=GradeRevision.Status.FINAL,
        rubric_revision=rubric,
        supersedes=locked.current_grade,
        operation_key=operation_key,
        feedback=overall_feedback.strip(),
        override_reason=override_reason.strip(),
        created_by=teacher,
    )
    for criterion in criteria:
        criterion_grade = CriterionGrade(
            grade_revision=grade,
            criterion=criterion,
            score=scores[criterion.id],
            feedback=criterion_feedback.get(criterion.id, "").strip(),
        )
        criterion_grade.full_clean()
        criterion_grade.save()

    _create_evidence_events(grade)
    locked.current_grade = grade
    locked.status = Attempt.Status.GRADED
    locked.save(update_fields=["current_grade", "status"])
    rebuild_learner_projection(locked.student)
    return grade


def _target_metadata(snapshot: LearnerEvidenceSnapshot | None) -> tuple[int, str, str]:
    if snapshot is None or snapshot.evidence_count == 0 or snapshot.score is None:
        return (
            1,
            ProblemSetItem.SelectionType.DIAGNOSE,
            "No independent finalized response is available for this area yet.",
        )
    if not snapshot.limited_evidence and snapshot.score < 0.50:
        return (
            0,
            ProblemSetItem.SelectionType.REMEDIATE,
            "Finalized independent evidence indicates that focused practice would help.",
        )
    if snapshot.limited_evidence:
        return (
            2,
            ProblemSetItem.SelectionType.DIAGNOSE,
            f"Only {snapshot.evidence_count} independent item(s) are available; more evidence is needed.",
        )
    if snapshot.last_assessed and snapshot.last_assessed < timezone.now() - timedelta(days=14):
        return (
            3,
            ProblemSetItem.SelectionType.REVIEW,
            "Earlier evidence is becoming old, so this item provides spaced review.",
        )
    if snapshot.score < 0.70:
        return (
            4,
            ProblemSetItem.SelectionType.REMEDIATE,
            "Recent evidence is developing and another independent context is useful.",
        )
    return (
        5,
        ProblemSetItem.SelectionType.CHALLENGE,
        "Current evidence is strong enough for a mixed-context challenge.",
    )


@transaction.atomic
def generate_personalized_set(*, student, desired_count: int = 8) -> ProblemSet:
    """Generate a transparent, deterministic problem set from published inventory."""

    existing = ProblemSet.objects.filter(
        student=student,
        status__in=[ProblemSet.Status.ASSIGNED, ProblemSet.Status.IN_PROGRESS],
    ).first()
    if existing:
        return existing

    mappings = {
        fine_id: modeling_id
        for fine_id, modeling_id in KCMapping.objects.filter(
            mapping_version=MAPPING_VERSION
        ).values_list("fine_kc_id", "modeling_kc_id")
    }
    snapshots = {
        snapshot.modeling_kc_id: snapshot
        for snapshot in LearnerEvidenceSnapshot.objects.filter(
            student=student, policy_version=EVIDENCE_POLICY_VERSION
        )
    }
    attempted_families = set(
        Attempt.objects.filter(student=student).values_list(
            "item_revision__item__family_code", flat=True
        )
    )

    revisions = list(
        ItemRevision.objects.filter(status=ItemRevision.Status.PUBLISHED)
        .select_related("item")
        .prefetch_related("kc_alignments")
    )
    candidates: dict[int, list[ItemRevision]] = defaultdict(list)
    for revision in revisions:
        if revision.item.family_code in attempted_families:
            continue
        primary = next(
            (
                alignment
                for alignment in revision.kc_alignments.all()
                if alignment.role == ItemKCAlignment.Role.PRIMARY
            ),
            None,
        )
        if primary and primary.fine_kc_id in mappings:
            candidates[mappings[primary.fine_kc_id]].append(revision)

    target_rows: list[tuple[int, int, str, str]] = []
    for modeling_id, inventory in candidates.items():
        if not inventory:
            continue
        priority, selection_type, reason = _target_metadata(snapshots.get(modeling_id))
        target_rows.append((priority, modeling_id, selection_type, reason))
    target_rows.sort(key=lambda row: (row[0], row[1]))

    seed = student.pk * 1000 + ProblemSet.objects.filter(student=student).count() + 1
    rng = random.Random(seed)
    for inventory in candidates.values():
        inventory.sort(key=lambda revision: revision.item.bank_code)
        rng.shuffle(inventory)

    chosen: list[tuple[ItemRevision, int, str, str]] = []
    chosen_families: set[str] = set()
    while len(chosen) < desired_count and target_rows:
        made_progress = False
        for _priority, modeling_id, selection_type, reason in target_rows:
            inventory = candidates[modeling_id]
            while inventory and len(chosen) < desired_count:
                candidate = inventory.pop()
                if candidate.item.family_code in chosen_families:
                    continue
                chosen.append((candidate, modeling_id, selection_type, reason))
                chosen_families.add(candidate.item.family_code)
                made_progress = True
                break
        if not made_progress:
            break

    shortfall = []
    if len(chosen) < desired_count:
        shortfall.append(
            {
                "requested": desired_count,
                "selected": len(chosen),
                "reason": "No additional unattempted published items met the current scope.",
            }
        )

    is_diagnostic = not any(
        snapshot.evidence_count for snapshot in snapshots.values()
    )
    problem_set = ProblemSet.objects.create(
        student=student,
        title="Unit 1 diagnostic" if is_diagnostic else "Your next Unit 1 practice",
        status=ProblemSet.Status.ASSIGNED,
        is_diagnostic=is_diagnostic,
        selection_policy_version=SELECTION_POLICY_VERSION,
        selection_seed=seed,
        generation_reason=(
            "A short diagnostic across the currently published Unit 1 focus areas."
            if is_diagnostic
            else "A mix of current learning needs and independent follow-up evidence."
        ),
        inventory_shortfall=shortfall,
        estimated_minutes=sum(revision.estimated_minutes for revision, *_rest in chosen),
    )
    for position, (revision, modeling_id, selection_type, reason) in enumerate(chosen, 1):
        ProblemSetItem.objects.create(
            problem_set=problem_set,
            item_revision=revision,
            position=position,
            target_modeling_kc_id=modeling_id,
            selection_type=selection_type,
            selection_reason=reason,
        )
    return problem_set
