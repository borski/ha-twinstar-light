"""Controller model definitions, capability matrix, and detection rules."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from .state import FirmwareVersion

SERVICE_UUID = "00000180-0000-1000-8000-00805f9b34fb"
WRITE_CHAR_UUID = "0000dead-0000-1000-8000-00805f9b34fb"
READ_CHAR_UUID = "0000fef4-0000-1000-8000-00805f9b34fb"
CLOCK_CHAR_UUID = "0000fef5-0000-1000-8000-00805f9b34fb"
OTA_CHAR_UUID = "0000feed-0000-1000-8000-00805f9b34fb"

_BASE_BLE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"
_SHORT_HEX_RE = re.compile(r"^(?:0x)?([0-9a-f]{4})$")
_B_PLUS_RE = re.compile(r"(^|[^a-z0-9])b\s*\+")
_PRO_WORD_RE = re.compile(r"(^|[^a-z0-9])pro([^a-z0-9]|$)")
_STANDARD_WORD_RE = re.compile(r"(^|[^a-z0-9])standard([^a-z0-9]|$)")
_VERSION_RE = re.compile(r"(?:^|[^a-z0-9])v(\d+)(?:$|[^0-9])")


def normalize_gatt_uuid(uuid: object) -> str:
    """Normalize a 16-bit or 128-bit BLE GATT UUID string to lowercase 128-bit form."""
    text = str(uuid).strip().lower()
    match = _SHORT_HEX_RE.match(text)
    if match:
        return f"0000{match.group(1)}{_BASE_BLE_UUID_SUFFIX}"
    return text


def is_ota_characteristic(uuid: object) -> bool:
    """Return True if the given characteristic specifier targets the forbidden 0xfeed OTA char."""
    return normalize_gatt_uuid(uuid) == OTA_CHAR_UUID


class ProductType(StrEnum):
    """Supported Twinstar LightControl controller models."""

    STANDARD_V1 = "standard_v1"
    STANDARD_V2 = "standard_v2"
    STANDARD_V3 = "standard_v3"
    STANDARD_V4 = "standard_v4"
    PRO_V1 = "pro_v1"
    PRO_V2 = "pro_v2"
    PRO_V3 = "pro_v3"
    PRO_V4 = "pro_v4"
    PRO_B_PLUS = "pro_b_plus"


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Declarative capability and dialect table entry for one controller model.

    All model-specific differences and unverified hardware assumptions live here
    so adding a model or updating a hardware behavior is a single-place change.
    """

    product_type: ProductType
    model_name: str
    protocol_version: int
    is_pro: bool
    has_rgbw: bool
    has_boost: bool
    boost_slots: int
    has_timer1: bool
    has_timer2: bool
    has_timer2_color: bool
    plant_start_days: int
    uppercase_power: bool
    clock_via_characteristic: bool
    combined_level_write: bool
    low_brightness_turn_on_quirk: bool
    command_terminator: bytes = b""
    supports_manual_boost: bool = False
    boost_off_uses_zero_time: bool = False
    channels_independent_of_master: bool = True
    timer1_clears_timer2: bool = False
    manual_boost_auto_expires: bool = False


MODEL_CAPABILITIES: dict[ProductType, ModelCapabilities] = {
    ProductType.STANDARD_V1: ModelCapabilities(
        product_type=ProductType.STANDARD_V1,
        model_name="LightControl Standard v1",
        protocol_version=1,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer1=True,
        has_timer2=False,
        has_timer2_color=False,
        plant_start_days=25,
        uppercase_power=False,
        clock_via_characteristic=False,
        combined_level_write=False,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=False,
        manual_boost_auto_expires=False,
    ),
    ProductType.STANDARD_V2: ModelCapabilities(
        product_type=ProductType.STANDARD_V2,
        model_name="LightControl Standard v2",
        protocol_version=2,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=False,
        plant_start_days=60,
        uppercase_power=False,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
    ProductType.STANDARD_V3: ModelCapabilities(
        product_type=ProductType.STANDARD_V3,
        model_name="LightControl Standard v3",
        protocol_version=3,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=False,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
    ProductType.STANDARD_V4: ModelCapabilities(
        product_type=ProductType.STANDARD_V4,
        model_name="LightControl Standard v4",
        protocol_version=4,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=False,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
    ProductType.PRO_V1: ModelCapabilities(
        product_type=ProductType.PRO_V1,
        model_name="LightControl Pro v1",
        protocol_version=1,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=1,
        has_timer1=True,
        has_timer2=False,
        has_timer2_color=False,
        plant_start_days=25,
        uppercase_power=False,
        clock_via_characteristic=False,
        combined_level_write=False,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=True,
        boost_off_uses_zero_time=True,
        channels_independent_of_master=True,
        timer1_clears_timer2=False,
        manual_boost_auto_expires=False,
    ),
    ProductType.PRO_V2: ModelCapabilities(
        product_type=ProductType.PRO_V2,
        model_name="LightControl Pro v2",
        protocol_version=2,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=2,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=False,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=True,
        boost_off_uses_zero_time=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
    ProductType.PRO_V3: ModelCapabilities(
        product_type=ProductType.PRO_V3,
        model_name="LightControl Pro v3",
        protocol_version=3,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=2,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=True,
        command_terminator=b"",
        supports_manual_boost=True,
        boost_off_uses_zero_time=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
    ProductType.PRO_V4: ModelCapabilities(
        product_type=ProductType.PRO_V4,
        model_name="LightControl Pro v4",
        protocol_version=4,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=2,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=True,
        boost_off_uses_zero_time=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
    ProductType.PRO_B_PLUS: ModelCapabilities(
        product_type=ProductType.PRO_B_PLUS,
        model_name="LightControl Pro B+",
        protocol_version=3,
        is_pro=True,
        has_rgbw=True,
        has_boost=False,
        boost_slots=0,
        has_timer1=True,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        low_brightness_turn_on_quirk=False,
        command_terminator=b"",
        supports_manual_boost=False,
        channels_independent_of_master=True,
        timer1_clears_timer2=True,
        manual_boost_auto_expires=False,
    ),
}

_VERSION_TO_TYPE: dict[tuple[bool, int], ProductType] = {
    (False, 1): ProductType.STANDARD_V1,
    (False, 2): ProductType.STANDARD_V2,
    (False, 3): ProductType.STANDARD_V3,
    (False, 4): ProductType.STANDARD_V4,
    (True, 1): ProductType.PRO_V1,
    (True, 2): ProductType.PRO_V2,
    (True, 3): ProductType.PRO_V3,
    (True, 4): ProductType.PRO_V4,
}


def get_capabilities(product_type: ProductType) -> ModelCapabilities:
    """Return the capability table entry for a given product type."""
    return MODEL_CAPABILITIES[product_type]


def detect_product_type_from_name(name: str) -> ProductType:
    """Detect the Twinstar controller model from its BLE advertised name.

    Rules:
    - Name matching `(^|[^a-z0-9])b\\s*\\+` (case-insensitive) -> PRO_B_PLUS.
    - Contains the word `pro` -> pro family, otherwise standard family.
    - `v<N>` selects version N (clamped to 1..4).
    - Without `v<N>`: version 1, except names starting with `twinstar`, not
      containing `light`, and containing `standard` or `pro`, which are version 3.
    """
    normalized = name.strip().lower()
    if _B_PLUS_RE.search(normalized):
        return ProductType.PRO_B_PLUS

    is_pro = bool(_PRO_WORD_RE.search(normalized))
    has_standard = bool(_STANDARD_WORD_RE.search(normalized))

    version_match = _VERSION_RE.search(normalized)
    if version_match:
        raw_version = int(version_match.group(1))
        version = max(1, min(4, raw_version))
    elif (
        normalized.startswith("twinstar")
        and "light" not in normalized
        and (is_pro or has_standard)
    ):
        version = 3
    else:
        version = 1

    return _VERSION_TO_TYPE[(is_pro, version)]


def refine_product_type_from_version(
    detected: ProductType,
    firmware: FirmwareVersion,
) -> ProductType:
    """Refine a name-detected product type using the device's `version` reply."""
    if firmware.is_bline or "bline" in firmware.raw.lower():
        return ProductType.PRO_B_PLUS

    if firmware.major == 1:
        caps = get_capabilities(detected)
        return ProductType.PRO_V1 if caps.is_pro else ProductType.STANDARD_V1

    return detected
