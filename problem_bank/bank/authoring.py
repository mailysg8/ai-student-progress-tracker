"""Transactional authoring services for versioned problem-bank content.

Views and forms intentionally do not write instructional models directly.  A
published revision may already be referenced by assignments, grades, and
evidence, so every edit is either confined to a draft or made in a deep-cloned
draft that can replace the published version atomically.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Iterable

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from .models import (
    Attempt,
    CriterionKCAlignment,
    Item,
    ItemKCAlignment,
    ItemRevision,
    KCMapping,
    KnowledgeComponent,
    ProblemSetItem,
    RubricCriterion,
    RubricRevision,
    Stimulus,
)
from .services import MAPPING_VERSION, publish_item_revision


def _require_draft(revision: ItemRevision) -> None:
    if (
        revision.status != ItemRevision.Status.DRAFT
        or revision.published_at is not None
    ):
        raise ValidationError(
            "Only draft revisions can be changed. Create a new revision instead."
        )


def _clone_stimulus(stimulus: Stimulus | None) -> Stimulus | None:
    if stimulus is None:
        return None
    return Stimulus.objects.create(
        title=stimulus.title,
        body=stimulus.body,
        kind=stimulus.kind,
        data=deepcopy(stimulus.data),
        alt_text=stimulus.alt_text,
        source_note=stimulus.source_note,
    )


def _create_stimulus(payload: dict | None) -> Stimulus | None:
    if payload is None:
        return None
    stimulus = Stimulus(**payload)
    stimulus.full_clean()
    stimulus.save()
    return stimulus


@transaction.atomic
def create_question_draft(
    *,
    item_data: dict,
    revision_data: dict,
    stimulus_data: dict | None,
) -> ItemRevision:
    """Create an item shell, its first editable revision, and an empty rubric."""

    item = Item(**item_data)
    item.full_clean()
    item.save()
    stimulus = _create_stimulus(stimulus_data)
    revision = ItemRevision(
        item=item,
        version=1,
        status=ItemRevision.Status.DRAFT,
        stimulus=stimulus,
        **revision_data,
    )
    revision.full_clean()
    revision.save()
    RubricRevision.objects.create(
        item_revision=revision,
        version=1,
        title=f"{item.bank_code} analytic rubric",
    )
    return revision


@transaction.atomic
def update_question_draft(
    revision: ItemRevision,
    *,
    item_data: dict,
    revision_data: dict,
    stimulus_data: dict | None,
) -> ItemRevision:
    """Update only an editable draft, using copy-on-write for its stimulus."""

    item = Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    _require_draft(revision)

    has_historical_revision = item.revisions.filter(
        published_at__isnull=False
    ).exists()
    if has_historical_revision:
        changed_identity = any(
            getattr(item, field) != item_data[field]
            for field in ("bank_code", "family_code", "title")
        )
        if changed_identity:
            raise ValidationError(
                "Question code, family, and title are locked after first publication."
            )
    else:
        for field, value in item_data.items():
            setattr(item, field, value)
        item.full_clean()
        item.save(update_fields=list(item_data))

    old_stimulus = revision.stimulus
    revision.stimulus = _create_stimulus(stimulus_data)
    for field, value in revision_data.items():
        setattr(revision, field, value)
    revision.full_clean()
    revision.save()

    if old_stimulus and not old_stimulus.item_revisions.exists():
        old_stimulus.delete()
    return revision


def _validate_tag_set(
    primary: KnowledgeComponent,
    secondary: Iterable[KnowledgeComponent],
    context: Iterable[KnowledgeComponent],
) -> tuple[list[KnowledgeComponent], list[KnowledgeComponent]]:
    secondary = list(secondary)
    context = list(context)
    all_kcs = [primary, *secondary, *context]
    ids = [kc.pk for kc in all_kcs]
    if len(ids) != len(set(ids)):
        raise ValidationError("A knowledge component can only have one role per question.")
    if any(kc.level != KnowledgeComponent.Level.FINE for kc in all_kcs):
        raise ValidationError("Questions can only be tagged with fine-grained KCs.")
    if any(kc.framework_id != primary.framework_id for kc in all_kcs):
        raise ValidationError("All question tags must use one curriculum framework.")
    return secondary, context


@transaction.atomic
def replace_question_tags(
    revision: ItemRevision,
    *,
    primary: KnowledgeComponent,
    secondary: Iterable[KnowledgeComponent] = (),
    context: Iterable[KnowledgeComponent] = (),
) -> ItemRevision:
    """Replace a draft's complete KC tag set in one transaction."""

    Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    _require_draft(revision)
    secondary, context = _validate_tag_set(primary, secondary, context)

    revision.kc_alignments.all().delete()
    rows = [
        ItemKCAlignment(
            item_revision=revision,
            fine_kc=primary,
            role=ItemKCAlignment.Role.PRIMARY,
            evidence_weight=1.0,
            rationale="Primary evidence target for this item.",
        )
    ]
    rows.extend(
        ItemKCAlignment(
            item_revision=revision,
            fine_kc=kc,
            role=ItemKCAlignment.Role.SECONDARY,
            evidence_weight=0.5,
            rationale="Secondary knowledge used by this item.",
        )
        for kc in secondary
    )
    rows.extend(
        ItemKCAlignment(
            item_revision=revision,
            fine_kc=kc,
            role=ItemKCAlignment.Role.CONTEXT,
            evidence_weight=0.25,
            rationale="Context only; not treated as primary evidence.",
        )
        for kc in context
    )
    for row in rows:
        row.full_clean()
        row.save()
    return revision


@transaction.atomic
def save_rubric_criterion(
    revision: ItemRevision,
    *,
    criterion_data: dict,
    alignments: Iterable[tuple[KnowledgeComponent, float]],
    criterion: RubricCriterion | None = None,
) -> RubricCriterion:
    """Create or replace one rubric criterion and all its KC evidence links."""

    Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    _require_draft(revision)
    rubric, _ = RubricRevision.objects.get_or_create(
        item_revision=revision,
        version=1,
        defaults={"title": f"{revision.item.bank_code} analytic rubric"},
    )
    if criterion is not None:
        criterion = get_locked_criterion(revision, criterion.pk)
    else:
        criterion = RubricCriterion(rubric=rubric)

    alignment_rows = list(alignments)
    if not alignment_rows:
        raise ValidationError("Every criterion needs at least one KC alignment.")
    kc_ids = [kc.pk for kc, _weight in alignment_rows]
    if len(kc_ids) != len(set(kc_ids)):
        raise ValidationError("A criterion cannot align to the same KC twice.")
    if any(kc.level != KnowledgeComponent.Level.FINE for kc, _ in alignment_rows):
        raise ValidationError("Rubric evidence must use fine-grained KCs.")
    weight_sum = sum(float(weight) for _kc, weight in alignment_rows)
    if abs(weight_sum - 1.0) > 1e-6:
        raise ValidationError("Criterion KC weights must sum to 1.")

    evidence_tag_ids = set(
        revision.kc_alignments.filter(
            role__in=[ItemKCAlignment.Role.PRIMARY, ItemKCAlignment.Role.SECONDARY]
        ).values_list("fine_kc_id", flat=True)
    )
    if not set(kc_ids).issubset(evidence_tag_ids):
        raise ValidationError(
            "Every rubric KC must be a primary or secondary question tag."
        )

    for field, value in criterion_data.items():
        setattr(criterion, field, value)
    criterion.rubric = rubric
    criterion.full_clean()
    criterion.save()
    criterion.kc_alignments.all().delete()
    for kc, weight in alignment_rows:
        alignment = CriterionKCAlignment(
            criterion=criterion,
            fine_kc=kc,
            weight=float(weight),
        )
        alignment.full_clean()
        alignment.save()
    return criterion


def get_locked_criterion(
    revision: ItemRevision, criterion_id: int
) -> RubricCriterion:
    try:
        return RubricCriterion.objects.select_for_update().get(
            pk=criterion_id,
            rubric__item_revision=revision,
            rubric__version=1,
        )
    except RubricCriterion.DoesNotExist as exc:
        raise ValidationError("That rubric criterion does not belong to this revision.") from exc


@transaction.atomic
def delete_rubric_criterion(
    revision: ItemRevision, criterion: RubricCriterion
) -> None:
    Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    _require_draft(revision)
    criterion = get_locked_criterion(revision, criterion.pk)
    criterion.kc_alignments.all().delete()
    criterion.delete()


@transaction.atomic
def create_question_revision(
    source: ItemRevision,
) -> tuple[ItemRevision, bool]:
    """Deep-clone instructional content into the item's single open draft."""

    item = Item.objects.select_for_update().get(pk=source.item_id)
    source = (
        ItemRevision.objects.select_for_update()
        .select_related("stimulus")
        .get(pk=source.pk, item=item)
    )
    if source.status not in {
        ItemRevision.Status.PUBLISHED,
        ItemRevision.Status.RETIRED,
    }:
        raise ValidationError("Only a published or retired revision can be copied.")

    existing = item.revisions.filter(status=ItemRevision.Status.DRAFT).first()
    if existing:
        return existing, False

    next_version = (
        item.revisions.aggregate(max_version=Max("version"))["max_version"] or 0
    ) + 1
    clone = ItemRevision.objects.create(
        item=item,
        version=next_version,
        stimulus=_clone_stimulus(source.stimulus),
        item_type=source.item_type,
        stem=source.stem,
        answer_spec=deepcopy(source.answer_spec),
        status=ItemRevision.Status.DRAFT,
        difficulty=source.difficulty,
        estimated_minutes=source.estimated_minutes,
        calculator_allowed=source.calculator_allowed,
        source_license=source.source_license,
    )

    for alignment in source.kc_alignments.all():
        ItemKCAlignment.objects.create(
            item_revision=clone,
            fine_kc=alignment.fine_kc,
            role=alignment.role,
            evidence_weight=alignment.evidence_weight,
            rationale=alignment.rationale,
        )

    source_rubric = source.rubrics.prefetch_related(
        "criteria__kc_alignments"
    ).filter(version=1).first()
    clone_rubric = RubricRevision.objects.create(
        item_revision=clone,
        version=1,
        title=(
            source_rubric.title
            if source_rubric
            else f"{item.bank_code} analytic rubric"
        ),
    )
    if source_rubric:
        for source_criterion in source_rubric.criteria.all():
            cloned_criterion = RubricCriterion.objects.create(
                rubric=clone_rubric,
                key=source_criterion.key,
                label=source_criterion.label,
                description=source_criterion.description,
                max_points=source_criterion.max_points,
                order=source_criterion.order,
            )
            for alignment in source_criterion.kc_alignments.all():
                CriterionKCAlignment.objects.create(
                    criterion=cloned_criterion,
                    fine_kc=alignment.fine_kc,
                    weight=alignment.weight,
                )
    return clone, True


def publication_issues(revision: ItemRevision) -> list[str]:
    """Return the complete publish-readiness checklist without changing state."""

    issues: list[str] = []
    try:
        revision.full_clean()
    except ValidationError as exc:
        issues.extend(exc.messages)

    alignments = list(revision.kc_alignments.select_related("fine_kc"))
    primary = [row for row in alignments if row.role == ItemKCAlignment.Role.PRIMARY]
    if len(primary) != 1:
        issues.append("Add exactly one primary fine KC tag.")
        primary_framework_id = None
    else:
        primary_framework_id = primary[0].fine_kc.framework_id
    if primary_framework_id and any(
        row.fine_kc.framework_id != primary_framework_id for row in alignments
    ):
        issues.append("Use one curriculum framework for all question tags.")

    rubric = revision.rubrics.filter(version=1).first()
    if rubric is None:
        issues.append("Add an analytic rubric.")
        return list(dict.fromkeys(issues))
    criteria = list(rubric.criteria.prefetch_related("kc_alignments__fine_kc"))
    if not criteria:
        issues.append("Add at least one rubric criterion.")
    if revision.item_type != ItemRevision.ItemType.SHORT_TEXT and len(criteria) != 1:
        issues.append("Multiple-choice and numeric questions need exactly one criterion.")

    evidence_tag_ids = {
        row.fine_kc_id
        for row in alignments
        if row.role in {ItemKCAlignment.Role.PRIMARY, ItemKCAlignment.Role.SECONDARY}
    }
    rubric_kc_ids: set[int] = set()
    for criterion in criteria:
        criterion_alignments = list(criterion.kc_alignments.all())
        if not criterion_alignments:
            issues.append(f"Criterion '{criterion.label}' needs a KC alignment.")
            continue
        if abs(sum(row.weight for row in criterion_alignments) - 1.0) > 1e-6:
            issues.append(f"KC weights for '{criterion.label}' must sum to 1.")
        for row in criterion_alignments:
            rubric_kc_ids.add(row.fine_kc_id)
            if row.fine_kc_id not in evidence_tag_ids:
                issues.append(
                    f"Make {row.fine_kc.code} a primary or secondary tag before using it in the rubric."
                )
            if primary_framework_id and row.fine_kc.framework_id != primary_framework_id:
                issues.append("Rubric evidence must use the question's framework.")
            if not KCMapping.objects.filter(
                mapping_version=MAPPING_VERSION, fine_kc=row.fine_kc
            ).exists():
                issues.append(
                    f"Fine KC {row.fine_kc.code} has no active modeling mapping."
                )
    if primary and primary[0].fine_kc_id not in rubric_kc_ids:
        issues.append("At least one rubric criterion must provide evidence for the primary KC.")
    return list(dict.fromkeys(issues))


@transaction.atomic
def publish_question_revision(revision: ItemRevision) -> ItemRevision:
    """Publish a draft and retire its predecessor with no observable gap."""

    Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    _require_draft(revision)
    issues = publication_issues(revision)
    if issues:
        raise ValidationError(issues)

    active = list(
        ItemRevision.objects.select_for_update().filter(
            item=revision.item,
            status=ItemRevision.Status.PUBLISHED,
        )
    )
    for previous in active:
        previous.status = ItemRevision.Status.RETIRED
        previous.save(update_fields=["status"])
    # Existing service remains the canonical final validation. If it raises,
    # the outer transaction restores every prior revision to PUBLISHED.
    return publish_item_revision(revision)


@transaction.atomic
def retire_question_revision(revision: ItemRevision) -> ItemRevision:
    Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    if revision.status == ItemRevision.Status.RETIRED:
        return revision
    if revision.status != ItemRevision.Status.PUBLISHED:
        raise ValidationError("Only a published revision can be retired.")
    revision.status = ItemRevision.Status.RETIRED
    revision.save(update_fields=["status"])
    return revision


@transaction.atomic
def delete_question_draft(revision: ItemRevision) -> None:
    """Delete only an unassigned draft graph, respecting protected history."""

    item = Item.objects.select_for_update().get(pk=revision.item_id)
    revision = ItemRevision.objects.select_for_update().get(pk=revision.pk)
    _require_draft(revision)
    if ProblemSetItem.objects.filter(item_revision=revision).exists() or Attempt.objects.filter(
        item_revision=revision
    ).exists():
        raise ValidationError("An assigned or attempted revision cannot be deleted.")

    stimulus = revision.stimulus
    CriterionKCAlignment.objects.filter(
        criterion__rubric__item_revision=revision
    ).delete()
    RubricCriterion.objects.filter(rubric__item_revision=revision).delete()
    RubricRevision.objects.filter(item_revision=revision).delete()
    ItemKCAlignment.objects.filter(item_revision=revision).delete()
    revision.delete()
    if stimulus and not stimulus.item_revisions.exists():
        stimulus.delete()
    if not item.revisions.exists():
        item.delete()
