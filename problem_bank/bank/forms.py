"""Forms for student responses and criterion-level teacher grading."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django import forms

from .models import ItemRevision, RubricRevision


class AnswerForm(forms.Form):
    """Render and normalize an answer using the pinned item revision."""

    idempotency_key = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, revision: ItemRevision, **kwargs):
        self.revision = revision
        super().__init__(*args, **kwargs)
        self.fields["idempotency_key"].initial = uuid.uuid4().hex

        if revision.item_type == ItemRevision.ItemType.MCQ:
            self.fields["choice"] = forms.ChoiceField(
                label="Choose one answer",
                choices=[
                    (choice["id"], choice["text"])
                    for choice in revision.answer_spec.get("choices", [])
                ],
                widget=forms.RadioSelect,
                error_messages={"required": "Choose an answer before checking."},
            )
        elif revision.item_type == ItemRevision.ItemType.NUMERIC:
            self.fields["value"] = forms.DecimalField(
                label=revision.answer_spec.get("label", "Your answer"),
                decimal_places=4,
                max_digits=14,
                widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "any"}),
            )
        else:
            self.fields["text"] = forms.CharField(
                label="Your response",
                help_text=(
                    "Write enough to show how you reached your conclusion. "
                    "Your teacher will score this response using the rubric."
                ),
                widget=forms.Textarea(attrs={"rows": 10}),
            )

    def response_payload(self) -> dict[str, str | float]:
        if self.revision.item_type == ItemRevision.ItemType.MCQ:
            return {"choice": self.cleaned_data["choice"]}
        if self.revision.item_type == ItemRevision.ItemType.NUMERIC:
            return {"value": float(self.cleaned_data["value"])}
        return {"text": self.cleaned_data["text"].strip()}


class TeacherGradeForm(forms.Form):
    """Build one required score and optional note for every pinned criterion."""

    overall_feedback = forms.CharField(
        label="Overall feedback",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    correction_reason = forms.CharField(
        label="Reason for correction",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    operation_key = forms.CharField(widget=forms.HiddenInput)

    def __init__(
        self,
        *args,
        rubric: RubricRevision,
        is_correction: bool = False,
        **kwargs,
    ):
        self.rubric = rubric
        self.is_correction = is_correction
        super().__init__(*args, **kwargs)
        self.fields["operation_key"].initial = uuid.uuid4().hex
        if is_correction:
            self.fields["correction_reason"].required = True

        for criterion in rubric.criteria.all():
            values = [
                (str(value), f"{value} / {criterion.max_points}")
                for value in range(criterion.max_points + 1)
            ]
            self.fields[f"score_{criterion.id}"] = forms.ChoiceField(
                label=criterion.label,
                help_text=criterion.description,
                choices=values,
                widget=forms.RadioSelect,
            )
            self.fields[f"feedback_{criterion.id}"] = forms.CharField(
                label=f"Feedback for {criterion.label}",
                required=False,
                widget=forms.Textarea(attrs={"rows": 2}),
            )

        field_order: list[str] = []
        for criterion in rubric.criteria.all():
            field_order.extend(
                [f"score_{criterion.id}", f"feedback_{criterion.id}"]
            )
        field_order.extend(["overall_feedback", "correction_reason", "operation_key"])
        self.order_fields(field_order)

    def scores(self) -> dict[int, Decimal]:
        return {
            criterion.id: Decimal(self.cleaned_data[f"score_{criterion.id}"])
            for criterion in self.rubric.criteria.all()
        }

    def criterion_feedback(self) -> dict[int, str]:
        return {
            criterion.id: self.cleaned_data[f"feedback_{criterion.id}"]
            for criterion in self.rubric.criteria.all()
        }
