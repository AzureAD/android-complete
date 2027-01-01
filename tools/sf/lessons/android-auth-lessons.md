# Android Auth Engineering Lessons (Offline Grounding Corpus)

Verified repository invariants for `common`, `msal`, `broker`, `adal`, and `authenticator`. Apply every relevant rule during design, planning, and implementation.

## Feature Flags & Flighting
- **Default-off contract**: Every runtime behavior change must be gated behind a default-off flight (`CommonFlight`, `BrokerFlight`, or `EcsFlight`) with Boolean `false` code/failure/production defaults and zero off-path side effects or allocations.
- **Broker vs. App process defaults**: When a key exists in both `CommonFlight` and `BrokerFlight`, the Broker process reads the `BrokerFlight` default for Common reads, while MSAL/OneAuth app processes use `CommonFlight`'s compile-time default.
- **Authenticator ECS rollout capabilities**: Android Authenticator does NOT send a ring, audience, or dogfood parameter to ECS (`EcsProvider.kt` / `AuthenticatorEcsManager.kt` only send `Region`, `Model`, `Manufacturer`, `AppVersion`, `AndroidApiLevel`, `AuthenticationFlavor`, `Platform`, plus `TenantID` only for already-stored accounts). Early validation uses Debug builds -> Staging ECS (`config.edge.skype.net`) or flighted test APKs (`LocalFlightsProvider`), and production uses Release builds -> Production ECS (`config.edge.skype.com`) percentage rollout (optionally gated on `AppVersion`). Never design rollout plans around non-existent ECS rings.
- **Common flight governance PR gate**: Any newly added or materially changed `CommonFlight` entry requires `FlightMeta.premortem = "<repo-relative-path>.md"` pointing to an existing same-repository Markdown file (`common/docs/premortem/...`), enforced by `common4j.yml` `flight_governance`.

## Telemetry & OpenTelemetry
- **Broker dual-enum allowlist**: Broker exports span attributes only when their name exists in `broker4j`'s `AttributeName` (`DefaultAttributeFilter` uses `valueOf`). Any `common4j` attribute emitted inside Broker needs a matching `broker4j` `AttributeName` entry.
- **Sampler tests**: Adding a new `SpanName` requires updating OpenTelemetry sampler expectation tests.
- **Funnel UX spans**: Funnel-UX journey spans must use the exact case-sensitive `UX_Funnel_` prefix without renaming existing operation spans.
- **Logging & Privacy**: Always use the custom `Logger` class (never `android.util.Log`), declare a per-method `methodTag` (`"$TAG:methodName"` / `TAG + ":methodName"`), and never log PII, tokens, UPNs, or secrets.

## Build, ABI & Repository Rules
- **Authenticator specifics**: Gradle root is `authenticator/PhoneFactor/` (base branch `working`). Authenticator enforces strict Detekt `build.maxIssues=0` (`LongMethod` < 60 code lines, `ComplexMethod` < 15, `LongParameterList` <= 12 constructor/function params, `TooManyFunctions` < 15 non-private/non-overridden functions) and a zero-drop aggregate JVM JaCoCo LINE coverage gate (`compare_coverage.py`); Android-test compilation alone does not satisfy it, so every new Kotlin branch needs JVM unit test coverage. Constructor or wiring changes to registration ViewModels/use cases (such as `EntraAddAccountViewModel` or `FirstMfa*`) must also pass `:ScenarioValidation:appScenarioTest`.
- **Android light/dark drawable resources**: Always place default/light-mode drawables in base `res/drawable/` and dark-mode overrides in `res/drawable-night/`. Never place light drawables in `res/drawable-notnight/` without a base `res/drawable/` resource (triggers `MissingDefaultResource` failures in `lintReport`).
- **Mixed Java/Kotlin + Lombok**: In `common4j` and `broker4j`, `compileKotlin` runs before Lombok; declare explicit Java getters/setters when calling Lombok-annotated Java classes from Kotlin in the same module.
- **Java/Kotlin ABI**: Preserve binary and source ABI (`@JvmOverloads`, `@JvmStatic`, no breaking removals on public/IPC contracts, especially `OneAuthSharedFunctions` and broker IPC bundles).
- **PR validation**: Put `Fixes AB#<id>` on its own line with NO trailing punctuation (Common's AB# validation treats an adjacent period as part of the ID).
- **Never edit CI/lint configs to pass builds**: Never modify `.pipelines/**`, `azure-pipelines/**`, `.github/workflows/**`, `detekt*.yml`, `checkstyle*.xml`, or `local.properties` unless explicitly scoped to a pipeline PBI.

## Vertical PBI Slicing
- Keep each flight declaration, its consuming logic, telemetry, tightly coupled UI fixes, and Tier 1/Tier 2 tests inside the **same vertical PBI/PR**.
- Never split dead flight-declaration PBIs, telemetry-only PBIs, or artificial horizontal layer slices (flags vs. use-cases vs. ViewModel vs. UI/tests).
- Include one dedicated post-implementation pre-mortem child PBI depending on all implementation PBIs.
