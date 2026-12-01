# ✅ Recipe Schemas

Schemas validate a prepared recipe configuration **before** any data is fetched. They can enforce critical workflow requirements or report potential problems as warnings, so users can inspect a configuration without necessarily stopping execution.

> **Running example:** Our [San Diego DEM recipe](recipes.md) targets an arbitrary bounding box. If your team delivers data on quarter-degree tiles, a strict schema can reject regions that do not snap to that grid — caught at compile time, not after a partial download.

## What Is a Recipe Schema?

A schema is a reusable, read-only validator. It receives a prepared recipe configuration and reports whether it meets a particular requirement, along with any findings.

```text
YAML recipe  →  expansion  →  modifiers  →  placeholders  →  schemas  →  execution
                                                                 ↑
                                                        validation policies
```

A schema answers a question about the configured workflow. It does not fetch data, process files, or alter the pipeline. **Strictness controls what happens when validation fails; it does not change what the schema checks.**

## When to Use a Schema

Schemas are especially valuable when a recipe is shared, reused, or run unattended:

| Situation | What a schema catches |
|---|---|
| **Enforcing workflow requirements** | A missing mandatory audit hook or an unexpected region |
| **Standardising production recipes** | Naming conventions, required metadata, or output policies |
| **Validating delivery configuration** | Configured tiling schemes, target CRS, and region boundaries |
| **Catching configuration mistakes** | Contradictory arguments or missing required fields |
| **Inspecting possible problems** | Potential output collisions, unrecognized arguments, or questionable paths |

Use **strict** validation for requirements that must be satisfied before the workflow can run. Use **non-strict** validation for useful diagnostics that can include false positives, such as deliberate intermediate output replacement or parameters forwarded dynamically between components.

Recipe schemas inspect the intended workflow configuration. To verify generated files or data quality, use processing or validation hooks that inspect the actual outputs.

## Using Schemas in YAML

Declare schemas in the top-level `schemas` block. Each entry has a `name` and may provide options in `args`:

```yaml
project:
  name: "My_Strict_Project"

schemas:
  - name: quarter-degree-tile
    args:
      strict: true

region: [-120.0, -119.75, 33.0, 33.25]
```

Here, the `quarter-degree-tile` schema enforces quarter-degree alignment. If the region does not satisfy its rule, compilation fails before fetching data.

### Strict and Non-Strict Validation

Every schema supports the `strict` option:

```yaml
schemas:
  # A failed required workflow check blocks compilation.
  - name: validate-components
    args:
      strict: true

  # Potential output collisions are reported without stopping the recipe.
  - name: validate-outputs
    args:
      strict: false
```

| Setting | On a validation failure | Effect on recipe execution |
|---|---|---|
| `strict: true` | Report an error | Stop compilation by default |
| `strict: false` | Log a warning | Continue compilation |
| Omitted | Use the schema's `default_strict` | Depends on the schema |

The Fetchez `BaseSchema` defaults to `default_strict = True` for backward compatibility. Individual schemas can declare a different default; for example, diagnostic validators such as `validate-outputs`, `validate-parameters`, and `validate-paths` may default to non-strict operation.

A schema's validation result remains the same regardless of `strict`. For example, an output collision is still detected and reported when `strict: false`; it simply becomes advisory rather than blocking.

> **Note:** `strict: false` only affects *reported schema violations*. It does not guarantee that an unknown schema, invalid configuration, or runtime error can be ignored.

### Applying a Schema from the CLI

Schemas can also be requested at invocation time:

```bash
fetchez run -R -120/-119.75/33/33.25 --schema quarter-degree-tile my_strict_project.yaml
```

To run additional diagnostic checks without executing the recipe, use `fetchez recipes validate --schema` (see [Inspecting and Validating Recipes](#inspecting-and-validating-recipes)). Recipe-level `args.strict` is the clearest way to specify an individual schema's enforcement policy.

## Validation Versus Processing

| | Modifier | Schema |
|---|---|---|
| **Purpose** | Change the configuration | Judge the configuration |
| **Effect on pipeline** | Rewrites modules, hooks, or arguments | None — validation is read-only |
| **On failure** | Raises if it cannot apply the change | Error if strict; warning if non-strict |
| **Typical use** | Adapt a recipe to a situation | Enforce a rule or report a diagnostic |

Schemas inspect the resolved configuration without modifying it. If you need to *change* the workflow, use a [modifier](modifiers.md) instead.

## Schema Execution and Failure Handling

Schemas run late in compilation — after bundles and presets expand, modifiers apply their changes, and `%placeholder%` values are substituted. They therefore inspect the workflow that is about to execute, rather than the original YAML alone.

All configured schemas run, and their findings are classified according to each schema's effective strictness:

- **Strict failures** are collected and cause compilation to raise a `ValueError` by default, before any data is fetched.
- **Non-strict failures** are logged as warnings and do not, on their own, prevent compilation or execution.
- **Passing schemas** produce no validation findings.

Schema strictness is distinct from the recipe runner's broader `ignore_failures` policy. Where supported, `ignore_failures=True` may also allow compilation to proceed despite strict schema findings; it is not a substitute for intentionally configuring diagnostic schemas with `strict: false`.

Errors that prevent preparation or initialization — such as an unknown schema name or invalid component configuration — are not ordinary schema findings and may still halt compilation. During multi-region execution, permissive failure handling may cause the affected batch to be skipped.

## Inspecting and Validating Recipes

Compile a recipe to inspect the resolved execution plan without fetching or processing data:

```bash
fetchez recipes compile my_recipe.yaml
```

Validate a recipe without initializing or executing the processing pipeline:

```bash
fetchez recipes validate my_recipe.yaml
```

The validation command uses the same recipe preparation stages as compilation, so it can check expanded bundles and presets, applied modifiers, and resolved placeholders. It runs schemas declared in the recipe and can include additional checks:

```bash
fetchez recipes validate my_recipe.yaml \
  --schema validate-outputs \
  --schema validate-parameters
```

For region-dependent modifiers, provide the region used for the intended run:

```bash
fetchez recipes validate my_recipe.yaml \
  --region=-120/-119.75/33/33.25
```

Advisory findings are displayed as warnings; strict failures are reported as errors and cause an unsuccessful validation exit status. These commands are useful for local debugging and CI without starting an expensive fetch. If your installed CLI supports `--strict`, it can promote advisory failures to blocking failures for that validation invocation without changing the YAML.

## Using Multiple Schemas

Choose small, focused validators whenever possible. This makes it easier to decide which checks should block execution and which should provide guidance.

For example:

```yaml
schemas:
  - name: validate-components
  - name: validate-dependencies

  - name: validate-outputs
    args:
      strict: false

  - name: validate-parameters
    args:
      strict: false

  - name: validate-paths
    args:
      strict: false
```

`validate-components` and `validate-dependencies` enforce essential component requirements. `validate-outputs`, `validate-parameters`, and `validate-paths` can flag questionable configuration without unnecessarily rejecting workflows that use intentional overwrites, dynamically accepted arguments, or runtime-generated paths.

Schemas evaluate independently; one schema's warning does not suppress other checks. Strict errors are collected, so users can address multiple problems from a single validation run.

## Creating Custom Schemas

Schemas are registered components, so you can write your own and register them locally or ship them in an extension. Prefer **one primary validation concern per schema**, and choose a sensible default strictness for that concern:

```python
from fetchez.recipes.schemas.base import BaseSchema


class CheckMyConvention(BaseSchema):
    name = "check-my-convention"
    default_strict = False

    def validate(self, config):
        if not config.get("project", {}).get("name"):
            self.errors.append("Project name is missing.")
```

A recipe can always override the class default:

```yaml
schemas:
  - name: check-my-convention
    args:
      strict: true
```

Append actionable messages to `self.errors`; `BaseSchema.run()` resets findings between runs and returns the validation status and messages. Keep schema validation read-only, and use modifiers for configuration changes.

* **[Plugins & Extensions](/user_guide/plugins_and_extensions.md)** — Register a local schema or package one for distribution
* **[Contributor Guide](/contribute/index.md)** — Implement and test custom schemas

---

**Related:** [Recipe Modifiers](modifiers.md) transform the configuration that schemas validate. [Recipes](recipes.md) covers the overall recipe structure.
