"""Forms for student responses and criterion-level teacher grading."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django import forms

from .models import (
    Item,
    ItemKCAlignment,
    ItemRevision,
    KnowledgeComponent,
    RubricCriterion,
    RubricRevision,
    Stimulus,
)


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


class QuestionDraftForm(forms.Form):
    """Structured authoring form; raw answer/stimulus JSON is never exposed."""

    bank_code = forms.CharField(
        label="Question code",
        max_length=40,
        help_text="A permanent unique code, for example PB-U1-016.",
    )
    family_code = forms.CharField(
        label="Question family",
        max_length=80,
        help_text="Parallel versions share a family so they do not count as new evidence.",
    )
    title = forms.CharField(max_length=200)
    item_type = forms.ChoiceField(label="Answer type", choices=ItemRevision.ItemType.choices)
    stem = forms.CharField(label="Question prompt", widget=forms.Textarea(attrs={"rows": 7}))
    difficulty = forms.IntegerField(min_value=1, max_value=5, initial=2)
    estimated_minutes = forms.IntegerField(
        label="Estimated minutes", min_value=1, max_value=120, initial=3
    )
    calculator_allowed = forms.BooleanField(
        label="Allow the Desmos calculator", required=False, initial=True
    )
    source_license = forms.CharField(
        label="Source or licence", max_length=120, initial="Original prototype content"
    )

    stimulus_title = forms.CharField(
        label="Dataset or stimulus title", max_length=200, required=False
    )
    stimulus_body = forms.CharField(
        label="Dataset or stimulus directions",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    dataset_series = forms.CharField(
        label="Dataset series",
        required=False,
        help_text=(
            "Optional. Enter one series per line as Name: 1, 2, 3. "
            "These values can be loaded into Desmos."
        ),
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Observed values: 1, 2, 3"}),
    )
    stimulus_alt_text = forms.CharField(
        label="Accessible description",
        required=False,
        help_text="Required when a dataset or visual stimulus is supplied.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    mcq_choices = forms.CharField(
        label="Answer choices",
        required=False,
        help_text="One choice per line; choices are labelled A, B, C, and so on.",
        widget=forms.Textarea(attrs={"rows": 6}),
    )
    correct_choice = forms.CharField(
        label="Correct choice letter", max_length=1, required=False
    )
    numeric_expected = forms.DecimalField(
        label="Expected value", required=False, max_digits=18, decimal_places=8
    )
    numeric_tolerance = forms.DecimalField(
        label="Accepted tolerance",
        required=False,
        max_digits=18,
        decimal_places=8,
        initial=0,
    )
    answer_label = forms.CharField(
        label="Answer input label", max_length=120, required=False
    )
    explanation = forms.CharField(
        label="Answer explanation",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    sample_response = forms.CharField(
        label="Sample strong response",
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
    )

    def __init__(self, *args, revision: ItemRevision | None = None, **kwargs):
        self.revision = revision
        if revision is not None and "initial" not in kwargs:
            spec = revision.answer_spec or {}
            choices = spec.get("choices", []) if isinstance(spec, dict) else []
            stimulus = revision.stimulus
            series_lines: list[str] = []
            if stimulus and isinstance(stimulus.data, dict):
                for series in stimulus.data.get("series", []):
                    if not isinstance(series, dict):
                        continue
                    name = str(series.get("name") or "Data")
                    values = series.get("values", [])
                    if isinstance(values, list):
                        series_lines.append(f"{name}: {', '.join(map(str, values))}")
            kwargs["initial"] = {
                "bank_code": revision.item.bank_code,
                "family_code": revision.item.family_code,
                "title": revision.item.title,
                "item_type": revision.item_type,
                "stem": revision.stem,
                "difficulty": revision.difficulty,
                "estimated_minutes": revision.estimated_minutes,
                "calculator_allowed": revision.calculator_allowed,
                "source_license": revision.source_license,
                "stimulus_title": stimulus.title if stimulus else "",
                "stimulus_body": stimulus.body if stimulus else "",
                "dataset_series": "\n".join(series_lines),
                "stimulus_alt_text": stimulus.alt_text if stimulus else "",
                "mcq_choices": "\n".join(
                    str(choice.get("text", ""))
                    for choice in choices
                    if isinstance(choice, dict)
                ),
                "correct_choice": str(spec.get("correct", "")),
                "numeric_expected": spec.get("expected"),
                "numeric_tolerance": spec.get("tolerance", 0),
                "answer_label": spec.get("label", ""),
                "explanation": spec.get("explanation", ""),
                "sample_response": spec.get("sample_response", ""),
            }
        super().__init__(*args, **kwargs)

        # Item identity is shared by every revision, so it is locked after the
        # first publication to protect historical evidence-family semantics.
        if revision and revision.item.revisions.filter(published_at__isnull=False).exists():
            for field_name in ("bank_code", "family_code", "title"):
                self.fields[field_name].disabled = True
                self.fields[field_name].help_text = (
                    "Locked after first publication; create a separate item for a new identity."
                )

    def clean_bank_code(self) -> str:
        code = self.cleaned_data["bank_code"].strip()
        matches = Item.objects.filter(bank_code__iexact=code)
        if self.revision:
            matches = matches.exclude(pk=self.revision.item_id)
        if matches.exists():
            raise forms.ValidationError("That question code is already in use.")
        return code

    def clean_family_code(self) -> str:
        return self.cleaned_data["family_code"].strip()

    def clean_title(self) -> str:
        return self.cleaned_data["title"].strip()

    @staticmethod
    def _json_number(value: Decimal) -> int | float:
        if not value.is_finite():
            raise forms.ValidationError("Dataset values must be finite numbers.")
        if value == value.to_integral_value():
            return int(value)
        return float(value)

    def _parse_series(self, raw: str) -> list[dict]:
        parsed: list[dict] = []
        names: set[str] = set()
        for index, line in enumerate(raw.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            if ":" in line:
                name, raw_values = line.split(":", 1)
                name = name.strip()
            else:
                name, raw_values = "Data", line
            if not name:
                raise forms.ValidationError(f"Dataset line {index} needs a name.")
            if name.casefold() in names:
                raise forms.ValidationError("Dataset series names must be unique.")
            names.add(name.casefold())
            values: list[int | float] = []
            for raw_value in raw_values.replace(";", ",").split(","):
                raw_value = raw_value.strip()
                if not raw_value:
                    continue
                try:
                    values.append(self._json_number(Decimal(raw_value)))
                except (ArithmeticError, ValueError, forms.ValidationError) as exc:
                    raise forms.ValidationError(
                        f"'{raw_value}' on dataset line {index} is not a finite number."
                    ) from exc
            if not values:
                raise forms.ValidationError(f"Dataset line {index} needs at least one value.")
            parsed.append({"name": name, "values": values})
        return parsed

    def clean(self):
        cleaned = super().clean()
        item_type = cleaned.get("item_type")

        if item_type == ItemRevision.ItemType.MCQ:
            choices = [
                line.strip()
                for line in cleaned.get("mcq_choices", "").splitlines()
                if line.strip()
            ]
            if len(choices) < 2:
                self.add_error("mcq_choices", "Enter at least two answer choices.")
            if len(choices) > 8:
                self.add_error("mcq_choices", "Enter no more than eight answer choices.")
            correct = cleaned.get("correct_choice", "").strip().lower()
            valid_letters = [chr(ord("a") + index) for index in range(len(choices))]
            if correct not in valid_letters:
                self.add_error(
                    "correct_choice",
                    "Enter the letter of one of the listed choices.",
                )
            cleaned["_choices"] = choices
            cleaned["correct_choice"] = correct
        elif item_type == ItemRevision.ItemType.NUMERIC:
            expected = cleaned.get("numeric_expected")
            tolerance = cleaned.get("numeric_tolerance")
            if expected is None:
                self.add_error("numeric_expected", "Enter the expected numeric answer.")
            elif not expected.is_finite():
                self.add_error("numeric_expected", "Expected value must be finite.")
            if tolerance is None:
                tolerance = Decimal("0")
                cleaned["numeric_tolerance"] = tolerance
            if not tolerance.is_finite() or tolerance < 0:
                self.add_error(
                    "numeric_tolerance", "Tolerance must be a finite non-negative number."
                )

        try:
            cleaned["_series"] = self._parse_series(cleaned.get("dataset_series", ""))
        except forms.ValidationError as exc:
            self.add_error("dataset_series", exc)
            cleaned["_series"] = []
        has_stimulus = bool(
            cleaned.get("stimulus_title")
            or cleaned.get("stimulus_body")
            or cleaned.get("_series")
        )
        if has_stimulus and not cleaned.get("stimulus_alt_text", "").strip():
            self.add_error(
                "stimulus_alt_text",
                "Add an accessible description for this dataset or stimulus.",
            )
        return cleaned

    def item_data(self) -> dict:
        return {
            "bank_code": self.cleaned_data["bank_code"],
            "family_code": self.cleaned_data["family_code"],
            "title": self.cleaned_data["title"],
        }

    def answer_spec(self) -> dict:
        item_type = self.cleaned_data["item_type"]
        explanation = self.cleaned_data.get("explanation", "").strip()
        if item_type == ItemRevision.ItemType.MCQ:
            return {
                "choices": [
                    {"id": chr(ord("a") + index), "text": text}
                    for index, text in enumerate(self.cleaned_data["_choices"])
                ],
                "correct": self.cleaned_data["correct_choice"],
                "explanation": explanation,
            }
        if item_type == ItemRevision.ItemType.NUMERIC:
            expected = self.cleaned_data["numeric_expected"]
            tolerance = self.cleaned_data["numeric_tolerance"]
            return {
                "expected": self._json_number(expected),
                "tolerance": self._json_number(tolerance),
                "label": self.cleaned_data.get("answer_label", "").strip()
                or "Your answer",
                "explanation": explanation,
            }
        return {
            "sample_response": self.cleaned_data.get("sample_response", "").strip(),
            "explanation": explanation,
        }

    def revision_data(self) -> dict:
        return {
            "item_type": self.cleaned_data["item_type"],
            "stem": self.cleaned_data["stem"].strip(),
            "answer_spec": self.answer_spec(),
            "difficulty": self.cleaned_data["difficulty"],
            "estimated_minutes": self.cleaned_data["estimated_minutes"],
            "calculator_allowed": self.cleaned_data["calculator_allowed"],
            "source_license": self.cleaned_data["source_license"].strip(),
        }

    def stimulus_data(self) -> dict | None:
        series = self.cleaned_data.get("_series", [])
        title = self.cleaned_data.get("stimulus_title", "").strip()
        body = self.cleaned_data.get("stimulus_body", "").strip()
        alt_text = self.cleaned_data.get("stimulus_alt_text", "").strip()
        if not (title or body or series):
            return None
        return {
            "title": title or "Question data",
            "body": body,
            "kind": Stimulus.Kind.DOTPLOT if series else Stimulus.Kind.TEXT,
            "data": {"series": series},
            "alt_text": alt_text,
            "source_note": self.cleaned_data["source_license"].strip(),
        }


class QuestionTagForm(forms.Form):
    primary_kc = forms.ModelChoiceField(
        label="Primary knowledge component",
        queryset=KnowledgeComponent.objects.none(),
        help_text="The main skill this question provides evidence about.",
    )
    secondary_kcs = forms.ModelMultipleChoiceField(
        label="Secondary knowledge components",
        queryset=KnowledgeComponent.objects.none(),
        required=False,
        help_text="Additional skills directly used and evidenced.",
    )
    context_kcs = forms.ModelMultipleChoiceField(
        label="Context-only knowledge components",
        queryset=KnowledgeComponent.objects.none(),
        required=False,
        help_text="Related context that should not be treated as primary evidence.",
    )

    def __init__(self, *args, revision: ItemRevision, **kwargs):
        self.revision = revision
        if "initial" not in kwargs:
            alignments = revision.kc_alignments.all()
            kwargs["initial"] = {
                "primary_kc": alignments.filter(
                    role=ItemKCAlignment.Role.PRIMARY
                ).values_list("fine_kc_id", flat=True).first(),
                "secondary_kcs": list(
                    alignments.filter(role=ItemKCAlignment.Role.SECONDARY).values_list(
                        "fine_kc_id", flat=True
                    )
                ),
                "context_kcs": list(
                    alignments.filter(role=ItemKCAlignment.Role.CONTEXT).values_list(
                        "fine_kc_id", flat=True
                    )
                ),
            }
        super().__init__(*args, **kwargs)
        queryset = KnowledgeComponent.objects.filter(
            level=KnowledgeComponent.Level.FINE,
            framework__is_active=True,
        ).select_related("framework")
        for name in ("primary_kc", "secondary_kcs", "context_kcs"):
            self.fields[name].queryset = queryset

    def clean(self):
        cleaned = super().clean()
        primary = cleaned.get("primary_kc")
        secondary = list(cleaned.get("secondary_kcs") or [])
        context = list(cleaned.get("context_kcs") or [])
        if primary:
            ids = [primary.pk, *(kc.pk for kc in secondary), *(kc.pk for kc in context)]
            if len(ids) != len(set(ids)):
                raise forms.ValidationError(
                    "Each KC can have only one role. Remove the duplicate selection."
                )
            if any(kc.framework_id != primary.framework_id for kc in secondary + context):
                raise forms.ValidationError("All tags must use one curriculum framework.")
        return cleaned


class RubricCriterionForm(forms.Form):
    key = forms.SlugField(
        max_length=80,
        help_text="A stable short key, such as method or conclusion.",
    )
    label = forms.CharField(max_length=220)
    description = forms.CharField(
        required=False,
        help_text="Describe the observable evidence needed for full credit.",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    max_points = forms.IntegerField(min_value=1, max_value=100, initial=1)
    order = forms.IntegerField(min_value=1, max_value=100, initial=1)

    def __init__(
        self,
        *args,
        rubric: RubricRevision,
        criterion: RubricCriterion | None = None,
        **kwargs,
    ):
        self.rubric = rubric
        self.criterion = criterion
        if criterion is not None and "initial" not in kwargs:
            kwargs["initial"] = {
                "key": criterion.key,
                "label": criterion.label,
                "description": criterion.description,
                "max_points": criterion.max_points,
                "order": criterion.order,
            }
        super().__init__(*args, **kwargs)

    def clean_key(self) -> str:
        key = self.cleaned_data["key"]
        matches = self.rubric.criteria.filter(key=key)
        if self.criterion:
            matches = matches.exclude(pk=self.criterion.pk)
        if matches.exists():
            raise forms.ValidationError("That criterion key is already used in this rubric.")
        return key


class CriterionKCAlignmentForm(forms.Form):
    fine_kc = forms.ModelChoiceField(
        label="Knowledge component", queryset=KnowledgeComponent.objects.none()
    )
    weight = forms.DecimalField(
        min_value=Decimal("0.000001"),
        max_value=Decimal("1"),
        max_digits=8,
        decimal_places=6,
        initial=1,
        help_text="All KC weights for this criterion must add to 1.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fine_kc"].queryset = KnowledgeComponent.objects.filter(
            level=KnowledgeComponent.Level.FINE,
            framework__is_active=True,
        ).select_related("framework")


class BaseCriterionAlignmentFormSet(forms.BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        rows = [
            form.cleaned_data
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE")
        ]
        if not rows:
            raise forms.ValidationError("Add at least one KC alignment.")
        kcs = [row["fine_kc"] for row in rows]
        if len({kc.pk for kc in kcs}) != len(kcs):
            raise forms.ValidationError("A criterion cannot use the same KC twice.")
        if len({kc.framework_id for kc in kcs}) != 1:
            raise forms.ValidationError("Criterion KCs must use one framework.")
        total = sum((row["weight"] for row in rows), Decimal("0"))
        if abs(total - Decimal("1")) > Decimal("0.000001"):
            raise forms.ValidationError("KC weights must sum to 1 exactly.")

    def alignment_values(self) -> list[tuple[KnowledgeComponent, float]]:
        return [
            (form.cleaned_data["fine_kc"], float(form.cleaned_data["weight"]))
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE")
        ]


CriterionAlignmentFormSet = forms.formset_factory(
    CriterionKCAlignmentForm,
    formset=BaseCriterionAlignmentFormSet,
    extra=1,
    can_delete=True,
    max_num=8,
    validate_max=True,
)
