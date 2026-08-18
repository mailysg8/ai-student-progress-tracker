"""Versioned domain model for the problem-bank vertical slice.

The bank owns instructional records and evidence events.  A learner model is a
projection over those immutable records; it is deliberately not hard-wired to
BKT.
"""

from __future__ import annotations

import math
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


def new_operation_key() -> str:
    return uuid.uuid4().hex


class UserProfile(models.Model):
    class Role(models.TextChoices):
        STUDENT = "STUDENT", "Student"
        TEACHER = "TEACHER", "Teacher"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bank_profile"
    )
    role = models.CharField(max_length=12, choices=Role.choices)
    display_name = models.CharField(max_length=120)

    def __str__(self) -> str:
        return f"{self.display_name} ({self.get_role_display()})"


class CurriculumFramework(models.Model):
    code = models.SlugField(max_length=80)
    version = models.CharField(max_length=40)
    title = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["code", "version"], name="unique_framework_version"
            )
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.version})"


class KnowledgeComponent(models.Model):
    class Level(models.TextChoices):
        FINE = "FINE", "Fine KC"
        MODELING = "MODELING", "Modeling KC"

    framework = models.ForeignKey(
        CurriculumFramework, on_delete=models.PROTECT, related_name="knowledge_components"
    )
    code = models.CharField(max_length=120)
    title = models.CharField(max_length=240)
    description = models.TextField(blank=True)
    level = models.CharField(max_length=12, choices=Level.choices)
    unit = models.CharField(max_length=30, blank=True)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(
                fields=["framework", "code"], name="unique_kc_code_per_framework"
            )
        ]

    def __str__(self) -> str:
        return f"{self.code} — {self.title}"


class KCMapping(models.Model):
    mapping_version = models.CharField(max_length=40, default="v1.0")
    fine_kc = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="modeling_mappings"
    )
    modeling_kc = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="fine_mappings"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mapping_version", "fine_kc"],
                name="one_modeling_kc_per_fine_mapping_version",
            )
        ]

    def clean(self) -> None:
        errors: dict[str, str] = {}
        if self.fine_kc_id and self.fine_kc.level != KnowledgeComponent.Level.FINE:
            errors["fine_kc"] = "The source must be a fine-grained KC."
        if (
            self.modeling_kc_id
            and self.modeling_kc.level != KnowledgeComponent.Level.MODELING
        ):
            errors["modeling_kc"] = "The target must be a modeling KC."
        if (
            self.fine_kc_id
            and self.modeling_kc_id
            and self.fine_kc.framework_id != self.modeling_kc.framework_id
        ):
            errors["modeling_kc"] = "Both KCs must belong to the same framework."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return f"{self.fine_kc.code} → {self.modeling_kc.code}"


class KCRelation(models.Model):
    class RelationType(models.TextChoices):
        PREREQUISITE = "PREREQUISITE", "Prerequisite"
        SUPPORTS = "SUPPORTS", "Supports"

    source = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="outgoing_relations"
    )
    target = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="incoming_relations"
    )
    relation_type = models.CharField(max_length=16, choices=RelationType.choices)
    rationale = models.TextField(blank=True)
    reviewed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "target", "relation_type"],
                name="unique_typed_kc_relation",
            )
        ]

    def clean(self) -> None:
        if self.source_id == self.target_id:
            raise ValidationError("A KC cannot relate to itself.")
        if (
            self.source_id
            and self.target_id
            and self.source.framework_id != self.target.framework_id
        ):
            raise ValidationError("Related KCs must belong to the same framework.")


class Stimulus(models.Model):
    class Kind(models.TextChoices):
        TEXT = "TEXT", "Text"
        DOTPLOT = "DOTPLOT", "Dotplot"

    stable_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.TEXT)
    data = models.JSONField(default=dict, blank=True)
    alt_text = models.TextField(blank=True)
    source_note = models.CharField(max_length=240, default="Original prototype content")

    def save(self, *args, **kwargs):
        if self.pk:
            previous = Stimulus.objects.get(pk=self.pk)
            instructional_fields = ("title", "body", "kind", "data", "alt_text", "source_note")
            if previous.item_revisions.filter(published_at__isnull=False).exists() and any(
                getattr(previous, field) != getattr(self, field)
                for field in instructional_fields
            ):
                raise ValidationError(
                    "A stimulus used by published content is immutable; clone it first."
                )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.item_revisions.filter(published_at__isnull=False).exists():
            raise ValidationError("A stimulus used by published content cannot be deleted.")
        return super().delete(*args, **kwargs)

    def __str__(self) -> str:
        return self.title


class Item(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bank_code = models.CharField(max_length=40, unique=True)
    family_code = models.CharField(max_length=80, db_index=True)
    title = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["bank_code"]

    def save(self, *args, **kwargs):
        # UUID primary keys are populated before the first save, so ``pk`` is
        # not a reliable persisted-record check here.
        if not self._state.adding:
            previous = Item.objects.get(pk=self.pk)
            if previous.revisions.filter(published_at__isnull=False).exists() and any(
                getattr(previous, field) != getattr(self, field)
                for field in ("bank_code", "family_code", "title")
            ):
                raise ValidationError(
                    "Question identity is immutable after publication; create a new item."
                )
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.bank_code} — {self.title}"


class ItemRevision(models.Model):
    class ItemType(models.TextChoices):
        MCQ = "MCQ", "Multiple choice"
        NUMERIC = "NUMERIC", "Numeric"
        SHORT_TEXT = "SHORT_TEXT", "Short response"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        PUBLISHED = "PUBLISHED", "Published"
        RETIRED = "RETIRED", "Retired"

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="revisions")
    version = models.PositiveIntegerField(default=1)
    stimulus = models.ForeignKey(
        Stimulus,
        on_delete=models.PROTECT,
        related_name="item_revisions",
        null=True,
        blank=True,
    )
    item_type = models.CharField(max_length=16, choices=ItemType.choices)
    stem = models.TextField()
    answer_spec = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    difficulty = models.PositiveSmallIntegerField(default=2)
    estimated_minutes = models.PositiveSmallIntegerField(default=2)
    calculator_allowed = models.BooleanField(default=True)
    source_license = models.CharField(max_length=120, default="Original prototype content")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["item__bank_code", "version"]
        constraints = [
            models.UniqueConstraint(
                fields=["item", "version"], name="unique_item_revision"
            )
        ]

    def clean(self) -> None:
        errors: dict[str, str] = {}
        if not 1 <= self.difficulty <= 5:
            errors["difficulty"] = "Difficulty must be between 1 and 5."
        spec = self.answer_spec or {}
        if not isinstance(spec, dict):
            errors["answer_spec"] = "Answer specification must be an object."
            spec = {}
        if self.item_type == self.ItemType.MCQ:
            choices = spec.get("choices", [])
            if not isinstance(choices, list) or any(
                not isinstance(choice, dict) for choice in choices
            ):
                choices = []
            choice_ids = {choice.get("id") for choice in choices}
            if (
                len(choices) < 2
                or any(not choice.get("text") for choice in choices)
                or None in choice_ids
                or len(choice_ids) != len(choices)
            ):
                errors["answer_spec"] = "MCQ items need at least two uniquely keyed choices."
            if spec.get("correct") not in choice_ids:
                errors["answer_spec"] = "MCQ items need exactly one valid correct choice."
        elif self.item_type == self.ItemType.NUMERIC:
            if "expected" not in spec:
                errors["answer_spec"] = "Numeric items need an expected value."
            try:
                expected = float(spec.get("expected"))
                tolerance = float(spec.get("tolerance", 0))
                if not math.isfinite(expected):
                    errors["answer_spec"] = "Numeric expected value must be finite."
                if not math.isfinite(tolerance) or tolerance < 0:
                    errors["answer_spec"] = "Numeric tolerance cannot be negative."
            except (TypeError, ValueError):
                errors["answer_spec"] = "Numeric expected value and tolerance must be numbers."
        if self.status == self.Status.DRAFT and self.published_at is not None:
            errors["published_at"] = "A draft cannot have a publication timestamp."
        if self.status in {self.Status.PUBLISHED, self.Status.RETIRED} and self.published_at is None:
            errors["published_at"] = "Published and retired revisions need a publication timestamp."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            previous = ItemRevision.objects.get(pk=self.pk)
            if previous.published_at is not None:
                immutable = (
                    "item_id",
                    "version",
                    "stimulus_id",
                    "item_type",
                    "stem",
                    "answer_spec",
                    "difficulty",
                    "estimated_minutes",
                    "calculator_allowed",
                    "source_license",
                    "published_at",
                )
                if any(getattr(previous, field) != getattr(self, field) for field in immutable):
                    raise ValidationError(
                        "Published instructional content is immutable; create a new revision."
                    )
                if previous.status == self.Status.RETIRED and self.status != self.Status.RETIRED:
                    raise ValidationError("A retired item revision cannot be reactivated.")
                if previous.status == self.Status.PUBLISHED and self.status not in {
                    self.Status.PUBLISHED,
                    self.Status.RETIRED,
                }:
                    raise ValidationError(
                        "A published item revision may only remain published or be retired."
                    )
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.published_at is not None or self.status != self.Status.DRAFT:
            raise ValidationError("Published and retired item revisions cannot be deleted.")
        return super().delete(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.item.bank_code} r{self.version}"


class ItemKCAlignment(models.Model):
    class Role(models.TextChoices):
        PRIMARY = "PRIMARY", "Primary"
        SECONDARY = "SECONDARY", "Secondary"
        CONTEXT = "CONTEXT", "Context only"

    item_revision = models.ForeignKey(
        ItemRevision, on_delete=models.PROTECT, related_name="kc_alignments"
    )
    fine_kc = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="item_alignments"
    )
    role = models.CharField(max_length=12, choices=Role.choices)
    evidence_weight = models.FloatField(default=1.0)
    rationale = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["item_revision", "fine_kc"], name="unique_item_kc_alignment"
            )
        ]

    def clean(self) -> None:
        if self.fine_kc_id and self.fine_kc.level != KnowledgeComponent.Level.FINE:
            raise ValidationError({"fine_kc": "Items must align to fine-grained KCs."})
        if not 0 < self.evidence_weight <= 1:
            raise ValidationError({"evidence_weight": "Weight must be in (0, 1]."})

    def save(self, *args, **kwargs):
        if self.pk:
            previous = ItemKCAlignment.objects.select_related("item_revision").get(pk=self.pk)
            if previous.item_revision.published_at is not None:
                raise ValidationError("Published item alignments are immutable.")
        if self.item_revision.published_at is not None:
            raise ValidationError("Published item alignments are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.item_revision.published_at is not None:
            raise ValidationError("Published item alignments are immutable.")
        return super().delete(*args, **kwargs)


class RubricRevision(models.Model):
    item_revision = models.ForeignKey(
        ItemRevision, on_delete=models.PROTECT, related_name="rubrics"
    )
    version = models.PositiveIntegerField(default=1)
    title = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["item_revision", "version"], name="unique_rubric_revision"
            )
        ]

    def __str__(self) -> str:
        return f"{self.item_revision} rubric r{self.version}"

    def save(self, *args, **kwargs):
        if self.pk:
            previous = RubricRevision.objects.select_related("item_revision").get(pk=self.pk)
            if previous.item_revision.published_at is not None:
                raise ValidationError(
                    "Published rubric revisions are immutable; create a new item revision."
                )
        if self.item_revision.published_at is not None:
            raise ValidationError(
                "Published rubric revisions are immutable; create a new item revision."
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.item_revision.published_at is not None:
            raise ValidationError("Published rubric revisions are immutable.")
        return super().delete(*args, **kwargs)


class RubricCriterion(models.Model):
    rubric = models.ForeignKey(
        RubricRevision, on_delete=models.PROTECT, related_name="criteria"
    )
    key = models.SlugField(max_length=80)
    label = models.CharField(max_length=220)
    description = models.TextField(blank=True)
    max_points = models.PositiveSmallIntegerField(default=1)
    order = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["rubric", "key"], name="unique_criterion_key_per_rubric"
            )
        ]

    def clean(self) -> None:
        if self.max_points < 1:
            raise ValidationError({"max_points": "A criterion must be worth at least 1 point."})

    def save(self, *args, **kwargs):
        if self.pk:
            previous = RubricCriterion.objects.select_related(
                "rubric__item_revision"
            ).get(pk=self.pk)
            if previous.rubric.item_revision.published_at is not None:
                raise ValidationError("Published rubric criteria are immutable.")
        if self.rubric.item_revision.published_at is not None:
            raise ValidationError("Published rubric criteria are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.rubric.item_revision.published_at is not None:
            raise ValidationError("Published rubric criteria are immutable.")
        return super().delete(*args, **kwargs)

    def __str__(self) -> str:
        return self.label


class CriterionKCAlignment(models.Model):
    criterion = models.ForeignKey(
        RubricCriterion, on_delete=models.PROTECT, related_name="kc_alignments"
    )
    fine_kc = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="criterion_alignments"
    )
    weight = models.FloatField(default=1.0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["criterion", "fine_kc"], name="unique_criterion_kc_alignment"
            )
        ]

    def clean(self) -> None:
        if self.fine_kc_id and self.fine_kc.level != KnowledgeComponent.Level.FINE:
            raise ValidationError({"fine_kc": "Rubric evidence must align to a fine KC."})
        if not 0 < self.weight <= 1:
            raise ValidationError({"weight": "Weight must be in (0, 1]."})

    def save(self, *args, **kwargs):
        if self.pk:
            previous = CriterionKCAlignment.objects.select_related(
                "criterion__rubric__item_revision"
            ).get(pk=self.pk)
            if previous.criterion.rubric.item_revision.published_at is not None:
                raise ValidationError("Published criterion alignments are immutable.")
        if self.criterion.rubric.item_revision.published_at is not None:
            raise ValidationError("Published criterion alignments are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.criterion.rubric.item_revision.published_at is not None:
            raise ValidationError("Published criterion alignments are immutable.")
        return super().delete(*args, **kwargs)


class ProblemSet(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        ASSIGNED = "ASSIGNED", "Assigned"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        COMPLETED = "COMPLETED", "Completed"

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="problem_sets"
    )
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ASSIGNED)
    is_diagnostic = models.BooleanField(default=False)
    selection_policy_version = models.CharField(max_length=40, default="selection-v1")
    selection_seed = models.PositiveIntegerField(default=1)
    generation_reason = models.TextField(blank=True)
    inventory_shortfall = models.JSONField(default=list, blank=True)
    estimated_minutes = models.PositiveSmallIntegerField(default=20)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.student}: {self.title}"


class ProblemSetItem(models.Model):
    class SelectionType(models.TextChoices):
        DIAGNOSE = "DIAGNOSE", "Need more evidence"
        REMEDIATE = "REMEDIATE", "Practice now"
        REVIEW = "REVIEW", "Review"
        FOUNDATION = "FOUNDATION", "Foundation"
        CHALLENGE = "CHALLENGE", "Challenge"

    problem_set = models.ForeignKey(
        ProblemSet, on_delete=models.CASCADE, related_name="set_items"
    )
    item_revision = models.ForeignKey(
        ItemRevision, on_delete=models.PROTECT, related_name="problem_set_items"
    )
    position = models.PositiveSmallIntegerField()
    target_modeling_kc = models.ForeignKey(
        KnowledgeComponent,
        on_delete=models.PROTECT,
        related_name="targeted_set_items",
        null=True,
        blank=True,
    )
    selection_type = models.CharField(
        max_length=16, choices=SelectionType.choices, default=SelectionType.DIAGNOSE
    )
    selection_reason = models.TextField()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["problem_set", "position"], name="unique_position_per_problem_set"
            ),
            models.UniqueConstraint(
                fields=["problem_set", "item_revision"],
                name="unique_item_revision_per_problem_set",
            ),
        ]

    def clean(self) -> None:
        errors: dict[str, str] = {}
        if (
            self.item_revision_id
            and self.item_revision.status != ItemRevision.Status.PUBLISHED
        ):
            errors["item_revision"] = "Only a published item revision may be assigned."
        if (
            self.target_modeling_kc_id
            and self.target_modeling_kc.level != KnowledgeComponent.Level.MODELING
        ):
            errors["target_modeling_kc"] = "A set target must be a modeling KC."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class Attempt(models.Model):
    class Status(models.TextChoices):
        STARTED = "STARTED", "Started"
        SUBMITTED = "SUBMITTED", "Submitted"
        GRADED = "GRADED", "Graded"

    class Mode(models.TextChoices):
        PRACTICE = "PRACTICE", "Practice"
        ASSESSMENT = "ASSESSMENT", "Assessment"
        PREVIEW = "PREVIEW", "Preview"

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bank_attempts"
    )
    problem_set_item = models.ForeignKey(
        ProblemSetItem, on_delete=models.PROTECT, related_name="attempts"
    )
    item_revision = models.ForeignKey(
        ItemRevision, on_delete=models.PROTECT, related_name="attempts"
    )
    attempt_no = models.PositiveSmallIntegerField(default=1)
    response = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.STARTED)
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.PRACTICE)
    hints_used = models.PositiveSmallIntegerField(default=0)
    idempotency_key = models.CharField(max_length=80, default=new_operation_key)
    submitted_at = models.DateTimeField(null=True, blank=True)
    current_grade = models.ForeignKey(
        "GradeRevision",
        on_delete=models.PROTECT,
        related_name="effective_for_attempts",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "problem_set_item", "attempt_no"],
                name="unique_attempt_number",
            ),
            models.UniqueConstraint(
                fields=["student", "idempotency_key"], name="unique_student_operation_key"
            ),
        ]

    def save(self, *args, **kwargs):
        if self.problem_set_item_id:
            assigned = self.problem_set_item
            if self.student_id != assigned.problem_set.student_id:
                raise ValidationError("The attempt student must own the assigned set.")
            if self.item_revision_id != assigned.item_revision_id:
                raise ValidationError("The attempt must pin the assigned item revision.")
        if self.pk:
            previous = Attempt.objects.get(pk=self.pk)
            if previous.status in {self.Status.SUBMITTED, self.Status.GRADED}:
                immutable = (
                    "student_id",
                    "problem_set_item_id",
                    "item_revision_id",
                    "attempt_no",
                    "response",
                    "mode",
                    "hints_used",
                    "idempotency_key",
                    "submitted_at",
                )
                if any(getattr(previous, field) != getattr(self, field) for field in immutable):
                    raise ValidationError(
                        "A submitted response is immutable; create a new attempt for a retry."
                    )
        return super().save(*args, **kwargs)


class GradeRevision(models.Model):
    class GraderType(models.TextChoices):
        DETERMINISTIC = "DETERMINISTIC", "Deterministic"
        TEACHER = "TEACHER", "Teacher"
        LLM = "LLM", "LLM suggestion"

    class Status(models.TextChoices):
        SUGGESTED = "SUGGESTED", "Suggested"
        FINAL = "FINAL", "Final"
        VOID = "VOID", "Void"

    attempt = models.ForeignKey(Attempt, on_delete=models.PROTECT, related_name="grade_revisions")
    revision_no = models.PositiveSmallIntegerField()
    grader_type = models.CharField(max_length=16, choices=GraderType.choices)
    status = models.CharField(max_length=12, choices=Status.choices)
    rubric_revision = models.ForeignKey(
        RubricRevision, on_delete=models.PROTECT, related_name="grades"
    )
    supersedes = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="superseded_by"
    )
    operation_key = models.CharField(max_length=80, unique=True, default=new_operation_key)
    feedback = models.TextField(blank=True)
    override_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="authored_grade_revisions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["attempt_id", "revision_no"]
        constraints = [
            models.UniqueConstraint(
                fields=["attempt", "revision_no"], name="unique_grade_revision_number"
            )
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Grade revisions are append-only.")
        return super().save(*args, **kwargs)


class CriterionGrade(models.Model):
    grade_revision = models.ForeignKey(
        GradeRevision, on_delete=models.PROTECT, related_name="criterion_grades"
    )
    criterion = models.ForeignKey(
        RubricCriterion, on_delete=models.PROTECT, related_name="criterion_grades"
    )
    score = models.DecimalField(max_digits=6, decimal_places=2)
    feedback = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["grade_revision", "criterion"],
                name="unique_criterion_grade_per_revision",
            )
        ]

    def clean(self) -> None:
        if self.criterion_id and (self.score < 0 or self.score > self.criterion.max_points):
            raise ValidationError(
                {"score": f"Score must be between 0 and {self.criterion.max_points}."}
            )

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Criterion grades are append-only.")
        self.full_clean()
        return super().save(*args, **kwargs)


class EvidenceEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    grade_revision = models.ForeignKey(
        GradeRevision, on_delete=models.PROTECT, related_name="evidence_events"
    )
    attempt = models.ForeignKey(Attempt, on_delete=models.PROTECT, related_name="evidence_events")
    criterion = models.ForeignKey(
        RubricCriterion, on_delete=models.PROTECT, related_name="evidence_events"
    )
    fine_kc = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="evidence_events"
    )
    raw_score = models.FloatField()
    evidence_weight = models.FloatField()
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["grade_revision", "criterion", "fine_kc"],
                name="unique_evidence_per_grade_criterion_kc",
            )
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Evidence events are append-only.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Evidence events are append-only.")


class LearnerEvidenceSnapshot(models.Model):
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="evidence_snapshots"
    )
    modeling_kc = models.ForeignKey(
        KnowledgeComponent, on_delete=models.PROTECT, related_name="learner_snapshots"
    )
    policy_version = models.CharField(max_length=40, default="evidence-v1")
    score = models.FloatField(null=True, blank=True)
    numerator = models.FloatField(default=1.0)
    denominator = models.FloatField(default=2.0)
    evidence_count = models.PositiveIntegerField(default=0)
    distinct_dates = models.PositiveIntegerField(default=0)
    last_assessed = models.DateTimeField(null=True, blank=True)
    limited_evidence = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["modeling_kc__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "modeling_kc", "policy_version"],
                name="unique_student_mkc_policy_snapshot",
            )
        ]

    @property
    def status_label(self) -> str:
        if self.score is None or self.evidence_count == 0:
            return "Not yet assessed"
        if self.limited_evidence:
            return "Not enough evidence"
        if self.score >= 0.70:
            return "Strong recent evidence"
        if self.score >= 0.50:
            return "Developing evidence"
        return "Needs more practice"
