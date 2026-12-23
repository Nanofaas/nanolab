"""The shared sampler primitive must not depend back on its consumers."""

import grimp
import pytest

PRIMITIVE = "nanolab.tasks.loadtest.sampling"
CONSUMERS = (
    "nanolab.tasks.loadtest.autoscaling",
    "nanolab.tasks.loadtest.concurrency",
    "nanolab.tasks.loadtest.resources",
    "nanolab.tasks.loadtest",
)


def assert_independent(graph):
    for consumer in CONSUMERS:
        chain = graph.find_shortest_chain(importer=PRIMITIVE, imported=consumer)
        assert chain is None, chain


def test_sampler_primitive_has_no_reverse_import_including_type_only_edges():
    assert_independent(grimp.build_graph("nanolab", cache_dir=None))


def test_negative_guard_detects_the_observed_reverse_type_dependency():
    graph = grimp.build_graph("nanolab", cache_dir=None)
    graph.add_import(importer=PRIMITIVE, imported=CONSUMERS[0])
    with pytest.raises(AssertionError):
        assert_independent(graph)


def test_negative_graph_comparison_detects_new_cycle_without_hiding_old_cycles():
    import runpy
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    compare = runpy.run_path(str(root / "scripts/evolution-import-cycles.py"))[
        "new_cycles"
    ]
    before = {"watcher": ["primitive"], "primitive": [], "a": ["b"], "b": ["a"]}
    assert compare(before, before) == []
    after = before | {"primitive": ["watcher"]}
    assert compare(before, after) == [{"added_edge": ["primitive", "watcher"]}]
    # Removing a cyclic edge cannot create a new dependency cycle.
    assert compare(after, before) == []
    assert compare({}, {"self": ["self"]}) == [{"added_edge": ["self", "self"]}]
