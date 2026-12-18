"""Aqara C1 meal slots backed by one schedule resource."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Final

from zigpy import types
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import EntityPlatform, EntityType, QuirkBuilder

# Five meals can produce fragmented reports. Only edit complete single frames.
SLOTS = range(1, 5)
APPLY = 0x1400
STATUS = 0x1401
LAST_SCHEDULE = 0x1402


class Days(types.enum8):
    """Day masks supported by the editor."""

    Every_day = 127
    Weekdays = 31
    Weekend = 96
    Monday = 1
    Tuesday = 2
    Wednesday = 4
    Thursday = 8
    Friday = 16
    Saturday = 32
    Sunday = 64
    Mon_Wed_Fri_Sun = 85
    Tue_Thu_Sat = 42
    Custom = 0  # Preserve the reported mask when editing another field.


DAY_MASKS = frozenset(Days)


class ScheduleStatus(types.enum8):
    """State of the schedule editor."""

    Waiting_for_report = 0
    Synced = 1
    Edited = 2
    Unconfirmed = 3
    Mismatch = 4
    Unsupported = 5
    Changed_on_device = 6
    Cached = 7


@dataclass(frozen=True)
class Meal:
    """One meal in local wall time."""

    days: int
    hour: int
    minute: int
    portions: int

    def __post_init__(self) -> None:
        """Validate each field before exposing or encoding it."""
        if not (
            1 <= self.days <= 127
            and 0 <= self.hour <= 23
            and 0 <= self.minute <= 59
            and 1 <= self.portions <= 10
        ):
            raise ValueError("Invalid feeder meal")


def decode_schedule(payload: bytes) -> tuple[Meal, ...]:
    """Decode the complete report or refuse to edit it."""
    payload = payload.removesuffix(b"\x00")
    if payload == b"//":
        return ()
    entries = payload.split(b",")
    if len(entries) > len(SLOTS):
        raise ValueError("Too many meals")
    meals = []
    for entry in entries:
        # Firmware 9505 reports 01 instead of 00 after dispensing the meal.
        # This is runtime state, not part of the configured schedule.
        if len(entry) != 10 or not entry.endswith((b"00", b"01")):
            raise ValueError("Unsupported meal format")
        days, hour, minute, portions, _ = bytes.fromhex(entry.decode("ascii"))
        meals.append(Meal(days, hour, minute, portions))
    return tuple(meals)


def encode_schedule(meals: tuple[Meal, ...]) -> bytes:
    """Serialize a nonempty schedule with no overlapping times."""
    if not 1 <= len(meals) <= len(SLOTS):
        raise ValueError("Invalid meal count")
    for a, b in combinations(meals, 2):
        if a.days & b.days and (a.hour, a.minute) == (b.hour, b.minute):
            raise ValueError("Overlapping meals")
    return (
        b",".join(
            bytes((m.days, m.hour, m.minute, m.portions, 0)).hex().encode("ascii")
            for m in meals
        )
        + b"\x00"
    )


class ScheduleAttributes(BaseAttributeDefs):
    """Local editor attributes. Only Apply sends a Zigbee write."""

    apply_schedule: Final = ZCLAttributeDef(
        id=APPLY, type=types.Bool, access="w", manufacturer_code=0x115F
    )
    last_schedule: Final = ZCLAttributeDef(
        id=LAST_SCHEDULE, type=types.LVBytes, access="r", manufacturer_code=0x115F
    )
    schedule_status: Final = ZCLAttributeDef(
        id=STATUS, type=ScheduleStatus, access="r", manufacturer_code=0x115F
    )


# Keep the same attribute IDs and entity names for each slot.
LIMITS = {"hour": (0, 23), "minute": (0, 59), "portions": (1, 10)}
FIELDS = {
    "enabled": types.Bool,
    "days": Days,
    **dict.fromkeys(LIMITS, types.uint8_t),
}
for slot in SLOTS:
    for offset, (field, value_type) in enumerate(FIELDS.items()):
        setattr(
            ScheduleAttributes,
            f"meal_{slot}_{field}",
            ZCLAttributeDef(
                id=APPLY + 16 * slot + offset,
                type=value_type,
                access="rw",
                manufacturer_code=0x115F,
            ),
        )

SCHEDULE_IDS = frozenset(attr.id for attr in ScheduleAttributes)


def editor_values(meals: tuple[Meal, ...]) -> dict[str, int]:
    """Populate enabled slots in report order and reset unused slots."""
    values: dict[str, int] = {}
    for slot in SLOTS:
        enabled = slot <= len(meals)
        meal = meals[slot - 1] if enabled else Meal(Days.Every_day, 0, 0, 1)
        prefix = f"meal_{slot}_"
        values[prefix + "enabled"] = enabled
        values[prefix + "days"] = (
            Days(meal.days) if meal.days in DAY_MASKS else Days.Custom
        )
        values[prefix + "hour"] = meal.hour
        values[prefix + "minute"] = meal.minute
        values[prefix + "portions"] = meal.portions
    return values


def edited_meals(
    values: dict[str, int], original: tuple[Meal, ...]
) -> tuple[Meal, ...]:
    """Build the active list while preserving unrecognized day masks."""
    meals = []
    for slot in SLOTS:
        prefix = f"meal_{slot}_"
        if not values[prefix + "enabled"]:
            continue
        days = values[prefix + "days"]
        if days == Days.Custom:
            if slot > len(original):
                raise ValueError("No reported day mask")
            days = original[slot - 1].days
        meals.append(
            Meal(
                days,
                values[prefix + "hour"],
                values[prefix + "minute"],
                values[prefix + "portions"],
            )
        )
    return tuple(meals)


def add_schedule_entities(builder: QuirkBuilder, cluster_id: int) -> None:
    """Expose a staged editor so changing the hour and minute is atomic."""
    for slot in SLOTS:
        prefix = f"meal_{slot}_"
        placeholders = {"number": str(slot)}
        builder.switch(
            attribute_name=prefix + "enabled",
            cluster_id=cluster_id,
            translation_key="meal_enabled",
            translation_placeholders=placeholders,
            fallback_name=f"Meal {slot} enabled",
        ).enum(
            attribute_name=prefix + "days",
            enum_class=Days,
            cluster_id=cluster_id,
            translation_key="meal_days",
            translation_placeholders=placeholders,
            fallback_name=f"Meal {slot} days",
        )
        for field, (minimum, maximum) in LIMITS.items():
            builder.number(
                attribute_name=prefix + field,
                cluster_id=cluster_id,
                min_value=minimum,
                max_value=maximum,
                step=1,
                mode="box",
                translation_key=f"meal_{field}",
                translation_placeholders=placeholders,
                fallback_name=f"Meal {slot} {field}",
            )
    builder.enum(
        attribute_name="schedule_status",
        enum_class=ScheduleStatus,
        cluster_id=cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="schedule_status",
        fallback_name="Schedule status",
    ).write_attr_button(
        attribute_name="apply_schedule",
        attribute_value=1,
        cluster_id=cluster_id,
        translation_key="apply_schedule",
        fallback_name="Apply schedule",
    )
