import pytest

from tests.conftest import source_contract_root

pytestmark = pytest.mark.nanofaas

NANOFAAS_ROOT = source_contract_root()


def test_javascript_example_images_copy_local_sdk_dependency_target() -> None:
    from nanolab.functions.catalog import catalog_root

    for family in ("word-stats", "json-transform", "roman-numeral"):
        project = catalog_root(NANOFAAS_ROOT) / "functions" / family / "javascript"
        text = (project / "Dockerfile").read_text(encoding="utf-8")
        assert "sdk.tgz" in text
        assert "file:sdk.tgz" in (project / "package.json").read_text()
        assert "COPY --from=build /app/node_modules node_modules/" in text
