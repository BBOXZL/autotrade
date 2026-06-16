# AI Provider Schema Policy

Internal schema version: 1

Supported provider schema versions: 1, 2

Deprecated provider schema versions: 0

Provider output must never include TradeAction, order sizing, account instructions, exchange requests, or executable trading decisions. The AI adapter may only return image-analysis evidence for the signal parser. All executable actions must still be created later through StandardSignal, risk checks, and TradeAction.

Version handling:

- Provider schema v1 is the internal image-analysis contract and is validated directly.
- Provider schema v2 is accepted only through the explicit migration path in `autotrade.adapters.ai.migrate_image_analysis_schema`.
- Deprecated provider schema v0 is not migrated because its field names are ambiguous and too easy to confuse with executable intent.
- Unsupported versions must fail with AI_SCHEMA_UNSUPPORTED_VERSION.
- Missing `schema_version` must fail schema validation before any StandardSignal can be created.

Compatibility fixtures:

- tests/fixtures/ai_provider/openai_chart_schema_v1.json
- tests/fixtures/ai_provider/vision_provider_schema_v2.json
- tests/fixtures/ai_provider/deprecated_schema_v0.json

When adding provider variants, add a fixture first, verify it fails or migrates for the intended reason, then update the adapter. Do not silently accept a new provider shape without a fixture and a policy update.
