---
title: "Primitive Types"
sidebar:
  order: 3
---

This legacy note describes an earlier primitive discovery design. For current deployable primitive contracts, use [Package types](../package-types/) and [Targets matrix](../targets-matrix/).

## Reference files

Context files (`*.context.md`, `*.memory.md`) are reference files that instructions link to. Keep them in `.apm/context/` (or `.apm/memory/`) and link them from an instruction by a path relative to that instruction, for example `[architecture](../context/arch.context.md)`.

`apm compile` resolves each link from the instruction that holds it, in every generated `AGENTS.md` and `CLAUDE.md`:

- A path relative to the instruction wins. A project instruction links the project's file and a dependency's instruction links its own package's copy, even when another package ships the same file name. In a consumer project, `apm compile` reads the deployed copy of a dependency's instruction when there is one, so its link points where install pointed it; without a deployed copy, compile reads the package's own file.
- A bare file name such as `arch.context.md` resolves only when exactly one package ships that name. Otherwise the link stays as written and compile prints one warning naming every candidate.
- A path that names no file falls back only to a same-name file in the instruction's own package, never to another package's copy.
- `--single-agents` still inlines each linked file, and finds it the same way.
- A link must stay inside its own package (the project root for project instructions, however deep their `.apm` folder sits). A `../` path or a symlink that leads out of the package is left as written and named once.
- Qualified names (`package:file.context.md`) are not supported.

At install, an explicit relative path to an existing file inside the authoring package takes precedence over a registered file of the same name. Bare names and paths that do not match use install's existing lookup, which checks the registered name before trying relative paths. Links with a `#fragment` or `?query` use relative asset lookup and keep their suffix.

For content used only by a skill, put it in that skill's `references/` folder and link it from `SKILL.md` as `references/<file>.md`.

## Overview

The enhanced primitive discovery system extends the existing primitive discovery functionality to support:

- **Dependency-aware discovery**: Scan primitives from both local `.apm/` directories and dependency packages in `apm_modules/`
- **Source tracking**: Every primitive knows where it came from (`local` or `dependency:{package_name}`)
- **Priority system**: Local primitives always override dependency primitives; dependencies processed in declaration order
- **Conflict detection**: Track when multiple sources provide the same primitive and report which source wins

## Key Features

### 1. Source Tracking

All primitive models (`Chatmode`, `Instruction`, `Context`, `Skill`) now include an optional `source` field:

```python
from apm_cli.primitives import Chatmode

# Local primitive
chatmode = Chatmode(
    name="assistant", 
    file_path=Path("local.agent.md"),
    description="Local assistant",
    apply_to=None,
    content="...",
    source="local"  # New field
)

# Dependency primitive  
dep_chatmode = Chatmode(
    name="reviewer",
    file_path=Path("dep.agent.md"), 
    description="Dependency assistant",
    apply_to=None,
    content="...",
    source="dependency:company-standards"  # New field
)
```

### 2. Enhanced Discovery Functions

#### `discover_primitives_with_dependencies(base_dir=".")`

Main enhanced discovery function that:
1. Scans local `.apm/` directory (highest priority)
2. Scans dependency packages in `apm_modules/` (lower priority, in declaration order)
3. Applies conflict resolution (local always wins)
4. Returns `PrimitiveCollection` with source tracking and conflict information

#### `discover_primitives(base_dir=".")`

Original discovery function - unchanged for backward compatibility. Only scans local primitives.

### 3. Conflict Detection

The `PrimitiveCollection` class now tracks conflicts when multiple sources provide primitives with the same name:

```python
collection = discover_primitives_with_dependencies()

# Check for conflicts
if collection.has_conflicts():
    for conflict in collection.conflicts:
        print(f"Conflict: {conflict}")
        # Output: "chatmode 'assistant': local overrides dependency:company-standards"
```

### 4. Priority System

1. **Local primitives always win**: Primitives in local `.apm/` directory override any dependency primitives with the same name
2. **Dependency order matters**: Dependencies are processed in the order declared in `apm.yml`; first declared dependency wins conflicts with later dependencies

### 5. Source-based Filtering

```python
collection = discover_primitives_with_dependencies()

# Get primitives by source
local_primitives = collection.get_primitives_by_source("local")
dep_primitives = collection.get_primitives_by_source("dependency:package-name")

# Get conflicts by type
chatmode_conflicts = collection.get_conflicts_by_type("chatmode")
```

## Usage Examples

### Basic Enhanced Discovery

```python
from apm_cli.primitives import discover_primitives_with_dependencies

# Discover all primitives (local + dependencies)
collection = discover_primitives_with_dependencies("/path/to/project")

print(f"Total primitives: {collection.count()}")
print(f"Conflicts detected: {collection.has_conflicts()}")

for primitive in collection.all_primitives():
    print(f"- {primitive.name} from {primitive.source}")
```

### Handling Conflicts

```python
collection = discover_primitives_with_dependencies()

if collection.has_conflicts():
    print("Conflicts detected:")
    for conflict in collection.conflicts:
        print(f"  - {conflict.primitive_name}: {conflict.winning_source} wins")
        print(f"    Overrides: {', '.join(conflict.losing_sources)}")
```

### Dependency Declaration Order

The system reads `apm.yml` to determine the order in which direct dependencies should be processed. Transitive dependencies (resolved automatically via dependency chains) are read from `apm.lock.yaml` and appended after direct dependencies:

```yaml
# apm.yml
name: my-project
version: 1.0.0
dependencies:
  apm:
    - company/standards#v1.0.0
    - team/workflows
    - user/utilities
```

Direct dependencies are processed first, in declaration order. Transitive dependencies from `apm.lock.yaml` are appended after. If multiple dependencies provide primitives with the same name, the first one declared wins.

## Directory Structure

The enhanced discovery system expects this structure:

```
project/
├── apm.yml                           # Dependency declarations
├── .apm/                             # Local primitives (highest priority)
│   ├── agents/
│   ├── instructions/
│   └── context/
└── apm_modules/                      # Dependency primitives
    ├── company/
    │   └── standards/                # From company/standards
    │       └── .apm/
    │           ├── agents/
    │           └── instructions/
    ├── team/
    │   └── workflows/                # From team/workflows
    │       └── .apm/
    │           └── context/
    └── user/
        └── utilities/                # From user/utilities
            └── .apm/
                └── instructions/
```

## Backward Compatibility

All changes are fully backward compatible:

- Existing `discover_primitives()` function unchanged
- Existing primitive constructors work unchanged (source field is optional)
- Existing `PrimitiveCollection` methods work unchanged
- All existing tests continue to pass

## Integration Points

The enhanced discovery system integrates with:

- **APM Package Models**: Uses `APMPackage` and `DependencyReference` from Task 1 to parse `apm.yml`
- **Existing Parser**: Extends existing primitive parser with optional source parameter
- **Future Compilation**: Prepared for integration with compilation system for source attribution

## Technical Details

### Conflict Resolution Algorithm

1. Create empty `PrimitiveCollection`
2. Scan local `.apm/` directory, add all primitives with `source="local"`
3. Parse `apm.yml` to get dependency declaration order
4. For each dependency in order:
   - Scan `apm_modules/{dependency}/.apm/` directory
   - Add primitives with `source="dependency:{dependency}"`
   - If primitive name conflicts with existing primitive:
     - Keep existing primitive (higher priority)
     - Record conflict with losing source information

Conflict detection uses O(1) name-indexed lookups, so performance remains constant regardless of collection size.

### Error Handling

- Gracefully handles missing `apm_modules/` directory
- Gracefully handles missing `apm.yml` file
- Gracefully handles invalid dependency directories
- Continues processing other dependencies if one fails
- Reports warnings for unparseable primitive files

## Testing

Comprehensive test suite in `tests/unit/primitives/test_enhanced_discovery.py` covers:

- Source tracking functionality
- Conflict detection accuracy
- Priority system validation
- Dependency order parsing
- Backward compatibility
- Edge cases and error conditions

Run tests with:

```bash
python -m pytest tests/unit/primitives/test_enhanced_discovery.py -v
```
