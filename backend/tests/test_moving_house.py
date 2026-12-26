"""K-OS moved from Render to Northflank in December 2026.

What that move got wrong, or could have: a boot that took three minutes because
it asked the database about one table at a time, a health report that no longer
knew its own version, and an old address with a second full copy behind it.
"""
import pytest

from app.core import database, deployment


def test_a_boot_does_not_ask_about_tables_one_by_one(monkeypatch):
    """With N tables, anything per-table is hundreds of ocean crossings."""
    database.init_db()
    asked: list[str] = []
    real = database._Catalog._all

    def spy(self, kind):
        if kind not in self._facts:
            asked.append(kind)
        return real(self, kind)

    monkeypatch.setattr(database._Catalog, "_all", spy)
    monkeypatch.setattr(database.Base.metadata, "create_all",
                        lambda **k: pytest.fail("every table exists; do not check them all again"))
    database._migrated_urls.clear()
    database.init_db()
    assert len(asked) <= 12, asked


def test_the_catalog_agrees_with_asking_one_by_one():
    from sqlalchemy import inspect

    database.init_db()
    one, all_ = inspect(database.engine), database._Catalog(database.engine)
    names = one.get_table_names()
    assert set(names) == set(all_.get_table_names())
    for t in names:
        assert [c["name"] for c in all_.get_columns(t)] == [c["name"] for c in one.get_columns(t)]
        for what in ("get_indexes", "get_unique_constraints", "get_foreign_keys"):
            key = lambda x: str(sorted(x.items(), key=str))  # noqa: E731
            assert sorted(getattr(all_, what)(t), key=key) == sorted(getattr(one, what)(t), key=key), (t, what)
        assert all_.get_pk_constraint(t)["constrained_columns"] == one.get_pk_constraint(t)["constrained_columns"]
    assert all_.get_columns("no_such_table") == []


@pytest.fixture
def bare(monkeypatch):
    for key in ("NF_DEPLOYMENT_SHA", "RENDER_GIT_COMMIT", "GIT_COMMIT",
                "PUBLIC_URL", "RENDER_EXTERNAL_URL", "NF_HOSTS"):
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


@pytest.mark.parametrize("key", ["NF_DEPLOYMENT_SHA", "RENDER_GIT_COMMIT", "GIT_COMMIT"])
def test_every_host_can_say_which_build_this_is(bare, key):
    assert deployment.commit() == ""
    bare.setenv(key, "1f02e301b643d3448ab46ad75cfea571ff1689db")
    assert deployment.commit() == "1f02e30"


def test_the_public_address(bare):
    assert deployment.public_url() == deployment.HOME
    bare.setenv("NF_HOSTS", "app--x.code.run,kos.example.com")
    assert deployment.public_url() == "https://app--x.code.run"
    bare.setenv("PUBLIC_URL", "https://kos.example.com/")
    assert deployment.public_url() == "https://kos.example.com"


def test_the_live_site_goes_by_its_short_name(bare):
    """Northflank reports the long address; nobody should be sent there."""
    bare.setenv("NF_HOSTS", deployment.SERVER.removeprefix("https://"))
    assert deployment.public_url() == deployment.HOME
    bare.setenv("PUBLIC_URL", deployment.SERVER + "/")
    assert deployment.public_url() == deployment.HOME


def test_the_short_address_leads_to_the_server():
    from pathlib import Path

    worker = Path(__file__).resolve().parents[2] / "deploy" / "cloudflare" / "_worker.js"
    if not worker.exists():
        pytest.skip("not a full checkout")
    assert f'const HOME = "{deployment.SERVER.removeprefix("https://")}"' in worker.read_text(encoding="utf-8")


def test_the_old_address_only_forwards():
    """A second copy of the app on the same database would send every reminder
    twice, so what Render builds from the repo root must not be the app."""
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "render.yaml"
    if not path.exists():
        pytest.skip("not a full checkout")
    text = "\n".join(line.split("#")[0] for line in path.read_text(encoding="utf-8").splitlines())
    assert "runtime: static" in text and "docker" not in text and "DATABASE_URL" not in text
    assert f"destination: {deployment.HOME}/*" in text
