"""The extraction contract and deterministic nutrition/date operations."""

import re
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Confidence = Literal["low", "medium", "high"]
MealSlot = Literal["breakfast", "lunch", "dinner", "snack", "unknown"]
Tag = Literal["caffeine", "alcohol", "late_meal", "high_sugar", "fast_food"]
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}
NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g")


def parse_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Use YYYY-MM-DD")
    return date.fromisoformat(value)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class FoodItem(Contract):
    name: str = Field(min_length=1, max_length=200)
    portion: str = Field(min_length=1, max_length=200)
    kcal: float = Field(ge=0, le=100000, allow_inf_nan=False)
    protein_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    carbs_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    fat_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    confidence: Confidence

    def stored(self) -> dict[str, Any]:
        result = self.model_dump()
        for name in NUTRIENTS:
            result[name] = round(result[name], 0 if name == "kcal" else 1)
        result["kcal"] = int(result["kcal"])
        return result


class ParsedMeal(Contract):
    # Null means no date was supplied. The backend supplies the nudge/calendar default.
    date: str | None
    meal_slot: MealSlot
    meal_slot_basis: Literal["explicit", "inferred", "unknown"]
    tags: list[Tag]
    assumptions: list[str] = Field(max_length=12)
    items: list[FoodItem] = Field(min_length=1, max_length=60)

    @field_validator("date")
    @classmethod
    def valid_date_hint(cls, value: str | None) -> str | None:
        if value not in (None, "today", "yesterday"):
            parse_date(value)
        return value

    @model_validator(mode="after")
    def consistent_slot(self) -> "ParsedMeal":
        if (self.meal_slot == "unknown") != (self.meal_slot_basis == "unknown"):
            raise ValueError("Unknown slots must have unknown provenance")
        return self


class Extraction(Contract):
    kind: Literal["food", "summary", "other"]
    meals: list[ParsedMeal] = Field(max_length=30)

    @model_validator(mode="after")
    def food_has_meals(self) -> "Extraction":
        if (self.kind == "food") != bool(self.meals):
            raise ValueError("Only food responses may contain meals")
        return self


def stored_meals(extraction: Extraction, context: dict[str, Any]) -> list[dict[str, Any]]:
    reference = parse_date(context["reference_date"])
    result = []
    for meal in extraction.meals:
        if meal.date == "today":
            meal_date = reference.isoformat()
        elif meal.date == "yesterday":
            meal_date = (reference - timedelta(days=1)).isoformat()
        else:
            meal_date = meal.date or context["default_date"]
        items = [item.stored() for item in meal.items]
        result.append(
            {
                "date": meal_date,
                "date_basis": (
                    "explicit"
                    if meal.date
                    else "nudge"
                    if context.get("replied_nudge_message_id")
                    else "local_date"
                ),
                "meal_slot": meal.meal_slot,
                "meal_slot_basis": meal.meal_slot_basis,
                "confidence": min(
                    (item["confidence"] for item in items), key=CONFIDENCE_RANK.__getitem__
                ),
                "tags": sorted(set(meal.tags)),
                "assumptions": meal.assumptions,
                "items": items,
            }
        )
    return result


def totals(meals: list[dict[str, Any]]) -> dict[str, int | float]:
    return {
        nutrient: (
            int(sum(item[nutrient] for meal in meals for item in meal["items"]))
            if nutrient == "kcal"
            else round(sum(item[nutrient] for meal in meals for item in meal["items"]), 1)
        )
        for nutrient in NUTRIENTS
    }
