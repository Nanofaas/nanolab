from pathlib import Path

import pytest
import yaml

from nanolab.core.deployment import LOCAL_REGISTRY
from nanolab.functions.catalog import (
    catalog_root,
    list_functions,
    resolve_function_definition,
)
from nanolab.workspace.paths import discover_tool_root
from tests.catalog_fixture import make_function


def test_runtime_first_tree_without_catalog_is_rejected(tmp_path, monkeypatch):
    monkeypatch.delenv("NANOFAAS_FUNCTIONS_ROOT", raising=False)
    folder = tmp_path / "functions/go/echo"
    folder.mkdir(parents=True)
    (folder / "function.yaml").write_text("name: echo")
    with pytest.raises(ValueError, match=r"catalog\.yaml"):
        list_functions(tmp_path)


@pytest.mark.nanofaas
def test_function_catalog_exposes_demo_families() -> None:
    keys = [function.key for function in list_functions()]
    assert "word-stats-java" in keys
    assert "json-transform-java" in keys
    assert "word-stats-javascript" in keys
    assert "json-transform-javascript" in keys
    assert "word-stats-go" in keys
    assert "json-transform-python" in keys
    assert "tool-metrics-echo" in keys


def test_function_catalog_discovers_repository_examples(nanofaas_root: Path) -> None:
    keys = {function.key for function in list_functions()}

    assert {
        "word-stats-java",
        "json-transform-java",
        "word-stats-java-lite",
        "json-transform-java-lite",
        "word-stats-go",
        "json-transform-go",
        "word-stats-python",
        "json-transform-python",
        "word-stats-javascript",
        "json-transform-javascript",
        "word-stats-exec",
        "json-transform-exec",
        "roman-numeral-java",
        "roman-numeral-java-lite",
        "roman-numeral-go",
        "roman-numeral-python",
        "roman-numeral-javascript",
        "roman-numeral-exec",
        "tool-metrics-echo",
    }.issubset(keys)
    assert "building-java" not in keys
    assert resolve_function_definition("word-stats-java").example_dir == (
        catalog_root(nanofaas_root) / "functions/word-stats/java"
    )


@pytest.mark.nanofaas
def test_resolve_function_definition_uses_dynamic_index() -> None:
    function = resolve_function_definition("roman-numeral-go")

    assert function.family == "roman-numeral"
    assert function.runtime == "go"
    assert function.example_dir is not None
    assert function.example_dir.as_posix().endswith("functions/roman-numeral/go")


@pytest.mark.nanofaas
def test_dynamic_catalog_preserves_existing_metadata() -> None:
    function = resolve_function_definition("word-stats-java")

    assert function.description == "Spring Boot Java word statistics demo."
    assert function.default_image == "127.0.0.1:5000/nanofaas/java-word-stats:e2e"
    assert function.default_payload_file == "word-stats-sample.json"


@pytest.mark.nanofaas
def test_real_catalog_default_images_share_the_local_registry_prefix() -> None:
    images = [
        function.default_image
        for function in list_functions()
        if function.example_dir is not None and function.default_image is not None
    ]

    assert images
    assert all(image.startswith(f"{LOCAL_REGISTRY}/") for image in images)


@pytest.mark.nanofaas
def test_dynamic_catalog_exposes_manifest_backed_roman_numeral_details() -> None:
    function = resolve_function_definition("roman-numeral-java")

    assert function.description == "Java roman numeral conversion demo."
    assert function.default_image == "127.0.0.1:5000/nanofaas/java-roman-numeral:e2e"
    assert function.default_payload_file == "roman-numeral-sample.json"


@pytest.mark.nanofaas
def test_every_demo_function_declares_a_resolvable_default_payload() -> None:
    families = {"word-stats", "json-transform", "roman-numeral"}
    runtimes = {"java", "java-lite", "go", "rust", "python", "javascript", "exec"}
    payloads_root = discover_tool_root() / "scenarios" / "payloads"
    functions = [
        function for function in list_functions() if function.family in families
    ]

    assert {(function.family, function.runtime) for function in functions} == {
        (family, runtime) for family in families for runtime in runtimes
    }
    for function in functions:
        assert function.example_dir is not None
        manifest = yaml.safe_load(
            (function.example_dir / "deploy.yaml").read_text(encoding="utf-8")
        )
        declared = manifest["catalog"].get("defaultPayload")
        assert declared == f"{function.family}-sample.json", function.key
        assert function.default_payload_file == declared
        assert (payloads_root / declared).is_file()


def test_catalog_roots_do_not_leak_into_each_other(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root, family in ((first, "alpha"), (second, "beta")):
        make_function(root, family, "python")

    first_keys = {function.key for function in list_functions(first)}
    second_keys = {function.key for function in list_functions(second)}

    assert "alpha-python" in first_keys and "alpha-python" not in second_keys
    assert "beta-python" in second_keys and "beta-python" not in first_keys


def test_catalog_default_root_is_the_configured_checkout(nanofaas_root: Path) -> None:
    assert [function.key for function in list_functions()] == [
        function.key for function in list_functions(nanofaas_root)
    ]
