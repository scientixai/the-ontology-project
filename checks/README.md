# TOP Automated Checks

This directory holds the automated validation suite for The Ontology Project (TOP). The same command runs locally and in GitHub Actions.

## Run locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r checks/requirements.txt
.venv/bin/python checks/run_checks.py
```

## What the suite checks

1. **Turtle syntax parsing (`rdflib`):** Parses every live `.ttl` file in the repository (including `core/v1/shapes.ttl`, `core/v1/walkthroughs/*.ttl`, `taxonomy/taxonomy.ttl`, and all test fixtures). The deprecated `legacy/` directory is intentionally out of scope.
2. **Walkthrough SHACL validation (`pyshacl`):** Validates every file in `core/v1/walkthroughs/` against `core/v1/shapes.ttl` with `core/v1/shapes.ttl` loaded as the ontology graph (`ont_graph`, RDFS inference, `advanced=True`) so `sh:targetClass top:CommonEntity` reaches L3 leaf classes.
3. **SHACL shape contract tests (`pyshacl`):** Covers every `sh:NodeShape` declared in `core/v1/shapes.ttl` (currently 7 shapes). Each shape has a good fixture under `checks/fixtures/shacl/good/` that must pass with zero results and a bad fixture under `checks/fixtures/shacl/bad/` that must fail for that exact shape and severity (`sh:Violation` for the six hard shapes, `sh:Warning` for `top:EvidenceShouldVersionShape`). Adding a new `sh:NodeShape` without a matching test case fails the suite.
4. **OWL 2 RL consistency and class satisfiability (`owlrl`, test-only):** Checks `core/v1/shapes.ttl` for OWL 2 RL inconsistency and checks every named `owl:Class` (currently 38) for satisfiability using per-class probe individuals. Also runs two deliberate contradiction fixtures under `checks/fixtures/owl/` (an unsatisfiable class under disjoint parents and a `top:identifier` functional property clash) to prove the reasoner catches real errors.

## Reasoner choice

The suite uses `owlrl` (OWL 2 RL, pure Python) strictly as a test-time check, never as a runtime or product dependency:

- **License:** W3C Software and Document License (`W3C-20150513`), OSI-approved and compatible with Apache 2.0.
- **Install size:** Zero extra footprint beyond `pyshacl`, which already depends on `owlrl` (~19 MB total Python environment, no JVM).
- **Run time:** About 3 to 5 seconds for the entire suite (parsing, SHACL, and OWL checks combined).
- **Scope note:** `core/v1/shapes.ttl` currently defines 38 classes, 33 properties (including `owl:FunctionalProperty` on `top:identifier` and `owl:TransitiveProperty` on `top:withinLocation`), and zero disjointness or `owl:Restriction` axioms. `owlrl` covers OWL 2 RL; if TOP later adds full OWL 2 DL restrictions outside the RL profile, CI can add a JVM-based reasoner such as ROBOT with ELK (Apache 2.0) or HermiT (LGPL 3.0).
