# ADR-073: Policy-Enveloped Contract & Plugin Architecture

- **Status:** Accepted (M2)
- **Supersedes:** ADR-066 (hardcoded 3-CLI list) once plugin discovery & membrane wiring complete

## Context

ADR-066 enforced privacy by hardcoding three CLI binaries (`claude`, `cursor-agent`, `copilot`).
As Koku expands to serve Gemini CLI, Antigravity, local loopback models, and external work
connectors across Linux, macOS, and Windows, coupling security to a fixed binary list becomes
brittle and prevents clean optional plugin packaging.

## Decision

1. Define three narrow capability protocols in `src/koku/contracts/providers.py` (stdlib only):
   - `SynthesisProvider` (never invoked on the interactive read/recall path)
   - `EmbeddingProvider` / `RerankProvider` (local/offline CPU ONNX or `hash-768-v1`)
   - `ConnectorProvider` (external trackers across Tiers 1–3)
2. Enforce security centrally in `src/koku/security/membrane.py` (`ProviderMembrane`) instead of
   inside plugins:
   - `Locality × Sensitivity`: `confidential`, `personal`, and `sealed` never cross
     `REMOTE_NETWORK`; `sealed` never enters any provider.
   - `AuthzGrant` check before execution.
   - `BudgetGuard` hard per-call token cap.
   - Pre-egress `Redactor` scrubbing.
3. Preserve existing ADR-066 pre-tool hooks (`.claude/hooks/block-external-models.py`) until the
   full CLI/connector migration completes.
