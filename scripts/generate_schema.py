from __future__ import annotations

import json
from pathlib import Path

from pccp.domain import DRAFT_PAYLOAD_MODELS, PAYLOAD_MODELS, CanonicalEvent, EventDraft


def main() -> None:
    bundle = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "PCCP core v1 prototype schema bundle",
        "bundle_version": "0.2.0",
        "event_draft": EventDraft.model_json_schema(),
        "canonical_event": CanonicalEvent.model_json_schema(),
        "payloads": {
            name: model.model_json_schema() for name, model in sorted(DRAFT_PAYLOAD_MODELS.items())
        },
        "compatibility_payloads": {
            name: model.model_json_schema() for name, model in sorted(PAYLOAD_MODELS.items())
        },
    }
    target = Path(__file__).parents[1] / "schemas" / "core-v1.schema-bundle.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
