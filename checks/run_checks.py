#!/usr/bin/env python3
"""Automated validation suite for The Ontology Project (TOP).

Runs four check suites in one command:
1. Turtle syntax parsing across every live .ttl file (legacy/ excluded).
2. SHACL validation of core/v1/walkthroughs/*.ttl against core/v1/shapes.ttl.
3. Positive and negative SHACL contract tests for every sh:NodeShape in core/v1/shapes.ttl.
4. OWL 2 RL consistency and class satisfiability checks (test-only, via owlrl),
   plus deliberate contradiction fixtures proving the reasoner catches clashes.
"""

from __future__ import annotations

import pathlib
import sys
import time
from dataclasses import dataclass

import owlrl
import pyshacl
import rdflib
from rdflib.namespace import OWL, RDF, RDFS, SH

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SHAPES_PATH = REPO_ROOT / "core" / "v1" / "shapes.ttl"
WALKTHROUGHS_DIR = REPO_ROOT / "core" / "v1" / "walkthroughs"
FIXTURES_DIR = REPO_ROOT / "checks" / "fixtures"

TOP = rdflib.Namespace("https://top.scientix.ai/v1#")
OWLRL_ERROR = rdflib.URIRef("http://www.daml.org/2002/03/agents/agent-ont#error")

EXCLUDED_TOP_DIRS = {"legacy", ".git", ".venv", "venv", "env", "__pycache__"}


@dataclass(frozen=True)
class ShapeCase:
    shape_iri: rdflib.URIRef
    slug: str
    expected_severity: rdflib.URIRef


SHAPE_CASES: tuple[ShapeCase, ...] = (
    ShapeCase(TOP.UniversalDNAShape, "universal-dna", SH.Violation),
    ShapeCase(TOP.BitemporalShape, "bitemporal", SH.Violation),
    ShapeCase(TOP.HashedMustVersionShape, "hashed-must-version", SH.Violation),
    ShapeCase(TOP.SignedMustVersionShape, "signed-must-version", SH.Violation),
    ShapeCase(TOP.AttestationMustVersionShape, "attestation-must-version", SH.Violation),
    ShapeCase(TOP.StatusChangeMustVersionShape, "status-change-must-version", SH.Violation),
    ShapeCase(TOP.EvidenceShouldVersionShape, "evidence-should-version", SH.Warning),
)


def discover_live_turtle_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for path in sorted(REPO_ROOT.rglob("*.ttl")):
        rel_parts = path.relative_to(REPO_ROOT).parts
        if rel_parts[0] in EXCLUDED_TOP_DIRS:
            continue
        files.append(path)
    return files


def check_turtle_parse() -> list[str]:
    errors: list[str] = []
    t0 = time.perf_counter()
    files = discover_live_turtle_files()
    if not files:
        return ["No live Turtle files found."]
    total_triples = 0
    for path in files:
        rel = path.relative_to(REPO_ROOT)
        g = rdflib.Graph()
        try:
            g.parse(path, format="turtle")
            total_triples += len(g)
        except Exception as exc:
            errors.append(f"Turtle parse error in {rel}: {exc}")
    dt = time.perf_counter() - t0
    status = "PASS" if not errors else "FAIL"
    print(f"[{status}] 1. Turtle parse: {len(files)} files, {total_triples} triples ({dt:.2f}s)")
    return errors


def _extract_validation_results(
    report_graph: rdflib.Graph, shapes_graph: rdflib.Graph
) -> list[tuple[rdflib.URIRef | None, rdflib.Node | None, set[rdflib.Node], str]]:
    """Return (severity, source_shape, owning_node_shapes, message) for each sh:ValidationResult."""
    out: list[tuple[rdflib.URIRef | None, rdflib.Node | None, set[rdflib.Node], str]] = []
    for result in report_graph.subjects(RDF.type, SH.ValidationResult):
        severity = report_graph.value(result, SH.resultSeverity)
        source_shape = report_graph.value(result, SH.sourceShape)
        msg = str(report_graph.value(result, SH.resultMessage) or "")
        owners: set[rdflib.Node] = set()
        if source_shape is not None:
            owners.add(source_shape)
            for parent in shapes_graph.subjects(SH.property, source_shape):
                owners.add(parent)
        out.append((severity, source_shape, owners, msg))
    return out


def check_walkthroughs(shapes_graph: rdflib.Graph) -> list[str]:
    errors: list[str] = []
    t0 = time.perf_counter()
    walkthroughs = sorted(WALKTHROUGHS_DIR.glob("*.ttl"))
    if not walkthroughs:
        return ["No walkthrough Turtle files found under core/v1/walkthroughs/."]
    for path in walkthroughs:
        rel = path.relative_to(REPO_ROOT)
        data_g = rdflib.Graph().parse(path, format="turtle")
        conforms, report_g, report_text = pyshacl.validate(
            data_g,
            shacl_graph=shapes_graph,
            ont_graph=shapes_graph,
            inference="rdfs",
            advanced=True,
            allow_warnings=False,
        )
        results = _extract_validation_results(report_g, shapes_graph)
        if not conforms or results:
            errors.append(
                f"Walkthrough {rel} failed SHACL validation (conforms={conforms}, results={len(results)}):\n{report_text}"
            )
    dt = time.perf_counter() - t0
    status = "PASS" if not errors else "FAIL"
    print(f"[{status}] 2. Walkthrough SHACL validation: {len(walkthroughs)} files ({dt:.2f}s)")
    return errors


def check_shacl_shape_contracts(shapes_graph: rdflib.Graph) -> list[str]:
    errors: list[str] = []
    t0 = time.perf_counter()

    # Ensure every sh:NodeShape declared in core/v1/shapes.ttl has a test case.
    declared_shapes = {
        s for s in shapes_graph.subjects(RDF.type, SH.NodeShape) if isinstance(s, rdflib.URIRef)
    }
    tested_shapes = {case.shape_iri for case in SHAPE_CASES}
    missing = sorted(str(s) for s in declared_shapes - tested_shapes)
    extra = sorted(str(s) for s in tested_shapes - declared_shapes)
    if missing:
        errors.append(f"Untested sh:NodeShape(s) in core/v1/shapes.ttl: {missing}")
    if extra:
        errors.append(f"Test case(s) reference missing sh:NodeShape(s): {extra}")

    for case in SHAPE_CASES:
        good_path = FIXTURES_DIR / "shacl" / "good" / f"{case.slug}.ttl"
        bad_path = FIXTURES_DIR / "shacl" / "bad" / f"{case.slug}.ttl"
        shape_name = case.shape_iri.split("#")[-1]

        # Good fixture must pass with zero violations and zero warnings.
        good_g = rdflib.Graph().parse(good_path, format="turtle")
        conforms_good, report_good, text_good = pyshacl.validate(
            good_g,
            shacl_graph=shapes_graph,
            ont_graph=shapes_graph,
            inference="rdfs",
            advanced=True,
            allow_warnings=False,
        )
        good_results = _extract_validation_results(report_good, shapes_graph)
        if not conforms_good or good_results:
            errors.append(
                f"SHACL good fixture for {shape_name} ({good_path.relative_to(REPO_ROOT)}) unexpectedly failed:\n{text_good}"
            )

        # Bad fixture must fail and report the exact expected shape and severity.
        bad_g = rdflib.Graph().parse(bad_path, format="turtle")
        conforms_bad, report_bad, _ = pyshacl.validate(
            bad_g,
            shacl_graph=shapes_graph,
            ont_graph=shapes_graph,
            inference="rdfs",
            advanced=True,
            allow_warnings=False,
        )
        bad_results = _extract_validation_results(report_bad, shapes_graph)
        matched = [
            r for r in bad_results if case.shape_iri in r[2] and r[0] == case.expected_severity
        ]
        if conforms_bad or not matched:
            found = [(str(r[0]), [str(o) for o in r[2]]) for r in bad_results]
            errors.append(
                f"SHACL bad fixture for {shape_name} ({bad_path.relative_to(REPO_ROOT)}) did not fail "
                f"for expected shape {case.shape_iri} with severity {case.expected_severity}. "
                f"conforms={conforms_bad}, found={found}"
            )

        # For warning-only shapes, also confirm zero Violations and conformance when warnings are allowed.
        if case.expected_severity == SH.Warning:
            violations = [r for r in bad_results if r[0] == SH.Violation]
            conforms_warn_ok, _, _ = pyshacl.validate(
                bad_g,
                shacl_graph=shapes_graph,
                ont_graph=shapes_graph,
                inference="rdfs",
                advanced=True,
                allow_warnings=True,
            )
            if violations or not conforms_warn_ok:
                errors.append(
                    f"SHACL warning fixture for {shape_name} produced Violations or failed with allow_warnings=True."
                )

    dt = time.perf_counter() - t0
    status = "PASS" if not errors else "FAIL"
    print(
        f"[{status}] 3. SHACL shape contracts: {len(SHAPE_CASES)}/{len(declared_shapes)} shapes "
        f"(good + bad fixtures) ({dt:.2f}s)"
    )
    return errors


def _run_owlrl_check(graph: rdflib.Graph) -> tuple[list[str], list[str], int]:
    """Run OWL 2 RL consistency and per-class satisfiability checks.

    Returns (inconsistencies, unsatisfiable_classes, named_class_count).
    """
    inconsistencies: list[str] = []

    g = rdflib.Graph()
    for triple in graph:
        g.add(triple)
    owlrl.DeductiveClosure(
        owlrl.OWLRL_Semantics, axiomatic_triples=False, datatype_axioms=True
    ).expand(g)

    for _, _, msg in g.triples((None, OWLRL_ERROR, None)):
        inconsistencies.append(f"OWLRL error: {msg}")
    for subj in g.subjects(RDF.type, OWL.Nothing):
        inconsistencies.append(f"Individual typed as owl:Nothing: {subj}")
    seen_pairs: set[tuple[str, str]] = set()
    for s, _, o in g.triples((None, OWL.sameAs, None)):
        if isinstance(s, rdflib.Literal) and isinstance(o, rdflib.Literal) and s != o:
            if s.value != o.value:
                pair = tuple(sorted((repr(s), repr(o))))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    inconsistencies.append(
                        f"Distinct literals equated via owl:sameAs: {s!r} == {o!r}"
                    )

    named_classes = sorted(
        {
            s
            for s in graph.subjects(RDF.type, OWL.Class)
            if isinstance(s, rdflib.URIRef) and s != OWL.Nothing
        }
    )
    g_sat = rdflib.Graph()
    for triple in graph:
        g_sat.add(triple)
    probe_map: dict[rdflib.URIRef, rdflib.URIRef] = {}
    for idx, cls in enumerate(named_classes):
        probe = rdflib.URIRef(f"urn:top-check:probe:{idx}")
        probe_map[probe] = cls
        g_sat.add((probe, RDF.type, cls))
    owlrl.DeductiveClosure(
        owlrl.OWLRL_Semantics, axiomatic_triples=False, datatype_axioms=True
    ).expand(g_sat)

    unsat: set[str] = set()
    for subj in g_sat.subjects(RDF.type, OWL.Nothing):
        if subj in probe_map:
            unsat.add(str(probe_map[subj]))
    for _, _, msg in g_sat.triples((None, OWLRL_ERROR, None)):
        text = str(msg)
        for probe, cls in probe_map.items():
            if str(probe) in text:
                unsat.add(str(cls))
    for subj in g_sat.subjects(RDFS.subClassOf, OWL.Nothing):
        if subj in named_classes:
            unsat.add(str(subj))

    return inconsistencies, sorted(unsat), len(named_classes)


def check_owl_reasoning(shapes_graph: rdflib.Graph) -> list[str]:
    errors: list[str] = []
    t0 = time.perf_counter()

    # 1. Core ontology must be consistent with zero unsatisfiable classes.
    inconsistencies, unsat, class_count = _run_owlrl_check(shapes_graph)
    if inconsistencies:
        errors.append(f"OWL consistency failures in core/v1/shapes.ttl: {inconsistencies}")
    if unsat:
        errors.append(f"Unsatisfiable OWL classes in core/v1/shapes.ttl: {unsat}")

    # 2. Deliberate unsatisfiable class clash must be caught.
    g_unsat = rdflib.Graph()
    for triple in shapes_graph:
        g_unsat.add(triple)
    g_unsat.parse(FIXTURES_DIR / "owl" / "clash-unsatisfiable-class.ttl", format="turtle")
    _, clash_unsat, _ = _run_owlrl_check(g_unsat)
    expected_unsat = "https://example.org/top-check#PersonOrganization"
    if expected_unsat not in clash_unsat:
        errors.append(
            f"OWL unsatisfiable-class clash fixture was not caught (expected {expected_unsat}, got {clash_unsat})."
        )

    # 3. Deliberate functional property clash must be caught.
    g_func = rdflib.Graph()
    for triple in shapes_graph:
        g_func.add(triple)
    g_func.parse(FIXTURES_DIR / "owl" / "clash-functional-property.ttl", format="turtle")
    clash_inconsistencies, _, _ = _run_owlrl_check(g_func)
    if not clash_inconsistencies:
        errors.append("OWL functional-property clash fixture was not caught.")

    dt = time.perf_counter() - t0
    status = "PASS" if not errors else "FAIL"
    print(
        f"[{status}] 4. OWL 2 RL reasoning (owlrl): {class_count} classes consistent & satisfiable, "
        f"2/2 deliberate clashes caught ({dt:.2f}s)"
    )
    return errors


def main() -> int:
    total_t0 = time.perf_counter()
    all_errors: list[str] = []

    parse_errors = check_turtle_parse()
    all_errors.extend(parse_errors)
    if parse_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    shapes_graph = rdflib.Graph().parse(SHAPES_PATH, format="turtle")
    all_errors.extend(check_walkthroughs(shapes_graph))
    all_errors.extend(check_shacl_shape_contracts(shapes_graph))
    all_errors.extend(check_owl_reasoning(shapes_graph))

    total_dt = time.perf_counter() - total_t0
    if all_errors:
        print(f"\nFAILED with {len(all_errors)} error(s) in {total_dt:.2f}s.", file=sys.stderr)
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(f"\nALL CHECKS PASSED in {total_dt:.2f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
