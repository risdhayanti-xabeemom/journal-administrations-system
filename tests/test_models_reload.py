import sys


def test_models_can_be_reimported_in_same_process():
    import models  # noqa: F401

    for name in [m for m in sys.modules if m == "models" or m.startswith("models.entities")]:
        del sys.modules[name]
    import models as reloaded
    from sqlalchemy.orm import configure_mappers

    configure_mappers()
    assert "journals" in reloaded.Base.metadata.tables
