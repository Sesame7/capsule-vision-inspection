"""Shared operator terms and their use across the desktop catalogs."""

from pathlib import Path
from unicodedata import normalize

from capsule_vision.localization.catalog import STRINGS, text
from capsule_vision.localization.languages import LANGUAGES, Language
from capsule_vision.localization.translations import EXTRA_STRINGS


def test_glossary_matches_catalog_and_equivalent_labels_in_every_language() -> None:
    path = Path(__file__).resolve().parents[2] / "docs" / "terminology.md"
    checked: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| `"):
            continue
        term, zh, en, _meaning = (c.strip() for c in line.strip("|").split("|"))
        keys = [k.strip("` ") for k in term.split(",")]
        assert STRINGS[keys[0]] == (zh, en), term
        for key in keys:
            assert key not in checked
            checked.add(key)
            for language, translations in EXTRA_STRINGS.items():
                assert translations[key].strip(), (language, key)
            for language in LANGUAGES:
                assert text(key, language) == text(keys[0], language), (language, term)
    assert {
        "batch_id",
        "batch_input",
        "export_run",
        "short_cycles",
        "history_group",
        "pilot_batches",
        "report_inspected",
        "channel",
        "history_channel",
        "page_recipe",
        "recipe_labels",
        "process_reject",
        "plc_reporting",
        "plc_report_failed",
        "report_failed",
        "records_seen_active",
        "records_seen_clear",
        "alarm_name",
        "state_FAULT",
        "batch_review_action",
        "batch.select",
        "batch_select",
        "batch.end",
        "batch_end",
    } <= checked


def test_static_captions_use_consistent_unicode_composition() -> None:
    # Restrict normalization checks to authored captions. Recorded names and
    # machine-supplied values must retain their original spelling and code points.
    for language in LANGUAGES:
        for key in STRINGS:
            caption = text(key, language)
            assert normalize("NFC", caption) == caption, (language, key)


def test_glossary_distinctions_and_counting_units_survive_translation() -> None:
    for language in LANGUAGES:
        for keys in (
            (
                "batch_id",
                "batch_input",
                "export_run",
                "records_cycle",
                "history_group",
                "channel",
            ),
            ("short_cycles", "pilot_batches", "report_inspected"),
            ("state_FAULT", "error", "alarm_name", "ng", "process_reject"),
            (
                "batch_review_action",
                "batch_review_sign",
                "batch_review_confirmation",
                "batch_review_meaning",
            ),
            ("identity_full_name", "identity_set_name", "save"),
            ("channel_count_help", "pilot_channels_help"),
            (
                "plc_report_failed",
                "plc_group_sync_issue",
                "report_font_error",
                "report_failed",
                "report_cancelled",
            ),
            (
                "plc_enabled",
                "plc_starting",
                "plc_active",
                "plc_stopping",
                "plc_disabled",
            ),
            (
                "records_seen_active",
                "records_seen_clear",
                "alarm_activated",
                "alarm_recovered",
            ),
            ("records_all_batches", "records_no_batch", "records_all_accounts"),
            ("process_applying", "process_apply_required", "process_apply_failed"),
            ("processing", "batch_duration", "history_time"),
            ("roi_set_rect", "roi_apply", "save", "roi_applied"),
            ("history_group", "pilot_batches"),
            (
                "state_source_pausing",
                "state_source_paused",
                "state_source_resuming",
                "state_source_stepping",
            ),
            ("web_off", "web_stopped", "web_starting", "web_running"),
            ("service_next_start", "service_off", "web_starting", "state_RUNNING"),
            (
                "comm_write_ok",
                "comm_write_unknown",
                "comm_write_not_sent",
                "comm_write_rejected",
            ),
            (
                "preview_missing_body",
                "preview_competing_bodies",
                "preview_truncated_body",
                "preview_invalid_geometry",
                "preview_ambiguous_body",
                "preview_unusable",
                "preview_insufficient_foreground",
            ),
        ):
            captions = {
                " ".join(normalize("NFKC", text(key, language)).casefold().split())
                for key in keys
            }
            assert len(captions) == len(keys), (language, keys)
        for key, required in (
            ("pilot_channels_help", ("PLC", "NG")),
            ("pilot_batches_help", ("PLC",)),
            ("technical_note", ("NG",)),
            ("report_font_error", ("PDF",)),
            ("short_reporting", ("PLC",)),
            ("plc_reporting", ("PLC",)),
            ("plc_enabled", ("PLC",)),
            ("plc_starting", ("PLC",)),
            ("plc_report_failed", ("PLC",)),
            ("process_apply_failed", ("PLC",)),
            ("comm_write_ok", ("ACK",)),
            ("comm_write_rejected", ("PLC",)),
            ("archive_empty", ("6", "EMPTY")),
            ("archive_group_hint", ("4", "NG", "OK")),
            ("roi_set_rect", ("ROI",)),
            ("roi_distribute", ("ROI",)),
            ("plc_reporting_write_protected", ("PLC",)),
            ("plc_status_write_protected", ("PLC",)),
        ):
            assert all(mark in text(key, language) for mark in required), (
                language,
                key,
            )


def test_regional_terminology_for_batch_channel_cycle_and_capsule() -> None:
    capsule = (
        "preview_missing_body",
        "preview_truncated_body",
        "preview_invalid_geometry",
        "preview_ambiguous_body",
    )
    examples: tuple[tuple[Language, tuple[str, ...], str], ...] = (
        ("zh-TW", ("batch_start_account", "customer_accounts_missing"), "啟動者"),
        # The detector calls the component a "body". Identify the capsule in
        # operator messages where a literal translation suggests a human body.
        ("zh", capsule, "胶囊"),
        ("zh-TW", capsule, "膠囊"),
        ("ja", capsule, "カプセル"),
        ("hi", capsule, "कैप्सूल"),
        ("mr", capsule, "कॅप्सूल"),
        ("bn", capsule, "ক্যাপসুল"),
        ("sw", capsule, "kapsuli"),
        ("vi", capsule, "viên nang"),
        ("mr", ("batch_id", "batch_input", "batch_current", "history_batch"), "बॅच"),
        (
            "mr",
            (
                "channel",
                "history_channel",
                "vision_roi_select",
                "channel_ok",
                "channel_ng",
            ),
            "चॅनेल",
        ),
        (
            "si",
            (
                "channel",
                "history_channel",
                "vision_roi_select",
                "channel_ok",
                "channel_ng",
            ),
            "නාලිකා",
        ),
        (
            "ja",
            (
                "history_cycle",
                "records_cycle",
                "short_cycles",
                "history_ng",
                "history_ok",
                "cycles",
            ),
            "サイクル",
        ),
    )
    for language, keys, term in examples:
        for key in keys:
            assert term.casefold() in text(key, language).casefold(), (language, key)
