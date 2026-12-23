# Home Assistant 2026.12 Conventions and Marketplace Requirements

Verified on 2026-12-22 against primary Home Assistant sources:

- `home-assistant/core` tag `2026.12.3` (`script/hassfest/manifest.py` and `homeassistant/components/homeassistant/strings.json`)
- `home-assistant/developers.home-assistant` (`docs/creating_integration_manifest.md`, `docs/core/entity.md`, `docs/core/bluetooth/api.md`, `docs/core/integration/brand_images.md`, and 2025/2026 developer blog posts)
- `home-assistant/contributors.home-assistant.io` (`marketplace/guides/integrations.md`, `marketplace/reference/hacs-json.md`, `marketplace/reference/repository-structure.md`, `marketplace/reference/validation.md`, `core/integrations/translations.md`, `core/integrations/brands.md`)
- `hacs/documentation` (`source/docs/marketplace.md`, `source/docs/publish/action.md`)
- PyPI package metadata (`homeassistant==2026.12.3`, `pytest-homeassistant-custom-component==0.13.375`)

## Summary of Findings

### 1. Runtime and Test Environment
- Home Assistant `2026.12.3` requires Python `>=3.14.2`.
- Home Assistant Core now publishes the official `pytest-homeassistant[bluetooth]==2026.12.3` test package (matching the core release version) documented at `contributors.home-assistant.io/marketplace/guides/testing/`. Third-party `pytest-homeassistant-custom-component` pins `homeassistant==2026.10.4` and is incompatible with `2026.12.x`.
- `pytest-homeassistant` requires `addopts = "-p no:respx"` and `pythonpath = ["."]` in `pyproject.toml`.
- Core Bluetooth dependencies (`bleak`, `bleak-retry-connector`) ship with Home Assistant core's `bluetooth_adapters` dependency. Custom integrations must not duplicate core requirements in `manifest.json`.
- `protocol/` remains pure Python with zero Home Assistant imports so other Python projects can reuse it directly.

### 2. Marketplace (formerly HACS) Repository Requirements
Starting in Home Assistant `2026.11`, HACS is built directly into Home Assistant Core under **Settings > Marketplace**. The catalog (`hacs/default`) and validation action (`hacs/action@main`) remain the source of truth.

- **`hacs.json` at repository root is strictly required.** Without it, the Marketplace refuses to install or update the repository.
  - Supported keys used here: `"name"` and `"homeassistant": "2026.12.0"`.
- **Repository layout:** Exactly one integration under `custom_components/twinstar_light/`, `hacs.json`, `README.md`, and `LICENSE` at the repository root.
- **README exclusion markers (new in 2026.12):** Sections meant only for GitHub (such as installation badges and install instructions) should be wrapped in `<!-- ha-marketplace:exclude-start -->` and `<!-- ha-marketplace:exclude-end -->` so the Marketplace hides redundant install text below its Install button.
- **Brand images (`brand/` directory inside the integration):** Starting in Home Assistant `2026.3`, custom integrations ship their own brand images in `custom_components/<domain>/brand/`. The Marketplace `brands` validation check requires at least `icon.png` (256x256 PNG, transparent background, trimmed). We include both `icon.png` (256x256) and `icon@2x.png` (512x512) using an original neutral aquarium light icon (not Twinstar's logo and not Home Assistant branded).

### 3. `manifest.json` Schema and Key Ordering (2026.12.3)
Verified directly against `script/hassfest/manifest.py` in `home-assistant/core@2026.12.3`:

- **Key ordering:** `domain` first, `name` second, then all remaining keys in strict alphabetical order.
- **Required custom integration keys:** `domain`, `name`, `codeowners`, `documentation`, `issue_tracker`, `version` (valid AwesomeVersion/SemVer).
- **Recommended keys for Bluetooth and Marketplace:**
  - `bluetooth`: list of matchers (`local_name` must not contain wildcard patterns in the first 3 characters, `"Twinstar*"`, `"TWINSTAR*"`, and `"LightControl*"` are valid, and `"connectable": true` is specified explicitly).
  - `categories`: 1 to 3 valid keys from `homeassistant/components/homeassistant/strings.json`. Verified valid keys for this integration: `["lighting.led_strips_controllers", "pets"]` (`pets` explicitly covers aquariums). Missing `categories` produces a HACS action warning, and unknown categories fail validation.
  - `config_flow`: `true`.
  - `connectivity`: `["bluetooth"]` (verified in `integration_connectivity` in 2026.12.3, enables Marketplace filtering).
  - `dependencies`: `["bluetooth_adapters"]`.
  - `integration_type`: `"device"` (each config entry represents one light controller).
  - `iot_class`: `"local_polling"`.
  - `loggers`: `["custom_components.twinstar_light.protocol"]`.
  - `requirements`: `[]` (all runtime dependencies are provided by core's `bluetooth_adapters`).

### 4. Translations
- Per `contributors.home-assistant.io/core/integrations/translations/#custom-integrations` and `/marketplace/guides/integrations/#translations`:
  - **Custom integrations do not use `strings.json`.** Home Assistant only reads compiled files from `translations/`.
  - Ship complete files under `custom_components/twinstar_light/translations/en.json`.
  - Do not use `[%key:...%]` references in `translations/en.json`, because custom integrations do not run core's compile step and raw reference markers would appear in the UI. Write every string out in full.
  - Hassfest validates `translations/en.json` directly for custom integrations.

### 5. Entity Naming (2026.11+)
- Every entity sets `_attr_has_entity_name = True`.
- The primary feature entity (`light`) sets `_attr_name = None` so it inherits the device name directly.
- Sub-entities never hardcode English `_attr_name` strings. Instead, they set `_attr_translation_key` backed by `translations/en.json` using sentence case (for example `"Red channel"`, `"Timer 1 on time"`).
- **Device class exception:** When an entity uses a standard `device_class` that Home Assistant automatically names (such as `SensorDeviceClass.SIGNAL_STRENGTH` -> `"Signal strength"`), omit `_attr_translation_key` so hassfest does not flag a redundant translation key.
- Entity names describe only the entity itself, never repeating the device name or area.

### 6. 2025/2026 Core API Conventions
- **Light platform (2026.2):** `supported_color_modes` and `color_mode` are mandatory. Deprecated `COLOR_MODE_*`, `SUPPORT_*`, and mired attributes were removed. Standard controllers use `{ColorMode.BRIGHTNESS}` and `ColorMode.BRIGHTNESS`. Pro controllers use `{ColorMode.RGBW}` and `ColorMode.RGBW`.
- **Platform entity services (2025.9):** Register entity services in `async_setup` via `homeassistant.helpers.service.async_register_platform_entity_service` rather than `platform.async_register_entity_service` during platform setup.
- **Central config flow abort reasons (2026.9):** Core helpers (`async_set_unique_id`, `async_update_reload_and_abort`) automatically resolve standard abort reasons (`already_configured`, `already_in_progress`, `reconfigure_successful`, `no_devices_found`) from the `homeassistant` domain. When calling `async_abort` directly for a core reason, pass `translation_domain=HOMEASSISTANT_DOMAIN`. Keep custom abort reasons (`not_twinstar_device`, `cannot_connect`, `device_busy`) in `translations/en.json`.
- **Config entry runtime data:** Store the coordinator on `entry.runtime_data` with a typed `ConfigEntry[TwinstarCoordinator]` alias rather than `hass.data[DOMAIN]`.
- **Reconfigure and Bluetooth address updates:** Implement `async_step_reconfigure` using `self.async_update_reload_and_abort` so users can switch a config entry to a replacement light or updated Bluetooth address. Also handle `async_step_bluetooth` updates to existing entries gracefully.
- **Entity lifecycle (2026.10/2026.11):** Avoid relying on entity removal/re-add during `entity_id` renames. Register cleanup callbacks with `self.async_on_remove(...)` when subscribing to external listeners.

### 7. CI Validation
Marketplace catalog submission requires two GitHub Actions workflows:
1. `home-assistant/actions/hassfest@master`
2. `hacs/action@main` with `category: "integration"`

Plus our own test, lint, and type-check workflow (`pytest`, `ruff`, `mypy --strict`).

## Departures from `SPEC.md` Required by Current Docs

1. **Omit `strings.json`, ship `translations/en.json` only.** `SPEC.md` sections 3 and 6 listed "`strings.json` plus `translations/en.json`". Current official custom integration docs explicitly state custom integrations do not use `strings.json` and must ship complete resolved strings in `translations/en.json` with no `[%key:...%]` references.
2. **Add `custom_components/twinstar_light/brand/icon.png` and `icon@2x.png`.** `SPEC.md` section 6 listed `icons.json` but did not list `brand/`. Current Home Assistant (2026.3+) and Marketplace validation require a `brand/` directory with at least `icon.png` for custom integrations.
3. **Add `categories` and `connectivity` to `manifest.json`.** Not listed in `SPEC.md`, but validated by HACS/Marketplace (`categories: ["lighting.led_strips_controllers", "pets"]`, `connectivity: ["bluetooth"]`).
4. **Use `service.async_register_platform_entity_service` in `async_setup`.** Follows the 2025.9 entity service registration API rather than legacy per-platform registration.
5. **Use `<!-- ha-marketplace:exclude-start/end -->` in `README.md`.** Takes advantage of the 2026.12 Marketplace README filtering for GitHub-only install steps.
6. **Omit `translation_key` on `SensorDeviceClass.SIGNAL_STRENGTH`.** Follows Home Assistant's no-redundant-translation-key rule for standard device classes.
7. **Target Python `>=3.14.2` in `pyproject.toml` for the Home Assistant 2026.12 test environment**, while keeping `protocol/` compatible with standard Python 3.11+ syntax and zero Home Assistant imports.
8. **Use official `pytest-homeassistant[bluetooth]==2026.12.3` instead of `pytest-homeassistant-custom-component`.** `SPEC.md` section 8 named `pytest-homeassistant-custom-component`, whose latest release (`0.13.375`) pins `homeassistant==2026.10.4`. Official Home Assistant Marketplace testing docs now recommend `pytest-homeassistant[bluetooth]` pinned to the target Home Assistant version.
