"""The extraction contract and deterministic nutrition/date operations."""

import re
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Confidence = Literal["low", "medium", "high"]
MealSlot = Literal["breakfast", "lunch", "dinner", "snack", "unknown"]
ConsumptionTime = Literal["morning", "midday", "afternoon", "evening", "late_night", "unknown"]
Tag = Literal[
    "caffeine",
    "alcohol",
    "late_meal",
    "high_sugar",
    "fast_food",
    "homemade",
    "restaurant",
    "fruit",
    "vegetables",
    "whole_grains",
    "refined_grains",
    "legumes",
    "nuts_seeds",
    "dairy",
    "eggs",
    "poultry",
    "red_meat",
    "processed_meat",
    "fish_seafood",
    "sweets",
    "sugary_drink",
    "coffee",
    "tea",
    "energy_drink",
    "fried_food",
]
SCHEMA_VERSION = 2
TAG_SCHEMA_VERSION = 2
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}
NUTRIENTS = (
    "kcal",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "sugar_g",
    "saturated_fat_g",
    "sodium_mg",
    "caffeine_mg",
)
INTEGER_NUTRIENTS = {"kcal", "sodium_mg", "caffeine_mg"}
MEAL_TIME_DEFAULTS = {"breakfast": "morning", "lunch": "midday", "dinner": "evening"}


def parse_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Use YYYY-MM-DD")
    return date.fromisoformat(value)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Translation(Contract):
    english_description: str = Field(min_length=1, max_length=20000)

    @field_validator("english_description")
    @classmethod
    def nonblank_translation(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Translation must not be blank")
        return value.strip()


class FoodItem(Contract):
    name: str = Field(min_length=1, max_length=200)
    portion: str = Field(min_length=1, max_length=200)
    kcal: float = Field(ge=0, le=100000, allow_inf_nan=False)
    protein_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    carbs_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    fat_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    fiber_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    sugar_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    saturated_fat_g: float = Field(ge=0, le=25000, allow_inf_nan=False)
    sodium_mg: float = Field(ge=0, le=1000000, allow_inf_nan=False)
    caffeine_mg: float = Field(ge=0, le=100000, allow_inf_nan=False)
    tags: list[Tag]
    is_assumed: bool
    confidence: Confidence

    def stored(self) -> dict[str, Any]:
        result = self.model_dump()
        for name in NUTRIENTS:
            result[name] = (
                int(round(result[name])) if name in INTEGER_NUTRIENTS else round(result[name], 1)
            )
        tags = set(self.tags) - {"late_meal", "caffeine"}
        if result["caffeine_mg"] > 0:
            tags.add("caffeine")
        result["tags"] = sorted(tags)
        return result


class ParsedMeal(Contract):
    # Null means no date was supplied. The backend supplies the nudge/calendar default.
    date: str | None
    meal_slot: MealSlot
    meal_slot_basis: Literal["explicit", "inferred", "unknown"]
    consumption_time: ConsumptionTime
    consumption_time_basis: Literal["explicit", "unknown"]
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
        if (self.consumption_time == "unknown") != (self.consumption_time_basis == "unknown"):
            raise ValueError("Unspecified consumption times must have unknown provenance")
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
        consumption_time = meal.consumption_time
        time_basis = meal.consumption_time_basis
        if consumption_time == "unknown" and meal.meal_slot in MEAL_TIME_DEFAULTS:
            consumption_time = MEAL_TIME_DEFAULTS[meal.meal_slot]
            time_basis = "meal_slot"
        tags = set(meal.tags) | {tag for item in items for tag in item["tags"]}
        tags.discard("caffeine")
        tags.discard("late_meal")
        if any(item["caffeine_mg"] > 0 for item in items):
            tags.add("caffeine")
        if consumption_time == "late_night":
            tags.add("late_meal")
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
                "consumption_time": consumption_time,
                "consumption_time_basis": time_basis,
                "confidence": min(
                    (item["confidence"] for item in items), key=CONFIDENCE_RANK.__getitem__
                ),
                "tags": sorted(tags),
                "assumptions": meal.assumptions,
                "items": items,
            }
        )
    return result


def normalized_meal(meal: dict[str, Any]) -> dict[str, Any]:
    """Expose old estimates without inventing nutrients, translations, or eating times."""
    return {
        **meal,
        "consumption_time": meal.get("consumption_time", "unknown"),
        "consumption_time_basis": meal.get("consumption_time_basis", "unknown"),
        "items": [
            {
                **item,
                **{key: item.get(key) for key in NUTRIENTS},
                "tags": item.get("tags", []),
                "is_assumed": item.get("is_assumed"),
            }
            for item in meal["items"]
        ],
    }


def totals(meals: list[dict[str, Any]]) -> dict[str, int | float | None]:
    result = {}
    for nutrient in NUTRIENTS:
        values = [item.get(nutrient) for meal in meals for item in meal["items"]]
        if any(value is None for value in values):
            result[nutrient] = None
        else:
            total = sum(values)
            result[nutrient] = int(total) if nutrient in INTEGER_NUTRIENTS else round(total, 1)
    return result
